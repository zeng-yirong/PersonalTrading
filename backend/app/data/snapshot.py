"""Separate DuckDB snapshot for long-running factor mining.

DuckDB allows one writer process per database file. The API occasionally writes
the live market database (factor refresh, sync), while a mining batch holds a
connection for a long time. Running mining against the live file therefore makes
market panels fail with "database is locked".

The worker points at a checkpointed copy instead. The copy is refreshed after the
daily factor panel is updated, so research sees the same trading day without
contending with API reads/writes.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import duckdb

from app.config import settings


def live_path() -> Path:
    return Path(settings.market_db_path)


def snapshot_path() -> Path:
    live = live_path()
    return live.with_name(f"{live.stem}_research{live.suffix or '.duckdb'}")


def _checkpoint(live: Path) -> None:
    last: Exception | None = None
    for attempt in range(20):
        try:
            conn = duckdb.connect(str(live))
            try:
                conn.execute("CHECKPOINT")
            finally:
                conn.close()
            return
        except Exception as exc:  # noqa: BLE001 - another process may be writing
            last = exc
            time.sleep(0.25 * (attempt + 1))
    raise RuntimeError(f"无法 checkpoint 行情库：{last}")


def refresh() -> Path:
    """Checkpoint the live file and atomically replace the research copy."""
    live = live_path()
    if not live.exists():
        raise FileNotFoundError(f"行情库不存在：{live}")
    target = snapshot_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    _checkpoint(live)
    temporary = target.with_suffix(target.suffix + ".tmp")
    shutil.copy2(live, temporary)
    # DuckDB may leave a WAL beside the copy if the process uses it.
    for candidate in (temporary.with_name(temporary.name + ".wal"),
                      target.with_name(target.name + ".wal")):
        try:
            candidate.unlink()
        except FileNotFoundError:
            pass
    os.replace(temporary, target)
    return target


def ensure(max_age_seconds: int = 6 * 3600) -> Path:
    """Return a fresh-enough snapshot, refreshing when missing or stale."""
    target = snapshot_path()
    live = live_path()
    if (
        target.exists()
        and time.time() - target.stat().st_mtime < max_age_seconds
        and (not live.exists() or target.stat().st_mtime >= live.stat().st_mtime)
    ):
        return target
    return refresh()
