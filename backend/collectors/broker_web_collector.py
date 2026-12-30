"""Free public Taiwan broker branch scraper & 5-pillar behavior analyzer (`broker_web`).

Zero CAPTCHA, zero login, zero Selenium — uses public Sysjust broker web mirrors (`zco.djhtm` & `zco0.djhtm`)
with polite rate limiting, automatic multi-mirror failover, SQLite persistence, and transparent fallback to
`exchange_real` whenever a server is unavailable or daily branch tables are not yet published.

Five Analytical Pillars:
1. 隔日沖分點 (Next-Day Trader):
   - Behavior-first via `zco0.djhtm` / SQLite history (actual next-day flip rate on THIS stock over ~60 days)
   - Surge-entry anomaly detection (strong up-day + heavy 1D buy with zero prior 5D/20D accumulation)
   - Watchlist prior fallback when historical sample is small
2. 當沖分點 (Intraday / High-Turnover Branch):
   - Pairs official exchange day-trade ratio with branch-level intraday round-trip ratio `2*min(buy,sell)/(buy+sell)`
3. 波段主力分點 (Swing Accumulator & Concentration):
   - Multi-window (`1D`, `5D`, `20D`) net concentration `(top15_buy_net - top15_sell_net) / period_volume`
   - Cross-window persistent accumulators with high buy purity & low flip rate
4. 地緣分點 (Geo-Proximity Branch):
   - Matches official TWSE/TPEx company registered city/district against cached TWSE broker office locations
     (with Taipei core commercial district clearly annotated to prevent false positives)
5. 散戶指標分點 (Retail Hub Alert):
   - Tracks major online/retail hubs (國泰-敦南, 新光, 永豐金, 玉山, 台新, 元大/富邦總公司, etc.)
   - Combines with main-force concentration sign into 3 alert levels:
     `CAUTION_BUY` (⚠️ 散戶接盤注意) / `WATCH_BUY` (👀 散戶指標現身) / `WASH_OUT` (✅ 散戶洗出)
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlparse

from database import RadarDatabase
from .http_client import RateLimitedHttpClient

logger = logging.getLogger(__name__)

# Public Sysjust broker web mirrors (same HTML table format, zero CAPTCHA, zero login)
DEFAULT_SYSJUST_MIRRORS: List[str] = [
    "https://djinfo.cathaysec.com.tw",
    "https://fubon-ebrokerdj.fbs.com.tw",
    "https://concords.moneydj.com",
]

# Default watchlists (all customizable in config.yaml -> data_sources.branch_collector)
DEFAULT_NEXT_DAY_BRANCHES: List[str] = [
    "凱基-台北",
    "凱基台北",
    "凱基-松山",
    "凱基松山",
    "富邦-嘉義",
    "富邦嘉義",
    "永豐金-嘉義",
    "兆豐-嘉義",
    "元大-土城永寧",
    "土城永寧",
    "永豐金-松山",
    "群益金鼎-大安",
    "富邦-建國",
    "富邦-仁愛",
    "統一-虎尾",
    "凱基-虎尾",
    "富邦-虎尾",
    "元大-虎尾",
    "元富-城中",
    "統一-敦南",
    "國票-安和",
]

DEFAULT_SHORT_SWING_BRANCHES: List[str] = [
    "美林",
    "摩根大通",
    "新加坡商瑞銀",
    "高盛",
    "凱基-信義",
    "國票-敦北",
    "大昌",
]

# Core retail / online-account hubs ("四大散戶指標"): used for thresholded 3-level alert
# (Excludes 元大/富邦 HQ by default because their HQs carry heavy ETF/warrant/institutional market-making noise)
DEFAULT_RETAIL_BRANCHES: List[str] = [
    "國泰-敦南",
    "國泰敦南",
    "國泰-綜合",
    "國泰-館前",
    "國泰",
    "新光",
    "永豐金-敦南",
    "永豐金",
    "玉山",
]

# Specific exact/HQ names that represent core retail hubs
_HQ_EXACT_RETAIL_NAMES = {
    "國泰",
    "國泰證券",
    "國泰-綜合",
    "國泰綜合",
    "國泰-敦南",
    "國泰敦南",
    "國泰-館前",
    "新光",
    "新光證券",
    "新光-總公司",
    "玉山",
    "玉山證券",
    "玉山-總公司",
    "永豐金",
    "永豐金證券",
    "永豐金-總公司",
    "永豐金-敦南",
}

TAIPEI_CORE_DISTRICTS = {"信義區", "大安區", "中山區", "松山區", "中正區"}

# Common Taiwan branch-name locality -> (city, district) fallback when broker_offices DB is sparse
_LOCALITY_FALLBACK: List[Tuple[str, str, str]] = [
    ("竹科", "新竹市", "東區"),
    ("竹北", "新竹縣", "竹北市"),
    ("新竹", "新竹市", ""),
    ("中壢", "桃園市", "中壢區"),
    ("桃園", "桃園市", "桃園區"),
    ("南崁", "桃園市", "蘆竹區"),
    ("林口", "新北市", "林口區"),
    ("板橋", "新北市", "板橋區"),
    ("新莊", "新北市", "新莊區"),
    ("三重", "新北市", "三重區"),
    ("中和", "新北市", "中和區"),
    ("永和", "新北市", "永和區"),
    ("新店", "新北市", "新店區"),
    ("汐止", "新北市", "汐止區"),
    ("土城", "新北市", "土城區"),
    ("淡水", "新北市", "淡水區"),
    ("內湖", "台北市", "內湖區"),
    ("南港", "台北市", "南港區"),
    ("士林", "台北市", "士林區"),
    ("北投", "台北市", "北投區"),
    ("基隆", "基隆市", ""),
    ("頭份", "苗栗縣", "頭份市"),
    ("苗栗", "苗栗縣", "苗栗市"),
    ("豐原", "台中市", "豐原區"),
    ("沙鹿", "台中市", "沙鹿區"),
    ("大里", "台中市", "大里區"),
    ("台中", "台中市", ""),
    ("臺中", "台中市", ""),
    ("彰化", "彰化縣", "彰化市"),
    ("員林", "彰化縣", "員林市"),
    ("南投", "南投縣", "南投市"),
    ("草屯", "南投縣", "草屯鎮"),
    ("虎尾", "雲林縣", "虎尾鎮"),
    ("斗六", "雲林縣", "斗六市"),
    ("嘉義", "嘉義市", ""),
    ("永康", "台南市", "永康區"),
    ("新營", "台南市", "新營區"),
    ("善化", "台南市", "善化區"),
    ("台南", "台南市", ""),
    ("臺南", "台南市", ""),
    ("鳳山", "高雄市", "鳳山區"),
    ("左營", "高雄市", "左營區"),
    ("楠梓", "高雄市", "楠梓區"),
    ("岡山", "高雄市", "岡山區"),
    ("高雄", "高雄市", ""),
    ("屏東", "屏東縣", "屏東市"),
    ("宜蘭", "宜蘭縣", "宜蘭市"),
    ("羅東", "宜蘭縣", "羅東鎮"),
    ("花蓮", "花蓮縣", "花蓮市"),
    ("台東", "台東縣", "台東市"),
]


@dataclass
class RawBranchRow:
    """Single row parsed from Sysjust `zco.djhtm`."""

    side: str  # "BUY" or "SELL"
    branch_name: str
    branch_id: str  # from zco0 href if available
    bhid: str  # broker HQ code from zco0 href
    b_code: str  # branch query code from zco0 href
    buy_lots: int
    sell_lots: int
    net_lots: int

    @property
    def buy_shares(self) -> int:
        return self.buy_lots * 1000

    @property
    def sell_shares(self) -> int:
        return self.sell_lots * 1000

    @property
    def net_shares(self) -> int:
        return (self.buy_lots - self.sell_lots) * 1000

    @property
    def matched_lots(self) -> int:
        return min(self.buy_lots, self.sell_lots)

    @property
    def round_trip_ratio(self) -> float:
        total = self.buy_lots + self.sell_lots
        if total <= 0:
            return 0.0
        return (2.0 * self.matched_lots) / total

    @property
    def buy_purity(self) -> float:
        if self.buy_lots <= 0:
            return 0.0
        return max(0.0, (self.buy_lots - self.sell_lots) / self.buy_lots)


def _parse_int_lots(text: str) -> Optional[int]:
    s = str(text or "").replace(",", "").replace("+", "").replace("%", "").strip()
    if not s or s in ("--", "-", "N/A"):
        return None
    try:
        return int(round(float(s)))
    except ValueError:
        return None


class _ZcoTableParser(HTMLParser):
    """Stdlib HTML parser for Sysjust `zco.djhtm` buy/sell top-15 table."""

    def __init__(self) -> None:
        super().__init__()
        self._in_tr = False
        self._in_td = False
        self._cur_cells: List[Tuple[str, str]] = []  # (text, href)
        self._cur_text: List[str] = []
        self._cur_href: str = ""
        self.rows: List[List[Tuple[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._in_tr = True
            self._cur_cells = []
        elif t in ("td", "th") and self._in_tr:
            self._in_td = True
            self._cur_text = []
            self._cur_href = ""
        elif t == "a" and self._in_td:
            for k, v in attrs:
                if k.lower() == "href" and v and not self._cur_href:
                    self._cur_href = v

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_td:
            self._in_td = False
            txt = "".join(self._cur_text).replace("\xa0", " ").strip()
            txt = re.sub(r"\s+", " ", txt)
            self._cur_cells.append((txt, self._cur_href))
        elif t == "tr" and self._in_tr:
            self._in_tr = False
            if self._cur_cells:
                self.rows.append(self._cur_cells)

    def handle_data(self, data: str) -> None:
        if self._in_td:
            self._cur_text.append(data)


def _extract_zco0_params(href: str) -> Tuple[str, str]:
    """Extract (BHID, b_code) from a `zco0.djhtm?a=2330&b=9268&BHID=9200` link."""
    if not href or "zco0" not in href.lower():
        return "", ""
    try:
        parsed = urlparse(href)
        qs = parse_qs(parsed.query)
        bhid = (qs.get("BHID") or qs.get("bhid") or [""])[0].strip()
        b_code = (qs.get("b") or qs.get("B") or [""])[0].strip()
        return bhid, b_code
    except Exception:
        return "", ""


def parse_zco_html(html: str) -> Dict[str, Any]:
    """Parse Sysjust `zco.djhtm` HTML into structured top-15 buy/sell branch rows & summary totals.

    Handles BOTH Sysjust table variants:
    - Variant A: Single 10-column dual-side rows ([0..4] Buy | [5..9] Sell)
    - Variant B: Two separate 5-column tables/sections (headed by 買超券商 / 賣超券商)
    """
    parser = _ZcoTableParser()
    parser.feed(html)

    buy_rows: List[RawBranchRow] = []
    sell_rows: List[RawBranchRow] = []
    seen_buy: set[str] = set()
    seen_sell: set[str] = set()
    total_buy_net_lots: Optional[int] = None
    total_sell_net_lots: Optional[int] = None
    current_side: str = ""

    def _is_branch_name(name: str) -> bool:
        if not name or len(name) > 24:
            return False
        bad = (
            "買超券商",
            "賣超券商",
            "合計",
            "買進",
            "賣出",
            "差額",
            "佔成交",
            "主力",
            "日期",
            "序號",
            "券商名稱",
            "資料期間",
            "單位",
        )
        if any(b in name for b in bad):
            return False
        return bool(re.search(r"[\u4e00-\u9fffA-Za-z]", name))

    def _append_row(
        side: str,
        name: str,
        href: str,
        b_lots: int,
        s_lots: int,
        net_val: Optional[int],
    ) -> None:
        if not _is_branch_name(name) or (b_lots <= 0 and s_lots <= 0):
            return
        nv = net_val if net_val is not None else (b_lots - s_lots)
        if side == "SELL" and nv > 0 and s_lots > b_lots:
            nv = -nv
        bhid, bcode = _extract_zco0_params(href)
        if side == "BUY":
            if name in seen_buy:
                return
            seen_buy.add(name)
            buy_rows.append(
                RawBranchRow(
                    side="BUY",
                    branch_name=name,
                    branch_id=bcode or bhid,
                    bhid=bhid,
                    b_code=bcode,
                    buy_lots=max(0, b_lots),
                    sell_lots=max(0, s_lots),
                    net_lots=nv,
                )
            )
        elif side == "SELL":
            if name in seen_sell:
                return
            seen_sell.add(name)
            sell_rows.append(
                RawBranchRow(
                    side="SELL",
                    branch_name=name,
                    branch_id=bcode or bhid,
                    bhid=bhid,
                    b_code=bcode,
                    buy_lots=max(0, b_lots),
                    sell_lots=max(0, s_lots),
                    net_lots=nv,
                )
            )

    for cells in parser.rows:
        texts = [c[0] for c in cells]
        joined = " ".join(texts)

        # Track section header for 5-column separate-table variant
        if "買超券商" in joined and "賣超券商" not in joined:
            current_side = "BUY"
            continue
        if "賣超券商" in joined and "買超券商" not in joined:
            current_side = "SELL"
            continue

        # Capture summary row ("合計買超張數" / "合計賣超張數") if present
        if "合計買超" in joined or "合計賣超" in joined:
            for idx, txt in enumerate(texts):
                if "合計買超" in txt and idx + 1 < len(texts):
                    v = _parse_int_lots(texts[idx + 1])
                    if v is not None:
                        total_buy_net_lots = abs(v)
                elif "合計賣超" in txt and idx + 1 < len(texts):
                    v = _parse_int_lots(texts[idx + 1])
                    if v is not None:
                        total_sell_net_lots = abs(v)
            continue

        # Variant A: 10-column dual table
        if len(cells) >= 10:
            left_name, left_href = cells[0]
            lb = _parse_int_lots(cells[1][0])
            ls = _parse_int_lots(cells[2][0])
            ln = _parse_int_lots(cells[3][0])
            if lb is not None and ls is not None:
                _append_row("BUY", left_name, left_href, lb, ls, ln)

            right_name, right_href = cells[5]
            rb = _parse_int_lots(cells[6][0])
            rs = _parse_int_lots(cells[7][0])
            rn = _parse_int_lots(cells[8][0])
            if rb is not None and rs is not None:
                _append_row("SELL", right_name, right_href, rb, rs, rn)
            continue

        # Variant B: 5-column separate buy/sell table rows
        if 4 <= len(cells) <= 6 and current_side in ("BUY", "SELL"):
            bname, bhref = cells[0]
            b_lots = _parse_int_lots(cells[1][0])
            s_lots = _parse_int_lots(cells[2][0])
            n_lots = _parse_int_lots(cells[3][0])
            if b_lots is not None and s_lots is not None:
                _append_row(current_side, bname, bhref, b_lots, s_lots, n_lots)

    if total_buy_net_lots is None:
        total_buy_net_lots = sum(max(0, r.net_lots) for r in buy_rows)
    if total_sell_net_lots is None:
        total_sell_net_lots = sum(abs(r.net_lots) for r in sell_rows)

    return {
        "buy_rows": buy_rows[:15],
        "sell_rows": sell_rows[:15],
        "total_buy_net_lots": int(total_buy_net_lots),
        "total_sell_net_lots": int(total_sell_net_lots),
    }


def parse_zco0_history_html(html: str) -> List[Dict[str, Any]]:
    """Parse Sysjust `zco0.djhtm` daily history rows for a single (symbol, branch).

    Returns list of dicts sorted ascending by trade_date:
    [{"trade_date": "YYYY-MM-DD", "buy_lots": int, "sell_lots": int, "net_lots": int}]
    """
    parser = _ZcoTableParser()
    parser.feed(html)
    out: List[Dict[str, Any]] = []
    seen_dates: set[str] = set()
    date_re = re.compile(r"^(\d{4})[/\-](\d{1,2})[/\-](\d{1,2})$")
    roc_re = re.compile(r"^(\d{2,3})[/\-](\d{1,2})[/\-](\d{1,2})$")

    for cells in parser.rows:
        if len(cells) < 4:
            continue
        d_txt = cells[0][0].strip()
        iso_date = ""
        m = date_re.match(d_txt)
        if m:
            iso_date = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        else:
            rm = roc_re.match(d_txt)
            if rm:
                iso_date = f"{int(rm.group(1)) + 1911:04d}-{int(rm.group(2)):02d}-{int(rm.group(3)):02d}"
        if not iso_date or iso_date in seen_dates:
            continue
        b_lots = _parse_int_lots(cells[1][0])
        s_lots = _parse_int_lots(cells[2][0])
        if b_lots is None or s_lots is None:
            continue
        n_lots = _parse_int_lots(cells[3][0])
        if n_lots is None:
            n_lots = b_lots - s_lots
        seen_dates.add(iso_date)
        out.append(
            {
                "trade_date": iso_date,
                "buy_lots": max(0, b_lots),
                "sell_lots": max(0, s_lots),
                "net_lots": int(n_lots),
            }
        )

    out.sort(key=lambda r: r["trade_date"])
    return out


def compute_behavior_metrics(history_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute real per-stock behavior metrics for a single broker branch from its daily history.

    - `buy_events`: days where the branch had a meaningful net buy (>= 10 lots).
    - `next_day_flips`: among those buy events (excluding the final day), how many times the branch
      net-sold >= 50% of that buy within the next 1~2 trading days.
    - `flip_rate`: next_day_flips / evaluable_buy_events.
    - `buy_purity`: total_net_buy / total_buy (1.0 = pure accumulation, 0.0 = round-trip/net-seller).
    """
    if not history_rows:
        return {
            "sample_days": 0,
            "buy_events": 0,
            "next_day_flips": 0,
            "flip_rate": 0.0,
            "buy_purity": 0.0,
        }

    total_buy = sum(int(r.get("buy_lots", 0)) for r in history_rows)
    total_sell = sum(int(r.get("sell_lots", 0)) for r in history_rows)
    buy_purity = max(0.0, (total_buy - total_sell) / total_buy) if total_buy > 0 else 0.0

    # Adaptive threshold: >= 10 lots or >= 25% of average positive buy day
    pos_nets = [int(r["net_lots"]) for r in history_rows if int(r.get("net_lots", 0)) > 0]
    min_event_lots = max(10, int(round((sum(pos_nets) / len(pos_nets)) * 0.35))) if pos_nets else 10

    buy_events = 0
    next_day_flips = 0
    n = len(history_rows)

    for i in range(n - 1):  # exclude last row (no T+1 yet)
        net_i = int(history_rows[i].get("net_lots", 0))
        if net_i < min_event_lots:
            continue
        buy_events += 1
        # Check T+1 and T+2 combined selling pressure
        sell_after = 0
        for j in (i + 1, i + 2):
            if j < n:
                nj = int(history_rows[j].get("net_lots", 0))
                if nj < 0:
                    sell_after += abs(nj)
        if sell_after >= net_i * 0.50:
            next_day_flips += 1

    flip_rate = (next_day_flips / buy_events) if buy_events > 0 else 0.0
    return {
        "sample_days": n,
        "buy_events": buy_events,
        "next_day_flips": next_day_flips,
        "flip_rate": round(flip_rate, 4),
        "buy_purity": round(buy_purity, 4),
    }


def _match_retail_hub(branch_name: str, custom_list: Sequence[str]) -> bool:
    bn = str(branch_name or "").strip()
    if not bn:
        return False
    bn_compact = bn.replace("-", "").replace(" ", "")
    for item in custom_list:
        kw = str(item or "").strip()
        if not kw:
            continue
        kw_compact = kw.replace("-", "").replace(" ", "")
        # Short HQ names like "國泰", "富邦", "元大", "永豐金", "新光", "玉山", "台新"
        # match exact HQ / 證券 / 總公司 / 綜合 so regional branches like 富邦-嘉義 aren't misclassified as retail HQ
        if len(kw_compact) <= 3:
            if bn_compact in (
                kw_compact,
                f"{kw_compact}證券",
                f"{kw_compact}綜合",
                f"{kw_compact}綜合證券",
                f"{kw_compact}總公司",
            ):
                return True
        else:
            if kw_compact in bn_compact:
                return True
    return bn in _HQ_EXACT_RETAIL_NAMES


def _infer_branch_location(
    branch_name: str,
    branch_id: str,
    offices_map: Dict[str, Dict[str, str]],
) -> Tuple[str, str]:
    """Resolve (city, district) for a broker branch from TWSE offices DB or branch-name locality."""
    bn = str(branch_name or "").strip()
    bn_compact = bn.replace("-", "").replace(" ", "")
    for key in (branch_id, bn, bn_compact):
        if key and key in offices_map:
            info = offices_map[key]
            if info.get("city"):
                return info["city"], info.get("district", "")
    # Fallback: match well-known regional suffix inside branch name (e.g. 富邦-嘉義, 凱基-竹科)
    for token, city, dist in _LOCALITY_FALLBACK:
        if token in bn:
            return city, dist
    return "", ""


_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}


class SysjustBrokerClient:
    """Multi-mirror polite HTTP client for public Sysjust `zco.djhtm` & `zco0.djhtm` pages."""

    def __init__(
        self,
        http: Optional[RateLimitedHttpClient] = None,
        mirrors: Optional[List[str]] = None,
    ) -> None:
        self.http = http or RateLimitedHttpClient(
            min_delay=1.2, max_delay=2.4, max_retries=2, timeout=15
        )
        self.mirrors = list(mirrors or DEFAULT_SYSJUST_MIRRORS)
        self._active_mirror: Optional[str] = None
        self._dead_mirrors: set[str] = set()
        self.last_errors: List[str] = []

    def _ordered_mirrors(self) -> List[str]:
        alive = [m for m in self.mirrors if m not in self._dead_mirrors]
        if not alive:
            return []
        if self._active_mirror and self._active_mirror in alive:
            return [self._active_mirror] + [m for m in alive if m != self._active_mirror]
        return alive

    def fetch_zco_window(
        self, symbol: str, start_date: str, end_date: str
    ) -> Optional[Dict[str, Any]]:
        """Fetch top-15 buy/sell broker branch table for [start_date, end_date]."""
        self.last_errors = []
        params = {"a": symbol, "e": start_date, "f": end_date}
        for base in self._ordered_mirrors():
            url = f"{base.rstrip('/')}/z/zc/zco/zco.djhtm"
            headers = dict(_BROWSER_HEADERS)
            headers["Referer"] = f"{base.rstrip('/')}/z/zc/zco/zco_{symbol}.djhtm"
            try:
                html = self.http.get_text(url, params=params, headers=headers, encoding="cp950")
                if not html:
                    self.last_errors.append(f"{base}: empty HTML")
                    continue
                if "買超券商" not in html and "賣超券商" not in html:
                    self.last_errors.append(f"{base}: no broker table header (len={len(html)})")
                    continue
                parsed = parse_zco_html(html)
                if parsed["buy_rows"] or parsed["sell_rows"]:
                    self._active_mirror = base
                    parsed["mirror"] = base
                    return parsed
                self.last_errors.append(f"{base}: table header found but 0 rows for {start_date}~{end_date}")
            except Exception as exc:
                err_s = str(exc)
                if "NameResolutionError" in err_s or "Name or service not known" in err_s:
                    self._dead_mirrors.add(base)
                self.last_errors.append(f"{base}: {exc}")
                logger.warning("Sysjust mirror %s failed for %s (%s~%s): %s", base, symbol, start_date, end_date, exc)
                continue
        if self.last_errors:
            logger.warning("All Sysjust mirrors returned no rows for %s (%s~%s): %s", symbol, start_date, end_date, "; ".join(self.last_errors[:3]))
        return None

    def fetch_zco0_branch_history(
        self, symbol: str, bhid: str, b_code: str, lookback_days: int = 60
    ) -> List[Dict[str, Any]]:
        """Fetch single-branch daily trading history on `symbol` via `zco0.djhtm`."""
        if not b_code and not bhid:
            return []
        params: Dict[str, Any] = {"a": symbol, "b": b_code or bhid}
        if bhid:
            params["BHID"] = bhid
        for base in self._ordered_mirrors():
            url = f"{base.rstrip('/')}/z/zc/zco/zco0.djhtm"
            headers = dict(_BROWSER_HEADERS)
            headers["Referer"] = f"{base.rstrip('/')}/z/zc/zco/zco_{symbol}.djhtm"
            try:
                html = self.http.get_text(url, params=params, headers=headers, encoding="cp950")
                if not html:
                    continue
                rows = parse_zco0_history_html(html)
                if rows:
                    return rows[-max(10, int(lookback_days)) :]
            except Exception as exc:
                logger.debug("zco0 mirror %s failed for %s/%s: %s", base, symbol, b_code, exc)
                continue
        return []


def analyze_five_pillars(
    *,
    symbol: str,
    trade_date: str,
    total_volume: int,
    day_trade_volume: int,
    change_pct: float,
    window_tables: Dict[int, Dict[str, Any]],
    window_volumes: Dict[int, int],
    behavior_by_branch: Dict[str, Dict[str, Any]],
    company_loc: Dict[str, str],
    offices_map: Dict[str, Dict[str, str]],
    next_day_watchlist: Sequence[str],
    short_swing_watchlist: Sequence[str],
    retail_watchlist: Sequence[str],
) -> Dict[str, Any]:
    """Compute the 5-pillar broker portrait from multi-window branch tables & per-branch behavior."""
    t1 = window_tables.get(1) or {"buy_rows": [], "sell_rows": [], "total_buy_net_lots": 0, "total_sell_net_lots": 0}
    t5 = window_tables.get(5)
    t20 = window_tables.get(20)

    buy_1d: List[RawBranchRow] = t1.get("buy_rows", [])
    sell_1d: List[RawBranchRow] = t1.get("sell_rows", [])
    buy_5d_map: Dict[str, RawBranchRow] = {r.branch_name: r for r in (t5.get("buy_rows", []) if t5 else [])}
    buy_20d_map: Dict[str, RawBranchRow] = {r.branch_name: r for r in (t20.get("buy_rows", []) if t20 else [])}

    safe_vol_lots = max(1.0, total_volume / 1000.0)
    non_dt_lots = max(1.0, (total_volume - int(day_trade_volume * 0.5)) / 1000.0)

    def _window_conc(w_days: int) -> Optional[float]:
        tbl = window_tables.get(w_days)
        if not tbl:
            return None
        p_vol = max(1.0, (window_volumes.get(w_days) or total_volume) / 1000.0)
        net_top15 = int(tbl.get("total_buy_net_lots", 0)) - int(tbl.get("total_sell_net_lots", 0))
        return round(max(-0.95, min(0.95, net_top15 / p_vol)), 4)

    conc_1d = _window_conc(1)
    conc_5d = _window_conc(5)
    conc_20d = _window_conc(20)

    # ------------------------------------------------------------------
    # Pillar 1: 隔日沖分點 (Behavior-first + Surge-entry + Watchlist prior)
    # ------------------------------------------------------------------
    nd_items: List[Dict[str, Any]] = []
    exonerated_items: List[Dict[str, Any]] = []
    nd_net_lots = 0

    for rank, row in enumerate(buy_1d):
        if row.net_lots <= 0:
            continue
        beh = behavior_by_branch.get(row.branch_name)
        in_wl = any(kw in row.branch_name or kw.replace("-", "") in row.branch_name.replace("-", "") for kw in next_day_watchlist)

        # Check surge-entry: big up day + top-5 buyer + >85% of 5D net came today + absent from 20D accumulation
        row_5d = buy_5d_map.get(row.branch_name)
        is_surge = (
            rank < 5
            and change_pct >= 5.0
            and row.net_lots >= max(20, int(safe_vol_lots * 0.025))
            and (row_5d is None or (row_5d.net_lots > 0 and row.net_lots / row_5d.net_lots >= 0.85))
            and row.branch_name not in buy_20d_map
        )

        verdict = ""
        reason_tag = ""
        if beh and int(beh.get("buy_events", 0)) >= 2:
            fr = float(beh.get("flip_rate", 0.0))
            ev = int(beh.get("buy_events", 0))
            flips = int(beh.get("next_day_flips", 0))
            if fr >= 0.50:
                verdict = "BEHAVIOR_CONFIRMED"
                reason_tag = f"本股慣性隔日沖（近期 {flips}/{ev} 次隔日倒貨）"
            elif fr <= 0.15 and ev >= 3:
                verdict = "EXONERATED_SWING"
                if in_wl:
                    exonerated_items.append(
                        {
                            "branch_name": row.branch_name,
                            "net_lots": row.net_lots,
                            "note": f"雖屬名單分點，但在本股近 {ev} 次僅 {flips} 次隔日賣（偏波段）",
                        }
                    )
            elif in_wl:
                verdict = "WATCHLIST_MIXED"
                reason_tag = f"隔日沖常客（本股倒貨率 {fr * 100:.0f}%）"
        else:
            if in_wl:
                verdict = "WATCHLIST"
                reason_tag = "知名隔日沖分點"
            elif is_surge:
                verdict = "SURGE_ENTRY"
                reason_tag = "大漲突襲重押（無前波庫存）"

        if verdict in ("BEHAVIOR_CONFIRMED", "WATCHLIST_MIXED", "WATCHLIST", "SURGE_ENTRY"):
            nd_net_lots += row.net_lots
            nd_items.append(
                {
                    "branch_name": row.branch_name,
                    "net_lots": row.net_lots,
                    "verdict": verdict,
                    "tag": reason_tag,
                    "flip_rate": round(float(beh["flip_rate"]), 3) if beh and beh.get("buy_events", 0) >= 2 else None,
                    "buy_events": int(beh.get("buy_events", 0)) if beh else 0,
                    "next_day_flips": int(beh.get("next_day_flips", 0)) if beh else 0,
                }
            )

    nd_ratio = round(min(0.95, max(0.0, nd_net_lots / non_dt_lots)), 4)

    # ------------------------------------------------------------------
    # Pillar 2: 當沖／高頻短沖分點
    # ------------------------------------------------------------------
    intraday_items: List[Dict[str, Any]] = []
    seen_intra: set[str] = set()
    for row in buy_1d + sell_1d:
        if row.branch_name in seen_intra:
            continue
        is_rt_heavy = row.matched_lots >= 20 and row.round_trip_ratio >= 0.55
        is_short_wl = any(kw in row.branch_name for kw in short_swing_watchlist) and (row.matched_lots >= 10)
        if is_rt_heavy or is_short_wl:
            seen_intra.add(row.branch_name)
            intraday_items.append(
                {
                    "branch_name": row.branch_name,
                    "buy_lots": row.buy_lots,
                    "sell_lots": row.sell_lots,
                    "matched_lots": row.matched_lots,
                    "round_trip_pct": round(row.round_trip_ratio * 100.0, 1),
                }
            )
    intraday_items.sort(key=lambda x: (-x["matched_lots"], -x["round_trip_pct"]))

    # ------------------------------------------------------------------
    # Pillar 3: 波段主力分點 (Cross-window accumulation & concentration)
    # ------------------------------------------------------------------
    nd_names = {x["branch_name"] for x in nd_items if x["verdict"] == "BEHAVIOR_CONFIRMED"}
    swing_items: List[Dict[str, Any]] = []
    candidates_20d = list(buy_20d_map.values()) if buy_20d_map else list(buy_5d_map.values())
    for row in candidates_20d[:10]:
        if row.branch_name in nd_names:
            continue
        if _match_retail_hub(row.branch_name, retail_watchlist):
            continue
        in_5d = row.branch_name in buy_5d_map
        in_1d = any(r.branch_name == row.branch_name for r in buy_1d)
        if row.buy_purity >= 0.50 and (in_5d or len(candidates_20d) <= 5):
            swing_items.append(
                {
                    "branch_name": row.branch_name,
                    "net_lots_20d": buy_20d_map[row.branch_name].net_lots if row.branch_name in buy_20d_map else None,
                    "net_lots_5d": buy_5d_map[row.branch_name].net_lots if in_5d else None,
                    "in_1d": in_1d,
                    "buy_purity_pct": round(row.buy_purity * 100.0, 1),
                }
            )
    swing_items = swing_items[:5]

    ref_conc = conc_5d if conc_5d is not None else (conc_1d or 0.0)
    if ref_conc >= 0.05 and (conc_20d is None or conc_20d >= 0.0):
        swing_label = "波段主力吸籌"
    elif ref_conc <= -0.05:
        swing_label = "主力派發減碼"
    elif ref_conc >= 0.02:
        swing_label = "偏多集中"
    elif ref_conc <= -0.02:
        swing_label = "偏空發散"
    else:
        swing_label = "多空平衡"

    # ------------------------------------------------------------------
    # Pillar 4: 地緣分點 (Company registered city/district vs broker office)
    # ------------------------------------------------------------------
    comp_city = str(company_loc.get("city") or "").strip().replace("臺", "台")
    comp_dist = str(company_loc.get("district") or "").strip()
    is_taipei_core = (comp_city == "台北市") and (comp_dist in TAIPEI_CORE_DISTRICTS)

    geo_buyers: List[Dict[str, Any]] = []
    geo_sellers: List[Dict[str, Any]] = []
    if comp_city:
        scan_buy = buy_5d_map.values() if buy_5d_map else buy_1d
        scan_sell = (t5.get("sell_rows", []) if t5 else sell_1d)
        for side_label, rows_iter, target_list in (
            ("BUY", scan_buy, geo_buyers),
            ("SELL", scan_sell, geo_sellers),
        ):
            for row in rows_iter:
                b_city, b_dist = _infer_branch_location(row.branch_name, row.branch_id, offices_map)
                if not b_city or b_city != comp_city:
                    continue
                # For Taipei/New Taipei require exact district match; for non-Taipei cities same city or district counts
                exact_dist = bool(comp_dist and b_dist and comp_dist == b_dist)
                if comp_city in ("台北市", "新北市") and not exact_dist:
                    continue
                target_list.append(
                    {
                        "branch_name": row.branch_name,
                        "net_lots": row.net_lots,
                        "location": f"{b_city}{b_dist}".strip(),
                        "exact_district": exact_dist,
                        "window": "5日" if buy_5d_map else "當日",
                    }
                )
        geo_buyers = geo_buyers[:3]
        geo_sellers = geo_sellers[:3]

    # ------------------------------------------------------------------
    # Pillar 5: 散戶指標分點 (Thresholded 3-level alert — only fires on meaningful share/rank)
    # ------------------------------------------------------------------
    retail_buy_1d: List[Dict[str, Any]] = []
    retail_sell_1d: List[Dict[str, Any]] = []
    retail_top3_buy = False
    retail_top5_sell = False
    for rank, row in enumerate(buy_1d):
        if _match_retail_hub(row.branch_name, retail_watchlist) and row.net_lots > 0:
            retail_buy_1d.append({"branch_name": row.branch_name, "net_lots": row.net_lots, "rank": rank + 1})
            if rank < 3:
                retail_top3_buy = True
    for rank, row in enumerate(sell_1d):
        if _match_retail_hub(row.branch_name, retail_watchlist) and row.net_lots < 0:
            retail_sell_1d.append({"branch_name": row.branch_name, "net_lots": row.net_lots, "rank": rank + 1})
            if rank < 5:
                retail_top5_sell = True

    retail_buy_lots = sum(x["net_lots"] for x in retail_buy_1d)
    retail_sell_lots = sum(abs(x["net_lots"]) for x in retail_sell_1d)
    net_retail_lots = retail_buy_lots - retail_sell_lots
    net_retail_ratio = net_retail_lots / safe_vol_lots  # signed share of today's total volume
    c1 = conc_1d if conc_1d is not None else 0.0
    c5 = conc_5d if conc_5d is not None else c1

    if (
        retail_buy_1d
        and net_retail_lots > 0
        and (net_retail_ratio >= 0.02 or retail_top3_buy)
        and (c1 <= -0.02 or c5 <= -0.03)
    ):
        retail_level = "CAUTION_BUY"
        retail_label = "散戶接盤注意"
        names = "、".join(x["branch_name"] for x in retail_buy_1d[:3])
        retail_note = (
            f"{names}等散戶指標站買超（+{retail_buy_lots:,} 張，佔量 {net_retail_ratio * 100:.1f}%）"
            "且主力集中度轉負，留意散戶接盤風險"
        )
    elif retail_buy_1d and net_retail_lots > 0 and retail_top3_buy and net_retail_ratio >= 0.03:
        retail_level = "WATCH_BUY"
        retail_label = "散戶指標重押"
        names = "、".join(x["branch_name"] for x in retail_buy_1d[:3])
        retail_note = (
            f"{names}擠進買超前三（+{retail_buy_lots:,} 張，佔量 {net_retail_ratio * 100:.1f}%），"
            "但主力集中度仍未轉弱，留意為散戶跟風或大戶借殼"
        )
    elif (
        retail_sell_1d
        and net_retail_lots < 0
        and (abs(net_retail_ratio) >= 0.02 or retail_top5_sell)
        and (c1 >= 0.02 or c5 >= 0.02)
    ):
        retail_level = "WASH_OUT"
        retail_label = "散戶洗出"
        names = "、".join(x["branch_name"] for x in retail_sell_1d[:3])
        retail_note = (
            f"{names}站賣超（-{retail_sell_lots:,} 張，佔量 {abs(net_retail_ratio) * 100:.1f}%）"
            "且主力集中度為正，籌碼由散戶流向大戶"
        )
    else:
        retail_level = "NEUTRAL"
        retail_label = "中性"
        retail_note = "四大散戶指標分點無顯著單邊失衡"

    # ------------------------------------------------------------------
    # Cluster Alerts: Flag when multiple branches of the SAME type appear together in Top ranks
    # (Even if single-branch net share is modest, clustering is an important signal to inspect chips!)
    # ------------------------------------------------------------------
    cluster_alerts: List[Dict[str, Any]] = []
    if len(nd_items) >= 2:
        nd_names_list = [x["branch_name"] for x in nd_items[:4]]
        cluster_alerts.append(
            {
                "kind": "NEXT_DAY_CLUSTER",
                "level": "WARN",
                "label": f"隔日沖群聚({len(nd_items)}家)",
                "count": len(nd_items),
                "branches": nd_names_list,
                "note": f"買超前15大同時出現 {len(nd_items)} 家隔日沖分點（{'、'.join(nd_names_list)}），建議盤後留意隔日開盤倒貨風險",
            }
        )
    if len(intraday_items) >= 3:
        in_names_list = [x["branch_name"] for x in intraday_items[:4]]
        cluster_alerts.append(
            {
                "kind": "INTRADAY_CLUSTER",
                "level": "WARN",
                "label": f"短沖群聚({len(intraday_items)}家)",
                "count": len(intraday_items),
                "branches": in_names_list,
                "note": f"前15大同時有 {len(intraday_items)} 家高頻當沖/短沖分點進駐（{'、'.join(in_names_list)}），短線洗盤震盪恐加劇",
            }
        )
    top10_retail_buys = [x for x in retail_buy_1d if int(x.get("rank", 99)) <= 10]
    if len(top10_retail_buys) >= 2:
        rb_names_list = [x["branch_name"] for x in top10_retail_buys[:4]]
        cluster_alerts.append(
            {
                "kind": "RETAIL_CLUSTER",
                "level": "WARN",
                "label": f"散戶群聚({len(top10_retail_buys)}家)",
                "count": len(top10_retail_buys),
                "branches": rb_names_list,
                "note": f"買超前10大同時出現 {len(top10_retail_buys)} 家四大散戶指標（{'、'.join(rb_names_list)}），留意散戶追價籌碼凌亂",
            }
        )
    if len(swing_items) >= 3 and (conc_5d is None or conc_5d >= 0.02):
        sw_names_list = [x["branch_name"] for x in swing_items[:4]]
        cluster_alerts.append(
            {
                "kind": "SWING_CLUSTER",
                "level": "POSITIVE",
                "label": f"波段主力群聚({len(swing_items)}家)",
                "count": len(swing_items),
                "branches": sw_names_list,
                "note": f"跨5D/20D同時有 {len(swing_items)} 家波段主力連續買超（{'、'.join(sw_names_list)}），籌碼偏向中線鎖定",
            }
        )

    return {
        "as_of_date": trade_date,
        "windows_fetched": sorted(window_tables.keys()),
        "cluster_alerts": cluster_alerts,
        "next_day": {
            "ratio": nd_ratio,
            "net_lots": nd_net_lots,
            "flagged": nd_items[:5],
            "exonerated": exonerated_items[:3],
        },
        "intraday": {
            "active_branches": intraday_items[:5],
        },
        "swing_main": {
            "label": swing_label,
            "concentration_1d": conc_1d,
            "concentration_5d": conc_5d,
            "concentration_20d": conc_20d,
            "accumulators": swing_items,
        },
        "geo": {
            "company_location": f"{comp_city}{comp_dist}".strip(),
            "is_taipei_core": is_taipei_core,
            "buyers": geo_buyers,
            "sellers": geo_sellers,
        },
        "retail": {
            "level": retail_level,
            "label": retail_label,
            "note": retail_note,
            "buy_branches": retail_buy_1d[:4],
            "sell_branches": retail_sell_1d[:4],
            "net_lots": net_retail_lots,
        },
    }


def _date_n_trading_days_ago(
    db: Optional[RadarDatabase], trade_date: str, window_days: int
) -> str:
    """Resolve the start date for an N-trading-day window ending on `trade_date`."""
    if window_days <= 1:
        return trade_date
    if db is not None:
        dates = db.get_recent_trade_dates_before(trade_date, limit=window_days)
        if len(dates) >= 2:
            return dates[0]
    # Calendar fallback (~1.45 calendar days per trading day)
    try:
        d = dt.date.fromisoformat(trade_date)
        cal_days = max(1, int(round((window_days - 1) * 1.45)))
        return (d - dt.timedelta(days=cal_days)).isoformat()
    except ValueError:
        return trade_date


def fetch_and_analyze_symbol_broker_web(
    *,
    client: SysjustBrokerClient,
    db: Optional[RadarDatabase],
    symbol: str,
    trade_date: str,
    total_volume: int,
    day_trade_volume: int,
    change_pct: float,
    windows: Sequence[int] = (1, 5, 20),
    behavior_verify: bool = True,
    behavior_top_n: int = 3,
    behavior_lookback_days: int = 60,
    next_day_watchlist: Sequence[str] = DEFAULT_NEXT_DAY_BRANCHES,
    short_swing_watchlist: Sequence[str] = DEFAULT_SHORT_SWING_BRANCHES,
    retail_watchlist: Sequence[str] = DEFAULT_RETAIL_BRANCHES,
    offices_map: Optional[Dict[str, Dict[str, str]]] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch multi-window `zco.djhtm` + optional `zco0.djhtm` behavior verification and return full analysis."""
    clean_windows = sorted({max(1, int(w)) for w in windows})
    if 1 not in clean_windows:
        clean_windows.insert(0, 1)

    window_tables: Dict[int, Dict[str, Any]] = {}
    window_volumes: Dict[int, int] = {}
    persist_rows: List[Tuple[str, str, int, str, str, str, int, int, int, str]] = []

    for w in clean_windows:
        start_d = _date_n_trading_days_ago(db, trade_date, w)
        tbl = client.fetch_zco_window(symbol, start_d, trade_date)
        if not tbl:
            if w == 1:
                # 1D table unavailable (e.g. before ~17:30 publication or network blocked) -> fallback cleanly
                return None
            continue
        window_tables[w] = tbl
        if db is not None and w > 1:
            pv = db.get_period_volume(symbol, trade_date, w)
            window_volumes[w] = pv if pv > 0 else total_volume * w
        else:
            window_volumes[w] = total_volume

        for r in tbl.get("buy_rows", []) + tbl.get("sell_rows", []):
            persist_rows.append(
                (
                    symbol,
                    trade_date,
                    w,
                    r.side,
                    r.branch_id,
                    r.branch_name,
                    r.buy_shares,
                    r.sell_shares,
                    r.net_shares,
                    "broker_web",
                )
            )

    if db is not None and persist_rows:
        try:
            db.upsert_broker_branch_trades(persist_rows)
        except Exception as exc:
            logger.debug("Persisting broker_branch_trades failed (non-fatal): %s", exc)

    # Behavior verification for top N buyers on 1D (cache-first, then SQLite history, then zco0.djhtm)
    behavior_by_branch: Dict[str, Dict[str, Any]] = {}
    buy_1d: List[RawBranchRow] = window_tables[1].get("buy_rows", [])
    if behavior_verify and behavior_top_n > 0:
        for row in buy_1d[: int(behavior_top_n)]:
            if row.net_lots <= 0:
                continue
            cached = (
                db.get_branch_behavior_cache(symbol, row.branch_name, trade_date, max_age_days=5)
                if db is not None
                else None
            )
            if cached:
                behavior_by_branch[row.branch_name] = cached
                continue

            hist_rows: List[Dict[str, Any]] = []
            # Try public zco0.djhtm first for full ~60-day per-branch history on this stock
            if row.b_code or row.bhid:
                hist_rows = client.fetch_zco0_branch_history(
                    symbol=symbol,
                    bhid=row.bhid,
                    b_code=row.b_code,
                    lookback_days=behavior_lookback_days,
                )
            # Fallback to locally accumulated SQLite 1D branch history if zco0 unavailable
            if not hist_rows and db is not None:
                local_rows = db.get_recent_daily_branch_history(
                    symbol, row.branch_name, trade_date, limit=behavior_lookback_days
                )
                hist_rows = [
                    {
                        "trade_date": lr["trade_date"],
                        "buy_lots": int(round(int(lr["buy_shares"]) / 1000.0)),
                        "sell_lots": int(round(int(lr["sell_shares"]) / 1000.0)),
                        "net_lots": int(round(int(lr["net_shares"]) / 1000.0)),
                    }
                    for lr in local_rows
                ]

            if hist_rows:
                metrics = compute_behavior_metrics(hist_rows)
                behavior_by_branch[row.branch_name] = metrics
                if db is not None:
                    try:
                        db.upsert_branch_behavior_cache(
                            symbol=symbol,
                            branch_name=row.branch_name,
                            as_of_date=trade_date,
                            sample_days=metrics["sample_days"],
                            buy_events=metrics["buy_events"],
                            next_day_flips=metrics["next_day_flips"],
                            flip_rate=metrics["flip_rate"],
                            buy_purity=metrics["buy_purity"],
                        )
                    except Exception as exc:
                        logger.debug("Saving broker_behavior_cache failed: %s", exc)

    company_loc = db.get_stock_location(symbol) if db is not None else {"address": "", "city": "", "district": ""}
    off_map = offices_map if offices_map is not None else (db.get_broker_offices_map() if db is not None else {})

    profile = analyze_five_pillars(
        symbol=symbol,
        trade_date=trade_date,
        total_volume=total_volume,
        day_trade_volume=day_trade_volume,
        change_pct=change_pct,
        window_tables=window_tables,
        window_volumes=window_volumes,
        behavior_by_branch=behavior_by_branch,
        company_loc=company_loc,
        offices_map=off_map,
        next_day_watchlist=next_day_watchlist,
        short_swing_watchlist=short_swing_watchlist,
        retail_watchlist=retail_watchlist,
    )
    return {
        "window_tables": window_tables,
        "profile": profile,
        "mirror": window_tables[1].get("mirror", ""),
    }
