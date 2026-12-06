"""技能锦标赛视图（P4-4）：1 champion + 至多 2 个挑战者。

只读：把 `skill_pointers` 的正式版、`skill_versions` 的挑战版和最近一次
`skill_runs` 的裁决拼成一张赛程表，并检查并发/名额。发布和回滚仍走
`registry.publish_manual` / `registry.rollback_skill`，不在本模块里重复实现。
"""

from __future__ import annotations

import json
from typing import Any, Optional

from app import skills
from app.db import connection
from app.skills import registry

CHALLENGER_SLOTS = 2


def _champion(skill_id: str) -> Optional[dict[str, Any]]:
    seed = next((s for s in skills.all_skills() if s.id == skill_id), None)
    if seed is None:
        return None
    for role in seed.roles:
        current = skills.for_role(role)
        if current is not None and current.id == skill_id:
            with connection() as db:
                pointer = db.execute(
                    "SELECT release_id,previous FROM skill_pointers WHERE skill_id=?",
                    (skill_id,),
                ).fetchone()
                release = None
                if pointer and pointer["release_id"]:
                    row = db.execute(
                        "SELECT created,action,old_version,new_version,reason FROM skill_releases "
                        "WHERE id=?", (pointer["release_id"],),
                    ).fetchone()
                    release = dict(row) if row else None
            return {
                "id": current.id,
                "version": current.version,
                "label": current.label,
                "release": release,
            }
    return None


def standings(skill_id: str = "strategy-compose") -> dict[str, Any]:
    champion = _champion(skill_id)
    champion_version = (champion or {}).get("version")
    with connection() as db:
        rows = db.execute(
            "SELECT v.version,v.parent,v.blocked,v.digest,"
            "r.id AS run_id,r.state,r.started,r.report "
            "FROM skill_versions v LEFT JOIN skill_runs r ON r.challenger=v.version "
            "AND r.skill_id=v.skill_id "
            "WHERE v.skill_id=? AND v.parent IS NOT NULL AND v.version<>? "
            "AND NOT EXISTS (SELECT 1 FROM skill_releases rr WHERE rr.skill_id=v.skill_id "
            "AND rr.new_version=v.version AND rr.action='publish') "
            "ORDER BY r.started DESC, v.version",
            (skill_id, champion_version or ""),
        ).fetchall()
    challengers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if row["version"] in seen:
            continue
        seen.add(row["version"])
        report: dict[str, Any] = {}
        if row["report"]:
            try:
                report = json.loads(row["report"])
            except (TypeError, ValueError):
                report = {}
        challengers.append(
            {
                "version": row["version"],
                "parent": row["parent"],
                "blocked": bool(row["blocked"]),
                "run_id": row["run_id"],
                "state": row["state"] or "registered",
                "started": row["started"],
                "decision": report.get("decision"),
                "delta_per_10_slots": report.get("delta_per_10_slots"),
                "ci95": report.get("ci95"),
            }
        )
    # 只把未封禁的挑战者算进赛程；历史版本仍留在表里供审计。
    active = [item for item in challengers if not item["blocked"]]
    shown = active[:CHALLENGER_SLOTS]
    return {
        "skill_id": skill_id,
        "champion": champion,
        "challengers": shown,
        "slots": {"champion": 1 if champion else 0, "challenger": CHALLENGER_SLOTS},
        "used": {"champion": 1 if champion else 0, "challenger": len(shown)},
        "available": max(0, CHALLENGER_SLOTS - len(shown)),
        "overflow": active[CHALLENGER_SLOTS:],
    }
