"""Short-side pluggable strategies with Taiwan short-sell restriction & squeeze filters."""

from __future__ import annotations

from typing import Optional

import pandas as pd

from .base import BaseStrategy, StrategySignal


class BreakdownVolumeStrategy(BaseStrategy):
    """帶量跌破月/季線（自動過濾平盤下禁空、停券標的，並避開高券資比軋空股）."""

    strategy_id = "breakdown_volume"
    strategy_name = "帶量跌破月季線"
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

        # Mandatory Taiwan short-selling safety filters
        if int(latest.get("short_sell_banned", 0)) == 1:
            return None
        if int(latest.get("borrow_suspended", 0)) == 1:
            return None
        short_margin_ratio = float(latest.get("short_margin_ratio", 0.0) or 0.0)
        if short_margin_ratio > max_sm_ratio:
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
        fresh_drop = float(latest.get("change_pct", 0.0)) <= -2.5 or float(prev["close"]) >= min(ma20, ma60)

        if not (broke_ma20_and_ma60 and fresh_drop and vol_ratio >= vol_mult):
            return None

        chg_pct = float(latest.get("change_pct", 0.0))
        atr = float(latest.get("atr14", close_p * 0.03) or close_p * 0.03)
        reasons = [
            f"收盤價 ({close_p:.1f}) 帶量跌破月線 ({ma20:.1f}) 與季線 ({ma60:.1f}) 重要防線",
            f"下殺成交量為 5 日均量的 {vol_ratio:.1f} 倍，賣壓沉重",
            f"已自動確認非平盤下禁空/停券股，且券資比僅 {short_margin_ratio * 100:.1f}%（低軋空風險）",
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="SHORT",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            reference_levels={
                "breakout_level": min(ma20, ma60),
                "support_ma20": ma20,
                "atr_risk_level": round(close_p + 2.0 * atr, 2),
            },
            score=round(vol_ratio + abs(chg_pct) / 4.0, 2),
        )


class NextDayLimitUpWatchStrategy(BaseStrategy):
    """隔日沖鎖漲停隔日開高走低監控（需結合分點隔日沖佔比確認）."""

    strategy_id = "next_day_limit_up_watch"
    strategy_name = "隔日沖鎖漲停警戒監控"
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
            f"今日強勢鎖漲停（漲幅 +{chg_pct:.1f}%），列入隔日沖開高倒貨監控清單",
            "將進一步交叉比對券商分點隔日沖集中度，僅保留隔日沖高佔比標的",
        ]

        return StrategySignal(
            symbol=symbol,
            name=name,
            direction="SHORT",
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            trade_date=str(latest["trade_date"]),
            close_price=close_p,
            change_percent=chg_pct,
            reasons=reasons,
            reference_levels={
                "breakout_level": close_p,
                "support_ma20": ma20,
                "atr_risk_level": round(close_p + 1.5 * atr, 2),
            },
            score=round(chg_pct / 5.0, 2),
            skip_next_day_exclusion=True,
        )
