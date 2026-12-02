"""Presets ranked by the latest comparable cohort of phase-median returns."""
from __future__ import annotations

from typing import Any
from app.db import connection
from app.strategy import stability, store

LIMIT = 10


def top(limit: int = LIMIT, *, gate_required: bool = True) -> list[dict[str, Any]]:
    """Rank active strategies by phase-median return.

    ``gate_required`` is the default because these chips feed the screener
    directly: a candidate that fails a pre-registered gate can still be researched
    in 策略库, but it must not sit in the preset row as if it were validated.
    ``refresh`` keeps re-testing without the filter so a failed strategy can return.
    """
    cohort = stability.latest()
    rows = []
    for s in store.list_strategies():
        if s["status"] not in stability.ACTIVE:
            continue
        grade = stability.grade(s, cohort)
        if grade is None:
            continue
        if gate_required and grade.get("default_gate_passed") is not True:
            continue
        rows.append(dict(id=s["id"], label=s["name"], text=s["notes"] or "", status=s["status"],
                         horizon=s["horizon"], source=s["source"], stability=grade,
                         total_return_pct=grade["default_return_pct"], median_return_pct=grade["median_return_pct"],
                         excess_cagr_pct=grade["default_excess_pct"], gate_passed=grade["default_gate_passed"],
                         start=grade["start"], end=grade["end"]))
    return sorted(rows, key=stability.sort_key)[:limit]


def fallback() -> list[dict[str, Any]]:
    """成绩不足时仅用观察策略补位，不再提供模板。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, name, notes FROM strategies WHERE status = 'watch' ORDER BY name LIMIT 10"
        ).fetchall()
    return [
        {"id": row["id"], "label": row["name"], "text": row["notes"] or "", "status": "fallback"}
        for row in rows
    ]


def describe(limit: int = LIMIT) -> dict[str, Any]:
    picks = top(limit)
    # 重名（例如同一族不同参数）加 id 后缀，否则选股页会出现两个同名按钮
    counts: dict[str, int] = {}
    for item in picks:
        counts[item["label"]] = counts.get(item["label"], 0) + 1
    for item in picks:
        if counts[item["label"]] > 1:
            item["label"] = f"{item['label']}·{item['id'].split('-')[0]}"
    source = "median_return"
    if len(picks) < limit:
        fallback_picks = [
            item for item in fallback() if item["id"] not in {p["id"] for p in picks}
        ][: limit - len(picks)]
        if fallback_picks:
            picks += fallback_picks
            source = "median_return+fallback"
    return {
        "presets": picks,
        "source": source,
        "limit": limit,
    }
