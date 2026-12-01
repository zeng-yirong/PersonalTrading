"""One identity for the panel snapshot, cheap enough to embed in every report.

The DuckDB file is too large for git, so "which data was this run based on" is
answered by a short digest instead: the last trading day plus the row count of
``daily`` and the max date of each key table. Two digests that differ mean two
different datasets even when the file name is the same.
"""

from __future__ import annotations

import hashlib
import threading
import time
from datetime import date, datetime
from typing import Any, Optional

from app.data import store

CACHE_SECONDS = 300.0
KEY_TABLES = (
    "daily",
    "daily_basic",
    "moneyflow",
    "margin_detail",
    "stk_factor",
    "index_daily",
)

_cache: Optional[tuple[float, dict[str, Any]]] = None
_lock = threading.Lock()


def current(force: bool = False, *, through: Optional[date] = None) -> dict[str, Any]:
    global _cache
    if through is not None:
        # Dated fingerprints must not replace the shared latest-panel cache.
        return _compute(through)
    with _lock:
        if not force and _cache and time.time() - _cache[0] < CACHE_SECONDS:
            return _cache[1]
        value = _compute()
        _cache = (time.time(), value)
        return value


def _compute(through: Optional[date] = None) -> dict[str, Any]:
    where = " WHERE trade_date <= ?" if through is not None else ""
    params = [through] if through is not None else []
    with store.session(read_only=True) as conn:
        row = conn.execute(
            "SELECT MIN(trade_date), MAX(trade_date), COUNT(*) FROM daily" + where, params
        ).fetchone()
        first, last, rows = (row if row else (None, None, 0))
        parts = [f"daily:{last}:{int(rows or 0)}"]
        for table in KEY_TABLES[1:]:
            if not store.table_exists(conn, table):
                parts.append(f"{table}:missing")
                continue
            value = conn.execute(f"SELECT MAX(trade_date) FROM {table}" + where, params).fetchone()
            parts.append(f"{table}:{value[0] if value else None}")
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12]
    return {
        "first_date": first.isoformat() if first else None,
        "as_of": last.isoformat() if last else None,
        "bars": int(rows or 0),
        "digest": digest,
        "built_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def window(start: date, end: date) -> dict[str, Any]:
    """窗口指纹：同一段区间，数据被“原地改值”也能看出来。

    只比“行数 + 最新日期”不够：Tushare 会原地修值（复权因子、成交额、股息率），
    行数不变但同一段回测会跑出不同结果（2026-12-01 实测：低波红利 2025-11-27~
    2026-11-27 两次回测一笔 230 笔成交、一笔 100 笔）。所以对区间内的关键数值取和
    再算摘要，成本约 1–2 秒（一年 × 5000 只的一次聚合）。
    """
    parts = [f"{start.isoformat()}~{end.isoformat()}"]
    with store.session(read_only=True) as conn:
        # 用整数和，不用 SUM(DOUBLE)：DuckDB 的浮点求和受并行顺序影响，
        # 同一份数据连算两次摘要都可能不同（实测过）。整数和是精确的，顺序无关。
        row = conn.execute(
            "SELECT COUNT(*), SUM(CAST(ROUND(close * 100, 0) AS BIGINT)), "
            "SUM(CAST(ROUND(volume, 0) AS BIGINT)) "
            "FROM daily WHERE trade_date BETWEEN ? AND ?",
            [start, end],
        ).fetchone()
        parts.append(f"daily:{int(row[0] or 0)}:{row[1]}:{row[2]}")
        if store.table_exists(conn, "daily_basic"):
            row = conn.execute(
                "SELECT COUNT(*), SUM(CAST(ROUND(total_mv / 1000, 0) AS BIGINT)), "
                "SUM(CAST(ROUND(dv_ttm * 100, 0) AS BIGINT)) "
                "FROM daily_basic WHERE trade_date BETWEEN ? AND ?",
                [start, end],
            ).fetchone()
            parts.append(f"basic:{int(row[0] or 0)}:{row[1]}:{row[2]}")
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "digest": hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12],
    }
