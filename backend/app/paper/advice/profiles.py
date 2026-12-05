"""Fixed risk presets for the manual-account advisor.

Thresholds are code, not user data: changing them is a reviewed change, and every
advice row stores the preset version it was produced under.
"""

from __future__ import annotations

from typing import Any

PROFILE_VERSION = "v1"

PROFILES: dict[str, dict[str, Any]] = {
    "conservative": {
        "label": "保守",
        "max_single_pct": 15.0,
        "max_sector_pct": 25.0,
        "cash_floor_pct": 20.0,
        "stop_loss_pct": 8.0,
        "take_profit_pct": 15.0,
        "max_holding_days": 40,
        "add_loser_ratio": 0.30,
        "add_above": "ma60",
    },
    "balanced": {
        "label": "均衡",
        "max_single_pct": 25.0,
        "max_sector_pct": 35.0,
        "cash_floor_pct": 10.0,
        "stop_loss_pct": 10.0,
        "take_profit_pct": 20.0,
        "max_holding_days": 60,
        "add_loser_ratio": 0.50,
        "add_above": "ma20",
    },
    "aggressive": {
        "label": "积极",
        "max_single_pct": 35.0,
        "max_sector_pct": 45.0,
        "cash_floor_pct": 5.0,
        "stop_loss_pct": 12.0,
        "take_profit_pct": 30.0,
        "max_holding_days": 90,
        "add_loser_ratio": 0.50,
        "add_above": "ma20",
    },
}

LEVELS = tuple(PROFILES)
DEFAULT_LEVEL = "balanced"


def get(level: str) -> dict[str, Any]:
    key = (level or DEFAULT_LEVEL).strip().lower()
    if key not in PROFILES:
        raise ValueError(f"未知风险档位：{level}")
    return {"level": key, "version": PROFILE_VERSION, **PROFILES[key]}
