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
WATCH_EXCESS_THRESHOLD = 0.0   # 2026-12-18 起由 10% 放宽为 0（加速候选→观察）：过门槛且超额为正即可进观察；正式名额仍由 ladder 的 4 周观察期与 6/6/4 名额控制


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
    """兼容入口：真正的裁决在 :mod:`app.strategy.ladder`。

    老调用方（脚本、测试）拿到的仍是 ``promoted/demoted/reverted/waiting/skipped`` 结构，
    但规则已换成「降级要连续两期、晋级看名额、正式可被挑战者顶替」。
    """
    from app.strategy import ladder

    result = ladder.run(apply_changes=apply)
    buckets: dict[str, list[dict[str, Any]]] = {
        "promoted": [], "demoted": [], "reverted": [], "waiting": [], "skipped": []}
    for item in result.get("decisions") or []:
        if item["action"] == "promote":
            buckets["promoted" if item["to_status"] == "champion" else "waiting"].append(
                {"id": item["strategy_id"], "name": item["name"],
                 "weeks": (item["evidence"] or {}).get("watch_weeks")})
        elif item["action"] == "demote":
            key = "demoted" if item["from_status"] == "champion" else "reverted"
            buckets[key].append({"id": item["strategy_id"], "name": item["name"],
                                 "why": item["reason_code"]})
        elif item["action"] == "skip":
            buckets["skipped"].append({"id": item["strategy_id"], "why": item["reason_code"]})
    return {**buckets, "applied": apply, "batch_end": result.get("batch_end"),
            "changed": result.get("changed") or []}
