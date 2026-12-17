import json
from datetime import date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.llm import Usage
from app.config import settings
from app.data import store as panel
from app.db import connection, init_db
from app.picks import agent as picks_agent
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
    # 榜单取前 3 名观察/正式策略（按近一年中位收益排序）；候选与 ETF 仍被排除。
    selected, _ = service.qualified(cohort, day, [candidate, one, two, etf])
    assert [item["id"] for item, _ in selected] == ["two", "one"]
    assert selected[0] == (two, stability.grade(two, cohort))
    selected, _ = service.qualified({}, day, [candidate, etf, two, one])
    assert [item["id"] for item, _ in selected] == ["one", "two"]
    assert selected[0] == (one, {})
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


def test_combine_keeps_all_sources_and_enforces_caps(monkeypatch):
    def row(symbol, horizon, rank, industry):
        return {"symbol": symbol, "industry": industry, "close": 10,
                "source": {"strategy_id": horizon, "horizon": horizon,
                           "strategy_rank": rank, "invalidation": "测试"}}
    short = [row(f"A{index}", "short", index, "A" if index < 5 else "B") for index in range(1, 7)]
    mid = [row("A1", "mid", 1, "A")] + [row(f"B{index}", "mid", index, "C") for index in range(2, 6)]

    # 上限来自配置：收紧后结果是确定的，放宽后同一批输入能出更多票
    monkeypatch.setattr(settings, "picks_max_total", 10)
    monkeypatch.setattr(settings, "picks_max_per_strategy", 4)
    monkeypatch.setattr(settings, "picks_max_per_industry", 3)
    result = service.combine([short, mid])
    assert [item["symbol"] for item in result] == ["A1", "A2", "B2", "A3", "B3", "B4", "A5"]
    assert [item["strategy_id"] for item in result[0]["sources"]] == ["short", "mid"]
    assert service.combine([mid, short]) == result

    monkeypatch.setattr(settings, "picks_max_total", 12)
    monkeypatch.setattr(settings, "picks_max_per_strategy", 8)
    monkeypatch.setattr(settings, "picks_max_per_industry", 4)
    wider = service.combine([short, mid])
    assert len(wider) > len(result)


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "app.db"))
    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "panel.duckdb"))
    # 默认关掉逐股 Agent：既有用例断言的是按名次出的清单，不能依赖真实模型。
    monkeypatch.setattr(settings, "picks_agent_enabled", False)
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
    assert _payload(client.post("/api/picks/generate").json()) == _payload(first)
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


def test_gate_closed_blocks_generation(scenario, monkeypatch):
    client, signal, *_ = scenario
    monkeypatch.setattr(
        service.overall, "latest_gate",
        lambda: {"as_of": signal.isoformat(), "status": "closed", "allowed": [], "reasons": []},
    )
    batch = client.post("/api/picks/generate").json()
    assert batch["picks"] == []
    assert "闸门" in batch["reason"]


def test_gate_whitelist_filters_candidates(scenario, monkeypatch):
    client, signal, *_ = scenario

    def gate_state(keys):
        return {"as_of": signal.isoformat(), "status": "selective",
                "allowed": [{"kind": "industry", "key": key} for key in keys]}

    monkeypatch.setattr(service.overall, "latest_gate", lambda: gate_state(["其他行业"]))
    blocked = client.post("/api/picks/generate").json()
    assert blocked["picks"] == []
    assert "白名单" in blocked["reason"]

    monkeypatch.setattr(service.overall, "latest_gate", lambda: gate_state(["测试行业"]))
    allowed = client.post("/api/picks/generate").json()
    assert len(allowed["picks"]) == 2


def test_generation_refreshes_to_new_library_winner_and_uses_runner_up(scenario, monkeypatch):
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
    assert result["fingerprint"]["selection"]["strategy_ids"] == ["better", one["id"]]
    # 榜单前 3 名一起参评：新榜首没命中时，旧榜首作为第 2 名仍能出票（多策略补位）。
    assert len(result["picks"]) == 2
    assert store.get(signal)["picks"] != []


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
    assert _payload(client.get("/api/picks").json()) == _payload({**result, "target_is_today": True})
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


def test_generate_cache_survives_a_recomputed_grade(scenario, monkeypatch):
    """同一天、同一策略、同一份数据 → 第二次直接命中缓存。

    以前缓存键比的是整个 grade（含中位收益），只要重跑一次稳定性批次，
    当天清单就会被判"变了"重新问模型——刷新一样花钱。
    """
    client, signal, entry, _, days, _, _ = scenario
    first = client.post("/api/picks/generate").json()
    original = service.qualified

    def rebuilt(cohort, day, library):
        selected, reason = original(cohort, day, library)
        return ([(selected[0][0], {**selected[0][1], "median_return_pct": 999.0})], reason
                if selected else (selected, reason))

    monkeypatch.setattr(service, "qualified", rebuilt)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("命中缓存后不该再调用模型")

    monkeypatch.setattr(service, "review", forbidden)
    second = client.post("/api/picks/generate").json()
    assert second["cached"] is True
    assert [pick["symbol"] for pick in second["picks"]] == [pick["symbol"] for pick in first["picks"]]


def test_at_close_uses_today_without_relabeling_previous_batch(scenario, monkeypatch):
    client, signal, entry, _, days, _, _ = scenario
    previous = client.post("/api/picks/generate").json()
    monkeypatch.setattr(service, "clock", lambda: datetime.combine(entry, service.CLOSE, service.CN))
    result = client.post("/api/picks/generate").json()
    assert result["status"] == "not_ready"
    assert result["trade_date"] == entry.isoformat()
    assert result["for_date"] == days[days.index(entry) + 1].isoformat()
    assert "收盘数据尚未就绪" in result["reason"]
    assert _payload(client.get(f"/api/picks?date={signal}").json()) == _payload(previous)
    assert _payload(client.get("/api/picks/history").json()["days"][0]) == _payload(previous)


def test_panel_lock_falls_back_to_the_saved_batch(scenario, monkeypatch):
    """面板被别的进程占用时，清单页应显示上一次保存的清单，而不是整块报错。"""
    client, signal, entry, _, days, _, _ = scenario
    first = client.post("/api/picks/generate").json()
    assert first["picks"]

    def locked(*_args, **_kwargs):
        raise RuntimeError("StoreError: 市场数据库被其他进程占用")

    monkeypatch.setattr(panel, "get_trade_days", locked)
    payload = client.get("/api/picks").json()
    assert payload["trade_date"] == first["trade_date"]
    assert [pick["symbol"] for pick in payload["picks"]] == [pick["symbol"] for pick in first["picks"]]
    assert "市场数据库" in (payload.get("degraded") or "")

    history = client.get("/api/picks/history").json()
    assert history["days"] and history["days"][0]["trade_date"] == first["trade_date"]

    blocked = client.post("/api/picks/generate").json()
    assert blocked["status"] == "not_ready" and "市场数据库" in blocked["reason"]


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
    assert _payload(client.get(f"/api/picks?date={signal}").json()) == _payload(result)
    monkeypatch.setattr(snapshot, "build", lambda _: {})
    assert len(client.post("/api/picks/generate").json()["picks"]) == 2


# ------------------------------------------------------- Agent 层（③ → ④）
def _payload(value):
    """比对时忽略 `cached`：它是本次响应「是否命中缓存」的标记，不属于批次内容。"""
    return {key: item for key, item in value.items() if key != "cached"}


def _row(symbol, rank, industry="测试行业", close=10.0, **fields):
    return {"symbol": symbol, "name": symbol, "industry": industry, "close": close,
            "ts_code": f"{symbol}.SZ",
            "source": {"strategy_id": "s1", "name": "策略", "horizon": "long",
                       "strategy_rank": rank, "invalidation": "跌破参考区间", "matches": []},
            **fields}


class FakeChat:
    """Stands in for ChatClient; every test configures ``reply`` itself."""

    reply = None
    fail = False
    ready = True
    calls = 0
    model = "fake-model"

    def __init__(self, *args, **kwargs):
        self.usage = Usage()

    def available(self):
        return (True, "") if FakeChat.ready else (False, "未配置 PERSONALTRADING_DEEPSEEK_API_KEY")

    async def complete_json(self, system, user, **kwargs):
        FakeChat.calls += 1
        self.usage.add(120, 60)
        if FakeChat.fail:
            raise RuntimeError("boom")
        return FakeChat.reply(json.loads(user))


@pytest.fixture
def fake_chat(monkeypatch):
    FakeChat.calls = 0
    FakeChat.fail = False
    FakeChat.ready = True
    FakeChat.reply = lambda payload: {"items": []}
    monkeypatch.setattr(picks_agent, "ChatClient", FakeChat)
    monkeypatch.setattr(settings, "picks_agent_enabled", True)
    yield FakeChat
    FakeChat.reply = None


def _items_of(rows, actions):
    """Build a model reply: ``actions`` maps symbol → (action, priority)."""
    return {"items": [
        {"symbol": row["symbol"], "action": actions[row["symbol"]][0],
         "priority": actions[row["symbol"]][1], "reason": f"{row['symbol']} 的依据",
         "evidence": ["close"], "invalid": "收盘跌破 5 元"}
        for row in rows if row["symbol"] in actions
    ]}


def test_review_orders_by_priority_and_buckets_the_rest(fake_chat):
    rows = [_row(f"00000{n}", n) for n in range(1, 6)]
    fake_chat.reply = lambda payload: _items_of(rows, {
        "000005": ("买入", 1), "000001": ("买入", 3), "000002": ("观察", 2),
        "000003": ("放弃", 4),
    })
    picks, meta = service.review(rows, date(2026, 4, 30), {"name": "策略", "horizon": "long"})
    assert [pick["symbol"] for pick in picks] == ["000005", "000001"]
    assert [pick["rank"] for pick in picks] == [1, 2]
    assert picks[0]["intent"]["action"] == "买入"
    assert [item["symbol"] for item in meta["watch_list"]] == ["000002"]
    assert [item["symbol"] for item in meta["abandon_list"]] == ["000003"]
    assert [item["symbol"] for item in meta["unassessed_list"]] == ["000004"]
    assert (meta["buy"], meta["watch"], meta["abandon"], meta["unassessed"]) == (2, 1, 1, 1)
    assert meta["evaluated"] == 4 and meta["calls"] == 1


def test_review_drops_items_whose_evidence_is_not_in_the_material(fake_chat):
    rows = [_row("000001", 1), _row("000002", 2)]
    def reply(_payload):
        good = {"symbol": "000002", "action": "买入", "priority": 2, "reason": "证据在",
                "evidence": ["close"], "invalid": "跌破 5 元"}
        bad = {"symbol": "000001", "action": "买入", "priority": 1, "reason": "证据不在",
               "evidence": ["毛利率"], "invalid": "跌破 5 元"}
        return {"items": [bad, good]}
    fake_chat.reply = reply
    picks, meta = service.review(rows, date(2026, 4, 30), {"name": "策略", "horizon": "long"})
    assert [pick["symbol"] for pick in picks] == ["000002"]
    assert [item["symbol"] for item in meta["unassessed_list"]] == ["000001"]
    assert "未通过校验" in meta["unassessed_list"][0]["intent"]["reason"]
    assert meta["status"] == "partial"  # 被校验挡下的个股不算整批失败


def test_review_without_a_usable_model_falls_back_to_the_rank_list(fake_chat):
    rows = [_row("000001", 1), _row("000002", 2)]
    fake_chat.ready = False
    picks, meta = service.review(rows, date(2026, 4, 30), {"name": "策略", "horizon": "long"})
    assert [pick["symbol"] for pick in picks] == ["000001", "000002"]
    assert meta["status"] == "unavailable" and meta["buy"] == 2
    assert all(pick["intent"]["action"] == "未评估" for pick in picks)
    assert "DEEPSEEK_API_KEY" in picks[0]["intent"]["reason"]


def test_review_failed_calls_keep_a_labelled_rank_list(fake_chat):
    rows = [_row("000001", 1), _row("000002", 2)]
    fake_chat.fail = True
    picks, meta = service.review(rows, date(2026, 4, 30), {"name": "策略", "horizon": "long"})
    assert meta["status"] == "failed" and len(picks) == 2
    assert "模型调用或输出失败" in picks[0]["intent"]["reason"]
    assert fake_chat.calls == 1


def test_review_all_abandon_is_an_empty_list_with_a_reason(fake_chat):
    rows = [_row("000001", 1), _row("000002", 2)]
    fake_chat.reply = lambda payload: _items_of(rows, {
        "000001": ("放弃", 1), "000002": ("放弃", 2)})
    picks, meta = service.review(rows, date(2026, 4, 30), {"name": "策略", "horizon": "long"})
    assert picks == []
    assert meta["reason"] == "Agent 放弃全部候选"
    assert len(meta["abandon_list"]) == 2


def test_review_explains_buys_blocked_by_the_industry_cap(fake_chat):
    rows = [_row(f"00000{n}", n, industry="同一行业") for n in range(1, 6)]
    fake_chat.reply = lambda payload: _items_of(rows, {
        row["symbol"]: ("买入", index) for index, row in enumerate(rows, 1)})
    picks, meta = service.review(rows, date(2026, 4, 30), {"name": "策略", "horizon": "long"})
    cap = settings.picks_max_per_industry
    assert len(picks) == cap  # 同一行业最多 cap 只
    blocked = [item for item in meta["watch_list"] if "配额已满" in item["intent"]["reason"]]
    assert len(blocked) == len(rows) - cap


def test_evidence_accepts_a_dotted_path_but_not_identity_fields():
    row = _row("000001", 1, pe_ttm=4.2)
    assert picks_agent._has_evidence(row, "close")
    assert picks_agent._has_evidence(row, "pe_ttm")
    assert not picks_agent._has_evidence(row, "source.invalidation")  # 策略元数据不算证据
    assert not picks_agent._has_evidence(row, "symbol")
    assert not picks_agent._has_evidence(row, "source.name")
    assert not picks_agent._has_evidence(row, "absent")
    assert not picks_agent._has_evidence(row, "")


def test_evidence_accepts_the_materialised_aliases():
    """材料里 rank/strategy/matches 是顶层字段，校验必须认得这些别名。

    2026-12-02 重跑时 24 只候选里有 16 只被判「缺少有效逐股判断」，就是模型照着
    材料引用 `matches.0.field` / `rank`，而校验只认 row 的 source.* 结构。
    """
    row = _row("000001", 1)
    assert picks_agent._has_evidence(row, "rank") is False   # 身份字段，不算证据
    assert picks_agent._has_evidence(row, "strategy")
    assert picks_agent._has_evidence(row, "horizon")
    assert picks_agent._has_evidence(row, "invalidation")
    assert picks_agent._has_evidence(row, "matches") is False  # 空列表不算证据
    row["source"]["matches"] = [{"field": "pe_ttm", "op": "<=", "value": 10, "observed": 8.0}]
    assert picks_agent._has_evidence(row, "matches.0.observed")
    assert picks_agent._has_evidence(row, "matches.0.field")


def test_agent_materials_flatten_the_strategy_fields():
    row = _row("000001", 1, pe_ttm=4.2, pb=0.8)
    material = picks_agent.materials([row])[0]
    assert material["pe_ttm"] == 4.2 and material["pb"] == 0.8
    assert "source" not in material and "values" not in material
    assert material["rank"] == 1 and material["strategy"] == "策略"


def test_agent_replay_is_deterministic_and_rejects_tampered_items():
    rows = [_row("000001", 1), _row("000002", 2)]
    items = {"000001": {"action": "买入", "priority": 1, "reason": "r", "evidence": ["close"],
                        "invalid": "x"},
             "000002": {"action": "买入", "priority": 1, "reason": "r", "evidence": ["nope"],
                        "invalid": "x"}}
    first = picks_agent.replay(rows, items)
    assert first == picks_agent.replay(rows, items)
    assert first["000001"]["action"] == "买入"
    assert first["000002"]["action"] == "未评估"


def test_picks_api_judges_with_agent_and_does_not_ask_twice(scenario, fake_chat, monkeypatch):
    client, *_ = scenario
    monkeypatch.setattr(settings, "picks_agent_enabled", True)
    fake_chat.reply = lambda payload: {"items": [
        {"symbol": item["symbol"], "action": "放弃" if item["symbol"] == "000001" else "买入",
         "priority": 1, "reason": "测试依据", "evidence": ["close"], "invalid": "跌破 5 元"}
        for item in payload["candidates"]]}
    result = client.post("/api/picks/generate").json()
    assert [pick["symbol"] for pick in result["picks"]] == ["000002"]
    assert result["picks"][0]["intent"]["action"] == "买入"
    assert result["agent"]["status"] == "ok" and result["agent"]["model"]
    assert [item["symbol"] for item in result["agent"]["abandon_list"]] == ["000001"]
    calls = fake_chat.calls
    assert _payload(client.post("/api/picks/generate").json()) == _payload(result)
    assert fake_chat.calls == calls  # 已生成的非空清单直接复用，不再问模型


def test_retry_after_a_failed_judgement_asks_the_model_again(scenario, fake_chat, monkeypatch):
    client, signal, *_ = scenario
    monkeypatch.setattr(settings, "picks_agent_enabled", True)
    fake_chat.fail = True
    degraded = client.post("/api/picks/generate").json()
    assert degraded["agent"]["status"] == "failed"
    assert degraded["picks"][0]["intent"]["action"] == "未评估"
    fake_chat.fail = False
    fake_chat.reply = lambda payload: _items_of(payload["candidates"], {
        "000001": ("买入", 1), "000002": ("观察", 2)})
    fixed = client.post("/api/picks/generate").json()
    assert fixed["agent"]["status"] == "ok"
    assert [pick["symbol"] for pick in fixed["picks"]] == ["000001"]
    assert fake_chat.calls == 2
