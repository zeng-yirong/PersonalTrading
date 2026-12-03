"""Is today's close recorded? If not, catch up — automatically.

The books only move when ``books.review_all()`` runs. A scheduled task at 18:20
does that in normal operation, but three things go wrong in practice: the app is
started after the close, the scheduler was not installed, or the panel finished
writing only after the first attempt. This module makes the close self-healing:
the API startup kicks one catch-up in the background, the books endpoint kicks a
throttled retry when it notices a stale day, and the health payload says exactly
which slots are behind.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import date
from typing import Any, Optional

from app.config import settings
from app.data import store
from app.db import connection, now_iso
from app.paper import books, reset_auto, service
from app.paper.reset_auto import SLOTS

log = logging.getLogger(__name__)

_lock = threading.Lock()
_last_kick = 0.0
_state: dict[str, Any] = {
    "running": False,
    "last_attempt": None,
    "last_ok": None,
    "last_error": None,
}


def latest_day() -> Optional[date]:
    return store.latest_trade_date()


def is_closed(day: date) -> bool:
    now = service.market_now()
    return day < now.date() or (day == now.date() and now.hour >= service.CLOSE_HOUR)


def _recorded() -> dict[int, Optional[str]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT slot, MAX(day) AS day FROM paper_book_days WHERE slot IN (?,?,?) GROUP BY slot", SLOTS,
        ).fetchall()
    return {int(row["slot"]): (str(row["day"]) if row["day"] else None) for row in rows}


def _errors() -> dict[int, str]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT slot, last_error FROM paper_books WHERE last_error IS NOT NULL"
        ).fetchall()
    return {int(row["slot"]): str(row["last_error"]) for row in rows}


def status() -> dict[str, Any]:
    """One payload for the health bar: what is recorded, what is behind, why."""
    try:
        day = latest_day()
    except Exception:  # noqa: BLE001 - panel not ready yet is a valid state
        day = None
    recorded = _recorded()
    if day is None:
        return {
            "day": None, "closed": False, "last_review": None, "recorded": {},
            "missing": [], "errors": {}, "can_catchup": False, "state": dict(_state),
        }
    closed = is_closed(day)
    cutoff = (reset_auto.summary() or {}).get("last_day")
    waiting_first_close = bool(cutoff and day.isoformat() <= cutoff)
    missing = [
        slot for slot in SLOTS
        if (recorded.get(slot) or "") < day.isoformat()
    ] if closed and not waiting_first_close else []
    return {
        "day": day.isoformat(),
        "closed": closed,
        "waiting_first_close": waiting_first_close,
        "last_review": max((value for value in recorded.values() if value), default=None),
        "recorded": {str(slot): value for slot, value in recorded.items()},
        "missing": missing,
        "errors": {str(slot): value for slot, value in _errors().items()},
        "can_catchup": bool(closed and missing and not _state["running"]),
        "state": dict(_state),
    }


def catch_up(*, attempts: Optional[int] = None, delay: Optional[float] = None) -> dict[str, Any]:
    """Run the close once, retrying while the panel is still being written.

    Safe to call any time: it skips when the session is not closed yet, when
    every slot already has today, or when another catch-up is running.
    """
    attempts = max(1, int(attempts or settings.paper_catchup_retries))
    pause = settings.paper_catchup_delay if delay is None else float(delay)
    if not _lock.acquire(blocking=False):
        return {"ok": False, "skipped": True, "reason": "已有补跑在运行", "status": status()}
    try:
        _state["running"] = True
        _state["last_attempt"] = now_iso()
        last_error = None
        for attempt in range(1, attempts + 1):
            info = status()
            if not info["day"] or not info["closed"]:
                return {"ok": True, "skipped": True, "reason": "尚未收盘", "status": info}
            if not info["missing"]:
                return {"ok": True, "skipped": True,
                        "reason": "旧账已归档，等待下一条收盘记录" if info.get("waiting_first_close") else "当日已记账",
                        "status": info}
            try:
                result = books.review_all()
                _state.update(last_ok=now_iso(), last_error=None)
                _state["running"] = False  # reflect the finished state in the payload
                return {"ok": not result["errors"], "attempt": attempt,
                        "review": result, "status": status()}
            except service.PaperError as exc:
                last_error = str(exc)
                _state["last_error"] = last_error
                if attempt < attempts:
                    log.info("paper catch-up attempt %s/%s failed: %s", attempt, attempts, exc)
                    time.sleep(pause)
        return {"ok": False, "error": last_error, "status": status()}
    finally:
        _state["running"] = False
        _lock.release()


def maybe_kick() -> bool:
    """Throttled background retry, called when a page asks for the books."""
    global _last_kick
    if not settings.paper_catchup_on_start:
        return False
    if _state["running"]:
        return False
    now = time.monotonic()
    if now - _last_kick < settings.paper_catchup_kick_seconds:
        return False
    try:
        info = status()
    except Exception:  # noqa: BLE001 - a broken panel should not break the books list
        return False
    if not info.get("can_catchup"):
        return False
    _last_kick = now
    log.info("paper catch-up kicked for %s (missing %s)", info["day"], info["missing"])
    threading.Thread(
        target=lambda: catch_up(attempts=2, delay=30.0),
        name="paper-catchup-kick",
        daemon=True,
    ).start()
    return True


def start_background() -> None:
    """Startup hook: catch up a close that happened while the app was off."""
    if not settings.paper_catchup_on_start:
        return

    def run() -> None:
        time.sleep(2)  # let startup finish before touching the books
        try:
            catch_up()
        except Exception:  # noqa: BLE001 - never take the app down
            log.exception("paper startup catch-up failed")

    threading.Thread(target=run, name="paper-catchup-startup", daemon=True).start()
