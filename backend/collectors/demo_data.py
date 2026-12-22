"""Deterministic offline demo dataset generator (strictly fictional symbols for open-source compliance)."""

from __future__ import annotations

import datetime as dt
import math
from typing import Dict, List, Tuple

import numpy as np

from database import RadarDatabase

# Strictly fictional demonstration equities (zero real exchange data redistribution)
DEMO_UNIVERSE: List[Dict[str, object]] = [
    {"symbol": "9999", "name": "範例科技", "market": "TWSE", "base": 82.0, "profile": "momentum_breakout"},
    {"symbol": "8888", "name": "測試電子", "market": "TWSE", "base": 46.0, "profile": "trust_buy_winner"},
    {"symbol": "7777", "name": "模擬光電", "market": "TWSE", "base": 64.0, "profile": "bollinger_limit_up"},
    {"symbol": "6666", "name": "示範半導體", "market": "TWSE", "base": 145.0, "profile": "pullback_ma"},
    {"symbol": "5555", "name": "樣本重電", "market": "TWSE", "base": 112.0, "profile": "breakdown_short"},
    {"symbol": "4444", "name": "虛擬網通", "market": "TPEX", "base": 58.0, "profile": "next_day_trap"},
    {"symbol": "3333", "name": "參考生技", "market": "TPEX", "base": 75.0, "profile": "steady_uptrend"},
    {"symbol": "2222", "name": "測試航運", "market": "TWSE", "base": 38.0, "profile": "sideways_high_vol"},
]


def _generate_trading_dates(end_date: dt.date, count: int) -> List[str]:
    dates: List[str] = []
    cur = end_date
    while len(dates) < count:
        if cur.weekday() < 5:
            dates.append(cur.isoformat())
        cur -= dt.timedelta(days=1)
    dates.reverse()
    return dates


def seed_demo_database(db: RadarDatabase, trading_days: int = 120) -> str:
    """Populate SQLite with rich fictional multi-month data for --demo mode.

    Returns the latest generated trade_date string.
    """
    end_date = dt.date(2026, 12, 22)
    dates = _generate_trading_dates(end_date, trading_days)
    now_iso = dt.datetime.now().isoformat(timespec="seconds")

    rng = np.random.default_rng(20261222)

    # 1. Seed TAIEX in a healthy BULL environment (Close > MA20 > MA60)
    taiex_rows: List[Tuple[str, str, float, float, float, float, float]] = []
    idx_close = 21200.0
    for i, d in enumerate(dates):
        drift = 22.0 if i > trading_days // 3 else 8.0
        wave = math.sin(i / 7.5) * 90.0
        noise = float(rng.normal(0.0, 55.0))
        open_p = round(idx_close + float(rng.normal(0, 35)), 2)
        idx_close = round(max(18500.0, idx_close + drift + noise * 0.4 + wave * 0.08), 2)
        high_p = round(max(open_p, idx_close) + abs(float(rng.normal(45, 25))), 2)
        low_p = round(min(open_p, idx_close) - abs(float(rng.normal(45, 25))), 2)
        taiex_rows.append(("TAIEX", d, open_p, high_p, low_p, idx_close, 360_000_000_000.0))
    db.upsert_market_index(taiex_rows)

    # 2. Seed fictional stocks & OHLCV + institutional + margin
    stock_rows: List[Tuple[str, str, str, int, int, str]] = []
    price_rows: List[Tuple[str, str, float, float, float, float, int, float, float, int]] = []
    inst_rows: List[Tuple[str, str, int, int, int]] = []
    margin_rows: List[Tuple[str, str, int, int, float, int, int]] = []

    for meta in DEMO_UNIVERSE:
        symbol = str(meta["symbol"])
        name = str(meta["name"])
        market = str(meta["market"])
        base_price = float(meta["base"])
        profile = str(meta["profile"])

        stock_rows.append((symbol, name, market, 0, 0, now_iso))

        close_p = base_price
        for i, d in enumerate(dates):
            days_from_end = (trading_days - 1) - i
            prev_close = close_p

            # Profile-specific price & volume patterns so all strategies & edge cases trigger naturally
            vol = int(rng.integers(1_800_000, 3_600_000))
            trust_net = int(rng.integers(-300_000, 450_000))
            foreign_net = int(rng.integers(-600_000, 800_000))
            dealer_net = int(rng.integers(-150_000, 200_000))
            short_ratio = round(float(rng.uniform(0.03, 0.14)), 4)

            if profile == "momentum_breakout":
                if days_from_end > 4:
                    close_p = prev_close * (1.0 + float(rng.normal(0.0022, 0.011)))
                elif days_from_end in (3, 2, 1):
                    # Earlier breakout already entered paper portfolio
                    close_p = prev_close * (1.0 + (0.041 if days_from_end == 3 else 0.014))
                    vol = int(6_800_000 if days_from_end == 3 else 3_900_000)
                    trust_net = 1_250_000
                else:
                    # Today's fresh breakout signal
                    close_p = prev_close * 1.045
                    vol = 8_200_000
                    trust_net = 1_680_000
                    foreign_net = 2_400_000

            elif profile == "trust_buy_winner":
                if 12 <= days_from_end <= 15:
                    close_p = prev_close * 1.028
                    vol = 5_200_000
                    trust_net = 1_400_000
                elif 5 <= days_from_end <= 11:
                    close_p = prev_close * 1.026
                    trust_net = 1_100_000
                elif days_from_end <= 4:
                    close_p = prev_close * (1.0 + float(rng.normal(0.008, 0.006)))
                    trust_net = 1_520_000
                else:
                    close_p = prev_close * (1.0 + float(rng.normal(0.0015, 0.010)))

            elif profile == "bollinger_limit_up":
                if 3 <= days_from_end <= 22:
                    # Tight Bollinger squeeze consolidation
                    close_p = prev_close * (1.0 + float(rng.normal(0.0002, 0.004)))
                    vol = int(rng.integers(1_400_000, 1_900_000))
                elif days_from_end == 2:
                    # Squeeze breakout signal on T-2
                    close_p = prev_close * 1.042
                    vol = 4_900_000
                elif days_from_end == 1:
                    # T-1 opens gap limit-up locked (+9.9%) to demonstrate T+1 limit-up skip rule
                    close_p = round(prev_close * 1.099, 2)
                    vol = 4_100_000
                elif days_from_end == 0:
                    # Fresh squeeze breakout again
                    close_p = prev_close * 1.038
                    vol = 5_400_000
                    trust_net = 850_000
                else:
                    close_p = prev_close * (1.0 + float(rng.normal(0.001, 0.009)))

            elif profile == "pullback_ma":
                if days_from_end > 6:
                    close_p = prev_close * (1.0 + float(rng.normal(0.003, 0.010)))
                elif 1 <= days_from_end <= 6:
                    # Healthy low-volume pullback toward MA20
                    close_p = prev_close * (1.0 - 0.0055)
                    vol = int(rng.integers(1_200_000, 1_700_000))
                    trust_net = 620_000
                else:
                    # Rebound off MA20 with contracted volume
                    close_p = prev_close * 1.011
                    vol = 1_450_000
                    trust_net = 910_000

            elif profile == "breakdown_short":
                if days_from_end > 5:
                    close_p = prev_close * (1.0 + float(rng.normal(0.0005, 0.009)))
                elif 1 <= days_from_end <= 5:
                    close_p = prev_close * 0.986
                    vol = 3_400_000
                    foreign_net = -1_800_000
                else:
                    # High-volume breakdown below MA20 & MA60
                    close_p = prev_close * 0.948
                    vol = 7_600_000
                    foreign_net = -3_500_000
                    trust_net = -1_200_000
                    short_ratio = 0.08

            elif profile == "next_day_trap":
                if days_from_end == 0:
                    # Limit-up spike with heavy next-day trader concentration (flagged by MockBranchCollector)
                    close_p = round(prev_close * 1.098, 2)
                    vol = 9_400_000
                else:
                    close_p = prev_close * (1.0 + float(rng.normal(0.001, 0.012)))

            elif profile == "steady_uptrend":
                close_p = prev_close * (1.0 + float(rng.normal(0.0025, 0.009)))
                if days_from_end <= 3:
                    trust_net = 1_050_000

            else:
                close_p = prev_close * (1.0 + float(rng.normal(0.0002, 0.013)))

            close_p = round(max(16.0, close_p), 2)

            # Special open price for limit-up lock simulation on 7777 at days_from_end == 1
            if profile == "bollinger_limit_up" and days_from_end == 1:
                open_p = close_p
                high_p = close_p
                low_p = close_p
            else:
                open_p = round(prev_close * (1.0 + float(rng.normal(0.0, 0.006))), 2)
                high_p = round(max(open_p, close_p) * (1.0 + abs(float(rng.normal(0.004, 0.005)))), 2)
                low_p = round(min(open_p, close_p) * (1.0 - abs(float(rng.normal(0.004, 0.005)))), 2)

            chg_pct = round(((close_p - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
            turnover = round(close_p * vol, 2)
            dt_ratio = 0.42 if profile == "next_day_trap" else float(rng.uniform(0.14, 0.28))
            day_trade_vol = int(vol * dt_ratio)

            price_rows.append(
                (symbol, d, open_p, high_p, low_p, close_p, vol, turnover, chg_pct, day_trade_vol)
            )
            inst_rows.append((symbol, d, foreign_net, trust_net, dealer_net))
            margin_bal = int(rng.integers(2500, 12000))
            short_bal = int(margin_bal * short_ratio)
            margin_rows.append((symbol, d, margin_bal, short_bal, short_ratio, 0, 0))

    db.upsert_stocks(stock_rows)
    db.upsert_daily_prices(price_rows)
    db.upsert_institutional(inst_rows)
    db.upsert_margin(margin_rows)

    return dates[-1]
