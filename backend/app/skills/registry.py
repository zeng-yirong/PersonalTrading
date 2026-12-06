"""Transactional registry for frozen skills, experiment evidence and active pointers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.db import connection
from app.skills import MAX_CHARS, Skill, SkillError
from app.skills.compose_experiment import text_digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS skill_versions (
 skill_id TEXT NOT NULL, version TEXT NOT NULL, body TEXT NOT NULL, summary TEXT NOT NULL,
 roles TEXT NOT NULL, digest TEXT NOT NULL, parent TEXT, proposal TEXT, blocked INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(skill_id, version)
);
CREATE TABLE IF NOT EXISTS skill_pointers (
 skill_id TEXT PRIMARY KEY, version TEXT NOT NULL, previous TEXT, release_id INTEGER
);
CREATE TABLE IF NOT EXISTS skill_runs (
 id INTEGER PRIMARY KEY, skill_id TEXT NOT NULL, baseline TEXT NOT NULL, challenger TEXT,
 evidence_id TEXT NOT NULL, policy_sha TEXT NOT NULL, protocol TEXT NOT NULL, started TEXT NOT NULL,
 calls INTEGER NOT NULL, state TEXT NOT NULL, report TEXT, report_sha TEXT,
 UNIQUE(skill_id, evidence_id)
);
CREATE TABLE IF NOT EXISTS skill_evidence (
 skill_id TEXT NOT NULL, evidence_key TEXT NOT NULL, run_id INTEGER NOT NULL,
 PRIMARY KEY(skill_id, evidence_key)
);
CREATE TABLE IF NOT EXISTS skill_eval_windows (
 skill_id TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, run_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_releases (
 id INTEGER PRIMARY KEY, skill_id TEXT NOT NULL, old_version TEXT NOT NULL,
 new_version TEXT NOT NULL, run_id INTEGER, action TEXT NOT NULL, reason TEXT NOT NULL,
 created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_health (
 id INTEGER PRIMARY KEY, release_id INTEGER NOT NULL, version TEXT NOT NULL, digest TEXT NOT NULL,
 outcome TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_evolution_events (
 id INTEGER PRIMARY KEY, skill_id TEXT NOT NULL, created TEXT NOT NULL, reason TEXT NOT NULL
);
"""


def stamp():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def encode(data) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(data) -> str:
    return hashlib.sha256(encode(data).encode("utf-8")).hexdigest()


def _identity(skill: Skill) -> str:
    return digest([skill.id, skill.version, text_digest(skill.text), skill.summary, list(skill.roles)])


def install():
    with connection() as db:
        db.executescript(SCHEMA)


def _row(db, sid, version):
    return db.execute("SELECT * FROM skill_versions WHERE skill_id=? AND version=?", (sid, version)).fetchone()


def _skill(row) -> Skill:
    if row is None:
        raise SkillError("冻结 Skill 不存在")
    item = Skill(row["skill_id"], row["version"], "champion", tuple(json.loads(row["roles"])),
                 row["summary"], row["body"])
    if len(item.text) > MAX_CHARS or row["digest"] != _identity(item):
        raise SkillError("冻结 Skill 内容摘要不符")
    return item


def _insert(db, item, parent=None, proposal=None):
    db.execute("INSERT INTO skill_versions(skill_id,version,body,summary,roles,digest,parent,proposal) "
               "VALUES (?,?,?,?,?,?,?,?)", (item.id, item.version, item.text, item.summary,
                encode(list(item.roles)), _identity(item), parent, encode(proposal) if proposal else None))


def seed(item: Skill) -> None:
    install()
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        old = _row(db, item.id, item.version)
        if old is None:
            _insert(db, item)
        elif _identity(_skill(old)) != _identity(item):
            raise SkillError("已登记 Skill 不能同名修改")
        db.execute("INSERT OR IGNORE INTO skill_pointers(skill_id,version) VALUES (?,?)", (item.id, item.version))


def _rollback(db, pointer, reason) -> bool:
    sid, old, prior = pointer["skill_id"], pointer["version"], pointer["previous"]
    history = db.execute("SELECT old_version FROM skill_releases WHERE skill_id=? AND action='publish' "
                         "ORDER BY id DESC", (sid,)).fetchall()
    healthy = None
    for version in (prior, *(r[0] for r in history)):
        if not version or version == old:
            continue
        target = _row(db, sid, version)
        try:
            _skill(target)
        except (SkillError, TypeError, ValueError):
            continue
        if not target["blocked"]:
            healthy = version
            break
    if not healthy:
        return False
    db.execute("UPDATE skill_versions SET blocked=1 WHERE skill_id=? AND version=?", (sid, old))
    db.execute("INSERT INTO skill_releases(skill_id,old_version,new_version,action,reason,created) "
               "VALUES (?,?,?,'rollback',?,?)", (sid, old, healthy, reason, stamp()))
    db.execute("UPDATE skill_pointers SET version=?,previous=NULL,release_id=NULL WHERE skill_id=?", (healthy, sid))
    return True


def resolve(seed_item: Skill) -> Skill:
    try:
        with connection() as db:
            pointer = db.execute("SELECT * FROM skill_pointers WHERE skill_id=?", (seed_item.id,)).fetchone()
            if pointer is None:
                return seed_item
            try:
                row = _row(db, seed_item.id, pointer["version"])
                skill = _skill(row)
                if row["blocked"]:
                    raise SkillError("正式指针指向已隔离版本")
                return skill
            except (SkillError, ValueError, TypeError):
                db.execute("BEGIN IMMEDIATE")
                fresh = db.execute("SELECT * FROM skill_pointers WHERE skill_id=?", (seed_item.id,)).fetchone()
                if fresh["version"] == pointer["version"] and fresh["release_id"] == pointer["release_id"]:
                    try:
                        _rollback(db, fresh, "integrity_failure")
                    except (SkillError, ValueError, TypeError):
                        pass
                    else:
                        fresh = db.execute("SELECT * FROM skill_pointers WHERE skill_id=?", (seed_item.id,)).fetchone()
                try:
                    row = _row(db, seed_item.id, fresh["version"])
                    resolved = _skill(row)
                    if not row["blocked"]:
                        return resolved
                except (SkillError, ValueError, TypeError):
                    pass
                return seed_item
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return seed_item
        raise


def event(sid: str, reason: str) -> None:
    with connection() as db:
        db.execute("INSERT INTO skill_evolution_events(skill_id,created,reason) VALUES (?,?,?)", (sid, stamp(), reason))


def _reused(db, sid, keys, windows):
    return (any(db.execute("SELECT 1 FROM skill_evidence WHERE skill_id=? AND evidence_key=?", (sid, k)).fetchone()
                for k in keys)
            or any(db.execute("SELECT 1 FROM skill_eval_windows WHERE skill_id=? AND start<=? AND end>=?",
                              (sid, end, start)).fetchone() for start, end in windows))


def evidence_available(sid, evidence_id, keys, windows):
    with connection() as db:
        return (not db.execute("SELECT 1 FROM skill_runs WHERE skill_id=? AND evidence_id=?",
                               (sid, evidence_id)).fetchone() and not _reused(db, sid, keys, windows))


def reserve(base, evidence_id, policy_sha, protocol, calls, limit, keys, windows=()):
    now = stamp()
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        # Expired work is not eligible to release and its budget/evidence stays consumed.
        cutoff = (datetime.fromisoformat(now) - timedelta(hours=24)).isoformat()
        db.execute("UPDATE skill_runs SET state='expired' WHERE state='running' AND started<?", (cutoff,))
        pointer = db.execute("SELECT version FROM skill_pointers WHERE skill_id=?", (base.id,)).fetchone()
        if pointer is None or pointer["version"] != base.version or _identity(_skill(_row(db, base.id, base.version))) != _identity(base):
            return None, "baseline_changed"
        if db.execute("SELECT 1 FROM skill_runs WHERE skill_id=? AND evidence_id=?",
                      (base.id, evidence_id)).fetchone():
            return None, "busy_or_already_processed"
        running = db.execute(
            "SELECT COUNT(*) FROM skill_runs WHERE skill_id=? AND state='running'", (base.id,),
        ).fetchone()[0]
        if running >= 2:
            return None, "busy_or_already_processed"
        if _reused(db, base.id, keys, windows):
            return None, "holdout_already_used"
        used = db.execute("SELECT COALESCE(SUM(calls),0) FROM skill_runs WHERE skill_id=? AND substr(started,1,7)=?",
                          (base.id, now[:7])).fetchone()[0]
        proposals = db.execute("SELECT COUNT(*) FROM skill_runs WHERE skill_id=? AND challenger IS NOT NULL "
                               "AND substr(started,1,7)=?", (base.id, now[:7])).fetchone()[0]
        if calls < 1 or used + calls > limit or proposals >= 2:
            return None, "monthly_budget_or_proposal_limit"
        cursor = db.execute("INSERT INTO skill_runs(skill_id,baseline,evidence_id,policy_sha,protocol,started,calls,state) "
                            "VALUES (?,?,?,?,?,?,?,'running')",
                            (base.id, base.version, evidence_id, policy_sha, encode(protocol), now, calls))
        return cursor.lastrowid, None


def register(run_id, base, challenger, proposal, keys, windows=()):
    old, new = base.text.strip(), challenger.text.strip()
    edits = proposal["edits"]
    reconstructed = old
    for edit in edits:
        before, after = edit["before"], edit["after"]
        if not before or before == after or reconstructed.count(before) != 1:
            raise SkillError("提案改动无法定位或没有变更")
        reconstructed = reconstructed.replace(before, after, 1)
    if (not 1 <= len(edits) <= 2 or new != reconstructed or len(new) * 100 > len(old) * 115
        or len(new) > MAX_CHARS or challenger.id != base.id or challenger.roles != base.roles
        or challenger.version != f"evo-{text_digest(new)[:16]}" or challenger.version == base.version):
        raise SkillError("挑战版超出文本变更约束")
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        run = db.execute("SELECT * FROM skill_runs WHERE id=?", (run_id,)).fetchone()
        if not run or run["state"] != "running" or run["challenger"] or run["skill_id"] != base.id or run["baseline"] != base.version:
            raise SkillError("登记对象与冻结运行不匹配")
        dev = {r["snapshot_sha"]: r["block"] for r in json.loads(run["protocol"])["development"]}
        evidence = set(proposal["evidence"])
        if not evidence <= dev.keys() or len({dev[key] for key in evidence}) < 3:
            raise SkillError("提案证据必须来自三个独立开发块")
        pointer = db.execute("SELECT version FROM skill_pointers WHERE skill_id=?", (base.id,)).fetchone()
        if not pointer or pointer["version"] != base.version:
            raise SkillError("正式基线已变更")
        rows = db.execute("SELECT body FROM skill_versions WHERE skill_id=?", (base.id,)).fetchall()
        if any(text_digest(row["body"]) == text_digest(challenger.text) for row in rows):
            raise SkillError("相同正文已经登记，不重复试验")
        if _reused(db, base.id, keys, windows):
            raise SkillError("封存验收证据或行情区间已使用")
        _insert(db, challenger, base.version, proposal)
        db.executemany("INSERT INTO skill_evidence VALUES (?,?,?)", [(base.id, key, run_id) for key in keys])
        db.executemany("INSERT INTO skill_eval_windows VALUES (?,?,?,?)",
                       [(base.id, start, end, run_id) for start, end in windows])
        db.execute("UPDATE skill_runs SET challenger=? WHERE id=?", (challenger.version, run_id))


def finish(run_id, report, *, allow_release=False, policy_sha="", trade_days_since=None):
    """Finalize once; a pass is usable only from its own frozen run and current pointer."""
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        run = db.execute("SELECT * FROM skill_runs WHERE id=?", (run_id,)).fetchone()
        if not run or run["state"] != "running":
            return "already_final"
        sid, base, candidate = run["skill_id"], run["baseline"], run["challenger"]
        state = report["decision"]
        if state not in {"pass", "retain", "insufficient_evidence"}:
            raise ValueError("未知裁决")
        if state == "pass":
            pointer = db.execute("SELECT * FROM skill_pointers WHERE skill_id=?", (sid,)).fetchone()
            version = _row(db, sid, candidate)
            baseline = _row(db, sid, base)
            last = db.execute("SELECT created FROM skill_releases WHERE skill_id=? AND action='publish' "
                              "ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
            bindings = report.get("bindings", {})
            protocol = json.loads(run["protocol"])
            def evidence_matches(section, name):
                return [(r["context_id"], r["block"]) for r in report.get(section, ())] == [
                    (r["context_id"], r["block"]) for r in protocol.get(name, ())]
            valid = (allow_release and policy_sha == run["policy_sha"] and pointer and pointer["version"] == base
                     and version and baseline and not version["blocked"] and not baseline["blocked"]
                     and report.get("primary_decision") == "pass"
                     and report.get("confirmation_result", {}).get("decision") == "pass"
                     and len(protocol.get("holdout", ())) >= 30 and len(protocol.get("confirmation", ())) >= 6
                     and evidence_matches("pairs", "holdout") and evidence_matches("confirmation_pairs", "confirmation")
                     and bindings == dict(protocol_sha=digest(protocol),
                                          baseline_sha=_identity(_skill(baseline)), challenger_sha=_identity(_skill(version)))
                     and (not last or (trade_days_since and trade_days_since(last["created"][:10]) >= 20)))
            if valid:
                cur = db.execute("INSERT INTO skill_releases(skill_id,old_version,new_version,run_id,action,reason,created) "
                                 "VALUES (?,?,?,?,'publish','historical_paired_pass',?)", (sid, base, candidate, run_id, stamp()))
                db.execute("UPDATE skill_pointers SET previous=?,version=?,release_id=? WHERE skill_id=?",
                           (base, candidate, cur.lastrowid, sid))
                state = "published"
            else:
                state = "retain"
                report = {**report, "release_note": "publication_interlock"}
        db.execute("UPDATE skill_runs SET state=?,report=?,report_sha=? WHERE id=?",
                   (state, encode(report), digest(report), run_id))
        return state


def publish_manual(
    item: Skill, parent: Skill, reason: str, detail: Optional[dict] = None,
) -> int:
    """把模拟盘前瞻门槛通过的版本接到通用正式指针（P4-3）。

    这不是绕过留出评估：调用方必须已完成模块自己的前瞻/留出验收，并在 reason
    与 detail 里写清门槛结果。这里只做原子登记：冻结正文、检查基线未变、写发布
    事件并切换指针。重复发布同一版本是幂等的。
    """
    if item.id != parent.id or item.version == parent.version:
        raise SkillError("发布版本与基线不匹配")
    if len(item.text) > MAX_CHARS:
        raise SkillError("技能正文超过上限")
    install()
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        old = _row(db, parent.id, parent.version)
        if old is None:
            _insert(db, parent)
        elif _identity(_skill(old)) != _identity(parent):
            raise SkillError("基线正文已变更")
        pointer = db.execute("SELECT * FROM skill_pointers WHERE skill_id=?", (parent.id,)).fetchone()
        if pointer is None:
            db.execute("INSERT INTO skill_pointers(skill_id,version) VALUES(?,?)",
                       (parent.id, parent.version))
            pointer = db.execute("SELECT * FROM skill_pointers WHERE skill_id=?", (parent.id,)).fetchone()
        existing = _row(db, item.id, item.version)
        if existing is None:
            _insert(db, item, parent.version, {"reason": reason, "detail": detail or {}})
        elif _identity(_skill(existing)) != _identity(item):
            raise SkillError("同名版本正文不一致")
        release = db.execute(
            "SELECT id FROM skill_releases WHERE skill_id=? AND new_version=? AND action='publish' "
            "ORDER BY id DESC LIMIT 1", (item.id, item.version),
        ).fetchone()
        if release:
            return int(release["id"])
        if pointer["version"] != parent.version:
            raise SkillError("正式指针已不是发布基线")
        cursor = db.execute(
            "INSERT INTO skill_releases(skill_id,old_version,new_version,action,reason,created) "
            "VALUES(?,?,?,'publish',?,?)",
            (item.id, parent.version, item.version, reason, stamp()),
        )
        db.execute(
            "UPDATE skill_pointers SET previous=?,version=?,release_id=? WHERE skill_id=?",
            (parent.version, item.version, cursor.lastrowid, item.id),
        )
        db.execute(
            "INSERT INTO skill_evolution_events(skill_id,created,reason) VALUES(?,?,?)",
            (item.id, stamp(), "manual_publish:" + reason),
        )
        return int(cursor.lastrowid)


def rollback_skill(skill_id: str, reason: str, *, expect: str = "") -> bool:
    """回滚到最近健康版本；``expect`` 防止回滚已被别人替换的指针。"""
    install()
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        pointer = db.execute("SELECT * FROM skill_pointers WHERE skill_id=?", (skill_id,)).fetchone()
        if pointer is None or (expect and pointer["version"] != expect):
            return False
        if not _rollback(db, pointer, reason):
            return False
        db.execute(
            "INSERT INTO skill_evolution_events(skill_id,created,reason) VALUES(?,?,?)",
            (skill_id, stamp(), "manual_rollback:" + reason),
        )
        return True


def observe(item: Skill, outcome: str):
    if outcome not in {"ok", "schema_failure", "zero_qualified"}:
        return
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        pointer = db.execute("SELECT * FROM skill_pointers WHERE skill_id=?", (item.id,)).fetchone()
        if not pointer or pointer["version"] != item.version or not pointer["release_id"]:
            return
        try:
            if _identity(_skill(_row(db, item.id, item.version))) != _identity(item):
                raise SkillError("运行版本摘要与正式指针不符")
        except (SkillError, ValueError, TypeError):
            _rollback(db, pointer, "integrity_failure")
            return
        rid = pointer["release_id"]
        rows = db.execute("SELECT outcome FROM skill_health WHERE release_id=? ORDER BY id", (rid,)).fetchall()
        if len(rows) >= 3:
            return
        db.execute("INSERT INTO skill_health(release_id,version,digest,outcome,created) VALUES (?,?,?,?,?)",
                   (rid, item.version, _identity(item), outcome, stamp()))
        if outcome != "ok" and rows and rows[-1]["outcome"] != "ok":
            _rollback(db, pointer, "two_consecutive_generation_quality_failures")
