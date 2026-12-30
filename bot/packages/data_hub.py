"""Unified Multi-DB Read-Only Data Hub + Self-Built 30-Day TTL Cache for `bot/`.

Reads strictly read-only (`mode=ro`) from sibling Monorepo databases when available:
  1. `../output/tw_stock_radar.db`  (daily K-lines, stocks, 3-inst, margin, TDCC, themes, broker branches)
  2. `../paul/output/paul.db`       (monthly revenue YoY/CumYoY, turnover Top-20 streak, US daily prices)
  3. `../xiaoge/output/xiaoge.db`   (valuation yield/PB/PE, disposal stocks, insider transfers, stock futures, cached branches)

Self-builds & caches missing on-demand data into `bot/output/bot_cache.db`:
  - Live intraday / latest quote via Yahoo Finance v8 JSON
  - Fallback 6-month K-line OHLCV if a stock isn't in sibling DBs (including US tickers!)
  - On-demand 1D / 5D / 10D Sysjust broker branches (`主1 / 主5 / 主10` + next-day/intraday/retail cluster)
  - Query history logs
  - Automatic 30-day TTL purge of both SQLite cache rows AND rendered PNG charts in `bot/output/charts/`!
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import random
import re
import sqlite3
import time
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd
import requests


def _market_tz(is_us: bool) -> dt.tzinfo:
    if is_us:
        try:
            return ZoneInfo("America/New_York")
        except Exception:
            return dt.timezone(dt.timedelta(hours=-5))
    return dt.timezone(dt.timedelta(hours=8))

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, */*",
}

SYSJUST_MIRRORS = [
    "https://djinfo.cathaysec.com.tw",
    "https://fubon-ebrokerdj.fbs.com.tw",
    "https://concords.moneydj.com",
]

_NEXT_DAY_KEYWORDS = (
    "凱基-台北", "凱基台北", "凱基-松山", "凱基松山", "富邦-嘉義", "富邦嘉義",
    "永豐金-嘉義", "兆豐-嘉義", "土城永寧", "永豐金-松山", "群益金鼎-大安",
    "富邦-建國", "富邦-仁愛", "虎尾", "元富-城中", "統一-敦南", "國票-安和",
)
_SHORT_SWING_KEYWORDS = ("美林", "摩根大通", "新加坡商瑞銀", "高盛", "凱基-信義", "國票-敦北", "大昌")
_RETAIL_EXACT = {
    "國泰", "國泰證券", "國泰-綜合", "國泰綜合", "國泰-敦南", "國泰敦南", "國泰-館前",
    "新光", "新光證券", "永豐金", "永豐金證券", "永豐金-敦南", "玉山", "玉山證券",
}

BOT_CACHE_SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS live_kline_cache (
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY (symbol, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_bot_kline_created ON live_kline_cache(created_at);

CREATE TABLE IF NOT EXISTS live_branch_cache (
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (symbol, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_bot_branch_created ON live_branch_cache(created_at);

CREATE TABLE IF NOT EXISTS query_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL DEFAULT '',
    query_text TEXT NOT NULL,
    resolved_symbol TEXT NOT NULL,
    verdict TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bot_logs_created ON query_logs(created_at);
"""


def _to_float_opt(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).replace(",", "").replace("+", "").replace("%", "").strip()
    if not s or s in ("--", "---", "-", "N/A", "NaN"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


class _ZcoParser(HTMLParser):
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
            self._cells.append(re.sub(r"\s+", " ", "".join(self._buf).replace("\xa0", " ")).strip())
        elif t == "tr" and self._in_tr:
            self._in_tr = False
            if self._cells:
                self.rows.append(self._cells)

    def handle_data(self, data: str) -> None:
        if self._in_td:
            self._buf.append(data)


def _parse_zco(html: str) -> Optional[Dict[str, Any]]:
    parser = _ZcoParser()
    parser.feed(html)
    buy_rows: List[Tuple[str, int, int, int]] = []   # name, buy_l, sell_l, net_l
    sell_rows: List[Tuple[str, int, int, int]] = []
    seen_b: set[str] = set()
    seen_s: set[str] = set()
    tot_b: Optional[int] = None
    tot_s: Optional[int] = None
    side = ""
    bad = ("買超券商", "賣超券商", "合計", "買進", "賣出", "差額", "佔成交", "主力", "日期", "券商名稱", "單位")

    def _ok(n: str) -> bool:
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
            if _ok(ln) and lb is not None and ls is not None and ln not in seen_b:
                nv = int(round(lnet if lnet is not None else (lb - ls)))
                if nv > 0:
                    seen_b.add(ln)
                    buy_rows.append((ln, int(round(lb)), int(round(ls)), nv))
            rn, rb, rs, rnet = cells[5], _to_float_opt(cells[6]), _to_float_opt(cells[7]), _to_float_opt(cells[8])
            if _ok(rn) and rb is not None and rs is not None and rn not in seen_s:
                nv = abs(int(round(rnet if rnet is not None else (rs - rb))))
                if nv > 0:
                    seen_s.add(rn)
                    sell_rows.append((rn, int(round(rb)), int(round(rs)), -nv))
        elif 4 <= len(cells) <= 6 and side in ("BUY", "SELL"):
            n, b, s, net = cells[0], _to_float_opt(cells[1]), _to_float_opt(cells[2]), _to_float_opt(cells[3])
            if _ok(n) and b is not None and s is not None:
                nv = abs(int(round(net if net is not None else (b - s))))
                if side == "BUY" and n not in seen_b and nv > 0:
                    seen_b.add(n)
                    buy_rows.append((n, int(round(b)), int(round(s)), nv))
                elif side == "SELL" and n not in seen_s and nv > 0:
                    seen_s.add(n)
                    sell_rows.append((n, int(round(b)), int(round(s)), -nv))

    if not buy_rows and not sell_rows:
        return None
    if tot_b is None:
        tot_b = sum(r[3] for r in buy_rows)
    if tot_s is None:
        tot_s = sum(abs(r[3]) for r in sell_rows)
    return {"buy_rows": buy_rows[:15], "sell_rows": sell_rows[:15], "tot_b": tot_b, "tot_s": tot_s}


class BotDataHub:
    """Unified read-only reader across radar/paul/xiaoge DBs + self-cleaning 30-day cache DB."""

    def __init__(self, cfg: Dict[str, Any]) -> None:
        self.cfg = cfg
        meta = cfg["_meta"]
        self.radar_db_path = Path(meta["radar_db_resolved"])
        self.paul_db_path = Path(meta["paul_db_resolved"])
        self.xiaoge_db_path = Path(meta["xiaoge_db_resolved"])
        self.bot_db_path = Path(meta["bot_db_resolved"])
        self.output_dir = Path(meta["output_dir_resolved"])
        self.chart_dir = self.output_dir / "charts"
        self.chart_dir.mkdir(parents=True, exist_ok=True)
        self.bot_db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect_cache() as conn:
            conn.executescript(BOT_CACHE_SCHEMA)
        self._active_mirror: Optional[str] = None
        self._dead_mirrors: set[str] = set()

    @contextmanager
    def _connect_ro(self, path: Path) -> Iterator[Optional[sqlite3.Connection]]:
        if not path.is_file():
            yield None
            return
        uri = f"file:{path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=20.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _connect_cache(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.bot_db_path), timeout=20.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 30-Day Automatic TTL Purge (Cache DB + Rendered Chart PNGs)
    # ------------------------------------------------------------------
    def purge_expired(self, retention_days: Optional[int] = None) -> Dict[str, int]:
        days = int(retention_days if retention_days is not None else self.cfg.get("cache", {}).get("retention_days", 30))
        cutoff_dt = dt.datetime.now() - dt.timedelta(days=max(1, days))
        cutoff_iso = cutoff_dt.isoformat(timespec="seconds")
        cutoff_ts = cutoff_dt.timestamp()

        deleted_rows = 0
        with self._connect_cache() as conn:
            for tbl in ("live_kline_cache", "live_branch_cache", "query_logs"):
                cur = conn.execute(f"DELETE FROM {tbl} WHERE created_at < ?", (cutoff_iso,))
                deleted_rows += max(0, cur.rowcount)
        if deleted_rows > 0:
            try:
                with self._connect_cache() as conn:
                    conn.execute("VACUUM")
            except Exception:
                pass

        deleted_files = 0
        if self.chart_dir.is_dir():
            for png in self.chart_dir.glob("*.png"):
                try:
                    if png.stat().st_mtime < cutoff_ts:
                        png.unlink()
                        deleted_files += 1
                except Exception:
                    continue

        if deleted_rows > 0 or deleted_files > 0:
            logger.info("Bot 30-day TTL purge removed %d DB rows & %d old PNG charts.", deleted_rows, deleted_files)
        return {"deleted_rows": deleted_rows, "deleted_charts": deleted_files, "retention_days": days}

    def log_query(self, chat_id: str, query_text: str, symbol: str, verdict: str) -> None:
        ts = dt.datetime.now().isoformat(timespec="seconds")
        with self._connect_cache() as conn:
            conn.execute(
                "INSERT INTO query_logs (chat_id, query_text, resolved_symbol, verdict, created_at) VALUES (?, ?, ?, ?, ?)",
                (str(chat_id), query_text[:120], symbol, verdict[:80], ts),
            )

    def get_system_status(self) -> Dict[str, Any]:
        def _db_info(p: Path) -> str:
            if not p.is_file():
                return "未建立（自動略過）"
            size_mb = p.stat().st_size / (1024 * 1024)
            return f"已連接 ({size_mb:.1f} MB)"

        with self._connect_cache() as conn:
            br_cnt = int(conn.execute("SELECT COUNT(*) FROM live_branch_cache").fetchone()[0])
            kl_cnt = int(conn.execute("SELECT COUNT(*) FROM live_kline_cache").fetchone()[0])
            lg_cnt = int(conn.execute("SELECT COUNT(*) FROM query_logs").fetchone()[0])
        png_cnt = len(list(self.chart_dir.glob("*.png"))) if self.chart_dir.is_dir() else 0
        return {
            "radar_db": _db_info(self.radar_db_path),
            "paul_db": _db_info(self.paul_db_path),
            "xiaoge_db": _db_info(self.xiaoge_db_path),
            "bot_cache": f"分點暫存 {br_cnt} 筆 / K線暫存 {kl_cnt} 筆 / 查詢紀錄 {lg_cnt} 筆 / 圖檔 {png_cnt} 張",
            "retention_days": int(self.cfg.get("cache", {}).get("retention_days", 30)),
        }

    # ------------------------------------------------------------------
    # Resolve User Text ("3324", "雙鴻", "NVDA", "雙鴻怎麼看") -> Stock Meta
    # ------------------------------------------------------------------
    def resolve_query(self, text: str) -> Optional[Dict[str, str]]:
        raw = str(text or "").strip()
        if not raw:
            return None
        # Strip leading slash command like "/check 3324" or "/c 雙鴻"
        raw = re.sub(r"^/[a-zA-Z_]+(?:@\w+)?\s*", "", raw).strip()
        if not raw:
            return None

        # 1. Explicit 4-digit TW stock code
        m_tw = re.search(r"\b([1-9]\d{3})\b", raw)
        if m_tw:
            sym = m_tw.group(1)
            meta = self._lookup_tw_stock_meta(sym)
            return meta or {"symbol": sym, "name": sym, "market": "TWSE", "industry_name": "", "is_us": False}

        # 2. Chinese stock name search in tw_stock_radar.db
        zh_tokens = re.findall(r"[\u4e00-\u9fffA-Za-z0-9\-\*]{2,8}", raw)
        with self._connect_ro(self.radar_db_path) as conn:
            if conn is not None:
                for tok in zh_tokens:
                    if re.search(r"[\u4e00-\u9fff]", tok):
                        row = conn.execute(
                            "SELECT symbol, name, market, COALESCE(industry_name, '') AS industry_name FROM stocks WHERE name = ? LIMIT 1",
                            (tok,),
                        ).fetchone()
                        if not row:
                            row = conn.execute(
                                "SELECT symbol, name, market, COALESCE(industry_name, '') AS industry_name FROM stocks WHERE name LIKE ? ORDER BY LENGTH(name) ASC LIMIT 1",
                                (f"%{tok}%",),
                            ).fetchone()
                        if row:
                            return {
                                "symbol": str(row["symbol"]),
                                "name": str(row["name"]),
                                "market": str(row["market"] or "TWSE"),
                                "industry_name": str(row["industry_name"] or ""),
                                "is_us": False,
                            }

        # 3. US ticker (1~5 uppercase letters, e.g. NVDA, AVGO, TSM)
        m_us = re.search(r"\b([A-Za-z]{1,5})\b", raw)
        if m_us:
            us_sym = m_us.group(1).upper()
            if us_sym not in ("CHECK", "HELP", "START", "STATUS", "BUY", "SELL", "LONG", "SHORT"):
                return {"symbol": us_sym, "name": us_sym, "market": "US", "industry_name": "美股", "is_us": True}
        return None

    def _lookup_tw_stock_meta(self, symbol: str) -> Optional[Dict[str, str]]:
        with self._connect_ro(self.radar_db_path) as conn:
            if conn is None:
                return None
            try:
                row = conn.execute(
                    "SELECT symbol, name, market, COALESCE(industry_name, '') AS industry_name FROM stocks WHERE symbol=?",
                    (symbol,),
                ).fetchone()
                if row:
                    return {
                        "symbol": str(row["symbol"]),
                        "name": str(row["name"]),
                        "market": str(row["market"] or "TWSE"),
                        "industry_name": str(row["industry_name"] or ""),
                        "is_us": False,
                    }
            except sqlite3.OperationalError:
                pass
        return None

    # ------------------------------------------------------------------
    # Gather Complete Stock Context from All 3 Sibling DBs + Live Fallbacks
    # ------------------------------------------------------------------
    def gather_stock_bundle(
        self,
        meta: Dict[str, Any],
        allow_network: bool = True,
    ) -> Dict[str, Any]:
        sym = str(meta["symbol"])
        is_us = bool(meta.get("is_us", False))
        market = str(meta.get("market", "TWSE")).upper()
        cache_cfg = self.cfg.get("cache", {}) or {}
        do_quote = allow_network and bool(cache_cfg.get("fetch_live_quote", True))
        do_branch = allow_network and (not is_us) and bool(cache_cfg.get("fetch_live_branch", True))

        df = self._load_history_df(sym, is_us=is_us)
        if (df.empty or len(df) < 25) and allow_network:
            df = self._fetch_and_cache_yahoo_kline(sym, market=market, is_us=is_us)

        live_quote: Optional[Dict[str, Any]] = None
        if do_quote:
            live_quote = self._fetch_yahoo_live_quote(sym, market=market, is_us=is_us)
            if live_quote:
                df = self._merge_recent_bars_into_df(df, live_quote, sym)

        trade_date = str(df["trade_date"].iloc[-1]) if not df.empty else dt.date.today().isoformat()
        themes: List[str] = []
        tdcc: Optional[Dict[str, Any]] = None
        revenue: Optional[Dict[str, Any]] = None
        valuation: Optional[Dict[str, Any]] = None
        disposal: Optional[Dict[str, Any]] = None
        insider: Optional[Dict[str, Any]] = None
        futures: Optional[Dict[str, Any]] = None
        turnover_days_20d = 0
        broker_metrics: Dict[str, Any] = {
            "main_1": None, "main_5": None, "main_10": None,
            "next_day_ratio": None, "next_day_names": [],
            "intraday_names": [], "retail_buy_names": [], "source": "none",
            "broker_date": None,
        }

        if not is_us:
            # 1. From tw_stock_radar.db (read-only)
            with self._connect_ro(self.radar_db_path) as conn:
                if conn is not None:
                    try:
                        t_rows = conn.execute("SELECT theme_name FROM stock_themes WHERE symbol=? LIMIT 5", (sym,)).fetchall()
                        themes = [str(r["theme_name"]) for r in t_rows]
                    except sqlite3.OperationalError:
                        pass
                    try:
                        td_rows = conn.execute(
                            "SELECT data_date, pct_400_plus, pct_1000_plus FROM tdcc_holdings WHERE symbol=? ORDER BY data_date DESC LIMIT 2",
                            (sym,),
                        ).fetchall()
                        if td_rows:
                            cur = td_rows[0]
                            prev = td_rows[1] if len(td_rows) >= 2 else None
                            tdcc = {
                                "data_date": str(cur["data_date"]),
                                "pct_400_plus": round(float(cur["pct_400_plus"]), 1),
                                "delta_400_pct": round(float(cur["pct_400_plus"]) - float(prev["pct_400_plus"]), 2) if prev else None,
                            }
                    except sqlite3.OperationalError:
                        pass

            # 2. From paul.db (read-only)
            with self._connect_ro(self.paul_db_path) as conn:
                if conn is not None:
                    try:
                        rv = conn.execute(
                            "SELECT ym, yoy_pct, cum_yoy_pct FROM tw_monthly_revenue WHERE symbol=? ORDER BY ym DESC LIMIT 1",
                            (sym,),
                        ).fetchone()
                        if rv:
                            revenue = dict(rv)
                    except sqlite3.OperationalError:
                        pass
                    try:
                        cnt = conn.execute(
                            "SELECT COUNT(DISTINCT trade_date) FROM tw_turnover_top_history WHERE symbol=? AND trade_date >= date(?, '-32 days')",
                            (sym, trade_date),
                        ).fetchone()
                        turnover_days_20d = int(cnt[0] or 0) if cnt else 0
                    except sqlite3.OperationalError:
                        pass

            # 3. From xiaoge.db (read-only)
            with self._connect_ro(self.xiaoge_db_path) as conn:
                if conn is not None:
                    try:
                        vr = conn.execute("SELECT dividend_yield, pe_ratio, pb_ratio FROM tw_valuation WHERE symbol=?", (sym,)).fetchone()
                        if vr:
                            valuation = dict(vr)
                    except sqlite3.OperationalError:
                        pass
                    try:
                        dr = conn.execute("SELECT start_date, end_date, reason FROM disposal_stocks WHERE symbol=? AND end_date >= ? ORDER BY start_date DESC LIMIT 1", (sym, trade_date)).fetchone()
                        if dr:
                            disposal = dict(dr)
                    except sqlite3.OperationalError:
                        pass
                    try:
                        ir = conn.execute(
                            "SELECT MAX(declare_date) AS latest_date, SUM(shares) AS total_shares FROM insider_transfers WHERE symbol=? AND declare_date >= date(?, '-14 days') AND transfer_method LIKE '%一般交易%'",
                            (sym, trade_date),
                        ).fetchone()
                        if ir and int(ir["total_shares"] or 0) >= 50_000:
                            insider = {"latest_date": str(ir["latest_date"]), "total_lots": int(round(int(ir["total_shares"]) / 1000.0))}
                    except sqlite3.OperationalError:
                        pass
                    try:
                        fr = conn.execute("SELECT contract_code, futures_close FROM stock_futures_daily WHERE symbol=? ORDER BY trade_date DESC LIMIT 1", (sym,)).fetchone()
                        if fr:
                            futures = dict(fr)
                    except sqlite3.OperationalError:
                        pass

            # 4. Broker branches: radar_db -> xiaoge_db -> bot_cache -> live Sysjust fetch
            # If today's broker table isn't released yet (before ~18:00), gracefully fall back to prior trading day
            dates_asc = df["trade_date"].astype(str).tolist() if not df.empty else []
            candidate_br_dates = [trade_date]
            if len(dates_asc) >= 2 and dates_asc[-2] != trade_date:
                candidate_br_dates.append(dates_asc[-2])

            for br_d in candidate_br_dates:
                sub_df = df[df["trade_date"] <= br_d]
                if sub_df.empty:
                    continue
                vol_windows = {
                    1: int(sub_df["volume"].iloc[-1]),
                    5: int(sub_df["volume"].tail(5).sum()),
                    10: int(sub_df["volume"].tail(10).sum()),
                }
                loaded_br = self._load_existing_broker_metrics(sym, br_d, vol_windows)
                if loaded_br:
                    loaded_br["broker_date"] = br_d
                    broker_metrics = loaded_br
                    break
                if do_branch:
                    sub_dates = sub_df["trade_date"].astype(str).tolist()
                    live_br = self._fetch_live_broker_branches(sym, br_d, sub_dates, vol_windows)
                    if live_br:
                        live_br["broker_date"] = br_d
                        broker_metrics = live_br
                        break

        return {
            "meta": meta,
            "trade_date": trade_date,
            "df": df,
            "live_quote": live_quote,
            "themes": themes,
            "tdcc": tdcc,
            "revenue": revenue,
            "valuation": valuation,
            "disposal": disposal,
            "insider": insider,
            "futures": futures,
            "turnover_days_20d": turnover_days_20d,
            "broker": broker_metrics,
        }

    def _load_history_df(self, symbol: str, is_us: bool) -> pd.DataFrame:
        if is_us:
            with self._connect_ro(self.paul_db_path) as conn:
                if conn is not None:
                    try:
                        df = pd.read_sql_query(
                            "SELECT trade_date, open, high, low, close, volume, dollar_volume AS turnover, 0.0 AS change_pct, 0 AS foreign_net, 0 AS trust_net, 0 AS dealer_net, 0.0 AS short_margin_ratio FROM us_daily_prices WHERE symbol=? ORDER BY trade_date DESC LIMIT 280",
                            conn,
                            params=(symbol,),
                        )
                        if not df.empty:
                            return df.sort_values("trade_date").reset_index(drop=True)
                    except sqlite3.OperationalError:
                        pass
        else:
            with self._connect_ro(self.radar_db_path) as conn:
                if conn is not None:
                    try:
                        df = pd.read_sql_query(
                            """
                            SELECT p.trade_date, p.open, p.high, p.low, p.close, p.volume, p.turnover, p.change_pct,
                                   COALESCE(i.foreign_net, 0) AS foreign_net,
                                   COALESCE(i.trust_net, 0) AS trust_net,
                                   COALESCE(i.dealer_net, 0) AS dealer_net,
                                   COALESCE(m.short_margin_ratio, 0.0) AS short_margin_ratio
                            FROM daily_prices p
                            LEFT JOIN institutional_trades i ON p.symbol=i.symbol AND p.trade_date=i.trade_date
                            LEFT JOIN margin_trades m ON p.symbol=m.symbol AND p.trade_date=m.trade_date
                            WHERE p.symbol=? ORDER BY p.trade_date DESC LIMIT 280
                            """,
                            conn,
                            params=(symbol,),
                        )
                        if not df.empty:
                            return df.sort_values("trade_date").reset_index(drop=True)
                    except sqlite3.OperationalError:
                        pass

        # Fallback: bot_cache.db
        with self._connect_cache() as conn:
            df = pd.read_sql_query(
                "SELECT trade_date, open, high, low, close, volume, (close*volume) AS turnover, 0.0 AS change_pct, 0 AS foreign_net, 0 AS trust_net, 0 AS dealer_net, 0.0 AS short_margin_ratio FROM live_kline_cache WHERE symbol=? ORDER BY trade_date DESC LIMIT 280",
                conn,
                params=(symbol,),
            )
        return df.sort_values("trade_date").reset_index(drop=True) if not df.empty else pd.DataFrame()

    def _yahoo_ticker_candidates(self, symbol: str, market: str, is_us: bool) -> List[str]:
        if is_us:
            return [symbol]
        if market == "TPEX":
            return [f"{symbol}.TWO", f"{symbol}.TW"]
        return [f"{symbol}.TW", f"{symbol}.TWO"]

    def _fetch_yahoo_live_quote(self, symbol: str, market: str, is_us: bool) -> Optional[Dict[str, Any]]:
        tz = _market_tz(is_us)
        for yt in self._yahoo_ticker_candidates(symbol, market, is_us):
            try:
                resp = requests.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{yt}",
                    params={"range": "15d", "interval": "1d"},
                    headers=_HEADERS,
                    timeout=10,
                )
                if resp.status_code != 200:
                    continue
                res_list = ((resp.json().get("chart") or {}).get("result")) or []
                if not res_list:
                    continue
                r0 = res_list[0]
                meta = r0.get("meta") or {}
                ts_list = r0.get("timestamp") or []
                q0 = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
                opens, highs, lows, closes, vols = (
                    q0.get("open") or [], q0.get("high") or [], q0.get("low") or [],
                    q0.get("close") or [], q0.get("volume") or [],
                )
                recent_bars: List[Dict[str, Any]] = []
                by_date: Dict[str, Dict[str, Any]] = {}
                for idx, ts in enumerate(ts_list):
                    c = closes[idx] if idx < len(closes) else None
                    if c is None or float(c) <= 0:
                        continue
                    d_iso = dt.datetime.fromtimestamp(int(ts), tz=tz).strftime("%Y-%m-%d")
                    o = float(opens[idx]) if idx < len(opens) and opens[idx] is not None else float(c)
                    h = float(highs[idx]) if idx < len(highs) and highs[idx] is not None else float(c)
                    l = float(lows[idx]) if idx < len(lows) and lows[idx] is not None else float(c)
                    v = int(vols[idx]) if idx < len(vols) and vols[idx] is not None else 0
                    by_date[d_iso] = {
                        "trade_date": d_iso,
                        "open": round(o, 2),
                        "high": round(h, 2),
                        "low": round(l, 2),
                        "close": round(float(c), 2),
                        "volume": v,
                    }
                recent_bars = [by_date[k] for k in sorted(by_date.keys())]

                price = _to_float_opt(meta.get("regularMarketPrice"))
                if (not price or price <= 0) and recent_bars:
                    price = float(recent_bars[-1]["close"])
                if not price or price <= 0:
                    continue

                rmt = meta.get("regularMarketTime")
                quote_date = (
                    dt.datetime.fromtimestamp(int(rmt), tz=tz).strftime("%Y-%m-%d")
                    if rmt
                    else (recent_bars[-1]["trade_date"] if recent_bars else dt.datetime.now(tz).strftime("%Y-%m-%d"))
                )
                # Always derive previous close from actual prior trading bar (NOT chartPreviousClose from 15d ago!)
                if len(recent_bars) >= 2:
                    prev_close = float(recent_bars[-2]["close"])
                else:
                    prev_close = _to_float_opt(meta.get("previousClose") or meta.get("chartPreviousClose")) or price

                chg_pct = round(((price - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
                vol = int(meta.get("regularMarketVolume") or (recent_bars[-1]["volume"] if recent_bars else 0))
                return {
                    "yahoo_symbol": yt,
                    "quote_date": quote_date,
                    "price": round(price, 2),
                    "prev_close": round(prev_close, 2),
                    "change_pct": chg_pct,
                    "volume": vol,
                    "market_state": str(meta.get("marketState") or ""),
                    "recent_bars": recent_bars,
                }
            except Exception:
                continue
        return None

    def _merge_recent_bars_into_df(
        self, df: pd.DataFrame, live_quote: Dict[str, Any], symbol: str
    ) -> pd.DataFrame:
        recent_bars = live_quote.get("recent_bars") or []
        if not recent_bars:
            return df

        now_ts = dt.datetime.now().isoformat(timespec="seconds")
        cache_rows = []
        existing_dates = set(df["trade_date"].astype(str).tolist()) if not df.empty else set()
        append_rows: List[Dict[str, Any]] = []

        for bar in recent_bars:
            d = str(bar["trade_date"])
            cache_rows.append(
                (symbol, d, bar["open"], bar["high"], bar["low"], bar["close"], int(bar["volume"]), now_ts)
            )
            if d not in existing_dates:
                append_rows.append(
                    {
                        "trade_date": d,
                        "open": float(bar["open"]),
                        "high": float(bar["high"]),
                        "low": float(bar["low"]),
                        "close": float(bar["close"]),
                        "volume": int(bar["volume"]),
                        "turnover": round(float(bar["close"]) * int(bar["volume"]), 1),
                        "change_pct": 0.0,
                        "foreign_net": 0,
                        "trust_net": 0,
                        "dealer_net": 0,
                        "short_margin_ratio": 0.0,
                    }
                )

        if cache_rows:
            try:
                with self._connect_cache() as conn:
                    conn.executemany(
                        "INSERT OR REPLACE INTO live_kline_cache (symbol, trade_date, open, high, low, close, volume, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        cache_rows,
                    )
            except Exception:
                pass

        if append_rows:
            add_df = pd.DataFrame(append_rows)
            df = pd.concat([df, add_df], ignore_index=True) if not df.empty else add_df
            df = df.drop_duplicates(subset=["trade_date"], keep="last").sort_values("trade_date").reset_index(drop=True)

        # Keep latest bar aligned with live regularMarketPrice if dates match
        q_date = str(live_quote.get("quote_date") or "")
        q_price = _to_float_opt(live_quote.get("price"))
        q_vol = int(live_quote.get("volume") or 0)
        if not df.empty and q_date and q_price and str(df["trade_date"].iloc[-1]) == q_date:
            idx = df.index[-1]
            df.at[idx, "close"] = round(q_price, 2)
            df.at[idx, "high"] = round(max(float(df.at[idx, "high"]), q_price), 2)
            df.at[idx, "low"] = round(min(float(df.at[idx, "low"]), q_price), 2) if float(df.at[idx, "low"]) > 0 else round(q_price, 2)
            if q_vol > int(df.at[idx, "volume"] or 0):
                df.at[idx, "volume"] = q_vol
        return df

    def _fetch_and_cache_yahoo_kline(self, symbol: str, market: str, is_us: bool) -> pd.DataFrame:
        now_ts = dt.datetime.now().isoformat(timespec="seconds")
        tz = _market_tz(is_us)
        for yt in self._yahoo_ticker_candidates(symbol, market, is_us):
            try:
                resp = requests.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{yt}",
                    params={"range": "1y", "interval": "1d"},
                    headers=_HEADERS,
                    timeout=15,
                )
                if resp.status_code != 200:
                    continue
                res_list = ((resp.json().get("chart") or {}).get("result")) or []
                if not res_list:
                    continue
                r0 = res_list[0]
                ts_list = r0.get("timestamp") or []
                q0 = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
                opens, highs, lows, closes, vols = (
                    q0.get("open") or [], q0.get("high") or [], q0.get("low") or [],
                    q0.get("close") or [], q0.get("volume") or [],
                )
                rows = []
                for idx, ts in enumerate(ts_list):
                    c = closes[idx] if idx < len(closes) else None
                    if c is None or float(c) <= 0:
                        continue
                    d_iso = dt.datetime.fromtimestamp(int(ts), tz=tz).strftime("%Y-%m-%d")
                    o = float(opens[idx]) if idx < len(opens) and opens[idx] is not None else float(c)
                    h = float(highs[idx]) if idx < len(highs) and highs[idx] is not None else float(c)
                    l = float(lows[idx]) if idx < len(lows) and lows[idx] is not None else float(c)
                    v = int(vols[idx]) if idx < len(vols) and vols[idx] is not None else 0
                    rows.append((symbol, d_iso, round(o, 2), round(h, 2), round(l, 2), round(float(c), 2), v, now_ts))
                if rows:
                    with self._connect_cache() as conn:
                        conn.executemany(
                            "INSERT OR REPLACE INTO live_kline_cache (symbol, trade_date, open, high, low, close, volume, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            rows,
                        )
                    return self._load_history_df(symbol, is_us=is_us)
            except Exception:
                continue
        return pd.DataFrame()

    def _load_existing_broker_metrics(
        self, symbol: str, trade_date: str, vol_windows: Dict[int, int]
    ) -> Optional[Dict[str, Any]]:
        # 1. Check tw_stock_radar.db
        with self._connect_ro(self.radar_db_path) as conn:
            if conn is not None:
                try:
                    rows = conn.execute(
                        "SELECT window_days, side, branch_name, buy_shares, sell_shares, net_shares FROM broker_branch_trades WHERE symbol=? AND trade_date=?",
                        (symbol, trade_date),
                    ).fetchall()
                    if rows:
                        by_w: Dict[int, Dict[str, int]] = {}
                        nd_names, intra_names, ret_names = [], [], []
                        nd_sh = 0
                        for r in rows:
                            w = int(r["window_days"])
                            side = str(r["side"]).upper()
                            bn = str(r["branch_name"]).strip()
                            bsh, ssh, nsh = int(r["buy_shares"] or 0), int(r["sell_shares"] or 0), int(r["net_shares"] or 0)
                            bkt = by_w.setdefault(w, {"BUY": 0, "SELL": 0})
                            if side == "BUY":
                                bkt["BUY"] += max(0, nsh)
                            elif side == "SELL":
                                bkt["SELL"] += abs(nsh)
                            if w == 1:
                                m_sh = min(bsh, ssh)
                                tot_sh = bsh + ssh
                                if m_sh >= 20_000 and tot_sh > 0 and (2.0 * m_sh / tot_sh) >= 0.55 and bn not in intra_names:
                                    intra_names.append(bn)
                                if side == "BUY" and nsh > 0:
                                    if any(kw in bn or kw.replace("-", "") in bn.replace("-", "") for kw in _NEXT_DAY_KEYWORDS):
                                        nd_names.append(bn)
                                        nd_sh += nsh
                                    if bn in _RETAIL_EXACT or bn.replace("-", "") in _RETAIL_EXACT:
                                        ret_names.append(bn)
                        out: Dict[str, Any] = {
                            "main_1": None, "main_5": None, "main_10": None,
                            "next_day_ratio": round(min(95.0, (nd_sh / float(vol_windows[1])) * 100.0), 1) if vol_windows.get(1, 0) > 0 else None,
                            "next_day_names": nd_names[:5],
                            "intraday_names": intra_names[:5],
                            "retail_buy_names": ret_names[:4],
                            "source": "radar_db",
                        }
                        for w, k in ((1, "main_1"), (5, "main_5"), (10, "main_10")):
                            if w in by_w and vol_windows.get(w, 0) > 0:
                                out[k] = round(((by_w[w]["BUY"] - by_w[w]["SELL"]) / float(vol_windows[w])) * 100.0, 1)
                        return out
                except sqlite3.OperationalError:
                    pass

        # 2. Check xiaoge.db
        with self._connect_ro(self.xiaoge_db_path) as conn:
            if conn is not None:
                try:
                    row = conn.execute(
                        "SELECT * FROM xiaoge_broker_cache WHERE symbol=? AND trade_date=?",
                        (symbol, trade_date),
                    ).fetchone()
                    if row:
                        return {
                            "main_1": row["main_1"], "main_5": row["main_5"], "main_10": row["main_10"],
                            "next_day_ratio": row["next_day_ratio"],
                            "next_day_names": json.loads(str(row["next_day_names_json"] or "[]")),
                            "intraday_names": [],
                            "retail_buy_names": json.loads(str(row["retail_buy_names_json"] or "[]")),
                            "source": "xiaoge_db",
                        }
                except sqlite3.OperationalError:
                    pass

        # 3. Check bot_cache.db
        with self._connect_cache() as conn:
            row = conn.execute(
                "SELECT payload_json FROM live_branch_cache WHERE symbol=? AND trade_date=?",
                (symbol, trade_date),
            ).fetchone()
            if row:
                data = json.loads(str(row["payload_json"]))
                data["source"] = "bot_cache"
                return data
        return None

    def _fetch_live_broker_branches(
        self, symbol: str, trade_date: str, dates_asc: List[str], vol_windows: Dict[int, int]
    ) -> Optional[Dict[str, Any]]:
        def _get_win(start_d: str, end_d: str) -> Optional[Dict[str, Any]]:
            alive = [m for m in SYSJUST_MIRRORS if m not in self._dead_mirrors]
            if self._active_mirror and self._active_mirror in alive:
                alive = [self._active_mirror] + [m for m in alive if m != self._active_mirror]
            for base in alive:
                time.sleep(random.uniform(0.7, 1.3))
                try:
                    resp = requests.get(
                        f"{base}/z/zc/zco/zco.djhtm",
                        params={"a": symbol, "e": start_d, "f": end_d},
                        headers={**_HEADERS, "Referer": f"{base}/z/zc/zco/zco_{symbol}.djhtm"},
                        timeout=10,
                    )
                    resp.raise_for_status()
                    html = resp.content.decode("cp950", errors="replace")
                    if "買超券商" not in html and "賣超券商" not in html:
                        continue
                    parsed = _parse_zco(html)
                    if parsed:
                        self._active_mirror = base
                        return parsed
                except Exception as exc:
                    if "NameResolutionError" in str(exc) or "Name or service not known" in str(exc):
                        self._dead_mirrors.add(base)
                    continue
            return None

        def _s_for(w: int) -> str:
            if w <= 1 or not dates_asc:
                return trade_date
            return dates_asc[-w] if len(dates_asc) >= w else dates_asc[0]

        t1 = _get_win(trade_date, trade_date)
        if not t1:
            return None
        t5 = _get_win(_s_for(5), trade_date)
        t10 = _get_win(_s_for(10), trade_date)

        def _conc(tbl: Optional[Dict[str, Any]], w: int) -> Optional[float]:
            if not tbl or vol_windows.get(w, 0) <= 0:
                return None
            return round(max(-95.0, min(95.0, ((tbl["tot_b"] - tbl["tot_s"]) / (vol_windows[w] / 1000.0)) * 100.0)), 1)

        nd_names, intra_names, ret_names = [], [], []
        nd_lots = 0
        for bn, bl, sl, nl in t1["buy_rows"]:
            if any(kw in bn or kw.replace("-", "") in bn.replace("-", "") for kw in _NEXT_DAY_KEYWORDS):
                nd_names.append(bn)
                nd_lots += nl
            if bn in _RETAIL_EXACT or bn.replace("-", "") in _RETAIL_EXACT:
                ret_names.append(bn)
        for bn, bl, sl, _ in t1["buy_rows"] + t1["sell_rows"]:
            m_l = min(bl, sl)
            if ((m_l >= 20 and (2.0 * m_l / max(1, bl + sl)) >= 0.55) or (any(k in bn for k in _SHORT_SWING_KEYWORDS) and m_l >= 10)) and bn not in intra_names:
                intra_names.append(bn)

        vol1_lots = max(1.0, vol_windows.get(1, 0) / 1000.0)
        payload = {
            "main_1": _conc(t1, 1),
            "main_5": _conc(t5, 5),
            "main_10": _conc(t10, 10),
            "next_day_ratio": round(min(95.0, (nd_lots / vol1_lots) * 100.0), 1),
            "next_day_names": nd_names[:5],
            "intraday_names": intra_names[:5],
            "retail_buy_names": ret_names[:4],
            "source": "live_web",
        }
        now_ts = dt.datetime.now().isoformat(timespec="seconds")
        with self._connect_cache() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO live_branch_cache (symbol, trade_date, payload_json, created_at) VALUES (?, ?, ?, ?)",
                (symbol, trade_date, json.dumps(payload, ensure_ascii=False), now_ts),
            )
        return payload
