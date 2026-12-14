"""Automatic factor lifecycle: validated -> watch -> champion -> retired.

No manual approval is required. Every transition is written to ``factor_events``
with the metric snapshot, and a factor is never retired on a single bad print:
it must be in the zoo for the configured cooling-off period.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import numpy as np

from app.backtest import features
from app.data import store
from app.db import connection, now_iso
from app.factor import dsl, library, mining, panel, portfolio, zoo

WATCH_DAYS = 42          # fallback when rebalance is unknown
RETIRE_DAYS = 180        # fallback for slow factors
MIN_PERIODS = 12
WATCH_DAYS_BY_REBALANCE = {5: 28, 10: 28, 20: 42, 60: 84}
MIN_REVIEWS = 2
MIN_FORWARD_PERIODS = 1
MAX_METRIC_AGE_DAYS = 45
MIN_CHAMPION_SHARPE = 0.50
MAX_CHAMPION_DRAWDOWN = 0.35
MAX_CHAMPION_TURNOVER = 15.0   # annualized turnover ratio (1200% ≈ 12.0)


def _values_for(row: dict[str, Any], loaded) -> Optional[np.ndarray]:
    try:
        ast = dsl.validate(json.loads(row["formula_json"]))
        return dsl.evaluate(ast, loaded)
    except Exception:  # noqa: BLE001
        return None


def max_champion_correlation(name: str) -> tuple[float, str]:
    """Max |corr| with existing champion factors on a recent panel."""
    champions = [row for row in zoo.list_factors() if row.get("status") == "champion"]
    if not champions:
        return 0.0, ""
    candidate_row = zoo.get(name)
    if candidate_row is None:
        return 0.0, ""
    try:
        with store.session() as conn:
            latest = conn.execute("SELECT MAX(trade_date) FROM daily").fetchone()[0]
            if latest is None:
                return 0.0, ""
            days = [
                row[0] for row in conn.execute(
                    "SELECT cal_date FROM calendar WHERE is_open "
                    "AND cal_date BETWEEN ? AND ? ORDER BY cal_date",
                    [latest - timedelta(days=180), latest],
                ).fetchall()
            ]
            if len(days) < 10:
                return 0.0, ""
            grid = days[::5][-20:]
            features.build(conn, grid, latest)
            loaded = panel.load_bt_feat(conn, grid)
            candidate = _values_for(candidate_row, loaded)
            if candidate is None:
                return 0.0, ""
            best, best_name = 0.0, ""
            for row in champions:
                other = _values_for(row, loaded)
                if other is None:
                    continue
                mask = np.isfinite(candidate) & np.isfinite(other)
                if int(mask.sum()) < 100:
                    continue
                x, y = candidate[mask], other[mask]
                if float(np.std(x)) < 1e-12 or float(np.std(y)) < 1e-12:
                    continue
                corr = abs(float(np.corrcoef(x, y)[0, 1]))
                if np.isfinite(corr) and corr > best:
                    best, best_name = corr, row["name"]
            return best, best_name
    except Exception:  # noqa: BLE001 - correlation is an extra guard
        return 0.0, ""


def _champion_gate(portfolio_metrics: Optional[dict[str, Any]]) -> tuple[bool, str]:
    """Cost/risk-aware gate for watch -> champion."""
    if portfolio_metrics is None:
        return False, "缺少组合回测"
    excess = portfolio_metrics.get("excess_total")
    periods = int(portfolio_metrics.get("periods") or 0)
    if excess is None or excess <= 0:
        return False, "组合超额 <= 0"
    if periods < MIN_PERIODS:
        return False, f"组合期数不足（{periods}/{MIN_PERIODS}）"
    sharpe = portfolio_metrics.get("sharpe")
    if sharpe is None or float(sharpe) < MIN_CHAMPION_SHARPE:
        return False, f"Sharpe 不足（{float(sharpe or 0):.2f}/{MIN_CHAMPION_SHARPE:.2f}）"
    drawdown = abs(float(portfolio_metrics.get("max_drawdown") or 0.0))
    if drawdown > MAX_CHAMPION_DRAWDOWN:
        return False, f"最大回撤过大（{drawdown:.1%}）"
    turnover = portfolio_metrics.get("avg_turnover")
    if turnover is None:
        return False, "缺少换手数据"
    if float(turnover) > MAX_CHAMPION_TURNOVER:
        return False, f"换手过高（{float(turnover):.1%}）"
    return True, "通过成本/换手/回撤门槛"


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


def watch_days_for(rebalance: int) -> int:
    return WATCH_DAYS_BY_REBALANCE.get(int(rebalance), WATCH_DAYS)


def retire_days_for(rebalance: int) -> int:
    return 120 if int(rebalance) <= 10 else RETIRE_DAYS


def watch_state(name: str) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM factor_watch WHERE factor_name = ?", (name,)
        ).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["detail"] = json.loads(item.pop("detail_json") or "{}")
    return item


def _forward_gate(watch_row: Optional[dict[str, Any]]) -> tuple[bool, str]:
    if watch_row is None:
        return False, "尚未建立观察记录"
    periods = int(watch_row.get("forward_periods") or 0)
    excess = watch_row.get("forward_excess")
    if periods < MIN_FORWARD_PERIODS:
        return False, f"观察后样本不足（{periods}/{MIN_FORWARD_PERIODS} 期）"
    if excess is None or excess <= 0:
        return False, "观察后新增超额 <= 0"
    return True, "观察后新增超额为正"


def metric_age_days(name: str, window: str = "oos") -> Optional[float]:
    rows = zoo.metrics(name, window=window, limit=1)
    if not rows:
        return None
    return _age_days(rows[0].get("created_at"))


def factor_params(name: str) -> tuple[int, int]:
    """Evaluation params for a zoo factor: stored metrics first, then category defaults."""
    rows = zoo.metrics(name, window="oos", limit=1)
    if rows:
        rebalance = rows[0].get("rebalance")
        horizon = rows[0].get("horizon")
        if rebalance and horizon:
            return int(rebalance), int(horizon)
    row = zoo.get(name)
    if row is None:
        return 20, 20
    return library.recommended_params(str(row.get("category") or ""), name)


def reclassify_categories() -> int:
    """Move legacy auto-mined rows out of the generic ``自动挖掘`` category."""
    changed = 0
    for row in zoo.list_factors():
        old = str(row.get("category") or "")
        if old not in {"", "自动挖掘"}:
            continue
        category = mining.family_of(str(row.get("formula_text") or ""))
        if category and category != old:
            zoo.set_category(row["name"], category)
            changed += 1
    return changed


def _blocker(row: dict[str, Any], metrics: dict[str, Any],
             portfolio_metrics: Optional[dict[str, Any]],
             metric_age: Optional[float] = None,
             watch_row: Optional[dict[str, Any]] = None) -> str:
    status = row.get("status")
    age = _age_days(row.get("promoted_at"))
    icir = metrics.get("icir")
    rebalance = int(
        (watch_row or {}).get("rebalance")
        or metrics.get("rebalance")
        or 20
    )
    if status == "paused":
        return "已暂停管理"
    if status == "validated":
        if portfolio_metrics is None:
            return "尚未组合观察"
        if (portfolio_metrics.get("excess_total") or 0) <= 0:
            return "组合超额 <= 0"
        periods = int(portfolio_metrics.get("periods") or 0)
        if periods < MIN_PERIODS:
            return f"组合期数不足（{periods}/{MIN_PERIODS}）"
        return "可转 watch"
    if status == "watch":
        min_days = watch_days_for(rebalance)
        if age is None or age < min_days:
            return f"观察天数不足（{age or 0:.0f}/{min_days}）"
        reviews = int((watch_row or {}).get("review_count") or 0)
        if reviews < MIN_REVIEWS:
            return f"review 次数不足（{reviews}/{MIN_REVIEWS}）"
        if metric_age is None:
            return "缺少 OOS 指标"
        if metric_age > MAX_METRIC_AGE_DAYS:
            return f"OOS 指标过期（{metric_age:.0f}/{MAX_METRIC_AGE_DAYS} 天）"
        passed, reason = _champion_gate(portfolio_metrics)
        if not passed:
            return reason
        passed, reason = _forward_gate(watch_row)
        return "可晋级 champion" if passed else reason
    if status == "champion":
        if metric_age is None:
            return "缺少 OOS 指标"
        if metric_age > MAX_METRIC_AGE_DAYS:
            return f"OOS 指标过期（{metric_age:.0f}/{MAX_METRIC_AGE_DAYS} 天）"
        if icir is not None and abs(float(icir)) < 0.10:
            return "OOS ICIR 衰减"
        return "正常"
    if status == "retired":
        return "已退役"
    return ""


def production_status(name: str) -> dict[str, Any]:
    """Whether a champion has a fresh, non-sparse production column."""
    try:
        with store.session(read_only=True) as conn:
            if not store.table_exists(conn, "factor_daily"):
                return {"ready": False, "reason": "factor_daily 不存在"}
            columns = store.table_columns(conn, "factor_daily")
            if name not in columns:
                return {"ready": False, "reason": "生产表没有该因子列"}
            latest = conn.execute("SELECT MAX(trade_date) FROM daily").fetchone()[0]
            row = conn.execute(
                f'SELECT MAX(trade_date), COUNT(*) FILTER (WHERE "{name}" IS NOT NULL), COUNT(*) '
                "FROM factor_daily"
            ).fetchone()
            panel_latest = row[0] if row else None
            filled = int(row[1] or 0) if row else 0
            total = int(row[2] or 0) if row else 0
            coverage = filled / total if total else 0.0
            return {
                "ready": bool(panel_latest and latest and panel_latest >= latest and coverage >= 0.6),
                "latest_date": panel_latest.isoformat() if panel_latest else None,
                "market_latest": latest.isoformat() if latest else None,
                "coverage": round(coverage, 4),
                "rows": total,
                "reason": (
                    "正常" if panel_latest and latest and panel_latest >= latest and coverage >= 0.6
                    else "生产因子未更新或覆盖不足"
                ),
            }
    except Exception as exc:  # noqa: BLE001
        return {"ready": False, "reason": f"{type(exc).__name__}: {exc}"}


def zoo_rows(status: Optional[str] = None) -> list[dict[str, Any]]:
    """Zoo rows enriched with OOS, portfolio, age and transition blocker."""
    rows = zoo.list_factors(status)
    output = []
    for row in rows:
        metric_rows = zoo.metrics(row["name"], window="oos", limit=1)
        metrics = dict(metric_rows[0]["metrics"]) if metric_rows else {}
        if metric_rows:
            metrics.setdefault("rebalance", metric_rows[0].get("rebalance"))
            metrics.setdefault("horizon", metric_rows[0].get("horizon"))
        portfolio_metrics = latest_portfolio(row["name"])
        events = zoo.events(row["name"], 1)
        watch_row = watch_state(row["name"])
        item = dict(row)
        item["oos"] = metrics
        item["portfolio"] = portfolio_metrics
        item["watch"] = watch_row
        item["age_days"] = _age_days(row.get("promoted_at"))
        item["metric_age_days"] = _age_days(
            metric_rows[0].get("created_at") if metric_rows else None
        )
        item["last_event"] = events[0] if events else None
        item["production"] = production_status(row["name"]) if row.get("status") == "champion" else None
        item["blocker"] = _blocker(
            row, metrics, portfolio_metrics, item["metric_age_days"], watch_row
        )
        output.append(item)
    return output


def promote_qualified(formula_hash: str, *, force: bool = False) -> dict[str, Any]:
    """Move one qualified candidate from the pool into the factor zoo.

    Manual pool promotion deliberately bypasses the weekly category cap; the
    cap is an automatic-mining guard, not a hard ban on explicit research.
    """
    candidate = zoo.candidate_by_hash(formula_hash)
    if candidate is None:
        raise ValueError(f"合格候选不存在：{formula_hash}")
    name = f"m_{candidate['formula_hash']}"
    if zoo.get(name) is not None:
        raise ValueError(f"因子已在动物园：{name}")
    metrics = candidate.get("metrics") or {}
    payload = candidate.get("payload") or {}
    is_stats = metrics.get("is") or {}
    oos_stats = metrics.get("oos") or {}
    if not is_stats or not oos_stats:
        raise ValueError("候选缺少 IS/OOS 指标，无法晋级")
    direction = 1 if (metrics.get("ic_mean") or 0) >= 0 else -1
    family = metrics.get("family") or "自动挖掘"
    zoo.upsert(
        name=name,
        label=f"挖掘·{candidate['formula_hash'][:6]}",
        category=family,
        direction=direction,
        formula_json=candidate["formula_json"],
        formula_text=candidate["formula_text"],
        complexity=int(metrics.get("complexity") or 0),
        source=candidate.get("job_source") or "templates",
        status="validated",
        provenance={
            "candidate_id": candidate["id"],
            "job_id": candidate["job_id"],
            "batch": candidate.get("job_batch"),
            "hash": candidate["formula_hash"],
            "pool_promotion": True,
        },
    )
    rebalance = int(metrics.get("rebalance") or payload.get("rebalance") or 20)
    horizon = int(metrics.get("horizon") or payload.get("horizon") or 20)
    zoo.save_metrics(name, "is", is_stats, rebalance=rebalance, horizon=horizon)
    zoo.save_metrics(name, "oos", oos_stats, rebalance=rebalance, horizon=horizon)
    zoo.event(
        name, "candidate", "validated",
        f"合格候选池手动晋级：{candidate['formula_text']}",
        metrics=metrics, actor="manual:pool",
    )
    zoo.mark_candidate(candidate["id"], "promoted", "promoted")
    return {"name": name, "formula": candidate["formula_text"], "metrics": metrics}


def auto_promote_qualified(limit: int = 10) -> dict[str, Any]:
    """Fill this week's remaining slots from the qualified pool."""
    week_start = (
        datetime.now(timezone.utc).astimezone()
        - timedelta(days=datetime.now(timezone.utc).astimezone().weekday())
    ).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    promoted = zoo.promotions_since(week_start)
    category_counts: dict[str, int] = {}
    for row in promoted:
        category = str(row.get("category") or "")
        category_counts[category] = category_counts.get(category, 0) + 1
    total = len(promoted)
    results: list[dict[str, Any]] = []
    for candidate in zoo.qualified_pool(200):
        if total >= 10 or len(results) >= max(1, int(limit)):
            break
        metrics = candidate.get("metrics") or {}
        family = str(metrics.get("family") or "自动挖掘")
        if category_counts.get(family, 0) >= 3:
            continue
        corr, other = max_champion_correlation(f"m_{candidate['formula_hash']}")
        if corr > 0.90:
            continue
        try:
            result = promote_qualified(candidate["formula_hash"])
        except ValueError:
            continue
        results.append(result)
        total += 1
        category_counts[family] = category_counts.get(family, 0) + 1
    return {"promoted": results, "weekly_promotions": total,
            "by_category": category_counts}


def manage_all(*, rebalance: Optional[int] = None, top_n: int = 30) -> dict[str, Any]:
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
    review_result = review(observe_validated=False, refresh_watch=False)
    return {
        "checked": len(zoo.list_factors()),
        "actions": actions,
        "watch_updated": updated.get("updated", []),
        "decisions": review_result.get("decisions", []),
    }


def review(*, observe_validated: bool = True, refresh_watch: bool = True) -> dict[str, Any]:
    """Apply automatic transitions; validated factors are observed first."""
    zoo.init_schema()
    if refresh_watch:
        update_watch()
    decisions: list[dict[str, Any]] = []
    for row in zoo.list_factors():
        name = row["name"]
        status = row["status"]
        if status == "paused":
            continue
        if status == "validated" and observe_validated:
            try:
                watch(name)
            except Exception as exc:  # noqa: BLE001 - one bad factor must not stop review
                decisions.append({
                    "name": name, "action": "watch_error",
                    "reason": f"{type(exc).__name__}: {exc}",
                })
            row = zoo.get(name) or row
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
            watch_row = watch_state(name) or {}
            rebalance = int(watch_row.get("rebalance") or metrics.get("rebalance") or 20)
            min_days = watch_days_for(rebalance)
            retire_days = retire_days_for(rebalance)
            reviews = int(watch_row.get("review_count") or 0)
            age = _age_days(row.get("promoted_at"))
            metric_age = metric_age_days(name)
            if metric_age is not None and metric_age > MAX_METRIC_AGE_DAYS:
                decisions.append({
                    "name": name, "action": "stale_metrics",
                    "reason": f"OOS 指标 {metric_age:.0f} 天未更新",
                })
                continue
            if age is not None and age >= retire_days and abs(float(icir or 0.0)) < 0.05:
                zoo.set_status(
                    name, "retired",
                    f"观察 {age:.0f} 天且 OOS ICIR {float(icir or 0):+.3f}，自动退役",
                    metrics=metrics, actor="auto:lifecycle",
                )
                decisions.append({"name": name, "action": "retired", "reason": "decayed"})
            elif age is not None and age >= min_days:
                if reviews < MIN_REVIEWS:
                    decisions.append({
                        "name": name, "action": "blocked",
                        "reason": f"review 次数不足（{reviews}/{MIN_REVIEWS}）",
                    })
                    continue
                passed, reason = _champion_gate(portfolio_metrics)
                if not passed:
                    decisions.append({
                        "name": name, "action": "blocked", "reason": reason,
                    })
                    continue
                passed, reason = _forward_gate(watch_row)
                if not passed:
                    decisions.append({
                        "name": name, "action": "blocked", "reason": reason,
                    })
                    continue
                corr, other = max_champion_correlation(name)
                if corr > 0.90:
                    decisions.append({
                        "name": name, "action": "blocked",
                        "reason": f"与 champion {other} 相关性 {corr:.2f} > 0.90",
                    })
                    continue
                zoo.set_status(
                    name, "champion",
                    f"观察 {age:.0f} 天，组合超额 {excess:+.2%}，{reason}",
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
            metric_age = metric_age_days(name)
            if metric_age is not None and metric_age > MAX_METRIC_AGE_DAYS:
                decisions.append({
                    "name": name, "action": "stale_metrics",
                    "reason": f"OOS 指标 {metric_age:.0f} 天未更新",
                })
                continue
            if icir is not None and abs(float(icir)) < 0.10:
                zoo.set_status(
                    name, "watch",
                    f"OOS ICIR 降至 {float(icir):+.3f}，先降观察",
                    metrics=metrics, actor="auto:lifecycle",
                )
                decisions.append({"name": name, "action": "demote", "reason": "icir decay"})
            continue

    return {"decisions": decisions, "checked": len(zoo.list_factors())}


def watch(name: str, *, rebalance: Optional[int] = None, top_n: int = 30) -> dict[str, Any]:
    """Run the portfolio once and enter the paper-watch table.

    If rebalance is omitted, use the factor's latest metrics or its category
    recommendation, matching the evaluation page rather than a fixed 20 days.
    """
    if zoo.get(name) is None:
        raise ValueError(f"未知因子 {name}")
    if rebalance is None:
        rebalance, _horizon = factor_params(name)
    result = portfolio.backtest([name], rebalance=rebalance, top_n=top_n)
    metrics = result["metrics"]
    excess = metrics.get("excess_total")
    periods = int(metrics.get("periods") or 0)
    if excess is None or excess <= 0 or periods < MIN_PERIODS:
        reason = (
            f"组合超额 {excess:+.2%}，{periods} 期" if excess is not None
            else "组合超额缺失"
        )
        zoo.event(
            name, zoo.get(name)["status"] if zoo.get(name) else None, "validated",
            f"模拟观察未通过：{reason}",
            metrics=metrics, actor="auto:paper",
        )
        return {"name": name, "status": "validated",
                "reason": f"portfolio gate failed: {reason}", "metrics": metrics}
    stamp = now_iso()
    with connection() as conn:
        conn.execute(
            """
            INSERT INTO factor_watch(
                factor_name, start_date, rebalance, top_n, status, last_return,
                last_date, detail_json, started_at, review_count, updated_at
            ) VALUES (?, ?, ?, ?, 'watch', ?, ?, ?, ?, 1, ?)
            ON CONFLICT(factor_name) DO UPDATE SET
                status = 'watch',
                last_return = excluded.last_return,
                last_date = excluded.last_date,
                detail_json = excluded.detail_json,
                started_at = COALESCE(factor_watch.started_at, excluded.started_at),
                review_count = factor_watch.review_count + 1,
                updated_at = excluded.updated_at
            """,
            (
                name, result["dates"][0], int(rebalance), int(top_n),
                metrics.get("excess_total"), result["dates"][-1],
                json.dumps(metrics, ensure_ascii=False), stamp, stamp,
            ),
        )
    zoo.set_status(name, "watch", "进入模拟观察", metrics=metrics, actor="auto:paper")
    return {"name": name, "status": "watch", "metrics": metrics}


def update_watch() -> dict[str, Any]:
    """Refresh the last portfolio result for every watching factor."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT factor_name, rebalance, top_n, started_at FROM factor_watch "
            "WHERE status = 'watch'"
        ).fetchall()
    updated = []
    for row in rows:
        name = row["factor_name"]
        try:
            rebalance = int(row["rebalance"])
            top_n = int(row["top_n"])
            result = portfolio.backtest(
                [name], rebalance=rebalance, top_n=top_n
            )
        except Exception:  # noqa: BLE001 - one bad factor must not stop the review
            continue
        zoo_row = zoo.get(name) or {}
        started_at = row["started_at"] or zoo_row.get("promoted_at") or now_iso()
        forward_excess = None
        forward_periods = 0
        try:
            start_day = date.fromisoformat(str(started_at)[:10])
            forward = portfolio.backtest(
                [name], rebalance=rebalance, top_n=top_n,
                start=start_day, persist=False,
            )
            forward_excess = forward["metrics"].get("excess_total")
            forward_periods = int(forward["metrics"].get("periods") or 0)
        except Exception:  # noqa: BLE001 - not enough forward data yet
            pass
        with connection() as conn:
            conn.execute(
                "UPDATE factor_watch SET last_return = ?, last_date = ?, "
                "detail_json = ?, started_at = ?, review_count = review_count + 1, "
                "forward_excess = ?, forward_periods = ?, updated_at = ? "
                "WHERE factor_name = ?",
                (
                    result["metrics"].get("excess_total"), result["dates"][-1],
                    json.dumps(result["metrics"], ensure_ascii=False), started_at,
                    forward_excess, forward_periods, now_iso(), name,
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
