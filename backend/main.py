"""Core pipeline orchestrator for TW-Stock-Radar (supports --demo offline zero-config execution & --json-progress)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional

# Ensure backend directory is importable regardless of current working directory
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from backtest.engine import PortfolioBacktester
from collectors.demo_data import seed_demo_database
from collectors.exright_collector import ExRightCollector
from collectors.history_collector import HistoryCollector
from collectors.http_client import RateLimitedHttpClient
from collectors.industry_flows_collector import (
    IndustryAndFlowsCollector,
    seed_demo_industries_and_flows,
)
from collectors.macro_collector import MacroCollector, seed_demo_macro_series
from collectors.market_collector import MarketCollector
from collectors.tdcc_collector import TdccCollector, seed_demo_tdcc
from collectors.themes_collector import ThemesCollector, seed_demo_themes
from config_loader import load_config
from database import RadarDatabase
from exporters.base import build_daily_report, export_all
from plugins.notifier import HeadlessChartNotifier
from portfolio.paper_engine import PaperPortfolioEngine
from strategies.base import analyze_market_weather
from strategies.decision_queue import evaluate_decision_queue
from strategies.registry import StrategyRunner
from strategies.water_level import build_water_level_panel


def _ensure_utf8_stdio() -> None:
    """Force UTF-8 stdout/stderr on Windows (avoids cp1252/cp950 UnicodeEncodeError & keeps Tauri IPC UTF-8)."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def setup_logging(level: str = "INFO", json_progress: bool = False) -> None:
    stream = sys.stderr if json_progress else sys.stdout
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=stream,
        force=True,
    )


def make_progress_emitter(json_progress: bool) -> Callable[[str, int, str], None]:
    """Emit structured JSON progress lines on stdout when --json-progress is active (for Tauri GUI)."""

    def emit(stage: str, percent: int, message: str) -> None:
        if json_progress:
            payload = {
                "type": "progress",
                "stage": stage,
                "percent": max(0, min(100, int(percent))),
                "message": message,
            }
            print(json.dumps(payload, ensure_ascii=False), flush=True)
        else:
            print(f"[{stage}] {percent:3d}% - {message}", flush=True)

    return emit


def run_test_branch_pipeline(
    cfg: Dict[str, Any],
    symbol: str,
    trade_date: Optional[str] = None,
    demo: bool = False,
) -> Dict[str, Any]:
    """Run 5-pillar broker branch diagnostics on a single stock (`cli.py test-branch <symbol>`)."""
    from collectors.branch_collector import BrokerWebBranchCollector, MockBranchCollector

    db_path = Path(cfg["_meta"]["db_path_resolved"])
    out_dir = Path(cfg["_meta"]["output_dir_resolved"])
    if demo:
        db_path = out_dir / "tw_stock_radar_demo.db"
    db = RadarDatabase(db_path)

    sym = str(symbol).strip().upper()
    if demo:
        latest_d = seed_demo_database(db, trading_days=60)
        t_date = trade_date or latest_d
        bar = db.get_price_bar(sym, t_date)
        if not bar:
            sym = "9999"
            bar = db.get_price_bar(sym, t_date)
        collector = MockBranchCollector()
    else:
        http = _build_http_client(cfg)
        try:
            ind_flows = IndustryAndFlowsCollector(db=db, http=http)
            ind_flows.sync_industries(force=False)
            ind_flows.sync_broker_offices(force=False)
        except Exception as exc:
            logging.debug("Geo metadata prep skipped in test-branch: %s", exc)
        t_date = trade_date or db.get_latest_trade_date() or dt.date.today().isoformat()
        bar = db.get_price_bar(sym, t_date)
        if not bar:
            hist_df = db.get_symbol_history_df(sym, end_date=t_date, limit=1)
            if not hist_df.empty:
                last_r = hist_df.iloc[-1]
                bar = last_r.to_dict()
                if not trade_date:
                    t_date = str(last_r["trade_date"])
        collector = BrokerWebBranchCollector(cfg=cfg, db=db)

    total_vol = int(bar["volume"]) if bar else 10_000_000
    dt_vol = int(bar.get("day_trade_volume", 0)) if bar else 0
    close_p = float(bar["close"]) if bar else 100.0
    chg_p = float(bar.get("change_pct", 0.0)) if bar else 0.0
    tdcc_info = db.get_tdcc_summary(sym, as_of_date=t_date)

    chip = collector.analyze_chips(
        symbol=sym,
        trade_date=t_date,
        total_volume=total_vol,
        day_trade_volume=dt_vol,
        close_price=close_p,
        change_pct=chg_p,
        tdcc_info=tdcc_info,
    )
    stocks = db.get_all_stocks()
    s_meta = stocks.get(sym, {})
    return {
        "ok": True,
        "symbol": sym,
        "name": str(s_meta.get("name", sym)),
        "trade_date": t_date,
        "close_price": close_p,
        "change_pct": chg_p,
        "volume_lots": int(round(total_vol / 1000.0)),
        "chip_analysis": chip.to_dict(),
    }


def _build_http_client(cfg: Dict[str, Any]) -> RateLimitedHttpClient:
    ds = cfg.get("data_sources", {})
    return RateLimitedHttpClient(
        min_delay=float(ds.get("rate_limit_min_sec", 1.5)),
        max_delay=float(ds.get("rate_limit_max_sec", 3.0)),
        max_retries=int(ds.get("max_retries", 3)),
        backoff_seconds=ds.get("backoff_seconds", [10, 30, 60]),
        timeout=int(ds.get("request_timeout_sec", 20)),
    )


def run_sync_history(
    cfg: Dict[str, Any],
    years: Optional[int] = None,
    demo: bool = False,
    progress_cb: Optional[Callable[[str, int, str], None]] = None,
) -> Dict[str, Any]:
    use_years = int(years if years is not None else cfg.get("data_sources", {}).get("history_years", 2))
    use_years = max(1, min(10, use_years))

    db_path = Path(cfg["_meta"]["db_path_resolved"])
    out_dir = Path(cfg["_meta"]["output_dir_resolved"])
    if demo:
        db_path = out_dir / "tw_stock_radar_demo.db"
    db = RadarDatabase(db_path)

    if demo:
        if progress_cb:
            progress_cb("sync", 20, "Demo 模式：正在寫入虛構歷史測試資料集...")
        latest = seed_demo_database(db, trading_days=max(120, use_years * 120))
        if progress_cb:
            progress_cb("sync", 100, f"Demo 歷史資料庫建立完成（最新交易日：{latest}）")
        return {"ok": True, "demo": True, "latest_trade_date": latest}

    http = _build_http_client(cfg)
    market = MarketCollector(db=db, http=http, progress_cb=progress_cb)
    daily_stats = market.sync_daily_market()

    ds = cfg.get("data_sources", {})
    history = HistoryCollector(
        db=db,
        http=http,
        finmind_token=str(ds.get("finmind", {}).get("api_token", "")),
        use_finmind=bool(ds.get("finmind", {}).get("enabled", True)),
        use_yfinance=bool(ds.get("yfinance", {}).get("enabled", True)),
        progress_cb=progress_cb,
    )
    start_date = (dt.date.today() - dt.timedelta(days=use_years * 365)).isoformat()
    taiex_written = history.sync_taiex_history(start_date=start_date)

    # Also sync international macro series (~2-4 seconds batch) for the Water-Level Panel
    try:
        MacroCollector(db=db, http=http, progress_cb=progress_cb).sync_macro_series(
            years=max(2, min(5, use_years))
        )
    except Exception as exc:
        logging.warning("Macro series sync skipped during history sync: %s", exc)

    # Prioritize liquid stocks (at least 35% of global min_avg_turnover_twd, sorted by turnover desc)
    min_turn_cfg = float(cfg.get("global_filters", {}).get("min_avg_turnover_twd", 50_000_000))
    sync_min_turnover = max(15_000_000.0, min_turn_cfg * 0.35)
    symbol_pairs = db.get_liquid_stocks(min_turnover_twd=sync_min_turnover, limit=500)

    # Gentle pacing for longer historical ranges (5~10 years) to avoid rate limits
    batch_size = 25 if use_years >= 5 else 40
    batch_delay = (2.0, 3.5) if use_years >= 5 else (1.5, 2.5)
    if progress_cb:
        progress_cb(
            "history_sync",
            24,
            f"已篩選出 {len(symbol_pairs)} 檔活躍股（成交金額 >= {sync_min_turnover/1e6:.0f}M），"
            f"以溫和節奏批次補齊近 {use_years} 年 K 線（每批 {batch_size} 檔、支援斷點續傳）...",
        )

    hist_stats = history.sync_symbols_history(
        symbol_pairs,
        start_date=start_date,
        batch_size=batch_size,
        batch_delay_range=batch_delay,
    )
    try:
        ind_flows = IndustryAndFlowsCollector(db=db, http=http, progress_cb=progress_cb)
        ind_flows.sync_industries(force=False)
        recent_dates = db.get_trade_dates(limit=70)
        if recent_dates:
            ind_flows.sync_market_daily_flows(recent_dates, max_backfill_days=70)
    except Exception as exc:
        logging.warning("Industry/flows backfill failed (non-fatal): %s", exc)
    try:
        ThemesCollector(db=db, http=http, progress_cb=progress_cb).sync_all_themes(force=False)
    except Exception as exc:
        logging.warning("Fine themes sync failed (non-fatal): %s", exc)
    coverage = db.get_history_coverage_stats()
    if progress_cb:
        progress_cb(
            "done",
            100,
            f"歷史資料庫（{use_years} 年）同步完成！加權指數 {coverage['taiex_days']} 天、"
            f"具備完整 K 線活躍股 {coverage['ready_symbols_count']} 檔（本次寫入 {hist_stats['rows_written']:,} 筆）",
        )
    return {
        "ok": True,
        "years": use_years,
        "daily_stats": daily_stats,
        "taiex_rows": taiex_written,
        "history_stats": hist_stats,
        "coverage": coverage,
    }


def run_sync_themes_pipeline(
    cfg: Dict[str, Any],
    force: bool = True,
    progress_cb: Optional[Callable[[str, int, str], None]] = None,
) -> Dict[str, Any]:
    """Sync fine-grained sub-industries & concept themes from official ic.tpex.org.tw + MoneyDJ."""
    db = RadarDatabase(cfg["_meta"]["db_path_resolved"])
    http = _build_http_client(cfg)
    collector = ThemesCollector(db=db, http=http, progress_cb=progress_cb)
    stats = collector.sync_all_themes(force=force)
    return {"ok": True, **stats}


def run_backtest_pipeline(
    cfg: Dict[str, Any],
    years: Optional[int] = None,
    demo: bool = False,
    progress_cb: Optional[Callable[[str, int, str], None]] = None,
) -> Dict[str, Any]:
    db = RadarDatabase(cfg["_meta"]["db_path_resolved"])
    if demo:
        seed_demo_database(db, trading_days=140)

    backtester = PortfolioBacktester(cfg)
    report = backtester.run(db=db, years=years, progress_cb=progress_cb)
    out_dir = Path(cfg["_meta"]["output_dir_resolved"])
    out_dir.mkdir(parents=True, exist_ok=True)
    bt_path = out_dir / "backtest_report.json"
    bt_dict = report.to_dict()
    bt_path.write_text(json.dumps(bt_dict, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "path": str(bt_path), "report": bt_dict}


def _read_existing_report_date(report_path: Path) -> Optional[str]:
    if not report_path.is_file():
        return None
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
        td = str((data.get("meta") or {}).get("trade_date") or "").strip()
        return td or None
    except Exception:
        return None


def run_daily_pipeline(
    cfg: Dict[str, Any],
    demo: bool = False,
    skip_network: bool = False,
    force: bool = False,
    progress_cb: Optional[Callable[[str, int, str], None]] = None,
) -> Dict[str, Any]:
    """Execute full daily funnel:
    1. Sync market data (or seed deterministic fictional dataset in --demo mode)
    2. Analyze Market Weather thermometer (TAIEX vs MA20/MA60)
    3. Run historical backtest win-rates & pluggable long/short strategies + broker branch chip filter
    4. Run automated 10M TWD PaperPortfolioEngine (replay recent days in --demo to populate full ledger)
    5. Export daily_report.json & history_index.json (Local / R2 / GAS) + optional headless chart notifier
    """
    db_path = Path(cfg["_meta"]["db_path_resolved"])
    out_dir = Path(cfg["_meta"]["output_dir_resolved"])
    if demo:
        # Isolate demo DB so user's real SQLite ledger is never polluted
        db_path = out_dir / "tw_stock_radar_demo.db"

    db = RadarDatabase(db_path)

    if demo:
        if progress_cb:
            progress_cb("init", 10, "啟動零設定 --demo 模式：建立虛構台股測試資料庫...")
        db.clear_paper_ledger()
        latest_date = seed_demo_database(db, trading_days=120)
        seed_demo_macro_series(db, db.get_trade_dates())
        seed_demo_tdcc(db, latest_date)
        seed_demo_industries_and_flows(db, db.get_trade_dates())
        seed_demo_themes(db)
    else:
        if not skip_network:
            http = _build_http_client(cfg)
            market = MarketCollector(db=db, http=http, progress_cb=progress_cb)
            market.sync_daily_market()
            latest_after_mkt = db.get_latest_trade_date()
            # Holiday / non-trading day guard: if exchange returned no newer trade_date
            # than what was already processed & pushed, skip heavy re-run & duplicate push.
            if not force and latest_after_mkt:
                last_sent = db.get_checkpoint("daily_report_sent", "ALL")
                existing_date = _read_existing_report_date(out_dir / "daily_report.json")
                if latest_after_mkt == last_sent or latest_after_mkt == existing_date:
                    msg = (
                        f"今日無新交易日資料（最新交易日仍為 {latest_after_mkt}，研判為休市日或已推播過），"
                        "自動略過重算與推播（如需強制執行請加 --force）。"
                    )
                    logging.info(msg)
                    if progress_cb:
                        progress_cb("done", 100, msg)
                    return {
                        "ok": True,
                        "demo": False,
                        "skipped": True,
                        "reason": "holiday_or_already_sent",
                        "trade_date": latest_after_mkt,
                        "picks_count": 0,
                        "exports": {},
                        "notify": {"skipped": True, "reason": "holiday_or_already_sent"},
                    }
            if latest_after_mkt:
                try:
                    ExRightCollector(db=db, http=http, progress_cb=progress_cb).sync_and_apply_for_date(latest_after_mkt)
                except Exception as exc:
                    logging.warning("Ex-dividend/ex-rights adjustment skipped (non-fatal): %s", exc)
            try:
                ind_flows = IndustryAndFlowsCollector(db=db, http=http, progress_cb=progress_cb)
                ind_flows.sync_industries(force=False)
                ind_flows.sync_broker_offices(force=False)
                recent_dates = db.get_trade_dates(limit=65)
                if recent_dates:
                    ind_flows.sync_market_daily_flows(recent_dates, max_backfill_days=5)
            except Exception as exc:
                logging.warning("Industry/flows daily sync failed (non-fatal): %s", exc)
            try:
                TdccCollector(db=db, http=http, progress_cb=progress_cb).sync_latest_weekly()
            except Exception as exc:
                logging.warning("TDCC weekly sync failed (non-fatal): %s", exc)
            try:
                MacroCollector(db=db, http=http, progress_cb=progress_cb).sync_macro_series(years=3)
            except Exception as exc:
                logging.warning("Macro series sync failed (non-fatal): %s", exc)
        latest_date = db.get_latest_trade_date()
        if not latest_date:
            raise RuntimeError("SQLite 尚無市場資料，請先執行歷史同步或使用 --demo 測試。")
        if skip_network and not force:
            last_sent = db.get_checkpoint("daily_report_sent", "ALL")
            existing_date = _read_existing_report_date(out_dir / "daily_report.json")
            if latest_date == last_sent or latest_date == existing_date:
                msg = (
                    f"本地最新交易日仍為 {latest_date}（已處理過），自動略過重算與推播"
                    "（如需強制重跑請加 --force）。"
                )
                logging.info(msg)
                if progress_cb:
                    progress_cb("done", 100, msg)
                return {
                    "ok": True,
                    "demo": False,
                    "skipped": True,
                    "reason": "holiday_or_already_sent",
                    "trade_date": latest_date,
                    "picks_count": 0,
                    "exports": {},
                    "notify": {"skipped": True, "reason": "holiday_or_already_sent"},
                }

    # 2. Evaluate Market Weather Thermometer & Water-Level Panel
    if progress_cb:
        progress_cb("weather", 30, "判讀台灣加權指數大盤環境與總經水位面板...")
    taiex_df = db.get_market_index_df("TAIEX", limit=600)
    weather = analyze_market_weather(taiex_df, cfg.get("market_weather", {}))
    water_level_panel = build_water_level_panel(db=db, trade_date=latest_date, taiex_df=taiex_df)

    # 3. Quick backtest win-rate reference
    if progress_cb:
        progress_cb("backtest", 40, "計算策略歷史勝率參考指標...")
    backtester = PortfolioBacktester(cfg)
    bt_report = backtester.run(db=db, years=1)

    # 4. Run strategy funnel & automated PaperPortfolioEngine
    runner = StrategyRunner(cfg, demo=demo, db=db)
    portfolio_engine = PaperPortfolioEngine(db=db, cfg=cfg)

    if demo:
        # Replay the last 16 trading days in demo mode so open positions, closed trades, and T+1 limit-up skip logs are populated naturally
        all_dates = db.get_trade_dates(limit=18)
        replay_dates = all_dates[:-1] if len(all_dates) > 1 else []
        if progress_cb:
            progress_cb("portfolio", 55, f"Demo 模式：回放近 {len(replay_dates)} 個交易日模擬倉自動買賣與撮合防呆...")
        for hist_date in replay_dates:
            hist_taiex = taiex_df[taiex_df["trade_date"] <= hist_date]
            hist_weather = analyze_market_weather(hist_taiex, cfg.get("market_weather", {}))
            hist_res = runner.run_for_date(db=db, trade_date=hist_date, win_rates=bt_report.strategy_win_rates)
            portfolio_engine.process_day(hist_date, hist_res["picks"], hist_weather)

    if progress_cb:
        progress_cb("funnel", 70, f"執行 {latest_date} 多空策略初選與券商分點隔日沖過濾...")
    today_res = runner.run_for_date(
        db=db,
        trade_date=latest_date,
        win_rates=bt_report.strategy_win_rates,
        progress_cb=progress_cb,
    )

    if progress_cb:
        progress_cb("portfolio", 85, "執行雙軌決策佇列並更新 1,000 萬模擬倉帳本...")
    pre_snap = portfolio_engine.build_portfolio_snapshot(latest_date)
    held_syms = {str(p["symbol"]) for p in pre_snap.get("open_positions", [])}
    cur_exp = float(pre_snap.get("summary", {}).get("exposure_pct", 0.0))
    actionable_signals, decision_queue = evaluate_decision_queue(
        signals=today_res["picks"],
        weather=weather,
        held_symbols=held_syms,
        current_exposure_pct=cur_exp,
        cfg=cfg,
    )
    portfolio_snapshot = portfolio_engine.process_day(
        trade_date=latest_date,
        signals=actionable_signals,
        weather=weather,
    )

    # 5. Build standard daily_report.json & export to all enabled targets
    if progress_cb:
        progress_cb("export", 92, "匯出標準 daily_report.json 與近 10 日歷史索引...")
    coverage = db.get_history_coverage_stats()
    history_notice = ""
    if coverage["ready_symbols_count"] == 0:
        history_notice = (
            f"已成功抓取 {today_res['scanned_count']} 檔最新盤後價量，但本地 SQLite 僅有 {coverage['trade_dates_count']} 天資料"
            "（技術指標與均線至少需要 25 日歷史 K 線）。請先取消勾選測試模式並點擊「更新歷史資料庫」補齊近 2 年 K 線，再重新執行選股。"
        )
    report = build_daily_report(
        version=str(cfg.get("app", {}).get("version", "1.0.0")),
        trade_date=latest_date,
        weather=weather,
        paper_portfolio=portfolio_snapshot,
        picks=today_res["picks"],
        backtest_summary={
            "win_rate": round(bt_report.win_rate, 4),
            "reward_risk_ratio": round(bt_report.reward_risk_ratio, 2),
            "max_drawdown_pct": round(bt_report.max_drawdown_pct, 4),
            "total_return_pct": round(bt_report.total_return_pct, 4),
            "total_trades": bt_report.total_trades,
        },
        funnel_stats={
            "scanned_count": today_res["scanned_count"],
            "preliminary_count": today_res["preliminary_count"],
            "final_picks_count": len(today_res["picks"]),
            "chip_filtered_out": today_res["chip_filtered_out"],
            "history_coverage": coverage,
            "notice": history_notice,
        },
        water_level_panel=water_level_panel,
        decision_queue=decision_queue,
    )

    export_results = export_all(report=report, cfg=cfg, output_dir=out_dir)

    # Optional headless K-line chart notifier plugin
    notifier = HeadlessChartNotifier(cfg=cfg, output_dir=out_dir)
    notify_results = notifier.notify(db=db, report=report)
    if not demo:
        db.set_checkpoint("daily_report_sent", "ALL", latest_date)

    if progress_cb:
        progress_cb(
            "done",
            100,
            f"全部完成！共選出 {len(today_res['picks'])} 檔標的，報告已輸出至 {export_results.get('local', {}).get('latest_path', out_dir)}",
        )

    return {
        "ok": True,
        "demo": demo,
        "trade_date": latest_date,
        "picks_count": len(today_res["picks"]),
        "exports": export_results,
        "notify": notify_results,
        "report": report,
    }


def main() -> int:
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="TW-Stock-Radar 跨平台台股多空動能與籌碼漏斗分析引擎"
    )
    parser.add_argument(
        "--mode",
        choices=["daily", "sync", "backtest"],
        default="daily",
        help="執行模式：daily（每日選股與模擬倉）、sync（歷史補齊）、backtest（投資組合回測）",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="一鍵零設定 Demo 模式（不需 API Key 與網路，使用虛構測試集跑通完整流程）",
    )
    parser.add_argument(
        "--skip-network",
        action="store_true",
        help="略過網路抓取，直接使用本地 SQLite 現有資料執行分析",
    )
    parser.add_argument(
        "--years",
        type=int,
        default=None,
        help="歷史同步或回測年數（未指定時自動讀取 config.yaml，範圍 1~10 年）",
    )
    parser.add_argument("--config", type=str, default=None, help="指定 config.yaml 路徑")
    parser.add_argument(
        "--json-progress",
        action="store_true",
        help="以標準輸出 NDJSON 串流進度，供 Tauri 桌面版前端解析進度條",
    )
    args = parser.parse_args()

    cfg = load_config(args.config)
    setup_logging(cfg.get("app", {}).get("log_level", "INFO"), json_progress=args.json_progress)
    progress_cb = make_progress_emitter(args.json_progress)

    try:
        if args.mode == "sync":
            res = run_sync_history(cfg, years=args.years, demo=args.demo, progress_cb=progress_cb)
        elif args.mode == "backtest":
            res = run_backtest_pipeline(cfg, years=args.years, demo=args.demo, progress_cb=progress_cb)
        else:
            res = run_daily_pipeline(
                cfg,
                demo=args.demo,
                skip_network=args.skip_network,
                progress_cb=progress_cb,
            )

        if args.json_progress:
            summary_payload = {
                "type": "result",
                "ok": bool(res.get("ok", True)),
                "mode": args.mode,
                "trade_date": res.get("trade_date", ""),
                "picks_count": res.get("picks_count", 0),
                "output_path": res.get("exports", {}).get("local", {}).get("latest_path")
                or res.get("path", ""),
            }
            if "coverage" in res:
                summary_payload["coverage"] = res["coverage"]
            if "history_stats" in res:
                summary_payload["history_stats"] = res["history_stats"]
            print(json.dumps(summary_payload, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        if args.json_progress:
            print(
                json.dumps({"type": "error", "ok": False, "message": str(exc)}, ensure_ascii=False),
                flush=True,
            )
        else:
            logging.exception("Pipeline failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
