import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from app import db, skills
from app.config import settings
from app.skills import compose_judge, compose_score, registry


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import evolve_strategy_compose as evo

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "app.sqlite"))
    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "live.duckdb"))
    monkeypatch.setattr(settings, "compose_evolution_enabled", True)
    monkeypatch.setattr(settings, "compose_evolution_monthly_calls", 1000)
    monkeypatch.setattr(settings, "deepseek_api_key", "test-only-not-used")
    db.init_db()
    return evo


def _bundle(evo, root, monkeypatch, *, missing_confirmation=False):
    def put(name, obj):
        p = root / name
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return p, evo.inputs.file_sha(p)

    archive = root / "sealed-market.duckdb"
    archive.write_bytes(b"fixture only - read by mocked backtest")
    names = ["fd_pead", "roe", "pb"]
    fields = {n: evo._field_meta()[n] for n in names}
    entries, count, offset = [], 0, 0
    for partition, blocks, each in (("development", 3, 1), ("holdout", 6, 5), ("confirmation", 3, 2)):
        if missing_confirmation and partition == "confirmation":
            continue
        for block in range(blocks):
            first = date(2009, 1, 1) + timedelta(days=(offset + block) * 250)
            for j in range(each):
                day = first + timedelta(days=j)
                count += 1
                path, sha = put(f"c{count}.json", {
                    "schema": "compose-pit-v1", "as_of": day.isoformat(),
                    "captured_at": day.isoformat() + "T19:00:00+08:00",
                    "max_input_date": day.isoformat(), "source_type": "contemporaneous",
                    "source_ref": "synthetic receipt for test", "context_id": f"c{count}",
                    "lineage": f"{partition}-{block}",
                    "context": {"field_names": names, "field_catalogue_sha256": registry.digest(fields),
                                "library": [{"horizon": "mid", "query": {"title": "must-not-send",
                                    "filters": [dict(field="pb", op=">", value=count)],
                                    "sort": [dict(field="pb", desc=True)]}}]},
                })
                entries.append(dict(file=path.name, partition=partition, sha256=sha))
        offset += blocks
    inventory, inventory_sha = put("inventory.json", entries)
    policy, policy_sha = put("policy.json", {
        "schema": "compose-evolution-v1", "external_data_scope": "anonymized_rules_only",
        "generator_model": "gen", "review_models": ["review-a", "review-b"], "quota": 2, "window_days": 180,
        "risk": {h: dict(worst_return_pct=-15, max_drawdown_pct=-30) for h in compose_score.HORIZONS},
        "simple_gain": dict(excess_pp=1, drawdown_pp=1), "threshold_basis": "synthetic case only",
        "market_provenance": "certified_point_in_time", "market_file": archive.name,
        "market_sha256": evo.inputs.file_sha(archive), "inventory_file": inventory.name,
        "inventory_sha256": inventory_sha,
    })
    monkeypatch.setattr(settings, "compose_evolution_policy", str(policy))
    monkeypatch.setattr(settings, "compose_evolution_policy_sha256", policy_sha)


def _model(model, system, user):
    assert "must-not-send" not in user
    if model == "gen":
        pead = dict(name="财报漂移", horizon="mid", hypothesis="公告后超额越强越可能继续跑赢",
                    invalidation="近一年多起点超额年化中位数不大于0时失效",
                    filters=[dict(field="fd_pead", op=">", value=0)], sort=[dict(field="fd_pead", desc=True)])
        quality = dict(pead, name="质量复利", hypothesis="盈利质量较好的企业持续复利",
                       filters=[dict(field="roe", op=">", value=10)], sort=[dict(field="roe", desc=True)])
        return {"strategies": [pead, quality if "@evo-" in system else pead]}
    item = json.loads(user)
    assert set(item) == {"hypothesis", "invalidation", "rule", "fields"}
    assert "strategy-compose@" not in user
    status, motif = "pass", "continuation"
    if "私有指标" in item["hypothesis"]:
        status, motif = "unknown", None
    elif "表现变差" in item["invalidation"]:
        status, motif = "untestable", None
    elif "20分位之下" in item["hypothesis"] or '"desc":false' in item["rule"]:
        status, motif = "semantic_error", None
    elif "盈利质量" in item["hypothesis"]:
        motif = "fundamental_quality"
    evidence = [dict(source=key, quote=item[key][:100], reason="证据已核对")
                for key in ("hypothesis", "invalidation", "rule")]
    return dict(status=status, motif=motif, evidence=evidence)


def _panel(start, end, candidates, *, slippage_bps):
    assert slippage_bps in (5.0, 15.0)
    assert all(s["params"] == {} and s["horizon"] == "mid" for s in candidates)
    assert all(not s["query"]["filters"] for s in candidates if s["id"].startswith("simple:"))
    assert any(s["id"].startswith("simple:") for s in candidates)
    return dict(window={"digest": "same-panel-for-both-costs"}, strategies=[
        dict(id=s["id"], median=10, median_excess=(4 if s["id"].startswith("simple:") else 8),
             low=2, spread=10,
             phases=[dict(trades=25, exposure_pct=20, max_drawdown_pct=-10)] * 2)
        for s in candidates
    ])


def test_full_automatic_publish_recompute_then_rollback(pipeline, tmp_path, monkeypatch):
    evo = pipeline
    _bundle(evo, tmp_path, monkeypatch)
    monkeypatch.setattr(evo.stability, "calculate", _panel)
    res = evo.run(transport=_model, allow=lambda *_: True)
    assert res["state"] == "published", res
    published = skills.for_role("strategy_compose")
    assert published.version.startswith("evo-")
    with db.connection() as conn:
        row = conn.execute("SELECT * FROM skill_runs WHERE id=?", (res["run_id"],)).fetchone()
        report, protocol = json.loads(row["report"]), json.loads(row["protocol"])
        assert registry.digest(report) == row["report_sha"]
        first, confirmation = evo._decisions(report, protocol)
        assert first["decision"] == confirmation["decision"] == "pass"
        assert first["delta_per_10_slots"] == 5
        assert conn.execute("SELECT COUNT(*) FROM strategies").fetchone()[0] == 0
    duplicate = evo.run(transport=lambda *_: pytest.fail("已使用证据不应再次调用"), allow=lambda *_: True)
    assert duplicate["state"] == "skipped"
    registry.observe(published, "supplier_unavailable")
    registry.observe(published, "zero_qualified")
    assert skills.for_role("strategy_compose").version == published.version
    registry.observe(published, "schema_failure")
    assert skills.for_role("strategy_compose").version == "v0.1"
    with db.connection() as conn:
        assert [r[0] for r in conn.execute("SELECT action FROM skill_releases ORDER BY id")] == ["publish", "rollback"]
        assert conn.execute("SELECT blocked FROM skill_versions WHERE version=?", (published.version,)).fetchone()[0] == 1


def test_missing_confirmation_no_external_calls(pipeline, tmp_path, monkeypatch):
    evo = pipeline
    _bundle(evo, tmp_path, monkeypatch, missing_confirmation=True)
    result = evo.run(transport=lambda *_: pytest.fail("不合格输入不得调用模型"), allow=lambda *_: True)
    assert result["state"] == "skipped"
    assert skills.for_role("strategy_compose").version == "v0.1"


def test_no_confirmation_pass_retains(tmp_path, monkeypatch, pipeline):
    evo = pipeline
    _bundle(evo, tmp_path, monkeypatch)

    orig = evo._replay

    def replay(examples, prepared, base, contender, policy, request, pairs):
        if examples[0]["partition"] == "confirmation":
            def flat(start, end, candidates, *, slippage_bps):
                output = _panel(start, end, candidates, slippage_bps=slippage_bps)
                for row in output["strategies"]:
                    row["median_excess"] = 1
                return output
            with monkeypatch.context() as ctx:
                ctx.setattr(evo.stability, "calculate", flat)
                return orig(examples, prepared, base, contender, policy, request, pairs)
        return orig(examples, prepared, base, contender, policy, request, pairs)

    monkeypatch.setattr(evo, "_replay", replay)
    monkeypatch.setattr(evo.stability, "calculate", _panel)
    out = evo.run(transport=_model, allow=lambda *_: True)
    assert out["state"] == "retain", out
    assert out["reason"] == "sealed_confirmation_not_passed"
    assert skills.for_role("strategy_compose").version == "v0.1"


def test_model_budget_and_reference_validation():
    gate = compose_judge.CallGate(lambda *_: {}, 1, ["a"])
    gate("a", "review", "{}")
    with pytest.raises(ValueError, match="预算"):
        gate("a", "review", "{}")
    result = compose_judge._normalize(
        {"status": "pass", "motif": "continuation", "evidence": [
            {"source": "hypothesis", "quote": "not in evidence", "reason": "irrelevant"}]},
        {"hypothesis": "some hypothesis"},
    )
    assert result["status"] == "unknown"


def test_integrity_failure_and_concurrent_reservations(tmp_path, monkeypatch, pipeline):
    from concurrent.futures import ThreadPoolExecutor

    evo = pipeline
    _bundle(evo, tmp_path, monkeypatch)
    monkeypatch.setattr(evo.stability, "calculate", _panel)
    assert evo.run(transport=_model, allow=lambda *_: True)["state"] == "published"
    current = skills.for_role("strategy_compose")
    with db.connection() as conn:
        conn.execute("UPDATE skill_versions SET body=? WHERE version=?", ("corrupt", current.version))
    base = skills.for_role("strategy_compose")
    assert base.version == "v0.1"
    with db.connection() as conn:
        assert conn.execute("SELECT reason FROM skill_releases ORDER BY id DESC LIMIT 1").fetchone()[0] == "integrity_failure"

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(registry.reserve, base, f"another-{i}", "sha", {}, 1, 1000, [])
                   for i in range(2)]
    results = [f.result() for f in futures]
    assert sum(r[0] is not None for r in results) == 2
    assert all(r[1] is None for r in results)

    third, reason = registry.reserve(base, "another-3", "sha", {}, 1, 1000, [])
    assert third is None and reason == "busy_or_already_processed"


def test_research_archive_enforces_read_only_and_does_not_use_live_db(tmp_path, pipeline):
    import duckdb

    archive = tmp_path / "frozen.duckdb"
    with duckdb.connect(str(archive)) as conn:
        conn.execute("CREATE TABLE evidence AS SELECT 42 AS v")
    with pipeline.market.read_archive(archive):
        with pipeline.market.session(read_only=True) as conn:
            assert conn.execute("SELECT v FROM evidence").fetchone()[0] == 42
            with pytest.raises(duckdb.Error):
                conn.execute("UPDATE evidence SET v=0")
        with pytest.raises(pipeline.market.StoreError, match="禁止写入"):
            pipeline.market.connect(read_only=False)
    assert not Path(settings.market_db_path).exists()
