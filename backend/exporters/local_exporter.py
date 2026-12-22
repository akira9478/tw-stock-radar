"""Local filesystem exporter writing daily_report.json and rolling 10-day history_index.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List


class LocalJsonExporter:
    """Exports latest daily_report.json, dated snapshot, and 10-day history_index.json."""

    def __init__(self, output_dir: str | Path, history_keep_days: int = 10) -> None:
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.history_keep_days = max(1, int(history_keep_days))

    def export(self, report: Dict[str, Any]) -> Dict[str, Any]:
        trade_date = str(
            report.get("meta", {}).get("trade_date")
            or report.get("meta", {}).get("generated_at", "")[:10]
        )
        latest_path = self.output_dir / "daily_report.json"
        dated_name = f"daily_report_{trade_date}.json"
        dated_path = self.output_dir / dated_name

        serialized = json.dumps(report, ensure_ascii=False, indent=2)
        latest_path.write_text(serialized, encoding="utf-8")
        dated_path.write_text(serialized, encoding="utf-8")

        # Update rolling 10-day history_index.json
        index_path = self.output_dir / "history_index.json"
        existing: List[Dict[str, Any]] = []
        if index_path.exists():
            try:
                loaded = json.loads(index_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("reports"), list):
                    existing = loaded["reports"]
            except Exception:
                existing = []

        entry = {
            "trade_date": trade_date,
            "generated_at": report.get("meta", {}).get("generated_at", ""),
            "file": dated_name,
            "market_weather": report.get("meta", {}).get("market_weather", {}).get("status", "NEUTRAL"),
            "picks_count": len(report.get("picks", [])),
            "total_equity": report.get("paper_portfolio", {}).get("summary", {}).get("total_equity", 0),
        }

        deduped = [item for item in existing if item.get("trade_date") != trade_date]
        deduped.append(entry)
        deduped.sort(key=lambda x: str(x.get("trade_date", "")), reverse=True)
        trimmed = deduped[: self.history_keep_days]

        history_index = {
            "latest": "daily_report.json",
            "updated_at": report.get("meta", {}).get("generated_at", ""),
            "reports": trimmed,
        }
        index_path.write_text(
            json.dumps(history_index, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        return {
            "ok": True,
            "latest_path": str(latest_path),
            "dated_path": str(dated_path),
            "history_index_path": str(index_path),
            "history_index": history_index,
        }
