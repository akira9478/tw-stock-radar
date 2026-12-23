"""Strategy plugin registry & multi-stage funnel runner (Market -> Preliminary -> Chip Tagging / Optional Exclusion)."""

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
    Stage 3: Chip tagging (and optional next-day exclusion) ONLY on shortlisted (< 50) symbols
    """

    def __init__(
        self,
        cfg: Dict[str, Any],
        branch_collector: Optional[BaseBranchCollector] = None,
        demo: bool = False,
    ) -> None:
        self.cfg = cfg
        self.demo = demo
        self.global_filter = GlobalFilter(cfg)
        self.branch_collector = branch_collector or build_branch_collector(cfg, demo=demo)
        self.max_branch_symbols = int(
            cfg.get("data_sources", {})
            .get("branch_collector", {})
            .get("max_symbols_to_analyze", 50)
        )
        # When False (default): screen first, then tag chips honestly without hiding real picks.
        # When True: auto-exclude picks whose real/mock next_day_trader_ratio exceeds threshold.
        self.exclude_high_next_day = bool(
            cfg.get("global_filters", {}).get("exclude_high_next_day_trader", False)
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
        """Run all enabled strategies on trade_date and apply chip tagging / optional exclusion."""
        stocks = db.get_all_stocks()
        preliminary: List[tuple[StrategySignal, Dict[str, Any]]] = []
        total_scanned = len(stocks)

        if progress_cb:
            progress_cb("strategy_scan", 10, f"開始對 {total_scanned} 檔標的執行全局濾網與多空策略初選...")

        for symbol, meta in stocks.items():
            df = db.get_symbol_history_df(symbol, end_date=trade_date, limit=120)
            if df.empty or str(df.iloc[-1]["trade_date"]) != trade_date:
                continue

            enriched = compute_indicators(df)
            if not self.global_filter.passes_market_filters(enriched):
                continue

            latest = enriched.iloc[-1]
            chip_ctx = {
                "volume": int(latest["volume"]),
                "day_trade_volume": int(latest.get("day_trade_volume", 0)),
                "foreign_net": int(latest.get("foreign_net", 0)),
                "trust_net": int(latest.get("trust_net", 0)),
                "dealer_net": int(latest.get("dealer_net", 0)),
                "short_margin_ratio": float(latest.get("short_margin_ratio", 0.0) or 0.0),
            }

            for strategy in self.strategies:
                signal = strategy.evaluate(symbol, str(meta["name"]), enriched)
                if signal is not None:
                    signal.market = str(meta.get("market", "TWSE"))
                    signal.avg_turnover_5 = float(latest.get("avg_turnover_5", 0.0) or 0.0)
                    if win_rates and strategy.strategy_id in win_rates:
                        signal.backtest_win_rate = float(win_rates[strategy.strategy_id])
                    # Attach compact last 60 trading days OHLCV for instant frontend K-line chart rendering
                    tail_df = enriched.tail(60)
                    signal.kline = [
                        [
                            str(r["trade_date"]),
                            round(float(r["open"]), 2),
                            round(float(r["high"]), 2),
                            round(float(r["low"]), 2),
                            round(float(r["close"]), 2),
                            int(r["volume"]),
                        ]
                        for _, r in tail_df.iterrows()
                    ]
                    preliminary.append((signal, chip_ctx))

        # Evaluate primary strategies before limit-up watch so limit-up warnings merge into
        # existing LONG picks instead of emitting contradictory duplicate LONG + SHORT rows.
        preliminary.sort(
            key=lambda item: (
                1 if item[0].strategy_id == "next_day_limit_up_watch" else 0,
                -item[0].score,
            )
        )
        shortlisted = preliminary[: self.max_branch_symbols]

        if progress_cb:
            progress_cb(
                "chip_filter",
                60,
                f"初選入圍 {len(shortlisted)} 檔，進行籌碼狀態檢核與標示（來源：{self.branch_collector.source_name}）...",
            )

        final_picks: List[StrategySignal] = []
        filtered_out_by_chips: List[Dict[str, Any]] = []
        seen_symbols: set[str] = set()
        picked_by_symbol: Dict[str, StrategySignal] = {}
        chip_cache: Dict[str, Any] = {}

        for signal, ctx in shortlisted:
            if signal.symbol in chip_cache:
                chip = chip_cache[signal.symbol]
            else:
                chip = self.branch_collector.analyze_chips(
                    symbol=signal.symbol,
                    trade_date=trade_date,
                    total_volume=ctx["volume"],
                    day_trade_volume=ctx["day_trade_volume"],
                    close_price=signal.close_price,
                    change_pct=signal.change_percent,
                    foreign_net=ctx["foreign_net"],
                    trust_net=ctx["trust_net"],
                    dealer_net=ctx["dealer_net"],
                    short_margin_ratio=ctx["short_margin_ratio"],
                )
                chip_cache[signal.symbol] = chip
            signal.chip_analysis = chip.to_dict()

            # Limit-up watch strategy:
            # - Without real/mock broker branch data, never emit a standalone SHORT row;
            #   if the symbol already qualified as LONG, merge a concise warning onto it.
            # - With broker branch data confirming high next-day trader concentration,
            #   merge into existing LONG pick if present, otherwise emit as SHORT alert.
            if signal.strategy_id == "next_day_limit_up_watch":
                min_nd = float(
                    self.cfg.get("strategies", {})
                    .get("next_day_limit_up_watch", {})
                    .get("min_next_day_trader_ratio", 0.18)
                )
                existing = picked_by_symbol.get(signal.symbol)
                if chip.next_day_trader_ratio is not None:
                    if chip.next_day_trader_ratio < min_nd:
                        continue
                    warn_reason = (
                        f"今日強勢漲停且分點確認隔日沖主力佔比達 {chip.next_day_trader_ratio * 100:.1f}%，"
                        "須嚴防隔日開高回落或倒貨賣壓"
                    )
                    if existing is not None:
                        if "漲停隔日沖警戒" not in existing.warnings:
                            existing.warnings.append("漲停隔日沖警戒")
                        existing.reasons.append(warn_reason)
                        continue
                    signal.reasons.append(warn_reason)
                    final_picks.append(signal)
                    seen_symbols.add(signal.symbol)
                    picked_by_symbol[signal.symbol] = signal
                else:
                    if existing is not None and existing.direction == "LONG":
                        if "漲停留意" not in existing.warnings:
                            existing.warnings.append("漲停留意")
                        existing.reasons.append(
                            f"今日強勢鎖漲停（+{signal.change_percent:.1f}%），留意隔日開高震盪（尚未接入分點）"
                        )
                continue

            # Strict one-row-per-symbol deduplication so the same ticker never shows both LONG and SHORT
            if signal.symbol in seen_symbols:
                continue

            # Standard long/short strategies:
            # Only apply automatic exclusion if (a) real/mock next_day_trader_ratio exists AND
            # (b) exclude_high_next_day is enabled (or in demo mode). Otherwise tag transparently and keep!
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

            should_exclude = (self.exclude_high_next_day or self.demo) and not signal.skip_next_day_exclusion
            if (
                should_exclude
                and chip.next_day_trader_ratio is not None
                and chip.next_day_trader_ratio > max_nd
            ):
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
            seen_symbols.add(signal.symbol)
            picked_by_symbol[signal.symbol] = signal

        if progress_cb:
            progress_cb(
                "chip_filter",
                100,
                f"漏斗篩選完成：最終入選 {len(final_picks)} 檔（籌碼剔除 {len(filtered_out_by_chips)} 檔）",
            )

        return {
            "scanned_count": total_scanned,
            "preliminary_count": len(shortlisted),
            "picks": final_picks,
            "chip_filtered_out": filtered_out_by_chips,
        }
