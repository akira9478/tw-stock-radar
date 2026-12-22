"""Pluggable long/short quantitative strategies, global filters, and market weather analyzer."""

from .base import (
    BaseStrategy,
    GlobalFilter,
    MarketWeather,
    StrategySignal,
    analyze_market_weather,
    compute_indicators,
)
from .long_strategies import (
    BollingerSqueezeStrategy,
    MomentumBreakoutStrategy,
    PullbackMAStrategy,
    TrustBuySafeStrategy,
)
from .registry import StrategyRunner
from .short_strategies import BreakdownVolumeStrategy, NextDayLimitUpWatchStrategy

__all__ = [
    "BaseStrategy",
    "GlobalFilter",
    "MarketWeather",
    "StrategySignal",
    "analyze_market_weather",
    "compute_indicators",
    "MomentumBreakoutStrategy",
    "TrustBuySafeStrategy",
    "PullbackMAStrategy",
    "BollingerSqueezeStrategy",
    "BreakdownVolumeStrategy",
    "NextDayLimitUpWatchStrategy",
    "StrategyRunner",
]
