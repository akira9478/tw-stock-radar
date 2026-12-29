"""Paul Right-Side Momentum Taiwan Stock Picker Engine.

Reads existing market data strictly read-only from `tw_stock_radar.db` + supplemental monthly revenue
and OTC index from `paul.db`, and produces:
1. Dual-index regime (TAIEX + OTC vs MA20/MA60) + post-market distribution alarm (open-board count & down ratio)
2. Big-Money Turnover Top 20 (with 20-day persistence count & fine-theme cluster concentration)
3. Institutional Net-Buy Value (TWD) Top 10 (Foreign & Investment Trust, 1D + 5D)
4. Three Right-Side Momentum Tracks:
   - Track 1 (`WEEKLY_20`): Weekly K gain >= 20% OR high-volume weekly K breaking multi-month high (weekly MACD hist rising)
   - Track 2 (`MONTHLY_HIGH`): Monthly K first surge >= 20% OR multi-year/240D new high (MA10>MA20>MA60, rising MA60, monthly KD gold cross bonus)
   - Track 3 (`MA_PULLBACK`): Prior 2-week surge >= 12% (or Top-50 turnover trend leader) pulling back near 5MA/10MA above 20MA
5. Per-pick actionable cheat-sheet:
   - Revenue acceleration badge (單月 YoY >= 15% & 單月 YoY > 累計 YoY)
   - 5D broker concentration from `tw_stock_radar.db`
   - Next-day reference prices (5MA承接 / +7%追強 / +5%調節 / MA10·MA20·上週五防守 / -12%硬停損)
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from packages.shared.db_bridge import PaulLocalDB, RadarReadOnlyDB
from .collectors import sync_otc_index, sync_tw_monthly_revenue

logger = logging.getLogger(__name__)


def _eval_index_regime(df: pd.DataFrame, name: str) -> Dict[str, Any]:
    if df.empty or len(df) < 20:
        return {"name": name, "status": "UNKNOWN", "label": "資料不足", "close": 0.0, "ma20": 0.0, "ma60": 0.0, "change_pct": 0.0}
    c = df["close"].astype(float)
    close = float(c.iloc[-1])
    prev = float(c.iloc[-2]) if len(c) >= 2 else close
    chg_pct = round(((close - prev) / prev) * 100.0, 2) if prev > 0 else 0.0
    ma20 = float(c.rolling(20).mean().iloc[-1])
    ma60 = float(c.rolling(60).mean().iloc[-1]) if len(c) >= 60 else ma20
    if close > ma20 and ma20 > ma60:
        status, label = "BULL", "多方結構"
    elif close < ma20 and close < ma60:
        status, label = "BEAR", "空方破線"
    else:
        status, label = "NEUTRAL", "震盪整理"
    return {
        "name": name,
        "status": status,
        "label": label,
        "close": round(close, 2),
        "ma20": round(ma20, 2),
        "ma60": round(ma60, 2),
        "change_pct": chg_pct,
    }


def _resample_ohlcv(df: pd.DataFrame, freq: str) -> pd.DataFrame:
    """Resample daily OHLCV DataFrame (with trade_date column) to weekly ('W-FRI') or monthly ('ME'/'M')."""
    if df.empty:
        return pd.DataFrame()
    tmp = df.copy()
    tmp["dt"] = pd.to_datetime(tmp["trade_date"])
    tmp = tmp.set_index("dt").sort_index()
    try:
        agg = tmp.resample(freq).agg(
            {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
        )
    except ValueError:
        fallback = "M" if freq == "ME" else freq
        agg = tmp.resample(fallback).agg(
            {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
        )
    agg = agg.dropna(subset=["close"]).reset_index()
    return agg


def _compute_weekly_macd_rising(weekly_df: pd.DataFrame) -> bool:
    if len(weekly_df) < 28:
        return False
    c = weekly_df["close"].astype(float)
    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = dif - dea
    return bool(hist.iloc[-1] > 0 and hist.iloc[-1] > hist.iloc[-2])


def _compute_monthly_kd_gold(monthly_df: pd.DataFrame) -> Tuple[bool, Optional[float]]:
    """Compute Taiwan-style monthly KD (9, 3, 3) and detect bullish K > D crossover."""
    if len(monthly_df) < 10:
        return False, None
    h = monthly_df["high"].astype(float)
    l = monthly_df["low"].astype(float)
    c = monthly_df["close"].astype(float)
    low9 = l.rolling(9).min()
    high9 = h.rolling(9).max()
    denom = (high9 - low9).replace(0, np.nan)
    rsv = ((c - low9) / denom * 100.0).fillna(50.0)
    k_vals = [50.0]
    d_vals = [50.0]
    for rv in rsv.iloc[1:]:
        kv = (2.0 / 3.0) * k_vals[-1] + (1.0 / 3.0) * float(rv)
        dv = (2.0 / 3.0) * d_vals[-1] + (1.0 / 3.0) * kv
        k_vals.append(kv)
        d_vals.append(dv)
    k_now, d_now = k_vals[-1], d_vals[-1]
    k_prev, d_prev = k_vals[-2], d_vals[-2]
    is_gold = (k_now > d_now) and (k_prev <= d_prev or (k_now > k_prev and k_now < 82.0))
    return bool(is_gold), round(k_now, 1)


def _evaluate_symbol_paul_tracks(
    symbol: str,
    name: str,
    industry_name: str,
    themes: List[str],
    df: pd.DataFrame,
    turnover_rank: Optional[int],
    turnover_days_20d: int,
    rev_info: Optional[Dict[str, Any]],
    conc_5d: Optional[float],
    tw_cfg: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Evaluate a single stock against Paul's 3 right-side momentum tracks."""
    if len(df) < 60:
        return None

    close_s = df["close"].astype(float)
    vol_s = df["volume"].astype(float)
    turn_s = df["turnover"].astype(float)

    close = float(close_s.iloc[-1])
    min_price = float(tw_cfg.get("min_price", 15.0))
    min_turn = float(tw_cfg.get("min_avg_turnover_twd", 150_000_000))
    avg_turn_5 = float(turn_s.tail(5).mean())
    if close < min_price or avg_turn_5 < min_turn:
        return None

    chg_1d = float(df["change_pct"].iloc[-1] or 0.0)
    ma5 = float(close_s.rolling(5).mean().iloc[-1])
    ma10 = float(close_s.rolling(10).mean().iloc[-1])
    ma20 = float(close_s.rolling(20).mean().iloc[-1])
    ma60 = float(close_s.rolling(60).mean().iloc[-1])
    ma60_prev5 = float(close_s.rolling(60).mean().iloc[-6]) if len(df) >= 65 else ma60
    ma60_rising = ma60 > ma60_prev5
    bull_ma_stack = (ma10 > ma20 > ma60) and ma60_rising and (close >= ma20)

    # Weekly & Monthly resampled bars
    wk = _resample_ohlcv(df, "W-FRI")
    mo = _resample_ohlcv(df, "ME")
    if len(wk) < 4:
        return None

    wk_close = float(wk["close"].iloc[-1])
    wk_prev_close = float(wk["close"].iloc[-2])
    wk_gain_pct = ((wk_close - wk_prev_close) / wk_prev_close * 100.0) if wk_prev_close > 0 else 0.0
    # Rolling 5-trading-day gain so Monday/Tuesday partial week doesn't miss a 5-day +20% breakout
    roll_5d_pct = (
        ((close - float(close_s.iloc[-6])) / float(close_s.iloc[-6]) * 100.0)
        if len(close_s) >= 6 and float(close_s.iloc[-6]) > 0
        else wk_gain_pct
    )
    eff_wk_gain = max(wk_gain_pct, roll_5d_pct)
    prev_wk_gain_pct = 0.0
    if len(wk) >= 3 and float(wk["close"].iloc[-3]) > 0:
        prev_wk_gain_pct = (wk_prev_close - float(wk["close"].iloc[-3])) / float(wk["close"].iloc[-3]) * 100.0
    wk_vol_ratio = (
        float(wk["volume"].iloc[-1]) / max(1.0, float(wk["volume"].iloc[-5:-1].mean()))
        if len(wk) >= 5
        else 1.0
    )
    wk_macd_rising = _compute_weekly_macd_rising(wk)
    wk_high_26 = float(wk["high"].iloc[-27:-1].max()) if len(wk) >= 6 else float(wk["high"].iloc[:-1].max())
    is_wk_breakout = wk_close > wk_high_26 and wk_vol_ratio >= 1.35 and eff_wk_gain >= 8.0

    # Monthly bar metrics
    mo_gain_pct = 0.0
    mo_prev_gain_pct = 0.0
    mo_kd_gold, mo_k = False, None
    if len(mo) >= 2 and float(mo["close"].iloc[-2]) > 0:
        mo_gain_pct = (float(mo["close"].iloc[-1]) - float(mo["close"].iloc[-2])) / float(mo["close"].iloc[-2]) * 100.0
    if len(mo) >= 3 and float(mo["close"].iloc[-3]) > 0:
        mo_prev_gain_pct = (float(mo["close"].iloc[-2]) - float(mo["close"].iloc[-3])) / float(mo["close"].iloc[-3]) * 100.0
    if len(mo) >= 10:
        mo_kd_gold, mo_k = _compute_monthly_kd_gold(mo)

    # Multi-year / lookback high check
    lb_days = min(len(df) - 1, max(120, int(tw_cfg.get("new_high_lookback_days", 240))))
    prior_max_high = float(df["high"].iloc[-(lb_days + 1) : -1].max())
    is_new_high = close >= prior_max_high * 0.995

    wk_thresh = float(tw_cfg.get("weekly_surge_pct", 20.0))
    mo_thresh = float(tw_cfg.get("monthly_surge_pct", 20.0))
    pb_wk_thresh = float(tw_cfg.get("pullback_prior_week_pct", 12.0))
    pb_tol = float(tw_cfg.get("pullback_tolerance_pct", 0.035))

    tracks: List[str] = []
    reasons: List[str] = []
    score = 0.0

    # Track 1: 週K/近5日漲幅 >= 20% 飆股 / 首根放量週K過高
    if (eff_wk_gain >= wk_thresh or is_wk_breakout) and close > ma20:
        tracks.append("WEEKLY_20")
        if eff_wk_gain >= wk_thresh:
            reasons.append(f"週/5日強漲 {eff_wk_gain:+.1f}%（達20%飆股線）")
            score += 4.5 + min(2.0, (eff_wk_gain - wk_thresh) / 10.0)
        else:
            reasons.append(f"放量週K過半年高（週漲 {eff_wk_gain:+.1f}%，週量 {wk_vol_ratio:.1f}x）")
            score += 3.6
        if wk_macd_rising:
            reasons.append("週MACD紅柱放大")
            score += 0.8

    # Track 2: 月K首根 >= 20% 突破 / 創多年新高
    is_first_mo_surge = (mo_gain_pct >= mo_thresh) and (mo_prev_gain_pct < mo_thresh)
    if (is_first_mo_surge or (is_new_high and bull_ma_stack)) and close > ma20:
        tracks.append("MONTHLY_HIGH")
        if is_first_mo_surge:
            reasons.append(f"月K首根長紅 {mo_gain_pct:+.1f}%")
            score += 4.2
        if is_new_high:
            reasons.append(f"創近 {lb_days} 日新高")
            score += 3.5
        if mo_kd_gold:
            reasons.append(f"月KD偏多(K={mo_k:.0f})")
            score += 0.8

    # Track 3: 均線慣性拉回承接（前波強勢股拉回 5MA / 10MA 附近未破月線）
    dist_ma5 = abs(close - ma5) / ma5 if ma5 > 0 else 1.0
    dist_ma10 = abs(close - ma10) / ma10 if ma10 > 0 else 1.0
    near_ma_support = (close >= ma5 * 0.985 and dist_ma5 <= pb_tol) or (close >= ma10 * 0.985 and dist_ma10 <= pb_tol)
    prior_hot = (prev_wk_gain_pct >= pb_wk_thresh) or (
        turnover_rank is not None and turnover_rank <= 40 and bull_ma_stack and (close > ma60 * 1.10)
    )
    if near_ma_support and prior_hot and close >= ma20 and "WEEKLY_20" not in tracks:
        tracks.append("MA_PULLBACK")
        which_ma = "5MA" if dist_ma5 <= dist_ma10 else "10MA"
        if prev_wk_gain_pct >= pb_wk_thresh:
            reasons.append(f"上週飆 {prev_wk_gain_pct:+.1f}% 後拉回 {which_ma} 承接")
            score += 3.8
        else:
            reasons.append(f"主流強勢股沿 {which_ma} 慣性拉回")
            score += 3.0

    if not tracks:
        return None

    # Bonus scoring: Big-money turnover rank + Bull MA stack + Revenue acceleration + 5D broker concentration
    if bull_ma_stack:
        score += 1.2
    if turnover_rank is not None and turnover_rank <= 20:
        score += 2.0
        reasons.append(f"成交值第 {turnover_rank} 名（近20日上榜 {turnover_days_20d} 天）")
    elif turnover_rank is not None and turnover_rank <= 50:
        score += 0.8

    rev_accel = False
    rev_yoy: Optional[float] = None
    rev_cum_yoy: Optional[float] = None
    rev_ym = ""
    if rev_info:
        rev_yoy = rev_info.get("yoy_pct")
        rev_cum_yoy = rev_info.get("cum_yoy_pct")
        rev_ym = str(rev_info.get("ym") or "")
        min_yoy = float(tw_cfg.get("revenue_accel_min_yoy_pct", 15.0))
        if (
            rev_yoy is not None
            and rev_cum_yoy is not None
            and float(rev_yoy) >= min_yoy
            and float(rev_yoy) > float(rev_cum_yoy)
        ):
            rev_accel = True
            score += 1.5
            reasons.append(f"營收加速（單月YoY {float(rev_yoy):+.1f}% > 累計 {float(rev_cum_yoy):+.1f}%）")

    if conc_5d is not None and conc_5d >= 0.04:
        score += 0.8

    # Primary track label
    primary_track = tracks[0]
    track_label_map = {
        "WEEKLY_20": "週K飆股",
        "MONTHLY_HIGH": "月K/創高",
        "MA_PULLBACK": "均線拉回",
    }

    hard_stop_pct = float(tw_cfg.get("hard_stop_pct", 0.12))
    return {
        "symbol": symbol,
        "name": name,
        "industry_name": industry_name,
        "themes": themes[:3],
        "primary_track": primary_track,
        "track_label": track_label_map[primary_track],
        "tracks": tracks,
        "score": round(score, 2),
        "close": round(close, 2),
        "change_pct": round(chg_1d, 2),
        "weekly_gain_pct": round(eff_wk_gain, 2),
        "prev_weekly_gain_pct": round(prev_wk_gain_pct, 2),
        "monthly_gain_pct": round(mo_gain_pct, 2),
        "avg_turnover_5_yi": round(avg_turn_5 / 1e8, 2),
        "turnover_rank": turnover_rank,
        "turnover_days_20d": turnover_days_20d,
        "bull_ma_stack": bull_ma_stack,
        "is_new_high": is_new_high,
        "wk_macd_rising": wk_macd_rising,
        "mo_kd_gold": mo_kd_gold,
        "rev_accel": rev_accel,
        "rev_ym": rev_ym,
        "rev_yoy_pct": round(float(rev_yoy), 1) if rev_yoy is not None else None,
        "rev_cum_yoy_pct": round(float(rev_cum_yoy), 1) if rev_cum_yoy is not None else None,
        "conc_5d": conc_5d,
        "levels": {
            "ma5_entry": round(ma5, 2),
            "ma10_stop": round(ma10, 2),
            "ma20_stop": round(ma20, 2),
            "last_friday_close": round(wk_prev_close, 2),
            "chase_7pct": round(close * 1.07, 2),
            "trim_5pct": round(close * 1.05, 2),
            "hard_stop": round(close * (1.0 - hard_stop_pct), 2),
        },
        "reasons": reasons,
    }


def build_paul_story_prompt(picks: List[Dict[str, Any]], trade_date: str) -> str:
    """Build a concise copy-paste business-story review prompt for top picks."""
    top_lines = []
    for p in picks[:6]:
        rev_s = (
            f"單月營收YoY {p['rev_yoy_pct']:+.1f}% (累計 {p['rev_cum_yoy_pct']:+.1f}%)"
            if p.get("rev_yoy_pct") is not None and p.get("rev_cum_yoy_pct") is not None
            else "營收待查"
        )
        t_s = "、".join(p.get("themes") or ([p["industry_name"]] if p.get("industry_name") else [])) or "未分類"
        top_lines.append(
            f"- {p['symbol']} {p['name']}（{t_s}）：收 {p['close']} / 週漲 {p['weekly_gain_pct']:+.1f}% / {rev_s}"
        )
    return (
        f"請以「商業思維優先於財務腦」角度檢核 {trade_date} 以下台股右側強勢候選：\n"
        + "\n".join(top_lines)
        + "\n\n請逐檔回答：(1) 是否搭上當下國際主流趨勢（如 AI 硬體/電力/先進封裝）？"
        "(2) 是否有「供不應求 / 賣方市場 / 打入國際大客戶 / 新產品放量」的新故事？"
        "(3) 潛在市場 TAM 未來 1~2 年成長性與最大風險？"
    )


def run_tw_paul_picker(
    cfg: Dict[str, Any],
    skip_network: bool = False,
) -> Dict[str, Any]:
    """Run Paul's Taiwan right-side momentum & big-money scan using read-only `tw_stock_radar.db`."""
    radar_db = RadarReadOnlyDB(cfg["_meta"]["radar_db_resolved"])
    paul_db = PaulLocalDB(cfg["_meta"]["paul_db_resolved"])
    tw_cfg = cfg.get("tw_picker", {})

    if not skip_network:
        sync_tw_monthly_revenue(paul_db, force=False)
        sync_otc_index(paul_db, force=False)

    trade_date = radar_db.get_latest_trade_date()
    if not trade_date:
        raise RuntimeError("共用資料庫 tw_stock_radar.db 尚無日 K 資料，請先執行 tw-stock-radar 的 daily / sync。")

    # 1. Dual-index regime + distribution alarm
    taiex_regime = _eval_index_regime(radar_db.get_taiex_df(end_date=trade_date, limit=200), "加權指數")
    otc_regime = _eval_index_regime(paul_db.get_otc_df(end_date=trade_date, limit=200), "櫃買指數")
    dist_alarm = radar_db.get_prev_day_limit_up_open_stats(trade_date)

    # 2. Big-Money Turnover Top 20 + persistence streak + fine-theme clustering
    day_df = radar_db.get_day_snapshot(trade_date)
    themes_by_sym = radar_db.get_themes_by_symbol()
    recent_20_dates = radar_db.get_recent_trade_dates(trade_date, limit=20)
    recent_5_dates = recent_20_dates[-5:]

    top_n = int(tw_cfg.get("top_turnover_count", 20))
    day_sorted = day_df.sort_values("turnover", ascending=False).reset_index(drop=True)
    turnover_rank_map: Dict[str, int] = {
        str(r["symbol"]): idx + 1 for idx, r in day_sorted.head(60).iterrows()
    }

    top20_df = day_sorted.head(top_n)
    hist_rows = [
        (trade_date, str(r["symbol"]), idx + 1, float(r["turnover"]))
        for idx, r in top20_df.iterrows()
    ]
    paul_db.upsert_turnover_top_history(hist_rows)
    streak_map = paul_db.get_turnover_streak_days(trade_date, recent_20_dates)

    theme_heat: Dict[str, int] = {}
    turnover_top20: List[Dict[str, Any]] = []
    for idx, r in top20_df.iterrows():
        sym = str(r["symbol"])
        sym_themes = themes_by_sym.get(sym, [])
        ind = str(r["industry_name"] or "")
        primary_group = sym_themes[0] if sym_themes else (ind or "其他")
        for g in (sym_themes[:2] if sym_themes else ([ind] if ind else [])):
            theme_heat[g] = theme_heat.get(g, 0) + 1
        turnover_top20.append(
            {
                "rank": idx + 1,
                "symbol": sym,
                "name": str(r["name"]),
                "close": round(float(r["close"]), 2),
                "change_pct": round(float(r["change_pct"] or 0.0), 2),
                "turnover_yi": round(float(r["turnover"]) / 1e8, 1),
                "days_in_20d": int(streak_map.get(sym, 1)),
                "group": primary_group,
            }
        )

    top_themes_in_money = [
        {"name": k, "count": v}
        for k, v in sorted(theme_heat.items(), key=lambda x: (-x[1], x[0]))[:6]
    ]

    # 3. Institutional Net-Buy Value Top 10 (1D + 5D)
    inst_limit = int(tw_cfg.get("top_inst_count", 10))
    inst_1d = radar_db.get_inst_value_top([trade_date], limit=inst_limit)
    inst_5d = radar_db.get_inst_value_top(recent_5_dates, limit=inst_limit)

    # 4. Screen liquid universe across Paul's 3 right-side tracks
    rev_map = paul_db.get_latest_revenue_map()
    min_turn_cand = float(tw_cfg.get("min_avg_turnover_twd", 150_000_000)) * 0.5
    candidates_df = day_sorted[
        (day_sorted["close"] >= float(tw_cfg.get("min_price", 15.0)))
        & (day_sorted["turnover"] >= min_turn_cand)
    ]

    picks: List[Dict[str, Any]] = []
    for _, row in candidates_df.iterrows():
        sym = str(row["symbol"])
        hist = radar_db.get_symbol_history_df(sym, end_date=trade_date, limit=520)
        if hist.empty or len(hist) < 60:
            continue
        vol_5d = int(hist["volume"].tail(5).sum())
        conc_5d = radar_db.get_broker_5d_concentration(sym, trade_date, vol_5d)
        sig = _evaluate_symbol_paul_tracks(
            symbol=sym,
            name=str(row["name"]),
            industry_name=str(row["industry_name"] or ""),
            themes=themes_by_sym.get(sym, []),
            df=hist,
            turnover_rank=turnover_rank_map.get(sym),
            turnover_days_20d=int(streak_map.get(sym, 0)),
            rev_info=rev_map.get(sym),
            conc_5d=conc_5d,
            tw_cfg=tw_cfg,
        )
        if sig is not None:
            picks.append(sig)

    picks.sort(key=lambda x: (-x["score"], -x["avg_turnover_5_yi"]))

    track_counts = {
        "WEEKLY_20": sum(1 for p in picks if "WEEKLY_20" in p["tracks"]),
        "MONTHLY_HIGH": sum(1 for p in picks if "MONTHLY_HIGH" in p["tracks"]),
        "MA_PULLBACK": sum(1 for p in picks if "MA_PULLBACK" in p["tracks"]),
    }

    return {
        "meta": {
            "mode": "tw",
            "trade_date": trade_date,
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "scanned_liquid_count": int(len(candidates_df)),
            "picks_count": len(picks),
            "revenue_loaded_count": len(rev_map),
        },
        "market_regime": {
            "taiex": taiex_regime,
            "otc": otc_regime,
            "distribution_alarm": dist_alarm,
        },
        "turnover_top20": turnover_top20,
        "top_themes_in_money": top_themes_in_money,
        "inst_value_1d": inst_1d,
        "inst_value_5d": inst_5d,
        "track_counts": track_counts,
        "picks": picks,
        "story_prompt": build_paul_story_prompt(picks, trade_date),
    }


def build_demo_tw_report() -> Dict[str, Any]:
    """Deterministic demo report for offline card layout & CLI verification."""
    trade_date = dt.date.today().isoformat()
    picks = [
        {
            "symbol": "3324",
            "name": "雙鴻",
            "industry_name": "電子零組件業",
            "themes": ["AI水冷散熱", "AI伺服器"],
            "primary_track": "WEEKLY_20",
            "track_label": "週K飆股",
            "tracks": ["WEEKLY_20", "MONTHLY_HIGH"],
            "score": 9.4,
            "close": 880.0,
            "change_pct": 9.98,
            "weekly_gain_pct": 24.6,
            "prev_weekly_gain_pct": 6.2,
            "monthly_gain_pct": 28.4,
            "avg_turnover_5_yi": 64.5,
            "turnover_rank": 4,
            "turnover_days_20d": 14,
            "bull_ma_stack": True,
            "is_new_high": True,
            "wk_macd_rising": True,
            "mo_kd_gold": True,
            "rev_accel": True,
            "rev_ym": "2026-11",
            "rev_yoy_pct": 42.5,
            "rev_cum_yoy_pct": 26.8,
            "conc_5d": 0.112,
            "levels": {"ma5_entry": 802.0, "ma10_stop": 768.0, "ma20_stop": 725.0, "last_friday_close": 706.0, "chase_7pct": 941.6, "trim_5pct": 924.0, "hard_stop": 774.4},
            "reasons": ["週K強漲 +24.6%（達20%飆股線）", "創近 240 日新高", "營收加速（單月YoY +42.5% > 累計 +26.8%）"],
        },
        {
            "symbol": "8299",
            "name": "群聯",
            "industry_name": "半導體業",
            "themes": ["AI記憶體", "NAND控制IC"],
            "primary_track": "MONTHLY_HIGH",
            "track_label": "月K/創高",
            "tracks": ["MONTHLY_HIGH"],
            "score": 8.6,
            "close": 1785.0,
            "change_pct": 8.2,
            "weekly_gain_pct": 16.8,
            "prev_weekly_gain_pct": 4.5,
            "monthly_gain_pct": 23.1,
            "avg_turnover_5_yi": 51.2,
            "turnover_rank": 7,
            "turnover_days_20d": 11,
            "bull_ma_stack": True,
            "is_new_high": True,
            "wk_macd_rising": True,
            "mo_kd_gold": True,
            "rev_accel": True,
            "rev_ym": "2026-11",
            "rev_yoy_pct": 38.2,
            "rev_cum_yoy_pct": 21.4,
            "conc_5d": 0.179,
            "levels": {"ma5_entry": 1650.0, "ma10_stop": 1590.0, "ma20_stop": 1510.0, "last_friday_close": 1528.0, "chase_7pct": 1910.0, "trim_5pct": 1874.3, "hard_stop": 1570.8},
            "reasons": ["月K首根長紅 +23.1%", "創近 240 日新高", "營收加速（單月YoY +38.2% > 累計 +21.4%）"],
        },
        {
            "symbol": "3081",
            "name": "聯亞",
            "industry_name": "通信網路業",
            "themes": ["矽光子CPO"],
            "primary_track": "MA_PULLBACK",
            "track_label": "均線拉回",
            "tracks": ["MA_PULLBACK"],
            "score": 7.5,
            "close": 412.0,
            "change_pct": 1.8,
            "weekly_gain_pct": 3.4,
            "prev_weekly_gain_pct": 21.5,
            "monthly_gain_pct": 19.8,
            "avg_turnover_5_yi": 28.4,
            "turnover_rank": 15,
            "turnover_days_20d": 9,
            "bull_ma_stack": True,
            "is_new_high": False,
            "wk_macd_rising": True,
            "mo_kd_gold": False,
            "rev_accel": True,
            "rev_ym": "2026-11",
            "rev_yoy_pct": 64.0,
            "rev_cum_yoy_pct": 48.2,
            "conc_5d": 0.068,
            "levels": {"ma5_entry": 405.5, "ma10_stop": 386.0, "ma20_stop": 362.0, "last_friday_close": 398.5, "chase_7pct": 440.8, "trim_5pct": 432.6, "hard_stop": 362.6},
            "reasons": ["上週飆 +21.5% 後拉回 5MA 承接", "營收加速（單月YoY +64.0% > 累計 +48.2%）"],
        },
    ]
    return {
        "meta": {"mode": "tw", "trade_date": trade_date, "generated_at": dt.datetime.now().isoformat(timespec="seconds"), "scanned_liquid_count": 320, "picks_count": len(picks), "revenue_loaded_count": 1780},
        "market_regime": {
            "taiex": {"name": "加權指數", "status": "BULL", "label": "多方結構", "close": 23450.0, "ma20": 23010.0, "ma60": 22680.0, "change_pct": 1.15},
            "otc": {"name": "櫃買指數", "status": "BULL", "label": "多方結構", "close": 268.4, "ma20": 261.2, "ma60": 258.0, "change_pct": 1.62},
            "distribution_alarm": {"open_board_count": 4, "limit_up_locked_count": 28, "down_ratio": 0.31, "total": 1240},
        },
        "turnover_top20": [
            {"rank": 1, "symbol": "2330", "name": "台積電", "close": 1090.0, "change_pct": 2.3, "turnover_yi": 412.5, "days_in_20d": 20, "group": "CoWoS封裝"},
            {"rank": 2, "symbol": "2317", "name": "鴻海", "close": 215.0, "change_pct": 1.9, "turnover_yi": 186.2, "days_in_20d": 19, "group": "AI伺服器"},
            {"rank": 3, "symbol": "2382", "name": "廣達", "close": 308.0, "change_pct": 3.4, "turnover_yi": 124.8, "days_in_20d": 17, "group": "AI伺服器"},
            {"rank": 4, "symbol": "3324", "name": "雙鴻", "close": 880.0, "change_pct": 9.98, "turnover_yi": 98.4, "days_in_20d": 14, "group": "AI水冷散熱"},
            {"rank": 5, "symbol": "3450", "name": "聯鈞", "close": 285.0, "change_pct": 6.8, "turnover_yi": 82.1, "days_in_20d": 12, "group": "矽光子CPO"},
            {"rank": 6, "symbol": "2454", "name": "聯發科", "close": 1420.0, "change_pct": 1.4, "turnover_yi": 79.3, "days_in_20d": 18, "group": "AI晶片"},
            {"rank": 7, "symbol": "8299", "name": "群聯", "close": 1785.0, "change_pct": 8.2, "turnover_yi": 74.6, "days_in_20d": 11, "group": "AI記憶體"},
            {"rank": 8, "symbol": "3231", "name": "緯創", "close": 118.5, "change_pct": 2.6, "turnover_yi": 66.0, "days_in_20d": 15, "group": "AI伺服器"},
            {"rank": 9, "symbol": "3017", "name": "奇鋐", "close": 712.0, "change_pct": 5.2, "turnover_yi": 62.4, "days_in_20d": 13, "group": "AI水冷散熱"},
            {"rank": 10, "symbol": "5483", "name": "中美晶", "close": 163.0, "change_pct": 9.8, "turnover_yi": 58.1, "days_in_20d": 5, "group": "矽晶圓"},
        ],
        "top_themes_in_money": [{"name": "AI伺服器", "count": 4}, {"name": "AI水冷散熱", "count": 3}, {"name": "矽光子CPO", "count": 2}, {"name": "CoWoS封裝", "count": 2}],
        "inst_value_1d": {
            "foreign": [
                {"symbol": "2330", "name": "台積電", "industry_name": "半導體業", "value_twd": 14200000000, "net_lots": 13027},
                {"symbol": "2382", "name": "廣達", "industry_name": "電腦週邊", "value_twd": 3800000000, "net_lots": 12337},
                {"symbol": "3324", "name": "雙鴻", "industry_name": "電子零組件", "value_twd": 2150000000, "net_lots": 2443},
                {"symbol": "8299", "name": "群聯", "industry_name": "半導體業", "value_twd": 1920000000, "net_lots": 1075},
                {"symbol": "3017", "name": "奇鋐", "industry_name": "電腦週邊", "value_twd": 1540000000, "net_lots": 2162},
            ],
            "trust": [
                {"symbol": "3324", "name": "雙鴻", "industry_name": "電子零組件", "value_twd": 1280000000, "net_lots": 1454},
                {"symbol": "2330", "name": "台積電", "industry_name": "半導體業", "value_twd": 1150000000, "net_lots": 1055},
                {"symbol": "3017", "name": "奇鋐", "industry_name": "電腦週邊", "value_twd": 940000000, "net_lots": 1320},
                {"symbol": "3450", "name": "聯鈞", "industry_name": "半導體業", "value_twd": 760000000, "net_lots": 2666},
                {"symbol": "8299", "name": "群聯", "industry_name": "半導體業", "value_twd": 680000000, "net_lots": 380},
            ],
        },
        "inst_value_5d": {
            "foreign": [{"symbol": "2330", "name": "台積電", "industry_name": "半導體業", "value_twd": 38500000000, "net_lots": 35300}],
            "trust": [{"symbol": "3324", "name": "雙鴻", "industry_name": "電子零組件", "value_twd": 3200000000, "net_lots": 3630}],
        },
        "track_counts": {"WEEKLY_20": 1, "MONTHLY_HIGH": 2, "MA_PULLBACK": 1},
        "picks": picks,
        "story_prompt": build_paul_story_prompt(picks, trade_date),
    }
