"""Forward outcomes for exit decisions: did selling actually help?

``paper_book_days`` knows why a position was sold but not what happened next. A
stop-loss that triggers before a rebound is a rule problem; one that avoids a
further fall is doing its job. This module backfills T+5 / T+10 prices after each
executed exit (net of nothing — it is a raw price comparison plus the benchmark),
so the evolution layer can tell the two apart instead of guessing.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Optional

from app.data import store
from app.db import connection, now_iso
from app.services import benchmark


def _reports() -> list[tuple[int, str, dict[str, Any]]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT slot, day, report FROM paper_book_days WHERE slot > 0 ORDER BY day"
        ).fetchall()
    output = []
    for row in rows:
        try:
            report = json.loads(row["report"])
        except (TypeError, ValueError):
            continue
        output.append((int(row["slot"]), str(row["day"]), report))
    return output


def backfill(limit: int = 500) -> int:
    """Insert/refresh forward returns for every executed exit with a reason."""
    days = store.get_trade_days()
    if not days:
        return 0
    index_of = {str(day): index for index, day in enumerate(days)}
    bench = benchmark.series(days[0], days[-1])
    written = 0
    for _slot, report_day, report in _reports():
        policy_id = report.get("policy_id")
        if not policy_id:
            continue
        for fill in report.get("fills") or []:
            reason = str(fill.get("reason") or "")
            if fill.get("status") != "已成交" or not reason:
                continue
            symbol, price = fill.get("symbol"), fill.get("price")
            index = index_of.get(report_day)
            if not symbol or price is None or index is None:
                continue
            values: dict[str, Optional[float]] = {}
            for horizon in (5, 10):
                target_index = index + horizon
                if target_index >= len(days):
                    values[f"fwd{horizon}_pct"] = None
                    values[f"bench_fwd{horizon}_pct"] = None
                    continue
                target_day = days[target_index]
                bars = store.get_daily(symbol, start=target_day, end=target_day, limit=1)
                close = float(bars[-1]["close"]) if bars else None
                values[f"fwd{horizon}_pct"] = (
                    round((close / float(price) - 1) * 100, 4) if close else None
                )
                start_bench = bench.get(date.fromisoformat(report_day))
                end_bench = bench.get(target_day)
                values[f"bench_fwd{horizon}_pct"] = (
                    round((end_bench / start_bench - 1) * 100, 4)
                    if start_bench and end_bench
                    else None
                )
            with connection() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO paper_exit_outcomes(policy_id, symbol, exit_day, "
                    "reason, exit_price, fwd5_pct, fwd10_pct, bench_fwd5_pct, bench_fwd10_pct, "
                    "updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (int(policy_id), symbol, report_day, reason, float(price),
                     values.get("fwd5_pct"), values.get("fwd10_pct"),
                     values.get("bench_fwd5_pct"), values.get("bench_fwd10_pct"),
                     now_iso()),
                )
            written += 1
            if written >= limit:
                return written
    return written
