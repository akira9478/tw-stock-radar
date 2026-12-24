"""Multi-track Decision Queue (Momentum / Dip / Deep-Dip buckets) with Market-Regime Quota Policy."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from strategies.base import MarketWeather, StrategySignal

STRATEGY_BUCKET_MAP: Dict[str, str] = {
    "momentum_breakout": "momentum",
    "bollinger_squeeze": "momentum",
    "ma_convergence_breakout": "momentum",
    "sector_ignition": "momentum",
    "pullback_ma": "dip",
    "trust_buy_safe": "dip",
    "macd_kd_turn_long": "dip",
    "ma60_reclaim": "dip",
    "oversold_dip_rebound": "deep_dip",
    "breakdown_volume": "short",
    "bear_ma20_rejection": "short",
    "failed_breakout_short": "short",
    "next_day_limit_up_watch": "short",
}

BUCKET_LABELS: Dict[str, str] = {
    "momentum": "動能",
    "dip": "低買",
    "deep_dip": "急跌",
    "short": "空方",
}


def resolve_bucket(strategy_id: str, direction: str = "LONG") -> str:
    if direction == "SHORT":
        return "short"
    return STRATEGY_BUCKET_MAP.get(strategy_id, "momentum")


def evaluate_decision_queue(
    signals: List[StrategySignal],
    weather: MarketWeather,
    held_symbols: set[str],
    current_exposure_pct: float,
    cfg: Dict[str, Any],
) -> Tuple[List[StrategySignal], Dict[str, Any]]:
    """Rank candidates by track (Momentum -> score, Dip -> turnover scale, Deep-Dip -> oversold score)
    and apply regime quotas including an independent deep-dip rebound quota.
    """
    pp = cfg.get("paper_portfolio", {})
    max_pos_pct = max(0.05, float(pp.get("max_position_pct", 0.10)))
    base_max_exp = float(pp.get("max_exposure_pct", 0.80))
    eff_exp_cap = min(base_max_exp, float(weather.allowed_exposure_pct))

    # Regime policy quotas (aligned with Momentum / Dip / Independent Deep-Dip tracks)
    if weather.status == "BULL":
        max_slots = max(1, int(round(eff_exp_cap / max_pos_pct)))
        momentum_quota = max_slots
        dip_quota = max_slots
        deep_dip_quota = 3
        policy_label = (
            f"多頭順風態：可持有 {max_slots} 檔，"
            f"動能名額 {momentum_quota} / 低買名額 {dip_quota} / 急跌獨立 {deep_dip_quota}"
        )
    elif weather.status == "BEAR":
        max_slots = max(2, int(round(max(0.20, eff_exp_cap) / max_pos_pct)) + 2)
        momentum_quota = 0  # Lock out chasing momentum in bear regime
        dip_quota = 2
        deep_dip_quota = 2
        policy_label = (
            f"空頭逆風態（TAIEX < 60MA）：可持有 {max_slots} 檔，"
            f"動能名額 0 / 一般低買 {dip_quota} / 急跌獨立 {deep_dip_quota}"
        )
    else:
        max_slots = max(4, int(round(eff_exp_cap / max_pos_pct)) + 1)
        momentum_quota = 2
        dip_quota = 4
        deep_dip_quota = 3
        policy_label = (
            f"震盪整理態：可持有 {max_slots} 檔，"
            f"動能名額 {momentum_quota} / 一般低買 {dip_quota} / 急跌獨立 {deep_dip_quota}"
        )

    momentum_list: List[StrategySignal] = []
    dip_list: List[StrategySignal] = []
    deep_dip_list: List[StrategySignal] = []
    short_list: List[StrategySignal] = []

    for sig in signals:
        b = resolve_bucket(sig.strategy_id, sig.direction)
        sig.bucket = b
        sig.bucket_label = BUCKET_LABELS.get(b, b)
        if b == "momentum":
            sig.sort_key_display = f"{sig.score:.2f}"
            momentum_list.append(sig)
        elif b == "dip":
            yi = sig.avg_turnover_5 / 1e8
            sig.sort_key_display = f"均額 {yi:.1f} 億" if yi >= 0.1 else f"分數 {sig.score:.2f}"
            dip_list.append(sig)
        elif b == "deep_dip":
            sig.sort_key_display = f"超賣 {sig.score:.2f}"
            deep_dip_list.append(sig)
        else:
            sig.sort_key_display = f"{sig.score:.2f}"
            short_list.append(sig)

    momentum_list.sort(key=lambda s: s.score, reverse=True)
    dip_list.sort(key=lambda s: (s.avg_turnover_5, s.score), reverse=True)
    deep_dip_list.sort(key=lambda s: s.score, reverse=True)
    short_list.sort(key=lambda s: s.score, reverse=True)

    ordered = momentum_list + dip_list + deep_dip_list + short_list

    used_slots = len(held_symbols)
    used_mom = 0
    used_dip = 0
    used_deep_dip = 0
    est_exposure = current_exposure_pct

    actionable: List[StrategySignal] = []
    channel_adopted: Dict[str, int] = {}

    for sig in ordered:
        channel_adopted.setdefault(sig.strategy_name, 0)
        tags: List[str] = []

        if sig.bucket == "short":
            sig.decision_status = "ALERT_ONLY"
            sig.decision_tags = ["空方警戒（僅觀察）"]
            continue

        if sig.symbol in held_symbols:
            tags.append("已持有")
        if used_slots >= max_slots:
            tags.append(f"持股槽位已滿（{used_slots}/{max_slots}）")
        if est_exposure >= eff_exp_cap:
            tags.append(f"總水位已達上限（{eff_exp_cap*100:.0f}%）")

        if sig.bucket == "momentum" and used_mom >= momentum_quota:
            tags.append(f"動能名額已滿（{momentum_quota}，盤勢政策）")
        elif sig.bucket == "dip" and used_dip >= dip_quota:
            tags.append(f"低買名額已滿（{dip_quota}，盤勢政策）")
        elif sig.bucket == "deep_dip" and used_deep_dip >= deep_dip_quota:
            tags.append(f"急跌名額已滿（{deep_dip_quota}，盤勢政策）")

        chip_status = str(sig.chip_analysis.get("status", ""))
        if chip_status == "DANGER":
            tags.append("隔日沖／當沖過熱警示")

        if not tags:
            sig.decision_status = "ACTIONABLE"
            sig.decision_tags = ["可進場"]
            actionable.append(sig)
            channel_adopted[sig.strategy_name] = channel_adopted.get(sig.strategy_name, 0) + 1
            used_slots += 1
            est_exposure += max_pos_pct
            if sig.bucket == "momentum":
                used_mom += 1
            elif sig.bucket == "deep_dip":
                used_deep_dip += 1
            else:
                used_dip += 1
        else:
            sig.decision_status = "BLOCKED"
            sig.decision_tags = tags

    signals[:] = ordered

    queue_meta = {
        "candidate_count": len(ordered),
        "long_candidate_count": len(momentum_list) + len(dip_list) + len(deep_dip_list),
        "actionable_count": len(actionable),
        "max_slots": max_slots,
        "held_count": len(held_symbols),
        "momentum_quota": momentum_quota,
        "dip_quota": dip_quota,
        "deep_dip_quota": deep_dip_quota,
        "policy_note": policy_label,
        "channel_counts": channel_adopted,
    }
    return actionable, queue_meta
