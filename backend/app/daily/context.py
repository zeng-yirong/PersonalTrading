"""Daily-review context: one compact slice of the deterministic overall scan."""

from __future__ import annotations

from typing import Any

from app.market import overview as market_overview
from app.overall import scan as overall_scan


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
