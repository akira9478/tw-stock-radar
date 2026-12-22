"""Long-side pluggable quantitative strategies with plain-language reason generation."""

from __future__ import annotations

from typing import List, Optional

import pandas as pd

from .base import BaseStrategy, StrategySignal


class MomentumBreakoutStrategy(BaseStrategy):
    """純動能爆量突破（裸 K 突破＋量增，無落後指標）."""

    strategy_id = "momentum_breakout"
    strategy_name = "純動能爆量突破"
    direction = "LONG"

    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        lookback = int(self.params.get("lookback_high_days", 20))
        vol_mult = float(self.params.get("volume_multiplier", 1.8))
        min_chg = float(self.params.get("min_change_pct", 2.0))

        if len(df) < max(lookback + 2, 25):
            return None

        latest = df.iloc[-1]
        prev_window = df.iloc[-(lookback + 1) : -1]
        prev_high = float(prev_window["high"].max())
        close_p = float(latest["close"])
        open_p = float(latest["open"])
        vol = float(latest["volume"])
        vol_ma5 = float(latest.get("vol_ma5", 0.0) or 0.0)
        chg_pct = float(latest.get("change_pct", 0.0))

        if vol_ma5 <= 0 or prev_high <= 0:
            return None

        vol_ratio = vol / vol_ma5
        is_breakout = close_p > prev_high and close_p > open_p
        is_volume_surge = vol_ratio >= vol_mult
        is_strong_close = chg_pct >= min_chg

        if not (is_breakout and is_volume_surge and is_strong_close):
            return None

        reasons: List[str] = [
            f"收盤價 ({close_p:.1f}) 帶量突破近 {lookback} 日新高 ({prev_high:.1f})",
            f"今日成交量為 5 日均量的 {vol_ratio:.1f} 倍，動能顯著放大",
            f"單日漲幅達 +{chg_pct:.1f}% 且收實體紅 K",
        ]

        trust_streak = _count_consecutive_positive(df["trust_net"].tail(5))
        if trust_streak >= 2:
            reasons.append(f"投信連續買超 {trust_streak} 個交易日提供籌碼支撐")

        ma20 = float(latest.get("ma20", close_p * 0.95) or close_p * 0.95)
        atr = float(latest.get("atr14", close_p * 0.03) or close_p * 0.03)
        atr_risk = max(0.01, close_p - 2.0 * atr)

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="LONG",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            reference_levels={
                "breakout_level": prev_high,
                "support_ma20": ma20,
                "atr_risk_level": atr_risk,
            },
            score=round(vol_ratio + chg_pct / 5.0, 2),
        )


class TrustBuySafeStrategy(BaseStrategy):
    """投信連買避雷針（投信連買＋站穩月線，後續搭配分點濾網剔除高隔日沖佔比）."""

    strategy_id = "trust_buy_safe"
    strategy_name = "投信連買避雷針"
    direction = "LONG"

    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        min_days = int(self.params.get("consecutive_buy_days", 3))
        if len(df) < 25:
            return None

        latest = df.iloc[-1]
        close_p = float(latest["close"])
        ma20 = float(latest.get("ma20", 0.0) or 0.0)
        if ma20 <= 0 or close_p < ma20:
            return None

        streak = _count_consecutive_positive(df["trust_net"].tail(max(min_days + 2, 5)))
        if streak < min_days:
            return None

        recent_trust_sum = int(df["trust_net"].tail(streak).sum())
        chg_pct = float(latest.get("change_pct", 0.0))
        atr = float(latest.get("atr14", close_p * 0.03) or close_p * 0.03)
        prev_high = float(latest.get("high_20_prev", close_p) or close_p)

        reasons = [
            f"投信已連續買超 {streak} 個交易日（累計買超 {recent_trust_sum // 1000:,} 張）",
            f"收盤價 ({close_p:.1f}) 穩健站於 20 日月線 ({ma20:.1f}) 之上",
            "已啟用隔日沖避雷濾網，確保波段籌碼由機構主導",
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="LONG",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            reference_levels={
                "breakout_level": prev_high,
                "support_ma20": ma20,
                "atr_risk_level": max(0.01, close_p - 2.0 * atr),
            },
            score=round(float(streak) * 1.2, 2),
        )


class PullbackMAStrategy(BaseStrategy):
    """均線多頭量縮回測（MA20 > MA60 多頭排列＋量縮回測月線不破）."""

    strategy_id = "pullback_ma"
    strategy_name = "均線多頭量縮回測"
    direction = "LONG"

    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        shrink_ratio = float(self.params.get("volume_shrink_ratio", 0.85))
        tol = float(self.params.get("pullback_tolerance_pct", 0.03))
        if len(df) < 60:
            return None

        latest = df.iloc[-1]
        close_p = float(latest["close"])
        low_p = float(latest["low"])
        ma20 = float(latest.get("ma20", 0.0) or 0.0)
        ma60 = float(latest.get("ma60", 0.0) or 0.0)
        vol = float(latest["volume"])
        vol_ma20 = float(latest.get("vol_ma20", 0.0) or 0.0)

        if ma20 <= 0 or ma60 <= 0 or vol_ma20 <= 0:
            return None

        bullish_alignment = ma20 > ma60 and close_p >= ma20 * (1.0 - 0.005)
        near_ma20 = abs(close_p - ma20) / ma20 <= tol or (low_p <= ma20 * (1.0 + tol) and close_p >= ma20)
        vol_ratio = vol / vol_ma20
        is_shrinking = vol_ratio <= shrink_ratio

        if not (bullish_alignment and near_ma20 and is_shrinking):
            return None

        chg_pct = float(latest.get("change_pct", 0.0))
        atr = float(latest.get("atr14", close_p * 0.03) or close_p * 0.03)
        prev_high = float(latest.get("high_20_prev", close_p * 1.04) or close_p * 1.04)

        reasons = [
            f"月線 ({ma20:.1f}) 高於季線 ({ma60:.1f})，維持中長線多頭排列",
            f"股價回測月線支撐 ({ma20:.1f}) 附近獲守，乖離風險低",
            f"今日量能萎縮至 20 日均量的 {vol_ratio * 100:.0f}%，籌碼浮額清洗良好",
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="LONG",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            reference_levels={
                "breakout_level": prev_high,
                "support_ma20": ma20,
                "atr_risk_level": max(0.01, min(ma20 * 0.97, close_p - 2.0 * atr)),
            },
            score=round(2.0 - vol_ratio, 2),
        )


class BollingerSqueezeStrategy(BaseStrategy):
    """布林通道壓縮突破（前期窄幅整理＋帶量突破布林上軌）."""

    strategy_id = "bollinger_squeeze"
    strategy_name = "布林通道壓縮突破"
    direction = "LONG"

    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        max_bw = float(self.params.get("max_bandwidth", 0.12))
        vol_mult = float(self.params.get("volume_multiplier", 1.5))
        if len(df) < 30:
            return None

        latest = df.iloc[-1]
        prev = df.iloc[-2]
        prev_bw = float(prev.get("bb_bandwidth", 1.0) or 1.0)
        bb_upper = float(latest.get("bb_upper", 0.0) or 0.0)
        close_p = float(latest["close"])
        vol = float(latest["volume"])
        vol_ma5 = float(latest.get("vol_ma5", 0.0) or 0.0)

        if bb_upper <= 0 or vol_ma5 <= 0:
            return None

        vol_ratio = vol / vol_ma5
        was_squeezed = prev_bw <= max_bw
        broke_upper = close_p > bb_upper and float(prev["close"]) <= float(prev.get("bb_upper", close_p))

        if not (was_squeezed and broke_upper and vol_ratio >= vol_mult):
            return None

        ma20 = float(latest.get("ma20", close_p * 0.96) or close_p * 0.96)
        atr = float(latest.get("atr14", close_p * 0.03) or close_p * 0.03)
        chg_pct = float(latest.get("change_pct", 0.0))

        reasons = [
            f"前期布林通道帶寬壓縮至 {prev_bw * 100:.1f}%，完成能量蓄勢整理",
            f"今日收盤價 ({close_p:.1f}) 正式突破布林上軌 ({bb_upper:.1f})",
            f"突破成交量放大至 5 日均量的 {vol_ratio:.1f} 倍",
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="LONG",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            reference_levels={
                "breakout_level": bb_upper,
                "support_ma20": ma20,
                "atr_risk_level": max(0.01, close_p - 2.0 * atr),
            },
            score=round(vol_ratio + (max_bw - prev_bw) * 10.0, 2),
        )


def _count_consecutive_positive(series: pd.Series) -> int:
    count = 0
    for val in reversed(series.tolist()):
        if float(val) > 0:
            count += 1
        else:
            break
    return count
