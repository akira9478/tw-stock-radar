"""Historical adjusted K-line backfill using FinMind API with yfinance (.TW/.TWO) fallback & SQLite breakpoint resume."""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

from database import RadarDatabase
from .http_client import RateLimitedHttpClient

logger = logging.getLogger(__name__)

FINMIND_API_URL = "https://api.finmindtrade.com/api/v4/data"


class HistoryCollector:
    """Backfills historical OHLCV data with FinMind primary + yfinance fallback + SQLite checkpoint resume."""

    def __init__(
        self,
        db: RadarDatabase,
        http: RateLimitedHttpClient,
        finmind_token: str = "",
        use_finmind: bool = True,
        use_yfinance: bool = True,
        progress_cb: Optional[Callable[[str, int, str], None]] = None,
    ) -> None:
        self.db = db
        self.http = http
        self.finmind_token = finmind_token.strip()
        self.use_finmind = use_finmind
        self.use_yfinance = use_yfinance
        self.progress_cb = progress_cb

    def _emit(self, stage: str, pct: int, message: str) -> None:
        if self.progress_cb:
            self.progress_cb(stage, pct, message)

    def sync_taiex_history(self, start_date: str, end_date: Optional[str] = None) -> int:
        """Backfill TAIEX daily history via FinMind or yfinance (^TWII) with checkpointing."""
        end_str = end_date or dt.date.today().isoformat()
        checkpoint = self.db.get_sync_checkpoint("taiex_history", "TAIEX")
        if checkpoint and checkpoint >= end_str:
            logger.info("TAIEX history already synced through %s; skipping.", checkpoint)
            return 0

        fetch_start = checkpoint or start_date
        rows: List[Tuple[str, str, float, float, float, float, float]] = []
        source_used = "none"

        if self.use_finmind:
            try:
                params: Dict[str, Any] = {
                    "dataset": "TaiwanStockPrice",
                    "data_id": "TAIEX",
                    "start_date": fetch_start,
                    "end_date": end_str,
                }
                if self.finmind_token:
                    params["token"] = self.finmind_token
                payload = self.http.get_json(FINMIND_API_URL, params=params)
                for item in payload.get("data", []):
                    rows.append(
                        (
                            "TAIEX",
                            str(item["date"]),
                            float(item["open"]),
                            float(item["max"]),
                            float(item["min"]),
                            float(item["close"]),
                            float(item.get("Trading_Volume", 0.0)),
                        )
                    )
                if rows:
                    source_used = "finmind"
            except Exception as exc:
                logger.warning("FinMind TAIEX history failed (%s); falling back to yfinance.", exc)

        if not rows and self.use_yfinance:
            rows = self._fetch_yfinance_index("^TWII", fetch_start, end_str)
            if rows:
                source_used = "yfinance"

        written = self.db.upsert_market_index(rows)
        if written > 0:
            last_dt = max(r[1] for r in rows)
            self.db.set_sync_checkpoint(
                "taiex_history",
                "TAIEX",
                last_dt,
                source_used,
                dt.datetime.now().isoformat(timespec="seconds"),
            )
        return written

    def sync_symbols_history(
        self,
        symbols: List[Tuple[str, str]],
        start_date: str,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Backfill list of (symbol, market) tuples with immediate SQLite writes & breakpoint resume."""
        end_str = end_date or dt.date.today().isoformat()
        total = max(1, len(symbols))
        summary = {"total": len(symbols), "synced": 0, "skipped": 0, "failed": 0, "rows_written": 0}

        for idx, (symbol, market) in enumerate(symbols, start=1):
            pct = int((idx / total) * 100)
            checkpoint = self.db.get_sync_checkpoint("stock_history", symbol)
            if checkpoint and checkpoint >= end_str:
                summary["skipped"] += 1
                continue

            fetch_start = checkpoint if checkpoint and checkpoint > start_date else start_date
            self._emit(
                "history_sync",
                pct,
                f"補齊歷史還原 K 線 ({idx}/{total}): {symbol} ({fetch_start} ~ {end_str})",
            )

            existing_dates = self.db.get_existing_dates(symbol)
            rows: List[Tuple[str, str, float, float, float, float, int, float, float, int]] = []
            source_used = ""

            if self.use_finmind:
                try:
                    rows = self._fetch_finmind_stock(symbol, fetch_start, end_str)
                    if rows:
                        source_used = "finmind"
                except Exception as exc:
                    logger.warning("FinMind failed for %s: %s; trying yfinance fallback.", symbol, exc)

            if not rows and self.use_yfinance:
                try:
                    rows = self._fetch_yfinance_stock(symbol, market, fetch_start, end_str)
                    if rows:
                        source_used = "yfinance"
                except Exception as exc:
                    logger.error("yfinance fallback also failed for %s: %s", symbol, exc)

            new_rows = [r for r in rows if r[1] not in existing_dates]
            if new_rows:
                written = self.db.upsert_daily_prices(new_rows)
                summary["rows_written"] += written
                summary["synced"] += 1
                last_dt = max(r[1] for r in new_rows)
                self.db.set_sync_checkpoint(
                    "stock_history",
                    symbol,
                    last_dt,
                    source_used,
                    dt.datetime.now().isoformat(timespec="seconds"),
                )
            elif rows:
                summary["skipped"] += 1
                last_dt = max(r[1] for r in rows)
                self.db.set_sync_checkpoint(
                    "stock_history",
                    symbol,
                    last_dt,
                    source_used or "cached",
                    dt.datetime.now().isoformat(timespec="seconds"),
                )
            else:
                summary["failed"] += 1

        return summary

    def _fetch_finmind_stock(
        self, symbol: str, start_date: str, end_date: str
    ) -> List[Tuple[str, str, float, float, float, float, int, float, float, int]]:
        params: Dict[str, Any] = {
            "dataset": "TaiwanStockPriceAdj",
            "data_id": symbol,
            "start_date": start_date,
            "end_date": end_date,
        }
        if self.finmind_token:
            params["token"] = self.finmind_token

        payload = self.http.get_json(FINMIND_API_URL, params=params)
        data = payload.get("data", []) if isinstance(payload, dict) else []
        rows: List[Tuple[str, str, float, float, float, float, int, float, float, int]] = []
        prev_close: Optional[float] = None
        for item in data:
            close_p = float(item.get("close", 0.0))
            if close_p <= 0:
                continue
            open_p = float(item.get("open", close_p))
            high_p = float(item.get("max", close_p))
            low_p = float(item.get("min", close_p))
            vol = int(item.get("Trading_Volume", 0))
            turnover = float(item.get("Trading_money", close_p * vol))
            if prev_close and prev_close > 0:
                chg_pct = round(((close_p - prev_close) / prev_close) * 100.0, 2)
            else:
                spread = float(item.get("spread", 0.0))
                base = close_p - spread
                chg_pct = round((spread / base) * 100.0, 2) if base > 0 else 0.0
            prev_close = close_p
            rows.append(
                (symbol, str(item["date"]), open_p, high_p, low_p, close_p, vol, turnover, chg_pct, 0)
            )
        return rows

    def _fetch_yfinance_stock(
        self, symbol: str, market: str, start_date: str, end_date: str
    ) -> List[Tuple[str, str, float, float, float, float, int, float, float, int]]:
        try:
            import yfinance as yf
        except ImportError as exc:
            raise RuntimeError("yfinance is not installed; pip install yfinance") from exc

        suffixes = [".TWO", ".TW"] if market.upper() == "TPEX" else [".TW", ".TWO"]
        df = None
        for sfx in suffixes:
            ticker = yf.Ticker(f"{symbol}{sfx}")
            hist = ticker.history(start=start_date, end=end_date, auto_adjust=True)
            if hist is not None and not hist.empty:
                df = hist
                break
        if df is None or df.empty:
            return []

        rows: List[Tuple[str, str, float, float, float, float, int, float, float, int]] = []
        prev_close: Optional[float] = None
        for ts, row in df.iterrows():
            close_p = float(row["Close"])
            if close_p <= 0:
                continue
            open_p = float(row["Open"])
            high_p = float(row["High"])
            low_p = float(row["Low"])
            vol = int(row["Volume"])
            turnover = round(close_p * vol, 2)
            chg_pct = round(((close_p - prev_close) / prev_close) * 100.0, 2) if prev_close else 0.0
            prev_close = close_p
            trade_date = ts.strftime("%Y-%m-%d")
            rows.append(
                (symbol, trade_date, open_p, high_p, low_p, close_p, vol, turnover, chg_pct, 0)
            )
        return rows

    def _fetch_yfinance_index(
        self, ticker_code: str, start_date: str, end_date: str
    ) -> List[Tuple[str, str, float, float, float, float, float]]:
        try:
            import yfinance as yf
        except ImportError:
            return []
        hist = yf.Ticker(ticker_code).history(start=start_date, end=end_date)
        if hist is None or hist.empty:
            return []
        rows: List[Tuple[str, str, float, float, float, float, float]] = []
        for ts, row in hist.iterrows():
            rows.append(
                (
                    "TAIEX",
                    ts.strftime("%Y-%m-%d"),
                    float(row["Open"]),
                    float(row["High"]),
                    float(row["Low"]),
                    float(row["Close"]),
                    float(row.get("Volume", 0.0)),
                )
            )
        return rows
