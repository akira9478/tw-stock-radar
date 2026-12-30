"""SQLite bridges for Xiaoge:
1. RadarReadOnlyDB: STRICTLY read-only (`mode=ro`) bridge to `../output/tw_stock_radar.db` (zero mutation).
2. XiaogeLocalDB: Dedicated `xiaoge/output/xiaoge.db` storing only Xiaoge-specific public data:
   - `tw_valuation` (TWSE BWIBBU_ALL + TPEx peratio: 殖利率%, P/B, P/E)
   - `disposal_stocks` (TWSE + TPEx 處置有價證券起訖日)
   - `insider_transfers` (MOPS 內部人申報轉讓 — 一般交易排雷)
   - `stock_futures_daily` (TAIFEX 個股期貨收盤價與正逆價差)
   - `xiaoge_checkpoints`
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

import pandas as pd


class RadarReadOnlyDB:
    """Strictly read-only SQLite reader for `tw-stock-radar/output/tw_stock_radar.db`."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        if not self.db_path.is_file():
            raise FileNotFoundError(
                f"找不到共用資料庫 {self.db_path}，請確認已先執行過 tw-stock-radar 的 daily / sync。"
            )
        uri = f"file:{self.db_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def get_latest_trade_date(self) -> Optional[str]:
        with self.connect() as conn:
            row = conn.execute("SELECT MAX(trade_date) AS d FROM daily_prices").fetchone()
            return str(row["d"]) if row and row["d"] else None

    def get_day_snapshot(self, trade_date: str) -> pd.DataFrame:
        with self.connect() as conn:
            return pd.read_sql_query(
                """
                SELECT
                    p.symbol,
                    COALESCE(s.name, p.symbol) AS name,
                    COALESCE(s.market, 'TWSE') AS market,
                    COALESCE(s.industry_name, '') AS industry_name,
                    p.trade_date, p.open, p.high, p.low, p.close, p.volume, p.turnover, p.change_pct,
                    COALESCE(i.foreign_net, 0) AS foreign_net,
                    COALESCE(i.trust_net, 0) AS trust_net,
                    COALESCE(i.dealer_net, 0) AS dealer_net,
                    COALESCE(m.margin_balance, 0) AS margin_balance,
                    COALESCE(m.short_balance, 0) AS short_balance,
                    COALESCE(m.short_margin_ratio, 0.0) AS short_margin_ratio
                FROM daily_prices p
                LEFT JOIN stocks s ON p.symbol = s.symbol
                LEFT JOIN institutional_trades i ON p.symbol = i.symbol AND p.trade_date = i.trade_date
                LEFT JOIN margin_trades m ON p.symbol = m.symbol AND p.trade_date = m.trade_date
                WHERE p.trade_date = ?
                """,
                conn,
                params=(trade_date,),
            )

    def get_symbol_history_df(
        self, symbol: str, end_date: str, limit: int = 320
    ) -> pd.DataFrame:
        with self.connect() as conn:
            df = pd.read_sql_query(
                """
                SELECT
                    p.trade_date, p.open, p.high, p.low, p.close, p.volume, p.turnover, p.change_pct,
                    COALESCE(i.foreign_net, 0) AS foreign_net,
                    COALESCE(i.trust_net, 0) AS trust_net,
                    COALESCE(i.dealer_net, 0) AS dealer_net,
                    COALESCE(m.margin_balance, 0) AS margin_balance,
                    COALESCE(m.short_balance, 0) AS short_balance,
                    COALESCE(m.short_margin_ratio, 0.0) AS short_margin_ratio
                FROM daily_prices p
                LEFT JOIN institutional_trades i ON p.symbol = i.symbol AND p.trade_date = i.trade_date
                LEFT JOIN margin_trades m ON p.symbol = m.symbol AND p.trade_date = m.trade_date
                WHERE p.symbol = ? AND p.trade_date <= ?
                ORDER BY p.trade_date DESC LIMIT ?
                """,
                conn,
                params=(symbol, end_date, limit),
            )
        return df.sort_values("trade_date").reset_index(drop=True) if not df.empty else df

    def get_tdcc_summary(self, symbol: str, as_of_date: str) -> Optional[Dict[str, Any]]:
        try:
            with self.connect() as conn:
                rows = conn.execute(
                    """
                    SELECT data_date, pct_400_plus, total_holders
                    FROM tdcc_holdings
                    WHERE symbol=? AND data_date <= ?
                    ORDER BY data_date DESC LIMIT 2
                    """,
                    (symbol, as_of_date),
                ).fetchall()
            if not rows:
                return None
            cur = rows[0]
            prev = rows[1] if len(rows) >= 2 else None
            return {
                "pct_400_plus": float(cur["pct_400_plus"]),
                "delta_400_pct": round(float(cur["pct_400_plus"]) - float(prev["pct_400_plus"]), 2) if prev else None,
                "holders_delta": (int(cur["total_holders"]) - int(prev["total_holders"])) if prev and int(prev["total_holders"]) > 0 else None,
            }
        except sqlite3.OperationalError:
            return None

    def get_broker_window_metrics(
        self, symbol: str, trade_date: str, window_vols: Dict[int, int]
    ) -> Dict[str, Any]:
        """Read 主1 / 主5 / 主10 / 主20 concentrations + next-day & retail branch presence from `broker_branch_trades`."""
        out: Dict[str, Any] = {
            "main_1": None,
            "main_5": None,
            "main_10": None,
            "main_20": None,
            "next_day_names": [],
            "next_day_ratio": None,
            "retail_buy_names": [],
        }
        nd_keywords = (
            "凱基-台北", "凱基台北", "凱基-松山", "凱基松山", "富邦-嘉義", "富邦嘉義",
            "土城永寧", "永豐金-松山", "群益金鼎-大安", "富邦-建國", "虎尾", "元富-城中",
        )
        retail_exact = {
            "國泰", "國泰證券", "國泰-綜合", "國泰綜合", "國泰-敦南", "國泰敦南", "國泰-館前",
            "新光", "新光證券", "永豐金", "永豐金證券", "永豐金-敦南", "玉山", "玉山證券",
        }
        try:
            with self.connect() as conn:
                rows = conn.execute(
                    """
                    SELECT window_days, side, branch_name, net_shares
                    FROM broker_branch_trades
                    WHERE symbol=? AND trade_date=?
                    """,
                    (symbol, trade_date),
                ).fetchall()
            if not rows:
                return out

            by_win: Dict[int, Dict[str, int]] = {}
            nd_net_sh = 0
            for r in rows:
                w = int(r["window_days"])
                side = str(r["side"]).upper()
                bname = str(r["branch_name"]).strip()
                nsh = int(r["net_shares"] or 0)
                bucket = by_win.setdefault(w, {"BUY": 0, "SELL": 0})
                if side == "BUY":
                    bucket["BUY"] += max(0, nsh)
                elif side == "SELL":
                    bucket["SELL"] += abs(nsh)

                if w == 1 and side == "BUY" and nsh > 0:
                    if any(kw in bname or kw.replace("-", "") in bname.replace("-", "") for kw in nd_keywords):
                        out["next_day_names"].append(bname)
                        nd_net_sh += nsh
                    if bname in retail_exact or bname.replace("-", "") in retail_exact:
                        out["retail_buy_names"].append(bname)

            for w, key in ((1, "main_1"), (5, "main_5"), (10, "main_10"), (20, "main_20")):
                if w in by_win and window_vols.get(w, 0) > 0:
                    net_top = by_win[w]["BUY"] - by_win[w]["SELL"]
                    out[key] = round(max(-95.0, min(95.0, (net_top / float(window_vols[w])) * 100.0)), 2)

            if 1 in by_win and window_vols.get(1, 0) > 0:
                out["next_day_ratio"] = round(min(95.0, (nd_net_sh / float(window_vols[1])) * 100.0), 2)
        except sqlite3.OperationalError:
            pass
        return out


XIAOGE_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS tw_valuation (
    symbol TEXT PRIMARY KEY,
    trade_date TEXT NOT NULL,
    dividend_yield REAL,
    pe_ratio REAL,
    pb_ratio REAL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS disposal_stocks (
    symbol TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'twse',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (symbol, start_date)
);
CREATE INDEX IF NOT EXISTS idx_disposal_end ON disposal_stocks(end_date);

CREATE TABLE IF NOT EXISTS insider_transfers (
    symbol TEXT NOT NULL,
    declare_date TEXT NOT NULL,
    transfer_method TEXT NOT NULL,
    shares INTEGER NOT NULL DEFAULT 0,
    person_role TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (symbol, declare_date, transfer_method, person_role)
);
CREATE INDEX IF NOT EXISTS idx_insider_sym_date ON insider_transfers(symbol, declare_date);

CREATE TABLE IF NOT EXISTS stock_futures_daily (
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    contract_code TEXT NOT NULL DEFAULT '',
    futures_close REAL NOT NULL,
    futures_volume INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (symbol, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_sfut_date ON stock_futures_daily(trade_date);

CREATE TABLE IF NOT EXISTS xiaoge_broker_cache (
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    main_1 REAL,
    main_5 REAL,
    main_10 REAL,
    next_day_ratio REAL,
    next_day_names_json TEXT NOT NULL DEFAULT '[]',
    retail_buy_names_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (symbol, trade_date)
);

CREATE TABLE IF NOT EXISTS xiaoge_checkpoints (
    task_key TEXT PRIMARY KEY,
    last_date TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class XiaogeLocalDB:
    """Dedicated SQLite database for Xiaoge supplemental public datasets (`xiaoge/output/xiaoge.db`)."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(XIAOGE_SCHEMA_SQL)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get_checkpoint(self, task_key: str) -> Optional[str]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT last_date FROM xiaoge_checkpoints WHERE task_key=?", (task_key,)
            ).fetchone()
            return str(row["last_date"]) if row else None

    def set_checkpoint(self, task_key: str, last_date: str) -> None:
        ts = dt.datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO xiaoge_checkpoints (task_key, last_date, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(task_key) DO UPDATE SET last_date=excluded.last_date, updated_at=excluded.updated_at
                """,
                (task_key, last_date, ts),
            )

    def upsert_valuations(
        self, rows: Iterable[Tuple[str, str, Optional[float], Optional[float], Optional[float], str]]
    ) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO tw_valuation (symbol, trade_date, dividend_yield, pe_ratio, pb_ratio, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    trade_date=excluded.trade_date,
                    dividend_yield=excluded.dividend_yield,
                    pe_ratio=excluded.pe_ratio,
                    pb_ratio=excluded.pb_ratio,
                    updated_at=excluded.updated_at
                """,
                rows_list,
            )
        return len(rows_list)

    def get_valuation_map(self) -> Dict[str, Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM tw_valuation").fetchall()
        return {str(r["symbol"]): dict(r) for r in rows}

    def upsert_disposals(self, rows: Iterable[Tuple[str, str, str, str, str, str, str]]) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO disposal_stocks (symbol, name, start_date, end_date, reason, source, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, start_date) DO UPDATE SET
                    name=excluded.name, end_date=excluded.end_date, reason=excluded.reason, updated_at=excluded.updated_at
                """,
                rows_list,
            )
        return len(rows_list)

    def get_active_disposals(self, as_of_date: str) -> Dict[str, Dict[str, Any]]:
        """Return currently active (or about-to-exit within 2 days) disposal stocks keyed by symbol."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM disposal_stocks
                WHERE end_date >= ?
                ORDER BY start_date DESC
                """,
                (as_of_date,),
            ).fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            sym = str(r["symbol"])
            if sym not in out:
                out[sym] = dict(r)
        return out

    def upsert_insider_transfers(self, rows: Iterable[Tuple[str, str, str, int, str, str]]) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO insider_transfers (symbol, declare_date, transfer_method, shares, person_role, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, declare_date, transfer_method, person_role) DO UPDATE SET
                    shares=excluded.shares, updated_at=excluded.updated_at
                """,
                rows_list,
            )
        return len(rows_list)

    def get_recent_general_insider_sales(self, as_of_date: str, lookback_days: int = 14) -> Dict[str, Dict[str, Any]]:
        """Return symbols with recent '一般交易' insider transfer declarations within `lookback_days`."""
        try:
            cutoff = (dt.date.fromisoformat(as_of_date) - dt.timedelta(days=lookback_days)).isoformat()
        except ValueError:
            cutoff = as_of_date
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT symbol, MAX(declare_date) AS latest_date, SUM(shares) AS total_shares
                FROM insider_transfers
                WHERE declare_date >= ? AND declare_date <= ? AND transfer_method LIKE '%一般交易%'
                GROUP BY symbol
                """,
                (cutoff, as_of_date),
            ).fetchall()
        return {
            str(r["symbol"]): {
                "latest_date": str(r["latest_date"]),
                "total_lots": int(round(int(r["total_shares"] or 0) / 1000.0)),
            }
            for r in rows
            if int(r["total_shares"] or 0) >= 50_000  # >= 50 lots
        }

    def upsert_stock_futures(self, rows: Iterable[Tuple[str, str, str, float, int, str]]) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO stock_futures_daily (symbol, trade_date, contract_code, futures_close, futures_volume, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, trade_date) DO UPDATE SET
                    contract_code=excluded.contract_code,
                    futures_close=excluded.futures_close,
                    futures_volume=excluded.futures_volume,
                    updated_at=excluded.updated_at
                """,
                rows_list,
            )
        return len(rows_list)

    def get_stock_futures_map(self, trade_date: str) -> Dict[str, Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM stock_futures_daily WHERE trade_date=?",
                (trade_date,),
            ).fetchall()
        return {str(r["symbol"]): dict(r) for r in rows}

    def get_cached_broker_metrics(self, symbol: str, trade_date: str) -> Optional[Dict[str, Any]]:
        import json

        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM xiaoge_broker_cache WHERE symbol=? AND trade_date=?",
                (symbol, trade_date),
            ).fetchone()
        if not row:
            return None
        return {
            "main_1": row["main_1"],
            "main_5": row["main_5"],
            "main_10": row["main_10"],
            "main_20": None,
            "next_day_ratio": row["next_day_ratio"],
            "next_day_names": json.loads(str(row["next_day_names_json"] or "[]")),
            "retail_buy_names": json.loads(str(row["retail_buy_names_json"] or "[]")),
        }

    def upsert_cached_broker_metrics(self, symbol: str, trade_date: str, metrics: Dict[str, Any]) -> None:
        import json

        ts = dt.datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO xiaoge_broker_cache (
                    symbol, trade_date, main_1, main_5, main_10,
                    next_day_ratio, next_day_names_json, retail_buy_names_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, trade_date) DO UPDATE SET
                    main_1=excluded.main_1,
                    main_5=excluded.main_5,
                    main_10=excluded.main_10,
                    next_day_ratio=excluded.next_day_ratio,
                    next_day_names_json=excluded.next_day_names_json,
                    retail_buy_names_json=excluded.retail_buy_names_json,
                    updated_at=excluded.updated_at
                """,
                (
                    symbol,
                    trade_date,
                    metrics.get("main_1"),
                    metrics.get("main_5"),
                    metrics.get("main_10"),
                    metrics.get("next_day_ratio"),
                    json.dumps(metrics.get("next_day_names") or [], ensure_ascii=False),
                    json.dumps(metrics.get("retail_buy_names") or [], ensure_ascii=False),
                    ts,
                ),
            )
