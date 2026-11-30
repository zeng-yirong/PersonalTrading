"""Turn paper observations into scoped experience cards.

Only *typed* attribution codes are read; free-text lessons are for humans. Cards
stay ``candidate`` — nothing is injected into any prompt or policy here. The
independence rule is deliberately strict: three different books, or three
different ISO weeks, otherwise a single noisy week would look like a pattern.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Optional

from app.agents import experience
from app.db import connection


def _rows() -> list[Any]:
    with connection() as conn:
        return conn.execute(
            "SELECT id, slot, day, report FROM paper_book_days WHERE slot > 0 ORDER BY day"
        ).fetchall()


def _week(day: Any) -> str:
    parsed = date.fromisoformat(str(day)[:10])
    year, week, _ = parsed.isocalendar()
    return f"{year}-W{week:02d}"


def _evidence(row: Any, code: str, value: Any = None) -> dict[str, Any]:
    report = json.loads(row["report"])
    return {
        "kind": "paper_day",
        "ref_id": int(row["id"]),
        "slot": int(row["slot"]),
        "policy_id": report.get("policy_id"),
        "day": str(row["day"]),
        "week": _week(row["day"]),
        "code": code,
        "value": value,
    }


def _independent(evidence: list[dict[str, Any]]) -> bool:
    return len({item["slot"] for item in evidence}) >= 3 or len(
        {item["week"] for item in evidence}
    ) >= 3


def _collect() -> dict[str, list[dict[str, Any]]]:
    buckets: dict[str, list[dict[str, Any]]] = {
        "cash": [], "plan": [], "sector": [], "fee": [], "stop": [],
    }
    for row in _rows():
        try:
            report = json.loads(row["report"])
        except (TypeError, ValueError):
            continue
        attribution = report.get("attribution") or {}
        codes = {item.get("code"): item for item in attribution.get("codes") or []}
        if "execution.cash_shortage" in codes:
            buckets["cash"].append(
                _evidence(row, "execution.cash_shortage",
                          codes["execution.cash_shortage"].get("count"))
            )
        if "execution.plan_expired" in codes:
            buckets["plan"].append(
                _evidence(row, "execution.plan_expired",
                          codes["execution.plan_expired"].get("count"))
            )
        if "exposure.sector_blocked" in codes:
            buckets["sector"].append(
                _evidence(row, "exposure.sector_blocked",
                          codes["exposure.sector_blocked"].get("count"))
            )
        if "cost.fee_drag" in codes:
            buckets["fee"].append(
                _evidence(row, "cost.fee_drag", codes["cost.fee_drag"].get("value"))
            )
        if "exit.stop_hit" in codes:
            buckets["stop"].append(_evidence(row, "exit.stop_hit"))
    with connection() as conn:
        outcomes = conn.execute(
            "SELECT o.*, p.slot FROM paper_exit_outcomes o "
            "LEFT JOIN paper_policies p ON p.id = o.policy_id "
            "WHERE o.reason LIKE '止损%' AND o.fwd5_pct > 3"
        ).fetchall()
    for row in outcomes:
        buckets.setdefault("whipsaw", []).append({
            "kind": "paper_exit",
            "ref_id": f"{row['policy_id']}:{row['symbol']}:{row['exit_day']}",
            "slot": row["slot"],
            "policy_id": row["policy_id"],
            "day": row["exit_day"],
            "week": _week(row["exit_day"]),
            "code": "exit.whipsaw",
            "value": row["fwd5_pct"],
        })
    return buckets


def _cards(buckets: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []

    def add(scope: str, key: str, trigger: dict, lesson: str, action: dict,
            evidence: list[dict[str, Any]]) -> None:
        if len(evidence) >= 3 and _independent(evidence):
            cards.append({
                "scope": scope, "scope_key": key, "trigger": trigger,
                "lesson": lesson, "action": action, "evidence": evidence,
            })

    add(
        "execution", "paper_cash_buffer",
        {"cash_shortage_days_gte": 3},
        "组合层反复出现买单现金不足：优先下调仓位上限/提高现金缓冲，而不是每次跳过买单",
        {"target": "paper_param", "key": "limit_pct", "delta": -3},
        buckets.get("cash", []),
    )
    add(
        "portfolio", "paper_sector_cap",
        {"sector_blocked_days_gte": 3},
        "行业上限反复挡住候选：说明约束在生效；若长期空仓，考虑放宽或更换行业分散度更高的策略",
        {"key": "sector_cap_pct", "delta": -5},
        buckets.get("sector", []),
    )
    add(
        "portfolio", "paper_cost_drag",
        {"fee_drag_days_gte": 3},
        "费用占比持续偏高：优先延长调仓周期或减少换手，而不是继续加仓摊薄",
        {"key": "rebalance", "delta": 2},
        buckets.get("fee", []),
    )
    add(
        "portfolio", "paper_stop_whipsaw",
        {"stop_whipsaw_count_gte": 3},
        "止损后 5 日反弹超过 3% 的情况反复出现：止损可能过紧，考虑放宽或用时间退出替代",
        {"key": "stop_loss_pct", "delta": 2},
        buckets.get("whipsaw", []),
    )
    if len(buckets.get("plan", [])) >= 2:
        cards.append({
            "scope": "ops", "scope_key": "paper_plan_expiry",
            "trigger": {"plan_expired_days_gte": 2},
            "lesson": "调仓计划反复过期：检查收盘任务是否按时运行/数据是否晚到",
            "action": {"alert": "plan_expired"},
            "evidence": buckets["plan"],
        })
    return cards


def sync() -> dict[str, int]:
    """Create/merge cards from the current book history. Idempotent."""
    counts = {"created": 0, "merged": 0, "cards": 0}
    for card in _cards(_collect()):
        matched = False
        for evidence in card["evidence"]:
            result = experience.upsert_card(
                scope=card["scope"],
                scope_key=card["scope_key"],
                trigger=card["trigger"],
                lesson=card["lesson"],
                action=card["action"],
                evidence=evidence,
                source="paper",
                as_of=evidence.get("day"),
            )
            if result.get("created"):
                counts["created"] += 1
                matched = True
            elif result.get("merged"):
                counts["merged"] += 1
                matched = True
        if matched:
            counts["cards"] += 1
    return counts


def cards(scope: str = "", limit: int = 50) -> list[dict[str, Any]]:
    return experience.list_experiences(
        source="paper", scope=scope, limit=limit, status=""
    )
