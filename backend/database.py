"""SQLite persistence layer for market data, sync checkpoints, and paper portfolio ledger."""

from __future__ import annotations

import datetime as dt
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

import pandas as pd


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS stocks (
    symbol TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    market TEXT NOT NULL DEFAULT 'TWSE',
    short_sell_banned INTEGER NOT NULL DEFAULT 0,
    borrow_suspended INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_prices (
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume INTEGER NOT NULL,
    turnover REAL NOT NULL DEFAULT 0.0,
    change_pct REAL NOT NULL DEFAULT 0.0,
    day_trade_volume INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_daily_prices_date ON daily_prices(trade_date);
CREATE INDEX IF NOT EXISTS idx_daily_prices_symbol_date ON daily_prices(symbol, trade_date);

CREATE TABLE IF NOT EXISTS institutional_trades (
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    foreign_net INTEGER NOT NULL DEFAULT 0,
    trust_net INTEGER NOT NULL DEFAULT 0,
    dealer_net INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_inst_date ON institutional_trades(trade_date);

CREATE TABLE IF NOT EXISTS margin_trades (
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    margin_balance INTEGER NOT NULL DEFAULT 0,
    short_balance INTEGER NOT NULL DEFAULT 0,
    short_margin_ratio REAL NOT NULL DEFAULT 0.0,
    short_sell_banned INTEGER NOT NULL DEFAULT 0,
    borrow_suspended INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_margin_date ON margin_trades(trade_date);

CREATE TABLE IF NOT EXISTS market_index (
    index_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (index_code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_market_index_date ON market_index(index_code, trade_date);

CREATE TABLE IF NOT EXISTS macro_series (
    series_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    close REAL NOT NULL,
    PRIMARY KEY (series_code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_macro_series_code_date ON macro_series(series_code, trade_date);

CREATE TABLE IF NOT EXISTS sync_checkpoints (
    task_key TEXT NOT NULL,
    symbol TEXT NOT NULL,
    last_synced_date TEXT NOT NULL,
    source TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (task_key, symbol)
);

CREATE TABLE IF NOT EXISTS paper_account (
    trade_date TEXT PRIMARY KEY,
    initial_capital REAL NOT NULL,
    total_equity REAL NOT NULL,
    available_cash REAL NOT NULL,
    market_value REAL NOT NULL,
    exposure_pct REAL NOT NULL,
    realized_pnl REAL NOT NULL,
    unrealized_pnl REAL NOT NULL,
    market_weather TEXT NOT NULL DEFAULT 'BULL'
);

CREATE TABLE IF NOT EXISTS paper_trades (
    trade_id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    name TEXT NOT NULL,
    direction TEXT NOT NULL DEFAULT 'LONG',
    strategy_id TEXT NOT NULL,
    strategy_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN',
    signal_date TEXT NOT NULL,
    entry_date TEXT NOT NULL,
    entry_price REAL NOT NULL,
    shares INTEGER NOT NULL,
    entry_fee REAL NOT NULL DEFAULT 0.0,
    stop_loss_price REAL NOT NULL DEFAULT 0.0,
    take_profit_price REAL NOT NULL DEFAULT 0.0,
    entry_reason TEXT NOT NULL,
    exit_date TEXT,
    exit_price REAL,
    exit_fee REAL DEFAULT 0.0,
    exit_tax REAL DEFAULT 0.0,
    net_pnl REAL DEFAULT 0.0,
    exit_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_paper_trades_status ON paper_trades(status);
CREATE INDEX IF NOT EXISTS idx_paper_trades_symbol ON paper_trades(symbol);

CREATE TABLE IF NOT EXISTS paper_pending_orders (
    order_id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    name TEXT NOT NULL,
    direction TEXT NOT NULL DEFAULT 'LONG',
    action TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    strategy_name TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    target_allocation REAL NOT NULL DEFAULT 0.0,
    stop_loss_price REAL NOT NULL DEFAULT 0.0,
    take_profit_price REAL NOT NULL DEFAULT 0.0,
    reason TEXT NOT NULL,
    related_trade_id INTEGER,
    status TEXT NOT NULL DEFAULT 'PENDING'
);
CREATE INDEX IF NOT EXISTS idx_pending_orders_status ON paper_pending_orders(status);

CREATE TABLE IF NOT EXISTS paper_skipped_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    name TEXT NOT NULL,
    strategy_name TEXT NOT NULL,
    skip_reason TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skipped_logs_date ON paper_skipped_logs(trade_date);

CREATE TABLE IF NOT EXISTS tdcc_holdings (
    symbol TEXT NOT NULL,
    data_date TEXT NOT NULL,
    pct_400_plus REAL NOT NULL,
    pct_1000_plus REAL NOT NULL,
    holders_400_plus INTEGER NOT NULL DEFAULT 0,
    total_holders INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, data_date)
);
CREATE INDEX IF NOT EXISTS idx_tdcc_holdings_date ON tdcc_holdings(data_date);

CREATE TABLE IF NOT EXISTS market_daily_flows (
    trade_date TEXT PRIMARY KEY,
    foreign_net_twd REAL NOT NULL DEFAULT 0.0,
    market_turnover_twd REAL NOT NULL DEFAULT 0.0,
    margin_balance_twd REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS ex_dividend_events (
    symbol TEXT NOT NULL,
    ex_date TEXT NOT NULL,
    prev_close REAL NOT NULL,
    ref_price REAL NOT NULL,
    adj_factor REAL NOT NULL,
    event_type TEXT NOT NULL DEFAULT '',
    applied_at TEXT NOT NULL,
    PRIMARY KEY (symbol, ex_date)
);

CREATE TABLE IF NOT EXISTS stock_themes (
    theme_name TEXT NOT NULL,
    symbol TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'ic_tpex',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (theme_name, symbol, source)
);
CREATE INDEX IF NOT EXISTS idx_stock_themes_symbol ON stock_themes(symbol);

CREATE TABLE IF NOT EXISTS broker_offices (
    branch_key TEXT PRIMARY KEY,
    branch_id TEXT NOT NULL DEFAULT '',
    branch_name TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    district TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_broker_offices_name ON broker_offices(branch_name);

CREATE TABLE IF NOT EXISTS broker_branch_trades (
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    window_days INTEGER NOT NULL DEFAULT 1,
    side TEXT NOT NULL,
    branch_id TEXT NOT NULL DEFAULT '',
    branch_name TEXT NOT NULL,
    buy_shares INTEGER NOT NULL DEFAULT 0,
    sell_shares INTEGER NOT NULL DEFAULT 0,
    net_shares INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'broker_web',
    PRIMARY KEY (symbol, trade_date, window_days, side, branch_name)
);
CREATE INDEX IF NOT EXISTS idx_broker_trades_sym_date ON broker_branch_trades(symbol, trade_date);
CREATE INDEX IF NOT EXISTS idx_broker_trades_sym_branch ON broker_branch_trades(symbol, branch_name, trade_date);

CREATE TABLE IF NOT EXISTS broker_behavior_cache (
    symbol TEXT NOT NULL,
    branch_name TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    sample_days INTEGER NOT NULL DEFAULT 0,
    buy_events INTEGER NOT NULL DEFAULT 0,
    next_day_flips INTEGER NOT NULL DEFAULT 0,
    flip_rate REAL NOT NULL DEFAULT 0.0,
    buy_purity REAL NOT NULL DEFAULT 0.0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (symbol, branch_name, as_of_date)
);
"""


class RadarDatabase:
    """Thread-friendly SQLite wrapper for TW-Stock-Radar."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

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

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            # Non-destructive schema migration for existing SQLite databases
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(paper_trades)").fetchall()
            }
            if "bucket" not in cols:
                conn.execute(
                    "ALTER TABLE paper_trades ADD COLUMN bucket TEXT NOT NULL DEFAULT 'momentum'"
                )
            p_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(paper_pending_orders)").fetchall()
            }
            if "bucket" not in p_cols:
                conn.execute(
                    "ALTER TABLE paper_pending_orders ADD COLUMN bucket TEXT NOT NULL DEFAULT 'momentum'"
                )
            s_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(stocks)").fetchall()
            }
            if "industry_code" not in s_cols:
                conn.execute(
                    "ALTER TABLE stocks ADD COLUMN industry_code TEXT NOT NULL DEFAULT ''"
                )
            if "industry_name" not in s_cols:
                conn.execute(
                    "ALTER TABLE stocks ADD COLUMN industry_name TEXT NOT NULL DEFAULT ''"
                )
            if "is_electronics" not in s_cols:
                conn.execute(
                    "ALTER TABLE stocks ADD COLUMN is_electronics INTEGER NOT NULL DEFAULT 0"
                )
            if "company_address" not in s_cols:
                conn.execute(
                    "ALTER TABLE stocks ADD COLUMN company_address TEXT NOT NULL DEFAULT ''"
                )
            if "company_city" not in s_cols:
                conn.execute(
                    "ALTER TABLE stocks ADD COLUMN company_city TEXT NOT NULL DEFAULT ''"
                )
            if "company_district" not in s_cols:
                conn.execute(
                    "ALTER TABLE stocks ADD COLUMN company_district TEXT NOT NULL DEFAULT ''"
                )

    # ------------------------------------------------------------------
    # Stocks & Market Data Upserts
    # ------------------------------------------------------------------
    def upsert_stocks(self, rows: Iterable[Tuple[str, str, str, int, int, str]]) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO stocks (symbol, name, market, short_sell_banned, borrow_suspended, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    name=excluded.name,
                    market=excluded.market,
                    short_sell_banned=excluded.short_sell_banned,
                    borrow_suspended=excluded.borrow_suspended,
                    updated_at=excluded.updated_at
                """,
                rows_list,
            )
        return len(rows_list)

    def upsert_daily_prices(
        self,
        rows: Iterable[Tuple[str, str, float, float, float, float, int, float, float, int]],
    ) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO daily_prices (
                    symbol, trade_date, open, high, low, close, volume, turnover, change_pct, day_trade_volume
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, trade_date) DO UPDATE SET
                    open=excluded.open,
                    high=excluded.high,
                    low=excluded.low,
                    close=excluded.close,
                    volume=excluded.volume,
                    turnover=excluded.turnover,
                    change_pct=excluded.change_pct,
                    day_trade_volume=excluded.day_trade_volume
                """,
                rows_list,
            )
        return len(rows_list)

    def upsert_institutional(self, rows: Iterable[Tuple[str, str, int, int, int]]) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO institutional_trades (symbol, trade_date, foreign_net, trust_net, dealer_net)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(symbol, trade_date) DO UPDATE SET
                    foreign_net=excluded.foreign_net,
                    trust_net=excluded.trust_net,
                    dealer_net=excluded.dealer_net
                """,
                rows_list,
            )
        return len(rows_list)

    def upsert_margin(
        self, rows: Iterable[Tuple[str, str, int, int, float, int, int]]
    ) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO margin_trades (
                    symbol, trade_date, margin_balance, short_balance, short_margin_ratio,
                    short_sell_banned, borrow_suspended
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, trade_date) DO UPDATE SET
                    margin_balance=excluded.margin_balance,
                    short_balance=excluded.short_balance,
                    short_margin_ratio=excluded.short_margin_ratio,
                    short_sell_banned=excluded.short_sell_banned,
                    borrow_suspended=excluded.borrow_suspended
                """,
                rows_list,
            )
        return len(rows_list)

    def upsert_market_index(
        self, rows: Iterable[Tuple[str, str, float, float, float, float, float]]
    ) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO market_index (index_code, trade_date, open, high, low, close, volume)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(index_code, trade_date) DO UPDATE SET
                    open=excluded.open,
                    high=excluded.high,
                    low=excluded.low,
                    close=excluded.close,
                    volume=excluded.volume
                """,
                rows_list,
            )
        return len(rows_list)

    def upsert_macro_series(self, rows: Iterable[Tuple[str, str, float]]) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO macro_series (series_code, trade_date, close)
                VALUES (?, ?, ?)
                ON CONFLICT(series_code, trade_date) DO UPDATE SET
                    close=excluded.close
                """,
                rows_list,
            )
        return len(rows_list)

    def get_macro_series_df(self, series_codes: Optional[List[str]] = None) -> pd.DataFrame:
        with self.connect() as conn:
            if series_codes:
                placeholders = ",".join("?" for _ in series_codes)
                return pd.read_sql_query(
                    f"""
                    SELECT series_code, trade_date, close
                    FROM macro_series
                    WHERE series_code IN ({placeholders})
                    ORDER BY trade_date ASC
                    """,
                    conn,
                    params=series_codes,
                )
            return pd.read_sql_query(
                "SELECT series_code, trade_date, close FROM macro_series ORDER BY trade_date ASC",
                conn,
            )

    # ------------------------------------------------------------------
    # Checkpoints (Breakpoint Resume)
    # ------------------------------------------------------------------
    def get_sync_checkpoint(self, task_key: str, symbol: str) -> Optional[str]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT last_synced_date FROM sync_checkpoints WHERE task_key=? AND symbol=?",
                (task_key, symbol),
            ).fetchone()
            return str(row["last_synced_date"]) if row else None

    def set_sync_checkpoint(
        self, task_key: str, symbol: str, last_synced_date: str, source: str, updated_at: str
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO sync_checkpoints (task_key, symbol, last_synced_date, source, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(task_key, symbol) DO UPDATE SET
                    last_synced_date=excluded.last_synced_date,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (task_key, symbol, last_synced_date, source, updated_at),
            )

    def get_checkpoint(self, task_key: str, symbol: str) -> Optional[str]:
        """Convenience alias for `get_sync_checkpoint`."""
        return self.get_sync_checkpoint(task_key, symbol)

    def set_checkpoint(
        self,
        task_key: str,
        symbol: str,
        last_synced_date: str,
        source: str = "system",
        updated_at: Optional[str] = None,
    ) -> None:
        """Convenience alias for `set_sync_checkpoint` with automatic timestamp."""
        ts = updated_at or dt.datetime.now().isoformat(timespec="seconds")
        self.set_sync_checkpoint(task_key, symbol, last_synced_date, source, ts)

    def get_existing_dates(self, symbol: str) -> set[str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT trade_date FROM daily_prices WHERE symbol=?",
                (symbol,),
            ).fetchall()
            return {str(r["trade_date"]) for r in rows}

    # ------------------------------------------------------------------
    # Analytical Queries
    # ------------------------------------------------------------------
    def get_all_stocks(self) -> Dict[str, Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM stocks").fetchall()
            return {str(r["symbol"]): dict(r) for r in rows}

    def get_liquid_stocks(
        self, min_turnover_twd: float = 15_000_000.0, limit: int = 500
    ) -> List[Tuple[str, str]]:
        """Return (symbol, market) pairs sorted by latest daily turnover descending."""
        latest = self.get_latest_trade_date()
        with self.connect() as conn:
            if latest:
                rows = conn.execute(
                    """
                    SELECT p.symbol, COALESCE(s.market, 'TWSE') AS market
                    FROM daily_prices p
                    LEFT JOIN stocks s ON p.symbol = s.symbol
                    WHERE p.trade_date = ? AND p.turnover >= ?
                    ORDER BY p.turnover DESC
                    LIMIT ?
                    """,
                    (latest, min_turnover_twd, limit),
                ).fetchall()
                if rows:
                    return [(str(r["symbol"]), str(r["market"])) for r in rows]
            rows = conn.execute(
                "SELECT symbol, market FROM stocks ORDER BY symbol ASC LIMIT ?",
                (limit,),
            ).fetchall()
            return [(str(r["symbol"]), str(r["market"])) for r in rows]

    def get_history_coverage_stats(self) -> Dict[str, int]:
        """Return diagnostic counts showing how many stocks have >=25 days of K-line history."""
        with self.connect() as conn:
            total_dates = conn.execute(
                "SELECT COUNT(DISTINCT trade_date) AS c FROM daily_prices"
            ).fetchone()["c"]
            ready_symbols = conn.execute(
                """
                SELECT COUNT(*) AS c FROM (
                    SELECT symbol FROM daily_prices GROUP BY symbol HAVING COUNT(*) >= 25
                )
                """
            ).fetchone()["c"]
            taiex_days = conn.execute(
                "SELECT COUNT(*) AS c FROM market_index WHERE index_code='TAIEX'"
            ).fetchone()["c"]
        return {
            "trade_dates_count": int(total_dates or 0),
            "ready_symbols_count": int(ready_symbols or 0),
            "taiex_days": int(taiex_days or 0),
        }

    def get_latest_trade_date(self) -> Optional[str]:
        with self.connect() as conn:
            row = conn.execute("SELECT MAX(trade_date) AS max_date FROM daily_prices").fetchone()
            return str(row["max_date"]) if row and row["max_date"] else None

    def get_trade_dates(self, limit: Optional[int] = None) -> List[str]:
        sql = "SELECT DISTINCT trade_date FROM daily_prices ORDER BY trade_date ASC"
        with self.connect() as conn:
            rows = conn.execute(sql).fetchall()
        dates = [str(r["trade_date"]) for r in rows]
        return dates[-limit:] if limit else dates

    def get_market_index_df(self, index_code: str = "TAIEX", limit: int = 250) -> pd.DataFrame:
        with self.connect() as conn:
            df = pd.read_sql_query(
                """
                SELECT trade_date, open, high, low, close, volume
                FROM market_index
                WHERE index_code = ?
                ORDER BY trade_date DESC
                LIMIT ?
                """,
                conn,
                params=(index_code, limit),
            )
        if df.empty:
            return df
        return df.sort_values("trade_date").reset_index(drop=True)

    def get_symbol_history_df(
        self, symbol: str, end_date: Optional[str] = None, limit: int = 180
    ) -> pd.DataFrame:
        params: List[Any] = [symbol]
        date_clause = ""
        if end_date:
            date_clause = "AND p.trade_date <= ?"
            params.append(end_date)
        params.append(limit)
        sql = f"""
            SELECT
                p.symbol,
                p.trade_date,
                p.open,
                p.high,
                p.low,
                p.close,
                p.volume,
                p.turnover,
                p.change_pct,
                p.day_trade_volume,
                COALESCE(i.foreign_net, 0) AS foreign_net,
                COALESCE(i.trust_net, 0) AS trust_net,
                COALESCE(i.dealer_net, 0) AS dealer_net,
                COALESCE(m.margin_balance, 0) AS margin_balance,
                COALESCE(m.short_balance, 0) AS short_balance,
                COALESCE(m.short_margin_ratio, 0.0) AS short_margin_ratio,
                COALESCE(m.short_sell_banned, 0) AS short_sell_banned,
                COALESCE(m.borrow_suspended, 0) AS borrow_suspended
            FROM daily_prices p
            LEFT JOIN institutional_trades i
                ON p.symbol = i.symbol AND p.trade_date = i.trade_date
            LEFT JOIN margin_trades m
                ON p.symbol = m.symbol AND p.trade_date = m.trade_date
            WHERE p.symbol = ? {date_clause}
            ORDER BY p.trade_date DESC
            LIMIT ?
        """
        with self.connect() as conn:
            df = pd.read_sql_query(sql, conn, params=params)
        if df.empty:
            return df
        return df.sort_values("trade_date").reset_index(drop=True)

    def get_price_bar(self, symbol: str, trade_date: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM daily_prices WHERE symbol=? AND trade_date=?",
                (symbol, trade_date),
            ).fetchone()
            return dict(row) if row else None

    def get_prev_close(self, symbol: str, trade_date: str) -> Optional[float]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT close FROM daily_prices
                WHERE symbol=? AND trade_date < ?
                ORDER BY trade_date DESC
                LIMIT 1
                """,
                (symbol, trade_date),
            ).fetchone()
            return float(row["close"]) if row else None

    def get_all_prices_for_backtest(self, start_date: Optional[str] = None) -> pd.DataFrame:
        params: List[Any] = []
        where_clause = ""
        if start_date:
            where_clause = "WHERE p.trade_date >= ?"
            params.append(start_date)
        sql = f"""
            SELECT
                p.symbol,
                COALESCE(s.name, p.symbol) AS name,
                p.trade_date,
                p.open,
                p.high,
                p.low,
                p.close,
                p.volume,
                p.turnover,
                p.change_pct,
                p.day_trade_volume,
                COALESCE(i.foreign_net, 0) AS foreign_net,
                COALESCE(i.trust_net, 0) AS trust_net,
                COALESCE(i.dealer_net, 0) AS dealer_net,
                COALESCE(m.short_margin_ratio, 0.0) AS short_margin_ratio,
                COALESCE(m.short_sell_banned, 0) AS short_sell_banned,
                COALESCE(m.borrow_suspended, 0) AS borrow_suspended
            FROM daily_prices p
            LEFT JOIN stocks s ON p.symbol = s.symbol
            LEFT JOIN institutional_trades i
                ON p.symbol = i.symbol AND p.trade_date = i.trade_date
            LEFT JOIN margin_trades m
                ON p.symbol = m.symbol AND p.trade_date = m.trade_date
            {where_clause}
            ORDER BY p.symbol, p.trade_date
        """
        with self.connect() as conn:
            return pd.read_sql_query(sql, conn, params=params)

    # ------------------------------------------------------------------
    # TDCC Weekly Shareholder Distribution Helpers (Free Official Open Data)
    # ------------------------------------------------------------------
    def upsert_tdcc_holdings(self, rows: List[Tuple[str, str, float, float, int, int]]) -> int:
        if not rows:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO tdcc_holdings (
                    symbol, data_date, pct_400_plus, pct_1000_plus, holders_400_plus, total_holders
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, data_date) DO UPDATE SET
                    pct_400_plus=excluded.pct_400_plus,
                    pct_1000_plus=excluded.pct_1000_plus,
                    holders_400_plus=excluded.holders_400_plus,
                    total_holders=excluded.total_holders
                """,
                rows,
            )
        return len(rows)

    def get_latest_tdcc_date(self) -> Optional[str]:
        with self.connect() as conn:
            row = conn.execute("SELECT MAX(data_date) AS d FROM tdcc_holdings").fetchone()
            return str(row["d"]) if row and row["d"] else None

    def get_tdcc_summary(self, symbol: str, as_of_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Return latest weekly TDCC 400+/1000+ lot concentration & WoW delta if >= 2 weeks stored."""
        with self.connect() as conn:
            if as_of_date:
                rows = conn.execute(
                    """
                    SELECT data_date, pct_400_plus, pct_1000_plus, holders_400_plus, total_holders
                    FROM tdcc_holdings
                    WHERE symbol=? AND data_date <= ?
                    ORDER BY data_date DESC
                    LIMIT 2
                    """,
                    (symbol, as_of_date),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT data_date, pct_400_plus, pct_1000_plus, holders_400_plus, total_holders
                    FROM tdcc_holdings
                    WHERE symbol=?
                    ORDER BY data_date DESC
                    LIMIT 2
                    """,
                    (symbol,),
                ).fetchall()

        if not rows:
            return None

        cur = rows[0]
        prev = rows[1] if len(rows) >= 2 else None
        pct_400 = round(float(cur["pct_400_plus"]), 2)
        pct_1000 = round(float(cur["pct_1000_plus"]), 2)
        delta_400 = round(pct_400 - float(prev["pct_400_plus"]), 2) if prev else None
        delta_1000 = round(pct_1000 - float(prev["pct_1000_plus"]), 2) if prev else None

        return {
            "data_date": str(cur["data_date"]),
            "prev_date": str(prev["data_date"]) if prev else None,
            "pct_400_plus": pct_400,
            "pct_1000_plus": pct_1000,
            "delta_400_plus_pct": delta_400,
            "delta_1000_plus_pct": delta_1000,
            "holders_400_plus": int(cur["holders_400_plus"]),
            "total_holders": int(cur["total_holders"]),
        }

    # ------------------------------------------------------------------
    # Industry Classification & Market-Wide Flows Helpers
    # ------------------------------------------------------------------
    def update_stock_industries(self, rows: List[Tuple[str, str, int, str]]) -> int:
        """Update (industry_code, industry_name, is_electronics, symbol) on stocks table."""
        if not rows:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                UPDATE stocks
                SET industry_code=?, industry_name=?, is_electronics=?
                WHERE symbol=?
                """,
                rows,
            )
        return len(rows)

    def update_stock_addresses(self, rows: List[Tuple[str, str, str, str]]) -> int:
        """Update (company_address, company_city, company_district, symbol) on stocks table."""
        if not rows:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                UPDATE stocks
                SET company_address=?, company_city=?, company_district=?
                WHERE symbol=?
                """,
                rows,
            )
        return len(rows)

    def get_stock_location(self, symbol: str) -> Dict[str, str]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT company_address, company_city, company_district FROM stocks WHERE symbol=?",
                (symbol,),
            ).fetchone()
            if not row:
                return {"address": "", "city": "", "district": ""}
            return {
                "address": str(row["company_address"] or ""),
                "city": str(row["company_city"] or ""),
                "district": str(row["company_district"] or ""),
            }

    def get_period_volume(self, symbol: str, end_date: str, trading_days: int) -> int:
        """Return summed share volume for `symbol` over the latest `trading_days` ending on `end_date`."""
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(volume), 0) AS total_vol FROM (
                    SELECT volume FROM daily_prices
                    WHERE symbol=? AND trade_date <= ?
                    ORDER BY trade_date DESC
                    LIMIT ?
                )
                """,
                (symbol, end_date, max(1, int(trading_days))),
            ).fetchone()
            return int(row["total_vol"] or 0) if row else 0

    def get_recent_trade_dates_before(self, end_date: str, limit: int = 30) -> List[str]:
        """Return trading dates <= end_date in ascending order."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT trade_date FROM daily_prices
                WHERE trade_date <= ?
                ORDER BY trade_date DESC
                LIMIT ?
                """,
                (end_date, max(1, int(limit))),
            ).fetchall()
        dates = [str(r["trade_date"]) for r in rows]
        dates.reverse()
        return dates

    # ------------------------------------------------------------------
    # Broker Offices (Geo Matching) & Broker Branch Trades Cache
    # ------------------------------------------------------------------
    def upsert_broker_offices(
        self, rows: Iterable[Tuple[str, str, str, str, str, str, str]]
    ) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO broker_offices (
                    branch_key, branch_id, branch_name, address, city, district, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(branch_key) DO UPDATE SET
                    branch_id=excluded.branch_id,
                    branch_name=excluded.branch_name,
                    address=excluded.address,
                    city=excluded.city,
                    district=excluded.district,
                    updated_at=excluded.updated_at
                """,
                rows_list,
            )
        return len(rows_list)

    def get_broker_offices_count(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM broker_offices").fetchone()
            return int(row["c"] or 0) if row else 0

    def get_broker_offices_map(self) -> Dict[str, Dict[str, str]]:
        """Return lookup keyed by normalized branch_name AND branch_id."""
        out: Dict[str, Dict[str, str]] = {}
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT branch_id, branch_name, address, city, district FROM broker_offices"
            ).fetchall()
        for r in rows:
            info = {
                "branch_id": str(r["branch_id"] or ""),
                "branch_name": str(r["branch_name"] or ""),
                "address": str(r["address"] or ""),
                "city": str(r["city"] or ""),
                "district": str(r["district"] or ""),
            }
            bn = info["branch_name"].strip()
            bid = info["branch_id"].strip()
            if bn:
                out[bn] = info
                out[bn.replace("-", "").replace(" ", "")] = info
            if bid:
                out[bid] = info
        return out

    def upsert_broker_branch_trades(
        self,
        rows: Iterable[Tuple[str, str, int, str, str, str, int, int, int, str]],
    ) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO broker_branch_trades (
                    symbol, trade_date, window_days, side, branch_id, branch_name,
                    buy_shares, sell_shares, net_shares, source
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, trade_date, window_days, side, branch_name) DO UPDATE SET
                    branch_id=excluded.branch_id,
                    buy_shares=excluded.buy_shares,
                    sell_shares=excluded.sell_shares,
                    net_shares=excluded.net_shares,
                    source=excluded.source
                """,
                rows_list,
            )
        return len(rows_list)

    def get_recent_daily_branch_history(
        self, symbol: str, branch_name: str, end_date: str, limit: int = 60
    ) -> List[Dict[str, Any]]:
        """Read locally accumulated 1D broker branch rows for behavior calculation."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT trade_date, buy_shares, sell_shares, net_shares
                FROM broker_branch_trades
                WHERE symbol=? AND branch_name=? AND window_days=1 AND trade_date <= ?
                ORDER BY trade_date DESC
                LIMIT ?
                """,
                (symbol, branch_name, end_date, max(1, int(limit))),
            ).fetchall()
        res = [dict(r) for r in rows]
        res.reverse()
        return res

    def get_branch_behavior_cache(
        self, symbol: str, branch_name: str, as_of_date: str, max_age_days: int = 5
    ) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT as_of_date, sample_days, buy_events, next_day_flips, flip_rate, buy_purity
                FROM broker_behavior_cache
                WHERE symbol=? AND branch_name=? AND as_of_date <= ?
                ORDER BY as_of_date DESC
                LIMIT 1
                """,
                (symbol, branch_name, as_of_date),
            ).fetchone()
        if not row:
            return None
        try:
            d_cached = dt.date.fromisoformat(str(row["as_of_date"]))
            d_now = dt.date.fromisoformat(as_of_date)
            if (d_now - d_cached).days > max_age_days:
                return None
        except ValueError:
            return None
        return dict(row)

    def upsert_branch_behavior_cache(
        self,
        symbol: str,
        branch_name: str,
        as_of_date: str,
        sample_days: int,
        buy_events: int,
        next_day_flips: int,
        flip_rate: float,
        buy_purity: float,
    ) -> None:
        now_ts = dt.datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO broker_behavior_cache (
                    symbol, branch_name, as_of_date, sample_days, buy_events,
                    next_day_flips, flip_rate, buy_purity, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, branch_name, as_of_date) DO UPDATE SET
                    sample_days=excluded.sample_days,
                    buy_events=excluded.buy_events,
                    next_day_flips=excluded.next_day_flips,
                    flip_rate=excluded.flip_rate,
                    buy_purity=excluded.buy_purity,
                    updated_at=excluded.updated_at
                """,
                (
                    symbol,
                    branch_name,
                    as_of_date,
                    int(sample_days),
                    int(buy_events),
                    int(next_day_flips),
                    round(float(flip_rate), 4),
                    round(float(buy_purity), 4),
                    now_ts,
                ),
            )

    def upsert_market_daily_flows(
        self, rows: List[Tuple[str, float, float, float]]
    ) -> int:
        if not rows:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO market_daily_flows (
                    trade_date, foreign_net_twd, market_turnover_twd, margin_balance_twd
                )
                VALUES (?, ?, ?, ?)
                ON CONFLICT(trade_date) DO UPDATE SET
                    foreign_net_twd=excluded.foreign_net_twd,
                    market_turnover_twd=excluded.market_turnover_twd,
                    margin_balance_twd=excluded.margin_balance_twd
                """,
                rows,
            )
        return len(rows)

    def get_existing_flow_dates(self) -> set[str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT trade_date FROM market_daily_flows").fetchall()
            return {str(r["trade_date"]) for r in rows}

    def get_market_daily_flows_df(self, end_date: Optional[str] = None) -> pd.DataFrame:
        sql = "SELECT * FROM market_daily_flows"
        params: List[Any] = []
        if end_date:
            sql += " WHERE trade_date <= ?"
            params.append(end_date)
        sql += " ORDER BY trade_date ASC"
        with self.connect() as conn:
            return pd.read_sql_query(sql, conn, params=params)

    def get_total_turnover_for_date(self, trade_date: str) -> float:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(turnover), 0.0) AS t FROM daily_prices WHERE trade_date=?",
                (trade_date,),
            ).fetchone()
            return float(row["t"]) if row and row["t"] is not None else 0.0

    def get_paper_account_history(self, limit: int = 90) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM paper_account ORDER BY trade_date DESC LIMIT ?
                ) ORDER BY trade_date ASC
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_closed_trades_between(self, start_date: str, end_date: str) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM paper_trades
                WHERE status='CLOSED' AND exit_date >= ? AND exit_date <= ?
                ORDER BY exit_date ASC, trade_id ASC
                """,
                (start_date, end_date),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Ex-Dividend / Ex-Rights Idempotent Adjustment Helpers
    # ------------------------------------------------------------------
    def has_ex_dividend_applied(self, symbol: str, ex_date: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM ex_dividend_events WHERE symbol=? AND ex_date=?",
                (symbol, ex_date),
            ).fetchone()
            return row is not None

    def apply_ex_dividend_adjustment(
        self,
        symbol: str,
        ex_date: str,
        prev_close: float,
        ref_price: float,
        event_type: str,
        applied_at: str,
    ) -> Dict[str, Any]:
        """Idempotently backward-adjust historical OHLC (`trade_date < ex_date`) AND open paper positions
        by `adj_factor = ref_price / prev_close` so neither backtests nor stop-loss defenses distort on ex-date.
        """
        if prev_close <= 0 or ref_price <= 0:
            return {"applied": False}
        adj_factor = ref_price / prev_close
        # Sanity guard: ignore degenerate/extreme malformed factors
        if not (0.20 <= adj_factor <= 0.9995):
            return {"applied": False}

        with self.connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM ex_dividend_events WHERE symbol=? AND ex_date=?",
                (symbol, ex_date),
            ).fetchone()
            if exists:
                return {"applied": False}

            # 1. Record event first (guarantees idempotency)
            conn.execute(
                """
                INSERT INTO ex_dividend_events (
                    symbol, ex_date, prev_close, ref_price, adj_factor, event_type, applied_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    ex_date,
                    round(prev_close, 4),
                    round(ref_price, 4),
                    round(adj_factor, 6),
                    event_type,
                    applied_at,
                ),
            )

            # 2. Backward-adjust historical daily_prices prior to ex_date
            cur_p = conn.execute(
                """
                UPDATE daily_prices
                SET open = ROUND(open * ?, 2),
                    high = ROUND(high * ?, 2),
                    low = ROUND(low * ?, 2),
                    close = ROUND(close * ?, 2)
                WHERE symbol = ? AND trade_date < ?
                """,
                (adj_factor, adj_factor, adj_factor, adj_factor, symbol, ex_date),
            )

            # 3. Adjust any OPEN paper_trades entered before ex_date (preserves total value & prevents false stop-out)
            open_rows = conn.execute(
                """
                SELECT trade_id, entry_price, shares, stop_loss_price, take_profit_price, entry_reason
                FROM paper_trades
                WHERE symbol = ? AND status = 'OPEN' AND entry_date < ?
                """,
                (symbol, ex_date),
            ).fetchall()

            adjusted_trades = 0
            for tr in open_rows:
                new_entry = round(float(tr["entry_price"]) * adj_factor, 2)
                new_stop = round(float(tr["stop_loss_price"]) * adj_factor, 2)
                new_tp = round(float(tr["take_profit_price"]) * adj_factor, 2)
                new_shares = max(1, int(round(int(tr["shares"]) / adj_factor)))
                note = f"（已依 {ex_date} 除權息係數 {adj_factor:.4f} 自動還原進場與防守價）"
                reason = str(tr["entry_reason"])
                if note not in reason:
                    reason = reason + note
                conn.execute(
                    """
                    UPDATE paper_trades
                    SET entry_price = ?, shares = ?, stop_loss_price = ?, take_profit_price = ?, entry_reason = ?
                    WHERE trade_id = ?
                    """,
                    (new_entry, new_shares, new_stop, new_tp, reason, int(tr["trade_id"])),
                )
                adjusted_trades += 1

            return {
                "applied": True,
                "prices_updated": cur_p.rowcount,
                "trades_adjusted": adjusted_trades,
                "adj_factor": round(adj_factor, 6),
            }

    # ------------------------------------------------------------------
    # Fine-Grained Sub-Industry / Concept Themes (ic.tpex.org.tw + MoneyDJ)
    # ------------------------------------------------------------------
    def replace_themes_for_source(
        self, source: str, rows: List[Tuple[str, str, str, str]]
    ) -> int:
        """Atomically replace all theme mappings for a given source (only when rows is non-empty)."""
        if not rows:
            return 0
        with self.connect() as conn:
            conn.execute("DELETE FROM stock_themes WHERE source=?", (source,))
            conn.executemany(
                """
                INSERT OR REPLACE INTO stock_themes (theme_name, symbol, source, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def get_all_themes_map(self) -> Dict[str, List[str]]:
        """Return {theme_name: [symbol1, symbol2, ...]} merged across all synced theme sources."""
        out: Dict[str, List[str]] = {}
        seen: Dict[str, set[str]] = {}
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT theme_name, symbol FROM stock_themes ORDER BY theme_name, symbol"
            ).fetchall()
        for r in rows:
            tn = str(r["theme_name"]).strip()
            sym = str(r["symbol"]).strip()
            if not tn or not sym:
                continue
            s = seen.setdefault(tn, set())
            if sym not in s:
                s.add(sym)
                out.setdefault(tn, []).append(sym)
        return out

    def get_themes_stats(self) -> Dict[str, int]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(DISTINCT theme_name) AS tc, COUNT(*) AS mc FROM stock_themes"
            ).fetchone()
            return {
                "theme_count": int(row["tc"] or 0) if row else 0,
                "mapping_count": int(row["mc"] or 0) if row else 0,
            }

    # ------------------------------------------------------------------
    # Paper Portfolio Helpers
    # ------------------------------------------------------------------
    def clear_paper_ledger(self) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM paper_account")
            conn.execute("DELETE FROM paper_trades")
            conn.execute("DELETE FROM paper_pending_orders")
            conn.execute("DELETE FROM paper_skipped_logs")
