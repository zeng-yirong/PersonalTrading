"""P4-2：留出评估审计与晋级留档。"""

from __future__ import annotations

import json
import uuid

import pytest

from app.config import settings
from app.db import connection, init_db
from app.skills import holdout, registry


@pytest.fixture()
def empty_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()
    registry.install()


def _contexts(prefix: str, count: int, block_size: int) -> list[dict]:
    return [
        {
            "context_id": f"{prefix}-{index}",
            "block": f"{prefix}-b{index // block_size}",
            "start": f"2025-01-{index + 1:02d}",
            "end": f"2025-01-{index + 2:02d}",
        }
        for index in range(count)
    ]


def _seed_run(empty_db, *, state: str = "published", report_pairs=None) -> int:
    development = _contexts("dev", 6, 2)
    holdout = _contexts("hold", 30, 5)
    confirmation = _contexts("conf", 6, 2)
    protocol = {
        "development": development, "holdout": holdout, "confirmation": confirmation,
        "risk": {}, "simple_gain": {},
    }
    report = {
        "primary_decision": "pass",
        "confirmation_result": {"decision": "pass", "delta_per_10_slots": 1.2,
                                "ci95": [0.4, 2.0]},
        "delta_per_10_slots": 1.5, "ci95": [0.6, 2.4],
        "bindings": {"protocol_sha": registry.digest(protocol)},
        "pairs": report_pairs if report_pairs is not None else [
            {"context_id": item["context_id"], "block": item["block"]} for item in holdout
        ],
        "confirmation_pairs": [
            {"context_id": item["context_id"], "block": item["block"]} for item in confirmation
        ],
    }
    with connection() as db:
        cursor = db.execute(
            "INSERT INTO skill_runs(skill_id,baseline,challenger,evidence_id,policy_sha,protocol,"
            "started,calls,state,report,report_sha) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("strategy-compose", "v0.1", "evo-test", f"ev-{uuid.uuid4().hex}", "policy",
             registry.encode(protocol),
             "2026-12-05T00:00:00+08:00", 10, state, registry.encode(report),
             registry.digest(report)),
        )
        run_id = int(cursor.lastrowid)
        for item in holdout + confirmation:
            db.execute(
                "INSERT INTO skill_eval_windows(skill_id,start,end,run_id) VALUES(?,?,?,?)",
                ("strategy-compose", item["start"], item["end"], run_id),
            )
        if state == "published":
            db.execute(
                "INSERT INTO skill_releases(skill_id,old_version,new_version,run_id,"
                "action,reason,created) VALUES(?,?,?,?,?,'historical_paired_pass',?)",
                ("strategy-compose", "v0.1", "evo-test", run_id, "publish",
                 "2026-12-05T00:00:00+08:00"),
            )
    return run_id


def test_audit_passes_when_partitions_and_windows_are_consistent(empty_db):
    run_id = _seed_run(empty_db)
    result = holdout.audit_run(run_id)
    assert result["ok"] is True
    assert result["status"] == "pass"
    assert result["failed"] == []


def test_audit_fails_when_report_pairs_do_not_match_protocol(empty_db):
    run_id = _seed_run(empty_db, report_pairs=[{"context_id": "wrong", "block": "dev-b0"}])
    result = holdout.audit_run(run_id)
    assert result["ok"] is False
    assert "development_pairs" in result["failed"]


def test_audit_fails_when_holdout_window_was_used_before(empty_db):
    _seed_run(empty_db)
    second = _seed_run(empty_db)
    result = holdout.audit_run(second)
    assert result["ok"] is False
    assert "windows_not_reused" in result["failed"]


def test_archive_writes_json_and_markdown(empty_db, tmp_path):
    run_id = _seed_run(empty_db)
    result = holdout.archive_run(run_id, tmp_path)
    json_path = tmp_path / "strategy-compose-run-0001.json"
    md_path = tmp_path / "strategy-compose-run-0001.md"
    assert json_path.exists() and md_path.exists()
    record = json.loads(json_path.read_text(encoding="utf-8"))
    assert record["run_id"] == run_id
    assert record["holdout"]["contexts"] == 30
    assert record["audit"]["status"] == "pass"
    assert "留出" in md_path.read_text(encoding="utf-8")
