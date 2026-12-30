"""Xiaoge Quantitative Scanner & Action Playbook Matching Engine.

Reads market data strictly read-only from `tw_stock_radar.db` + supplemental valuation, disposal,
insider transfer, and TAIFEX stock futures from `xiaoge.db`.

Outputs two clean lists + risk/event radars, EVERY entry paired with a plain-language Action Playbook
from `xiaoge/playbooks.yaml`:
1. Long & Low-Base Opportunities:
   - 剛開布林起漲 (`BB_OPENING_CLEAN` / `BB_OPENING_NEXTDAY`)
   - 主投買集中 (`MAIN_TRUST_BUY`)
   - 平行上升通道 (`PARALLEL_CHANNEL_UP`)
   - 地板股急殺爆量承接 (`FLOOR_REBOUND` / `FLOOR_ETF_WAIT`)
   - 春天低基期存股 (`SPRING_VALUE`)
2. Short, High-Risk & Event Radars:
   - 高檔反彈＋隔日沖短空 (`SHORT_NEXTDAY_EXHAUST`)
   - 大乖離／籌碼渙散偏空 (`SHORT_WAVE_DISTRIBUTION`)
   - 處置股節奏雷達 (`DISPOSAL_IN_PULLBACK` / `DISPOSAL_EXIT_WARN`)
   - 個股期貨正逆價差 (`FUTURES_BACKWARDATION` / `FUTURES_CONTANGO`)
   - 發紅包事件日提醒 (`RED_ENVELOPE_DAY`)
   - 排雷公告（內部人一般交易申報轉讓 / 異常殖利率 / 高券資比軋空 / 3月強制回補）
"""

from __future__ import annotations

import calendar
import datetime as dt
import logging
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from packages.shared.db_bridge import RadarReadOnlyDB, XiaogeLocalDB
from .collectors import (
    XiaogeLiveBrokerFetcher,
    sync_disposal_stocks,
    sync_insider_transfers,
    sync_taifex_stock_futures,
    sync_tw_valuations,
)

logger = logging.getLogger(__name__)


def _check_red_envelope_event(trade_date: str) -> Optional[Dict[str, str]]:
    """Detect MSCI/FTSE quarterly rebalance (last 2 business days of Feb/May/Aug/Nov)
    or quarterly futures settlement (3rd Friday of Mar/Jun/Sep/Dec).
    """
    try:
        d = dt.date.fromisoformat(trade_date)
    except ValueError:
        return None

    # 1. Last 2 business days of Feb, May, Aug, Nov
    if d.month in (2, 5, 8, 11):
        last_dom = calendar.monthrange(d.year, d.month)[1]
        if last_dom - d.day <= 3:
            return {
                "type": "QUARTERLY_REBALANCE",
                "label": f"{d.month}月底指數季調發紅包日",
                "note": "鎖定具股期權值股：13:25尾盤爆量偏離>3%可留意隔日開盤反向修正",
            }

    # 2. 3rd Friday of Mar, Jun, Sep, Dec (or day before)
    if d.month in (3, 6, 9, 12):
        fridays = [
            day
            for day in range(1, calendar.monthrange(d.year, d.month)[1] + 1)
            if dt.date(d.year, d.month, day).weekday() == 4
        ]
        if len(fridays) >= 3 and abs(d.day - fridays[2]) <= 1:
            return {
                "type": "QUARTERLY_SETTLEMENT",
                "label": f"{d.month}月第三週五結算發紅包日",
                "note": "鎖定具股期權值股：13:25尾盤爆量偏離>3%可留意隔日開盤反向修正",
            }
    return None


def _is_march_short_cover_season(trade_date: str) -> bool:
    try:
        d = dt.date.fromisoformat(trade_date)
        return (d.month == 3) or (d.month == 4 and d.day <= 15)
    except ValueError:
        return False


def _attach_playbook(
    playbooks: Dict[str, Dict[str, str]],
    key: str,
    extra_notes: Optional[List[str]] = None,
) -> Dict[str, str]:
    pb = playbooks.get(key) or {}
    action = str(pb.get("action") or "").strip()
    if extra_notes:
        action = action + " ｜補充：" + "；".join(extra_notes)
    return {
        "playbook_key": key,
        "playbook_title": str(pb.get("title") or key),
        "card_hint": str(pb.get("card_hint") or ""),
        "action": action,
    }


def _compute_features(df: pd.DataFrame) -> Optional[Dict[str, Any]]:
    """Compute all Xiaoge quantitative features from daily OHLCV + institutional + margin DataFrame."""
    if len(df) < 60:
        return None

    c = df["close"].astype(float)
    o = df["open"].astype(float)
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    v = df["volume"].astype(float)
    turn = df["turnover"].astype(float)

    close = float(c.iloc[-1])
    open_p = float(o.iloc[-1])
    low_p = float(l.iloc[-1])
    chg_pct = float(df["change_pct"].iloc[-1] or 0.0)
    avg_turn_5 = float(turn.tail(5).mean())

    ma5 = float(c.rolling(5).mean().iloc[-1])
    ma10 = float(c.rolling(10).mean().iloc[-1])
    ma20_s = c.rolling(20).mean()
    std20_s = c.rolling(20).std(ddof=0)
    ma20 = float(ma20_s.iloc[-1])
    std20 = float(std20_s.iloc[-1])
    ma60 = float(c.rolling(60).mean().iloc[-1])
    ma240 = float(c.rolling(240).mean().iloc[-1]) if len(df) >= 240 else float(c.mean())

    # 20MA daily slope (% per day over last 5 days)
    ma20_prev5 = float(ma20_s.iloc[-6]) if len(df) >= 26 and not pd.isna(ma20_s.iloc[-6]) else ma20
    ma20_slope = ((ma20 - ma20_prev5) / ma20_prev5 * 100.0 / 5.0) if ma20_prev5 > 0 else 0.0

    # Bollinger bands (20, 2.0) + bandwidth rank & trumpet/parallel detection
    upper_s = ma20_s + 2.0 * std20_s
    lower_s = ma20_s - 2.0 * std20_s
    upper = float(upper_s.iloc[-1])
    lower = float(lower_s.iloc[-1])
    bw_s = ((upper_s - lower_s) / ma20_s.replace(0, np.nan) * 100.0).dropna()
    bw_pct = float(bw_s.iloc[-1]) if not bw_s.empty else 0.0
    bw_window = bw_s.tail(120)
    bw_rank = float((bw_window <= bw_pct).mean() * 100.0) if len(bw_window) >= 20 else 50.0

    up_slope = (
        ((float(upper_s.iloc[-1]) - float(upper_s.iloc[-6])) / max(1e-6, float(upper_s.iloc[-6])) * 100.0 / 5.0)
        if len(upper_s) >= 6 and not pd.isna(upper_s.iloc[-6])
        else 0.0
    )
    lo_slope = (
        ((float(lower_s.iloc[-1]) - float(lower_s.iloc[-6])) / max(1e-6, float(lower_s.iloc[-6])) * 100.0 / 5.0)
        if len(lower_s) >= 6 and not pd.isna(lower_s.iloc[-6])
        else 0.0
    )
    is_trumpet = (up_slope > 0.15) and (lo_slope < -0.08)
    is_parallel_up = (0.05 <= up_slope <= 1.0) and (0.05 <= lo_slope <= 1.0) and (abs(up_slope - lo_slope) <= 0.35)
    # Flat / non-expanding parallel band (for upper-band resistance short check)
    is_parallel_flat = (not is_trumpet) and (abs(up_slope) <= 0.25) and (abs(lo_slope) <= 0.25) and (abs(up_slope - lo_slope) <= 0.25)

    # Floor & Ceiling bands (20MA-anchored extreme zones)
    floor_price = min(lower * 0.99, ma20 * 0.87)
    ceiling_price = max(upper * 1.01, ma20 * 1.22)

    # Volume ratio (vs 20D avg)
    avg_vol_20 = float(v.iloc[-21:-1].mean()) if len(v) >= 21 else float(v.mean())
    vol_ratio_20 = float(v.iloc[-1]) / max(1.0, avg_vol_20)

    # Bias % (乖月 / 乖季 / 乖年)
    bias_m = ((close - ma20) / ma20 * 100.0) if ma20 > 0 else 0.0
    bias_q = ((close - ma60) / ma60 * 100.0) if ma60 > 0 else 0.0
    bias_y = ((close - ma240) / ma240 * 100.0) if ma240 > 0 else 0.0

    # Short-term Bollinger Stage ("小哥軟體位階": 0 = MA20, +10 = upper band +2σ, -10 = lower band -2σ)
    bb_stage = round(((close - ma20) / max(1e-6, 2.0 * std20)) * 10.0, 1)

    # 1-year high/low position (長線 52 週位階 0~10 + 離高 / 離低)
    lb = min(len(df), 240)
    hi_1y = float(h.tail(lb).max())
    lo_1y = float(l.tail(lb).min())
    off_high = round(close / hi_1y, 2) if hi_1y > 0 else 1.0
    from_low = round(close / lo_1y, 2) if lo_1y > 0 else 1.0
    year_stage = round(((close - lo_1y) / max(1e-6, hi_1y - lo_1y)) * 10.0, 1)

    # Life cycle (長線四季：依年線/季線/月線 + 1年區間位階判定)
    if close < ma20 and ma20 < ma60:
        season = "冬天"
    elif year_stage >= 7.0 and (bias_m >= 15.0 or ma20_slope <= 0.15):
        season = "秋天"
    elif year_stage < 4.5 and bias_y <= 10.0 and (close >= ma20 * 0.96 or ma20_slope >= -0.05):
        season = "春天"
    else:
        season = "夏天"

    # Trust consecutive buy/sell days (ETF passive selling detection)
    trust_vals = df["trust_net"].astype(int).tolist()
    trust_buy_streak = 0
    for tv in reversed(trust_vals):
        if tv > 0:
            trust_buy_streak += 1
        else:
            break
    trust_sell_streak = 0
    for tv in reversed(trust_vals):
        if tv < 0:
            trust_sell_streak += 1
        else:
            break

    # Detect staircase slow-bleed (avoid bottom-fishing)
    last5_chg = df["change_pct"].tail(5).astype(float).tolist()
    is_staircase_bleed = sum(1 for x in last5_chg if x < 0) >= 4 and vol_ratio_20 < 1.5

    # Approximate margin maintenance ratio (%) from 30d avg close (standard 60% financing)
    avg_c_30 = float(c.tail(30).mean())
    est_maint_ratio = round((close / max(1e-6, avg_c_30 * 0.6)) * 100.0, 1)

    prior_hi_1y = float(h.iloc[-lb:-1].max()) if lb >= 2 else hi_1y
    is_new_high = close >= prior_hi_1y * 0.995

    return {
        "close": round(close, 2),
        "open": round(open_p, 2),
        "low": round(low_p, 2),
        "change_pct": round(chg_pct, 2),
        "is_red_k": close >= open_p,
        "avg_turn_5": avg_turn_5,
        "vol_ratio_20": round(vol_ratio_20, 2),
        "ma5": round(ma5, 2),
        "ma10": round(ma10, 2),
        "ma20": round(ma20, 2),
        "ma60": round(ma60, 2),
        "ma240": round(ma240, 2),
        "ma20_slope": round(ma20_slope, 3),
        "upper": round(upper, 2),
        "lower": round(lower, 2),
        "bw_pct": round(bw_pct, 1),
        "bw_rank": round(bw_rank, 1),
        "is_trumpet": is_trumpet,
        "is_parallel_up": is_parallel_up,
        "is_parallel_flat": is_parallel_flat,
        "up_slope": round(up_slope, 3),
        "floor_price": round(floor_price, 2),
        "ceiling_price": round(ceiling_price, 2),
        "bias_m": round(bias_m, 1),
        "bias_q": round(bias_q, 1),
        "bias_y": round(bias_y, 1),
        "off_high": off_high,
        "from_low": from_low,
        "bb_stage": bb_stage,
        "stage": bb_stage,
        "year_stage": year_stage,
        "season": season,
        "is_new_high": is_new_high,
        "trust_net_lots": int(round(trust_vals[-1] / 1000.0)),
        "trust_buy_streak": trust_buy_streak,
        "trust_sell_streak": trust_sell_streak,
        "is_staircase_bleed": is_staircase_bleed,
        "est_maint_ratio": est_maint_ratio,
        "short_margin_ratio_pct": round(float(df["short_margin_ratio"].iloc[-1] or 0.0) * 100.0, 1),
        "vol_windows": {
            1: int(v.iloc[-1]),
            5: int(v.tail(5).sum()),
            10: int(v.tail(10).sum()),
            20: int(v.tail(20).sum()),
        },
    }


def run_xiaoge_scanner(
    cfg: Dict[str, Any],
    skip_network: bool = False,
) -> Dict[str, Any]:
    """Run full Xiaoge chip-channel + disposal + insider-filter + futures-spread scan."""
    radar_db = RadarReadOnlyDB(cfg["_meta"]["radar_db_resolved"])
    xdb = XiaogeLocalDB(cfg["_meta"]["xiaoge_db_resolved"])
    sc = cfg.get("scanner", {})
    playbooks = cfg.get("_playbooks") or {}

    trade_date = radar_db.get_latest_trade_date()
    if not trade_date:
        raise RuntimeError("共用資料庫 tw_stock_radar.db 尚無資料，請先執行 tw-stock-radar 的 daily / sync。")

    if not skip_network:
        sync_tw_valuations(xdb, trade_date, force=False)
        sync_disposal_stocks(xdb, trade_date, force=False)
        sync_insider_transfers(xdb, trade_date, force=False)
        sync_taifex_stock_futures(xdb, trade_date, force=False)

    val_map = xdb.get_valuation_map()
    disposal_map = xdb.get_active_disposals(trade_date)
    insider_map = xdb.get_recent_general_insider_sales(trade_date, lookback_days=14)
    fut_map = xdb.get_stock_futures_map(trade_date)
    red_env = _check_red_envelope_event(trade_date)
    is_march_cover = _is_march_short_cover_season(trade_date)

    day_df = radar_db.get_day_snapshot(trade_date)
    min_price = float(sc.get("min_price", 12.0))
    min_turn = float(sc.get("min_avg_turnover_twd", 80_000_000))
    candidates_df = day_df[(day_df["close"] >= min_price) & (day_df["turnover"] >= min_turn * 0.4)]

    # First pass: compute features & count market-wide floor breaks (to catch single-stock low-vol trap)
    feat_cache: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = {}
    floor_break_count = 0
    for _, row in candidates_df.iterrows():
        sym = str(row["symbol"])
        hist = radar_db.get_symbol_history_df(sym, end_date=trade_date, limit=280)
        if hist.empty or len(hist) < 60:
            continue
        f = _compute_features(hist)
        if not f or f["avg_turn_5"] < min_turn:
            continue
        meta_row = {
            "symbol": sym,
            "name": str(row["name"]),
            "industry_name": str(row["industry_name"] or ""),
        }
        feat_cache[sym] = (meta_row, f)
        if f["close"] <= f["floor_price"] or f["close"] < f["lower"]:
            floor_break_count += 1

    long_picks: List[Dict[str, Any]] = []
    short_picks: List[Dict[str, Any]] = []
    disposal_alerts: List[Dict[str, Any]] = []
    futures_alerts: List[Dict[str, Any]] = []
    insider_warnings: List[Dict[str, Any]] = []

    bb_s_min = float(sc.get("bb_slope_min", 0.1))
    bb_s_max = float(sc.get("bb_slope_max", 1.0))
    bb_bw_min = float(sc.get("bb_bw_rank_min", 8.0))
    bb_vr_min = float(sc.get("bb_vol_ratio_min", 2.0))
    wide_bw = float(sc.get("wide_bw_pct", 20.0))
    b_m_hot = float(sc.get("bias_month_hot", 30.0))
    b_q_hot = float(sc.get("bias_quarter_hot", 60.0))
    b_y_hot = float(sc.get("bias_year_hot", 100.0))
    sp_max_st = float(sc.get("spring_max_stage", 4.0))
    sp_min_y = float(sc.get("spring_min_yield_pct", 5.0))
    sp_max_y = float(sc.get("spring_max_yield_pct", 80.0))
    low_pb = float(sc.get("low_pb_threshold", 0.5))
    sq_ratio = float(sc.get("short_squeeze_ratio_pct", 30.0))
    fut_thresh = float(sc.get("futures_spread_alert_pct", 1.0))

    for sym, (meta, f) in feat_cache.items():
        b_metrics = radar_db.get_broker_window_metrics(sym, trade_date, f["vol_windows"])
        # Also check xiaoge's own cached broker table when tw_stock_radar didn't cover this stock
        if b_metrics["main_1"] is None and b_metrics["main_5"] is None:
            x_cached = xdb.get_cached_broker_metrics(sym, trade_date)
            if x_cached:
                b_metrics = x_cached
        tdcc = radar_db.get_tdcc_summary(sym, trade_date)
        val = val_map.get(sym) or {}
        ins = insider_map.get(sym)
        disp = disposal_map.get(sym)

        m1, m5, m10 = b_metrics["main_1"], b_metrics["main_5"], b_metrics["main_10"]
        nd_names = b_metrics["next_day_names"]
        nd_ratio = b_metrics["next_day_ratio"]
        has_nd_threat = (len(nd_names) >= 2) or (nd_ratio is not None and nd_ratio >= 8.0)

        # Universal risk flags
        risk_flags: List[str] = []
        insider_high_block = False
        if ins and f["close"] > f["ma240"]:
            insider_high_block = True
            risk_flags.append(f"內部人一般轉讓({ins['total_lots']:,}張)")
            insider_warnings.append(
                {
                    "symbol": sym,
                    "name": meta["name"],
                    "close": f["close"],
                    "total_lots": ins["total_lots"],
                    "declare_date": ins["latest_date"],
                }
            )
        dy = val.get("dividend_yield")
        pb = val.get("pb_ratio")
        if dy is not None and float(dy) > sp_max_y:
            risk_flags.append(f"異常殖利率({float(dy):.0f}%)")
        if f["short_margin_ratio_pct"] >= sq_ratio:
            risk_flags.append(f"券資比{f['short_margin_ratio_pct']:.0f}%防軋空")
        if f["est_maint_ratio"] < 130.0:
            risk_flags.append(f"推估維持率{f['est_maint_ratio']:.0f}%斷頭警")

        main_positive = (
            (m5 is not None and m5 > 0)
            and (m1 is None or m1 >= 0)
            and (m10 is None or m10 >= 0)
        )
        is_main_trust_buy = main_positive and (f["trust_net_lots"] > 0 or f["trust_buy_streak"] >= 2)

        def _build_dynamic_homework(
            pb_key: str,
            pb_info: Dict[str, str],
            extra_notes: Optional[List[str]] = None,
        ) -> str:
            """Generate stock-specific 3-part homework guide: [技術現況] -> [籌碼與功課] -> [明日操作與停損]."""
            # Part 1: Concrete technical state
            band_desc = (
                "喇叭口展開"
                if f["is_trumpet"]
                else ("平行緩升" if f["is_parallel_up"] else ("平行大帶寬" if f["is_parallel_flat"] else f"帶寬{f['bw_pct']:.0f}%"))
            )
            tech_s = (
                f"【技術】{band_desc} · 20MA斜率{f['ma20_slope']:+.2f} · 量比{f['vol_ratio_20']:.1f}x · "
                f"布林位階{f['bb_stage']:+.1f}(0=月線/+10=上軌) · 乖年{f['bias_y']:+.0f}%/離年低{f['from_low']:.2f}倍(年位階{f['year_stage']:.1f})"
            )

            # Part 2: Concrete chip state + explicit missing-data homework
            has_branch = (m1 is not None) or (m5 is not None) or (m10 is not None)
            if has_branch:
                m_txt = f"主1/5/10={m1 if m1 is not None else '—'}/{m5 if m5 is not None else '—'}/{m10 if m10 is not None else '—'}%"
                nd_txt = f"，注意隔日沖({'、'.join(nd_names[:3])})" if nd_names else "，前15大無重度隔日沖"
                chip_part = f"【籌碼】{m_txt}{nd_txt}"
            else:
                chip_part = f"【功課必查】本股尚未入分點快取，請先跑 `test-branch {sym}` 或看籌碼K確認有無隔日沖鎖單與主5/主10方向"

            hw_items: List[str] = []
            if pb_key == "SPRING_VALUE":
                hw_items.append("查今年EPS是否為本業穩定獲利(非一次性業外)")
                hw_items.append("看月營收是否止跌回穩與公司派/大戶是否低檔吃貨")
            elif pb_key in ("BB_OPENING_CLEAN", "BB_OPENING_NEXTDAY"):
                hw_items.append("確認明早09:30前賣壓與是否站穩均價線")
            elif pb_key == "FLOOR_REBOUND":
                hw_items.append(f"確認投信是否已停止連賣，守住今日爆量低點 {f['low']}")
            elif pb_key in ("SHORT_NEXTDAY_EXHAUST", "SHORT_WAVE_DISTRIBUTION"):
                hw_items.append("開盤確認是否買盤竭盡/翻黑，若開布林轉強或過前高立刻放棄空單")
            if extra_notes:
                hw_items.extend(extra_notes)
            hw_txt = ("；" + "、".join(hw_items)) if hw_items else ""

            # Part 3: Action & Stop
            act_s = f"【操作】{pb_info['action']}"
            return f"{tech_s}\n{chip_part}{hw_txt}\n{act_s}"

        def _base_entry(strat_label: str, direction: str, score: float, pb_key: str, extra_notes: Optional[List[str]] = None) -> Dict[str, Any]:
            pb_info = _attach_playbook(playbooks, pb_key, None)
            full_guide = _build_dynamic_homework(pb_key, pb_info, extra_notes)
            return {
                "symbol": sym,
                "name": meta["name"],
                "industry_name": meta["industry_name"],
                "direction": direction,
                "strategy_label": strat_label,
                "score": round(score, 2),
                "close": f["close"],
                "change_pct": f["change_pct"],
                "vol_ratio_20": f["vol_ratio_20"],
                "season": f["season"],
                "bb_stage": f["bb_stage"],
                "stage": f["bb_stage"],
                "year_stage": f["year_stage"],
                "bias_m": f["bias_m"],
                "bias_y": f["bias_y"],
                "off_high": f["off_high"],
                "from_low": f["from_low"],
                "ma20": f["ma20"],
                "ma20_slope": f["ma20_slope"],
                "bw_pct": f["bw_pct"],
                "main_1": m1,
                "main_5": m5,
                "main_10": m10,
                "trust_net_lots": f["trust_net_lots"],
                "dividend_yield": round(float(dy), 1) if dy is not None else None,
                "pb_ratio": round(float(pb), 2) if pb is not None else None,
                "next_day_names": nd_names[:3],
                "risk_flags": list(risk_flags),
                "playbook_key": pb_info["playbook_key"],
                "playbook_title": pb_info["playbook_title"],
                "card_hint": pb_info["card_hint"],
                "action": full_guide,
            }

        # --- LONG STRATEGIES (exclude high-altitude general insider dump) ---
        if not insider_high_block:
            # 1. 剛開布林起漲
            if (
                bb_s_min < f["ma20_slope"] < bb_s_max
                and f["close"] >= f["upper"]
                and f["bw_rank"] > bb_bw_min
                and f["vol_ratio_20"] >= bb_vr_min
            ):
                sc_val = 4.5 + (1.2 if f["is_trumpet"] else 0.0) + (1.0 if f["vol_ratio_20"] >= 5.0 else 0.0) + (1.0 if is_main_trust_buy else 0.0)
                pb_key = "BB_OPENING_NEXTDAY" if has_nd_threat else "BB_OPENING_CLEAN"
                extras = [f"喇叭口展開"] if f["is_trumpet"] else []
                if nd_names:
                    extras.append(f"混入隔日沖({'、'.join(nd_names[:2])})")
                long_picks.append(_base_entry("剛開布林", "LONG", sc_val, pb_key, extras))

            # 2. 主投買集中（短中長主力同步正 + 投信買）
            elif is_main_trust_buy and f["close"] >= f["ma20"] and f["ma20_slope"] >= 0:
                sc_val = 4.2 + min(2.0, float(m5 or 0.0) / 5.0) + (0.8 if f["trust_buy_streak"] >= 3 else 0.0)
                extras = [f"投信連買{f['trust_buy_streak']}天"] if f["trust_buy_streak"] >= 2 else []
                long_picks.append(_base_entry("主投同買", "LONG", sc_val, "MAIN_TRUST_BUY", extras))

            # 3. 地板股急殺爆量承接（過濾僅1檔無量破底陷阱 & 階梯緩跌）
            elif (
                (f["close"] <= f["floor_price"] or f["close"] < f["lower"])
                and f["vol_ratio_20"] >= 2.0
                and f["is_red_k"]
                and not f["is_staircase_bleed"]
                and floor_break_count >= 2
            ):
                if f["trust_sell_streak"] >= 3:
                    long_picks.append(
                        _base_entry(
                            "地板(等投信)",
                            "WATCH",
                            3.0,
                            "FLOOR_ETF_WAIT",
                            [f"投信已連賣{f['trust_sell_streak']}天"],
                        )
                    )
                else:
                    sc_val = 3.8 + min(1.5, f["vol_ratio_20"] / 3.0)
                    long_picks.append(_base_entry("地板承接", "LONG", sc_val, "FLOOR_REBOUND", [f"爆量低點 {f['low']}"]))

            # 4. 平行上升通道沿軌（籌碼偏多）
            elif f["is_parallel_up"] and f["close"] >= f["ma20"] and (m5 is not None and m5 >= 2.0):
                sc_val = 3.4 + min(1.5, float(m5) / 6.0)
                long_picks.append(_base_entry("平行通道", "LONG", sc_val, "PARALLEL_CHANNEL_UP"))

            # 5. 春天低基期存股 (短線布林位階<4 不追高 + 長線春天/年位階<4.5 + 貼近或低於年線 乖年<=8% + 離年低<=1.4倍)
            elif (
                f["season"] == "春天"
                and f["bb_stage"] < sp_max_st
                and f["year_stage"] < 4.5
                and f["bias_y"] <= 8.0
                and f["from_low"] <= 1.40
                and (
                    (dy is not None and sp_min_y <= float(dy) <= sp_max_y)
                    or (pb is not None and 0 < float(pb) < low_pb)
                )
            ):
                sc_val = 3.2 + (1.0 if (pb is not None and float(pb) < low_pb) else 0.0) + (0.6 if (dy is not None and float(dy) >= 6.5) else 0.0)
                extras = []
                if dy is not None:
                    extras.append(f"殖利率{float(dy):.1f}%")
                if pb is not None:
                    extras.append(f"P/B {float(pb):.2f}")
                long_picks.append(_base_entry("春天存股", "LONG", sc_val, "SPRING_VALUE", extras))

        # --- SHORT / DISTRIBUTION ALERTS (exclude 主投買 & new highs & trumpet Bollinger breakouts!) ---
        if not is_main_trust_buy and not f["is_new_high"] and not f["is_trumpet"]:
            # 6a. 高檔反彈 >=3% + 隔日沖鎖單短空 (短線布林位階偏高或長線秋天高樓層)
            if f["change_pct"] >= 3.0 and has_nd_threat and (f["year_stage"] >= 6.5 or f["bb_stage"] >= 8.0 or f["season"] == "秋天"):
                extras = [f"前15大隔日沖({'、'.join(nd_names[:3])})"]
                if is_march_cover:
                    extras.append("3月融券強制回補季勿留波段空")
                short_picks.append(_base_entry("隔日沖短空", "SHORT", 4.6, "SHORT_NEXTDAY_EXHAUST", extras))

            # 6b. 真高檔大乖離 / 平行走平大帶寬上軌明顯無籌碼 / 大戶減散戶買
            else:
                overheated = (
                    (f["year_stage"] >= 7.0)
                    and (
                        (f["bias_m"] > b_m_hot and f["bias_y"] > 35.0)
                        or (f["bias_q"] > b_q_hot)
                        or (f["bias_y"] > b_y_hot)
                    )
                )
                tdcc_dist = tdcc is not None and tdcc.get("delta_400_pct") is not None and float(tdcc["delta_400_pct"]) <= -0.5
                chip_weak = (m5 is not None and m5 <= -3.0) or tdcc_dist or (len(b_metrics["retail_buy_names"]) >= 2)
                # Strict parallel flat wide band at upper edge (+8~+10+) with real main-force selling (m5 <= -3%)
                wide_upper_no_chip = (
                    f["is_parallel_flat"]
                    and (f["bw_pct"] > wide_bw)
                    and (f["bb_stage"] >= 8.0)
                    and (f["year_stage"] >= 6.0)
                    and (f["change_pct"] < 5.0)
                    and (m5 is not None and m5 <= -3.0)
                )
                if (overheated and chip_weak) or wide_upper_no_chip or (insider_high_block and f["year_stage"] >= 6.5):
                    extras = []
                    if overheated:
                        extras.append(f"真高檔大乖離(月{f['bias_m']:+.0f}%/年{f['bias_y']:+.0f}%)")
                    if tdcc_dist:
                        extras.append(f"大戶週減{float(tdcc['delta_400_pct']):+.1f}%")
                    if wide_upper_no_chip:
                        extras.append(f"平行走平大帶寬({f['bw_pct']:.0f}%)觸上軌且主5={m5:+.1f}%")
                    if is_march_cover:
                        extras.append("3月強制回補季嚴防軋空")
                    short_picks.append(_base_entry("高檔派發空", "SHORT", 4.1, "SHORT_WAVE_DISTRIBUTION", extras))

        # --- DISPOSAL RHYTHM RADAR ---
        if disp:
            try:
                d_now = dt.date.fromisoformat(trade_date)
                d_start = dt.date.fromisoformat(str(disp["start_date"]))
                d_end = dt.date.fromisoformat(str(disp["end_date"]))
                days_in = max(1, (d_now - d_start).days + 1)
                days_left = (d_end - d_now).days
            except ValueError:
                days_in, days_left = 1, 5
            if days_left <= 2 and f["close"] >= f["ma20"]:
                pb_key = "DISPOSAL_EXIT_WARN"
                phase = f"剩{max(0, days_left)}天出關"
            elif 4 <= days_in <= 12 and f["close"] <= f["ma20"]:
                pb_key = "DISPOSAL_IN_PULLBACK"
                phase = f"入關第{days_in}天回測"
            else:
                pb_key = "DISPOSAL_IN_PULLBACK" if f["close"] < f["ma20"] else "DISPOSAL_EXIT_WARN"
                phase = f"處置中(剩{max(0, days_left)}天)"
            disposal_alerts.append(
                {
                    "symbol": sym,
                    "name": meta["name"],
                    "close": f["close"],
                    "change_pct": f["change_pct"],
                    "phase": phase,
                    "end_date": str(disp["end_date"]),
                    **_attach_playbook(playbooks, pb_key),
                }
            )

        # --- TAIFEX STOCK FUTURES SPREAD RADAR ---
        fut = fut_map.get(sym)
        if fut and f["close"] > 0:
            fc = float(fut["futures_close"])
            spread_pct = round(((fc - f["close"]) / f["close"]) * 100.0, 2)
            if abs(spread_pct) >= fut_thresh:
                pb_key = "FUTURES_BACKWARDATION" if spread_pct <= -fut_thresh else "FUTURES_CONTANGO"
                futures_alerts.append(
                    {
                        "symbol": sym,
                        "name": meta["name"],
                        "contract": str(fut["contract_code"]),
                        "spot_close": f["close"],
                        "futures_close": fc,
                        "spread_pct": spread_pct,
                        "kind": "逆價差" if spread_pct < 0 else "正價差",
                        **_attach_playbook(playbooks, pb_key),
                    }
                )

    long_picks.sort(key=lambda x: (-x["score"], -x["vol_ratio_20"]))
    short_picks.sort(key=lambda x: (-x["score"], -abs(x["bias_m"])))
    futures_alerts.sort(key=lambda x: -abs(x["spread_pct"]))

    # Auto-fetch missing 1D/5D/10D broker branches for Xiaoge's shortlisted picks (cached in xiaoge.db, never writes to radar_db)
    auto_fetch_br = bool(sc.get("auto_fetch_missing_branches", True))
    max_live_br = int(sc.get("max_live_branch_fetch", 12))
    if auto_fetch_br and not skip_network and max_live_br > 0:
        need_live = [
            p
            for p in (long_picks[:10] + short_picks[:5])
            if p.get("main_1") is None and p.get("main_5") is None
        ][:max_live_br]
        if need_live:
            logger.info("Auto-fetching missing 1D/5D/10D broker branches for %d Xiaoge picks...", len(need_live))
            fetcher = XiaogeLiveBrokerFetcher()
            for p in need_live:
                sym = str(p["symbol"])
                if sym not in feat_cache:
                    continue
                _, f_item = feat_cache[sym]
                hist_dates = radar_db.get_symbol_history_df(sym, end_date=trade_date, limit=15)["trade_date"].astype(str).tolist()
                live_m = fetcher.fetch_metrics(sym, trade_date, hist_dates, f_item["vol_windows"])
                if not live_m:
                    continue
                xdb.upsert_cached_broker_metrics(sym, trade_date, live_m)
                p["main_1"] = live_m["main_1"]
                p["main_5"] = live_m["main_5"]
                p["main_10"] = live_m["main_10"]
                nd_list = live_m.get("next_day_names") or []
                nd_r = live_m.get("next_day_ratio")
                p["next_day_names"] = nd_list[:3]
                has_nd_live = (len(nd_list) >= 2) or (nd_r is not None and float(nd_r) >= 8.0)

                # Upgrade BB_OPENING_CLEAN -> BB_OPENING_NEXTDAY automatically if live branches caught next-day traders!
                if p.get("playbook_key") == "BB_OPENING_CLEAN" and has_nd_live:
                    pb_nd = _attach_playbook(playbooks, "BB_OPENING_NEXTDAY", None)
                    p["playbook_key"] = pb_nd["playbook_key"]
                    p["playbook_title"] = pb_nd["playbook_title"]
                    p["card_hint"] = pb_nd["card_hint"]
                    base_act = pb_nd["action"]
                else:
                    base_act = str((playbooks.get(p["playbook_key"]) or {}).get("action") or "")

                # Refresh the dynamic 3-line homework guide with real 主1/主5/主10 & next-day status
                m_txt = f"主1/5/10={live_m['main_1'] if live_m['main_1'] is not None else '—'}/{live_m['main_5'] if live_m['main_5'] is not None else '—'}/{live_m['main_10'] if live_m['main_10'] is not None else '—'}%"
                nd_txt = f"，注意隔日沖({'、'.join(nd_list[:3])} / {nd_r:.1f}%)" if nd_list else "，前15大無重度隔日沖"
                old_lines = str(p.get("action") or "").splitlines()
                tech_line = old_lines[0] if old_lines else ""
                p["action"] = f"{tech_line}\n【籌碼(即時補抓)】{m_txt}{nd_txt}\n【操作】{base_act}"

    return {
        "meta": {
            "trade_date": trade_date,
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "scanned_count": len(feat_cache),
            "floor_break_market_count": floor_break_count,
            "is_march_short_cover": is_march_cover,
            "red_envelope_event": red_env,
        },
        "long_picks": long_picks,
        "short_picks": short_picks,
        "disposal_alerts": disposal_alerts[:8],
        "futures_alerts": futures_alerts[:8],
        "insider_warnings": insider_warnings[:8],
    }


def build_demo_xiaoge_report(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministic demo report for offline Xiaoge card & playbook verification."""
    trade_date = dt.date.today().isoformat()
    pbs = cfg.get("_playbooks") or {}
    return {
        "meta": {
            "trade_date": trade_date,
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "scanned_count": 380,
            "floor_break_market_count": 6,
            "is_march_short_cover": False,
            "red_envelope_event": None,
        },
        "long_picks": [
            {
                "symbol": "3324",
                "name": "雙鴻",
                "direction": "LONG",
                "strategy_label": "剛開布林",
                "score": 6.7,
                "close": 880.0,
                "change_pct": 9.98,
                "vol_ratio_20": 3.4,
                "season": "夏天",
                "stage": 5.2,
                "bias_m": 8.4,
                "bias_y": 14.2,
                "ma20": 812.0,
                "main_1": 6.8,
                "main_5": 11.2,
                "main_10": 8.5,
                "trust_net_lots": 420,
                "dividend_yield": 2.4,
                "pb_ratio": 5.8,
                "next_day_names": ["凱基-台北", "富邦-嘉義"],
                "risk_flags": [],
                **_attach_playbook(pbs, "BB_OPENING_NEXTDAY", ["喇叭口展開", "混入隔日沖(凱基-台北、富邦-嘉義)"]),
            },
            {
                "symbol": "8299",
                "name": "群聯",
                "direction": "LONG",
                "strategy_label": "主投同買",
                "score": 6.2,
                "close": 1785.0,
                "change_pct": 6.2,
                "vol_ratio_20": 2.6,
                "season": "夏天",
                "stage": 6.1,
                "bias_m": 11.5,
                "bias_y": 28.4,
                "ma20": 1601.0,
                "main_1": 9.4,
                "main_5": 17.9,
                "main_10": 14.2,
                "trust_net_lots": 680,
                "dividend_yield": 3.1,
                "pb_ratio": 4.2,
                "next_day_names": [],
                "risk_flags": [],
                **_attach_playbook(pbs, "MAIN_TRUST_BUY", ["投信連買5天"]),
            },
            {
                "symbol": "2303",
                "name": "聯電",
                "direction": "LONG",
                "strategy_label": "春天存股",
                "score": 4.8,
                "close": 44.2,
                "change_pct": 1.1,
                "vol_ratio_20": 1.3,
                "season": "春天",
                "stage": 2.4,
                "bias_m": 1.2,
                "bias_y": -6.5,
                "ma20": 43.7,
                "main_1": 2.1,
                "main_5": 3.5,
                "main_10": 4.2,
                "trust_net_lots": 1200,
                "dividend_yield": 6.8,
                "pb_ratio": 1.45,
                "next_day_names": [],
                "risk_flags": [],
                **_attach_playbook(pbs, "SPRING_VALUE", ["殖利率6.8%", "P/B 1.45"]),
            },
            {
                "symbol": "6163",
                "name": "華電網",
                "direction": "LONG",
                "strategy_label": "地板承接",
                "score": 4.5,
                "close": 38.6,
                "change_pct": 2.4,
                "vol_ratio_20": 2.8,
                "season": "冬天",
                "stage": 1.8,
                "bias_m": -12.6,
                "bias_y": -18.0,
                "ma20": 44.2,
                "main_1": 4.5,
                "main_5": -1.2,
                "main_10": -3.0,
                "trust_net_lots": 0,
                "dividend_yield": 3.2,
                "pb_ratio": 1.9,
                "next_day_names": [],
                "risk_flags": [],
                **_attach_playbook(pbs, "FLOOR_REBOUND", ["爆量低點 36.8"]),
            },
        ],
        "short_picks": [
            {
                "symbol": "4931",
                "name": "新盛力",
                "direction": "SHORT",
                "strategy_label": "隔日沖短空",
                "score": 4.6,
                "close": 146.0,
                "change_pct": 9.8,
                "vol_ratio_20": 4.2,
                "season": "秋天",
                "stage": 8.8,
                "bias_m": 24.5,
                "bias_y": 82.0,
                "ma20": 117.3,
                "main_1": 4.1,
                "main_5": -2.4,
                "main_10": -4.8,
                "trust_net_lots": -120,
                "dividend_yield": 1.2,
                "pb_ratio": 6.4,
                "next_day_names": ["凱基-松山", "富邦-嘉義"],
                "risk_flags": [],
                **_attach_playbook(pbs, "SHORT_NEXTDAY_EXHAUST", ["前15大隔日沖(凱基-松山、富邦-嘉義)"]),
            },
            {
                "symbol": "4147",
                "name": "中裕",
                "direction": "SHORT",
                "strategy_label": "高檔派發空",
                "score": 4.1,
                "close": 96.5,
                "change_pct": -3.2,
                "vol_ratio_20": 1.9,
                "season": "秋天",
                "stage": 7.6,
                "bias_m": 32.4,
                "bias_y": 41.0,
                "ma20": 72.9,
                "main_1": -5.6,
                "main_5": -6.2,
                "main_10": -3.5,
                "trust_net_lots": -80,
                "dividend_yield": 0.0,
                "pb_ratio": 5.1,
                "next_day_names": [],
                "risk_flags": ["內部人一般轉讓(600張)"],
                **_attach_playbook(pbs, "SHORT_WAVE_DISTRIBUTION", ["大乖離(月+32%/年+41%)"]),
            },
        ],
        "disposal_alerts": [
            {
                "symbol": "3450",
                "name": "聯鈞",
                "close": 272.0,
                "change_pct": -2.8,
                "phase": "入關第6天回測",
                "end_date": "2027-01-05",
                **_attach_playbook(pbs, "DISPOSAL_IN_PULLBACK"),
            },
            {
                "symbol": "3081",
                "name": "聯亞",
                "close": 428.0,
                "change_pct": 5.1,
                "phase": "剩1天出關",
                "end_date": "2026-12-30",
                **_attach_playbook(pbs, "DISPOSAL_EXIT_WARN"),
            },
        ],
        "futures_alerts": [
            {
                "symbol": "2317",
                "name": "鴻海",
                "contract": "DHF",
                "spot_close": 215.0,
                "futures_close": 212.4,
                "spread_pct": -1.21,
                "kind": "逆價差",
                **_attach_playbook(pbs, "FUTURES_BACKWARDATION"),
            }
        ],
        "insider_warnings": [
            {"symbol": "4147", "name": "中裕", "close": 96.5, "total_lots": 600, "declare_date": trade_date}
        ],
    }
