"""Config & playbook loader for Xiaoge sub-project (with env overrides & optional backend channel inherit)."""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

XIAOGE_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = XIAOGE_DIR.parent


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
    return p if p.is_absolute() else (base_dir / p).resolve()


def load_xiaoge_playbooks(path: Optional[Path | str] = None) -> Dict[str, Dict[str, str]]:
    pb_path = Path(path) if path else (XIAOGE_DIR / "playbooks.yaml")
    if not pb_path.is_file():
        return {}
    raw = yaml.safe_load(pb_path.read_text(encoding="utf-8")) or {}
    return dict(raw.get("playbooks") or {})


def load_xiaoge_config(config_path: Optional[Path | str] = None) -> Dict[str, Any]:
    example_path = XIAOGE_DIR / "config.example.yaml"
    base_cfg: Dict[str, Any] = (
        yaml.safe_load(example_path.read_text(encoding="utf-8")) or {}
        if example_path.is_file()
        else {}
    )
    target = Path(config_path) if config_path else (XIAOGE_DIR / "config.yaml")
    user_cfg: Dict[str, Any] = (
        yaml.safe_load(target.read_text(encoding="utf-8")) or {}
        if target.is_file()
        else {}
    )
    cfg = deep_merge(base_cfg, user_cfg)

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

    tg = noti.setdefault("telegram", {})
    dc = noti.setdefault("discord", {})
    if os.environ.get("XIAOGE_TG_BOT_TOKEN"):
        tg["bot_token"] = os.environ["XIAOGE_TG_BOT_TOKEN"].strip()
    if os.environ.get("XIAOGE_TG_CHAT_ID"):
        tg["chat_id"] = os.environ["XIAOGE_TG_CHAT_ID"].strip()
    if os.environ.get("XIAOGE_DISCORD_WEBHOOK"):
        dc["webhook_url"] = os.environ["XIAOGE_DISCORD_WEBHOOK"].strip()

    app_cfg = cfg.setdefault("app", {})
    cfg["_meta"] = {
        "xiaoge_dir": str(XIAOGE_DIR),
        "config_path": str(target),
        "radar_db_resolved": str(_resolve_path(str(app_cfg.get("radar_db_path", "../output/tw_stock_radar.db")), XIAOGE_DIR)),
        "xiaoge_db_resolved": str(_resolve_path(str(app_cfg.get("xiaoge_db_path", "./output/xiaoge.db")), XIAOGE_DIR)),
        "output_dir_resolved": str(_resolve_path(str(app_cfg.get("output_dir", "./output")), XIAOGE_DIR)),
    }
    cfg["_playbooks"] = load_xiaoge_playbooks()
    return cfg
