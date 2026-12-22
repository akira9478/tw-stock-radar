"""Broker branch chip analysis using Strategy Pattern (BaseBranchCollector / MockBranchCollector / CustomScraperCollector)."""

from __future__ import annotations

import abc
import hashlib
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

# Well-known Taiwan next-day trader ("隔日沖") broker branches for demonstration & rule engine
KNOWN_NEXT_DAY_BRANCHES: Dict[str, str] = {
    "9268": "凱基-台北",
    "9216": "凱基-松山",
    "9658": "富邦-嘉義",
    "981E": "元大-土城永寧",
    "9A9Y": "永豐金-松山",
    "8888": "國泰-敦南",
}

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
    """Computed chip structure metrics separating day-trade from next-day trader concentration."""

    day_trade_ratio: float
    next_day_trader_ratio: float
    status: str  # "HEALTHY", "CAUTION", "DANGER"
    note: str
    top_next_day_branches: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "day_trade_ratio": round(self.day_trade_ratio, 4),
            "next_day_trader_ratio": round(self.next_day_trader_ratio, 4),
            "status": self.status,
            "note": self.note,
        }


class BaseBranchCollector(abc.ABC):
    """Abstract base interface for broker branch chip collectors."""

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
    ) -> ChipAnalysisResult:
        """Compute day-trade separation, next-day trader concentration ratio, and traffic-light status."""
        records = self.fetch_branch_trades(
            symbol=symbol,
            trade_date=trade_date,
            total_volume=total_volume,
            close_price=close_price,
            change_pct=change_pct,
        )

        safe_vol = max(1, int(total_volume))
        # Separate day-trade volume: prefer official exchange day_trade_volume, fallback to branch matched shares
        branch_intraday = sum(r.intraday_matched_shares for r in records)
        effective_day_trade = day_trade_volume if day_trade_volume > 0 else branch_intraday
        day_trade_ratio = min(0.95, max(0.0, effective_day_trade / safe_vol))

        # Next-day trader net-buy concentration (excluding intraday round-trip shares)
        non_day_trade_vol = max(1, safe_vol - int(effective_day_trade * 0.5))
        next_day_net_buy = 0
        flagged_branches: List[str] = []
        for rec in records:
            is_next_day = rec.branch_id in KNOWN_NEXT_DAY_BRANCHES or any(
                tag in rec.branch_name for tag in ("凱基-台北", "富邦-嘉義", "土城永寧", "凱基-松山")
            )
            if is_next_day and rec.net_buy_shares > 0:
                next_day_net_buy += rec.net_buy_shares
                flagged_branches.append(rec.branch_name)

        next_day_ratio = min(0.95, max(0.0, next_day_net_buy / non_day_trade_vol))

        if next_day_ratio >= 0.15:
            status = "DANGER"
            branch_txt = "、".join(flagged_branches[:3]) or "隔日沖主力分點"
            note = f"隔日沖分點（{branch_txt}）淨買佔比高達 {next_day_ratio * 100:.1f}%，慎防隔日開高倒貨"
        elif next_day_ratio >= 0.09 or day_trade_ratio >= 0.45:
            status = "CAUTION"
            note = (
                f"隔日沖佔比 {next_day_ratio * 100:.1f}%、當沖比 {day_trade_ratio * 100:.1f}%，"
                "短線籌碼略顯浮動，建議控管部位"
            )
        else:
            status = "HEALTHY"
            note = "隔日沖分點佔比極低，波段與法人籌碼結構穩定"

        return ChipAnalysisResult(
            day_trade_ratio=round(day_trade_ratio, 4),
            next_day_trader_ratio=round(next_day_ratio, 4),
            status=status,
            note=note,
            top_next_day_branches=flagged_branches,
        )


class MockBranchCollector(BaseBranchCollector):
    """Deterministic mock broker branch collector for offline testing & filter verification.

    Generates realistic branch records including concentrated next-day trader cases
    (e.g., limit-up stocks or fictional trap symbols like '4444').
    """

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

        # Force high next-day trader concentration on limit-up spikes or known demo trap symbol '4444'
        is_next_day_heavy = (symbol == "4444") or (change_pct >= 9.2 and seed_val > 0.35)
        is_clean_demo = symbol in ("9999", "8888", "6666", "3333")

        if is_next_day_heavy:
            # Concentrated next-day trader buying (~22% - 28% net buy)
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
            # Healthy low next-day ratio (~2.5% - 4.5%)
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
            # Realistic distribution between 3% and 14%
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

        # Add normal institutional / domestic branches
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


class CustomScraperCollector(BaseBranchCollector):
    """Extension hook for user-provided broker branch scraper endpoint.

    Expects JSON response:
    [{"branch_id": "...", "branch_name": "...", "buy_shares": 100000,
      "sell_shares": 10000, "buy_price": 100.0, "sell_price": 101.0}, ...]
    """

    def __init__(self, endpoint_url: str, timeout: int = 15) -> None:
        self.endpoint_url = endpoint_url.strip()
        self.timeout = timeout
        self._fallback = MockBranchCollector()

    def fetch_branch_trades(
        self,
        symbol: str,
        trade_date: str,
        total_volume: int,
        close_price: float,
        change_pct: float = 0.0,
    ) -> List[BranchRecord]:
        if not self.endpoint_url:
            logger.warning("CustomScraperCollector endpoint is empty; falling back to MockBranchCollector.")
            return self._fallback.fetch_branch_trades(
                symbol, trade_date, total_volume, close_price, change_pct
            )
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
            logger.warning("CustomScraperCollector failed for %s (%s); using MockBranchCollector.", symbol, exc)
            return self._fallback.fetch_branch_trades(
                symbol, trade_date, total_volume, close_price, change_pct
            )


def build_branch_collector(cfg: Dict[str, Any]) -> BaseBranchCollector:
    bc_cfg = cfg.get("data_sources", {}).get("branch_collector", {})
    provider = str(bc_cfg.get("provider", "mock")).lower()
    if provider == "custom":
        return CustomScraperCollector(endpoint_url=str(bc_cfg.get("custom_endpoint", "")))
    return MockBranchCollector()
