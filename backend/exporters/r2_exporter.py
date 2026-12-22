"""Cloudflare R2 S3-compatible exporter using boto3."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class CloudflareR2Exporter:
    """Uploads daily_report.json, dated snapshot, and history_index.json to Cloudflare R2."""

    def __init__(self, r2_cfg: Dict[str, Any]) -> None:
        self.account_id = str(r2_cfg.get("account_id", "")).strip()
        self.access_key_id = str(r2_cfg.get("access_key_id", "")).strip()
        self.secret_access_key = str(r2_cfg.get("secret_access_key", "")).strip()
        self.bucket_name = str(r2_cfg.get("bucket_name", "")).strip()
        self.prefix = str(r2_cfg.get("object_prefix", "tw-stock-radar")).strip("/")

    def export(
        self,
        report: Dict[str, Any],
        history_index: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if not all([self.account_id, self.access_key_id, self.secret_access_key, self.bucket_name]):
            raise ValueError("Cloudflare R2 credentials or bucket_name are incomplete.")

        try:
            import boto3
        except ImportError as exc:
            raise RuntimeError("boto3 is required for Cloudflare R2 export; pip install boto3") from exc

        endpoint_url = f"https://{self.account_id}.r2.cloudflarestorage.com"
        s3 = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=self.access_key_id,
            aws_secret_access_key=self.secret_access_key,
            region_name="auto",
        )

        trade_date = str(
            report.get("meta", {}).get("trade_date")
            or report.get("meta", {}).get("generated_at", "")[:10]
        )
        body_bytes = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")

        keys_uploaded = []
        for rel_name in ("daily_report.json", f"daily_report_{trade_date}.json"):
            obj_key = f"{self.prefix}/{rel_name}" if self.prefix else rel_name
            s3.put_object(
                Bucket=self.bucket_name,
                Key=obj_key,
                Body=body_bytes,
                ContentType="application/json; charset=utf-8",
                CacheControl="public, max-age=300",
            )
            keys_uploaded.append(obj_key)

        if history_index is not None:
            idx_key = f"{self.prefix}/history_index.json" if self.prefix else "history_index.json"
            s3.put_object(
                Bucket=self.bucket_name,
                Key=idx_key,
                Body=json.dumps(history_index, ensure_ascii=False, indent=2).encode("utf-8"),
                ContentType="application/json; charset=utf-8",
                CacheControl="public, max-age=300",
            )
            keys_uploaded.append(idx_key)

        logger.info("Uploaded %d objects to Cloudflare R2 bucket %s", len(keys_uploaded), self.bucket_name)
        return {"ok": True, "bucket": self.bucket_name, "keys": keys_uploaded}
