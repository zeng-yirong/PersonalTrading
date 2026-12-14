"""Factor governance for the whole research library.

This is deliberately separate from ``factor_zoo``: zoo manages mined candidates
and their promotion path, while governance answers "what is this library factor
used for?" for panel/imported factors as well.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from app.data import store as market_store
from app.db import connection, now_iso
from app.factor import library, portfolio, production, zoo
from app.factor import store as factor_store

STATUSES = ("qualified", "watch", "paused")
STATUS_LABELS = {
    "qualified": "合格",
    "watch": "观察",
    "paused": "停用",
}
LEGACY_STATUS = {
    "research": "watch",
    "production": "qualified",
    "validated": "watch",
    "champion": "qualified",
    "retired": "paused",
}
MIN_ICIR = 0.30
MIN_T = 2.0
MIN_COVERAGE = 0.60
MIN_METRIC_AGE_DAYS = 45

SCHEMA = """
CREATE TABLE IF NOT EXISTS factor_governance (
    factor_name TEXT PRIMARY KEY,
    status      TEXT NOT NULL DEFAULT 'research',
    note        TEXT NOT NULL DEFAULT '',
    owner       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS factor_governance_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    factor_name TEXT NOT NULL,
    status      TEXT NOT NULL,
    note        TEXT,
    owner       TEXT,
    actor       TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
"""


def init_schema() -> None:
    with connection() as conn:
        conn.executescript(SCHEMA)


def _production_columns() -> set[str]:
    try:
        with market_store.session(read_only=True) as conn:
            if market_store.table_exists(conn, "factor_daily"):
                return set(market_store.table_columns(conn, "factor_daily"))
    except Exception:  # noqa: BLE001 - fall back to the declared production list
        pass
    return set(production.columns())


def _states() -> dict[str, dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute("SELECT * FROM factor_governance").fetchall()
    return {str(row["factor_name"]): dict(row) for row in rows}


def list_rows() -> dict[str, Any]:
    init_schema()
    zoo.init_schema()
    states = _states()
    latest = factor_store.latest_metrics()
    production_columns = _production_columns()
    production_names = set(production.columns())
    champion_names = {
        row["name"] for row in zoo.list_factors()
        if row.get("status") == "champion"
    }
    factors = library.catalogue(include_imported=True)
    seen = {str(factor["name"]) for factor in factors}
    for factor in production.DEFINITIONS:
        if factor.name in seen:
            continue
        factors.append({
            "name": factor.name,
            "label": factor.label,
            "category": factor.category,
            "direction": factor.direction,
            "expected": {1: "越大越好", -1: "越小越好", 0: "无先验"}[factor.direction],
            "note": factor.note,
            "source": "production",
            "recommended": {"rebalance": 20, "horizon": 20},
        })
    rows = []
    counts = {status: 0 for status in STATUSES}
    for factor in factors:
        name = str(factor["name"])
        state = states.get(name) or {}
        default_in_production = (
            name in production_columns
            and (name in production_names or name in champion_names)
        )
        raw_status = str(state.get("status") or "")
        status = LEGACY_STATUS.get(raw_status, raw_status)
        if status not in STATUSES:
            status = "qualified" if default_in_production else "watch"
        counts[status] = counts.get(status, 0) + 1
        in_production = (
            name in production_columns
            and (name in production_names or name in champion_names)
        )
        item = dict(factor)
        item.update({
            "governance_status": status,
            "governance_label": STATUS_LABELS.get(status, status),
            "governance_note": state.get("note") or "",
            "governance_owner": state.get("owner") or "",
            "governance_updated_at": state.get("updated_at"),
            "in_production": in_production,
            "latest": latest.get(name),
        })
        rows.append(item)
    return {
        "count": len(rows),
        "statuses": STATUS_LABELS,
        "counts": counts,
        "factors": rows,
    }


def update(
    name: str,
    *,
    status: Optional[str] = None,
    note: Optional[str] = None,
    owner: Optional[str] = None,
    actor: str = "manual:governance",
) -> dict[str, Any]:
    init_schema()
    known = {str(factor["name"]) for factor in library.catalogue(include_imported=True)}
    known.update(production.BY_NAME)
    if name not in known:
        raise ValueError(f"未知因子 {name}")
    current = _states().get(name) or {}
    current_status = LEGACY_STATUS.get(
        str(current.get("status") or ""), str(current.get("status") or "")
    )
    new_status = str(
        status if status is not None
        else current_status if current_status in STATUSES
        else "watch"
    )
    if new_status not in STATUSES:
        raise ValueError(f"状态只能是 {' / '.join(STATUSES)}")
    new_note = str(note if note is not None else current.get("note") or "")
    new_owner = str(owner if owner is not None else current.get("owner") or "")
    stamp = now_iso()
    with connection() as conn:
        conn.execute(
            "INSERT INTO factor_governance(factor_name, status, note, owner, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(factor_name) DO UPDATE SET "
            "status = excluded.status, note = excluded.note, owner = excluded.owner, "
            "updated_at = excluded.updated_at",
            (name, new_status, new_note, new_owner, stamp, stamp),
        )
        conn.execute(
            "INSERT INTO factor_governance_events(factor_name, status, note, owner, actor, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (name, new_status, new_note, new_owner, actor, stamp),
        )
    return {
        "name": name,
        "status": new_status,
        "status_label": STATUS_LABELS[new_status],
        "note": new_note,
        "owner": new_owner,
        "updated_at": stamp,
    }


def _metric_age(metric: dict[str, Any]) -> Optional[float]:
    value = metric.get("created_at")
    if not value:
        return None
    try:
        seen = datetime.fromisoformat(str(value))
        now = datetime.now(timezone.utc).astimezone()
        return (now - seen).total_seconds() / 86400
    except ValueError:
        return None


def _metric_ok(metric: Optional[dict[str, Any]]) -> tuple[bool, str]:
    if not metric:
        return False, "没有最新评估"
    age = _metric_age(metric)
    if age is None or age > MIN_METRIC_AGE_DAYS:
        return False, "最新评估过期"
    if abs(float(metric.get("icir") or 0.0)) < MIN_ICIR:
        return False, f"|ICIR| < {MIN_ICIR:.2f}"
    if abs(float(metric.get("t_stat") or 0.0)) < MIN_T:
        return False, f"|t| < {MIN_T:.1f}"
    if float(metric.get("coverage") or 0.0) < MIN_COVERAGE:
        return False, f"覆盖率 < {MIN_COVERAGE:.0%}"
    if int(metric.get("n_dates") or 0) < 8:
        return False, "有效期数不足"
    return True, "评估指标通过"


def _portfolio_ok(name: str, metric: Optional[dict[str, Any]]) -> tuple[bool, str]:
    if name not in production.BY_NAME and zoo.get(name) is None:
        return False, "该来源不支持组合回测"
    rebalance = int((metric or {}).get("rebalance") or 20)
    try:
        result = portfolio.backtest(
            [name], rebalance=rebalance, top_n=30, persist=False
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"组合回测失败：{type(exc).__name__}"
    stats = result["metrics"]
    if (stats.get("excess_total") or 0) <= 0:
        return False, "组合超额 <= 0"
    if int(stats.get("periods") or 0) < 12:
        return False, "组合期数不足"
    if float(stats.get("sharpe") or 0.0) < 0.50:
        return False, "Sharpe 不足"
    if abs(float(stats.get("max_drawdown") or 0.0)) > 0.35:
        return False, "最大回撤过大"
    if float(stats.get("avg_turnover") or 0.0) > 15.0:
        return False, "换手过高"
    return True, "组合回测通过"


def review() -> dict[str, Any]:
    """Weekly automatic governance review.

    Portfolio-capable factors (production / zoo) are backtested; imported and
    panel factors remain watch unless their latest metrics pass and they have a
    portfolio representation.
    """
    init_schema()
    zoo.init_schema()
    latest = factor_store.latest_metrics()
    states = _states()
    production_names = set(production.columns())
    known = {
        str(factor["name"]): factor
        for factor in library.catalogue(include_imported=True)
    }
    for factor in production.DEFINITIONS:
        known.setdefault(factor.name, {
            "name": factor.name, "label": factor.label,
            "category": factor.category, "source": "production",
        })
    decisions = []
    counts = {"qualified": 0, "watch": 0, "paused": 0}

    def judge(name: str, current: str) -> tuple[str, str]:
        metric = latest.get(name)
        metric_ok, metric_reason = _metric_ok(metric)
        if name in production.BY_NAME:
            # Production factors are already live.  Do not spend the weekly
            # research review on expensive re-backtests; their state is kept
            # (default qualified, or paused by a manual/production decision).
            return current, "生产因子保持当前状态"
        if zoo.get(name) is not None:
            portfolio_ok, portfolio_reason = _portfolio_ok(name, metric)
            if metric_ok and portfolio_ok:
                return "qualified", portfolio_reason
            reason = metric_reason if not metric_ok else portfolio_reason
            return ("paused" if current == "qualified" else "watch"), reason
        if metric_ok:
            return "watch", "评估通过，但无可组合回测的因子定义"
        return ("paused" if current == "qualified" else "watch"), metric_reason

    for name in known:
        state = states.get(name) or {}
        raw = str(state.get("status") or "")
        current = LEGACY_STATUS.get(raw, raw)
        if current not in STATUSES:
            current = "qualified" if name in production_names else "watch"
        target, reason = judge(name, current)
        counts[target] = counts.get(target, 0) + 1
        if target != current:
            update(
                name, status=target,
                note=f"自动治理：{reason}",
                actor="auto:governance",
            )
            decisions.append({"name": name, "from": current, "to": target, "reason": reason})
    return {"checked": sum(counts.values()), "counts": counts, "decisions": decisions}


def is_qualified(name: str) -> bool:
    state = _states().get(name) or {}
    raw = str(state.get("status") or "")
    status = LEGACY_STATUS.get(raw, raw)
    if status in STATUSES:
        return status == "qualified"
    return name in production.BY_NAME


def events(name: str, limit: int = 20) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM factor_governance_events WHERE factor_name = ? "
            "ORDER BY id DESC LIMIT ?",
            (name, int(limit)),
        ).fetchall()
    return [dict(row) for row in rows]
