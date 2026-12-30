"""Configuration loader for `bot/` with multi-DB path resolution, backend TG inheritance, and env overrides."""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

BOT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BOT_DIR.parent


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _resolve(raw: str, base_dir: Path) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (base_dir / p).resolve()


def load_bot_config(config_path: Optional[Path | str] = None) -> Dict[str, Any]:
    example_path = BOT_DIR / "config.example.yaml"
    base_cfg = yaml.safe_load(example_path.read_text(encoding="utf-8")) if example_path.is_file() else {}
    target = Path(config_path) if config_path else (BOT_DIR / "config.yaml")
    user_cfg = yaml.safe_load(target.read_text(encoding="utf-8")) or {} if target.is_file() else {}
    cfg = deep_merge(base_cfg, user_cfg)

    tg = cfg.setdefault("telegram", {})
    if tg.get("inherit_backend_telegram"):
        backend_cfg_path = REPO_ROOT / "backend" / "config.yaml"
        if backend_cfg_path.is_file():
            try:
                b_cfg = yaml.safe_load(backend_cfg_path.read_text(encoding="utf-8")) or {}
                b_tg = b_cfg.get("plugins", {}).get("notifier", {}).get("telegram", {}) or {}
                if not str(tg.get("bot_token") or "").strip() and b_tg.get("bot_token"):
                    tg["bot_token"] = str(b_tg["bot_token"]).strip()
                cur_ids = [str(x).strip() for x in (tg.get("allowed_chat_ids") or []) if str(x).strip()]
                if not cur_ids and b_tg.get("chat_id"):
                    tg["allowed_chat_ids"] = [str(b_tg["chat_id"]).strip()]
            except Exception:
                pass

    if os.environ.get("BOT_TG_TOKEN"):
        tg["bot_token"] = os.environ["BOT_TG_TOKEN"].strip()
    if os.environ.get("BOT_TG_CHAT_IDS"):
        tg["allowed_chat_ids"] = [
            x.strip() for x in os.environ["BOT_TG_CHAT_IDS"].split(",") if x.strip()
        ]

    # Normalize allowed_chat_ids to clean strings
    tg["allowed_chat_ids"] = [str(x).strip() for x in (tg.get("allowed_chat_ids") or []) if str(x).strip()]

    app_cfg = cfg.setdefault("app", {})
    cfg["_meta"] = {
        "bot_dir": str(BOT_DIR),
        "config_path": str(target),
        "radar_db_resolved": str(_resolve(str(app_cfg.get("radar_db_path", "../output/tw_stock_radar.db")), BOT_DIR)),
        "paul_db_resolved": str(_resolve(str(app_cfg.get("paul_db_path", "../paul/output/paul.db")), BOT_DIR)),
        "xiaoge_db_resolved": str(_resolve(str(app_cfg.get("xiaoge_db_path", "../xiaoge/output/xiaoge.db")), BOT_DIR)),
        "bot_db_resolved": str(_resolve(str(app_cfg.get("bot_db_path", "./output/bot_cache.db")), BOT_DIR)),
        "output_dir_resolved": str(_resolve(str(app_cfg.get("output_dir", "./output")), BOT_DIR)),
    }
    return cfg
