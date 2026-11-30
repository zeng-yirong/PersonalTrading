"""Persist immutable recommendations and mutable review snapshots."""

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
    batch["picks"] = [
        {**json.loads(item["evidence_json"]), "id": item["id"],
         "review": json.loads(item["result_json"] or "null")}
        for item in conn.execute(
            "SELECT p.id, p.evidence_json, r.result_json FROM daily_picks p "
            "LEFT JOIN pick_reviews r ON r.pick_id = p.id WHERE batch_id = ? ORDER BY rank",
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


def records(start: date | None = None, *, before: date | None = None, generated=False):
    where, params = [], []
    if start:
        where.append("trade_date >= ?")
        params.append(start.isoformat())
    if before:
        where.append("trade_date < ?")
        params.append(before.isoformat())
    if generated:
        where.append("status = 'generated'")
    with connection() as conn:
        sql = "SELECT * FROM pick_batches"
        if where:
            sql += " WHERE " + " AND ".join(where)
        return [
            _read(conn, row)
            for row in conn.execute(sql + " ORDER BY trade_date DESC", params)
        ]


def save(day, for_date, status, reason, *, version, fingerprint=None, ranking_id=None,
         gate=None, picks=()):
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        key = day.isoformat()
        row = conn.execute("SELECT * FROM pick_batches WHERE trade_date = ?", (key,)).fetchone()
        if row and row["status"] == "generated":
            has_picks = conn.execute(
                "SELECT COUNT(*) FROM daily_picks WHERE batch_id = ?", (row["id"],)
            ).fetchone()[0]
            if has_picks:
                return _read(conn, row)
            # 空清单可以被下一次生成替换（当天还没有值得冻结的推荐）。
            conn.execute("DELETE FROM pick_batches WHERE id = ?", (row["id"],))
        conn.execute(
            """INSERT INTO pick_batches(trade_date, for_date, status, reason,
                fingerprint_json, ranking_batch_id, rule_version, gate_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(trade_date) DO UPDATE SET for_date=excluded.for_date,
                 status=excluded.status, reason=excluded.reason,
                 fingerprint_json=excluded.fingerprint_json,
                 ranking_batch_id=excluded.ranking_batch_id, rule_version=excluded.rule_version,
                 gate_json=excluded.gate_json, created_at=excluded.created_at""",
            (key, for_date.isoformat() if for_date else None, status, reason, _json(fingerprint),
             ranking_id, version, _json(gate), now_iso()),
        )
        row = conn.execute("SELECT * FROM pick_batches WHERE trade_date = ?", (key,)).fetchone()
        conn.executemany(
            "INSERT INTO daily_picks(batch_id, symbol, rank, evidence_json) VALUES (?, ?, ?, ?)",
            [(row["id"], pick["symbol"], pick["rank"], _json(pick)) for pick in picks],
        )
        return _read(conn, row)


def save_reviews(results):
    with connection() as conn:
        conn.executemany(
            """INSERT INTO pick_reviews(pick_id, result_json, updated_at) VALUES (?, ?, ?)
               ON CONFLICT(pick_id) DO UPDATE SET result_json=excluded.result_json,
               updated_at=excluded.updated_at
               WHERE result_json != excluded.result_json""",
            [(pick_id, _json(result), now_iso()) for pick_id, result in results],
        )
