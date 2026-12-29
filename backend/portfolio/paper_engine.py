"""Automated 10M TWD PaperPortfolioEngine with T+1 open matching safeguards & mandatory plain-language audit logs."""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any, Dict, List, Optional

from database import RadarDatabase
from strategies.base import MarketWeather, StrategySignal, compute_indicators

logger = logging.getLogger(__name__)


class PaperPortfolioEngine:
    """Pure programmatic end-of-day paper trading & exposure-control engine.

    Features:
    - Default 10,000,000 TWD capital, 10% per position, 80% max exposure (dynamically capped by MarketWeather).
    - Default T+1 open execution with Taiwan limit-up (+9.5% lock -> cancel buy) and
      limit-down (-9.5% lock -> defer sell to next trading day) safeguards.
    - Optional T_CLOSE immediate close-price execution mode.
    - Real fee discount & Taiwan securities transaction tax calculation.
    - Mandatory plain-language entry_reason, exit_reason, and skipped_logs persisted in SQLite.
    """

    def __init__(self, db: RadarDatabase, cfg: Dict[str, Any]) -> None:
        self.db = db
        pp = cfg.get("paper_portfolio", {})
        self.initial_capital = float(pp.get("initial_capital", 10_000_000))
        self.max_position_pct = float(pp.get("max_position_pct", 0.10))
        self.base_max_exposure_pct = float(pp.get("max_exposure_pct", 0.80))
        self.execution_mode = str(pp.get("execution_mode", "T_PLUS_1_OPEN")).upper()
        self.fee_rate = float(pp.get("fee_rate", 0.001425))
        self.fee_discount = float(pp.get("fee_discount", 0.28))
        self.tax_rate = float(pp.get("tax_rate", 0.003))
        self.take_profit_pct = float(pp.get("take_profit_pct", 0.15))
        self.enable_ma20_exit = bool(pp.get("enable_ma20_exit", True))
        self.enable_swap = bool(pp.get("enable_swap", True))
        self.swap_min_score = float(pp.get("swap_min_score", 2.8))
        self.swap_min_hold_days = int(pp.get("swap_min_hold_days", 5))
        self.swap_max_laggard_pnl_pct = float(pp.get("swap_max_laggard_pnl_pct", -0.02))

    def _calc_fee(self, notional: float) -> float:
        return max(20.0, round(notional * self.fee_rate * self.fee_discount, 2))

    def _calc_tax(self, notional: float) -> float:
        return round(notional * self.tax_rate, 2)

    def _get_latest_account_state(self) -> Dict[str, float]:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM paper_account ORDER BY trade_date DESC LIMIT 1"
            ).fetchone()
        if row:
            return {
                "available_cash": float(row["available_cash"]),
                "realized_pnl": float(row["realized_pnl"]),
            }
        return {"available_cash": self.initial_capital, "realized_pnl": 0.0}

    def _get_open_trades(self) -> List[Dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM paper_trades WHERE status='OPEN' ORDER BY entry_date ASC, trade_id ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def _get_pending_orders(self) -> List[Dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM paper_pending_orders WHERE status='PENDING' ORDER BY order_id ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def _log_skip(self, trade_date: str, symbol: str, name: str, strategy_name: str, reason: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO paper_skipped_logs (trade_date, symbol, name, strategy_name, skip_reason)
                VALUES (?, ?, ?, ?, ?)
                """,
                (trade_date, symbol, name, strategy_name, reason),
            )

    def _effective_exposure_cap(self, weather: MarketWeather) -> float:
        return min(self.base_max_exposure_pct, float(weather.allowed_exposure_pct))

    def _is_limit_up_locked(self, symbol: str, trade_date: str, open_price: float) -> bool:
        prev_close = self.db.get_prev_close(symbol, trade_date)
        if not prev_close or prev_close <= 0:
            return False
        return open_price >= prev_close * 1.095

    def _is_limit_down_locked(self, symbol: str, trade_date: str, open_price: float) -> bool:
        prev_close = self.db.get_prev_close(symbol, trade_date)
        if not prev_close or prev_close <= 0:
            return False
        return open_price <= prev_close * 0.905

    def process_day(
        self,
        trade_date: str,
        signals: List[StrategySignal],
        weather: MarketWeather,
    ) -> Dict[str, Any]:
        """Run one end-of-day paper trading cycle:
        1. Execute any queued T+1 open sell/buy orders from previous signal day (with limit up/down safeguards).
        2. Evaluate exit rules on currently open positions at today's close.
        3. Process new today's LONG strategy signals (fill immediately in T_CLOSE or queue for T+1 open).
        4. Mark-to-market and write daily paper_account snapshot.
        """
        acct = self._get_latest_account_state()
        cash = acct["available_cash"]
        realized_pnl = acct["realized_pnl"]
        exposure_cap = self._effective_exposure_cap(weather)

        # Idempotent re-run guard: clear prior skip logs for `trade_date` so re-running today
        # (e.g. after updating config or enabling broker branch analysis) never duplicates log rows.
        with self.db.connect() as conn:
            conn.execute("DELETE FROM paper_skipped_logs WHERE trade_date=?", (trade_date,))

        # ------------------------------------------------------------------
        # Step 1: Execute pending T+1 open orders from prior trading day
        # ------------------------------------------------------------------
        pending_orders = self._get_pending_orders()
        for order in pending_orders:
            if str(order["signal_date"]) >= trade_date:
                continue
            sym = str(order["symbol"])
            bar = self.db.get_price_bar(sym, trade_date)
            if not bar:
                continue
            open_p = float(bar["open"])

            if order["action"] == "SELL":
                if self._is_limit_down_locked(sym, trade_date, open_p):
                    # Safeguard: defer exit to next trading day if limit-down locked at open
                    self._log_skip(
                        trade_date,
                        sym,
                        str(order["name"]),
                        str(order["strategy_name"]),
                        "今日 T+1 開盤即跌停鎖死無法賣出，依撮合防呆規則自動順延至下一交易日平倉。",
                    )
                    continue
                delta_cash, delta_pnl = self._execute_close_trade(
                    trade_id=int(order["related_trade_id"]),
                    exit_date=trade_date,
                    exit_price=open_p,
                    exit_reason=str(order["reason"]),
                )
                cash += delta_cash
                realized_pnl += delta_pnl
                self._mark_pending_status(int(order["order_id"]), "FILLED")

            elif order["action"] == "BUY":
                if self._is_limit_up_locked(sym, trade_date, open_p):
                    self._log_skip(
                        trade_date,
                        sym,
                        str(order["name"]),
                        str(order["strategy_name"]),
                        "今日 T+1 開盤即跳空漲停鎖死，依撮合防呆規則無法買進，自動取消委託。",
                    )
                    self._mark_pending_status(int(order["order_id"]), "CANCELLED_LIMIT_UP")
                    continue

                open_trades = self._get_open_trades()
                if any(t["symbol"] == sym for t in open_trades):
                    self._mark_pending_status(int(order["order_id"]), "CANCELLED_DUPLICATE")
                    continue

                cur_equity, cur_exposure = self._compute_equity_and_exposure(cash, open_trades, trade_date)
                if cur_exposure >= exposure_cap:
                    self._log_skip(
                        trade_date,
                        sym,
                        str(order["name"]),
                        str(order["strategy_name"]),
                        self._exposure_skip_message(cur_exposure, exposure_cap, weather),
                    )
                    self._mark_pending_status(int(order["order_id"]), "CANCELLED_EXPOSURE")
                    continue

                filled, spent = self._execute_open_trade(
                    symbol=sym,
                    name=str(order["name"]),
                    direction=str(order["direction"]),
                    bucket=str(order.get("bucket", "momentum") or "momentum"),
                    strategy_id=str(order["strategy_id"]),
                    strategy_name=str(order["strategy_name"]),
                    signal_date=str(order["signal_date"]),
                    entry_date=trade_date,
                    entry_price=open_p,
                    available_cash=cash,
                    total_equity=cur_equity,
                    exposure_cap=exposure_cap,
                    current_exposure=cur_exposure,
                    stop_loss_price=float(order["stop_loss_price"]),
                    take_profit_price=float(order["take_profit_price"]),
                    entry_reason=str(order["reason"]),
                )
                if filled:
                    cash -= spent
                    self._mark_pending_status(int(order["order_id"]), "FILLED")
                else:
                    self._log_skip(
                        trade_date,
                        sym,
                        str(order["name"]),
                        str(order["strategy_name"]),
                        f"可用現金 ({cash:,.0f} 元) 或剩餘水位空間不足以買進整張，自動跳過委託。",
                    )
                    self._mark_pending_status(int(order["order_id"]), "CANCELLED_CASH")

        # ------------------------------------------------------------------
        # Step 2: Evaluate risk & take-profit exit conditions at today's close
        # ------------------------------------------------------------------
        open_trades = self._get_open_trades()
        for pos in open_trades:
            sym = str(pos["symbol"])
            df = self.db.get_symbol_history_df(sym, end_date=trade_date, limit=35)
            if df.empty or str(df.iloc[-1]["trade_date"]) != trade_date:
                continue
            enriched = compute_indicators(df)
            latest = enriched.iloc[-1]
            close_p = float(latest["close"])
            ma20 = float(latest.get("ma20", 0.0) or 0.0)
            entry_p = float(pos["entry_price"])
            ret_pct = (close_p - entry_p) / entry_p if entry_p > 0 else 0.0
            stop_loss = float(pos["stop_loss_price"])

            exit_reason: Optional[str] = None
            if ret_pct >= self.take_profit_pct:
                exit_reason = (
                    f"盤後收盤價 ({close_p:.1f}) 達預設 +{self.take_profit_pct * 100:.1f}% "
                    f"停利目標（報酬率 +{ret_pct * 100:.1f}%），自動執行獲利了結。"
                )
            elif stop_loss > 0 and close_p <= stop_loss:
                exit_reason = (
                    f"收盤價 ({close_p:.1f}) 觸及預設風控停損位 ({stop_loss:.1f})，嚴格執行停損平倉。"
                )
            elif self.enable_ma20_exit and ma20 > 0 and close_p < ma20:
                exit_reason = (
                    f"收盤價 ({close_p:.1f}) 跌破 20 日均線防守位 ({ma20:.1f})，執行風控平倉。"
                )

            if exit_reason:
                if self.execution_mode == "T_CLOSE":
                    delta_cash, delta_pnl = self._execute_close_trade(
                        trade_id=int(pos["trade_id"]),
                        exit_date=trade_date,
                        exit_price=close_p,
                        exit_reason=exit_reason,
                    )
                    cash += delta_cash
                    realized_pnl += delta_pnl
                else:
                    # Avoid duplicate pending sell for the same trade
                    if not self._has_pending_sell(int(pos["trade_id"])):
                        self._queue_pending_order(
                            symbol=sym,
                            name=str(pos["name"]),
                            direction=str(pos["direction"]),
                            action="SELL",
                            strategy_id=str(pos["strategy_id"]),
                            strategy_name=str(pos["strategy_name"]),
                            signal_date=trade_date,
                            target_allocation=0.0,
                            stop_loss_price=stop_loss,
                            take_profit_price=float(pos["take_profit_price"]),
                            reason=exit_reason,
                            related_trade_id=int(pos["trade_id"]),
                        )

        # ------------------------------------------------------------------
        # Step 3: Process today's new LONG strategy signals
        # ------------------------------------------------------------------
        open_trades = self._get_open_trades()
        held_symbols = {str(t["symbol"]) for t in open_trades}
        cur_equity, cur_exposure = self._compute_equity_and_exposure(cash, open_trades, trade_date)

        long_signals = [s for s in signals if s.direction == "LONG"]
        for sig in long_signals:
            if sig.symbol in held_symbols:
                self._log_skip(
                    trade_date,
                    sig.symbol,
                    sig.name,
                    sig.strategy_name,
                    "目前模擬倉已持有該標的庫存，避免重複加碼而跳過。",
                )
                continue

            if cur_exposure >= exposure_cap:
                # Optional weak-for-strong swap: if new signal has strong conviction and an existing
                # holding has lagged for >= swap_min_hold_days, queue a T+1 sell on the weakest holding.
                swapped_out = self._try_queue_weak_swap(
                    trade_date=trade_date,
                    open_trades=open_trades,
                    candidate=sig,
                )
                if swapped_out:
                    self._log_skip(
                        trade_date,
                        sig.symbol,
                        sig.name,
                        sig.strategy_name,
                        f"水位已達上限，已觸發弱換強換股：先排隊於 T+1 開盤賣出弱勢股【{swapped_out}】騰出資金。",
                    )
                else:
                    self._log_skip(
                        trade_date,
                        sig.symbol,
                        sig.name,
                        sig.strategy_name,
                        self._exposure_skip_message(cur_exposure, exposure_cap, weather),
                    )
                continue

            chip_nd = sig.chip_analysis.get("next_day_trader_ratio")
            chip_dt = float(sig.chip_analysis.get("day_trade_ratio", 0.0) or 0.0)
            stop_loss = float(sig.reference_levels.get("atr_risk_level", sig.close_price * 0.93))
            take_profit = round(sig.close_price * (1.0 + self.take_profit_pct), 2)
            lead_reason = sig.reasons[0] if sig.reasons else "符合策略進場條件"
            alloc_wan = int(round((cur_equity * self.max_position_pct) / 10_000))
            fill_desc = "T 日收盤價" if self.execution_mode == "T_CLOSE" else "T+1 開盤價"
            if chip_nd is not None:
                chip_desc = f"隔日沖分點佔比 {float(chip_nd) * 100:.1f}%"
            else:
                chip_desc = f"真實當沖比 {chip_dt * 100:.1f}%（籌碼燈號 {sig.chip_analysis.get('status', 'N/A')}）"
            entry_reason = (
                f"觸發【{sig.strategy_name}】，{lead_reason}，且{chip_desc}，"
                f"於{fill_desc}自動規劃買進約 {alloc_wan} 萬部位。"
            )

            if self.execution_mode == "T_CLOSE":
                filled, spent = self._execute_open_trade(
                    symbol=sig.symbol,
                    name=sig.name,
                    direction=sig.direction,
                    bucket=getattr(sig, "bucket", "momentum") or "momentum",
                    strategy_id=sig.strategy_id,
                    strategy_name=sig.strategy_name,
                    signal_date=trade_date,
                    entry_date=trade_date,
                    entry_price=sig.close_price,
                    available_cash=cash,
                    total_equity=cur_equity,
                    exposure_cap=exposure_cap,
                    current_exposure=cur_exposure,
                    stop_loss_price=stop_loss,
                    take_profit_price=take_profit,
                    entry_reason=entry_reason,
                )
                if filled:
                    cash -= spent
                    held_symbols.add(sig.symbol)
                    open_trades = self._get_open_trades()
                    cur_equity, cur_exposure = self._compute_equity_and_exposure(
                        cash, open_trades, trade_date
                    )
                else:
                    self._log_skip(
                        trade_date,
                        sig.symbol,
                        sig.name,
                        sig.strategy_name,
                        f"可用現金 ({cash:,.0f} 元) 或水位上限不足以買進整張，跳過本次進場。",
                    )
            else:
                if not self._has_pending_buy(sig.symbol):
                    self._queue_pending_order(
                        symbol=sig.symbol,
                        name=sig.name,
                        direction=sig.direction,
                        bucket=getattr(sig, "bucket", "momentum") or "momentum",
                        action="BUY",
                        strategy_id=sig.strategy_id,
                        strategy_name=sig.strategy_name,
                        signal_date=trade_date,
                        target_allocation=cur_equity * self.max_position_pct,
                        stop_loss_price=stop_loss,
                        take_profit_price=take_profit,
                        reason=entry_reason,
                        related_trade_id=None,
                    )

        # ------------------------------------------------------------------
        # Step 4: Daily mark-to-market snapshot -> paper_account
        # ------------------------------------------------------------------
        open_trades = self._get_open_trades()
        market_value = 0.0
        unrealized_pnl = 0.0
        for pos in open_trades:
            bar = self.db.get_price_bar(str(pos["symbol"]), trade_date)
            cur_p = float(bar["close"]) if bar else float(pos["entry_price"])
            sh = int(pos["shares"])
            mv = cur_p * sh
            cost = float(pos["entry_price"]) * sh + float(pos["entry_fee"])
            market_value += mv
            unrealized_pnl += mv - cost

        total_equity = cash + market_value
        exposure_pct = (market_value / total_equity) if total_equity > 0 else 0.0

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO paper_account (
                    trade_date, initial_capital, total_equity, available_cash,
                    market_value, exposure_pct, realized_pnl, unrealized_pnl, market_weather
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date) DO UPDATE SET
                    total_equity=excluded.total_equity,
                    available_cash=excluded.available_cash,
                    market_value=excluded.market_value,
                    exposure_pct=excluded.exposure_pct,
                    realized_pnl=excluded.realized_pnl,
                    unrealized_pnl=excluded.unrealized_pnl,
                    market_weather=excluded.market_weather
                """,
                (
                    trade_date,
                    self.initial_capital,
                    round(total_equity, 2),
                    round(cash, 2),
                    round(market_value, 2),
                    round(exposure_pct, 4),
                    round(realized_pnl, 2),
                    round(unrealized_pnl, 2),
                    weather.status,
                ),
            )

        return self.build_portfolio_snapshot(trade_date)

    def _compute_equity_and_exposure(
        self, cash: float, open_trades: List[Dict[str, Any]], trade_date: str
    ) -> tuple[float, float]:
        mkt_val = 0.0
        for pos in open_trades:
            bar = self.db.get_price_bar(str(pos["symbol"]), trade_date)
            p = float(bar["close"]) if bar else float(pos["entry_price"])
            mkt_val += p * int(pos["shares"])
        equity = cash + mkt_val
        exposure = (mkt_val / equity) if equity > 0 else 0.0
        return equity, exposure

    def _exposure_skip_message(
        self, cur_exposure: float, exposure_cap: float, weather: MarketWeather
    ) -> str:
        if weather.status == "BEAR":
            return (
                f"大盤處於空頭逆風期，允許持股水位上限自動縮減為 {exposure_cap * 100:.0f}%"
                f"（目前水位 {cur_exposure * 100:.1f}%），資金保留跳過。"
            )
        if weather.status == "NEUTRAL":
            return (
                f"大盤處於震盪整理期，允許持股水位上限降為 {exposure_cap * 100:.0f}%"
                f"（目前水位 {cur_exposure * 100:.1f}%），資金保留跳過。"
            )
        return (
            f"當前總持股水位 ({cur_exposure * 100:.1f}%) 已達 {exposure_cap * 100:.0f}% 上限，資金保留跳過。"
        )

    def _execute_open_trade(
        self,
        symbol: str,
        name: str,
        direction: str,
        strategy_id: str,
        strategy_name: str,
        signal_date: str,
        entry_date: str,
        entry_price: float,
        available_cash: float,
        total_equity: float,
        exposure_cap: float,
        current_exposure: float,
        stop_loss_price: float,
        take_profit_price: float,
        entry_reason: str,
        bucket: str = "momentum",
    ) -> tuple[bool, float]:
        if entry_price <= 0:
            return False, 0.0
        remaining_exposure_budget = max(0.0, (exposure_cap - current_exposure) * total_equity)
        target_budget = min(
            available_cash,
            total_equity * self.max_position_pct,
            remaining_exposure_budget,
        )
        lot_cost = entry_price * 1000.0 * (1.0 + self.fee_rate * self.fee_discount)
        lots = int(target_budget // lot_cost)
        if lots <= 0:
            return False, 0.0

        shares = lots * 1000
        notional = shares * entry_price
        entry_fee = self._calc_fee(notional)
        total_cost = notional + entry_fee
        if total_cost > available_cash:
            return False, 0.0

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO paper_trades (
                    symbol, name, direction, bucket, strategy_id, strategy_name, status,
                    signal_date, entry_date, entry_price, shares, entry_fee,
                    stop_loss_price, take_profit_price, entry_reason
                )
                VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    name,
                    direction,
                    bucket,
                    strategy_id,
                    strategy_name,
                    signal_date,
                    entry_date,
                    round(entry_price, 2),
                    shares,
                    entry_fee,
                    round(stop_loss_price, 2),
                    round(take_profit_price, 2),
                    entry_reason,
                ),
            )
        return True, total_cost

    def _execute_close_trade(
        self, trade_id: int, exit_date: str, exit_price: float, exit_reason: str
    ) -> tuple[float, float]:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM paper_trades WHERE trade_id=? AND status='OPEN'",
                (trade_id,),
            ).fetchone()
            if not row:
                return 0.0, 0.0
            shares = int(row["shares"])
            entry_cost = float(row["entry_price"]) * shares + float(row["entry_fee"])
            notional = shares * exit_price
            exit_fee = self._calc_fee(notional)
            exit_tax = self._calc_tax(notional)
            proceeds = notional - exit_fee - exit_tax
            net_pnl = proceeds - entry_cost
            conn.execute(
                """
                UPDATE paper_trades
                SET status='CLOSED', exit_date=?, exit_price=?, exit_fee=?, exit_tax=?,
                    net_pnl=?, exit_reason=?
                WHERE trade_id=?
                """,
                (
                    exit_date,
                    round(exit_price, 2),
                    exit_fee,
                    exit_tax,
                    round(net_pnl, 2),
                    exit_reason,
                    trade_id,
                ),
            )
        return proceeds, net_pnl

    def _queue_pending_order(
        self,
        symbol: str,
        name: str,
        direction: str,
        action: str,
        strategy_id: str,
        strategy_name: str,
        signal_date: str,
        target_allocation: float,
        stop_loss_price: float,
        take_profit_price: float,
        reason: str,
        related_trade_id: Optional[int],
        bucket: str = "momentum",
    ) -> None:
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO paper_pending_orders (
                    symbol, name, direction, bucket, action, strategy_id, strategy_name,
                    signal_date, target_allocation, stop_loss_price, take_profit_price,
                    reason, related_trade_id, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')
                """,
                (
                    symbol,
                    name,
                    direction,
                    bucket,
                    action,
                    strategy_id,
                    strategy_name,
                    signal_date,
                    round(target_allocation, 2),
                    round(stop_loss_price, 2),
                    round(take_profit_price, 2),
                    reason,
                    related_trade_id,
                ),
            )

    def _mark_pending_status(self, order_id: int, status: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE paper_pending_orders SET status=? WHERE order_id=?",
                (status, order_id),
            )

    def _has_pending_buy(self, symbol: str) -> bool:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM paper_pending_orders WHERE symbol=? AND action='BUY' AND status='PENDING'",
                (symbol,),
            ).fetchone()
        return row is not None

    def _try_queue_weak_swap(
        self,
        trade_date: str,
        open_trades: List[Dict[str, Any]],
        candidate: StrategySignal,
    ) -> Optional[str]:
        """If enabled and candidate score is strong, queue a T+1 SELL on the weakest laggard position."""
        if not self.enable_swap or float(candidate.score) < self.swap_min_score or not open_trades:
            return None
        try:
            cur_d = dt.date.fromisoformat(trade_date)
        except ValueError:
            return None

        weakest: Optional[tuple[float, Dict[str, Any]]] = None
        for pos in open_trades:
            tid = int(pos["trade_id"])
            if self._has_pending_sell(tid):
                continue
            try:
                ent_d = dt.date.fromisoformat(str(pos["entry_date"]))
            except ValueError:
                continue
            if (cur_d - ent_d).days < self.swap_min_hold_days:
                continue
            bar = self.db.get_price_bar(str(pos["symbol"]), trade_date)
            cur_p = float(bar["close"]) if bar else float(pos["entry_price"])
            ent_p = float(pos["entry_price"])
            ret = (cur_p - ent_p) / ent_p if ent_p > 0 else 0.0
            if ret <= self.swap_max_laggard_pnl_pct:
                if weakest is None or ret < weakest[0]:
                    weakest = (ret, pos)

        if weakest is None:
            return None

        ret_val, lag = weakest
        reason = (
            f"換股機制：持有已逾 {self.swap_min_hold_days} 日且表現落後（{ret_val * 100:.1f}%），"
            f"排隊於 T+1 開盤平倉，騰出資金換入高分新訊號【{candidate.symbol} {candidate.name}】。"
        )
        self._queue_pending_order(
            symbol=str(lag["symbol"]),
            name=str(lag["name"]),
            direction=str(lag["direction"]),
            bucket=str(lag.get("bucket") or "momentum"),
            action="SELL",
            strategy_id=str(lag["strategy_id"]),
            strategy_name=str(lag["strategy_name"]),
            signal_date=trade_date,
            target_allocation=0.0,
            stop_loss_price=float(lag["stop_loss_price"]),
            take_profit_price=float(lag["take_profit_price"]),
            reason=reason,
            related_trade_id=int(lag["trade_id"]),
        )
        return f"{lag['symbol']} {lag['name']}"

    def _has_pending_sell(self, trade_id: int) -> bool:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM paper_pending_orders WHERE related_trade_id=? AND action='SELL' AND status='PENDING'",
                (trade_id,),
            ).fetchone()
        return row is not None

    def build_portfolio_snapshot(self, trade_date: str) -> Dict[str, Any]:
        """Build JSON dictionary matching `paper_portfolio` schema with defense-price & bucket metrics."""
        with self.db.connect() as conn:
            acct_row = conn.execute(
                "SELECT * FROM paper_account ORDER BY trade_date DESC LIMIT 1"
            ).fetchone()
            peak_row = conn.execute(
                "SELECT MAX(total_equity) AS peak_equity FROM paper_account"
            ).fetchone()
            open_rows = conn.execute(
                "SELECT * FROM paper_trades WHERE status='OPEN' ORDER BY entry_date DESC"
            ).fetchall()
            pending_rows = conn.execute(
                "SELECT * FROM paper_pending_orders WHERE status='PENDING' ORDER BY signal_date DESC, order_id ASC"
            ).fetchall()
            closed_rows = conn.execute(
                "SELECT * FROM paper_trades WHERE status='CLOSED' ORDER BY exit_date DESC, trade_id DESC LIMIT 30"
            ).fetchall()
            skip_rows = conn.execute(
                "SELECT * FROM paper_skipped_logs ORDER BY trade_date DESC, log_id DESC LIMIT 20"
            ).fetchall()

        closed_list = [dict(r) for r in closed_rows]
        wins = sum(1 for r in closed_list if float(r["net_pnl"]) > 0)
        win_rate = round(wins / len(closed_list), 4) if closed_list else 0.0

        total_equity_val = float(acct_row["total_equity"]) if acct_row else self.initial_capital
        peak_equity_val = max(
            total_equity_val,
            float(peak_row["peak_equity"]) if (peak_row and peak_row["peak_equity"]) else self.initial_capital,
        )
        drawdown_pct = round((total_equity_val / peak_equity_val) - 1.0, 4) if peak_equity_val > 0 else 0.0

        bucket_label_map = {"momentum": "動能", "dip": "低買", "deep_dip": "急跌", "short": "空方"}
        bucket_counts: Dict[str, int] = {"momentum": 0, "dip": 0, "deep_dip": 0}
        near_stop_count = 0
        stocks_meta = self.db.get_all_stocks()
        elec_mv = 0.0
        total_open_mv = 0.0

        open_positions: List[Dict[str, Any]] = []
        for r in open_rows:
            r_dict = dict(r)
            sym = str(r_dict["symbol"])
            bar = self.db.get_price_bar(sym, trade_date)
            cur_p = float(bar["close"]) if bar else float(r_dict["entry_price"])
            shares = int(r_dict["shares"])
            entry_p = float(r_dict["entry_price"])
            cost = entry_p * shares + float(r_dict["entry_fee"])
            mv = cur_p * shares
            total_open_mv += mv
            s_meta = stocks_meta.get(sym) or {}
            if int(s_meta.get("is_electronics", 0) or 0) == 1:
                elec_mv += mv
            u_pnl = round(mv - cost, 2)
            u_pnl_pct = round(u_pnl / cost, 4) if cost > 0 else 0.0
            stop_p = float(r_dict["stop_loss_price"])
            dist_to_stop = round((cur_p - stop_p) / stop_p, 4) if stop_p > 0 else None
            if dist_to_stop is not None and dist_to_stop <= 0.03:
                near_stop_count += 1
            eq_weight = round(mv / total_equity_val, 4) if total_equity_val > 0 else 0.0

            b_code = str(r_dict.get("bucket") or "momentum")
            sid = str(r_dict.get("strategy_id", ""))
            if b_code == "momentum" and sid in ("pullback_ma", "trust_buy_safe", "macd_kd_turn_long", "ma60_reclaim"):
                b_code = "dip"
            elif b_code == "momentum" and sid == "oversold_dip_rebound":
                b_code = "deep_dip"
            bucket_counts[b_code] = bucket_counts.get(b_code, 0) + 1

            open_positions.append(
                {
                    "symbol": sym,
                    "name": str(r_dict["name"]),
                    "industry_name": str(s_meta.get("industry_name") or ""),
                    "is_electronics": bool(int(s_meta.get("is_electronics", 0) or 0) == 1),
                    "direction": str(r_dict["direction"]),
                    "bucket": b_code,
                    "bucket_label": bucket_label_map.get(b_code, b_code),
                    "strategy_name": str(r_dict["strategy_name"]),
                    "entry_date": str(r_dict["entry_date"]),
                    "entry_price": round(entry_p, 2),
                    "current_price": round(cur_p, 2),
                    "shares": shares,
                    "market_value": round(mv, 2),
                    "equity_weight_pct": eq_weight,
                    "unrealized_pnl": u_pnl,
                    "unrealized_pnl_pct": u_pnl_pct,
                    "stop_loss_price": round(stop_p, 2),
                    "dist_to_stop_pct": dist_to_stop,
                    "entry_reason": str(r_dict["entry_reason"]),
                }
            )

        electronics_pct = round(elec_mv / total_open_mv, 4) if total_open_mv > 0 else 0.0

        pending_orders = []
        for r in pending_rows:
            r_dict = dict(r)
            pb_code = str(r_dict.get("bucket") or "momentum")
            if pb_code == "momentum" and str(r_dict.get("strategy_id", "")) in ("pullback_ma", "trust_buy_safe", "macd_kd_turn_long"):
                pb_code = "dip"
            pending_orders.append(
                {
                    "symbol": str(r_dict["symbol"]),
                    "name": str(r_dict["name"]),
                    "direction": str(r_dict["direction"]),
                    "bucket": pb_code,
                    "bucket_label": bucket_label_map.get(pb_code, pb_code),
                    "action": str(r_dict["action"]),
                    "strategy_name": str(r_dict["strategy_name"]),
                    "signal_date": str(r_dict["signal_date"]),
                    "target_allocation": round(float(r_dict.get("target_allocation") or 0.0), 2),
                    "stop_loss_price": round(float(r_dict.get("stop_loss_price") or 0.0), 2),
                    "reason": str(r_dict.get("reason") or ""),
                }
            )

        closed_trades = [
            {
                "symbol": str(r["symbol"]),
                "name": str(r["name"]),
                "entry_date": str(r["entry_date"]),
                "exit_date": str(r["exit_date"]),
                "entry_price": round(float(r["entry_price"]), 2),
                "exit_price": round(float(r["exit_price"]), 2),
                "net_pnl": round(float(r["net_pnl"]), 2),
                "entry_reason": str(r["entry_reason"]),
                "exit_reason": str(r["exit_reason"] or ""),
            }
            for r in closed_list
        ]

        skipped_logs = [
            {
                "date": str(r["trade_date"]),
                "symbol": str(r["symbol"]),
                "name": str(r["name"]),
                "strategy_name": str(r["strategy_name"]),
                "skip_reason": str(r["skip_reason"]),
            }
            for r in skip_rows
        ]

        if acct_row:
            mv_val = float(acct_row["market_value"])
            cash_val = float(acct_row["available_cash"])
            leverage = round(mv_val / total_equity_val, 2) if total_equity_val > 0 else 0.0
            summary = {
                "initial_capital": round(float(acct_row["initial_capital"]), 2),
                "total_equity": round(total_equity_val, 2),
                "available_cash": round(cash_val, 2),
                "cash_pct": round(cash_val / total_equity_val, 4) if total_equity_val > 0 else 1.0,
                "market_value": round(mv_val, 2),
                "exposure_pct": round(float(acct_row["exposure_pct"]), 4),
                "leverage": leverage,
                "drawdown_pct": drawdown_pct,
                "bucket_counts": bucket_counts,
                "near_stop_count": near_stop_count,
                "electronics_pct": electronics_pct,
                "pending_count": len(pending_orders),
                "execution_mode": self.execution_mode,
                "realized_pnl": round(float(acct_row["realized_pnl"]), 2),
                "unrealized_pnl": round(float(acct_row["unrealized_pnl"]), 2),
                "win_rate": win_rate,
            }
        else:
            summary = {
                "initial_capital": self.initial_capital,
                "total_equity": self.initial_capital,
                "available_cash": self.initial_capital,
                "cash_pct": 1.0,
                "market_value": 0.0,
                "exposure_pct": 0.0,
                "leverage": 0.0,
                "drawdown_pct": 0.0,
                "bucket_counts": bucket_counts,
                "near_stop_count": 0,
                "electronics_pct": 0.0,
                "pending_count": len(pending_orders),
                "execution_mode": self.execution_mode,
                "realized_pnl": 0.0,
                "unrealized_pnl": 0.0,
                "win_rate": 0.0,
            }

        return {
            "summary": summary,
            "open_positions": open_positions,
            "pending_orders": pending_orders,
            "closed_trades": closed_trades,
            "skipped_logs": skipped_logs,
        }
