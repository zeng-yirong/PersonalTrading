"""Persistence for overall reports, gate states and gate checks."""

from __future__ import annotations

import json
from typing import Any, Optional

from app.db import connection, now_iso

MAX_REPORTS = 50


def save_gate(
    gate: dict[str, Any],
    *,
    snapshot_digest: str = "",
    report_id: Optional[int] = None,
) -> dict[str, Any]:
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO gate_states(as_of, status, score, allowed_json, "
            "position_cap_pct, reasons_json, snapshot_digest, report_id, "
            "created_at, expires_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                gate.get("as_of") or "",
                gate.get("status") or "closed",
                int(round(float(gate.get("score") or 0))),
                json.dumps(gate.get("allowed") or [], ensure_ascii=False),
                int(gate.get("position_cap_pct") or 0),
                json.dumps(gate.get("reasons") or [], ensure_ascii=False),
                snapshot_digest,
                report_id,
                now_iso(),
                gate.get("expires_at") or "",
            ),
        )
        gate_id = int(cursor.lastrowid)
    result = dict(gate)
    result["id"] = gate_id
    return result


def latest_gate() -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM gate_states ORDER BY as_of DESC, id DESC LIMIT 1"
        ).fetchone()
    return _gate_row(row)


def gate_by_id(gate_id: int) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute("SELECT * FROM gate_states WHERE id = ?", (gate_id,)).fetchone()
    return _gate_row(row)


def gate_history(limit: int = 20) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM gate_states ORDER BY id DESC LIMIT ?", (max(1, limit),)
        ).fetchall()
    return [_gate_row(row) for row in rows if row is not None]


def review_gate(gate_id: int) -> Optional[dict[str, Any]]:
    """Judge a gate against the next 5/20 trading days of HS300 (no model)."""
    from datetime import date

    from app.data import store as market_store

    current = gate_by_id(gate_id)
    if current is None:
        return None
    try:
        as_of = date.fromisoformat(str(current.get("as_of"))[:10])
    except ValueError:
        return None
    with market_store.session(read_only=True) as conn:
        rows = conn.execute(
            "SELECT trade_date, close FROM index_daily "
            "WHERE ts_code = '000300.SH' AND trade_date >= ? "
            "ORDER BY trade_date LIMIT 21",
            [as_of],
        ).fetchall()
    if not rows or rows[0][0] != as_of:
        return {
            "gate_id": gate_id,
            "as_of": current.get("as_of"),
            "status": "待验证",
            "t5_return": None,
            "t5_drawdown": None,
            "t20_return": None,
            "false_open": None,
            "false_closed": None,
        }
    closes = [float(row[1]) for row in rows]
    base = closes[0]
    t5 = round((closes[5] / base - 1) * 100, 2) if len(closes) > 5 and base else None
    t20 = round((closes[20] / base - 1) * 100, 2) if len(closes) > 20 and base else None
    window = closes[:6]
    drawdown = (
        round((min(window) / base - 1) * 100, 2) if len(window) > 1 and base else None
    )
    status = current.get("status")
    false_open = bool(status != "closed" and t5 is not None and t5 < -3)
    false_closed = bool(status == "closed" and t5 is not None and t5 > 3)
    result = {
        "gate_id": gate_id,
        "as_of": current.get("as_of"),
        "status": "已判定" if t20 is not None else "部分判定",
        "t5_return": t5,
        "t5_drawdown": drawdown,
        "t20_return": t20,
        "false_open": false_open,
        "false_closed": false_closed,
    }
    with connection() as conn:
        conn.execute("DELETE FROM gate_reviews WHERE gate_id = ?", (gate_id,))
        conn.execute(
            "INSERT INTO gate_reviews(gate_id, as_of, t5_return, t5_drawdown, "
            "t20_return, false_open, false_closed, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (
                gate_id,
                current.get("as_of") or "",
                t5,
                drawdown,
                t20,
                1 if false_open else 0,
                1 if false_closed else 0,
                now_iso(),
            ),
        )
    return result


def gate_review(gate_id: int) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM gate_reviews WHERE gate_id = ? ORDER BY id DESC LIMIT 1",
            (gate_id,),
        ).fetchone()
    return dict(row) if row else None


def log_check(
    gate_id: Optional[int],
    kind: str,
    key: str,
    action: str,
    allowed: bool,
    reason: str,
) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO gate_checks(gate_id, requested_kind, requested_key, action, "
            "allowed, reason, created_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (gate_id or 0, kind, key, action, 1 if allowed else 0, reason, now_iso()),
        )


def save_report(report: dict[str, Any]) -> int:
    regime = report.get("regime") or ""
    if isinstance(regime, dict):
        regime = regime.get("label") or ""
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO overall_reports(as_of, model, regime, markdown, report_json, "
            "snapshot_json, snapshot_digest, number_audit_json, prompt_tokens, "
            "completion_tokens, gate_id, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                report.get("as_of") or "",
                report.get("model") or "",
                str(regime),
                report.get("markdown") or "",
                json.dumps(report.get("report") or {}, ensure_ascii=False),
                json.dumps(report.get("snapshot") or {}, ensure_ascii=False, default=str),
                report.get("snapshot_digest") or "",
                json.dumps(report.get("number_audit") or {}, ensure_ascii=False),
                int(report.get("prompt_tokens") or 0),
                int(report.get("completion_tokens") or 0),
                report.get("gate_id"),
                now_iso(),
            ),
        )
        report_id = int(cursor.lastrowid)
        conn.execute(
            "DELETE FROM overall_reports WHERE id NOT IN "
            "(SELECT id FROM overall_reports ORDER BY id DESC LIMIT ?)",
            (MAX_REPORTS,),
        )
    return report_id


def get_report(report_id: int) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute("SELECT * FROM overall_reports WHERE id = ?", (report_id,)).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["report"] = json.loads(item.pop("report_json") or "{}")
    item["snapshot"] = json.loads(item.pop("snapshot_json", None) or "{}")
    item["number_audit"] = json.loads(item.pop("number_audit_json", None) or "{}")
    return item


def latest_report(as_of: Optional[str] = None) -> Optional[dict[str, Any]]:
    with connection() as conn:
        if as_of:
            row = conn.execute(
                "SELECT id FROM overall_reports WHERE as_of = ? ORDER BY id DESC LIMIT 1",
                (as_of,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT id FROM overall_reports ORDER BY id DESC LIMIT 1"
            ).fetchone()
    return get_report(int(row[0])) if row else None


def list_reports(limit: int = 20) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, as_of, regime, created_at, prompt_tokens, completion_tokens "
            "FROM overall_reports ORDER BY id DESC LIMIT ?",
            (max(1, limit),),
        ).fetchall()
    return [dict(row) for row in rows]


def _gate_row(row: Any) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    item = dict(row)
    item["allowed"] = json.loads(item.pop("allowed_json") or "[]")
    item["reasons"] = json.loads(item.pop("reasons_json") or "[]")
    item["stale"] = False
    return item
