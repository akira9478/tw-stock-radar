"""Headless 60-Day Candlestick + Bollinger Bands + Volume Diagnostic Chart Renderer for `bot/`.

Uses Noto Sans CJK TC / Microsoft JhengHei safe glyphs and disables matplotlib mathtext
so dollar signs (`$`) and CJK characters render cleanly on Linux PVE and Windows.
"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path
from typing import Any, Dict, Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle
import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# Color palette (Dark Slate + Taiwan Stock Red=Up / Green=Down)
BG_PAGE = "#0d1117"
BG_PANEL = "#161b22"
BORDER = "#30363d"
TEXT_MAIN = "#f0f6fc"
TEXT_MUTED = "#8b949e"
TW_RED = "#f85149"
TW_GREEN = "#3fb950"
MA5_COLOR = "#f2cc60"
MA20_COLOR = "#58a6ff"
MA60_COLOR = "#bc8cff"
VOL_MA_COLOR = "#d29922"


def _configure_fonts() -> None:
    plt.rcParams["text.parse_math"] = False
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["font.sans-serif"] = [
        "Noto Sans CJK TC",
        "Noto Sans CJK JP",
        "Microsoft JhengHei",
        "PingFang TC",
        "SimHei",
        "DejaVu Sans",
    ]


def _fmt_opt(val: Optional[float], dec: int = 1, plus: bool = False, suf: str = "") -> str:
    if val is None:
        return "無資料"
    s = "+" if (plus and val > 0) else ""
    return f"{s}{val:.{dec}f}{suf}"


def render_diagnosis_chart(
    diag: Dict[str, Any],
    chart_dir: Path,
    lookback_days: int = 60,
) -> Path:
    """Render a crisp 60-day K-line + Bollinger + Volume PNG card and return its file path."""
    _configure_fonts()
    chart_dir.mkdir(parents=True, exist_ok=True)

    meta = diag["meta"]
    sym = str(meta["symbol"])
    name = str(meta.get("name") or sym)
    market = str(meta.get("market") or "TWSE")
    tech = diag["technical"]
    chips = diag["chips"]
    df_all: pd.DataFrame = diag["df"]
    df = df_all.tail(max(20, int(lookback_days))).reset_index(drop=True)

    fig = plt.figure(figsize=(12.6, 7.4), dpi=145, facecolor=BG_PAGE)

    # Top Header Banner Area (axes coordinates on figure)
    ax_hdr = fig.add_axes([0.03, 0.785, 0.94, 0.185], facecolor=BG_PANEL)
    ax_hdr.set_xlim(0, 1)
    ax_hdr.set_ylim(0, 1)
    ax_hdr.axis("off")
    hdr_box = FancyBboxPatch(
        (0.0, 0.02), 1.0, 0.96,
        boxstyle="round,pad=0.01,rounding_size=0.018",
        facecolor=BG_PANEL, edgecolor=BORDER, linewidth=1.1,
    )
    ax_hdr.add_patch(hdr_box)

    # Market color convention: TW = Red Up / Green Down; US = Green Up / Red Down
    is_us = bool(diag.get("is_us", False))
    up_color = TW_GREEN if is_us else TW_RED
    down_color = TW_RED if is_us else TW_GREEN
    color_convention_note = "美股慣例：綠漲紅跌" if is_us else "台股慣例：紅漲綠跌"

    # Title + Price + Verdict Pill
    price_color = up_color if diag["change_pct"] > 0 else (down_color if diag["change_pct"] < 0 else TEXT_MAIN)
    live_badge = f" [盤中即時 {diag['trade_date']}]" if diag["is_intraday"] else f" [{diag['trade_date']}]"
    ax_hdr.text(
        0.018, 0.74,
        f"{sym} {name}",
        fontsize=18, fontweight="bold", color=TEXT_MAIN, va="center",
    )
    ax_hdr.text(
        0.018, 0.44,
        f"{market} · {meta.get('industry_name') or '個股'}{live_badge}",
        fontsize=10.5, color=TEXT_MUTED, va="center",
    )

    ax_hdr.text(
        0.34, 0.68,
        f"{diag['price']:.2f}",
        fontsize=20, fontweight="bold", color=price_color, va="center",
    )
    ax_hdr.text(
        0.47, 0.68,
        f"({diag['change_pct']:+.2f}%)",
        fontsize=13, fontweight="bold", color=price_color, va="center",
    )
    ax_hdr.text(
        0.34, 0.40,
        f"5日 {tech['ret_5d']:+.1f}%  |  20日 {tech['ret_20d']:+.1f}%  |  離年高 {tech['from_high_pct']:+.1f}%",
        fontsize=9.5, color=TEXT_MUTED, va="center",
    )

    # Verdict badge on upper right
    v_color = diag.get("verdict_color", MA20_COLOR)
    pill = FancyBboxPatch(
        (0.685, 0.50), 0.298, 0.36,
        boxstyle="round,pad=0.01,rounding_size=0.015",
        facecolor="#1f2937", edgecolor=v_color, linewidth=1.6,
    )
    ax_hdr.add_patch(pill)
    ax_hdr.text(
        0.834, 0.68,
        f"判讀：{diag['verdict']}",
        fontsize=11.5, fontweight="bold", color=v_color, ha="center", va="center",
    )

    # Bottom KPI strip inside header box
    kpi_text = (
        f"短線布林位階：{tech['bb_stage']:+.1f}   |   "
        f"52週年位階：{tech['year_stage']:.1f}/10 ({tech['season'][:2]})   |   "
        f"主力集中 主1/主5/主10：{_fmt_opt(chips['main_1'], 1, True, '%')} / {_fmt_opt(chips['main_5'], 1, True, '%')} / {_fmt_opt(chips['main_10'], 1, True, '%')}   |   "
        f"隔日沖：{_fmt_opt(chips['next_day_ratio'], 1, False, '%')}   |   "
        f"量比：{tech['vol_ratio']:.1f}x"
    )
    ax_hdr.text(
        0.018, 0.14, kpi_text,
        fontsize=9.8, color="#c9d1d9", va="center",
    )

    # Main Candlestick + Bollinger Axes
    ax_price = fig.add_axes([0.055, 0.275, 0.895, 0.485], facecolor=BG_PANEL)
    ax_vol = fig.add_axes([0.055, 0.095, 0.895, 0.155], facecolor=BG_PANEL, sharex=ax_price)

    n = len(df)
    xs = np.arange(n)

    # Bollinger shaded band
    valid_bb = df["bb_upper"].notna() & df["bb_lower"].notna()
    if valid_bb.any():
        ax_price.fill_between(
            xs[valid_bb],
            df.loc[valid_bb, "bb_lower"],
            df.loc[valid_bb, "bb_upper"],
            color=MA20_COLOR, alpha=0.09, zorder=1,
        )
        ax_price.plot(xs[valid_bb], df.loc[valid_bb, "bb_upper"], color=MA20_COLOR, lw=0.9, ls="--", alpha=0.55, label="布林上下軌(±2σ)")
        ax_price.plot(xs[valid_bb], df.loc[valid_bb, "bb_lower"], color=MA20_COLOR, lw=0.9, ls="--", alpha=0.55)

    # Candlesticks (handle flat open==close using previous close so limit-down days paint down!)
    bar_w = 0.62
    candle_colors = []
    for i in range(n):
        o = float(df["open"].iloc[i])
        h = float(df["high"].iloc[i])
        l = float(df["low"].iloc[i])
        c = float(df["close"].iloc[i])
        prev_c = float(df["close"].iloc[i - 1]) if i > 0 else o
        is_up = (c > o) or (c == o and c >= prev_c)
        col = up_color if is_up else down_color
        candle_colors.append(col)
        ax_price.plot([i, i], [l, h], color=col, lw=1.0, zorder=2)
        body_lo = min(o, c)
        body_h = max(abs(c - o), (h - l) * 0.02, 0.05)
        ax_price.add_patch(
            Rectangle((i - bar_w / 2.0, body_lo), bar_w, body_h, facecolor=col, edgecolor=col, lw=0.7, zorder=3)
        )

    # Moving averages
    if df["ma5"].notna().any():
        ax_price.plot(xs, df["ma5"], color=MA5_COLOR, lw=1.25, label=f"5MA ({diag['levels']['ma5']:.2f})", zorder=4)
    if df["ma20"].notna().any():
        ax_price.plot(xs, df["ma20"], color=MA20_COLOR, lw=1.5, label=f"20MA ({diag['levels']['ma20']:.2f})", zorder=4)
    if df["ma60"].notna().any():
        ax_price.plot(xs, df["ma60"], color=MA60_COLOR, lw=1.35, label=f"60MA ({diag['levels']['ma60']:.2f})", zorder=4)

    # Horizontal current price line
    ax_price.axhline(diag["price"], color=price_color, lw=0.9, ls=":", alpha=0.8, zorder=2)
    ax_price.text(
        n - 0.3, diag["price"], f" {diag['price']:.2f}",
        color=price_color, fontsize=9, fontweight="bold", va="center", ha="left",
    )

    ax_price.grid(True, color=BORDER, lw=0.5, alpha=0.55)
    ax_price.set_xlim(-1, n + 2.5)
    ax_price.tick_params(colors=TEXT_MUTED, labelsize=9, labelbottom=False)
    for sp in ax_price.spines.values():
        sp.set_color(BORDER)
    ax_price.legend(
        loc="upper left", frameon=True, facecolor=BG_PAGE, edgecolor=BORDER,
        labelcolor=TEXT_MAIN, fontsize=8.8, ncol=4,
    )
    ax_price.set_ylabel("股價", color=TEXT_MUTED, fontsize=9.5)

    # Volume Subplot (in lots = shares/1000 for TW, raw K/M for US)
    vol_div = 1000.0 if not is_us else 1_000_000.0
    vol_unit = "張" if not is_us else "M股"
    vols = df["volume"].astype(float) / vol_div
    ax_vol.bar(xs, vols, width=0.62, color=candle_colors, alpha=0.78, zorder=2)
    if df["vol_ma20"].notna().any():
        ax_vol.plot(xs, df["vol_ma20"] / vol_div, color=VOL_MA_COLOR, lw=1.2, label="20日均量", zorder=3)
    ax_vol.grid(True, color=BORDER, lw=0.5, alpha=0.5)
    ax_vol.tick_params(colors=TEXT_MUTED, labelsize=8.5)
    for sp in ax_vol.spines.values():
        sp.set_color(BORDER)
    ax_vol.set_ylabel(f"量({vol_unit})", color=TEXT_MUTED, fontsize=9)
    ax_vol.legend(loc="upper left", frameon=False, labelcolor=VOL_MA_COLOR, fontsize=8.5)

    # X-axis date ticks (about 6~8 evenly spaced)
    step = max(1, n // 7)
    tick_idx = list(range(0, n, step))
    if (n - 1) not in tick_idx:
        tick_idx.append(n - 1)
    tick_labels = [str(df["trade_date"].iloc[i])[5:] for i in tick_idx]
    ax_vol.set_xticks(tick_idx)
    ax_vol.set_xticklabels(tick_labels, color=TEXT_MUTED, fontsize=8.8)

    # Compact Footer Action Line
    first_act = diag["action_lines"][0] if diag.get("action_lines") else ""
    if len(first_act) > 68:
        first_act = first_act[:67] + "…"
    fig.text(
        0.03, 0.032,
        f"操作提示：{first_act}",
        fontsize=9.5, color="#e6edf3", fontweight="bold",
    )
    br_src_txt = chips["broker_source"]
    if chips.get("broker_date") and chips["broker_date"] != diag["trade_date"]:
        br_src_txt = f"{br_src_txt} ({chips['broker_date']})"
    fig.text(
        0.03, 0.008,
        f"tw-stock-radar/bot (A版規則引擎 · {color_convention_note}) · 分點來源：{br_src_txt} · 快取資料與圖檔將於 30 天後自動清除",
        fontsize=8.2, color=TEXT_MUTED,
    )

    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_sym = "".join(ch for ch in sym if ch.isalnum() or ch in ("-", "_"))
    out_path = chart_dir / f"diag_{safe_sym}_{stamp}.png"
    fig.savefig(str(out_path), facecolor=BG_PAGE, bbox_inches="tight", pad_inches=0.12)
    plt.close(fig)
    logger.info("Rendered diagnosis K-line chart: %s", out_path)
    return out_path
