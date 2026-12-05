"""相关性去重：同一份风险不要当成多个独立证据。

B 来源一次就生成了 5 条「量价相关」组合（+15%、回撤 −5%，几乎一样）——它们不是
5 个策略，是一个信号换了 5 组阈值。观察期结束时如果把这 5 条都算作「5 次通过」，
就是在骗自己。

规则：
* 日收益相关 ≥ 阈值（默认 0.8）视为同一族；
* 每族只留**回测效果最好**的一条（近一年超额最高，同分再看状态与 id）；
* 其余转 ``paused``（不是淘汰——淘汰默认关闭，且这些条件本身没错，只是重复）。
"""

from __future__ import annotations

import json
import statistics
from typing import Any, Optional

from app.db import connection
from app.strategy import store

DEFAULT_THRESHOLD = 0.8
MIN_OVERLAP = 20          # 重叠交易日少于这个数就不下相关性结论


def returns_of(nav: list[list[Any]]) -> dict[str, float]:
    """把 [date, nav] 序列转成 {date: 日收益}。"""
    out: dict[str, float] = {}
    previous: Optional[float] = None
    for item in nav or []:
        if not item or len(item) < 2 or not item[1]:
            continue
        value = float(item[1])
        if previous:
            out[str(item[0])] = value / previous - 1
        previous = value
    return out


def correlation(
    a: dict[str, float], b: dict[str, float], min_overlap: int = MIN_OVERLAP,
) -> Optional[float]:
    common = sorted(set(a) & set(b))
    if len(common) < min_overlap:
        return None
    xs = [a[day] for day in common]
    ys = [b[day] for day in common]
    mean_x, mean_y = statistics.fmean(xs), statistics.fmean(ys)
    cov = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    var_x = sum((x - mean_x) ** 2 for x in xs)
    var_y = sum((y - mean_y) ** 2 for y in ys)
    if var_x <= 0 or var_y <= 0:
        return None
    return cov / (var_x ** 0.5 * var_y ** 0.5)


def _active() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for status in ("champion", "watch", "candidate"):
        rows.extend(store.list_strategies(status))
    return rows


def _latest_nav(strategy_id: str) -> tuple[list[list[Any]], Optional[float]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT nav_json, metrics_json FROM strategy_runs "
            "WHERE strategy_id = ? AND window = '1y' ORDER BY id DESC LIMIT 1",
            (strategy_id,),
        ).fetchone()
    if not row:
        return [], None
    nav = json.loads(row["nav_json"]) if row["nav_json"] else []
    metrics = json.loads(row["metrics_json"] or "{}")
    return nav, metrics.get("excess_cagr_pct")


RANK = {"champion": 0, "watch": 1, "candidate": 2}


def plan(threshold: float = DEFAULT_THRESHOLD) -> list[dict[str, Any]]:
    """返回每族的选择结果；没有 nav 的策略会被跳过并说明。"""
    items = []
    for strategy in _active():
        nav, excess = _latest_nav(strategy["id"])
        if not nav:
            continue
        items.append(
            {
                "id": strategy["id"],
                "name": strategy["name"],
                "status": strategy["status"],
                "source": strategy.get("source"),
                "excess": excess,
                "returns": returns_of(nav),
            }
        )

    groups: list[list[dict[str, Any]]] = []
    for item in items:
        placed = False
        for group in groups:
            value = correlation(group[0]["returns"], item["returns"])
            if value is not None and value >= threshold:
                group.append(item)
                placed = True
                break
        if not placed:
            groups.append([item])

    decisions = []
    for group in groups:
        if len(group) == 1:
            continue
        group.sort(key=lambda row: (-(row["excess"] if row["excess"] is not None else -999),
                                    RANK.get(row["status"], 9), row["id"]))
        keeper = group[0]
        pairs = []
        for other in group[1:]:
            pairs.append(
                {
                    "id": other["id"],
                    "name": other["name"],
                    "correlation": round(correlation(keeper["returns"], other["returns"]) or 0, 3),
                }
            )
        decisions.append(
            {
                "keep": {"id": keeper["id"], "name": keeper["name"], "excess": keeper["excess"]},
                "drop": pairs,
                "size": len(group),
            }
        )
    return decisions


def apply(decisions: list[dict[str, Any]], reason_prefix: str = "相关性去重") -> int:
    changed = 0
    for decision in decisions:
        keeper = decision["keep"]["id"]
        for item in decision["drop"]:
            try:
                store.set_status(
                    item["id"],
                    "paused",
                    f"{reason_prefix}：与 {keeper} 日收益相关 {item['correlation']}，"
                    "视为同一族，保留一条避免重复计数",
                )
                changed += 1
            except store.StrategyError:
                continue
    return changed
