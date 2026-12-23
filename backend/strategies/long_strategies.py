"""Long-side pluggable quantitative strategies with structured trigger rules & plain-language reasons."""

from __future__ import annotations

from typing import List, Optional

import pandas as pd

from .base import BaseStrategy, StrategySignal


class MomentumBreakoutStrategy(BaseStrategy):
    """純動能爆量突破（裸 K 突破＋量增，無落後指標）."""

    strategy_id = "momentum_breakout"
    strategy_name = "純動能爆量突破"
    strategy_category = "價量突破"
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

        trigger_rules = [
            {"label": f"收盤突破近 {lookback} 日高", "actual": f"{close_p:.2f}", "threshold": f"> {prev_high:.2f} 且收紅 K"},
            {"label": "成交量放大倍數", "actual": f"{vol_ratio:.2f}x", "threshold": f">= {vol_mult:.1f}x（5日均量）"},
            {"label": "當日漲幅強度", "actual": f"+{chg_pct:.2f}%", "threshold": f">= +{min_chg:.1f}%"},
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="LONG",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            strategy_category=self.strategy_category,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            trigger_rules=trigger_rules,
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
    strategy_category = "法人籌碼"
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
            "投信連續認養且位階站穩月線，屬法人偏多波段結構",
        ]

        trigger_rules = [
            {"label": "投信連續買超天數", "actual": f"{streak} 日（+{recent_trust_sum // 1000:,} 張）", "threshold": f">= {min_days} 日"},
            {"label": "收盤相對月線位階", "actual": f"{close_p:.2f}", "threshold": f">= MA20 ({ma20:.2f})"},
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="LONG",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            strategy_category=self.strategy_category,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            trigger_rules=trigger_rules,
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
    strategy_category = "均線趨勢"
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
        dist_ma20_pct = ((close_p - ma20) / ma20) * 100.0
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
            f"股價回測月線支撐 ({ma20:.1f}) 附近獲守（乖離 {dist_ma20_pct:+.1f}%），追高風險低",
            f"今日量能萎縮至 20 日均量的 {vol_ratio * 100:.0f}%，籌碼浮額清洗良好",
        ]

        trigger_rules = [
            {"label": "中長線均線多頭", "actual": f"MA20 {ma20:.1f} > MA60 {ma60:.1f}", "threshold": "MA20 > MA60 且守月線"},
            {"label": "貼近月線回測區間", "actual": f"乖離 {dist_ma20_pct:+.1f}%（低 {low_p:.1f}）", "threshold": f"月線 ±{tol * 100:.0f}% 內"},
            {"label": "回檔量縮清洗", "actual": f"{vol_ratio * 100:.0f}%", "threshold": f"<= {shrink_ratio * 100:.0f}%（20日均量）"},
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="LONG",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            strategy_category=self.strategy_category,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            trigger_rules=trigger_rules,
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
    strategy_category = "波動突破"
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

        trigger_rules = [
            {"label": "前期布林帶寬壓縮", "actual": f"{prev_bw * 100:.1f}%", "threshold": f"<= {max_bw * 100:.0f}%"},
            {"label": "收盤首次突破上軌", "actual": f"{close_p:.2f}", "threshold": f"> 上軌 {bb_upper:.2f}"},
            {"label": "帶量確認", "actual": f"{vol_ratio:.2f}x", "threshold": f">= {vol_mult:.1f}x（5日均量）"},
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="LONG",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            strategy_category=self.strategy_category,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            trigger_rules=trigger_rules,
            reference_levels={
                "breakout_level": bb_upper,
                "support_ma20": ma20,
                "atr_risk_level": max(0.01, close_p - 2.0 * atr),
            },
            score=round(vol_ratio + (max_bw - prev_bw) * 10.0, 2),
        )


class MAConvergenceBreakoutStrategy(BaseStrategy):
    """均線糾結帶量起漲（純價量：MA5/10/20/60 糾結壓縮後首根帶量紅 K 向上發散）."""

    strategy_id = "ma_convergence_breakout"
    strategy_name = "均線糾結帶量起漲"
    strategy_category = "均線糾結"
    direction = "LONG"

    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        max_spread = float(self.params.get("max_ma_spread_pct", 0.06))
        vol_mult = float(self.params.get("volume_multiplier", 1.5))
        min_chg = float(self.params.get("min_change_pct", 1.8))
        if len(df) < 60:
            return None

        latest = df.iloc[-1]
        prev = df.iloc[-2]
        prev_spread = float(prev.get("ma_spread_pct", 1.0) if pd.notna(prev.get("ma_spread_pct")) else 1.0)
        ma5 = float(latest.get("ma5", 0.0) or 0.0)
        ma10 = float(latest.get("ma10", 0.0) or 0.0)
        ma20 = float(latest.get("ma20", 0.0) or 0.0)
        ma60 = float(latest.get("ma60", 0.0) or 0.0)
        vol = float(latest["volume"])
        vol_ma5 = float(latest.get("vol_ma5", 0.0) or 0.0)

        if min(ma5, ma10, ma20, ma60, vol_ma5) <= 0:
            return None

        close_p = float(latest["close"])
        open_p = float(latest["open"])
        chg_pct = float(latest.get("change_pct", 0.0))
        vol_ratio = vol / vol_ma5
        top_ma = max(ma5, ma10, ma20, ma60)
        prev_top_ma = max(
            float(prev.get("ma5", 0.0) or 0.0),
            float(prev.get("ma10", 0.0) or 0.0),
            float(prev.get("ma20", 0.0) or 0.0),
            float(prev.get("ma60", 0.0) or 0.0),
        )

        is_tangled = prev_spread <= max_spread
        broke_all_ma = close_p > top_ma and close_p > open_p and float(prev["close"]) <= prev_top_ma * 1.01
        if not (is_tangled and broke_all_ma and vol_ratio >= vol_mult and chg_pct >= min_chg):
            return None

        atr = float(latest.get("atr14", close_p * 0.03) or close_p * 0.03)
        reasons = [
            f"MA5/10/20/60 四條均線高度糾結（發散寬度僅 {prev_spread * 100:.1f}%），長短期成本趨於一致",
            f"今日收盤 ({close_p:.1f}) 以紅 K 一舉站上所有均線壓力 ({top_ma:.1f})，表態向上發散",
            f"成交量放大至 5 日均量的 {vol_ratio:.1f} 倍，起漲動能明確",
        ]
        trigger_rules = [
            {"label": "四線糾結寬度", "actual": f"{prev_spread * 100:.1f}%", "threshold": f"<= {max_spread * 100:.0f}%"},
            {"label": "站上所有均線", "actual": f"{close_p:.2f}", "threshold": f"> 均線上緣 {top_ma:.2f}"},
            {"label": "放量起漲確認", "actual": f"{vol_ratio:.2f}x（+{chg_pct:.1f}%）", "threshold": f">= {vol_mult:.1f}x 且 >= +{min_chg:.1f}%"},
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="LONG",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            strategy_category=self.strategy_category,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            trigger_rules=trigger_rules,
            reference_levels={
                "breakout_level": top_ma,
                "support_ma20": ma20,
                "atr_risk_level": max(0.01, min(ma20 * 0.97, close_p - 2.0 * atr)),
            },
            score=round(vol_ratio + (max_spread - prev_spread) * 20.0 + chg_pct / 6.0, 2),
        )


class MacdKdTurnLongStrategy(BaseStrategy):
    """MACD＋KD 同步轉強（純價量動能指標共振：MACD 柱翻紅＋KD 金叉/上揚且站上月線）."""

    strategy_id = "macd_kd_turn_long"
    strategy_name = "MACD＋KD 同步轉強"
    strategy_category = "指標共振"
    direction = "LONG"

    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        max_k = float(self.params.get("max_k_value", 75.0))
        vol_mult = float(self.params.get("volume_multiplier", 1.1))
        if len(df) < 35:
            return None

        latest = df.iloc[-1]
        prev = df.iloc[-2]
        if any(
            pd.isna(latest.get(col)) or pd.isna(prev.get(col))
            for col in ("macd_hist", "macd_dif", "kd_k", "kd_d", "ma20", "vol_ma5")
        ):
            return None

        close_p = float(latest["close"])
        ma20 = float(latest["ma20"])
        hist = float(latest["macd_hist"])
        prev_hist = float(prev["macd_hist"])
        dif = float(latest["macd_dif"])
        kd_k = float(latest["kd_k"])
        kd_d = float(latest["kd_d"])
        prev_k = float(prev["kd_k"])
        prev_d = float(prev["kd_d"])
        vol_ma5 = float(latest["vol_ma5"])
        if ma20 <= 0 or vol_ma5 <= 0:
            return None

        vol_ratio = float(latest["volume"]) / vol_ma5
        macd_flip = prev_hist <= 0 and hist > 0
        kd_cross = prev_k <= prev_d and kd_k > kd_d
        # Either fresh MACD flip with KD rising, or fresh KD golden cross with MACD already positive
        macd_kd_sync = (macd_flip and kd_k > kd_d) or (kd_cross and hist > 0 and hist > prev_hist)

        if not (macd_kd_sync and kd_k <= max_k and close_p >= ma20 and vol_ratio >= vol_mult):
            return None

        chg_pct = float(latest.get("change_pct", 0.0))
        atr = float(latest.get("atr14", close_p * 0.03) or close_p * 0.03)
        prev_high = float(latest.get("high_20_prev", close_p * 1.03) or close_p * 1.03)

        macd_desc = "MACD 柱狀體由負翻正（黃金交叉）" if macd_flip else "MACD 紅柱持續擴大"
        kd_desc = f"KD 黃金交叉（K={kd_k:.1f} 穿過 D={kd_d:.1f}）" if kd_cross else f"KD 多頭上揚（K={kd_k:.1f} > D={kd_d:.1f}）"
        reasons = [
            f"{macd_desc}，中短線動能翻多（DIF={dif:.2f}）",
            f"{kd_desc}，尚未進入高檔過熱區",
            f"股價 ({close_p:.1f}) 站穩月線 ({ma20:.1f}) 之上且量能溫和放大至 5 日均量 {vol_ratio:.1f} 倍",
        ]
        trigger_rules = [
            {"label": "MACD 動能翻多", "actual": f"柱狀 {prev_hist:+.2f} ➔ {hist:+.2f}", "threshold": "翻紅或紅柱擴大"},
            {"label": "KD 指標共振", "actual": f"K={kd_k:.1f} / D={kd_d:.1f}", "threshold": f"K > D 且 K <= {max_k:.0f}"},
            {"label": "站穩月線與量能", "actual": f"{close_p:.2f}（{vol_ratio:.2f}x）", "threshold": f">= MA20 ({ma20:.2f}) 且 >= {vol_mult:.1f}x"},
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="LONG",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            strategy_category=self.strategy_category,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            trigger_rules=trigger_rules,
            reference_levels={
                "breakout_level": prev_high,
                "support_ma20": ma20,
                "atr_risk_level": max(0.01, min(ma20 * 0.97, close_p - 2.0 * atr)),
            },
            score=round(1.4 + vol_ratio * 0.5 + (0.6 if (macd_flip and kd_cross) else 0.0), 2),
        )


def _count_consecutive_positive(series: pd.Series) -> int:
    count = 0
    for val in reversed(series.tolist()):
        if float(val) > 0:
            count += 1
        else:
            break
    return count
