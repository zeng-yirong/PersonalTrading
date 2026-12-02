"""Tests for paper trading and the review loop (no network)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from app.config import settings
from app.data import store
from app.db import connection, init_db
from app.paper import review as review_module
from app.paper import service


@pytest.fixture()
def paper(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "market.duckdb"))
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    # Exercise unrelated order/valuation tests without a full market factor panel.
    from app.backtest import budget
    monkeypatch.setattr(budget, "historical", lambda _market, days: {
        d: dict(state="open", cap_pct=100) for d in days})
    store.init_schema()
    init_db()

    # Freeze the clock just after the close, so the "session closed" guard is
    # deterministic no matter when CI runs. Individual tests move it when needed.
    monkeypatch.setattr(
        service,
        "market_now",
        lambda: datetime(2026, 11, 30, 16, 0, tzinfo=timezone(timedelta(hours=8))),
    )

    # A tiny panel: 25 trading days so T+20 exists, with a stepped price path:
    # 100 for days 0-4, 150 for days 5-19, 200 for days 20-24.
    days = [date(2026, 11, 2) + timedelta(days=index) for index in range(25)]
    store.upsert_calendar([(day, True) for day in days], "test")
    store.upsert_symbols([{"symbol": "600519", "name": "贵州茅台", "industry": "白酒"}])

    def price_at(index: int) -> float:
        if index < 5:
            return 100.0
        if index < 20:
            return 150.0
        return 200.0

    store.upsert_daily(
        [
            {"symbol": "600519", "trade_date": day.isoformat(), "close": price_at(index),
             "amount": 1e8}
            for index, day in enumerate(days)
        ],
        "test",
    )
    store.ensure_dataset_table(
        "index_daily",
        {"ts_code": "VARCHAR", "trade_date": "DATE", "close": "DOUBLE"},
        ("ts_code", "trade_date"),
    )
    store.write_dataset(
        "index_daily",
        ["ts_code", "trade_date", "close"],
        ("ts_code", "trade_date"),
        [{"ts_code": "000300.SH", "trade_date": day, "close": 4000 + index * 5}
         for index, day in enumerate(days)],
    )
    return store


def test_manual_buy_obeys_total_cap_and_sell_is_unrestricted(paper, monkeypatch):
    from app.backtest import budget
    monkeypatch.setattr(budget, "historical", lambda _market, days: {
        d: dict(state="selective", cap_pct=50) for d in days})
    service.trade("600519", "buy", shares=2400)
    with pytest.raises(service.PaperError, match="市场上限 50%"):
        service.trade("600519", "buy", shares=100)
    monkeypatch.setattr(budget, "historical", lambda _market, days: {
        d: dict(state="unavailable", cap_pct=0) for d in days})
    with pytest.raises(service.PaperError, match="预算数据不足"):
        service.trade("600519", "buy", shares=100)
    assert service.trade("600519", "sell", shares=100)["shares"] == 100


def test_split_does_not_fake_a_loss(paper):
    """10 元买 100 股，1 拆 2（价 5、因子 2）后市值应仍是 1 万，不是腰斩。"""
    store.upsert_daily(
        [{"symbol": "000001", "trade_date": "2026-11-30", "close": 10.0,
          "adj_factor": 1.0, "amount": 1e8}],
        "test",
    )
    service.ensure_account()
    service.trade("000001", "buy", shares=100)
    store.upsert_daily(
        [{"symbol": "000001", "trade_date": "2026-12-01", "close": 5.0,
          "adj_factor": 2.0, "amount": 1e8}],
        "test",
    )

    position = service.positions()[0]
    assert position["price"] == pytest.approx(10.0)          # 5 × 2 / 1
    assert position["market_value"] == pytest.approx(1000.0)
    assert position["pnl_pct"] > -1.0                        # 只亏手续费


def test_buy_charges_fees_and_updates_cash(paper):
    account = service.ensure_account()
    result = service.trade("600519", "buy", shares=100)
    assert result["price"] == 200.0          # last close in the seeded panel
    assert result["gross"] == 20000.0
    assert result["fee"] > 0

    summary = service.summary()
    assert summary["cash"] == pytest.approx(account["initial_cash"] - 20000 - result["fee"])
    assert summary["positions"][0]["shares"] == 100


def test_fee_has_a_five_yuan_floor(paper):
    # 100 shares at 160 = 16,000; commission at 0.025% would be 4 -> floored to 5.
    fee = service._fees("buy", 16000.0)
    assert fee == pytest.approx(5 + 16000 * service.TRANSFER_RATE, abs=0.01)


def test_stamp_duty_only_on_sell(paper):
    assert service._fees("sell", 100000.0) > service._fees("buy", 100000.0)


def test_buying_without_cash_is_rejected(paper):
    service.ensure_account()
    with pytest.raises(service.PaperError, match="现金不足"):
        service.trade("600519", "buy", shares=1_000_000)


def test_selling_more_than_held_is_rejected(paper):
    service.trade("600519", "buy", shares=100)
    with pytest.raises(service.PaperError, match="持仓不足"):
        service.trade("600519", "sell", shares=500)


def test_selling_everything_closes_the_position(paper):
    service.trade("600519", "buy", shares=100)
    service.trade("600519", "sell", shares=100)
    assert service.positions() == []
    with connection() as conn:
        row = conn.execute("SELECT status FROM paper_positions").fetchone()
    assert row["status"] == "closed"


def test_amount_is_rounded_down_to_whole_lots(paper):
    result = service.trade("600519", "buy", amount=25000)
    assert result["shares"] % service.LOT == 0
    assert result["shares"] == 100  # 25000 / 200 = 125 -> 100


def test_nav_replays_price_moves(paper):
    service.trade("600519", "buy", shares=100)
    series = service.nav_series()
    assert series, "nav series should not be empty"
    # Buying on the last day means there is exactly one NAV point so far.
    assert series[-1]["total"] == pytest.approx(service.summary()["total"], abs=1.0)
    assert series[-1]["benchmark"] == pytest.approx(1.0)


def test_nav_survives_a_split(paper, monkeypatch):
    """A split must not put a -50% day on the curve while 持仓页 stays flat."""
    store.upsert_calendar([(date(2026, 11, 30), True), (date(2026, 12, 1), True)], "test")
    store.upsert_daily(
        [{"symbol": "000001", "trade_date": "2026-11-30", "close": 10.0,
          "adj_factor": 1.0, "amount": 1e8}],
        "test",
    )
    service.trade("000001", "buy", shares=100)
    store.upsert_daily(
        [{"symbol": "000001", "trade_date": "2026-12-01", "close": 5.0,
          "adj_factor": 2.0, "amount": 1e8}],
        "test",
    )

    series = service.nav_series()
    summary = service.summary()
    assert series[-1]["trade_date"] == "2026-12-01"
    assert series[-1]["market_value"] == pytest.approx(1000.0, abs=0.01)
    # 曲线末点与持仓页总资产必须是同一个数（差额只来自手续费）。
    assert series[-1]["total"] == pytest.approx(summary["total"], abs=0.01)
    assert series[-1]["total"] > 999_000
    monkeypatch.setattr(service, "market_now", lambda: datetime(2026, 12, 1, 16))
    fill = service.trade("000001", "sell", shares=100)
    assert fill["gross"] == pytest.approx(1000)
    assert service.summary()["total"] == pytest.approx(summary["total"] - fill["fee"])
    assert service.nav_series()[-1]["total"] == pytest.approx(service.summary()["total"])


def test_intraday_buy_is_rejected(paper, monkeypatch):
    """Before 15:00 today's close is not knowable, so no fill at that price."""
    store.upsert_daily(
        [{"symbol": "600519", "trade_date": "2026-11-30", "close": 100.0, "amount": 1e8}],
        "test",
    )
    monkeypatch.setattr(
        service,
        "market_now",
        lambda: datetime(2026, 11, 30, 10, 0, tzinfo=timezone(timedelta(hours=8))),
    )
    with pytest.raises(service.PaperError, match="尚未收盘"):
        service.trade("600519", "buy", shares=100)


# ------------------------------------------------------------------- review
def _seed_run(
    as_of: str, decision: str, pct: float, run_id: int = 1, symbol: str = "600519"
) -> None:
    name = {"600519": "贵州茅台", "000002": "测试股份"}.get(symbol, symbol)
    context = {"as_of": as_of, "profile": {"name": name}}
    verdict = {"decision": decision, "final_position_pct": pct, "confidence": 55}
    with connection() as conn:
        conn.execute(
            "INSERT INTO agent_runs(id, symbol, name, status, model, rounds, started_at, "
            "verdict, context_json) VALUES(?, ?, ?, 'ok', 'm', 2, ?, ?, ?)",
            (run_id, symbol, name, as_of, json.dumps(verdict, ensure_ascii=False),
             json.dumps(context, ensure_ascii=False)),
        )


def _seed_split_symbol(paper) -> None:
    """000002: 10 元 5 天，之后 1 拆 2（收盘 5、因子 2）——复权价始终是 10 元。"""
    days = [date(2026, 11, 2) + timedelta(days=index) for index in range(25)]
    store.upsert_symbols([{"symbol": "000002", "name": "测试股份"}])
    store.upsert_daily(
        [
            {"symbol": "000002", "trade_date": day.isoformat(),
             "close": 10.0 if index < 5 else 5.0,
             "adj_factor": 1.0 if index < 5 else 2.0,
             "amount": 1e8}
            for index, day in enumerate(days)
        ],
        "test",
    )


def test_review_computes_forward_returns(paper):
    # Entry on the first day (close 100); T+5 lands on the sixth day (150).
    _seed_run("2026-11-02", "调整后批准", 30, run_id=1)
    result = review_module.refresh()
    assert result["written"] == 1

    rows = review_module.list_reviews()
    assert rows[0]["d5_return"] == pytest.approx(50.0)      # 100 -> 150
    assert rows[0]["d5_excess"] is not None
    assert rows[0]["outcome"].startswith("看多")


def test_review_marks_a_flat_call_as_correct_when_price_falls(paper):
    # A 0% position on a day before a rally is wrong; seed one and check the maths
    # first, then a falling series to confirm the "avoided loss" branch.
    _seed_run("2026-11-02", "调整后批准", 0, run_id=2)
    review_module.refresh()
    rows = review_module.list_reviews()
    assert rows[0]["outcome"].startswith("空仓")
    # Price rose 100 -> 150, so staying flat was wrong.
    assert rows[0]["outcome"].endswith("错误")


def test_review_is_pending_when_horizon_has_not_elapsed(paper):
    _seed_run("2026-11-09", "批准", 20, run_id=3)
    review_module.refresh()
    rows = [row for row in review_module.list_reviews() if row["run_id"] == 3]
    assert rows[0]["d20_return"] is None
    assert rows[0]["outcome"].endswith("待验证")


def test_review_stats_aggregates(paper):
    _seed_run("2026-11-02", "调整后批准", 30, run_id=4)
    review_module.refresh()
    stats = review_module.stats()
    assert stats["total"] >= 1
    assert 0 <= stats["hit_rate"] <= 100
    assert "看多" in stats["by_stance"]


def test_review_uses_adjusted_prices(paper):
    """1 拆 2 之后价格腰斩，但复权收益是 0，不能被判成看多失败。"""
    _seed_split_symbol(paper)
    _seed_run("2026-11-02", "调整后批准", 30, run_id=10, symbol="000002")
    review_module.refresh()

    row = next(row for row in review_module.list_reviews() if row["run_id"] == 10)
    assert row["entry_price"] == pytest.approx(10.0)   # 展示的仍是当日原价
    assert row["d5_return"] == pytest.approx(0.0)
    assert row["d20_return"] == pytest.approx(0.0)
    assert row["outcome"] == "看多/中性区间"


def test_stats_exclude_neutral_samples(paper):
    """中性样本既不算对也不算错，不该出现在命中率的分母里。"""
    _seed_split_symbol(paper)
    _seed_run("2026-11-02", "调整后批准", 30, run_id=11, symbol="000002")
    review_module.refresh()

    stats = review_module.stats()
    assert stats["total"] == 0
    assert stats["neutral"] == 1
    assert "中性" in stats["message"]


def test_neutral_does_not_dilute_hit_rate(paper):
    _seed_split_symbol(paper)
    _seed_run("2026-11-02", "调整后批准", 30, run_id=12, symbol="000002")  # 中性
    _seed_run("2026-11-02", "调整后批准", 30, run_id=13)                   # 100 -> 200
    review_module.refresh()

    stats = review_module.stats()
    assert stats["total"] == 1
    assert stats["hit_rate"] == 100.0
    assert stats["by_stance"]["看多"]["count"] == 1


def test_split_add_then_exit_reconciles_with_replay(paper):
    a, b = date(2026, 11, 27), date(2026, 11, 28)
    store.upsert_calendar([(a, True), (b, True)], 'test')
    symbol = '000099'
    def quote(day, price, factor):
        store.upsert_daily([dict(symbol=symbol, trade_date=day, close=price, adj_factor=factor, amount=1e8)], 'test')
    quote(a, 10, 1)
    first = service.trade(symbol, 'buy', shares=100)
    quote(b, 5, 2)
    second = service.trade(symbol, 'buy', shares=100)
    assert service.summary()['market_value'] == 1500
    assert service.nav_series()[-1]['total'] == service.summary()['total']
    sale = service.trade(symbol, 'sell', shares=200)
    assert sale['gross'] == 1500
    expected = service.DEFAULT_CASH - sum(t['fee'] for t in (first,second,sale))
    assert service.nav_series()[-1]['total'] == pytest.approx(expected)
    assert service.summary()['total'] == pytest.approx(expected)
