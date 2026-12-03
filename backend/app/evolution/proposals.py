"""Proposals: a card becomes a concrete, reversible change to one module.

P2 deliberately supports only ``paper_param`` on ``limit_pct``: the change is
injected into the existing weekly adaptation candidate list, so it must pass the
same two-window gate and the same shadow/revert machinery as any other policy
change. No prompt or cross-module default is touched in this phase.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Optional

from app.agents import experience
from app.db import connection, now_iso


def _slot_of(evidence: list[dict[str, Any]]) -> Optional[int]:
    slots = [item.get("slot") for item in evidence if item.get("slot")]
    return int(max(set(slots))) if slots else None


def propose(day: Optional[date] = None) -> dict[str, int]:
    """Create candidate proposals from paper cards. Idempotent by fingerprint."""
    from app.paper.reset_auto import SLOTS, summary

    created = skipped = 0
    cutoff = (summary() or {}).get("last_day")
    cards = experience.list_experiences(source="paper", status="candidate", limit=100)
    with connection() as conn:
        for card in cards:
            action = card.get("action") or {}
            if action.get("target") != "paper_param" or action.get("key") != "limit_pct":
                continue
            detail = experience.details(int(card["id"])) or {}
            evidence = [item for item in (detail.get("evidence") or [])
                        if item.get("slot") in SLOTS and (not cutoff or (item.get("day") or "") > cutoff)]
            if cutoff and len(evidence) < 3:
                continue
            slot = _slot_of(evidence)
            if slot is None:
                continue
            fingerprint = f"{card['fingerprint']}:paper_param:{slot}"
            existing = conn.execute(
                "SELECT id FROM evolution_proposals WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            if existing:
                skipped += 1
                continue
            payload = {
                "slot": slot,
                "key": "limit_pct",
                "delta": float(action.get("delta") or -3),
            }
            conn.execute(
                "INSERT INTO evolution_proposals(fingerprint, source, scope, target, "
                "target_key, slot, payload_json, rationale, status, evidence_json, "
                "created_at, updated_at) VALUES(?, 'paper', ?, 'paper_param', ?, ?, ?, ?, "
                "'candidate', ?, ?, ?)",
                (
                    fingerprint, card["scope"], "limit_pct", slot,
                    json.dumps(payload, ensure_ascii=False),
                    card.get("lesson") or "",
                    json.dumps({"card_id": card["id"],
                                "fingerprint": card["fingerprint"]}, ensure_ascii=False),
                    now_iso(), now_iso(),
                ),
            )
            created += 1
    return {"created": created, "skipped": skipped}


def pending_paper_params(slot: int) -> list[dict[str, Any]]:
    """Candidate proposals for one book, expressed against its current policy."""
    from app.paper import agents

    active = agents.active_policy(slot)
    if active is None:
        return []
    current = float((active.get("spec") or {}).get("limit_pct", 95.0))
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM evolution_proposals WHERE status = 'candidate' "
            "AND target = 'paper_param' AND slot = ? ORDER BY id LIMIT 1",
            (slot,),
        ).fetchall()
    output = []
    for row in rows:
        payload = json.loads(row["payload_json"])
        target = max(50.0, min(100.0, current + float(payload.get("delta") or 0)))
        # Only allow proposals that tighten the cap: after a risk tripwire the
        # active cap may already be 30%, and a stale -3pp proposal would otherwise
        # *raise* it back to the 50% floor.
        if target >= current - 0.01:
            continue
        output.append({
            "id": int(row["id"]),
            "limit_pct": round(target, 2),
            "reason": row["rationale"] or "",
        })
    return output


def mark_matching(
    slot: int, policy_id: int, previous_limit: float, new_limit: float, day: str
) -> int:
    """Promote candidate proposals already satisfied by a manual/adaptive change."""
    marked = 0
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM evolution_proposals WHERE status = 'candidate' "
            "AND target = 'paper_param' AND slot = ?",
            (slot,),
        ).fetchall()
        for row in rows:
            payload = json.loads(row["payload_json"])
            target = float(previous_limit) + float(payload.get("delta") or 0)
            if abs(target - float(new_limit)) < 0.01:
                conn.execute(
                    "UPDATE evolution_proposals SET status = 'promoted', policy_id = ?, "
                    "promoted_at = ?, updated_at = ? WHERE id = ?",
                    (policy_id, day, now_iso(), row["id"]),
                )
                marked += 1
    return marked


def mark_promoted(proposal_id: int, policy_id: int, day: str) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE evolution_proposals SET status = 'promoted', policy_id = ?, "
            "promoted_at = ?, updated_at = ? WHERE id = ? AND status IN ('candidate', 'validated')",
            (policy_id, day, now_iso(), int(proposal_id)),
        )


def mark_rolled_back_for_policy(policy_id: int, reason: str) -> int:
    with connection() as conn:
        cursor = conn.execute(
            "UPDATE evolution_proposals SET status = 'rolled_back', rolled_back_at = ?, "
            "rollback_reason = ?, updated_at = ? WHERE policy_id = ? AND status = 'promoted'",
            (now_iso(), reason, now_iso(), int(policy_id)),
        )
        return cursor.rowcount


def sync_status() -> int:
    """A promoted proposal whose policy is no longer active was rolled back."""
    changed = 0
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, policy_id FROM evolution_proposals WHERE status = 'promoted' "
            "AND policy_id IS NOT NULL"
        ).fetchall()
        for row in rows:
            policy = conn.execute(
                "SELECT status FROM paper_policies WHERE id = ?", (row["policy_id"],)
            ).fetchone()
            if policy and policy["status"] != "active":
                reason = "关联策略版本已退役/回滚"
                conn.execute(
                    "UPDATE evolution_proposals SET status = 'rolled_back', "
                    "rolled_back_at = ?, rollback_reason = ?, updated_at = ? WHERE id = ?",
                    (now_iso(), reason, now_iso(), row["id"]),
                )
                changed += 1
    return changed


def list_proposals(limit: int = 50) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM evolution_proposals ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit), 200)),),
        ).fetchall()
    return [
        {
            "id": row["id"], "source": row["source"], "scope": row["scope"],
            "target": row["target"], "target_key": row["target_key"], "slot": row["slot"],
            "payload": json.loads(row["payload_json"]),
            "rationale": row["rationale"], "status": row["status"],
            "evidence": json.loads(row["evidence_json"]) if row["evidence_json"] else {},
            "policy_id": row["policy_id"], "created_at": row["created_at"],
            "promoted_at": row["promoted_at"], "rolled_back_at": row["rolled_back_at"],
            "rollback_reason": row["rollback_reason"],
        }
        for row in rows
    ]
