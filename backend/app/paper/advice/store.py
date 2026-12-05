"""Persistence for the manual advisor: one profile row and the advice log."""

from __future__ import annotations

import json
from typing import Any, Optional

from app.db import connection, now_iso
from app.paper.advice import profiles as profile_mod


def get_profile() -> dict[str, Any]:
    with connection() as conn:
        row = conn.execute("SELECT * FROM manual_profile WHERE id = 1").fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO manual_profile(id, risk_level, updated_at) VALUES(1, ?, ?)",
                (profile_mod.DEFAULT_LEVEL, now_iso()),
            )
            level = profile_mod.DEFAULT_LEVEL
        else:
            level = row["risk_level"]
    return profile_mod.get(level)


def set_profile(level: str) -> dict[str, Any]:
    profile = profile_mod.get(level)
    with connection() as conn:
        conn.execute(
            "INSERT INTO manual_profile(id, risk_level, updated_at) VALUES(1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET risk_level = excluded.risk_level, "
            "updated_at = excluded.updated_at",
            (profile["level"], now_iso()),
        )
    return profile


def _record(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "day": row["day"],
        "as_of": row["as_of"],
        "snapshot_hash": row["snapshot_hash"],
        "profile_version": row["profile_version"],
        "risk_level": row["risk_level"],
        "market": json.loads(row["market_json"]),
        "context": json.loads(row["context_json"]),
        "advice": json.loads(row["advice_json"]),
        "model": row["model"],
        "prompt_tokens": int(row["prompt_tokens"] or 0),
        "completion_tokens": int(row["completion_tokens"] or 0),
        "degraded": bool(row["degraded"]),
        "skill": row["skill"],
        "created_at": row["created_at"],
    }


def find(snapshot_hash: str) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM manual_advice WHERE snapshot_hash = ?", (snapshot_hash,)
        ).fetchone()
    return _record(row) if row else None


def _json(value: Any) -> str:
    """Contexts contain dates from the market snapshot; keep them readable."""
    return json.dumps(value, ensure_ascii=False, default=str)


def save(
    *,
    day: str,
    as_of: str,
    snapshot_hash: str,
    profile: dict[str, Any],
    market: dict[str, Any],
    context: dict[str, Any],
    advice: dict[str, Any],
    model: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    degraded: bool = False,
    skill: str = "",
) -> int:
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO manual_advice(day, as_of, snapshot_hash, profile_version, risk_level, "
            "market_json, context_json, advice_json, model, prompt_tokens, completion_tokens, "
            "degraded, skill, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                day, as_of, snapshot_hash, profile["version"], profile["level"],
                _json(market), _json(context), _json(advice),
                model, int(prompt_tokens), int(completion_tokens),
                int(bool(degraded)), skill, now_iso(),
            ),
        )
        return int(cursor.lastrowid)


def get(advice_id: int) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM manual_advice WHERE id = ?", (int(advice_id),)
        ).fetchone()
    return _record(row) if row else None


def latest() -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM manual_advice ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return _record(row) if row else None


def history(limit: int = 20) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM manual_advice ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
    return [_record(row) for row in rows]


def replace(
    *,
    snapshot_hash: str,
    day: str,
    as_of: str,
    profile: dict[str, Any],
    market: dict[str, Any],
    context: dict[str, Any],
    advice: dict[str, Any],
    model: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    degraded: bool = False,
    skill: str = "",
) -> int:
    """Force-refresh: replace the cached row for the same snapshot."""
    with connection() as conn:
        conn.execute("DELETE FROM manual_advice WHERE snapshot_hash = ?", (snapshot_hash,))
    return save(
        day=day, as_of=as_of, snapshot_hash=snapshot_hash, profile=profile,
        market=market, context=context, advice=advice, model=model,
        prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
        degraded=degraded, skill=skill,
    )
