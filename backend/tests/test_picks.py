from datetime import date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.data import store as panel
from app.db import connection, init_db
from app.picks import service, store
from app.routers.picks import router
from app.screener import snapshot
from app.strategy import stability, store as strategies


def test_entry_interval_rounds_inward():
    assert service._price_range(10.01) == (9.86, 10.16)


def _strategy(key, horizon="long", status="watch"):
    return {
        "id": key, "name": key, "horizon": horizon, "params": {}, "status": status,
        "query": {"filters": [{"field": "close", "op": ">", "value": 5}]},
        "invalidation": "跌破参考区间",
    }


def _grade(strategy, day, excess=4, median=12):
    return {
        "definition": stability.definition(strategy),
        "median_return_pct": median, "median_excess_cagr_pct": excess,
        "start": (day - timedelta(days=365)).isoformat(), "end": day.isoformat(),
        "year2": {"start": (day - timedelta(days=730)).isoformat(),
                  "end": day.isoformat(), "median_excess_cagr_pct": 2},
    }


def test_qualification_uses_watch_and_champion_without_return_gates():
    day = date(2026, 6, 1)
    one = _strategy("one", status="champion")
    two = {**_strategy("two"), "invalidation": ""}
    candidate = _strategy("candidate", status="candidate")
    etf = {**_strategy("etf"), "query": {"universe": {"asset_type": "etf"}}}
    grade = _grade(two, day - timedelta(days=20), excess=-2, median=18)
    del grade["year2"]
    cohort = {s["id"]: _grade(s, day) for s in (one, candidate, etf)}
    cohort["candidate"]["median_return_pct"] = 90
    cohort["etf"]["median_return_pct"] = 99
    cohort["two"] = grade
    assert service.qualified(cohort, day, [candidate, one, two, etf])[0] == [(two, stability.grade(two, cohort))]
    assert service.qualified({}, day, [candidate, etf, two, one])[0] == [(one, {})]
    changed = {**one, "params": {"top_n": 2}}
    assert service.qualified(cohort, day, [changed])[0] == [(changed, {})]
    assert service.qualified({"one": _grade(one, day + timedelta(days=1))}, day, [one])[0] == [(one, {})]
    assert service.qualified(cohort, day, [candidate, etf])[0] == []


def _save_cohort(day, grades):
    import json
    from app.backtest.budget import DEFAULT_MARKET_BUDGET

    with connection() as db:
        db.execute("INSERT INTO strategy_phase_batches(end,budget_mode,created_at,results_json) VALUES (?,?,?,?)",
                   (day.isoformat(), DEFAULT_MARKET_BUDGET, day.isoformat(), json.dumps(grades)))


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
    monkeypatch.setattr(strategies, "list_strategies", lambda: [strategy])
    _save_cohort(signal, {strategy["id"]: _grade(strategy, signal)})
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), signal, entry, fifth, days, strategy, None


def test_picks_generation_and_five_day_history(scenario, monkeypatch):
    client, signal, entry, fifth, days, strategy, _ = scenario
    first = client.post("/api/picks/generate").json()
    assert first["status"] == "generated" and first["ranking_batch_id"] is None
    assert first["fingerprint"]["selection"]["strategy_id"] == strategy["id"]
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


def test_generation_refreshes_to_new_library_winner_and_does_not_backfill(scenario, monkeypatch):
    client, signal, entry, _, _, one, _ = scenario
    assert len(client.post("/api/picks/generate").json()["picks"]) == 2
    two = _strategy("better", "short")
    two["query"] = {"filters": [{"field": "close", "op": ">", "value": 50}]}
    monkeypatch.setattr(strategies, "list_strategies", lambda: [one, two])
    _save_cohort(entry, {"better": _grade(two, entry, median=99)})
    assert client.post("/api/picks/generate").json()["fingerprint"]["selection"]["strategy_id"] == one["id"]
    _save_cohort(signal, {one["id"]: _grade(one, signal), "better": _grade(two, signal, median=30)})
    result = client.post("/api/picks/generate").json()
    assert result["fingerprint"]["selection"]["strategy_id"] == "better"
    assert not result["picks"] and "不用其他策略补位" in result["reason"]
    assert store.get(signal)["picks"] == []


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
    monkeypatch.setattr(strategies, "list_strategies", lambda: [])
    result = client.post("/api/picks/generate").json()
    assert result["status"] == "generated" and not result["picks"]
    assert store.get(signal)["status"] == "generated"


def test_empty_generated_can_be_regenerated_when_a_watch_strategy_appears(scenario, monkeypatch):
    client, signal, _, _, _, strategy, _ = scenario
    monkeypatch.setattr(strategies, "list_strategies", lambda: [])
    first = client.post("/api/picks/generate").json()
    assert first["status"] == "generated" and not first["picks"]
    assert "观察或正式" in first["reason"]
    monkeypatch.setattr(
        strategies, "list_strategies",
        lambda: [strategy],
    )
    second = client.post("/api/picks/generate").json()
    assert second["status"] == "generated"
    assert [pick["symbol"] for pick in second["picks"]] == ["000001", "000002"]


def test_watch_strategy_can_generate_recommendations_without_grade(scenario, monkeypatch):
    client, _, _, _, _, strategy, _ = scenario
    monkeypatch.setattr(stability, "latest", lambda through: {})
    result = client.post("/api/picks/generate").json()
    assert result["status"] == "generated"
    assert result["fingerprint"]["selection"]["strategy_id"] == strategy["id"]
    assert result["fingerprint"]["selection"]["grade"] == {}
    assert [pick["symbol"] for pick in result["picks"]] == ["000001", "000002"]
    assert result["picks"][0]["sources"][0]["one_year_excess"] is None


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
