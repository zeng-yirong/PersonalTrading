from __future__ import annotations

import sqlite3

import numpy as np
import pytest

from app.config import settings
from app.db import init_db
from app.factor import dsl, gp, metrics, mining, zoo


def test_template_set_is_valid_and_not_raw_levels():
    candidates = mining.templates(limit=120)
    assert len(candidates) >= 20
    texts = {item["text"] for item in candidates}
    assert "amount" not in texts
    assert "neg(amount)" not in texts
    for item in candidates:
        assert dsl.validate(item["ast"], require_operator=True)


def test_gp_generator_is_valid_and_deduplicated():
    candidates = gp.generate(limit=30, seed=7)
    assert len(candidates) >= 10
    hashes = [item["hash"] for item in candidates]
    assert len(hashes) == len(set(hashes))
    for item in candidates:
        assert dsl.validate(item["ast"], require_operator=True)


def test_ic_metrics_recover_a_planted_signal():
    rng = np.random.default_rng(1)
    values = rng.normal(size=(40, 120))
    forward = values * 0.01 + rng.normal(0, 0.005, size=(40, 120))
    ics = metrics.rank_ic(values, forward)
    assert len(ics) >= 35
    summary = metrics.summarize(ics, horizon=20, rebalance=20)
    assert summary["ic_mean"] > 0.5
    assert summary["t_nw"] > 3
    quantile = metrics.quantiles(values, forward)
    assert quantile["spread_pct"] > 0


def test_fdr_rejects_noise_and_keeps_strong_signal():
    accepted = metrics.fdr_mask([0.0001, 0.4, 0.8], q=0.10)
    assert accepted[0] is True
    assert accepted[2] is False


def test_watch_rejects_negative_portfolio_excess(tmp_path, monkeypatch):
    from app.factor import lifecycle

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()
    zoo.init_schema()
    zoo.upsert(
        name="m_watch", label="watch", category="自动挖掘", direction=1,
        formula_json='{"op":"neg","args":[{"var":"ret_5"}]}',
        formula_text="neg(ret_5)", complexity=2, source="templates",
        status="validated",
    )
    monkeypatch.setattr(
        lifecycle.portfolio, "backtest",
        lambda *args, **kwargs: {
            "metrics": {"excess_total": -0.10, "periods": 12},
            "dates": ["2025-01-01", "2025-02-01"],
        },
    )
    result = lifecycle.watch("m_watch")
    assert result["status"] == "validated"
    assert zoo.get("m_watch")["status"] == "validated"


def test_persistent_queue_claims_once_and_survives(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()
    zoo.init_schema()
    job_id = zoo.enqueue_job(
        "batch", "templates", 10, 1,
        {"source": "templates", "budget": 10, "horizon": 20, "rebalance": 20,
         "start": "2025-01-01", "end": "2025-12-31", "promote": 1, "seed": 1},
    )
    assert zoo.get_job(job_id)["status"] == "queued"
    assert zoo.get_job(job_id)["payload"]["budget"] == 10

    first = zoo.claim_job("worker-a")
    assert first is not None
    assert first["status"] == "running"
    assert first["worker"] == "worker-a"
    assert zoo.claim_job("worker-b") is None

    zoo.heartbeat_job(job_id, "worker-a")
    zoo.finish_job(job_id, "ok", {"generated": 10})
    done = zoo.get_job(job_id)
    assert done["status"] == "ok"
    assert done["stats"]["generated"] == 10


def test_stale_job_is_requeued(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()
    zoo.init_schema()
    job_id = zoo.enqueue_job("batch", "gp", 5, 2, {"source": "gp", "budget": 5})
    first = zoo.claim_job("dead-worker")
    assert first is not None
    with sqlite3.connect(str(tmp_path / "personal.db")) as conn:
        conn.execute(
            "UPDATE mining_jobs SET heartbeat_at = '2000-01-01T00:00:00' WHERE id = ?",
            (job_id,),
        )
    assert zoo.requeue_stale(max_age_seconds=60) == 1
    second = zoo.claim_job("new-worker")
    assert second is not None
    assert second["id"] == job_id
    assert second["worker"] == "new-worker"


def test_zoo_lifecycle_is_audited(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()
    zoo.init_schema()
    zoo.upsert(
        name="m_test", label="test", category="自动挖掘", direction=1,
        formula_json='{"op":"neg","args":[{"var":"ret_5"}]}',
        formula_text="neg(ret_5)", complexity=2, source="templates",
    )
    assert zoo.get("m_test")["status"] == "candidate"
    zoo.set_status("m_test", "validated", "test gate", metrics={"icir": 0.4})
    assert zoo.get("m_test")["status"] == "validated"
    events = zoo.events("m_test")
    assert events[0]["to_status"] == "validated"
    assert events[0]["metrics"]["icir"] == 0.4
