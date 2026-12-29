"""Configuration loader for Paul sub-project with deep merge, env overrides, and optional backend channel inheritance."""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

PAUL_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = PAUL_DIR.parent


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _resolve_path(raw: str, base_dir: Path) -> Path:
    p = Path(raw)
    if p.is_absolute():
        return p
    return (base_dir / p).resolve()


def load_paul_config(config_path: Optional[Path | str] = None) -> Dict[str, Any]:
    example_path = PAUL_DIR / "config.example.yaml"
    base_cfg: Dict[str, Any] = {}
    if example_path.is_file():
        base_cfg = yaml.safe_load(example_path.read_text(encoding="utf-8")) or {}

    target = Path(config_path) if config_path else (PAUL_DIR / "config.yaml")
    user_cfg: Dict[str, Any] = {}
    if target.is_file():
        user_cfg = yaml.safe_load(target.read_text(encoding="utf-8")) or {}

    cfg = deep_merge(base_cfg, user_cfg)

    # Optional: inherit Telegram/Discord channels from backend/config.yaml when requested
    noti = cfg.setdefault("notifier", {})
    if noti.get("inherit_backend_channels"):
        backend_cfg_path = REPO_ROOT / "backend" / "config.yaml"
        if backend_cfg_path.is_file():
            try:
                b_cfg = yaml.safe_load(backend_cfg_path.read_text(encoding="utf-8")) or {}
                b_noti = b_cfg.get("plugins", {}).get("notifier", {}) or {}
                for ch in ("telegram", "discord"):
                    if not noti.get(ch, {}).get("enabled") and b_noti.get(ch, {}).get("enabled"):
                        noti[ch] = copy.deepcopy(b_noti[ch])
                        noti["enabled"] = True
            except Exception:
                pass

    # Environment variable overrides
    tg = noti.setdefault("telegram", {})
    dc = noti.setdefault("discord", {})
    if os.environ.get("PAUL_TG_BOT_TOKEN"):
        tg["bot_token"] = os.environ["PAUL_TG_BOT_TOKEN"].strip()
    if os.environ.get("PAUL_TG_CHAT_ID"):
        tg["chat_id"] = os.environ["PAUL_TG_CHAT_ID"].strip()
    if os.environ.get("PAUL_DISCORD_WEBHOOK"):
        dc["webhook_url"] = os.environ["PAUL_DISCORD_WEBHOOK"].strip()

    app_cfg = cfg.setdefault("app", {})
    cfg["_meta"] = {
        "paul_dir": str(PAUL_DIR),
        "config_path": str(target),
        "radar_db_resolved": str(_resolve_path(str(app_cfg.get("radar_db_path", "../output/tw_stock_radar.db")), PAUL_DIR)),
        "paul_db_resolved": str(_resolve_path(str(app_cfg.get("paul_db_path", "./output/paul.db")), PAUL_DIR)),
        "output_dir_resolved": str(_resolve_path(str(app_cfg.get("output_dir", "./output")), PAUL_DIR)),
    }
    return cfg
