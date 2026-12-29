"""Daily Taiwan market collectors using official TWSE & TPEx OpenAPI endpoints."""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from database import RadarDatabase
from .http_client import RateLimitedHttpClient

logger = logging.getLogger(__name__)

# Official TWSE & TPEx OpenAPI / public endpoints
TWSE_DAILY_ALL_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TWSE_TAIEX_URL = "https://openapi.twse.com.tw/v1/indicesReport/MI_5MINS_HIST"
TWSE_INST_URL = "https://www.twse.com.tw/rwd/zh/fund/T86"
TWSE_MARGIN_URL = "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN"
TWSE_DAY_TRADE_URL = "https://openapi.twse.com.tw/v1/exchangeReport/TWTB4U"

TPEX_DAILY_ALL_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes"
TPEX_INST_URL = "https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading"
TPEX_MARGIN_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_margin_balance"


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    cleaned = str(val).replace(",", "").replace("+", "").replace("%", "").strip()
    if not cleaned or cleaned in ("--", "---", "X", "N/A", "-"):
        return default
    try:
        return float(cleaned)
    except ValueError:
        return default


def _to_int(val: Any, default: int = 0) -> int:
    return int(round(_to_float(val, float(default))))


def _roc_to_iso(roc_str: str) -> str:
    """Convert ROC date string like '115/12/22' or '1151222' to ISO '2026-12-22'."""
    s = str(roc_str).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s
    digits = re.sub(r"[^0-9]", "", s)
    if len(digits) == 7:
        year = int(digits[:3]) + 1911
        return f"{year:04d}-{digits[3:5]}-{digits[5:7]}"
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return dt.date.today().isoformat()


def _is_regular_tw_stock(symbol: str) -> bool:
    """Keep standard 4-digit Taiwan equities (exclude warrants and special ETFs if desired)."""
    return bool(re.match(r"^[1-9]\d{3}$", symbol.strip()))


class MarketCollector:
    """Collects daily market-wide OHLCV, institutional flows, margin data, and TAIEX index."""

    def __init__(
        self,
        db: RadarDatabase,
        http: RateLimitedHttpClient,
        progress_cb: Optional[Callable[[str, int, str], None]] = None,
    ) -> None:
        self.db = db
        self.http = http
        self.progress_cb = progress_cb

    def _emit(self, stage: str, pct: int, message: str) -> None:
        if self.progress_cb:
            self.progress_cb(stage, pct, message)

    def sync_daily_market(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        """Fetch latest daily TWSE/TPEx prices, institutional flows, margin, and TAIEX."""
        trade_date = target_date or dt.date.today().isoformat()
        now_iso = dt.datetime.now().isoformat(timespec="seconds")
        stats: Dict[str, Any] = {
            "trade_date": trade_date,
            "twse_prices": 0,
            "tpex_prices": 0,
            "institutional": 0,
            "margin": 0,
            "taiex_rows": 0,
            "errors": [],
        }

        self._emit("market_sync", 10, "正在抓取證交所 (TWSE) 全市場盤後價量...")
        try:
            stats["twse_prices"] = self._collect_twse_daily(trade_date, now_iso)
        except Exception as exc:
            logger.exception("TWSE daily collection failed")
            stats["errors"].append(f"TWSE daily: {exc}")

        self._emit("market_sync", 28, "正在抓取櫃買中心 (TPEx) 上櫃全市場盤後價量...")
        try:
            stats["tpex_prices"] = self._collect_tpex_daily(trade_date, now_iso)
        except Exception as exc:
            logger.exception("TPEx daily collection failed")
            stats["errors"].append(f"TPEx daily: {exc}")

        self._emit("market_sync", 46, "正在抓取台灣加權指數 (TAIEX) 日 K 線...")
        try:
            stats["taiex_rows"] = self._collect_taiex_index()
        except Exception as exc:
            logger.exception("TAIEX index collection failed")
            stats["errors"].append(f"TAIEX: {exc}")

        # Use actual latest trade_date fetched from exchange quotes (fixes midnight / non-trading-day mismatch)
        actual_trade_date = self.db.get_latest_trade_date() or trade_date
        stats["trade_date"] = actual_trade_date

        self._emit("market_sync", 64, f"正在抓取 {actual_trade_date} 三大法人每日買賣超...")
        try:
            inst_count = self._collect_twse_institutional(actual_trade_date)
            inst_count += self._collect_tpex_institutional(actual_trade_date)
            stats["institutional"] = inst_count
        except Exception as exc:
            logger.exception("Institutional collection failed")
            stats["errors"].append(f"Institutional: {exc}")

        self._emit("market_sync", 82, f"正在抓取 {actual_trade_date} 融資融券與禁空/停券清單...")
        try:
            margin_count = self._collect_twse_margin(actual_trade_date)
            margin_count += self._collect_tpex_margin(actual_trade_date)
            stats["margin"] = margin_count
        except Exception as exc:
            logger.exception("Margin collection failed")
            stats["errors"].append(f"Margin: {exc}")

        self._emit("market_sync", 100, "全市場盤後資料同步完成")
        return stats

    def _collect_twse_daily(self, fallback_date: str, now_iso: str) -> int:
        payload = self.http.get_json(TWSE_DAILY_ALL_URL)
        day_trade_map: Dict[str, int] = {}
        try:
            dt_payload = self.http.get_json(TWSE_DAY_TRADE_URL)
            if isinstance(dt_payload, list):
                for item in dt_payload:
                    code = str(item.get("Code", "")).strip()
                    if code:
                        day_trade_map[code] = _to_int(item.get("DayTradingVolume", 0))
        except Exception as exc:
            logger.warning("TWSE day-trade endpoint skipped: %s", exc)

        stocks_rows: List[Tuple[str, str, str, int, int, str]] = []
        price_rows: List[Tuple[str, str, float, float, float, float, int, float, float, int]] = []

        for item in payload if isinstance(payload, list) else []:
            symbol = str(item.get("Code", "")).strip()
            if not _is_regular_tw_stock(symbol):
                continue
            name = str(item.get("Name", symbol)).strip()
            close_p = _to_float(item.get("ClosingPrice"))
            if close_p <= 0:
                continue
            open_p = _to_float(item.get("OpeningPrice"), close_p)
            high_p = _to_float(item.get("HighestPrice"), close_p)
            low_p = _to_float(item.get("LowestPrice"), close_p)
            volume = _to_int(item.get("TradeVolume"))
            turnover = _to_float(item.get("TradeValue"), close_p * volume)
            change_val = _to_float(item.get("Change"))
            prev_close = close_p - change_val
            change_pct = round((change_val / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
            trade_date = _roc_to_iso(item.get("Date", fallback_date)) if item.get("Date") else fallback_date

            stocks_rows.append((symbol, name, "TWSE", 0, 0, now_iso))
            price_rows.append(
                (
                    symbol,
                    trade_date,
                    open_p,
                    high_p,
                    low_p,
                    close_p,
                    volume,
                    turnover,
                    change_pct,
                    day_trade_map.get(symbol, 0),
                )
            )

        self.db.upsert_stocks(stocks_rows)
        return self.db.upsert_daily_prices(price_rows)

    def _collect_tpex_daily(self, fallback_date: str, now_iso: str) -> int:
        payload = self.http.get_json(TPEX_DAILY_ALL_URL)
        # TPEx OpenAPI v1 does not expose a per-stock day-trade JSON endpoint (avoid 100s dead retries);
        # OTC intraday activity is covered by the broker_web 5-pillar analyzer when enabled.
        day_trade_map: Dict[str, int] = {}

        stocks_rows: List[Tuple[str, str, str, int, int, str]] = []
        price_rows: List[Tuple[str, str, float, float, float, float, int, float, float, int]] = []

        for item in payload if isinstance(payload, list) else []:
            symbol = str(item.get("SecuritiesCompanyCode", "")).strip()
            if not _is_regular_tw_stock(symbol):
                continue
            name = str(item.get("CompanyName", symbol)).strip()
            close_p = _to_float(item.get("Close"))
            if close_p <= 0:
                continue
            open_p = _to_float(item.get("Open"), close_p)
            high_p = _to_float(item.get("High"), close_p)
            low_p = _to_float(item.get("Low"), close_p)
            volume = _to_int(item.get("TradingShares"))
            turnover = _to_float(item.get("TransactionAmount"), close_p * volume)
            change_val = _to_float(item.get("Change"))
            prev_close = close_p - change_val
            change_pct = round((change_val / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
            trade_date = _roc_to_iso(item.get("Date", fallback_date)) if item.get("Date") else fallback_date

            stocks_rows.append((symbol, name, "TPEX", 0, 0, now_iso))
            price_rows.append(
                (
                    symbol,
                    trade_date,
                    open_p,
                    high_p,
                    low_p,
                    close_p,
                    volume,
                    turnover,
                    change_pct,
                    day_trade_map.get(symbol, 0),
                )
            )

        self.db.upsert_stocks(stocks_rows)
        return self.db.upsert_daily_prices(price_rows)

    def _collect_taiex_index(self) -> int:
        payload = self.http.get_json(TWSE_TAIEX_URL)
        rows: List[Tuple[str, str, float, float, float, float, float]] = []
        for item in payload if isinstance(payload, list) else []:
            trade_date = _roc_to_iso(item.get("Date", ""))
            close_p = _to_float(item.get("ClosingIndex"))
            if close_p <= 0:
                continue
            open_p = _to_float(item.get("OpeningIndex"), close_p)
            high_p = _to_float(item.get("HighestIndex"), close_p)
            low_p = _to_float(item.get("LowestIndex"), close_p)
            rows.append(("TAIEX", trade_date, open_p, high_p, low_p, close_p, 0.0))
        return self.db.upsert_market_index(rows)

    def _collect_twse_institutional(self, trade_date: str) -> int:
        date_param = trade_date.replace("-", "")
        payload = self.http.get_json(
            TWSE_INST_URL,
            params={"response": "json", "date": date_param, "selectType": "ALLBUT0999"},
        )
        rows: List[Tuple[str, str, int, int, int]] = []
        data = payload.get("data", []) if isinstance(payload, dict) else []
        for row in data:
            if not isinstance(row, list) or len(row) < 12:
                continue
            symbol = str(row[0]).strip()
            if not _is_regular_tw_stock(symbol):
                continue
            foreign_net = _to_int(row[4])
            trust_net = _to_int(row[10])
            dealer_net = _to_int(row[11])
            rows.append((symbol, trade_date, foreign_net, trust_net, dealer_net))
        return self.db.upsert_institutional(rows)

    def _collect_tpex_institutional(self, trade_date: str) -> int:
        payload = self.http.get_json(TPEX_INST_URL)
        rows: List[Tuple[str, str, int, int, int]] = []
        sample_keys: List[str] = []

        def _pick_val(
            norm: Dict[str, Any],
            candidates: Tuple[str, ...],
            zh_contains_all: Tuple[str, ...] = (),
            en_contains_all: Tuple[str, ...] = (),
            en_exclude: Tuple[str, ...] = (),
        ) -> int:
            for k in candidates:
                if k in norm:
                    return _to_int(norm[k])
            if zh_contains_all:
                for k, v in norm.items():
                    if all(tok in k for tok in zh_contains_all):
                        return _to_int(v)
            if en_contains_all:
                for k, v in norm.items():
                    kl = k.lower()
                    if all(tok in kl for tok in en_contains_all) and not any(ex in kl for ex in en_exclude):
                        return _to_int(v)
            return 0

        for item in payload if isinstance(payload, list) else []:
            if not isinstance(item, dict):
                continue
            norm = {str(k).strip(): v for k, v in item.items()}
            if not sample_keys:
                sample_keys = list(norm.keys())[:20]

            symbol = str(
                norm.get("SecuritiesCompanyCode")
                or norm.get("Code")
                or norm.get("代號")
                or norm.get("證券代號")
                or ""
            ).strip()
            if not _is_regular_tw_stock(symbol):
                continue

            raw_d = norm.get("Date") or norm.get("日期") or norm.get("資料日期")
            actual_date = _roc_to_iso(raw_d) if raw_d else trade_date
            if not actual_date:
                actual_date = trade_date

            foreign_net = _pick_val(
                norm,
                (
                    "ForeignInvestorsIncludeMainlandAreaDifferences",
                    "ForeignInvestorsIncludeMainlandAreaDiff",
                    "ForeignInvestorsIncludeMainlandAreaNet",
                    "ForeignInvestorsAndMainlandChinese_NotIncludingForeignDealers_Diff",
                    "ForeignInvestorsDiff",
                    "Foreign_Diff",
                    "外資及陸資(不含外資自營商)-買賣超股數",
                    "外資及陸資-買賣超股數",
                    "外資及陸資合計-買賣超股數",
                    "外資及陸資買賣超股數",
                ),
                zh_contains_all=("外資", "買賣超"),
                en_contains_all=("foreign", "diff"),
                en_exclude=("dealer",),
            )
            if foreign_net == 0:
                foreign_net = _pick_val(norm, (), en_contains_all=("foreign", "net"), en_exclude=("dealer",))

            trust_net = _pick_val(
                norm,
                (
                    "SecuritiesInvestmentTrustCompaniesDifferences",
                    "SecuritiesInvestmentTrustCompaniesDiff",
                    "SecuritiesInvestmentTrustCompaniesNet",
                    "InvestmentTrust_Diff",
                    "投信-買賣超股數",
                    "投信買賣超股數",
                ),
                zh_contains_all=("投信", "買賣超"),
                en_contains_all=("trust", "diff"),
            )
            if trust_net == 0:
                trust_net = _pick_val(norm, (), en_contains_all=("trust", "net"))

            dealer_net = _pick_val(
                norm,
                (
                    "DealersDifferences",
                    "DealersDiff",
                    "DealersNet",
                    "Dealer_Diff",
                    "自營商合計-買賣超股數",
                    "自營商-買賣超股數",
                    "自營商買賣超股數",
                ),
                zh_contains_all=("自營商", "買賣超"),
                en_contains_all=("dealer", "diff"),
                en_exclude=("foreign", "self", "hedge"),
            )
            if dealer_net == 0:
                dealer_net = _pick_val(
                    norm, (), en_contains_all=("dealer", "diff"), en_exclude=("foreign",)
                )
            if dealer_net == 0:
                dealer_net = _pick_val(
                    norm, (), en_contains_all=("dealer", "net"), en_exclude=("foreign",)
                )
            rows.append((symbol, actual_date, foreign_net, trust_net, dealer_net))

        nonzero_cnt = sum(1 for _, _, f, t, d in rows if (f != 0 or t != 0 or d != 0))
        if not rows and sample_keys:
            logger.warning("TPEx institutional parsed 0 rows; sample keys: %s", sample_keys)
        elif rows and nonzero_cnt == 0 and sample_keys:
            logger.warning(
                "TPEx institutional collected %d rows but ALL values were 0! Sample keys: %s",
                len(rows),
                sample_keys,
            )
        else:
            logger.info("TPEx institutional collected %d rows (%d non-zero)", len(rows), nonzero_cnt)
        return self.db.upsert_institutional(rows)

    def _collect_twse_margin(self, trade_date: str) -> int:
        date_param = trade_date.replace("-", "")
        payload = self.http.get_json(
            TWSE_MARGIN_URL,
            params={"response": "json", "date": date_param, "selectType": "ALL"},
        )
        rows: List[Tuple[str, str, int, int, float, int, int]] = []
        tables = payload.get("tables", []) if isinstance(payload, dict) else []
        target_rows = tables[1].get("data", []) if len(tables) > 1 else []
        for row in target_rows:
            if not isinstance(row, list) or len(row) < 16:
                continue
            symbol = str(row[0]).strip()
            if not _is_regular_tw_stock(symbol):
                continue
            margin_bal = _to_int(row[6])
            short_bal = _to_int(row[12])
            ratio = round(short_bal / margin_bal, 4) if margin_bal > 0 else 0.0
            note = str(row[15])
            banned = 1 if ("禁空" in note or "平盤下不得融券" in note or "O" in note) else 0
            suspended = 1 if ("停券" in note or "X" in note) else 0
            rows.append((symbol, trade_date, margin_bal, short_bal, ratio, banned, suspended))
        return self.db.upsert_margin(rows)

    def _collect_tpex_margin(self, trade_date: str) -> int:
        payload = self.http.get_json(TPEX_MARGIN_URL)
        rows: List[Tuple[str, str, int, int, float, int, int]] = []
        for item in payload if isinstance(payload, list) else []:
            symbol = str(item.get("SecuritiesCompanyCode", "")).strip()
            if not _is_regular_tw_stock(symbol):
                continue
            actual_date = _roc_to_iso(item.get("Date", trade_date)) if item.get("Date") else trade_date
            margin_bal = _to_int(item.get("MarginPurchaseBalance"))
            short_bal = _to_int(item.get("ShortSaleBalance"))
            ratio = round(short_bal / margin_bal, 4) if margin_bal > 0 else 0.0
            note = str(item.get("Note", ""))
            banned = 1 if ("禁空" in note or "O" in note) else 0
            suspended = 1 if ("停券" in note or "X" in note) else 0
            rows.append((symbol, actual_date, margin_bal, short_bal, ratio, banned, suspended))
        return self.db.upsert_margin(rows)
