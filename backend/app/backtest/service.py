"""Backtest orchestration: spec → panel → simulation.

Everything that touches the panel happens inside **one** DuckDB connection, so the
cross-section, the bars used for fills and the benchmark all describe the same
snapshot of the database. The simulation itself is pure Python.

回测不落库：每次运行都用同一份面板 + 同一份参数重算，结果直接返回给调用方。
"""

from __future__ import annotations

import threading
import time
from datetime import date
from typing import Any, Optional

from app.backtest import budget, data, engine, features
from app.backtest import spec as spec_module
from app.data import store as panel
from app.data import fingerprint
from app.fees import COMMISSION_MIN, COMMISSION_RATE, LOT, STAMP_RATE, TRANSFER_RATE
from app.screener import query as screen_query

# DuckDB allows a single writer; two simultaneous backtests from the UI would
# otherwise collide on the temporary feature table.
RUN_LOCK = threading.Lock()
_BUDGET_CURVES_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}

MIN_SIGNALS = 3


class BacktestError(spec_module.BacktestError):
    """Kept as one name for the router: spec and runtime errors are both 400."""


def panel_bounds() -> tuple[Optional[date], Optional[date], int]:
    with panel.session(read_only=True) as conn:
        row = conn.execute(
            "SELECT MIN(trade_date), MAX(trade_date), COUNT(DISTINCT symbol) FROM daily"
        ).fetchone()
    if not row or row[1] is None:
        return None, None, 0
    return row[0], row[1], int(row[2] or 0)


def meta() -> dict[str, Any]:
    first, last, symbols = panel_bounds()
    described = spec_module.describe()
    described["budget_profiles"] = budget.profile_catalog()
    described["panel"] = {
        "start": first.isoformat() if first else None,
        "end": last.isoformat() if last else None,
        "symbols": symbols,
    }
    described["fees"] = {
        "commission_rate": COMMISSION_RATE,
        "commission_min": COMMISSION_MIN,
        "stamp_rate": STAMP_RATE,
        "transfer_rate": TRANSFER_RATE,
        "lot": LOT,
        "settlement": "信号日收盘计算，次日开盘成交",
    }
    described["screener_fields"] = len(screen_query.field_catalog())
    return described


def run(payload: dict[str, Any], *, context: Optional["Batch"] = None,
        with_comparisons: bool = True) -> dict[str, Any]:
    first, last, _ = panel_bounds()
    spec, warnings = spec_module.from_dict(payload, first, last)
    source_run_id = _source_run(payload.get("source_run_id"))
    result = execute(spec, warnings, source_run_id=source_run_id,
                     context=context, with_comparisons=with_comparisons)
    return result


class Batch:
    """批量回测里复用"与策略无关"的重活：特征物化、市场预算、基准。

    这三样只取决于 ``(窗口起点, 终点, 调仓周期, 预算模式)``，而一批 80 条策略
    通常只有 3 个调仓周期 × 2 个窗口。以前每条策略都重算一遍，整批 60–75 分钟；
    共享后特征只建 6 次左右。

    用法::

        with Batch() as batch:
            for payload in payloads:
                run(payload, context=batch, with_comparisons=False)
    """

    def __init__(self) -> None:
        self._session = None
        self.conn = None
        self._features: Optional[tuple] = None
        self._budgets: dict[tuple, dict] = {}
        self._benchmark: dict[tuple, tuple] = {}

    def __enter__(self) -> "Batch":
        self._session = panel.session(read_only=True)
        self.conn = self._session.__enter__()
        return self

    def __exit__(self, *exc_info) -> bool:
        result = self._session.__exit__(*exc_info) if self._session else False
        self._session = self.conn = None
        return bool(result)

    def prepare(self, spec, days, signals):
        """确保当前窗口的特征与预算就绪；返回 ``(budgets, benchmark, endpoints)``。"""
        key = (spec.start, spec.end, spec.rebalance)
        if self._features != key:
            # 临时表在同一连接里只能有一份，所以调用方要把同键的策略排在一起
            features.build(self.conn, signals, spec.end)
            self._features = key
        bkey = (spec.start, spec.end, spec.rebalance, spec.budget_mode, spec.fixed_cap_pct)
        if bkey not in self._budgets:
            self._budgets[bkey] = (
                budget.historical(self.conn, signals, spec.budget_mode)
                if spec.budget_mode != "fixed" else budget.fixed(signals, spec.fixed_cap_pct)
            )
        kkey = (spec.benchmark, days[0], days[-1])
        if kkey not in self._benchmark:
            bench = data.load_benchmark(self.conn, spec.benchmark, days)
            endpoints = self.conn.execute(
                "SELECT COUNT(DISTINCT trade_date) FROM index_daily "
                "WHERE ts_code = ? AND trade_date IN (?, ?) AND close > 0",
                [spec.benchmark, days[0], days[-1]],
            ).fetchone()[0] == 2
            self._benchmark[kkey] = (bench, endpoints)
        bench, endpoints = self._benchmark[kkey]
        return self._budgets[bkey], bench, endpoints


def compare_budgets(payload: dict[str, Any]) -> dict[str, Any]:
    """Daily position-cap curves for v4 / v5 / v5-two-day confirmation.

    This does not run a stock strategy. It only answers how the market-level
    position budget changed day by day, so no query/picks/bars are needed.
    """
    first, last, _ = panel_bounds()
    start = payload.get("start")
    end = payload.get("end")
    end_day = date.fromisoformat(str(end)) if end else last
    start_day = date.fromisoformat(str(start)) if start else end_day.replace(
        year=end_day.year - 2
    )
    if start_day >= end_day:
        raise BacktestError("仓位曲线区间为空")
    cache_key = (start_day.isoformat(), end_day.isoformat())
    cached = _BUDGET_CURVES_CACHE.get(cache_key)
    if cached and time.time() - cached[0] < 3600:
        return cached[1]
    days = panel.get_trade_days(start_day, end_day)
    if len(days) < 20:
        raise BacktestError("区间内交易日太少，无法计算仓位曲线")
    modes = [
        ("market_v4", "v4 · 趋势优先、量能确认"),
        ("market_v5", "v5 · 量能优先"),
        ("market_v5_2d", "v5 · 升仓两日确认"),
    ]
    with panel.session(read_only=True) as conn:
        raw = budget.historical_many(
            conn,
            days,
            {mode: budget.VERSION_WEIGHTS[mode] for mode, _ in modes},
            budget.CAPS["market_v5"],
        )
    curves = []
    for key, label in modes:
        snapshots = raw.get(key, {})
        curves.append(
            {
                "key": key,
                "label": label,
                "caps": [
                    {
                        "date": day.isoformat(),
                        "cap_pct": None if snapshots.get(day, {}).get("state") == "unavailable"
                        else snapshots.get(day, {}).get("cap_pct"),
                        "state": snapshots.get(day, {}).get("state"),
                    }
                    for day in days
                ],
            }
        )
    result = {
        "start": days[0].isoformat(),
        "end": days[-1].isoformat(),
        "dates": [day.isoformat() for day in days],
        "curves": curves,
    }
    _BUDGET_CURVES_CACHE[cache_key] = (time.time(), result)
    return result


def _source_run(raw: Any) -> Optional[int]:
    """Optional link back to the research run this backtest came from."""
    if raw in (None, ""):
        return None
    try:
        run_id = int(raw)
    except (TypeError, ValueError) as exc:
        raise BacktestError(f"source_run_id 必须是整数：{raw}") from exc
    from app.agents import store as agent_store

    if agent_store.get_run(run_id) is None:
        raise BacktestError(f"推演 #{run_id} 不存在")
    return run_id


def execute(spec, warnings: list[str], source_run_id: Optional[int] = None, *,
            context: Optional[Batch] = None,
            with_comparisons: bool = True) -> dict[str, Any]:
    days = panel.get_trade_days(spec.start, spec.end)
    if len(days) < 20:
        raise BacktestError("区间内交易日太少，无法回测")
    signals = engine.schedule(days, spec.rebalance)
    if len(signals) < MIN_SIGNALS:
        raise BacktestError(
            f"按 {spec.rebalance} 日调仓只能得到 {len(signals)} 次调仓，"
            "请放宽区间或缩短调仓周期"
        )

    with RUN_LOCK:
        if context is not None:
            # 批量：特征/预算/基准按 (窗口, 调仓周期, 预算模式) 复用，读取走只读连接
            conn = context.conn
            budgets, benchmark, benchmark_endpoints = context.prepare(spec, days, signals)
            picks = _pick_rows(conn, spec, signals, warnings)
            coverage = features.coverage(conn)
            bars, limits = _load_quotes(conn, picks, days, spec.end)
        else:
            # 单次：只读连接（DuckDB 允许临时表），不再独占写锁
            with panel.session(read_only=True) as conn:
                features.build(conn, signals, spec.end)
                budgets = (budget.historical(conn, signals, spec.budget_mode)
                           if spec.budget_mode != "fixed"
                           else budget.fixed(signals, spec.fixed_cap_pct))
                picks = _pick_rows(conn, spec, signals, warnings)
                coverage = features.coverage(conn)
                bars, limits = _load_quotes(conn, picks, days, spec.end)
                benchmark = data.load_benchmark(conn, spec.benchmark, days)
                benchmark_endpoints = conn.execute(
                    "SELECT COUNT(DISTINCT trade_date) FROM index_daily "
                    "WHERE ts_code = ? AND trade_date IN (?, ?) AND close > 0",
                    [spec.benchmark, days[0], days[-1]],
                ).fetchone()[0] == 2

    _add_warnings(warnings, spec, picks, coverage, benchmark)
    inputs = (spec, days, picks, bars, limits, benchmark)
    simulated = engine.simulate(*inputs, warnings, budgets)
    comparisons = []
    # 批量打分只要 metrics；固定/等仓位对照是给手动回测看的，跳过能省 13 次回放。
    if with_comparisons and spec.budget_mode != "fixed":
        missing = sum(b["state"] == "unavailable" for b in budgets.values())
        if missing:
            warnings.append(f"{missing}/{len(signals)} 期市场数据不足，按零预算回放，不计作主动避险。")
        def replay_at(cap):
            return engine.simulate(*inputs, [], budget.fixed(signals, cap))

        full = replay_at(100)
        # A fixed cap is not the realised exposure (empty periods, lots, etc.).
        # Match realised mean exposure, not the nominal cap. Discrete lots may
        # prevent an exact match, so retain the closest observed run and show both.
        target = simulated["metrics"]["exposure_pct"]
        lo, hi = 0., 100.
        best_cap, best = hi, full
        for _ in range(12):
            cap = 0. if target == 0 else (lo + hi) / 2
            trial = replay_at(cap)
            actual = trial["metrics"]["exposure_pct"]
            if abs(actual - target) < abs(best["metrics"]["exposure_pct"] - target):
                best_cap, best = cap, trial
            if abs(actual - target) <= 0.03 or target == 0:
                break
            if actual < target:
                lo = cap
            else:
                hi = cap
        for label, cap, replay in [("固定 100%", 100, full), ("近似等平均仓位（事后）", best_cap, best)]:
            comparisons.append({"label": label, "cap_pct": cap, "metrics": replay["metrics"],
                                "nav": [p["nav"] for p in replay["nav"]]})

    result: dict[str, Any] = {
        "title": spec.title or spec.query.title or "选股条件回测",
        "spec": spec.to_dict(),
        "coverage": coverage,
        "comparisons": comparisons,
        "metrics": simulated["metrics"],
        "benchmark_endpoints": benchmark_endpoints,
        "nav": simulated["nav"],
        "periods": simulated["periods"],
        "trades": simulated["trades"],
        "warnings": warnings,
        "source_run_id": source_run_id,
        # 数据指纹：同一窗口、同一参数下，指纹不同就说明数据被改过，结果不可比。
        "fingerprint": fingerprint.window(spec.start, spec.end)["digest"],
    }
    return result


def _pick_rows(conn, spec, signals, warnings: list[str]):
    picks = features.select_picks(conn, spec.query, spec.top_n)
    if spec.empty_signal_policy == "rebalance":
        if len(picks) < len(signals):
            warnings.append("本次按全部调仓日回放：空名单也调仓；旧版固定回测会跳过这些日期。")
        picks = {d: picks.get(d, []) for d in signals}
    return picks


def _load_quotes(conn, picks, days, end):
    symbols = {item["symbol"] for rows in picks.values() for item in rows}
    ts_codes = {item["ts_code"] for rows in picks.values() for item in rows}
    return (data.load_bars(conn, symbols, days[0], end),
            data.load_limits(conn, ts_codes, days[0], end))


def _add_warnings(
    warnings: list[str],
    spec,
    picks: dict[date, list[dict[str, Any]]],
    coverage: dict[str, Any],
    benchmark: dict[date, float],
) -> None:
    total = sum(len(rows) for rows in picks.values())
    if total == 0:
        warnings.append("所有调仓日都没有符合条件的标的，策略全程空仓")
    shares = coverage.get("shares") or {}
    if shares.get("fin", 1) < 0.5:
        warnings.append(
            f"财务字段覆盖率仅 {shares.get('fin', 0) * 100:.0f}%，依赖 ROE/成长的筛选在早期日期会被大量跳过"
        )
    if not benchmark:
        warnings.append(f"基准 {spec.benchmark} 没有行情，超额收益无法计算")
    if coverage.get("dates", 0) and coverage["dates"] < 6:
        warnings.append(f"只有 {coverage['dates']} 个调仓截面，统计意义有限，建议拉长区间")
