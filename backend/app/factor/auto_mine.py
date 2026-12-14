"""Automatic factor-mining schedule and idempotent queue feeding.

The scheduler only decides *what* to mine and appends jobs to SQLite. The
persistent worker still owns execution, so an API restart or a slow batch does
not duplicate work or block the web process.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timedelta
from typing import Any, Optional

from app.config import settings
from app.data import store
from app.factor import zoo

DAILY_TEMPLATES = 50
DAILY_AI = 3
WEEKLY_TEMPLATES = 300
WEEKLY_GP = 50
WEEKLY_AI = 3
WEEKLY_REVIEW = 1
MAX_PROMOTE_WEEKLY = 10
QUEUE_LIMIT = 5
DAILY_AT = time(18, 30)
WEEKLY_AT = time(9, 0)
WEEKLY_WEEKDAY = 5  # Saturday


def enabled() -> bool:
    return zoo.config_get("enabled", "1") not in {"0", "false", "False", "off"}


def set_enabled(value: bool) -> bool:
    zoo.config_set("enabled", "1" if value else "0")
    return bool(value)


def _latest_rows() -> dict[str, Any]:
    with store.session(read_only=True) as conn:
        daily = conn.execute("SELECT MAX(trade_date) FROM daily").fetchone()[0]
        factor_daily = None
        if store.table_exists(conn, "factor_daily"):
            factor_daily = conn.execute(
                "SELECT MAX(trade_date) FROM factor_daily"
            ).fetchone()[0]
    return {"daily": daily, "factor_daily": factor_daily}


def _is_trading_day(day: date) -> bool:
    try:
        with store.session(read_only=True) as conn:
            if not store.table_exists(conn, "calendar"):
                return day.weekday() < 5
            row = conn.execute(
                "SELECT is_open FROM calendar WHERE cal_date = ?", (day,)
            ).fetchone()
        return bool(row and row[0])
    except Exception:  # noqa: BLE001 - calendar is advisory
        return day.weekday() < 5


def _freshness() -> dict[str, Any]:
    try:
        rows = _latest_rows()
    except Exception as exc:  # noqa: BLE001
        return {"fresh": False, "reason": f"行情库不可读：{exc}", "daily": None,
                "factor_daily": None}
    daily = rows["daily"]
    factor_daily = rows["factor_daily"]
    if daily is None:
        return {"fresh": False, "reason": "行情库没有 daily 数据", "daily": None,
                "factor_daily": factor_daily}
    if factor_daily is None:
        return {"fresh": False, "reason": "factor_daily 还没生成", "daily": daily,
                "factor_daily": None}
    if factor_daily < daily:
        return {
            "fresh": False,
            "reason": f"factor_daily 落后行情：{factor_daily} < {daily}",
            "daily": daily,
            "factor_daily": factor_daily,
        }
    return {"fresh": True, "reason": "", "daily": daily, "factor_daily": factor_daily}


def _last_auto_jobs(limit: int = 5) -> list[dict[str, Any]]:
    return [
        item for item in zoo.list_jobs(50)
        if item.get("trigger") == "auto"
    ][:limit]


def _next_run(now: datetime | None = None) -> dict[str, Optional[str]]:
    now = now or datetime.now()
    daily = datetime.combine(now.date(), DAILY_AT)
    while daily <= now or daily.weekday() >= 5 or not _is_trading_day(daily.date()):
        daily += timedelta(days=1)
        daily = datetime.combine(daily.date(), DAILY_AT)
    weekly = datetime.combine(now.date(), WEEKLY_AT)
    while weekly <= now or weekly.weekday() != WEEKLY_WEEKDAY:
        weekly += timedelta(days=1)
        weekly = datetime.combine(weekly.date(), WEEKLY_AT)
    return {"daily": daily.isoformat(timespec="minutes"),
            "weekly": weekly.isoformat(timespec="minutes")}


def _week_start() -> str:
    now = datetime.now()
    monday = now - timedelta(days=now.weekday())
    return monday.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def status() -> dict[str, Any]:
    fresh = _freshness()
    worker = zoo.worker_status(120)
    queue = zoo.queue_counts()
    jobs = _last_auto_jobs(10)
    ai_today = zoo.ai_usage_since(f"{date.today().isoformat()}T00:00:00+08:00")
    ai_week = zoo.ai_usage_since(_week_start())
    week_promotions = zoo.promotions_since(_week_start())
    alerts: list[str] = []
    if not enabled():
        alerts.append("自动挖掘已暂停")
    if not worker["alive"]:
        alerts.append("factor_worker 没有心跳")
    if not fresh["fresh"]:
        alerts.append(fresh["reason"])
    if queue["pending"] >= QUEUE_LIMIT:
        alerts.append(f"队列积压 {queue['pending']} 个任务（上限 {QUEUE_LIMIT}）")
    failed = [job for job in jobs if job.get("status") == "error"]
    if failed:
        alerts.append(f"最近自动任务失败：#{failed[0]['id']} {failed[0].get('error') or ''}".strip())
    return {
        "enabled": enabled(),
        "mode": "daemon",
        "schedule": {
            "daily": "交易日 18:30",
            "weekly": "周六 09:00",
            "daily_templates": DAILY_TEMPLATES,
            "daily_ai": DAILY_AI,
            "weekly_templates": WEEKLY_TEMPLATES,
            "weekly_gp": WEEKLY_GP,
            "weekly_ai": WEEKLY_AI,
            "weekly_max_promote": MAX_PROMOTE_WEEKLY,
            "weekly_governance": True,
        },
        "next_run": _next_run(),
        "data": fresh,
        "worker": worker,
        "queue": queue,
        "last_jobs": jobs,
        "alerts": alerts,
        "weekly_promotions": {
            "count": len(week_promotions),
            "by_category": {
                category: sum(1 for row in week_promotions if row.get("category") == category)
                for category in {row.get("category") or "" for row in week_promotions}
            },
        },
        "ai_usage": {"today": ai_today, "week": ai_week},
    }


def _can_enqueue(force: bool, mode: str) -> tuple[bool, str]:
    if not force and not enabled():
        return False, "自动挖掘已暂停"
    if not force:
        counts = zoo.queue_counts()
        if mode == "weekly" and counts["pending"] > 0:
            return False, "周任务需要空队列（避免 4 个任务叠加超过上限）"
        if counts["pending"] >= QUEUE_LIMIT:
            return False, f"队列已有 {counts['pending']} 个任务（上限 {QUEUE_LIMIT}）"
        worker = zoo.worker_status(120)
        if not worker["alive"]:
            return False, "factor_worker 没有心跳"
        fresh = _freshness()
        if not fresh["fresh"]:
            return False, fresh["reason"]
        if mode == "daily" and not _is_trading_day(date.today()):
            return False, "今天不是交易日"
    return True, ""


def _enqueue(
    *,
    batch: str,
    source: str,
    budget: int,
    promote: int,
    schedule_key: str,
    seed: Optional[int] = None,
) -> bool:
    if zoo.job_by_schedule(schedule_key) is not None:
        return False
    payload: dict[str, Any] = {
        "horizon": 20,
        "rebalance": 20,
        "promote": promote,
    }
    if seed is not None:
        payload["seed"] = seed
    try:
        zoo.enqueue_job(
            batch, source, budget, seed, payload,
            trigger="auto", schedule_key=schedule_key,
        )
    except sqlite3.IntegrityError:
        return False
    return True


def _result(mode: str, enqueued: list[int], reason: str = "") -> dict[str, Any]:
    return {
        "mode": mode,
        "enqueued": enqueued,
        "skipped": bool(reason),
        "reason": reason,
        "status": status(),
    }


def run_daily(force: bool = False) -> dict[str, Any]:
    ok, reason = _can_enqueue(force, "daily")
    if not ok:
        return _result("daily", [], reason)
    day = date.today().isoformat()
    batch = f"auto-daily-{day}"
    ids: list[int] = []
    if _enqueue(batch=batch, source="templates", budget=DAILY_TEMPLATES,
                promote=0, schedule_key=f"{batch}-templates", seed=date.today().toordinal()):
        ids.append(1)
    if settings.deepseek_api_key and _enqueue(
        batch=batch, source="ai", budget=DAILY_AI, promote=0,
        schedule_key=f"{batch}-ai",
    ):
        ids.append(1)
    return _result("daily", ids)


def run_weekly(force: bool = False) -> dict[str, Any]:
    ok, reason = _can_enqueue(force, "weekly")
    if not ok:
        return _result("weekly", [], reason)
    day = date.today().isoformat()
    batch = f"auto-weekly-{day}"
    ids: list[int] = []

    def add(source: str, budget: int, promote: int, suffix: str, seed: Optional[int] = None) -> None:
        if _enqueue(batch=batch, source=source, budget=budget, promote=promote,
                    schedule_key=f"{batch}-{suffix}", seed=seed):
            ids.append(1)

    add("templates", WEEKLY_TEMPLATES, 4, "templates", date.today().toordinal())
    add("gp", WEEKLY_GP, 4, "gp")
    if settings.deepseek_api_key:
        add("ai", WEEKLY_AI, 2, "ai")
    add("review", 0, 0, "review")
    add("governance", 0, 0, "governance")
    return _result("weekly", ids)


def run(mode: str = "daily", force: bool = False) -> dict[str, Any]:
    if mode == "daily":
        return run_daily(force)
    if mode == "weekly":
        return run_weekly(force)
    raise ValueError("mode 只能是 daily 或 weekly")


def due(now: datetime | None = None) -> list[str]:
    """Return scheduled modes that are due and not yet queued."""
    now = now or datetime.now()
    modes: list[str] = []
    today = now.date().isoformat()
    if now.weekday() < 5 and now.time() >= DAILY_AT and _is_trading_day(now.date()):
        if zoo.job_by_schedule(f"auto-daily-{today}-templates") is None:
            modes.append("daily")
    if now.weekday() == WEEKLY_WEEKDAY and now.time() >= WEEKLY_AT:
        if zoo.job_by_schedule(f"auto-weekly-{today}-templates") is None:
            modes.append("weekly")
    return modes
