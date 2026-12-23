"""Base strategy interface, global liquidity/price filters, indicator builder, and market weather thermometer."""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd


@dataclass
class MarketWeather:
    """TAIEX market environment status controlling maximum allowed portfolio exposure."""

    status: str  # "BULL" | "NEUTRAL" | "BEAR"
    label: str
    allowed_exposure_pct: float
    note: str
    index_close: float = 0.0
    ma20: float = 0.0
    ma60: float = 0.0

    def to_meta_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "label": self.label,
            "allowed_exposure_pct": round(self.allowed_exposure_pct, 2),
            "note": self.note,
        }


@dataclass
class StrategySignal:
    """Standardized output signal emitted by a BaseStrategy plugin."""

    symbol: str
    name: str
    direction: str  # "LONG" | "SHORT"
    strategy_id: str
    strategy_name: str
    trade_date: str
    close_price: float
    change_percent: float
    reasons: List[str]
    reference_levels: Dict[str, float]
    score: float = 1.0
    backtest_win_rate: float = 0.55
    chip_analysis: Dict[str, Any] = field(default_factory=dict)
    kline: List[List[Any]] = field(default_factory=list)  # [[date, open, high, low, close, volume], ...]
    market: str = "TWSE"
    bucket: str = "momentum"
    bucket_label: str = "動能"
    avg_turnover_5: float = 0.0
    sort_key_display: str = ""
    decision_status: str = "ACTIONABLE"  # "ACTIONABLE" | "BLOCKED" | "ALERT_ONLY"
    decision_tags: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    skip_next_day_exclusion: bool = False  # True for strategies specifically monitoring next-day traps

    def to_pick_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "symbol": self.symbol,
            "name": self.name,
            "market": self.market,
            "direction": self.direction,
            "bucket": self.bucket,
            "bucket_label": self.bucket_label,
            "strategy_id": self.strategy_id,
            "strategy_name": self.strategy_name,
            "backtest_win_rate": round(self.backtest_win_rate, 4),
            "close_price": round(self.close_price, 2),
            "change_percent": round(self.change_percent, 2),
            "sort_key_display": self.sort_key_display,
            "decision_status": self.decision_status,
            "decision_tags": self.decision_tags,
            "reasons": self.reasons,
            "chip_analysis": self.chip_analysis,
            "reference_levels": {
                k: round(float(v), 2) for k, v in self.reference_levels.items()
            },
        }
        if self.warnings:
            payload["warnings"] = self.warnings
        if self.kline:
            payload["kline"] = self.kline
        return payload


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Compute common technical indicators without look-ahead bias."""
    out = df.copy()
    close = out["close"].astype(float)
    high = out["high"].astype(float)
    low = out["low"].astype(float)
    vol = out["volume"].astype(float)
    turnover = out["turnover"].astype(float)

    out["ma5"] = close.rolling(5, min_periods=5).mean()
    out["ma20"] = close.rolling(20, min_periods=20).mean()
    out["ma60"] = close.rolling(60, min_periods=40).mean()

    out["vol_ma5"] = vol.rolling(5, min_periods=5).mean()
    out["vol_ma20"] = vol.rolling(20, min_periods=20).mean()
    out["avg_turnover_5"] = turnover.rolling(5, min_periods=3).mean()

    out["high_20_prev"] = high.shift(1).rolling(20, min_periods=15).max()
    out["low_20_prev"] = low.shift(1).rolling(20, min_periods=15).min()

    # Bollinger Bands (20, 2)
    bb_std = close.rolling(20, min_periods=20).std(ddof=0)
    out["bb_upper"] = out["ma20"] + 2.0 * bb_std
    out["bb_lower"] = out["ma20"] - 2.0 * bb_std
    out["bb_bandwidth"] = np.where(
        out["ma20"] > 0, (out["bb_upper"] - out["bb_lower"]) / out["ma20"], np.nan
    )

    # ATR 14
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    out["atr14"] = tr.rolling(14, min_periods=10).mean()
    return out


def analyze_market_weather(
    index_df: pd.DataFrame, weather_cfg: Dict[str, Any]
) -> MarketWeather:
    """Evaluate TAIEX relative to MA20 & MA60 and return dynamic exposure cap."""
    bull_cap = float(weather_cfg.get("bull_exposure_pct", 0.80))
    neutral_cap = float(weather_cfg.get("neutral_exposure_pct", 0.50))
    bear_cap = float(weather_cfg.get("bear_exposure_pct", 0.20))

    if index_df is None or len(index_df) < 20:
        return MarketWeather(
            status="NEUTRAL",
            label="震盪整理區（資料不足預設）",
            allowed_exposure_pct=neutral_cap,
            note="加權指數歷史天數尚不足 20 日，採保守中性水位上限操作。",
        )

    df = index_df.copy()
    df["ma20"] = df["close"].rolling(20, min_periods=20).mean()
    df["ma60"] = df["close"].rolling(60, min_periods=20).mean()
    latest = df.iloc[-1]
    close_p = float(latest["close"])
    ma20 = float(latest["ma20"])
    ma60 = float(latest["ma60"]) if pd.notna(latest["ma60"]) else ma20

    if close_p > ma20 and ma20 >= ma60:
        return MarketWeather(
            status="BULL",
            label="多頭順風區",
            allowed_exposure_pct=bull_cap,
            note=f"加權指數 ({close_p:,.0f}) 站穩月線 ({ma20:,.0f}) 與季線 ({ma60:,.0f}) 之上，允許正常水位操作。",
            index_close=close_p,
            ma20=ma20,
            ma60=ma60,
        )
    if close_p < ma20 and close_p < ma60:
        return MarketWeather(
            status="BEAR",
            label="空頭逆風區",
            allowed_exposure_pct=bear_cap,
            note=f"加權指數 ({close_p:,.0f}) 跌破月線 ({ma20:,.0f}) 與季線 ({ma60:,.0f})，自動縮減持股水位上限以保護本金。",
            index_close=close_p,
            ma20=ma20,
            ma60=ma60,
        )
    return MarketWeather(
        status="NEUTRAL",
        label="震盪整理區",
        allowed_exposure_pct=neutral_cap,
        note=f"加權指數 ({close_p:,.0f}) 介於月線 ({ma20:,.0f}) 與季線 ({ma60:,.0f}) 間震盪，降低持股水位上限。",
        index_close=close_p,
        ma20=ma20,
        ma60=ma60,
    )


class GlobalFilter:
    """Global liquidity, price band, and next-day trader concentration filters."""

    def __init__(self, cfg: Dict[str, Any]) -> None:
        gf = cfg.get("global_filters", {})
        self.min_avg_turnover_twd = float(gf.get("min_avg_turnover_twd", 50_000_000))
        self.min_price = float(gf.get("min_price", 15.0))
        self.max_price = float(gf.get("max_price", 2000.0))
        self.max_next_day_trader_ratio = float(gf.get("max_next_day_trader_ratio", 0.15))

    def passes_market_filters(self, df: pd.DataFrame) -> bool:
        if df.empty or len(df) < 25:
            return False
        latest = df.iloc[-1]
        close_p = float(latest["close"])
        avg_turnover = float(latest.get("avg_turnover_5", 0.0) or 0.0)
        if not (self.min_price <= close_p <= self.max_price):
            return False
        if avg_turnover < self.min_avg_turnover_twd:
            return False
        return True

    def passes_chip_filter(self, next_day_trader_ratio: float) -> bool:
        return next_day_trader_ratio <= self.max_next_day_trader_ratio


class BaseStrategy(abc.ABC):
    """Plugin base class for all long and short strategies."""

    strategy_id: str = "base"
    strategy_name: str = "基礎策略"
    direction: str = "LONG"

    def __init__(self, params: Optional[Dict[str, Any]] = None) -> None:
        self.params = params or {}
        self.enabled = bool(self.params.get("enabled", True))

    @abc.abstractmethod
    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        """Evaluate enriched indicator DataFrame and emit StrategySignal with plain-language reasons."""
