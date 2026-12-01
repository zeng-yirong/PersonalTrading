"""预设选股策略 = 策略库里**近一年收益最高的 10 条**（2026-12-02 起）。

以前预设是「模板 + 观察 + 正式」的合集，包含了大量示例和刚入库的候选；现在改成按
实际成绩取前 10，且只从**活跃**策略里选（champion / watch / candidate），过时或
淘汰的不进预设。

排序口径：`total_return_pct`（近一年区间收益）降序，同分看超额。用户要的是"收益最高"，
不是"超额最高"——所以这里不按 excess 排，避免挑出一堆低 beta 的"相对好看"。
"""

from __future__ import annotations

import json
from typing import Any, Optional

from app.db import connection

LIMIT = 10
ACTIVE = ("champion", "watch", "candidate")


def _rows() -> list[dict[str, Any]]:
    with connection() as conn:
        cursor = conn.execute(
            """
            SELECT s.id, s.name, s.status, s.horizon, s.source, s.notes,
                   r.metrics_json, r.rank, r.start, r.end
            FROM strategies s
            JOIN strategy_runs r ON r.id = (
                SELECT MAX(id) FROM strategy_runs
                WHERE strategy_id = s.id AND window = '1y'
            )
            WHERE s.status IN ('champion', 'watch', 'candidate')
            """
        )
        out = []
        for row in cursor.fetchall():
            metrics = json.loads(row["metrics_json"] or "{}")
            out.append(
                {
                    "id": row["id"],
                    "label": row["name"],
                    "text": row["notes"] or "",
                    "status": row["status"],
                    "horizon": row["horizon"] or "long",
                    "source": row["source"],
                    "total_return_pct": metrics.get("total_return_pct"),
                    "excess_cagr_pct": metrics.get("excess_cagr_pct"),
                    "max_drawdown_pct": metrics.get("max_drawdown_pct"),
                    "trades": metrics.get("trades"),
                    "gate_passed": (metrics.get("gate") or {}).get("passed"),
                    "start": row["start"],
                    "end": row["end"],
                    "rank": row["rank"],
                }
            )
    return out


def top(limit: int = LIMIT) -> list[dict[str, Any]]:
    rows = [row for row in _rows() if row["total_return_pct"] is not None]
    rows.sort(
        key=lambda row: (
            -(row["total_return_pct"] or -999),
            -(row["excess_cagr_pct"] or -999),
        )
    )
    return rows[:limit]


def fallback() -> list[dict[str, Any]]:
    """成绩不够 10 条时的兜底：模板 + 观察（保证选股页不会空着）。"""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, name, notes FROM strategies WHERE status IN ('template', 'watch') "
            "ORDER BY CASE status WHEN 'watch' THEN 0 ELSE 1 END, name LIMIT 10"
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
    source = "top_return"
    if len(picks) < limit:
        picks = picks + [
            item for item in fallback() if item["id"] not in {p["id"] for p in picks}
        ][: limit - len(picks)]
        source = "top_return+fallback"
    return {
        "presets": picks,
        "source": source,
        "limit": limit,
    }
