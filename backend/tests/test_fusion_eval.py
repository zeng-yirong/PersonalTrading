"""B 融合评估：通过/拒绝/证据不足的纯逻辑。"""

from __future__ import annotations

from app.strategy import fusion_eval


def _nav(base: float, step: float, mod: int = 7, count: int = 80) -> list[list[object]]:
    return [[f"2025-01-{index + 1:02d}", base + step * (index % mod)] for index in range(count)]


def _metrics(excess: float, drawdown: float, turnover: float = 100.0) -> dict:
    return {
        "periods": 12, "empty_periods": 3, "trades": 80,
        "excess_cagr_pct": excess, "max_drawdown_pct": drawdown,
        "turnover_pct": turnover, "hit_rate_pct": 60.0,
    }


def _assess(**overrides):
    fused_1y = _metrics(10.0, -10.0)
    fused_2y = _metrics(15.0, -15.0, 150.0)
    parent_1y = {"a": _metrics(6.0, -12.0), "b": _metrics(8.0, -10.0)}
    parent_2y = {"a": _metrics(8.0, -12.0, 200.0), "b": _metrics(10.0, -20.0, 100.0)}
    options = dict(
        candidate={"id": "x-1"},
        fused_1y=fused_1y, fused_2y=fused_2y,
        parent_1y=parent_1y, parent_2y=parent_2y,
        fused_nav_1y=_nav(1.0, 0.01), fused_nav_2y=_nav(1.0, 0.012),
        parent_navs_1y={"a": _nav(1.0, 0.03, 5), "b": _nav(1.0, 0.04, 3)},
        parent_navs_2y={"a": _nav(1.0, 0.035, 5), "b": _nav(1.0, 0.045, 3)},
        library_navs_1y={"z": _nav(1.0, 0.05, 11)},
        library_navs_2y={"z": _nav(1.0, 0.055, 11)},
        horizon="mid", min_overlap=5,
    )
    options.update(overrides)
    return fusion_eval.assess(**options)


def test_assess_passes_when_both_parents_are_beaten():
    result = _assess()
    assert result["status"] == "pass"
    assert result["ok"] is True
    assert result["reasons"] == []


def test_assess_fails_when_two_year_excess_does_not_beat_parents():
    result = _assess(fused_2y=_metrics(11.0, -15.0, 150.0))
    assert result["status"] == "fail"
    assert any("父策略" in reason for reason in result["reasons"])


def test_assess_fails_when_fused_is_a_copy_of_a_parent():
    parent = _nav(1.0, 0.01)
    result = _assess(
        fused_nav_1y=parent, fused_nav_2y=parent,
        parent_navs_1y={"a": parent, "b": _nav(1.0, 0.04)},
        parent_navs_2y={"a": parent, "b": _nav(1.0, 0.045)},
    )
    assert result["status"] == "fail"
    assert any("父策略相关" in reason for reason in result["reasons"])


def test_assess_is_insufficient_without_two_year_metrics():
    result = _assess(fused_2y=None, fused_nav_2y=[])
    assert result["status"] == "insufficient"
    assert result["ok"] is False
    assert result["missing"]


def test_assess_fails_on_excess_turnover():
    result = _assess(fused_2y=_metrics(20.0, -15.0, 500.0))
    assert result["status"] == "fail"
    assert any("换手" in reason for reason in result["reasons"])
