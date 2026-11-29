"""Quick-mode engine, levels, scenarios and forecast scoring."""

from __future__ import annotations

import math
from datetime import date, timedelta

import pytest

from app.config import settings
from app.data import store as market_store
from app.db import connection, init_db
from app.quick import engine, store


def _bars(closes: list[float], volumes: list[float] | None = None) -> list[dict]:
    start = date(2026, 1, 1)
    rows = []
    for index, close in enumerate(closes):
        rows.append(
            {
                "trade_date": (start + timedelta(days=index)).isoformat(),
                "open": close * 0.999,
                "high": close * 1.01,
                "low": close * 0.99,
                "close": close,
                "pre_close": closes[index - 1] if index else close,
                "volume": volumes[index] if volumes else 1000.0,
                "amount": close * 10000,
            }
        )
    return rows


def _ctx(bars: list[dict]) -> dict:
    index_bars = [
        {"trade_date": bar["trade_date"], "close": 4000.0 + index * 2.0}
        for index, bar in enumerate(bars)
    ]
    return {
        "symbol": "600519",
        "name": "贵州茅台",
        "industry": "白酒",
        "bars": bars,
        "basic": {"pe_ttm": 22.0, "pb": 6.8, "turnover_rate": 0.5},
        "flow": {"net_mf_amount_20d": 120000.0, "margin_change_20d_pct": -8.0},
        "chips": {"cost_50pct": 1340.0, "cost_85pct": 1478.0},
        "index_bars": index_bars,
        "industry_ret20": 2.0,
    }


def test_uptrend_stage_and_scenario_shape():
    closes = [100 + index * 0.05 + 0.8 * math.sin(index / 3) for index in range(120)]
    diagnosis = engine.build_diagnosis(_ctx(_bars(closes)))

    assert diagnosis["stage"]["label"] != "数据不足"
    assert diagnosis["stage"]["confidence"] > 0
    assert diagnosis["close"] == pytest.approx(closes[-1])
    assert diagnosis["one_liner"].startswith(diagnosis["stage"]["label"])

    levels = diagnosis["levels"]
    assert all(item["price"] < diagnosis["close"] for item in levels["supports"])
    assert all(item["price"] > diagnosis["close"] for item in levels["resistances"])

    for key in ("t5", "t20"):
        block = diagnosis["scenarios"][key]
        assert sum(block["probabilities"].values()) == 100
        # An "up" target must clear the horizon's own definition, not point
        # at +0.4% while the probability says "up".
        target = float(block["scenarios"]["up"]["target"].replace(",", ""))
        threshold = engine.THRESHOLDS[block["horizon"]]
        assert target >= diagnosis["close"] * (1 + threshold / 100.0) - 0.01


def test_downtrend_stage():
    closes = [160 - index * 0.4 + 0.8 * math.sin(index / 3) for index in range(120)]
    diagnosis = engine.build_diagnosis(_ctx(_bars(closes)))
    assert diagnosis["stage"]["label"] in {"下跌趋势", "跌破待确认", "超跌反弹"}


def test_flat_market_is_not_forced_into_a_trend():
    closes = [100 + 0.6 * math.sin(index / 4) for index in range(120)]
    diagnosis = engine.build_diagnosis(_ctx(_bars(closes)))
    assert diagnosis["stage"]["label"] in {"震荡/方向不明", "高位震荡/滞涨"}


def test_empty_bars_returns_data_insufficient_without_crashing():
    diagnosis = engine.build_diagnosis({"symbol": "600519", "name": "贵州茅台", "bars": []})
    assert diagnosis["stage"]["key"] == "数据不足"
    assert diagnosis["scenarios"]["t5"]["probabilities"] == {"up": 0, "flat": 0, "down": 0}
    assert diagnosis["scenarios"]["t20"]["probabilities"] == {"up": 0, "flat": 0, "down": 0}
    assert diagnosis["one_liner"] == diagnosis["stage"]["summary"]


@pytest.fixture
def quick_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personaltrading.db"))
    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "market.duckdb"))
    market_store.init_schema()
    init_db()
    market_store.upsert_symbols(
        [{"symbol": "600519", "ts_code": "600519.SH", "name": "贵州茅台", "asset_type": "stock"}]
    )
    start = date(2026, 1, 1)
    rows = []
    for index in range(25):
        close = 100.0 if index != 5 else 102.0
        rows.append(
            {
                "symbol": "600519",
                "trade_date": start + timedelta(days=index),
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "pre_close": close,
                "volume": 1000.0,
                "amount": 1e8,
                "adj_factor": 1.0,
            }
        )
    market_store.upsert_daily(rows, "test")
    return start


def test_forecast_review_scores_t5(quick_db):
    with connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO quick_forecasts(
                symbol, name, as_of, close, stage, stage_label, stage_confidence,
                horizon, prob_up, prob_flat, prob_down, bias, engine_version,
                payload_json, created_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "600519", "贵州茅台", "2026-01-01", 100.0, "uptrend", "主升趋势", 70,
                "T+5", 60, 25, 15, 3.0, "test", "{}", "2026-01-01T00:00:00+08:00",
            ),
        )
        forecast_id = cursor.lastrowid
    assert forecast_id

    stats = store.review()
    assert stats["reviewed"] == 1
    assert stats["accuracy"] == 100.0
    row = store.history("600519")[0]
    assert row["outcome"] == "up"
    assert row["hit"] == 1
    assert row["ret_pct"] == pytest.approx(2.0)
