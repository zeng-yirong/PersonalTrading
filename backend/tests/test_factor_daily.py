from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from app.data import store
from app.factor import dsl, panel, production


def _panel(days: int = 80, names: int = 6) -> dsl.Panel:
    rng = np.random.default_rng(3)
    ret = rng.normal(0, 0.02, size=(days, names))
    close = 10 * np.cumprod(1 + ret, axis=0)
    fields = {
        "close": close,
        "open": close * 0.99,
        "o_adj": close * 0.99,
        "adj_factor": np.ones((days, names)),
        "volume": np.full((days, names), 1e6),
        "amount": np.full((days, names), 1e8),
        "pct_chg": ret * 100,
        "ret5": ret * 100,
        "ret20": ret * 100,
        "ret60": ret * 100,
        "gap_ma20": rng.normal(size=(days, names)),
        "gap_ma60": rng.normal(size=(days, names)),
        "drawdown_52w": rng.normal(size=(days, names)),
        "rsi12": rng.uniform(0, 100, size=(days, names)),
        "macd_hist": rng.normal(size=(days, names)),
        "boll_pos": rng.uniform(0, 1, size=(days, names)),
        "pe_ttm": rng.uniform(5, 50, size=(days, names)),
        "pb": rng.uniform(0.5, 5, size=(days, names)),
        "dv_ttm": rng.uniform(0, 5, size=(days, names)),
        "total_mv": rng.uniform(1e9, 1e11, size=(days, names)),
        "turnover_rate": rng.uniform(0.5, 5, size=(days, names)),
        "avg_amount_20d": rng.uniform(1e7, 1e9, size=(days, names)),
        "mf_net_1d": rng.normal(size=(days, names)),
        "mf_net_20d": rng.normal(size=(days, names)),
        "margin_chg_20d": rng.normal(size=(days, names)),
        "chip_winner": rng.uniform(0, 100, size=(days, names)),
        "fd_pead": rng.normal(size=(days, names)),
    }
    return dsl.make_panel(
        dates=[date(2025, 1, 2) + timedelta(days=i) for i in range(days)],
        symbols=[f"60000{i}" for i in range(names)],
        fields=fields,
        industry=["A", "A", "B", "B", "C", "C"],
    )


def test_production_set_computes_every_factor():
    values = production.compute(_panel())
    assert set(values) == set(production.columns())
    assert len(values) == 20
    for name, array in values.items():
        assert array.shape == (80, 6), name
        assert np.isfinite(array[-1]).any(), name


def test_panel_loads_bt_feat_and_filters_to_stocks(tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "market.duckdb"))
    store.init_schema()
    with store.session() as conn:
        conn.execute(
            """
            CREATE TEMP TABLE bt_feat (
                trade_date DATE, symbol VARCHAR, asset_type VARCHAR, industry VARCHAR,
                close DOUBLE, pct_chg DOUBLE, ret5 DOUBLE, ret20 DOUBLE, ret60 DOUBLE,
                turnover_rate DOUBLE, total_mv DOUBLE
            )
            """
        )
        conn.execute(
            "INSERT INTO bt_feat VALUES "
            "('2025-01-02','600000','stock','A',10,1,2,3,4,2,1e10),"
            "('2025-01-02','510300','etf','ETF',4,0,0,0,0,0,0),"
            "('2025-01-03','600000','stock','A',11,2,3,4,5,2.1,1.1e10)"
        )
        loaded = panel.load_bt_feat(conn, [date(2025, 1, 2), date(2025, 1, 3)])
    assert loaded.symbols == ["600000"]
    assert loaded.fields["close"].shape == (2, 1)
    assert loaded.fields["close"][0, 0] == pytest.approx(10.0)
    assert loaded.fields["close"][1, 0] == pytest.approx(11.0)
