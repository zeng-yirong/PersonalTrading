"""淘汰判定：只出建议，不动状态（淘汰开关保持关闭）。

为什么只建议：淘汰是不可逆动作里最重的一个（虽然能恢复），而周度样本至少要 8–12 周
才够判断。这里把规则写死，每周自动算一遍，输出「建议淘汰」清单，由人决定要不要执行。

三条规则（与 todo §2.4 的 RETIRE_RULE 对齐）：

* **连续跑输**：按周结算，策略周收益 < 沪深300 周收益，连续 ≥12 周；
* **回撤破线**：最近一次回测最大回撤 ≤ -30%；
* **长期后 25%**：所在周期组内排名连续 ≥12 个批次落在后 25%（需要 12 个周度批次）。

数据不足时不下结论：少于 8 周（或少于 3 个批次）只标「观察中」，不产生建议。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any, Optional

from app.db import connection
from app.strategy import store

RETIRE_RULE = {
    "losing_weeks_in_row": 12,
    "drawdown_breach_pct": -30.0,
    "bottom_quartile_weeks": 12,
    "min_weeks": 8,
    "min_batches": 3,
}


def weekly_returns(nav: list[list[Any]]) -> dict[tuple[int, int], float]:
    """[date, nav] → {(ISO 年, 周): 该周收益}。"""
    points: list[tuple[date, float]] = []
    for item in nav or []:
        if not item or len(item) < 2 or not item[1]:
            continue
        try:
            day = date.fromisoformat(str(item[0]))
        except ValueError:
            continue
        points.append((day, float(item[1])))
    if len(points) < 2:
        return {}
    by_week: dict[tuple[int, int], tuple[date, float]] = {}
    for day, value in points:
        key = day.isocalendar()[:2]
        first = by_week.get(key)
        if first is None or day < first[0]:
            by_week[key] = (day, value)
    ordered = sorted(by_week.items(), key=lambda kv: kv[1][0])
    out: dict[tuple[int, int], float] = {}
    previous: Optional[float] = None
    for key, (_day, value) in ordered:
        if previous:
            out[key] = value / previous - 1
        previous = value
    return out


def benchmark_weekly(start: date, end: date, code: str = "000300.SH") -> dict[tuple[int, int], float]:
    from app.data import store as panel

    with panel.session(read_only=True) as conn:
        rows = conn.execute(
            "SELECT trade_date, close FROM index_daily WHERE ts_code = ? "
            "AND trade_date BETWEEN ? AND ? ORDER BY trade_date",
            [code, start, end],
        ).fetchall()
    if not rows:
        return {}
    by_week: dict[tuple[int, int], tuple[date, float]] = {}
    for day, close in rows:
        key = day.isocalendar()[:2]
        first = by_week.get(key)
        if first is None or day < first[0]:
            by_week[key] = (day, float(close))
    ordered = sorted(by_week.items(), key=lambda kv: kv[1][0])
    out: dict[tuple[int, int], float] = {}
    previous: Optional[float] = None
    for key, (_day, value) in ordered:
        if previous:
            out[key] = value / previous - 1
        previous = value
    return out


def losing_streak(
    strategy_weekly: dict[tuple[int, int], float],
    bench_weekly: dict[tuple[int, int], float],
) -> tuple[int, list[tuple[int, int]]]:
    """从最近一周往前数，连续跑输基准的周数。"""
    keys = sorted(set(strategy_weekly) & set(bench_weekly))
    streak = 0
    weeks: list[tuple[int, int]] = []
    for key in reversed(keys):
        if strategy_weekly[key] < bench_weekly[key]:
            streak += 1
            weeks.append(key)
        else:
            break
    return streak, weeks


def _latest_nav(strategy_id: str) -> tuple[list[list[Any]], dict[str, Any], Optional[str], Optional[str]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT nav_json, metrics_json, start, end FROM strategy_runs "
            "WHERE strategy_id = ? AND window = '1y' ORDER BY id DESC LIMIT 1",
            (strategy_id,),
        ).fetchone()
    if not row:
        return [], {}, None, None
    return (
        json.loads(row["nav_json"]) if row["nav_json"] else [],
        json.loads(row["metrics_json"] or "{}"),
        row["start"],
        row["end"],
    )


def _batch_ranks(strategy_id: str) -> list[tuple[int, int]]:
    """[(批次内名次, 组内总数)]，旧 → 新。"""
    out: list[tuple[int, int]] = []
    with connection() as conn:
        rows = conn.execute(
            "SELECT batch_id, rank FROM strategy_runs WHERE strategy_id = ? "
            "AND window = '1y' AND batch_id IS NOT NULL AND rank IS NOT NULL ORDER BY id",
            (strategy_id,),
        ).fetchall()
        for row in rows:
            batch = conn.execute(
                "SELECT rows_json FROM preset_batches WHERE id = ?", (row["batch_id"],)
            ).fetchone()
            if not batch:
                continue
            try:
                entries = json.loads(batch["rows_json"] or "[]")
            except json.JSONDecodeError:
                continue
            total = sum(1 for item in entries if item.get("status") == "ok")
            if total:
                out.append((int(row["rank"]), total))
    return out


def evaluate(strategy: dict[str, Any]) -> dict[str, Any]:
    """对单条策略判定；返回建议（是否淘汰、原因、依据）。"""
    nav, metrics, start, end = _latest_nav(strategy["id"])
    reasons: list[str] = []
    evidence: dict[str, Any] = {"weeks": 0}

    if nav and start and end:
        strategy_weekly = weekly_returns(nav)
        bench = benchmark_weekly(date.fromisoformat(start), date.fromisoformat(end))
        streak, weeks = losing_streak(strategy_weekly, bench)
        evidence["weeks"] = len(strategy_weekly)
        evidence["losing_streak"] = streak
        if streak >= RETIRE_RULE["losing_weeks_in_row"]:
            reasons.append(f"连续 {streak} 周跑输沪深300")

    # 回撤破线只对「已经在用」的策略（champion/watch）成立；
    # candidate 回撤大只说明它不够格晋升，留在候选池即可，不用淘汰。
    drawdown = metrics.get("max_drawdown_pct")
    if (
        strategy["status"] in {"champion", "watch"}
        and drawdown is not None
        and float(drawdown) <= RETIRE_RULE["drawdown_breach_pct"]
    ):
        reasons.append(f"最大回撤 {drawdown:.1f}% 破线（阈值 {RETIRE_RULE['drawdown_breach_pct']:.0f}%）")

    ranks = _batch_ranks(strategy["id"])
    evidence["batches"] = len(ranks)
    if len(ranks) >= RETIRE_RULE["min_batches"]:
        tail = ranks[-RETIRE_RULE["bottom_quartile_weeks"]:]
        in_tail = [1 for rank, total in tail if rank > 0.75 * total]
        evidence["bottom_quartile_weeks"] = len(in_tail)
        if len(tail) >= RETIRE_RULE["bottom_quartile_weeks"] and len(in_tail) == len(tail):
            reasons.append(f"连续 {len(tail)} 个批次排在后 25%")

    weeks = evidence.get("weeks") or 0
    insufficient = weeks < RETIRE_RULE["min_weeks"] and len(ranks) < RETIRE_RULE["min_batches"]
    return {
        "id": strategy["id"],
        "name": strategy["name"],
        "status": strategy["status"],
        "source": strategy.get("source"),
        "suggest": bool(reasons),
        "reasons": reasons,
        "insufficient": insufficient,
        "evidence": evidence,
    }


def suggest() -> list[dict[str, Any]]:
    """全部活跃策略的判定结果；只有 suggest=True 的才进「建议淘汰」。"""
    items = []
    for status in ("champion", "watch", "candidate"):
        for strategy in store.list_strategies(status):
            items.append(evaluate(strategy))
    items.sort(key=lambda row: (not row["suggest"], row["status"], row["id"]))
    return items
