from __future__ import annotations

import numpy as np
import pytest

from app.factor import dsl, portfolio


def test_stats_annualises_and_measures_drawdown():
    equity = np.array([1.0, 1.10, 1.21, 1.05])
    stats = portfolio._stats(equity, periods=3, benchmark=None, periods_per_year=12)
    assert stats["total_return"] == pytest.approx(0.05, abs=1e-6)
    assert stats["max_drawdown"] < 0
    assert stats["periods"] == 3


def test_composite_applies_direction_and_ignores_nan_rows():
    dates = [0, 1]
    symbols = ["A", "B", "C"]
    fields = {
        "ret_1": np.array([[1.0, 2.0, 3.0], [np.nan, np.nan, np.nan]]),
        "ret_5": np.array([[3.0, 2.0, 1.0], [np.nan, np.nan, np.nan]]),
    }
    panel = dsl.make_panel(dates, symbols, fields, industry=["I", "I", "I"])
    factors = [
        {"name": "ret_1", "direction": 1, "ast": dsl.parse("ret_1")},
        {"name": "ret_5", "direction": -1, "ast": dsl.parse("ret_5")},
    ]
    values = portfolio._composite(panel, factors)
    # x and -y are perfectly aligned, so the composite is monotone in x.
    assert values[0, 0] < values[0, 1] < values[0, 2]
    assert np.isnan(values[1]).all()
