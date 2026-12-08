"""P3: score read-only advice against what happened.

There is no "accepted" flag — advice is scored as if executed, at the close of
T+1 / T+5, with a neutral band so a flat market does not count as a win or loss.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Optional

from app.data import store
from app.db import connection, now_iso
from app.paper.advice import profiles

NEUTRAL_BAND = 1.0


def _closes(symbol: str, day: date) -> Optional[float]:
    bars = store.get_daily(symbol, start=day, end=day, limit=1)
    return float(bars[-1]["close"]) if bars else None


def _benchmark(*, strict: bool = False) -> dict[date, float]:
    try:
        with store.session(read_only=True) as conn:
            rows = conn.execute(
                "SELECT trade_date, close FROM index_daily WHERE ts_code = '000300.SH'"
            ).fetchall()
    except Exception:  # noqa: BLE001
        if strict:
            raise
        return {}
    return {row[0]: float(row[1]) for row in rows if row[1] is not None}


def _verdict(action: str, ret: Optional[float], stop: float) -> str:
    if ret is None:
        return "待验证"
    if abs(ret) < NEUTRAL_BAND:
        return "中性"
    if action == "加仓":
        return "正确" if ret > NEUTRAL_BAND else "错误"
    if action in {"减仓", "清仓"}:
        return "正确" if ret < -NEUTRAL_BAND else "错误"
    # 持有/观察：只要没有跌破该档位止损，就算守住了纪律。
    return "正确" if ret >= -abs(stop) else "错误"


def refresh(limit: int = 50, *, strict: bool = False) -> int:
    """Recompute T+1/T+5 outcomes for every stored advice action."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, day, advice_json, risk_level FROM manual_advice ORDER BY id"
        ).fetchall()
    if not rows:
        return 0
    try:
        days = store.get_trade_days()
    except Exception:  # noqa: BLE001 - scoring is best-effort when the panel is locked
        if strict:
            raise
        return 0
    if not days:
        return 0
    index_of = {day: index for index, day in enumerate(days)}
    bench = _benchmark(strict=True) if strict else _benchmark()
    written = 0
    for row in rows[-limit:]:
        advice = json.loads(row["advice_json"] or "{}")
        actions = advice.get("actions") or []
        if not actions:
            continue
        # Fully scored advice never needs another pass; this keeps page loads cheap.
        with connection() as conn:
            scored = {
                item["symbol"]: item["d5_return"]
                for item in conn.execute(
                    "SELECT symbol, d5_return FROM manual_advice_outcomes WHERE advice_id = ?",
                    (int(row["id"]),),
                ).fetchall()
            }
        if all(scored.get(action.get("symbol")) is not None for action in actions):
            continue
        try:
            day = date.fromisoformat(str(row["day"])[:10])
        except ValueError:
            continue
        start = index_of.get(day)
        if start is None:
            continue
        stop = float(profiles.get(row["risk_level"]).get("stop_loss_pct") or 10.0)
        for action in actions:
            symbol = action.get("symbol")
            entry = action.get("price")
            if not symbol or not entry:
                continue
            values: dict[str, Any] = {
                "d1_return": None, "d5_return": None,
                "bench_d1": None, "bench_d5": None,
            }
            for horizon, key in ((1, "d1"), (5, "d5")):
                target_index = start + horizon
                if target_index >= len(days):
                    continue
                target = days[target_index]
                try:
                    close = _closes(symbol, target)
                except Exception:  # noqa: BLE001
                    if strict:
                        raise
                    close = None
                if close is not None:
                    values[f"{key}_return"] = round((close / float(entry) - 1) * 100, 4)
                bench_entry = bench.get(day)
                bench_now = bench.get(target)
                if bench_entry and bench_now:
                    values[f"bench_{key}"] = round((bench_now / bench_entry - 1) * 100, 4)
            verdict = _verdict(str(action.get("action") or ""), values["d5_return"], stop)
            with connection() as conn:
                conn.execute(
                    "INSERT INTO manual_advice_outcomes(advice_id, symbol, action, entry_price, "
                    "d1_return, d5_return, bench_d1, bench_d5, verdict, updated_at) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(advice_id, symbol) DO UPDATE SET action = excluded.action, "
                    "entry_price = excluded.entry_price, d1_return = excluded.d1_return, "
                    "d5_return = excluded.d5_return, bench_d1 = excluded.bench_d1, "
                    "bench_d5 = excluded.bench_d5, verdict = excluded.verdict, "
                    "updated_at = excluded.updated_at",
                    (
                        int(row["id"]), symbol, str(action.get("action") or ""),
                        float(entry), values["d1_return"], values["d5_return"],
                        values["bench_d1"], values["bench_d5"], verdict, now_iso(),
                    ),
                )
            written += 1
    return written


def for_advice(advice_id: int) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM manual_advice_outcomes WHERE advice_id = ? ORDER BY symbol",
            (int(advice_id),),
        ).fetchall()
    return [
        {
            "symbol": row["symbol"], "action": row["action"],
            "entry_price": row["entry_price"],
            "d1_return": row["d1_return"], "d5_return": row["d5_return"],
            "bench_d1": row["bench_d1"], "bench_d5": row["bench_d5"],
            "verdict": row["verdict"],
        }
        for row in rows
    ]


def attach(record: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not record:
        return record
    items = for_advice(int(record["id"]))
    by_symbol = {item["symbol"]: item for item in items}
    for action in record.get("advice", {}).get("actions", []):
        action["outcome"] = by_symbol.get(action.get("symbol"))
    record["outcomes"] = items
    return record


def stats() -> dict[str, Any]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT o.*, a.risk_level FROM manual_advice_outcomes o "
            "JOIN manual_advice a ON a.id = o.advice_id"
        ).fetchall()
    judged = [row for row in rows if row["verdict"] in {"正确", "错误"}]
    correct = sum(1 for row in judged if row["verdict"] == "正确")
    by_action: dict[str, dict[str, Any]] = {}
    for row in rows:
        bucket = by_action.setdefault(
            row["action"], {"count": 0, "judged": 0, "correct": 0, "return": 0.0}
        )
        bucket["count"] += 1
        if row["verdict"] in {"正确", "错误"}:
            bucket["judged"] += 1
            if row["verdict"] == "正确":
                bucket["correct"] += 1
        if row["d5_return"] is not None:
            bucket["return"] += row["d5_return"]
    for bucket in by_action.values():
        bucket["hit_rate"] = (
            round(bucket["correct"] / bucket["judged"] * 100, 2) if bucket["judged"] else None
        )
        bucket["avg_d5"] = (
            round(bucket["return"] / bucket["count"], 4) if bucket["count"] else None
        )
        bucket.pop("return")
    returns = [row["d5_return"] for row in rows if row["d5_return"] is not None]
    return {
        "total": len(rows),
        "judged": len(judged),
        "hit_rate": round(correct / len(judged) * 100, 2) if judged else None,
        "avg_d5": round(sum(returns) / len(returns), 4) if returns else None,
        "by_action": by_action,
    }
