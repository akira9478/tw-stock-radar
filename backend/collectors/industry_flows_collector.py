"""Official free Taiwan Industry Classification (TWSE/TPEx) & Market-Wide Daily Flows Collector.

1. Industry classification (100% free open data, synced weekly):
   - TWSE: https://openapi.twse.com.tw/v1/opendata/t187ap03_L
   - TPEx: https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O
   Unlocks:
   - Water-Level Layer A: 電子 − 非電子 20 日報酬中位差
   - Paper Portfolio KPI: 電子曝險佔比 %
   - Strategy: 產業族群點火 (sector_ignition)

2. Market-wide institutional foreign net TWD & total margin balance TWD (100% free TWSE RWD JSON):
   - BFI82U: https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&dayDate=YYYYMMDD
   - MI_MARGN: https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&date=YYYYMMDD&selectType=MS
   Unlocks:
   - Water-Level Layer A: 外資 20 日累計 ÷ 20 日成交金額
   - Water-Level Layer A: 融資餘額 20 日變化
   - Water-Level Layer A: 融資增速 − 指數漲速（60 日）
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import math
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from database import RadarDatabase
from .http_client import RateLimitedHttpClient

logger = logging.getLogger(__name__)

TWSE_INDUSTRY_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TPEX_INDUSTRY_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
TWSE_BFI82U_URL = "https://www.twse.com.tw/rwd/zh/fund/BFI82U"
TWSE_MARGIN_MS_URL = "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN"
TWSE_BROKER_HQ_URL = "https://openapi.twse.com.tw/v1/brokerService/brokerList"
TWSE_BROKER_BRANCH_URL = "https://openapi.twse.com.tw/v1/opendata/OpenData_BRK02"

_TW_ADDR_RE = re.compile(
    r"(?P<city>(?:臺|台)(?:北|中|南|東)|新北|桃園|新竹|苗栗|彰化|南投|雲林|嘉義|屏東|宜蘭|花蓮|澎湖|金門|連江|基隆)(?:市|縣)"
    r"\s*(?P<dist>[\u4e00-\u9fff]{1,3}(?:區|鄉|鎮|市))?"
)

_PARK_LOCATIONS: Tuple[Tuple[str, str, str], ...] = (
    ("新竹科學", "新竹市", "東區"),
    ("竹科", "新竹市", "東區"),
    ("竹南科學", "苗栗縣", "竹南鎮"),
    ("中部科學", "台中市", "西屯區"),
    ("南部科學", "台南市", "新市區"),
    ("台南科學", "台南市", "新市區"),
    ("高雄科學", "高雄市", "路竹區"),
    ("路竹科學", "高雄市", "路竹區"),
    ("內湖科技園區", "台北市", "內湖區"),
    ("南港軟體", "台北市", "南港區"),
)


def parse_tw_city_district(address: str) -> Tuple[str, str]:
    """Extract normalized (city, district) from a Taiwan postal address (normalizes 臺 -> 台, handles science parks)."""
    raw = str(address or "").strip().replace("臺", "台")
    if not raw:
        return "", ""
    m = _TW_ADDR_RE.search(raw)
    if m:
        city = m.group("city")
        full_span = m.group(0)
        city_suffix = "市" if f"{city}市" in full_span else ("縣" if f"{city}縣" in full_span else "")
        city_full = f"{city}{city_suffix}" if city_suffix else city
        dist = str(m.group("dist") or "").strip()
        return city_full, dist
    for kw, city_full, dist in _PARK_LOCATIONS:
        if kw in raw:
            return city_full, dist
    return "", ""

# Official Taiwan Securities Industry Code -> Standard Name
TW_INDUSTRY_CODE_MAP: Dict[str, str] = {
    "01": "水泥工業",
    "02": "食品工業",
    "03": "塑膠工業",
    "04": "紡織纖維",
    "05": "電機機械",
    "06": "電器電纜",
    "07": "化學生技醫療",
    "08": "玻璃陶瓷",
    "09": "造紙工業",
    "10": "鋼鐵工業",
    "11": "橡膠工業",
    "12": "汽車工業",
    "13": "電子工業",
    "14": "建材營造",
    "15": "航運業",
    "16": "觀光餐旅",
    "17": "金融保險業",
    "18": "貿易百貨",
    "19": "綜合",
    "20": "其他",
    "21": "化學工業",
    "22": "生技醫療業",
    "23": "油電燃氣業",
    "24": "半導體業",
    "25": "電腦及週邊設備業",
    "26": "光電業",
    "27": "通信網路業",
    "28": "電子零組件業",
    "29": "電子通路業",
    "30": "資訊服務業",
    "31": "其他電子業",
    "32": "文化創意業",
    "33": "農業科技業",
    "34": "電子商務",
    "35": "綠能環保",
    "36": "數位雲端",
    "37": "運動休閒",
    "38": "居家生活",
}

ELECTRONICS_CODES = {"13", "24", "25", "26", "27", "28", "29", "30", "31", "36"}
ELECTRONICS_KEYWORDS = (
    "半導體",
    "電腦",
    "光電",
    "通信網路",
    "電子",
    "資訊服務",
    "數位雲端",
)


def _to_float(val: Any) -> float:
    if val is None:
        return 0.0
    s = str(val).replace(",", "").replace("+", "").replace("%", "").strip()
    if not s or s in ("--", "---", "-", "N/A"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _normalize_industry(raw_val: Any) -> Tuple[str, str, int]:
    """Return (industry_code, industry_name, is_electronics)."""
    s = str(raw_val or "").strip()
    if not s:
        return "", "", 0
    # Numeric code (e.g. "24", "09", "24.0")
    digits = s.split(".")[0].zfill(2) if s.replace(".", "").isdigit() else ""
    if digits and digits in TW_INDUSTRY_CODE_MAP:
        name = TW_INDUSTRY_CODE_MAP[digits]
        is_elec = 1 if digits in ELECTRONICS_CODES else 0
        return digits, name, is_elec
    # Chinese industry name directly
    code = ""
    for k, v in TW_INDUSTRY_CODE_MAP.items():
        if v == s or s in v or v in s:
            code = k
            break
    is_elec = 1 if (code in ELECTRONICS_CODES or any(kw in s for kw in ELECTRONICS_KEYWORDS)) else 0
    return code, s, is_elec


class IndustryAndFlowsCollector:
    """Syncs official TWSE/TPEx stock industry metadata & market-wide daily foreign/margin flows."""

    def __init__(
        self,
        db: RadarDatabase,
        http: RateLimitedHttpClient,
        progress_cb: Optional[Callable[[str, int, str], None]] = None,
    ) -> None:
        self.db = db
        self.http = http
        self.progress_cb = progress_cb

    def sync_industries(self, force: bool = False) -> Dict[str, int]:
        """Sync TWSE + TPEx industry classifications & company registered addresses once every 7 days."""
        today = dt.date.today()
        if not force:
            # Repair any previously stored addresses (e.g. 新竹科學園區) locally without network
            with self.db.connect() as conn:
                unparsed = conn.execute(
                    "SELECT symbol, company_address FROM stocks WHERE company_address != '' AND company_city = ''"
                ).fetchall()
            if unparsed:
                repaired = []
                for r in unparsed:
                    c, d = parse_tw_city_district(str(r["company_address"]))
                    if c:
                        repaired.append((str(r["company_address"]), c, d, str(r["symbol"])))
                if repaired:
                    self.db.update_stock_addresses(repaired)
                    logger.info("Repaired parsed city/district for %d science-park company addresses", len(repaired))

            last_str = self.db.get_checkpoint("industry_meta", "ALL")
            # Also trigger a one-time refresh if addresses haven't been backfilled yet
            addr_done = self.db.get_checkpoint("company_addresses", "ALL")
            if last_str and addr_done:
                try:
                    last_d = dt.date.fromisoformat(last_str)
                    if (today - last_d).days < 7:
                        return {"updated": 0, "skipped": 1}
                except ValueError:
                    pass

        if self.progress_cb:
            self.progress_cb("industry", 22, "同步上市櫃官方產業別與公司登記地（解鎖電子曝險、產業點火與地緣分點）...")

        updates: List[Tuple[str, str, int, str]] = []
        addr_updates: List[Tuple[str, str, str, str]] = []

        # 1. TWSE listed companies
        try:
            twse_rows = self.http.get_json(TWSE_INDUSTRY_URL)
            for row in twse_rows if isinstance(twse_rows, list) else []:
                if not isinstance(row, dict):
                    continue
                sym = str(row.get("公司代號") or row.get("Code") or "").strip()
                raw_ind = row.get("產業別") or row.get("Industry") or ""
                if sym and raw_ind:
                    code, name, is_elec = _normalize_industry(raw_ind)
                    if name:
                        updates.append((code, name, is_elec, sym))
                raw_addr = str(row.get("住址") or row.get("公司地址") or row.get("Address") or "").strip()
                if sym and raw_addr:
                    city, dist = parse_tw_city_district(raw_addr)
                    addr_updates.append((raw_addr, city, dist, sym))
        except Exception as exc:
            logger.warning("TWSE industry sync failed (non-fatal): %s", exc)

        # 2. TPEx OTC companies
        try:
            tpex_rows = self.http.get_json(TPEX_INDUSTRY_URL)
            for row in tpex_rows if isinstance(tpex_rows, list) else []:
                if not isinstance(row, dict):
                    continue
                sym = str(row.get("SecuritiesCompanyCode") or row.get("公司代號") or "").strip()
                raw_ind = row.get("SecuritiesIndustryCode") or row.get("產業別") or ""
                if sym and raw_ind:
                    code, name, is_elec = _normalize_industry(raw_ind)
                    if name:
                        updates.append((code, name, is_elec, sym))
                raw_addr = str(
                    row.get("Address")
                    or row.get("CompanyAddress")
                    or row.get("住址")
                    or row.get("公司地址")
                    or ""
                ).strip()
                if sym and raw_addr:
                    city, dist = parse_tw_city_district(raw_addr)
                    addr_updates.append((raw_addr, city, dist, sym))
        except Exception as exc:
            logger.warning("TPEx industry sync failed (non-fatal): %s", exc)

        written = self.db.update_stock_industries(updates)
        addr_written = self.db.update_stock_addresses(addr_updates)
        if written > 0:
            self.db.set_checkpoint("industry_meta", "ALL", today.isoformat(), source="twse_tpex")
            logger.info("Updated industry classification for %d stocks", written)
        if addr_written > 0:
            self.db.set_checkpoint("company_addresses", "ALL", today.isoformat(), source="twse_tpex")
            logger.info("Updated company addresses for %d stocks", addr_written)
        return {"updated": written, "addresses_updated": addr_written, "skipped": 0}

    def sync_broker_offices(self, force: bool = False) -> Dict[str, int]:
        """Sync official TWSE broker HQ & branch office addresses once every 30 days for geo-broker detection."""
        today = dt.date.today()
        if not force and self.db.get_broker_offices_count() > 0:
            last_str = self.db.get_checkpoint("broker_offices", "ALL")
            if last_str:
                try:
                    last_d = dt.date.fromisoformat(last_str)
                    if (today - last_d).days < 30:
                        return {"updated": 0, "skipped": 1}
                except ValueError:
                    pass

        now_ts = dt.datetime.now().isoformat(timespec="seconds")
        office_rows: List[Tuple[str, str, str, str, str, str, str]] = []

        def _pick_first(row: Dict[str, Any], keys: Tuple[str, ...]) -> str:
            for k in keys:
                val = row.get(k)
                if val is not None and str(val).strip():
                    return str(val).strip()
            # Fuzzy fallback on Chinese/English key names
            for k, val in row.items():
                if val is None or not str(val).strip():
                    continue
                kl = str(k).lower()
                if any(t.lower() in kl for t in keys):
                    return str(val).strip()
            return ""

        def _parse_broker_payload(payload: Any) -> None:
            # Format A: TWSE OpenAPI flat JSON array of dicts (brokerList & OpenData_BRK02)
            if isinstance(payload, list):
                for row in payload:
                    if not isinstance(row, dict):
                        continue
                    bid = _pick_first(row, ("Code", "BrokerCode", "BranchCode", "證券商代號", "分公司代號", "券商代號", "代號"))
                    bname = _pick_first(row, ("Name", "BrokerName", "BranchName", "證券商名稱", "分公司名稱", "券商名稱", "簡稱", "名稱"))
                    addr = _pick_first(row, ("Address", "營業處所地址", "分公司地址", "地址", "住址"))
                    if not bname or not addr:
                        continue
                    city, dist = parse_tw_city_district(addr)
                    if not city:
                        continue
                    bkey = f"{bid}:{bname}" if bid else bname
                    office_rows.append((bkey, bid, bname, addr, city, dist, now_ts))
                return

            # Format B: TWSE RWD {fields: [...], data: [[...]]}
            if isinstance(payload, dict):
                fields = [str(f).strip() for f in (payload.get("fields") or [])]
                data = payload.get("data") or []
                if not isinstance(data, list):
                    return
                id_idx = next((i for i, f in enumerate(fields) if "代號" in f), 0)
                name_idx = next((i for i, f in enumerate(fields) if "名稱" in f or "券商" in f), 1)
                addr_idx = next((i for i, f in enumerate(fields) if "地址" in f or "住址" in f), 3)
                for row in data:
                    if not isinstance(row, list) or len(row) <= max(id_idx, name_idx, addr_idx):
                        continue
                    bid = str(row[id_idx] or "").strip()
                    bname = str(row[name_idx] or "").strip()
                    addr = str(row[addr_idx] or "").strip()
                    if not bname or not addr:
                        continue
                    city, dist = parse_tw_city_district(addr)
                    if not city:
                        continue
                    bkey = f"{bid}:{bname}" if bid else bname
                    office_rows.append((bkey, bid, bname, addr, city, dist, now_ts))

        for url in (TWSE_BROKER_HQ_URL, TWSE_BROKER_BRANCH_URL):
            try:
                payload = self.http.get_json(url)
                _parse_broker_payload(payload)
            except Exception as exc:
                logger.warning("TWSE broker office list fetch skipped (%s): %s", url, exc)

        written = self.db.upsert_broker_offices(office_rows)
        if written > 0:
            self.db.set_checkpoint("broker_offices", "ALL", today.isoformat(), source="twse")
            logger.info("Synced %d TWSE broker office locations for geo matching", written)
        return {"updated": written, "skipped": 0}

    def sync_market_daily_flows(
        self,
        trade_dates: List[str],
        max_backfill_days: int = 5,
    ) -> Dict[str, int]:
        """Fetch TWSE market-wide foreign net TWD (BFI82U) & margin balance TWD (MI_MARGN?selectType=MS).

        Processes newest missing dates first, capped by `max_backfill_days` so daily runs stay fast
        while gradually building up the full 60-day history (or call with max_backfill_days=70 during sync).
        """
        existing = self.db.get_existing_flow_dates()
        missing = [d for d in sorted(set(trade_dates), reverse=True) if d not in existing]
        targets = missing[: max(1, int(max_backfill_days))]
        if not targets:
            return {"written": 0, "skipped": len(existing)}

        if self.progress_cb:
            self.progress_cb(
                "market_flows",
                26,
                f"同步大盤外資買賣超與融資餘額總計（補齊 {len(targets)} 個交易日）...",
            )

        rows: List[Tuple[str, float, float, float]] = []
        for t_date in targets:
            d_param = t_date.replace("-", "")
            foreign_net = 0.0
            margin_bal = 0.0
            got_any = False

            # BFI82U: Market-wide institutional buy/sell value (TWD)
            try:
                bfi = self.http.get_json(
                    TWSE_BFI82U_URL,
                    params={"response": "json", "dayDate": d_param},
                )
                if isinstance(bfi, dict) and str(bfi.get("stat", "")).upper() == "OK":
                    for row in bfi.get("data", []):
                        if not isinstance(row, list) or len(row) < 4:
                            continue
                        label = str(row[0]).strip()
                        if "外資" in label:
                            foreign_net += _to_float(row[3])
                            got_any = True
            except Exception as exc:
                logger.debug("BFI82U fetch skipped for %s: %s", t_date, exc)

            # MI_MARGN (selectType=MS): Market-wide credit summary -> 融資金額(仟元)
            try:
                mg = self.http.get_json(
                    TWSE_MARGIN_MS_URL,
                    params={"response": "json", "date": d_param, "selectType": "MS"},
                )
                if isinstance(mg, dict) and str(mg.get("stat", "")).upper() == "OK":
                    tables = mg.get("tables", [])
                    summary_rows = tables[0].get("data", []) if tables else mg.get("creditList", [])
                    for row in summary_rows if isinstance(summary_rows, list) else []:
                        if not isinstance(row, list) or len(row) < 6:
                            continue
                        label = str(row[0]).strip()
                        if "融資金額" in label:
                            # Column 5 is 今日餘額 (in 仟元 = 1,000 TWD)
                            margin_bal = _to_float(row[5]) * 1000.0
                            got_any = True
                            break
            except Exception as exc:
                logger.debug("MI_MARGN summary fetch skipped for %s: %s", t_date, exc)

            if got_any:
                mkt_turnover = self.db.get_total_turnover_for_date(t_date)
                rows.append((t_date, round(foreign_net, 2), round(mkt_turnover, 2), round(margin_bal, 2)))

        written = self.db.upsert_market_daily_flows(rows)
        logger.info("Synced market_daily_flows for %d/%d target dates", written, len(targets))
        return {"written": written, "targets": len(targets)}


def seed_demo_industries_and_flows(db: RadarDatabase, trade_dates: List[str]) -> None:
    """Seed fictional industry classifications & 120d market-wide flows for --demo offline runs."""
    stocks = db.get_all_stocks()
    demo_ind_map = {
        "9999": ("24", "半導體業", 1),
        "8888": ("28", "電子零組件業", 1),
        "7777": ("26", "光電業", 1),
        "6666": ("25", "電腦及週邊設備業", 1),
        "5555": ("27", "通信網路業", 1),
        "4444": ("24", "半導體業", 1),
        "3333": ("15", "航運業", 0),
        "2222": ("17", "金融保險業", 0),
    }
    ind_rows: List[Tuple[str, str, int, str]] = []
    fallback_choices = [
        ("24", "半導體業", 1),
        ("28", "電子零組件業", 1),
        ("25", "電腦及週邊設備業", 1),
        ("15", "航運業", 0),
        ("17", "金融保險業", 0),
        ("10", "鋼鐵工業", 0),
    ]
    for sym in stocks:
        if sym in demo_ind_map:
            c, n, e = demo_ind_map[sym]
        else:
            idx = hashlib.sha256(sym.encode("utf-8")).digest()[0] % len(fallback_choices)
            c, n, e = fallback_choices[idx]
        ind_rows.append((c, n, e, sym))
    db.update_stock_industries(ind_rows)

    flow_rows: List[Tuple[str, float, float, float]] = []
    margin = 285_000_000_000.0  # ~2850 億
    for idx, d in enumerate(sorted(trade_dates)):
        wave = math.sin(idx / 11.0)
        foreign_net = round((wave * 12_000_000_000.0) + ((idx % 5) - 2) * 1_800_000_000.0, 2)
        turnover = 360_000_000_000.0 + (idx % 7) * 15_000_000_000.0
        margin = max(180_000_000_000.0, margin * (1.0 + 0.0012 * math.cos(idx / 14.0)))
        flow_rows.append((d, foreign_net, turnover, round(margin, 2)))
    db.upsert_market_daily_flows(flow_rows)
