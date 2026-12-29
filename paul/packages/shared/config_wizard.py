"""Interactive conversational configuration wizard for Paul (`python paul/cli.py config`)."""

from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Any, Dict, Optional

import yaml
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from .config_loader import PAUL_DIR, deep_merge

console = Console()


def _mask(secret: str) -> str:
    s = str(secret or "").strip()
    if not s:
        return "未設定"
    if len(s) <= 8:
        return "****"
    return f"{s[:4]}...{s[-4:]}"


def _ask_str(label: str, current: str, secret: bool = False) -> str:
    cur = str(current or "").strip()
    if secret:
        val = Prompt.ask(
            f"{label} [dim](目前：{_mask(cur)}；Enter 保留 / clear 清空)[/dim]",
            default="",
            show_default=False,
        ).strip()
        if not val:
            return cur
        return "" if val.lower() == "clear" else val
    val = Prompt.ask(f"{label} [dim](Enter 保留 / clear 清空)[/dim]", default=cur).strip()
    return "" if val.lower() == "clear" else val


def _ask_float(label: str, current: float, min_val: float = 0.0, max_val: float = 1e9) -> float:
    while True:
        raw = Prompt.ask(label, default=f"{current:g}").strip().replace(",", "")
        try:
            v = float(raw)
            if min_val <= v <= max_val:
                return v
        except ValueError:
            pass
        console.print(f"[yellow]請輸入 {min_val:g} ~ {max_val:g} 之間的數字[/yellow]")


def run_paul_config_wizard(config_path: Optional[Path] = None) -> int:
    target = Path(config_path) if config_path else (PAUL_DIR / "config.yaml")
    example = PAUL_DIR / "config.example.yaml"
    base_cfg = yaml.safe_load(example.read_text(encoding="utf-8")) if example.is_file() else {}
    existed = target.is_file()
    cfg = deep_merge(base_cfg, yaml.safe_load(target.read_text(encoding="utf-8")) or {}) if existed else copy.deepcopy(base_cfg)

    tw = cfg.setdefault("tw_picker", {})
    us = cfg.setdefault("us_picker", {})
    noti = cfg.setdefault("notifier", {})
    tg = noti.setdefault("telegram", {})
    dc = noti.setdefault("discord", {})

    table = Table(title=f"Paul 目前設定總覽（{target}）")
    table.add_column("區塊", style="bold cyan", width=16)
    table.add_column("摘要")
    table.add_row("共用資料庫", f"唯讀掛載：{cfg.get('app', {}).get('radar_db_path', '../output/tw_stock_radar.db')}")
    table.add_row(
        "台股選股門檻",
        f"5日均額 >= {float(tw.get('min_avg_turnover_twd', 150e6))/1e8:.1f}億 | 週K飆股 >= {tw.get('weekly_surge_pct', 20)}% | 月K突破 >= {tw.get('monthly_surge_pct', 20)}% | 營收加速 >= {tw.get('revenue_accel_min_yoy_pct', 15)}%",
    )
    table.add_row(
        "美股掃描門檻",
        f"週K強勢 >= {us.get('weekly_surge_pct', 15)}%（飆股 >= {us.get('strong_weekly_pct', 20)}%）| 自訂加追蹤 {len(us.get('extra_symbols') or [])} 檔",
    )
    table.add_row(
        "推播通道",
        f"總開關 {'開' if noti.get('enabled') else '關'} | 沿用 backend 通道 {'開' if noti.get('inherit_backend_channels') else '關'} | TG {'開' if tg.get('enabled') else '關'} | Discord {'開' if dc.get('enabled') else '關'}",
    )
    console.print(Panel.fit("[green]已載入現有 paul/config.yaml[/green]" if existed else "[yellow]首次建立 paul/config.yaml[/yellow]", border_style="cyan"))
    console.print(table)

    if Confirm.ask("修改台股右側選股門檻？", default=not existed):
        turn_yi = _ask_float("最小 5 日均成交金額（單位：億元，預設 1.5 億）", round(float(tw.get("min_avg_turnover_twd", 150e6)) / 1e8, 2), 0.1, 100.0)
        tw["min_avg_turnover_twd"] = int(round(turn_yi * 1e8))
        tw["weekly_surge_pct"] = _ask_float("週 K 飆股漲幅門檻 (%)", float(tw.get("weekly_surge_pct", 20.0)), 5.0, 60.0)
        tw["monthly_surge_pct"] = _ask_float("月 K 首根長紅漲幅門檻 (%)", float(tw.get("monthly_surge_pct", 20.0)), 5.0, 80.0)
        tw["revenue_accel_min_yoy_pct"] = _ask_float("營收加速最低單月 YoY (%)", float(tw.get("revenue_accel_min_yoy_pct", 15.0)), 0.0, 200.0)

    if Confirm.ask("修改美股掃描門檻與自選加追蹤？", default=not existed):
        us["weekly_surge_pct"] = _ask_float("美股週 K 強勢突破門檻 (%)", float(us.get("weekly_surge_pct", 15.0)), 5.0, 60.0)
        cur_extra = ", ".join(us.get("extra_symbols") or [])
        raw_extra = _ask_str("額外追蹤美股代號（逗號分隔，例如 IONQ, SOFI；可留空）", cur_extra)
        us["extra_symbols"] = [x.strip().upper() for x in raw_extra.split(",") if x.strip()]

    if Confirm.ask("設定 Paul 專屬推播通知（Telegram / Discord）？", default=not existed):
        noti["enabled"] = Confirm.ask("啟用圖卡推播？", default=bool(noti.get("enabled", True)))
        if noti["enabled"]:
            noti["inherit_backend_channels"] = Confirm.ask(
                "直接沿用 backend/config.yaml 的同一個 Telegram/Discord 頻道？（選「否」可另設專屬頻道）",
                default=bool(noti.get("inherit_backend_channels", False)),
            )
            if not noti["inherit_backend_channels"]:
                tg["enabled"] = Confirm.ask("啟用 Telegram 推播？", default=bool(tg.get("enabled", False)))
                if tg["enabled"]:
                    tg["bot_token"] = _ask_str("Telegram Bot Token", str(tg.get("bot_token", "")), secret=True)
                    tg["chat_id"] = _ask_str("Telegram Chat ID", str(tg.get("chat_id", "")))
                dc["enabled"] = Confirm.ask("啟用 Discord Webhook 推播？", default=bool(dc.get("enabled", False)))
                if dc["enabled"]:
                    dc["webhook_url"] = _ask_str("Discord Webhook URL", str(dc.get("webhook_url", "")), secret=True)

    if existed:
        shutil.copy2(target, target.with_suffix(".yaml.bak"))
    target.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    console.print(Panel.fit(f"[bold green]已儲存 Paul 設定至：{target}[/bold green]", border_style="green"))
    return 0
