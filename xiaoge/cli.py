"""Xiaoge Chip-Channel & Action Playbook CLI (Monorepo sub-project under tw-stock-radar/xiaoge/).

Commands:
  python xiaoge/cli.py run [--demo] [--skip-network] [--no-push]   # 每日盤後掃描＋2張卡＋白話操作劇本推播（建議 18:55）
  python xiaoge/cli.py notify                                      # 2 秒重繪並重推最新圖卡與劇本
  python xiaoge/cli.py config                                      # 對話式設定精靈
  python xiaoge/cli.py calc-hedge --lots 100 --delta 0.45          # 賭波動 Delta 對沖口數 & CB 目標價計算機
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

XIAOGE_DIR = Path(__file__).resolve().parent
if str(XIAOGE_DIR) not in sys.path:
    sys.path.insert(0, str(XIAOGE_DIR))

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

from packages.scanner.engine import build_demo_xiaoge_report, run_xiaoge_scanner
from packages.shared.config_loader import load_xiaoge_config
from packages.shared.config_wizard import run_xiaoge_config_wizard
from packages.shared.db_bridge import RadarReadOnlyDB
from packages.shared.notifier import XiaogeNotifier

app = typer.Typer(
    name="xiaoge",
    help="小哥籌碼通道 × 處置股 × 個股期貨 × 白話明日操作劇本系統（唯讀共用 tw_stock_radar.db）",
    add_completion=False,
)
console = Console()


def _setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )


def _read_last_pushed_date(marker_path: Path, report_path: Path) -> Optional[str]:
    if marker_path.is_file():
        val = marker_path.read_text(encoding="utf-8").strip()
        if val:
            return val
    if report_path.is_file():
        try:
            data = json.loads(report_path.read_text(encoding="utf-8"))
            td = str((data.get("meta") or {}).get("trade_date") or "").strip()
            if td:
                return td
        except Exception:
            pass
    return None


@app.command()
def run(
    demo: bool = typer.Option(False, "--demo", help="使用離線 Demo 資料測試 2 張卡片與白話操作劇本"),
    skip_network: bool = typer.Option(False, "--skip-network", help="略過更新殖利率/處置股/內部人/股期，直接讀本地 DB"),
    no_push: bool = typer.Option(False, "--no-push", help="僅產生 JSON 與圖卡，不發送推播"),
    force: bool = typer.Option(False, "--force", "-f", help="忽略休市／重複交易日防呆，強制重算並推播"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 xiaoge/config.yaml 路徑"),
) -> None:
    """執行小哥盤後籌碼通道掃描、處置股與期現價差雷達，輸出 2 張深色卡片＋逐檔白話劇本。"""
    cfg = load_xiaoge_config(config)
    _setup_logging(cfg.get("app", {}).get("log_level", "INFO"))
    out_dir = Path(cfg["_meta"]["output_dir_resolved"])
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "xiaoge_report.json"
    marker_path = out_dir / ".last_pushed_xiaoge.txt"

    if not demo and not force:
        radar = RadarReadOnlyDB(cfg["_meta"]["radar_db_resolved"])
        if radar.db_path.is_file():
            latest_tw = radar.get_latest_trade_date()
            last_pushed = _read_last_pushed_date(marker_path, json_path)
            if latest_tw and latest_tw == last_pushed:
                logging.info("Xiaoge skipped: latest trade_date %s already pushed (holiday/no new data).", latest_tw)
                console.print(
                    Panel.fit(
                        f"[bold yellow]小哥盤後掃描略過推播（休市日或無新交易日資料）[/bold yellow]\n"
                        f"最新交易日仍為：{latest_tw}（先前已推播過；如需強制執行請加 --force）",
                        border_style="yellow",
                    )
                )
                return

    report = build_demo_xiaoge_report(cfg) if demo else run_xiaoge_scanner(cfg, skip_network=skip_network)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    notifier = XiaogeNotifier(cfg, out_dir)
    c1 = notifier.render_long_card(report, max_picks=int(cfg.get("scanner", {}).get("max_picks_per_card", 14)))
    c2 = notifier.render_short_events_card(report)
    cards = [p for p in (c1, c2) if p is not None]
    caption = notifier.build_playbook_caption(report)
    push_res = notifier.push_cards(caption, cards, dry_run=(no_push or demo))
    if not demo and not no_push and report.get("meta", {}).get("trade_date"):
        marker_path.write_text(str(report["meta"]["trade_date"]), encoding="utf-8")

    tbl = Table(title=f"小哥選股與白話操作劇本 ({report['meta']['trade_date']})", show_lines=True)
    tbl.add_column("方向/型態", style="bold cyan", width=13)
    tbl.add_column("標的", style="bold yellow", width=14)
    tbl.add_column("收盤", justify="right", width=9)
    tbl.add_column("明日白話操作建議")
    for p in (report.get("long_picks") or [])[:8] + (report.get("short_picks") or [])[:4]:
        tbl.add_row(
            f"{p['direction']} · {p['strategy_label']}",
            f"{p['symbol']} {p['name']}",
            f"{p['close']:.1f}",
            str(p.get("action", "")),
        )
    console.print(tbl)
    console.print(
        Panel.fit(
            f"[bold green]小哥盤後掃描完成[/bold green]\n"
            f"多方 {len(report.get('long_picks', []))} 檔 | 空方 {len(report.get('short_picks', []))} 檔 | "
            f"處置 {len(report.get('disposal_alerts', []))} 檔 | 股期價差 {len(report.get('futures_alerts', []))} 檔\n"
            f"圖卡：{', '.join(str(p) for p in cards)}\n"
            f"推播：{', '.join(push_res.get('channels', {}).keys()) or '僅本機出圖（未推播）'}",
            border_style="green",
        )
    )


@app.command(name="notify")
def notify_only(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 xiaoge/config.yaml 路徑"),
) -> None:
    """直接讀既有 xiaoge_report.json，2 秒內重繪圖卡並重推白話劇本。"""
    cfg = load_xiaoge_config(config)
    _setup_logging(cfg.get("app", {}).get("log_level", "INFO"))
    out_dir = Path(cfg["_meta"]["output_dir_resolved"])
    json_path = out_dir / "xiaoge_report.json"
    if not json_path.is_file():
        console.print(f"[red]找不到報告檔：{json_path}[/red]")
        raise typer.Exit(code=1)

    report = json.loads(json_path.read_text(encoding="utf-8"))
    notifier = XiaogeNotifier(cfg, out_dir)
    cards = [
        p
        for p in (
            notifier.render_long_card(report, max_picks=int(cfg.get("scanner", {}).get("max_picks_per_card", 14))),
            notifier.render_short_events_card(report),
        )
        if p is not None
    ]
    res = notifier.push_cards(notifier.build_playbook_caption(report), cards, dry_run=False)
    console.print(
        Panel.fit(
            f"[bold green]Xiaoge 重繪推播完成[/bold green]\n"
            f"圖卡：{len(cards)} 張 | 通道：{', '.join(res.get('channels', {}).keys()) or '僅本機出圖'}",
            border_style="green",
        )
    )


@app.command(name="calc-hedge")
def calc_hedge(
    lots: float = typer.Option(..., "--lots", "-l", help="權證張數（每張 1,000 單位）"),
    delta: float = typer.Option(..., "--delta", "-d", help="權證 Delta 值（例如 0.45 或 0.045，請輸入 1 張權證相當之現股張數比例）"),
    cb_price: Optional[float] = typer.Option(None, "--cb-price", help="選填：可轉債 CB 市價（例如 115）"),
    conv_price: Optional[float] = typer.Option(None, "--conv-price", help="選填：可轉債轉換價（例如 80）"),
) -> None:
    """小哥衍生品小計算機：換算「賭波動對沖口數（大股期 / 小股期）」與「CB 轉換目標價」。"""
    equiv_stock_lots = lots * delta
    std_futures = equiv_stock_lots / 2.0      # 大股期 1 口 = 2 張現股
    mini_futures = equiv_stock_lots / 0.1     # 小股期 1 口 = 0.1 張（100股）

    lines = [
        f"權證等效現股部位：[bold cyan]{equiv_stock_lots:.2f} 張[/bold cyan]（{lots:g} 張 × Delta {delta:g}）",
        f"• 標準個股期貨（1口=2張）：建議對沖 [bold yellow]{std_futures:.2f} 口[/bold yellow]（約 {round(std_futures)} 口）",
        f"• 小型個股期貨（1口=0.1張）：建議對沖 [bold yellow]{mini_futures:.1f} 口[/bold yellow]（約 {round(mini_futures)} 口）",
        "[dim]口訣：期貨正價差 -> 空期貨 + 買認購權證；期貨逆價差 -> 買期貨 + 買認售權證（保證金建議備 2 倍以上）。[/dim]",
    ]
    if cb_price is not None and conv_price is not None:
        cb_target = (cb_price / 100.0) * conv_price
        lines.append(
            f"\n[bold magenta]CB 轉換目標價[/bold magenta]：({cb_price:g} ÷ 100) × {conv_price:g} = [bold green]{cb_target:.2f} 元[/bold green]"
        )

    console.print(Panel.fit("\n".join(lines), title="小哥賭波動對沖 & CB 換算計算機", border_style="cyan"))


@app.command(name="config")
def configure(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 xiaoge/config.yaml 路徑"),
) -> None:
    """啟動 Xiaoge 對話式設定精靈。"""
    raise typer.Exit(code=run_xiaoge_config_wizard(config))


if __name__ == "__main__":
    app()
