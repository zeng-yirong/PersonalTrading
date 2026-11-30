from datetime import date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.data import store as panel
from app.db import init_db
from app.picks import review, service, store
from app.routers.picks import router
from app.screener import ranking, snapshot
from app.strategy import store as strategies


def test_entry_interval_and_returns():
    entry, fifth = date(2026, 6, 2), date(2026, 6, 8)
    pick = {"close": 10, "entry_low": 9.85, "entry_high": 10.15}
    bars = {
        entry: {"open": 10.15, "close": 10.15, "adj": 1, "volume": 100},
        fifth: {"close": 5.5825, "adj": 2},
    }
    index = {entry: {"open": 100, "close": 100}, fifth: {"close": 105}}
    result = review.evaluate(pick, entry, fifth, fifth, bars, 11, index)
    assert result["entry_status"] == "filled"
    assert result["t5"]["return_pct"] == pytest.approx(10)
    assert result["t5"]["excess_pct"] == pytest.approx(5)
    assert result["t5"]["outcome"] == "correct"
    assert review.evaluate(pick, entry, fifth, entry, bars, 11, index)["t5"]["status"] == "pending"
    assert review.evaluate(pick, entry, fifth, fifth, bars, None, index)["entry_status"] == "missing"
    assert review.evaluate(pick, entry, fifth, fifth, {}, 11, index)["entry_status"] == "missing"
    for opening, volume, limit, status, reason in [
        (9.85, 100, 11, "filled", ""),
        (9.84, 100, 11, "unfillable", "不在入场区间"),
        (10.16, 100, 11, "unfillable", "不在入场区间"),
        (10.40, 100, 11, "unfillable", "高开"),
        (10.15, 100, 10.15, "unfillable", "涨停"),
        (None, 0, 11, "unfillable", "停牌"),
    ]:
        bars[entry].update(open=opening, volume=volume)
        result = review.evaluate(pick, entry, fifth, fifth, bars, limit, index)
        assert result["entry_status"] == status and reason in result["reason"]
    assert service._price_range(10.01) == (9.86, 10.16)


def _strategy(key, horizon="long"):
    return {
        "id": key, "name": key, "horizon": horizon,
        "query": {"filters": [{"field": "close", "op": ">", "value": 5}]},
        "invalidation": "跌破参考区间",
    }


def _grade(strategy, day, excess=4):
    return {
        "id": strategy["id"], "horizon": strategy["horizon"], "status": "ok",
        "query": strategy["query"], "excess_cagr_pct": excess, "benchmark_endpoints": True,
        "start": (day - timedelta(days=365)).isoformat(), "end": day.isoformat(),
        "year2": {"start": (day - timedelta(days=730)).isoformat(),
                  "end": day.isoformat(), "excess_cagr_pct": 2, "benchmark_endpoints": True},
    }


def test_qualification_uses_only_complete_same_batch_current_champions():
    day = date(2026, 6, 1)
    days = [day - timedelta(days=offset) for offset in range(30)]
    one, two, three, candidate = [_strategy(key) for key in ("one", "two", "three", "candidate")]
    grade = _grade(two, day, 8)
    grade["year2"]["start"] = grade["start"]
    batch = {"as_of": day.isoformat(), "rows": [
        _grade(candidate, day, 20), _grade(one, day), grade, _grade(three, day, -1),
    ]}
    assert [item["id"] for item, _ in service.qualified(batch, day, days, [one, two, three])[0]] == ["one"]
    changed = {**one, "query": {}}
    assert service.qualified(batch, day, days, [changed, two, three])[0] == []
    batch["as_of"] = (day - timedelta(days=11)).isoformat()
    assert "超过" in service.qualified(batch, day, days, [one, two, three])[1]


def test_combine_keeps_all_sources_and_enforces_caps():
    def row(symbol, horizon, rank, industry):
        return {"symbol": symbol, "industry": industry, "close": 10,
                "source": {"strategy_id": horizon, "horizon": horizon,
                           "strategy_rank": rank, "invalidation": "测试"}}
    short = [row(f"A{index}", "short", index, "A" if index < 5 else "B") for index in range(1, 7)]
    mid = [row("A1", "mid", 1, "A")] + [row(f"B{index}", "mid", index, "C") for index in range(2, 6)]
    result = service.combine([short, mid])
    assert [item["symbol"] for item in result] == ["A1", "A2", "B2", "A3", "B3", "B4", "A5"]
    assert [item["strategy_id"] for item in result[0]["sources"]] == ["short", "mid"]
    assert service.combine([mid, short]) == result


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "app.db"))
    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "panel.duckdb"))
    init_db()
    panel.init_schema()
    days = [date(2026, 2, 2) + timedelta(days=n) for n in range(122)]
    days = [day for day in days if day.weekday() < 5 and day != date(2026, 5, 1)]
    signal = date(2026, 4, 30)
    entry, _, _, _, fifth = [day for day in days if day > signal][:5]
    assert entry == date(2026, 5, 4)
    strategy = _strategy("test")
    with panel.session() as conn:
        conn.executemany("INSERT INTO calendar VALUES (?, TRUE, 'fixture')", [(day,) for day in days])
        conn.execute("CREATE TABLE screen_meta(trade_date DATE)")
        conn.execute("INSERT INTO screen_meta VALUES (?)", [signal])
        conn.execute("""CREATE TABLE screen_snapshot(trade_date DATE, symbol VARCHAR, name VARCHAR,
            industry VARCHAR, close DOUBLE, ts_code VARCHAR, asset_type VARCHAR, amount DOUBLE)""")
        for symbol, name, listing in [("000001", "标的 A", days[0]), ("000002", "标的 B", days[0]),
                                       ("000003", "ST 风险", days[0]), ("000004", "新股", signal)]:
            conn.execute("""INSERT INTO symbols(symbol, ts_code, name, list_date)
                            VALUES (?, ?, ?, ?)""", [symbol, symbol + ".SZ", name, listing])
            conn.executemany("""INSERT INTO daily(symbol, trade_date, open, close, amount, volume, adj_factor)
                                VALUES (?, ?, 10, 10, 60000000, 100, 1)""",
                             [(symbol, day) for day in days if day <= signal])
            conn.execute("INSERT INTO screen_snapshot VALUES (?, ?, ?, '测试行业', 10, ?, 'stock', 60000000)",
                         [signal, symbol, name, symbol + ".SZ"])
    monkeypatch.setattr(service, "clock", lambda: datetime.combine(signal, service.time(18), service.CN))
    monkeypatch.setattr(snapshot, "build", lambda day: {})
    monkeypatch.setattr(strategies, "list_strategies", lambda status: [strategy] if status == "champion" else [])
    rank_id = ranking.save({"created_at": signal.isoformat(), "as_of": signal.isoformat(),
                            "rebalance": 20, "top_n": 10, "rows": [_grade(strategy, signal)]})
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), signal, entry, fifth, days, strategy, rank_id


def test_picks_lifecycle_and_history_fallback(scenario, monkeypatch):
    client, signal, entry, fifth, days, strategy, rank_id = scenario
    first = client.post("/api/picks/generate").json()
    assert first["status"] == "generated" and first["ranking_batch_id"] == rank_id
    assert first["for_date"] == entry.isoformat()
    assert [pick["symbol"] for pick in first["picks"]] == ["000001", "000002"]
    assert first["picks"][0]["sources"][0]["matches"][0]["observed"] == 10
    strategy["invalidation"] = "更改后的失效条件"
    assert client.post("/api/picks/generate").json() == first
    assert client.get("/api/picks/review").json()["latest_complete"] is None
    with panel.session() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS stk_limit(ts_code VARCHAR, trade_date DATE, up_limit DOUBLE)")
        conn.execute("CREATE TABLE IF NOT EXISTS index_daily(ts_code VARCHAR, trade_date DATE, open DOUBLE, close DOUBLE)")
        conn.executemany("INSERT INTO stk_limit(ts_code, trade_date, up_limit) VALUES (?, ?, 11)",
                         [("000001.SZ", entry), ("000002.SZ", entry)])
        conn.executemany("INSERT INTO index_daily(ts_code, trade_date, open, close) VALUES ('000300.SH', ?, 100, ?)",
                         [(entry, 100), (fifth, 103)])
        conn.executemany("""INSERT INTO daily(symbol, trade_date, open, close, volume, adj_factor)
                            VALUES (?, ?, ?, ?, 100, ?)""", [
            ("000001", entry, 10, 10.2, 1), ("000002", entry, 10.16, 10.3, 1),
            ("000001", fifth, 5.4, 5.4, 2),
        ])
    later = days[-1]
    monkeypatch.setattr(service, "clock", lambda: datetime.combine(later, service.time(18), service.CN))
    assert client.post("/api/picks/review/refresh").json() == {"updated": 2}
    assert client.post("/api/picks/review/refresh").json() == {"updated": 0}
    history = client.get("/api/picks/review?days=10").json()
    assert len(history["days"]) == 10
    assert all(row["status"] == "not_generated" for row in history["days"])
    complete = history["latest_complete"]
    assert complete["trade_date"] == signal.isoformat()
    assert complete["expected_t5"] == fifth.isoformat()
    assert complete["summary"]["filled"] == complete["summary"]["unfillable"] == 1
    assert complete["summary"]["t5_excess_pct"] == pytest.approx(5)
    assert complete["summary"]["t1_excess_pct"] == pytest.approx(2)
    assert complete["summary"]["hit_rate_pct"] == 100
    assert complete["picks"][1]["review"]["t5"]["status"] == "not_applicable"


def test_empty_generated_and_retryable_stale_panel_are_distinct(scenario, monkeypatch):
    client, signal, _, _, _, _, _ = scenario
    monkeypatch.setattr(panel, "latest_trade_date", lambda: signal - timedelta(days=1))
    assert client.post("/api/picks/generate").json()["status"] == "not_ready"
    monkeypatch.setattr(panel, "latest_trade_date", lambda: signal)
    monkeypatch.setattr(strategies, "list_strategies", lambda _: [])
    result = client.post("/api/picks/generate").json()
    assert result["status"] == "generated" and not result["picks"]
    assert store.get(signal)["status"] == "generated"


def test_empty_generated_can_be_regenerated_when_a_champion_appears(scenario, monkeypatch):
    client, signal, _, _, _, strategy, _ = scenario
    monkeypatch.setattr(strategies, "list_strategies", lambda _: [])
    first = client.post("/api/picks/generate").json()
    assert first["status"] == "generated" and not first["picks"]
    assert "正式策略" in first["reason"]
    monkeypatch.setattr(
        strategies, "list_strategies",
        lambda status: [strategy] if status == "champion" else [],
    )
    second = client.post("/api/picks/generate").json()
    assert second["status"] == "generated"
    assert [pick["symbol"] for pick in second["picks"]] == ["000001", "000002"]


def test_failed_generation_keeps_retryable_evidence(scenario, monkeypatch):
    client, signal, _, _, _, _, _ = scenario
    def fail(_):
        raise RuntimeError("snapshot error")
    monkeypatch.setattr(snapshot, "build", fail)
    result = client.post("/api/picks/generate").json()
    assert result["status"] == "not_ready"
    assert "RuntimeError" in result["reason"]
    assert client.get(f"/api/picks?date={signal}").json() == result
    monkeypatch.setattr(snapshot, "build", lambda _: {})
    assert len(client.post("/api/picks/generate").json()["picks"]) == 2
