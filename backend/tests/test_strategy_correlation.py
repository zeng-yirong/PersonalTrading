"""策略相关性审计：纯计算与落库读取。"""

from __future__ import annotations

import pytest

from app.config import settings
from app.db import init_db
from app.strategy import correlation, store

START, END = "2025-12-04", "2026-12-04"
BUDGET = {"budget_mode": "market_v5_2d", "exposure_pct": 50.0}


def _nav(values: list[float]) -> list[list[object]]:
    return [[f"2025-12-{index + 1:02d}", value] for index, value in enumerate(values)]


def _row(
    strategy_id: str,
    values: list[float],
    *,
    periods: list[dict] | None = None,
    metrics: dict | None = None,
    start: str = START,
    end: str = END,
    status: str = "watch",
) -> dict:
    return {
        "id": strategy_id,
        "name": strategy_id,
        "status": status,
        "source": "manual",
        "run_id": 1,
        "start": start,
        "end": end,
        "metrics": dict(metrics or BUDGET),
        "periods": periods or [],
        "nav": _nav(values),
    }


def _period(day: str, symbols: list[str]) -> dict:
    return {
        "entry_date": day,
        "holdings": [{"symbol": symbol, "weight": 0.1} for symbol in symbols],
    }


def test_identical_series_are_duplicates():
    values = [1.0 + 0.01 * (index % 5) for index in range(30)]
    result = correlation.build(
        [_row("a", values), _row("b", values)], min_overlap=5,
    )

    assert result["summary"]["duplicate_pairs"] == 1
    pair = result["pairs"][0]
    assert pair["corr"] == 1.0
    assert pair["common_days"] == 29
    assert pair["duplicate"] is True


def test_inverse_series_have_negative_correlation():
    returns = [0.02 if index % 2 else -0.01 for index in range(30)]
    left, right = [1.0], [1.0]
    for value in returns:
        left.append(left[-1] * (1 + value))
        right.append(right[-1] * (1 - value))

    result = correlation.build([_row("a", left), _row("b", right)], min_overlap=5)
    pair = result["pairs"][0]
    assert pair["corr"] == -1.0
    assert pair["duplicate"] is False


def test_short_overlap_has_no_conclusion():
    result = correlation.build(
        [_row("a", [1.0, 1.01, 1.02]), _row("b", [1.0, 1.02, 1.03])], min_overlap=20,
    )
    pair = result["pairs"][0]
    assert pair["corr"] is None
    assert "不下结论" in (pair["corr_reason"] or "")


def test_flat_series_has_no_conclusion():
    result = correlation.build(
        [_row("a", [1.0] * 30), _row("b", [1.0] * 30)], min_overlap=5,
    )
    pair = result["pairs"][0]
    assert pair["corr"] is None
    assert "方差" in (pair["corr_reason"] or "")


def test_overlap_uses_common_periods_and_skips_empty_ones():
    a = [_period("2025-12-05", ["600519", "000001"]), _period("2026-01-05", [])]
    b = [_period("2025-12-05", ["600519", "601318"]), _period("2026-01-05", ["000002"])]
    result = correlation.build(
        [_row("a", [1.0, 1.01, 1.02], periods=a), _row("b", [1.0, 1.02, 1.03], periods=b)],
        min_overlap=5,
    )
    pair = result["pairs"][0]
    assert pair["overlap_pct"] == 50.0
    assert pair["common_periods"] == 1


def test_disjoint_holdings_return_zero():
    a = [_period("2025-12-05", ["600519"])]
    b = [_period("2025-12-05", ["601318"])]
    result = correlation.build(
        [_row("a", [1.0, 1.01], periods=a), _row("b", [1.0, 1.02], periods=b)],
        min_overlap=5,
    )
    pair = result["pairs"][0]
    assert pair["overlap_pct"] == 0.0
    assert pair["common_periods"] == 1
    assert pair["overlap_reason"] is None


def test_no_common_period_has_overlap_reason():
    a = [_period("2025-12-05", ["600519"])]
    b = [_period("2025-12-08", ["600519"])]
    result = correlation.build(
        [_row("a", [1.0, 1.01], periods=a), _row("b", [1.0, 1.02], periods=b)],
        min_overlap=5,
    )
    pair = result["pairs"][0]
    assert pair["overlap_pct"] is None
    assert pair["common_periods"] == 0
    assert "没有共同的调仓期" in (pair["overlap_reason"] or "")


def test_incomparable_windows_are_excluded():
    rows = [
        _row("a", [1.0, 1.01, 1.02]),
        _row("b", [1.0, 1.02, 1.03]),
        _row("c", [1.0, 1.03, 1.04], end="2026-11-04"),
    ]
    result = correlation.build(rows, min_overlap=1)

    assert [item["id"] for item in result["strategies"]] == ["a", "b"]
    assert len(result["excluded"]) == 1
    assert result["excluded"][0]["id"] == "c"
    assert "窗口不一致" in result["excluded"][0]["reason"]


def test_reason_falls_back_to_period_budget_when_metrics_missing():
    periods = [{"entry_date": "2025-12-05", "budget": {"version": "market_v5_2d"}}]
    result = correlation.build(
        [
            _row("a", [1.0, 1.01], periods=periods, metrics={}),
            _row("b", [1.0, 1.02], periods=periods, metrics={}),
        ],
        min_overlap=1,
    )
    assert result["budget_mode"] == "market_v5_2d"


@pytest.fixture()
def empty_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()


def test_snapshot_reads_latest_run_and_coverage(empty_db):
    first = store.create("A", {})
    second = store.create("B", {})
    store.set_status(first["id"], "watch")
    store.set_status(second["id"], "watch")

    values = [1.0 + 0.01 * (index % 4) for index in range(30)]
    periods = [_period("2025-12-05", ["600519"])]
    for strategy in (first, second):
        store.save_run(
            strategy["id"], "1y", {"budget_mode": "market_v5_2d"},
            start=START, end=END, periods=periods, nav=_nav(values),
        )
    store.create("C", {})  # 有策略、没有任何回测：不应计入覆盖

    result = correlation.snapshot("1y", min_overlap=5)

    assert result["summary"]["strategies"] == 2
    assert result["pairs"][0]["corr"] == 1.0
    assert result["coverage"]["strategies_with_run"] == 2
    assert result["coverage"]["strategies_with_nav"] == 2
    assert result["coverage"]["missing_nav"] == 0


def test_snapshot_counts_missing_nav(empty_db):
    strategy = store.create("无净值", {})
    store.set_status(strategy["id"], "watch")
    store.save_run(strategy["id"], "1y", {"budget_mode": "market_v5_2d"})

    result = correlation.snapshot("1y")

    assert result["coverage"]["strategies_with_run"] == 1
    assert result["coverage"]["strategies_with_nav"] == 0
    assert result["coverage"]["missing_nav"] == 1
    assert result["strategies"] == []


def _compare_rows(base: list[float], other: list[float], **overrides):
    one = correlation.build(
        [_row("a", base), _row("b", base), _row("c", other)], min_overlap=5,
    )
    two = correlation.build(
        [_row("a", base), _row("b", base), _row("c", other)], min_overlap=5,
    )
    return correlation.compare({"1y": one, "2y": two})


def test_cross_window_intersection_builds_one_family():
    base = [1.0 + 0.01 * (index % 5) for index in range(30)]
    other = [1.0 + 0.004 * (index % 7) for index in range(30)]
    result = _compare_rows(base, other)

    assert result["summary"]["both_pairs"] == 1
    assert result["summary"]["families"] == 1
    assert result["summary"]["only_a"] == 0
    assert result["summary"]["only_b"] == 0
    family = result["families"][0]
    assert family["size"] == 2
    assert family["keep"]["id"] == "a"
    assert [item["id"] for item in family["drop"]] == ["b"]


def test_cross_window_disagreement_is_not_a_duplicate():
    base = [1.0 + 0.01 * (index % 5) for index in range(30)]
    other = [1.0 + 0.004 * (index % 7) for index in range(30)]
    one = correlation.build(
        [_row("a", base), _row("b", base), _row("c", other)], min_overlap=5,
    )
    # 2y 里 b 换了一条路径：1y 的重复不能单独定罪
    two = correlation.build(
        [_row("a", base), _row("b", other), _row("c", base)], min_overlap=5,
    )
    result = correlation.compare({"1y": one, "2y": two})

    assert result["summary"]["both_pairs"] == 0
    assert result["summary"]["families"] == 0
    assert result["summary"]["only_a"] == 1


def test_cross_window_keeper_prefers_status_over_excess():
    base = [1.0 + 0.01 * (index % 5) for index in range(30)]
    other = [1.0 + 0.004 * (index % 7) for index in range(30)]
    one = correlation.build(
        [
            _row("a", base, status="candidate", metrics={"exposure_pct": 50.0,
                                                        "excess_cagr_pct": 40.0}),
            _row("b", base, status="watch", metrics={"exposure_pct": 50.0,
                                                     "excess_cagr_pct": 5.0}),
            _row("c", other),
        ],
        min_overlap=5,
    )
    two = correlation.build(
        [
            _row("a", base, status="candidate", metrics={"exposure_pct": 50.0,
                                                        "excess_cagr_pct": 40.0}),
            _row("b", base, status="watch", metrics={"exposure_pct": 50.0,
                                                     "excess_cagr_pct": 5.0}),
            _row("c", other),
        ],
        min_overlap=5,
    )
    result = correlation.compare({"1y": one, "2y": two})
    assert result["families"][0]["keep"]["id"] == "b"


def test_cross_window_marks_indirect_members_separately():
    def pair(a, b, corr, duplicate=True):
        return {
            "a": a, "b": b, "a_name": a, "b_name": b, "corr": corr,
            "common_days": 240, "overlap_pct": 50.0, "duplicate": duplicate,
        }

    strategies = [
        {"id": "a", "name": "A", "status": "watch", "excess_cagr_pct": 10.0},
        {"id": "b", "name": "B", "status": "candidate", "excess_cagr_pct": 8.0},
        {"id": "c", "name": "C", "status": "candidate", "excess_cagr_pct": 6.0},
    ]
    pairs = [pair("a", "b", 0.9), pair("b", "c", 0.9), pair("a", "c", 0.7, False)]
    snap = {"strategies": strategies, "pairs": pairs, "threshold": 0.8,
            "summary": {"duplicate_pairs": 2}}
    result = correlation.compare({"1y": snap, "2y": snap})
    family = result["families"][0]

    assert [item["id"] for item in family["direct_drop"]] == ["b"]
    assert [item["id"] for item in family["indirect_drop"]] == ["c"]
    assert result["summary"]["direct_drops"] == 1
    assert result["summary"]["indirect_drops"] == 1
