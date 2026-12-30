"""Interactive conversational configuration wizard for `bot/` (`python bot/cli.py config`)."""

from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Optional

import yaml
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from .config_loader import BOT_DIR, deep_merge

console = Console()


def _mask(s: str) -> str:
    v = str(s or "").strip()
    if not v:
        return "未設定"
    return "****" if len(v) <= 8 else f"{v[:4]}...{v[-4:]}"


def run_bot_config_wizard(config_path: Optional[Path] = None) -> int:
    target = Path(config_path) if config_path else (BOT_DIR / "config.yaml")
    example = BOT_DIR / "config.example.yaml"
    base_cfg = yaml.safe_load(example.read_text(encoding="utf-8")) if example.is_file() else {}
    existed = target.is_file()
    cfg = deep_merge(base_cfg, yaml.safe_load(target.read_text(encoding="utf-8")) or {}) if existed else copy.deepcopy(base_cfg)

    cache_cfg = cfg.setdefault("cache", {})
    tg = cfg.setdefault("telegram", {})

    tbl = Table(title=f"Bot 目前設定總覽（{target}）")
    tbl.add_column("區塊", style="bold cyan", width=16)
    tbl.add_column("摘要")
    tbl.add_row(
        "暫存與清理",
        f"自動清除天數：{cache_cfg.get('retention_days', 30)} 天 | 即時補抓分點：{'開' if cache_cfg.get('fetch_live_branch', True) else '關'} | 即時盤中報價：{'開' if cache_cfg.get('fetch_live_quote', True) else '關'}",
    )
    tbl.add_row(
        "Telegram Bot",
        f"沿用 backend TG：{'開' if tg.get('inherit_backend_telegram', True) else '關'} | Token：{_mask(str(tg.get('bot_token', '')))} | 白名單：{', '.join(str(x) for x in (tg.get('allowed_chat_ids') or [])) or '（沿用或未填）'}",
    )
    console.print(Panel.fit("[green]已載入現有 bot/config.yaml[/green]" if existed else "[yellow]首次建立 bot/config.yaml[/yellow]", border_style="cyan"))
    console.print(tbl)

    if Confirm.ask("修改暫存保留天數與即時抓取設定？", default=not existed):
        while True:
            raw = Prompt.ask("暫存資料與 K 線圖自動刪除天數 (7~90 天，預設 30)", default=str(cache_cfg.get("retention_days", 30))).strip()
            if raw.isdigit() and 7 <= int(raw) <= 90:
                cache_cfg["retention_days"] = int(raw)
                break
            console.print("[yellow]請輸入 7 ~ 90 的整數[/yellow]")
        cache_cfg["fetch_live_branch"] = Confirm.ask("本地無當日分點時，即時補抓 1D/5D/10D 分點？", default=bool(cache_cfg.get("fetch_live_branch", True)))
        cache_cfg["fetch_live_quote"] = Confirm.ask("查詢時向 Yahoo Finance 即時抓取盤中／最新報價？", default=bool(cache_cfg.get("fetch_live_quote", True)))

    if Confirm.ask("設定 Telegram 對話機器人與白名單？", default=not existed):
        tg["inherit_backend_telegram"] = Confirm.ask(
            "自動沿用 backend/config.yaml 的 Telegram Bot Token 與 Chat ID？（推播不衝突，最省事）",
            default=bool(tg.get("inherit_backend_telegram", True)),
        )
        if not tg["inherit_backend_telegram"]:
            tok = Prompt.ask(
                f"Telegram Bot Token [dim](目前：{_mask(str(tg.get('bot_token', '')))}；Enter 保留)[/dim]",
                default="",
                show_default=False,
            ).strip()
            if tok:
                tg["bot_token"] = tok
            cur_ids = ", ".join(str(x) for x in (tg.get("allowed_chat_ids") or []))
            raw_ids = Prompt.ask("允許查詢的 Telegram Chat ID 白名單（逗號分隔）", default=cur_ids).strip()
            tg["allowed_chat_ids"] = [x.strip() for x in raw_ids.split(",") if x.strip()]

    if existed:
        shutil.copy2(target, target.with_suffix(".yaml.bak"))
    target.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    console.print(Panel.fit(f"[bold green]已儲存 Bot 設定至：{target}[/bold green]", border_style="green"))
    return 0
