import copy
import json
from pathlib import Path

import pytest

from app.skills import compose_auto_review as review


@pytest.fixture
def cases():
    path = Path(__file__).resolve().parents[2] / "scripts" / "strategy_compose_review_fixtures.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _candidate(cases, index=0, cid="first"):
    row = cases[index]["item"]
    return {
        "id": cid, "name": "version leak test", "provenance": {"skill_version": "v0.2"},
        "horizon": "mid", "hypothesis": "假设族：生成器标签；" + row["hypothesis"],
        "invalidation": row["invalidation"],
        "query": {"filters": copy.deepcopy(row["filters"]), "sort": copy.deepcopy(row["sort"])},
        "backtest": {k: {"start_count": 4, "traded_start_count": 2, "median_exposure_pct": 5,
                         "median_trades_per_start": 3, "eligible_for_comparison": False,
                         "median_return_pct": 99} for k in review.COST_KEYS},
    }


def _report(left, right, requested=4):
    return {
        "evidence_scope": "retrospective_current_context",
        "versions": {"baseline": "base", "challenger": "trial"}, "slippage_bps": [5, 15],
        "pairs": [{"baseline": {"counts": {"requested": requested}, "candidates": left},
                   "challenger": {"counts": {"requested": requested}, "candidates": right}}],
    }


def test_smoke_only_deduplicates_and_counts_requested_slots(cases):
    first, same = _candidate(cases), _candidate(cases, 1, "same")
    report = _report([first, same], [])
    out = review.smoke_review(report, cases)
    assert out == review.smoke_review(report, cases)
    assert out["decision"] == "insufficient_evidence" and out["promotion_eligible"] is False
    assert out["summary"]["baseline"]["provisional_families_per_10_slots"] == 2.5
    assert out["summary"]["baseline"]["worth_researching_families"] is None
    assert out["summary"]["challenger"]["requested"] == 4
    assert out["summary"]["challenger"]["unknown_rate"] is None
    assert out["rounds"][0]["baseline"]["candidates"][0]["median_trades_per_start"]["15.0"] == 3


def test_anonymous_input_and_unproven_coverage(cases):
    first = _candidate(cases)
    query = review._validate_query(first["query"])
    blind = review._blind_candidate(first, query)
    assert set(blind) == {"hypothesis", "invalidation", "horizon", "filters", "sort", "universe"}
    assert blind["hypothesis"] == cases[0]["item"]["hypothesis"]
    assert not any(secret in str(blind) for secret in ("v0.2", "version leak", "median_return_pct"))
    first["backtest"]["15.0"]["traded_start_count"] = 1
    assert review.smoke_review(_report([first], []), cases)["summary"]["baseline"][
        "provisional_families_per_10_slots"] == 0
    del first["backtest"]["15.0"]
    out = review.smoke_review(_report([first], []), cases)
    assert out["summary"]["baseline"]["unknown_limit_exceeded"]
    assert out["rounds"][0]["baseline"]["candidates"][0]["coverage"] is None


def test_review_disagreement_not_counted(cases, monkeypatch):
    original = review.review_clauses

    def conflicting(item):
        if item["horizon"] == "short":
            return review.Verdict("pass", "test: conflicting family", "other")
        return original(item)

    # Let the configuration pass its fixtures, then disagree on an unseen candidate.
    def configured(item):
        return conflicting(item) if "horizon" in item else original(item)

    monkeypatch.setitem(review.REVIEWERS, "clauses-smoke-v1", configured)
    first = _candidate(cases)
    first["horizon"] = "short"
    out = review.smoke_review(_report([first], []), cases)
    assert out["summary"]["baseline"]["disagreements"] == 1
    assert out["summary"]["baseline"]["unknown_limit_exceeded"]
    assert not out["rounds"][0]["baseline"]["provisional_families"]


def test_validation_fails_closed(cases):
    first = _candidate(cases)
    first["query"]["filters"][0]["value"] = True
    assert review.smoke_review(_report([first], []), cases)["rounds"][0]["baseline"][
        "candidates"][0]["status"] == "invalid_dsl"
    report = _report([first], [])
    with pytest.raises(ValueError, match="校验集不完整"):
        review.smoke_review(report, cases[:-1])
    report["evidence_scope"] = "sealed_holdout"
    with pytest.raises(ValueError, match="探索报告"):
        review.smoke_review(report, cases)
