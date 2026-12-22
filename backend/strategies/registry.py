"""Strategy plugin registry & multi-stage funnel runner (Market -> Preliminary -> Broker Branch Chip Filter)."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Type

from collectors.branch_collector import BaseBranchCollector, build_branch_collector
from database import RadarDatabase
from .base import BaseStrategy, GlobalFilter, StrategySignal, compute_indicators
from .long_strategies import (
    BollingerSqueezeStrategy,
    MomentumBreakoutStrategy,
    PullbackMAStrategy,
    TrustBuySafeStrategy,
)
from .short_strategies import BreakdownVolumeStrategy, NextDayLimitUpWatchStrategy

logger = logging.getLogger(__name__)

STRATEGY_CLASSES: Dict[str, Type[BaseStrategy]] = {
    "momentum_breakout": MomentumBreakoutStrategy,
    "trust_buy_safe": TrustBuySafeStrategy,
    "pullback_ma": PullbackMAStrategy,
    "bollinger_squeeze": BollingerSqueezeStrategy,
    "breakdown_volume": BreakdownVolumeStrategy,
    "next_day_limit_up_watch": NextDayLimitUpWatchStrategy,
}


class StrategyRunner:
    """Executes the funnel:
    Stage 1: Global liquidity & price filters across market universe
    Stage 2: Pluggable long/short strategy preliminary screening
    Stage 3: Broker branch chip analysis ONLY on shortlisted (< 50) symbols
    """

    def __init__(
        self,
        cfg: Dict[str, Any],
        branch_collector: Optional[BaseBranchCollector] = None,
    ) -> None:
        self.cfg = cfg
        self.global_filter = GlobalFilter(cfg)
        self.branch_collector = branch_collector or build_branch_collector(cfg)
        self.max_branch_symbols = int(
            cfg.get("data_sources", {})
            .get("branch_collector", {})
            .get("max_symbols_to_analyze", 50)
        )
        self.strategies: List[BaseStrategy] = self._load_enabled_strategies()

    def _load_enabled_strategies(self) -> List[BaseStrategy]:
        strat_cfg = self.cfg.get("strategies", {})
        enabled: List[BaseStrategy] = []
        for sid, cls in STRATEGY_CLASSES.items():
            params = strat_cfg.get(sid, {})
            instance = cls(params=params)
            if instance.enabled:
                enabled.append(instance)
        return enabled

    def run_for_date(
        self,
        db: RadarDatabase,
        trade_date: str,
        win_rates: Optional[Dict[str, float]] = None,
        progress_cb: Optional[Callable[[str, int, str], None]] = None,
    ) -> Dict[str, Any]:
        """Run all enabled strategies on trade_date and apply broker branch chip funnel."""
        stocks = db.get_all_stocks()
        preliminary: List[tuple[StrategySignal, int, int]] = []
        total_scanned = len(stocks)

        if progress_cb:
            progress_cb("strategy_scan", 10, f"開始對 {total_scanned} 檔標的執行全局濾網與多空策略初選...")

        for idx, (symbol, meta) in enumerate(stocks.items(), start=1):
            df = db.get_symbol_history_df(symbol, end_date=trade_date, limit=120)
            if df.empty or str(df.iloc[-1]["trade_date"]) != trade_date:
                continue

            enriched = compute_indicators(df)
            if not self.global_filter.passes_market_filters(enriched):
                continue

            latest = enriched.iloc[-1]
            vol = int(latest["volume"])
            dt_vol = int(latest.get("day_trade_volume", 0))

            for strategy in self.strategies:
                signal = strategy.evaluate(symbol, str(meta["name"]), enriched)
                if signal is not None:
                    if win_rates and strategy.strategy_id in win_rates:
                        signal.backtest_win_rate = float(win_rates[strategy.strategy_id])
                    preliminary.append((signal, vol, dt_vol))

        # Sort preliminary hits by score descending and cap branch queries to < 50 symbols
        preliminary.sort(key=lambda item: item[0].score, reverse=True)
        shortlisted = preliminary[: self.max_branch_symbols]

        if progress_cb:
            progress_cb(
                "chip_filter",
                60,
                f"初選入圍 {len(shortlisted)} 檔，啟動局部券商分點隔日沖籌碼過濾...",
            )

        final_picks: List[StrategySignal] = []
        filtered_out_by_chips: List[Dict[str, Any]] = []
        seen_symbol_dir: set[tuple[str, str]] = set()

        for signal, vol, dt_vol in shortlisted:
            # Keep strongest strategy per (symbol, direction)
            key = (signal.symbol, signal.direction)
            if key in seen_symbol_dir:
                continue

            chip = self.branch_collector.analyze_chips(
                symbol=signal.symbol,
                trade_date=trade_date,
                total_volume=vol,
                day_trade_volume=dt_vol,
                close_price=signal.close_price,
                change_pct=signal.change_percent,
            )
            signal.chip_analysis = chip.to_dict()

            # Special rule for NextDayLimitUpWatchStrategy: only keep if next-day ratio IS high!
            if signal.strategy_id == "next_day_limit_up_watch":
                min_nd = float(
                    self.cfg.get("strategies", {})
                    .get("next_day_limit_up_watch", {})
                    .get("min_next_day_trader_ratio", 0.18)
                )
                if chip.next_day_trader_ratio < min_nd:
                    continue
                signal.reasons.append(
                    f"分點監控確認隔日沖主力佔比達 {chip.next_day_trader_ratio * 100:.1f}%，隔日開高回落機率升高"
                )
                final_picks.append(signal)
                seen_symbol_dir.add(key)
                continue

            # Standard long/short strategies: exclude high next-day trader concentration
            max_nd = self.global_filter.max_next_day_trader_ratio
            if signal.strategy_id == "trust_buy_safe":
                max_nd = min(
                    max_nd,
                    float(
                        self.cfg.get("strategies", {})
                        .get("trust_buy_safe", {})
                        .get("max_next_day_trader_ratio", 0.12)
                    ),
                )

            if not signal.skip_next_day_exclusion and chip.next_day_trader_ratio > max_nd:
                filtered_out_by_chips.append(
                    {
                        "symbol": signal.symbol,
                        "name": signal.name,
                        "strategy_name": signal.strategy_name,
                        "reason": (
                            f"隔日沖分點佔比 {chip.next_day_trader_ratio * 100:.1f}% "
                            f"超過安全上限 ({max_nd * 100:.0f}%)，已自動剔除避雷"
                        ),
                    }
                )
                continue

            final_picks.append(signal)
            seen_symbol_dir.add(key)

        if progress_cb:
            progress_cb(
                "chip_filter",
                100,
                f"漏斗篩選完成：最終入選 {len(final_picks)} 檔（分點剔除 {len(filtered_out_by_chips)} 檔）",
            )

        return {
            "scanned_count": total_scanned,
            "preliminary_count": len(shortlisted),
            "picks": final_picks,
            "chip_filtered_out": filtered_out_by_chips,
        }
