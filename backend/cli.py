"""Cross-platform Typer + Rich interactive & automation CLI for TW-Stock-Radar (with --json-progress GUI bridge)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

from config_loader import load_config
from config_wizard import run_config_wizard
from main import (
    make_progress_emitter,
    run_backtest_pipeline,
    run_daily_pipeline,
    run_sync_history,
    run_sync_themes_pipeline,
    setup_logging,
)

app = typer.Typer(
    name="tw-stock-radar",
    help="TW-Stock-Radar 跨平台台股多空動能與籌碼漏斗分析系統 (Win/Mac/Linux/PVE)",
    add_completion=False,
)
console = Console()


def _render_daily_summary(res: dict) -> None:
    report = res.get("report", {})
    weather = report.get("meta", {}).get("market_weather", {})
    summary = report.get("paper_portfolio", {}).get("summary", {})
    wl = report.get("water_level_panel", {})
    picks = report.get("picks", [])

    wl_line = ""
    if wl and wl.get("judgeable_count"):
        wl_line = (
            f"\n水位總燈：[bold]{wl.get('lit_count', 0)} / {wl.get('judgeable_count', 0)}[/bold] | "
            f"加權指數：{wl.get('taiex_close', 0):,.0f}"
        )

    console.print(
        Panel.fit(
            f"[bold cyan]TW-Stock-Radar 盤後報告[/bold cyan]  ({res.get('trade_date', '')})\n"
            f"大盤環境：[bold]{weather.get('label', '')}[/bold] (允許水位 {weather.get('allowed_exposure_pct', 0)*100:.0f}%)"
            f"{wl_line}\n"
            f"模擬倉淨值：[bold green]{summary.get('total_equity', 0):,.0f} TWD[/bold green] | "
            f"可用現金：{summary.get('available_cash', 0):,.0f} | "
            f"持股水位：{summary.get('exposure_pct', 0)*100:.1f}%",
            border_style="cyan",
        )
    )

    table = Table(title=f"今日策略入選清單 ({len(picks)} 檔)")
    table.add_column("代號", style="bold yellow")
    table.add_column("名稱")
    table.add_column("桶")
    table.add_column("策略")
    table.add_column("收盤價", justify="right")
    table.add_column("漲跌幅", justify="right")
    table.add_column("籌碼指標", justify="right")
    table.add_column("籌碼燈號")
    table.add_column("決策標記")

    for p in picks:
        chip = p.get("chip_analysis", {})
        status = chip.get("status", "UNKNOWN")
        color = (
            "green" if status == "HEALTHY"
            else ("yellow" if status == "CAUTION"
            else ("red" if status == "DANGER" else "dim"))
        )
        nd = chip.get("next_day_trader_ratio")
        dt_val = chip.get("day_trade_ratio")
        if nd is not None:
            chip_metric = f"隔日沖 {float(nd)*100:.1f}%"
        elif dt_val is not None:
            chip_metric = f"當沖 {float(dt_val)*100:.1f}% / 分點未接"
        else:
            chip_metric = "無資料 / 分點未接"
        tags = ", ".join(p.get("decision_tags", []) or []) or str(p.get("direction", ""))
        table.add_row(
            str(p["symbol"]),
            str(p["name"]),
            str(p.get("bucket_label") or p.get("direction", "")),
            str(p["strategy_name"]),
            f"{float(p['close_price']):.2f}",
            f"{float(p['change_percent']):+.2f}%",
            chip_metric,
            f"[{color}]{status}[/{color}]",
            tags,
        )
    console.print(table)


@app.command()
def daily(
    demo: bool = typer.Option(False, "--demo", help="零設定離線 Demo 模式（虛構資料集）"),
    skip_network: bool = typer.Option(False, "--skip-network", help="略過線上抓檔，直接分析本地 SQLite"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 config.yaml 路徑"),
    json_progress: bool = typer.Option(
        False, "--json-progress", help="以 NDJSON 輸出即時進度供 Tauri GUI 讀取"
    ),
) -> None:
    """執行每日盤後選股、券商分點濾網、1,000 萬模擬倉記帳與多軌匯出。"""
    cfg = load_config(config)
    setup_logging(cfg.get("app", {}).get("log_level", "INFO"), json_progress=json_progress)
    res = run_daily_pipeline(
        cfg=cfg,
        demo=demo,
        skip_network=skip_network,
        progress_cb=make_progress_emitter(json_progress),
    )
    if json_progress:
        print(
            json.dumps(
                {
                    "type": "result",
                    "ok": True,
                    "mode": "daily",
                    "trade_date": res.get("trade_date", ""),
                    "picks_count": res.get("picks_count", 0),
                    "output_path": res.get("exports", {}).get("local", {}).get("latest_path", ""),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    else:
        _render_daily_summary(res)


@app.command()
def sync(
    years: Optional[int] = typer.Option(None, "--years", "-y", help="歷史 K 線補齊年數（未指定時讀取 config.yaml）"),
    demo: bool = typer.Option(False, "--demo", help="寫入離線 Demo 測試歷史庫"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 config.yaml 路徑"),
    json_progress: bool = typer.Option(
        False, "--json-progress", help="以 NDJSON 輸出即時進度供 Tauri GUI 讀取"
    ),
) -> None:
    """更新全市場盤後資料並透過 FinMind/yfinance 斷點續傳補齊歷史還原 K 線。"""
    cfg = load_config(config)
    setup_logging(cfg.get("app", {}).get("log_level", "INFO"), json_progress=json_progress)
    res = run_sync_history(
        cfg=cfg,
        years=years,
        demo=demo,
        progress_cb=make_progress_emitter(json_progress),
    )
    if json_progress:
        print(json.dumps({"type": "result", "ok": True, "mode": "sync", "data": res}, ensure_ascii=False), flush=True)
    else:
        console.print(Panel.fit(f"[green]歷史資料庫同步完成[/green]\n{json.dumps(res, ensure_ascii=False, indent=2)}"))


@app.command(name="sync-themes")
def sync_themes(
    force: bool = typer.Option(True, "--force/--no-force", help="強制立即重拉最新細族群（預設強制更新）"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 config.yaml 路徑"),
    json_progress: bool = typer.Option(
        False, "--json-progress", help="以 NDJSON 輸出即時進度供 GUI 讀取"
    ),
) -> None:
    """從官方產業價值鏈 (ic.tpex.org.tw) ＋ MoneyDJ 同步最新細族群與概念股對照表。"""
    cfg = load_config(config)
    setup_logging(cfg.get("app", {}).get("log_level", "INFO"), json_progress=json_progress)
    res = run_sync_themes_pipeline(
        cfg=cfg,
        force=force,
        progress_cb=make_progress_emitter(json_progress),
    )
    if json_progress:
        print(json.dumps({"type": "result", "ok": True, "mode": "sync-themes", "data": res}, ensure_ascii=False), flush=True)
    else:
        console.print(
            Panel.fit(
                f"[bold green]細族群與概念股同步完成[/bold green]\n"
                f"總細族群數：[bold]{res.get('theme_count', 0)}[/bold] 組（成分對應 {res.get('mapping_count', 0):,} 筆）\n"
                f"官方產業鏈 (ic.tpex.org.tw)：{res.get('ic_tpex_rows', 0):,} 筆\n"
                f"MoneyDJ 概念股／細產業：{res.get('moneydj_rows', 0):,} 筆",
                border_style="green",
            )
        )


@app.command()
def backtest(
    years: Optional[int] = typer.Option(None, "--years", "-y", help="回測年數（未指定時讀取 config.yaml）"),
    demo: bool = typer.Option(False, "--demo", help="使用內建 Demo 資料集執行回測"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 config.yaml 路徑"),
    json_progress: bool = typer.Option(
        False, "--json-progress", help="以 NDJSON 輸出即時進度供 Tauri GUI 讀取"
    ),
) -> None:
    """在歷史資料庫上執行含資金上限與交易成本的投資組合回測。"""
    cfg = load_config(config)
    setup_logging(cfg.get("app", {}).get("log_level", "INFO"), json_progress=json_progress)
    res = run_backtest_pipeline(
        cfg=cfg,
        years=years,
        demo=demo,
        progress_cb=make_progress_emitter(json_progress),
    )
    if json_progress:
        print(
            json.dumps(
                {"type": "result", "ok": True, "mode": "backtest", "output_path": res.get("path", ""), "summary": res.get("report", {})},
                ensure_ascii=False,
            ),
            flush=True,
        )
    else:
        rep = res["report"]
        console.print(
            Panel.fit(
                f"[bold magenta]歷史投資組合回測結果[/bold magenta]\n"
                f"區間：{rep['start_date']} ~ {rep['end_date']}\n"
                f"初始本金：{rep['initial_capital']:,.0f} ➔ 最終淨值：[bold]{rep['final_equity']:,.0f}[/bold]\n"
                f"總報酬率：{rep['total_return_pct']*100:+.2f}% | 勝率：{rep['win_rate']*100:.1f}%\n"
                f"賺賠比：{rep['reward_risk_ratio']:.2f} | 獲利因子：{rep['profit_factor']:.2f} | "
                f"最大回撤 (MDD)：{rep['max_drawdown_pct']*100:.2f}%\n"
                f"總交易筆數：{rep['total_trades']} 筆",
                border_style="magenta",
            )
        )
        strat_stats = rep.get("strategy_stats") or {}
        if strat_stats:
            st_table = Table(title="各策略歷史回測績效排行（供決定留用或關閉策略）")
            st_table.add_column("策略名稱", style="bold cyan")
            st_table.add_column("代碼", style="dim")
            st_table.add_column("交易次數", justify="right")
            st_table.add_column("勝率", justify="right")
            st_table.add_column("平均報酬", justify="right")
            st_table.add_column("累計淨損益", justify="right")
            ranked = sorted(
                strat_stats.values(),
                key=lambda x: (float(x.get("total_pnl", 0.0)), float(x.get("win_rate", 0.0))),
                reverse=True,
            )
            for item in ranked:
                pnl = float(item.get("total_pnl", 0.0))
                wr = float(item.get("win_rate", 0.0)) * 100.0
                avg_r = float(item.get("avg_return_pct", 0.0)) * 100.0
                pnl_col = "green" if pnl >= 0 else "red"
                st_table.add_row(
                    str(item.get("strategy_name", "")),
                    str(item.get("strategy_id", "")),
                    str(item.get("trades", 0)),
                    f"{wr:.1f}%",
                    f"{avg_r:+.2f}%",
                    f"[{pnl_col}]{pnl:+,.0f}[/{pnl_col}]",
                )
            console.print(st_table)


@app.command(name="config")
def configure(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 config.yaml 路徑"),
) -> None:
    """啟動對話式設定精靈（自動帶入現有 config.yaml 作為預設值，免手改 YAML）。"""
    raise typer.Exit(code=run_config_wizard(config))


@app.command()
def menu(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 config.yaml 路徑"),
) -> None:
    """啟動跨平台互動式終端機主選單。"""
    while True:
        console.print(
            Panel.fit(
                "[bold cyan]TW-Stock-Radar 互動式控制台[/bold cyan]\n"
                "[1] 一鍵執行 Demo 模式（零設定、免網路跑通全流程）\n"
                "[2] 執行今日盤後選股與模擬倉更新\n"
                "[3] 更新歷史資料庫（證交所/櫃買 ＋ FinMind/yfinance 斷點續傳）\n"
                "[4] 執行歷史投資組合回測 (Demo)\n"
                "[5] 執行歷史投資組合回測 (本地 SQLite)\n"
                "[6] 互動式設定精靈（修改 config.yaml，自動帶入原設定）\n"
                "[7] 更新細族群／概念股表（官方產業鏈 ＋ MoneyDJ）\n"
                "[0] 離開",
                border_style="blue",
            )
        )
        choice = Prompt.ask("請選擇操作項目", choices=["0", "1", "2", "3", "4", "5", "6", "7"], default="1")
        if choice == "0":
            console.print("[dim]已離開 TW-Stock-Radar。[/dim]")
            break
        elif choice == "1":
            daily(demo=True, skip_network=False, config=config, json_progress=False)
        elif choice == "2":
            daily(demo=False, skip_network=False, config=config, json_progress=False)
        elif choice == "3":
            sync(years=None, demo=False, config=config, json_progress=False)
        elif choice == "4":
            backtest(years=2, demo=True, config=config, json_progress=False)
        elif choice == "5":
            backtest(years=None, demo=False, config=config, json_progress=False)
        elif choice == "6":
            run_config_wizard(config)
        elif choice == "7":
            sync_themes(force=True, config=config, json_progress=False)


if __name__ == "__main__":
    app()
