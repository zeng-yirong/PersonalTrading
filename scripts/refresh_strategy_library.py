"""Refresh 1y/2y library grades and the eligible preset leaderboard together.

Run from the repo root. Dry run by default; --publish appends a new batch.
The expensive dated inputs (including historical PE percentiles) are shared,
not the holdings, cash balances, or per-strategy schedules.
"""
import argparse
import json
from datetime import timedelta
from pathlib import Path

from calibrate_market_budget import budget, panel, run_window, store
from app.db import connection, init_db, now_iso
from app.screener import ranking
from app.strategy import horizon, stability


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.publish:
        init_db()
    lib = store.list_strategies()
    lookup = {s["id"]: s for s in lib}
    if not lookup:
        raise ValueError("Empty strategy library")
    budgets = budget.DEFAULT_MARKET_BUDGET
    profiles = {budgets: budget.VERSION_WEIGHTS[budgets]}
    eligible = {s["id"] for s in store.list_testable()}
    windows = {}
    with panel.session(read_only=True) as conn:
        conn.execute("SET threads=4")
        conn.execute("SET enable_progress_bar=false")
        first, end = conn.execute("SELECT min(trade_date), max(trade_date) FROM daily").fetchone()
        for key, span in ranking.WINDOWS.items():
            start = end - timedelta(days=span)
            if first > start:
                raise ValueError(f"Insufficient panel history for {key}")
            w = run_window(conn, lib, start, end, profiles,
                           metric_keys=None, caps=budget.CAPS[budgets],
                           series_keys=(budgets,))
            endpoints = conn.execute(
                "SELECT count(DISTINCT trade_date) FROM index_daily WHERE ts_code='000300.SH' "
                "AND trade_date IN (?,?) AND close>0", [w["start"], w["end"]]
            ).fetchone()[0] == 2
            if not endpoints or w["coverage"][budgets].get("unavailable", 0):
                raise ValueError(f"Incomplete benchmark or budget coverage in {key}: {w['coverage']}")
            windows[key] = {
                r["id"]: {
                    "metrics": dict(
                        **ranking._metrics_of({"metrics": r["metrics"][budgets],
                                               "spec": {"budget_mode": budgets}}),
                        benchmark_endpoints=endpoints, start=start.isoformat(),
                        end=end.isoformat(), params=r["params"], horizon=r["horizon"],
                    ),
                    "nav": [
                        (item["trade_date"], item["nav"])
                        for item in (r.get("series", {}).get(budgets) or {}).get("nav") or []
                    ],
                    "periods": (r.get("series", {}).get(budgets) or {}).get("periods") or [],
                }
                for r in w["rows"]
            }
            if windows[key].keys() != lookup.keys():
                raise ValueError(f"Incomplete library coverage in {key}")
    rows = []
    for sid, s in lookup.items():
        one = windows["1y"][sid]
        two = windows["2y"][sid]
        metrics = one["metrics"]
        rows.append(dict(
            id=sid, label=s["name"], query=s["query"], status="ok", error="",
            **metrics, gate=horizon.gate_check(s["horizon"], metrics),
            year2=two["metrics"],
            _nav=one["nav"], _periods=one["periods"],
            _year2_nav=two["nav"], _year2_periods=two["periods"],
        ))
    ranking.rank_rows(rows)
    presets = [dict(r) for r in rows if r["id"] in eligible]
    ranking.rank_rows(presets)
    batch = dict(created_at=now_iso(), as_of=end.isoformat(), start=rows[0]["start"],
                 end=end.isoformat(), rebalance=20, top_n=10, grouped=True, rows=presets)
    if args.publish:
        # Do not publish stale metrics if the strategy library changed mid-run.
        if lib != store.list_strategies() or eligible != {s["id"] for s in store.list_testable()}:
            raise ValueError("Strategy definitions/statuses changed during replay; rerun")
        with connection() as db:
            batch["id"] = ranking.save(batch, conn=db)
            ranking._persist_runs({**batch, "rows": rows}, conn=db)
        print(f"Published phase grades: {stability.rebuild()}", flush=True)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(dict(batch=batch, library=rows),
                                          ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{end}: {budgets}, {len(rows)} strategies × 2 windows; "
          f"{len(presets)} presets; batch={batch.get('id', 'dry-run')}", flush=True)


if __name__ == "__main__":
    main()
