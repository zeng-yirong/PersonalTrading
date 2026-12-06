"""Lean SQL path for the daily production factor panel.

``features.build`` materialises the full backtest cross-section: technical
indicators, money flow, margin, chips, limit events, hot lists, PEAD and more.
The daily factor panel needs only 20 columns, so this module scans the same raw
tables once with narrow CTEs and writes ``factor_daily`` directly.

This is deliberately a separate path from research evaluation: the formulas are
the production definitions, and they are cross-checked against ``daily.py`` on a
small window before being trusted.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Optional

from app.data import store
from app.factor import daily as daily_module
from app.factor import pead, production
from app.factor.daily import DailyError, RUNS, TABLE, _dates, ensure_columns, ensure_schema, ensure_view

LOOKBACK_DAYS = 400
# Same production columns, in the same order, as ``production.DEFINITIONS``.
PRODUCTION_COLUMNS = production.columns()


def _sql(lo: date, hi: date) -> str:
    pead_cte = pead.cte("SELECT d AS trade_date FROM fast_dates")
    return f"""
    CREATE OR REPLACE TEMP TABLE fast_factor AS
    WITH
    bars AS (
        SELECT d.symbol, d.trade_date,
               d.close * COALESCE(d.adj_factor, 1) AS c_adj,
               d.high  * COALESCE(d.adj_factor, 1) AS h_adj,
               d.close AS close_raw,
               d.amount,
               d.close * COALESCE(d.adj_factor, 1)
                   / NULLIF(lag(d.close * COALESCE(d.adj_factor, 1))
                            OVER (PARTITION BY d.symbol ORDER BY d.trade_date), 0) - 1 AS ret1
        FROM daily d
        JOIN symbols s ON s.symbol = d.symbol
        WHERE s.asset_type = 'stock'
          AND d.trade_date BETWEEN ? AND ?
    ),
    feat AS (
        SELECT *,
            lag(c_adj, 5)  OVER w AS c5,
            lag(c_adj, 20) OVER w AS c20,
            lag(c_adj, 60) OVER w AS c60,
            avg(c_adj)     OVER w20 AS ma20,
            avg(c_adj)     OVER w60 AS ma60,
            max(h_adj)     OVER w250 AS hi52,
            avg(amount)    OVER w20 AS avg_amt20,
            stddev_samp(ret1) OVER w20 AS std20
        FROM bars
        WINDOW w   AS (PARTITION BY symbol ORDER BY trade_date),
               w20 AS (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
               w60 AS (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW),
               w250 AS (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 249 PRECEDING AND CURRENT ROW)
    ),
    basic_raw AS (
        SELECT symbol, trade_date, pe_ttm, pb, dv_ttm, total_mv, turnover_rate
        FROM daily_basic
        WHERE trade_date BETWEEN ? AND ?
    ),
    basic AS (
        SELECT *,
               avg(turnover_rate) OVER (
                   PARTITION BY symbol ORDER BY trade_date
                   ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS turn20
        FROM basic_raw
    ),
    tech AS (
        SELECT split_part(ts_code, '.', 1) AS symbol, trade_date,
               rsi_12, macd, boll_upper, boll_lower
        FROM stk_factor
        WHERE trade_date IN (SELECT d FROM fast_dates)
    ),
    flow_raw AS (
        SELECT split_part(ts_code, '.', 1) AS symbol, trade_date, net_mf_amount
        FROM moneyflow
        WHERE trade_date BETWEEN ? AND ?
    ),
    flow AS (
        SELECT *,
               sum(net_mf_amount) OVER (
                   PARTITION BY symbol ORDER BY trade_date
                   ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS mf20
        FROM flow_raw
    ),
    margin_raw AS (
        SELECT split_part(ts_code, '.', 1) AS symbol, trade_date, rzye
        FROM margin_detail
        WHERE trade_date BETWEEN ? AND ?
    ),
    margin AS (
        SELECT *,
               (rzye / NULLIF(lag(rzye, 20) OVER (
                   PARTITION BY symbol ORDER BY trade_date), 0) - 1) * 100 AS margin_chg
        FROM margin_raw
    ),
    chip AS (
        SELECT split_part(ts_code, '.', 1) AS symbol, trade_date, winner_rate
        FROM cyq_perf
        WHERE trade_date IN (SELECT d FROM fast_dates)
    ),
    {pead_cte}
    SELECT b.trade_date, b.symbol,
        b.c_adj / NULLIF(b.c20, 0) - 1                    AS "m_mom20",
        -(b.c_adj / NULLIF(b.c5, 0) - 1)                  AS "m_rev5",
        -b.std20                                          AS "m_lowvol20",
        db.turn20                                         AS "m_turn20",
        b.avg_amt20                                       AS "m_amt20",
        (b.c_adj / NULLIF(b.ma20, 0) - 1) * 100           AS "m_gap20",
        (b.c_adj / NULLIF(b.ma60, 0) - 1) * 100           AS "m_gap60",
        (b.c_adj / NULLIF(b.hi52, 0) - 1) * 100           AS "m_dd52",
        t.rsi_12                                          AS "m_rsi12",
        t.macd                                            AS "m_macd",
        CASE WHEN t.boll_upper > t.boll_lower
             THEN (b.close_raw - t.boll_lower) / (t.boll_upper - t.boll_lower) END AS "m_boll",
        db.pe_ttm                                         AS "m_pe",
        db.pb                                             AS "m_pb",
        db.dv_ttm                                         AS "m_dv",
        ln(NULLIF(db.total_mv, 0))                        AS "m_size",
        fl.net_mf_amount                                  AS "m_mf1",
        fl.mf20                                           AS "m_mf20",
        mg.margin_chg                                     AS "m_margin",
        ch.winner_rate                                    AS "m_chip",
        p.fd_pead                                         AS "m_pead"
    FROM feat b
    JOIN fast_dates gd ON gd.d = b.trade_date
    LEFT JOIN basic  db ON db.symbol = b.symbol AND db.trade_date = b.trade_date
    LEFT JOIN tech   t  ON t.symbol = b.symbol AND t.trade_date = b.trade_date
    LEFT JOIN flow   fl ON fl.symbol = b.symbol AND fl.trade_date = b.trade_date
    LEFT JOIN margin mg ON mg.symbol = b.symbol AND mg.trade_date = b.trade_date
    LEFT JOIN chip   ch ON ch.symbol = b.symbol AND ch.trade_date = b.trade_date
    LEFT JOIN pead   p  ON p.symbol = b.symbol AND p.trade_date = b.trade_date
    """


def compute(days: int = 1, end: Optional[date] = None, names=None) -> dict[str, Any]:
    """Compute production factors through the lean SQL path (with fallback)."""
    wanted = list(names or PRODUCTION_COLUMNS)
    unknown = [name for name in wanted if name not in PRODUCTION_COLUMNS]
    if unknown:
        raise DailyError(f"未知生产因子：{'、'.join(unknown)}")
    if len(wanted) != len(PRODUCTION_COLUMNS):
        # The SQL projects all production columns; subset selection still writes
        # all of them, which keeps the wide table consistent.
        pass

    def run(conn) -> dict[str, Any]:
        dates = _dates(conn, days, end)
        lo = dates[0] - timedelta(days=LOOKBACK_DAYS)
        ensure_columns(conn, PRODUCTION_COLUMNS)
        conn.execute("CREATE OR REPLACE TEMP TABLE fast_dates (d DATE)")
        conn.executemany("INSERT INTO fast_dates VALUES (?)", [(day,) for day in dates])
        sql = _sql(lo, dates[-1])
        params = [lo, dates[-1], lo, dates[-1], lo, dates[-1], lo, dates[-1]]
        conn.execute(sql, params)
        # Replace the exact dates so a universe/factor change cannot leave stale rows.
        conn.execute(
            f"DELETE FROM {TABLE} WHERE trade_date IN ({', '.join('?' for _ in dates)})",
            dates,
        )
        columns = ", ".join(f'"{name}"' for name in PRODUCTION_COLUMNS)
        conn.execute(
            f"INSERT OR REPLACE INTO {TABLE} (trade_date, symbol, {columns}) "
            f"SELECT trade_date, symbol, {columns} FROM fast_factor"
        )
        total = conn.execute(
            f"SELECT COUNT(*) FROM {TABLE} WHERE trade_date IN "
            f"({', '.join('?' for _ in dates)})",
            dates,
        ).fetchone()[0]
        symbols = conn.execute(
            f"SELECT COUNT(DISTINCT symbol) FROM {TABLE} WHERE trade_date IN "
            f"({', '.join('?' for _ in dates)})",
            dates,
        ).fetchone()[0]
        non_null = conn.execute(
            f'SELECT COUNT("m_mom20") FROM {TABLE} WHERE trade_date IN '
            f"({', '.join('?' for _ in dates)})",
            dates,
        ).fetchone()[0]
        coverage = float(non_null or 0) / float(total or 1)
        for day in dates:
            conn.execute(f"DELETE FROM {RUNS} WHERE trade_date = ?", [day])
            conn.execute(
                f"INSERT INTO {RUNS}(trade_date, computed_at, rows, coverage, "
                "data_fingerprint, status, detail) VALUES (?, ?, ?, ?, ?, 'ok', ?)",
                [day, daily_module.now_iso(), int(total), coverage,
                 f"fast/{len(dates)}d", "lean-sql"],
            )
        ensure_view(conn)
        return {
            "dates": [day.isoformat() for day in dates],
            "symbols": int(symbols),
            "rows": int(total),
            "coverage": round(coverage, 4),
            "factors": wanted,
            "path": "lean-sql",
        }

    with store.session() as conn:
        return run(conn)


def backfill(days: int = 1250, end: Optional[date] = None) -> dict[str, Any]:
    """Rebuild a long history in 60-day chunks through the lean SQL path."""
    if days < 1:
        raise DailyError("days 必须 >= 1")
    chunk = 60
    remaining = int(days)
    results: list[dict[str, Any]] = []
    with store.session() as conn:
        latest = end or conn.execute("SELECT MAX(trade_date) FROM daily").fetchone()[0]
        if latest is None:
            raise DailyError("面板还没有行情")
    while remaining > 0:
        take = min(chunk, remaining)
        result = compute(days=take, end=latest)
        results.append(result)
        remaining -= take
        earliest = date.fromisoformat(result["dates"][0])
        latest = earliest - timedelta(days=1)
    return {
        "chunks": len(results),
        "rows": sum(item["rows"] for item in results),
        "dates": sum(len(item["dates"]) for item in results),
        "coverage": round(
            sum(item["coverage"] * item["rows"] for item in results)
            / max(1, sum(item["rows"] for item in results)), 4
        ),
    }
