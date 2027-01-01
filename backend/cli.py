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
    run_test_branch_pipeline,
    setup_logging,
)

app = typer.Typer(
    name="tw-stock-radar",
    help="TW-Stock-Radar 跨平台台股多空動能與籌碼漏斗分析系統 (Win/Mac/Linux/PVE)",
    add_completion=False,
)
console = Console()


def _render_daily_summary(res: dict) -> None:
    if res.get("skipped"):
        console.print(
            Panel.fit(
                f"[bold yellow]今日略過執行與推播（休市日或無新交易日資料）[/bold yellow]\n"
                f"最新交易日仍為：{res.get('trade_date', '—')}（先前已處理並推播過）\n"
                f"如需手動強制重跑同一交易日，請加上 [bold]--force[/bold]。",
                border_style="yellow",
            )
        )
        return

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
    force: bool = typer.Option(False, "--force", "-f", help="忽略休市／重複交易日防呆，強制重算並推播"),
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
        force=force,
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


@app.command(name="test-branch")
def test_branch(
    symbol: str = typer.Argument(..., help="股票代號，例如 2330 或 3450"),
    trade_date: Optional[str] = typer.Option(None, "--date", "-d", help="查詢日期 YYYY-MM-DD（預設為本地最新交易日）"),
    demo: bool = typer.Option(False, "--demo", help="使用離線 Demo 資料預覽五維分點版面"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 config.yaml 路徑"),
) -> None:
    """實測單檔個股的「五維免費券商分點分析」（隔日沖行為驗證 / 當沖 / 波段主力 / 地緣 / 散戶注意）。"""
    cfg = load_config(config)
    setup_logging(cfg.get("app", {}).get("log_level", "INFO"), json_progress=False)
    res = run_test_branch_pipeline(cfg=cfg, symbol=symbol, trade_date=trade_date, demo=demo)
    chip = res.get("chip_analysis") or {}
    bp = chip.get("branch_profile")

    console.print(
        Panel.fit(
            f"[bold cyan]{res['symbol']} {res['name']}[/bold cyan]  ({res['trade_date']})\n"
            f"收盤：{res['close_price']:.2f} ({res['change_pct']:+.2f}%) | 成交量：{res['volume_lots']:,} 張\n"
            f"籌碼來源：[bold]{chip.get('data_source', 'exchange_real')}[/bold] | 燈號：[bold]{chip.get('status', 'UNKNOWN')}[/bold]\n"
            f"總評：{chip.get('note', '')}",
            border_style="cyan",
        )
    )

    if not bp:
        console.print("[yellow]未取得公開分點表（可能盤後尚未公布或網路受限；台股券商分點表通常約 17:30 後更新）。[/yellow]")
        return

    tbl = Table(title="五維券商分點健檢結果", show_lines=True)
    tbl.add_column("維度", style="bold cyan", width=16)
    tbl.add_column("判讀與明細")

    # 1. Next-day
    nd = bp.get("next_day") or {}
    nd_lines = [f"隔日沖淨買佔比：{float(nd.get('ratio', 0.0))*100:.1f}%（合計 +{int(nd.get('net_lots', 0)):,} 張）"]
    for item in nd.get("flagged", []):
        nd_lines.append(f"  • {item['branch_name']} (+{item['net_lots']:,}張) — {item['tag']}")
    for ex in nd.get("exonerated", []):
        nd_lines.append(f"  ✓ {ex['branch_name']} (+{ex['net_lots']:,}張) — {ex['note']}")
    tbl.add_row("1. 隔日沖分點", "\n".join(nd_lines))

    # 2. Intraday
    dt_r = chip.get("day_trade_ratio")
    dt_txt = f"官方個股當沖比：{float(dt_r)*100:.1f}%" if dt_r is not None else "官方個股當沖比：無資料"
    intra_lines = [dt_txt]
    for item in (bp.get("intraday") or {}).get("active_branches", []):
        intra_lines.append(
            f"  • {item['branch_name']}：買 {item['buy_lots']:,} / 賣 {item['sell_lots']:,}（沖轉率 {item['round_trip_pct']:.0f}%）"
        )
    tbl.add_row("2. 當沖分點", "\n".join(intra_lines))

    # 3. Swing main force
    sw = bp.get("swing_main") or {}
    c1 = sw.get("concentration_1d")
    c5 = sw.get("concentration_5d")
    c20 = sw.get("concentration_20d")
    fmt_c = lambda v: f"{float(v)*100:+.1f}%" if v is not None else "—"
    sw_lines = [
        f"主力趨勢：[bold]{sw.get('label', '—')}[/bold] | 集中度 1D {fmt_c(c1)} / 5D {fmt_c(c5)} / 20D {fmt_c(c20)}"
    ]
    for acc in sw.get("accumulators", []):
        sw_lines.append(
            f"  • {acc['branch_name']}：5D {acc.get('net_lots_5d') or 0:+,} / 20D {acc.get('net_lots_20d') or 0:+,} 張（買超純度 {acc.get('buy_purity_pct', 0):.0f}%）"
        )
    tbl.add_row("3. 波段主力", "\n".join(sw_lines))

    # 4. Geo
    geo = bp.get("geo") or {}
    loc_txt = geo.get("company_location") or "尚未取得公司登記地址（請先執行一次 daily 同步）"
    tp_note = "（雙北商業核心區，僅供參考）" if geo.get("is_taipei_core") else ""
    geo_lines = [f"公司所在地：{loc_txt}{tp_note}"]
    for gb in geo.get("buyers", []):
        geo_lines.append(f"  ▲ 地緣買超：{gb['branch_name']}（{gb['location']}，{gb['window']} {gb['net_lots']:+,} 張）")
    for gs in geo.get("sellers", []):
        geo_lines.append(f"  ▼ 地緣賣超：{gs['branch_name']}（{gs['location']}，{gs['window']} {gs['net_lots']:+,} 張）")
    if not geo.get("buyers") and not geo.get("sellers"):
        geo_lines.append("  • 前 15 大無同區地緣分點上榜")
    tbl.add_row("4. 地緣分點", "\n".join(geo_lines))

    # 5. Retail
    ret = bp.get("retail") or {}
    r_lvl = str(ret.get("level", "NEUTRAL"))
    r_col = "red" if r_lvl == "CAUTION_BUY" else ("yellow" if r_lvl == "WATCH_BUY" else ("green" if r_lvl == "WASH_OUT" else "dim"))
    ret_lines = [f"[{r_col}]{ret.get('label', '中性')}[/{r_col}]：{ret.get('note', '')}"]
    tbl.add_row("5. 散戶指標", "\n".join(ret_lines))

    # 6. Same-type Cluster Alerts
    c_alerts = bp.get("cluster_alerts") or []
    if c_alerts:
        ca_lines = []
        for ca in c_alerts:
            col = "yellow" if ca.get("level") == "WARN" else "green"
            ca_lines.append(f"[{col}]{ca.get('label', '')}[/{col}]：{ca.get('note', '')}")
        tbl.add_row("同類群聚警示", "\n".join(ca_lines))

    console.print(tbl)


@app.command(name="notify")
def notify_only(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="自訂 config.yaml 路徑"),
) -> None:
    """直接讀取現有 output/daily_report.json，2 秒內重新繪製總覽圖卡並推播（不重抓行情、不重跑選股與模擬倉）。"""
    from database import RadarDatabase
    from plugins.notifier import HeadlessChartNotifier

    cfg = load_config(config)
    setup_logging(cfg.get("app", {}).get("log_level", "INFO"), json_progress=False)
    out_dir = Path(cfg["_meta"]["output_dir_resolved"])
    report_path = out_dir / "daily_report.json"
    if not report_path.is_file():
        console.print(f"[red]找不到報告檔：{report_path}，請先執行一次 daily。[/red]")
        raise typer.Exit(code=1)

    report = json.loads(report_path.read_text(encoding="utf-8"))
    db = RadarDatabase(Path(cfg["_meta"]["db_path_resolved"]))
    notifier = HeadlessChartNotifier(cfg=cfg, output_dir=out_dir)
    res = notifier.notify(db=db, report=report)
    if res.get("skipped"):
        console.print("[yellow]config.yaml 尚未啟用 plugins.notifier.enabled，略過繪圖與推播。[/yellow]")
        return

    channels = ", ".join(res.get("channels", {}).keys()) or "僅本機出圖（未啟用 TG/Discord）"
    console.print(
        Panel.fit(
            f"[bold green]重繪並推播完成[/bold green]\n"
            f"報告日期：{report.get('meta', {}).get('trade_date', '')}\n"
            f"出圖數量：{len(res.get('charts_rendered', []))} 張\n"
            f"推播通道：{channels}",
            border_style="green",
        )
    )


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
