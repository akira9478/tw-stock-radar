"""SQLite bridge for Paul:
1. RadarReadOnlyDB: STRICTLY read-only connection (`mode=ro`) to `../output/tw_stock_radar.db` (zero mutation).
2. PaulLocalDB: Dedicated `paul/output/paul.db` storing only Paul-specific tables:
   - `tw_monthly_revenue` (free official TWSE/TPEx monthly YoY vs cumulative YoY)
   - `otc_index` (Taipei Exchange TPEx OTC index daily OHLCV)
   - `tw_turnover_rank_history` (tracks consecutive days in TW Turnover Top 20)
   - `us_daily_prices` (US core theme universe daily OHLCV)
   - `paul_checkpoints` (sync timestamps)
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

    def exists(self) -> bool:
        return self.db_path.is_file()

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

    def get_recent_trade_dates(self, end_date: str, limit: int = 30) -> List[str]:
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
        out = [str(r["trade_date"]) for r in rows]
        out.reverse()
        return out

    def get_all_stocks(self) -> Dict[str, Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM stocks").fetchall()
        return {str(r["symbol"]): dict(r) for r in rows}

    def get_taiex_df(self, end_date: Optional[str] = None, limit: int = 300) -> pd.DataFrame:
        with self.connect() as conn:
            if end_date:
                df = pd.read_sql_query(
                    """
                    SELECT trade_date, open, high, low, close, volume
                    FROM market_index
                    WHERE index_code='TAIEX' AND trade_date <= ?
                    ORDER BY trade_date DESC LIMIT ?
                    """,
                    conn,
                    params=(end_date, limit),
                )
            else:
                df = pd.read_sql_query(
                    """
                    SELECT trade_date, open, high, low, close, volume
                    FROM market_index
                    WHERE index_code='TAIEX'
                    ORDER BY trade_date DESC LIMIT ?
                    """,
                    conn,
                    params=(limit,),
                )
        return df.sort_values("trade_date").reset_index(drop=True) if not df.empty else df

    def get_day_snapshot(self, trade_date: str) -> pd.DataFrame:
        """All stocks' OHLCV + turnover + change_pct + institutional flows on `trade_date`."""
        with self.connect() as conn:
            df = pd.read_sql_query(
                """
                SELECT
                    p.symbol,
                    COALESCE(s.name, p.symbol) AS name,
                    COALESCE(s.market, 'TWSE') AS market,
                    COALESCE(s.industry_name, '') AS industry_name,
                    p.trade_date, p.open, p.high, p.low, p.close, p.volume, p.turnover, p.change_pct,
                    COALESCE(i.foreign_net, 0) AS foreign_net,
                    COALESCE(i.trust_net, 0) AS trust_net,
                    COALESCE(i.dealer_net, 0) AS dealer_net
                FROM daily_prices p
                LEFT JOIN stocks s ON p.symbol = s.symbol
                LEFT JOIN institutional_trades i ON p.symbol = i.symbol AND p.trade_date = i.trade_date
                WHERE p.trade_date = ?
                """,
                conn,
                params=(trade_date,),
            )
        return df

    def get_inst_value_top(
        self, dates: List[str], limit: int = 10
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Compute top net-buy TWD value for Foreign & Investment Trust over `dates`."""
        if not dates:
            return {"foreign": [], "trust": []}
        placeholders = ",".join("?" for _ in dates)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    i.symbol,
                    COALESCE(s.name, i.symbol) AS name,
                    COALESCE(s.industry_name, '') AS industry_name,
                    SUM(i.foreign_net * p.close) AS foreign_val,
                    SUM(i.trust_net * p.close) AS trust_val,
                    SUM(i.foreign_net) AS foreign_shares,
                    SUM(i.trust_net) AS trust_shares
                FROM institutional_trades i
                JOIN daily_prices p ON i.symbol = p.symbol AND i.trade_date = p.trade_date
                LEFT JOIN stocks s ON i.symbol = s.symbol
                WHERE i.trade_date IN ({placeholders})
                GROUP BY i.symbol
                """,
                dates,
            ).fetchall()

        all_items = [dict(r) for r in rows]
        top_f = sorted(
            [x for x in all_items if float(x["foreign_val"] or 0) > 0],
            key=lambda x: float(x["foreign_val"]),
            reverse=True,
        )[:limit]
        top_t = sorted(
            [x for x in all_items if float(x["trust_val"] or 0) > 0],
            key=lambda x: float(x["trust_val"]),
            reverse=True,
        )[:limit]
        return {
            "foreign": [
                {
                    "symbol": str(x["symbol"]),
                    "name": str(x["name"]),
                    "industry_name": str(x["industry_name"]),
                    "value_twd": round(float(x["foreign_val"]), 0),
                    "net_lots": int(round(float(x["foreign_shares"]) / 1000.0)),
                }
                for x in top_f
            ],
            "trust": [
                {
                    "symbol": str(x["symbol"]),
                    "name": str(x["name"]),
                    "industry_name": str(x["industry_name"]),
                    "value_twd": round(float(x["trust_val"]), 0),
                    "net_lots": int(round(float(x["trust_shares"]) / 1000.0)),
                }
                for x in top_t
            ],
        }

    def get_symbol_history_df(
        self, symbol: str, end_date: str, limit: int = 800
    ) -> pd.DataFrame:
        with self.connect() as conn:
            df = pd.read_sql_query(
                """
                SELECT trade_date, open, high, low, close, volume, turnover, change_pct
                FROM daily_prices
                WHERE symbol = ? AND trade_date <= ?
                ORDER BY trade_date DESC
                LIMIT ?
                """,
                conn,
                params=(symbol, end_date, limit),
            )
        return df.sort_values("trade_date").reset_index(drop=True) if not df.empty else df

    def get_themes_by_symbol(self) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        try:
            with self.connect() as conn:
                rows = conn.execute(
                    "SELECT symbol, theme_name FROM stock_themes ORDER BY symbol, theme_name"
                ).fetchall()
            for r in rows:
                sym = str(r["symbol"]).strip()
                tn = str(r["theme_name"]).strip()
                if sym and tn:
                    lst = out.setdefault(sym, [])
                    if tn not in lst:
                        lst.append(tn)
        except sqlite3.OperationalError:
            pass
        return out

    def get_broker_5d_concentration(
        self, symbol: str, trade_date: str, vol_5d_shares: int
    ) -> Optional[float]:
        """Read 5D broker concentration from tw_stock_radar.db's `broker_branch_trades` if available."""
        if vol_5d_shares <= 0:
            return None
        try:
            with self.connect() as conn:
                rows = conn.execute(
                    """
                    SELECT side, SUM(net_shares) AS s_net
                    FROM broker_branch_trades
                    WHERE symbol=? AND trade_date=? AND window_days=5
                    GROUP BY side
                    """,
                    (symbol, trade_date),
                ).fetchall()
            if not rows:
                return None
            buy_s = 0
            sell_s = 0
            for r in rows:
                if str(r["side"]).upper() == "BUY":
                    buy_s = max(0, int(r["s_net"] or 0))
                elif str(r["side"]).upper() == "SELL":
                    sell_s = abs(int(r["s_net"] or 0))
            if buy_s == 0 and sell_s == 0:
                return None
            return round(max(-0.95, min(0.95, (buy_s - sell_s) / float(vol_5d_shares))), 4)
        except sqlite3.OperationalError:
            return None

    def get_prev_day_limit_up_open_stats(self, trade_date: str) -> Dict[str, Any]:
        """Count stocks that hit intraday limit-up (+9.3%+) but closed significantly lower (open-board warning)
        plus overall percentage of stocks closing down on `trade_date`.
        """
        with self.connect() as conn:
            prev_row = conn.execute(
                "SELECT MAX(trade_date) AS pd FROM daily_prices WHERE trade_date < ?",
                (trade_date,),
            ).fetchone()
            if not prev_row or not prev_row["pd"]:
                return {"open_board_count": 0, "limit_up_locked_count": 0, "down_ratio": 0.0, "total": 0}
            prev_date = str(prev_row["pd"])
            rows = conn.execute(
                """
                SELECT p.close, p.high, p.change_pct, prev.close AS prev_close
                FROM daily_prices p
                JOIN daily_prices prev ON p.symbol = prev.symbol AND prev.trade_date = ?
                WHERE p.trade_date = ? AND p.turnover >= 10000000 AND prev.close > 0
                """,
                (prev_date, trade_date),
            ).fetchall()

        total = len(rows)
        if total == 0:
            return {"open_board_count": 0, "limit_up_locked_count": 0, "down_ratio": 0.0, "total": 0}
        open_board = 0
        locked = 0
        down_cnt = 0
        for r in rows:
            pc = float(r["prev_close"])
            hi = float(r["high"])
            cl = float(r["close"])
            chg = float(r["change_pct"] or 0.0)
            if chg < 0:
                down_cnt += 1
            hit_lu = hi >= pc * 1.093
            closed_lu = cl >= pc * 1.092
            if closed_lu:
                locked += 1
            elif hit_lu and cl < pc * 1.075:
                open_board += 1
        return {
            "open_board_count": open_board,
            "limit_up_locked_count": locked,
            "down_ratio": round(down_cnt / total, 4),
            "total": total,
        }


PAUL_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS tw_monthly_revenue (
    symbol TEXT NOT NULL,
    ym TEXT NOT NULL,
    revenue_k REAL NOT NULL DEFAULT 0.0,
    mom_pct REAL,
    yoy_pct REAL,
    cum_yoy_pct REAL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (symbol, ym)
);
CREATE INDEX IF NOT EXISTS idx_tw_rev_sym_ym ON tw_monthly_revenue(symbol, ym);

CREATE TABLE IF NOT EXISTS otc_index (
    trade_date TEXT PRIMARY KEY,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS tw_turnover_top_history (
    trade_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    rank INTEGER NOT NULL,
    turnover REAL NOT NULL,
    PRIMARY KEY (trade_date, symbol)
);
CREATE INDEX IF NOT EXISTS idx_tw_top_sym_date ON tw_turnover_top_history(symbol, trade_date);

CREATE TABLE IF NOT EXISTS us_daily_prices (
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume INTEGER NOT NULL DEFAULT 0,
    dollar_volume REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (symbol, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_us_prices_date ON us_daily_prices(trade_date);

CREATE TABLE IF NOT EXISTS paul_checkpoints (
    task_key TEXT PRIMARY KEY,
    last_date TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class PaulLocalDB:
    """Dedicated SQLite store for Paul-only datasets (`paul/output/paul.db`)."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(PAUL_SCHEMA_SQL)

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
                "SELECT last_date FROM paul_checkpoints WHERE task_key=?", (task_key,)
            ).fetchone()
            return str(row["last_date"]) if row else None

    def set_checkpoint(self, task_key: str, last_date: str) -> None:
        ts = dt.datetime.now().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO paul_checkpoints (task_key, last_date, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(task_key) DO UPDATE SET
                    last_date=excluded.last_date,
                    updated_at=excluded.updated_at
                """,
                (task_key, last_date, ts),
            )

    def upsert_monthly_revenue(
        self, rows: Iterable[Tuple[str, str, float, Optional[float], Optional[float], Optional[float], str]]
    ) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO tw_monthly_revenue (symbol, ym, revenue_k, mom_pct, yoy_pct, cum_yoy_pct, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, ym) DO UPDATE SET
                    revenue_k=excluded.revenue_k,
                    mom_pct=excluded.mom_pct,
                    yoy_pct=excluded.yoy_pct,
                    cum_yoy_pct=excluded.cum_yoy_pct,
                    updated_at=excluded.updated_at
                """,
                rows_list,
            )
        return len(rows_list)

    def get_latest_revenue_map(self) -> Dict[str, Dict[str, Any]]:
        """Return latest monthly revenue record per symbol."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT r.symbol, r.ym, r.revenue_k, r.mom_pct, r.yoy_pct, r.cum_yoy_pct
                FROM tw_monthly_revenue r
                INNER JOIN (
                    SELECT symbol, MAX(ym) AS max_ym FROM tw_monthly_revenue GROUP BY symbol
                ) latest ON r.symbol = latest.symbol AND r.ym = latest.max_ym
                """
            ).fetchall()
        return {str(r["symbol"]): dict(r) for r in rows}

    def upsert_otc_index(self, rows: Iterable[Tuple[str, float, float, float, float, float]]) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO otc_index (trade_date, open, high, low, close, volume)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date) DO UPDATE SET
                    open=excluded.open, high=excluded.high, low=excluded.low,
                    close=excluded.close, volume=excluded.volume
                """,
                rows_list,
            )
        return len(rows_list)

    def get_otc_df(self, end_date: Optional[str] = None, limit: int = 300) -> pd.DataFrame:
        with self.connect() as conn:
            if end_date:
                df = pd.read_sql_query(
                    "SELECT * FROM otc_index WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT ?",
                    conn,
                    params=(end_date, limit),
                )
            else:
                df = pd.read_sql_query(
                    "SELECT * FROM otc_index ORDER BY trade_date DESC LIMIT ?",
                    conn,
                    params=(limit,),
                )
        return df.sort_values("trade_date").reset_index(drop=True) if not df.empty else df

    def upsert_turnover_top_history(self, rows: Iterable[Tuple[str, str, int, float]]) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO tw_turnover_top_history (trade_date, symbol, rank, turnover)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(trade_date, symbol) DO UPDATE SET
                    rank=excluded.rank,
                    turnover=excluded.turnover
                """,
                rows_list,
            )
        return len(rows_list)

    def get_turnover_streak_days(self, trade_date: str, lookback_dates: List[str]) -> Dict[str, int]:
        """Count how many days in `lookback_dates` (up to trade_date) each symbol appeared in Turnover Top 20."""
        if not lookback_dates:
            return {}
        placeholders = ",".join("?" for _ in lookback_dates)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT symbol, COUNT(DISTINCT trade_date) AS days_cnt
                FROM tw_turnover_top_history
                WHERE trade_date IN ({placeholders})
                GROUP BY symbol
                """,
                lookback_dates,
            ).fetchall()
        return {str(r["symbol"]): int(r["days_cnt"]) for r in rows}

    def upsert_us_prices(
        self, rows: Iterable[Tuple[str, str, float, float, float, float, int, float]]
    ) -> int:
        rows_list = list(rows)
        if not rows_list:
            return 0
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO us_daily_prices (symbol, trade_date, open, high, low, close, volume, dollar_volume)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, trade_date) DO UPDATE SET
                    open=excluded.open, high=excluded.high, low=excluded.low,
                    close=excluded.close, volume=excluded.volume, dollar_volume=excluded.dollar_volume
                """,
                rows_list,
            )
        return len(rows_list)

    def get_us_latest_date(self) -> Optional[str]:
        with self.connect() as conn:
            row = conn.execute("SELECT MAX(trade_date) AS d FROM us_daily_prices").fetchone()
            return str(row["d"]) if row and row["d"] else None

    def get_us_symbol_df(self, symbol: str, end_date: str, limit: int = 160) -> pd.DataFrame:
        with self.connect() as conn:
            df = pd.read_sql_query(
                """
                SELECT trade_date, open, high, low, close, volume, dollar_volume
                FROM us_daily_prices
                WHERE symbol = ? AND trade_date <= ?
                ORDER BY trade_date DESC LIMIT ?
                """,
                conn,
                params=(symbol, end_date, limit),
            )
        return df.sort_values("trade_date").reset_index(drop=True) if not df.empty else df
