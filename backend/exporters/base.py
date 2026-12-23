"""Standard daily_report.json builder & multi-target exporter dispatcher."""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from strategies.base import MarketWeather, StrategySignal
from .gas_exporter import GasWebhookExporter
from .local_exporter import LocalJsonExporter
from .r2_exporter import CloudflareR2Exporter

logger = logging.getLogger(__name__)


def build_daily_report(
    version: str,
    trade_date: str,
    weather: MarketWeather,
    paper_portfolio: Dict[str, Any],
    picks: List[StrategySignal],
    backtest_summary: Optional[Dict[str, Any]] = None,
    funnel_stats: Optional[Dict[str, Any]] = None,
    water_level_panel: Optional[Dict[str, Any]] = None,
    decision_queue: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Assemble JSON report adhering strictly to daily_report.json specification (backward compatible)."""
    tz_taipei = dt.timezone(dt.timedelta(hours=8))
    generated_at = dt.datetime.now(tz=tz_taipei).isoformat(timespec="seconds")

    report: Dict[str, Any] = {
        "meta": {
            "generated_at": generated_at,
            "trade_date": trade_date,
            "version": version,
            "market_weather": weather.to_meta_dict(),
        },
        "paper_portfolio": paper_portfolio,
        "picks": [p.to_pick_dict() for p in picks],
    }
    if backtest_summary is not None:
        report["backtest_summary"] = backtest_summary
    if funnel_stats is not None:
        report["funnel_stats"] = funnel_stats
    if water_level_panel is not None:
        report["water_level_panel"] = water_level_panel
    if decision_queue is not None:
        report["decision_queue"] = decision_queue
    return report


def export_all(
    report: Dict[str, Any],
    cfg: Dict[str, Any],
    output_dir: str | Path,
) -> Dict[str, Any]:
    """Dispatch report to all enabled exporters (Local File, Cloudflare R2, GAS Webhook)."""
    exp_cfg = cfg.get("exporters", {})
    results: Dict[str, Any] = {}

    # 1. Local JSON Exporter (always writes daily_report.json & rolling 10-day history_index.json)
    local_cfg = exp_cfg.get("local", {})
    if local_cfg.get("enabled", True):
        local_exp = LocalJsonExporter(
            output_dir=output_dir,
            history_keep_days=int(local_cfg.get("history_keep_days", 10)),
        )
        results["local"] = local_exp.export(report)

    # 2. Cloudflare R2 Exporter (optional)
    r2_cfg = exp_cfg.get("cloudflare_r2", {})
    if r2_cfg.get("enabled", False):
        try:
            r2_exp = CloudflareR2Exporter(r2_cfg)
            results["cloudflare_r2"] = r2_exp.export(
                report=report,
                history_index=results.get("local", {}).get("history_index"),
            )
        except Exception as exc:
            logger.exception("Cloudflare R2 export failed")
            results["cloudflare_r2"] = {"ok": False, "error": str(exc)}

    # 3. Google Apps Script Webhook Exporter (optional dual backup)
    gas_cfg = exp_cfg.get("gas_webhook", {})
    if gas_cfg.get("enabled", False):
        try:
            gas_exp = GasWebhookExporter(gas_cfg)
            results["gas_webhook"] = gas_exp.export(report)
        except Exception as exc:
            logger.exception("GAS webhook export failed")
            results["gas_webhook"] = {"ok": False, "error": str(exc)}

    return results
