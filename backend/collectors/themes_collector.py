"""Free fine-grained Taiwan sub-industry & concept theme collector (Official ic.tpex.org.tw + MoneyDJ).

Zero extra pip dependencies (uses Python stdlib `html.parser` + `re` + existing `RateLimitedHttpClient`):
1. Official TWSE/TPEx Industry Value Chain (`https://ic.tpex.org.tw/introduce.php`):
   - Extracts official upstream/midstream/downstream sub-industry value chains & constituent stocks.
2. MoneyDJ Public Concept / Sub-Industry Themes (`https://www.moneydj.com/Z/ZH/ZHA/ZHA.djhtm`):
   - Same Sysjust (嘉實資訊) taxonomy lineage as XQ; extracts market concept themes & constituent stock codes.

Safety guarantees:
- Refreshes automatically every 30 days (or immediately via `cli.py sync-themes`).
- Atomic per-source replacement: ONLY overwrites SQLite `stock_themes` if a source returns >= 10 valid mappings;
  if a site is temporarily unreachable or changes layout, previously stored themes remain 100% intact.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from html.parser import HTMLParser
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin

from database import RadarDatabase
from .http_client import RateLimitedHttpClient

logger = logging.getLogger(__name__)

IC_TPEX_INDEX_URL = "https://ic.tpex.org.tw/introduce.php"
MONEYDJ_INDEX_URLS = (
    "https://www.moneydj.com/Z/ZH/ZHA/ZHA.djhtm",
    "https://djinfo.cathaysec.com.tw/Z/ZH/ZHA/ZHA.djhtm",
)

STOCK_CODE_RE = re.compile(r"\b([1-9]\d{3})\b")
GENLINK_RE = re.compile(r"GenLink2stk\(\s*['\"]AS([1-9]\d{3})['\"]", re.IGNORECASE)
STK_PARAM_RE = re.compile(r"stk_code=([1-9]\d{3})", re.IGNORECASE)


class _AnchorExtractor(HTMLParser):
    """Lightweight stdlib HTML anchor extractor returning list of (href, text)."""

    def __init__(self) -> None:
        super().__init__()
        self.links: List[Tuple[str, str]] = []
        self._cur_href: Optional[str] = None
        self._buf: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag.lower() == "a":
            attr_map = dict(attrs)
            href = attr_map.get("href")
            if href:
                self._cur_href = href.strip()
                self._buf = []

    def handle_data(self, data: str) -> None:
        if self._cur_href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._cur_href is not None:
            txt = " ".join("".join(self._buf).split()).strip()
            self.links.append((self._cur_href, txt))
            self._cur_href = None
            self._buf = []


def _extract_links(html: str) -> List[Tuple[str, str]]:
    parser = _AnchorExtractor()
    try:
        parser.feed(html)
    except Exception:
        pass
    return parser.links


def _clean_theme_name(raw: str) -> str:
    s = " ".join(str(raw or "").split()).strip()
    s = re.sub(r"[（(]\d+[)）]$", "", s).strip()
    return s[:24]


class ThemesCollector:
    """Syncs official `ic.tpex.org.tw` sub-industries & MoneyDJ concept themes into SQLite `stock_themes`."""

    def __init__(
        self,
        db: RadarDatabase,
        http: RateLimitedHttpClient,
        progress_cb: Optional[Callable[[str, int, str], None]] = None,
    ) -> None:
        self.db = db
        self.http = http
        self.progress_cb = progress_cb

    def _emit(self, pct: int, msg: str) -> None:
        if self.progress_cb:
            self.progress_cb("themes_sync", pct, msg)

    def sync_all_themes(
        self,
        force: bool = False,
        refresh_days: int = 30,
        max_ic_pages: int = 45,
        max_moneydj_pages: int = 60,
    ) -> Dict[str, Any]:
        """Refresh fine-grained theme mappings if empty or older than `refresh_days` (or `force=True`)."""
        today = dt.date.today()
        existing_stats = self.db.get_themes_stats()

        if not force and existing_stats["mapping_count"] > 0:
            last_sync = self.db.get_checkpoint("themes_sync", "ALL")
            if last_sync:
                try:
                    if (today - dt.date.fromisoformat(last_sync)).days < refresh_days:
                        return {
                            "skipped": True,
                            "ic_tpex_rows": 0,
                            "moneydj_rows": 0,
                            **existing_stats,
                        }
                except ValueError:
                    pass

        now_iso = dt.datetime.now().isoformat(timespec="seconds")
        valid_symbols = set(self.db.get_all_stocks().keys())

        self._emit(10, "正在同步官方產業價值鏈細族群（ic.tpex.org.tw）...")
        ic_written = self._sync_ic_tpex(valid_symbols, now_iso, max_pages=max_ic_pages)

        self._emit(55, "正在同步 MoneyDJ 細產業與熱門概念股清單...")
        mdj_written = self._sync_moneydj(valid_symbols, now_iso, max_pages=max_moneydj_pages)

        if ic_written > 0 or mdj_written > 0:
            self.db.set_checkpoint("themes_sync", "ALL", today.isoformat(), source="ic_tpex+moneydj")

        final_stats = self.db.get_themes_stats()
        self._emit(
            100,
            f"細族群同步完成：共 {final_stats['theme_count']} 組細族群（{final_stats['mapping_count']:,} 筆成分對應；官方 {ic_written} / MoneyDJ {mdj_written}）",
        )
        return {
            "skipped": False,
            "ic_tpex_rows": ic_written,
            "moneydj_rows": mdj_written,
            **final_stats,
        }

    def _sync_ic_tpex(
        self, valid_symbols: set[str], now_iso: str, max_pages: int = 45
    ) -> int:
        try:
            index_html = self.http.get_text(IC_TPEX_INDEX_URL, timeout=25)
        except Exception as exc:
            logger.warning("ic.tpex.org.tw index fetch failed (preserving old themes): %s", exc)
            return 0

        links = _extract_links(index_html)
        ic_targets: List[Tuple[str, str]] = []
        seen_urls: set[str] = set()
        for href, text in links:
            if "introduce.php" in href and "ic=" in href:
                full = urljoin(IC_TPEX_INDEX_URL, href)
                tname = _clean_theme_name(text)
                if full not in seen_urls and len(tname) >= 2:
                    seen_urls.add(full)
                    ic_targets.append((tname, full))

        if not ic_targets:
            logger.info("ic.tpex.org.tw returned 0 industry links.")
            return 0

        rows: List[Tuple[str, str, str, str]] = []
        seen_pairs: set[Tuple[str, str]] = set()
        targets = ic_targets[:max_pages]

        for idx, (theme_name, url) in enumerate(targets, start=1):
            if idx == 1 or idx % 8 == 0:
                pct = 12 + int((idx / max(1, len(targets))) * 40)
                self._emit(pct, f"解析官方產業價值鏈 ({idx}/{len(targets)})：{theme_name}")
            try:
                html = self.http.get_text(url, timeout=20)
            except Exception as exc:
                logger.debug("ic.tpex page failed for %s: %s", theme_name, exc)
                continue

            # Extract constituent symbols from stk_code links and company anchors
            found_syms: set[str] = set(STK_PARAM_RE.findall(html))
            for href, text in _extract_links(html):
                if "company" in href.lower() or "stk_code" in href.lower():
                    for code in STOCK_CODE_RE.findall(f"{href} {text}"):
                        found_syms.add(code)

            for sym in found_syms:
                if valid_symbols and sym not in valid_symbols:
                    continue
                pair = (theme_name, sym)
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    rows.append((theme_name, sym, "ic_tpex", now_iso))

        if len(rows) >= 10:
            written = self.db.replace_themes_for_source("ic_tpex", rows)
            logger.info("Synced %d official ic.tpex.org.tw theme mappings", written)
            return written
        logger.warning("ic.tpex.org.tw yielded too few mappings (%d); preserving previous records.", len(rows))
        return 0

    def _sync_moneydj(
        self, valid_symbols: set[str], now_iso: str, max_pages: int = 60
    ) -> int:
        index_html = ""
        base_url = MONEYDJ_INDEX_URLS[0]
        for candidate_url in MONEYDJ_INDEX_URLS:
            try:
                html = self.http.get_text(candidate_url, timeout=25)
                if html and ("djhtm" in html.lower() or "zh" in html.lower()):
                    index_html = html
                    base_url = candidate_url
                    break
            except Exception as exc:
                logger.debug("MoneyDJ index %s failed: %s", candidate_url, exc)

        if not index_html:
            logger.warning("MoneyDJ index unreachable (preserving old themes).")
            return 0

        links = _extract_links(index_html)
        theme_targets: List[Tuple[str, str]] = []
        seen_urls: set[str] = set()
        for href, text in links:
            hl = href.lower()
            if (".djhtm" in hl) and ("zh" in hl) and ("zha.djhtm" not in hl):
                full = urljoin(base_url, href)
                tname = _clean_theme_name(text)
                if full not in seen_urls and 2 <= len(tname) <= 20:
                    # Skip generic navigation labels
                    if any(skip in tname for skip in ("首頁", "回上頁", "更多", "登入", "查詢", "排行")):
                        continue
                    seen_urls.add(full)
                    theme_targets.append((tname, full))

        if not theme_targets:
            logger.info("MoneyDJ index returned 0 theme links.")
            return 0

        rows: List[Tuple[str, str, str, str]] = []
        seen_pairs: set[Tuple[str, str]] = set()
        targets = theme_targets[:max_pages]

        for idx, (theme_name, url) in enumerate(targets, start=1):
            if idx == 1 or idx % 10 == 0:
                pct = 58 + int((idx / max(1, len(targets))) * 38)
                self._emit(pct, f"解析 MoneyDJ 細族群／概念股 ({idx}/{len(targets)})：{theme_name}")
            try:
                html = self.http.get_text(url, timeout=20)
            except Exception as exc:
                logger.debug("MoneyDJ theme page failed for %s: %s", theme_name, exc)
                continue

            # MoneyDJ/Sysjust pages embed stocks via GenLink2stk('AS2330','台積電') or links containing 4-digit codes
            found_syms: set[str] = set(GENLINK_RE.findall(html))
            if not found_syms:
                for href, text in _extract_links(html):
                    if "zc" in href.lower() or "stock" in href.lower():
                        for code in STOCK_CODE_RE.findall(f"{href} {text}"):
                            found_syms.add(code)

            for sym in found_syms:
                if valid_symbols and sym not in valid_symbols:
                    continue
                pair = (theme_name, sym)
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    rows.append((theme_name, sym, "moneydj", now_iso))

        if len(rows) >= 10:
            written = self.db.replace_themes_for_source("moneydj", rows)
            logger.info("Synced %d MoneyDJ concept theme mappings", written)
            return written
        logger.warning("MoneyDJ yielded too few mappings (%d); preserving previous records.", len(rows))
        return 0


def seed_demo_themes(db: RadarDatabase) -> int:
    """Seed fictional fine-grained themes for --demo offline runs."""
    now_iso = dt.datetime.now().isoformat(timespec="seconds")
    demo_rows = [
        ("先進封裝CoWoS", "9999", "demo", now_iso),
        ("先進封裝CoWoS", "8888", "demo", now_iso),
        ("先進封裝CoWoS", "6666", "demo", now_iso),
        ("先進封裝CoWoS", "4444", "demo", now_iso),
        ("高速光通訊", "7777", "demo", now_iso),
        ("高速光通訊", "5555", "demo", now_iso),
        ("高速光通訊", "9999", "demo", now_iso),
    ]
    return db.replace_themes_for_source("demo", demo_rows)
