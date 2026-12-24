"""Official free TWSE (TWT49U) & TPEx (tpex_exright_daily) Ex-Dividend / Ex-Rights Adjustment Collector.

Why full-market daily adjustment (only 0~15 stocks actually go ex-dividend on any given day):
- `history_collector.py` already downloads dividend-adjusted historical K-lines via yfinance / Yahoo v8 adjclose.
- Daily incremental sync (`market_collector.py`) appends raw exchange OHLC prices.
- Running this lightweight 2-request collector on `trade_date` detects the exact few stocks going ex-dividend/ex-rights
  that day and idempotently backward-adjusts their prior SQLite OHLC + any OPEN paper portfolio defense/entry prices
  by `adj_factor = ref_price / prev_close`. Zero distortion for both historical backtests and live paper stop-losses!
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import Any, Callable, Dict, List, Optional

from database import RadarDatabase
from .http_client import RateLimitedHttpClient

logger = logging.getLogger(__name__)

TWSE_EXRIGHT_URL = "https://www.twse.com.tw/rwd/zh/exRight/TWT49U"
TPEX_EXRIGHT_URL = "https://www.tpex.org.tw/openapi/v1/tpex_exright_daily"


def _to_float(val: Any) -> float:
    if val is None:
        return 0.0
    s = str(val).replace(",", "").replace("+", "").strip()
    if not s or s in ("--", "---", "-", "N/A"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _roc_to_iso(raw: Any) -> Optional[str]:
    s = str(raw or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s
    # Handles "115年12月24日", "115/12/24", "1151224", "20261224"
    nums = re.findall(r"\d+", s)
    if len(nums) == 3:
        y = int(nums[0])
        if y < 1911:
            y += 1911
        return f"{y:04d}-{int(nums[1]):02d}-{int(nums[2]):02d}"
    digits = "".join(nums)
    if len(digits) == 7:
        return f"{int(digits[:3]) + 1911:04d}-{digits[3:5]}-{digits[5:7]}"
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


class ExRightCollector:
    """Fetches daily TWSE & TPEx ex-dividend/ex-rights events and idempotently adjusts SQLite prices & positions."""

    def __init__(
        self,
        db: RadarDatabase,
        http: RateLimitedHttpClient,
        progress_cb: Optional[Callable[[str, int, str], None]] = None,
    ) -> None:
        self.db = db
        self.http = http
        self.progress_cb = progress_cb

    def sync_and_apply_for_date(self, trade_date: str) -> Dict[str, int]:
        """Check official TWSE & TPEx ex-dividend/ex-rights tables for `trade_date` and apply adjustments."""
        events: List[Dict[str, Any]] = []
        d_param = trade_date.replace("-", "")
        now_iso = dt.datetime.now().isoformat(timespec="seconds")

        # 1. TWSE TWT49U (除權除息計算結果表)
        try:
            payload = self.http.get_json(
                TWSE_EXRIGHT_URL,
                params={"response": "json", "strDate": d_param, "endDate": d_param},
            )
            data = payload.get("data", []) if isinstance(payload, dict) else []
            for row in data if isinstance(data, list) else []:
                if not isinstance(row, list) or len(row) < 7:
                    continue
                ex_d = _roc_to_iso(row[0]) or trade_date
                sym = str(row[1]).strip()
                prev_c = _to_float(row[3])
                ref_p = _to_float(row[4])
                ev_type = str(row[6]).strip()
                if sym and prev_c > 0 and ref_p > 0:
                    events.append(
                        {
                            "symbol": sym,
                            "ex_date": ex_d,
                            "prev_close": prev_c,
                            "ref_price": ref_p,
                            "event_type": ev_type or "除權息",
                        }
                    )
        except Exception as exc:
            logger.debug("TWSE TWT49U ex-right fetch skipped for %s: %s", trade_date, exc)

        # 2. TPEx tpex_exright_daily (上櫃除權除息計算結果表)
        try:
            tpex_data = self.http.get_json(TPEX_EXRIGHT_URL)
            for item in tpex_data if isinstance(tpex_data, list) else []:
                if not isinstance(item, dict):
                    continue
                norm = {str(k).strip(): v for k, v in item.items()}
                sym = str(
                    norm.get("SecuritiesCompanyCode")
                    or norm.get("Code")
                    or norm.get("股票代號")
                    or norm.get("代號")
                    or ""
                ).strip()
                raw_d = norm.get("Date") or norm.get("資料日期") or norm.get("除權息日期")
                ex_d = _roc_to_iso(raw_d) or trade_date
                if ex_d != trade_date:
                    continue
                prev_c = _to_float(
                    norm.get("PreClosingPrice")
                    or norm.get("PriorClose")
                    or norm.get("除權息前收盤價")
                )
                ref_p = _to_float(
                    norm.get("ExrightReferencePrice")
                    or norm.get("ReferencePrice")
                    or norm.get("除權息參考價")
                )
                ev_type = str(norm.get("Type") or norm.get("權/息") or norm.get("種類") or "除權息").strip()
                if sym and prev_c > 0 and ref_p > 0:
                    events.append(
                        {
                            "symbol": sym,
                            "ex_date": ex_d,
                            "prev_close": prev_c,
                            "ref_price": ref_p,
                            "event_type": ev_type,
                        }
                    )
        except Exception as exc:
            logger.debug("TPEx ex-right fetch skipped for %s: %s", trade_date, exc)

        applied_cnt = 0
        trades_adj = 0
        for ev in events:
            res = self.db.apply_ex_dividend_adjustment(
                symbol=ev["symbol"],
                ex_date=ev["ex_date"],
                prev_close=ev["prev_close"],
                ref_price=ev["ref_price"],
                event_type=ev["event_type"],
                applied_at=now_iso,
            )
            if res.get("applied"):
                applied_cnt += 1
                trades_adj += int(res.get("trades_adjusted", 0))

        if applied_cnt > 0:
            logger.info(
                "Applied ex-dividend/ex-rights adjustment for %d symbols on %s (%d open paper trades adjusted)",
                applied_cnt,
                trade_date,
                trades_adj,
            )
        return {"events_seen": len(events), "applied": applied_cnt, "trades_adjusted": trades_adj}
