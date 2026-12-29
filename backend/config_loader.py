"""Cross-platform configuration loader with environment variable secret overrides."""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent

DEFAULT_CONFIG: Dict[str, Any] = {
    "app": {
        "version": "1.0.0",
        "timezone": "Asia/Taipei",
        "db_path": "../output/tw_stock_radar.db",
        "output_dir": "../output",
        "log_level": "INFO",
    },
    "data_sources": {
        "history_years": 2,
        "rate_limit_min_sec": 1.5,
        "rate_limit_max_sec": 3.0,
        "max_retries": 3,
        "backoff_seconds": [10, 30, 60],
        "request_timeout_sec": 20,
        "finmind": {"enabled": True, "api_token": ""},
        "yfinance": {"enabled": True, "fallback_on_error": True},
        "branch_collector": {
            "provider": "exchange_real",
            "max_symbols_to_analyze": 50,
            "custom_endpoint": "",
        },
    },
    "global_filters": {
        "min_avg_turnover_twd": 200_000_000,
        "min_price": 15.0,
        "max_price": 2000.0,
        "max_next_day_trader_ratio": 0.15,
        "exclude_high_next_day_trader": False,
        "min_matched_strategies": 1,
    },
    "market_weather": {
        "bull_exposure_pct": 0.80,
        "neutral_exposure_pct": 0.50,
        "bear_exposure_pct": 0.20,
    },
    "strategies": {
        "momentum_breakout": {
            "enabled": True,
            "lookback_high_days": 20,
            "volume_multiplier": 1.8,
            "min_change_pct": 2.0,
        },
        "trust_buy_safe": {
            "enabled": True,
            "consecutive_buy_days": 3,
            "max_next_day_trader_ratio": 0.12,
        },
        "pullback_ma": {
            "enabled": True,
            "ma_short": 5,
            "ma_mid": 20,
            "ma_long": 60,
            "volume_shrink_ratio": 0.85,
            "pullback_tolerance_pct": 0.03,
        },
        "bollinger_squeeze": {
            "enabled": True,
            "bb_window": 20,
            "bb_std": 2.0,
            "max_bandwidth": 0.12,
            "volume_multiplier": 1.5,
        },
        "breakdown_volume": {
            "enabled": True,
            "ma_window": 20,
            "ma_quarter": 60,
            "volume_multiplier": 1.5,
            "max_short_margin_ratio": 0.25,
        },
        "next_day_limit_up_watch": {
            "enabled": True,
            "min_next_day_trader_ratio": 0.18,
            "limit_up_threshold_pct": 9.2,
        },
    },
    "paper_portfolio": {
        "initial_capital": 10_000_000,
        "max_position_pct": 0.10,
        "max_exposure_pct": 0.80,
        "execution_mode": "T_PLUS_1_OPEN",
        "fee_rate": 0.001425,
        "fee_discount": 0.28,
        "tax_rate": 0.003,
        "take_profit_pct": 0.15,
        "stop_loss_atr_mult": 2.0,
        "enable_ma20_exit": True,
    },
    "backtest": {
        "years": 2,
        "initial_capital": 10_000_000,
        "max_positions": 8,
        "max_position_pct": 0.125,
        "fee_rate": 0.001425,
        "fee_discount": 0.28,
        "tax_rate": 0.003,
        "holding_max_days": 20,
        "take_profit_pct": 0.15,
        "stop_loss_pct": 0.07,
    },
    "exporters": {
        "local": {"enabled": True, "history_keep_days": 10},
        "cloudflare_r2": {
            "enabled": False,
            "account_id": "",
            "access_key_id": "",
            "secret_access_key": "",
            "bucket_name": "",
            "object_prefix": "tw-stock-radar",
        },
        "gas_webhook": {
            "enabled": False,
            "webhook_url": "",
            "auth_token": "",
        },
    },
    "plugins": {
        "notifier": {
            "enabled": False,
            "max_charts": 5,
            "telegram": {"enabled": False, "bot_token": "", "chat_id": ""},
            "discord": {"enabled": False, "webhook_url": ""},
        }
    },
}

ENV_SECRET_MAP = [
    ("TW_RADAR_FINMIND_TOKEN", ("data_sources", "finmind", "api_token")),
    ("TW_RADAR_R2_ACCOUNT_ID", ("exporters", "cloudflare_r2", "account_id")),
    ("TW_RADAR_R2_ACCESS_KEY_ID", ("exporters", "cloudflare_r2", "access_key_id")),
    ("TW_RADAR_R2_SECRET_ACCESS_KEY", ("exporters", "cloudflare_r2", "secret_access_key")),
    ("TW_RADAR_R2_BUCKET", ("exporters", "cloudflare_r2", "bucket_name")),
    ("TW_RADAR_GAS_WEBHOOK_URL", ("exporters", "gas_webhook", "webhook_url")),
    ("TW_RADAR_GAS_TOKEN", ("exporters", "gas_webhook", "auth_token")),
    ("TW_RADAR_TG_BOT_TOKEN", ("plugins", "notifier", "telegram", "bot_token")),
    ("TW_RADAR_TG_CHAT_ID", ("plugins", "notifier", "telegram", "chat_id")),
    ("TW_RADAR_DISCORD_WEBHOOK", ("plugins", "notifier", "discord", "webhook_url")),
]


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], val)
        else:
            result[key] = copy.deepcopy(val)
    return result


def _set_nested(cfg: Dict[str, Any], keys: tuple[str, ...], value: str) -> None:
    node = cfg
    for k in keys[:-1]:
        node = node.setdefault(k, {})
    node[keys[-1]] = value


def resolve_path(raw_path: str | Path, base_dir: Optional[Path] = None) -> Path:
    path = Path(raw_path).expanduser()
    if path.is_absolute():
        return path
    anchor = base_dir if base_dir is not None else BACKEND_DIR
    return (anchor / path).resolve()


def load_config(config_path: Optional[str | Path] = None) -> Dict[str, Any]:
    """Load YAML configuration with fallback to config.example.yaml and env secret overrides."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    chosen_path: Optional[Path] = None

    if config_path is not None:
        candidate = Path(config_path).expanduser().resolve()
        if candidate.exists():
            chosen_path = candidate
    else:
        for candidate in (BACKEND_DIR / "config.yaml", BACKEND_DIR / "config.example.yaml"):
            if candidate.exists():
                chosen_path = candidate
                break

    if chosen_path is not None:
        with chosen_path.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh) or {}
        if isinstance(loaded, dict):
            cfg = _deep_merge(cfg, loaded)

    # Apply environment variable secret overrides (never hardcoded)
    for env_key, nested_keys in ENV_SECRET_MAP:
        env_val = os.getenv(env_key)
        if env_val:
            _set_nested(cfg, nested_keys, env_val)

    base_dir = chosen_path.parent if chosen_path else BACKEND_DIR
    cfg["_meta"] = {
        "config_path": str(chosen_path) if chosen_path else "",
        "db_path_resolved": str(resolve_path(cfg["app"]["db_path"], base_dir)),
        "output_dir_resolved": str(resolve_path(cfg["app"]["output_dir"], base_dir)),
    }
    return cfg
