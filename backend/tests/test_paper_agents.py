"""The three-agent layer: slot charters, policy versions, adaptation gates, stats."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from app.config import settings
from app.data import store
from app.db import connection, init_db
from app.paper import adapt, agents, books, compare, runtime
from app.screener.presets import PRESETS
from app.strategy import store as strategies


@pytest.fixture()
def panel(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "app.db"))
    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "market.duckdb"))
    init_db()
    for preset in PRESETS:
        strategies.create(preset.label, preset.query, strategy_id=preset.id, horizon=preset.horizon)
    store.init_schema()
    days = [date(2026, 9, 1) + timedelta(days=index) for index in range(45)]
    store.upsert_calendar([(day, True) for day in days], "test")
    return days


def _report(slot: int, day: date, total: float, fills: list[dict] | None = None) -> None:
    report = {"total": total, "fills": fills or [], "cash": total, "positions": [], "pnl": 0}
    with connection() as conn:
        conn.execute(
            "INSERT INTO paper_book_days(slot, day, title, lesson, report) VALUES(?, ?, ?, ?, ?)",
            (slot, day.isoformat(), "test", "test", json.dumps(report, ensure_ascii=False)),
        )


def test_slots_are_one_per_horizon(panel):
    active = agents.ensure_policies(panel[0])
    assert [active[slot]["horizon"] for slot in agents.SLOTS] == [
        "short", "mid", "long",
    ]
    assert len({active[slot]["strategy_id"] for slot in active}) == 3
    assert all(active[slot]["version"] == 1 for slot in active)


def _position(symbol="600000", shares=100, price=10.0, avg_cost=10.0, entry_day=None):
    return {
        "symbol": symbol, "name": "测试", "shares": shares, "price": price,
        "market_value": round(shares * price, 2), "avg_cost": avg_cost,
        "entry_day": entry_day,
    }


def _prior(panel, policy, positions, day_index=0, rebalance_index=0):
    return {
        "day": panel[day_index].isoformat(), "next_day": panel[day_index + 1].isoformat(),
        "policy_id": policy["id"], "orders": [], "fills": [],
        "cash": 1_000_000.0, "total": 1_000_000.0, "positions": positions,
        "rebalance": panel[rebalance_index].isoformat(),
    }


def _closes(panel, price, count=8):
    store.upsert_daily(
        [{"symbol": "600000", "trade_date": panel[i].isoformat(), "close": price,
          "volume": 10000, "amount": 1e8} for i in range(count)],
        "test",
    )


def _legacy_exits(monkeypatch, **values):
    """退出机制的用例自己指定参数，不依赖产品默认值（默认值会随证据改）。"""
    for key, value in values.items():
        monkeypatch.setitem(agents.PROFILES[1], key, value)


def test_stop_loss_creates_a_next_day_exit(panel, monkeypatch):
    _legacy_exits(monkeypatch, stop_loss_pct=8.0)
    agents.ensure_policies(panel[0])
    policy = agents.active_policy(1)
    _closes(panel, 8.0)
    prev = _prior(panel, policy, [_position(price=8.0, avg_cost=10.0,
                                            entry_day=panel[0].isoformat())])
    report = books.simulate(prev, policy, panel[1], panel)
    assert report["orders"], "stop loss should produce an exit order"
    order = report["orders"][0]
    assert order["delta"] == -100
    assert order["reason"].startswith("止损")
    assert "退出" in report["note"]


def test_take_profit_creates_an_exit(panel, monkeypatch):
    _legacy_exits(monkeypatch, take_profit_pct=15.0)
    agents.ensure_policies(panel[0])
    policy = agents.active_policy(1)
    _closes(panel, 12.0)
    prev = _prior(panel, policy, [_position(price=12.0, avg_cost=10.0,
                                            entry_day=panel[0].isoformat())])
    report = books.simulate(prev, policy, panel[1], panel)
    assert report["orders"][0]["reason"].startswith("止盈")


def test_time_exit_after_max_holding_days(panel, monkeypatch):
    _legacy_exits(monkeypatch, max_holding_days=6)
    agents.ensure_policies(panel[0])
    policy = agents.active_policy(1)
    _closes(panel, 10.0)
    prev = _prior(panel, policy, [_position(entry_day=panel[0].isoformat())],
                  day_index=5, rebalance_index=4)
    report = books.simulate(prev, policy, panel[5], panel)
    assert report["orders"][0]["reason"].startswith("持有 6 日到期")


def test_sector_cap_limits_concentration(panel, monkeypatch):
    agents.ensure_policies(panel[0])
    policy = agents.active_policy(1)   # sector cap 40%, per-name 30%
    rows = [
        {"symbol": f"60000{index}", "name": f"银行{index}", "close": 10.0,
         "industry": "银行", "avg_amount_20d": 1e9}
        for index in range(1, 4)
    ]
    monkeypatch.setattr(books, "candidates", lambda *args: rows)
    report = books.simulate(None, policy, panel[0], panel)
    weights = [order["target"] for order in report["orders"] if order["delta"] > 0]
    assert len(weights) == 2
    assert sum(weights) <= policy["profile"]["sector_cap_pct"] + 0.01


def test_liquidity_floor_skips_thin_names(panel, monkeypatch):
    agents.ensure_policies(panel[0])
    policy = agents.active_policy(1)   # min_amount = 1e8
    rows = [
        {"symbol": "600001", "name": "薄", "close": 10.0, "industry": "银行",
         "avg_amount_20d": 5e7},
        {"symbol": "600002", "name": "厚", "close": 10.0, "industry": "银行",
         "avg_amount_20d": 2e8},
    ]
    monkeypatch.setattr(books, "candidates", lambda *args: rows)
    report = books.simulate(None, policy, panel[0], panel)
    assert [order["symbol"] for order in report["orders"]] == ["600002"]


def test_legacy_exit_defaults_are_migrated_but_manual_edits_survive(panel):
    """2026-12-03 的结论要落到已存在的账本上，但不能覆盖手工改过的档案。"""
    agents.ensure_profiles()
    with connection() as conn:
        conn.execute("UPDATE paper_profiles SET stop_loss_pct=8, take_profit_pct=15, "
                     "trailing_stop_pct=0, max_holding_days=6 WHERE slot=1")
        conn.execute("UPDATE paper_profiles SET stop_loss_pct=7, take_profit_pct=0, "
                     "trailing_stop_pct=0, max_holding_days=0 WHERE slot=3")
    profiles = agents.ensure_profiles()
    assert profiles[1]["stop_loss_pct"] == 0.0        # 旧默认值 → 迁到新结论
    assert profiles[1]["take_profit_pct"] == 0.0
    assert profiles[1]["max_holding_days"] == 0
    assert profiles[3]["stop_loss_pct"] == 7.0        # 手工改过的保持不动


def test_profiles_are_distinct_and_feed_the_seed(panel):
    profiles = agents.ensure_profiles()
    assert len({item["style"] for item in profiles.values()}) == 3
    assert set(profiles) == {1, 3, 5}
    assert {item["max_weight_pct"] for item in profiles.values()} >= {12.0, 20.0, 30.0}
    assert profiles[1]["stop_loss_pct"] == 0.0
    assert profiles[1]["max_holding_days"] == 0
    # 2026-12-03 的退出结论：短线不设、中线 10% 止损、长线移动止损 15%、止盈一律关。
    assert profiles[3]["stop_loss_pct"] == 10.0
    assert profiles[5]["trailing_stop_pct"] == 15.0
    assert all(item["take_profit_pct"] == 0.0 for item in profiles.values())
    assert all(item["max_holding_days"] == 0 for item in profiles.values())
    assert profiles[1]["sector_cap_pct"] == 40.0
    active = agents.ensure_policies(panel[0])
    for slot, policy in active.items():
        assert policy["profile"]["style"] == profiles[slot]["style"]
        assert policy["spec"]["params"]["top_n"] == profiles[slot]["top_n"]
        assert policy["spec"]["limit_pct"] == profiles[slot]["limit_pct"]


def test_first_rebalance_is_staggered(panel, monkeypatch):
    agents.ensure_policies(panel[0])
    monkeypatch.setattr(books, "candidates", lambda *args: [])
    slot1 = agents.active_policy(1)   # offset 0 → 建账当天就是调仓日
    slot2 = {**slot1, "profile": {**slot1["profile"], "rebalance_offset": 1}}
    assert books.simulate(None, slot1, panel[0], panel)["note"] != "非调仓日，维持现仓"
    assert books.simulate(None, slot2, panel[0], panel)["note"] == "非调仓日，维持现仓"
    assert books.simulate(None, slot2, panel[2], panel)["note"] != "非调仓日，维持现仓"


def test_max_weight_caps_single_name(panel, monkeypatch):
    agents.ensure_policies(panel[0])
    monkeypatch.setattr(
        books, "candidates",
        lambda *args: [dict(symbol="600000", name="测试", close=10)],
    )
    policy = agents.active_policy(1)  # top_n 3 · 上限 95% · 单票 30%
    report = books.simulate(None, policy, panel[0], panel)
    assert report["orders"] and report["orders"][0]["target"] <= 30.0


def test_promote_creates_version_and_keeps_shadow(panel):
    agents.ensure_policies(panel[0])
    old = agents.active_policy(1)
    twin = agents.twin(1)
    new = agents.promote(
        1,
        spec={**old["spec"], "limit_pct": 80.0},
        name=old["name"],
        strategy_id=old["strategy_id"],
        parent_id=old["id"],
        rationale="test",
        evidence={"n": 1},
        day=panel[2].isoformat(),
    )
    assert new["version"] == twin["version"] + 1
    assert new["parent_id"] == old["id"]
    assert agents.active_policy(1)["id"] == new["id"]
    # 旧版本成为可回滚的影子；永久对照不动。
    assert [item["version"] for item in agents.replaced_shadows(1)] == [old["version"]]
    assert agents.twin(1)["id"] == twin["id"]


def test_permanent_twin_frozen_for_every_slot(panel):
    agents.ensure_policies(panel[0])
    for slot in agents.SLOTS:
        twin = agents.twin(slot)
        assert twin and twin["kind"] == "static_twin"
        assert "静态对照" in twin["name"]
        assert twin["spec"] == agents.active_policy(slot)["spec"]
    old = agents.active_policy(3)
    twin_spec = agents.twin(3)["spec"]
    agents.promote(
        3, spec={**old["spec"], "limit_pct": 80.0}, name=old["name"],
        strategy_id=old["strategy_id"], parent_id=old["id"], rationale="test",
        evidence={}, day=panel[2].isoformat(),
    )
    assert agents.twin(3)["spec"] == twin_spec
    assert twin_spec["limit_pct"] < 95.0   # 中线已有独立仓位上限
    kinds = sorted(item["kind"] for item in agents.shadows(3))
    assert kinds == ["policy", "static_twin"]


def test_gate_needs_both_windows_and_trade_count():
    incumbent = {"window_excess": [1.0, 1.0], "trades": 40, "max_drawdown": -5.0}
    weak = {"window_excess": [4.0, 2.9], "trades": 40, "max_drawdown": -5.0}
    strong = {"window_excess": [4.0, 3.5], "trades": 40, "max_drawdown": -6.0}
    thin = {"window_excess": [4.0, 3.5], "trades": 3, "max_drawdown": -6.0}
    assert adapt._gate(strong, incumbent)["passed"] is True
    assert adapt._gate(weak, incumbent)["passed"] is False       # 第二窗口只 +1.9pp
    assert adapt._gate(thin, incumbent)["passed"] is False       # 样本不足


def test_adapt_promotes_the_only_passing_candidate(panel, monkeypatch):
    agents.ensure_policies(panel[0])
    active = agents.active_policy(1)

    def fake_score(policy, day):
        better = float(policy["spec"].get("limit_pct", 95)) < 95
        excess = [6.0, 5.0] if better else [1.0, 1.0]
        return {
            "ok": True, "windows": [], "window_excess": excess,
            "worst_excess": min(excess), "trades": 40,
            "max_drawdown": -5.0, "periods": 10,
        }

    def fake_candidates(active, mandate):
        return [{
            "spec": {**active["spec"], "limit_pct": 80.0},
            "name": active["name"],
            "strategy_id": active["strategy_id"],
            "kind": "tune",
            "note": "仓位上限 80%",
        }]

    monkeypatch.setattr(adapt, "score", fake_score)
    monkeypatch.setattr(adapt, "_candidates", fake_candidates)

    result = adapt.adapt_slot(1, panel[10])
    assert result["decision"] == "tune"
    assert agents.active_policy(1)["version"] > active["version"]
    assert [item["version"] for item in agents.replaced_shadows(1)] == [active["version"]]
    assert agents.twin(1) is not None

    # 冷却期内不允许第二次改动。
    again = adapt.adapt_slot(1, panel[11])
    assert again["decision"] == "blocked"


def test_revert_when_active_lags_its_shadow(panel):
    agents.ensure_policies(panel[0])
    old = agents.active_policy(1)
    shadow = agents.promote(
        1,
        spec={**old["spec"], "limit_pct": 80.0},
        name=old["name"], strategy_id=old["strategy_id"], parent_id=old["id"],
        rationale="test", evidence={}, day=panel[14].isoformat(),
    )
    shadow = agents.replaced_shadows(1)[0]
    with connection() as conn:
        conn.execute(
            "UPDATE paper_policies SET effective_from = ? WHERE slot = 1",
            (panel[0].isoformat(),),
        )
    for index, day in enumerate(panel[1:16]):
        _report(1, day, 1_000_000.0)
        with connection() as conn:
            conn.execute(
                "INSERT INTO paper_trials(policy_id, day, report, created_at) VALUES(?, ?, ?, ?)",
                (shadow["id"], day.isoformat(),
                 json.dumps({"total": 1_000_000.0 * (1 + 0.01 * index), "fills": []}), "t"),
            )

    lagging = agents.active_policy(1)
    result = adapt.revert_check(1, panel[15])
    assert result and result["decision"] == "revert"
    active = agents.active_policy(1)
    assert active["version"] == lagging["version"] + 1
    assert active["spec"] == shadow["spec"]
    assert agents.replaced_shadows(1) == []
    assert agents.twin(1) is not None


def test_guard_derisks_on_drawdown(panel):
    agents.ensure_policies(panel[0])
    with connection() as conn:
        conn.execute(
            "UPDATE paper_policies SET effective_from = ? WHERE slot = 1",
            (panel[0].isoformat(),),
        )
    for index, day in enumerate(panel[1:8]):
        _report(1, day, 1_000_000.0 * (1 - 0.03 * index))
    result = adapt.guard(1, panel[8])
    assert result and result["decision"] == "derisk"
    assert agents.active_policy(1)["spec"]["limit_pct"] == 30.0
    # 已经降过仓的版本不会每天再生成一个新版本。
    assert adapt.guard(1, panel[9]) is None


def test_shadow_advances_once_per_close(panel, monkeypatch):
    agents.ensure_policies(panel[0])
    old = agents.active_policy(1)
    agents.promote(
        1, spec={**old["spec"], "limit_pct": 80.0}, name=old["name"],
        strategy_id=old["strategy_id"], parent_id=old["id"], rationale="test",
        evidence={}, day=panel[2].isoformat(),
    )
    monkeypatch.setattr(books, "candidates", lambda *args: [])
    assert adapt.tick_shadows(panel[3]) == []
    assert adapt.tick_shadows(panel[3]) == []
    with connection() as conn:
        total = conn.execute("SELECT COUNT(*) FROM paper_trials").fetchone()[0]
        twin_rows = conn.execute(
            "SELECT COUNT(*) FROM paper_trials WHERE policy_id = ?",
            (agents.twin(1)["id"],),
        ).fetchone()[0]
        replaced_rows = conn.execute(
            "SELECT COUNT(*) FROM paper_trials WHERE policy_id = ?",
            (agents.replaced_shadows(1)[0]["id"],),
        ).fetchone()[0]
    assert total == 4                 # 3 个永久对照 + 1 个被替换版本
    assert twin_rows == 1 and replaced_rows == 1


def test_new_policy_does_not_inherit_old_pending_orders(panel, monkeypatch):
    agents.ensure_policies(panel[0])
    old = agents.active_policy(1)
    agents.promote(
        1, spec={**old["spec"], "limit_pct": 80.0}, name=old["name"],
        strategy_id=old["strategy_id"], parent_id=old["id"], rationale="test",
        evidence={}, day=panel[2].isoformat(),
    )
    new = agents.active_policy(1)
    prev = {
        "day": panel[2].isoformat(), "next_day": panel[3].isoformat(),
        "policy_id": old["id"],
        "orders": [{"symbol": "600000", "name": "旧计划", "delta": 100}],
        "cash": 1_000_000.0, "total": 1_000_000.0, "positions": [], "fills": [],
        "rebalance": panel[2].isoformat(),
    }
    monkeypatch.setattr(books, "candidates", lambda *args: [])
    report = books.simulate(prev, new, panel[3], panel)
    assert report["switched"] is True
    assert report["fills"] == []


def test_cash_shortage_auto_tightens_position_cap(panel):
    agents.ensure_policies(panel[0])
    active = agents.active_policy(1)
    assert active["spec"]["limit_pct"] == 95.0
    for day in panel[1:4]:
        _report(1, day, 1_000_000.0, fills=[{"status": "可用现金不足"}])
    result = adapt.cash_shortage_fix(1, panel[4])
    assert result and result["decision"] == "tune"
    assert agents.active_policy(1)["spec"]["limit_pct"] == 90.0
    latest = agents.journal(1)[0]
    assert latest["trigger"] == "cash_shortage"
    assert latest["decision"] == "tune"


def test_health_tracks_missing_slots(panel):
    store.upsert_daily(
        [{"symbol": "600000", "trade_date": panel[0].isoformat(), "close": 10.0,
          "volume": 10000, "amount": 1e8}],
        "test",
    )
    for slot in agents.SLOTS:
        _report(slot, panel[0], 1_000_000.0)
    status = runtime.status()
    assert status["day"] == panel[0].isoformat()
    assert status["closed"] is True
    assert status["missing"] == []
    with connection() as conn:
        conn.execute("DELETE FROM paper_book_days WHERE slot = 3")
    status = runtime.status()
    assert status["missing"] == [3]
    assert status["can_catchup"] is True


def test_catch_up_runs_the_close_for_a_missing_slot(panel, monkeypatch):
    store.upsert_daily(
        [{"symbol": "600000", "trade_date": panel[0].isoformat(), "close": 10.0,
          "volume": 10000, "amount": 1e8}],
        "test",
    )
    for slot in (1, 5):
        _report(slot, panel[0], 1_000_000.0)
    calls: list[int] = []
    monkeypatch.setattr(
        books, "review_all",
        lambda: calls.append(1) or {"day": panel[0].isoformat(), "errors": []},
    )
    result = runtime.catch_up(attempts=1, delay=0)
    assert result["ok"] and calls == [1]


def test_compare_reports_paired_difference(panel):
    for index, day in enumerate(panel[:10]):
        _report(1, day, 1_000_000.0 * (1 + 0.001 * index))
        _report(3, day, 1_000_000.0)
    overview = compare.overview()
    pair = next(item for item in overview["pairs"] if {item["a"], item["b"]} == {1, 3})
    assert pair["n"] == 9          # 10 天 → 9 个日收益
    assert pair["mean_diff_pct"] > 0
    assert pair["designed"] is False


def test_nonselection_veto_and_frozen_zero_cap(panel, monkeypatch):
    policy = agents.ensure_policies(panel[0])[1]
    _closes(panel, 10)
    prev = _prior(panel, policy, [_position(entry_day=str(panel[0]))])
    prev['rebalance'] = None
    monkeypatch.setattr(books, 'candidates', lambda *args: [dict(symbol='600001', name='新股', close=10)])
    veto = dict(allow_add=False, cap_pct=80)
    r = books.simulate(prev, policy, panel[1], panel, veto)
    assert {o['symbol']:o['delta'] for o in r['orders']} == {'600000':0, '600001':0}
    assert '保留旧仓' in r['orders'][0]['reason']
    unavailable = books.simulate(prev, policy, panel[1], panel, dict(allow_add=False, cap_pct=None))
    assert not any(o['delta'] for o in unavailable['orders'])
    zero = dict(allow_add=False, cap_pct=0)
    r = books.simulate(prev, policy, panel[1], panel, zero)
    assert r['orders'][0]['target'] == 0 and r['orders'][0]['delta'] == -100
    r.update(day=str(panel[1]), next_day=str(panel[2]))
    store.upsert_daily([dict(symbol='600000', trade_date=panel[2], close=10, volume=0)], 'test')
    blocked = books.simulate(r, policy, panel[2], panel, zero)
    fill = blocked['fills'][0]
    assert fill['status'] == '缺行情或停牌' and fill['target'] == 0 and fill['actual_pct'] > 0
    assert blocked['orders'][0]['delta'] == -100 and blocked['positions'][0]['shares'] == 100


def test_auto_split_replay_and_sale(panel, monkeypatch):
    policy = agents.ensure_policies(panel[0])[1]
    monkeypatch.setattr(books, 'candidates', lambda *args: [])
    for d,price,factor in zip(panel,[10,5,5],[1,2,2]):
        store.upsert_daily([dict(symbol='600000',trade_date=d,close=price,volume=10000,adj_factor=factor)],'test')
    prev = _prior(panel, policy, [_position(entry_day=str(panel[0]))]); prev['cash'] -= 1000
    zero = dict(allow_add=False, cap_pct=0)
    r = books.simulate(prev,policy,panel[1],panel,zero)
    assert r == books.simulate(prev,policy,panel[1],panel,zero)
    assert not r['fills'] and r['total']==prev['total'] and r['daily']==0
    assert r['positions'][0]['shares']==200 and r['positions'][0]['avg_cost']==5
    r.update(day=str(panel[1]),next_day=str(panel[2]))
    sold=books.simulate(r,policy,panel[2],panel,zero)
    assert not sold['positions'] and sold['cash']==pytest.approx(prev['total']-sold['fills'][0]['fee'])


def test_dated_market_cap_independent_from_research_veto(panel, monkeypatch):
    from app.backtest import budget
    day = panel[0]
    missing = books.risk_snapshot(day)
    assert missing['version'] == 'market_v5_2d'
    assert not missing['allow_add'] and missing['cap_pct'] is None
    monkeypatch.setattr(budget, 'historical', lambda c, ds: {d:dict(as_of=str(d), state='open', cap_pct=100) for d in ds})
    with connection() as c:
        for d,status in [(day,'closed'), (panel[1],'open')]:
            c.execute("INSERT INTO gate_states(as_of,status,score,allowed_json,position_cap_pct,reasons_json,created_at,expires_at) VALUES(?,?,0,'[]',0,'[]',?,?)", (str(d),status,str(d),str(d)))
        c.execute("INSERT INTO gate_states(as_of,status,score,allowed_json,position_cap_pct,reasons_json,created_at,expires_at) VALUES(?,?,0,?,0,'[]',?,?)",
                  (str(panel[2]), 'selective', '[{"kind":"industry","key":"银行"}]', str(panel[2]), str(panel[2])))
    frozen=books.risk_snapshot(day)
    assert frozen['gate_status']=='closed' and not frozen['allow_add'] and frozen['cap_pct']==100
    assert books.risk_snapshot(panel[1])['allow_add']
    assert books.risk_snapshot(panel[2])['gate_industries'] == ['银行']


def test_manual_buy_is_blocked_by_closed_gate(monkeypatch):
    from contextlib import contextmanager

    from app.backtest import budget
    from app.data import store as data_store
    from app.overall import store as gate_store
    from app.paper import service as paper_service

    day = date(2026, 9, 30)

    class FakeConn:
        def execute(self, *args):
            return self

        def fetchone(self):
            return (day,)

    @contextmanager
    def fake_session(read_only=True):
        yield FakeConn()

    monkeypatch.setattr(data_store, "session", fake_session)
    monkeypatch.setattr(data_store, "get_symbol", lambda symbol: {"symbol": symbol, "industry": "银行"})
    monkeypatch.setattr(budget, "historical", lambda conn, days: {
        item: {"state": "open", "cap_pct": 100} for item in days
    })
    monkeypatch.setattr(gate_store, "latest_gate", lambda: {
        "as_of": day.isoformat(), "status": "closed", "allowed": [],
    })

    with pytest.raises(paper_service.PaperError) as exc:
        paper_service._buy_budget(day, "600000")
    assert "闸门" in str(exc.value)


def test_confirmed_budget_only_sizes_auto_book_on_rebalance(panel, monkeypatch):
    policy = agents.ensure_policies(panel[0])[1]
    monkeypatch.setattr(books, 'candidates', lambda *args: [])
    prev = _prior(panel, policy, [_position(entry_day=str(panel[0]))])
    prev['cash'] -= 1000
    zero = dict(version="market_v5_2d", allow_add=False, cap_pct=0)
    hold = books.simulate(prev, policy, panel[1], panel, zero)
    assert hold['risk']['applied'] is False
    assert not any(o['delta'] for o in hold['orders'])
    cut = books.simulate(prev, policy, panel[3], panel, zero)
    assert cut['risk']['applied'] is True
    assert cut['orders'][0]['delta'] == -100
