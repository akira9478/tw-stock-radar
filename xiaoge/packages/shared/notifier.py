"""Institutional dark-slate headless PNG card renderer & Telegram/Discord notifier for Xiaoge.

Renders 2 ultra-clear cards + optional plain-language Action Playbook text:
- Card 1 (`1_xiaoge_long_<date>.png`): Long & Low-Base Opportunities (剛開布林 / 主投同買 / 平行通道 / 地板承接 / 春天存股)
  with 主1/主5/主10, Volume Ratio, Season/Stage, AND direct plain-language operation hint right on the card!
- Card 2 (`2_xiaoge_short_events_<date>.png`): High-Risk Short Alerts + Disposal Rhythm + Stock Futures Spread + Insider Dump Filters
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

BG_PAGE = "#0d1117"
BG_CARD = "#161b22"
BG_HEADER = "#1c2330"
BG_ALT_ROW = "#131922"
BORDER = "#2a3342"
TXT_MAIN = "#f0f4f8"
TXT_SUB = "#9fb0c7"
TXT_MUTED = "#6d7f96"
COL_UP = "#f87171"
COL_DOWN = "#34d399"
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
    plt.rcParams["text.parse_math"] = False
    return plt


def _fmt_main_triplet(p: Dict[str, Any]) -> str:
    parts = []
    for k in ("main_1", "main_5", "main_10"):
        v = p.get(k)
        parts.append(f"{float(v):+.0f}" if v is not None else "—")
    return "/".join(parts)


class XiaogeNotifier:
    """Renders Xiaoge's 2 dark-slate cards and pushes bundled images + plain-language playbooks."""

    def __init__(self, cfg: Dict[str, Any], output_dir: str | Path) -> None:
        self.cfg = cfg.get("notifier", {}) or {}
        self.enabled = bool(self.cfg.get("enabled", False))
        self.include_playbook_text = bool(self.cfg.get("include_playbook_text", True))
        self.output_dir = Path(output_dir)
        self.chart_dir = self.output_dir / "charts"
        self.chart_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Card 1: 多方籌碼通道與低基期機會（附白話明日操作劇本）
    # ------------------------------------------------------------------
    def render_long_card(self, report: Dict[str, Any], max_picks: int = 14) -> Optional[Path]:
        plt = _configure_matplotlib()
        from matplotlib.patches import FancyBboxPatch, Rectangle

        meta = report.get("meta", {})
        trade_date = str(meta.get("trade_date", ""))
        picks = (report.get("long_picks") or [])[:max_picks]

        cnt_bb = sum(1 for p in report.get("long_picks", []) if "布林" in str(p.get("strategy_label", "")) or "通道" in str(p.get("strategy_label", "")))
        cnt_mt = sum(1 for p in report.get("long_picks", []) if "主投" in str(p.get("strategy_label", "")))
        cnt_low = sum(1 for p in report.get("long_picks", []) if "地板" in str(p.get("strategy_label", "")) or "春天" in str(p.get("strategy_label", "")))

        rows_n = max(1, len(picks))
        row_h = 0.44
        h_top = 0.85
        h_kpis = 1.00
        h_thead = 0.42
        h_body = rows_n * row_h + 0.14
        h_foot = 0.68
        total_h = h_top + h_kpis + h_thead + h_body + h_foot

        fig, ax = plt.subplots(figsize=(14.2, total_h), dpi=150)
        fig.patch.set_facecolor(BG_PAGE)
        ax.set_facecolor(BG_PAGE)
        ax.set_xlim(0, 100)
        ax.set_ylim(0, total_h)
        ax.axis("off")

        cursor = total_h
        ax.text(2.0, cursor - 0.32, f"{trade_date}  小哥多方籌碼通道與低基期選股（附白話操作建議）", color=TXT_MAIN, fontsize=14.0, fontweight="bold", va="center")
        ax.text(2.0, cursor - 0.64, "涵蓋剛開布林 / 主投同買 / 平行通道 / 地板爆量承接 / 春天存股；已自動排除高檔內部人一般交易轉讓", color=TXT_SUB, fontsize=8.3, va="center")
        cursor -= h_top

        kpis = [
            ("布林 / 通道突破", f"{cnt_bb} 檔", "剛開布林(斜率0.1~1) & 平行上行", COL_UP),
            ("主投同買集中", f"{cnt_mt} 檔", "主1/主5/主10正向 + 投信買超", COL_PURPLE),
            ("地板承接 / 春天存股", f"{cnt_low} 檔", f"全市場破地板 {meta.get('floor_break_market_count', 0)} 檔", COL_ACCENT),
        ]
        bw, bh = 30.8, 0.82
        by = cursor - 0.90
        for idx, (k, v, sub, vcol) in enumerate(kpis):
            bx = 2.0 + idx * (bw + 1.8)
            ax.add_patch(FancyBboxPatch((bx, by), bw, bh, boxstyle="round,pad=0.02,rounding_size=0.14", facecolor=BG_CARD, edgecolor=BORDER, linewidth=1.0))
            ax.text(bx + 1.3, by + bh * 0.77, k, color=TXT_SUB, fontsize=8.2, va="center")
            ax.text(bx + 1.3, by + bh * 0.44, v, color=vcol, fontsize=12.8, fontweight="bold", va="center")
            ax.text(bx + 1.3, by + bh * 0.15, sub, color=TXT_MUTED, fontsize=7.5, va="center")
        cursor -= h_kpis

        ax.add_patch(Rectangle((2.0, cursor - h_thead + 0.04), 96.0, h_thead - 0.06, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        cols = [
            (2.8, "#", "left"),
            (5.4, "型態", "left"),
            (14.5, "標的", "left"),
            (33.5, "收盤 / 漲跌", "right"),
            (46.8, "主1/主5/主10%", "right"),
            (48.8, "量比 · 週期(位階)", "left"),
            (66.5, "白話明日操作建議", "left"),
        ]
        for cx, txt, ha in cols:
            ax.text(cx, cursor - h_thead * 0.48, txt, color=TXT_SUB, fontsize=7.9, fontweight="bold", va="center", ha=ha)
        cursor -= h_thead

        if not picks:
            ax.text(50, cursor - h_body * 0.5, "今日無符合小哥多方籌碼通道或低基期門檻之標的", color=TXT_SUB, fontsize=9.2, ha="center", va="center")
        else:
            for i, p in enumerate(picks):
                y = cursor - 0.07 - (i + 0.5) * row_h
                if i % 2 == 1:
                    ax.add_patch(Rectangle((2.0, y - row_h * 0.48), 96.0, row_h * 0.96, facecolor=BG_ALT_ROW, edgecolor="none"))
                sl = str(p.get("strategy_label", ""))
                s_col = COL_UP if "布林" in sl else (COL_PURPLE if "主投" in sl else (COL_WARN if "等投信" in sl else COL_ACCENT))
                chg = float(p.get("change_pct", 0.0))
                m_str = _fmt_main_triplet(p)
                m5 = p.get("main_5")
                m_col = COL_UP if (m5 is not None and float(m5) > 0) else (COL_DOWN if (m5 is not None and float(m5) < 0) else TXT_MUTED)
                vr = float(p.get("vol_ratio_20", 0.0))
                bb_st = float(p.get("bb_stage", p.get("stage", 0.0)))
                st_txt = f"{vr:.1f}x · {p.get('season', '')}(位{bb_st:+.1f})"
                if p.get("dividend_yield") and "春天" in sl:
                    st_txt = f"殖{p['dividend_yield']:.1f}% · 春天(位{bb_st:+.1f})"
                hint = str(p.get("card_hint", ""))
                h_col = COL_WARN if ("勿" in hint or "等" in hint) else COL_DOWN

                ax.text(2.8, y, str(i + 1), color=TXT_MUTED, fontsize=7.9, va="center")
                ax.text(5.4, y, sl[:6], color=s_col, fontsize=8.0, fontweight="bold", va="center")
                ax.text(14.5, y, f"{p['symbol']} {str(p['name'])[:5]}", color=TXT_MAIN, fontsize=8.2, fontweight="bold", va="center")
                ax.text(33.5, y, f"{float(p['close']):.1f} ({chg:+.1f}%)", color=COL_UP if chg >= 0 else COL_DOWN, fontsize=8.0, fontweight="bold", va="center", ha="right")
                ax.text(46.8, y, m_str, color=m_col, fontsize=8.0, fontweight="bold", va="center", ha="right")
                ax.text(48.8, y, st_txt, color=TXT_SUB, fontsize=7.8, va="center")
                ax.text(66.5, y, hint[:24], color=h_col, fontsize=8.0, fontweight="bold", va="center")
        cursor -= h_body

        ax.add_patch(FancyBboxPatch((2.0, 0.12), 96.0, h_foot - 0.20, boxstyle="round,pad=0.02,rounding_size=0.10", facecolor=BG_CARD, edgecolor=BORDER, linewidth=0.8))
        ax.text(3.2, 0.12 + (h_foot - 0.20) * 0.52, "口訣：剛開布林混隔日沖不追高、等早盤賣壓消化；強勢股「綠下」接勝率高；完整逐檔操作劇本見本則推播文字。", color=TXT_SUB, fontsize=7.9, va="center")

        out_path = self.chart_dir / f"1_xiaoge_long_{trade_date}.png"
        fig.savefig(str(out_path), facecolor=BG_PAGE, bbox_inches="tight", pad_inches=0.12)
        plt.close(fig)
        logger.info("Rendered Xiaoge Card 1 (Long): %s", out_path)
        return out_path

    # ------------------------------------------------------------------
    # Card 2: 空方高檔警示 × 處置股節奏 × 個股期貨價差 × 內部人排雷
    # ------------------------------------------------------------------
    def render_short_events_card(self, report: Dict[str, Any]) -> Optional[Path]:
        plt = _configure_matplotlib()
        from matplotlib.patches import FancyBboxPatch, Rectangle

        meta = report.get("meta", {})
        trade_date = str(meta.get("trade_date", ""))
        shorts = (report.get("short_picks") or [])[:7]
        disposals = (report.get("disposal_alerts") or [])[:6]
        futures = (report.get("futures_alerts") or [])[:5]
        insiders = (report.get("insider_warnings") or [])[:5]
        red_env = meta.get("red_envelope_event")

        row_h = 0.40
        h_top = 0.85
        h_short = 0.42 + max(1, len(shorts)) * row_h + 0.18
        bottom_rows = max(4, len(disposals), len(futures) + min(3, len(insiders)) + 1)
        h_bottom = 0.42 + bottom_rows * 0.37 + 0.20
        h_foot = 0.72
        total_h = h_top + h_short + h_bottom + h_foot

        fig, ax = plt.subplots(figsize=(14.2, total_h), dpi=150)
        fig.patch.set_facecolor(BG_PAGE)
        ax.set_facecolor(BG_PAGE)
        ax.set_xlim(0, 100)
        ax.set_ylim(0, total_h)
        ax.axis("off")

        cursor = total_h
        ax.text(2.0, cursor - 0.32, f"{trade_date}  小哥高檔出貨警示 × 處置股節奏 × 股期價差與排雷", color=TXT_MAIN, fontsize=14.0, fontweight="bold", va="center")
        ax.text(2.0, cursor - 0.64, "高檔反彈隔日沖短空（過高/漲停必砍）、處置進出關節奏、期現套利與內部人申報轉讓紅牌排雷", color=TXT_SUB, fontsize=8.3, va="center")
        cursor -= h_top

        # Top Section: Short / High-Risk Distribution Alerts
        ax.add_patch(Rectangle((2.0, cursor - 0.38), 96.0, 0.36, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        s_cols = [
            (2.8, "警訊類型", "left"),
            (13.5, "標的", "left"),
            (32.5, "收盤 / 漲跌", "right"),
            (46.0, "月乖 / 年乖 / 主5", "right"),
            (48.0, "排雷與異常標籤", "left"),
            (67.5, "白話風控／短空劇本", "left"),
        ]
        for cx, txt, ha in s_cols:
            ax.text(cx, cursor - 0.20, txt, color=COL_WARN if cx == 2.8 else TXT_SUB, fontsize=7.9, fontweight="bold", va="center", ha=ha)

        if not shorts:
            ax.text(50, cursor - 0.62, "今日無符合高檔隔日沖短空或大乖離派發條件之標的", color=TXT_MUTED, fontsize=8.6, ha="center", va="center")
        else:
            for i, p in enumerate(shorts):
                y = cursor - 0.42 - (i + 0.5) * row_h
                if i % 2 == 1:
                    ax.add_patch(Rectangle((2.0, y - row_h * 0.48), 96.0, row_h * 0.96, facecolor=BG_ALT_ROW, edgecolor="none"))
                chg = float(p.get("change_pct", 0.0))
                m5_s = f"{float(p['main_5']):+.0f}%" if p.get("main_5") is not None else "—"
                metric_s = f"{float(p.get('bias_m', 0)):+.0f}% / {float(p.get('bias_y', 0)):+.0f}% / {m5_s}"
                flags_s = "、".join((p.get("risk_flags") or [])[:1] or (p.get("next_day_names") or [])[:2]) or "籌碼轉弱"
                ax.text(2.8, y, str(p.get("strategy_label", ""))[:6], color=COL_DOWN, fontsize=8.0, fontweight="bold", va="center")
                ax.text(13.5, y, f"{p['symbol']} {str(p['name'])[:5]}", color=TXT_MAIN, fontsize=8.2, fontweight="bold", va="center")
                ax.text(32.5, y, f"{float(p['close']):.1f} ({chg:+.1f}%)", color=COL_UP if chg >= 0 else COL_DOWN, fontsize=8.0, fontweight="bold", va="center", ha="right")
                ax.text(46.0, y, metric_s, color=TXT_SUB, fontsize=7.9, va="center", ha="right")
                ax.text(48.0, y, flags_s[:16], color=COL_WARN, fontsize=7.8, va="center")
                ax.text(67.5, y, str(p.get("card_hint", ""))[:24], color=COL_DOWN, fontsize=7.9, fontweight="bold", va="center")
        cursor -= h_short

        # Bottom Left (2.0 ~ 50.0): Disposal Stock Rhythm
        ax.add_patch(Rectangle((2.0, cursor - 0.38), 48.0, 0.36, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        ax.text(3.0, cursor - 0.20, "處置股進出關節奏（入關回測 / 出關警戒）", color=COL_PURPLE, fontsize=8.2, fontweight="bold", va="center")
        if not disposals:
            ax.text(26.0, cursor - 1.1, "目前無活躍處置股（或尚未連線同步）", color=TXT_MUTED, fontsize=8.1, ha="center", va="center")
        else:
            for i, d in enumerate(disposals):
                y = cursor - 0.42 - (i + 0.5) * 0.37
                if i % 2 == 1:
                    ax.add_patch(Rectangle((2.0, y - 0.17), 48.0, 0.34, facecolor=BG_ALT_ROW, edgecolor="none"))
                ax.text(3.0, y, f"{d['symbol']} {str(d['name'])[:4]}", color=TXT_MAIN, fontsize=8.0, fontweight="bold", va="center")
                ax.text(17.5, y, f"{d.get('phase', '')}", color=COL_WARN if "出關" in str(d.get("phase", "")) else COL_ACCENT, fontsize=7.8, fontweight="bold", va="center")
                ax.text(31.5, y, str(d.get("card_hint", ""))[:14], color=TXT_SUB, fontsize=7.6, va="center")

        # Bottom Right (52.0 ~ 98.0): Stock Futures Spread + Insider Dump Red Cards
        rx, rw = 52.0, 46.0
        ax.add_patch(Rectangle((rx, cursor - 0.38), rw, 0.36, facecolor=BG_HEADER, edgecolor=BORDER, linewidth=0.8))
        ax.text(rx + 1.0, cursor - 0.20, "個股期貨正逆價差（>=1%）與內部人轉讓排雷", color=COL_ACCENT, fontsize=8.2, fontweight="bold", va="center")

        right_lines: List[tuple[str, str, str]] = []
        for f_item in futures[:4]:
            sp = float(f_item.get("spread_pct", 0.0))
            col = COL_ACCENT if sp < 0 else COL_WARN
            right_lines.append((
                f"[股期{f_item['kind']}] {f_item['symbol']} {str(f_item['name'])[:4]} ({sp:+.2f}%)",
                str(f_item.get("card_hint", ""))[:16],
                col,
            ))
        for ins in insiders[:3]:
            right_lines.append((
                f"[內部人排雷] {ins['symbol']} {str(ins['name'])[:4]} 一般轉讓 {ins['total_lots']:,}張",
                "年線上大額轉讓避開多單",
                COL_UP,
            ))

        if not right_lines:
            ax.text(rx + rw / 2, cursor - 1.1, "今日無顯著期現價差(>=1%)或年線上內部人大額轉讓", color=TXT_MUTED, fontsize=8.0, ha="center", va="center")
        else:
            for i, (left_t, right_t, lcol) in enumerate(right_lines[:6]):
                y = cursor - 0.42 - (i + 0.5) * 0.37
                if i % 2 == 1:
                    ax.add_patch(Rectangle((rx, y - 0.17), rw, 0.34, facecolor=BG_ALT_ROW, edgecolor="none"))
                ax.text(rx + 1.0, y, left_t, color=lcol, fontsize=7.9, fontweight="bold", va="center")
                ax.text(rx + rw - 1.0, y, right_t, color=TXT_SUB, fontsize=7.5, va="center", ha="right")

        # Footer: Event Day & Seasonal Risk Warnings
        ax.add_patch(FancyBboxPatch((2.0, 0.12), 96.0, h_foot - 0.20, boxstyle="round,pad=0.02,rounding_size=0.10", facecolor=BG_CARD, edgecolor=BORDER, linewidth=0.8))
        ev_line = (
            f"★ 重大事件提醒：{red_env['label']} — {red_env['note']}"
            if red_env
            else "排雷鐵律：3月股東會前融券強制回補避開放空處置股；券資比>=30%防軋空；高檔一般交易申報轉讓直接排除多單。"
        )
        ax.text(3.2, 0.12 + (h_foot - 0.20) * 0.66, ev_line, color=COL_WARN if red_env else TXT_SUB, fontsize=7.9, fontweight="bold" if red_env else "normal", va="center")
        ax.text(3.2, 0.12 + (h_foot - 0.20) * 0.25, "處置口訣：入關前上軌偏空 -> 入關後下軌找浪子回頭(-10%停損) -> 出關前上軌防調節；對沖口數可用 `xiaoge/cli.py calc-hedge` 試算。", color=TXT_MUTED, fontsize=7.5, va="center")

        out_path = self.chart_dir / f"2_xiaoge_short_events_{trade_date}.png"
        fig.savefig(str(out_path), facecolor=BG_PAGE, bbox_inches="tight", pad_inches=0.12)
        plt.close(fig)
        logger.info("Rendered Xiaoge Card 2 (Short & Events): %s", out_path)
        return out_path

    def build_playbook_caption(self, report: Dict[str, Any]) -> str:
        """Build a concise, actionable plain-language message with exact next-day scripts."""
        meta = report.get("meta", {})
        td = str(meta.get("trade_date", ""))
        longs = report.get("long_picks") or []
        shorts = report.get("short_picks") or []
        disps = report.get("disposal_alerts") or []
        futs = report.get("futures_alerts") or []

        lines = [
            f"小哥籌碼通道與白話劇本 | {td}",
            f"多方機會 {len(longs)} 檔 · 高檔短空/派發 {len(shorts)} 檔 · 處置 {len(disps)} 檔 · 股期價差 {len(futs)} 檔",
        ]
        if meta.get("red_envelope_event"):
            ev = meta["red_envelope_event"]
            lines.append(f"[事件日] {ev['label']}：{ev['note']}")

        if self.include_playbook_text:
            if longs:
                lines.append("\n【多方重點劇本】")
                for p in longs[:4]:
                    lines.append(f"• {p['symbol']} {p['name']}（{p['strategy_label']}）→ {p['action']}")
            if shorts:
                lines.append("\n【空方／避雷劇本】")
                for p in shorts[:2]:
                    lines.append(f"• {p['symbol']} {p['name']}（{p['strategy_label']}）→ {p['action']}")
            if futs:
                f0 = futs[0]
                lines.append(f"\n【期現價差】{f0['symbol']} {f0['name']} {f0['kind']} {f0['spread_pct']:+.2f}% → {f0['card_hint']}")
        return "\n".join(lines)

    def push_cards(self, caption: str, cards: List[Path], dry_run: bool = False) -> Dict[str, Any]:
        valid_cards = [p for p in cards if p is not None and p.is_file()]
        results: Dict[str, Any] = {"ok": True, "cards_rendered": [str(p) for p in valid_cards], "channels": {}}
        if dry_run or not self.enabled:
            results["skipped"] = True
            return results

        tg = self.cfg.get("telegram", {}) or {}
        if tg.get("enabled") and tg.get("bot_token") and tg.get("chat_id"):
            try:
                results["channels"]["telegram"] = self._push_telegram(
                    str(tg["bot_token"]), str(tg["chat_id"]), caption, valid_cards
                )
                logger.info("Pushed %d Xiaoge card(s) to Telegram chat %s", len(valid_cards), tg["chat_id"])
            except Exception as exc:
                logger.error("Xiaoge Telegram push failed: %s", exc)
                results["channels"]["telegram"] = {"ok": False, "error": str(exc)}

        dc = self.cfg.get("discord", {}) or {}
        if dc.get("enabled") and dc.get("webhook_url"):
            try:
                results["channels"]["discord"] = self._push_discord(
                    str(dc["webhook_url"]), caption, valid_cards
                )
                logger.info("Pushed %d Xiaoge card(s) to Discord webhook", len(valid_cards))
            except Exception as exc:
                logger.error("Xiaoge Discord push failed: %s", exc)
                results["channels"]["discord"] = {"ok": False, "error": str(exc)}

        return results

    def _push_telegram(self, bot_token: str, chat_id: str, caption: str, cards: List[Path]) -> Dict[str, Any]:
        base = f"https://api.telegram.org/bot{bot_token}"
        for attempt in range(1, 4):
            try:
                if len(cards) >= 2:
                    media_payload, opened, files_map = [], [], {}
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
            except (requests.ConnectionError, requests.Timeout):
                if attempt < 3:
                    time.sleep(attempt * 3)
                    continue
                raise
        return {"ok": True, "photos_sent": 0}

    def _push_discord(self, webhook_url: str, content: str, cards: List[Path]) -> Dict[str, Any]:
        if not cards:
            return {"ok": True, "photos_sent": 0}
        for attempt in range(1, 4):
            opened, files_map = [], {}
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
            except (requests.ConnectionError, requests.Timeout):
                if attempt < 3:
                    time.sleep(attempt * 3)
                    continue
                raise
            finally:
                for fh in opened:
                    try:
                        fh.close()
                    except Exception:
                        pass
        return {"ok": True, "photos_sent": 0}
