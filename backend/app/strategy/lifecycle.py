"""状态机自动化：把「更新」环节做成每周自动跑，而不是靠人点按钮。

三条规则（全部写死，不提供参数界面）：

1. **候选 → 观察**：生成时就做（`generator.insert` 后回测过门槛即转 watch）；
2. **观察 → 正式**：最近一次回测过门槛 **且** 观察满 4 周（28 天）；
3. **正式 → 观察**：最近一次回测不再过门槛（回撤破线、超额转负、胜率不足）。

另外做两件配套的事：

* 每次状态变化写 ``strategy_events``（谁改的、为什么、当时的指标快照）——自动化的前提是可审计；
* 观察起点写 ``strategies.watch_since``——否则「4 周」只能靠人记。

**自动降级只降到 watch，不直接 retired**：淘汰开关默认关闭，降级是可恢复的。
"""

from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any, Optional

from app.db import connection, now_iso
from app.strategy import store

MIN_WATCH_DAYS = 28          # 4 周
AUTO_ACTOR = "auto:lifecycle"
WATCH_EXCESS_THRESHOLD = 10.0  # percentage points; strictly greater


def watch_if_excess(strategy_id: str, excess: Any, *, basis: str,
                    evidence: dict[str, Any], gate_passed: Optional[bool] = None,
                    actor: str = "auto:backtest", conn=None) -> bool:
    """Promote a candidate once and audit the backtest that triggered it.

    ``gate_passed`` is a precondition, not a tie-breaker: a candidate whose
    representative run fails a pre-registered gate never enters 观察, however
    strong the median excess looks. On 2026-12-02 the median-only rule put a
    strategy with 盈亏比 1.28 into 观察 and the preset list; omissions now refuse
    instead of promoting, so a missing gate cannot silently pass.

    All three entry points (weekly batch, manual backtest, generator) go through
    here so "候选 → 观察" has exactly one rule.
    """
    if gate_passed is not True:
        return False
    if (isinstance(excess, bool) or not isinstance(excess, (int, float))
            or not isfinite(excess) or excess <= WATCH_EXCESS_THRESHOLD):
        return False
    stamp = now_iso()
    reason = f"自动转观察：{basis}超额年化 {excess:g}% > {WATCH_EXCESS_THRESHOLD:g}%"
    with (connection() if conn is None else nullcontext(conn)) as db:
        changed = db.execute(
            "UPDATE strategies SET status = 'watch', watch_since = ? "
            "WHERE id = ? AND status = 'candidate'", (stamp, strategy_id)
        ).rowcount
        if not changed:
            return False
        db.execute(
            "INSERT INTO strategy_events(strategy_id, from_status, to_status, reason, "
            "metrics_json, actor, created_at) VALUES(?, 'candidate', 'watch', ?, ?, ?, ?)",
            (strategy_id, reason, json.dumps({**evidence, "excess_cagr_pct": excess},
                                             ensure_ascii=False), actor, stamp),
        )
    return True


def _parse(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def watch_weeks(strategy: dict[str, Any]) -> Optional[float]:
    since = _parse(strategy.get("watch_since"))
    if since is None:
        return None
    return round((datetime.now(timezone.utc) - since).total_seconds() / 86400 / 7, 1)


def latest_gate(strategy_id: str) -> tuple[Optional[bool], dict[str, Any]]:
    """最近一次 1 年回测的门槛结果与指标。"""
    with connection() as conn:
        row = conn.execute(
            "SELECT metrics_json FROM strategy_runs WHERE strategy_id = ? AND window = '1y' "
            "ORDER BY id DESC LIMIT 1",
            (strategy_id,),
        ).fetchone()
    if not row:
        return None, {}
    metrics = json.loads(row["metrics_json"] or "{}")
    gate = metrics.get("gate") or {}
    passed = gate.get("passed")
    return (bool(passed) if passed is not None else None), metrics


def record_event(
    strategy_id: str,
    before: Optional[str],
    after: str,
    reason: str,
    metrics: Optional[dict[str, Any]] = None,
    actor: str = AUTO_ACTOR,
) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO strategy_events(strategy_id, from_status, to_status, reason, "
            "metrics_json, actor, created_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (
                strategy_id,
                before,
                after,
                reason,
                json.dumps(metrics or {}, ensure_ascii=False),
                actor,
                now_iso(),
            ),
        )


def run(apply: bool = True, min_watch_days: int = MIN_WATCH_DAYS) -> dict[str, Any]:
    """跑一轮自动更新；返回将要/已经发生的变更。

    三条规则一起走：`观察 → 正式`（满 4 周且过门槛）、`正式 → 观察`（不过门槛）、
    **`观察 → 候选`（不过门槛）**。最后一条是 2026-12-03 补的：观察的定义就是"过了
    门槛"，一次不过还挂着 watch 会让预设与推荐长期带着未达标策略。
    """
    promoted: list[dict[str, Any]] = []
    demoted: list[dict[str, Any]] = []
    reverted: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for strategy in store.list_strategies("watch"):
        passed, metrics = latest_gate(strategy["id"])
        weeks = watch_weeks(strategy)
        if passed is None:
            skipped.append({"id": strategy["id"], "why": "没有回测成绩"})
            continue
        if not passed:
            failures = "；".join((metrics.get("gate") or {}).get("failures") or []) or "门槛未过"
            reason = f"自动回候选：观察期内最近一次回测未过门槛（{failures}）"
            if apply:
                store.set_status(strategy["id"], "candidate", reason)
                record_event(strategy["id"], "watch", "candidate", reason, metrics)
            reverted.append({"id": strategy["id"], "name": strategy["name"], "why": failures})
            continue
        days = (weeks or 0) * 7
        if days < min_watch_days:
            waiting.append(
                {
                    "id": strategy["id"],
                    "name": strategy["name"],
                    "weeks": weeks,
                    "need_days": round(min_watch_days - days, 1),
                }
            )
            continue
        reason = f"自动晋级：观察 {weeks} 周（≥{min_watch_days / 7:.0f} 周）且最近一次回测过门槛"
        if apply:
            store.set_status(strategy["id"], "champion", reason)
            record_event(strategy["id"], "watch", "champion", reason, metrics)
        promoted.append({"id": strategy["id"], "name": strategy["name"], "weeks": weeks})

    for strategy in store.list_strategies("champion"):
        passed, metrics = latest_gate(strategy["id"])
        if passed is None:
            skipped.append({"id": strategy["id"], "why": "没有回测成绩"})
            continue
        if passed:
            continue
        failures = "；".join((metrics.get("gate") or {}).get("failures") or []) or "门槛未过"
        reason = f"自动降级：最近一次回测未过门槛（{failures}）"
        if apply:
            store.set_status(strategy["id"], "watch", reason)
            record_event(strategy["id"], "champion", "watch", reason, metrics)
        demoted.append({"id": strategy["id"], "name": strategy["name"], "why": failures})

    return {
        "promoted": promoted,
        "demoted": demoted,
        "reverted": reverted,
        "waiting": waiting,
        "skipped": skipped,
        "applied": apply,
    }
