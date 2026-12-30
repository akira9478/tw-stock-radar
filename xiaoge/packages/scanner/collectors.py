"""Four 100% free official Taiwan supplemental collectors for Xiaoge (persisted only in xiaoge.db):
1. Valuation (殖利率 / P/B / P/E): TWSE `BWIBBU_ALL` + TPEx `tpex_mainboard_peratio_analysis`
2. Disposal Stocks (處置有價證券起訖日): TWSE `punish` + TPEx `tpex_disposal_information`
3. Insider Transfers (內部人申報轉讓排雷): TWSE `t187ap12_L` + TPEx `mopsfin_t187ap12_O`
4. Stock Futures (個股期貨收盤價與正逆價差): TAIFEX OpenAPI `DailyMarketReportFut`
"""

from __future__ import annotations

import datetime as dt
import logging
import random
import re
import time
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

import requests

from packages.shared.db_bridge import XiaogeLocalDB

logger = logging.getLogger(__name__)

SYSJUST_MIRRORS: List[str] = [
    "https://djinfo.cathaysec.com.tw",
    "https://fubon-ebrokerdj.fbs.com.tw",
    "https://concords.moneydj.com",
]

_NEXT_DAY_KEYWORDS = (
    "凱基-台北", "凱基台北", "凱基-松山", "凱基松山", "富邦-嘉義", "富邦嘉義",
    "永豐金-嘉義", "兆豐-嘉義", "土城永寧", "永豐金-松山", "群益金鼎-大安",
    "富邦-建國", "富邦-仁愛", "虎尾", "元富-城中", "統一-敦南", "國票-安和",
)
_RETAIL_EXACT = {
    "國泰", "國泰證券", "國泰-綜合", "國泰綜合", "國泰-敦南", "國泰敦南", "國泰-館前",
    "新光", "新光證券", "永豐金", "永豐金證券", "永豐金-敦南", "玉山", "玉山證券",
}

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


# ----------------------------------------------------------------------
# Standalone Polite Sysjust Broker Fetcher (1D / 5D / 10D for Xiaoge picks)
# ----------------------------------------------------------------------
class _SimpleTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._in_tr = False
        self._in_td = False
        self._cells: List[str] = []
        self._buf: List[str] = []
        self.rows: List[List[str]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._in_tr = True
            self._cells = []
        elif t in ("td", "th") and self._in_tr:
            self._in_td = True
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_td:
            self._in_td = False
            txt = re.sub(r"\s+", " ", "".join(self._buf).replace("\xa0", " ")).strip()
            self._cells.append(txt)
        elif t == "tr" and self._in_tr:
            self._in_tr = False
            if self._cells:
                self.rows.append(self._cells)

    def handle_data(self, data: str) -> None:
        if self._in_td:
            self._buf.append(data)


def _parse_zco_summary(html: str) -> Optional[Dict[str, Any]]:
    parser = _SimpleTableParser()
    parser.feed(html)
    buy_rows: List[Tuple[str, int]] = []
    sell_rows: List[Tuple[str, int]] = []
    seen_b: set[str] = set()
    seen_s: set[str] = set()
    tot_b: Optional[int] = None
    tot_s: Optional[int] = None
    side = ""
    bad = ("買超券商", "賣超券商", "合計", "買進", "賣出", "差額", "佔成交", "主力", "日期", "券商名稱", "單位")

    def _ok_name(n: str) -> bool:
        return bool(n and len(n) <= 24 and not any(b in n for b in bad) and re.search(r"[\u4e00-\u9fffA-Za-z]", n))

    for cells in parser.rows:
        joined = " ".join(cells)
        if "買超券商" in joined and "賣超券商" not in joined:
            side = "BUY"
            continue
        if "賣超券商" in joined and "買超券商" not in joined:
            side = "SELL"
            continue
        if "合計買超" in joined or "合計賣超" in joined:
            for idx, txt in enumerate(cells):
                if "合計買超" in txt and idx + 1 < len(cells):
                    v = _to_float_opt(cells[idx + 1])
                    if v is not None:
                        tot_b = abs(int(round(v)))
                elif "合計賣超" in txt and idx + 1 < len(cells):
                    v = _to_float_opt(cells[idx + 1])
                    if v is not None:
                        tot_s = abs(int(round(v)))
            continue
        if len(cells) >= 10:
            ln, lb, ls, lnet = cells[0], _to_float_opt(cells[1]), _to_float_opt(cells[2]), _to_float_opt(cells[3])
            if _ok_name(ln) and lb is not None and ls is not None and ln not in seen_b:
                nv = int(round(lnet if lnet is not None else (lb - ls)))
                if nv > 0:
                    seen_b.add(ln)
                    buy_rows.append((ln, nv))
            rn, rb, rs, rnet = cells[5], _to_float_opt(cells[6]), _to_float_opt(cells[7]), _to_float_opt(cells[8])
            if _ok_name(rn) and rb is not None and rs is not None and rn not in seen_s:
                nv = abs(int(round(rnet if rnet is not None else (rs - rb))))
                if nv > 0:
                    seen_s.add(rn)
                    sell_rows.append((rn, nv))
        elif 4 <= len(cells) <= 6 and side in ("BUY", "SELL"):
            n, b, s, net = cells[0], _to_float_opt(cells[1]), _to_float_opt(cells[2]), _to_float_opt(cells[3])
            if _ok_name(n) and b is not None and s is not None:
                nv = abs(int(round(net if net is not None else (b - s))))
                if side == "BUY" and n not in seen_b and nv > 0:
                    seen_b.add(n)
                    buy_rows.append((n, nv))
                elif side == "SELL" and n not in seen_s and nv > 0:
                    seen_s.add(n)
                    sell_rows.append((n, nv))

    if not buy_rows and not sell_rows:
        return None
    if tot_b is None:
        tot_b = sum(v for _, v in buy_rows)
    if tot_s is None:
        tot_s = sum(v for _, v in sell_rows)
    return {"buy_rows": buy_rows[:15], "sell_rows": sell_rows[:15], "tot_b": tot_b, "tot_s": tot_s}


class XiaogeLiveBrokerFetcher:
    """Fetches missing 1D / 5D / 10D broker concentration & next-day traders for Xiaoge's shortlisted picks."""

    def __init__(self) -> None:
        self._active_mirror: Optional[str] = None
        self._dead_mirrors: set[str] = set()
        self._session = requests.Session()
        self._session.headers.update(_HEADERS)

    def _fetch_window(self, symbol: str, start_date: str, end_date: str) -> Optional[Dict[str, Any]]:
        alive = [m for m in SYSJUST_MIRRORS if m not in self._dead_mirrors]
        if self._active_mirror and self._active_mirror in alive:
            alive = [self._active_mirror] + [m for m in alive if m != self._active_mirror]
        for base in alive:
            time.sleep(random.uniform(1.0, 1.8))
            url = f"{base}/z/zc/zco/zco.djhtm"
            try:
                resp = self._session.get(
                    url,
                    params={"a": symbol, "e": start_date, "f": end_date},
                    headers={"Referer": f"{base}/z/zc/zco/zco_{symbol}.djhtm"},
                    timeout=12,
                )
                resp.raise_for_status()
                html = resp.content.decode("cp950", errors="replace")
                if "買超券商" not in html and "賣超券商" not in html:
                    continue
                parsed = _parse_zco_summary(html)
                if parsed:
                    self._active_mirror = base
                    return parsed
            except Exception as exc:
                if "NameResolutionError" in str(exc) or "Name or service not known" in str(exc):
                    self._dead_mirrors.add(base)
                continue
        return None

    def fetch_metrics(
        self,
        symbol: str,
        trade_date: str,
        trade_dates_asc: List[str],
        vol_windows: Dict[int, int],
    ) -> Optional[Dict[str, Any]]:
        def _start_for(w: int) -> str:
            if w <= 1:
                return trade_date
            if len(trade_dates_asc) >= w:
                return trade_dates_asc[-w]
            if trade_dates_asc:
                return trade_dates_asc[0]
            return trade_date

        t1 = self._fetch_window(symbol, trade_date, trade_date)
        if not t1:
            return None
        t5 = self._fetch_window(symbol, _start_for(5), trade_date)
        t10 = self._fetch_window(symbol, _start_for(10), trade_date)

        def _conc(tbl: Optional[Dict[str, Any]], w: int) -> Optional[float]:
            if not tbl or vol_windows.get(w, 0) <= 0:
                return None
            vol_lots = max(1.0, vol_windows[w] / 1000.0)
            return round(max(-95.0, min(95.0, ((tbl["tot_b"] - tbl["tot_s"]) / vol_lots) * 100.0)), 2)

        nd_names: List[str] = []
        nd_lots = 0
        retail_names: List[str] = []
        for bname, net_l in t1["buy_rows"]:
            if any(kw in bname or kw.replace("-", "") in bname.replace("-", "") for kw in _NEXT_DAY_KEYWORDS):
                nd_names.append(bname)
                nd_lots += net_l
            if bname in _RETAIL_EXACT or bname.replace("-", "") in _RETAIL_EXACT:
                retail_names.append(bname)

        vol1_lots = max(1.0, vol_windows.get(1, 0) / 1000.0)
        return {
            "main_1": _conc(t1, 1),
            "main_5": _conc(t5, 5),
            "main_10": _conc(t10, 10),
            "main_20": None,
            "next_day_ratio": round(min(95.0, (nd_lots / vol1_lots) * 100.0), 2),
            "next_day_names": nd_names,
            "retail_buy_names": retail_names,
        }
