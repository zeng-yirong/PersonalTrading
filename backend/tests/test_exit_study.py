from datetime import date, timedelta

import pytest

from scripts.exit_study import _phase_windows, pick_strategies


def test_complete_phases_keep_both_windows_full_and_within_cutoff():
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(510)]
    windows = _phase_windows(days, 500, 2, 5, complete=True)

    assert [number for number, _ in windows] == [1, 2]
    assert [len(chunk) for _, chunk in windows] == [250, 250]
    for offset in range(5):
        starts = [days.index(chunk[0]) + offset for _, chunk in windows]
        assert starts[1] == starts[0] + 250
        assert all(len(days[start:start + 250]) == 250 for start in starts)
    assert windows[-1][1][-1] == days[-5]
    assert _phase_windows(days, 500, 2, 5, complete=False)[-1][1][-1] == days[-1]


def test_complete_phases_fail_instead_of_silently_shortening_windows():
    with pytest.raises(ValueError, match="504"):
        _phase_windows(list(range(503)), 500, 2, 5, complete=True)


def test_pick_strategies_uses_cutoff_and_handles_missing_grades(monkeypatch):
    cutoff = date(2026, 12, 7)
    from scripts import exit_study

    strategies = [
        {"id": "a-ungraded", "horizon": "mid", "status": "watch"},
        {"id": "b-graded", "horizon": "mid", "status": "watch"},
        {"id": "c-paused", "horizon": "mid", "status": "paused"},
    ]
    monkeypatch.setattr(exit_study.strategy_store, "list_strategies", lambda: strategies)

    def latest(*, through):
        assert through == cutoff
        return {"b-graded": {"median_return_pct": 5}}

    monkeypatch.setattr(exit_study.stability, "latest", latest)
    monkeypatch.setattr(exit_study.stability, "grade", lambda strategy, grades: grades.get(strategy["id"]))
    assert [item["id"] for item in pick_strategies(2, cutoff)["mid"]] == ["b-graded", "a-ungraded"]
