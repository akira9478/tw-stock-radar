"""Paul Right-Side Momentum Picker CLI (Monorepo sub-project under tw-stock-radar/paul/).

Commands:
  python paul/cli.py tw [--demo] [--skip-network] [--no-push]   # 台股晚報（18:45 排程，唯讀共用 tw_stock_radar.db）
  python paul/cli.py us [--demo] [--skip-network] [--no-push]   # 美股早報（06:30 排程，大錢Top20 + 週K飆股）
  python paul/cli.py notify --mode tw|us                        # 2秒重繪並重推最新圖卡
  python paul/cli.py config                                     # 對話式設定精靈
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

PAUL_DIR = Path(__file__).resolve().parent
if str(PAUL_DIR) not in sys.path:
    sys.path.insert(0, str(PAUL_DIR))

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

from packages.shared.config_loader import load_paul_config
from packages.shared.config_wizard import run_paul_config_wizard
from packages.shared.db_bridge import RadarReadOnlyDB
from packages.shared.notifier import PaulNotifier
from packages.tw_picker.engine import build_demo_tw_report, run_tw_paul_picker
from packages.us_picker.engine import build_demo_us_report, run_us_paul_picker

app = typer.Typer(
    name="paul",
    help="保羅哥右側動能選股引擎（Monorepo 子專案：唯讀共用 tw-stock-radar SQLite ＋ 獨立美股早報與推播圖卡）",
    add_completion=False,
)
console = Console()


def _setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )


def _build_tw_caption(report: Dict[str, Any]) -> str:
    meta = report.get("meta", {})
    reg = report.get("market_regime", {})
    t_reg = reg.get("taiex", {})
    o_reg = reg.get("otc", {})
    tc = report.get("track_counts", {})
    themes = "、".join(t["name"] for t in (report.get("top_themes_in_money") or [])[:4]) or "—"
    top3 = "、".join(f"{p['symbol']}{p['name']}(週{p['weekly_gain_pct']:+.0f}%)" for p in (report.get("picks") or [])[:3]) or "無"
    return (
        f"保羅哥台股晚報 | {meta.get('trade_date', '')}\n"
        f"加權：{t_reg.get('label', '—')} ({float(t_reg.get('change_pct', 0)):+.2f}%) | "
        f"櫃買：{o_reg.get('label', '—')} ({float(o_reg.get('change_pct', 0)):+.2f}%)\n"
        f"大錢聚落：{themes}\n"
        f"選股：{meta.get('picks_count', 0)} 檔（週K飆 {tc.get('WEEKLY_20', 0)} / 月K創高 {tc.get('MONTHLY_HIGH', 0)} / 均線拉回 {tc.get('MA_PULLBACK', 0)}）\n"
        f"焦點：{top3}\n"
        f"附圖：1.大錢金流與法人金額 / 2.右側選股與明日價位"
    )


def _build_us_caption(report: Dict[str, Any]) -> str:
    meta = report.get("meta", {})
    idx_txt = " · ".join(
        f"{x['name']} {float(x.get('change_pct', 0)):+.1f}%"
        for x in (report.get("indices") or [])[:3]
    )
    bo = report.get("breakouts") or []
    top_bo = "、".join(f"{b['symbol']}(週{b['weekly_gain_pct']:+.0f}%)" for b in bo[:4]) or "無"
    tw_links = " / ".join(
        dict.fromkeys(str(t["tw_hint"]).split("/")[0] for t in (report.get("top_themes") or [])[:3] if t.get("tw_hint"))
    ) or "—"
    return (
        f"保羅哥美股大錢早報 | {meta.get('trade_date', '')}\n"
        f"{idx_txt}\n"
        f"週K強勢突破 ({len(bo)} 檔)：{top_bo}\n"
        f"台股早盤優先觀察連動：{tw_links}"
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
def tw(
    demo: bool = typer.Option(False, "--demo", help="使用離線 Demo 資料測試台股 2 張圖卡"),
    skip_network: bool = typer.Option(False, "--skip-network", help="略過更新月營收與櫃買指數，直接讀本地 DB"),
    no_push: bool = typer.Option(False, "--no-push", help="僅產生 JSON 與圖卡，不發送 Telegram/Discord 推播"),
    force: bool = typer.Option(False, "--force", "-f", help="忽略休市／重複交易日防呆，強制重算並推播"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 paul/config.yaml 路徑"),
) -> None:
    """執行保羅哥台股晚報（唯讀共用 tw_stock_radar.db ＋ 2 張深色總覽卡推播）。"""
    cfg = load_paul_config(config)
    _setup_logging(cfg.get("app", {}).get("log_level", "INFO"))
    out_dir = Path(cfg["_meta"]["output_dir_resolved"])
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "paul_tw_report.json"
    marker_path = out_dir / ".last_pushed_tw.txt"

    if not demo and not force:
        radar = RadarReadOnlyDB(cfg["_meta"]["radar_db_resolved"])
        if radar.exists():
            latest_tw = radar.get_latest_trade_date()
            last_pushed = _read_last_pushed_date(marker_path, json_path)
            if latest_tw and latest_tw == last_pushed:
                logging.info("Paul TW skipped: latest trade_date %s already pushed (holiday/no new data).", latest_tw)
                console.print(
                    Panel.fit(
                        f"[bold yellow]保羅哥台股晚報略過推播（休市日或無新交易日資料）[/bold yellow]\n"
                        f"最新交易日仍為：{latest_tw}（先前已推播過；如需強制執行請加 --force）",
                        border_style="yellow",
                    )
                )
                return

    report = build_demo_tw_report() if demo else run_tw_paul_picker(cfg, skip_network=skip_network)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    notifier = PaulNotifier(cfg, out_dir)
    c1 = notifier.render_tw_flows_card(report)
    c2 = notifier.render_tw_picks_card(report, max_picks=int(cfg.get("tw_picker", {}).get("max_picks_on_card", 15)))
    cards = [p for p in (c1, c2) if p is not None]
    push_res = notifier.push_cards(_build_tw_caption(report), cards, dry_run=(no_push or demo))
    if not demo and not no_push and report.get("meta", {}).get("trade_date"):
        marker_path.write_text(str(report["meta"]["trade_date"]), encoding="utf-8")

    tbl = Table(title=f"保羅哥台股選股摘要 ({report['meta']['trade_date']} · 共 {len(report['picks'])} 檔)")
    tbl.add_column("軌道", style="bold cyan")
    tbl.add_column("標的", style="bold yellow")
    tbl.add_column("收盤", justify="right")
    tbl.add_column("週漲", justify="right")
    tbl.add_column("營收加速")
    tbl.add_column("明日 5MA / +7%追強")
    tbl.add_column("防守 (MA10/MA20/週五)")
    for p in report["picks"][:15]:
        lv = p["levels"]
        rev_s = f"加速 ({p['rev_yoy_pct']:+.0f}%)" if p.get("rev_accel") else (f"{p['rev_yoy_pct']:+.0f}%" if p.get("rev_yoy_pct") is not None else "—")
        tbl.add_row(
            p["track_label"],
            f"{p['symbol']} {p['name']}",
            f"{p['close']:.1f}",
            f"{p['weekly_gain_pct']:+.1f}%",
            rev_s,
            f"{lv['ma5_entry']:.1f} / {lv['chase_7pct']:.1f}",
            f"{lv['ma10_stop']:.1f} / {lv['ma20_stop']:.1f} / {lv['last_friday_close']:.1f}",
        )
    console.print(tbl)
    console.print(
        Panel.fit(
            f"[bold green]台股晚報完成[/bold green]\n"
            f"JSON：{json_path}\n"
            f"圖卡：{', '.join(str(p) for p in cards)}\n"
            f"推播：{', '.join(push_res.get('channels', {}).keys()) or '僅本機出圖（未推播）'}",
            border_style="green",
        )
    )


@app.command()
def us(
    demo: bool = typer.Option(False, "--demo", help="使用離線 Demo 資料測試美股早報圖卡"),
    skip_network: bool = typer.Option(False, "--skip-network", help="略過抓取 yfinance，直接分析 paul.db 既有美股資料"),
    no_push: bool = typer.Option(False, "--no-push", help="僅產生 JSON 與圖卡，不發送推播"),
    force: bool = typer.Option(False, "--force", "-f", help="忽略休市／重複交易日防呆，強制重算並推播"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 paul/config.yaml 路徑"),
) -> None:
    """執行保羅哥美股大錢早報（華爾街成交值 Top 20 ＋ 週K強勢突破榜 ＋ 台股聯動提示）。"""
    cfg = load_paul_config(config)
    _setup_logging(cfg.get("app", {}).get("log_level", "INFO"))
    out_dir = Path(cfg["_meta"]["output_dir_resolved"])
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "paul_us_report.json"
    marker_path = out_dir / ".last_pushed_us.txt"
    prev_us_pushed = _read_last_pushed_date(marker_path, json_path)

    report = build_demo_us_report() if demo else run_us_paul_picker(cfg, skip_network=skip_network)
    us_trade_date = str(report.get("meta", {}).get("trade_date") or "").strip()
    if not demo and not force and us_trade_date and us_trade_date == prev_us_pushed:
        logging.info("Paul US skipped: latest US trade_date %s already pushed (US holiday/no new data).", us_trade_date)
        console.print(
            Panel.fit(
                f"[bold yellow]保羅哥美股早報略過推播（美股休市日或無新交易日資料）[/bold yellow]\n"
                f"最新美股交易日仍為：{us_trade_date}（先前已推播過；如需強制執行請加 --force）",
                border_style="yellow",
            )
        )
        return

    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    notifier = PaulNotifier(cfg, out_dir)
    c1 = notifier.render_us_radar_card(report)
    cards = [c1] if c1 is not None else []
    push_res = notifier.push_cards(_build_us_caption(report), cards, dry_run=(no_push or demo))
    if not demo and not no_push and us_trade_date:
        marker_path.write_text(us_trade_date, encoding="utf-8")

    tbl = Table(title=f"保羅哥美股週K強勢突破 ({report['meta']['trade_date']} · {len(report['breakouts'])} 檔)")
    tbl.add_column("代號", style="bold yellow")
    tbl.add_column("標籤", style="bold cyan")
    tbl.add_column("收盤", justify="right")
    tbl.add_column("週漲", justify="right")
    tbl.add_column("成交值", justify="right")
    tbl.add_column("台股連動題材")
    for b in report["breakouts"][:12]:
        tbl.add_row(
            b["symbol"],
            b.get("signal_tag", ""),
            f"${b['close']:.1f}",
            f"{b['weekly_gain_pct']:+.1f}%",
            f"${b['dollar_vol_b']:.1f}B",
            b.get("tw_hint", ""),
        )
    console.print(tbl)
    console.print(
        Panel.fit(
            f"[bold green]美股早報完成[/bold green]\n"
            f"JSON：{json_path}\n"
            f"圖卡：{', '.join(str(p) for p in cards)}\n"
            f"推播：{', '.join(push_res.get('channels', {}).keys()) or '僅本機出圖（未推播）'}",
            border_style="green",
        )
    )


@app.command(name="notify")
def notify_only(
    mode: str = typer.Option("tw", "--mode", "-m", help="重推模式：tw（台股晚報）或 us（美股早報）"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 paul/config.yaml 路徑"),
) -> None:
    """直接讀既有 paul_*_report.json，2 秒內重繪圖卡並推播。"""
    cfg = load_paul_config(config)
    _setup_logging(cfg.get("app", {}).get("log_level", "INFO"))
    out_dir = Path(cfg["_meta"]["output_dir_resolved"])
    m = mode.strip().lower()
    json_path = out_dir / ("paul_us_report.json" if m == "us" else "paul_tw_report.json")
    if not json_path.is_file():
        console.print(f"[red]找不到報告檔：{json_path}[/red]")
        raise typer.Exit(code=1)

    report = json.loads(json_path.read_text(encoding="utf-8"))
    notifier = PaulNotifier(cfg, out_dir)
    if m == "us":
        cards = [p for p in (notifier.render_us_radar_card(report),) if p is not None]
        cap = _build_us_caption(report)
    else:
        cards = [
            p
            for p in (
                notifier.render_tw_flows_card(report),
                notifier.render_tw_picks_card(report, max_picks=int(cfg.get("tw_picker", {}).get("max_picks_on_card", 15))),
            )
            if p is not None
        ]
        cap = _build_tw_caption(report)

    res = notifier.push_cards(cap, cards, dry_run=False)
    console.print(
        Panel.fit(
            f"[bold green]Paul 重繪推播完成 ({m.upper()})[/bold green]\n"
            f"圖卡：{len(cards)} 張 | 通道：{', '.join(res.get('channels', {}).keys()) or '僅本機出圖'}",
            border_style="green",
        )
    )


@app.command(name="config")
def configure(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 paul/config.yaml 路徑"),
) -> None:
    """啟動 Paul 對話式設定精靈（可沿用 backend 推播通道或另設專屬頻道）。"""
    raise typer.Exit(code=run_paul_config_wizard(config))


if __name__ == "__main__":
    app()
