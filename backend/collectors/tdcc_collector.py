"""Free official TDCC (Taiwan Depository & Clearing Corp) weekly shareholder concentration collector.

Endpoint: https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5
- Completely free government open data (zero API key required).
- Updated weekly (every weekend with Friday snapshot) covering all TWSE / TPEx stocks in 1 CSV download.
- Aggregates official holding tiers:
    * Levels 12..15 -> 400+ lots (>400,000 shares) big-holder concentration (%)
    * Level 15      -> 1,000+ lots (>1,000,000 shares) mega-holder concentration (%)
    * Levels 16/17  -> ignored (official difference / total rows)
- Stored weekly in SQLite `tdcc_holdings` so week-over-week (WoW) accumulation/distribution delta
  automatically unlocks from Week 2 onward.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import logging
from typing import Callable, Dict, List, Optional, Tuple

from database import RadarDatabase
from .http_client import RateLimitedHttpClient

logger = logging.getLogger(__name__)

TDCC_OPENDATA_CSV_URL = "https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5"


def _fmt_tdcc_date(raw: str) -> Optional[str]:
    digits = "".join(ch for ch in str(raw or "").strip() if ch.isdigit())
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def _to_int(raw: str) -> int:
    s = str(raw or "").replace(",", "").strip()
    try:
        return int(float(s))
    except ValueError:
        return 0


def _to_float(raw: str) -> float:
    s = str(raw or "").replace(",", "").replace("%", "").strip()
    try:
        return float(s)
    except ValueError:
        return 0.0


class TdccCollector:
    """Downloads & stores weekly TDCC shareholder concentration (400+ / 1,000+ lots)."""

    def __init__(
        self,
        db: RadarDatabase,
        http: RateLimitedHttpClient,
        progress_cb: Optional[Callable[[str, int, str], None]] = None,
    ) -> None:
        self.db = db
        self.http = http
        self.progress_cb = progress_cb

    def sync_latest_weekly(self, force: bool = False) -> Dict[str, object]:
        """Fetch latest TDCC open-data CSV once per day (skips redundant downloads within same day)."""
        today_str = dt.date.today().isoformat()
        if not force:
            last_sync = self.db.get_checkpoint("tdcc_weekly", "ALL")
            if last_sync == today_str:
                latest_d = self.db.get_latest_tdcc_date()
                logger.info("TDCC already checked today (%s); latest snapshot: %s", today_str, latest_d)
                return {"skipped": True, "data_date": latest_d, "symbols_written": 0}

        if self.progress_cb:
            self.progress_cb("tdcc", 24, "同步集保結算所（TDCC）免費週股權分散表（400張／千張大戶）...")

        text = self.http.get_text(TDCC_OPENDATA_CSV_URL, timeout=45)
        if not text:
            logger.warning("TDCC open-data CSV fetch returned empty.")
            return {"skipped": False, "data_date": None, "symbols_written": 0}

        # Aggregate per (symbol, data_date) across official tiers 1..15
        # Columns: [0]=資料日期, [1]=證券代號, [2]=持股分級, [3]=人數, [4]=股數, [5]=占集保庫存數比例%
        agg: Dict[Tuple[str, str], Dict[str, float]] = {}
        latest_seen_date: Optional[str] = None

        reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
        for row in reader:
            if len(row) < 6:
                continue
            d_iso = _fmt_tdcc_date(row[0])
            if not d_iso:
                # Header row or malformed line
                continue
            sym = row[1].strip().upper()
            if not sym or len(sym) > 6:
                continue
            level = _to_int(row[2])
            # Only process official distribution buckets 1..15 (skip 16 difference & 17 total)
            if not (1 <= level <= 15):
                continue

            holders = _to_int(row[3])
            pct = _to_float(row[5])

            key = (sym, d_iso)
            st = agg.get(key)
            if st is None:
                st = {
                    "pct_400": 0.0,
                    "pct_1000": 0.0,
                    "holders_400": 0,
                    "total_holders": 0,
                }
                agg[key] = st

            st["total_holders"] += holders
            if level >= 12:
                st["pct_400"] += pct
                st["holders_400"] += holders
            if level == 15:
                st["pct_1000"] += pct

            if latest_seen_date is None or d_iso > latest_seen_date:
                latest_seen_date = d_iso

        db_rows: List[Tuple[str, str, float, float, int, int]] = []
        for (sym, d_iso), st in agg.items():
            db_rows.append(
                (
                    sym,
                    d_iso,
                    round(min(100.0, max(0.0, float(st["pct_400"]))), 2),
                    round(min(100.0, max(0.0, float(st["pct_1000"]))), 2),
                    int(st["holders_400"]),
                    int(st["total_holders"]),
                )
            )

        written = self.db.upsert_tdcc_holdings(db_rows)
        if written > 0:
            self.db.set_checkpoint("tdcc_weekly", "ALL", today_str)
            logger.info("TDCC weekly snapshot %s synced: %d symbols", latest_seen_date, written)
        return {"skipped": False, "data_date": latest_seen_date, "symbols_written": written}


def seed_demo_tdcc(db: RadarDatabase, latest_date: str) -> int:
    """Seed two weeks of deterministic fictional TDCC snapshots for --demo offline preview."""
    stocks = db.get_all_stocks()
    if not stocks:
        return 0
    try:
        base_d = dt.date.fromisoformat(latest_date)
    except ValueError:
        base_d = dt.date.today()
    cur_week = base_d.isoformat()
    prev_week = (base_d - dt.timedelta(days=7)).isoformat()

    rows: List[Tuple[str, str, float, float, int, int]] = []
    for sym in stocks:
        digest = hashlib.sha256(f"tdcc:{sym}".encode("utf-8")).digest()
        base_400 = 42.0 + (digest[0] % 38)  # 42% ~ 79%
        base_1000 = max(18.0, base_400 - 10.0 - (digest[1] % 12))
        if sym in ("9999", "8888", "6666"):
            delta = 1.45
        elif sym == "4444":
            delta = -1.35
        else:
            delta = round(((digest[2] % 25) - 10) * 0.12, 2)

        cur_400 = round(min(95.0, max(5.0, base_400 + delta)), 2)
        cur_1000 = round(min(cur_400, max(3.0, base_1000 + delta * 0.8)), 2)
        rows.append((sym, prev_week, round(base_400, 2), round(base_1000, 2), 45, 28000))
        rows.append((sym, cur_week, cur_400, cur_1000, 48 if delta > 0 else 43, 27500))

    return db.upsert_tdcc_holdings(rows)
