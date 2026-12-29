"""Free official Taiwan supplemental collectors for Paul (stored exclusively in paul.db):
1. Monthly Revenue (TWSE `t187ap05_L` + TPEx `mopsfin_t187ap05_O`):
   Extracts 單月營收年增率 (YoY %) and 累計營收年增率 (Cum YoY %) to flag revenue acceleration.
2. TPEx OTC Index (`^TWOII` via Yahoo Finance v8 / yfinance) for dual-index TAIEX + OTC regime checks.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import requests

from packages.shared.db_bridge import PaulLocalDB

logger = logging.getLogger(__name__)

TWSE_REVENUE_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"
TPEX_REVENUE_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5ETWOII"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


def _to_float_opt(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).replace(",", "").replace("+", "").replace("%", "").strip()
    if not s or s in ("--", "---", "-", "N/A", "NaN", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _normalize_ym(raw: Any) -> str:
    """Convert ROC year-month like '11511', '115/11', or '202611' to 'YYYY-MM'."""
    s = str(raw or "").strip()
    if re.match(r"^\d{4}-\d{2}$", s):
        return s
    digits = re.sub(r"[^0-9]", "", s)
    if len(digits) == 5:
        y = int(digits[:3]) + 1911
        m = int(digits[3:5])
        if 1 <= m <= 12:
            return f"{y:04d}-{m:02d}"
    if len(digits) == 6:
        y = int(digits[:4])
        m = int(digits[4:6])
        if 2000 <= y <= 2100 and 1 <= m <= 12:
            return f"{y:04d}-{m:02d}"
    today = dt.date.today()
    prev_m = (today.replace(day=1) - dt.timedelta(days=1))
    return prev_m.strftime("%Y-%m")


def _pick_key(row: Dict[str, Any], exact: Tuple[str, ...], contains_all: Tuple[str, ...] = ()) -> Any:
    for k in exact:
        if k in row and str(row[k]).strip() != "":
            return row[k]
    if contains_all:
        for k, v in row.items():
            if all(tok in k for tok in contains_all) and str(v).strip() != "":
                return v
    return None


def sync_tw_monthly_revenue(paul_db: PaulLocalDB, force: bool = False) -> Dict[str, int]:
    """Sync latest TWSE + TPEx monthly revenue (at most once per 3 days unless forced)."""
    today_str = dt.date.today().isoformat()
    if not force:
        last_str = paul_db.get_checkpoint("tw_monthly_revenue")
        if last_str:
            try:
                if (dt.date.today() - dt.date.fromisoformat(last_str)).days < 3:
                    return {"written": 0, "skipped": 1}
            except ValueError:
                pass

    now_ts = dt.datetime.now().isoformat(timespec="seconds")
    rows: List[Tuple[str, str, float, Optional[float], Optional[float], Optional[float], str]] = []

    for label, url in (("TWSE", TWSE_REVENUE_URL), ("TPEx", TPEX_REVENUE_URL)):
        try:
            resp = requests.get(url, headers=_HEADERS, timeout=25)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, list):
                continue
            for item in data:
                if not isinstance(item, dict):
                    continue
                norm = {str(k).strip(): v for k, v in item.items()}
                sym = str(
                    _pick_key(norm, ("公司代號", "SecuritiesCompanyCode", "Code"), ("代號",)) or ""
                ).strip()
                if not re.match(r"^[1-9]\d{3}$", sym):
                    continue
                ym = _normalize_ym(
                    _pick_key(norm, ("資料年月", "YearMonth", "出表日期"), ("年月",))
                )
                rev_k = _to_float_opt(
                    _pick_key(
                        norm,
                        ("營業收入-當月營收", "當月營收", "MonthlyRevenue", "Revenue"),
                        ("當月營收",),
                    )
                ) or 0.0
                mom = _to_float_opt(
                    _pick_key(
                        norm,
                        ("營業收入-上月比較增減(%)", "上月比較增減(%)", "MoM"),
                        ("上月比較",),
                    )
                )
                yoy = _to_float_opt(
                    _pick_key(
                        norm,
                        ("營業收入-去年同月增減(%)", "去年同月增減(%)", "YoY"),
                        ("去年同月",),
                    )
                )
                cum_yoy = _to_float_opt(
                    _pick_key(
                        norm,
                        ("累計營業收入-前期比較增減(%)", "前期比較增減(%)", "CumYoY"),
                        ("前期比較",),
                    )
                )
                rows.append((sym, ym, rev_k, mom, yoy, cum_yoy, now_ts))
        except Exception as exc:
            logger.warning("%s monthly revenue sync failed (non-fatal): %s", label, exc)

    written = paul_db.upsert_monthly_revenue(rows)
    if written > 0:
        paul_db.set_checkpoint("tw_monthly_revenue", today_str)
        logger.info("Synced %d TW monthly revenue records into paul.db", written)
    return {"written": written, "skipped": 0}


def sync_otc_index(paul_db: PaulLocalDB, force: bool = False) -> Dict[str, int]:
    """Sync Taipei Exchange OTC index (`^TWOII`) daily OHLCV into paul.db via Yahoo v8 JSON."""
    today_str = dt.date.today().isoformat()
    if not force:
        last_str = paul_db.get_checkpoint("otc_index")
        if last_str == today_str:
            return {"written": 0, "skipped": 1}

    rows: List[Tuple[str, float, float, float, float, float]] = []
    try:
        resp = requests.get(
            YAHOO_CHART_URL,
            params={"range": "1y", "interval": "1d"},
            headers=_HEADERS,
            timeout=20,
        )
        resp.raise_for_status()
        payload = resp.json()
        res_list = (payload.get("chart") or {}).get("result") or []
        if res_list:
            r0 = res_list[0]
            ts_list = r0.get("timestamp") or []
            q0 = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
            opens = q0.get("open") or []
            highs = q0.get("high") or []
            lows = q0.get("low") or []
            closes = q0.get("close") or []
            vols = q0.get("volume") or []
            for idx, ts in enumerate(ts_list):
                c = closes[idx] if idx < len(closes) else None
                if c is None:
                    continue
                d_iso = dt.datetime.fromtimestamp(int(ts), tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
                o = opens[idx] if idx < len(opens) and opens[idx] is not None else c
                h = highs[idx] if idx < len(highs) and highs[idx] is not None else c
                l = lows[idx] if idx < len(lows) and lows[idx] is not None else c
                v = vols[idx] if idx < len(vols) and vols[idx] is not None else 0.0
                rows.append((d_iso, round(float(o), 2), round(float(h), 2), round(float(l), 2), round(float(c), 2), float(v or 0.0)))
    except Exception as exc:
        logger.warning("OTC index (^TWOII) sync failed (non-fatal): %s", exc)

    written = paul_db.upsert_otc_index(rows)
    if written > 0:
        paul_db.set_checkpoint("otc_index", today_str)
        logger.info("Synced %d OTC index (^TWOII) daily bars into paul.db", written)
    return {"written": written, "skipped": 0}
