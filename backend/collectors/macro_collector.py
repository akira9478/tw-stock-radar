"""Free international macro & cross-market daily collector (Yahoo batch + direct v8 fallback, zero API key)."""

from __future__ import annotations

import datetime as dt
import logging
import math
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from database import RadarDatabase
from .http_client import RateLimitedHttpClient

logger = logging.getLogger(__name__)

YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"

# Mapping: internal series_code -> Yahoo Finance symbol
MACRO_TICKERS: Dict[str, str] = {
    "US10Y": "^TNX",
    "US5Y": "^FVX",
    "DXY": "DX-Y.NYB",
    "USDTWD": "TWD=X",
    "SOX": "^SOX",
    "SP500": "^GSPC",
    "NVDA": "NVDA",
    "VIX": "^VIX",
    "VIX3M": "^VIX3M",
    "HYG": "HYG",
    "IEF": "IEF",
    "TSM_ADR": "TSM",
    "TSMC_TW": "2330.TW",
}


class MacroCollector:
    """Fetches free international macro daily closes for the Water-Level Panel."""

    def __init__(
        self,
        db: RadarDatabase,
        http: RateLimitedHttpClient,
        progress_cb: Optional[Callable[[str, int, str], None]] = None,
    ) -> None:
        self.db = db
        self.http = http
        self.progress_cb = progress_cb

    def sync_macro_series(self, years: int = 3) -> Dict[str, int]:
        """Sync all 13 international macro & cross-market series in one batch (~2-4 seconds)."""
        end_str = dt.date.today().isoformat()
        start_str = (dt.date.today() - dt.timedelta(days=max(2, years) * 365)).isoformat()

        # Skip if already synced today
        cp = self.db.get_sync_checkpoint("macro_series", "ALL")
        if cp and cp >= end_str:
            return {"synced": 0, "skipped": len(MACRO_TICKERS), "rows_written": 0}

        if self.progress_cb:
            self.progress_cb("macro_sync", 20, "正在同步國際總經與跨市場水位指標（美債 / 美元 / VIX / 費半 / ADR）...")

        rows: List[Tuple[str, str, float]] = []
        fetched_codes: set[str] = set()

        # Phase 1: Single batch yfinance download
        try:
            import yfinance as yf

            if hasattr(yf, "set_tz_cache_location"):
                tz_dir = Path(tempfile.gettempdir()) / "tw_stock_radar_yf_cache"
                tz_dir.mkdir(parents=True, exist_ok=True)
                yf.set_tz_cache_location(str(tz_dir))

            end_plus_1 = (dt.date.fromisoformat(end_str) + dt.timedelta(days=1)).isoformat()
            raw = yf.download(
                tickers=list(MACRO_TICKERS.values()),
                start=start_str,
                end=end_plus_1,
                auto_adjust=False,
                group_by="ticker",
                threads=True,
                progress=False,
            )
            if raw is not None and not raw.empty:
                is_multi = isinstance(raw.columns, pd.MultiIndex)
                for code, tk in MACRO_TICKERS.items():
                    try:
                        if is_multi:
                            if tk not in raw.columns.get_level_values(0):
                                continue
                            s = raw[tk]["Close"].dropna()
                        else:
                            s = raw["Close"].dropna()
                        for ts, val in s.items():
                            v = float(val)
                            if v > 0:
                                rows.append((code, ts.strftime("%Y-%m-%d"), round(v, 4)))
                        if len(s) >= 20:
                            fetched_codes.add(code)
                    except Exception:
                        continue
        except Exception as exc:
            logger.warning("Batch yfinance macro sync failed (%s); falling back to Yahoo v8 JSON.", exc)

        # Phase 2: Direct Yahoo v8 Chart JSON fallback for any missing ticker
        p1 = int(dt.datetime.fromisoformat(f"{start_str}T00:00:00+00:00").timestamp())
        p2 = int((dt.datetime.fromisoformat(f"{end_str}T00:00:00+00:00") + dt.timedelta(days=1)).timestamp())
        for code, tk in MACRO_TICKERS.items():
            if code in fetched_codes:
                continue
            try:
                payload = self.http.get_json(
                    YAHOO_CHART_URL.format(ticker=tk),
                    params={"period1": p1, "period2": p2, "interval": "1d"},
                )
                results = (payload.get("chart", {}) or {}).get("result") or []
                if not results:
                    continue
                timestamps = results[0].get("timestamp") or []
                closes = ((results[0].get("indicators", {}).get("quote") or [{}])[0]).get("close") or []
                cnt = 0
                for i, ts in enumerate(timestamps):
                    if i < len(closes) and closes[i] is not None and float(closes[i]) > 0:
                        d_str = dt.datetime.fromtimestamp(int(ts), tz=dt.timezone.utc).strftime("%Y-%m-%d")
                        rows.append((code, d_str, round(float(closes[i]), 4)))
                        cnt += 1
                if cnt >= 20:
                    fetched_codes.add(code)
            except Exception as exc:
                logger.warning("Yahoo v8 macro fallback failed for %s (%s): %s", code, tk, exc)

        written = self.db.upsert_macro_series(rows)
        if fetched_codes:
            self.db.set_sync_checkpoint(
                "macro_series",
                "ALL",
                end_str,
                "yahoo",
                dt.datetime.now().isoformat(timespec="seconds"),
            )
        return {"synced": len(fetched_codes), "rows_written": written}


def seed_demo_macro_series(db: RadarDatabase, dates: List[str]) -> int:
    """Seed deterministic synthetic international macro series for --demo mode."""
    rng = np.random.default_rng(20261223)
    bases = {
        "US10Y": 4.25,
        "US5Y": 4.05,
        "DXY": 103.5,
        "USDTWD": 32.1,
        "SOX": 5100.0,
        "SP500": 5900.0,
        "NVDA": 135.0,
        "VIX": 16.5,
        "VIX3M": 19.2,
        "HYG": 78.5,
        "IEF": 94.0,
        "TSM_ADR": 198.0,
        "TSMC_TW": 1150.0,
    }
    rows: List[Tuple[str, str, float]] = []
    cur = dict(bases)
    for i, d in enumerate(dates):
        wave = math.sin(i / 14.0)
        cur["US10Y"] = max(2.5, cur["US10Y"] + float(rng.normal(0, 0.03)))
        cur["US5Y"] = max(2.2, cur["US5Y"] + float(rng.normal(0, 0.03)))
        cur["DXY"] = max(92.0, cur["DXY"] * (1.0 + float(rng.normal(0.0002, 0.003))))
        cur["USDTWD"] = max(28.0, cur["USDTWD"] * (1.0 + float(rng.normal(0.0, 0.0018))))
        cur["SP500"] = max(4000.0, cur["SP500"] * (1.0 + float(rng.normal(0.0005, 0.007))))
        cur["SOX"] = max(3200.0, cur["SOX"] * (1.0 + float(rng.normal(0.0008, 0.012))))
        cur["NVDA"] = max(70.0, cur["NVDA"] * (1.0 + float(rng.normal(0.0006, 0.018))))
        cur["VIX"] = max(11.0, min(42.0, 16.8 + wave * 2.4 + float(rng.normal(0, 0.9))))
        cur["VIX3M"] = max(13.0, min(38.0, 19.5 + wave * 1.5 + float(rng.normal(0, 0.6))))
        cur["HYG"] = max(65.0, cur["HYG"] * (1.0 + float(rng.normal(0.0001, 0.003))))
        cur["IEF"] = max(80.0, cur["IEF"] * (1.0 + float(rng.normal(0.0, 0.003))))
        cur["TSMC_TW"] = max(700.0, cur["TSMC_TW"] * (1.0 + float(rng.normal(0.0007, 0.011))))
        # ADR priced with ~8-12% premium over 5x TW shares / USDTWD
        premium = 1.10 + float(rng.normal(0, 0.015))
        cur["TSM_ADR"] = (cur["TSMC_TW"] * 5.0 / cur["USDTWD"]) * premium

        for code, val in cur.items():
            rows.append((code, d, round(val, 4)))
    return db.upsert_macro_series(rows)
