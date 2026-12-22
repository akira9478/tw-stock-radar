"""Headless K-line chart generator (matplotlib Agg + mplfinance) and Telegram/Discord push notifier."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
import requests

from database import RadarDatabase

logger = logging.getLogger(__name__)


class HeadlessChartNotifier:
    """Renders candlestick + MA + breakout/support/ATR risk charts headless and pushes to Telegram / Discord."""

    def __init__(self, cfg: Dict[str, Any], output_dir: str | Path) -> None:
        self.cfg = cfg.get("plugins", {}).get("notifier", {})
        self.enabled = bool(self.cfg.get("enabled", False))
        self.max_charts = int(self.cfg.get("max_charts", 5))
        self.chart_dir = Path(output_dir) / "charts"
        self.chart_dir.mkdir(parents=True, exist_ok=True)

    def render_kline_chart(
        self,
        db: RadarDatabase,
        pick: Dict[str, Any],
        trade_date: str,
    ) -> Optional[Path]:
        """Generate a clean PNG K-line chart with breakout, MA20 support, and ATR risk horizontal lines."""
        try:
            import matplotlib

            # Force non-interactive headless backend for Linux / PVE / Windows servers
            matplotlib.use("Agg")
            import mplfinance as mpf
        except ImportError:
            logger.warning(
                "matplotlib/mplfinance is not installed; skipping headless K-line chart rendering."
            )
            return None

        symbol = str(pick["symbol"])
        df = db.get_symbol_history_df(symbol, end_date=trade_date, limit=60)
        if df.empty or len(df) < 10:
            return None

        plot_df = df[["trade_date", "open", "high", "low", "close", "volume"]].copy()
        plot_df["trade_date"] = pd.to_datetime(plot_df["trade_date"])
        plot_df = plot_df.set_index("trade_date")
        plot_df.columns = ["Open", "High", "Low", "Close", "Volume"]

        refs = pick.get("reference_levels", {})
        hlines_vals: List[float] = []
        hlines_colors: List[str] = []
        for key, color in (
            ("breakout_level", "#38bdf8"),
            ("support_ma20", "#f59e0b"),
            ("atr_risk_level", "#ef4444"),
        ):
            val = refs.get(key)
            if val is not None and float(val) > 0:
                hlines_vals.append(float(val))
                hlines_colors.append(color)

        out_path = self.chart_dir / f"{symbol}_{trade_date}.png"
        mc = mpf.make_marketcolors(
            up="#ef4444",  # Taiwan market convention: red up, green down
            down="#22c55e",
            edge="inherit",
            wick="inherit",
            volume="in",
        )
        style = mpf.make_mpf_style(
            base_mpf_style="nightclouds",
            marketcolors=mc,
            gridstyle=":",
        )

        title = f"{symbol} | {pick.get('direction', 'LONG')} | Close: {pick.get('close_price', 0)}"
        plot_kwargs: Dict[str, Any] = {
            "type": "candle",
            "mav": (5, 20),
            "volume": True,
            "style": style,
            "title": title,
            "savefig": dict(fname=str(out_path), dpi=130, bbox_inches="tight"),
        }
        if hlines_vals:
            plot_kwargs["hlines"] = dict(
                hlines=hlines_vals,
                colors=hlines_colors,
                linestyle="--",
                linewidths=1.1,
            )

        mpf.plot(plot_df, **plot_kwargs)
        logger.info("Rendered headless K-line chart: %s", out_path)
        return out_path

    def notify(self, db: RadarDatabase, report: Dict[str, Any]) -> Dict[str, Any]:
        """Generate charts for top picks and send notifications to enabled Telegram / Discord channels."""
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
            f"📊 TW-Stock-Radar 盤後報告 ({trade_date})\n"
            f"🌤 大盤環境：{weather.get('label', '未知')} (水位上限 {weather.get('allowed_exposure_pct', 0)*100:.0f}%)\n"
            f"💰 模擬倉淨值：{summary.get('total_equity', 0):,.0f} 元 | "
            f"持股水位：{summary.get('exposure_pct', 0)*100:.1f}%\n"
            f"🎯 今日入選標的：{len(report.get('picks', []))} 檔"
        )

        generated_charts: List[tuple[Dict[str, Any], Path]] = []
        for pick in picks:
            chart_path = self.render_kline_chart(db, pick, trade_date)
            if chart_path is not None:
                generated_charts.append((pick, chart_path))

        results: Dict[str, Any] = {
            "ok": True,
            "charts_rendered": [str(p) for _, p in generated_charts],
            "channels": {},
        }

        tg_cfg = self.cfg.get("telegram", {})
        if tg_cfg.get("enabled") and tg_cfg.get("bot_token") and tg_cfg.get("chat_id"):
            results["channels"]["telegram"] = self._push_telegram(
                bot_token=str(tg_cfg["bot_token"]),
                chat_id=str(tg_cfg["chat_id"]),
                header_text=header_text,
                charts=generated_charts,
            )

        dc_cfg = self.cfg.get("discord", {})
        if dc_cfg.get("enabled") and dc_cfg.get("webhook_url"):
            results["channels"]["discord"] = self._push_discord(
                webhook_url=str(dc_cfg["webhook_url"]),
                header_text=header_text,
                charts=generated_charts,
            )

        return results

    def _build_pick_caption(self, pick: Dict[str, Any]) -> str:
        reasons_txt = "\n".join(f"• {r}" for r in pick.get("reasons", [])[:3])
        chip = pick.get("chip_analysis", {})
        return (
            f"[{pick.get('direction')}] {pick.get('symbol')} {pick.get('name')} "
            f"({pick.get('strategy_name')})\n"
            f"收盤：{pick.get('close_price')} ({pick.get('change_percent'):+.2f}%)\n"
            f"籌碼：{chip.get('status', 'N/A')} | 隔日沖佔比 {chip.get('next_day_trader_ratio', 0)*100:.1f}%\n"
            f"{reasons_txt}"
        )

    def _push_telegram(
        self,
        bot_token: str,
        chat_id: str,
        header_text: str,
        charts: List[tuple[Dict[str, Any], Path]],
    ) -> Dict[str, Any]:
        base = f"https://api.telegram.org/bot{bot_token}"
        requests.post(
            f"{base}/sendMessage",
            json={"chat_id": chat_id, "text": header_text},
            timeout=15,
        ).raise_for_status()

        sent = 0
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
        charts: List[tuple[Dict[str, Any], Path]],
    ) -> Dict[str, Any]:
        requests.post(webhook_url, json={"content": header_text}, timeout=15).raise_for_status()
        sent = 0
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
