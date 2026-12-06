"""P4-3：晋级技能接到模拟盘使用的通用 registry 指针。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app import skills
from app.config import settings
from app.db import connection, init_db
from app.skills import registry


@pytest.fixture()
def empty_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()
    registry.install()


def _base():
    return next(s for s in skills.all_skills()
                if s.id == "portfolio-decision" and s.status == "champion")


def test_publish_manual_moves_the_pointer_and_for_role_uses_it(empty_db):
    base = _base()
    registry.seed(base)
    challenger = replace(base, version="v0.2-paper-exit-1", text=base.text + "\n")
    release = registry.publish_manual(challenger, base, "paper_prospective_gate", {"pairs": 20})

    assert release
    assert skills.for_role("portfolio").version == "v0.2-paper-exit-1"
    assert registry.resolve(base).version == "v0.2-paper-exit-1"
    assert registry.publish_manual(challenger, base, "again") == release
    with connection() as db:
        rows = db.execute(
            "SELECT old_version,new_version,action,reason FROM skill_releases "
            "WHERE skill_id=?", (base.id,),
        ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("v0.2", "v0.2-paper-exit-1", "publish", "paper_prospective_gate")
    ]


def test_paper_skill_evolution_uses_registry_promotion(empty_db):
    from app.paper import skill_evolution

    base = _base()
    registry.seed(base)
    challenger = replace(base, version="v0.2-paper-exit-1", text=base.text + "\n")
    registry.publish_manual(challenger, base, "paper_prospective_gate")

    assert skill_evolution.baseline().version == "v0.2-paper-exit-1"


def test_rollback_restores_the_previous_version(empty_db):
    base = _base()
    registry.seed(base)
    challenger = replace(base, version="v0.2-paper-exit-1", text=base.text + "\n")
    registry.publish_manual(challenger, base, "paper_prospective_gate")

    assert registry.rollback_skill(base.id, "test rollback", expect="v0.2-paper-exit-1") is True
    assert skills.for_role("portfolio").version == "v0.2"
    assert registry.rollback_skill(base.id, "again", expect="v0.2-paper-exit-1") is False


def test_publish_rejects_a_stale_baseline(empty_db):
    base = _base()
    registry.seed(base)
    challenger = replace(base, version="v0.2-paper-exit-1", text=base.text + "\n")
    registry.publish_manual(challenger, base, "paper_prospective_gate")

    stale = replace(base, version="v0.2-paper-exit-2", text=base.text + "\n\n")
    with pytest.raises(registry.SkillError, match="基线"):
        registry.publish_manual(stale, base, "stale")
