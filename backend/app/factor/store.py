"""Persistence for factor evaluations (SQLite)."""

from __future__ import annotations

import json
from typing import Any, Optional

from app.db import connection, now_iso

MAX_RUNS = 5

LATEST_SCHEMA = """
CREATE TABLE IF NOT EXISTS factor_latest (
    name           TEXT PRIMARY KEY,
    run_id         INTEGER,
    created_at     TEXT,
    rebalance      INTEGER,
    horizon        INTEGER,
    ic_mean        REAL,
    icir           REAL,
    t_stat         REAL,
    spread_pct     REAL,
    coverage       REAL,
    positive_ratio REAL,
    n_dates        INTEGER
)
"""


def _ensure_latest(conn) -> None:
    conn.execute(LATEST_SCHEMA)


def _write_latest(conn, result: dict[str, Any], run_id: int, created_at: str) -> None:
    """Keep a flat, cheap-to-read copy of the newest evaluation's metrics.

    The full ``factor_runs.summary_json`` contains IC series and quantiles; parsing
    it just to render the library page made ``/api/factors/library`` slow. This
    table is small and updated in the same transaction as the run.
    """
    _ensure_latest(conn)
    conn.execute("DELETE FROM factor_latest")
    config = result.get("config") or {}
    for item in result.get("factors") or []:
        name = item.get("name")
        if not name:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO factor_latest("
            "name, run_id, created_at, rebalance, horizon, ic_mean, icir, t_stat, "
            "spread_pct, coverage, positive_ratio, n_dates"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                str(name), int(run_id), created_at,
                item.get("rebalance", config.get("rebalance")),
                item.get("horizon", config.get("horizon")),
                item.get("ic_mean"), item.get("icir"), item.get("t_stat"),
                item.get("spread_pct"), item.get("coverage"),
                item.get("positive_ratio"), item.get("n_dates"),
            ),
        )


def latest_metrics() -> dict[str, dict[str, Any]]:
    with connection() as conn:
        _ensure_latest(conn)
        rows = conn.execute("SELECT * FROM factor_latest").fetchall()
    return {str(row["name"]): dict(row) for row in rows}


def refresh_latest() -> int:
    """Backfill ``factor_latest`` from the newest stored run (migration helper)."""
    with connection() as conn:
        row = conn.execute(
            "SELECT id, created_at FROM factor_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return 0
    detail = get(int(row["id"]))
    if detail is None:
        return 0
    with connection() as conn:
        _write_latest(conn, detail, int(row["id"]), str(row["created_at"]))
    return len(detail.get("factors") or [])


def _prune(conn, limit: int = MAX_RUNS) -> int:
    return conn.execute(
        "DELETE FROM factor_runs WHERE id NOT IN "
        "(SELECT id FROM factor_runs ORDER BY id DESC LIMIT ?)",
        (max(1, int(limit)),),
    ).rowcount


def prune(limit: int = MAX_RUNS) -> int:
    """Delete everything except the newest ``limit`` evaluations."""
    with connection() as conn:
        return _prune(conn, limit)


def save(result: dict[str, Any]) -> int:
    summary = {key: value for key, value in result.items() if key not in {"id", "created_at"}}
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO factor_runs(created_at, spec_json, summary_json) VALUES(?, ?, ?)",
            (
                now_iso(),
                json.dumps(result.get("config") or {}, ensure_ascii=False),
                json.dumps(summary, ensure_ascii=False),
            ),
        )
        run_id = int(cursor.lastrowid)
        _prune(conn)
        _write_latest(conn, result, run_id, now_iso())
    return run_id


def list_runs(limit: int = MAX_RUNS) -> list[dict[str, Any]]:
    capped = max(1, min(int(limit), MAX_RUNS))
    with connection() as conn:
        # Enforce the retention even for databases created before this limit.
        _prune(conn, MAX_RUNS)
        rows = conn.execute(
            "SELECT id, created_at, spec_json, summary_json FROM factor_runs "
            "ORDER BY id DESC LIMIT ?",
            (capped,),
        ).fetchall()
    output = []
    for row in rows:
        spec = json.loads(row["spec_json"] or "{}")
        summary = json.loads(row["summary_json"] or "{}")
        factors = summary.get("factors") or []
        top = factors[0] if factors else {}
        output.append(
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "spec": spec,
                "sections": summary.get("sections"),
                "evaluated_dates": summary.get("evaluated_dates"),
                "top_factor": {
                    "name": top.get("name"),
                    "label": top.get("label"),
                    "icir": top.get("icir"),
                    "ic_mean": top.get("ic_mean"),
                },
            }
        )
    return output


def get(run_id: int) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT id, created_at, spec_json, summary_json FROM factor_runs WHERE id = ?",
            (run_id,),
        ).fetchone()
    if row is None:
        return None
    summary = json.loads(row["summary_json"] or "{}")
    summary["id"] = row["id"]
    summary["created_at"] = row["created_at"]
    summary["config"] = json.loads(row["spec_json"] or "{}")
    return summary
