"""Daily-review context: one compact slice of the deterministic overall scan."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

import duckdb

from app.backtest import budget
from app.data import store
from app.market import overview as market_overview
from app.overall import scan as overall_scan

logger = logging.getLogger(__name__)


def market_budget(as_of: str | None) -> dict[str, Any]:
    """Read the shared default budget for this report's data date, not today's."""
    version = budget.DEFAULT_MARKET_BUDGET
    result = {
        "as_of": as_of,
        "version": version,
        "label": budget.PROFILE_LABELS[version],
        "state": "unavailable",
        "cap_pct": None,
        "reasons": ["没有可用的行情日期"],
    }
    if not as_of:
        return result
    try:
        day = date.fromisoformat(as_of)
    except ValueError:
        return {**result, "reasons": ["复盘行情日期无效"]}
    try:
        with store.session(read_only=True) as conn:
            snapshot = budget.historical(conn, [day])[day]
    except (duckdb.Error, store.StoreError):
        logger.warning("Could not load daily market budget for %s", as_of, exc_info=True)
        return {**result, "reasons": ["暂时无法读取仓位所需的行情数据"]}
    return {
        **result,
        "state": snapshot["state"],
        "cap_pct": None if snapshot["state"] == "unavailable" else snapshot["cap_pct"],
        "reasons": snapshot["reasons"],
        "raw_caps": snapshot.get("raw_caps"),
    }


def build() -> dict[str, Any]:
    scan = overall_scan.build()
    overview = market_overview.overview()
    sectors = (overview.get("sectors") or {}).get("level1") or {}
    return {
        "as_of": scan.get("as_of"),
        "market": scan.get("market"),
        "sentiment": scan.get("sentiment"),
        "styles": scan.get("styles"),
        "industries": scan.get("industries"),
        "sectors": {
            "leaders": sectors.get("top") or [],
            "laggards": sectors.get("bottom") or [],
            "concentration": sectors.get("concentration"),
            "continuity": sectors.get("continuity") or [],
            "industries": sectors.get("industries"),
            "date": sectors.get("date"),
        },
        "style_spread": overview.get("style"),
        "money": overview.get("money"),
        "north": overview.get("north"),
        "margin": overview.get("margin"),
        "data_gaps": list(scan.get("data_gaps") or []),
    }
