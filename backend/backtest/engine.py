"""Historical portfolio backtesting engine simulating capital limits, max positions, fees, and Taiwan transaction tax."""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import pandas as pd

from database import RadarDatabase
from strategies.base import GlobalFilter, compute_indicators
from strategies.registry import STRATEGY_CLASSES


@dataclass
class BacktestTrade:
    symbol: str
    name: str
    strategy_id: str
    direction: str
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    shares: int
    net_pnl: float
    return_pct: float
    exit_reason: str


@dataclass
class BacktestReport:
    start_date: str
    end_date: str
    initial_capital: float
    final_equity: float
    total_return_pct: float
    win_rate: float
    reward_risk_ratio: float
    profit_factor: float
    max_drawdown_pct: float
    total_trades: int
    strategy_win_rates: Dict[str, float] = field(default_factory=dict)
    strategy_stats: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    equity_curve: List[Dict[str, Any]] = field(default_factory=list)
    trades: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "start_date": self.start_date,
            "end_date": self.end_date,
            "initial_capital": round(self.initial_capital, 2),
            "final_equity": round(self.final_equity, 2),
            "total_return_pct": round(self.total_return_pct, 4),
            "win_rate": round(self.win_rate, 4),
            "reward_risk_ratio": round(self.reward_risk_ratio, 2),
            "profit_factor": round(self.profit_factor, 2),
            "max_drawdown_pct": round(self.max_drawdown_pct, 4),
            "total_trades": self.total_trades,
            "strategy_win_rates": {
                k: round(v, 4) for k, v in self.strategy_win_rates.items()
            },
            "strategy_stats": self.strategy_stats,
            "equity_curve": self.equity_curve,
            "recent_trades": self.trades[-20:],
        }


class PortfolioBacktester:
    """Evaluates enabled strategies across historical SQLite data with realistic Taiwan market costs."""

    def __init__(self, cfg: Dict[str, Any]) -> None:
        self.cfg = cfg
        bt = cfg.get("backtest", {})
        self.years = int(bt.get("years", 2))
        self.initial_capital = float(bt.get("initial_capital", 10_000_000))
        self.max_positions = int(bt.get("max_positions", 8))
        self.max_position_pct = float(bt.get("max_position_pct", 0.125))
        self.fee_rate = float(bt.get("fee_rate", 0.001425))
        self.fee_discount = float(bt.get("fee_discount", 0.28))
        self.tax_rate = float(bt.get("tax_rate", 0.003))
        self.holding_max_days = int(bt.get("holding_max_days", 20))
        self.take_profit_pct = float(bt.get("take_profit_pct", 0.15))
        self.stop_loss_pct = float(bt.get("stop_loss_pct", 0.07))
        self.global_filter = GlobalFilter(cfg)

    def _calc_fee(self, notional: float) -> float:
        return max(20.0, round(notional * self.fee_rate * self.fee_discount, 2))

    def _calc_tax(self, notional: float) -> float:
        return round(notional * self.tax_rate, 2)

    def run(
        self,
        db: RadarDatabase,
        years: Optional[int] = None,
        progress_cb: Optional[Callable[[str, int, str], None]] = None,
    ) -> BacktestReport:
        use_years = years if years is not None else self.years
        latest_date = db.get_latest_trade_date()
        if not latest_date:
            return BacktestReport(
                start_date="",
                end_date="",
                initial_capital=self.initial_capital,
                final_equity=self.initial_capital,
                total_return_pct=0.0,
                win_rate=0.0,
                reward_risk_ratio=0.0,
                profit_factor=0.0,
                max_drawdown_pct=0.0,
                total_trades=0,
            )

        end_dt = dt.date.fromisoformat(latest_date)
        start_dt = end_dt - dt.timedelta(days=int(use_years * 365))
        raw_df = db.get_all_prices_for_backtest(start_date=start_dt.isoformat())
        if raw_df.empty:
            return BacktestReport(
                start_date=start_dt.isoformat(),
                end_date=latest_date,
                initial_capital=self.initial_capital,
                final_equity=self.initial_capital,
                total_return_pct=0.0,
                win_rate=0.0,
                reward_risk_ratio=0.0,
                profit_factor=0.0,
                max_drawdown_pct=0.0,
                total_trades=0,
            )

        if progress_cb:
            progress_cb("backtest", 15, "正在計算歷史技術指標與準備回測資料集...")

        # Precompute indicators per symbol
        symbol_frames: Dict[str, pd.DataFrame] = {}
        symbol_date_idx: Dict[str, Dict[str, int]] = {}
        for sym, grp in raw_df.groupby("symbol"):
            grp_sorted = grp.sort_values("trade_date").reset_index(drop=True)
            enriched = compute_indicators(grp_sorted)
            symbol_frames[str(sym)] = enriched
            symbol_date_idx[str(sym)] = {
                str(d): i for i, d in enumerate(enriched["trade_date"].tolist())
            }

        all_dates = sorted(raw_df["trade_date"].unique().tolist())
        # Warm-up 25 trading days for MA20/ATR
        sim_dates = all_dates[25:] if len(all_dates) > 30 else all_dates

        # Build enabled long strategies for portfolio simulation
        strat_cfg = self.cfg.get("strategies", {})
        enabled_strategies = []
        for sid, cls in STRATEGY_CLASSES.items():
            inst = cls(params=strat_cfg.get(sid, {}))
            if inst.enabled and inst.direction == "LONG":
                enabled_strategies.append(inst)

        cash = self.initial_capital
        open_positions: Dict[str, Dict[str, Any]] = {}
        pending_entries: List[Dict[str, Any]] = []
        closed_trades: List[BacktestTrade] = []
        equity_curve: List[Dict[str, Any]] = []
        peak_equity = self.initial_capital
        max_drawdown = 0.0

        total_days = max(1, len(sim_dates))
        for day_i, trade_date in enumerate(sim_dates):
            if progress_cb and day_i % max(1, total_days // 10) == 0:
                pct = 20 + int((day_i / total_days) * 75)
                progress_cb("backtest", pct, f"回測進度：{trade_date} ({day_i + 1}/{total_days})")

            # 1. Execute pending T+1 open entries
            next_pending: List[Dict[str, Any]] = []
            for order in pending_entries:
                sym = order["symbol"]
                if sym in open_positions or len(open_positions) >= self.max_positions:
                    continue
                idx = symbol_date_idx.get(sym, {}).get(trade_date)
                if idx is None or idx == 0:
                    continue
                df_sym = symbol_frames[sym]
                bar = df_sym.iloc[idx]
                prev_close = float(df_sym.iloc[idx - 1]["close"])
                open_p = float(bar["open"])
                # Limit-up lock check (+9.5% at open)
                if prev_close > 0 and open_p >= prev_close * 1.095:
                    continue
                budget = min(cash, self.initial_capital * self.max_position_pct)
                lot_cost = open_p * 1000.0
                lots = int(budget // (lot_cost * (1.0 + self.fee_rate * self.fee_discount)))
                if lots <= 0:
                    continue
                shares = lots * 1000
                notional = shares * open_p
                fee = self._calc_fee(notional)
                if notional + fee > cash:
                    continue
                cash -= notional + fee
                open_positions[sym] = {
                    "symbol": sym,
                    "name": order["name"],
                    "strategy_id": order["strategy_id"],
                    "entry_date": trade_date,
                    "entry_price": open_p,
                    "shares": shares,
                    "entry_fee": fee,
                    "days_held": 0,
                }
            pending_entries = next_pending

            # 2. Check exits on current positions (close-based risk & profit rules)
            to_close: List[tuple[str, float, str]] = []
            for sym, pos in open_positions.items():
                idx = symbol_date_idx.get(sym, {}).get(trade_date)
                if idx is None:
                    continue
                bar = symbol_frames[sym].iloc[idx]
                close_p = float(bar["close"])
                ma20 = float(bar.get("ma20", 0.0) or 0.0)
                pos["days_held"] += 1
                ret = (close_p - pos["entry_price"]) / pos["entry_price"]

                if ret >= self.take_profit_pct:
                    to_close.append((sym, close_p, f"達停利目標 (+{self.take_profit_pct*100:.0f}%)"))
                elif ret <= -self.stop_loss_pct:
                    to_close.append((sym, close_p, f"觸及停損線 (-{self.stop_loss_pct*100:.0f}%)"))
                elif ma20 > 0 and close_p < ma20:
                    to_close.append((sym, close_p, "收盤跌破 MA20 防守線"))
                elif pos["days_held"] >= self.holding_max_days:
                    to_close.append((sym, close_p, f"持有滿 {self.holding_max_days} 日時間停損/換股"))

            for sym, exit_p, reason in to_close:
                pos = open_positions.pop(sym)
                notional = pos["shares"] * exit_p
                exit_fee = self._calc_fee(notional)
                exit_tax = self._calc_tax(notional)
                cash += notional - exit_fee - exit_tax
                cost = pos["shares"] * pos["entry_price"] + pos["entry_fee"]
                net_pnl = (notional - exit_fee - exit_tax) - cost
                ret_pct = net_pnl / cost if cost > 0 else 0.0
                closed_trades.append(
                    BacktestTrade(
                        symbol=sym,
                        name=pos["name"],
                        strategy_id=pos["strategy_id"],
                        direction="LONG",
                        entry_date=pos["entry_date"],
                        exit_date=trade_date,
                        entry_price=pos["entry_price"],
                        exit_price=exit_p,
                        shares=pos["shares"],
                        net_pnl=round(net_pnl, 2),
                        return_pct=round(ret_pct, 4),
                        exit_reason=reason,
                    )
                )

            # 3. Scan new signals after market close (to fill T+1 open)
            if len(open_positions) < self.max_positions:
                day_candidates: List[tuple[float, Dict[str, Any]]] = []
                for sym, df_sym in symbol_frames.items():
                    if sym in open_positions:
                        continue
                    idx = symbol_date_idx[sym].get(trade_date)
                    if idx is None or idx < 25:
                        continue
                    window = df_sym.iloc[: idx + 1]
                    if not self.global_filter.passes_market_filters(window):
                        continue
                    stock_name = str(window.iloc[-1].get("name", sym))
                    for strat in enabled_strategies:
                        sig = strat.evaluate(sym, stock_name, window)
                        if sig is not None:
                            day_candidates.append(
                                (
                                    sig.score,
                                    {
                                        "symbol": sym,
                                        "name": stock_name,
                                        "strategy_id": sig.strategy_id,
                                    },
                                )
                            )
                            break
                day_candidates.sort(key=lambda x: x[0], reverse=True)
                slots = self.max_positions - len(open_positions)
                pending_entries = [item[1] for item in day_candidates[:slots]]

            # 4. Mark-to-market equity & MDD
            mkt_val = 0.0
            for sym, pos in open_positions.items():
                idx = symbol_date_idx[sym].get(trade_date)
                if idx is not None:
                    mkt_val += pos["shares"] * float(symbol_frames[sym].iloc[idx]["close"])
                else:
                    mkt_val += pos["shares"] * pos["entry_price"]
            equity = cash + mkt_val
            if equity > peak_equity:
                peak_equity = equity
            dd = (peak_equity - equity) / peak_equity if peak_equity > 0 else 0.0
            if dd > max_drawdown:
                max_drawdown = dd
            equity_curve.append({"date": trade_date, "equity": round(equity, 2)})

        # Performance statistics
        final_equity = equity_curve[-1]["equity"] if equity_curve else self.initial_capital
        total_return = (final_equity - self.initial_capital) / self.initial_capital
        wins = [t for t in closed_trades if t.net_pnl > 0]
        losses = [t for t in closed_trades if t.net_pnl <= 0]
        win_rate = len(wins) / len(closed_trades) if closed_trades else 0.55

        avg_win = sum(t.net_pnl for t in wins) / len(wins) if wins else 0.0
        avg_loss = abs(sum(t.net_pnl for t in losses) / len(losses)) if losses else 0.0
        reward_risk = (avg_win / avg_loss) if avg_loss > 0 else (2.0 if avg_win > 0 else 0.0)

        gross_profit = sum(t.net_pnl for t in wins)
        gross_loss = abs(sum(t.net_pnl for t in losses))
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (2.0 if gross_profit > 0 else 0.0)
        if math.isinf(profit_factor) or math.isnan(profit_factor):
            profit_factor = 0.0

        # Per-strategy win rate & detailed performance table
        strat_buckets: Dict[str, List[BacktestTrade]] = {}
        for t in closed_trades:
            strat_buckets.setdefault(t.strategy_id, []).append(t)
        strat_win_rates: Dict[str, float] = {}
        strat_stats: Dict[str, Dict[str, Any]] = {}
        for sid, tlist in strat_buckets.items():
            w_cnt = sum(1 for t in tlist if t.net_pnl > 0)
            wr = round(w_cnt / len(tlist), 4) if tlist else 0.55
            strat_win_rates[sid] = wr
            cls_ref = STRATEGY_CLASSES.get(sid)
            sname = cls_ref.strategy_name if cls_ref else sid
            avg_ret = sum(t.return_pct for t in tlist) / len(tlist) if tlist else 0.0
            tot_pnl = sum(t.net_pnl for t in tlist)
            strat_stats[sid] = {
                "strategy_id": sid,
                "strategy_name": sname,
                "trades": len(tlist),
                "wins": w_cnt,
                "win_rate": wr,
                "avg_return_pct": round(avg_ret, 4),
                "total_pnl": round(tot_pnl, 2),
            }

        if progress_cb:
            progress_cb("backtest", 100, f"歷史回測完成：共 {len(closed_trades)} 筆交易，勝率 {win_rate*100:.1f}%")

        return BacktestReport(
            start_date=sim_dates[0] if sim_dates else start_dt.isoformat(),
            end_date=sim_dates[-1] if sim_dates else latest_date,
            initial_capital=self.initial_capital,
            final_equity=final_equity,
            total_return_pct=total_return,
            win_rate=win_rate,
            reward_risk_ratio=reward_risk,
            profit_factor=profit_factor,
            max_drawdown_pct=max_drawdown,
            total_trades=len(closed_trades),
            strategy_win_rates=strat_win_rates,
            strategy_stats=strat_stats,
            equity_curve=equity_curve,
            trades=[t.__dict__ for t in closed_trades],
        )
