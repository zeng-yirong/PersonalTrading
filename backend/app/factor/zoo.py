"""Factor zoo persistence and lifecycle.

SQLite holds metadata/decisions; the wide daily values live in DuckDB. Every
status change is an event with a reason and a metric snapshot, so an automated
promotion can still be reviewed after the fact.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from app.db import connection, now_iso

STATUSES = ("candidate", "validated", "watch", "champion", "paused", "retired", "rejected")

SCHEMA = """
CREATE TABLE IF NOT EXISTS factor_zoo (
    name             TEXT PRIMARY KEY,
    label            TEXT NOT NULL,
    category         TEXT NOT NULL,
    direction        INTEGER NOT NULL,
    formula_json     TEXT NOT NULL,
    formula_text     TEXT NOT NULL,
    complexity       INTEGER NOT NULL,
    source           TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'candidate',
    provenance_json  TEXT,
    data_fingerprint TEXT,
    note             TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    promoted_at      TEXT,
    retired_at       TEXT
);

CREATE TABLE IF NOT EXISTS factor_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    factor_name  TEXT NOT NULL,
    from_status  TEXT,
    to_status    TEXT NOT NULL,
    reason       TEXT NOT NULL,
    metrics_json TEXT,
    actor        TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS factor_metrics (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    factor_name    TEXT NOT NULL,
    run_id         INTEGER,
    window         TEXT NOT NULL,
    rebalance      INTEGER,
    horizon        INTEGER,
    ic_mean        REAL,
    ic_std         REAL,
    icir           REAL,
    t_nw           REAL,
    positive_ratio REAL,
    monotonicity   REAL,
    spread_pct     REAL,
    turnover        REAL,
    coverage        REAL,
    residual_icir   REAL,
    metrics_json    TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mining_jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    batch        TEXT NOT NULL,
    source       TEXT NOT NULL,
    budget       INTEGER NOT NULL,
    seed         INTEGER,
    status       TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    stats_json   TEXT,
    payload_json TEXT,
    worker       TEXT,
    heartbeat_at TEXT,
    attempts     INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    trigger      TEXT,
    schedule_key TEXT
);

CREATE TABLE IF NOT EXISTS worker_heartbeat (
    worker     TEXT PRIMARY KEY,
    last_seen  TEXT NOT NULL,
    note       TEXT
);

CREATE TABLE IF NOT EXISTS auto_mine_config (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_usage (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at        TEXT NOT NULL,
    model             TEXT,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    candidates        INTEGER NOT NULL DEFAULT 0,
    source            TEXT
);

CREATE TABLE IF NOT EXISTS mining_candidates (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id       INTEGER NOT NULL,
    formula_hash TEXT NOT NULL,
    formula_json TEXT NOT NULL,
    formula_text TEXT NOT NULL,
    stage        TEXT NOT NULL,
    metrics_json TEXT,
    status       TEXT NOT NULL,
    parent_hash  TEXT,
    generation   INTEGER,
    created_at   TEXT NOT NULL,
    UNIQUE(job_id, formula_hash)
);

CREATE TABLE IF NOT EXISTS factor_portfolios (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    factor_name  TEXT NOT NULL,
    rebalance    INTEGER NOT NULL,
    top_n        INTEGER NOT NULL,
    start_date   TEXT,
    end_date     TEXT,
    metrics_json TEXT NOT NULL,
    equity_json  TEXT,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS factor_watch (
    factor_name  TEXT PRIMARY KEY,
    start_date   TEXT NOT NULL,
    rebalance    INTEGER NOT NULL,
    top_n        INTEGER NOT NULL,
    status       TEXT NOT NULL,
    last_return  REAL,
    last_date    TEXT,
    detail_json  TEXT,
    started_at   TEXT,
    review_count INTEGER NOT NULL DEFAULT 0,
    forward_excess REAL,
    forward_periods INTEGER,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_runs (
    job         TEXT NOT NULL,
    run_key     TEXT NOT NULL,
    status      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    detail      TEXT,
    PRIMARY KEY (job, run_key)
);

CREATE INDEX IF NOT EXISTS idx_factor_metrics_name
    ON factor_metrics(factor_name, window, created_at);
CREATE INDEX IF NOT EXISTS idx_factor_events_name
    ON factor_events(factor_name, created_at);
CREATE INDEX IF NOT EXISTS idx_mining_candidates_job
    ON mining_candidates(job_id, status);
"""


def init_schema() -> None:
    with connection() as conn:
        conn.executescript(SCHEMA)
        # Existing workspaces predate the queue columns; CREATE TABLE IF NOT
        # EXISTS never alters an existing table.
        zoo_columns = {
            row[1] for row in conn.execute("PRAGMA table_info('factor_zoo')")
        }
        if "note" not in zoo_columns:
            conn.execute("ALTER TABLE factor_zoo ADD COLUMN note TEXT")
        watch_columns = {
            row[1] for row in conn.execute("PRAGMA table_info('factor_watch')")
        }
        for name, kind in (
            ("started_at", "TEXT"),
            ("review_count", "INTEGER NOT NULL DEFAULT 0"),
            ("forward_excess", "REAL"),
            ("forward_periods", "INTEGER"),
        ):
            if name not in watch_columns:
                conn.execute(f"ALTER TABLE factor_watch ADD COLUMN {name} {kind}")
        columns = {row[1] for row in conn.execute("PRAGMA table_info('mining_jobs')")}
        for name, kind in (
            ("payload_json", "TEXT"),
            ("worker", "TEXT"),
            ("heartbeat_at", "TEXT"),
            ("attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("error", "TEXT"),
            ("trigger", "TEXT"),
            ("schedule_key", "TEXT"),
        ):
            if name not in columns:
                conn.execute(f"ALTER TABLE mining_jobs ADD COLUMN {name} {kind}")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_mining_jobs_schedule "
            "ON mining_jobs(schedule_key) WHERE schedule_key IS NOT NULL"
        )


def _json(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


def upsert(
    name: str,
    label: str,
    category: str,
    direction: int,
    formula_json: str,
    formula_text: str,
    complexity: int,
    source: str,
    *,
    status: str = "candidate",
    provenance: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    stamp = now_iso()
    with connection() as conn:
        conn.execute(
            """
            INSERT INTO factor_zoo(
                name, label, category, direction, formula_json, formula_text,
                complexity, source, status, provenance_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                label = excluded.label,
                category = excluded.category,
                direction = excluded.direction,
                formula_json = excluded.formula_json,
                formula_text = excluded.formula_text,
                complexity = excluded.complexity,
                source = excluded.source,
                provenance_json = excluded.provenance_json,
                updated_at = excluded.updated_at
            """,
            (name, label, category, int(direction), formula_json, formula_text,
             int(complexity), source, status, _json(provenance), stamp, stamp),
        )
    return get(name) or {}


def get(name: str) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute("SELECT * FROM factor_zoo WHERE name = ?", (name,)).fetchone()
    return dict(row) if row else None


def list_factors(status: Optional[str] = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM factor_zoo"
    params: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY updated_at DESC, name"
    with connection() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def event(
    name: str,
    from_status: Optional[str],
    to_status: str,
    reason: str,
    metrics: Optional[dict[str, Any]] = None,
    actor: str = "auto:mining",
) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO factor_events(factor_name, from_status, to_status, reason, "
            "metrics_json, actor, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (name, from_status, to_status, reason, _json(metrics), actor, now_iso()),
        )


def set_category(name: str, category: str) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE factor_zoo SET category = ? WHERE name = ?",
            (str(category), str(name)),
        )


def set_note(name: str, note: str) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE factor_zoo SET note = ?, updated_at = ? WHERE name = ?",
            (str(note), now_iso(), str(name)),
        )


def set_status(
    name: str,
    status: str,
    reason: str,
    *,
    metrics: Optional[dict[str, Any]] = None,
    actor: str = "auto",
) -> bool:
    if status not in STATUSES:
        raise ValueError(f"未知状态 {status}")
    current = get(name)
    if current is None:
        raise ValueError(f"未知因子 {name}")
    stamp = now_iso()
    with connection() as conn:
        conn.execute(
            "UPDATE factor_zoo SET status = ?, updated_at = ?, "
            "promoted_at = CASE WHEN ? IN ('watch','champion') THEN ? ELSE promoted_at END, "
            "retired_at = CASE WHEN ? = 'retired' THEN ? ELSE retired_at END "
            "WHERE name = ?",
            (status, stamp, status, stamp, status, stamp, name),
        )
    event(name, current["status"], status, reason, metrics, actor)
    return True


def save_metrics(
    name: str,
    window: str,
    metrics: dict[str, Any],
    *,
    rebalance: Optional[int] = None,
    horizon: Optional[int] = None,
) -> None:
    with connection() as conn:
        conn.execute(
            """
            INSERT INTO factor_metrics(
                factor_name, window, rebalance, horizon, ic_mean, ic_std, icir,
                t_nw, positive_ratio, monotonicity, spread_pct, turnover, coverage,
                residual_icir, metrics_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                name, window, rebalance, horizon,
                metrics.get("ic_mean"), metrics.get("ic_std"), metrics.get("icir"),
                metrics.get("t_nw"), metrics.get("positive_ratio"),
                metrics.get("monotonicity"), metrics.get("spread_pct"),
                metrics.get("turnover"), metrics.get("coverage"),
                metrics.get("residual_icir"), _json(metrics), now_iso(),
            ),
        )


def metrics(name: str, window: Optional[str] = None, limit: int = 20) -> list[dict[str, Any]]:
    sql = "SELECT * FROM factor_metrics WHERE factor_name = ?"
    params: list[Any] = [name]
    if window:
        sql += " AND window = ?"
        params.append(window)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit))
    with connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        item["metrics"] = json.loads(item.pop("metrics_json") or "{}")
        output.append(item)
    return output


def events(name: str, limit: int = 50) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM factor_events WHERE factor_name = ? ORDER BY id DESC LIMIT ?",
            (name, int(limit)),
        ).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        item["metrics"] = json.loads(item.pop("metrics_json") or "{}")
        output.append(item)
    return output


def promotions_since(since_iso: str) -> list[dict[str, Any]]:
    """Validated transitions since an ISO timestamp, with the factor category."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT e.factor_name, e.created_at, COALESCE(z.category, '') AS category "
            "FROM factor_events e LEFT JOIN factor_zoo z ON z.name = e.factor_name "
            "WHERE e.to_status = 'validated' AND e.created_at >= ? "
            "ORDER BY e.id",
            (since_iso,),
        ).fetchall()
    return [dict(row) for row in rows]


def create_job(batch: str, source: str, budget: int, seed: Optional[int]) -> int:
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO mining_jobs(batch, source, budget, seed, status, started_at) "
            "VALUES (?, ?, ?, ?, 'running', ?)",
            (batch, source, int(budget), seed, now_iso()),
        )
        return int(cursor.lastrowid)


def enqueue_job(
    batch: str,
    source: str,
    budget: int,
    seed: Optional[int],
    payload: dict[str, Any],
    *,
    trigger: str = "manual",
    schedule_key: Optional[str] = None,
) -> int:
    """Insert a queued job. The API never runs the batch itself."""
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO mining_jobs(batch, source, budget, seed, status, started_at, "
            "payload_json, attempts, trigger, schedule_key) "
            "VALUES (?, ?, ?, ?, 'queued', ?, ?, 0, ?, ?)",
            (batch, source, int(budget), seed, now_iso(),
             json.dumps(payload, ensure_ascii=False, default=str),
             trigger, schedule_key),
        )
        return int(cursor.lastrowid)


def record_ai_usage(
    *,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    candidates: int,
    source: str = "mining",
) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO ai_usage(created_at, model, prompt_tokens, completion_tokens, "
            "candidates, source) VALUES (?, ?, ?, ?, ?, ?)",
            (now_iso(), model, int(prompt_tokens), int(completion_tokens),
             int(candidates), source),
        )


def ai_usage_since(since_iso: str) -> dict[str, int]:
    with connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(prompt_tokens),0) AS prompt_tokens, "
            "COALESCE(SUM(completion_tokens),0) AS completion_tokens, "
            "COALESCE(SUM(candidates),0) AS candidates, COUNT(*) AS calls "
            "FROM ai_usage WHERE created_at >= ?",
            (since_iso,),
        ).fetchone()
    return {key: int(row[key] or 0) for key in row.keys()}


def config_get(key: str, default: str = "") -> str:
    with connection() as conn:
        row = conn.execute(
            "SELECT value FROM auto_mine_config WHERE key = ?", (key,)
        ).fetchone()
    return str(row["value"]) if row is not None else default


def config_set(key: str, value: str) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO auto_mine_config(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )


def job_by_schedule(schedule_key: str) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT id, status FROM mining_jobs WHERE schedule_key = ?",
            (schedule_key,),
        ).fetchone()
    return dict(row) if row is not None else None


def queue_counts() -> dict[str, int]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM mining_jobs "
            "WHERE status IN ('queued', 'running') GROUP BY status"
        ).fetchall()
    counts = {str(row["status"]): int(row["n"]) for row in rows}
    return {
        "queued": counts.get("queued", 0),
        "running": counts.get("running", 0),
        "pending": sum(counts.values()),
    }


def touch_worker(worker: str, note: str = "") -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO worker_heartbeat(worker, last_seen, note) VALUES (?, ?, ?) "
            "ON CONFLICT(worker) DO UPDATE SET last_seen = excluded.last_seen, "
            "note = excluded.note",
            (worker, now_iso(), note),
        )


def worker_status(max_age_seconds: int = 120) -> dict[str, Any]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT worker, last_seen, note FROM worker_heartbeat "
            "ORDER BY last_seen DESC"
        ).fetchall()
    cutoff = datetime.now(timezone.utc).astimezone() - timedelta(
        seconds=max(1, int(max_age_seconds))
    )
    workers = []
    for row in rows:
        try:
            seen = datetime.fromisoformat(str(row["last_seen"]))
        except ValueError:
            continue
        alive = seen >= cutoff
        workers.append({
            "worker": row["worker"],
            "last_seen": row["last_seen"],
            "alive": alive,
            "note": row["note"],
        })
    return {"alive": any(item["alive"] for item in workers), "workers": workers}


def get_job(job_id: int) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute("SELECT * FROM mining_jobs WHERE id = ?", (int(job_id),)).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["stats"] = json.loads(item.pop("stats_json") or "{}")
    item["payload"] = json.loads(item.pop("payload_json") or "{}")
    return item


def claim_job(worker: str) -> Optional[dict[str, Any]]:
    """Atomically claim the oldest queued job (one worker per job)."""
    stamp = now_iso()
    job_id: Optional[int] = None
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id FROM mining_jobs WHERE status = 'queued' ORDER BY id LIMIT 1"
        ).fetchone()
        if row is not None:
            candidate = int(row["id"])
            changed = conn.execute(
                "UPDATE mining_jobs SET status = 'running', worker = ?, started_at = ?, "
                "heartbeat_at = ?, attempts = attempts + 1, error = NULL "
                "WHERE id = ? AND status = 'queued'",
                (worker, stamp, stamp, candidate),
            ).rowcount
            if changed:
                job_id = candidate
    return get_job(job_id) if job_id is not None else None


def heartbeat_job(job_id: int, worker: str) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE mining_jobs SET heartbeat_at = ? "
            "WHERE id = ? AND status = 'running' AND worker = ?",
            (now_iso(), int(job_id), worker),
        )


def requeue_stale(max_age_seconds: int = 3600) -> int:
    """Put abandoned running jobs back on the queue (worker crash/restart)."""
    cutoff = (
        datetime.now(timezone.utc).astimezone()
        - timedelta(seconds=max(1, int(max_age_seconds)))
    ).isoformat(timespec="seconds")
    with connection() as conn:
        rows = conn.execute(
            "SELECT id FROM mining_jobs WHERE status = 'running' "
            "AND (heartbeat_at IS NULL OR heartbeat_at < ?)",
            (cutoff,),
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE mining_jobs SET status = 'queued', worker = NULL, "
                "heartbeat_at = NULL, started_at = ? WHERE id = ?",
                (now_iso(), int(row["id"])),
            )
        return len(rows)


def list_jobs(limit: int = 20) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, batch, source, budget, status, worker, attempts, "
            "started_at, finished_at, error, trigger, schedule_key "
            "FROM mining_jobs ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [dict(row) for row in rows]


def finish_job(
    job_id: int,
    status: str,
    stats: dict[str, Any],
    error: Optional[str] = None,
) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE mining_jobs SET status = ?, finished_at = ?, stats_json = ?, "
            "error = ?, worker = NULL, heartbeat_at = NULL WHERE id = ?",
            (status, now_iso(), _json(stats), error, int(job_id)),
        )


def add_candidate(
    job_id: int,
    formula_hash: str,
    formula_json: str,
    formula_text: str,
    stage: str,
    metrics: Optional[dict[str, Any]],
    status: str,
    *,
    parent_hash: Optional[str] = None,
    generation: Optional[int] = None,
) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO mining_candidates("
            "job_id, formula_hash, formula_json, formula_text, stage, metrics_json, "
            "status, parent_hash, generation, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (int(job_id), formula_hash, formula_json, formula_text, stage,
             _json(metrics), status, parent_hash, generation, now_iso()),
        )


def candidates(job_id: int, status: Optional[str] = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM mining_candidates WHERE job_id = ?"
    params: list[Any] = [int(job_id)]
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY id"
    with connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        item["metrics"] = json.loads(item.pop("metrics_json") or "{}")
        output.append(item)
    return output


def qualified_pool(limit: int = 100) -> list[dict[str, Any]]:
    """Latest qualified candidate per formula, excluding formulas already in zoo."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT c.*, j.source AS job_source, j.batch AS job_batch, "
            "j.payload_json FROM mining_candidates c "
            "JOIN mining_jobs j ON j.id = c.job_id "
            "WHERE c.status = 'qualified' AND c.id IN ("
            "  SELECT MAX(id) FROM mining_candidates WHERE status = 'qualified' "
            "  GROUP BY formula_hash"
            ") ORDER BY c.created_at DESC, c.id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        if get(item["formula_hash"]) is not None:
            continue
        item["metrics"] = json.loads(item.pop("metrics_json") or "{}")
        try:
            item["payload"] = json.loads(item.pop("payload_json") or "{}")
        except (TypeError, ValueError):
            item["payload"] = {}
        item.pop("formula_json", None)
        output.append(item)
    return output


def candidate_by_hash(formula_hash: str) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT c.*, j.source AS job_source, j.batch AS job_batch, "
            "j.payload_json FROM mining_candidates c "
            "JOIN mining_jobs j ON j.id = c.job_id "
            "WHERE c.formula_hash = ? AND c.status = 'qualified' "
            "ORDER BY c.id DESC LIMIT 1",
            (str(formula_hash),),
        ).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["metrics"] = json.loads(item.pop("metrics_json") or "{}")
    try:
        item["payload"] = json.loads(item.pop("payload_json") or "{}")
    except (TypeError, ValueError):
        item["payload"] = {}
    return item


def mark_candidate(candidate_id: int, status: str, stage: str = "promoted") -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE mining_candidates SET status = ?, stage = ? WHERE id = ?",
            (status, stage, int(candidate_id)),
        )


def summary() -> dict[str, int]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) FROM factor_zoo GROUP BY status"
        ).fetchall()
    counts = {status: 0 for status in STATUSES}
    counts.update({row[0]: int(row[1]) for row in rows})
    return counts
