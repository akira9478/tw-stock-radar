"""Broker branch & real chip analysis collectors using Strategy Pattern.

Providers:
- "broker_web": Free public Sysjust broker web 5-pillar analyzer (1D/5D/20D concentration, behavior-verified
  next-day traders, intraday turnover branches, geo-proximity branches, and retail-hub 3-level alert).
- "exchange_real" (default for real mode): Uses 100% real TWSE/TPEx institutional net flows & day-trade ratio;
  never fabricates fake broker branch percentages.
- "finmind": Fetches real per-stock broker branch trades via FinMind `TaiwanStockTradingDailyReport`
  (requires FinMind sponsor token; gracefully falls back to "exchange_real" if token lacks permission).
- "custom": Fetches standardized branch JSON from user-supplied custom endpoint.
- "mock": Deterministic simulated branch records (used automatically in `--demo` mode or when explicitly chosen).
"""

from __future__ import annotations

import abc
import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import requests

from .broker_web_collector import (
    DEFAULT_NEXT_DAY_BRANCHES,
    DEFAULT_RETAIL_BRANCHES,
    DEFAULT_SHORT_SWING_BRANCHES,
    SysjustBrokerClient,
    fetch_and_analyze_symbol_broker_web,
)
from .http_client import RateLimitedHttpClient

logger = logging.getLogger(__name__)

FINMIND_API_URL = "https://api.finmindtrade.com/api/v4/data"

# Well-known Taiwan next-day trader ("隔日沖") broker branches
# Note: 國泰-敦南 is classified under retail/digital account hubs (DEFAULT_RETAIL_BRANCHES), not next-day traders.
KNOWN_NEXT_DAY_BRANCHES: Dict[str, str] = {
    "9268": "凱基-台北",
    "9216": "凱基-松山",
    "9658": "富邦-嘉義",
    "981E": "元大-土城永寧",
    "9A9Y": "永豐金-松山",
    "918G": "群益金鼎-大安",
    "9654": "富邦-建國",
}

NEXT_DAY_NAME_KEYWORDS = (
    "凱基-台北",
    "凱基台北",
    "凱基-松山",
    "凱基松山",
    "富邦-嘉義",
    "富邦嘉義",
    "土城永寧",
    "永豐金-松山",
    "群益金鼎-大安",
    "富邦-建國",
    "虎尾",
)

NORMAL_BRANCHES: List[tuple[str, str]] = [
    ("1440", "美林"),
    ("1470", "台灣摩根士丹利"),
    ("1590", "花旗環球"),
    ("9800", "元大總公司"),
    ("9200", "凱基總公司"),
    ("9600", "富邦總公司"),
    ("9A00", "永豐金總公司"),
    ("8440", "摩根大通"),
]


@dataclass
class BranchRecord:
    """Standardized broker branch daily trading record."""

    branch_id: str
    branch_name: str
    buy_shares: int
    sell_shares: int
    buy_price: float
    sell_price: float

    @property
    def net_buy_shares(self) -> int:
        return self.buy_shares - self.sell_shares

    @property
    def intraday_matched_shares(self) -> int:
        """Estimate branch-level intraday round-trip volume (min of buy and sell)."""
        return min(self.buy_shares, self.sell_shares)


@dataclass
class ChipAnalysisResult:
    """Computed chip structure metrics separated cleanly into Institutional / Day-Trade / TDCC / Broker Branch."""

    day_trade_ratio: Optional[float]  # None when exchange day-trade volume unavailable
    next_day_trader_ratio: Optional[float]  # None when broker branch source is not connected
    status: str  # "HEALTHY", "CAUTION", "DANGER", "NEUTRAL", "UNKNOWN"
    note: str
    data_source: str = "exchange_real"  # "finmind" | "custom" | "exchange_real" | "mock"
    branch_connected: bool = False
    top_next_day_branches: List[str] = field(default_factory=list)
    institutional_net_lots: Optional[int] = None
    foreign_net_lots: Optional[int] = None
    trust_net_lots: Optional[int] = None
    dealer_net_lots: Optional[int] = None
    # Separate free weekly TDCC big-shareholder concentration (never mixed with broker branches)
    tdcc_date: Optional[str] = None
    tdcc_400_plus_pct: Optional[float] = None
    tdcc_1000_plus_pct: Optional[float] = None
    tdcc_400_delta_pct: Optional[float] = None
    tdcc_1000_delta_pct: Optional[float] = None
    # 5-pillar broker branch portrait (populated by broker_web or demo mock)
    branch_profile: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "day_trade_ratio": (
                round(self.day_trade_ratio, 4)
                if self.day_trade_ratio is not None
                else None
            ),
            "next_day_trader_ratio": (
                round(self.next_day_trader_ratio, 4)
                if self.next_day_trader_ratio is not None
                else None
            ),
            "branch_connected": self.branch_connected,
            "status": self.status,
            "note": self.note,
            "data_source": self.data_source,
        }
        if self.top_next_day_branches:
            payload["top_next_day_branches"] = self.top_next_day_branches[:5]
        if self.institutional_net_lots is not None:
            payload["institutional_net_lots"] = self.institutional_net_lots
        if self.foreign_net_lots is not None:
            payload["foreign_net_lots"] = self.foreign_net_lots
        if self.trust_net_lots is not None:
            payload["trust_net_lots"] = self.trust_net_lots
        if self.dealer_net_lots is not None:
            payload["dealer_net_lots"] = self.dealer_net_lots
        if self.tdcc_400_plus_pct is not None:
            payload["tdcc_date"] = self.tdcc_date
            payload["tdcc_400_plus_pct"] = round(self.tdcc_400_plus_pct, 2)
            payload["tdcc_1000_plus_pct"] = (
                round(self.tdcc_1000_plus_pct, 2)
                if self.tdcc_1000_plus_pct is not None
                else None
            )
            payload["tdcc_400_delta_pct"] = (
                round(self.tdcc_400_delta_pct, 2)
                if self.tdcc_400_delta_pct is not None
                else None
            )
            payload["tdcc_1000_delta_pct"] = (
                round(self.tdcc_1000_delta_pct, 2)
                if self.tdcc_1000_delta_pct is not None
                else None
            )
        if self.branch_profile is not None:
            payload["branch_profile"] = self.branch_profile
        return payload


class BaseBranchCollector(abc.ABC):
    """Abstract base interface for broker branch & chip collectors."""

    source_name: str = "base"

    @abc.abstractmethod
    def fetch_branch_trades(
        self,
        symbol: str,
        trade_date: str,
        total_volume: int,
        close_price: float,
        change_pct: float = 0.0,
    ) -> List[BranchRecord]:
        """Return standardized BranchRecord entries for a single shortlisted stock."""

    def analyze_chips(
        self,
        symbol: str,
        trade_date: str,
        total_volume: int,
        day_trade_volume: int,
        close_price: float,
        change_pct: float = 0.0,
        foreign_net: int = 0,
        trust_net: int = 0,
        dealer_net: int = 0,
        short_margin_ratio: float = 0.0,
        tdcc_info: Optional[Dict[str, Any]] = None,
    ) -> ChipAnalysisResult:
        """Compute day-trade separation, TDCC big-holder check, next-day trader ratio (if branch exists), and health tag."""
        records = self.fetch_branch_trades(
            symbol=symbol,
            trade_date=trade_date,
            total_volume=total_volume,
            close_price=close_price,
            change_pct=change_pct,
        )

        safe_vol = max(1, int(total_volume))
        if not records:
            # No broker branch data returned -> evaluate strictly from real exchange + TDCC data (no fabrication)
            return _analyze_from_real_exchange_only(
                total_volume=safe_vol,
                day_trade_volume=day_trade_volume,
                foreign_net=foreign_net,
                trust_net=trust_net,
                dealer_net=dealer_net,
                short_margin_ratio=short_margin_ratio,
                fallback_note="",
                tdcc_info=tdcc_info,
            )

        branch_intraday = sum(r.intraday_matched_shares for r in records)
        effective_day_trade = day_trade_volume if day_trade_volume > 0 else branch_intraday
        day_trade_ratio = min(0.95, max(0.0, effective_day_trade / safe_vol))

        non_day_trade_vol = max(1, safe_vol - int(effective_day_trade * 0.5))
        next_day_net_buy = 0
        flagged_branches: List[str] = []
        for rec in records:
            is_next_day = rec.branch_id in KNOWN_NEXT_DAY_BRANCHES or any(
                kw in rec.branch_name for kw in NEXT_DAY_NAME_KEYWORDS
            )
            if is_next_day and rec.net_buy_shares > 0:
                next_day_net_buy += rec.net_buy_shares
                flagged_branches.append(rec.branch_name)

        next_day_ratio = min(0.95, max(0.0, next_day_net_buy / non_day_trade_vol))
        has_inst = (int(foreign_net) != 0) or (int(trust_net) != 0) or (int(dealer_net) != 0)
        inst_lots = int(round((int(foreign_net) + int(trust_net) + int(dealer_net)) / 1000.0)) if has_inst else None
        foreign_lots = int(round(int(foreign_net) / 1000.0)) if has_inst else None
        trust_lots = int(round(int(trust_net) / 1000.0)) if has_inst else None
        dealer_lots = int(round(int(dealer_net) / 1000.0)) if has_inst else None

        source_prefix = "[模擬分點] " if self.source_name == "mock" else ""
        if next_day_ratio >= 0.15:
            status = "DANGER"
            branch_txt = "、".join(flagged_branches[:3]) or "隔日沖主力分點"
            note = f"{source_prefix}隔日沖分點（{branch_txt}）淨買佔比達 {next_day_ratio * 100:.1f}%，慎防隔日開高倒貨"
        elif next_day_ratio >= 0.09 or day_trade_ratio >= 0.45:
            status = "CAUTION"
            note = (
                f"{source_prefix}隔日沖佔比 {next_day_ratio * 100:.1f}%、當沖比 {day_trade_ratio * 100:.1f}%，"
                "短線籌碼略顯浮動，建議控管部位"
            )
        else:
            status = "HEALTHY"
            note = f"{source_prefix}隔日沖分點佔比偏低（{next_day_ratio * 100:.1f}%），波段與法人籌碼結構穩定"

        res = ChipAnalysisResult(
            day_trade_ratio=round(day_trade_ratio, 4),
            next_day_trader_ratio=round(next_day_ratio, 4),
            status=status,
            note=note,
            data_source=self.source_name,
            branch_connected=True,
            top_next_day_branches=flagged_branches,
            institutional_net_lots=inst_lots,
            foreign_net_lots=foreign_lots,
            trust_net_lots=trust_lots,
            dealer_net_lots=dealer_lots,
        )
        return _apply_tdcc_overlay(res, tdcc_info)


def _apply_tdcc_overlay(
    res: ChipAnalysisResult,
    tdcc_info: Optional[Dict[str, Any]],
) -> ChipAnalysisResult:
    """Attach free weekly TDCC big-holder metrics cleanly (separate from broker branches)
    and refine the overall chip health status when WoW accumulation/distribution is clear.
    """
    if not tdcc_info or tdcc_info.get("pct_400_plus") is None:
        return res

    pct_400 = float(tdcc_info["pct_400_plus"])
    pct_1000 = (
        float(tdcc_info["pct_1000_plus"])
        if tdcc_info.get("pct_1000_plus") is not None
        else None
    )
    delta_400 = (
        float(tdcc_info["delta_400_plus_pct"])
        if tdcc_info.get("delta_400_plus_pct") is not None
        else None
    )
    delta_1000 = (
        float(tdcc_info["delta_1000_plus_pct"])
        if tdcc_info.get("delta_1000_plus_pct") is not None
        else None
    )

    res.tdcc_date = str(tdcc_info.get("data_date") or "")
    res.tdcc_400_plus_pct = round(pct_400, 2)
    res.tdcc_1000_plus_pct = round(pct_1000, 2) if pct_1000 is not None else None
    res.tdcc_400_delta_pct = round(delta_400, 2) if delta_400 is not None else None
    res.tdcc_1000_delta_pct = round(delta_1000, 2) if delta_1000 is not None else None

    tdcc_note = ""
    if delta_400 is not None:
        if delta_400 >= 0.5:
            tdcc_note = f"集保400張+大戶週增 {delta_400:+.2f}%（現 {pct_400:.1f}%）"
            if res.status in ("NEUTRAL", "UNKNOWN"):
                res.status = "HEALTHY"
        elif delta_400 <= -0.5:
            tdcc_note = f"集保400張+大戶週減 {delta_400:+.2f}%（現 {pct_400:.1f}%）"
            if res.status in ("HEALTHY", "NEUTRAL", "UNKNOWN"):
                res.status = "CAUTION"
        else:
            tdcc_note = f"集保400張+持股 {pct_400:.1f}%（週變動 {delta_400:+.2f}%）"
            if res.status == "UNKNOWN":
                res.status = "NEUTRAL"
    else:
        tdcc_note = f"集保400張+持股 {pct_400:.1f}%（首週建檔）"
        if res.status == "UNKNOWN":
            res.status = "HEALTHY" if pct_400 >= 60.0 else "NEUTRAL"

    if tdcc_note:
        res.note = f"{res.note}；{tdcc_note}" if res.note else tdcc_note
    return res


def _analyze_from_real_exchange_only(
    total_volume: int,
    day_trade_volume: int,
    foreign_net: int,
    trust_net: int,
    dealer_net: int,
    short_margin_ratio: float,
    fallback_note: str = "",
    tdcc_info: Optional[Dict[str, Any]] = None,
) -> ChipAnalysisResult:
    """Honest chip tagging using strictly real TWSE/TPEx institutional flows, day-trade ratio, and TDCC big-holders.

    Never labels missing/all-zero data as HEALTHY, and keeps unconnected broker-branch strictly separate.
    """
    safe_vol = max(1, int(total_volume))
    dt_vol = int(day_trade_volume)
    has_dt = dt_vol > 0
    day_trade_ratio: Optional[float] = min(0.95, max(0.0, dt_vol / safe_vol)) if has_dt else None
    inst_total = int(foreign_net) + int(trust_net) + int(dealer_net)
    has_inst = (foreign_net != 0) or (trust_net != 0) or (dealer_net != 0)
    inst_lots = int(round(inst_total / 1000.0)) if has_inst else None
    trust_lots = int(round(int(trust_net) / 1000.0)) if has_inst else None
    foreign_lots = int(round(int(foreign_net) / 1000.0)) if has_inst else None
    dealer_lots = int(round(int(dealer_net) / 1000.0)) if has_inst else None

    if not has_dt and not has_inst:
        status = "UNKNOWN"
        base_note = "今日尚無三大法人或當沖明細資料"
    elif day_trade_ratio is not None and day_trade_ratio >= 0.50:
        status = "DANGER"
        base_note = f"當沖佔比偏高 ({day_trade_ratio * 100:.1f}%)"
    elif has_inst and inst_total > 0 and (day_trade_ratio is None or day_trade_ratio < 0.35):
        status = "HEALTHY"
        base_note = f"三大法人買超 {inst_lots:+,} 張，籌碼偏向波段承接"
    elif has_inst and inst_total < 0 and (day_trade_ratio is not None and day_trade_ratio >= 0.35):
        status = "CAUTION"
        base_note = f"三大法人賣超 {inst_lots:+,} 張且當沖比偏高 ({day_trade_ratio * 100:.1f}%)"
    elif day_trade_ratio is not None and day_trade_ratio >= 0.35:
        status = "CAUTION"
        base_note = f"當沖比偏高 ({day_trade_ratio * 100:.1f}%)"
    else:
        status = "NEUTRAL"
        base_note = "法人與當沖結構中性"

    full_note = f"{fallback_note}{base_note}" if fallback_note else base_note
    res = ChipAnalysisResult(
        day_trade_ratio=round(day_trade_ratio, 4) if day_trade_ratio is not None else None,
        next_day_trader_ratio=None,
        status=status,
        note=full_note,
        data_source="exchange_real",
        branch_connected=False,
        institutional_net_lots=inst_lots,
        foreign_net_lots=foreign_lots,
        trust_net_lots=trust_lots,
        dealer_net_lots=dealer_lots,
    )
    return _apply_tdcc_overlay(res, tdcc_info)


class ExchangeRealBranchCollector(BaseBranchCollector):
    """Uses strictly real TWSE/TPEx institutional & day-trade data without fabricating broker branch records."""

    source_name = "exchange_real"

    def fetch_branch_trades(
        self,
        symbol: str,
        trade_date: str,
        total_volume: int,
        close_price: float,
        change_pct: float = 0.0,
    ) -> List[BranchRecord]:
        return []


class FinMindBranchCollector(BaseBranchCollector):
    """Fetches real per-stock broker branch trades via FinMind `TaiwanStockTradingDailyReport`.

    Requires a FinMind Sponsor API token (`data_sources.finmind.api_token`).
    If the token is missing or lacks permission, falls back transparently to `exchange_real` (no fake data).
    """

    source_name = "finmind"

    def __init__(self, api_token: str, timeout: int = 20) -> None:
        self.api_token = api_token.strip()
        self.timeout = timeout
        self._last_error_note = ""

    def fetch_branch_trades(
        self,
        symbol: str,
        trade_date: str,
        total_volume: int,
        close_price: float,
        change_pct: float = 0.0,
    ) -> List[BranchRecord]:
        self._last_error_note = ""
        if not self.api_token:
            self._last_error_note = "未填入 FinMind Token，改用交易所真實籌碼："
            return []

        try:
            resp = requests.get(
                FINMIND_API_URL,
                params={
                    "dataset": "TaiwanStockTradingDailyReport",
                    "data_id": symbol,
                    "start_date": trade_date,
                    "end_date": trade_date,
                    "token": self.api_token,
                },
                timeout=self.timeout,
            )
            resp.raise_for_status()
            payload = resp.json()
            data = payload.get("data", []) if isinstance(payload, dict) else []
            if not data:
                msg = str(payload.get("msg", "")) if isinstance(payload, dict) else ""
                if msg:
                    logger.info("FinMind branch API for %s: %s", symbol, msg)
                    self._last_error_note = f"FinMind 分點未回傳（{msg}），改用交易所真實籌碼："
                return []

            # Aggregate rows per securities_trader_id
            agg: Dict[str, Dict[str, Any]] = {}
            for row in data:
                bid = str(row.get("securities_trader_id", "")).strip()
                bname = str(row.get("securities_trader", bid)).strip()
                if not bid:
                    continue
                buy_sh = int(float(row.get("buy", 0) or 0))
                sell_sh = int(float(row.get("sell", 0) or 0))
                price = float(row.get("price", close_price) or close_price)
                entry = agg.setdefault(
                    bid,
                    {
                        "name": bname,
                        "buy_shares": 0,
                        "sell_shares": 0,
                        "buy_val": 0.0,
                        "sell_val": 0.0,
                    },
                )
                entry["buy_shares"] += buy_sh
                entry["sell_shares"] += sell_sh
                entry["buy_val"] += buy_sh * price
                entry["sell_val"] += sell_sh * price

            records: List[BranchRecord] = []
            for bid, info in agg.items():
                bsh = int(info["buy_shares"])
                ssh = int(info["sell_shares"])
                bp = round(info["buy_val"] / bsh, 2) if bsh > 0 else close_price
                sp = round(info["sell_val"] / ssh, 2) if ssh > 0 else close_price
                records.append(
                    BranchRecord(
                        branch_id=bid,
                        branch_name=str(info["name"]),
                        buy_shares=bsh,
                        sell_shares=ssh,
                        buy_price=bp,
                        sell_price=sp,
                    )
                )
            return records
        except Exception as exc:
            logger.warning("FinMind branch fetch failed for %s: %s", symbol, exc)
            self._last_error_note = "FinMind 分點連線失敗，改用交易所真實籌碼："
            return []

    def analyze_chips(
        self,
        symbol: str,
        trade_date: str,
        total_volume: int,
        day_trade_volume: int,
        close_price: float,
        change_pct: float = 0.0,
        foreign_net: int = 0,
        trust_net: int = 0,
        dealer_net: int = 0,
        short_margin_ratio: float = 0.0,
        tdcc_info: Optional[Dict[str, Any]] = None,
    ) -> ChipAnalysisResult:
        res = super().analyze_chips(
            symbol=symbol,
            trade_date=trade_date,
            total_volume=total_volume,
            day_trade_volume=day_trade_volume,
            close_price=close_price,
            change_pct=change_pct,
            foreign_net=foreign_net,
            trust_net=trust_net,
            dealer_net=dealer_net,
            short_margin_ratio=short_margin_ratio,
            tdcc_info=tdcc_info,
        )
        if res.data_source == "exchange_real" and self._last_error_note:
            res.note = f"{self._last_error_note}{res.note}"
        return res


class BrokerWebBranchCollector(BaseBranchCollector):
    """Free public Sysjust broker web 5-pillar analyzer (`provider: "broker_web"`).

    Fetches multi-window (1D/5D/20D) Top-15 buy/sell branch tables + optional `zco0.djhtm`
    per-stock behavior verification, persists results to SQLite, and falls back honestly to
    `exchange_real` if broker web tables are temporarily unavailable or not yet published.
    """

    source_name = "broker_web"

    def __init__(
        self,
        cfg: Optional[Dict[str, Any]] = None,
        db: Optional[Any] = None,
    ) -> None:
        self.cfg = cfg or {}
        self.db = db
        ds = self.cfg.get("data_sources", {})
        bc = ds.get("branch_collector", {})
        self.windows = [int(w) for w in (bc.get("windows") or [1, 5, 10, 20])]
        self.behavior_verify = bool(bc.get("behavior_verify", True))
        self.behavior_top_n = int(bc.get("behavior_top_n", 3))
        self.behavior_lookback_days = int(bc.get("behavior_lookback_days", 60))
        self.next_day_watchlist = list(bc.get("next_day_branches") or DEFAULT_NEXT_DAY_BRANCHES)
        self.short_swing_watchlist = list(bc.get("short_swing_branches") or DEFAULT_SHORT_SWING_BRANCHES)
        self.retail_watchlist = list(bc.get("retail_branches") or DEFAULT_RETAIL_BRANCHES)
        http = RateLimitedHttpClient(
            min_delay=float(ds.get("rate_limit_min_sec", 1.2)),
            max_delay=float(ds.get("rate_limit_max_sec", 2.4)),
            max_retries=1,
            backoff_seconds=(2,),
            timeout=min(12, int(ds.get("request_timeout_sec", 12))),
        )
        self.client = SysjustBrokerClient(http=http)
        self._offices_map_cache: Optional[Dict[str, Dict[str, str]]] = None

    def _get_offices_map(self) -> Dict[str, Dict[str, str]]:
        if self._offices_map_cache is None:
            self._offices_map_cache = self.db.get_broker_offices_map() if self.db is not None else {}
        return self._offices_map_cache

    def fetch_branch_trades(
        self,
        symbol: str,
        trade_date: str,
        total_volume: int,
        close_price: float,
        change_pct: float = 0.0,
    ) -> List[BranchRecord]:
        tbl = self.client.fetch_zco_window(symbol, trade_date, trade_date)
        if not tbl:
            return []
        out: List[BranchRecord] = []
        for r in tbl.get("buy_rows", []) + tbl.get("sell_rows", []):
            out.append(
                BranchRecord(
                    branch_id=r.branch_id or r.branch_name,
                    branch_name=r.branch_name,
                    buy_shares=r.buy_shares,
                    sell_shares=r.sell_shares,
                    buy_price=close_price,
                    sell_price=close_price,
                )
            )
        return out

    def analyze_chips(
        self,
        symbol: str,
        trade_date: str,
        total_volume: int,
        day_trade_volume: int,
        close_price: float,
        change_pct: float = 0.0,
        foreign_net: int = 0,
        trust_net: int = 0,
        dealer_net: int = 0,
        short_margin_ratio: float = 0.0,
        tdcc_info: Optional[Dict[str, Any]] = None,
    ) -> ChipAnalysisResult:
        analyzed = fetch_and_analyze_symbol_broker_web(
            client=self.client,
            db=self.db,
            symbol=symbol,
            trade_date=trade_date,
            total_volume=total_volume,
            day_trade_volume=day_trade_volume,
            change_pct=change_pct,
            windows=self.windows,
            behavior_verify=self.behavior_verify,
            behavior_top_n=self.behavior_top_n,
            behavior_lookback_days=self.behavior_lookback_days,
            next_day_watchlist=self.next_day_watchlist,
            short_swing_watchlist=self.short_swing_watchlist,
            retail_watchlist=self.retail_watchlist,
            offices_map=self._get_offices_map(),
        )
        if not analyzed:
            return _analyze_from_real_exchange_only(
                total_volume=total_volume,
                day_trade_volume=day_trade_volume,
                foreign_net=foreign_net,
                trust_net=trust_net,
                dealer_net=dealer_net,
                short_margin_ratio=short_margin_ratio,
                fallback_note="公開分點表尚未更新或暫時無法連線（盤後約 17:30 後公布），先改用交易所真實籌碼：",
                tdcc_info=tdcc_info,
            )

        profile = analyzed["profile"]
        safe_vol = max(1, int(total_volume))
        dt_ratio: Optional[float] = (
            min(0.95, max(0.0, int(day_trade_volume) / safe_vol))
            if int(day_trade_volume) > 0
            else None
        )
        nd_ratio = float(profile["next_day"]["ratio"])
        flagged_names = [x["branch_name"] for x in profile["next_day"].get("flagged", [])]
        retail_level = str(profile["retail"].get("level", "NEUTRAL"))
        swing_label = str(profile["swing_main"].get("label", ""))
        conc_5d = profile["swing_main"].get("concentration_5d")
        geo_buyers = profile["geo"].get("buyers", [])

        has_inst = (int(foreign_net) != 0) or (int(trust_net) != 0) or (int(dealer_net) != 0)
        inst_lots = int(round((int(foreign_net) + int(trust_net) + int(dealer_net)) / 1000.0)) if has_inst else None
        foreign_lots = int(round(int(foreign_net) / 1000.0)) if has_inst else None
        trust_lots = int(round(int(trust_net) / 1000.0)) if has_inst else None
        dealer_lots = int(round(int(dealer_net) / 1000.0)) if has_inst else None

        # Overall chip health tag combining 5-pillar portrait
        note_parts: List[str] = []
        if nd_ratio >= 0.15:
            status = "DANGER"
            top_f = profile["next_day"]["flagged"][0] if profile["next_day"]["flagged"] else None
            detail = f"（{top_f['branch_name']}：{top_f['tag']}）" if top_f else ""
            note_parts.append(f"隔日沖佔比 {nd_ratio * 100:.1f}%{detail}，防開高倒貨")
        elif nd_ratio >= 0.09 or (dt_ratio is not None and dt_ratio >= 0.45) or retail_level == "CAUTION_BUY":
            status = "CAUTION"
            if retail_level == "CAUTION_BUY":
                note_parts.append(profile["retail"]["note"])
            else:
                note_parts.append(f"隔日沖 {nd_ratio * 100:.1f}%、籌碼偏浮動")
        elif conc_5d is not None and float(conc_5d) >= 0.04:
            status = "HEALTHY"
            note_parts.append(f"5日主力集中度 {float(conc_5d) * 100:+.1f}%（{swing_label}）")
        else:
            status = "HEALTHY" if nd_ratio < 0.08 else "NEUTRAL"
            note_parts.append(f"隔日沖偏低 ({nd_ratio * 100:.1f}%)，{swing_label}")

        if geo_buyers and not profile["geo"].get("is_taipei_core"):
            gb = "、".join(g["branch_name"] for g in geo_buyers[:2])
            note_parts.append(f"地緣分點({gb})買超")
        for ca in (profile.get("cluster_alerts") or []):
            if ca.get("level") == "WARN":
                note_parts.append(str(ca.get("label", "")))
                if status in ("HEALTHY", "NEUTRAL") and ca.get("kind") == "NEXT_DAY_CLUSTER":
                    status = "CAUTION"
        if retail_level == "WASH_OUT":
            note_parts.append("散戶指標分點賣出洗盤")
        elif retail_level == "WATCH_BUY":
            note_parts.append("散戶指標分點現身留意")

        res = ChipAnalysisResult(
            day_trade_ratio=round(dt_ratio, 4) if dt_ratio is not None else None,
            next_day_trader_ratio=round(nd_ratio, 4),
            status=status,
            note="；".join(note_parts),
            data_source=self.source_name,
            branch_connected=True,
            top_next_day_branches=flagged_names,
            institutional_net_lots=inst_lots,
            foreign_net_lots=foreign_lots,
            trust_net_lots=trust_lots,
            dealer_net_lots=dealer_lots,
            branch_profile=profile,
        )
        return _apply_tdcc_overlay(res, tdcc_info)


class MockBranchCollector(BaseBranchCollector):
    """Deterministic simulated broker branch collector (used for --demo offline verification)."""

    source_name = "mock"

    def fetch_branch_trades(
        self,
        symbol: str,
        trade_date: str,
        total_volume: int,
        close_price: float,
        change_pct: float = 0.0,
    ) -> List[BranchRecord]:
        safe_vol = max(100_000, int(total_volume))
        seed_bytes = hashlib.sha256(f"{symbol}:{trade_date}".encode("utf-8")).digest()
        seed_val = int.from_bytes(seed_bytes[:4], "big") / 0xFFFFFFFF

        records: List[BranchRecord] = []

        is_next_day_heavy = (symbol == "4444") or (change_pct >= 9.2 and seed_val > 0.35)
        is_clean_demo = symbol in ("9999", "8888", "6666", "3333")

        if is_next_day_heavy:
            nd_items = list(KNOWN_NEXT_DAY_BRANCHES.items())[:3]
            weights = [0.11, 0.09, 0.06]
            for (bid, bname), w in zip(nd_items, weights):
                buy_sh = int(safe_vol * w)
                sell_sh = int(buy_sh * 0.08)
                records.append(
                    BranchRecord(
                        branch_id=bid,
                        branch_name=bname,
                        buy_shares=buy_sh,
                        sell_shares=sell_sh,
                        buy_price=round(close_price * 0.995, 2),
                        sell_price=round(close_price * 0.998, 2),
                    )
                )
        elif is_clean_demo:
            bid, bname = ("9268", "凱基-台北")
            buy_sh = int(safe_vol * (0.028 + seed_val * 0.015))
            sell_sh = int(buy_sh * 0.25)
            records.append(
                BranchRecord(
                    branch_id=bid,
                    branch_name=bname,
                    buy_shares=buy_sh,
                    sell_shares=sell_sh,
                    buy_price=round(close_price * 0.992, 2),
                    sell_price=round(close_price * 0.999, 2),
                )
            )
        else:
            nd_ratio = 0.03 + seed_val * 0.11
            bid, bname = ("9268", "凱基-台北")
            buy_sh = int(safe_vol * nd_ratio)
            sell_sh = int(buy_sh * 0.18)
            records.append(
                BranchRecord(
                    branch_id=bid,
                    branch_name=bname,
                    buy_shares=buy_sh,
                    sell_shares=sell_sh,
                    buy_price=round(close_price * 0.994, 2),
                    sell_price=round(close_price * 1.001, 2),
                )
            )

        for idx, (bid, bname) in enumerate(NORMAL_BRANCHES[:5]):
            frac = 0.04 + ((seed_bytes[idx + 4] % 35) / 1000.0)
            buy_sh = int(safe_vol * frac)
            sell_sh = int(buy_sh * (0.45 + (seed_bytes[idx + 10] % 40) / 100.0))
            records.append(
                BranchRecord(
                    branch_id=bid,
                    branch_name=bname,
                    buy_shares=buy_sh,
                    sell_shares=sell_sh,
                    buy_price=round(close_price * 0.996, 2),
                    sell_price=round(close_price * 1.002, 2),
                )
            )

        return records

    def analyze_chips(
        self,
        symbol: str,
        trade_date: str,
        total_volume: int,
        day_trade_volume: int,
        close_price: float,
        change_pct: float = 0.0,
        foreign_net: int = 0,
        trust_net: int = 0,
        dealer_net: int = 0,
        short_margin_ratio: float = 0.0,
        tdcc_info: Optional[Dict[str, Any]] = None,
    ) -> ChipAnalysisResult:
        res = super().analyze_chips(
            symbol=symbol,
            trade_date=trade_date,
            total_volume=total_volume,
            day_trade_volume=day_trade_volume,
            close_price=close_price,
            change_pct=change_pct,
            foreign_net=foreign_net,
            trust_net=trust_net,
            dealer_net=dealer_net,
            short_margin_ratio=short_margin_ratio,
            tdcc_info=tdcc_info,
        )
        # Attach realistic deterministic 5-pillar preview for --demo UI walkthrough
        nd_r = float(res.next_day_trader_ratio or 0.0)
        is_heavy = nd_r >= 0.14
        res.branch_profile = {
            "as_of_date": trade_date,
            "windows_fetched": [1, 5, 20],
            "next_day": {
                "ratio": nd_r,
                "net_lots": int(round((total_volume / 1000.0) * nd_r)),
                "flagged": [
                    {
                        "branch_name": b,
                        "net_lots": max(15, int(round((total_volume / 1000.0) * nd_r * 0.5))),
                        "verdict": "BEHAVIOR_CONFIRMED" if is_heavy else "WATCHLIST",
                        "tag": "本股慣性隔日沖（近期 4/5 次隔日倒貨）" if is_heavy else "隔日沖常客（佔比偏低）",
                        "flip_rate": 0.80 if is_heavy else 0.25,
                        "buy_events": 5 if is_heavy else 4,
                        "next_day_flips": 4 if is_heavy else 1,
                    }
                    for b in (res.top_next_day_branches[:2] or ["凱基-台北"])
                ],
                "exonerated": [],
            },
            "intraday": {
                "active_branches": [
                    {"branch_name": "美林", "buy_lots": 420, "sell_lots": 390, "matched_lots": 390, "round_trip_pct": 96.3},
                    {"branch_name": "摩根大通", "buy_lots": 260, "sell_lots": 210, "matched_lots": 210, "round_trip_pct": 89.4},
                ],
            },
            "swing_main": {
                "label": "主力派發減碼" if is_heavy else "波段主力吸籌",
                "concentration_1d": -0.042 if is_heavy else 0.068,
                "concentration_5d": -0.025 if is_heavy else 0.094,
                "concentration_20d": 0.012 if is_heavy else 0.118,
                "accumulators": [
                    {"branch_name": "台灣摩根士丹利", "net_lots_20d": 1850, "net_lots_5d": 620, "in_1d": True, "buy_purity_pct": 78.5},
                    {"branch_name": "元大-竹科", "net_lots_20d": 940, "net_lots_5d": 310, "in_1d": True, "buy_purity_pct": 82.0},
                ],
            },
            "geo": {
                "company_location": "新竹市東區",
                "is_taipei_core": False,
                "buyers": [{"branch_name": "元大-竹科", "net_lots": 310, "location": "新竹市東區", "exact_district": True, "window": "5日"}],
                "sellers": [],
            },
            "retail": {
                "level": "CAUTION_BUY" if is_heavy else "WASH_OUT",
                "label": "散戶接盤注意" if is_heavy else "散戶洗出",
                "note": (
                    "國泰-敦南站買超（+285 張）且主力集中度轉負，留意散戶接盤風險"
                    if is_heavy
                    else "國泰-敦南、新光站賣超（-340 張）且主力集中度為正，籌碼由散戶流向大戶"
                ),
                "buy_branches": [{"branch_name": "國泰-敦南", "net_lots": 285}] if is_heavy else [],
                "sell_branches": [] if is_heavy else [{"branch_name": "國泰-敦南", "net_lots": -210}, {"branch_name": "新光", "net_lots": -130}],
                "net_lots": 285 if is_heavy else -340,
            },
        }
        return res


class CustomScraperCollector(BaseBranchCollector):
    """Fetches real branch trades from a user-provided HTTP endpoint.

    Falls back honestly to `exchange_real` (NOT mock) if endpoint is empty or unreachable.
    """

    source_name = "custom"

    def __init__(self, endpoint_url: str, timeout: int = 15) -> None:
        self.endpoint_url = endpoint_url.strip()
        self.timeout = timeout

    def fetch_branch_trades(
        self,
        symbol: str,
        trade_date: str,
        total_volume: int,
        close_price: float,
        change_pct: float = 0.0,
    ) -> List[BranchRecord]:
        if not self.endpoint_url:
            logger.warning("CustomScraperCollector endpoint is empty; using real exchange chip data.")
            return []
        try:
            resp = requests.get(
                self.endpoint_url,
                params={"symbol": symbol, "date": trade_date},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            records: List[BranchRecord] = []
            for row in data if isinstance(data, list) else []:
                records.append(
                    BranchRecord(
                        branch_id=str(row["branch_id"]),
                        branch_name=str(row["branch_name"]),
                        buy_shares=int(row["buy_shares"]),
                        sell_shares=int(row["sell_shares"]),
                        buy_price=float(row.get("buy_price", close_price)),
                        sell_price=float(row.get("sell_price", close_price)),
                    )
                )
            return records
        except Exception as exc:
            logger.warning("CustomScraperCollector failed for %s (%s); using real exchange chip data.", symbol, exc)
            return []


def build_branch_collector(
    cfg: Dict[str, Any], demo: bool = False, db: Optional[Any] = None
) -> BaseBranchCollector:
    """Resolve branch collector:
    - In `--demo` mode: always uses MockBranchCollector for deterministic offline walkthrough.
    - In real mode: respects `branch_collector.provider`:
        * "broker_web": Free public Sysjust 5-pillar broker analyzer (1D/5D/20D + behavior + geo + retail alert)
        * "exchange_real" (default): 100% real TWSE/TPEx institutional & day-trade tagging
        * "finmind": real FinMind `TaiwanStockTradingDailyReport` using `finmind.api_token`
        * "custom": user-supplied HTTP JSON endpoint
        * "mock": only if user explicitly selects mock
    """
    if demo:
        return MockBranchCollector()

    ds = cfg.get("data_sources", {})
    bc_cfg = ds.get("branch_collector", {})
    provider = str(bc_cfg.get("provider", "exchange_real")).lower().strip()
    if provider == "broker_web":
        return BrokerWebBranchCollector(cfg=cfg, db=db)
    if provider == "finmind":
        token = str(ds.get("finmind", {}).get("api_token", ""))
        return FinMindBranchCollector(api_token=token)
    if provider == "custom":
        return CustomScraperCollector(endpoint_url=str(bc_cfg.get("custom_endpoint", "")))
    if provider == "mock":
        return MockBranchCollector()
    return ExchangeRealBranchCollector()
