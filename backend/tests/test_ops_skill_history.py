from dataclasses import replace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import skills
from app.config import settings
from app.db import connection, init_db
from app.routers.ops import router
from app.skills import registry


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "local.db"))
    init_db()
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        yield client


def test_manifest_only_skill_and_unknown_id(client):
    catalog = client.get("/api/ops/skills").json()
    assert {item["id"] for item in catalog} == {item.id for item in skills.all_skills()
                                               if item.status == "champion"}
    result = client.get("/api/ops/skills/equity-desk").json()
    assert result["skill"]["source"] == "manifest"
    assert result["skill"]["last_change"] is None
    assert result["versions"][0]["body"]
    assert result["history"] == result["calls"] == []
    assert client.get("/api/ops/skills/unknown").status_code == 404


def test_history_uses_frozen_pointer_and_original_call_versions(client):
    base = next(s for s in skills.all_skills() if s.id == "strategy-compose")
    registry.seed(base)
    active = replace(base, version="evo-live", text="published rules")
    registry.publish_manual(active, base, "test release", {})
    candidate = replace(base, version="evo-next", text="candidate rules")
    with connection() as db:
        registry._insert(db, candidate, active.version, {"reason": "test alternate rule"})
        db.execute(
            "INSERT INTO skill_runs(skill_id,baseline,challenger,evidence_id,policy_sha,protocol,"
            "started,calls,state,report) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (base.id, active.version, candidate.version, "test", "sha",
             '{"holdout":[{},{}]}', "2026-12-01T15:00:00+08:00", 2, "retain",
             '{"delta_per_10_slots":0,"ci95":[-1,1],"internal":"not projected"}'),
        )
        db.execute(
            "INSERT INTO skill_calls(module,ref_id,skill_id,version,created_at) VALUES(?,?,?,?,?)",
            ("strategy", 12, base.id, base.version, "2026-12-01T13:00:00+08:00"),
        )
    result = client.get("/api/ops/skills/strategy-compose").json()
    assert result["skill"]["version"] == active.version
    assert result["skill"]["last_change"]
    versions = {item["version"]: item for item in result["versions"]}
    assert versions[active.version]["status"] == "active"
    assert versions[candidate.version]["status"] == "candidate"
    assert versions[candidate.version]["parent"] == active.version
    assert versions[candidate.version]["reason"] == "test alternate rule"
    assert result["calls"][0]["version"] == base.version
    run = next(event for event in result["history"] if event["kind"] == "validation")
    assert run["state"] == "retain"
    assert run["metrics"]["contexts"] == 2
    assert run["metrics"]["delta_per_10_slots"] == 0
    assert "internal" not in run["metrics"]
    assert any(event["state"] == "publish" for event in result["history"])


def test_invalid_pointer_does_not_trigger_rollback_on_read(client):
    base = next(s for s in skills.all_skills() if s.id == "strategy-compose")
    registry.seed(base)
    active = replace(base, version="evo-bad", text="rules")
    registry.publish_manual(active, base, "test release", {})
    with connection() as db:
        db.execute("UPDATE skill_versions SET body='corrupt' WHERE version=?", (active.version,))
    result = client.get("/api/ops/skills/strategy-compose").json()
    assert result["skill"]["version"] == base.version
    assert result["skill"]["warning"]
    with connection() as db:
        assert db.execute("SELECT version FROM skill_pointers").fetchone()[0] == active.version
        assert db.execute("SELECT COUNT(*) FROM skill_releases").fetchone()[0] == 1


def test_paper_only_release_is_visible(client):
    base = next(s for s in skills.all_skills() if s.id == "portfolio-decision")
    with connection() as db:
        cur = db.execute(
            "INSERT INTO paper_skill_proposals(parent,version,day,body,evidence,status) "
            "VALUES(?,?,?,?,?,'active')", (base.label, "paper-test", "2026-12-01", "paper body", "{}"),
        )
        db.execute(
            "INSERT INTO paper_skill_releases(proposal_id,action,at,detail) VALUES(?,?,?,?)",
            (cur.lastrowid, "publish", "2026-12-03T15:00:00+08:00", '{"reason":"passed gate"}'),
        )
    result = client.get("/api/ops/skills/portfolio-decision").json()
    assert result["skill"]["source"] == "paper"
    assert result["skill"]["version"] == "paper-test"
    assert next(v for v in result["versions"] if v["version"] == "paper-test")["parent"] == base.version
    assert [(h["kind"], h["state"]) for h in result["history"]] == [
        ("release", "publish"), ("proposal", "active"),
    ]
