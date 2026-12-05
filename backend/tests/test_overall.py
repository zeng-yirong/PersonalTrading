"""Tests for the deterministic overall scan and theme-side gate."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.agents.llm import Usage
from app.backtest import budget
from app.config import settings
from app.daily import service as daily_service
from app.data import store
from app.db import init_db
from app.main import app
from app.market import sentiment as sentiment_series
from app.overall import gate, scan, service, store as overall_store


@pytest.fixture(autouse=True)
def _clear_sentiment_cache():
    sentiment_series._CACHE.clear()
    yield
    sentiment_series._CACHE.clear()


@pytest.fixture()
def panel(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "market.duckdb"))
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    store.init_schema()
    init_db()

    days = [date(2026, 8, 1) + timedelta(days=index) for index in range(90)]
    store.upsert_calendar([(day, True) for day in days], "test")
    symbols = []
    industries = ["种植业", "化工原料", "普钢", "铜", "半导体"]
    for industry_index in range(5):
        for stock_index in range(5):
            symbol = f"60{industry_index:02d}{stock_index:03d}"
            symbols.append(
                {
                    "symbol": symbol,
                    "ts_code": f"{symbol}.SH",
                    "name": f"测试{symbol}",
                    "industry": industries[industry_index],
                    "asset_type": "stock",
                }
            )
    store.upsert_symbols(symbols)

    prices = {}
    for stock_index, item in enumerate(symbols):
        step = 0.2 + stock_index * 0.01
        prices[item["symbol"]] = [100 + index * step for index in range(len(days))]
    store.upsert_daily(
        [
            {
                "symbol": item["symbol"],
                "trade_date": day,
                "open": price,
                "close": price,
                "high": price * 1.01,
                "low": price * 0.99,
                "amount": 2e9,
                "adj_factor": 1.0,
            }
            for item in symbols
            for day, price in zip(days, prices[item["symbol"]])
        ],
        "test",
    )

    def table(name, columns, key, values):
        store.ensure_dataset_table(name, columns, key)
        store.write_dataset(name, list(columns), key, values)

    table(
        "daily_basic",
        {
            "symbol": "VARCHAR",
            "trade_date": "DATE",
            "pe_ttm": "DOUBLE",
            "pb": "DOUBLE",
            "dv_ttm": "DOUBLE",
            "total_mv": "DOUBLE",
        },
        ("symbol", "trade_date"),
        [
            {
                "symbol": item["symbol"],
                "trade_date": day,
                "pe_ttm": 10.0 + stock_index,
                "pb": 1.0 + stock_index * 0.1,
                "dv_ttm": 2.0 + (stock_index % 5),
                "total_mv": 1e6 + stock_index * 1e5,
            }
            for stock_index, item in enumerate(symbols)
            for day in days
        ],
    )
    table(
        "moneyflow",
        {"ts_code": "VARCHAR", "trade_date": "DATE", "net_mf_amount": "DOUBLE"},
        ("ts_code", "trade_date"),
        [
            {
                "ts_code": item["ts_code"],
                "trade_date": day,
                "net_mf_amount": 1000.0 * (stock_index + 1) if day == days[-1] else 100.0,
            }
            for stock_index, item in enumerate(symbols)
            for day in days
        ],
    )
    table(
        "margin_detail",
        {"ts_code": "VARCHAR", "trade_date": "DATE", "rzye": "DOUBLE"},
        ("ts_code", "trade_date"),
        [
            {"ts_code": item["ts_code"], "trade_date": day, "rzye": 1e9}
            for item in symbols
            for day in days
        ],
    )
    table(
        "index_daily",
        {"ts_code": "VARCHAR", "trade_date": "DATE", "close": "DOUBLE"},
        ("ts_code", "trade_date"),
        [
            {"ts_code": "000300.SH", "trade_date": day, "close": 4000 + index}
            for index, day in enumerate(days)
        ],
    )
    table(
        "limit_cpt_list",
        {
            "name": "VARCHAR",
            "trade_date": "DATE",
            "up_nums": "BIGINT",
            "up_stat": "VARCHAR",
            "days": "BIGINT",
            "pct_chg": "DOUBLE",
        },
        ("name", "trade_date"),
        [
            {
                "name": f"题材{index}",
                "trade_date": days[-1],
                "up_nums": 20 - index,
                "up_stat": "3天2板",
                "days": 3 + index,
                "pct_chg": 8.0 - index,
            }
            for index in range(5)
        ],
    )
    table(
        "limit_list_d",
        {"ts_code": "VARCHAR", "trade_date": "DATE", "limit": "VARCHAR"},
        ("ts_code", "trade_date"),
        [
            {"ts_code": item["ts_code"], "trade_date": days[-1], "limit": "U"}
            for item in symbols[:10]
        ]
        + [
            {"ts_code": item["ts_code"], "trade_date": days[-1], "limit": "D"}
            for item in symbols[10:12]
        ],
    )
    table(
        "hsgt_top10",
        {"ts_code": "VARCHAR", "trade_date": "DATE", "net_amount": "DOUBLE"},
        ("ts_code", "trade_date"),
        [],
    )
    table(
        "sw_daily",
        {
            "ts_code": "VARCHAR",
            "trade_date": "DATE",
            "close": "DOUBLE",
            "amount": "DOUBLE",
            "pe": "DOUBLE",
            "pb": "DOUBLE",
            "pct_change": "DOUBLE",
        },
        ("ts_code", "trade_date"),
        [
            {
                "ts_code": code,
                "trade_date": day,
                "close": 3000 + index * 10 + day_index * (index + 1),
                "amount": 1e8,
                "pe": 20.0 + index,
                "pb": 2.0 + index * 0.1,
                "pct_change": 1.0 if day_index % 2 == 0 else -0.5,
            }
            for index, code in enumerate(
                ["801010.SI", "801030.SI", "801040.SI", "801050.SI", "801080.SI"]
            )
            for day_index, day in enumerate(days[-70:])
        ],
    )
    return days


def test_scan_builds_13_rows_with_stable_top5(panel):
    result = scan.build()
    assert result["as_of"] == panel[-1].isoformat()
    assert len(result["industries"]) == 5
    assert len(result["styles"]) == 6
    assert "concepts" not in result
    assert all(item["score"] is not None for item in result["industries"])
    first = [(item["name"], item["flow_shock"]) for item in result["industries"]]
    second_result = scan.build()
    second = [(item["name"], item["flow_shock"]) for item in second_result["industries"]]
    assert first == second


def test_gate_is_deterministic_and_has_whitelist(panel):
    result = scan.build()
    first = gate.evaluate(result)
    second = gate.evaluate(result)
    assert first["status"] in {"open", "selective", "closed"}
    assert first["status"] == second["status"]
    assert first["score"] == second["score"]
    assert isinstance(first["allowed"], list)


def test_gate_industry_rule_and_history(panel):
    closed = {"status": "closed", "allowed": []}
    assert gate.industry_allowed(closed, "白酒")[0] is False
    stale = {"status": "open", "stale": True, "allowed": []}
    assert gate.industry_allowed(stale, "白酒")[0] is False
    opened = {"status": "open", "allowed": [{"kind": "industry", "key": "白酒"}]}
    assert gate.industry_allowed(opened, "白酒")[0] is True
    assert gate.industry_allowed(opened, "银行")[0] is False
    assert gate.industry_allowed(None, "银行")[0] is True

    saved = overall_store.save_gate({
        "as_of": panel[-1].isoformat(), "status": "closed", "score": 0,
        "allowed": [], "reasons": [],
    })
    history = TestClient(app).get("/api/research/gate/history?limit=5").json()
    assert history["count"] >= 1
    assert history["gates"][0]["id"] == saved["id"]


def test_historical_budget_uses_signal_clock_and_trailing_inputs(panel):
    from app.backtest.budget import historical
    today = gate.evaluate(scan.build())
    with store.session() as conn:
        budgets = historical(conn, [panel[-2], panel[-1]], "market_v2")
        current = budgets[panel[-1]]
        assert current["state"] == today["status"]
        assert current["state"] == "open" and current["cap_pct"] == 100
        assert current["version"] == "market_v2" and current["score"] == today["score"]
        old = historical(conn, [panel[-1]], "market_v1")[panel[-1]]
        assert old["cap_pct"] == 80
        assert old["version"] == "market_v1" and old["state"] == current["state"]
        assert current["components"] == today["components"]
        assert budgets[panel[-2]]["state"] == "unavailable"  # no limit data
        conn.execute("INSERT INTO index_daily(ts_code, trade_date, close) VALUES (?,?,?)",
                     ["000300.SH", panel[-1] + timedelta(days=1), 1])
        assert current == historical(conn, [panel[-1]], "market_v2")[panel[-1]]
        assert historical(conn, [panel[-1]]) == historical(conn, [panel[-1]], "market_v5_2d")


def test_gate_check_blocks_outside_whitelist_and_allows_sell(panel):
    result = gate.evaluate(scan.build())
    denied = gate.check(result, "industry", "不存在的行业", "buy")
    assert denied["allowed"] is False
    allowed = gate.check(result, "industry", "行业0", "buy") if result["allowed"] else None
    if allowed:
        assert allowed["allowed"] in {True, False}
    sold = gate.check(result, "industry", "不存在的行业", "sell")
    assert sold["allowed"] is True


def test_budget_research_weights_do_not_change_live_gate_or_hard_vetoes(panel):
    from app.backtest.budget import CAPS, PARTICIPATION_WEIGHTS, historical, historical_many
    weights = dict.fromkeys(gate.GATE_WEIGHTS, 0.)
    weights["liquidity"] = 1.
    snapshot = scan.build()
    live = gate.evaluate(snapshot)
    iso = panel[-1].isoformat()
    expected = gate.evaluate_at(snapshot, iso, "", weights=weights)
    with store.session(read_only=True) as conn:
        results = historical_many(conn, [panel[-1]], {"original": gate.GATE_WEIGHTS,
                                  "liquidity_only": weights}, CAPS["market_v2"])
        v3 = historical(conn, [panel[-1]], "market_v3")[panel[-1]]
        for i, wt in [(4,(40,15,30,5,10)), (5,(25,15,40,10,10))]:
            v = f"market_v{i}"
            actual = historical(conn, [panel[-1]], v)[panel[-1]]
            expected_score = round(sum(actual["components"][key] * (value / 100)
                                       for key, value in zip(("trend","breadth","liquidity","sentiment","risk"), wt)), 1)
            assert actual["version"] == v and actual["score"] == expected_score
            assert CAPS[v] == CAPS["market_v2"]
    assert v3["version"] == "market_v3" and CAPS["market_v3"] == CAPS["market_v2"]
    assert v3["score"] == gate.evaluate_at(snapshot, iso, "", weights=PARTICIPATION_WEIGHTS)["score"]
    assert results["original"][panel[-1]]["score"] == live["score"]
    assert results["liquidity_only"][panel[-1]]["state"] == expected["status"]
    assert expected["score"] == expected["components"]["liquidity"]
    assert gate.evaluate(snapshot) == live
    snapshot["market"]["limits"]["limit_down"] = 51
    assert gate.evaluate_at(snapshot, iso, "", weights=weights)["status"] == "closed"


def test_overall_context_api(panel):
    client = TestClient(app)
    response = client.get("/api/research/overall/context")
    assert response.status_code == 200
    data = response.json()
    assert data["as_of"] == panel[-1].isoformat()
    assert len(data["industries"]) == 5
    assert len(data["styles"]) == 6
    assert "concepts" not in data


def test_gate_latest_and_check_are_logged(panel):
    client = TestClient(app)
    response = client.get("/api/research/gate/latest")
    assert response.status_code == 200
    current = response.json()
    assert current["id"]
    checked = client.post(
        "/api/research/gate/check",
        json={"kind": "industry", "key": "行业0", "action": "buy"},
    )
    assert checked.status_code == 200
    assert checked.json()["gate_id"] == current["id"]


class _FakeChat:
    def __init__(self, model: str = ""):
        self.model = model or "fake"
        self.usage = Usage()

    def available(self):
        return True, ""

    async def complete_json(self, system, user, **kwargs):
        self.usage.add(100, 20)
        return {}


def test_generate_report_with_fake_agents_persists_snapshot(panel, monkeypatch):
    monkeypatch.setattr(service, "ChatClient", _FakeChat)
    result = asyncio.run(service.generate(force=True))
    assert len(result["themes"]) == 13
    assert len(result["agents"]) == 6
    assert {item["role"] for item in result["agents"]} == {
        "market",
        "sentiment",
        "industry",
        "style",
        "risk",
        "strategist",
    }
    assert result["snapshot_digest"]
    assert len(result["summary_sections"]) == 3
    assert all(item["stage"] and item["rating"] for item in result["summary_sections"])
    assert result["gate"]["status"] in {"open", "selective", "closed"}
    saved = service.store.get_report(result["id"])
    assert saved is not None
    assert saved["snapshot"]["as_of"] == panel[-1].isoformat()
    assert len(saved["snapshot"]["industries"]) == 5


def test_gate_review_uses_forward_index_returns(panel):
    current = gate.evaluate(scan.build())
    current["as_of"] = panel[-25].isoformat()
    saved = service.store.save_gate(current)
    reviewed = service.store.review_gate(saved["id"])
    assert reviewed["status"] in {"已判定", "部分判定"}
    assert reviewed["t5_return"] is not None
    assert reviewed["false_open"] in {True, False}
    assert reviewed["false_closed"] in {True, False}


def test_daily_generate_with_fake_agents_keeps_yesterday_last(panel, monkeypatch):
    monkeypatch.setattr(daily_service, "ChatClient", _FakeChat)
    result = asyncio.run(daily_service.generate(force=True))
    assert result["schema_version"] == "daily.v1"
    assert len(result["agents"]) == 6
    assert {item["role"] for item in result["agents"]} == {
        "market",
        "sentiment",
        "style",
        "sector",
        "risk",
        "editor",
    }
    assert result["market_state"]["state"]
    assert result["sentiment_state"]["state"]
    assert result["style_state"]["state"]
    assert result["action"]["position_range"]
    assert result["watching"]
    assert list(result)[-1] == "yesterday_review"
    assert result["snapshot_digest"]
    assert result["number_audit"]["ratio"] >= 0
    markdown = result["markdown"]
    assert markdown.index("## 明日观察") < markdown.index("## 昨日观察对照（最后）")


def test_daily_context_api(panel):
    client = TestClient(app)
    response = client.get("/api/daily/context")
    assert response.status_code == 200
    data = response.json()
    assert data["as_of"] == panel[-1].isoformat()
    assert len(data["industries"]) == 5
    assert len(data["styles"]) == 6
    assert "leaders" in data["sectors"]


def test_daily_today_returns_chart_sentiment(panel):
    client = TestClient(app)
    response = client.get("/api/daily/today")
    assert response.status_code == 200
    data = response.json()
    assert "sentiment" in data
    assert len(data["sentiment"]["points"]) >= 1
    assert len(data["market_budget_series"]) >= 1
    point = data["sentiment"]["points"][-1]
    assert {"date", "score", "up_ratio"} <= set(point)


def test_daily_budget_uses_default_for_each_report_date(panel, monkeypatch):
    today, previous = panel[-1], panel[-2]
    report_id = daily_service.topic_store.save(
        {
            "topic": daily_service.DAILY_TOPIC,
            "title": "昨日复盘",
            "as_of": previous.isoformat(),
            "report": {"schema_version": daily_service.SCHEMA_VERSION},
            "markdown": "",
        }
    )
    calls = []

    def raw(_conn, days, profiles, _caps):
        calls.append((days, list(profiles)))
        return {version: {
            day: {"state": "open" if day == today else (
                "closed" if day == previous else "unavailable"
            ), "cap_pct": 100 if day == today else 0, "reasons": []}
            for day in days
        } for version in profiles}

    monkeypatch.setattr(budget, "_raw_historical", raw)
    client = TestClient(app)
    latest = client.get("/api/daily/today")
    assert latest.status_code == 200
    assert latest.json()["report"] is None
    current_budget = latest.json()["market_budget"]
    assert current_budget["as_of"] == today.isoformat()
    assert current_budget["version"] == "market_v5_2d"
    assert current_budget["state"] == "closed"
    assert current_budget["cap_pct"] == 0
    assert current_budget["raw_caps"] == [0, 100]
    assert calls[0] == ([previous, today], [budget.DEFAULT_MARKET_BUDGET])

    historical = client.get(f"/api/daily/reports/{report_id}")
    assert historical.status_code == 200
    historical_budget = historical.json()["market_budget"]
    assert historical_budget["as_of"] == previous.isoformat()
    assert historical_budget["state"] == "closed"
    assert historical_budget["cap_pct"] == 0
    assert calls[2][1] == [budget.DEFAULT_MARKET_BUDGET]
    assert previous in calls[2][0] and calls[2][0][-1] == previous

    def unavailable(_conn, days, profiles, _caps):
        return {version: {
            day: {"state": "unavailable", "cap_pct": 0, "reasons": ["数据不足"]}
            for day in days
        } for version in profiles}

    monkeypatch.setattr(budget, "_raw_historical", unavailable)
    historical_budget = client.get(f"/api/daily/reports/{report_id}").json()["market_budget"]
    assert historical_budget["state"] == "unavailable"
    assert historical_budget["cap_pct"] is None
    assert historical_budget["reasons"] == ["数据不足"]


def test_daily_yesterday_review_only_uses_previous_day(panel):
    daily_service.topic_store.save(
        {
            "topic": daily_service.DAILY_TOPIC,
            "title": "昨日复盘",
            "as_of": panel[-2].isoformat(),
            "report": {
                "schema_version": "daily.v1",
                "watching": [
                    {
                        "kind": "prediction",
                        "metric": "score",
                        "op": ">=",
                        "value": 0,
                        "text": "情绪分不为负",
                    }
                ],
            },
            "markdown": "",
        }
    )
    review = daily_service.yesterday_review(panel[-1].isoformat())
    assert review["as_of"] == panel[-2].isoformat()
    assert review["evaluated_as_of"] == panel[-1].isoformat()
    assert review["status"] in {"已判定", "无可判定信号"}




