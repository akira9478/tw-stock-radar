"""Four 100% free official Taiwan supplemental collectors for Xiaoge (persisted only in xiaoge.db):
1. Valuation (殖利率 / P/B / P/E): TWSE `BWIBBU_ALL` + TPEx `tpex_mainboard_peratio_analysis`
2. Disposal Stocks (處置有價證券起訖日): TWSE `punish` + TPEx `tpex_disposal_information`
3. Insider Transfers (內部人申報轉讓排雷): TWSE `t187ap12_L` + TPEx `mopsfin_t187ap12_O`
4. Stock Futures (個股期貨收盤價與正逆價差): TAIFEX OpenAPI `DailyMarketReportFut`
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import requests

from packages.shared.db_bridge import XiaogeLocalDB

logger = logging.getLogger(__name__)

TWSE_BWIBBU_URL = "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"
TPEX_PERATIO_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis"
TWSE_PUNISH_URL = "https://www.twse.com.tw/rwd/zh/announcement/punish"
TPEX_DISPOSAL_URL = "https://www.tpex.org.tw/openapi/v1/tpex_disposal_information"
TWSE_INSIDER_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap12_L"
TPEX_INSIDER_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap12_O"
TAIFEX_FUT_DAILY_URL = "https://openapi.taifex.com.tw/v1/DailyMarketReportFut"
TAIFEX_SSF_LIST_URL = "https://www.taifex.com.tw/cht/2/stockLists"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, */*",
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


def _to_int(val: Any) -> int:
    v = _to_float_opt(val)
    return int(round(v)) if v is not None else 0


def _roc_to_iso(raw: Any) -> str:
    s = str(raw or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s
    digits = re.sub(r"[^0-9]", "", s)
    if len(digits) == 7:
        return f"{int(digits[:3]) + 1911:04d}-{digits[3:5]}-{digits[5:7]}"
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return ""


def _parse_roc_date_range(text: str) -> Tuple[str, str]:
    """Extract (start_iso, end_iso) from strings like '115/12/20～116/01/05' or '1151220~1160105'."""
    matches = re.findall(r"(\d{2,3})[/\-\.](\d{1,2})[/\-\.](\d{1,2})", str(text or ""))
    if len(matches) >= 2:
        d1 = f"{int(matches[0][0]) + 1911:04d}-{int(matches[0][1]):02d}-{int(matches[0][2]):02d}"
        d2 = f"{int(matches[1][0]) + 1911:04d}-{int(matches[1][1]):02d}-{int(matches[1][2]):02d}"
        return d1, d2
    raw7 = re.findall(r"\b(\d{7})\b", str(text or ""))
    if len(raw7) >= 2:
        return _roc_to_iso(raw7[0]), _roc_to_iso(raw7[1])
    return "", ""


def _pick(norm: Dict[str, Any], keys: Tuple[str, ...], contains: Tuple[str, ...] = ()) -> Any:
    for k in keys:
        if k in norm and str(norm[k]).strip() != "":
            return norm[k]
    if contains:
        for k, v in norm.items():
            if all(tok in k for tok in contains) and str(v).strip() != "":
                return v
    return None


def sync_tw_valuations(xdb: XiaogeLocalDB, trade_date: str, force: bool = False) -> Dict[str, int]:
    """Sync official TWSE + TPEx Dividend Yield %, P/E, and P/B."""
    if not force and xdb.get_checkpoint("tw_valuation") == trade_date:
        return {"written": 0, "skipped": 1}

    now_ts = dt.datetime.now().isoformat(timespec="seconds")
    rows: List[Tuple[str, str, Optional[float], Optional[float], Optional[float], str]] = []

    for label, url in (("TWSE", TWSE_BWIBBU_URL), ("TPEx", TPEX_PERATIO_URL)):
        try:
            resp = requests.get(url, headers=_HEADERS, timeout=20)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, list):
                continue
            for item in data:
                if not isinstance(item, dict):
                    continue
                norm = {str(k).strip(): v for k, v in item.items()}
                sym = str(_pick(norm, ("Code", "SecuritiesCompanyCode", "證券代號", "代號")) or "").strip()
                if not re.match(r"^[1-9]\d{3}$", sym):
                    continue
                dy = _to_float_opt(_pick(norm, ("DividendYield", "YieldRatio", "殖利率(%)", "殖利率"), ("殖利率",)))
                pe = _to_float_opt(_pick(norm, ("PEratio", "PriceEarningRatio", "本益比"), ("本益比",)))
                pb = _to_float_opt(_pick(norm, ("PBratio", "PriceBookRatio", "股價淨值比"), ("淨值比",)))
                rows.append((sym, trade_date, dy, pe, pb, now_ts))
        except Exception as exc:
            logger.warning("%s valuation sync failed (non-fatal): %s", label, exc)

    written = xdb.upsert_valuations(rows)
    if written > 0:
        xdb.set_checkpoint("tw_valuation", trade_date)
        logger.info("Synced %d TWSE/TPEx valuation rows (Yield/PE/PB)", written)
    return {"written": written, "skipped": 0}


def sync_disposal_stocks(xdb: XiaogeLocalDB, trade_date: str, force: bool = False) -> Dict[str, int]:
    """Sync active TWSE & TPEx disposal stocks (處置有價證券起訖日)."""
    if not force and xdb.get_checkpoint("disposal_stocks") == trade_date:
        return {"written": 0, "skipped": 1}

    now_ts = dt.datetime.now().isoformat(timespec="seconds")
    rows: List[Tuple[str, str, str, str, str, str, str]] = []

    # 1. TWSE RWD punish announcement (last 30 days)
    try:
        end_d = dt.date.fromisoformat(trade_date)
        start_d = end_d - dt.timedelta(days=30)
        resp = requests.get(
            TWSE_PUNISH_URL,
            params={
                "response": "json",
                "startDate": start_d.strftime("%Y%m%d"),
                "endDate": end_d.strftime("%Y%m%d"),
            },
            headers=_HEADERS,
            timeout=20,
        )
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, dict) and str(payload.get("stat", "")).upper() == "OK":
            for r in payload.get("data", []) or []:
                if not isinstance(r, list) or len(r) < 7:
                    continue
                sym = str(r[2]).strip()
                if not re.match(r"^[1-9]\d{3}$", sym):
                    continue
                name = str(r[3]).strip()
                s_iso, e_iso = _parse_roc_date_range(str(r[6]))
                reason = str(r[5]).strip()[:60]
                if s_iso and e_iso:
                    rows.append((sym, name, s_iso, e_iso, reason, "twse", now_ts))
    except Exception as exc:
        logger.warning("TWSE disposal sync failed (non-fatal): %s", exc)

    # 2. TPEx OpenAPI disposal info
    try:
        resp = requests.get(TPEX_DISPOSAL_URL, headers=_HEADERS, timeout=20)
        resp.raise_for_status()
        data = resp.json()
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict):
                continue
            norm = {str(k).strip(): v for k, v in item.items()}
            sym = str(_pick(norm, ("SecuritiesCompanyCode", "Code", "證券代號", "代號")) or "").strip()
            if not re.match(r"^[1-9]\d{3}$", sym):
                continue
            name = str(_pick(norm, ("CompanyName", "Name", "證券名稱", "名稱")) or sym).strip()
            period_txt = str(_pick(norm, ("DispositionPeriod", "處置起迄時間", "處置期間"), ("處置",)) or "")
            s_iso, e_iso = _parse_roc_date_range(period_txt)
            reason = str(_pick(norm, ("DispositionReasons", "處置條件", "處置原因"), ("原因",)) or "")[:60]
            if s_iso and e_iso:
                rows.append((sym, name, s_iso, e_iso, reason, "tpex", now_ts))
    except Exception as exc:
        logger.warning("TPEx disposal sync failed (non-fatal): %s", exc)

    written = xdb.upsert_disposals(rows)
    if written > 0:
        xdb.set_checkpoint("disposal_stocks", trade_date)
        logger.info("Synced %d active/recent disposal stock records", written)
    return {"written": written, "skipped": 0}


def sync_insider_transfers(xdb: XiaogeLocalDB, trade_date: str, force: bool = False) -> Dict[str, int]:
    """Sync TWSE + TPEx MOPS insider share transfer declarations (一般交易排雷)."""
    if not force and xdb.get_checkpoint("insider_transfers") == trade_date:
        return {"written": 0, "skipped": 1}

    now_ts = dt.datetime.now().isoformat(timespec="seconds")
    rows: List[Tuple[str, str, str, int, str, str]] = []

    for label, url in (("TWSE", TWSE_INSIDER_URL), ("TPEx", TPEX_INSIDER_URL)):
        try:
            resp = requests.get(url, headers=_HEADERS, timeout=20)
            resp.raise_for_status()
            data = resp.json()
            for item in data if isinstance(data, list) else []:
                if not isinstance(item, dict):
                    continue
                norm = {str(k).strip(): v for k, v in item.items()}
                sym = str(_pick(norm, ("公司代號", "SecuritiesCompanyCode", "Code"), ("代號",)) or "").strip()
                if not re.match(r"^[1-9]\d{3}$", sym):
                    continue
                d_iso = _roc_to_iso(_pick(norm, ("申報日期", "出表日期", "Date"), ("申報日",))) or trade_date
                method = str(_pick(norm, ("轉讓方式", "TransferMethod"), ("轉讓方式",)) or "").strip()
                shares = _to_int(_pick(norm, ("預定轉讓股數", "申報轉讓股數", "TransferShares"), ("轉讓股數",)))
                role = str(_pick(norm, ("申報人身分", "職稱", "Title"), ("身分",)) or "內部人").strip()[:24]
                if method and shares > 0:
                    rows.append((sym, d_iso, method, shares, role, now_ts))
        except Exception as exc:
            logger.debug("%s insider transfer sync skipped (non-fatal): %s", label, exc)

    written = xdb.upsert_insider_transfers(rows)
    if written > 0:
        xdb.set_checkpoint("insider_transfers", trade_date)
        logger.info("Synced %d insider transfer declarations", written)
    return {"written": written, "skipped": 0}


def _fetch_taifex_ssf_contract_map() -> Dict[str, str]:
    """Build {TAIFEX_contract_code: 4-digit_TW_stock_symbol} from TAIFEX official stockLists HTML."""
    mapping: Dict[str, str] = {}
    try:
        resp = requests.get(TAIFEX_SSF_LIST_URL, headers=_HEADERS, timeout=20)
        resp.raise_for_status()
        html = resp.text
        # Match table rows containing 3-letter contract code (e.g. CDF) and 4-digit underlying symbol (e.g. 2330)
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, flags=re.S | re.I):
            tds = [re.sub(r"<[^>]+>", "", td).strip() for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S | re.I)]
            if len(tds) < 4:
                continue
            code = tds[0].strip().upper()
            sym = tds[2].strip()
            if re.match(r"^[A-Z]{2,3}$", code) and re.match(r"^[1-9]\d{3}$", sym):
                mapping[code] = sym
    except Exception as exc:
        logger.debug("TAIFEX stockLists parse skipped: %s", exc)
    return mapping


def sync_taifex_stock_futures(xdb: XiaogeLocalDB, trade_date: str, force: bool = False) -> Dict[str, int]:
    """Sync TAIFEX front-month single-stock futures closing prices via official TAIFEX OpenAPI."""
    if not force and xdb.get_checkpoint("stock_futures") == trade_date:
        return {"written": 0, "skipped": 1}

    contract_map = _fetch_taifex_ssf_contract_map()
    if not contract_map:
        return {"written": 0, "skipped": 0}

    now_ts = dt.datetime.now().isoformat(timespec="seconds")
    best_by_sym: Dict[str, Tuple[str, str, str, float, int, str]] = {}
    try:
        resp = requests.get(TAIFEX_FUT_DAILY_URL, headers=_HEADERS, timeout=25)
        resp.raise_for_status()
        data = resp.json()
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict):
                continue
            code = str(item.get("Contract") or "").strip().upper()
            sym = contract_map.get(code)
            if not sym:
                continue
            # Regular session only
            session = str(item.get("TradingSession") or "")
            if session and "一般" not in session and "Regular" not in session:
                continue
            close_p = _to_float_opt(item.get("Close")) or _to_float_opt(item.get("SettlementPrice"))
            vol = _to_int(item.get("Volume"))
            if not close_p or close_p <= 0 or vol < 20:
                continue
            d_iso = _roc_to_iso(item.get("Date")) or trade_date
            # Keep highest-volume (front-month) contract per underlying stock
            prev = best_by_sym.get(sym)
            if prev is None or vol > prev[4]:
                best_by_sym[sym] = (sym, d_iso, code, round(close_p, 2), vol, now_ts)
    except Exception as exc:
        logger.warning("TAIFEX stock futures sync failed (non-fatal): %s", exc)

    written = xdb.upsert_stock_futures(list(best_by_sym.values()))
    if written > 0:
        xdb.set_checkpoint("stock_futures", trade_date)
        logger.info("Synced %d TAIFEX single-stock futures closing records", written)
    return {"written": written, "skipped": 0}
