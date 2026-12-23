"""Short-side pluggable pure price-volume strategies with Taiwan short-sell restriction & squeeze filters."""

from __future__ import annotations

from typing import Optional

import pandas as pd

from .base import BaseStrategy, StrategySignal


def _passes_short_safety(latest: pd.Series, max_sm_ratio: float) -> tuple[bool, float]:
    if int(latest.get("short_sell_banned", 0)) == 1:
        return False, 0.0
    if int(latest.get("borrow_suspended", 0)) == 1:
        return False, 0.0
    sm = float(latest.get("short_margin_ratio", 0.0) or 0.0)
    if sm > max_sm_ratio:
        return False, sm
    return True, sm


class BreakdownVolumeStrategy(BaseStrategy):
    """帶量跌破月/季線（純價量＋禁空停券與券資比防呆）."""

    strategy_id = "breakdown_volume"
    strategy_name = "帶量跌破月季線"
    strategy_category = "破線轉弱"
    direction = "SHORT"

    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        vol_mult = float(self.params.get("volume_multiplier", 1.5))
        max_sm_ratio = float(self.params.get("max_short_margin_ratio", 0.25))
        if len(df) < 60:
            return None

        latest = df.iloc[-1]
        prev = df.iloc[-2]
        ok_short, short_margin_ratio = _passes_short_safety(latest, max_sm_ratio)
        if not ok_short:
            return None

        close_p = float(latest["close"])
        ma20 = float(latest.get("ma20", 0.0) or 0.0)
        ma60 = float(latest.get("ma60", 0.0) or 0.0)
        vol = float(latest["volume"])
        vol_ma5 = float(latest.get("vol_ma5", 0.0) or 0.0)
        if ma20 <= 0 or ma60 <= 0 or vol_ma5 <= 0:
            return None

        vol_ratio = vol / vol_ma5
        broke_ma20_and_ma60 = close_p < ma20 and close_p < ma60
        chg_pct = float(latest.get("change_pct", 0.0))
        fresh_drop = chg_pct <= -2.5 or float(prev["close"]) >= min(ma20, ma60)

        if not (broke_ma20_and_ma60 and fresh_drop and vol_ratio >= vol_mult):
            return None

        atr = float(latest.get("atr14", close_p * 0.03) or close_p * 0.03)
        reasons = [
            f"收盤價 ({close_p:.1f}) 帶量跌破月線 ({ma20:.1f}) 與季線 ({ma60:.1f}) 重要防線",
            f"下殺成交量為 5 日均量的 {vol_ratio:.1f} 倍，賣壓沉重",
            f"已確認非平盤下禁空/停券股，且券資比僅 {short_margin_ratio * 100:.1f}%（低軋空風險）",
        ]
        trigger_rules = [
            {"label": "雙線失守（月線＋季線）", "actual": f"{close_p:.2f}", "threshold": f"< MA20 ({ma20:.2f}) 且 < MA60 ({ma60:.2f})"},
            {"label": "帶量下殺確認", "actual": f"{vol_ratio:.2f}x（{chg_pct:+.1f}%）", "threshold": f">= {vol_mult:.1f}x（5日均量）"},
            {"label": "低軋空風險檢核", "actual": f"券資比 {short_margin_ratio * 100:.1f}%", "threshold": f"<= {max_sm_ratio * 100:.0f}% 且可放空"},
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="SHORT",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            strategy_category=self.strategy_category,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            trigger_rules=trigger_rules,
            reference_levels={
                "breakout_level": min(ma20, ma60),
                "support_ma20": ma20,
                "atr_risk_level": round(close_p + 2.0 * atr, 2),
            },
            score=round(vol_ratio + abs(chg_pct) / 4.0, 2),
        )


class BearMA20RejectionStrategy(BaseStrategy):
    """空頭反彈月線遇壓（純價量：MA20 < MA60 且月線下彎，反彈觸及月線不過收黑 K）."""

    strategy_id = "bear_ma20_rejection"
    strategy_name = "空頭反彈月線遇壓"
    strategy_category = "均線反壓"
    direction = "SHORT"

    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        tol = float(self.params.get("rejection_tolerance_pct", 0.025))
        max_sm_ratio = float(self.params.get("max_short_margin_ratio", 0.25))
        if len(df) < 60:
            return None

        latest = df.iloc[-1]
        ok_short, short_margin_ratio = _passes_short_safety(latest, max_sm_ratio)
        if not ok_short:
            return None

        close_p = float(latest["close"])
        open_p = float(latest["open"])
        high_p = float(latest["high"])
        ma20 = float(latest.get("ma20", 0.0) or 0.0)
        ma60 = float(latest.get("ma60", 0.0) or 0.0)
        slope = float(latest.get("ma20_slope5", 0.0) if pd.notna(latest.get("ma20_slope5")) else 0.0)
        vol_r5 = float(latest.get("vol_ratio_5", 1.0) if pd.notna(latest.get("vol_ratio_5")) else 1.0)

        if ma20 <= 0 or ma60 <= 0:
            return None

        bear_trend = ma20 < ma60 and slope < 0
        touched_ma20 = high_p >= ma20 * (1.0 - tol) and close_p < ma20
        rejected_black = close_p < open_p
        chg_pct = float(latest.get("change_pct", 0.0))

        if not (bear_trend and touched_ma20 and rejected_black and chg_pct <= -0.5):
            return None

        atr = float(latest.get("atr14", close_p * 0.03) or close_p * 0.03)
        upper_wick_pct = ((high_p - max(open_p, close_p)) / max(high_p - float(latest["low"]), 1e-6)) * 100.0
        reasons = [
            f"月線 ({ma20:.1f}) 低於季線 ({ma60:.1f}) 且月線持續下彎（5日斜率 {slope * 100:+.1f}%），屬空頭結構",
            f"盤中反彈觸及月線壓力（高點 {high_p:.1f}），但收盤壓回月線之下 ({close_p:.1f}) 收黑 K",
            f"反彈無力站上均線反壓，以月線 ({ma20:.1f}) 作為清楚止損防守線",
        ]
        trigger_rules = [
            {"label": "均線空頭與月線下彎", "actual": f"MA20 {ma20:.1f} < MA60 {ma60:.1f}", "threshold": "MA20 < MA60 且斜率 < 0"},
            {"label": "反彈觸壓不過收黑", "actual": f"高 {high_p:.2f} ➔ 收 {close_p:.2f}", "threshold": f"觸及 MA20 (±{tol*100:.1f}%) 且收黑 < MA20"},
            {"label": "量能與影線參考", "actual": f"量比 {vol_r5:.2f}x / 上影 {upper_wick_pct:.0f}%", "threshold": f"券資比 {short_margin_ratio*100:.1f}% <= {max_sm_ratio*100:.0f}%"},
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="SHORT",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            strategy_category=self.strategy_category,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            trigger_rules=trigger_rules,
            reference_levels={
                "breakout_level": ma20,
                "support_ma20": ma20,
                "atr_risk_level": round(max(ma20 * 1.02, close_p + 1.5 * atr), 2),
            },
            score=round(1.6 + abs(chg_pct) / 4.0 + min(1.0, vol_r5 * 0.3), 2),
        )


class FailedBreakoutShortStrategy(BaseStrategy):
    """假突破爆量轉弱（純價量：近 5 日曾創 20 日新高，今日爆量收長黑跌回前高壓力區之下）."""

    strategy_id = "failed_breakout_short"
    strategy_name = "假突破爆量轉弱"
    strategy_category = "假突破轉弱"
    direction = "SHORT"

    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        vol_mult = float(self.params.get("volume_multiplier", 1.4))
        min_drop = float(self.params.get("min_drop_pct", 3.0))
        max_sm_ratio = float(self.params.get("max_short_margin_ratio", 0.25))
        if len(df) < 30:
            return None

        latest = df.iloc[-1]
        ok_short, short_margin_ratio = _passes_short_safety(latest, max_sm_ratio)
        if not ok_short:
            return None

        # Prior 20-day resistance BEFORE the last 5 trading days
        base_window = df.iloc[-25:-5]
        recent_5 = df.iloc[-6:-1]
        if base_window.empty or recent_5.empty:
            return None

        prior_resistance = float(base_window["high"].max())
        recent_peak = float(recent_5["high"].max())
        close_p = float(latest["close"])
        open_p = float(latest["open"])
        vol = float(latest["volume"])
        vol_ma5 = float(latest.get("vol_ma5", 0.0) or 0.0)
        chg_pct = float(latest.get("change_pct", 0.0))

        if prior_resistance <= 0 or vol_ma5 <= 0:
            return None

        vol_ratio = vol / vol_ma5
        had_recent_breakout = recent_peak > prior_resistance * 1.01
        fell_back_below = close_p < prior_resistance and close_p < open_p
        heavy_selloff = chg_pct <= -min_drop and vol_ratio >= vol_mult

        if not (had_recent_breakout and fell_back_below and heavy_selloff):
            return None

        ma20 = float(latest.get("ma20", close_p * 1.03) or close_p * 1.03)
        atr = float(latest.get("atr14", close_p * 0.03) or close_p * 0.03)
        reasons = [
            f"近 5 日曾突破前高壓力 ({prior_resistance:.1f}) 創高至 {recent_peak:.1f}，吸引追高買盤",
            f"今日爆量長黑（跌幅 {chg_pct:.1f}%，量能為 5 日均量 {vol_ratio:.1f} 倍）反手跌回前高頸線之下",
            "突破失敗形成套牢賣壓（假突破轉弱），短線須提防修正延續",
        ]
        trigger_rules = [
            {"label": "近期曾創波段新高", "actual": f"近5日高 {recent_peak:.2f}", "threshold": f"> 前高壓力 {prior_resistance:.2f}"},
            {"label": "收黑跌回頸線之下", "actual": f"{close_p:.2f}", "threshold": f"< 頸線 {prior_resistance:.2f} 且收黑 K"},
            {"label": "爆量長黑賣壓確認", "actual": f"{chg_pct:.1f}% / {vol_ratio:.2f}x", "threshold": f"<= -{min_drop:.1f}% 且 >= {vol_mult:.1f}x"},
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="SHORT",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            strategy_category=self.strategy_category,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            trigger_rules=trigger_rules,
            reference_levels={
                "breakout_level": prior_resistance,
                "support_ma20": ma20,
                "atr_risk_level": round(min(recent_peak * 1.01, close_p + 2.0 * atr), 2),
            },
            score=round(vol_ratio + abs(chg_pct) / 3.5, 2),
        )


class NextDayLimitUpWatchStrategy(BaseStrategy):
    """隔日沖鎖漲停警戒監控（需結合分點隔日沖佔比確認；未接分點時僅合併為多方漲停留意）."""

    strategy_id = "next_day_limit_up_watch"
    strategy_name = "隔日沖鎖漲停警戒監控"
    strategy_category = "分點警戒"
    direction = "SHORT"

    def evaluate(
        self, symbol: str, name: str, df: pd.DataFrame
    ) -> Optional[StrategySignal]:
        limit_up_th = float(self.params.get("limit_up_threshold_pct", 9.2))
        if len(df) < 25:
            return None

        latest = df.iloc[-1]
        if int(latest.get("short_sell_banned", 0)) == 1 or int(latest.get("borrow_suspended", 0)) == 1:
            return None

        chg_pct = float(latest.get("change_pct", 0.0))
        if chg_pct < limit_up_th:
            return None

        close_p = float(latest["close"])
        ma20 = float(latest.get("ma20", close_p * 0.9) or close_p * 0.9)
        atr = float(latest.get("atr14", close_p * 0.04) or close_p * 0.04)

        reasons = [
            f"今日強勢鎖漲停（漲幅 +{chg_pct:.1f}%），留意隔日開高震盪或獲利了結賣壓",
        ]
        trigger_rules = [
            {"label": "當日漲停幅達標", "actual": f"+{chg_pct:.2f}%", "threshold": f">= +{limit_up_th:.1f}%"},
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="SHORT",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            strategy_category=self.strategy_category,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            trigger_rules=trigger_rules,
            reference_levels={
                "breakout_level": close_p,
                "support_ma20": ma20,
                "atr_risk_level": round(close_p + 1.5 * atr, 2),
            },
            score=round(chg_pct / 5.0, 2),
            skip_next_day_exclusion=True,
        )
