from __future__ import annotations

import numpy as np
import pytest

from app.factor import dsl


def _panel(days: int = 30, names: int = 5) -> dsl.Panel:
    rng = np.random.default_rng(7)
    ret = rng.normal(0, 0.02, size=(days, names))
    close = 10 * np.cumprod(1 + ret, axis=0)
    return dsl.make_panel(
        dates=list(range(days)),
        symbols=[f"S{i}" for i in range(names)],
        fields={
            "ret_1": ret,
            "pct_chg": ret * 100,
            "close": close,
            "amount": np.full((days, names), 1e8),
            "volume": np.full((days, names), 1e6),
            "total_mv": np.full((days, names), 1e10),
            "turnover_rate": np.full((days, names), 2.0),
        },
        industry=["A", "A", "B", "B", "C"],
    )


def test_parse_render_and_hash_are_stable():
    text = "cs_rank(ts_mean(ret_1, 5) / (ts_std(ret_1, 5) + 0.001))"
    ast = dsl.validate(dsl.parse(text), require_operator=True)
    assert dsl.to_text(ast).startswith("cs_rank(")
    assert dsl.formula_hash(ast) == dsl.formula_hash(dsl.parse(text))
    # Commutative order must not create a second hash.
    left = dsl.parse("add(ret_1, ret_5)")
    right = dsl.parse("add(ret_5, ret_1)")
    assert dsl.formula_hash(left) == dsl.formula_hash(right)


def test_delay_and_delta():
    panel = _panel(8, 2)
    x = panel.fields["ret_1"]
    delayed = dsl.evaluate(dsl.parse("delay(ret_1, 2)"), panel)
    assert np.isnan(delayed[0]).all() and np.isnan(delayed[1]).all()
    assert delayed[2:] == pytest.approx(x[:-2])
    delta = dsl.evaluate(dsl.parse("delta(ret_1, 1)"), panel)
    assert np.isnan(delta[0]).all()
    assert delta[1:] == pytest.approx(x[1:] - x[:-1])


def test_div_safe_and_where():
    panel = _panel(4, 2)
    out = dsl.evaluate(dsl.parse("div_safe(ret_1, mul(ret_1, 0))"), panel)
    assert np.isnan(out).all()
    selected = dsl.evaluate(dsl.parse("where(gt(ret_1, 0), ret_1, -ret_1)"), panel)
    assert (selected >= 0).all()


def test_ts_mean_std_and_corr_shapes():
    panel = _panel(30, 4)
    mean = dsl.evaluate(dsl.parse("ts_mean(ret_1, 5)"), panel)
    assert np.isnan(mean[:4]).all()
    assert mean.shape == (30, 4)
    corr = dsl.evaluate(dsl.parse("ts_corr(ret_1, close, 10)"), panel)
    assert corr.shape == (30, 4)
    assert np.isnan(corr[:9]).all()


def test_cross_section_rank_and_neutralize():
    panel = _panel(3, 5)
    ranked = dsl.evaluate(dsl.parse("cs_rank(close)"), panel)
    assert np.allclose(np.sort(ranked[0]), np.linspace(0.2, 1.0, 5))
    neutral = dsl.evaluate(dsl.parse("cs_neutralize(close, industry)"), panel)
    # Each industry group has zero mean residual by construction.
    for industry in ("A", "B", "C"):
        mask = panel.industry == industry
        assert np.nanmean(neutral[0, mask]) == pytest.approx(0.0, abs=1e-8)


def test_rejects_unknown_or_oversized_expressions():
    with pytest.raises(dsl.DslError, match="未知算子"):
        dsl.validate(dsl.parse("magic(ret_1)"))
    with pytest.raises(dsl.DslError, match="未知变量"):
        dsl.validate(dsl.parse("ret_1 + not_a_field"))
    with pytest.raises(dsl.DslError, match="窗口"):
        dsl.validate(dsl.parse("ts_mean(ret_1, 300)"))
    deep = "ret_1"
    for _ in range(7):
        deep = f"neg({deep})"
    with pytest.raises(dsl.DslError, match="深度"):
        dsl.validate(dsl.parse(deep))
    with pytest.raises(dsl.DslError, match="至少包含"):
        dsl.validate(dsl.parse("ret_1"), require_operator=True)
