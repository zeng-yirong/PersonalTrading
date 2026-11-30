"""Statistical difference between the five autonomous agents.

The point of pinning two agents to each of the short and mid horizons is sample
speed: a 3-day book produces a paired daily observation from the first week, so
1-vs-2 and 3-vs-4 can answer "do different policies actually diverge?" long
before the long book has enough rebalances to say anything. Treat the numbers as
descriptive until ``n`` is large; the bootstrap interval is there to keep that
honest.
"""

from __future__ import annotations

import json
import math
import statistics
from typing import Any

from app.agents.replay import _interval
from app.db import connection
from app.paper import agents

DESIGN_PAIRS = ((1, 2), (3, 4))


def _reports(slot: int) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT day, report FROM paper_book_days WHERE slot = ? ORDER BY day", (slot,)
        ).fetchall()
    return [(str(row["day"]), json.loads(row["report"])) for row in rows]


def _totals(reports: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, float]]:
    return [(day, float(report.get("total") or 0)) for day, report in reports if report.get("total")]


def _returns(totals: list[tuple[str, float]]) -> dict[str, float]:
    output: dict[str, float] = {}
    for (_, previous), (day, value) in zip(totals, totals[1:]):
        if previous:
            output[day] = value / previous - 1
    return output


def _drawdown(totals: list[tuple[str, float]]) -> float:
    peak, worst = 0.0, 0.0
    for _, value in totals:
        peak = max(peak, value)
        if peak:
            worst = min(worst, value / peak - 1)
    return round(worst * 100, 2)


def _t_test(values: list[float]) -> dict[str, Any]:
    """Paired daily differences: mean, t and a normal-approximation p-value."""
    if len(values) < 2:
        return {"t": None, "p": None}
    mean = statistics.fmean(values)
    sd = statistics.pstdev(values)
    if sd == 0:
        return {"t": None, "p": None}
    t = mean / (sd / math.sqrt(len(values)))
    return {"t": round(t, 3), "p": round(math.erfc(abs(t) / math.sqrt(2)), 4)}


def _pair(slot_a: int, slot_b: int, returns: dict[int, dict[str, float]]) -> dict[str, Any]:
    left, right = returns.get(slot_a, {}), returns.get(slot_b, {})
    common = sorted(set(left) & set(right))
    diffs = [left[day] - right[day] for day in common]
    interval = _interval(diffs)
    stats = _t_test(diffs)
    return {
        "a": slot_a,
        "b": slot_b,
        "n": len(common),
        "mean_diff_pct": round(interval["mean"] * 100, 4) if interval["mean"] is not None else None,
        "low_pct": round(interval["low"] * 100, 4) if interval["low"] is not None else None,
        "high_pct": round(interval["high"] * 100, 4) if interval["high"] is not None else None,
        "annualised_diff_pct": round(interval["mean"] * 252 * 100, 2) if interval["mean"] is not None else None,
        "t": stats["t"],
        "p": stats["p"],
        "designed": (slot_a, slot_b) in DESIGN_PAIRS or (slot_b, slot_a) in DESIGN_PAIRS,
    }


def _adaptation_counts(slot: int) -> int:
    with connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM paper_adaptations WHERE slot = ? "
            "AND decision IN ('tune', 'rotate', 'revert')",
            (slot,),
        ).fetchone()
    return int(row[0])


def _shadow_pairs(slot: int, totals: list[tuple[str, float]]) -> list[dict[str, Any]]:
    output = []
    for shadow in agents.shadows(slot):
        with connection() as conn:
            rows = conn.execute(
                "SELECT day, report FROM paper_trials WHERE policy_id = ? ORDER BY day",
                (shadow["id"],),
            ).fetchall()
        trial = {
            str(row["day"]): float(json.loads(row["report"]).get("total") or 0)
            for row in rows
        }
        active = dict(totals)
        common = sorted(set(active) & set(trial))
        if len(common) < 2:
            continue
        diffs = [
            (active[day] / active[common[0]] - 1) - (trial[day] / trial[common[0]] - 1)
            for day in common
        ]
        output.append({
            "slot": slot,
            "kind": shadow["kind"],
            "name": shadow["name"],
            "shadow_version": shadow["version"],
            "since": common[0],
            "days": len(common),
            "active_vs_shadow_pct": round(diffs[-1] * 100, 4),
            "daily_mean_pct": round(statistics.fmean(diffs) * 100, 4) if diffs else None,
        })
    return output


def overview() -> dict[str, Any]:
    mandates = agents.ensure_mandates()
    agents.ensure_policies()
    rows: list[dict[str, Any]] = []
    returns: dict[int, dict[str, float]] = {}
    for slot in range(1, 6):
        policy = agents.active_policy(slot)
        reports = _reports(slot)
        totals = _totals(reports)
        returns[slot] = _returns(totals)
        since = str(policy["effective_from"])[:10] if policy and policy.get("effective_from") else ""
        policy_totals = [item for item in totals if item[0] >= since] if since else totals
        profile = (policy or {}).get("profile") or {}
        fills = [
            fill
            for _, report in reports
            for fill in (report.get("fills") or [])
            if fill.get("status") == "已成交"
        ]
        rows.append({
            "slot": slot,
            "name": policy["name"] if policy else "未绑定",
            "version": policy["version"] if policy else None,
            "strategy_id": policy["strategy_id"] if policy else None,
            "horizon": mandates[slot]["horizon"],
            "label": mandates[slot]["label"],
            "style": profile.get("style"),
            "thesis": profile.get("thesis"),
            "invalidation": profile.get("invalidation"),
            "focus": profile.get("focus_label"),
            "risk_budget_pct": profile.get("risk_budget_pct"),
            "max_weight_pct": profile.get("max_weight_pct"),
            "rebalance_offset": profile.get("rebalance_offset"),
            "stop_loss_pct": profile.get("stop_loss_pct"),
            "take_profit_pct": profile.get("take_profit_pct"),
            "max_holding_days": profile.get("max_holding_days"),
            "sector_cap_pct": profile.get("sector_cap_pct"),
            "min_amount": profile.get("min_amount"),
            "top_n": ((policy or {}).get("spec") or {}).get("params", {}).get("top_n"),
            "since": since or None,
            "days": len(reports),
            "total_return_pct": round((totals[-1][1] / totals[0][1] - 1) * 100, 2) if len(totals) > 1 else 0.0,
            "excess_pct": (reports[-1][1].get("excess") if reports else None),
            "max_drawdown_pct": _drawdown(totals),
            "trades": len(fills),
            "changes": _adaptation_counts(slot),
            "policy_only_pct": (
                round((policy_totals[-1][1] / policy_totals[0][1] - 1) * 100, 2)
                if len(policy_totals) > 1 else 0.0
            ),
        })
    pairs = [_pair(a, b, returns) for a in range(1, 6) for b in range(a + 1, 6)]
    shadows = [item for slot in range(1, 6) for item in _shadow_pairs(slot, _totals(_reports(slot)))]
    return {"agents": rows, "pairs": pairs, "shadows": shadows}
