"""Factor evaluation: rank correlation and quantile spreads on the real panel.

A factor is only worth keeping if it separates future returns. This module builds
the same point-in-time cross-section a backtest trades (``bt_feat``), attaches each
name's forward return at the chosen horizon, and reports:

* **IC** — per-date Spearman rank correlation between factor value and forward
  return. Spearman rather than Pearson: a factor's scale is arbitrary, its ordering
  is not.
* **ICIR / t 值** — mean IC over its standard deviation, and how many standard
  errors that mean is away from zero. A factor with |ICIR| < 0.1 needs a lot of
  dates before the t 值 says anything.
* **分层收益** — mean forward return of each quintile, and the top-minus-bottom
  spread. Monotonic quintiles matter: an IC driven by one extreme bucket is a
  selection effect, not a factor.

Forward returns are computed from adjusted closes (`close × adj_factor`), so a
dividend is a return and a split is not a crash. Dates without enough forward
data are dropped, never filled.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Optional

import numpy as np
import pandas as pd

from app.backtest import features
from app.data import store
from app.factor import academic, alpha158, dsl, fundamental, gtja, library, metrics, panel, zoo

HORIZONS = (1, 2, 5, 10, 20, 60)
EXECUTIONS = ("next_open", "close")
DEFAULT_EXECUTION = "next_open"
# The market panel is built from ``stock_basic`` status L only. Until delisted
# names are backfilled, every factor result must say so instead of pretending the
# universe is complete.
UNIVERSE = {
    "scope": "all_a",
    "constituents": "current_listed",
    "survivorship_bias": True,
    "note": "当前股票池只含在市股票，退市股未入库；退市/小盘/反转类因子可能偏乐观",
}
MIN_CROSS_SECTION = 30     # per date, below this a rank correlation is noise
MIN_DATES = 8              # below this the summary is not reported
QUANTILES = 5
INCREMENTAL_THRESHOLD = 0.15   # residual ICIR needed to count as "new information"

# source -> temp table holding its columns; ``panel`` lives in bt_feat itself.
EXTERNAL_TABLES = {
    "alpha158": "bt_ext",
    "academic": academic.TABLE,
    "gtja": gtja.TABLE,
    "fundamental": fundamental.TABLE,
}


class FactorError(ValueError):
    """Invalid factor request — surfaced as HTTP 400."""


@dataclass
class Spec:
    start: date
    end: date
    rebalance: int = 20
    horizon: int = 20
    factors: list[library.Factor] = field(default_factory=list)
    oos_months: int = 0
    incremental: bool = False
    execution: str = DEFAULT_EXECUTION

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "rebalance": self.rebalance,
            "horizon": self.horizon,
            "factors": [factor.name for factor in self.factors],
            "oos_months": self.oos_months,
            "incremental": self.incremental,
            "execution": self.execution,
        }


def run(spec: Spec) -> dict[str, Any]:
    if spec.oos_months:
        return _run_with_oos(spec)
    with store.session() as conn:
        results, grid = _window(conn, spec, spec.start, spec.end)
    return _package(spec, results, grid)


def _run_with_oos(spec: Spec) -> dict[str, Any]:
    """Evaluate in-sample and out-of-sample separately, then gate each factor."""
    split = spec.end - timedelta(days=30 * spec.oos_months)
    if split <= spec.start:
        raise FactorError(
            f"样本外 {spec.oos_months} 个月太长：开始日 {spec.start} 之后没有足够的样本内区间"
        )
    with store.session() as conn:
        inside, inside_grid = _window(conn, spec, spec.start, split, purge=True)
        outside, outside_grid = _window(conn, spec, split + timedelta(days=1), spec.end)

    outside_by_name = {item["name"]: item for item in outside}
    merged = []
    for item in inside:
        oos = outside_by_name.get(item["name"])
        passed, reason = _gate(item, oos)
        merged.append(
            {
                **item,
                "out_of_sample": _brief(oos) if oos else None,
                "passed": passed,
                "gate_reason": reason,
            }
        )
    merged.sort(key=lambda item: (not item["passed"], -abs(item["icir"])))
    return {
        "config": spec.to_dict(),
        "universe": dict(UNIVERSE),
        "lookback": {"start": spec.start.isoformat(), "end": split.isoformat()},
        "out_of_sample_period": {"start": split.isoformat(), "end": spec.end.isoformat()},
        "sections": len(inside_grid),
        "oos_sections": len(outside_grid),
        "evaluated_dates": max((item["n_dates"] for item in merged), default=0),
        "oos_evaluated_dates": max(
            (item["out_of_sample"]["n_dates"] for item in merged if item["out_of_sample"]),
            default=0,
        ),
        "gate_passed": sum(1 for item in merged if item["passed"]),
        "factors": merged,
    }


def _gate(inside: dict[str, Any], outside: Optional[dict[str, Any]]) -> tuple[bool, str]:
    """The promotion rule from goat.md, applied mechanically.

    A factor whose IC has zero variance is perfect separation (every period the
    same sign and magnitude), not weak evidence — ``ic/std`` is undefined there, so
    the strength is judged by the mean itself.
    """
    if outside is None:
        return False, "样本外没有足够的截面"
    if not math.isfinite(inside["ic_mean"]) or not math.isfinite(outside["ic_mean"]):
        return False, "IC 无效（因子取值过少或全为常数）"
    inside_strength = _strength(inside)
    outside_strength = _strength(outside)
    inside_t = abs(inside["t_stat"]) if inside["ic_std"] > 0 else 99.0
    if inside_strength < 0.3:
        return False, "样本内 |ICIR| < 0.3"
    if inside_t < 3:
        return False, "样本内 |t| < 3"
    if (inside["ic_mean"] > 0) != (outside["ic_mean"] > 0):
        return False, "样本外方向相反"
    if outside_strength < 0.3:
        return False, "样本外 |ICIR| < 0.3"
    return True, "两段同号，且都达到 ICIR 0.3 门槛"


def _strength(item: dict[str, Any]) -> float:
    if item["ic_std"] == 0:
        return abs(item["ic_mean"]) * 10.0
    return abs(item["icir"])


def _brief(item: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if item is None:
        return None
    return {
        "ic_mean": item["ic_mean"],
        "icir": item["icir"],
        "t_stat": item["t_stat"],
        "n_dates": item["n_dates"],
        "positive_ratio": item["positive_ratio"],
    }


def _window(conn, spec: Spec, start: date, end: date, purge: bool = False):
    days = _trade_days(conn, start, end)
    if len(days) < spec.rebalance + spec.horizon + 5:
        raise FactorError(
            f"区间太短：{len(days)} 个交易日，至少需要调仓周期 + 持有期 + 5 天"
        )
    grid = days[:: spec.rebalance]
    if purge:
        # 样本内最后几期的前瞻收益会跨到样本外：直接丢掉这些调仓日，
        # 否则样本内 IC 里混进了样本外的价格。
        index_of = {day: index for index, day in enumerate(days)}
        grid = [day for day in grid if index_of[day] + spec.horizon < len(days)]
    features.build(conn, grid, end)
    sources = {factor.source for factor in spec.factors}
    if "alpha158" in sources:
        conn.execute(alpha158.build_sql())
    if "academic" in sources:
        conn.execute(academic.build_sql())
    if "gtja" in sources:
        conn.execute(gtja.build_sql())
    if "fundamental" in sources:
        conn.execute(fundamental.build_sql())
    _build_forward(conn, spec.horizon, days[0], end, spec.execution)

    control_panel = _panel_frame(conn) if spec.incremental else None
    results = []
    for factor in spec.factors:
        item = _evaluate(conn, factor, spec.horizon, spec.rebalance, grid)
        if item is None:
            continue
        if spec.incremental:
            if factor.source == "zoo":
                item["incremental"] = {
                    "n_dates": 0, "ic_mean": None, "icir": None, "t_stat": None,
                    "passed": False, "reason": "zoo 因子暂未计算残差 IC",
                }
            else:
                item["incremental"] = _incremental(conn, factor, control_panel, item["ic_mean"])
        results.append(item)
    return results, grid


def _package(spec: Spec, results: list[dict[str, Any]], grid: list[date]) -> dict[str, Any]:
    if not results:
        raise FactorError("没有任何因子在区间内拿到足够的截面（每期至少 30 只）")
    ranked = sorted(
        results,
        key=lambda item: (not item["usable"], -abs(item["icir"])),
    )
    return {
        "config": spec.to_dict(),
        "universe": dict(UNIVERSE),
        "sections": len(grid),
        "evaluated_dates": max(item["n_dates"] for item in ranked),
        "factors": ranked,
    }


# ------------------------------------------------------------------ plumbing
def _trade_days(conn, start: date, end: date) -> list[date]:
    rows = conn.execute(
        "SELECT cal_date FROM calendar WHERE is_open AND cal_date BETWEEN ? AND ? "
        "ORDER BY cal_date",
        [start, end],
    ).fetchall()
    return [row[0] for row in rows]


def _build_forward(
    conn,
    horizon: int,
    start: date,
    end: date,
    execution: str = DEFAULT_EXECUTION,
) -> None:
    """Forward return per (symbol, grid date), using adjusted prices.

    ``next_open`` is the executable convention: a signal at the close of ``t``
    enters at the open of ``t+1`` and exits at the open of ``t+1+h``. A bar is
    required on every market day in between, so a suspended stock is null rather
    than silently skipped to its next trading bar. ``close`` keeps the legacy
    close-to-close convention for comparison only.
    """
    if execution not in EXECUTIONS:
        raise FactorError(f"未知成交口径 {execution}；只能是 {' / '.join(EXECUTIONS)}")
    upper = end + timedelta(days=max(120, horizon * 3))
    if execution == "next_open":
        h = int(horizon)
        conn.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE bt_fwd AS
            WITH cal AS (
                SELECT cal_date, row_number() OVER (ORDER BY cal_date) AS rn
                FROM calendar WHERE is_open
            ),
            bars AS (
                SELECT d.symbol, d.trade_date, c.rn,
                       d.open * COALESCE(d.adj_factor, 1) AS o
                FROM daily d
                JOIN cal c ON c.cal_date = d.trade_date
                WHERE d.trade_date >= ? AND d.trade_date <= ?
            ),
            fwd AS (
                SELECT symbol, trade_date, rn,
                       LEAD(o, 1) OVER w AS entry,
                       LEAD(rn, 1) OVER w AS entry_rn,
                       LEAD(o, {1 + h}) OVER w AS exit_px,
                       LEAD(rn, {1 + h}) OVER w AS exit_rn
                FROM bars
                WINDOW w AS (PARTITION BY symbol ORDER BY rn)
            )
            SELECT symbol, trade_date, exit_px / NULLIF(entry, 0) - 1 AS fwd
            FROM fwd
            WHERE trade_date IN (SELECT d FROM bt_dates)
              AND entry_rn = rn + 1
              AND exit_rn = rn + 1 + {h}
              AND entry IS NOT NULL
              AND exit_px IS NOT NULL
            """,
            [start, upper],
        )
        return

    conn.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE bt_fwd AS
        WITH bars AS (
            SELECT symbol, trade_date,
                   close * COALESCE(adj_factor, 1) AS c,
                   LEAD(close * COALESCE(adj_factor, 1), {int(horizon)}) OVER (
                       PARTITION BY symbol ORDER BY trade_date) AS cf
            FROM daily
            WHERE trade_date >= ? AND trade_date <= ?
        )
        SELECT symbol, trade_date, cf / NULLIF(c, 0) - 1 AS fwd
        FROM bars
        WHERE trade_date IN (SELECT d FROM bt_dates) AND cf IS NOT NULL
        """,
        [start, upper],
    )


def _st_filter(conn) -> str:
    """Exclude ST names as of the trade date, not by their latest name.

    ``namechange`` is optional: when it has rows, use its start/end windows. When
    it is absent or empty, fall back to the current name (the legacy behaviour),
    which is biased for historical periods but never crashes a run.
    """
    if store.table_exists(conn, "namechange"):
        columns = set(store.table_columns(conn, "namechange"))
        if {"ts_code", "name", "start_date", "end_date"} <= columns:
            count = conn.execute("SELECT COUNT(*) FROM namechange").fetchone()
            if count and int(count[0]) > 0:
                # Keep the current-name guard as well: a partial namechange
                # backfill must not make unknown ST names slip through.
                return (
                    "AND t.name NOT LIKE '%ST%' AND NOT EXISTS ("
                    "SELECT 1 FROM namechange n "
                    "WHERE n.ts_code = t.ts_code "
                    "AND t.trade_date >= n.start_date "
                    "AND (n.end_date IS NULL OR t.trade_date <= n.end_date) "
                    "AND upper(n.name) LIKE '%ST%')"
                )
    return "AND t.name NOT LIKE '%ST%'"


def _base_cte(factor: library.Factor, st_filter: str) -> str:
    """Cross-section joined with forward returns; the factor column is whitelisted."""
    table = EXTERNAL_TABLES.get(factor.source)
    if table is None:
        join = ""
        column = f't."{factor.name}"'
    else:
        join = f"JOIN {table} x ON x.symbol = t.symbol AND x.trade_date = t.trade_date"
        column = f'x."{factor.name}"'
    return f"""
        SELECT t.trade_date, t.symbol, t.industry,
               {column}::DOUBLE AS v, f.fwd::DOUBLE AS r
        FROM bt_feat t
        JOIN bt_fwd f ON f.symbol = t.symbol AND f.trade_date = t.trade_date
        {join}
        WHERE t.asset_type = 'stock' {st_filter}
          AND {column} IS NOT NULL AND f.fwd IS NOT NULL
    """


def _coverage_sql(factor: library.Factor, st_filter: str) -> str:
    table = EXTERNAL_TABLES.get(factor.source)
    if table is None:
        return (
            f'SELECT AVG(CASE WHEN t."{factor.name}" IS NOT NULL THEN 1.0 ELSE 0.0 END) '
            f"FROM bt_feat t WHERE t.asset_type = 'stock' {st_filter}"
        )
    return (
        f'SELECT AVG(CASE WHEN x."{factor.name}" IS NOT NULL THEN 1.0 ELSE 0.0 END) '
        f"FROM bt_feat t JOIN {table} x ON x.symbol = t.symbol AND x.trade_date = t.trade_date "
        f"WHERE t.asset_type = 'stock' {st_filter}"
    )


def _distinct_sql(factor: library.Factor) -> str:
    table = EXTERNAL_TABLES.get(factor.source)
    if table is None:
        return (
            f'SELECT COUNT(DISTINCT "{factor.name}") FROM bt_feat '
            "WHERE asset_type = 'stock'"
        )
    return f'SELECT COUNT(DISTINCT "{factor.name}") FROM {table}'


def _newey_west_t(values: np.ndarray, lag: int = 0) -> float:
    """Newey-West t-statistic for the mean of an autocorrelated IC series.

    ``lag=0`` reduces to the ordinary t-statistic. For an h-day forward return on
    an r-day grid, use ``lag=max(0, h-r)`` so overlapping windows do not inflate
    ``t``.
    """
    n = int(values.size)
    if n < 3:
        return 0.0
    mean = float(values.mean())
    centered = values - mean
    variance = float(np.dot(centered, centered) / n)
    for offset in range(1, min(int(lag), n - 1) + 1):
        gamma = float(np.dot(centered[offset:], centered[:-offset]) / n)
        weight = 1.0 - offset / (lag + 1.0)
        variance += 2.0 * weight * gamma
    if variance <= 0:
        return 0.0
    standard_error = math.sqrt(variance / n)
    return mean / standard_error if standard_error > 0 else 0.0


def _evaluate_zoo(
    conn,
    factor: library.Factor,
    horizon: int,
    rebalance: int,
    grid: list[date],
) -> Optional[dict[str, Any]]:
    """Evaluate a zoo factor directly from its stored DSL formula."""
    row = zoo.get(factor.name)
    if row is None:
        return None
    try:
        ast = dsl.validate(json.loads(row["formula_json"]))
    except Exception:  # noqa: BLE001 - corrupted zoo row should not abort the page
        return None
    loaded = panel.load_bt_feat(conn, grid)
    values = dsl.evaluate(ast, loaded)
    forward = panel.forward_returns(
        conn, loaded.dates, loaded.symbols, horizon, execution="next_open"
    )
    series = metrics.rank_ic_series(values, forward, loaded.dates)
    ics = [item["ic"] for item in series]
    summary = metrics.summarize(ics, horizon=horizon, rebalance=rebalance)
    if not summary["n_dates"] or summary["n_dates"] < MIN_DATES:
        return None
    details = metrics.quantile_details(values, forward)
    coverage = metrics.coverage(values)
    finite = values[np.isfinite(values)]
    distinct = int(np.unique(finite).size)
    direction = int(row.get("direction") or 0)
    return {
        "name": factor.name,
        "label": row.get("label") or factor.name,
        "category": row.get("category") or "自动挖掘",
        "direction": direction,
        "expected": {1: "越大越好", -1: "越小越好", 0: "无先验"}[direction],
        "coverage": round(float(coverage), 4),
        "distinct": distinct,
        "source": "zoo",
        "usable": bool(coverage >= 0.2 and summary["n_dates"] >= MIN_DATES),
        "rebalance": rebalance,
        "horizon": horizon,
        "n_dates": summary["n_dates"],
        "ic_mean": summary["ic_mean"],
        "ic_std": summary["ic_std"],
        "icir": summary["icir"],
        "t_stat": summary["t_nw"],
        "positive_ratio": summary["positive_ratio"],
        "ic_series": series,
        "quantiles": details["quantiles"],
        "spread_pct": details["spread_pct"],
        "aligned": (
            None if direction == 0 or not summary["ic_mean"]
            else (direction > 0) == (summary["ic_mean"] > 0)
        ),
    }


def _evaluate(
    conn,
    factor: library.Factor,
    horizon: int,
    rebalance: int = 1,
    grid: Optional[list[date]] = None,
) -> Optional[dict[str, Any]]:
    if factor.source == "zoo":
        if grid is None:
            return None
        return _evaluate_zoo(conn, factor, horizon, rebalance, grid)
    st_filter = _st_filter(conn)
    base = _base_cte(factor, st_filter)
    # Average ranks for ties: ``rank()`` alone would break ties by scan order,
    # which turns a sparse factor (90% zeros) into a meaningless correlation.
    ic_rows = conn.execute(
        f"""
        WITH x AS ({base}),
        y AS (
            SELECT trade_date, r,
                   {_avg_rank("v")} AS rv,
                   {_avg_rank("r")} AS rr
            FROM x
        )
        SELECT trade_date, COUNT(*) AS n, corr(rv, rr) AS ic
        FROM y GROUP BY 1 HAVING COUNT(*) >= {MIN_CROSS_SECTION} ORDER BY 1
        """
    ).fetchall()
    if not ic_rows:
        return None

    dates = [row[0] for row in ic_rows]
    ics = [
        float(row[2])
        for row in ic_rows
        if row[2] is not None and math.isfinite(float(row[2]))
    ]
    if len(ics) < MIN_DATES:
        return None
    n_dates = len(ics)
    mean = float(np.mean(ics))
    std = float(np.std(ics)) if n_dates > 1 else 0.0
    icir = mean / std if std else 0.0
    # Daily ICs with an h-day forward return overlap by h-r days when the grid
    # steps r days; a plain ICIR*sqrt(n) would overstate significance.
    lag = max(0, int(horizon) - int(rebalance))
    t_stat = _newey_west_t(np.asarray(ics, dtype=float), lag=lag)

    coverage = conn.execute(_coverage_sql(factor, st_filter)).fetchone()[0]

    distinct = conn.execute(_distinct_sql(factor)).fetchone()[0]
    # Quintiles over a count factor with a handful of distinct values are not
    # quintiles at all — report the rank correlation and leave the buckets out.
    quantiles = (
        _quantiles(conn, base, horizon) if int(distinct or 0) >= QUANTILES * 2 else []
    )
    spread = None
    if quantiles:
        spread = quantiles[-1]["mean_pct"] - quantiles[0]["mean_pct"]

    return {
        "name": factor.name,
        "label": factor.label,
        "category": factor.category,
        "direction": factor.direction,
        "expected": {1: "越大越好", -1: "越小越好", 0: "无先验"}[factor.direction],
        "coverage": round(float(coverage or 0), 4),
        "distinct": int(distinct or 0),
        "source": factor.source,
        "usable": bool(float(coverage or 0) >= 0.2 and n_dates >= MIN_DATES),
        "rebalance": rebalance,
        "horizon": horizon,
        "n_dates": n_dates,
        "ic_mean": round(mean, 4),
        "ic_std": round(std, 4),
        "icir": round(icir, 4),
        "t_stat": round(t_stat, 2),
        "positive_ratio": round(
            sum(1 for value in ics if value > 0) / n_dates * 100, 1
        ),
        "ic_series": [
            {"date": day.isoformat(), "ic": round(float(ic), 4)}
            for day, ic in zip(dates, [row[2] for row in ic_rows])
            if ic is not None and math.isfinite(float(ic))
        ],
        "quantiles": quantiles,
        "spread_pct": round(spread, 4) if spread is not None else None,
        "aligned": _aligned(factor.direction, mean),
    }


def _avg_rank(column: str) -> str:
    """Standard average rank for ties: min_rank + (tie_count - 1) / 2."""
    return (
        f"(rank() OVER (PARTITION BY trade_date ORDER BY {column})"
        f" + (count(*) OVER (PARTITION BY trade_date, {column}) - 1) / 2.0)"
    )


def _quantiles(conn, base: str, horizon: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"""
        WITH x AS ({base}),
        y AS (
            SELECT trade_date, r, ntile({QUANTILES}) OVER (
                PARTITION BY trade_date ORDER BY v) AS q
            FROM x
        ),
        per_date AS (
            SELECT trade_date, q, AVG(r) AS period_return, COUNT(*) AS n
            FROM y GROUP BY 1, 2
        )
        SELECT q, AVG(period_return) * 100 AS mean_pct,
               MEDIAN(period_return) * 100 AS median_pct,
               ROUND(AVG(n), 1) AS avg_names, COUNT(*) AS periods
        FROM per_date GROUP BY 1 ORDER BY 1
        """
    ).fetchall()
    return [
        {
            "q": int(row[0]),
            "mean_pct": round(float(row[1]), 4),
            "median_pct": round(float(row[2]), 4),
            "avg_names": float(row[3] or 0),
            "periods": int(row[4] or 0),
        }
        for row in rows
    ]


def _aligned(direction: int, ic_mean: float) -> Optional[bool]:
    if direction == 0 or ic_mean == 0:
        return None
    return (direction > 0) == (ic_mean > 0)


# ------------------------------------------------------------ incremental IC
def _panel_frame(conn) -> pd.DataFrame:
    """One row per (date, symbol) with the controls used for residualisation."""
    st_filter = _st_filter(conn)
    return conn.execute(
        f"""
        SELECT t.trade_date, t.symbol, t.industry, t.total_mv, t.turnover_rate,
               t.ret20, f.fwd
        FROM bt_feat t
        JOIN bt_fwd f ON f.symbol = t.symbol AND f.trade_date = t.trade_date
        WHERE t.asset_type = 'stock' {st_filter} AND f.fwd IS NOT NULL
        """
    ).df()


def _incremental(
    conn, factor: library.Factor, panel: pd.DataFrame, raw_ic_mean: float
) -> dict[str, Any]:
    """IC of the factor after stripping size, turnover, momentum and industry.

    A raw IC mostly says "this factor is a size or liquidity proxy". What matters
    for a new import is whether anything is left once those are regressed out.
    """
    table = "bt_feat" if factor.source == "panel" else EXTERNAL_TABLES[factor.source]
    values = conn.execute(
        f'SELECT trade_date, symbol, "{factor.name}" AS v FROM {table}'
    ).df()
    frame = panel.merge(values, on=["trade_date", "symbol"], how="inner")
    frame = frame.dropna(subset=["v", "fwd", "total_mv", "turnover_rate", "ret20"])
    frame["size"] = np.log(frame["total_mv"].clip(lower=1.0))

    ics = []
    for _, block in frame.groupby("trade_date", sort=True):
        value = _residual_ic(block)
        if value is not None and math.isfinite(value):
            ics.append(value)
    if len(ics) < MIN_DATES:
        return {
            "n_dates": len(ics),
            "ic_mean": None,
            "icir": None,
            "t_stat": None,
            "passed": False,
            "reason": f"残差 IC 只有 {len(ics)} 期，样本不足",
        }
    mean = float(np.mean(ics))
    std = float(np.std(ics)) if len(ics) > 1 else 0.0
    icir = mean / std if std else 0.0
    same_sign = (mean > 0) == (raw_ic_mean > 0)
    strength = abs(mean) * 10.0 if std == 0 else abs(icir)
    passed = bool(abs(strength) >= INCREMENTAL_THRESHOLD and same_sign)
    if passed:
        reason = "扣除规模/换手/动量与行业后仍有信息"
    elif not same_sign:
        reason = "残差方向与原始方向相反"
    else:
        reason = f"残差 |ICIR| < {INCREMENTAL_THRESHOLD}"
    return {
        "n_dates": len(ics),
        "ic_mean": round(mean, 4),
        "icir": round(icir, 4),
        "t_stat": round(icir * math.sqrt(len(ics)), 2),
        "passed": passed,
        "reason": reason,
    }


def _residual_ic(block: pd.DataFrame) -> Optional[float]:
    if len(block) < MIN_CROSS_SECTION:
        return None
    v = block["v"].rank().to_numpy(dtype=float)
    r = block["fwd"].rank().to_numpy(dtype=float)
    controls = np.column_stack(
        [block[column].rank().to_numpy(dtype=float)
         for column in ("size", "turnover_rate", "ret20")]
    )
    codes = block["industry"].fillna("NA").astype("category").cat.codes.to_numpy()
    counts = np.bincount(codes)

    def demean(values: np.ndarray) -> np.ndarray:
        sums = np.bincount(codes, weights=values)
        return values - (sums / counts)[codes]

    v = demean(v)
    r = demean(r)
    controls = np.column_stack(
        [demean(controls[:, index]) for index in range(controls.shape[1])]
    )
    design = np.column_stack([np.ones(len(v)), controls])
    beta, *_ = np.linalg.lstsq(design, v, rcond=None)
    residual = v - design @ beta
    if residual.std() < 1e-9:
        # 因子完全由控制变量解释（典型：市值的单调变换）→ 没有增量信息
        return 0.0
    if r.std() == 0:
        return None
    return float(np.corrcoef(residual, r)[0, 1])
