"""退出规则：收盘判定、次日成交，回测与模拟盘共用同一份判定。

这几条用例钉住的是**顺序**而不是收益：今天收盘看到的信号只能明天卖（T+1），
调仓日全部卖出时不重复计数，默认全关时结果与基线逐字节相同。
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.backtest import budget, engine
from app.backtest.spec import BacktestError, Spec
from app.screener import query as screen_query
from app import exits


# ------------------------------------------------------------------ 规则本身
def test_preregistered_mid_stop_is_a_preset_not_the_default():
    assert exits.PREREGISTERED_MID_STOP_LOSS_PCT == 10.0
    assert exits.recommended("mid") == exits.parse({"stop_loss_pct": 10})
    assert not exits.parse({}).active


def test_zero_means_off_and_an_empty_rule_never_fires():
    rule = exits.parse({})
    assert not rule.active
    assert rule.check(entry=10, price=5, peak=20, held_days=99) is None


def test_priority_is_stop_then_take_then_trail_then_time():
    both = exits.parse({"stop_loss_pct": 5, "take_profit_pct": 10})
    assert both.check(entry=10, price=9.0).code == "stop"
    assert both.check(entry=10, price=11.0).code == "take"
    trail = exits.parse({"trailing_stop_pct": 5, "max_holding_days": 3})
    assert trail.check(entry=10, price=11.0, peak=12.0, held_days=2).code == "trail"
    assert trail.check(entry=10, price=11.0, peak=11.5, held_days=3).code == "time"


@pytest.mark.parametrize(
    "payload",
    [
        {"stop_loss": 8},                    # 拼错的键必须报错，不能静默忽略
        {"stop_loss_pct": -1},
        {"take_profit_pct": 500},
        {"max_holding_days": 2.5},
        {"trailing_stop_pct": 80},
    ],
)
def test_invalid_parameters_are_rejected(payload):
    with pytest.raises(exits.ExitError):
        exits.parse(payload)


def test_spec_accepts_and_echoes_the_rule():
    spec = Spec(
        query=screen_query.ScreenQuery.from_dict({"filters": []}),
        start=date(2026, 1, 5), end=date(2026, 2, 5),
        exits=exits.parse({"stop_loss_pct": 8, "max_holding_days": 6}),
    )
    assert spec.to_dict()["exits"]["stop_loss_pct"] == 8.0
    assert spec.to_dict()["exits"]["max_holding_days"] == 6
    with pytest.raises(BacktestError):
        from app.backtest.spec import from_dict
        from_dict({"start": "2026-01-05", "end": "2026-02-05", "exits": {"nope": 1}})


# ------------------------------------------------------------------ 引擎执行
DAYS = [date(2026, 1, 5) + timedelta(days=index) for index in range(8)]


def _spec(rule: exits.Rule) -> Spec:
    return Spec(
        query=screen_query.ScreenQuery.from_dict({"filters": []}),
        start=DAYS[0], end=DAYS[-1], rebalance=5, top_n=1,
        initial_cash=100_000.0, slippage_bps=0.0, fill="open", exits=rule,
    )


def _picks(day: date, symbol: str = "600001") -> dict[date, list[dict]]:
    return {day: [{"symbol": symbol, "ts_code": f"{symbol}.SH", "name": symbol, "close": 10.0}]}


def _bars(prices: list[float], symbol: str = "600001"):
    return {symbol: {day: {"open": price, "close": price, "adj": 1.0}
                     for day, price in zip(DAYS, prices)}}


def _run(prices: list[float], rule: exits.Rule):
    picks = _picks(DAYS[0])
    bars = _bars(prices)
    return engine.simulate(_spec(rule), DAYS, picks, bars, {}, {}, [],
                           budget.fixed(picks, 100))


def test_stop_is_judged_on_the_close_and_filled_the_next_open():
    # 建仓日 days[1] 开盘 10；days[2] 收盘 9（-10%）触发 8% 止损 → days[3] 开盘卖出
    result = _run([10.0, 10.0, 9.0, 9.0, 9.0, 9.0, 9.0, 9.0],
                  exits.parse({"stop_loss_pct": 8}))
    sells = [item for item in result["trades"] if item["side"] == "sell"]
    assert len(sells) == 1
    assert sells[0]["date"] == DAYS[3].isoformat()
    assert sells[0]["reason"] == "stop"
    assert sells[0]["exit_reason"].startswith("止损")
    assert result["metrics"]["exits"]["stop"] == 1


def test_the_trigger_day_itself_is_never_the_fill_day():
    result = _run([10.0, 10.0, 9.0, 9.0, 9.0, 9.0, 9.0, 9.0],
                  exits.parse({"stop_loss_pct": 8}))
    sell = [item for item in result["trades"] if item["side"] == "sell"][0]
    assert sell["date"] != DAYS[2].isoformat()          # 收盘判定，不能当天成交
    assert result["nav"][2]["invested_ratio"] > 0.9     # 触发日仍然持有


def test_take_profit_fires_on_the_way_up():
    result = _run([10.0, 10.0, 11.0, 11.0, 11.0, 11.0, 11.0, 11.0],
                  exits.parse({"take_profit_pct": 10}))
    sell = [item for item in result["trades"] if item["side"] == "sell"][0]
    assert sell["date"] == DAYS[3].isoformat() and sell["reason"] == "take"


def test_time_exit_counts_the_entry_day_as_one():
    result = _run([10.0] * 8, exits.parse({"max_holding_days": 3}))
    sell = [item for item in result["trades"] if item["side"] == "sell"][0]
    assert sell["date"] == DAYS[4].isoformat() and sell["reason"] == "time"
    assert "3 日到期" in sell["exit_reason"]


def test_trailing_stop_uses_the_peak_since_entry():
    # 建仓 10 → 12（峰值）→ 11.2（回撤 6.7%）触发 5% 移动止损
    result = _run([10.0, 10.0, 12.0, 11.2, 11.2, 11.2, 11.2, 11.2],
                  exits.parse({"trailing_stop_pct": 5}))
    sell = [item for item in result["trades"] if item["side"] == "sell"][0]
    assert sell["date"] == DAYS[4].isoformat() and sell["reason"] == "trail"


def test_no_rule_leaves_the_baseline_untouched():
    baseline = _run([10.0] * 8, exits.EMPTY)
    assert baseline["metrics"]["exits"] == {"stop": 0, "take": 0, "trail": 0, "time": 0}
    assert baseline["metrics"]["exit_rule"] == exits.EMPTY.to_dict()
    # 没有规则时，唯一的「出场」就是期末仍持有。
    assert all(item["exit_reason"] == "期末未平仓" for row in baseline["periods"]
               for item in row["holdings"])


def test_rebalance_sale_is_labelled_and_not_double_counted():
    days = [date(2026, 1, 5) + timedelta(days=index) for index in range(12)]
    picks = _picks(days[0]) | _picks(days[5])
    bars = {"600001": {day: {"open": 10.0, "close": 10.0, "adj": 1.0} for day in days}}
    spec = Spec(query=screen_query.ScreenQuery.from_dict({"filters": []}),
                start=days[0], end=days[-1], rebalance=5, top_n=1,
                initial_cash=100_000.0, slippage_bps=0.0, fill="open", exits=exits.EMPTY)
    result = engine.simulate(spec, days, picks, bars, {}, {}, [], budget.fixed(picks, 100))
    sells = [item for item in result["trades"] if item["side"] == "sell"]
    assert sells[0]["date"] == days[6].isoformat()
    assert sells[0]["reason"] == "rebalance"
    assert result["metrics"]["exits"] == {"stop": 0, "take": 0, "trail": 0, "time": 0}
    assert result["periods"][0]["holdings"][0]["exit_reason"] == "调仓"


def test_holdings_carry_the_excursion_that_decides_the_rule():
    result = _run([10.0, 10.0, 8.0, 8.0, 8.0, 8.0, 8.0, 8.0],
                  exits.parse({"stop_loss_pct": 8}))
    holding = result["periods"][0]["holdings"][0]
    assert holding["mae_pct"] <= -19.9      # 从 10 跌到 8
    assert holding["mfe_pct"] == 0.0        # 建仓后没涨过
    assert holding["exit_reason"].startswith("止损")
