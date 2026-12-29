"""Interactive conversational configuration wizard for TW-Stock-Radar (PVE / Linux / macOS / Windows CLI).

Features:
- Automatically loads existing `config.yaml` (merged on top of `config.example.yaml`) as defaults.
- Shows current settings cleanly before asking whether to change each section.
- Supports both guided full walkthrough AND jumping straight to a specific section.
- Masks sensitive secrets (API Tokens / R2 Secret / Bot Tokens / Webhooks):
  press Enter to keep existing value, or type `clear` to remove.
- Automatically backs up existing `config.yaml` to `config.yaml.bak` before saving.

Usage:
  python backend/config_wizard.py
  python backend/cli.py config
"""

from __future__ import annotations

import copy
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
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

from config_loader import _deep_merge

console = Console()

STRATEGY_META: List[tuple[str, str, str]] = [
    ("momentum_breakout", "多 · 價量突破", "純動能爆量突破"),
    ("bollinger_squeeze", "多 · 波動突破", "布林通道壓縮突破"),
    ("ma_convergence_breakout", "多 · 均線糾結", "均線糾結帶量起漲"),
    ("sector_ignition", "多 · 產業點火", "產業族群點火（含自訂細族群）"),
    ("pullback_ma", "多 · 均線趨勢", "均線多頭量縮回測"),
    ("ma60_reclaim", "多 · 季線收復", "季線收復轉強"),
    ("macd_kd_turn_long", "多 · 指標共振", "MACD＋KD 同步轉強"),
    ("oversold_dip_rebound", "多 · 急跌獨立", "急跌乖離止跌"),
    ("trust_buy_safe", "多 · 法人籌碼", "投信連買避雷針"),
    ("breakdown_volume", "空 · 破線轉弱", "帶量跌破月季線"),
    ("bear_ma20_rejection", "空 · 均線反壓", "空頭反彈月線遇壓"),
    ("failed_breakout_short", "空 · 假突破", "假突破爆量轉弱"),
    ("next_day_limit_up_watch", "空 · 分點警戒", "隔日沖鎖漲停監控（需分點）"),
]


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
        hint = _mask(cur)
        val = Prompt.ask(
            f"{label} [dim](目前：{hint}；Enter 保留 / 輸入 clear 清空)[/dim]",
            default="",
            show_default=False,
        ).strip()
        if not val:
            return cur
        if val.lower() == "clear":
            return ""
        return val

    val = Prompt.ask(
        f"{label} [dim](Enter 保留 / clear 清空)[/dim]",
        default=cur,
    ).strip()
    if val.lower() == "clear":
        return ""
    return val


def _ask_int(label: str, current: int, min_val: Optional[int] = None, max_val: Optional[int] = None) -> int:
    while True:
        raw = Prompt.ask(label, default=str(current)).strip().replace(",", "")
        try:
            v = int(float(raw))
            if min_val is not None and v < min_val:
                console.print(f"[yellow]請輸入 >= {min_val} 的數字[/yellow]")
                continue
            if max_val is not None and v > max_val:
                console.print(f"[yellow]請輸入 <= {max_val} 的數字[/yellow]")
                continue
            return v
        except ValueError:
            console.print("[yellow]格式錯誤，請輸入整數[/yellow]")


def _ask_float(label: str, current: float, min_val: Optional[float] = None, max_val: Optional[float] = None) -> float:
    while True:
        raw = Prompt.ask(label, default=f"{current:g}").strip().replace(",", "")
        try:
            v = float(raw)
            if min_val is not None and v < min_val:
                console.print(f"[yellow]請輸入 >= {min_val}[/yellow]")
                continue
            if max_val is not None and v > max_val:
                console.print(f"[yellow]請輸入 <= {max_val}[/yellow]")
                continue
            return v
        except ValueError:
            console.print("[yellow]格式錯誤，請輸入數字[/yellow]")


def _load_editable_config(target_path: Path) -> tuple[Dict[str, Any], bool]:
    example_path = BACKEND_DIR / "config.example.yaml"
    base_cfg: Dict[str, Any] = {}
    if example_path.is_file():
        base_cfg = yaml.safe_load(example_path.read_text(encoding="utf-8")) or {}

    existed = target_path.is_file()
    if existed:
        user_cfg = yaml.safe_load(target_path.read_text(encoding="utf-8")) or {}
        merged = _deep_merge(base_cfg, user_cfg)
    else:
        merged = copy.deepcopy(base_cfg)
    return merged, existed


def _show_overview(cfg: Dict[str, Any], target_path: Path, existed: bool) -> None:
    ds = cfg.get("data_sources", {})
    bc = ds.get("branch_collector", {})
    pp = cfg.get("paper_portfolio", {})
    mw = cfg.get("market_weather", {})
    gf = cfg.get("global_filters", {})
    exp = cfg.get("exporters", {})
    noti = cfg.get("plugins", {}).get("notifier", {})
    strats = cfg.get("strategies", {})
    themes = cfg.get("custom_themes", {}) or {}

    enabled_strats = sum(
        1 for sid, _, _ in STRATEGY_META if bool((strats.get(sid) or {}).get("enabled", sid != "next_day_limit_up_watch"))
    )

    table = Table(title=f"目前設定總覽（{target_path}）", show_lines=False)
    table.add_column("區塊", style="bold cyan", width=16)
    table.add_column("目前設定摘要")

    table.add_row(
        "資料源與歷史",
        f"歷史年數 {ds.get('history_years', 2)} 年 | FinMind Token: {_mask(ds.get('finmind', {}).get('api_token', ''))} | 分點來源: {bc.get('provider', 'exchange_real')}",
    )
    table.add_row(
        "模擬倉與濾網",
        f"本金 {float(pp.get('initial_capital', 10_000_000)):,.0f} | 單筆 {float(pp.get('max_position_pct', 0.1))*100:.0f}% | "
        f"水位上限 多{float(mw.get('bull_exposure_pct', 0.8))*100:.0f}%/震{float(mw.get('neutral_exposure_pct', 0.5))*100:.0f}%/空{float(mw.get('bear_exposure_pct', 0.2))*100:.0f}% | "
        f"撮合 {pp.get('execution_mode', 'T_PLUS_1_OPEN')} | 弱換強 {'開' if pp.get('enable_swap', True) else '關'} | 均額 >= {float(gf.get('min_avg_turnover_twd', 50_000_000))/1e6:.0f}M | 最少中 {int(gf.get('min_matched_strategies', 1))} 策略",
    )
    table.add_row("策略開關", f"已啟用 {enabled_strats} / {len(STRATEGY_META)} 支多空策略")
    table.add_row("自訂細族群", f"{len(themes)} 組（{', '.join(list(themes.keys())[:5]) or '無'}）")
    tg_on = bool(noti.get("telegram", {}).get("enabled"))
    dc_on = bool(noti.get("discord", {}).get("enabled"))
    table.add_row(
        "機器人推播",
        f"總開關 {'開' if noti.get('enabled') else '關'} | Telegram {'開' if tg_on else '關'} | Discord {'開' if dc_on else '關'} | 週報第4張 {'開' if noti.get('weekly_review_card', True) else '關'}",
    )
    r2_on = bool(exp.get("cloudflare_r2", {}).get("enabled"))
    gas_on = bool(exp.get("gas_webhook", {}).get("enabled"))
    table.add_row("雲端同步", f"Cloudflare R2 {'開' if r2_on else '關'} | GAS Webhook {'開' if gas_on else '關'}")

    status_tag = "[green]已載入現有設定作為預設值[/green]" if existed else "[yellow]首次建立 config.yaml（使用範本預設值）[/yellow]"
    console.print(Panel.fit(status_tag, border_style="cyan"))
    console.print(table)


def _edit_data_sources(cfg: Dict[str, Any]) -> None:
    console.rule("[bold cyan]1. 資料源與歷史年數[/bold cyan]")
    ds = cfg.setdefault("data_sources", {})
    fm = ds.setdefault("finmind", {})
    bc = ds.setdefault("branch_collector", {})
    gf = cfg.setdefault("global_filters", {})
    bt = cfg.setdefault("backtest", {})

    years = _ask_int("歷史 K 線同步與回測年數 (1~10 年)", int(ds.get("history_years", 2)), 1, 10)
    ds["history_years"] = years
    bt["years"] = years

    fm["api_token"] = _ask_str("FinMind API Token（選填，免付費可留空）", str(fm.get("api_token", "")), secret=True)

    cur_prov = str(bc.get("provider", "exchange_real"))
    console.print(
        "[dim]分點來源說明：\n"
        "  broker_web    = 免費公開券商五維分點（1D/5D/20D 集中度、行為驗證隔日沖、當沖、地緣分點、散戶指標注意；建議排程 18:00 後）\n"
        "  exchange_real = 僅用證交所/櫃買三大法人＋當沖＋集保大戶（最輕量）\n"
        "  finmind       = FinMind 付費全分點 API\n"
        "  custom        = 自建分點 HTTP 端點[/dim]"
    )
    prov = Prompt.ask(
        "券商分點資料來源",
        choices=["broker_web", "exchange_real", "finmind", "custom"],
        default=cur_prov if cur_prov in ("broker_web", "exchange_real", "finmind", "custom") else "exchange_real",
    )
    bc["provider"] = prov
    if prov == "broker_web":
        bc["behavior_verify"] = Confirm.ask(
            "啟用「本股近 60 日隔日倒貨率」行為驗證？（自動查前 3 大買超分點，並快取於 SQLite）",
            default=bool(bc.get("behavior_verify", True)),
        )
        bc["behavior_top_n"] = _ask_int(
            "每檔行為驗證前 N 大買超分點 (1~5)",
            int(bc.get("behavior_top_n", 3)),
            1,
            5,
        )
    elif prov == "custom":
        bc["custom_endpoint"] = _ask_str("自建分點 HTTP API URL", str(bc.get("custom_endpoint", "")))

    nd_pct = _ask_int("隔日沖過熱警戒門檻 (%)", int(round(float(gf.get("max_next_day_trader_ratio", 0.15)) * 100)), 1, 80)
    gf["max_next_day_trader_ratio"] = round(nd_pct / 100.0, 4)
    gf["exclude_high_next_day_trader"] = Confirm.ask(
        "隔日沖佔比超過門檻時自動剔除？（否=僅標示警示不隱藏）",
        default=bool(gf.get("exclude_high_next_day_trader", False)),
    )


def _edit_portfolio_and_filters(cfg: Dict[str, Any]) -> None:
    console.rule("[bold cyan]2. 模擬倉、盤勢水位上限與選股門檻[/bold cyan]")
    pp = cfg.setdefault("paper_portfolio", {})
    mw = cfg.setdefault("market_weather", {})
    gf = cfg.setdefault("global_filters", {})

    pp["initial_capital"] = _ask_int("模擬倉初始本金 (台幣)", int(float(pp.get("initial_capital", 10_000_000))), 100_000)
    pos_pct = _ask_int("單一標的資金配置上限 (%)", int(round(float(pp.get("max_position_pct", 0.10)) * 100)), 1, 50)
    pp["max_position_pct"] = round(pos_pct / 100.0, 4)
    exp_pct = _ask_int("基準最大總持股水位上限 (%)", int(round(float(pp.get("max_exposure_pct", 0.80)) * 100)), 10, 100)
    pp["max_exposure_pct"] = round(exp_pct / 100.0, 4)

    console.print("[dim]依加權指數相對月線/季線位階動態控管最高持股水位：[/dim]")
    bull_pct = _ask_int("  多頭順風區 (BULL) 水位上限 (%)", int(round(float(mw.get("bull_exposure_pct", 0.80)) * 100)), 10, 100)
    neutral_pct = _ask_int("  震盪整理區 (NEUTRAL) 水位上限 (%)", int(round(float(mw.get("neutral_exposure_pct", 0.50)) * 100)), 10, 100)
    bear_pct = _ask_int("  空頭逆風區 (BEAR) 水位上限 (%)", int(round(float(mw.get("bear_exposure_pct", 0.20)) * 100)), 0, 100)
    mw["bull_exposure_pct"] = round(bull_pct / 100.0, 4)
    mw["neutral_exposure_pct"] = round(neutral_pct / 100.0, 4)
    mw["bear_exposure_pct"] = round(bear_pct / 100.0, 4)

    cur_mode = str(pp.get("execution_mode", "T_PLUS_1_OPEN")).upper()
    console.print("[dim]撮合方式：T_PLUS_1_OPEN=隔日開盤價(含漲跌停防呆，推薦) / T_CLOSE=當日收盤價立即成交[/dim]")
    pp["execution_mode"] = Prompt.ask(
        "模擬撮合方式",
        choices=["T_PLUS_1_OPEN", "T_CLOSE"],
        default=cur_mode if cur_mode in ("T_PLUS_1_OPEN", "T_CLOSE") else "T_PLUS_1_OPEN",
    )

    tp_pct = _ask_int("預設停利目標 (%)", int(round(float(pp.get("take_profit_pct", 0.15)) * 100)), 3, 100)
    pp["take_profit_pct"] = round(tp_pct / 100.0, 4)
    pp["enable_ma20_exit"] = Confirm.ask("收盤跌破 20 日均線 (MA20) 自動平倉？", default=bool(pp.get("enable_ma20_exit", True)))
    pp["enable_swap"] = Confirm.ask("滿水位時啟用「弱換強」自動換股？", default=bool(pp.get("enable_swap", True)))

    min_turn_m = _ask_float("全局濾網：最小 5 日均成交金額（單位：百萬元，預設 200 = 2 億）", round(float(gf.get("min_avg_turnover_twd", 200_000_000)) / 1e6, 1), 1.0)
    gf["min_avg_turnover_twd"] = int(round(min_turn_m * 1_000_000))
    console.print("[dim]多方策略共振門檻：1 = 標準(共振自動加權排前)；2 = 嚴格(須同時中 >=2 支策略，較少雜訊但可能錯過安靜低買)[/dim]")
    gf["min_matched_strategies"] = _ask_int("多方最少需同時觸發策略數 (1~3)", int(gf.get("min_matched_strategies", 1)), 1, 3)


def _edit_strategies(cfg: Dict[str, Any]) -> None:
    console.rule("[bold cyan]3. 多空策略開關（共 13 支）[/bold cyan]")
    strats = cfg.setdefault("strategies", {})
    for sid, cat, name in STRATEGY_META:
        s_cfg = strats.setdefault(sid, {})
        cur_en = bool(s_cfg.get("enabled", sid != "next_day_limit_up_watch"))
        s_cfg["enabled"] = Confirm.ask(f"啟用 [{cat}] {name} ({sid})？", default=cur_en)


def _edit_custom_themes(cfg: Dict[str, Any]) -> None:
    console.rule("[bold cyan]4. 自訂細族群／題材表（納入「產業族群點火」）[/bold cyan]")
    themes: Dict[str, List[str]] = {}
    raw = cfg.get("custom_themes") or {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, list):
                themes[str(k)] = [str(x).strip() for x in v if str(x).strip()]
            elif isinstance(v, str):
                themes[str(k)] = [x.strip() for x in v.replace("、", ",").split(",") if x.strip()]

    while True:
        if themes:
            t = Table(title="目前自訂細族群", show_lines=False)
            t.add_column("題材名稱", style="bold yellow")
            t.add_column("成分股代號")
            for k, syms in themes.items():
                t.add_row(k, ", ".join(syms))
            console.print(t)
        else:
            console.print("[dim]目前尚未設定任何自訂細族群。[/dim]")

        act = Prompt.ask(
            "請選擇操作：[a]新增/修改題材  [d]刪除題材  [q]完成返回",
            choices=["a", "d", "q"],
            default="q",
        )
        if act == "q":
            break
        if act == "a":
            name = Prompt.ask("題材名稱（例如 CoWoS封裝、機器人）").strip()
            if not name:
                continue
            cur_syms = ", ".join(themes.get(name, []))
            raw_syms = Prompt.ask(f"輸入 [{name}] 的股票代號（逗號或空白分隔，至少 3 檔）", default=cur_syms).strip()
            syms = [s.strip() for s in raw_syms.replace("、", ",").replace("，", ",").replace(" ", ",").split(",") if s.strip()]
            if syms:
                themes[name] = syms
                console.print(f"[green]已更新 {name}（共 {len(syms)} 檔）[/green]")
        elif act == "d":
            if not themes:
                continue
            name = Prompt.ask("輸入要刪除的題材名稱").strip()
            if name in themes:
                del themes[name]
                console.print(f"[yellow]已刪除題材：{name}[/yellow]")
            else:
                console.print("[red]找不到該題材名稱[/red]")

    cfg["custom_themes"] = themes


def _edit_notifier(cfg: Dict[str, Any]) -> None:
    console.rule("[bold cyan]5. Telegram / Discord 機器人圖卡推播[/bold cyan]")
    noti = cfg.setdefault("plugins", {}).setdefault("notifier", {})
    tg = noti.setdefault("telegram", {})
    dc = noti.setdefault("discord", {})

    noti["enabled"] = Confirm.ask("啟用盤後圖卡自動推播？", default=bool(noti.get("enabled", False)))
    if not noti["enabled"]:
        return

    noti["weekly_review_card"] = Confirm.ask(
        "週五（含連假最後交易日）自動加附第 4 張淨值曲線週報圖？",
        default=bool(noti.get("weekly_review_card", True)),
    )
    noti["send_individual_charts"] = Confirm.ask(
        "除了 3 張總覽卡外，是否還要額外逐檔加發個股 K 線圖？（建議選否，較不洗版）",
        default=bool(noti.get("send_individual_charts", False)),
    )
    if noti["send_individual_charts"]:
        noti["max_charts"] = _ask_int("個股 K 線圖上限張數", int(noti.get("max_charts", 5)), 1, 15)

    tg["enabled"] = Confirm.ask("啟用 Telegram Bot 推播？", default=bool(tg.get("enabled", False)))
    if tg["enabled"]:
        tg["bot_token"] = _ask_str("Telegram Bot Token", str(tg.get("bot_token", "")), secret=True)
        tg["chat_id"] = _ask_str("Telegram Chat ID", str(tg.get("chat_id", "")))

    dc["enabled"] = Confirm.ask("啟用 Discord Webhook 推播？", default=bool(dc.get("enabled", False)))
    if dc["enabled"]:
        dc["webhook_url"] = _ask_str("Discord Webhook URL", str(dc.get("webhook_url", "")), secret=True)


def _edit_cloud_exporters(cfg: Dict[str, Any]) -> None:
    console.rule("[bold cyan]6. 雲端同步（Cloudflare R2 / Google Apps Script）[/bold cyan]")
    exp = cfg.setdefault("exporters", {})
    r2 = exp.setdefault("cloudflare_r2", {})
    gas = exp.setdefault("gas_webhook", {})

    r2["enabled"] = Confirm.ask("啟用 Cloudflare R2 同步？", default=bool(r2.get("enabled", False)))
    if r2["enabled"]:
        r2["account_id"] = _ask_str("R2 Account ID", str(r2.get("account_id", "")))
        r2["bucket_name"] = _ask_str("R2 Bucket Name", str(r2.get("bucket_name", "")))
        r2["access_key_id"] = _ask_str("R2 Access Key ID", str(r2.get("access_key_id", "")), secret=True)
        r2["secret_access_key"] = _ask_str("R2 Secret Access Key", str(r2.get("secret_access_key", "")), secret=True)
        r2["object_prefix"] = _ask_str("R2 物件前綴路徑", str(r2.get("object_prefix", "tw-stock-radar")))

    gas["enabled"] = Confirm.ask("啟用 Google Apps Script (GAS) 同步？", default=bool(gas.get("enabled", False)))
    if gas["enabled"]:
        gas["webhook_url"] = _ask_str("GAS Web App URL", str(gas.get("webhook_url", "")))
        gas["auth_token"] = _ask_str("GAS API_TOKEN", str(gas.get("auth_token", "")), secret=True)


def _save_config(cfg: Dict[str, Any], target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.is_file():
        backup_path = target_path.with_suffix(target_path.suffix + ".bak")
        shutil.copy2(target_path, backup_path)
        console.print(f"[dim]已自動備份原設定檔至：{backup_path}[/dim]")

    header = (
        "# TW-Stock-Radar 本機設定檔（由互動式設定精靈產出；此檔已在 .gitignore 中排除，請勿提交至 Git）\n\n"
    )
    body = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False, default_flow_style=False)
    target_path.write_text(header + body, encoding="utf-8")
    console.print(f"[bold green]設定已成功寫入：{target_path}[/bold green]")


def run_config_wizard(config_path: Optional[Path] = None) -> int:
    """Launch interactive conversational config.yaml wizard."""
    target = (config_path or (BACKEND_DIR / "config.yaml")).expanduser().resolve()
    cfg, existed = _load_editable_config(target)
    dirty = not existed

    try:
        while True:
            _show_overview(cfg, target, existed)
            console.print(
                Panel.fit(
                    "[bold]請選擇要設定的項目[/bold]（直接按 Enter 皆可保留目前值）：\n"
                    "[1] 完整引導精靈（逐區塊詢問是否修改）\n"
                    "[2] 資料源與歷史年數（FinMind Token / 分點來源 / 歷史年數）\n"
                    "[3] 模擬倉與選股門檻（本金 / 水位 / T+1 撮合 / 弱換強換股）\n"
                    "[4] 13 支多空策略開關\n"
                    "[5] 自訂細族群／題材表（custom_themes）\n"
                    "[6] Telegram / Discord 機器人推播（3 張卡 ＋ 週五週報）\n"
                    "[7] 雲端同步（Cloudflare R2 / GAS）\n"
                    "[s] 儲存並寫入 config.yaml\n"
                    "[q] 不儲存離開",
                    border_style="blue",
                )
            )
            default_opt = "s" if dirty else "1"
            choice = Prompt.ask(
                "選擇項目",
                choices=["1", "2", "3", "4", "5", "6", "7", "s", "q"],
                default=default_opt,
            ).lower()

            if choice == "q":
                if dirty and not Confirm.ask("有尚未儲存的修改，確定要直接離開嗎？", default=False):
                    continue
                console.print("[dim]已離開設定精靈（未更動檔案）。[/dim]")
                return 0
            elif choice == "s":
                _save_config(cfg, target)
                return 0
            elif choice == "1":
                sections = [
                    ("資料源與歷史年數", _edit_data_sources),
                    ("模擬倉與選股門檻", _edit_portfolio_and_filters),
                    ("13 支多空策略開關", _edit_strategies),
                    ("自訂細族群／題材表", _edit_custom_themes),
                    ("Telegram / Discord 推播", _edit_notifier),
                    ("雲端同步 (R2 / GAS)", _edit_cloud_exporters),
                ]
                for title, fn in sections:
                    if Confirm.ask(f"\n要修改【{title}】嗎？", default=(not existed)):
                        fn(cfg)
                        dirty = True
                if Confirm.ask("\n全部詢問完畢，立即儲存至 config.yaml 嗎？", default=True):
                    _save_config(cfg, target)
                    return 0
            elif choice == "2":
                _edit_data_sources(cfg)
                dirty = True
            elif choice == "3":
                _edit_portfolio_and_filters(cfg)
                dirty = True
            elif choice == "4":
                _edit_strategies(cfg)
                dirty = True
            elif choice == "5":
                _edit_custom_themes(cfg)
                dirty = True
            elif choice == "6":
                _edit_notifier(cfg)
                dirty = True
            elif choice == "7":
                _edit_cloud_exporters(cfg)
                dirty = True
    except KeyboardInterrupt:
        console.print("\n[yellow]已中斷設定精靈（未更動原設定檔）。[/yellow]")
        return 130


if __name__ == "__main__":
    arg_path = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    raise SystemExit(run_config_wizard(arg_path))
