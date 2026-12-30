"""Headless 3-card institutional report generator (matplotlib Agg) for Telegram / Discord bot pushes.

Generates 3 dedicated, spacious dark-slate institutional PNG cards per trading day:
  1. water_level_{date}.png : 總經水位與大盤情緒（Layer A 台股廣度 + Layer B 國際總經）
  2. portfolio_{date}.png   : 模擬倉持股、防守價與進出動態（7 KPI + 持股表 + 平倉/T+1 排隊單）
  3. picks_queue_{date}.png : 波段決策佇列與今日選股（雙軌排序 + 盤勢配額標記 + 中文籌碼摘要）

Delivers all 3 cards bundled in a single Telegram media group / Discord multi-file message
(zero notification spam), with optional per-stock K-line charts if `send_individual_charts: true`.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from database import RadarDatabase

logger = logging.getLogger(__name__)

# Institutional Dark Terminal palette (clean, high-contrast on Telegram & Discord)
BG_PAGE = "#0d1117"
BG_CARD = "#161b22"
BG_HEADER = "#11161f"
BG_ALT_ROW = "#131922"
BG_PILL = "#21262d"
BORDER = "#2a3240"
TXT_MAIN = "#f0f6fc"
TXT_SUB = "#94a3b8"
TXT_MUTED = "#64748b"
COL_UP = "#f87171"      # Taiwan up = red
COL_DOWN = "#34d399"    # Taiwan down = green
COL_WARN = "#fbbf24"
COL_ACCENT = "#60a5fa"

CHIP_STATUS_ZH: Dict[str, str] = {
    "HEALTHY": "籌碼健康",
    "CAUTION": "籌碼留意",
    "DANGER": "籌碼警戒",
    "NEUTRAL": "籌碼中性",
    "UNKNOWN": "無籌碼資料",
}


def _configure_matplotlib():
    """Configure headless Agg backend and best available Traditional Chinese / CJK font."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.font_manager as fm
    import matplotlib.pyplot as plt

    preferred = [
        "Microsoft JhengHei",
        "Noto Sans CJK TC",
        "Noto Sans TC",
        "PingFang TC",
        "Heiti TC",
        "WenQuanYi Zen Hei",
        "WenQuanYi Micro Hei",
        "DejaVu Sans",
    ]
    available = {f.name for f in fm.fontManager.ttflist}
    chosen = [name for name in preferred if name in available]
    if not chosen:
        chosen = ["DejaVu Sans"]

    plt.rcParams["font.sans-serif"] = chosen
    plt.rcParams["axes.unicode_minus"] = False
    return plt


def _fmt_wan(val: float) -> str:
    return f"{float(val or 0.0) / 10000.0:,.1f} 萬"


def _format_chip_brief(chip: Dict[str, Any]) -> tuple[str, str]:
    """Format honest Chinese chip status + separated metrics (never fabricates 0.0% day-trade)."""
    raw_status = str(chip.get("status", "UNKNOWN") or "UNKNOWN").upper()
    label = CHIP_STATUS_ZH.get(raw_status, raw_status)
    status_color = {
        "HEALTHY": COL_DOWN,
        "CAUTION": COL_WARN,
        "DANGER": COL_UP,
        "NEUTRAL": TXT_SUB,
        "UNKNOWN": TXT_MUTED,
    }.get(raw_status, TXT_SUB)

    short_label = {
        "HEALTHY": "健康",
        "CAUTION": "留意",
        "DANGER": "警戒",
        "NEUTRAL": "中性",
        "UNKNOWN": "未知",
    }.get(raw_status, label)

    parts: List[str] = []
    bp = chip.get("branch_profile") if isinstance(chip.get("branch_profile"), dict) else None
    if bp:
        sw = bp.get("swing_main") or {}
        c5 = sw.get("concentration_5d")
        if c5 is not None:
            parts.append(f"5D{float(c5) * 100:+.1f}%")

        ret = bp.get("retail") or {}
        r_lvl = str(ret.get("level") or "")
        if r_lvl == "CAUTION_BUY":
            parts.append("散戶接盤!")
        elif r_lvl == "WATCH_BUY":
            parts.append("散戶重押")
        elif r_lvl == "WASH_OUT":
            parts.append("散戶洗出")

        geo = bp.get("geo") or {}
        if geo.get("buyers") and not geo.get("is_taipei_core"):
            parts.append("地緣買")

        for ca in (bp.get("cluster_alerts") or []):
            if ca.get("level") == "WARN":
                k = str(ca.get("kind") or "")
                if k == "NEXT_DAY_CLUSTER" and not any("隔日沖群聚" in x for x in parts):
                    parts.append(f"隔日群聚{ca.get('count', 2)}家!")
                elif k == "INTRADAY_CLUSTER" and not any("短沖群聚" in x for x in parts):
                    parts.append(f"短沖群聚{ca.get('count', 3)}家!")
                elif k == "RETAIL_CLUSTER" and not any("散戶" in x for x in parts):
                    parts.append(f"散戶群聚{ca.get('count', 2)}家!")

    nd = chip.get("next_day_trader_ratio")
    if nd is not None:
        nd_pct = float(nd) * 100.0
        parts.append(f"隔日{nd_pct:.1f}%" if 0 < nd_pct < 10.0 else f"隔日{nd_pct:.0f}%")

    tdcc_400 = chip.get("tdcc_400_plus_pct")
    if tdcc_400 is not None:
        parts.append(f"大戶{float(tdcc_400):.0f}%")

    inst = chip.get("institutional_net_lots")
    if inst is not None and not bp:
        parts.append(f"法人{int(inst):+,}張")

    dt_raw = chip.get("day_trade_ratio")
    if dt_raw is not None and float(dt_raw) > 0 and len(parts) < 3:
        parts.append(f"當沖{float(dt_raw) * 100:.0f}%")

    if not parts:
        return label, status_color
    return f"{short_label} | {' · '.join(parts[:3])}", status_color


class HeadlessChartNotifier:
    """Generates 3 dedicated static institutional PNG cards (Macro/Emotion, Portfolio, Picks Queue)
    and pushes them as a single bundled Telegram/Discord message.
    """

    def __init__(self, cfg: Dict[str, Any], output_dir: str | Path) -> None:
        self.cfg = cfg.get("plugins", {}).get("notifier", {})
        self.enabled = bool(self.cfg.get("enabled", False))
        # Backward-compatible toggle: default sends ONLY the 3 overview cards (no per-stock chart spam)
        if "send_individual_charts" in self.cfg:
            self.send_individual_charts = bool(self.cfg.get("send_individual_charts", False))
        else:
            self.send_individual_charts = not bool(self.cfg.get("summary_only", True))
        self.weekly_review_card = bool(self.cfg.get("weekly_review_card", True))
        self.max_charts = int(self.cfg.get("max_charts", 5))
        self.chart_dir = Path(output_dir) / "charts"
        self.chart_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Card 1: 總經水位與大盤情緒（Layer A + Layer B）
    # ------------------------------------------------------------------
    def render_water_level_card(
        self, report: Dict[str, Any], trade_date: str
    ) -> Optional[Path]:
        try:
            plt = _configure_matplotlib()
            from matplotlib.patches import FancyBboxPatch, Rectangle
        except ImportError:
            logger.warning("matplotlib is not installed; skipping water level card rendering.")
            return None

        wl = report.get("water_level_panel") or {}
        weather = report.get("meta", {}).get("market_weather", {}) or {}
        summary = report.get("paper_portfolio", {}).get("summary", {}) or {}
        indicators = wl.get("indicators") or []

        rows_n = max(1, len(indicators))
        h_top = 0.85
        h_kpis = 1.05
        h_thead = 0.42
        row_h = 0.36
        h_body = rows_n * row_h + 0.14
        h_foot = 0.62
        total_h = h_top + h_kpis + h_thead + h_body + h_foot

        fig, ax = plt.subplots(figsize=(9.8, total_h), dpi=150)
        fig.patch.set_facecolor(BG_PAGE)
        ax.set_facecolor(BG_PAGE)
        ax.set_xlim(0, 100)
        ax.set_ylim(0, total_h)
        ax.axis("off")

        cursor = total_h

        # Title & market weather badge
        ax.text(2.5, cursor - 0.34, f"{trade_date}  總經水位與大盤情緒", color=TXT_MAIN, fontsize=14, fontweight="bold", va="center")
        ax.text(2.5, cursor - 0.66, "觀察用，不是交易訊號 —— 亮燈＝該指標落在自身歷史風險尾端", color=TXT_SUB, fontsize=8.4, va="center")
        w_status = str(weather.get("status", "NEUTRAL"))
        w_col = COL_UP if w_status == "BULL" else (COL_DOWN if w_status == "BEAR" else COL_WARN)
        w_cap = int(round(float(weather.get("allowed_exposure_pct", 0.5)) * 100))
        ax.text(97.5, cursor - 0.42, f"{weather.get('label', w_status)}（水位上限 {w_cap}%）", color=w_col, fontsize=10, fontweight="bold", va="center", ha="right")
        cursor -= h_top

        # 3 Summary KPI cards
        lit_cnt = int(wl.get("lit_count", 0))
        judge_cnt = int(wl.get("judgeable_count", 0))
        taiex_c = float(wl.get("taiex_close", 0) or 0)
        dist120 = wl.get("taiex_dist_120d_high_pct")
        dist120_txt = f"距近 120 日高 {float(dist120) * 100:+.1f}%" if dist120 is not None else str(weather.get("note", ""))[:22]
        exp_pct = float(summary.get("exposure_pct", 0.0)) * 100.0
        dd_pct = float(summary.get("drawdown_pct", 0.0)) * 100.0
        elec_pct = float(summary.get("electronics_pct", 0.0)) * 100.0
        elec_sub = f" · 電子 {elec_pct:.0f}%" if exp_pct > 0 and elec_pct > 0 else f" · 上限 {w_cap}%"

        boxes = [
            ("水位總燈", f"{lit_cnt} / {judge_cnt}" if judge_cnt else "—", "極端指標數 / 可判定數", COL_UP if lit_cnt >= 3 else (COL_WARN if lit_cnt >= 1 else TXT_MAIN)),
            ("加權指數", f"{taiex_c:,.0f}" if taiex_c > 0 else "—", dist120_txt, TXT_MAIN),
            ("模擬倉曝險", f"{exp_pct:.0f}%", f"回撤 {dd_pct:+.1f}%{elec_sub}", COL_WARN if exp_pct > 0 else TXT_MAIN),
        ]
        box_w = 30.2
        box_h = 0.86
        box_y = cursor - 0.94
        for idx, (k, v, sub, vcol) in enumerate(boxes):
            bx = 2.5 + idx * (box_w + 2.2)
            ax.add_patch(FancyBboxPatch((bx, box_y), box_w, box_h, boxstyle="round,pad=0.02,rounding_size=0.14", facecolor=BG_CARD, edgecolor=BORDER, linewidth=1))
            ax.text(bx + 1.5, box_y + box_h * 0.76, k, color=TXT_SUB, fontsize=8.3, va="center")
            ax.text(bx + 1.5, box_y + box_h * 0.44, v, color=vcol, fontsize=13.5, fontweight="bold", va="center")
            ax.text(bx + 1.5, box_y + box_h * 0.16, sub, color=TXT_MUTED, fontsize=7.6, va="center")
        cursor -= h_kpis

        # Table header
        ax.add_patch(Rectangle((2.5, cursor - h_thead + 0.04), 95, h_thead - 0.06, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        cols = [(4.0, "層", "left"), (9.0, "指標", "left"), (53.0, "最新", "right"), (62.5, "分位", "right"), (73.0, "狀態", "center"), (86.5, "歷史命中", "right"), (96.0, "基準率", "right")]
        for cx, ctxt, ha in cols:
            ax.text(cx, cursor - h_thead * 0.48, ctxt, color=TXT_SUB, fontsize=8.3, fontweight="bold", va="center", ha=ha)
        cursor -= h_thead

        if not indicators:
            ax.text(50, cursor - h_body * 0.5, "尚無總經水位指標資料（請確認已執行總經序列同步）", color=TXT_SUB, fontsize=9.2, ha="center", va="center")
        else:
            for i, ind in enumerate(indicators):
                y = cursor - 0.07 - (i + 0.5) * row_h
                if i % 2 == 1:
                    ax.add_patch(Rectangle((2.5, y - row_h * 0.48), 95, row_h * 0.96, facecolor=BG_ALT_ROW, edgecolor="none"))
                layer = str(ind.get("layer", "B"))
                latest_s = str(ind.get("latest_display", "—"))
                val_col = COL_UP if latest_s.startswith("+") else (COL_DOWN if latest_s.startswith("-") else TXT_MAIN)
                pct_s = f"P{ind['percentile']}" if ind.get("percentile") is not None else "—"
                is_lit = bool(ind.get("is_lit"))
                st_txt = "● 亮燈" if is_lit else str(ind.get("status_label") or "—")
                st_col = COL_UP if is_lit else TXT_MUTED

                ax.text(4.0, y, layer, color=COL_ACCENT if layer == "A" else TXT_SUB, fontsize=8.3, fontweight="bold", va="center")
                ax.text(9.0, y, str(ind.get("name", "")), color=TXT_MAIN, fontsize=8.6, va="center")
                ax.text(53.0, y, latest_s, color=val_col, fontsize=8.6, fontweight="bold", va="center", ha="right")
                ax.text(62.5, y, pct_s, color=TXT_SUB, fontsize=8.3, va="center", ha="right")
                ax.text(73.0, y, st_txt, color=st_col, fontsize=8.2, fontweight="bold" if is_lit else "normal", va="center", ha="center")
                ax.text(86.5, y, str(ind.get("hit_display") or "—"), color=TXT_SUB, fontsize=8.3, va="center", ha="right")
                ax.text(96.0, y, str(ind.get("baseline_display") or "—"), color=TXT_MUTED, fontsize=8.3, va="center", ha="right")
        cursor -= h_body

        # Footnote box
        ax.add_patch(FancyBboxPatch((2.5, 0.12), 95, h_foot - 0.20, boxstyle="round,pad=0.02,rounding_size=0.10", facecolor=BG_CARD, edgecolor=BORDER, linewidth=0.8))
        note_txt = str(wl.get("note") or "歷史命中＝亮燈後 40 日內指數自當日再跌 10% 以上次數 ÷（命中＋假警報）；水位面板僅供環境觀察。")
        ax.text(4.0, 0.12 + (h_foot - 0.20) * 0.5, note_txt[:66], color=TXT_SUB, fontsize=7.6, va="center")

        out_path = self.chart_dir / f"1_water_level_{trade_date}.png"
        fig.savefig(str(out_path), facecolor=BG_PAGE, bbox_inches="tight", pad_inches=0.12)
        plt.close(fig)
        logger.info("Rendered Card 1 (Water Level & Emotion): %s", out_path)
        return out_path

    # ------------------------------------------------------------------
    # Card 2: 模擬倉持股、防守價與進出動態
    # ------------------------------------------------------------------
    def render_portfolio_card(
        self, report: Dict[str, Any], trade_date: str
    ) -> Optional[Path]:
        try:
            plt = _configure_matplotlib()
            from matplotlib.patches import FancyBboxPatch, Rectangle
        except ImportError:
            logger.warning("matplotlib is not installed; skipping portfolio card rendering.")
            return None

        pp = report.get("paper_portfolio", {}) or {}
        s = pp.get("summary", {}) or {}
        open_pos = pp.get("open_positions", []) or []
        pending_orders = pp.get("pending_orders", []) or []
        closed_today = [
            tr for tr in (pp.get("closed_trades", []) or [])
            if str(tr.get("exit_date", "")) == trade_date
        ]
        skipped_today = [
            sk for sk in (pp.get("skipped_logs", []) or [])
            if str(sk.get("date", "")) == trade_date
        ]

        # Build concise activity lines (closed today + pending T+1 + key skips)
        activity_lines: List[tuple[str, str, str, str]] = []
        for tr in closed_today[:3]:
            pnl = float(tr.get("net_pnl", 0.0))
            activity_lines.append((
                "今日平倉",
                COL_UP if pnl >= 0 else COL_DOWN,
                f"{tr.get('symbol')} {tr.get('name')}  {float(tr.get('entry_price',0)):.2f} → {float(tr.get('exit_price',0)):.2f}（淨損益 {pnl:+,.0f}）",
                str(tr.get("exit_reason", ""))[:26],
            ))
        for ord_item in pending_orders[:4]:
            is_sell = str(ord_item.get("action", "BUY")).upper() == "SELL"
            alloc_wan = float(ord_item.get("target_allocation", 0.0)) / 10000.0
            activity_lines.append((
                "明日賣單" if is_sell else "明日買單",
                COL_DOWN if is_sell else COL_WARN,
                f"{ord_item.get('symbol')} {ord_item.get('name')}  T+1 開盤{'平倉' if is_sell else f'預排約 {alloc_wan:.0f} 萬'}（{ord_item.get('strategy_name','')}）",
                f"防守 {float(ord_item.get('stop_loss_price',0)):.1f}",
            ))
        for sk in skipped_today[:2]:
            activity_lines.append((
                "今日跳過",
                TXT_SUB,
                f"{sk.get('symbol')} {sk.get('name')}（{sk.get('strategy_name','')}）",
                str(sk.get("skip_reason", ""))[:28],
            ))

        open_rows_n = max(1, min(10, len(open_pos)))
        act_rows_n = max(1, len(activity_lines))

        h_top = 0.85
        h_kpis = 1.05
        h_thead = 0.42
        row_h = 0.40
        h_open_body = open_rows_n * row_h + 0.14
        h_act_title = 0.42
        h_act_body = act_rows_n * 0.36 + 0.16
        h_foot = 0.50
        total_h = h_top + h_kpis + h_thead + h_open_body + h_act_title + h_act_body + h_foot

        fig, ax = plt.subplots(figsize=(13.0, total_h), dpi=150)
        fig.patch.set_facecolor(BG_PAGE)
        ax.set_facecolor(BG_PAGE)
        ax.set_xlim(0, 100)
        ax.set_ylim(0, total_h)
        ax.axis("off")

        cursor = total_h

        # Header
        ax.text(2.2, cursor - 0.34, f"{trade_date}  模擬倉持股、防守價與進出動態", color=TXT_MAIN, fontsize=14, fontweight="bold", va="center")
        ax.text(2.2, cursor - 0.66, "收盤後仍持有的部位；防守價＝進場時鎖定的停損／防守線（距防守 ≤3% 紅字預警）", color=TXT_SUB, fontsize=8.3, va="center")
        cursor -= h_top

        # 7 KPI Boxes
        total_eq = float(s.get("total_equity", 0.0))
        cash_val = float(s.get("available_cash", 0.0))
        mv_val = float(s.get("market_value", max(0.0, total_eq - cash_val)))
        cash_pct = float(s.get("cash_pct", cash_val / total_eq if total_eq > 0 else 1.0)) * 100.0
        exp_pct = float(s.get("exposure_pct", mv_val / total_eq if total_eq > 0 else 0.0)) * 100.0
        dd_pct = float(s.get("drawdown_pct", 0.0)) * 100.0
        lev = float(s.get("leverage", mv_val / total_eq if total_eq > 0 else 0.0))
        b_counts = s.get("bucket_counts") or {}
        comp_parts = []
        if b_counts.get("momentum"):
            comp_parts.append(f"動能 {b_counts['momentum']}")
        if b_counts.get("dip"):
            comp_parts.append(f"低買 {b_counts['dip']}")
        if b_counts.get("deep_dip"):
            comp_parts.append(f"急跌 {b_counts['deep_dip']}")
        comp_txt = " · ".join(comp_parts) if comp_parts else (f"待成交 {len(pending_orders)}" if pending_orders else "空手")
        near_stop = int(s.get("near_stop_count", 0))
        upnl = float(s.get("unrealized_pnl", 0.0))
        elec_pct = float(s.get("electronics_pct", 0.0)) * 100.0
        comp_sub = f"電子 {elec_pct:.0f}% · 勝率 {float(s.get('win_rate',0))*100:.0f}%" if open_pos and elec_pct > 0 else f"勝率 {float(s.get('win_rate',0))*100:.0f}%"

        kpi_items = [
            ("總權益", _fmt_wan(total_eq), f"未實現 {upnl:+,.0f}", TXT_MAIN),
            ("現金", _fmt_wan(cash_val), f"佔權益 {cash_pct:.0f}%", TXT_MAIN),
            ("市值", _fmt_wan(mv_val), f"{len(open_pos)} 檔 · {exp_pct:.0f}%", TXT_MAIN),
            ("回撤", f"{dd_pct:+.1f}%", "相對高點淨值", COL_DOWN if dd_pct < -5 else TXT_MAIN),
            ("槓桿", f"{lev:.2f}x", "市值 ÷ 權益", COL_WARN if lev > 0 else TXT_MAIN),
            ("組成", comp_txt, comp_sub, TXT_MAIN),
            ("距防守 ≤3%", f"{near_stop} 檔", "停損預警", COL_UP if near_stop > 0 else COL_DOWN),
        ]
        bw = 12.9
        bh = 0.86
        by = cursor - 0.94
        for idx, (k, v, sub, vcol) in enumerate(kpi_items):
            bx = 2.2 + idx * (bw + 0.88)
            ax.add_patch(FancyBboxPatch((bx, by), bw, bh, boxstyle="round,pad=0.02,rounding_size=0.12", facecolor=BG_CARD, edgecolor=BORDER, linewidth=0.9))
            ax.text(bx + 0.9, by + bh * 0.77, k, color=TXT_SUB, fontsize=7.6, va="center")
            v_fs = 8.4 if len(v) >= 9 else (9.0 if len(v) >= 7 else 10.2)
            ax.text(bx + 0.9, by + bh * 0.44, v, color=vcol, fontsize=v_fs, fontweight="bold", va="center")
            ax.text(bx + 0.9, by + bh * 0.15, sub, color=TXT_MUTED, fontsize=6.9, va="center")
        cursor -= h_kpis

        # Open Positions Table Header
        ax.add_patch(Rectangle((2.2, cursor - h_thead + 0.04), 95.6, h_thead - 0.06, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        p_cols = [
            (3.2, "代號", "left"),
            (9.5, "名稱", "left"),
            (18.5, "桶", "left"),
            (24.0, "策略", "left"),
            (38.0, "進場日", "left"),
            (51.5, "進場價", "right"),
            (59.0, "現價", "right"),
            (68.5, "市值", "right"),
            (75.5, "佔權益", "right"),
            (83.0, "未實現", "right"),
            (90.0, "防守價", "right"),
            (97.0, "距防守", "right"),
        ]
        for cx, ctxt, ha in p_cols:
            ax.text(cx, cursor - h_thead * 0.48, ctxt, color=TXT_SUB, fontsize=7.8, fontweight="bold", va="center", ha=ha)
        cursor -= h_thead

        if not open_pos:
            ax.text(50, cursor - h_open_body * 0.5, "目前空手（尚無持有部位；若今日有可進場標的，請見下方 T+1 明日排隊單）", color=TXT_SUB, fontsize=8.8, ha="center", va="center")
        else:
            for i, pos in enumerate(open_pos[:10]):
                y = cursor - 0.07 - (i + 0.5) * row_h
                if i % 2 == 1:
                    ax.add_patch(Rectangle((2.2, y - row_h * 0.48), 95.6, row_h * 0.96, facecolor=BG_ALT_ROW, edgecolor="none"))
                is_new = str(pos.get("entry_date", "")) == trade_date
                b_lbl = str(pos.get("bucket_label") or ("低買" if pos.get("bucket") == "dip" else "動能"))
                mv = float(pos.get("market_value", float(pos.get("current_price", 0)) * int(pos.get("shares", 0))))
                wt = float(pos.get("equity_weight_pct", mv / total_eq if total_eq > 0 else 0.0)) * 100.0
                upct = float(pos.get("unrealized_pnl_pct", 0.0)) * 100.0
                stop_p = float(pos.get("stop_loss_price", 0.0))
                dist = pos.get("dist_to_stop_pct")
                if dist is None and stop_p > 0:
                    dist = (float(pos.get("current_price", 0)) - stop_p) / stop_p
                dist_warn = dist is not None and float(dist) <= 0.03

                sym_txt = f"{pos.get('symbol')}{'★' if is_new else ''}"
                ax.text(3.2, y, sym_txt, color=COL_WARN if is_new else TXT_MAIN, fontsize=8.2, fontweight="bold", va="center")
                ax.text(9.5, y, str(pos.get("name", ""))[:6], color=TXT_MAIN, fontsize=8.3, fontweight="bold", va="center")
                ax.text(18.5, y, b_lbl, color=COL_ACCENT if b_lbl == "低買" else COL_UP, fontsize=7.8, fontweight="bold", va="center")
                ax.text(24.0, y, str(pos.get("strategy_name", ""))[:9], color=TXT_SUB, fontsize=7.8, va="center")
                ax.text(38.0, y, str(pos.get("entry_date", "")), color=TXT_MUTED, fontsize=7.8, va="center")
                ax.text(51.5, y, f"{float(pos.get('entry_price',0)):.2f}", color=TXT_SUB, fontsize=8.0, va="center", ha="right")
                ax.text(59.0, y, f"{float(pos.get('current_price',0)):.2f}", color=TXT_MAIN, fontsize=8.1, fontweight="bold", va="center", ha="right")
                ax.text(68.5, y, _fmt_wan(mv), color=TXT_SUB, fontsize=8.0, va="center", ha="right")
                ax.text(75.5, y, f"{wt:.1f}%", color=TXT_SUB, fontsize=8.0, va="center", ha="right")
                ax.text(83.0, y, f"{upct:+.1f}%", color=COL_UP if upct >= 0 else COL_DOWN, fontsize=8.2, fontweight="bold", va="center", ha="right")
                ax.text(90.0, y, f"{stop_p:.2f}" if stop_p > 0 else "—", color=TXT_SUB, fontsize=8.0, va="center", ha="right")
                ax.text(97.0, y, f"{float(dist)*100:+.1f}%" if dist is not None else "—", color=COL_UP if dist_warn else TXT_SUB, fontsize=8.2, fontweight="bold", va="center", ha="right")
        cursor -= h_open_body

        # Activity section (Today's exits / Tomorrow's T+1 queue / Skips)
        ax.add_patch(Rectangle((2.2, cursor - h_act_title + 0.04), 95.6, h_act_title - 0.06, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        ax.text(3.4, cursor - h_act_title * 0.48, f"進出紀錄與 T+1 排隊委託（今日平倉 {len(closed_today)} · 明日開盤排隊 {len(pending_orders)} · 今日跳過 {len(skipped_today)}）", color=COL_ACCENT, fontsize=8.2, fontweight="bold", va="center")
        cursor -= h_act_title

        if not activity_lines:
            ax.text(3.4, cursor - h_act_body * 0.5, "今日無平倉與明日排隊新單（★ 代表今日新進場之持股）。", color=TXT_SUB, fontsize=8.2, va="center")
        else:
            for i, (tag, tcol, main_t, extra_t) in enumerate(activity_lines):
                y = cursor - 0.08 - (i + 0.5) * 0.36
                if i % 2 == 1:
                    ax.add_patch(Rectangle((2.2, y - 0.17), 95.6, 0.34, facecolor=BG_ALT_ROW, edgecolor="none"))
                ax.text(3.4, y, f"[{tag}]", color=tcol, fontsize=8.0, fontweight="bold", va="center")
                ax.text(13.0, y, main_t, color=TXT_MAIN, fontsize=8.1, va="center")
                ax.text(96.8, y, extra_t, color=TXT_SUB, fontsize=7.8, va="center", ha="right")
        cursor -= h_act_body

        # Footnote
        ax.text(2.4, h_foot * 0.46, "★ 為當日開盤新進場持股 · 系統依 T+1 開盤價撮合（開盤漲停鎖死自動取消，跌破防守價或 20MA 執行風控出場）。", color=TXT_MUTED, fontsize=7.5, va="center")

        out_path = self.chart_dir / f"2_portfolio_{trade_date}.png"
        fig.savefig(str(out_path), facecolor=BG_PAGE, bbox_inches="tight", pad_inches=0.12)
        plt.close(fig)
        logger.info("Rendered Card 2 (Paper Portfolio & Defense): %s", out_path)
        return out_path

    # ------------------------------------------------------------------
    # Card 3: 波段決策佇列與今日選股
    # ------------------------------------------------------------------
    def render_picks_queue_card(
        self, report: Dict[str, Any], trade_date: str
    ) -> Optional[Path]:
        try:
            plt = _configure_matplotlib()
            from matplotlib.patches import FancyBboxPatch, Rectangle
        except ImportError:
            logger.warning("matplotlib is not installed; skipping picks queue card rendering.")
            return None

        picks = report.get("picks", [])[:15]
        dq = report.get("decision_queue") or {}
        open_cnt = len(report.get("paper_portfolio", {}).get("open_positions", []) or [])

        rows_n = max(1, len(picks))
        h_top = 0.85
        h_kpis = 1.05
        h_thead = 0.42
        row_h = 0.42
        h_body = rows_n * row_h + 0.14
        h_foot = 0.78
        total_h = h_top + h_kpis + h_thead + h_body + h_foot

        fig, ax = plt.subplots(figsize=(13.0, total_h), dpi=150)
        fig.patch.set_facecolor(BG_PAGE)
        ax.set_facecolor(BG_PAGE)
        ax.set_xlim(0, 100)
        ax.set_ylim(0, total_h)
        ax.axis("off")

        cursor = total_h

        # Header
        ax.text(2.2, cursor - 0.34, f"{trade_date}  波段決策佇列與選股清單", color=TXT_MAIN, fontsize=14, fontweight="bold", va="center")
        ax.text(2.2, cursor - 0.66, "動能依分數、低買依規模排列；標記今日是否可進場、受限理由與中文籌碼摘要", color=TXT_SUB, fontsize=8.3, va="center")
        cursor -= h_top

        # 3 Summary KPI cards
        cand_cnt = int(dq.get("candidate_count", len(report.get("picks", []))))
        act_cnt = int(dq.get("actionable_count", 0))
        max_slots = int(dq.get("max_slots", 8))
        held_cnt = int(dq.get("held_count", open_cnt))

        boxes = [
            ("候選", f"{cand_cnt} 檔", "多空純價量與法人策略聯集", TXT_MAIN),
            ("今日可進場", f"{act_cnt} 檔", "依盤勢名額與槽數過濾", COL_DOWN if act_cnt > 0 else TXT_MAIN),
            ("可持有槽位", f"{max_slots} 檔", f"目前持有 {held_cnt} 檔", TXT_MAIN),
        ]
        bw = 30.4
        bh = 0.86
        by = cursor - 0.94
        for idx, (k, v, sub, vcol) in enumerate(boxes):
            bx = 2.2 + idx * (bw + 2.2)
            ax.add_patch(FancyBboxPatch((bx, by), bw, bh, boxstyle="round,pad=0.02,rounding_size=0.14", facecolor=BG_CARD, edgecolor=BORDER, linewidth=1))
            ax.text(bx + 1.5, by + bh * 0.76, k, color=TXT_SUB, fontsize=8.3, va="center")
            ax.text(bx + 1.5, by + bh * 0.44, v, color=vcol, fontsize=13.5, fontweight="bold", va="center")
            ax.text(bx + 1.5, by + bh * 0.16, sub, color=TXT_MUTED, fontsize=7.6, va="center")
        cursor -= h_kpis

        # Table header
        ax.add_patch(Rectangle((2.2, cursor - h_thead + 0.04), 95.6, h_thead - 0.06, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        q_cols = [
            (2.9, "#", "left"),
            (5.6, "桶", "left"),
            (10.5, "標的", "left"),
            (23.2, "策略", "left"),
            (49.2, "收盤 / 漲跌", "right"),
            (51.4, "決策標記", "left"),
            (67.2, "籌碼與五維分點摘要", "left"),
        ]
        for cx, ctxt, ha in q_cols:
            ax.text(cx, cursor - h_thead * 0.48, ctxt, color=TXT_SUB, fontsize=8.0, fontweight="bold", va="center", ha=ha)
        cursor -= h_thead

        if not picks:
            ax.text(50, cursor - h_body * 0.5, "今日無符合條件之入選標的", color=TXT_SUB, fontsize=9.5, ha="center", va="center")
        else:
            for i, p in enumerate(picks):
                y = cursor - 0.07 - (i + 0.5) * row_h
                if i % 2 == 1:
                    ax.add_patch(Rectangle((2.2, y - row_h * 0.48), 95.6, row_h * 0.96, facecolor=BG_ALT_ROW, edgecolor="none"))
                b_lbl = str(p.get("bucket_label") or ("空方" if p.get("direction") == "SHORT" else "動能"))
                b_col = COL_ACCENT if b_lbl == "低買" else (COL_DOWN if b_lbl == "空方" else COL_UP)
                chg = float(p.get("change_percent", 0.0))
                chg_col = COL_UP if chg >= 0 else COL_DOWN

                mc = int(p.get("matched_count", 1) or 1)
                strat_raw = str(p.get("strategy_name", "")).replace("MACD＋KD 同步轉強", "MACD+KD轉強")
                strat_name = strat_raw[:10]
                strat_full = f"{strat_name}" + (f" +{mc-1}" if mc >= 2 else "")

                d_tags = p.get("decision_tags") or []
                d_raw = str(d_tags[0]) if d_tags else "—"
                d_txt = (
                    d_raw.replace("動能名額已滿（0，盤勢政策）", "動能名額滿(盤勢)")
                    .replace("持股槽位已滿 ", "槽位滿")
                )[:14]
                d_col = COL_DOWN if d_txt == "可進場" else (COL_WARN if ("滿" in d_txt or "警示" in d_txt) else TXT_SUB)

                chip_txt, chip_col = _format_chip_brief(p.get("chip_analysis", {}) or {})

                ax.text(2.9, y, str(i + 1), color=TXT_MUTED, fontsize=8.0, va="center")
                ax.text(5.6, y, b_lbl, color=b_col, fontsize=8.0, fontweight="bold", va="center")
                ax.text(10.5, y, f"{p.get('symbol')} {str(p.get('name',''))[:5]}", color=TXT_MAIN, fontsize=8.5, fontweight="bold", va="center")
                ax.text(23.2, y, strat_full, color=TXT_SUB, fontsize=8.0, va="center")
                ax.text(49.2, y, f"{float(p.get('close_price',0)):.2f} ({chg:+.1f}%)", color=chg_col, fontsize=8.2, fontweight="bold", va="center", ha="right")
                ax.text(51.4, y, d_txt, color=d_col, fontsize=7.9, fontweight="bold" if d_txt == "可進場" else "normal", va="center")
                ax.text(67.2, y, chip_txt, color=chip_col, fontsize=7.9, va="center")
        cursor -= h_body

        # Policy footer box
        ax.add_patch(FancyBboxPatch((2.2, 0.12), 95.6, h_foot - 0.22, boxstyle="round,pad=0.02,rounding_size=0.10", facecolor=BG_CARD, edgecolor=BORDER, linewidth=0.8))
        policy_txt = str(dq.get("policy_note") or "依大盤位階自動控管動能與低買配額。")
        ch_counts = dq.get("channel_counts") or {}
        ch_txt = " · ".join(f"{k} {v}" for k, v in ch_counts.items()) if ch_counts else ""
        ax.text(3.6, 0.12 + (h_foot - 0.22) * 0.68, f"盤勢政策：{policy_txt}", color=TXT_SUB, fontsize=7.8, va="center")
        ax.text(3.6, 0.12 + (h_foot - 0.22) * 0.28, (f"通道採納：{ch_txt}" if ch_txt else "僅供量化研究與複盤參考，不構成任何投資建議。")[:86], color=TXT_MUTED, fontsize=7.4, va="center")

        out_path = self.chart_dir / f"3_picks_queue_{trade_date}.png"
        fig.savefig(str(out_path), facecolor=BG_PAGE, bbox_inches="tight", pad_inches=0.12)
        plt.close(fig)
        logger.info("Rendered Card 3 (Picks & Decision Queue): %s", out_path)
        return out_path

    # ------------------------------------------------------------------
    # Card 4 (Weekly / Holiday-Aware): 週五限定模擬倉淨值曲線與本週複盤卡
    # ------------------------------------------------------------------
    def _should_send_weekly_card(self, db: RadarDatabase, trade_date: str) -> tuple[bool, str]:
        """Holiday-aware weekly trigger (handles Taiwan Friday holidays cleanly without double-sending).

        Fires ONCE per ISO calendar week when:
        - `trade_date` is Friday (normal trading week), OR
        - Today is Friday/Saturday and `trade_date` belongs to the SAME ISO week
          (e.g. Friday is a holiday so Thursday was the week's final trading day).
        """
        if not self.weekly_review_card:
            return False, ""
        try:
            td = dt.date.fromisoformat(trade_date)
        except ValueError:
            return False, ""

        iso_y, iso_w, td_wd = td.isocalendar()
        week_key = f"{iso_y}-W{iso_w:02d}"
        last_sent = db.get_checkpoint("weekly_report_sent", "ALL")
        if last_sent == week_key:
            return False, week_key

        today = dt.date.today()
        t_y, t_w, t_wd = today.isocalendar()
        today_week_key = f"{t_y}-W{t_w:02d}"

        if td_wd == 5 or (t_wd >= 5 and today_week_key == week_key):
            return True, week_key
        return False, week_key

    def render_weekly_review_card(
        self,
        db: RadarDatabase,
        report: Dict[str, Any],
        trade_date: str,
        week_key: str,
    ) -> Optional[Path]:
        try:
            plt = _configure_matplotlib()
            from matplotlib.patches import FancyBboxPatch
        except ImportError:
            logger.warning("matplotlib is not installed; skipping weekly review card.")
            return None

        acct_hist = db.get_paper_account_history(limit=60)
        try:
            td = dt.date.fromisoformat(trade_date)
        except ValueError:
            td = dt.date.today()
        week_start = (td - dt.timedelta(days=td.weekday())).isoformat()
        week_closed = db.get_closed_trades_between(week_start, trade_date)

        summary = report.get("paper_portfolio", {}).get("summary", {}) or {}
        init_cap = float(summary.get("initial_capital", 10_000_000.0) or 10_000_000.0)
        cur_eq = float(summary.get("total_equity", init_cap))
        cum_ret_pct = ((cur_eq / init_cap) - 1.0) * 100.0 if init_cap > 0 else 0.0

        # Weekly equity delta (latest vs last point before week_start, or first point of week)
        week_base_eq = init_cap
        if acct_hist:
            prior = [r for r in acct_hist if str(r["trade_date"]) < week_start]
            if prior:
                week_base_eq = float(prior[-1]["total_equity"])
            else:
                week_base_eq = float(acct_hist[0]["total_equity"])
        week_delta = cur_eq - week_base_eq
        week_delta_pct = ((cur_eq / week_base_eq) - 1.0) * 100.0 if week_base_eq > 0 else 0.0

        week_realized = sum(float(t.get("net_pnl", 0.0)) for t in week_closed)
        week_wins = sum(1 for t in week_closed if float(t.get("net_pnl", 0.0)) > 0)

        fig = plt.figure(figsize=(10.4, 5.1), dpi=150)
        fig.patch.set_facecolor(BG_PAGE)

        # Header text
        holiday_note = "（含連假調整為本週最後交易日）" if td.isoweekday() < 5 else ""
        fig.text(0.03, 0.92, f"{week_key} 週報  |  模擬倉淨值與本週複盤{holiday_note}", color=TXT_MAIN, fontsize=13.5, fontweight="bold")
        fig.text(0.97, 0.92, f"統計區間 {week_start} ~ {trade_date}", color=TXT_SUB, fontsize=9.0, ha="right")

        gs = fig.add_gridspec(1, 2, width_ratios=[1.35, 1.0], left=0.06, right=0.97, top=0.83, bottom=0.12, wspace=0.14)
        ax_eq = fig.add_subplot(gs[0, 0])
        ax_box = fig.add_subplot(gs[0, 1])

        # Left: Equity Curve
        ax_eq.set_facecolor(BG_CARD)
        for sp in ("top", "right"):
            ax_eq.spines[sp].set_visible(False)
        for sp in ("bottom", "left"):
            ax_eq.spines[sp].set_color(BORDER)

        if acct_hist:
            dates = [str(r["trade_date"])[5:] for r in acct_hist]
            equities = [float(r["total_equity"]) / 10000.0 for r in acct_hist]
            xs = list(range(len(dates)))
            line_col = COL_UP if cur_eq >= init_cap else COL_DOWN
            ax_eq.plot(xs, equities, color=line_col, linewidth=2.0, marker="o" if len(xs) <= 12 else None, markersize=3.5)
            ax_eq.fill_between(xs, equities, min(equities + [init_cap / 10000.0]) * 0.995, color=line_col, alpha=0.12)
            ax_eq.axhline(init_cap / 10000.0, color=TXT_MUTED, linestyle="--", linewidth=0.9, label="初始本金")
            tick_idx = sorted(set([0, len(xs) // 2, len(xs) - 1]))
            ax_eq.set_xticks(tick_idx)
            ax_eq.set_xticklabels([dates[i] for i in tick_idx], color=TXT_SUB, fontsize=8)
        else:
            ax_eq.text(0.5, 0.5, "尚無歷史淨值曲線資料", color=TXT_SUB, ha="center", va="center", transform=ax_eq.transAxes)

        ax_eq.set_title("模擬倉總權益走勢（萬元）", color=TXT_MAIN, fontsize=10, fontweight="bold", loc="left", pad=8)
        ax_eq.tick_params(axis="y", colors=TXT_SUB, labelsize=8)
        ax_eq.grid(True, linestyle=":", color=BORDER, alpha=0.7)

        # Right: Weekly Review Summary Box
        ax_box.set_xlim(0, 100)
        ax_box.set_ylim(0, 100)
        ax_box.axis("off")
        ax_box.add_patch(FancyBboxPatch((0, 0), 100, 100, boxstyle="round,pad=0.02,rounding_size=2.0", facecolor=BG_CARD, edgecolor=BORDER, linewidth=1))

        ax_box.text(6, 91, "本週績效摘要", color=TXT_MAIN, fontsize=10.5, fontweight="bold", va="center")
        metrics = [
            ("目前總權益", _fmt_wan(cur_eq), TXT_MAIN),
            ("本週淨值變化", f"{week_delta:+,.0f} ({week_delta_pct:+.2f}%)", COL_UP if week_delta >= 0 else COL_DOWN),
            ("累計總報酬率", f"{cum_ret_pct:+.2f}%", COL_UP if cum_ret_pct >= 0 else COL_DOWN),
            ("本週平倉損益", f"{week_realized:+,.0f}（{week_wins}/{len(week_closed)} 勝）", COL_UP if week_realized >= 0 else COL_DOWN),
            ("最大回撤 / 勝率", f"{float(summary.get('drawdown_pct',0))*100:+.1f}% / {float(summary.get('win_rate',0))*100:.0f}%", TXT_SUB),
        ]
        y = 79
        for k, v, vc in metrics:
            ax_box.text(6, y, k, color=TXT_SUB, fontsize=8.4, va="center")
            ax_box.text(94, y, v, color=vc, fontsize=8.8, fontweight="bold", va="center", ha="right")
            y -= 9.5

        ax_box.text(6, 28, "本週平倉明細", color=COL_ACCENT, fontsize=8.6, fontweight="bold", va="center")
        if not week_closed:
            ax_box.text(6, 18, "本週無平倉交易（續抱或空手觀望）。", color=TXT_MUTED, fontsize=8.0, va="center")
        else:
            cy = 20
            for tr in week_closed[-3:]:
                pnl = float(tr.get("net_pnl", 0.0))
                ax_box.text(6, cy, f"{tr['symbol']} {str(tr['name'])[:4]}  {float(tr['entry_price']):.1f}→{float(tr['exit_price']):.1f}", color=TXT_MAIN, fontsize=8.0, va="center")
                ax_box.text(94, cy, f"{pnl:+,.0f}", color=COL_UP if pnl >= 0 else COL_DOWN, fontsize=8.2, fontweight="bold", va="center", ha="right")
                cy -= 6.5

        fig.text(0.03, 0.03, "每週最後交易日自動彙整（遇週五休市自動順應至該週最後交易日，同一 ISO 週不重複推播）。", color=TXT_MUTED, fontsize=7.5)

        out_path = self.chart_dir / f"4_weekly_review_{trade_date}.png"
        fig.savefig(str(out_path), facecolor=BG_PAGE, bbox_inches="tight", pad_inches=0.12)
        plt.close(fig)
        logger.info("Rendered Card 4 (Weekly Review): %s", out_path)
        return out_path

    # Backward-compatible alias
    def render_daily_summary_card(
        self, report: Dict[str, Any], trade_date: str
    ) -> Optional[Path]:
        return self.render_picks_queue_card(report, trade_date)

    def render_kline_chart(
        self,
        db: RadarDatabase,
        pick: Dict[str, Any],
        trade_date: str,
    ) -> Optional[Path]:
        """Optional individual stock K-line card (only used when send_individual_charts=True)."""
        try:
            plt = _configure_matplotlib()
            from matplotlib.patches import Rectangle
        except ImportError:
            logger.warning("matplotlib is not installed; skipping headless K-line card rendering.")
            return None

        symbol = str(pick["symbol"])
        df = db.get_symbol_history_df(symbol, end_date=trade_date, limit=50)
        if df.empty or len(df) < 10:
            return None

        df = df.reset_index(drop=True)
        df["ma5"] = df["close"].rolling(5).mean()
        df["ma20"] = df["close"].rolling(20).mean()

        fig = plt.figure(figsize=(10.5, 5.2), dpi=140)
        fig.patch.set_facecolor("#ffffff")

        gs = fig.add_gridspec(2, 2, width_ratios=[1.45, 1.0], height_ratios=[3.2, 1.0], left=0.06, right=0.97, top=0.84, bottom=0.10, wspace=0.14, hspace=0.08)
        ax_price = fig.add_subplot(gs[0, 0])
        ax_vol = fig.add_subplot(gs[1, 0], sharex=ax_price)
        ax_info = fig.add_subplot(gs[:, 1])

        is_long = pick.get("direction", "LONG") != "SHORT"
        chg = float(pick.get("change_percent", 0))
        chg_col = "#dc2626" if chg >= 0 else "#059669"
        fig.text(0.06, 0.91, f"{symbol} {pick.get('name', '')}  |  {pick.get('strategy_name', '')}", fontsize=13.5, fontweight="bold", color="#0f172a")
        fig.text(0.97, 0.91, f"{float(pick.get('close_price', 0)):.2f} ({chg:+.2f}%)  •  {trade_date}", fontsize=12, fontweight="bold", color=chg_col, ha="right")

        for i, row in df.iterrows():
            o, h, l, c, v = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]), float(row["volume"])
            col = "#dc2626" if c >= o else "#059669"
            ax_price.plot([i, i], [l, h], color=col, linewidth=1.0)
            body_low = min(o, c)
            body_h = max(0.01, abs(c - o))
            ax_price.add_patch(Rectangle((i - 0.32, body_low), 0.64, body_h, facecolor=col, edgecolor=col, linewidth=0.5))
            ax_vol.bar(i, v / 1000.0, width=0.64, color=col, alpha=0.45)

        ax_price.plot(df.index, df["ma5"], color="#2563eb", linewidth=1.2, label="MA5")
        ax_price.plot(df.index, df["ma20"], color="#d97706", linewidth=1.2, label="MA20")

        refs = pick.get("reference_levels", {})
        for key, col, lbl in (
            ("breakout_level", "#0284c7", "突破" if is_long else "跌破"),
            ("atr_risk_level", "#dc2626", "風險"),
        ):
            val = refs.get(key)
            if val is not None and float(val) > 0:
                ax_price.axhline(float(val), color=col, linestyle="--", linewidth=0.95, alpha=0.85)
                ax_price.text(0.5, float(val), f" {lbl} {float(val):.1f}", color=col, fontsize=7.5, va="bottom")

        ax_price.grid(True, linestyle=":", alpha=0.45, color="#cbd5e1")
        ax_price.legend(loc="upper left", frameon=False, fontsize=8)
        ax_price.tick_params(labelbottom=False, labelsize=8, colors="#475569")
        ax_price.spines["top"].set_visible(False)
        ax_price.spines["right"].set_visible(False)

        ax_vol.grid(True, linestyle=":", alpha=0.4, color="#cbd5e1")
        ax_vol.set_ylabel("張", fontsize=8, color="#64748b")
        ax_vol.tick_params(labelsize=8, colors="#475569")
        ax_vol.spines["top"].set_visible(False)
        ax_vol.spines["right"].set_visible(False)
        tick_pos = [0, len(df) // 2, len(df) - 1]
        ax_vol.set_xticks(tick_pos)
        ax_vol.set_xticklabels([str(df.iloc[p]["trade_date"])[5:] for p in tick_pos], fontsize=8)

        ax_info.set_xlim(0, 100)
        ax_info.set_ylim(0, 100)
        ax_info.axis("off")
        ax_info.add_patch(Rectangle((0, 0), 100, 100, facecolor="#f8fafc", edgecolor="#e2e6ee", linewidth=1))

        y = 92
        ax_info.text(6, y, f"方向：{'多方 LONG' if is_long else '空方 SHORT'}  |  回測勝率 {float(pick.get('backtest_win_rate', 0))*100:.0f}%", fontsize=9, fontweight="bold", color="#0f172a")
        y -= 10
        ax_info.text(6, y, "入選理由", fontsize=8.5, fontweight="bold", color="#64748b")
        y -= 6
        for reason in pick.get("reasons", [])[:3]:
            for line in textwrap.wrap(f"• {reason}", width=22)[:2]:
                ax_info.text(6, y, line, fontsize=8.3, color="#1e293b")
                y -= 6.2
            y -= 1.2

        chip = pick.get("chip_analysis", {}) or {}
        chip_txt, _ = _format_chip_brief(chip)
        y = min(y - 3, 42)
        ax_info.text(6, y, f"籌碼：{chip_txt}", fontsize=8.4, fontweight="bold", color="#0f172a")
        y -= 6.5
        for line in textwrap.wrap(str(chip.get("note", "")), width=23)[:2]:
            ax_info.text(6, y, line, fontsize=7.6, color="#64748b")
            y -= 5.2

        ax_info.add_patch(Rectangle((5, 6), 90, 14, facecolor="#ffffff", edgecolor="#e2e6ee", linewidth=0.8))
        ax_info.text(10, 15.5, "突破位" if is_long else "跌破位", fontsize=7.5, color="#64748b")
        ax_info.text(10, 9.5, f"{float(refs.get('breakout_level', 0)):.1f}", fontsize=9, fontweight="bold", color="#0f172a")
        ax_info.text(40, 15.5, "MA20支撐" if is_long else "MA20反壓", fontsize=7.5, color="#64748b")
        ax_info.text(40, 9.5, f"{float(refs.get('support_ma20', 0)):.1f}", fontsize=9, fontweight="bold", color="#0f172a")
        ax_info.text(70, 15.5, "ATR風險", fontsize=7.5, color="#64748b")
        ax_info.text(70, 9.5, f"{float(refs.get('atr_risk_level', 0)):.1f}", fontsize=9, fontweight="bold", color="#dc2626")

        out_path = self.chart_dir / f"{symbol}_{trade_date}.png"
        fig.savefig(str(out_path), bbox_inches="tight", pad_inches=0.1)
        plt.close(fig)
        logger.info("Rendered individual K-line card: %s", out_path)
        return out_path

    def _build_header_text(self, report: Dict[str, Any], trade_date: str) -> str:
        weather = report.get("meta", {}).get("market_weather", {}) or {}
        wl = report.get("water_level_panel") or {}
        pp = report.get("paper_portfolio", {}) or {}
        summary = pp.get("summary", {}) or {}
        open_pos = pp.get("open_positions", []) or []
        pending_orders = pp.get("pending_orders", []) or []
        closed_today = [
            tr for tr in (pp.get("closed_trades", []) or [])
            if str(tr.get("exit_date", "")) == trade_date
        ]
        dq = report.get("decision_queue") or {}

        lit_s = f" | 水位燈 {wl.get('lit_count', 0)}/{wl.get('judgeable_count', 0)}" if wl.get("judgeable_count") else ""
        lines = [
            f"TW-Stock-Radar 盤後報告 ({trade_date})",
            f"大盤：{weather.get('label', '未知')}（上限 {float(weather.get('allowed_exposure_pct', 0))*100:.0f}%）{lit_s}",
            f"模擬倉：淨值 {float(summary.get('total_equity', 0)):,.0f} | 水位 {float(summary.get('exposure_pct', 0))*100:.1f}% | 未實現 {float(summary.get('unrealized_pnl', 0)):+,.0f}",
        ]

        if open_pos:
            pos_str = "、".join(
                f"{p['symbol']}{p['name']}({'新' if str(p.get('entry_date',''))==trade_date else ''}{float(p.get('unrealized_pnl_pct',0))*100:+.1f}%)"
                for p in open_pos[:5]
            )
            lines.append(f"持股 ({len(open_pos)})：{pos_str}")
        if closed_today:
            cl_str = "、".join(f"{t['symbol']}{t['name']}({float(t.get('net_pnl',0)):+,.0f})" for t in closed_today[:3])
            lines.append(f"今日平倉：{cl_str}")
        if pending_orders:
            pd_str = "、".join(
                f"{'賣' if str(o.get('action','BUY')).upper()=='SELL' else '買'}{o['symbol']}{o['name']}"
                for o in pending_orders[:4]
            )
            lines.append(f"明日開盤排隊 ({len(pending_orders)})：{pd_str}")

        lines.append(
            f"選股：{len(report.get('picks', []))} 檔（今日可進場 {int(dq.get('actionable_count', 0))} 檔）· 附圖：1.水位情緒 / 2.模擬倉 / 3.選股佇列"
        )
        return "\n".join(lines)

    def notify(self, db: RadarDatabase, report: Dict[str, Any]) -> Dict[str, Any]:
        """Generate 3 dedicated institutional overview cards and push as a single bundled message."""
        if not self.enabled:
            return {"ok": True, "skipped": True, "reason": "notifier disabled"}

        trade_date = str(
            report.get("meta", {}).get("trade_date")
            or report.get("meta", {}).get("generated_at", "")[:10]
        )
        header_text = self._build_header_text(report, trade_date)

        # Render the 3 dedicated overview cards in order
        core_cards: List[Path] = []
        for fn in (self.render_water_level_card, self.render_portfolio_card, self.render_picks_queue_card):
            p = fn(report, trade_date)
            if p is not None and p.is_file():
                core_cards.append(p)

        # Optional Card 4: Holiday-aware Friday / week-closing review card
        should_weekly, week_key = self._should_send_weekly_card(db, trade_date)
        weekly_included = False
        if should_weekly:
            wp = self.render_weekly_review_card(db, report, trade_date, week_key)
            if wp is not None and wp.is_file():
                core_cards.append(wp)
                weekly_included = True
                header_text += f"\n本週結算週報（{week_key}）：已附第 4 張淨值曲線與本週複盤圖"

        extra_charts: List[tuple[Dict[str, Any], Path]] = []
        if self.send_individual_charts and self.max_charts > 0:
            for pick in report.get("picks", [])[: self.max_charts]:
                chart_path = self.render_kline_chart(db, pick, trade_date)
                if chart_path is not None:
                    extra_charts.append((pick, chart_path))

        rendered_paths = [str(p) for p in core_cards] + [str(p) for _, p in extra_charts]
        results: Dict[str, Any] = {
            "ok": True,
            "core_cards_count": len(core_cards),
            "weekly_review_included": weekly_included,
            "send_individual_charts": self.send_individual_charts,
            "charts_rendered": rendered_paths,
            "channels": {},
        }

        tg_cfg = self.cfg.get("telegram", {})
        if tg_cfg.get("enabled") and tg_cfg.get("bot_token") and tg_cfg.get("chat_id"):
            try:
                tg_res = self._push_telegram(
                    bot_token=str(tg_cfg["bot_token"]),
                    chat_id=str(tg_cfg["chat_id"]),
                    header_text=header_text,
                    core_cards=core_cards,
                    charts=extra_charts,
                )
                results["channels"]["telegram"] = tg_res
                logger.info("Pushed %d image(s) to Telegram chat %s", tg_res.get("photos_sent", 0), tg_cfg["chat_id"])
            except Exception as exc:
                logger.error("Telegram push failed (non-fatal): %s", exc)
                results["channels"]["telegram"] = {"ok": False, "error": str(exc)}

        dc_cfg = self.cfg.get("discord", {})
        if dc_cfg.get("enabled") and dc_cfg.get("webhook_url"):
            try:
                dc_res = self._push_discord(
                    webhook_url=str(dc_cfg["webhook_url"]),
                    header_text=header_text,
                    core_cards=core_cards,
                    charts=extra_charts,
                )
                results["channels"]["discord"] = dc_res
                logger.info("Pushed %d image(s) to Discord webhook", dc_res.get("photos_sent", 0))
            except Exception as exc:
                logger.error("Discord push failed (non-fatal): %s", exc)
                results["channels"]["discord"] = {"ok": False, "error": str(exc)}

        if not results["channels"]:
            logger.warning(
                "Notifier rendered %d card(s) to %s, but no Telegram/Discord channel is enabled with credentials; skipping push.",
                len(core_cards),
                self.chart_dir,
            )

        if weekly_included and week_key:
            db.set_checkpoint("weekly_report_sent", "ALL", week_key, source="notifier")

        return results

    def _build_pick_caption(self, pick: Dict[str, Any]) -> str:
        reasons_txt = "\n".join(f"• {r}" for r in pick.get("reasons", [])[:3])
        chip_txt, _ = _format_chip_brief(pick.get("chip_analysis", {}) or {})
        return (
            f"[{pick.get('direction')}] {pick.get('symbol')} {pick.get('name')} "
            f"({pick.get('strategy_name')})\n"
            f"收盤：{pick.get('close_price')} ({float(pick.get('change_percent', 0)):+.2f}%)\n"
            f"籌碼：{chip_txt}\n"
            f"{reasons_txt}"
        )

    def _push_telegram(
        self,
        bot_token: str,
        chat_id: str,
        header_text: str,
        core_cards: List[Path],
        charts: List[tuple[Dict[str, Any], Path]],
    ) -> Dict[str, Any]:
        base = f"https://api.telegram.org/bot{bot_token}"
        sent = 0

        if len(core_cards) >= 2:
            # Send all 3 overview cards together as ONE clean album message (single notification ping)
            media_payload = []
            opened = []
            files_map = {}
            try:
                for idx, card_path in enumerate(core_cards):
                    attach_key = f"photo{idx}"
                    item: Dict[str, Any] = {"type": "photo", "media": f"attach://{attach_key}"}
                    if idx == 0:
                        item["caption"] = header_text[:1000]
                    media_payload.append(item)
                    fh = card_path.open("rb")
                    opened.append(fh)
                    files_map[attach_key] = (card_path.name, fh, "image/png")

                requests.post(
                    f"{base}/sendMediaGroup",
                    data={"chat_id": chat_id, "media": json.dumps(media_payload, ensure_ascii=False)},
                    files=files_map,
                    timeout=30,
                ).raise_for_status()
                sent += len(core_cards)
            finally:
                for fh in opened:
                    try:
                        fh.close()
                    except Exception:
                        pass
        elif len(core_cards) == 1:
            with core_cards[0].open("rb") as img:
                requests.post(
                    f"{base}/sendPhoto",
                    data={"chat_id": chat_id, "caption": header_text[:1000]},
                    files={"photo": img},
                    timeout=20,
                ).raise_for_status()
            sent += 1
        else:
            requests.post(
                f"{base}/sendMessage",
                json={"chat_id": chat_id, "text": header_text},
                timeout=15,
            ).raise_for_status()

        for pick, chart_path in charts:
            with chart_path.open("rb") as img:
                requests.post(
                    f"{base}/sendPhoto",
                    data={"chat_id": chat_id, "caption": self._build_pick_caption(pick)[:1000]},
                    files={"photo": img},
                    timeout=20,
                ).raise_for_status()
            sent += 1
        return {"ok": True, "photos_sent": sent}

    def _push_discord(
        self,
        webhook_url: str,
        header_text: str,
        core_cards: List[Path],
        charts: List[tuple[Dict[str, Any], Path]],
    ) -> Dict[str, Any]:
        sent = 0
        if core_cards:
            opened = []
            files_map = {}
            try:
                for idx, card_path in enumerate(core_cards):
                    fh = card_path.open("rb")
                    opened.append(fh)
                    files_map[f"files[{idx}]"] = (card_path.name, fh, "image/png")
                requests.post(
                    webhook_url,
                    data={"content": header_text[:1900]},
                    files=files_map,
                    timeout=30,
                ).raise_for_status()
                sent += len(core_cards)
            finally:
                for fh in opened:
                    try:
                        fh.close()
                    except Exception:
                        pass
        else:
            requests.post(webhook_url, json={"content": header_text}, timeout=15).raise_for_status()

        for pick, chart_path in charts:
            with chart_path.open("rb") as img:
                requests.post(
                    webhook_url,
                    data={"content": self._build_pick_caption(pick)[:1900]},
                    files={"file": (chart_path.name, img, "image/png")},
                    timeout=20,
                ).raise_for_status()
            sent += 1
        return {"ok": True, "photos_sent": sent}
