"""Read-only projection of the Skill manifest and existing evolution records."""

from __future__ import annotations

import json
from dataclasses import replace

from app import skills
from app.db import connection
from app.paper import skill_evolution as paper
from app.skills import registry

HISTORY_LIMIT = 40


def _object(value):
    try:
        result = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _current(db, tables, seed):
    """Do not call runtime resolve(): an invalid pointer can trigger a write there."""
    active, source, warning = seed, "manifest", None
    if {"skill_pointers", "skill_versions"} <= tables and (
        {"strategy_compose", "portfolio"} & set(seed.roles)
    ):
        row = db.execute(
            "SELECT v.* FROM skill_pointers p LEFT JOIN skill_versions v "
            "ON v.skill_id=p.skill_id AND v.version=p.version WHERE p.skill_id=?", (seed.id,),
        ).fetchone()
        if row is not None:
            try:
                if row["blocked"] or not row["skill_id"]:
                    raise skills.SkillError("不可用的正式指针")
                active, source = registry._skill(row), "registry"
            except (skills.SkillError, TypeError, ValueError):
                warning = "正式指针不可用：此处只读展示清单回退版本，未触发自动回滚。"
    if seed.id == "portfolio-decision" and {"paper_skill_proposals", "paper_skill_releases"} <= tables:
        override = paper._active(db, active)
        if override != active:
            active, source = override, "paper"
    return active, source, warning


def _summary(db, tables, active, source, warning):
    changes = []
    if "skill_releases" in tables:
        changes.append(db.execute(
            "SELECT MAX(created) FROM skill_releases WHERE skill_id=?", (active.id,),
        ).fetchone()[0])
    if active.id == "portfolio-decision" and "paper_skill_releases" in tables:
        changes.append(db.execute("SELECT MAX(at) FROM paper_skill_releases").fetchone()[0])
    return dict(id=active.id, version=active.version, roles=list(active.roles),
                summary=active.summary, source=source, warning=warning,
                last_change=max((at for at in changes if at), default=None))


def catalog():
    with connection() as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        tables = _tables(db)
        return [_summary(db, tables, *_current(db, tables, seed)) for seed in skills.all_skills()
                if seed.status == "champion"]


def _version(item, source, *, status="recorded", parent=None, reason=None):
    return dict(version=item.version, summary=item.summary, body=item.text, source=source,
                status=status, parent=parent, reason=reason)


def _parent(value, skill_id):
    prefix = f"{skill_id}@"
    return value[len(prefix):] if value and value.startswith(prefix) else value


def _history(rows, kind, source, *, at, baseline=None, challenger=None, state=None, reason=None,
             run_id=None, metrics=None):
    return dict(key=f"{source}-{kind}-{rows['id']}", kind=kind, source=source,
                at=at, baseline=baseline, challenger=challenger, state=state, reason=reason,
                run_id=run_id, metrics=metrics)


def detail(skill_id):
    manifest = [item for item in skills.all_skills() if item.id == skill_id]
    seed = next((item for item in manifest if item.status == "champion"), None)
    if seed is None:
        return None
    with connection() as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        tables = _tables(db)
        active, source, warning = _current(db, tables, seed)
        versions = {item.version: _version(item, "manifest", status=item.status)
                    for item in manifest}
        history = []
        if "skill_versions" in tables:
            for row in db.execute(
                "SELECT * FROM skill_versions WHERE skill_id=? ORDER BY rowid DESC", (skill_id,),
            ):
                try:
                    item = registry._skill(row)
                except (skills.SkillError, TypeError, ValueError):
                    continue
                proposal = _object(row["proposal"])
                versions[item.version] = _version(
                    item, "registry", status="blocked" if row["blocked"] else (
                        "candidate" if proposal else "recorded"),
                    parent=_parent(row["parent"], skill_id), reason=proposal.get("reason"),
                )
        if "skill_runs" in tables:
            for row in db.execute(
                "SELECT * FROM skill_runs WHERE skill_id=? ORDER BY id DESC LIMIT ?",
                (skill_id, HISTORY_LIMIT),
            ):
                report, protocol = _object(row["report"]), _object(row["protocol"])
                confirm = report.get("confirmation_result") or {}
                history.append(_history(
                    row, "validation", "registry", at=row["started"], baseline=row["baseline"],
                    challenger=row["challenger"], state=row["state"],
                    reason=report.get("reason") or report.get("release_note"), run_id=row["id"],
                    metrics=dict(
                        contexts=len(protocol["holdout"]) if isinstance(protocol.get("holdout"), list) else None,
                        delta_per_10_slots=report.get("delta_per_10_slots"), ci95=report.get("ci95"),
                        confirmation=confirm.get("decision") if isinstance(confirm, dict) else None,
                    ),
                ))
        if "skill_releases" in tables:
            for row in db.execute(
                "SELECT * FROM skill_releases WHERE skill_id=? ORDER BY id DESC LIMIT ?",
                (skill_id, HISTORY_LIMIT),
            ):
                history.append(_history(
                    row, "release", "registry", at=row["created"], baseline=row["old_version"],
                    challenger=row["new_version"], state=row["action"], reason=row["reason"], run_id=row["run_id"],
                ))
                if row["action"] in ("publish", "rollback"):
                    # A pending candidate label must not be shown for a previously published version.
                    released = row["new_version"] if row["action"] == "publish" else row["old_version"]
                    if released in versions and versions[released]["status"] == "candidate":
                        versions[released]["status"] = "released"
        if "skill_evolution_events" in tables:
            for row in db.execute(
                "SELECT * FROM skill_evolution_events WHERE skill_id=? ORDER BY id DESC LIMIT ?",
                (skill_id, HISTORY_LIMIT),
            ):
                history.append(_history(row, "event", "registry", at=row["created"], reason=row["reason"]))
        if skill_id == "portfolio-decision":
            _paper_history(db, tables, seed, versions, history)
        selected = versions.get(active.version, {})
        versions[active.version] = _version(
            active, source, status="active", parent=selected.get("parent"), reason=selected.get("reason"),
        )
        for item in versions.values():
            if item["status"] in ("champion", "active") and item["version"] != active.version:
                item["status"] = "recorded"
        calls = []
        if "skill_calls" in tables:
            calls = [dict(row) for row in db.execute(
                "SELECT module,ref_id,version,created_at FROM skill_calls "
                "WHERE skill_id=? ORDER BY id DESC LIMIT ?", (skill_id, HISTORY_LIMIT),
            )]
        summary = _summary(db, tables, active, source, warning)
    history.sort(key=lambda event: event["at"], reverse=True)
    return dict(skill=summary, versions=list(versions.values()),
                history=history[:HISTORY_LIMIT], calls=calls)


def _paper_history(db, tables, seed, versions, history):
    if "paper_skill_proposals" not in tables:
        return
    for row in db.execute("SELECT * FROM paper_skill_proposals ORDER BY id DESC"):
        parent = _parent(row["parent"], seed.id)
        evidence = _object(row["evidence"])
        item = replace(seed, version=row["version"], text=row["body"])
        versions[item.version] = _version(
            item, "paper", status=row["status"], parent=parent, reason=evidence.get("reason"),
        )
        metrics = paper._gate(paper._results(db, row["id"])) if "paper_skill_trials" in tables else None
        history.append(_history(
            row, "proposal", "paper", at=row["day"], baseline=parent,
            challenger=item.version, state=row["status"], reason=evidence.get("reason"), metrics=metrics,
        ))
    if "paper_skill_releases" in tables:
        for row in db.execute(
            "SELECT r.*, p.version, p.parent FROM paper_skill_releases r "
            "JOIN paper_skill_proposals p ON p.id=r.proposal_id ORDER BY r.id DESC LIMIT ?", (HISTORY_LIMIT,),
        ):
            older, newer = _parent(row["parent"], seed.id), row["version"]
            if row["action"] == "rollback":
                # The legacy ledger doesn't record the actual rollback target.
                older, newer = newer, None
            history.append(_history(
                row, "release", "paper", at=row["at"], baseline=older, challenger=newer,
                state=row["action"], reason=_object(row["detail"]).get("reason"),
            ))
