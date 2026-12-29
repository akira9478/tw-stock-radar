"""Paul US Big-Money Flow & Weekly Momentum Scanner Engine.

Fetches daily OHLCV for the curated high-liquidity US universe (~95 stocks) via yfinance,
persists into `paul.db`, and produces:
1. US Major Index regime (S&P 500, NASDAQ, SOX Philadelphia Semiconductor)
2. US Dollar-Volume (Turnover) Top 20 + Wall Street Theme Heat + TW Supply-Chain Hints
3. US Weekly Momentum Breakouts (weekly gain >= 15% / >= 20%, or 52-week high breakout)
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from packages.shared.db_bridge import PaulLocalDB
from packages.tw_picker.engine import _eval_index_regime, _resample_ohlcv
from .universe import build_us_symbol_meta

logger = logging.getLogger(__name__)

US_INDEX_MAP = {
    "^GSPC": "S&P 500",
    "^IXIC": "NASDAQ",
    "^SOX": "費城半導體",
}


def _configure_yfinance_cache() -> None:
    try:
        import yfinance as yf

        cache_dir = os.path.join(tempfile.gettempdir(), "paul_yf_tz_cache")
        os.makedirs(cache_dir, exist_ok=True)
        if hasattr(yf, "set_tz_cache_location"):
            yf.set_tz_cache_location(cache_dir)
    except Exception:
        pass


def _download_us_batch(symbols: List[str], period: str = "6mo") -> Dict[str, pd.DataFrame]:
    """Download daily OHLCV in polite chunks via yfinance."""
    import yfinance as yf

    _configure_yfinance_cache()
    result: Dict[str, pd.DataFrame] = {}
    chunk_size = 35

    for i in range(0, len(symbols), chunk_size):
        chunk = symbols[i : i + chunk_size]
        try:
            raw = yf.download(
                tickers=chunk,
                period=period,
                interval="1d",
                auto_adjust=True,
                group_by="ticker",
                progress=False,
                threads=True,
            )
            if raw is None or raw.empty:
                continue

            if len(chunk) == 1:
                sym = chunk[0]
                sub = raw.copy()
                if isinstance(sub.columns, pd.MultiIndex):
                    sub.columns = [c[0] for c in sub.columns]
                result[sym] = sub
            else:
                for sym in chunk:
                    if sym not in raw.columns.get_level_values(0):
                        continue
                    sub = raw[sym].dropna(subset=["Close"])
                    if not sub.empty:
                        result[sym] = sub
        except Exception as exc:
            logger.warning("US yfinance chunk %d failed (non-fatal): %s", i // chunk_size + 1, exc)
    return result


def run_us_paul_picker(
    cfg: Dict[str, Any],
    skip_network: bool = False,
) -> Dict[str, Any]:
    """Run Paul's US big-money turnover & weekly breakout scan."""
    paul_db = PaulLocalDB(cfg["_meta"]["paul_db_resolved"])
    us_cfg = cfg.get("us_picker", {})
    extra = list(us_cfg.get("extra_symbols") or [])
    sym_meta = build_us_symbol_meta(extra)
    all_equities = list(sym_meta.keys())
    all_indices = list(US_INDEX_MAP.keys())

    idx_dfs: Dict[str, pd.DataFrame] = {}
    if not skip_network:
        logger.info("Fetching US indices & %d high-liquidity theme equities via yfinance...", len(all_equities))
        downloaded = _download_us_batch(all_indices + all_equities, period="6mo")
        rows: List[Tuple[str, str, float, float, float, float, int, float]] = []
        for sym, df in downloaded.items():
            if df.empty:
                continue
            tmp = df.reset_index()
            date_col = tmp.columns[0]
            if sym in US_INDEX_MAP:
                idx_clean = pd.DataFrame(
                    {
                        "trade_date": pd.to_datetime(tmp[date_col]).dt.strftime("%Y-%m-%d"),
                        "open": tmp["Open"].astype(float),
                        "high": tmp["High"].astype(float),
                        "low": tmp["Low"].astype(float),
                        "close": tmp["Close"].astype(float),
                        "volume": tmp["Volume"].fillna(0).astype(float),
                    }
                ).dropna(subset=["close"])
                idx_dfs[sym] = idx_clean
                continue

            for _, r in tmp.iterrows():
                c = r.get("Close")
                if pd.isna(c) or float(c) <= 0:
                    continue
                d_str = pd.to_datetime(r[date_col]).strftime("%Y-%m-%d")
                o = float(r.get("Open", c) if not pd.isna(r.get("Open")) else c)
                h = float(r.get("High", c) if not pd.isna(r.get("High")) else c)
                l = float(r.get("Low", c) if not pd.isna(r.get("Low")) else c)
                v = int(float(r.get("Volume", 0) if not pd.isna(r.get("Volume")) else 0))
                dv = round(float(c) * v, 2)
                rows.append((sym, d_str, round(o, 2), round(h, 2), round(l, 2), round(float(c), 2), v, dv))
        paul_db.upsert_us_prices(rows)
        logger.info("Persisted %d US daily price rows into paul.db", len(rows))

    latest_date = paul_db.get_us_latest_date()
    if not latest_date:
        raise RuntimeError("paul.db 尚無美股資料，請先執行不帶 --skip-network 的 `paul/cli.py us`。")

    us_indices = [
        _eval_index_regime(idx_dfs.get(code, pd.DataFrame()), label)
        for code, label in US_INDEX_MAP.items()
    ]

    # Analyze every US stock in universe
    all_stats: List[Dict[str, Any]] = []
    for sym, meta in sym_meta.items():
        df = paul_db.get_us_symbol_df(sym, end_date=latest_date, limit=140)
        if df.empty or len(df) < 20:
            continue
        if str(df["trade_date"].iloc[-1]) != latest_date:
            # Allow 1-day lag if ticker had minor quote delay, else skip stale
            pass
        close = float(df["close"].iloc[-1])
        prev = float(df["close"].iloc[-2]) if len(df) >= 2 else close
        chg_1d = round(((close - prev) / prev) * 100.0, 2) if prev > 0 else 0.0
        dv_1d = float(df["dollar_volume"].iloc[-1])
        dv_5d_avg = float(df["dollar_volume"].tail(5).mean())

        wk = _resample_ohlcv(df, "W-FRI")
        wk_gain = 0.0
        prev_wk_gain = 0.0
        if len(wk) >= 2 and float(wk["close"].iloc[-2]) > 0:
            wk_gain = round(((float(wk["close"].iloc[-1]) - float(wk["close"].iloc[-2])) / float(wk["close"].iloc[-2])) * 100.0, 2)
        if len(wk) >= 3 and float(wk["close"].iloc[-3]) > 0:
            prev_wk_gain = round(((float(wk["close"].iloc[-2]) - float(wk["close"].iloc[-3])) / float(wk["close"].iloc[-3])) * 100.0, 2)
        # Rolling 5-trading-day gain prevents Monday/Tuesday partial-week blind spots
        roll_5d_gain = 0.0
        if len(df) >= 6 and float(df["close"].iloc[-6]) > 0:
            roll_5d_gain = round(((close - float(df["close"].iloc[-6])) / float(df["close"].iloc[-6])) * 100.0, 2)
        eff_wk_gain = round(max(wk_gain, roll_5d_gain), 2)

        ma5 = float(df["close"].rolling(5).mean().iloc[-1])
        ma20 = float(df["close"].rolling(20).mean().iloc[-1])
        prior_hi = float(df["high"].iloc[:-1].max())
        is_new_high = close >= prior_hi * 0.992

        all_stats.append(
            {
                "symbol": sym,
                "theme": meta["theme"],
                "tw_hint": meta["tw_hint"],
                "close": round(close, 2),
                "change_pct": chg_1d,
                "weekly_gain_pct": eff_wk_gain,
                "prev_weekly_gain_pct": prev_wk_gain,
                "dollar_vol_b": round(dv_1d / 1e9, 2),  # USD Billions
                "avg_dv_5d_b": round(dv_5d_avg / 1e9, 2),
                "above_ma20": close >= ma20,
                "is_new_high": is_new_high,
                "ma5": round(ma5, 2),
                "ma20": round(ma20, 2),
            }
        )

    top_n = int(us_cfg.get("top_turnover_count", 20))
    turnover_top20 = sorted(all_stats, key=lambda x: -x["dollar_vol_b"])[:top_n]
    for i, item in enumerate(turnover_top20, start=1):
        item["rank"] = i

    theme_heat: Dict[str, Dict[str, Any]] = {}
    for item in turnover_top20:
        th = item["theme"]
        ent = theme_heat.setdefault(th, {"theme": th, "tw_hint": item["tw_hint"], "count": 0, "sum_b": 0.0})
        ent["count"] += 1
        ent["sum_b"] = round(ent["sum_b"] + item["dollar_vol_b"], 1)
    top_themes = sorted(theme_heat.values(), key=lambda x: (-x["count"], -x["sum_b"]))[:5]

    wk_min = float(us_cfg.get("weekly_surge_pct", 15.0))
    strong_wk = float(us_cfg.get("strong_weekly_pct", 20.0))
    breakouts = [
        x
        for x in all_stats
        if x["above_ma20"]
        and (
            x["weekly_gain_pct"] >= wk_min
            or x["prev_weekly_gain_pct"] >= strong_wk
            or (x["is_new_high"] and x["weekly_gain_pct"] >= 5.0)
        )
    ]
    breakouts.sort(key=lambda x: (-max(x["weekly_gain_pct"], x["prev_weekly_gain_pct"]), -x["dollar_vol_b"]))
    for b in breakouts:
        if b["weekly_gain_pct"] >= strong_wk:
            b["signal_tag"] = "5日>=20%飆股"
        elif b["prev_weekly_gain_pct"] >= strong_wk:
            b["signal_tag"] = "上週>=20%飆股"
        elif b["weekly_gain_pct"] >= wk_min:
            b["signal_tag"] = "5日強勢"
        else:
            b["signal_tag"] = "創半年新高"

    return {
        "meta": {
            "mode": "us",
            "trade_date": latest_date,
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "universe_scanned": len(all_stats),
            "breakouts_count": len(breakouts),
        },
        "indices": us_indices,
        "turnover_top20": turnover_top20,
        "top_themes": top_themes,
        "breakouts": breakouts[: int(us_cfg.get("max_breakouts_on_card", 12))],
    }


def build_demo_us_report() -> Dict[str, Any]:
    """Deterministic demo US morning report for offline card verification."""
    trade_date = dt.date.today().isoformat()
    top20 = [
        {"rank": 1, "symbol": "NVDA", "theme": "AI晶片與晶圓", "tw_hint": "台積電/CoWoS/先進封裝", "close": 148.5, "change_pct": 3.4, "weekly_gain_pct": 9.2, "dollar_vol_b": 38.4, "is_new_high": True},
        {"rank": 2, "symbol": "TSLA", "theme": "大型科技權值", "tw_hint": "車電/機器人", "close": 412.2, "change_pct": 4.8, "weekly_gain_pct": 14.5, "dollar_vol_b": 31.2, "is_new_high": True},
        {"rank": 3, "symbol": "AVGO", "theme": "AI晶片與晶圓", "tw_hint": "ASIC/網通/CoWoS", "close": 238.6, "change_pct": 6.1, "weekly_gain_pct": 21.8, "dollar_vol_b": 19.6, "is_new_high": True},
        {"rank": 4, "symbol": "PLTR", "theme": "AI雲端與資安軟體", "tw_hint": "資服/AI應用", "close": 82.4, "change_pct": 5.2, "weekly_gain_pct": 18.4, "dollar_vol_b": 14.1, "is_new_high": True},
        {"rank": 5, "symbol": "MSFT", "theme": "大型科技權值", "tw_hint": "雲端CSP資本支出", "close": 448.0, "change_pct": 1.2, "weekly_gain_pct": 3.1, "dollar_vol_b": 12.8, "is_new_high": False},
        {"rank": 6, "symbol": "MU", "theme": "記憶體與儲存", "tw_hint": "記憶體/HBM/模組", "close": 116.5, "change_pct": 7.4, "weekly_gain_pct": 16.9, "dollar_vol_b": 9.8, "is_new_high": False},
        {"rank": 7, "symbol": "VRT", "theme": "AI伺服器與光通訊", "tw_hint": "AI水冷散熱/電源", "close": 136.2, "change_pct": 4.6, "weekly_gain_pct": 15.8, "dollar_vol_b": 5.4, "is_new_high": True},
        {"rank": 8, "symbol": "GEV", "theme": "電力能源與核電", "tw_hint": "重電/電網/儲能", "close": 368.0, "change_pct": 3.9, "weekly_gain_pct": 12.2, "dollar_vol_b": 4.7, "is_new_high": True},
        {"rank": 9, "symbol": "ALAB", "theme": "AI伺服器與光通訊", "tw_hint": "AI伺服器/高速傳輸", "close": 129.4, "change_pct": 8.9, "weekly_gain_pct": 26.4, "dollar_vol_b": 3.9, "is_new_high": True},
        {"rank": 10, "symbol": "CRDO", "theme": "AI伺服器與光通訊", "tw_hint": "矽光子CPO/高速線材", "close": 74.8, "change_pct": 6.5, "weekly_gain_pct": 22.1, "dollar_vol_b": 2.6, "is_new_high": True},
    ]
    breakouts = [
        {"symbol": "ALAB", "theme": "AI伺服器與光通訊", "tw_hint": "AI伺服器/高速傳輸", "close": 129.4, "change_pct": 8.9, "weekly_gain_pct": 26.4, "dollar_vol_b": 3.9, "signal_tag": "週K>=20%飆股", "ma5": 118.2, "ma20": 104.5},
        {"symbol": "CRDO", "theme": "AI伺服器與光通訊", "tw_hint": "矽光子CPO/高速線材", "close": 74.8, "change_pct": 6.5, "weekly_gain_pct": 22.1, "dollar_vol_b": 2.6, "signal_tag": "週K>=20%飆股", "ma5": 68.5, "ma20": 60.2},
        {"symbol": "AVGO", "theme": "AI晶片與晶圓", "tw_hint": "ASIC/網通/CoWoS", "close": 238.6, "change_pct": 6.1, "weekly_gain_pct": 21.8, "dollar_vol_b": 19.6, "signal_tag": "週K>=20%飆股", "ma5": 221.0, "ma20": 196.4},
        {"symbol": "PLTR", "theme": "AI雲端與資安軟體", "tw_hint": "資服/AI應用", "close": 82.4, "change_pct": 5.2, "weekly_gain_pct": 18.4, "dollar_vol_b": 14.1, "signal_tag": "週K強勢", "ma5": 77.2, "ma20": 69.8},
        {"symbol": "MU", "theme": "記憶體與儲存", "tw_hint": "記憶體/HBM/模組", "close": 116.5, "change_pct": 7.4, "weekly_gain_pct": 16.9, "dollar_vol_b": 9.8, "signal_tag": "週K強勢", "ma5": 108.6, "ma20": 101.2},
        {"symbol": "VRT", "theme": "AI伺服器與光通訊", "tw_hint": "AI水冷散熱/電源", "close": 136.2, "change_pct": 4.6, "weekly_gain_pct": 15.8, "dollar_vol_b": 5.4, "signal_tag": "週K強勢", "ma5": 129.0, "ma20": 119.5},
    ]
    return {
        "meta": {"mode": "us", "trade_date": trade_date, "generated_at": dt.datetime.now().isoformat(timespec="seconds"), "universe_scanned": 95, "breakouts_count": len(breakouts)},
        "indices": [
            {"name": "S&P 500", "status": "BULL", "label": "多方結構", "close": 6050.2, "ma20": 5980.0, "ma60": 5860.0, "change_pct": 0.92},
            {"name": "NASDAQ", "status": "BULL", "label": "多方結構", "close": 19820.5, "ma20": 19310.0, "ma60": 18750.0, "change_pct": 1.48},
            {"name": "費城半導體", "status": "BULL", "label": "多方結構", "close": 5280.4, "ma20": 5060.0, "ma60": 4990.0, "change_pct": 2.35},
        ],
        "turnover_top20": top20,
        "top_themes": [
            {"theme": "AI伺服器與光通訊", "tw_hint": "AI伺服器/水冷散熱/矽光子CPO", "count": 3, "sum_b": 11.9},
            {"theme": "AI晶片與晶圓", "tw_hint": "台積電/CoWoS/先進封裝", "count": 2, "sum_b": 58.0},
            {"theme": "大型科技權值", "tw_hint": "蘋概/雲端CSP資本支出", "count": 2, "sum_b": 44.0},
        ],
        "breakouts": breakouts,
    }
