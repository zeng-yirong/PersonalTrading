"""Persist immutable recommendation evidence."""

import json
from datetime import date

from app.db import connection, now_iso


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, default=str)


def _read(conn, row):
    if row is None:
        return None
    batch = dict(row)
    batch["fingerprint"] = json.loads(batch.pop("fingerprint_json") or "null")
    batch["gate"] = json.loads(batch.pop("gate_json") or "null")
    batch["agent"] = json.loads(batch.pop("agent_json", None) or "null")
    batch["picks"] = [
        {**json.loads(item["evidence_json"]), "id": item["id"]}
        for item in conn.execute(
            "SELECT id, evidence_json FROM daily_picks WHERE batch_id = ? ORDER BY rank",
            (batch["id"],),
        )
    ]
    return batch


def get(day: date | None = None):
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM pick_batches WHERE trade_date = ?" if day else
            "SELECT * FROM pick_batches ORDER BY trade_date DESC LIMIT 1",
            (day.isoformat(),) if day else (),
        ).fetchone()
        return _read(conn, row)


def records(start: date, end: date):
    with connection() as conn:
        return [
            _read(conn, row)
            for row in conn.execute(
                "SELECT * FROM pick_batches WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date DESC",
                (start.isoformat(), end.isoformat()),
            )
        ]


def recent(limit: int = 6):
    """最近 N 个批次；面板不可用时的降级读取。"""
    with connection() as conn:
        return [
            _read(conn, row)
            for row in conn.execute(
                "SELECT * FROM pick_batches ORDER BY trade_date DESC LIMIT ?", (int(limit),)
            )
        ]


def save(day, for_date, status, reason, *, version, fingerprint=None, ranking_id=None,
         gate=None, picks=(), agent=None, refresh_selection=False, force=False):
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        key = day.isoformat()
        row = conn.execute("SELECT * FROM pick_batches WHERE trade_date = ?", (key,)).fetchone()
        if row and row["status"] == "generated":
            has_picks = conn.execute(
                "SELECT COUNT(*) FROM daily_picks WHERE batch_id = ?", (row["id"],)
            ).fetchone()[0]
            prior_selection = json.loads(row["fingerprint_json"] or "{}") or {}
            refresh = (refresh_selection and status == "generated" and
                       (row["rule_version"] != version or
                        prior_selection.get("selection") != (fingerprint or {}).get("selection")))
            if has_picks and not refresh and not force:
                return _read(conn, row)
            conn.execute("DELETE FROM daily_picks WHERE batch_id = ?", (row["id"],))
        conn.execute(
            """INSERT INTO pick_batches(trade_date, for_date, status, reason,
                fingerprint_json, ranking_batch_id, rule_version, gate_json, agent_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(trade_date) DO UPDATE SET for_date=excluded.for_date,
                 status=excluded.status, reason=excluded.reason,
                 fingerprint_json=excluded.fingerprint_json,
                 ranking_batch_id=excluded.ranking_batch_id, rule_version=excluded.rule_version,
                 gate_json=excluded.gate_json, agent_json=excluded.agent_json,
                 created_at=excluded.created_at""",
            (key, for_date.isoformat() if for_date else None, status, reason, _json(fingerprint),
             ranking_id, version, _json(gate), _json(agent), now_iso()),
        )
        row = conn.execute("SELECT * FROM pick_batches WHERE trade_date = ?", (key,)).fetchone()
        conn.executemany(
            "INSERT INTO daily_picks(batch_id, symbol, rank, evidence_json) VALUES (?, ?, ?, ?)",
            [(row["id"], pick["symbol"], pick["rank"], _json(pick)) for pick in picks],
        )
        return _read(conn, row)
