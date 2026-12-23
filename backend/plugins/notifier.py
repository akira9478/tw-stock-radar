"""Headless static card & K-line generator (matplotlib Agg) for Telegram / Discord bot push notifications."""

from __future__ import annotations

import logging
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
import requests

from database import RadarDatabase

logger = logging.getLogger(__name__)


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


class HeadlessChartNotifier:
    """Generates clean, non-interactive static PNG summary & K-line cards for Telegram / Discord bots."""

    def __init__(self, cfg: Dict[str, Any], output_dir: str | Path) -> None:
        self.cfg = cfg.get("plugins", {}).get("notifier", {})
        self.enabled = bool(self.cfg.get("enabled", False))
        self.max_charts = int(self.cfg.get("max_charts", 5))
        self.chart_dir = Path(output_dir) / "charts"
        self.chart_dir.mkdir(parents=True, exist_ok=True)

    def render_daily_summary_card(
        self, report: Dict[str, Any], trade_date: str
    ) -> Optional[Path]:
        """Render a clean static overview card (Market Weather + Portfolio KPIs + Picks List)."""
        try:
            plt = _configure_matplotlib()
            from matplotlib.patches import Rectangle
        except ImportError:
            logger.warning("matplotlib is not installed; skipping summary card rendering.")
            return None

        picks = report.get("picks", [])[:12]
        weather = report.get("meta", {}).get("market_weather", {})
        summary = report.get("paper_portfolio", {}).get("summary", {})

        rows_count = max(1, len(picks))
        fig_h = 3.4 + rows_count * 0.42
        fig, ax = plt.subplots(figsize=(9.2, fig_h), dpi=140)
        fig.patch.set_facecolor("#ffffff")
        ax.set_facecolor("#ffffff")
        ax.set_xlim(0, 100)
        ax.set_ylim(0, 100)
        ax.axis("off")

        # Top header bar
        ax.add_patch(Rectangle((0, 86), 100, 14, facecolor="#0f172a", edgecolor="none"))
        ax.text(2.5, 93, f"TW-Stock-Radar 盤後報告  |  {trade_date}", color="#ffffff", fontsize=13, fontweight="bold", va="center")
        w_label = weather.get("label", "未知")
        w_cap = int(round(float(weather.get("allowed_exposure_pct", 0.5)) * 100))
        ax.text(97.5, 93, f"{w_label}（水位上限 {w_cap}%）", color="#94a3b8", fontsize=9.5, va="center", ha="right")

        # Portfolio KPI strip
        ax.add_patch(Rectangle((2, 70), 96, 12.5, facecolor="#f8fafc", edgecolor="#e2e6ee", linewidth=1))
        kpis = [
            ("模擬倉淨值", f"{float(summary.get('total_equity', 0)):,.0f}"),
            ("可用現金", f"{float(summary.get('available_cash', 0)):,.0f}"),
            ("持股水位", f"{float(summary.get('exposure_pct', 0))*100:.1f}%"),
            ("已實現損益", f"{float(summary.get('realized_pnl', 0)):+,.0f}"),
            ("今日入選", f"{len(report.get('picks', []))} 檔"),
        ]
        for idx, (k, v) in enumerate(kpis):
            x = 5 + idx * 19.2
            ax.text(x, 79, k, color="#64748b", fontsize=8.5, va="center")
            ax.text(x, 73.5, v, color="#0f172a", fontsize=10.5, fontweight="bold", va="center")

        # Table header
        ax.add_patch(Rectangle((2, 62), 96, 5.5, facecolor="#f1f5f9", edgecolor="#e2e6ee", linewidth=0.8))
        headers = [(3.5, "方向"), (11, "標的"), (31, "策略"), (55, "收盤 / 漲跌"), (74, "籌碼狀態")]
        for hx, htxt in headers:
            ax.text(hx, 64.7, htxt, color="#475569", fontsize=8.5, fontweight="bold", va="center")

        # Picks rows
        if not picks:
            ax.text(50, 40, "今日無符合條件之入選標的", color="#64748b", fontsize=10.5, ha="center", va="center")
        else:
            step = 56.0 / max(1, len(picks))
            for i, p in enumerate(picks):
                y = 60.0 - (i + 0.5) * step
                if i % 2 == 1:
                    ax.add_patch(Rectangle((2, y - step * 0.48), 96, step * 0.96, facecolor="#f8fafc", edgecolor="none"))
                is_long = p.get("direction", "LONG") != "SHORT"
                dir_col = "#dc2626" if is_long else "#059669"
                dir_txt = "多方" if is_long else "空方"
                chg = float(p.get("change_percent", 0))
                chg_col = "#dc2626" if chg >= 0 else "#059669"

                chip = p.get("chip_analysis", {})
                nd = chip.get("next_day_trader_ratio")
                dt_r = float(chip.get("day_trade_ratio", 0) or 0) * 100
                chip_txt = f"{chip.get('status', '')} / 隔日沖 {float(nd)*100:.1f}%" if nd is not None else f"{chip.get('status', '')} / 當沖 {dt_r:.1f}%"

                ax.text(3.5, y, dir_txt, color=dir_col, fontsize=8.5, fontweight="bold", va="center")
                ax.text(11, y, f"{p.get('symbol')} {p.get('name')}", color="#0f172a", fontsize=9, fontweight="bold", va="center")
                ax.text(31, y, str(p.get("strategy_name", ""))[:12], color="#334155", fontsize=8.5, va="center")
                ax.text(55, y, f"{float(p.get('close_price', 0)):.2f} ({chg:+.2f}%)", color=chg_col, fontsize=8.5, fontweight="bold", va="center")
                ax.text(74, y, chip_txt, color="#334155", fontsize=8.2, va="center")

        ax.text(2.5, 2.0, "僅供量化研究與複盤參考，不構成任何投資建議。", color="#94a3b8", fontsize=7.5, va="center")

        out_path = self.chart_dir / f"summary_{trade_date}.png"
        fig.savefig(str(out_path), bbox_inches="tight", pad_inches=0.08)
        plt.close(fig)
        logger.info("Rendered static daily summary card: %s", out_path)
        return out_path

    def render_kline_chart(
        self,
        db: RadarDatabase,
        pick: Dict[str, Any],
        trade_date: str,
    ) -> Optional[Path]:
        """Generate a clean static analysis card (left: K-line + MA5/20 + Volume + ref lines; right: summary text)."""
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

        # Grid: top banner, left candlesticks + volume, right static info card
        gs = fig.add_gridspec(2, 2, width_ratios=[1.45, 1.0], height_ratios=[3.2, 1.0], left=0.06, right=0.97, top=0.84, bottom=0.10, wspace=0.14, hspace=0.08)
        ax_price = fig.add_subplot(gs[0, 0])
        ax_vol = fig.add_subplot(gs[1, 0], sharex=ax_price)
        ax_info = fig.add_subplot(gs[:, 1])

        # Header banner text
        is_long = pick.get("direction", "LONG") != "SHORT"
        chg = float(pick.get("change_percent", 0))
        chg_col = "#dc2626" if chg >= 0 else "#059669"
        fig.text(0.06, 0.91, f"{symbol} {pick.get('name', '')}  |  {pick.get('strategy_name', '')}", fontsize=13.5, fontweight="bold", color="#0f172a")
        fig.text(0.97, 0.91, f"{float(pick.get('close_price', 0)):.2f} ({chg:+.2f}%)  •  {trade_date}", fontsize=12, fontweight="bold", color=chg_col, ha="right")

        # Draw Taiwan red-up / green-down candlesticks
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
            ("breakout_level", "#0284c7", "突破"),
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

        # Right static info card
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

        # Chip block
        chip = pick.get("chip_analysis", {})
        nd = chip.get("next_day_trader_ratio")
        dt_r = float(chip.get("day_trade_ratio", 0) or 0) * 100
        y = min(y - 3, 42)
        ax_info.text(6, y, f"籌碼燈號：{chip.get('status', 'N/A')}", fontsize=8.5, fontweight="bold", color="#0f172a")
        y -= 6.5
        if nd is not None:
            ax_info.text(6, y, f"隔日沖佔比：{float(nd)*100:.1f}%  /  當沖：{dt_r:.1f}%", fontsize=8.2, color="#334155")
        else:
            inst_lots = chip.get("institutional_net_lots")
            inst_s = f"  /  法人 {int(inst_lots):+,} 張" if inst_lots is not None else ""
            ax_info.text(6, y, f"當沖佔比：{dt_r:.1f}%{inst_s}", fontsize=8.2, color="#334155")
        y -= 6
        for line in textwrap.wrap(str(chip.get("note", "")), width=23)[:2]:
            ax_info.text(6, y, line, fontsize=7.6, color="#64748b")
            y -= 5.2

        # Reference levels strip
        ax_info.add_patch(Rectangle((5, 6), 90, 14, facecolor="#ffffff", edgecolor="#e2e6ee", linewidth=0.8))
        ax_info.text(10, 15.5, "突破位", fontsize=7.5, color="#64748b")
        ax_info.text(10, 9.5, f"{float(refs.get('breakout_level', 0)):.1f}", fontsize=9, fontweight="bold", color="#0f172a")
        ax_info.text(40, 15.5, "MA20支撐", fontsize=7.5, color="#64748b")
        ax_info.text(40, 9.5, f"{float(refs.get('support_ma20', 0)):.1f}", fontsize=9, fontweight="bold", color="#0f172a")
        ax_info.text(70, 15.5, "ATR風險", fontsize=7.5, color="#64748b")
        ax_info.text(70, 9.5, f"{float(refs.get('atr_risk_level', 0)):.1f}", fontsize=9, fontweight="bold", color="#dc2626")

        out_path = self.chart_dir / f"{symbol}_{trade_date}.png"
        fig.savefig(str(out_path), bbox_inches="tight", pad_inches=0.1)
        plt.close(fig)
        logger.info("Rendered static K-line analysis card: %s", out_path)
        return out_path

    def notify(self, db: RadarDatabase, report: Dict[str, Any]) -> Dict[str, Any]:
        """Generate static summary + per-stock K-line cards and push to enabled Telegram / Discord channels."""
        if not self.enabled:
            return {"ok": True, "skipped": True, "reason": "notifier disabled"}

        trade_date = str(
            report.get("meta", {}).get("trade_date")
            or report.get("meta", {}).get("generated_at", "")[:10]
        )
        picks = report.get("picks", [])[: self.max_charts]
        weather = report.get("meta", {}).get("market_weather", {})
        summary = report.get("paper_portfolio", {}).get("summary", {})

        header_text = (
            f"TW-Stock-Radar 盤後報告 ({trade_date})\n"
            f"大盤環境：{weather.get('label', '未知')} (水位上限 {float(weather.get('allowed_exposure_pct', 0))*100:.0f}%)\n"
            f"模擬倉淨值：{float(summary.get('total_equity', 0)):,.0f} 元 | "
            f"持股水位：{float(summary.get('exposure_pct', 0))*100:.1f}%\n"
            f"今日入選：{len(report.get('picks', []))} 檔"
        )

        summary_card = self.render_daily_summary_card(report, trade_date)
        generated_charts: List[tuple[Dict[str, Any], Path]] = []
        for pick in picks:
            chart_path = self.render_kline_chart(db, pick, trade_date)
            if chart_path is not None:
                generated_charts.append((pick, chart_path))

        rendered_paths = ([str(summary_card)] if summary_card else []) + [str(p) for _, p in generated_charts]
        results: Dict[str, Any] = {
            "ok": True,
            "charts_rendered": rendered_paths,
            "channels": {},
        }

        tg_cfg = self.cfg.get("telegram", {})
        if tg_cfg.get("enabled") and tg_cfg.get("bot_token") and tg_cfg.get("chat_id"):
            results["channels"]["telegram"] = self._push_telegram(
                bot_token=str(tg_cfg["bot_token"]),
                chat_id=str(tg_cfg["chat_id"]),
                header_text=header_text,
                summary_card=summary_card,
                charts=generated_charts,
            )

        dc_cfg = self.cfg.get("discord", {})
        if dc_cfg.get("enabled") and dc_cfg.get("webhook_url"):
            results["channels"]["discord"] = self._push_discord(
                webhook_url=str(dc_cfg["webhook_url"]),
                header_text=header_text,
                summary_card=summary_card,
                charts=generated_charts,
            )

        return results

    def _build_pick_caption(self, pick: Dict[str, Any]) -> str:
        reasons_txt = "\n".join(f"• {r}" for r in pick.get("reasons", [])[:3])
        chip = pick.get("chip_analysis", {})
        nd = chip.get("next_day_trader_ratio")
        dt_r = float(chip.get("day_trade_ratio", 0) or 0) * 100
        if nd is not None:
            chip_line = f"籌碼：{chip.get('status', 'N/A')} | 隔日沖 {float(nd)*100:.1f}% / 當沖 {dt_r:.1f}%"
        else:
            chip_line = f"籌碼：{chip.get('status', 'N/A')} | 當沖 {dt_r:.1f}%"
        return (
            f"[{pick.get('direction')}] {pick.get('symbol')} {pick.get('name')} "
            f"({pick.get('strategy_name')})\n"
            f"收盤：{pick.get('close_price')} ({float(pick.get('change_percent', 0)):+.2f}%)\n"
            f"{chip_line}\n"
            f"{reasons_txt}"
        )

    def _push_telegram(
        self,
        bot_token: str,
        chat_id: str,
        header_text: str,
        summary_card: Optional[Path],
        charts: List[tuple[Dict[str, Any], Path]],
    ) -> Dict[str, Any]:
        base = f"https://api.telegram.org/bot{bot_token}"
        sent = 0
        if summary_card and summary_card.is_file():
            with summary_card.open("rb") as img:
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
        summary_card: Optional[Path],
        charts: List[tuple[Dict[str, Any], Path]],
    ) -> Dict[str, Any]:
        sent = 0
        if summary_card and summary_card.is_file():
            with summary_card.open("rb") as img:
                requests.post(
                    webhook_url,
                    data={"content": header_text[:1900]},
                    files={"file": (summary_card.name, img, "image/png")},
                    timeout=20,
                ).raise_for_status()
            sent += 1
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
