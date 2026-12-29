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
    strategy_category: str = "技術指標"
    trigger_rules: List[Dict[str, str]] = field(default_factory=list)
    matched_strategies: List[Dict[str, Any]] = field(default_factory=list)
    technical_snapshot: Dict[str, Any] = field(default_factory=dict)
    score: float = 1.0
    backtest_win_rate: float = 0.55
    chip_analysis: Dict[str, Any] = field(default_factory=dict)
    kline: List[List[Any]] = field(default_factory=list)  # [[date, open, high, low, close, volume], ...]
    market: str = "TWSE"
    industry_name: str = ""
    theme_names: List[str] = field(default_factory=list)
    bucket: str = "momentum"
    bucket_label: str = "動能"
    avg_turnover_5: float = 0.0
    sort_key_display: str = ""
    decision_status: str = "ACTIONABLE"  # "ACTIONABLE" | "BLOCKED" | "ALERT_ONLY"
    decision_tags: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    skip_next_day_exclusion: bool = False  # True for strategies specifically monitoring next-day traps

    def to_pick_dict(self) -> Dict[str, Any]:
        matched = self.matched_strategies or [
            {
                "strategy_id": self.strategy_id,
                "strategy_name": self.strategy_name,
                "category": self.strategy_category,
                "score": round(float(self.score), 2),
            }
        ]
        payload: Dict[str, Any] = {
            "symbol": self.symbol,
            "name": self.name,
            "market": self.market,
            "direction": self.direction,
            "bucket": self.bucket,
            "bucket_label": self.bucket_label,
            "strategy_id": self.strategy_id,
            "strategy_name": self.strategy_name,
            "strategy_category": self.strategy_category,
            "matched_count": len(matched),
            "matched_strategies": matched,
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
        if self.industry_name:
            payload["industry_name"] = self.industry_name
        if self.theme_names:
            payload["theme_names"] = self.theme_names
        if self.trigger_rules:
            payload["trigger_rules"] = self.trigger_rules
        if self.technical_snapshot:
            payload["technical_snapshot"] = self.technical_snapshot
        if self.warnings:
            payload["warnings"] = self.warnings
        if self.kline:
            payload["kline"] = self.kline
        return payload


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Compute common pure price-volume technical indicators without look-ahead bias."""
    out = df.copy()
    close = out["close"].astype(float)
    high = out["high"].astype(float)
    low = out["low"].astype(float)
    vol = out["volume"].astype(float)
    turnover = out["turnover"].astype(float)

    out["ma5"] = close.rolling(5, min_periods=5).mean()
    out["ma10"] = close.rolling(10, min_periods=8).mean()
    out["ma20"] = close.rolling(20, min_periods=20).mean()
    out["ma60"] = close.rolling(60, min_periods=40).mean()

    out["ma20_slope5"] = np.where(
        out["ma20"].shift(5) > 0,
        (out["ma20"] - out["ma20"].shift(5)) / out["ma20"].shift(5),
        np.nan,
    )
    out["ma_bias20_pct"] = np.where(
        out["ma20"] > 0, (close - out["ma20"]) / out["ma20"], np.nan
    )
    ma_stack = pd.concat([out["ma5"], out["ma10"], out["ma20"], out["ma60"]], axis=1)
    ma_min = ma_stack.min(axis=1)
    ma_max = ma_stack.max(axis=1)
    out["ma_spread_pct"] = np.where(ma_min > 0, (ma_max - ma_min) / ma_min, np.nan)

    out["vol_ma5"] = vol.rolling(5, min_periods=5).mean()
    out["vol_ma20"] = vol.rolling(20, min_periods=20).mean()
    out["vol_ratio_5"] = np.where(out["vol_ma5"] > 0, vol / out["vol_ma5"], np.nan)
    out["vol_ratio_20"] = np.where(out["vol_ma20"] > 0, vol / out["vol_ma20"], np.nan)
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

    # RSI 14 (Wilder smoothing)
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    rs = np.where(avg_loss > 0, avg_gain / avg_loss, np.nan)
    out["rsi14"] = np.where(avg_loss == 0, 100.0, 100.0 - (100.0 / (1.0 + rs)))

    # MACD (12, 26, 9)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    out["macd_dif"] = ema12 - ema26
    out["macd_dea"] = out["macd_dif"].ewm(span=9, adjust=False).mean()
    out["macd_hist"] = out["macd_dif"] - out["macd_dea"]

    # Classic Taiwan Stochastic KD (9, 3, 3)
    low9 = low.rolling(9, min_periods=9).min()
    high9 = high.rolling(9, min_periods=9).max()
    rsv_series = np.where(high9 > low9, (close - low9) / (high9 - low9) * 100.0, 50.0)
    k_vals = np.full(len(out), np.nan, dtype=float)
    d_vals = np.full(len(out), np.nan, dtype=float)
    k_cur = 50.0
    d_cur = 50.0
    for i in range(len(out)):
        rsv_i = rsv_series[i]
        if np.isnan(rsv_i):
            continue
        k_cur = (2.0 / 3.0) * k_cur + (1.0 / 3.0) * float(rsv_i)
        d_cur = (2.0 / 3.0) * d_cur + (1.0 / 3.0) * k_cur
        k_vals[i] = k_cur
        d_vals[i] = d_cur
    out["kd_k"] = k_vals
    out["kd_d"] = d_vals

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


def detect_candle_pattern(df: pd.DataFrame) -> tuple[str, str]:
    """Detect classic single/two-bar candlestick pattern from pure OHLC data."""
    if df is None or len(df) < 2:
        return "一般 K 棒", ""

    cur = df.iloc[-1]
    prev = df.iloc[-2]
    o, h, l, c = float(cur["open"]), float(cur["high"]), float(cur["low"]), float(cur["close"])
    po, ph, pl, pc = float(prev["open"]), float(prev["high"]), float(prev["low"]), float(prev["close"])
    rng = max(h - l, 1e-6)
    body = abs(c - o)
    upper_wick = h - max(o, c)
    lower_wick = min(o, c) - l
    chg_pct = float(cur.get("change_pct", 0.0) or 0.0)

    # Gap up / Gap down (unfilled)
    if l > ph * 1.003 and c >= o:
        return "向上跳空缺口", f"開盤跳空且盤中最低 ({l:.1f}) 未回補昨日高點 ({ph:.1f})，買盤表態積極"
    if h < pl * 0.997 and c <= o:
        return "向下跳空缺口", f"向下跳空且盤中反彈 ({h:.1f}) 未回補昨日低點 ({pl:.1f})，賣壓沉重"

    # Bullish / Bearish engulfing
    if pc < po and c > o and o <= pc * 1.003 and c >= po * 0.997 and body > abs(pc - po):
        return "多頭吞噬", "今日紅 K 實體完整包覆前一日黑 K，短線多方反攻明確"
    if pc > po and c < o and o >= pc * 0.997 and c <= po * 1.003 and body > abs(pc - po):
        return "空頭吞噬", "今日黑 K 實體完整吞噬前一日紅 K，高檔獲利了結賣壓湧現"

    # Long lower shadow (Hammer) / Long upper shadow (Shooting Star)
    if lower_wick >= rng * 0.50 and body <= rng * 0.35 and upper_wick <= rng * 0.20:
        return "長下影線止跌", "盤中下探獲強勁低接買盤拉回，下影線佔全天振幅逾半"
    if upper_wick >= rng * 0.50 and body <= rng * 0.35 and lower_wick <= rng * 0.20:
        return "長上影線遇壓", "盤中衝高遇明顯獲利賣壓壓回，上影線佔全天振幅逾半"

    # Strong marubozu-like red/black bar
    if c > o and body >= rng * 0.65 and chg_pct >= 3.0:
        return "實體長紅", f"收盤貼近當日最高點（漲幅 +{chg_pct:.1f}%），買盤力道貫穿全日"
    if c < o and body >= rng * 0.65 and chg_pct <= -3.0:
        return "實體長黑", f"收盤貼近當日最低點（跌幅 {chg_pct:.1f}%），空方主導尾盤"

    if c > o:
        return "紅 K", ""
    if c < o:
        return "黑 K", ""
    return "十字線", "多空力道拉鋸，開盤與收盤價接近"


def build_technical_snapshot(df: pd.DataFrame) -> Dict[str, Any]:
    """Build pure price-volume technical summary for transparent dashboard display."""
    if df is None or len(df) < 2:
        return {}

    latest = df.iloc[-1]
    prev = df.iloc[-2]
    close_p = float(latest["close"])
    ma5 = float(latest["ma5"]) if pd.notna(latest.get("ma5")) else None
    ma10 = float(latest["ma10"]) if pd.notna(latest.get("ma10")) else None
    ma20 = float(latest["ma20"]) if pd.notna(latest.get("ma20")) else None
    ma60 = float(latest["ma60"]) if pd.notna(latest.get("ma60")) else None
    spread = float(latest["ma_spread_pct"]) if pd.notna(latest.get("ma_spread_pct")) else None
    bias20 = float(latest["ma_bias20_pct"]) * 100.0 if pd.notna(latest.get("ma_bias20_pct")) else None
    vol_r5 = float(latest["vol_ratio_5"]) if pd.notna(latest.get("vol_ratio_5")) else None
    rsi14 = float(latest["rsi14"]) if pd.notna(latest.get("rsi14")) else None
    kd_k = float(latest["kd_k"]) if pd.notna(latest.get("kd_k")) else None
    kd_d = float(latest["kd_d"]) if pd.notna(latest.get("kd_d")) else None
    prev_k = float(prev["kd_k"]) if pd.notna(prev.get("kd_k")) else None
    prev_d = float(prev["kd_d"]) if pd.notna(prev.get("kd_d")) else None
    dif = float(latest["macd_dif"]) if pd.notna(latest.get("macd_dif")) else None
    dea = float(latest["macd_dea"]) if pd.notna(latest.get("macd_dea")) else None
    hist = float(latest["macd_hist"]) if pd.notna(latest.get("macd_hist")) else None
    prev_hist = float(prev["macd_hist"]) if pd.notna(prev.get("macd_hist")) else None
    high20 = float(latest["high_20_prev"]) if pd.notna(latest.get("high_20_prev")) else None

    # MA alignment label
    if spread is not None and spread <= 0.05:
        ma_align = "均線糾結"
    elif ma5 and ma20 and ma60 and close_p > ma5 > ma20 > ma60:
        ma_align = "多頭排列"
    elif ma5 and ma20 and ma60 and close_p < ma5 < ma20 < ma60:
        ma_align = "空頭排列"
    elif ma20 and ma60 and ma20 > ma60:
        ma_align = "偏多整理"
    elif ma20 and ma60 and ma20 < ma60:
        ma_align = "偏空整理"
    else:
        ma_align = "區間震盪"

    # KD status
    kd_status = "中性"
    if kd_k is not None and kd_d is not None:
        if prev_k is not None and prev_d is not None and prev_k <= prev_d and kd_k > kd_d:
            kd_status = "低檔金叉" if kd_k < 50 else "黃金交叉"
        elif prev_k is not None and prev_d is not None and prev_k >= prev_d and kd_k < kd_d:
            kd_status = "高檔死叉" if kd_k > 65 else "死亡交叉"
        elif kd_k >= 80:
            kd_status = "高檔鈍化"
        elif kd_k <= 20:
            kd_status = "低檔超賣"
        elif kd_k > kd_d:
            kd_status = "多方上揚"
        else:
            kd_status = "空方下彎"

    # MACD status
    macd_status = "中性"
    if dif is not None and dea is not None and hist is not None:
        if prev_hist is not None and prev_hist <= 0 and hist > 0:
            macd_status = "零軸上金叉" if dif >= 0 else "柱狀翻紅"
        elif prev_hist is not None and prev_hist >= 0 and hist < 0:
            macd_status = "零軸下死叉" if dif <= 0 else "柱狀翻黑"
        elif hist > 0:
            macd_status = "零軸上紅柱" if dif >= 0 else "低檔紅柱"
        else:
            macd_status = "零軸下綠柱" if dif <= 0 else "高檔綠柱"

    candle_label, candle_note = detect_candle_pattern(df)
    dist_high20 = round(((close_p - high20) / high20) * 100.0, 1) if (high20 and high20 > 0) else None

    return {
        "ma_alignment": ma_align,
        "bias_ma20_pct": round(bias20, 1) if bias20 is not None else None,
        "vol_ratio_5": round(vol_r5, 2) if vol_r5 is not None else None,
        "rsi14": round(rsi14, 1) if rsi14 is not None else None,
        "kd_k": round(kd_k, 1) if kd_k is not None else None,
        "kd_d": round(kd_d, 1) if kd_d is not None else None,
        "kd_status": kd_status,
        "macd_status": macd_status,
        "candle_pattern": candle_label,
        "candle_note": candle_note,
        "dist_20d_high_pct": dist_high20,
    }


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
        self.min_avg_turnover_twd = float(gf.get("min_avg_turnover_twd", 200_000_000))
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
    strategy_category: str = "技術指標"
    direction: str = "LONG"

    def __init__(self, params: Optional[Dict[str, Any]] = None) -> None:
        self.params = params or {}
        self.enabled = bool(self.params.get("enabled", True))

    @abc.abstractmethod
    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        """Evaluate enriched indicator DataFrame and emit StrategySignal with plain-language reasons."""
