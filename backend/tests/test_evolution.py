"""Paper observations → cards → proposals (P0/P1/P2)."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from app.agents import experience
from app.config import settings
from app.data import store
from app.db import connection, init_db
from app.evolution import observe, proposals
from app.paper import adapt, agents, books, outcomes


@pytest.fixture()
def panel(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "app.db"))
    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "market.duckdb"))
    init_db()
    store.init_schema()
    days = [date(2026, 9, 1) + timedelta(days=index) for index in range(45)]
    store.upsert_calendar([(day, True) for day in days], "test")
    # 建账要求策略库里有短 / 中 / 长线各一条可用策略（模板已不再参与建账），
    # 且 paper_books.strategy_id 唯一，所以短线与中线各给两条。
    with connection() as conn:
        conn.executemany(
            "INSERT INTO strategies(id, name, query_json, params_json, source, horizon, "
            "status, created_at, invalidation) VALUES(?, ?, ?, '{}', 'test', ?, 'candidate', ?, ?)",
            [
                (key, key, json.dumps({"filters": []}), horizon, days[0].isoformat(), "测试用失效条件")
                for key, horizon in (
                    ("test-short-1", "short"),
                    ("test-short-2", "short"),
                    ("test-mid-1", "mid"),
                    ("test-mid-2", "mid"),
                    ("test-long-1", "long"),
                )
            ],
        )
    agents.ensure_policies(days[0])
    return days


def _report(slot: int, day: date, codes: list[dict], policy_id: int = 1,
            fills: list[dict] | None = None, total: float = 1_000_000.0) -> int:
    report = {
        "total": total, "fills": fills or [], "orders": [], "positions": [],
        "cash": total, "pnl": 0.0, "policy_id": policy_id,
        "attribution": {"codes": codes, "context": {"slot": slot}},
    }
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO paper_book_days(slot, day, title, lesson, report, policy_id) "
            "VALUES(?, ?, 'test', 'test', ?, ?)",
            (slot, day.isoformat(), json.dumps(report, ensure_ascii=False), policy_id),
        )
        return int(cursor.lastrowid)


def test_attribution_emits_typed_codes(panel):
    report = {
        "total": 1_000_000.0,
        "fills": [
            {"status": "可用现金不足", "delta": 100, "fee": 0},
            {"status": "已成交", "delta": -100, "fee": 1000,
             "reason": "止损 -8.2%", "price": 9.18},
        ],
        "selection": {"candidates": 9, "selected": 3, "sector_blocked": 2,
                      "eligible_pct": 40.0},
    }
    prev = {"day": panel[0].isoformat(), "total": 1_000_000.0}
    bench = {panel[0]: 100.0, panel[1]: 101.0}
    attr = books._attribution(
        prev, report, panel[0], panel[1], bench,
        slot=1, policy={"id": 3, "version": 2, "horizon": "short",
                        "profile": {"style": "突破动量"}},
    )
    codes = {item["code"] for item in attr["codes"]}
    assert "execution.cash_shortage" in codes
    assert "exit.stop_hit" in codes
    assert "exposure.sector_blocked" in codes
    assert "cost.fee_drag" in codes
    assert attr["context"]["policy_version"] == 2


def test_exit_outcomes_backfill_forward_returns(panel):
    close = 10.0
    store.upsert_daily(
        [{"symbol": "600000", "trade_date": panel[index].isoformat(),
          "close": close if index < 5 else 11.0, "volume": 10000, "amount": 1e8}
         for index in range(8)],
        "test",
    )
    _report(
        1, panel[0],
        codes=[{"code": "exit.stop_hit", "count": 1}],
        fills=[{"symbol": "600000", "status": "已成交", "delta": -100,
                "price": 10.0, "fee": 5.0, "reason": "止损 -8.2%"}],
    )
    assert outcomes.backfill() == 1
    with connection() as conn:
        row = conn.execute("SELECT * FROM paper_exit_outcomes").fetchone()
    assert row["fwd5_pct"] == pytest.approx(10.0)
    assert row["fwd10_pct"] is None  # 数据还没到 T+10


def test_cards_require_independence(panel):
    code = [{"code": "execution.cash_shortage", "count": 1}]
    for day in panel[1:4]:
        _report(1, day, code)
    assert observe.sync()["cards"] == 0  # 同一本账、同一周，不算独立证据

    for slot in (2, 3):
        _report(slot, panel[3], code)
    result = observe.sync()
    assert result["cards"] >= 1
    cards = observe.cards()
    assert cards and cards[0]["status"] == "candidate"
    assert cards[0]["scope"] == "execution"
    # 卡片只是候选：不会进入 active 召回。
    assert experience.list_experiences(source="paper", status="active") == []


def test_proposal_only_targets_paper_param(panel):
    code = [{"code": "execution.cash_shortage", "count": 1}]
    for slot in (1, 2, 3):
        _report(slot, panel[3], code)
    observe.sync()
    result = proposals.propose()
    assert result["created"] == 1
    proposal = proposals.list_proposals()[0]
    assert proposal["target"] == "paper_param"
    assert proposal["target_key"] == "limit_pct"
    assert proposal["status"] == "candidate"

    slot = proposal["slot"]
    pending = proposals.pending_paper_params(slot)
    assert pending and pending[0]["limit_pct"] < agents.profile(slot)["limit_pct"]


def test_adapt_candidates_include_evolution_param(panel):
    code = [{"code": "execution.cash_shortage", "count": 1}]
    for slot in (1, 2, 3):
        _report(slot, panel[3], code)
    observe.sync()
    proposals.propose()
    slot = proposals.list_proposals()[0]["slot"]
    active = agents.active_policy(slot)
    candidates = adapt._candidates(active, agents.ensure_mandates()[slot])
    assert any(item["kind"] == "evolve" and item.get("proposal_id") for item in candidates)


def test_promoted_proposal_rolls_back_with_its_policy(panel):
    code = [{"code": "execution.cash_shortage", "count": 1}]
    for slot in (1, 2, 3):
        _report(slot, panel[4], code)
    observe.sync()
    proposals.propose()
    proposal = proposals.list_proposals()[0]
    active = agents.active_policy(proposal["slot"])
    new_policy = agents.promote(
        proposal["slot"], spec={**active["spec"], "limit_pct": 90.0},
        name=active["name"], strategy_id=active["strategy_id"],
        parent_id=active["id"], rationale="test", evidence={}, day=panel[5].isoformat(),
    )
    proposals.mark_promoted(proposal["id"], new_policy["id"], panel[5].isoformat())
    assert proposals.list_proposals()[0]["status"] == "promoted"
    # 人为把版本退役，次日同步应把它标成 rolled_back。
    with connection() as conn:
        conn.execute("UPDATE paper_policies SET status = 'retired' WHERE id = ?", (new_policy["id"],))
    proposals.sync_status()
    assert proposals.list_proposals()[0]["status"] == "rolled_back"
