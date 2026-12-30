"""Deterministic Mode-A Single-Stock Diagnosis Engine for `bot/`.

Synthesizes all 3 Monorepo frameworks into one unified, plain-language report
with ZERO external LLM API keys required:
  1. Technical & Dual-Stage (小哥短線布林位階 -10~+10 + 長線52週年位階/四季 + 保羅哥週/月動能)
  2. Chips & 5-Pillar Branches (三大法人、投信連買、主1/主5/主10、隔日沖/短沖/散戶、集保400張+)
  3. Fundamentals & Event Radar (月營收加速、殖利率/PB、處置股階段、內部人一般交易轉讓、期現價差、券資比)
  4. Plain-Language Verdict, Key Price Ladder & Next-Day Action Script
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


def _safe_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    if val is None:
        return default
    try:
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return default


def _fmt_num(val: Optional[float], decimals: int = 1, plus: bool = False, suffix: str = "") -> str:
    if val is None:
        return "無資料"
    sign = "+" if (plus and val > 0) else ""
    return f"{sign}{val:.{decimals}f}{suffix}"


def _calc_trust_streak(series: pd.Series) -> int:
    """Positive int = consecutive net buy days; negative int = consecutive net sell days."""
    vals = [int(v or 0) for v in series.tolist()]
    if not vals or vals[-1] == 0:
        return 0
    direction = 1 if vals[-1] > 0 else -1
    streak = 0
    for v in reversed(vals):
        if direction > 0 and v > 0:
            streak += 1
        elif direction < 0 and v < 0:
            streak -= 1
        else:
            break
    return streak


def _find_last_friday_close(df: pd.DataFrame) -> Optional[float]:
    """Return the close price of the most recent completed Friday (prior to latest week)."""
    if df.empty or len(df) < 6:
        return None
    try:
        latest_d = dt.date.fromisoformat(str(df["trade_date"].iloc[-1]))
        latest_iso = latest_d.isocalendar()[:2]
        for idx in range(len(df) - 2, -1, -1):
            d = dt.date.fromisoformat(str(df["trade_date"].iloc[idx]))
            if d.isocalendar()[:2] < latest_iso:
                return round(float(df["close"].iloc[idx]), 2)
    except Exception:
        pass
    return round(float(df["close"].iloc[-6]), 2)


def _describe_disposal_stage(disposal: Dict[str, Any], ref_date_str: str) -> str:
    try:
        ref = dt.date.fromisoformat(ref_date_str)
        sd = dt.date.fromisoformat(str(disposal["start_date"]))
        ed = dt.date.fromisoformat(str(disposal["end_date"]))
        days_in = (ref - sd).days + 1
        days_left = (ed - ref).days
        if days_in <= 0:
            return f"即將入關 ({sd}~{ed})：入關前上通道偏空，切忌追高"
        if days_left <= 2:
            return f"即將出關 ({sd}~{ed}，剩 {max(0, days_left)} 天)：若期間已大漲，出關前後留意調節賣壓"
        if 4 <= days_in <= 10:
            return f"關禁閉中段 ({sd}~{ed}，第 {days_in} 天)：急殺打到下通道反而是低接觀察點"
        return f"處置管制中 ({sd}~{ed}，第 {days_in} 天)：流動性受限，嚴守 10% 停損"
    except Exception:
        return f"處置管制中 ({disposal.get('start_date')}~{disposal.get('end_date')})"


def build_demo_bundle(symbol: str = "9999") -> Dict[str, Any]:
    """Build a realistic offline synthetic stock bundle for `--demo` verification."""
    rng = np.random.default_rng(42)
    n = 130
    end_day = dt.date(2026, 12, 29)
    dates: List[str] = []
    cur = end_day
    while len(dates) < n:
        if cur.weekday() < 5:
            dates.append(cur.isoformat())
        cur -= dt.timedelta(days=1)
    dates.reverse()

    # Base consolidation -> recent Bollinger trumpet breakout!
    prices = [142.0]
    for i in range(1, n):
        if i < 105:
            drift = 0.05 + rng.normal(0, 1.3)
        elif i < 124:
            drift = 0.25 + rng.normal(0, 0.8)
        else:
            drift = 2.6 + rng.normal(0, 0.9)
        prices.append(max(90.0, prices[-1] + drift))

    rows = []
    for i, d_str in enumerate(dates):
        c = round(prices[i], 2)
        prev_c = prices[i - 1] if i > 0 else c
        o = round(prev_c + rng.normal(0, 0.8), 2)
        h = round(max(o, c) + abs(rng.normal(0.8, 0.6)), 2)
        l = round(min(o, c) - abs(rng.normal(0.8, 0.6)), 2)
        base_v = 3_200_000 if i < 124 else 8_600_000
        vol = int(max(500_000, base_v + rng.normal(0, 650_000)))
        chg = round(((c - prev_c) / prev_c) * 100.0, 2) if i > 0 else 0.0
        trust = int(rng.integers(150_000, 520_000)) if i >= 125 else int(rng.integers(-120_000, 150_000))
        foreign = int(rng.integers(300_000, 1_100_000)) if i >= 126 else int(rng.integers(-400_000, 400_000))
        dealer = int(rng.integers(-80_000, 160_000))
        rows.append(
            {
                "trade_date": d_str,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": vol,
                "turnover": round(c * vol, 1),
                "change_pct": chg,
                "foreign_net": foreign,
                "trust_net": trust,
                "dealer_net": dealer,
                "short_margin_ratio": 14.8,
            }
        )
    df = pd.DataFrame(rows)
    last_c = float(df["close"].iloc[-1])
    prev_c = float(df["close"].iloc[-2])

    return {
        "meta": {
            "symbol": symbol,
            "name": "範例AI散熱",
            "market": "TPEX",
            "industry_name": "電子零組件",
            "is_us": False,
        },
        "trade_date": dates[-1],
        "df": df,
        "live_quote": {
            "yahoo_symbol": f"{symbol}.TWO",
            "price": last_c,
            "prev_close": prev_c,
            "change_pct": round(((last_c - prev_c) / prev_c) * 100.0, 2),
            "volume": int(df["volume"].iloc[-1]),
            "market_state": "CLOSED",
        },
        "themes": ["AI伺服器散熱", "水冷模組"],
        "tdcc": {"data_date": "2026-12-24", "pct_400_plus": 62.4, "delta_400_pct": 1.35},
        "revenue": {"ym": "2026-11", "yoy_pct": 38.6, "cum_yoy_pct": 24.2},
        "valuation": {"dividend_yield": 3.4, "pe_ratio": 21.5, "pb_ratio": 3.12},
        "disposal": None,
        "insider": None,
        "futures": {"contract_code": "DEMO", "futures_close": round(last_c * 1.004, 2)},
        "turnover_days_20d": 6,
        "broker": {
            "main_1": 11.4,
            "main_5": 8.2,
            "main_10": 5.6,
            "next_day_ratio": 3.2,
            "next_day_names": ["凱基-台北"],
            "intraday_names": ["摩根大通", "凱基-台北"],
            "retail_buy_names": [],
            "source": "demo",
        },
    }


def analyze_stock_bundle(bundle: Dict[str, Any]) -> Dict[str, Any]:
    """Compute unified technical, chip, fundamental, and actionable playbooks."""
    meta = bundle["meta"]
    sym = str(meta["symbol"])
    name = str(meta.get("name") or sym)
    is_us = bool(meta.get("is_us", False))
    df: pd.DataFrame = bundle["df"].copy()

    if df.empty or len(df) < 5:
        return {
            "ok": False,
            "error": f"找不到 {sym} ({name}) 的足夠歷史 K 線資料，請確認股票代號是否正確或網路連線狀態。",
            "meta": meta,
        }

    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
    df = df[df["close"] > 0].reset_index(drop=True)
    if len(df) < 5:
        return {"ok": False, "error": f"{sym} 有效收盤價筆數不足。", "meta": meta}

    # Merge live quote cleanly if it represents a newer intraday tick
    live_q = bundle.get("live_quote") or {}
    last_bar_close = float(df["close"].iloc[-1])
    prev_bar_close = float(df["close"].iloc[-2]) if len(df) >= 2 else last_bar_close
    live_price = _safe_float(live_q.get("price"))
    market_state = str(live_q.get("market_state") or "").upper()
    is_intraday = market_state in ("REGULAR", "PRE", "POST")
    price = live_price if (live_price and live_price > 0) else last_bar_close
    # Always compute daily change against the true prior trading bar's close
    change_pct = round(((price - prev_bar_close) / prev_bar_close) * 100.0, 2) if prev_bar_close > 0 else 0.0

    # Technical indicator series on DataFrame
    df["ma5"] = df["close"].rolling(5).mean()
    df["ma10"] = df["close"].rolling(10).mean()
    df["ma20"] = df["close"].rolling(20).mean()
    df["ma60"] = df["close"].rolling(60).mean()
    df["std20"] = df["close"].rolling(20).std(ddof=0)
    df["bb_upper"] = df["ma20"] + 2.0 * df["std20"]
    df["bb_lower"] = df["ma20"] - 2.0 * df["std20"]
    df["vol_ma20"] = df["volume"].rolling(20).mean()

    ma5 = _safe_float(df["ma5"].iloc[-1], price)
    ma10 = _safe_float(df["ma10"].iloc[-1], price)
    ma20 = _safe_float(df["ma20"].iloc[-1], price)
    ma60 = _safe_float(df["ma60"].iloc[-1])
    ma240 = _safe_float(df["close"].tail(240).mean()) if len(df) >= 60 else None
    std20 = _safe_float(df["std20"].iloc[-1], 0.0) or 0.0
    bb_upper = _safe_float(df["bb_upper"].iloc[-1], price)
    bb_lower = _safe_float(df["bb_lower"].iloc[-1], price)

    # 20MA 5-day slope (%)
    ma20_prev5 = _safe_float(df["ma20"].iloc[-6]) if len(df) >= 26 else None
    ma20_slope = round(((ma20 - ma20_prev5) / ma20_prev5) * 100.0, 2) if (ma20 and ma20_prev5 and ma20_prev5 > 0) else 0.0

    # Bollinger Bandwidth & Trumpet vs Parallel shape
    bw_pct = round(((bb_upper - bb_lower) / ma20) * 100.0, 1) if (ma20 and ma20 > 0) else 0.0
    is_trumpet = False
    is_parallel_wide = False
    if len(df) >= 26:
        up_prev5 = _safe_float(df["bb_upper"].iloc[-6])
        lo_prev5 = _safe_float(df["bb_lower"].iloc[-6])
        if up_prev5 and lo_prev5 and ma20_prev5 and ma20_prev5 > 0:
            bw_prev5 = ((up_prev5 - lo_prev5) / ma20_prev5) * 100.0
            is_trumpet = (bb_upper > up_prev5 * 1.005) and (bb_lower <= lo_prev5 * 1.002) and (bw_pct > bw_prev5 * 1.08)
            is_parallel_wide = (bw_pct >= 18.0) and (not is_trumpet) and (abs(ma20_slope) <= 1.2)

    # Dual-Stage Indicators:
    # 1) Short-term Bollinger Stage (-10 ~ +10+, matching 小哥軟體)
    if std20 > 1e-6:
        bb_stage = round(((price - ma20) / (2.0 * std20)) * 10.0, 1)
    else:
        bb_stage = 0.0

    # 2) Long-term 52-week Year Stage (0 ~ 10) + Biases + High/Low ratios
    high_1y = float(df["high"].tail(240).max())
    low_1y = float(df["low"].tail(240).min())
    year_stage = round(((price - low_1y) / max(0.01, high_1y - low_1y)) * 10.0, 1)
    from_high_pct = round(((price - high_1y) / high_1y) * 100.0, 1) if high_1y > 0 else 0.0
    from_low_mult = round(price / low_1y, 2) if low_1y > 0 else 1.0

    bias_m = round(((price - ma20) / ma20) * 100.0, 1) if (ma20 and ma20 > 0) else 0.0
    bias_q = round(((price - ma60) / ma60) * 100.0, 1) if (ma60 and ma60 > 0) else None
    bias_y = round(((price - ma240) / ma240) * 100.0, 1) if (ma240 and ma240 > 0) else None

    # Four Seasons lifecycle
    if ma60 is not None:
        if price >= ma20 and (ma20 >= ma60 or price >= ma60):
            if year_stage <= 4.5 and (bias_y is None or bias_y <= 15.0):
                season = "春天（低基期轉強）"
            else:
                season = "夏天（多頭主升段）"
        elif price < ma20 and (ma20 >= ma60 or year_stage >= 6.0):
            season = "秋天（高檔轉弱警戒）"
        else:
            season = "冬天（空頭弱勢整理）"
    else:
        season = "多方排列" if price >= ma20 else "均線下方"

    # Volume Ratio & Paul Momentum
    vol_ma20 = _safe_float(df["vol_ma20"].iloc[-1], 0.0) or 0.0
    eff_vol = int(live_q.get("volume") or 0) if (is_intraday and int(live_q.get("volume") or 0) > 0) else int(df["volume"].iloc[-1])
    vol_ratio = round(eff_vol / vol_ma20, 2) if vol_ma20 > 0 else 1.0

    ret_5d = round(((price / float(df["close"].iloc[-6])) - 1.0) * 100.0, 1) if len(df) >= 6 else 0.0
    ret_20d = round(((price / float(df["close"].iloc[-21])) - 1.0) * 100.0, 1) if len(df) >= 21 else 0.0
    last_friday_close = _find_last_friday_close(df)
    near_1y_high = from_high_pct >= -3.0

    # Chips & Institutional (TW only)
    broker = bundle.get("broker") or {}
    m1 = _safe_float(broker.get("main_1"))
    m5 = _safe_float(broker.get("main_5"))
    m10 = _safe_float(broker.get("main_10"))
    nd_ratio = _safe_float(broker.get("next_day_ratio"))
    nd_names: List[str] = list(broker.get("next_day_names") or [])
    intra_names: List[str] = list(broker.get("intraday_names") or [])
    retail_names: List[str] = list(broker.get("retail_buy_names") or [])
    broker_source = str(broker.get("source") or "none")

    f_lots: Optional[int] = None
    t_lots: Optional[int] = None
    d_lots: Optional[int] = None
    inst_date: Optional[str] = None
    trust_streak = 0
    short_margin_ratio: Optional[float] = None
    if not is_us and "foreign_net" in df.columns:
        # Check latest bar first; if today was fetched via Yahoo before 18:00 sync, fall back to prior bar
        for offset in (1, 2):
            if len(df) < offset:
                break
            row_i = df.iloc[-offset]
            raw_f = int(row_i["foreign_net"] or 0)
            raw_t = int(row_i["trust_net"] or 0)
            raw_d = int(row_i["dealer_net"] or 0)
            if not (raw_f == 0 and raw_t == 0 and raw_d == 0):
                f_lots = int(round(raw_f / 1000.0))
                t_lots = int(round(raw_t / 1000.0))
                d_lots = int(round(raw_d / 1000.0))
                inst_date = str(row_i["trade_date"])
                trust_streak = _calc_trust_streak(df["trust_net"].iloc[: len(df) - offset + 1])
                break
        for offset in (1, 2):
            if len(df) < offset:
                break
            smr = _safe_float(df["short_margin_ratio"].iloc[-offset])
            if smr and smr > 0:
                short_margin_ratio = round(smr, 1)
                break

    # Fundamentals & Event Radar
    rev = bundle.get("revenue")
    val = bundle.get("valuation")
    disp = bundle.get("disposal")
    ins = bundle.get("insider")
    fut = bundle.get("futures")
    tdcc = bundle.get("tdcc")
    turnover_days = int(bundle.get("turnover_days_20d") or 0)

    fut_spread_pct: Optional[float] = None
    if fut and _safe_float(fut.get("futures_close")) and price > 0:
        fut_spread_pct = round(((float(fut["futures_close"]) - price) / price) * 100.0, 2)

    rev_accelerating = False
    if rev and _safe_float(rev.get("yoy_pct")) is not None and _safe_float(rev.get("cum_yoy_pct")) is not None:
        rev_accelerating = (float(rev["yoy_pct"]) > float(rev["cum_yoy_pct"])) and (float(rev["yoy_pct"]) >= 10.0)

    div_yield = _safe_float((val or {}).get("dividend_yield"))
    pb_ratio = _safe_float((val or {}).get("pb_ratio"))
    pe_ratio = _safe_float((val or {}).get("pe_ratio"))

    # ------------------------------------------------------------------
    # Risk Flags & Bullish Signals Scoring
    # ------------------------------------------------------------------
    risk_flags: List[str] = []
    bull_signals: List[str] = []

    if ins:
        above_y_txt = "（且股價在年線之上，殺傷力高！）" if (bias_y is not None and bias_y > 0) else ""
        risk_flags.append(f"內部人近期申報一般交易轉讓 {ins['total_lots']:,} 張{above_y_txt}")
    if disp:
        risk_flags.append(_describe_disposal_stage(disp, str(bundle["trade_date"])))
    if nd_ratio is not None and nd_ratio >= 8.0:
        risk_flags.append(f"重度隔日沖介入 ({nd_ratio:.1f}%：{', '.join(nd_names[:3])})，明日開盤提防倒貨")
    elif nd_ratio is not None and nd_ratio >= 3.0 and nd_names:
        risk_flags.append(f"輕中度隔日沖現身 ({nd_ratio:.1f}%：{', '.join(nd_names[:2])})，早盤勿盲目追高")
    if retail_names and (m5 is not None and m5 <= 0):
        risk_flags.append(f"主力偏賣＋散戶指標接盤 ({', '.join(retail_names[:3])})")
    if div_yield is not None and div_yield > 80.0:
        risk_flags.append(f"異常高殖利率 ({div_yield:.1f}% > 80%)，提防一次性配息或獲利不可持續")
    if bias_m >= 28.0 or (bias_y is not None and bias_y >= 90.0):
        risk_flags.append(f"正乖離過大（乖月 {bias_m:+.1f}% / 乖年 {_fmt_num(bias_y, 1, True, '%')}），追高風險大")
    if trust_streak <= -3:
        risk_flags.append(f"投信連續賣超 {abs(trust_streak)} 天，留意是否遭 ETF 剔除調節")

    # Bullish signals
    is_bollinger_breakout = (0.05 <= ma20_slope <= 2.5) and (price >= bb_upper * 0.995) and (bw_pct >= 8.0) and (vol_ratio >= 1.35)
    if is_bollinger_breakout:
        shape_note = "（喇叭口張開）" if is_trumpet else ""
        bull_signals.append(f"剛開布林起漲突破{shape_note}，月線斜率 {ma20_slope:+.2f}%、均量比 {vol_ratio:.1f}x")
    if ret_5d >= 12.0 and price >= ma20 and (ma60 is None or ma20 >= ma60):
        bull_signals.append(f"保羅哥動能強勢（近5日 {ret_5d:+.1f}% / 近20日 {ret_20d:+.1f}%）")
    if near_1y_high and price >= ma20:
        bull_signals.append("股價逼近或創近一年新高，上方套牢壓力輕")
    if m1 is not None and m5 is not None and m10 is not None and m1 > 0 and m5 > 0 and m10 > 0:
        bull_signals.append(f"短中天期主力同步集中（主1 {m1:+.1f}% / 主5 {m5:+.1f}% / 主10 {m10:+.1f}%）")
    elif m5 is not None and m5 >= 5.0:
        bull_signals.append(f"5日波段主力偏多吸籌（主5 {m5:+.1f}%）")
    if trust_streak >= 2:
        bull_signals.append(f"投信連續買超 {trust_streak} 天（今日 {_fmt_num(float(t_lots) if t_lots is not None else None, 0, True, '張')}）")
    if rev_accelerating and rev:
        bull_signals.append(f"月營收加速成長（單月 YoY {float(rev['yoy_pct']):+.1f}% > 累計 {float(rev['cum_yoy_pct']):+.1f}%）")
    if short_margin_ratio is not None and short_margin_ratio >= 30.0:
        bull_signals.append(f"券資比達 {short_margin_ratio:.1f}% (>=30%)，具實質軋空潛力")
    if turnover_days >= 3:
        bull_signals.append(f"近月 {turnover_days} 天上榜全市場成交值前20，屬主流大錢池")

    # ------------------------------------------------------------------
    # Unified Verdict & Plain-Language Action Script
    # ------------------------------------------------------------------
    fatal_short_flag = bool(ins and bias_y is not None and bias_y > 0)
    heavy_overheat_dump = (
        (bb_stage >= 8.5 or bias_m >= 28.0 or is_parallel_wide)
        and (not is_trumpet)
        and (
            (nd_ratio is not None and nd_ratio >= 10.0)
            or (m5 is not None and m5 <= -3.0)
            or (trust_streak <= -3)
        )
    )

    if fatal_short_flag or heavy_overheat_dump:
        verdict = "高檔警戒／防隔日沖與出貨"
        verdict_color = "#f85149"
        action_lines = [
            f"現價 {price:.2f} 處於高檔或面臨籌碼派發（布林位階 {bb_stage:+.1f} / 52週年位階 {year_stage:.1f}），切忌追多！",
            "多單持有者宜趁盤中拉高或反彈遇壓力區分批減碼；若跌破 10MA ({:.2f}) 或月線 ({:.2f}) 應果斷退場。".format(ma10, ma20),
            "若評估短空：須等隔日早盤買盤竭盡翻弱再動作，嚴設「創當日新高或漲停板立刻停損」，且避開券資比 >= 30% 的軋空股。",
        ]
    elif is_bollinger_breakout or (ret_5d >= 12.0 and price >= ma20 and (ma60 is None or ma20 >= ma60) and vol_ratio >= 1.2):
        verdict = "偏多起漲（強勢突破）"
        verdict_color = "#3fb950"
        nd_warn = "因已有隔日沖進駐，明日早盤切勿開高硬追，務必等開盤賣壓消化、盤中翻黑「綠下」不破支撐再分批承接。" if (nd_ratio and nd_ratio >= 3.0) else "明日優先觀察盤中翻黑「綠下」或回測 5MA ({:.2f}) 承接，勝率高於開盤追高。".format(ma5)
        action_lines = [
            f"技術面呈現多頭強勢發動（布林位階 {bb_stage:+.1f}、量比 {vol_ratio:.1f}x），屬右側順勢標的。",
            nd_warn,
            f"波段防守：短線守 5MA/10MA ({ma5:.2f} / {ma10:.2f})，波段底線守月線 20MA ({ma20:.2f}) 或上週五收盤 ({_fmt_num(last_friday_close, 2)})，跌破即依紀律減碼。",
        ]
    elif price >= ma20 and (ma60 is None or ma20 >= ma60):
        verdict = "偏多趨勢（拉回找買點）"
        verdict_color = "#58a6ff"
        if bb_stage >= 7.5:
            entry_hint = f"目前布林位階偏高 ({bb_stage:+.1f})，不建議直接追價，等拉回 5MA ({ma5:.2f}) 或布林位階回落至 0~+4 區間再評估。"
        else:
            entry_hint = f"目前沿均線多頭架構行進（布林位階 {bb_stage:+.1f}），可關注拉回 5MA/10MA ({ma5:.2f} / {ma10:.2f}) 量縮不破之承接點。"
        action_lines = [
            entry_hint,
            f"多單防守點設月線 20MA ({ma20:.2f})，單筆最大硬停損控制在 -10% ({price * 0.90:.2f}) 以內。",
            "進場前確認投信與波段主力（主5）未轉賣，若出現利多不漲開高走低須立即減碼。",
        ]
    elif season.startswith("春天") and bb_stage < 4.0 and year_stage <= 4.5 and (
        (div_yield is not None and 5.0 <= div_yield <= 80.0) or (pb_ratio is not None and pb_ratio <= 0.8)
    ):
        verdict = "低基期存股觀察（春天）"
        verdict_color = "#39c5cf"
        action_lines = [
            f"長線位階偏低（52週年位階 {year_stage:.1f}、離年低 {from_low_mult:.2f} 倍）且具殖利率/淨值保護，適合長線分批存股佈局。",
            f"不適合短線追高殺低；若見公司派/波段主力持續吃貨，可在月線 ({ma20:.2f}) 附近分批承接。",
            "注意除息前後基本面是否延續，避免落入一次性獲利的高殖利率陷阱。",
        ]
    elif bb_stage <= -8.0:
        verdict = "跌深乖離（等爆量止跌）"
        verdict_color = "#d29922"
        action_lines = [
            f"短線已打至布林下軌地板區（布林位階 {bb_stage:+.1f}），但切忌只因位階低就盲目摸底！",
            "操作前提：必須看到「急殺爆大量承接＋收紅 K」且投信/主力賣壓結束才考慮小部位搶反彈；若屬無量階梯式緩跌請直接略過。",
            f"短線反彈先看回測 0 軸月線 ({ma20:.2f}) 調節（下降月線屬有尊嚴賣點），跌破近期急殺低點立刻停損。",
        ]
    else:
        verdict = "震盪／弱勢觀望"
        verdict_color = "#8b949e"
        action_lines = [
            f"目前股價位於月線 ({ma20:.2f}) 下方或結構偏弱（{season}），尚未出現明確右肩攻擊訊號。",
            "空手者建議保持觀望、將資金留給強勢主流族群；持股者若反彈遇下降月線無力站回，應依紀律逢彈減碼。",
            f"若後續帶量（均量比 > 2x）站回月線 ({ma20:.2f}) 且主5翻正，再重新納入追蹤。",
        ]

    # Append honest data-freshness homework notes
    homework_notes: List[str] = []
    if not is_us and broker_source == "none":
        homework_notes.append("目前尚未取得今日公開分點表（通常 17:30~18:00 後公布），盤後請再次查詢確認主力與隔日沖。")
    if not is_us and f_lots is None:
        homework_notes.append("今日三大法人資料尚未同步完成，盤後請留意投信與外資最新動向。")
    if is_intraday:
        homework_notes.append("目前為盤中即時報價，均量比與 K 棒型態尚未收盤定型，請搭配收盤確認。")

    # ------------------------------------------------------------------
    # Structured 4-Section Summary Dict
    # ------------------------------------------------------------------
    levels = {
        "price": round(price, 2),
        "ma5": round(ma5, 2),
        "ma10": round(ma10, 2),
        "ma20": round(ma20, 2),
        "ma60": round(ma60, 2) if ma60 is not None else None,
        "bb_upper": round(bb_upper, 2),
        "bb_lower": round(bb_lower, 2),
        "last_friday_close": last_friday_close,
        "hard_stop_10pct": round(price * 0.90, 2),
    }

    return {
        "ok": True,
        "meta": meta,
        "trade_date": str(bundle["trade_date"]),
        "is_intraday": is_intraday,
        "is_us": is_us,
        "price": round(price, 2),
        "change_pct": round(change_pct, 2),
        "verdict": verdict,
        "verdict_color": verdict_color,
        "technical": {
            "bb_stage": bb_stage,
            "year_stage": year_stage,
            "season": season,
            "ma20_slope": ma20_slope,
            "bw_pct": bw_pct,
            "is_trumpet": is_trumpet,
            "is_parallel_wide": is_parallel_wide,
            "bias_m": bias_m,
            "bias_q": bias_q,
            "bias_y": bias_y,
            "from_high_pct": from_high_pct,
            "from_low_mult": from_low_mult,
            "vol_ratio": vol_ratio,
            "ret_5d": ret_5d,
            "ret_20d": ret_20d,
        },
        "chips": {
            "foreign_lots": f_lots,
            "trust_lots": t_lots,
            "dealer_lots": d_lots,
            "inst_date": inst_date,
            "trust_streak": trust_streak,
            "short_margin_ratio": short_margin_ratio,
            "main_1": m1,
            "main_5": m5,
            "main_10": m10,
            "next_day_ratio": nd_ratio,
            "next_day_names": nd_names,
            "intraday_names": intra_names,
            "retail_buy_names": retail_names,
            "broker_source": broker_source,
            "broker_date": broker.get("broker_date"),
            "tdcc": tdcc,
            "turnover_days_20d": turnover_days,
        },
        "fundamentals": {
            "themes": bundle.get("themes") or [],
            "revenue": rev,
            "rev_accelerating": rev_accelerating,
            "dividend_yield": div_yield,
            "pe_ratio": pe_ratio,
            "pb_ratio": pb_ratio,
            "disposal": disp,
            "insider": ins,
            "futures": fut,
            "futures_spread_pct": fut_spread_pct,
        },
        "levels": levels,
        "bull_signals": bull_signals,
        "risk_flags": risk_flags,
        "action_lines": action_lines,
        "homework_notes": homework_notes,
        "df": df,
    }


def format_telegram_report(diag: Dict[str, Any]) -> Tuple[str, str]:
    """Return `(photo_caption, full_text_report)` formatted cleanly for Telegram mobile reading."""
    meta = diag["meta"]
    sym = meta["symbol"]
    name = meta.get("name") or sym
    tech = diag["technical"]
    chips = diag["chips"]
    fund = diag["fundamentals"]
    lv = diag["levels"]
    tag_live = "（盤中即時）" if diag["is_intraday"] else f"（{diag['trade_date']}）"

    # 1. Compact photo caption (always < 400 chars so Telegram never rejects)
    caption = (
        f"【{sym} {name}】{tag_live}\n"
        f"現價：{diag['price']:.2f} ({diag['change_pct']:+.2f}%) ｜ 判讀：{diag['verdict']}\n"
        f"短線布林位階：{tech['bb_stage']:+.1f} ｜ 52週年位階：{tech['year_stage']:.1f} ({tech['season'][:2]})\n"
        f"主5集中度：{_fmt_num(chips['main_5'], 1, True, '%')} ｜ 隔日沖：{_fmt_num(chips['next_day_ratio'], 1, False, '%')} ｜ 量比：{tech['vol_ratio']:.1f}x"
    )

    # 2. Full structured 4-section plain-language analysis
    lines: List[str] = [
        f"══ {sym} {name} 綜合健檢報告 ══",
        f"綜合結論：【{diag['verdict']}】",
    ]
    if fund["themes"]:
        lines.append(f"細族群：{' / '.join(fund['themes'][:4])}")

    # Section 1: Technical & Dual-Stage
    shape_txt = "喇叭開口擴張" if tech["is_trumpet"] else ("平行大帶寬" if tech["is_parallel_wide"] else "一般通道")
    lines.extend(
        [
            "",
            "【一、技術面與雙位階】",
            f"• 短線布林位階：{tech['bb_stage']:+.1f}（0=月線, +10=上軌, -10=下軌）",
            f"• 長線52週位階：{tech['year_stage']:.1f} / 10 ｜ {tech['season']}",
            f"• 布林結構：{shape_txt}（帶寬 {tech['bw_pct']:.1f}% / 月線斜率 {tech['ma20_slope']:+.2f}%）",
            f"• 乖離與動能：乖月 {tech['bias_m']:+.1f}% / 乖年 {_fmt_num(tech['bias_y'], 1, True, '%')} ｜ 5日 {tech['ret_5d']:+.1f}% / 20日 {tech['ret_20d']:+.1f}%",
            f"• 距年高/年低：離年高 {tech['from_high_pct']:+.1f}% ｜ 離年低 {tech['from_low_mult']:.2f} 倍 ｜ 均量比 {tech['vol_ratio']:.1f}x",
        ]
    )

    # Section 2: Chips & Branches
    if not diag["is_us"]:
        lines.append("")
        lines.append("【二、籌碼與分點透視】")
        if chips["foreign_lots"] is not None:
            t_str = f"（連買{chips['trust_streak']}天）" if chips["trust_streak"] >= 2 else (
                f"（連賣{abs(chips['trust_streak'])}天）" if chips["trust_streak"] <= -2 else ""
            )
            inst_d_tag = f" [{chips['inst_date']}]" if (chips.get("inst_date") and chips["inst_date"] != diag["trade_date"]) else ""
            lines.append(
                f"• 三大法人{inst_d_tag}：外資 {chips['foreign_lots']:+,d} / 投信 {chips['trust_lots']:+,d}{t_str} / 自營 {chips['dealer_lots']:+,d} 張"
            )
        else:
            lines.append("• 三大法人：尚未取得今日法人明細")

        br_d_tag = f" · {chips['broker_date']}" if (chips.get("broker_date") and chips["broker_date"] != diag["trade_date"]) else ""
        lines.append(
            f"• 主力集中度：主1 {_fmt_num(chips['main_1'], 1, True, '%')} / 主5 {_fmt_num(chips['main_5'], 1, True, '%')} / 主10 {_fmt_num(chips['main_10'], 1, True, '%')}（來源：{chips['broker_source']}{br_d_tag}）"
        )
        nd_who = f" ({', '.join(chips['next_day_names'][:3])})" if chips["next_day_names"] else ""
        lines.append(f"• 隔日沖佔比：{_fmt_num(chips['next_day_ratio'], 1, False, '%')}{nd_who}")
        if chips["intraday_names"]:
            lines.append(f"• 短沖/當沖活躍：{', '.join(chips['intraday_names'][:4])}")
        if chips["retail_buy_names"]:
            lines.append(f"• 散戶指標買超：{', '.join(chips['retail_buy_names'][:4])}")
        if chips["tdcc"]:
            td = chips["tdcc"]
            d_txt = f" ({td['delta_400_pct']:+.2f}%)" if td.get("delta_400_pct") is not None else ""
            lines.append(f"• 集保400張+大戶：{td['pct_400_plus']:.1f}%{d_txt} ({td['data_date']})")
        if chips["short_margin_ratio"] is not None:
            lines.append(f"• 券資比：{chips['short_margin_ratio']:.1f}%{'（>=30%具軋空潛力）' if chips['short_margin_ratio'] >= 30 else ''}")

        # Section 3: Fundamentals & Events
        lines.append("")
        lines.append("【三、基本面與事件排雷】")
        if fund["revenue"]:
            rv = fund["revenue"]
            acc = " [加速成長]" if fund["rev_accelerating"] else ""
            lines.append(f"• 月營收 ({rv['ym']})：單月YoY {_fmt_num(_safe_float(rv.get('yoy_pct')), 1, True, '%')} / 累計YoY {_fmt_num(_safe_float(rv.get('cum_yoy_pct')), 1, True, '%')}{acc}")
        else:
            lines.append("• 月營收：尚未同步（執行 paul 即可自動補齊）")
        if fund["dividend_yield"] is not None or fund["pb_ratio"] is not None:
            lines.append(
                f"• 估值防線：殖利率 {_fmt_num(fund['dividend_yield'], 2, False, '%')} ｜ P/B {_fmt_num(fund['pb_ratio'], 2)} ｜ P/E {_fmt_num(fund['pe_ratio'], 1)}"
            )
        if fund["futures_spread_pct"] is not None:
            sp = fund["futures_spread_pct"]
            sp_lbl = "正價差" if sp >= 0 else "逆價差"
            lines.append(f"• 個股期貨：{fund['futures']['contract_code']} {float(fund['futures']['futures_close']):.2f}（{sp_lbl} {sp:+.2f}%）")
        if chips["turnover_days_20d"] > 0:
            lines.append(f"• 主流金流：近月 {chips['turnover_days_20d']} 天入列全市場成交值前 20 名")
        if not fund["disposal"] and not fund["insider"]:
            lines.append("• 排雷檢查：近期無處置股管制、無大額內部人一般交易申報轉讓")

    # Highlights & Risk Flags
    if diag["bull_signals"]:
        lines.append("")
        lines.append("【偏多亮點】")
        for s in diag["bull_signals"][:4]:
            lines.append(f"  + {s}")
    if diag["risk_flags"]:
        lines.append("")
        lines.append("【風險警訊】")
        for r in diag["risk_flags"][:4]:
            lines.append(f"  ! {r}")

    # Section 4: Key Price Ladder & Plain-Language Action Script
    lines.extend(
        [
            "",
            "【四、關鍵價位與操作建議】",
            f"• 關鍵參考價：上軌 {lv['bb_upper']:.2f} ｜ 5MA {lv['ma5']:.2f} ｜ 10MA {lv['ma10']:.2f} ｜ 月線 {lv['ma20']:.2f} ｜ 下軌 {lv['bb_lower']:.2f}",
            f"• 紀律防守線：上週五收盤 {_fmt_num(lv['last_friday_close'], 2)} ｜ -10%硬停損 {lv['hard_stop_10pct']:.2f}",
        ]
    )
    for idx, act in enumerate(diag["action_lines"], start=1):
        lines.append(f"{idx}. {act}")
    if diag["homework_notes"]:
        lines.append("")
        lines.append("【資料提醒】")
        for note in diag["homework_notes"]:
            lines.append(f"  * {note}")

    return caption, "\n".join(lines)
