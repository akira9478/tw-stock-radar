"""Historical K-line backfill using fast batch yfinance, free FinMind TaiwanStockPrice, and direct Yahoo v8 JSON fallback."""

from __future__ import annotations

import datetime as dt
import logging
import random
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd

from database import RadarDatabase
from .http_client import RateLimitedHttpClient

logger = logging.getLogger(__name__)

FINMIND_API_URL = "https://api.finmindtrade.com/api/v4/data"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"


class HistoryCollector:
    """Backfills historical OHLCV data with:
    1. Fast chunked `yfinance.download` batching (50 tickers per request -> ~30s for 400 liquid stocks).
    2. Direct Yahoo Finance v8 Chart JSON API via `requests` (zero C-extension dependency inside PyInstaller).
    3. Free FinMind `TaiwanStockPrice` API (supports optional free token for 600 req/hr).
    4. Immediate SQLite upserts & breakpoint resume (`sync_checkpoints`).
    """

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
        """Backfill TAIEX daily history via FinMind -> direct Yahoo v8 JSON -> yfinance (^TWII).

        Supports expanding historical range backward (e.g. from 2 years to 5 or 10 years).
        """
        end_str = end_date or dt.date.today().isoformat()
        checkpoint = self.db.get_sync_checkpoint("taiex_history", "TAIEX")
        start_cp = self.db.get_sync_checkpoint("taiex_history_start", "TAIEX")
        existing_df = self.db.get_market_index_df("TAIEX", limit=60)
        needs_older = (start_cp is None) or (start_date < start_cp)
        if checkpoint and checkpoint >= end_str and len(existing_df) >= 25 and not needs_older:
            logger.info("TAIEX history already synced (%s ~ %s); skipping.", start_cp, checkpoint)
            return 0

        fetch_start = start_date if needs_older else (checkpoint or start_date)
        rows: List[Tuple[str, str, float, float, float, float, float]] = []
        source_used = "none"

        self._emit("taiex_sync", 15, f"正在補齊台灣加權指數 (TAIEX) 歷史日 K ({fetch_start} ~ {end_str})...")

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
                    close_p = float(item.get("close", 0.0))
                    if close_p <= 0:
                        continue
                    rows.append(
                        (
                            "TAIEX",
                            str(item["date"]),
                            float(item.get("open", close_p)),
                            float(item.get("max", close_p)),
                            float(item.get("min", close_p)),
                            close_p,
                            float(item.get("Trading_Volume", 0.0)),
                        )
                    )
                if rows:
                    source_used = "finmind"
            except Exception as exc:
                logger.warning("FinMind TAIEX history failed (%s); trying Yahoo v8 chart API.", exc)

        if not rows:
            try:
                rows = self._fetch_yahoo_chart_index("^TWII", fetch_start, end_str)
                if rows:
                    source_used = "yahoo_v8"
            except Exception as exc:
                logger.warning("Yahoo v8 TAIEX failed (%s); trying yfinance.", exc)

        if not rows and self.use_yfinance:
            rows = self._fetch_yfinance_index("^TWII", fetch_start, end_str)
            if rows:
                source_used = "yfinance"

        written = self.db.upsert_market_index(rows)
        if rows:
            now_iso = dt.datetime.now().isoformat(timespec="seconds")
            last_dt = max(r[1] for r in rows)
            self.db.set_sync_checkpoint("taiex_history", "TAIEX", last_dt, source_used, now_iso)
            prev_start = start_cp if (start_cp and start_cp < start_date) else start_date
            self.db.set_sync_checkpoint("taiex_history_start", "TAIEX", prev_start, source_used, now_iso)
            self._emit("taiex_sync", 22, f"加權指數補齊完成：寫入 {written} 筆日 K（來源：{source_used}）")
        else:
            self._emit("taiex_sync", 22, "警告：加權指數歷史抓取結果為 0 筆，請確認網路連線")
        return written

    def sync_symbols_history(
        self,
        symbols: List[Tuple[str, str]],
        start_date: str,
        end_date: Optional[str] = None,
        batch_size: int = 40,
        batch_delay_range: Tuple[float, float] = (1.5, 2.5),
    ) -> Dict[str, Any]:
        """Backfill list of (symbol, market) tuples with gentle pacing & backward range expansion:
        Phase A: Chunked yfinance batch download with polite random delay between batches.
        Phase B: Per-symbol fallback using direct Yahoo v8 JSON & free FinMind `TaiwanStockPrice`.
        """
        end_str = end_date or dt.date.today().isoformat()
        summary = {"total": len(symbols), "synced": 0, "skipped": 0, "failed": 0, "rows_written": 0}
        if not symbols:
            return summary

        # Check BOTH latest end checkpoint AND earliest start_date checkpoint (supports 2y -> 5y -> 10y expansion)
        pending: List[Tuple[str, str]] = []
        for sym, mkt in symbols:
            cp = self.db.get_sync_checkpoint("stock_history", sym)
            start_cp = self.db.get_sync_checkpoint("stock_history_start", sym)
            existing = self.db.get_existing_dates(sym)
            needs_older = (start_cp is None) or (start_date < start_cp)
            if cp and cp >= end_str and len(existing) >= 25 and not needs_older:
                summary["skipped"] += 1
            else:
                pending.append((sym, mkt))

        if not pending:
            self._emit("history_sync", 100, f"全部 {len(symbols)} 檔活躍股在 {start_date} ~ {end_str} 區間皆為最新（已跳過）")
            return summary

        unresolved: List[Tuple[str, str]] = []

        # ------------------------------------------------------------------
        # Phase A: Gentle chunked yfinance batch download
        # ------------------------------------------------------------------
        if self.use_yfinance:
            total_batches = max(1, (len(pending) + batch_size - 1) // batch_size)
            for b_idx in range(0, len(pending), batch_size):
                batch = pending[b_idx : b_idx + batch_size]
                batch_no = (b_idx // batch_size) + 1
                pct = 25 + int((batch_no / total_batches) * 55)
                self._emit(
                    "history_sync",
                    pct,
                    f"批次補齊歷史 K 線 ({batch_no}/{total_batches} 批，區間 {start_date} ~ {end_str}，累計寫入 {summary['rows_written']:,} 筆)...",
                )
                batch_results = self._fetch_yfinance_batch(batch, start_date, end_str)
                now_iso = dt.datetime.now().isoformat(timespec="seconds")
                for sym, mkt in batch:
                    rows = batch_results.get(sym, [])
                    if len(rows) >= 15:
                        existing = self.db.get_existing_dates(sym)
                        new_rows = [r for r in rows if r[1] not in existing]
                        if new_rows:
                            summary["rows_written"] += self.db.upsert_daily_prices(new_rows)
                        summary["synced"] += 1
                        last_dt = max(r[1] for r in rows)
                        self.db.set_sync_checkpoint("stock_history", sym, last_dt, "yfinance_batch", now_iso)
                        prev_s = self.db.get_sync_checkpoint("stock_history_start", sym)
                        best_s = prev_s if (prev_s and prev_s < start_date) else start_date
                        self.db.set_sync_checkpoint("stock_history_start", sym, best_s, "yfinance_batch", now_iso)
                    else:
                        unresolved.append((sym, mkt))
                if b_idx + batch_size < len(pending):
                    time.sleep(random.uniform(batch_delay_range[0], batch_delay_range[1]))
        else:
            unresolved = list(pending)

        # ------------------------------------------------------------------
        # Phase B: Per-symbol fallback (Direct Yahoo v8 Chart JSON -> Free FinMind TaiwanStockPrice)
        # ------------------------------------------------------------------
        if unresolved:
            total_rem = len(unresolved)
            self._emit(
                "history_sync",
                82,
                f"正在針對剩餘 {total_rem} 檔執行備援補齊（Yahoo v8 / FinMind）...",
            )
            now_iso = dt.datetime.now().isoformat(timespec="seconds")
            for idx, (sym, mkt) in enumerate(unresolved, start=1):
                pct = 82 + int((idx / max(1, total_rem)) * 17)
                if idx == 1 or idx % 10 == 0 or idx == total_rem:
                    self._emit("history_sync", pct, f"備援補齊 ({idx}/{total_rem}): {sym}")

                rows: List[Tuple[str, str, float, float, float, float, int, float, float, int]] = []
                source_used = ""

                try:
                    rows = self._fetch_yahoo_chart_stock(sym, mkt, start_date, end_str)
                    if rows:
                        source_used = "yahoo_v8"
                except Exception as exc:
                    logger.warning("Yahoo v8 failed for %s: %s", sym, exc)

                if not rows and self.use_finmind:
                    try:
                        rows = self._fetch_finmind_stock(sym, start_date, end_str)
                        if rows:
                            source_used = "finmind"
                    except Exception as exc:
                        logger.warning("FinMind failed for %s: %s", sym, exc)

                if rows:
                    existing = self.db.get_existing_dates(sym)
                    new_rows = [r for r in rows if r[1] not in existing]
                    if new_rows:
                        summary["rows_written"] += self.db.upsert_daily_prices(new_rows)
                    summary["synced"] += 1
                    last_dt = max(r[1] for r in rows)
                    self.db.set_sync_checkpoint("stock_history", sym, last_dt, source_used, now_iso)
                    prev_s = self.db.get_sync_checkpoint("stock_history_start", sym)
                    best_s = prev_s if (prev_s and prev_s < start_date) else start_date
                    self.db.set_sync_checkpoint("stock_history_start", sym, best_s, source_used, now_iso)
                else:
                    summary["failed"] += 1

        self._emit(
            "history_sync",
            100,
            f"歷史 K 線補齊完成：成功 {summary['synced']} 檔、跳過 {summary['skipped']} 檔、失敗 {summary['failed']} 檔，共寫入 {summary['rows_written']:,} 筆日 K",
        )
        return summary

    # ------------------------------------------------------------------
    # Data Source Implementations
    # ------------------------------------------------------------------
    def _fetch_yfinance_batch(
        self,
        batch: List[Tuple[str, str]],
        start_date: str,
        end_date: str,
    ) -> Dict[str, List[Tuple[str, str, float, float, float, float, int, float, float, int]]]:
        """Download up to 50 Taiwan stocks in a single yfinance batch call."""
        try:
            import yfinance as yf
            if hasattr(yf, "set_tz_cache_location"):
                tz_dir = Path(tempfile.gettempdir()) / "tw_stock_radar_yf_cache"
                tz_dir.mkdir(parents=True, exist_ok=True)
                yf.set_tz_cache_location(str(tz_dir))
        except Exception as exc:
            logger.warning("yfinance batch unavailable (%s); falling back to Yahoo v8/FinMind.", exc)
            return {}

        ticker_to_sym: Dict[str, str] = {}
        tickers: List[str] = []
        for sym, mkt in batch:
            sfx = ".TWO" if mkt.upper() == "TPEX" else ".TW"
            tk = f"{sym}{sfx}"
            tickers.append(tk)
            ticker_to_sym[tk] = sym

        try:
            # end in yfinance is exclusive, add +1 day
            end_plus_1 = (dt.date.fromisoformat(end_date) + dt.timedelta(days=1)).isoformat()
            raw = yf.download(
                tickers=tickers,
                start=start_date,
                end=end_plus_1,
                auto_adjust=True,
                group_by="ticker",
                threads=True,
                progress=False,
            )
        except Exception as exc:
            logger.warning("yfinance.download batch failed: %s", exc)
            return {}

        if raw is None or raw.empty:
            return {}

        results: Dict[str, List[Tuple[str, str, float, float, float, float, int, float, float, int]]] = {}
        is_multi = isinstance(raw.columns, pd.MultiIndex)

        for tk, sym in ticker_to_sym.items():
            try:
                if is_multi:
                    if tk not in raw.columns.get_level_values(0):
                        continue
                    df_sym = raw[tk].dropna(subset=["Close"])
                else:
                    if len(tickers) != 1:
                        continue
                    df_sym = raw.dropna(subset=["Close"])
                if df_sym.empty:
                    continue
                rows = self._df_to_price_rows(sym, df_sym)
                if rows:
                    results[sym] = rows
            except Exception as exc:
                logger.debug("Parsing yfinance batch frame failed for %s: %s", tk, exc)
        return results

    def _df_to_price_rows(
        self, symbol: str, df: pd.DataFrame
    ) -> List[Tuple[str, str, float, float, float, float, int, float, float, int]]:
        rows: List[Tuple[str, str, float, float, float, float, int, float, float, int]] = []
        prev_close: Optional[float] = None
        for ts, row in df.iterrows():
            close_p = float(row["Close"])
            if pd.isna(close_p) or close_p <= 0:
                continue
            open_p = float(row["Open"]) if pd.notna(row["Open"]) and float(row["Open"]) > 0 else close_p
            high_p = float(row["High"]) if pd.notna(row["High"]) and float(row["High"]) > 0 else close_p
            low_p = float(row["Low"]) if pd.notna(row["Low"]) and float(row["Low"]) > 0 else close_p
            vol = int(row["Volume"]) if pd.notna(row["Volume"]) and float(row["Volume"]) >= 0 else 0
            turnover = round(close_p * vol, 2)
            chg_pct = round(((close_p - prev_close) / prev_close) * 100.0, 2) if prev_close else 0.0
            prev_close = close_p
            trade_date = ts.strftime("%Y-%m-%d")
            rows.append(
                (symbol, trade_date, round(open_p, 2), round(high_p, 2), round(low_p, 2), round(close_p, 2), vol, turnover, chg_pct, 0)
            )
        return rows

    def _fetch_yahoo_chart_stock(
        self, symbol: str, market: str, start_date: str, end_date: str
    ) -> List[Tuple[str, str, float, float, float, float, int, float, float, int]]:
        """Direct Yahoo Finance v8 Chart JSON endpoint (works reliably inside frozen PyInstaller binaries)."""
        suffixes = [".TWO", ".TW"] if market.upper() == "TPEX" else [".TW", ".TWO"]
        p1 = int(dt.datetime.fromisoformat(f"{start_date}T00:00:00+00:00").timestamp())
        p2 = int((dt.datetime.fromisoformat(f"{end_date}T00:00:00+00:00") + dt.timedelta(days=1)).timestamp())

        for sfx in suffixes:
            url = YAHOO_CHART_URL.format(ticker=f"{symbol}{sfx}")
            payload = self.http.get_json(
                url,
                params={"period1": p1, "period2": p2, "interval": "1d", "events": "history"},
            )
            chart = payload.get("chart", {}) if isinstance(payload, dict) else {}
            results = chart.get("result") or []
            if not results:
                continue
            item = results[0]
            timestamps = item.get("timestamp") or []
            quotes = (item.get("indicators", {}).get("quote") or [{}])[0]
            adj = (item.get("indicators", {}).get("adjclose") or [{}])[0].get("adjclose") or []
            opens = quotes.get("open") or []
            highs = quotes.get("high") or []
            lows = quotes.get("low") or []
            closes = quotes.get("close") or []
            vols = quotes.get("volume") or []

            rows: List[Tuple[str, str, float, float, float, float, int, float, float, int]] = []
            prev_close: Optional[float] = None
            tz_tw = dt.timezone(dt.timedelta(hours=8))
            for i, ts in enumerate(timestamps):
                c_raw = adj[i] if i < len(adj) and adj[i] is not None else (closes[i] if i < len(closes) else None)
                if c_raw is None or float(c_raw) <= 0:
                    continue
                close_p = float(c_raw)
                raw_close = float(closes[i]) if i < len(closes) and closes[i] else close_p
                ratio = (close_p / raw_close) if raw_close > 0 else 1.0
                open_p = float(opens[i]) * ratio if i < len(opens) and opens[i] is not None else close_p
                high_p = float(highs[i]) * ratio if i < len(highs) and highs[i] is not None else close_p
                low_p = float(lows[i]) * ratio if i < len(lows) and lows[i] is not None else close_p
                vol = int(vols[i]) if i < len(vols) and vols[i] is not None else 0
                turnover = round(close_p * vol, 2)
                chg_pct = round(((close_p - prev_close) / prev_close) * 100.0, 2) if prev_close else 0.0
                prev_close = close_p
                trade_date = dt.datetime.fromtimestamp(int(ts), tz=tz_tw).strftime("%Y-%m-%d")
                rows.append(
                    (symbol, trade_date, round(open_p, 2), round(high_p, 2), round(low_p, 2), round(close_p, 2), vol, turnover, chg_pct, 0)
                )
            if rows:
                return rows
        return []

    def _fetch_yahoo_chart_index(
        self, ticker_code: str, start_date: str, end_date: str
    ) -> List[Tuple[str, str, float, float, float, float, float]]:
        p1 = int(dt.datetime.fromisoformat(f"{start_date}T00:00:00+00:00").timestamp())
        p2 = int((dt.datetime.fromisoformat(f"{end_date}T00:00:00+00:00") + dt.timedelta(days=1)).timestamp())
        url = YAHOO_CHART_URL.format(ticker=ticker_code)
        payload = self.http.get_json(url, params={"period1": p1, "period2": p2, "interval": "1d"})
        results = (payload.get("chart", {}) or {}).get("result") or []
        if not results:
            return []
        item = results[0]
        timestamps = item.get("timestamp") or []
        quotes = (item.get("indicators", {}).get("quote") or [{}])[0]
        opens = quotes.get("open") or []
        highs = quotes.get("high") or []
        lows = quotes.get("low") or []
        closes = quotes.get("close") or []
        vols = quotes.get("volume") or []
        rows: List[Tuple[str, str, float, float, float, float, float]] = []
        tz_tw = dt.timezone(dt.timedelta(hours=8))
        for i, ts in enumerate(timestamps):
            if i >= len(closes) or closes[i] is None or float(closes[i]) <= 0:
                continue
            close_p = float(closes[i])
            open_p = float(opens[i]) if i < len(opens) and opens[i] is not None else close_p
            high_p = float(highs[i]) if i < len(highs) and highs[i] is not None else close_p
            low_p = float(lows[i]) if i < len(lows) and lows[i] is not None else close_p
            vol = float(vols[i]) if i < len(vols) and vols[i] is not None else 0.0
            trade_date = dt.datetime.fromtimestamp(int(ts), tz=tz_tw).strftime("%Y-%m-%d")
            rows.append(("TAIEX", trade_date, round(open_p, 2), round(high_p, 2), round(low_p, 2), round(close_p, 2), vol))
        return rows

    def _fetch_finmind_stock(
        self, symbol: str, start_date: str, end_date: str
    ) -> List[Tuple[str, str, float, float, float, float, int, float, float, int]]:
        """Use free FinMind `TaiwanStockPrice` dataset (TaiwanStockPriceAdj requires paid sponsor tier)."""
        params: Dict[str, Any] = {
            "dataset": "TaiwanStockPrice",
            "data_id": symbol,
            "start_date": start_date,
            "end_date": end_date,
        }
        if self.finmind_token:
            params["token"] = self.finmind_token

        payload = self.http.get_json(FINMIND_API_URL, params=params)
        data = payload.get("data", []) if isinstance(payload, dict) else []
        if not data and isinstance(payload, dict) and payload.get("msg"):
            logger.debug("FinMind returned empty for %s: %s", symbol, payload.get("msg"))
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

    def _fetch_yfinance_index(
        self, ticker_code: str, start_date: str, end_date: str
    ) -> List[Tuple[str, str, float, float, float, float, float]]:
        try:
            import yfinance as yf
        except Exception:
            return []
        end_plus_1 = (dt.date.fromisoformat(end_date) + dt.timedelta(days=1)).isoformat()
        hist = yf.Ticker(ticker_code).history(start=start_date, end=end_plus_1)
        if hist is None or hist.empty:
            return []
        rows: List[Tuple[str, str, float, float, float, float, float]] = []
        for ts, row in hist.iterrows():
            rows.append(
                (
                    "TAIEX",
                    ts.strftime("%Y-%m-%d"),
                    round(float(row["Open"]), 2),
                    round(float(row["High"]), 2),
                    round(float(row["Low"]), 2),
                    round(float(row["Close"]), 2),
                    float(row.get("Volume", 0.0)),
                )
            )
        return rows
