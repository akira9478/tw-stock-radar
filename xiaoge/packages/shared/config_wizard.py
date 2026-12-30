"""Interactive conversational configuration wizard for Xiaoge (`python xiaoge/cli.py config`)."""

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

from .config_loader import XIAOGE_DIR, deep_merge

console = Console()


def _mask(secret: str) -> str:
    s = str(secret or "").strip()
    if not s:
        return "未設定"
    return "****" if len(s) <= 8 else f"{s[:4]}...{s[-4:]}"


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


def run_xiaoge_config_wizard(config_path: Optional[Path] = None) -> int:
    target = Path(config_path) if config_path else (XIAOGE_DIR / "config.yaml")
    example = XIAOGE_DIR / "config.example.yaml"
    base_cfg = yaml.safe_load(example.read_text(encoding="utf-8")) if example.is_file() else {}
    existed = target.is_file()
    cfg = deep_merge(base_cfg, yaml.safe_load(target.read_text(encoding="utf-8")) or {}) if existed else copy.deepcopy(base_cfg)

    sc = cfg.setdefault("scanner", {})
    noti = cfg.setdefault("notifier", {})
    tg = noti.setdefault("telegram", {})
    dc = noti.setdefault("discord", {})

    table = Table(title=f"Xiaoge 目前設定總覽（{target}）")
    table.add_column("區塊", style="bold cyan", width=16)
    table.add_column("摘要")
    table.add_row("共用資料庫", f"唯讀掛載：{cfg.get('app', {}).get('radar_db_path', '../output/tw_stock_radar.db')}")
    table.add_row(
        "選股與通道門檻",
        f"5日均額 >= {float(sc.get('min_avg_turnover_twd', 80e6))/1e6:.0f}M | 剛開布林量比 >= {sc.get('bb_vol_ratio_min', 2.0)}x | 春天殖利率 > {sc.get('spring_min_yield_pct', 5.0)}% | 股期價差 >= {sc.get('futures_spread_alert_pct', 1.0)}%",
    )
    table.add_row(
        "推播與劇本",
        f"總開關 {'開' if noti.get('enabled') else '關'} | 附白話劇本 {'開' if noti.get('include_playbook_text', True) else '關'} | 沿用 backend {'開' if noti.get('inherit_backend_channels') else '關'} | TG {'開' if tg.get('enabled') else '關'} | Discord {'開' if dc.get('enabled') else '關'}",
    )
    console.print(Panel.fit("[green]已載入現有 xiaoge/config.yaml[/green]" if existed else "[yellow]首次建立 xiaoge/config.yaml[/yellow]", border_style="cyan"))
    console.print(table)

    if Confirm.ask("修改掃描門檻？", default=not existed):
        turn_m = _ask_float("最小 5 日均成交金額（百萬元，預設 80 = 8,000萬）", round(float(sc.get("min_avg_turnover_twd", 80e6)) / 1e6, 1), 5.0, 5000.0)
        sc["min_avg_turnover_twd"] = int(round(turn_m * 1e6))
        sc["bb_vol_ratio_min"] = _ask_float("剛開布林最低均量比（預設 2.0）", float(sc.get("bb_vol_ratio_min", 2.0)), 1.0, 10.0)
        sc["spring_min_yield_pct"] = _ask_float("春天低基期存股最低殖利率 (%)", float(sc.get("spring_min_yield_pct", 5.0)), 1.0, 30.0)
        sc["futures_spread_alert_pct"] = _ask_float("個股期貨正/逆價差警示門檻 (%)", float(sc.get("futures_spread_alert_pct", 1.0)), 0.3, 10.0)

    if Confirm.ask("設定推播通知（Telegram / Discord）？", default=not existed):
        noti["enabled"] = Confirm.ask("啟用圖卡推播？", default=bool(noti.get("enabled", True)))
        noti["include_playbook_text"] = Confirm.ask("在推播文字中附上每檔白話操作劇本？", default=bool(noti.get("include_playbook_text", True)))
        if noti["enabled"]:
            noti["inherit_backend_channels"] = Confirm.ask(
                "直接沿用 backend/config.yaml 的同一個推播頻道？（選「否」可另設專屬頻道）",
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
    console.print(Panel.fit(f"[bold green]已儲存 Xiaoge 設定至：{target}[/bold green]", border_style="green"))
    return 0
