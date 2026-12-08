"""Monthly/weekly pure-factor portfolio backtests.

This is a research backtest, not the execution engine: it selects the top N names
at each rebalance close and earns the next-open-to-next-rebalance-open return.
Costs are charged as a round-trip bps on the full portfolio at each rebalance.
The executable path for real orders remains ``backtest.engine``.
"""

from __future__ import annotations

import json
import math
import warnings
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any, Optional

import numpy as np
import pandas as pd

from app import exits as exit_rules
from app.backtest import data as backtest_data
from app.backtest import engine as backtest_engine
from app.backtest import features
from app.data import store
from app.db import now_iso
from app.factor import dsl, panel, production, zoo


class PortfolioError(ValueError):
    """A factor portfolio could not be built."""


def _factors(names: list[str]) -> list[dict[str, Any]]:
    output = []
    for name in names:
        if name in production.BY_NAME:
            factor = production.BY_NAME[name]
            output.append({
                "name": name,
                "direction": factor.direction,
                "ast": dsl.validate(dsl.parse(factor.formula)),
            })
            continue
        row = zoo.get(name)
        if row is None:
            raise PortfolioError(f"未知因子 {name}")
        output.append({
            "name": name,
            "direction": int(row["direction"]),
            "ast": dsl.validate(json.loads(row["formula_json"])),
        })
    return output


def _zscore_rows(values: np.ndarray) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        mean = np.nanmean(values, axis=1, keepdims=True)
        std = np.nanstd(values, axis=1, keepdims=True, ddof=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(std > 1e-12, (values - mean) / std, np.nan)


def _composite(panel_data: panel.dsl.Panel, factors: list[dict[str, Any]]) -> np.ndarray:
    pieces = []
    for factor in factors:
        values = dsl.evaluate(factor["ast"], panel_data)
        values = _zscore_rows(values) * (1 if factor["direction"] >= 0 else -1)
        pieces.append(values)
    stacked = np.stack(pieces, axis=0)
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        return np.nanmean(stacked, axis=0)


def _drawdown(equity: np.ndarray) -> float:
    peak = np.maximum.accumulate(equity)
    with np.errstate(divide="ignore", invalid="ignore"):
        drawdown = np.where(peak > 0, equity / peak - 1.0, 0.0)
    return float(np.nanmin(drawdown))


def _stats(
    equity: np.ndarray,
    periods: int,
    benchmark: Optional[np.ndarray],
    periods_per_year: float = 12.0,
) -> dict[str, Any]:
    if len(equity) < 2:
        raise PortfolioError("组合期数太少")
    returns = np.diff(equity) / equity[:-1]
    years = periods / periods_per_year
    total = float(equity[-1] / equity[0] - 1.0)
    cagr = float((equity[-1] / equity[0]) ** (1 / years) - 1.0) if years > 0 else 0.0
    volatility = (
        float(np.nanstd(returns, ddof=1) * math.sqrt(periods_per_year))
        if len(returns) > 1 else 0.0
    )
    sharpe = (
        float(np.nanmean(returns) * periods_per_year / volatility)
        if volatility > 0 else 0.0
    )
    stats = {
        "total_return": round(total, 4),
        "cagr": round(cagr, 4),
        "volatility": round(volatility, 4),
        "sharpe": round(sharpe, 3),
        "max_drawdown": round(_drawdown(equity), 4),
        "win_rate": round(float((returns > 0).mean()) if len(returns) else 0.0, 4),
        "periods": int(periods),
    }
    if benchmark is not None and len(benchmark) == len(equity):
        excess = float((equity[-1] / equity[0]) - (benchmark[-1] / benchmark[0]))
        stats["excess_total"] = round(excess, 4)
    return stats


def _regime_metrics(
    dates: list[date], equity: list[float], benchmark: dict[date, float]
) -> dict[str, Any]:
    """Split period returns by a simple benchmark trend regime."""
    if len(equity) < 4 or not benchmark:
        return {}
    def close_for(day: Any) -> Optional[float]:
        if isinstance(day, str):
            try:
                day = date.fromisoformat(day[:10])
            except ValueError:
                return None
        return benchmark.get(day)

    closes = [close_for(day) for day in dates]
    buckets: dict[str, list[float]] = {"bull": [], "bear": [], "range": []}
    for index in range(1, len(equity)):
        lookback = max(0, index - 6)
        start = closes[lookback]
        end = closes[index]
        if start is None or end is None or start <= 0:
            continue
        trend = end / start - 1.0
        regime = "bull" if trend > 0.05 else ("bear" if trend < -0.05 else "range")
        previous = equity[index - 1]
        if previous > 0:
            buckets[regime].append(equity[index] / previous - 1.0)
    output = {}
    for regime, returns in buckets.items():
        if not returns:
            continue
        output[regime] = {
            "periods": len(returns),
            "avg_return": round(float(np.mean(returns)), 4),
            "win_rate": round(float(np.mean(np.asarray(returns) > 0)), 4),
        }
    return output


def _engine_simulate(
    conn,
    *,
    days: list[date],
    grid: list[date],
    loaded,
    values: np.ndarray,
    eligible: np.ndarray,
    top_n: int,
    cost_bps: float,
) -> dict[str, Any]:
    """Run the same portfolio through the real backtest engine.

    This is what makes the factor backtest consistent with the rest of the
    project: next-open fills, T+1, limit-up/down, suspension, fees and lots all
    come from ``backtest.engine`` instead of a parallel approximation.
    """
    meta_rows = conn.execute(
        "SELECT symbol, ts_code, name FROM symbols"
    ).fetchall()
    meta = {
        str(row[0]): {"ts_code": str(row[1] or row[0]), "name": row[2] or str(row[0])}
        for row in meta_rows
    }
    picks_by_signal: dict[date, list[dict[str, Any]]] = {}
    selected: set[str] = set()
    for index, day in enumerate(grid):
        row = values[index]
        valid = np.isfinite(row) & eligible[index]
        if int(valid.sum()) < top_n:
            picks_by_signal[day] = []
            continue
        chosen = np.argsort(-row[valid])[:top_n]
        picks = []
        for position in chosen:
            symbol = loaded.symbols[np.where(valid)[0][position]]
            info = meta.get(symbol, {"ts_code": symbol, "name": symbol})
            picks.append({
                "symbol": symbol,
                "ts_code": info["ts_code"],
                "name": info["name"],
            })
            selected.add(symbol)
        picks_by_signal[day] = picks
    if not selected:
        raise PortfolioError("所有调仓日都没有可投资的标的")

    bars = backtest_data.load_bars(conn, selected, days[0], days[-1])
    ts_codes = {meta.get(symbol, {}).get("ts_code", symbol) for symbol in selected}
    limits = (
        backtest_data.load_limits(conn, ts_codes, days[0], days[-1])
        if store.table_exists(conn, "stk_limit") else {}
    )
    bench = backtest_data.load_benchmark(conn, "000300.SH", days)
    spec = SimpleNamespace(
        slippage_bps=max(0.0, float(cost_bps) / 2.0),
        fill="open",
        initial_cash=1_000_000.0,
        exits=exit_rules.EMPTY,
        empty_signal_policy="rebalance",
        top_n=top_n,
        title="factor portfolio",
    )
    warnings: list[str] = []
    simulated = backtest_engine.simulate(
        spec, days, picks_by_signal, bars, limits, bench, warnings
    )
    metrics = dict(simulated["metrics"])
    nav_rows = simulated["nav"]
    equity = [float(item["nav"]) for item in nav_rows]
    period_returns = []
    for previous, current in zip(equity, equity[1:]):
        period_returns.append(current / previous - 1.0 if previous else 0.0)
    metrics.update({
        "total_return": metrics.get("total_return_pct", 0.0) / 100.0,
        "cagr": metrics.get("cagr_pct", 0.0) / 100.0,
        "volatility": metrics.get("volatility_pct", 0.0) / 100.0,
        "max_drawdown": metrics.get("max_drawdown_pct", 0.0) / 100.0,
        "excess_total": metrics.get("excess_cagr_pct", 0.0) / 100.0,
        "win_rate": metrics.get("hit_rate_pct", 0.0) / 100.0,
        "avg_turnover": metrics.get("turnover_pct", 0.0) / 100.0,
        "warnings": warnings,
        "engine": "backtest.engine",
    })
    nav_by_date: dict[date, float] = {}
    for item in nav_rows:
        day = item.get("trade_date")
        if isinstance(day, str):
            try:
                day = date.fromisoformat(day[:10])
            except ValueError:
                continue
        if isinstance(day, date):
            nav_by_date[day] = float(item.get("nav") or 0.0)
    regime_dates = [day for day in grid if day in nav_by_date]
    regime_equity = [nav_by_date[day] for day in regime_dates]
    regimes = _regime_metrics(regime_dates, regime_equity, bench)
    if regimes:
        metrics["regimes"] = regimes
    return {
        "metrics": metrics,
        "equity": equity,
        "period_returns": period_returns,
        "dates": [item["trade_date"] for item in nav_rows],
    }


def backtest(
    factors: list[str],
    *,
    rebalance: int = 20,
    top_n: int = 30,
    start: Optional[date] = None,
    end: Optional[date] = None,
    cost_bps: float = 20.0,
    composite: bool = False,
    persist: bool = True,
) -> dict[str, Any]:
    if not factors:
        raise PortfolioError("至少需要一个因子")
    if rebalance not in (5, 10, 20, 60):
        raise PortfolioError("调仓周期只能是 5 / 10 / 20 / 60")
    if not 5 <= top_n <= 100:
        raise PortfolioError("top_n 必须在 5...100")

    specs = _factors(factors)
    zoo.init_schema()
    with store.session() as conn:
        latest = end or conn.execute("SELECT MAX(trade_date) FROM daily").fetchone()[0]
        if latest is None:
            raise PortfolioError("面板没有行情")
        end = latest
        start = start or (end - timedelta(days=365 * 3))
        days = [
            row[0] for row in conn.execute(
                "SELECT cal_date FROM calendar WHERE is_open AND cal_date BETWEEN ? AND ? "
                "ORDER BY cal_date",
                [start, end],
            ).fetchall()
        ]
        if len(days) < rebalance * 4 + 5:
            raise PortfolioError("区间太短，至少需要 4 个调仓期")
        grid = days[::rebalance]
        features.build(conn, grid, end)
        loaded = panel.load_bt_feat(conn, grid)
        forward = panel.forward_returns(conn, loaded.dates, loaded.symbols, rebalance)

        if composite:
            values = _composite(loaded, specs)
        else:
            values = dsl.evaluate(specs[0]["ast"], loaded)
            if specs[0]["direction"] < 0:
                values = -values

        # Tradability filters. Without these the top of a reversal factor is
        # dominated by ST / illiquid names, which is not an investable portfolio.
        eligible = np.zeros(values.shape, dtype=bool)
        try:
            names = conn.execute(
                "SELECT trade_date, symbol, name FROM bt_feat "
                f"WHERE trade_date IN ({', '.join('?' for _ in grid)}) AND asset_type = 'stock'",
                grid,
            ).df()
            bad = names["name"].fillna("").str.upper().str.contains("ST")
            names = names[~bad]
            allowed = set(zip(pd.to_datetime(names["trade_date"]), names["symbol"]))
            for i, day in enumerate(loaded.dates):
                stamp = pd.Timestamp(day)
                for j, symbol in enumerate(loaded.symbols):
                    eligible[i, j] = (stamp, symbol) in allowed
        except Exception:  # noqa: BLE001 - fall back to the factor's own coverage
            eligible[:, :] = True
        if "amount" in loaded.fields:
            eligible &= np.isfinite(loaded.fields["amount"]) & (loaded.fields["amount"] >= 5e7)
        if "close" in loaded.fields:
            eligible &= np.isfinite(loaded.fields["close"]) & (loaded.fields["close"] >= 2.0)

        try:
            simulated = _engine_simulate(
                conn,
                days=days,
                grid=grid,
                loaded=loaded,
                values=values,
                eligible=eligible,
                top_n=top_n,
                cost_bps=cost_bps,
            )
            equity = simulated["equity"]
            period_returns = simulated["period_returns"]
            stats = simulated["metrics"]
            result_dates = simulated["dates"]
        except Exception as exc:  # noqa: BLE001 - keep a research fallback
            # The fallback is deliberately labelled: it is not the executable
            # engine, and its only job is to keep research usable when a panel
            # (e.g. stk_limit) is temporarily incomplete.
            equity = [1.0]
            turnover = []
            period_returns = []
            result_dates = [day.isoformat() for day in grid]
            for index in range(len(grid) - 1):
                row = values[index]
                future = forward[index]
                valid = np.isfinite(row) & np.isfinite(future) & eligible[index]
                if int(valid.sum()) < top_n:
                    period_returns.append(0.0)
                    equity.append(equity[-1])
                    turnover.append(0.0)
                    continue
                chosen = np.argsort(-row[valid])[:top_n]
                selected = future[valid][chosen]
                gross = float(np.nanmean(selected))
                net = gross - float(cost_bps) / 10_000.0
                period_returns.append(net)
                equity.append(equity[-1] * (1.0 + net))
                turnover.append(1.0)
            stats = _stats(
                np.asarray(equity), len(grid) - 1, None,
                periods_per_year=252.0 / float(rebalance),
            )
            stats.update({
                "engine": "simplified-fallback",
                "warnings": [f"engine.simulate 回退：{type(exc).__name__}: {exc}"],
                "avg_turnover": round(float(np.mean(turnover)) if turnover else 0.0, 3),
            })
        stats.update({
            "factors": [spec["name"] for spec in specs],
            "rebalance": rebalance,
            "top_n": top_n,
            "cost_bps": cost_bps,
            "composite": composite,
        })
        payload = {
            "metrics": stats,
            "equity": [round(float(value), 6) for value in equity],
            "period_returns": [round(float(value), 6) for value in period_returns],
            "dates": result_dates,
        }
        if persist:
            from app.db import connection as sqlite_connection

            with sqlite_connection() as db:
                db.execute(
                    "INSERT INTO factor_portfolios(factor_name, rebalance, top_n, start_date, "
                    "end_date, metrics_json, equity_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "+".join(factors) if composite else factors[0],
                        rebalance, top_n, grid[0].isoformat(), grid[-1].isoformat(),
                        json.dumps(stats, ensure_ascii=False),
                        json.dumps(payload["equity"]),
                        now_iso(),
                    ),
                )
        return payload
