"""Google Apps Script (GAS) Webhook HTTP POST exporter for dual-backup publishing."""

from __future__ import annotations

import logging
from typing import Any, Dict

import requests

logger = logging.getLogger(__name__)


class GasWebhookExporter:
    """Posts daily_report.json to a deployed Google Apps Script web app (gas/Code.gs)."""

    def __init__(self, gas_cfg: Dict[str, Any], timeout: int = 25) -> None:
        self.webhook_url = str(gas_cfg.get("webhook_url", "")).strip()
        self.auth_token = str(gas_cfg.get("auth_token", "")).strip()
        self.timeout = timeout

    def export(self, report: Dict[str, Any]) -> Dict[str, Any]:
        if not self.webhook_url:
            raise ValueError("GAS webhook_url is empty.")

        payload = {
            "token": self.auth_token,
            "report": report,
        }
        resp = requests.post(
            self.webhook_url,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        try:
            body = resp.json()
        except ValueError:
            body = {"raw": resp.text[:300]}

        logger.info("Published daily_report.json to GAS webhook (HTTP %s)", resp.status_code)
        return {"ok": True, "status_code": resp.status_code, "response": body}
