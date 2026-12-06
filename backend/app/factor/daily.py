"""Daily production factor panel.

The pipeline is deliberately boring: build the same ``bt_feat`` a backtest uses,
pivot it into a NumPy panel, evaluate the production DSL formulas, and upsert one
wide row per (trade_date, symbol) into ``factor_daily``. Keeping the evaluation
in the same DSL as mining means a factor promoted from research is not rewritten.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Iterable, Optional

import numpy as np

from app.backtest import features
from app.data import store
from app.db import now_iso
from app.factor import dsl, panel, production, zoo

TABLE = "factor_daily"
RUNS = "factor_daily_runs"
SCREEN_VIEW = "screen_full"
SCREEN_BASE = "screen_snapshot"


class DailyError(ValueError):
    """The daily factor panel could not be built."""


def ensure_schema(conn) -> None:
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            trade_date DATE NOT NULL,
            symbol     VARCHAR NOT NULL,
            PRIMARY KEY (trade_date, symbol)
        )
        """
    )
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {RUNS} (
            trade_date       DATE PRIMARY KEY,
            computed_at      TIMESTAMP,
            rows             BIGINT,
            coverage         DOUBLE,
            data_fingerprint VARCHAR,
            status           VARCHAR,
            detail           VARCHAR
        )
        """
    )


def ensure_columns(conn, names: Iterable[str]) -> None:
    ensure_schema(conn)
    existing = set(store.table_columns(conn, TABLE))
    for name in names:
        if name not in existing:
            conn.execute(f'ALTER TABLE {TABLE} ADD COLUMN "{name}" DOUBLE')


def ensure_view(conn) -> bool:
    """Create ``screen_full`` when the base snapshot exists."""
    if not store.table_exists(conn, SCREEN_BASE):
        return False
    ensure_schema(conn)
    conn.execute(
        f"""
        CREATE OR REPLACE VIEW {SCREEN_VIEW} AS
        SELECT s.*, f.* EXCLUDE (trade_date, symbol)
        FROM {SCREEN_BASE} s
        LEFT JOIN {TABLE} f
               ON f.trade_date = s.trade_date
              AND f.symbol = s.symbol
        """
    )
    return True


def _latest(conn) -> Optional[date]:
    row = conn.execute("SELECT MAX(trade_date) FROM daily").fetchone()
    return row[0] if row and row[0] else None


def _dates(conn, days: int, end: Optional[date]) -> list[date]:
    if days < 1:
        raise DailyError("days 必须 >= 1")
    end = end or _latest(conn)
    if end is None:
        raise DailyError("面板还没有行情")
    rows = conn.execute(
        "SELECT cal_date FROM calendar WHERE is_open AND cal_date <= ? "
        "ORDER BY cal_date DESC LIMIT ?",
        [end, int(days)],
    ).fetchall()
    dates = sorted(row[0] for row in rows)
    if not dates:
        raise DailyError(f"{end} 之前没有交易日")
    return dates


def _insert_rows(conn, dates: list[date], symbols: list[str], values: dict[str, np.ndarray]) -> int:
    names = list(values)
    quoted = ", ".join(f'"{name}"' for name in names)
    placeholders = ", ".join("?" for _ in names)
    sql = (
        f"INSERT OR REPLACE INTO {TABLE} (trade_date, symbol, {quoted}) "
        f"VALUES (?, ?, {placeholders})"
    )
    written = 0
    for index, day in enumerate(dates):
        rows: list[tuple[Any, ...]] = []
        for position, symbol in enumerate(symbols):
            payload: list[Any] = []
            for name in names:
                value = values[name][index, position]
                payload.append(None if not np.isfinite(value) else float(value))
            rows.append((day, symbol, *payload))
        if rows:
            conn.executemany(sql, rows)
            written += len(rows)
    return written


def compute(
    days: int = 1,
    end: Optional[date] = None,
    names: Optional[Iterable[str]] = None,
    *,
    conn=None,
) -> dict[str, Any]:
    """Compute and upsert the last ``days`` trading days of production factors."""
    wanted = list(names or production.columns())
    known = set(production.columns())
    missing = [name for name in wanted if name not in known]
    if missing:
        raise DailyError(f"未知生产因子：{'、'.join(missing)}")

    def run(connection) -> dict[str, Any]:
        dates = _dates(connection, days, end)
        features.build(connection, dates, dates[-1])
        loaded = panel.load_bt_feat(connection, dates)
        values = production.compute(loaded, wanted)
        ensure_columns(connection, wanted)
        # Recompute must be idempotent: clear the exact dates first so a universe
        # change (or a removed factor) cannot leave stale rows behind.
        connection.execute(
            f"DELETE FROM {TABLE} WHERE trade_date IN ({', '.join('?' for _ in dates)})",
            dates,
        )
        written = _insert_rows(connection, dates, loaded.symbols, values)
        total = len(dates) * len(loaded.symbols)
        coverage = {
            name: float(np.isfinite(values[name]).sum() / total) if total else 0.0
            for name in wanted
        }
        aggregate = float(np.mean(list(coverage.values()))) if coverage else 0.0
        stamped = now_iso()
        for day in dates:
            connection.execute(
                f"DELETE FROM {RUNS} WHERE trade_date = ?", [day]
            )
            connection.execute(
                f"INSERT INTO {RUNS} (trade_date, computed_at, rows, coverage, "
                "data_fingerprint, status, detail) VALUES (?, ?, ?, ?, ?, 'ok', ?)",
                [
                    day, stamped, int(len(loaded.symbols)), aggregate,
                    f"{len(dates)}d/{len(loaded.symbols)}s",
                    f"factors={len(wanted)}",
                ],
            )
        ensure_view(connection)
        return {
            "dates": [day.isoformat() for day in dates],
            "symbols": len(loaded.symbols),
            "rows": written,
            "coverage": round(aggregate, 4),
            "factors": wanted,
        }

    if conn is not None:
        return run(conn)
    with store.session() as connection:
        return run(connection)


def materialize(name: str, days: int = 1, end: Optional[date] = None) -> dict[str, Any]:
    """Add a zoo factor to existing daily rows without creating sparse rows.

    A mined factor is only useful next to the production factors, so first make
    sure those rows exist (``compute``), then **update** the custom column. Never
    insert a row that has only the custom factor: that would leave the production
    columns NULL for that date.
    """
    import json

    row = zoo.get(name)
    if row is None:
        raise DailyError(f"未知因子 {name}")
    try:
        ast = dsl.validate(json.loads(row["formula_json"]))
    except Exception as exc:  # noqa: BLE001
        raise DailyError(f"{name} 的公式无效：{exc}") from exc

    # Production rows must exist first; this also creates the base columns.
    compute(days=days, end=end)

    def run(connection) -> dict[str, Any]:
        dates = _dates(connection, days, end)
        features.build(connection, dates, dates[-1])
        loaded = panel.load_bt_feat(connection, dates)
        values = dsl.evaluate(ast, loaded)
        ensure_columns(connection, [name])
        written = 0
        for index, day in enumerate(dates):
            for position, symbol in enumerate(loaded.symbols):
                value = values[index, position]
                if not np.isfinite(value):
                    continue
                connection.execute(
                    f'UPDATE {TABLE} SET "{name}" = ? WHERE trade_date = ? AND symbol = ?',
                    [float(value), day, symbol],
                )
                written += 1
        updated = connection.execute(
            f'SELECT COUNT("{name}") FROM {TABLE} WHERE trade_date IN '
            f"({', '.join('?' for _ in dates)})",
            dates,
        ).fetchone()[0]
        ensure_view(connection)
        return {
            "factor": name, "rows": written, "non_null": int(updated or 0),
            "dates": len(dates), "symbols": len(loaded.symbols),
        }

    with store.session() as connection:
        return run(connection)


def monitor(conn=None) -> dict[str, Any]:
    def run(connection) -> dict[str, Any]:
        if not store.table_exists(connection, TABLE):
            return {"ready": False, "reason": "factor_daily 尚未创建"}
        row = connection.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT trade_date), MIN(trade_date), MAX(trade_date) "
            f"FROM {TABLE}"
        ).fetchone()
        last = connection.execute(
            f"SELECT computed_at, coverage, rows FROM {RUNS} ORDER BY trade_date DESC LIMIT 1"
        ).fetchone()
        return {
            "ready": bool(row and row[0]),
            "rows": int(row[0] or 0) if row else 0,
            "dates": int(row[1] or 0) if row else 0,
            "first": row[2].isoformat() if row and row[2] else None,
            "last": row[3].isoformat() if row and row[3] else None,
            "last_run": {
                "computed_at": str(last[0]) if last else None,
                "coverage": float(last[1]) if last and last[1] is not None else None,
                "rows": int(last[2]) if last and last[2] is not None else None,
            },
        }

    if conn is not None:
        return run(conn)
    with store.session() as connection:
        return run(connection)


def backfill(days: int = 1250, end: Optional[date] = None) -> dict[str, Any]:
    """Rebuild a long history in date chunks to keep memory bounded."""
    if days < 1:
        raise DailyError("days 必须 >= 1")
    chunk = 60
    remaining = int(days)
    results = []
    with store.session() as conn:
        latest = end or _latest(conn)
        if latest is None:
            raise DailyError("面板还没有行情")
        while remaining > 0:
            take = min(chunk, remaining)
            result = compute(days=take, end=latest, conn=conn)
            results.append(result)
            remaining -= take
            # Move the window back before the earliest date already computed.
            earliest = date.fromisoformat(result["dates"][0])
            latest = earliest - timedelta(days=1)
    return {
        "chunks": len(results),
        "rows": sum(item["rows"] for item in results),
        "dates": sum(len(item["dates"]) for item in results),
    }
