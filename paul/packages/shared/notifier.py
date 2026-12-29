"""Institutional dark-slate headless PNG card renderer & Telegram/Discord notifier for Paul.

Renders:
- TW Evening Card 1: Big-Money Turnover Top 15 + Dual-Index Regime + Foreign/Trust Net Buy Value Top 7
- TW Evening Card 2: Paul Right-Side Momentum Picks (Weekly >=20% / Monthly & New High / MA Pullback)
                     with Revenue Acceleration, 5D Broker Concentration, and Next-Day Entry/Stop Levels
- US Morning Card 1: US Indices + Dollar-Volume Top 12 + Weekly >=15%/20% Breakouts & TW Supply-Chain Hints
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

# Institutional Dark Slate Palette (strictly Noto CJK safe glyphs)
BG_PAGE = "#0d1117"
BG_CARD = "#161b22"
BG_HEADER = "#1c2330"
BG_ALT_ROW = "#131922"
BORDER = "#2a3342"
TXT_MAIN = "#f0f4f8"
TXT_SUB = "#9fb0c7"
TXT_MUTED = "#6d7f96"
COL_UP = "#f87171"      # Taiwan up = red
COL_DOWN = "#34d399"    # Taiwan down = green
COL_WARN = "#fbbf24"
COL_ACCENT = "#60a5fa"
COL_PURPLE = "#c084fc"


def _configure_matplotlib():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    available = {f.name for f in font_manager.fontManager.ttflist}
    preferred = [
        "Microsoft JhengHei",
        "Noto Sans CJK TC",
        "Noto Sans TC",
        "PingFang TC",
        "Heiti TC",
        "WenQuanYi Zen Hei",
        "SimHei",
        "DejaVu Sans",
    ]
    chosen = [name for name in preferred if name in available] or ["DejaVu Sans"]
    plt.rcParams["font.sans-serif"] = chosen
    plt.rcParams["axes.unicode_minus"] = False
    # Disable LaTeX mathtext parsing so multiple '$' currency signs never hijack CJK text
    plt.rcParams["text.parse_math"] = False
    return plt


def _regime_color(status: str) -> str:
    if status == "BULL":
        return COL_UP
    if status == "BEAR":
        return COL_DOWN
    return COL_WARN


class PaulNotifier:
    """Renders Paul's dedicated dark-slate cards and pushes bundled images to Telegram / Discord."""

    def __init__(self, cfg: Dict[str, Any], output_dir: str | Path) -> None:
        self.cfg = cfg.get("notifier", {}) or {}
        self.enabled = bool(self.cfg.get("enabled", False))
        self.output_dir = Path(output_dir)
        self.chart_dir = self.output_dir / "charts"
        self.chart_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # TW Card 1: 大錢金流、雙指數結構與法人買超金額排行
    # ------------------------------------------------------------------
    def render_tw_flows_card(self, report: Dict[str, Any]) -> Optional[Path]:
        plt = _configure_matplotlib()
        from matplotlib.patches import FancyBboxPatch, Rectangle

        trade_date = str(report.get("meta", {}).get("trade_date", ""))
        reg = report.get("market_regime", {}) or {}
        taiex = reg.get("taiex", {}) or {}
        otc = reg.get("otc", {}) or {}
        dist = reg.get("distribution_alarm", {}) or {}

        top_turn = (report.get("turnover_top20") or [])[:14]
        inst_1d = report.get("inst_value_1d") or {}
        top_f = (inst_1d.get("foreign") or [])[:6]
        top_t = (inst_1d.get("trust") or [])[:6]
        themes = (report.get("top_themes_in_money") or [])[:5]

        rows_n = max(12, len(top_turn))
        row_h = 0.36
        h_top = 0.85
        h_kpis = 1.05
        h_body = 0.42 + rows_n * row_h + 0.16
        h_foot = 0.65
        total_h = h_top + h_kpis + h_body + h_foot

        fig, ax = plt.subplots(figsize=(13.4, total_h), dpi=150)
        fig.patch.set_facecolor(BG_PAGE)
        ax.set_facecolor(BG_PAGE)
        ax.set_xlim(0, 100)
        ax.set_ylim(0, total_h)
        ax.axis("off")

        cursor = total_h
        ax.text(2.0, cursor - 0.32, f"{trade_date}  保羅哥台股金流風向（大錢排行榜 × 法人金額）", color=TXT_MAIN, fontsize=14.2, fontweight="bold", va="center")
        ax.text(2.0, cursor - 0.64, "緊盯大資金湧入族群與雙指數結構；開板家數偏高或破月季線時應收斂水位", color=TXT_SUB, fontsize=8.4, va="center")
        cursor -= h_top

        # 3 Regime KPI Boxes
        ob_cnt = int(dist.get("open_board_count", 0))
        lu_cnt = int(dist.get("limit_up_locked_count", 0))
        down_r = float(dist.get("down_ratio", 0.0)) * 100.0
        alarm_col = COL_WARN if (ob_cnt >= 12 or down_r >= 65.0) else COL_DOWN
        alarm_txt = f"鎖漲停 {lu_cnt} · 開板 {ob_cnt}"
        alarm_sub = f"下跌家數比 {down_r:.0f}%" + (" · 留意出貨" if (ob_cnt >= 12 or down_r >= 65.0) else " · 氣氛正常")

        kpi_boxes = [
            (
                "加權指數 TAIEX",
                f"{float(taiex.get('close', 0)):,.0f} ({float(taiex.get('change_pct', 0)):+.2f}%)",
                f"{taiex.get('label', '—')} · MA20 {float(taiex.get('ma20', 0)):,.0f} / MA60 {float(taiex.get('ma60', 0)):,.0f}",
                _regime_color(str(taiex.get("status", "NEUTRAL"))),
            ),
            (
                "櫃買指數 OTC",
                f"{float(otc.get('close', 0)):,.2f} ({float(otc.get('change_pct', 0)):+.2f}%)" if float(otc.get("close", 0)) > 0 else "未取得",
                f"{otc.get('label', '—')} · MA20 {float(otc.get('ma20', 0)):,.1f} / MA60 {float(otc.get('ma60', 0)):,.1f}" if float(otc.get("close", 0)) > 0 else "待連線更新 ^TWOII",
                _regime_color(str(otc.get("status", "NEUTRAL"))),
            ),
            ("盤後市場氣氛（出貨監控）", alarm_txt, alarm_sub, alarm_col),
        ]
        bw = 30.8
        bh = 0.86
        by = cursor - 0.94
        for idx, (k, v, sub, vcol) in enumerate(kpi_boxes):
            bx = 2.0 + idx * (bw + 1.8)
            ax.add_patch(FancyBboxPatch((bx, by), bw, bh, boxstyle="round,pad=0.02,rounding_size=0.14", facecolor=BG_CARD, edgecolor=BORDER, linewidth=1.0))
            ax.text(bx + 1.3, by + bh * 0.77, k, color=TXT_SUB, fontsize=8.2, va="center")
            ax.text(bx + 1.3, by + bh * 0.44, v, color=vcol, fontsize=11.6, fontweight="bold", va="center")
            ax.text(bx + 1.3, by + bh * 0.15, sub, color=TXT_MUTED, fontsize=7.5, va="center")
        cursor -= h_kpis

        # Left Panel (x: 2.0 ~ 56.0): Turnover Top 14
        body_top = cursor
        ax.add_patch(Rectangle((2.0, body_top - 0.38), 54.0, 0.36, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        ax.text(3.0, body_top - 0.20, "台股成交值前 14 名", color=COL_ACCENT, fontsize=8.4, fontweight="bold", va="center")
        ax.text(28.5, body_top - 0.20, "收盤 / 漲跌", color=TXT_SUB, fontsize=7.8, fontweight="bold", va="center", ha="right")
        ax.text(37.2, body_top - 0.20, "成交額", color=TXT_SUB, fontsize=7.8, fontweight="bold", va="center", ha="right")
        ax.text(44.2, body_top - 0.20, "20日上榜", color=TXT_SUB, fontsize=7.8, fontweight="bold", va="center", ha="right")
        ax.text(46.0, body_top - 0.20, "所屬族群", color=TXT_SUB, fontsize=7.8, fontweight="bold", va="center")

        for i, item in enumerate(top_turn):
            y = body_top - 0.42 - (i + 0.5) * row_h
            if i % 2 == 1:
                ax.add_patch(Rectangle((2.0, y - row_h * 0.48), 54.0, row_h * 0.96, facecolor=BG_ALT_ROW, edgecolor="none"))
            chg = float(item.get("change_pct", 0.0))
            c_col = COL_UP if chg >= 0 else COL_DOWN
            days20 = int(item.get("days_in_20d", 1))
            ax.text(2.8, y, f"{item['rank']:>2}", color=TXT_MUTED, fontsize=7.8, va="center")
            ax.text(6.0, y, f"{item['symbol']} {str(item['name'])[:4]}", color=TXT_MAIN, fontsize=8.2, fontweight="bold", va="center")
            ax.text(28.5, y, f"{float(item['close']):.1f} ({chg:+.1f}%)", color=c_col, fontsize=8.0, fontweight="bold", va="center", ha="right")
            ax.text(37.2, y, f"{float(item['turnover_yi']):.1f}億", color=TXT_MAIN, fontsize=8.0, va="center", ha="right")
            ax.text(44.2, y, f"{days20}天", color=COL_WARN if days20 >= 10 else TXT_SUB, fontsize=7.8, fontweight="bold" if days20 >= 10 else "normal", va="center", ha="right")
            ax.text(46.0, y, str(item.get("group", ""))[:7], color=TXT_SUB, fontsize=7.7, va="center")

        # Right Panel (x: 58.2 ~ 98.0): Top Foreign Value (top half) + Top Trust Value (bottom half)
        rx, rw = 58.2, 39.8
        # Foreign Top 6
        ax.add_patch(Rectangle((rx, body_top - 0.38), rw, 0.36, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        ax.text(rx + 1.0, body_top - 0.20, "外資今日買超金額前 6 大", color=COL_UP, fontsize=8.3, fontweight="bold", va="center")
        ax.text(rx + rw - 1.0, body_top - 0.20, "買超金額 / 張數", color=TXT_SUB, fontsize=7.7, va="center", ha="right")
        if not top_f:
            ax.text(rx + rw / 2, body_top - 1.1, "尚無外資買超明細", color=TXT_MUTED, fontsize=8.2, ha="center", va="center")
        else:
            for i, item in enumerate(top_f):
                y = body_top - 0.42 - (i + 0.5) * row_h
                if i % 2 == 1:
                    ax.add_patch(Rectangle((rx, y - row_h * 0.48), rw, row_h * 0.96, facecolor=BG_ALT_ROW, edgecolor="none"))
                val_yi = float(item.get("value_twd", 0.0)) / 1e8
                ax.text(rx + 1.0, y, f"{i+1}. {item['symbol']} {str(item['name'])[:5]}", color=TXT_MAIN, fontsize=8.1, fontweight="bold", va="center")
                ax.text(rx + rw - 1.0, y, f"+{val_yi:.1f}億 ({int(item.get('net_lots', 0)):+,}張)", color=COL_UP, fontsize=8.0, fontweight="bold", va="center", ha="right")

        # Trust Top 6 (starts halfway down right panel)
        trust_top = body_top - 0.42 - 6.4 * row_h
        ax.add_patch(Rectangle((rx, trust_top - 0.38), rw, 0.36, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        ax.text(rx + 1.0, trust_top - 0.20, "投信今日買超金額前 6 大", color=COL_PURPLE, fontsize=8.3, fontweight="bold", va="center")
        ax.text(rx + rw - 1.0, trust_top - 0.20, "買超金額 / 張數", color=TXT_SUB, fontsize=7.7, va="center", ha="right")
        if not top_t:
            ax.text(rx + rw / 2, trust_top - 1.1, "尚無投信買超明細", color=TXT_MUTED, fontsize=8.2, ha="center", va="center")
        else:
            for i, item in enumerate(top_t):
                y = trust_top - 0.42 - (i + 0.5) * row_h
                if i % 2 == 1:
                    ax.add_patch(Rectangle((rx, y - row_h * 0.48), rw, row_h * 0.96, facecolor=BG_ALT_ROW, edgecolor="none"))
                val_yi = float(item.get("value_twd", 0.0)) / 1e8
                ax.text(rx + 1.0, y, f"{i+1}. {item['symbol']} {str(item['name'])[:5]}", color=TXT_MAIN, fontsize=8.1, fontweight="bold", va="center")
                ax.text(rx + rw - 1.0, y, f"+{val_yi:.1f}億 ({int(item.get('net_lots', 0)):+,}張)", color=COL_PURPLE, fontsize=8.0, fontweight="bold", va="center", ha="right")

        # Footer: Money Theme Clusters
        ax.add_patch(FancyBboxPatch((2.0, 0.12), 96.0, h_foot - 0.20, boxstyle="round,pad=0.02,rounding_size=0.10", facecolor=BG_CARD, edgecolor=BORDER, linewidth=0.8))
        th_txt = " · ".join(f"{t['name']}({t['count']}檔)" for t in themes) if themes else "尚無細族群資料"
        ax.text(3.2, 0.12 + (h_foot - 0.20) * 0.52, f"大資金成交值前 20 族群聚落：{th_txt}", color=COL_WARN, fontsize=8.3, fontweight="bold", va="center")

        out_path = self.chart_dir / f"1_paul_tw_flows_{trade_date}.png"
        fig.savefig(str(out_path), facecolor=BG_PAGE, bbox_inches="tight", pad_inches=0.12)
        plt.close(fig)
        logger.info("Rendered Paul TW Card 1 (Flows): %s", out_path)
        return out_path

    # ------------------------------------------------------------------
    # TW Card 2: 保羅哥台股右側選股雷達（含營收加速與明日追強/防守價）
    # ------------------------------------------------------------------
    def render_tw_picks_card(self, report: Dict[str, Any], max_picks: int = 15) -> Optional[Path]:
        plt = _configure_matplotlib()
        from matplotlib.patches import FancyBboxPatch, Rectangle

        trade_date = str(report.get("meta", {}).get("trade_date", ""))
        picks = (report.get("picks") or [])[:max_picks]
        tc = report.get("track_counts") or {}

        rows_n = max(1, len(picks))
        row_h = 0.44
        h_top = 0.85
        h_kpis = 1.02
        h_thead = 0.42
        h_body = rows_n * row_h + 0.14
        h_foot = 0.72
        total_h = h_top + h_kpis + h_thead + h_body + h_foot

        fig, ax = plt.subplots(figsize=(14.0, total_h), dpi=150)
        fig.patch.set_facecolor(BG_PAGE)
        ax.set_facecolor(BG_PAGE)
        ax.set_xlim(0, 100)
        ax.set_ylim(0, total_h)
        ax.axis("off")

        cursor = total_h
        ax.text(2.0, cursor - 0.32, f"{trade_date}  保羅哥右側選股雷達（週K飆股 / 月K創高 / 均線拉回）", color=TXT_MAIN, fontsize=14.2, fontweight="bold", va="center")
        ax.text(2.0, cursor - 0.64, "進場靠趨勢與金流，出場靠紀律；右側標示明日承接／追強價與均線／週五防守位", color=TXT_SUB, fontsize=8.4, va="center")
        cursor -= h_top

        # 3 Track KPI Boxes
        kpis = [
            ("軌 1 · 週K飆股 (>=20%)", f"{int(tc.get('WEEKLY_20', 0))} 檔", "週漲>=20% 或放量過半年高", COL_UP),
            ("軌 2 · 月K長紅 / 創多年高", f"{int(tc.get('MONTHLY_HIGH', 0))} 檔", "首根月紅>=20% 或多頭創高", COL_WARN),
            ("軌 3 · 均線慣性拉回", f"{int(tc.get('MA_PULLBACK', 0))} 檔", "前週強勢股回測 5MA / 10MA", COL_ACCENT),
        ]
        bw = 30.8
        bh = 0.84
        by = cursor - 0.92
        for idx, (k, v, sub, vcol) in enumerate(kpis):
            bx = 2.0 + idx * (bw + 1.8)
            ax.add_patch(FancyBboxPatch((bx, by), bw, bh, boxstyle="round,pad=0.02,rounding_size=0.14", facecolor=BG_CARD, edgecolor=BORDER, linewidth=1.0))
            ax.text(bx + 1.3, by + bh * 0.77, k, color=TXT_SUB, fontsize=8.2, va="center")
            ax.text(bx + 1.3, by + bh * 0.44, v, color=vcol, fontsize=13.0, fontweight="bold", va="center")
            ax.text(bx + 1.3, by + bh * 0.15, sub, color=TXT_MUTED, fontsize=7.5, va="center")
        cursor -= h_kpis

        # Table header
        ax.add_patch(Rectangle((2.0, cursor - h_thead + 0.04), 96.0, h_thead - 0.06, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        cols = [
            (2.8, "#", "left"),
            (5.5, "軌道", "left"),
            (13.0, "標的 / 族群", "left"),
            (33.2, "收盤 (週漲)", "right"),
            (35.0, "動能與營收加速", "left"),
            (59.0, "5D分點", "right"),
            (61.0, "明日承接 / +7%追強", "left"),
            (78.8, "防守線 (MA10 / MA20 / 週五)", "left"),
        ]
        for cx, txt, ha in cols:
            ax.text(cx, cursor - h_thead * 0.48, txt, color=TXT_SUB, fontsize=7.9, fontweight="bold", va="center", ha=ha)
        cursor -= h_thead

        if not picks:
            ax.text(50, cursor - h_body * 0.5, "今日無符合右側動能門檻之標的（弱勢盤嚴控出手，耐心等待強勢股冒頭）", color=TXT_SUB, fontsize=9.2, ha="center", va="center")
        else:
            for i, p in enumerate(picks):
                y = cursor - 0.07 - (i + 0.5) * row_h
                if i % 2 == 1:
                    ax.add_patch(Rectangle((2.0, y - row_h * 0.48), 96.0, row_h * 0.96, facecolor=BG_ALT_ROW, edgecolor="none"))
                pt = p.get("primary_track", "WEEKLY_20")
                t_col = COL_UP if pt == "WEEKLY_20" else (COL_WARN if pt == "MONTHLY_HIGH" else COL_ACCENT)
                wk_g = float(p.get("weekly_gain_pct", 0.0))
                lv = p.get("levels") or {}
                th_label = (p.get("themes") or [p.get("industry_name") or ""])[0][:6]

                # Signals + Revenue acceleration
                sig_parts: List[str] = []
                if p.get("rev_accel"):
                    sig_parts.append(f"營收加速({p['rev_yoy_pct']:+.0f}%)")
                elif p.get("rev_yoy_pct") is not None:
                    sig_parts.append(f"YoY {p['rev_yoy_pct']:+.0f}%")
                if p.get("is_new_high"):
                    sig_parts.append("創高")
                if p.get("turnover_rank") and int(p["turnover_rank"]) <= 20:
                    sig_parts.append(f"金流#{p['turnover_rank']}")
                if p.get("wk_macd_rising") and len(sig_parts) < 3:
                    sig_parts.append("週MACD+")
                sig_txt = " · ".join(sig_parts[:3]) or "多頭排列"

                c5 = p.get("conc_5d")
                c5_txt = f"{float(c5)*100:+.1f}%" if c5 is not None else "—"
                c5_col = COL_UP if (c5 is not None and float(c5) > 0) else (COL_DOWN if (c5 is not None and float(c5) < 0) else TXT_MUTED)

                entry_txt = f"5MA {float(lv.get('ma5_entry',0)):.1f} / 追 {float(lv.get('chase_7pct',0)):.1f}"
                stop_txt = f"{float(lv.get('ma10_stop',0)):.1f} / {float(lv.get('ma20_stop',0)):.1f} / 週{float(lv.get('last_friday_close',0)):.1f}"

                ax.text(2.8, y, str(i + 1), color=TXT_MUTED, fontsize=7.9, va="center")
                ax.text(5.5, y, str(p.get("track_label", "")), color=t_col, fontsize=8.0, fontweight="bold", va="center")
                ax.text(13.0, y, f"{p['symbol']} {str(p['name'])[:4]} [{th_label}]", color=TXT_MAIN, fontsize=8.1, fontweight="bold", va="center")
                ax.text(33.2, y, f"{float(p['close']):.1f} ({wk_g:+.1f}%)", color=COL_UP if wk_g >= 0 else COL_DOWN, fontsize=8.0, fontweight="bold", va="center", ha="right")
                ax.text(35.0, y, sig_txt, color=COL_WARN if p.get("rev_accel") else TXT_SUB, fontsize=7.8, fontweight="bold" if p.get("rev_accel") else "normal", va="center")
                ax.text(59.0, y, c5_txt, color=c5_col, fontsize=8.0, fontweight="bold", va="center", ha="right")
                ax.text(61.0, y, entry_txt, color=COL_ACCENT, fontsize=7.8, va="center")
                ax.text(78.8, y, stop_txt, color=TXT_SUB, fontsize=7.8, va="center")
        cursor -= h_body

        # Footer
        ax.add_patch(FancyBboxPatch((2.0, 0.12), 96.0, h_foot - 0.20, boxstyle="round,pad=0.02,rounding_size=0.10", facecolor=BG_CARD, edgecolor=BORDER, linewidth=0.8))
        ax.text(3.2, 0.12 + (h_foot - 0.20) * 0.66, "出場紀律：有效跌破 10MA / 20MA 先閃；週線飆股每週五收盤破「上週五收盤價」果斷停損；硬停損控在 10%~15% 以內。", color=TXT_SUB, fontsize=7.9, va="center")
        ax.text(3.2, 0.12 + (h_foot - 0.20) * 0.26, "進場前請搭配商業故事檢核：是否有「供不應求 / 賣方市場 / 打入國際大客戶」新預期（僅供量化複盤，非投資建議）。", color=TXT_MUTED, fontsize=7.5, va="center")

        out_path = self.chart_dir / f"2_paul_tw_picks_{trade_date}.png"
        fig.savefig(str(out_path), facecolor=BG_PAGE, bbox_inches="tight", pad_inches=0.12)
        plt.close(fig)
        logger.info("Rendered Paul TW Card 2 (Picks): %s", out_path)
        return out_path

    # ------------------------------------------------------------------
    # US Morning Card: 美股大錢風向與週K強勢突破榜（對照台股供應鏈）
    # ------------------------------------------------------------------
    def render_us_radar_card(self, report: Dict[str, Any]) -> Optional[Path]:
        plt = _configure_matplotlib()
        from matplotlib.patches import FancyBboxPatch, Rectangle

        trade_date = str(report.get("meta", {}).get("trade_date", ""))
        indices = (report.get("indices") or [])[:3]
        top_turn = (report.get("turnover_top20") or [])[:12]
        breakouts = (report.get("breakouts") or [])[:12]
        top_themes = (report.get("top_themes") or [])[:4]

        rows_n = max(10, len(top_turn), len(breakouts))
        row_h = 0.37
        h_top = 0.85
        h_kpis = 1.02
        h_body = 0.42 + rows_n * row_h + 0.16
        h_foot = 0.72
        total_h = h_top + h_kpis + h_body + h_foot

        fig, ax = plt.subplots(figsize=(13.8, total_h), dpi=150)
        fig.patch.set_facecolor(BG_PAGE)
        ax.set_facecolor(BG_PAGE)
        ax.set_xlim(0, 100)
        ax.set_ylim(0, total_h)
        ax.axis("off")

        cursor = total_h
        ax.text(2.0, cursor - 0.32, f"{trade_date}  保羅哥美股大錢早報（華爾街成交值 Top 12 × 週K飆股）", color=TXT_MAIN, fontsize=14.2, fontweight="bold", va="center")
        ax.text(2.0, cursor - 0.64, "追蹤國際主流資金去向與美股週線強勢領頭羊，提早對照今日台股供應鏈連動題材", color=TXT_SUB, fontsize=8.4, va="center")
        cursor -= h_top

        # 3 US Index Boxes
        bw = 30.8
        bh = 0.84
        by = cursor - 0.92
        for idx, ind in enumerate(indices):
            bx = 2.0 + idx * (bw + 1.8)
            ax.add_patch(FancyBboxPatch((bx, by), bw, bh, boxstyle="round,pad=0.02,rounding_size=0.14", facecolor=BG_CARD, edgecolor=BORDER, linewidth=1.0))
            ax.text(bx + 1.3, by + bh * 0.77, str(ind.get("name", "")), color=TXT_SUB, fontsize=8.3, va="center")
            chg = float(ind.get("change_pct", 0.0))
            v_txt = f"{float(ind.get('close', 0)):,.1f} ({chg:+.2f}%)" if float(ind.get("close", 0)) > 0 else "—"
            ax.text(bx + 1.3, by + bh * 0.44, v_txt, color=_regime_color(str(ind.get("status", "NEUTRAL"))), fontsize=11.8, fontweight="bold", va="center")
            ax.text(bx + 1.3, by + bh * 0.15, f"{ind.get('label', '—')} · MA20 {float(ind.get('ma20', 0)):,.0f} / MA60 {float(ind.get('ma60', 0)):,.0f}", color=TXT_MUTED, fontsize=7.5, va="center")
        cursor -= h_kpis

        body_top = cursor
        # Left Panel (x: 2.0 ~ 49.0): US Dollar Volume Top 12
        ax.add_patch(Rectangle((2.0, body_top - 0.38), 47.0, 0.36, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        ax.text(3.0, body_top - 0.20, "美股成交值 Top 12（億美元）", color=COL_ACCENT, fontsize=8.3, fontweight="bold", va="center")
        ax.text(28.5, body_top - 0.20, "日 / 週漲跌", color=TXT_SUB, fontsize=7.7, va="center", ha="right")
        ax.text(36.2, body_top - 0.20, "成交值", color=TXT_SUB, fontsize=7.7, va="center", ha="right")
        ax.text(37.6, body_top - 0.20, "主線主題", color=TXT_SUB, fontsize=7.7, va="center")

        for i, item in enumerate(top_turn):
            y = body_top - 0.42 - (i + 0.5) * row_h
            if i % 2 == 1:
                ax.add_patch(Rectangle((2.0, y - row_h * 0.48), 47.0, row_h * 0.96, facecolor=BG_ALT_ROW, edgecolor="none"))
            d_c = float(item.get("change_pct", 0.0))
            w_c = float(item.get("weekly_gain_pct", 0.0))
            ax.text(2.8, y, f"{item['rank']:>2}", color=TXT_MUTED, fontsize=7.8, va="center")
            ax.text(6.0, y, str(item["symbol"]), color=TXT_MAIN, fontsize=8.3, fontweight="bold", va="center")
            ax.text(28.5, y, f"{d_c:+.1f}% / 週{w_c:+.1f}%", color=COL_UP if w_c >= 0 else COL_DOWN, fontsize=7.9, fontweight="bold", va="center", ha="right")
            ax.text(36.2, y, f"${float(item.get('dollar_vol_b', 0)):.1f}B", color=TXT_MAIN, fontsize=7.9, va="center", ha="right")
            ax.text(37.6, y, str(item.get("theme", ""))[:7], color=TXT_SUB, fontsize=7.7, va="center")

        # Right Panel (x: 51.0 ~ 98.0): US Weekly Breakouts + TW Supply-Chain Hint
        rx, rw = 51.0, 47.0
        ax.add_patch(Rectangle((rx, body_top - 0.38), rw, 0.36, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        ax.text(rx + 1.0, body_top - 0.20, "美股週K強勢突破榜", color=COL_UP, fontsize=8.3, fontweight="bold", va="center")
        ax.text(rx + 25.5, body_top - 0.20, "收盤 / 週漲", color=TXT_SUB, fontsize=7.7, va="center", ha="right")
        ax.text(rx + 27.0, body_top - 0.20, "台股供應鏈對照", color=TXT_SUB, fontsize=7.7, va="center")

        if not breakouts:
            ax.text(rx + rw / 2, body_top - 1.6, "本週無達 >=15% 週K強勢突破門檻之標的", color=TXT_MUTED, fontsize=8.4, ha="center", va="center")
        else:
            for i, b in enumerate(breakouts):
                y = body_top - 0.42 - (i + 0.5) * row_h
                if i % 2 == 1:
                    ax.add_patch(Rectangle((rx, y - row_h * 0.48), rw, row_h * 0.96, facecolor=BG_ALT_ROW, edgecolor="none"))
                wg = float(b.get("weekly_gain_pct", 0.0))
                tag_col = COL_UP if wg >= 20.0 else COL_WARN
                ax.text(rx + 1.0, y, f"{b['symbol']}", color=TXT_MAIN, fontsize=8.3, fontweight="bold", va="center")
                ax.text(rx + 7.5, y, str(b.get("signal_tag", ""))[:7], color=tag_col, fontsize=7.4, fontweight="bold", va="center")
                ax.text(rx + 25.5, y, f"${float(b['close']):.1f} ({wg:+.1f}%)", color=tag_col, fontsize=7.9, fontweight="bold", va="center", ha="right")
                ax.text(rx + 27.0, y, str(b.get("tw_hint", ""))[:13], color=COL_ACCENT, fontsize=7.7, va="center")

        # Footer: Theme Heat -> TW linkage
        ax.add_patch(FancyBboxPatch((2.0, 0.12), 96.0, h_foot - 0.20, boxstyle="round,pad=0.02,rounding_size=0.10", facecolor=BG_CARD, edgecolor=BORDER, linewidth=0.8))
        th_summary = " · ".join(f"{t['theme']}({t['count']}檔/${t['sum_b']:.0f}B)" for t in top_themes) if top_themes else "—"
        tw_summary = " / ".join(dict.fromkeys(str(t["tw_hint"]).split("/")[0] for t in top_themes if t.get("tw_hint"))) or "—"
        ax.text(3.2, 0.12 + (h_foot - 0.20) * 0.66, f"華爾街大資金聚焦主題：{th_summary}", color=COL_WARN, fontsize=8.1, fontweight="bold", va="center")
        ax.text(3.2, 0.12 + (h_foot - 0.20) * 0.25, f"今日台股早盤優先觀察連動族群：{tw_summary}（週K>=20% 美股拉回 5MA 亦為重點觀察）", color=TXT_SUB, fontsize=7.7, va="center")

        out_path = self.chart_dir / f"1_paul_us_radar_{trade_date}.png"
        fig.savefig(str(out_path), facecolor=BG_PAGE, bbox_inches="tight", pad_inches=0.12)
        plt.close(fig)
        logger.info("Rendered Paul US Card 1 (Radar): %s", out_path)
        return out_path

    # ------------------------------------------------------------------
    # Push Bundled Images to Telegram / Discord
    # ------------------------------------------------------------------
    def push_cards(self, header_text: str, cards: List[Path], dry_run: bool = False) -> Dict[str, Any]:
        valid_cards = [p for p in cards if p is not None and p.is_file()]
        results: Dict[str, Any] = {
            "ok": True,
            "cards_rendered": [str(p) for p in valid_cards],
            "channels": {},
        }
        if dry_run or not self.enabled:
            results["skipped"] = True
            return results

        tg = self.cfg.get("telegram", {}) or {}
        if tg.get("enabled") and tg.get("bot_token") and tg.get("chat_id"):
            try:
                results["channels"]["telegram"] = self._push_telegram(
                    str(tg["bot_token"]), str(tg["chat_id"]), header_text, valid_cards
                )
                logger.info("Pushed %d Paul card(s) to Telegram chat %s", len(valid_cards), tg["chat_id"])
            except Exception as exc:
                logger.error("Paul Telegram push failed after retries: %s", exc)
                results["channels"]["telegram"] = {"ok": False, "error": str(exc)}

        dc = self.cfg.get("discord", {}) or {}
        if dc.get("enabled") and dc.get("webhook_url"):
            try:
                results["channels"]["discord"] = self._push_discord(
                    str(dc["webhook_url"]), header_text, valid_cards
                )
                logger.info("Pushed %d Paul card(s) to Discord webhook", len(valid_cards))
            except Exception as exc:
                logger.error("Paul Discord push failed after retries: %s", exc)
                results["channels"]["discord"] = {"ok": False, "error": str(exc)}

        if not results["channels"]:
            logger.warning("Paul notifier rendered %d card(s), but no Telegram/Discord channel is enabled.", len(valid_cards))
        return results

    def _push_telegram(self, bot_token: str, chat_id: str, caption: str, cards: List[Path]) -> Dict[str, Any]:
        base = f"https://api.telegram.org/bot{bot_token}"
        last_exc: Optional[Exception] = None
        for attempt in range(1, 4):
            try:
                if len(cards) >= 2:
                    media_payload = []
                    opened = []
                    files_map = {}
                    try:
                        for idx, cp in enumerate(cards):
                            key = f"photo{idx}"
                            item: Dict[str, Any] = {"type": "photo", "media": f"attach://{key}"}
                            if idx == 0:
                                item["caption"] = caption[:1000]
                            media_payload.append(item)
                            fh = cp.open("rb")
                            opened.append(fh)
                            files_map[key] = (cp.name, fh, "image/png")
                        requests.post(
                            f"{base}/sendMediaGroup",
                            data={"chat_id": chat_id, "media": json.dumps(media_payload, ensure_ascii=False)},
                            files=files_map,
                            timeout=30,
                        ).raise_for_status()
                    finally:
                        for fh in opened:
                            try:
                                fh.close()
                            except Exception:
                                pass
                    return {"ok": True, "photos_sent": len(cards)}
                if len(cards) == 1:
                    with cards[0].open("rb") as fh:
                        requests.post(
                            f"{base}/sendPhoto",
                            data={"chat_id": chat_id, "caption": caption[:1000]},
                            files={"photo": fh},
                            timeout=25,
                        ).raise_for_status()
                    return {"ok": True, "photos_sent": 1}
                return {"ok": True, "photos_sent": 0}
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_exc = exc
                if attempt < 3:
                    logger.warning("Telegram upload reset/timeout (attempt %d/3); retrying in %ds...", attempt, attempt * 3)
                    time.sleep(attempt * 3)
                    continue
                raise
        if last_exc:
            raise last_exc
        return {"ok": True, "photos_sent": 0}

    def _push_discord(self, webhook_url: str, content: str, cards: List[Path]) -> Dict[str, Any]:
        if not cards:
            return {"ok": True, "photos_sent": 0}
        last_exc: Optional[Exception] = None
        for attempt in range(1, 4):
            opened = []
            files_map = {}
            try:
                for idx, cp in enumerate(cards):
                    fh = cp.open("rb")
                    opened.append(fh)
                    files_map[f"files[{idx}]"] = (cp.name, fh, "image/png")
                requests.post(
                    webhook_url,
                    data={"content": content[:1900]},
                    files=files_map,
                    timeout=30,
                ).raise_for_status()
                return {"ok": True, "photos_sent": len(cards)}
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_exc = exc
                if attempt < 3:
                    logger.warning("Discord upload reset/timeout (attempt %d/3); retrying in %ds...", attempt, attempt * 3)
                    time.sleep(attempt * 3)
                    continue
                raise
            finally:
                for fh in opened:
                    try:
                        fh.close()
                    except Exception:
                        pass
        if last_exc:
            raise last_exc
        return {"ok": True, "photos_sent": len(cards)}
