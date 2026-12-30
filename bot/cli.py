"""CLI entry point for `bot/` — Interactive Stock Diagnosis Telegram Bot (Mode A).

Commands:
  python bot/cli.py serve              # Start 24/7 Telegram long-polling bot (auto 30-day purge)
  python bot/cli.py check 3324         # Run instant single-stock diagnosis + 60D K-line PNG in terminal
  python bot/cli.py check 9999 --demo  # Offline synthetic test
  python bot/cli.py status             # Inspect 3 sibling DBs + bot_cache.db status
  python bot/cli.py cleanup            # Manually purge cache rows & PNGs older than retention_days (30d)
  python bot/cli.py config             # Interactive configuration wizard
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

BOT_DIR = Path(__file__).resolve().parent
if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))

from packages.analyzer import analyze_stock_bundle, build_demo_bundle, format_telegram_report
from packages.chart_renderer import render_diagnosis_chart
from packages.config_loader import load_bot_config
from packages.config_wizard import run_bot_config_wizard
from packages.data_hub import BotDataHub
from packages.telegram_daemon import TelegramBotDaemon

app = typer.Typer(
    name="bot",
    help="台美股隨問即查 Telegram 對話機器人（A版純規則整合引擎 · 30天自動清理快取）",
    add_completion=False,
)
console = Console()


def _setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


@app.command()
def serve(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="指定 bot/config.yaml 路徑"),
) -> None:
    """啟動 24/7 Telegram 對話輪詢機器人（支援即時報價、分點抓取與 30 天自動清理）。"""
    cfg = load_bot_config(config)
    _setup_logging(cfg.get("app", {}).get("log_level", "INFO"))
    hub = BotDataHub(cfg)
    daemon = TelegramBotDaemon(cfg, hub)
    daemon.run_forever()


@app.command()
def check(
    query: str = typer.Argument(..., help="台股代號（如 3324）、中文股名（如 雙鴻）或美股代號（如 NVDA）"),
    demo: bool = typer.Option(False, "--demo", help="使用離線模擬資料測試（不連網）"),
    no_network: bool = typer.Option(False, "--no-network", help="僅讀本地資料庫，不發送即時網路請求"),
    no_chart: bool = typer.Option(False, "--no-chart", help="略過 60 日 K 線圖繪製"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="指定 bot/config.yaml 路徑"),
) -> None:
    """在終端機直接執行單檔個股綜合健檢並產出 60 日 K 線圖。"""
    cfg = load_bot_config(config)
    _setup_logging(cfg.get("app", {}).get("log_level", "INFO"))
    hub = BotDataHub(cfg)

    if demo:
        bundle = build_demo_bundle(symbol=query if query.isdigit() else "9999")
    else:
        meta = hub.resolve_query(query)
        if not meta:
            console.print(f"[red]找不到對應股票：{query}[/red]")
            raise typer.Exit(code=1)
        bundle = hub.gather_stock_bundle(meta, allow_network=(not no_network))

    diag = analyze_stock_bundle(bundle)
    if not diag.get("ok"):
        console.print(f"[red]{diag.get('error', '分析失敗')}[/red]")
        raise typer.Exit(code=1)

    chart_path: Optional[Path] = None
    if not no_chart:
        lookback = int((cfg.get("chart") or {}).get("lookback_days", 60))
        chart_path = render_diagnosis_chart(diag, hub.chart_dir, lookback_days=lookback)

    caption, full_text = format_telegram_report(diag)
    if not demo:
        hub.log_query("cli", query, str(diag["meta"]["symbol"]), str(diag["verdict"]))

    console.print(Panel(caption, title="Telegram 圖卡摘要", border_style="cyan"))
    console.print(Panel(full_text, title="完整白話健檢報告", border_style="green"))
    if chart_path is not None:
        console.print(f"[bold yellow]60 日 K 線圖已輸出：[/bold yellow]{chart_path}")


@app.command()
def status(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="指定 bot/config.yaml 路徑"),
) -> None:
    """查看 3 套子專案資料庫連線狀態與 Bot 自建暫存用量。"""
    cfg = load_bot_config(config)
    hub = BotDataHub(cfg)
    st = hub.get_system_status()

    tbl = Table(title="bot/ 資料整合與快取狀態")
    tbl.add_column("項目", style="bold cyan")
    tbl.add_column("狀態", style="white")
    tbl.add_row("主雷達 (tw_stock_radar.db)", st["radar_db"])
    tbl.add_row("保羅哥 (paul.db)", st["paul_db"])
    tbl.add_row("小哥雷達 (xiaoge.db)", st["xiaoge_db"])
    tbl.add_row("Bot 自建暫存 (bot_cache.db)", st["bot_cache"])
    tbl.add_row("自動保留天數", f"{st['retention_days']} 天（逾期自動刪除並 VACUUM）")
    tg = cfg.get("telegram", {}) or {}
    tbl.add_row("Telegram Token", "已設定" if tg.get("bot_token") else "[red]未設定[/red]")
    tbl.add_row("白名單 Chat IDs", ", ".join(tg.get("allowed_chat_ids") or []) or "[red]未設定[/red]")
    console.print(tbl)


@app.command()
def cleanup(
    days: Optional[int] = typer.Option(None, "--days", "-d", help="覆寫保留天數（預設讀取 config 的 30 天）"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="指定 bot/config.yaml 路徑"),
) -> None:
    """立即清除超過保留天數（預設 30 天）的 Bot 暫存資料庫列與 K 線圖檔。"""
    cfg = load_bot_config(config)
    _setup_logging(cfg.get("app", {}).get("log_level", "INFO"))
    hub = BotDataHub(cfg)
    res = hub.purge_expired(retention_days=days)
    console.print(
        Panel(
            f"保留天數：{res['retention_days']} 天\n"
            f"刪除資料庫暫存列：{res['deleted_rows']} 筆\n"
            f"刪除舊 K 線圖檔：{res['deleted_charts']} 張\n"
            "（註：僅清理 bot/output/，絕對不會動到主雷達 / 保羅哥 / 小哥的資料庫）",
            title="Bot 快取清理完成",
            border_style="green",
        )
    )


@app.command()
def config(
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="指定要編輯的 bot/config.yaml 路徑"),
) -> None:
    """互動式設定精靈（設定 Telegram Token、白名單 Chat ID 與 30 天快取保留天數）。"""
    run_bot_config_wizard(config_path)


if __name__ == "__main__":
    app()
