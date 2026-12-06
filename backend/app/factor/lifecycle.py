"""Automatic factor lifecycle: validated -> watch -> champion -> retired.

No manual approval is required. Every transition is written to ``factor_events``
with the metric snapshot, and a factor is never retired on a single bad print:
it must be in the zoo for the configured cooling-off period.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from app.db import connection, now_iso
from app.factor import portfolio, zoo

WATCH_DAYS = 56          # 8 weeks
RETIRE_DAYS = 180        # 6 months without a qualifying portfolio
MIN_PERIODS = 12


def _age_days(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - parsed).total_seconds() / 86400.0


def latest_portfolio(name: str) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT metrics_json FROM factor_portfolios WHERE factor_name = ? "
            "ORDER BY id DESC LIMIT 1",
            (name,),
        ).fetchone()
    return json.loads(row["metrics_json"]) if row else None


def latest_metrics(name: str, window: str = "oos") -> Optional[dict[str, Any]]:
    rows = zoo.metrics(name, window=window, limit=1)
    return rows[0]["metrics"] if rows else None


def manage_all(*, rebalance: int = 20, top_n: int = 30) -> dict[str, Any]:
    """Run one management pass over every factor currently in the zoo.

    Validated factors get one portfolio watch; watching factors refresh their
    paper metrics; the final ``review`` applies the normal automatic transitions.
    Candidate/rejected/retired rows are checked but not re-activated.
    """
    zoo.init_schema()
    actions: list[dict[str, Any]] = []
    for row in zoo.list_factors():
        name = row["name"]
        status = row["status"]
        try:
            if status == "validated":
                result = watch(name, rebalance=rebalance, top_n=top_n)
                actions.append({"name": name, "action": "watch", "status": result.get("status"),
                                "reason": result.get("reason", "portfolio checked")})
            elif status == "watch":
                actions.append({"name": name, "action": "refresh"})
            elif status == "champion":
                actions.append({"name": name, "action": "review"})
        except Exception as exc:  # noqa: BLE001 - one factor must not stop the batch
            actions.append({"name": name, "action": "error",
                            "reason": f"{type(exc).__name__}: {exc}"})
    updated = update_watch()
    review_result = review()
    return {
        "checked": len(zoo.list_factors()),
        "actions": actions,
        "watch_updated": updated.get("updated", []),
        "decisions": review_result.get("decisions", []),
    }


def review() -> dict[str, Any]:
    """Apply the automatic transitions and return a decision log."""
    zoo.init_schema()
    decisions: list[dict[str, Any]] = []
    for row in zoo.list_factors():
        name = row["name"]
        status = row["status"]
        metrics = latest_metrics(name, "oos") or {}
        icir = metrics.get("icir")
        portfolio_metrics = latest_portfolio(name)
        excess = (portfolio_metrics or {}).get("excess_total")
        periods = (portfolio_metrics or {}).get("periods") or 0

        if status == "validated":
            if excess is not None and excess > 0 and periods >= MIN_PERIODS:
                zoo.set_status(
                    name, "watch",
                    f"自动转观察：组合超额 {excess:+.2%}，{periods} 期",
                    metrics=portfolio_metrics, actor="auto:lifecycle",
                )
                decisions.append({"name": name, "action": "watch", "reason": "portfolio positive"})
            continue

        if status == "watch":
            age = _age_days(row.get("promoted_at"))
            if age is not None and age >= RETIRE_DAYS and abs(float(icir or 0.0)) < 0.05:
                zoo.set_status(
                    name, "retired",
                    f"观察 {age:.0f} 天且 OOS ICIR {float(icir or 0):+.3f}，自动退役",
                    metrics=metrics, actor="auto:lifecycle",
                )
                decisions.append({"name": name, "action": "retired", "reason": "decayed"})
            elif (age is not None and age >= WATCH_DAYS
                    and excess is not None and excess > 0 and periods >= MIN_PERIODS):
                zoo.set_status(
                    name, "champion",
                    f"观察 {age:.0f} 天，组合超额 {excess:+.2%}",
                    metrics=portfolio_metrics, actor="auto:lifecycle",
                )
                try:
                    from app.factor import daily

                    daily.materialize(name)
                except Exception as exc:  # noqa: BLE001 - promotion is still recorded
                    zoo.event(
                        name, "champion", "champion",
                        f"晋级已记录，但日频 materialize 失败：{type(exc).__name__}: {exc}",
                        metrics=portfolio_metrics, actor="auto:lifecycle",
                    )
                decisions.append({"name": name, "action": "champion", "reason": "watch passed"})
            continue

        if status == "champion":
            if icir is not None and abs(float(icir)) < 0.10:
                zoo.set_status(
                    name, "watch",
                    f"OOS ICIR 降至 {float(icir):+.3f}，先降观察",
                    metrics=metrics, actor="auto:lifecycle",
                )
                decisions.append({"name": name, "action": "demote", "reason": "icir decay"})
            continue

    return {"decisions": decisions, "checked": len(zoo.list_factors())}


def watch(name: str, *, rebalance: int = 20, top_n: int = 30) -> dict[str, Any]:
    """Run the portfolio once and enter the paper-watch table."""
    if zoo.get(name) is None:
        raise ValueError(f"未知因子 {name}")
    result = portfolio.backtest([name], rebalance=rebalance, top_n=top_n)
    metrics = result["metrics"]
    excess = metrics.get("excess_total")
    if excess is None or excess <= 0:
        zoo.event(
            name, zoo.get(name)["status"] if zoo.get(name) else None, "validated",
            f"模拟观察未通过：组合超额 {excess if excess is not None else '缺失'}",
            metrics=metrics, actor="auto:paper",
        )
        return {"name": name, "status": "validated", "reason": "portfolio excess <= 0",
                "metrics": metrics}
    with connection() as conn:
        conn.execute(
            """
            INSERT INTO factor_watch(
                factor_name, start_date, rebalance, top_n, status, last_return,
                last_date, detail_json, updated_at
            ) VALUES (?, ?, ?, ?, 'watch', ?, ?, ?, ?)
            ON CONFLICT(factor_name) DO UPDATE SET
                status = 'watch',
                last_return = excluded.last_return,
                last_date = excluded.last_date,
                detail_json = excluded.detail_json,
                updated_at = excluded.updated_at
            """,
            (
                name, result["dates"][0], int(rebalance), int(top_n),
                metrics.get("excess_total"), result["dates"][-1],
                json.dumps(metrics, ensure_ascii=False), now_iso(),
            ),
        )
    zoo.set_status(name, "watch", "进入模拟观察", metrics=metrics, actor="auto:paper")
    return {"name": name, "status": "watch", "metrics": metrics}


def update_watch() -> dict[str, Any]:
    """Refresh the last portfolio result for every watching factor."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT factor_name, rebalance, top_n FROM factor_watch WHERE status = 'watch'"
        ).fetchall()
    updated = []
    for row in rows:
        name = row["factor_name"]
        try:
            result = portfolio.backtest(
                [name], rebalance=int(row["rebalance"]), top_n=int(row["top_n"])
            )
        except Exception:  # noqa: BLE001 - one bad factor must not stop the review
            continue
        with connection() as conn:
            conn.execute(
                "UPDATE factor_watch SET last_return = ?, last_date = ?, "
                "detail_json = ?, updated_at = ? WHERE factor_name = ?",
                (
                    result["metrics"].get("excess_total"), result["dates"][-1],
                    json.dumps(result["metrics"], ensure_ascii=False), now_iso(), name,
                ),
            )
        updated.append(name)
    return {"updated": updated}


def attribution(name: str, *, rebalance: int = 20, top_n: int = 30) -> dict[str, Any]:
    """A compact attribution summary for a factor portfolio."""
    result = portfolio.backtest([name], rebalance=rebalance, top_n=top_n, persist=False)
    return {
        "factor": name,
        "metrics": result["metrics"],
        "equity": result["equity"],
        "note": "研究口径：等权 TopN，扣往返成本；未计容量/冲击成本",
    }
