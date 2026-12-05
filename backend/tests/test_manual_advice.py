"""Manual-account advisor: profiles, hard rules, degraded generation."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any

import pytest

from app.config import settings
from app.data import store
from app.db import connection, init_db
from app.paper import service
from app.paper.advice import context, profiles, rules
from app.paper.advice import outcomes
from app.paper.advice import service as advice_service
from app.paper.advice import store as advice_store


@pytest.fixture()
def app_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "app.db"))
    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "market.duckdb"))
    init_db()


@pytest.fixture()
def panel(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "app.db"))
    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "market.duckdb"))
    init_db()
    store.init_schema()
    days = [date(2026, 9, 1) + timedelta(days=index) for index in range(70)]
    store.upsert_calendar([(day, True) for day in days], "test")
    store.upsert_symbols([{"symbol": "600000", "name": "测试", "industry": "银行",
                           "ts_code": "600000.SH"}])
    store.upsert_daily(
        [{"symbol": "600000", "trade_date": day.isoformat(), "close": 10.0,
          "volume": 10000, "amount": 2e8, "adj_factor": 1.0} for day in days],
        "test",
    )
    store.ensure_dataset_table(
        "index_daily",
        {"ts_code": "VARCHAR", "trade_date": "DATE", "close": "DOUBLE", "amount": "DOUBLE"},
        ("ts_code", "trade_date"),
    )
    store.write_dataset(
        "index_daily", ["ts_code", "trade_date", "close", "amount"],
        ("ts_code", "trade_date"),
        [{"ts_code": "000300.SH", "trade_date": day, "close": 4000.0, "amount": 2e9}
         for day in days],
    )
    service.ensure_account()
    with connection() as conn:
        conn.execute("UPDATE paper_account SET cash = 900000 WHERE id = 1")
        conn.execute(
            "INSERT INTO paper_positions(symbol, name, shares, avg_cost, opened_at, "
            "status, entry_adj) VALUES('600000', '测试', 1000, 10, ?, 'open', 1.0)",
            (days[-10].isoformat(),),
        )
    return days


def _position(**overrides: Any) -> dict[str, Any]:
    base = {
        "symbol": "600000", "name": "测试股份", "industry": "银行",
        "shares": 1000.0, "avg_cost": 10.0, "price": 10.0,
        "market_value": 10_000.0, "weight_pct": 10.0, "pnl_pct": 0.0,
        "opened_at": "2026-09-01", "hold_days": 10, "recent_buy_days": 40,
        "t1": False, "limit_up": False, "limit_down": False, "suspended": False,
        "metrics": {"above_ma20": True, "above_ma60": True,
                    "avg_amount_20": 200_000_000.0, "close": 10.0},
        "run": {"decision": "批准"},
    }
    base.update(overrides)
    return base


def _ctx(position: dict[str, Any], *, cash: float = 200_000.0,
         regime: str = "neutral") -> dict[str, Any]:
    total = 1_000_000.0
    profile = profiles.get("balanced")
    return {
        "day": "2026-09-10", "as_of": "2026-09-10",
        "profile": profile,
        "market": {"regime": regime, "label": "中性"},
        "account": {
            "cash": cash, "cash_pct": round(cash / total * 100, 2),
            "total": total, "positions": [position], "data_gaps": [],
        },
        "snapshot_hash": "fixed-hash",
        "data_gaps": [],
    }


def test_profile_defaults_and_validation(app_db):
    assert advice_store.get_profile()["level"] == "balanced"
    assert advice_store.set_profile("conservative")["level"] == "conservative"
    assert advice_store.get_profile()["label"] == "保守"
    with pytest.raises(ValueError):
        advice_store.set_profile("yolo")


def test_regime_labels_risk_states():
    index = {"close": 100.0, "ma20": 110.0, "ma60": 115.0,
             "amount": 1e9, "avg_amount_20": 2e9}
    breadth = {"stock": {"up": 100, "down": 300}}
    assert context.regime(index, breadth, {"up": 10})[0] == "risk_off"
    index = {"close": 120.0, "ma20": 110.0, "ma60": 100.0,
             "amount": 3e9, "avg_amount_20": 2e9}
    breadth = {"stock": {"up": 400, "down": 100}}
    assert context.regime(index, breadth, {"up": 80})[0] == "risk_on"


def test_stop_loss_blocks_add_and_requires_exit():
    ctx = _ctx(_position(pnl_pct=-15.0))
    data = rules.evaluate(ctx, ctx["profile"])
    item = data["positions"][0]
    assert item["stop_hit"] is True
    assert "加仓" not in item["allowed_actions"]
    assert any(entry["action"] == "清仓" for entry in item["required"])


def test_cash_floor_blocks_add():
    ctx = _ctx(_position(pnl_pct=-4.0), cash=50_000.0)  # 5% < 10% floor
    data = rules.evaluate(ctx, ctx["profile"])
    item = data["positions"][0]
    assert item["add_ok"] is False
    assert "加仓" not in item["allowed_actions"]


def test_loser_add_requires_market_and_ma_conditions():
    ctx = _ctx(_position(pnl_pct=-4.0))
    data = rules.evaluate(ctx, ctx["profile"])
    assert data["positions"][0]["add_ok"] is True

    risk_off = _ctx(_position(pnl_pct=-4.0), regime="risk_off")
    assert rules.evaluate(risk_off, risk_off["profile"])["positions"][0]["add_ok"] is False

    below_ma = _ctx(_position(
        pnl_pct=-4.0,
        metrics={"above_ma20": False, "above_ma60": False,
                 "avg_amount_20": 200_000_000.0, "close": 9.6},
    ))
    assert rules.evaluate(below_ma, below_ma["profile"])["positions"][0]["add_ok"] is False

    recent = _ctx(_position(pnl_pct=-4.0, recent_buy_days=3))
    assert rules.evaluate(recent, recent["profile"])["positions"][0]["add_ok"] is False


def test_overweight_requires_trim():
    ctx = _ctx(_position(weight_pct=40.0, market_value=400_000.0, shares=40_000.0))
    data = rules.evaluate(ctx, ctx["profile"])
    item = data["positions"][0]
    assert item["weight_over"] is True
    assert any(entry["action"] == "减仓" and entry["min_shares"] > 0
               for entry in item["required"])


def test_validate_rejects_illegal_add(app_db):
    ctx = _ctx(_position(pnl_pct=-15.0))
    data = rules.evaluate(ctx, ctx["profile"])
    raw = {"actions": [{"symbol": "600000", "action": "加仓", "shares": 1000}]}
    advice = advice_service._validate(raw, ctx, data)
    action = advice["actions"][0]
    assert action["action"] != "加仓"
    assert action["shares"] >= 0


def test_generate_degrades_without_key_and_caches(app_db, monkeypatch):
    class NoLLM:
        def __init__(self, *args, **kwargs):
            pass

        def available(self):
            return False, "no key"

    ctx = _ctx(_position(pnl_pct=-4.0), cash=100_000.0)
    monkeypatch.setattr(advice_service.context, "build", lambda level: ctx)
    monkeypatch.setattr(advice_service, "ChatClient", NoLLM)
    first = asyncio.run(advice_service.generate())
    assert first["degraded"] is True
    assert first["advice"]["actions"]
    assert first["advice"]["actions"][0]["symbol"] == "600000"

    second = asyncio.run(advice_service.generate())
    assert second["id"] == first["id"]  # same snapshot hits the cache
    assert second["advice"]["snapshot_hash"] == "fixed-hash"


def test_context_build_reads_panel_and_positions(panel):
    ctx = context.build("balanced")
    assert ctx["day"] == panel[-1].isoformat()
    position = ctx["account"]["positions"][0]
    assert position["symbol"] == "600000"
    assert position["weight_pct"] > 0
    assert ctx["market"]["index"]["close"] == 4000.0


def test_generate_with_real_context(panel, monkeypatch):
    class NoLLM:
        def __init__(self, *args, **kwargs):
            pass

        def available(self):
            return False, "no key"

    monkeypatch.setattr(advice_service, "ChatClient", NoLLM)
    record = asyncio.run(advice_service.generate(force=True))
    assert record["degraded"] is True
    assert record["advice"]["actions"][0]["symbol"] == "600000"


def test_store_serializes_date_context(app_db):
    advice_id = advice_store.save(
        day="2026-09-01", as_of="2026-09-01", snapshot_hash="date-hash",
        profile=profiles.get("balanced"),
        market={"date": date(2026, 9, 1)},
        context={"when": date(2026, 9, 1), "positions": []},
        advice={"actions": []},
    )
    record = advice_store.get(advice_id)
    assert record["context"]["when"] == "2026-09-01"
    assert record["market"]["date"] == "2026-09-01"


def test_advice_api_routes(app_db, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.routers import paper as paper_router

    async def fake_generate(force: bool = False):
        return {"id": 9, "advice": {"actions": []}}

    monkeypatch.setattr(paper_router.advice_service, "generate", fake_generate)
    with TestClient(app) as client:
        assert client.get("/api/paper/manual-profile").json()["level"] == "balanced"
        changed = client.put(
            "/api/paper/manual-profile", json={"risk_level": "conservative"}
        )
        assert changed.status_code == 200 and changed.json()["level"] == "conservative"
        response = client.post("/api/paper/advice", json={})
        assert response.status_code == 200
        assert response.json()["id"] == 9


def _seed_advice(day: date, action: str, price: float = 10.0, slot: str = "") -> int:
    advice = {
        "actions": [{
            "symbol": "600000", "name": "测试", "action": action, "shares": 100,
            "price": price, "urgency": "下一交易日", "reasons": ["test"],
            "evidence": [], "invalidates_if": "", "confidence": 60,
            "adjustments": [],
        }],
        "portfolio": {"risk": "中", "summary": "test"},
        "cash_plan": "", "data_gaps": [], "degraded": True,
    }
    return advice_store.save(
        day=day.isoformat(), as_of=day.isoformat(),
        snapshot_hash=f"test-{day.isoformat()}-{action}-{slot}",
        profile=profiles.get("balanced"), market={}, context={}, advice=advice,
        degraded=True,
    )


def test_outcomes_score_sell_and_add(panel):
    day = panel[10]
    sell_id = _seed_advice(day, "减仓", slot="sell")
    add_id = _seed_advice(day, "加仓", slot="add")
    store.upsert_daily(
        [{"symbol": "600000", "trade_date": panel[11].isoformat(), "close": 9.8,
          "volume": 10000, "amount": 2e8, "adj_factor": 1.0},
         {"symbol": "600000", "trade_date": panel[15].isoformat(), "close": 9.0,
          "volume": 10000, "amount": 2e8, "adj_factor": 1.0}],
        "test",
    )
    outcomes.refresh()
    sold = outcomes.for_advice(sell_id)[0]
    added = outcomes.for_advice(add_id)[0]
    assert sold["d5_return"] == pytest.approx(-10.0)
    assert sold["verdict"] == "正确"
    assert added["verdict"] == "错误"  # 跌了，加仓建议错


def test_outcomes_are_pending_without_future_data(panel):
    advice_id = _seed_advice(panel[-1], "持有", slot="pending")
    outcomes.refresh()
    item = outcomes.for_advice(advice_id)[0]
    assert item["d5_return"] is None
    assert item["verdict"] == "待验证"


def test_outcome_stats_exclude_pending(panel):
    day = panel[10]
    _seed_advice(day, "减仓", slot="stats")
    store.upsert_daily(
        [{"symbol": "600000", "trade_date": panel[11].isoformat(), "close": 9.8,
          "volume": 10000, "amount": 2e8, "adj_factor": 1.0},
         {"symbol": "600000", "trade_date": panel[15].isoformat(), "close": 9.0,
          "volume": 10000, "amount": 2e8, "adj_factor": 1.0}],
        "test",
    )
    outcomes.refresh()
    result = outcomes.stats()
    assert result["judged"] == 1
    assert result["hit_rate"] == 100.0
    assert result["by_action"]["减仓"]["hit_rate"] == 100.0
