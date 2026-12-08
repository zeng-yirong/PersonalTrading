"""每日采集脚本的选标的与进度逻辑。"""

from __future__ import annotations

from app.agents import collection
from app.config import settings
from app.db import init_db
from scripts import collect_evolution_samples as cli


def test_choose_symbols_skips_today_and_prefers_less_used(monkeypatch):
    monkeypatch.setattr(collection, "existing_today", lambda day=None: {"B"})
    monkeypatch.setattr(collection, "run_counts", lambda: {"A": 5, "B": 0, "C": 1})

    assert collection.choose_symbols(["A", "B", "C"], per_day=2) == ["C", "A"]


def test_choose_symbols_returns_empty_when_all_done(monkeypatch):
    monkeypatch.setattr(collection, "existing_today", lambda day=None: {"A", "B"})
    monkeypatch.setattr(collection, "run_counts", lambda: {})

    assert collection.choose_symbols(["A", "B"], per_day=3) == []


def test_manual_progress_is_empty_on_a_fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()

    result = collection.manual_progress()
    assert result["days"] == 0
    assert result["judged"] == 0
    assert result["ready"] is False
    assert collection.today_advice_exists() is False


def test_refresh_counts_review_writes_and_runs_both_jobs(monkeypatch):
    from app.paper import review
    from app.paper.advice import outcomes

    monkeypatch.setattr(review, "refresh", lambda *, limit: {"written": 21})
    monkeypatch.setattr(outcomes, "refresh", lambda *, limit, strict: 3 if strict else 0)
    assert collection.refresh() == {"reviews": 21, "advice": 3, "errors": {}}

    def fail(*, limit):
        raise ValueError("review failed")

    monkeypatch.setattr(review, "refresh", fail)
    assert collection.refresh() == {
        "reviews": 0, "advice": 3, "errors": {"reviews": "ValueError: review failed"},
    }


def test_run_refreshes_even_when_nothing_to_collect(monkeypatch):
    monkeypatch.setattr(cli, "_plan", lambda args: {"chosen": [], "advice_exists_today": True})
    monkeypatch.setattr(cli, "_print_progress", lambda plan: None)
    calls = []

    def refresh():
        calls.append("refresh")
        return {"reviews": 12, "advice": 0, "errors": {}}

    monkeypatch.setattr(collection, "refresh", refresh)
    assert cli.main(["--run"]) == 0
    assert calls == ["refresh"]
    assert cli.main(["--run", "--no-refresh"]) == 0
    assert calls == ["refresh"]


def test_refresh_only_bypasses_collection_and_reports_failure(monkeypatch, capsys):
    def unexpected(*args):
        raise AssertionError("refresh-only should never plan or collect")

    for name in ("_plan", "_deep", "_advice"):
        monkeypatch.setattr(cli, name, unexpected)
    monkeypatch.setattr(collection, "refresh", lambda: {
        "reviews": 5, "advice": 0, "errors": {"advice": "failed"},
    })
    assert cli.main(["--refresh-only", "--json"]) == 1
    captured = capsys.readouterr()
    assert '"reviews": 5' in captured.out
    assert "advice: failed" in captured.err
