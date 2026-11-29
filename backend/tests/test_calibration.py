"""Role-level confidence calibration bins."""

from __future__ import annotations

import json
from datetime import date

import pytest

from app.agents.calibration import role_calibration
from app.config import settings
from app.db import connection, init_db


def _insert_run(run_id: int, node: str, payload: dict, ret: float) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO agent_reviews(run_id, symbol, entry_date, d20_return, updated_at) "
            "VALUES(?, ?, ?, ?, ?)",
            (run_id, "600519", date.today().isoformat(), ret, "now"),
        )
        conn.execute(
            "INSERT INTO agent_messages(run_id, node, payload_json, created_at) "
            "VALUES(?, ?, ?, ?)",
            (run_id, node, json.dumps(payload, ensure_ascii=False), "now"),
        )


def test_role_calibration_scores_directional_confidence(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "calibration.db"))
    init_db()
    _insert_run(1, "analyst_market", {"stance": "看多", "confidence": 80}, 5.0)
    _insert_run(2, "analyst_market", {"stance": "看多", "confidence": 80}, -5.0)
    _insert_run(3, "analyst_market", {"stance": "看空", "confidence": 60}, -2.0)
    _insert_run(4, "analyst_market", {"stance": "中性", "confidence": 60}, 1.0)

    result = role_calibration(days=3650)
    role = next(item for item in result["roles"] if item["role"] == "analyst_market")
    assert role["n"] == 3
    assert role["hit_rate"] == pytest.approx(66.7)
    assert role["bins"]
    assert role["reliable"] is False
    assert "只校准有方向的观点" in result["note"]
