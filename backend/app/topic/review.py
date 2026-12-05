"""Topic-level T+5/T+20 review.

A topic report has no single stock, so the benchmark (沪深300) is the yardstick:
看多 needs the index up, 看空 needs it down, and a move under 1% is neutral.
The result is stored separately from `agent_reviews`; `memory.for_topic()` joins
it so a historical theme report can carry "后来怎样", not just its verdict.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from app.data import store
from app.db import connection, now_iso
from app.paper.review import _benchmark_on

HORIZONS = (5, 20)
NEUTRAL_BAND = 1.0

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS topic_reviews (
        report_id INTEGER PRIMARY KEY,
        entry_date TEXT NOT NULL,
        d5_date TEXT,
        d5_return REAL,
        d20_date TEXT,
        d20_return REAL,
        outcome TEXT,
        updated_at TEXT NOT NULL
    )""",
)


def ensure_schema() -> None:
    with connection() as conn:
        for statement in _SCHEMA:
            conn.execute(statement)


def _judge(verdict: str, ret: Optional[float]) -> str:
    if ret is None:
        return "待验证"
    if abs(ret) < NEUTRAL_BAND:
        return "中性区间"
    text = str(verdict or "")
    if "看空" in text:
        return "正确" if ret < 0 else "错误"
    if "看多" in text:
        return "正确" if ret > 0 else "错误"
    if "中性" in text:
        return "正确"
    return "未定"


def refresh(limit: int = 200) -> dict[str, Any]:
    ensure_schema()
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, topic, title, verdict, as_of FROM topic_reports "
            "WHERE as_of IS NOT NULL ORDER BY id DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()

    days = store.get_trade_days()
    index_of = {day: index for index, day in enumerate(days)}
    written = pending = 0
    with connection() as conn:
        for row in rows:
            try:
                entry_date = date.fromisoformat(str(row["as_of"]))
            except ValueError:
                continue
            base_index = index_of.get(entry_date)
            entry_price = _benchmark_on(entry_date) if base_index is not None else None
            if base_index is None or entry_price is None:
                continue
            values: dict[str, Any] = {}
            for horizon in HORIZONS:
                target_index = base_index + horizon
                if target_index >= len(days):
                    values[f"d{horizon}_date"] = None
                    values[f"d{horizon}_return"] = None
                    continue
                target_day = days[target_index]
                target_price = _benchmark_on(target_day)
                values[f"d{horizon}_date"] = target_day.isoformat()
                values[f"d{horizon}_return"] = (
                    round((target_price / entry_price - 1) * 100, 4)
                    if target_price
                    else None
                )
            outcome = _judge(str(row["verdict"] or ""), values.get("d20_return"))
            if values.get("d20_return") is None:
                pending += 1
            conn.execute(
                "INSERT INTO topic_reviews(report_id, entry_date, d5_date, d5_return, "
                "d20_date, d20_return, outcome, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(report_id) DO UPDATE SET entry_date=excluded.entry_date, "
                "d5_date=excluded.d5_date, d5_return=excluded.d5_return, "
                "d20_date=excluded.d20_date, d20_return=excluded.d20_return, "
                "outcome=excluded.outcome, updated_at=excluded.updated_at",
                (
                    int(row["id"]),
                    entry_date.isoformat(),
                    values.get("d5_date"),
                    values.get("d5_return"),
                    values.get("d20_date"),
                    values.get("d20_return"),
                    outcome,
                    now_iso(),
                ),
            )
            written += 1
    return {"reports": len(rows), "written": written, "pending": pending}


def status() -> dict[str, Any]:
    ensure_schema()
    with connection() as conn:
        rows = conn.execute(
            "SELECT outcome, d20_return FROM topic_reviews"
        ).fetchall()
    judged = sum(1 for row in rows if row["d20_return"] is not None)
    return {
        "reviews": len(rows),
        "judged": judged,
        "pending": len(rows) - judged,
        "correct": sum(1 for row in rows if (row["outcome"] or "").endswith("正确")),
        "wrong": sum(1 for row in rows if (row["outcome"] or "").endswith("错误")),
    }
