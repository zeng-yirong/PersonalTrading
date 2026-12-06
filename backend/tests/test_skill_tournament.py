"""P4-4：锦标赛视图的 champion + ≤2 challenger 名额。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app import skills
from app.config import settings
from app.db import connection, init_db
from app.skills import registry, tournament


@pytest.fixture()
def empty_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()
    registry.install()


def _base():
    return next(s for s in skills.all_skills()
                if s.id == "strategy-compose" and s.status == "champion")


def _challenger(base, suffix: str):
    return replace(base, version=f"evo-{suffix}", text=base.text + f"\n{suffix}\n")


def _run(db, base, version: str, index: int, state: str = "pass"):
    report = {
        "decision": state, "primary_decision": "pass", "confirmation_result": {"decision": "pass"},
        "delta_per_10_slots": 1.0 + index, "ci95": [0.2, 2.0],
    }
    db.execute(
        "INSERT INTO skill_runs(skill_id,baseline,challenger,evidence_id,policy_sha,protocol,"
        "started,calls,state,report,report_sha) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (base.id, base.version, version, f"ev-{index}", "sha", "{}",
         f"2026-12-0{index}T00:00:00+08:00", 1, state,
         registry.encode(report), registry.digest(report)),
    )


def test_standings_shows_one_champion_and_two_challengers(empty_db):
    base = _base()
    registry.seed(base)
    with connection() as db:
        for index in (1, 2):
            version = f"evo-{index}"
            registry._insert(db, _challenger(base, str(index)), base.version)
            _run(db, base, version, index)
    result = tournament.standings(base.id)

    assert result["champion"]["version"] == base.version
    assert [item["version"] for item in result["challengers"]] == ["evo-2", "evo-1"]
    assert result["used"] == {"champion": 1, "challenger": 2}
    assert result["available"] == 0
    assert result["overflow"] == []


def test_standings_reports_overflow_but_keeps_first_two(empty_db):
    base = _base()
    registry.seed(base)
    with connection() as db:
        for index in (1, 2, 3):
            version = f"evo-{index}"
            registry._insert(db, _challenger(base, str(index)), base.version)
            _run(db, base, version, index)
    result = tournament.standings(base.id)

    assert len(result["challengers"]) == 2
    assert len(result["overflow"]) == 1
    assert result["overflow"][0]["version"] == "evo-1"


def test_blocked_challenger_is_not_counted(empty_db):
    base = _base()
    registry.seed(base)
    with connection() as db:
        for index in (1, 2):
            version = f"evo-{index}"
            registry._insert(db, _challenger(base, str(index)), base.version)
            _run(db, base, version, index)
        db.execute("UPDATE skill_versions SET blocked=1 WHERE version='evo-2'")
    result = tournament.standings(base.id)

    assert [item["version"] for item in result["challengers"]] == ["evo-1"]
    assert result["available"] == 1
