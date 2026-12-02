from datetime import date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.data import store as panel
from app.db import init_db
from app.picks import service, store
from app.routers.picks import router
from app.screener import ranking, snapshot
from app.strategy import store as strategies


def test_entry_interval_rounds_inward():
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
            industry VARCHAR, close DOUBLE, ts_code VARCHAR, asset_type VARCHAR, amount DOUBLE, total_mv DOUBLE)""")
        for symbol, name, listing in [("000001", "标的 A", days[0]), ("000002", "标的 B", days[0]),
                                       ("000003", "ST 风险", days[0]), ("000004", "新股", signal)]:
            conn.execute("""INSERT INTO symbols(symbol, ts_code, name, list_date)
                            VALUES (?, ?, ?, ?)""", [symbol, symbol + ".SZ", name, listing])
            conn.executemany("""INSERT INTO daily(symbol, trade_date, open, close, amount, volume, adj_factor)
                                VALUES (?, ?, 10, 10, 60000000, 100, 1)""",
                             [(symbol, day) for day in days if day <= signal])
            conn.execute("INSERT INTO screen_snapshot VALUES (?, ?, ?, '测试行业', 10, ?, 'stock', 60000000, 1000000)",
                         [signal, symbol, name, symbol + ".SZ"])
    monkeypatch.setattr(service, "clock", lambda: datetime.combine(signal, service.time(18), service.CN))
    monkeypatch.setattr(snapshot, "build", lambda day: {})
    monkeypatch.setattr(strategies, "list_strategies", lambda status: [strategy] if status == "champion" else [])
    rank_id = ranking.save({"created_at": signal.isoformat(), "as_of": signal.isoformat(),
                            "rebalance": 20, "top_n": 10, "rows": [_grade(strategy, signal)]})
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), signal, entry, fifth, days, strategy, rank_id


def test_picks_generation_and_five_day_history(scenario, monkeypatch):
    client, signal, entry, fifth, days, strategy, rank_id = scenario
    first = client.post("/api/picks/generate").json()
    assert first["status"] == "generated" and first["ranking_batch_id"] == rank_id
    assert first["for_date"] == entry.isoformat()
    assert [pick["symbol"] for pick in first["picks"]] == ["000001", "000002"]
    assert first["picks"][0]["sources"][0]["matches"][0]["observed"] == 10
    strategy["invalidation"] = "更改后的失效条件"
    assert client.post("/api/picks/generate").json() == first
    recent = client.get("/api/picks/history").json()
    previous_days = days[days.index(signal) - 5:days.index(signal)]
    assert [batch["trade_date"] for batch in recent["days"]] == [
        day.isoformat() for day in reversed(previous_days)
    ]
    assert recent["days"][0]["for_date"] == signal.isoformat()
    assert all(day["status"] == "not_generated" for day in recent["days"])
    assert "review" not in first["picks"][0]
    assert client.get("/api/picks/review").status_code == 404
    assert client.post("/api/picks/review/refresh").status_code == 404


@pytest.mark.parametrize("hour", [8, 13])
def test_generate_before_close_uses_previous_session_for_today(scenario, monkeypatch, hour):
    client, signal, entry, _, _, _, _ = scenario
    monkeypatch.setattr(service, "clock", lambda: datetime.combine(entry, service.time(hour), service.CN))
    # Even if an early write for today's session exists, it is not signal data.
    with panel.session() as conn:
        conn.execute(
            "INSERT INTO daily(symbol, trade_date, open, close, amount, volume, adj_factor) "
            "VALUES ('000001', ?, 100, 100, 60000000, 100, 1)", [entry],
        )
        bars = conn.execute("SELECT COUNT(*) FROM daily WHERE trade_date <= ?", [signal]).fetchone()[0]
    assert client.get("/api/picks").json()["target_is_today"] is True
    result = client.post("/api/picks/generate").json()
    assert result["status"] == "generated"
    assert result["trade_date"] == signal.isoformat()
    assert result["for_date"] == entry.isoformat()
    assert result["fingerprint"]["as_of"] == signal.isoformat()
    assert result["fingerprint"]["bars"] == bars
    assert client.get("/api/picks").json() == {**result, "target_is_today": True}
    history = client.get("/api/picks/history").json()["days"]
    assert len(history) == 5
    assert all(batch["trade_date"] < result["trade_date"] for batch in history)
    assert store.get(entry) is None


def test_holiday_uses_next_actual_session(scenario, monkeypatch):
    client, signal, entry, _, _, _, _ = scenario
    holiday = signal + timedelta(days=1)
    monkeypatch.setattr(service, "clock", lambda: datetime.combine(holiday, service.time(12), service.CN))
    result = client.post("/api/picks/generate").json()
    assert result["status"] == "generated"
    assert result["trade_date"] == signal.isoformat()
    assert result["for_date"] == entry.isoformat()
    assert client.get("/api/picks").json()["target_is_today"] is False


def test_at_close_uses_today_without_relabeling_previous_batch(scenario, monkeypatch):
    client, signal, entry, _, days, _, _ = scenario
    previous = client.post("/api/picks/generate").json()
    monkeypatch.setattr(service, "clock", lambda: datetime.combine(entry, service.CLOSE, service.CN))
    result = client.post("/api/picks/generate").json()
    assert result["status"] == "not_ready"
    assert result["trade_date"] == entry.isoformat()
    assert result["for_date"] == days[days.index(entry) + 1].isoformat()
    assert "收盘数据尚未就绪" in result["reason"]
    assert client.get(f"/api/picks?date={signal}").json() == previous
    assert client.get("/api/picks/history").json()["days"][0] == previous


def test_missing_target_calendar_reports_why(scenario, monkeypatch):
    client, signal, _, _, days, _, _ = scenario
    monkeypatch.setattr(panel, "get_trade_days", lambda: [day for day in days if day <= signal])
    result = client.post("/api/picks/generate").json()
    assert result["status"] == "not_ready"
    assert result["for_date"] is None
    assert "目标交易日日历" in result["reason"]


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
