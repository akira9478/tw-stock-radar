"""Macro & Market Breadth Water-Level Panel Engine (Layer A Taiwan Breadth + Layer B Global Macro).

Computes latest values, historical percentiles (P0~P100), tail-risk lit status,
and 40-day forward >=10% TAIEX drawdown hit rate vs baseline rate.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from database import RadarDatabase


def _compute_forward_drawdown_flags(
    taiex_close: pd.Series, horizon: int = 40, drop_threshold: float = -0.10
) -> pd.Series:
    """For each date t, return True if min(close[t+1 : t+horizon]) / close[t] - 1 <= drop_threshold."""
    vals = taiex_close.values.astype(float)
    n = len(vals)
    flags = np.full(n, np.nan)
    for i in range(n - horizon):
        base = vals[i]
        if base <= 0 or np.isnan(base):
            continue
        future_min = np.nanmin(vals[i + 1 : i + 1 + horizon])
        flags[i] = 1.0 if ((future_min / base) - 1.0 <= drop_threshold) else 0.0
    return pd.Series(flags, index=taiex_close.index)


def _evaluate_indicator(
    layer: str,
    indicator_id: str,
    name: str,
    series: pd.Series,
    fmt: str,
    risk_tail: str,  # "high" (>=P90) | "low" (<=P10) | "level_only"
    dd_flags: pd.Series,
    baseline_rate: Optional[float],
    tail_pct: float = 0.90,
) -> Optional[Dict[str, Any]]:
    """Compute latest value, historical percentile, lit status, and declustered 40d hit rate."""
    clean = series.dropna()
    if clean.empty:
        return None

    latest_val = float(clean.iloc[-1])
    # Historical percentile rank of latest value across available history
    percentile = int(round((clean <= latest_val).mean() * 100.0)) if len(clean) >= 20 else None

    if fmt == "pct1":
        latest_str = f"{latest_val * 100:+.1f}%"
    elif fmt == "pct0":
        latest_str = f"{latest_val * 100:.0f}%"
    elif fmt == "pp1":
        latest_str = f"{latest_val * 100:+.1f}pp"
    elif fmt == "bp0":
        latest_str = f"{latest_val:+.0f}bp"
    elif fmt == "ratio2":
        latest_str = f"{latest_val:.2f}"
    else:
        latest_str = f"{latest_val:.1f}"

    if risk_tail == "level_only":
        return {
            "layer": layer,
            "id": indicator_id,
            "name": name,
            "latest_value": round(latest_val, 4),
            "latest_display": latest_str,
            "percentile": percentile,
            "status": "LEVEL_ONLY",
            "status_label": "僅水準",
            "is_lit": False,
            "is_judgeable": False,
            "hit_count": None,
            "total_events": None,
            "hit_display": "—",
            "baseline_rate": None,
            "baseline_display": "—",
        }

    # Determine lit threshold using expanding / full sample quantile (min 30 observations)
    is_lit = False
    hit_count: Optional[int] = None
    total_events: Optional[int] = None

    if len(clean) >= 30:
        if risk_tail == "high":
            threshold = float(clean.quantile(tail_pct))
            lit_mask = clean >= threshold
            is_lit = bool(latest_val >= threshold)
        else:
            threshold = float(clean.quantile(1.0 - tail_pct))
            lit_mask = clean <= threshold
            is_lit = bool(latest_val <= threshold)

        # Backtest declustered hit rate (20-trading-day cooldown between distinct alarm events)
        aligned_dd = dd_flags.reindex(clean.index)
        hits = 0
        events = 0
        cooldown = 0
        for dt_idx, triggered in lit_mask.items():
            if cooldown > 0:
                cooldown -= 1
                continue
            if triggered:
                dd_val = aligned_dd.get(dt_idx, np.nan)
                if pd.notna(dd_val):
                    events += 1
                    if float(dd_val) >= 0.5:
                        hits += 1
                    cooldown = 20
        hit_count = hits
        total_events = events

    return {
        "layer": layer,
        "id": indicator_id,
        "name": name,
        "latest_value": round(latest_val, 4),
        "latest_display": latest_str,
        "percentile": percentile,
        "status": "LIT" if is_lit else "NORMAL",
        "status_label": "亮燈" if is_lit else "—",
        "is_lit": is_lit,
        "is_judgeable": True,
        "hit_count": hit_count,
        "total_events": total_events,
        "hit_display": f"{hit_count}/{total_events}" if total_events is not None else "—",
        "baseline_rate": round(baseline_rate, 4) if baseline_rate is not None else None,
        "baseline_display": f"{baseline_rate * 100:.0f}%" if baseline_rate is not None else "—",
    }


def build_water_level_panel(
    db: RadarDatabase,
    trade_date: str,
    taiex_df: pd.DataFrame,
) -> Dict[str, Any]:
    """Build complete Layer A (Taiwan Market Breadth) + Layer B (International Macro) Water-Level Panel."""
    # TAIEX index summary & 40-day forward -10% drawdown baseline
    taiex_close_val = 0.0
    dist_120d_high_pct = 0.0
    dd_flags = pd.Series(dtype=float)
    baseline_rate: Optional[float] = None

    if taiex_df is not None and not taiex_df.empty:
        tdf = taiex_df.sort_values("trade_date").copy()
        tdf = tdf[tdf["trade_date"] <= trade_date]
        if not tdf.empty:
            t_series = pd.Series(tdf["close"].astype(float).values, index=tdf["trade_date"].astype(str).values)
            taiex_close_val = float(t_series.iloc[-1])
            high_120 = float(t_series.tail(120).max())
            if high_120 > 0:
                dist_120d_high_pct = (taiex_close_val / high_120) - 1.0
            dd_flags = _compute_forward_drawdown_flags(t_series, horizon=40, drop_threshold=-0.10)
            valid_dd = dd_flags.dropna()
            if len(valid_dd) >= 20:
                baseline_rate = float(valid_dd.mean())

    indicators: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Layer A: Taiwan Market-Wide Flows & Breadth (SQLite)
    # ------------------------------------------------------------------
    try:
        flows_df = db.get_market_daily_flows_df(end_date=trade_date)
        if not flows_df.empty and len(flows_df) >= 20:
            fdf = flows_df.set_index("trade_date").sort_index()
            f_net = fdf["foreign_net_twd"].astype(float)
            f_turn = fdf["market_turnover_twd"].astype(float).replace(0, np.nan)
            f_margin = fdf["margin_balance_twd"].astype(float).replace(0, np.nan)

            roll_f = f_net.rolling(20, min_periods=20).sum()
            roll_t = f_turn.rolling(20, min_periods=20).sum()
            f_ratio = (roll_f / roll_t).dropna()
            if not f_ratio.empty:
                it = _evaluate_indicator(
                    "A", "foreign_20d_vs_turnover", "外資 20 日累計 ÷ 20 日成交金額", f_ratio, "pct1", "low", dd_flags, baseline_rate
                )
                if it:
                    indicators.append(it)

            if f_margin.notna().sum() >= 21:
                m_chg20 = f_margin.pct_change(20).dropna()
                if not m_chg20.empty:
                    it = _evaluate_indicator(
                        "A", "margin_20d_chg", "融資餘額 20 日變化", m_chg20, "pct1", "high", dd_flags, baseline_rate
                    )
                    if it:
                        indicators.append(it)

            if f_margin.notna().sum() >= 61 and taiex_df is not None and not taiex_df.empty:
                tdf2 = taiex_df.sort_values("trade_date").copy()
                tdf2 = tdf2[tdf2["trade_date"] <= trade_date]
                t_ser = pd.Series(tdf2["close"].astype(float).values, index=tdf2["trade_date"].astype(str).values)
                m_chg60 = f_margin.pct_change(60)
                idx_chg60 = t_ser.pct_change(60).reindex(m_chg60.index)
                m_vs_idx = (m_chg60 - idx_chg60).dropna()
                if not m_vs_idx.empty:
                    it = _evaluate_indicator(
                        "A", "margin_vs_taiex_60d", "融資增速 − 指數漲速（60 日）", m_vs_idx, "pp1", "high", dd_flags, baseline_rate
                    )
                    if it:
                        indicators.append(it)
    except Exception:
        pass

    try:
        prices_df = db.get_all_prices_for_backtest()
        all_stocks_meta = db.get_all_stocks()
        if not prices_df.empty:
            prices_df = prices_df[prices_df["trade_date"] <= trade_date]
            piv_close = prices_df.pivot(index="trade_date", columns="symbol", values="close").sort_index()
            piv_turn = prices_df.pivot(index="trade_date", columns="symbol", values="turnover").sort_index()

            if len(piv_close) >= 25:
                ma60 = piv_close.rolling(60, min_periods=20).mean()
                above_60ma = (piv_close > ma60).sum(axis=1) / piv_close.notna().sum(axis=1).replace(0, np.nan)
                item = _evaluate_indicator(
                    "A", "above_60ma_ratio", "站上 60MA 的個股比例", above_60ma, "pct0", "level_only", dd_flags, baseline_rate
                )
                if item:
                    indicators.append(item)

                ret20_all = piv_close.pct_change(20)

                # Electronics vs Non-Electronics 20-day median return spread
                elec_syms = [
                    s for s in piv_close.columns
                    if int((all_stocks_meta.get(s) or {}).get("is_electronics", 0) or 0) == 1
                ]
                non_elec_syms = [
                    s for s in piv_close.columns
                    if int((all_stocks_meta.get(s) or {}).get("is_electronics", 0) or 0) == 0
                    and bool((all_stocks_meta.get(s) or {}).get("industry_name"))
                ]
                if len(elec_syms) >= 3 and len(non_elec_syms) >= 3:
                    elec_spread = (ret20_all[elec_syms].median(axis=1) - ret20_all[non_elec_syms].median(axis=1)).dropna()
                    if not elec_spread.empty:
                        item = _evaluate_indicator(
                            "A", "elec_vs_nonelec_20d", "電子 − 非電子 20 日報酬中位差", elec_spread, "pp1", "high", dd_flags, baseline_rate
                        )
                        if item:
                            indicators.append(item)

                # Top liquid "mainstream" leaders (top 25% by 20d avg turnover, capped at 80 stocks)
                avg_turn20 = piv_turn.rolling(20, min_periods=5).mean()
                latest_turn = avg_turn20.iloc[-1].dropna().sort_values(ascending=False)
                leader_cnt = max(3, min(80, max(1, len(latest_turn) // 4)))
                leader_syms = latest_turn.head(leader_cnt).index.tolist()

                high60 = piv_close.rolling(60, min_periods=20).max()
                near_high_leaders = (
                    (piv_close[leader_syms] >= high60[leader_syms] * 0.97).sum(axis=1)
                    / piv_close[leader_syms].notna().sum(axis=1).replace(0, np.nan)
                )
                item = _evaluate_indicator(
                    "A", "leaders_near_60d_high", "主流股距 60 日高 ≤3% 的比例", near_high_leaders, "pct0", "low", dd_flags, baseline_rate
                )
                if item:
                    indicators.append(item)

                med_leaders = ret20_all[leader_syms].median(axis=1)
                med_all = ret20_all.median(axis=1)
                leader_spread = med_leaders - med_all
                item = _evaluate_indicator(
                    "A", "leaders_vs_all_20d", "主流股 − 全體 20 日報酬中位差", leader_spread, "pp1", "low", dd_flags, baseline_rate
                )
                if item:
                    indicators.append(item)
    except Exception:
        pass

    # ------------------------------------------------------------------
    # Layer B: International Macro & Cross-Market (from SQLite macro_series)
    # ------------------------------------------------------------------
    macro_df = db.get_macro_series_df()
    if not macro_df.empty:
        piv_m = macro_df.pivot(index="trade_date", columns="series_code", values="close").sort_index().ffill()
        piv_m = piv_m[piv_m.index <= trade_date]

        def col(name: str) -> Optional[pd.Series]:
            return piv_m[name].dropna() if name in piv_m.columns else None

        us10 = col("US10Y")
        if us10 is not None and len(us10) > 20:
            # ^TNX is quoted in % (e.g. 4.25 -> 1% = 100 bp)
            chg_bp = (us10 - us10.shift(20)) * 100.0
            it = _evaluate_indicator("B", "us10y_20d_bp", "美債 10Y 殖利率 20 日變化", chg_bp, "bp0", "high", dd_flags, baseline_rate)
            if it:
                indicators.append(it)

        us5 = col("US5Y")
        if us5 is not None and len(us5) > 20:
            chg_bp = (us5 - us5.shift(20)) * 100.0
            it = _evaluate_indicator("B", "us5y_20d_bp", "美債 5Y 殖利率 20 日變化", chg_bp, "bp0", "high", dd_flags, baseline_rate)
            if it:
                indicators.append(it)

        dxy = col("DXY")
        if dxy is not None and len(dxy) > 20:
            it = _evaluate_indicator("B", "dxy_20d", "美元指數 20 日變化", dxy.pct_change(20), "pct1", "high", dd_flags, baseline_rate)
            if it:
                indicators.append(it)

        usdtwd = col("USDTWD")
        if usdtwd is not None and len(usdtwd) > 20:
            it = _evaluate_indicator("B", "usdtwd_20d", "USD/TWD 20 日變化", usdtwd.pct_change(20), "pct1", "high", dd_flags, baseline_rate)
            if it:
                indicators.append(it)

        sox, sp500 = col("SOX"), col("SP500")
        if sox is not None and sp500 is not None and len(sox) > 20 and len(sp500) > 20:
            spread = sox.pct_change(20) - sp500.pct_change(20)
            it = _evaluate_indicator("B", "sox_vs_sp500_20d", "費半 − 標普 20 日報酬差", spread, "pp1", "low", dd_flags, baseline_rate)
            if it:
                indicators.append(it)

        nvda = col("NVDA")
        if nvda is not None and sp500 is not None and len(nvda) > 20 and len(sp500) > 20:
            spread = nvda.pct_change(20) - sp500.pct_change(20)
            it = _evaluate_indicator("B", "nvda_vs_sp500_20d", "NVDA − 標普 20 日報酬差", spread, "pp1", "low", dd_flags, baseline_rate)
            if it:
                indicators.append(it)

        vix, vix3m = col("VIX"), col("VIX3M")
        if vix is not None and len(vix) > 5:
            it = _evaluate_indicator("B", "vix_level", "VIX", vix, "num1", "level_only", dd_flags, baseline_rate)
            if it:
                indicators.append(it)
        if vix is not None and vix3m is not None and len(vix) > 20:
            ratio = vix / vix3m.replace(0, np.nan)
            it = _evaluate_indicator("B", "vix_vix3m_ratio", "VIX ÷ VIX3M（>1＝逆價差）", ratio, "ratio2", "high", dd_flags, baseline_rate)
            if it:
                indicators.append(it)

        hyg, ief = col("HYG"), col("IEF")
        if hyg is not None and ief is not None and len(hyg) > 20:
            credit_ratio = (hyg / ief.replace(0, np.nan)).pct_change(20)
            it = _evaluate_indicator("B", "hyg_ief_20d", "高收益債 ÷ 公債 20 日變化", credit_ratio, "pct1", "low", dd_flags, baseline_rate)
            if it:
                indicators.append(it)

        tsm_adr, tsmc_tw = col("TSM_ADR"), col("TSMC_TW")
        if tsm_adr is not None and tsmc_tw is not None and usdtwd is not None and len(tsm_adr) > 5:
            # 1 TSM ADR = 5 TW common shares
            tw_equiv_usd = (tsmc_tw * 5.0) / usdtwd.replace(0, np.nan)
            adr_prem = (tsm_adr / tw_equiv_usd.replace(0, np.nan)) - 1.0
            it = _evaluate_indicator("B", "tsmc_adr_premium", "台積電 ADR 溢價", adr_prem, "pct1", "level_only", dd_flags, baseline_rate)
            if it:
                indicators.append(it)

    judgeable = [x for x in indicators if x["is_judgeable"]]
    lit_count = sum(1 for x in judgeable if x["is_lit"])

    return {
        "trade_date": trade_date,
        "lit_count": lit_count,
        "judgeable_count": len(judgeable),
        "taiex_close": round(taiex_close_val, 2),
        "taiex_dist_120d_high_pct": round(dist_120d_high_pct, 4),
        "baseline_rate": round(baseline_rate, 4) if baseline_rate is not None else None,
        "note": "觀察用，不是交易訊號——亮燈＝該指標落在自身歷史風險尾端（前/後 10%）；歷史命中＝亮燈後 40 日內大盤再跌 10% 以上比率。",
        "indicators": indicators,
    }
