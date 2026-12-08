"""Tests for the backtest: spec validation, as-of features, fills and the run loop.

The engine tests build their own dictionaries, so they say exactly what the rules
are (next-open fill, limit-up skip, limit-down deferral, fees) without a database.
The panel fixture is only used where the SQL matters.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.backtest import engine, features, service
from app.backtest.spec import BacktestError, Spec
from app.config import settings
from app.data import store
from app.db import init_db
from app.screener import query as screen_query


# ------------------------------------------------------------------- fixtures
def _spec(**overrides) -> Spec:
    query = screen_query.ScreenQuery.from_dict(
        overrides.pop("query", {"filters": [{"field": "pe_ttm", "op": "<=", "value": 100}]})
    )
    return Spec(
        query=query,
        start=date(2026, 1, 5),
        end=date(2026, 2, 5),
        rebalance=overrides.pop("rebalance", 5),
        top_n=overrides.pop("top_n", 1),
        initial_cash=overrides.pop("initial_cash", 100_000.0),
        slippage_bps=overrides.pop("slippage_bps", 0.0),
        fill=overrides.pop("fill", "open"),
    )


def _bars(price_map: dict[str, list[float]], days: list[date], adj: float = 1.0):
    output: dict[str, dict[date, dict[str, float]]] = {}
    for symbol, prices in price_map.items():
        output[symbol] = {
            day: {"open": price, "close": price, "adj": adj}
            for day, price in zip(days, prices)
        }
    return output


def _oc_bars(symbol: str, opens: list[float], closes: list[float],
             days: list[date], adj: float = 1.0):
    """Bars whose open and close differ, so the fill's price field is observable."""
    return {
        symbol: {
            day: {"open": open_, "close": close, "adj": adj}
            for day, open_, close in zip(days, opens, closes)
        }
    }


def _picks(day: date, symbol: str) -> dict[date, list[dict]]:
    return {
        day: [
            {
                "symbol": symbol,
                "ts_code": f"{symbol}.SH",
                "name": symbol,
                "close": 10.0,
            }
        ]
    }


def test_rebalance_uses_signal_close_budget_not_fill_day():
    """Budget is known at signal close and applied on the next day's fill.

    If the engine mistakenly read the fill day's budget, a cap that changes from
    0% at signal close to 100% on the fill day would leak same-day information.
    """
    from app.backtest import budget

    days = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)]
    picks = _picks(days[0], "600001")
    bars = _bars({"600001": [10.0, 10.0, 10.0]}, days)
    budgets = budget.fixed(picks, 100)
    budgets[days[0]]["cap_pct"] = 0
    budgets[days[1]] = {"as_of": days[1].isoformat(), "version": "test",
                        "state": "open", "cap_pct": 100, "reasons": []}
    result = engine.simulate(_spec(rebalance=5), days, picks, bars, {}, {}, [], budgets)
    assert [trade for trade in result["trades"] if trade["side"] == "buy"] == []


def test_daily_trim_uses_yesterdays_cap_retries_and_does_not_refill():
    from app.backtest import budget
    days = [date(2026, 1, 5) + timedelta(days=i) for i in range(8)]
    picks = _picks(days[0], "600001") | _picks(days[5], "600001")
    bars = _bars({"600001": [10.0]*len(days)}, days)
    limits = {("600001.SH", days[2]): (11, 10)}
    daily = dict.fromkeys(days, 100.0)
    daily[days[1]] = 50.0  # signal close; following open is limit-down
    result = engine.simulate(_spec(), days, picks, bars, limits, {}, [],
                             budget.fixed(picks,100), daily_trim_caps=daily)
    trim = [t for t in result["trades"] if t.get("reason") == "daily_risk_trim"]
    assert len(trim) == 1
    assert trim[0]["date"] == days[3].isoformat()
    assert 0 < trim[0]["shares"] < result["trades"][0]["shares"]
    assert trim[0]["shares"] % engine.LOT == 0 and trim[0]["fee"] > 0
    assert result["nav"][2]["invested_ratio"] > .9
    assert result["nav"][4]["invested_ratio"] < .51
    assert [t["date"] for t in result["trades"] if t["side"]=="buy"] == [
        days[1].isoformat(), days[6].isoformat()]


def test_daily_trim_closed_cap_liquidates_next_open_and_keeps_cash():
    from app.backtest import budget
    days = [date(2026, 1, 5) + timedelta(days=i) for i in range(6)]
    picks = _picks(days[0], "600001")
    bars = _bars({"600001": [10.0]*len(days)}, days)
    fixed = budget.fixed(picks, 100)
    daily = dict.fromkeys(days, 100.0)
    assert engine.simulate(_spec(), days, picks, bars, {}, {}, [], fixed) == engine.simulate(
        _spec(), days, picks, bars, {}, {}, [], fixed, daily_trim_caps=daily)
    daily[days[1]] = 0.0
    result = engine.simulate(_spec(), days, picks, bars, {}, {}, [], fixed, daily_trim_caps=daily)
    assert result["nav"][1]["invested_ratio"] > .9
    assert result["nav"][2]["invested_ratio"] == result["nav"][-1]["invested_ratio"] == 0


@pytest.fixture()
def panel(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "market_db_path", str(tmp_path / "market.duckdb"))
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    store.init_schema()
    init_db()

    days = [date(2026, 1, 2) + timedelta(days=index) for index in range(80)]
    store.upsert_calendar([(day, True) for day in days], "test")
    store.upsert_symbols([
        {"symbol": "600001", "ts_code": "600001.SH", "name": "甲公司",
         "industry": "白酒", "asset_type": "stock"},
        {"symbol": "600002", "ts_code": "600002.SH", "name": "乙公司",
         "industry": "银行", "asset_type": "stock"},
        {"symbol": "600003", "ts_code": "600003.SH", "name": "丙公司",
         "industry": "电池", "asset_type": "stock"},
    ])

    price_paths = {
        "600001": [10.0 * (1 + 0.01 * index) for index in range(len(days))],
        "600002": [20.0 + 0.5 * index for index in range(len(days))],
        "600003": [30.0 * (1 - 0.01 * index) for index in range(len(days))],
    }
    rows = []
    for symbol, prices in price_paths.items():
        for day, price in zip(days, prices):
            rows.append({"symbol": symbol, "trade_date": day, "open": price,
                         "high": price * 1.01, "low": price * 0.99, "close": price,
                         "amount": 1e8, "adj_factor": 1.0})
    store.upsert_daily(rows, "test")

    def table(name, columns, key, values):
        store.ensure_dataset_table(name, columns, key)
        store.write_dataset(name, list(columns), key, values)

    # rsi/macd 由 stk_factor 提供（按 ts_code 关联）
    table(
        "stk_factor",
        {"ts_code": "VARCHAR", "trade_date": "DATE", "rsi_12": "DOUBLE",
         "macd": "DOUBLE", "boll_upper": "DOUBLE", "boll_lower": "DOUBLE",
         "kdj_k": "DOUBLE", "kdj_d": "DOUBLE", "kdj_j": "DOUBLE", "cci": "DOUBLE"},
        ("ts_code", "trade_date"),
        [{"ts_code": f"{symbol}.SH", "trade_date": day, "rsi_12": 55.0, "macd": 0.2,
          "boll_upper": price * 1.1, "boll_lower": price * 0.9,
          "kdj_k": 50.0, "kdj_d": 45.0, "kdj_j": 60.0, "cci": 10.0}
         for symbol, prices in price_paths.items() for day, price in zip(days, prices)],
    )
    table(
        "daily_basic",
        {"symbol": "VARCHAR", "trade_date": "DATE", "pe_ttm": "DOUBLE", "pb": "DOUBLE",
         "ps_ttm": "DOUBLE", "dv_ttm": "DOUBLE", "total_mv": "DOUBLE",
         "circ_mv": "DOUBLE", "turnover_rate": "DOUBLE", "volume_ratio": "DOUBLE"},
        ("symbol", "trade_date"),
        [{"symbol": symbol, "trade_date": day, "pe_ttm": 10.0 + index % 3, "pb": 2.0,
          "ps_ttm": 3.0, "dv_ttm": 1.5, "total_mv": 1e10, "circ_mv": 8e9,
          "turnover_rate": 2.0, "volume_ratio": 1.1}
         for symbol in price_paths for index, day in enumerate(days)],
    )
    table(
        "moneyflow",
        {"ts_code": "VARCHAR", "trade_date": "DATE", "net_mf_amount": "DOUBLE",
         "buy_elg_amount": "DOUBLE", "sell_elg_amount": "DOUBLE"},
        ("ts_code", "trade_date"),
        [{"ts_code": f"{symbol}.SH", "trade_date": day, "net_mf_amount": 1000.0,
          "buy_elg_amount": 500.0, "sell_elg_amount": 100.0}
         for symbol in price_paths for day in days],
    )
    table("margin_detail",
          {"ts_code": "VARCHAR", "trade_date": "DATE", "rzye": "DOUBLE"},
          ("ts_code", "trade_date"),
          [{"ts_code": f"{symbol}.SH", "trade_date": day, "rzye": 1e6}
           for symbol in price_paths for day in days])
    table("cyq_perf",
          {"ts_code": "VARCHAR", "trade_date": "DATE", "winner_rate": "DOUBLE"},
          ("ts_code", "trade_date"),
          [{"ts_code": f"{symbol}.SH", "trade_date": day, "winner_rate": 0.5}
           for symbol in price_paths for day in days])
    table("limit_list_d",
          {"trade_date": "DATE", "ts_code": "VARCHAR", "limit": "VARCHAR"},
          ("trade_date", "ts_code"),
          [{"trade_date": days[5], "ts_code": "600002.SH", "limit": "U"}])
    table("top_list", {"trade_date": "DATE", "ts_code": "VARCHAR"},
          ("trade_date", "ts_code"),
          [{"trade_date": days[6], "ts_code": "600001.SH"}])
    table("hsgt_top10", {"trade_date": "DATE", "ts_code": "VARCHAR"},
          ("trade_date", "ts_code"), [])
    table("ths_hot",
          {"trade_date": "DATE", "ts_code": "VARCHAR", "rank": "BIGINT"},
          ("trade_date", "ts_code"),
          [{"trade_date": day, "ts_code": "600001.SH", "rank": 3} for day in days])
    # 财报公布日 = 第 20 个交易日：之前的回测日期必须看不到这条数据。
    table(
        "fina_indicator_vip",
        {"ts_code": "VARCHAR", "ann_date": "DATE", "end_date": "DATE", "roe": "DOUBLE",
         "grossprofit_margin": "DOUBLE", "netprofit_margin": "DOUBLE",
         "debt_to_assets": "DOUBLE", "or_yoy": "DOUBLE", "netprofit_yoy": "DOUBLE"},
        ("ts_code", "ann_date", "end_date"),
        [{"ts_code": f"{symbol}.SH", "ann_date": days[20], "end_date": days[19],
          "roe": 20.0, "grossprofit_margin": 40.0, "netprofit_margin": 25.0,
          "debt_to_assets": 30.0, "or_yoy": 12.0, "netprofit_yoy": 15.0}
         for symbol in price_paths],
    )
    table("index_daily",
          {"ts_code": "VARCHAR", "trade_date": "DATE", "close": "DOUBLE"},
          ("ts_code", "trade_date"),
          [{"ts_code": "000300.SH", "trade_date": day, "close": 4000 + index * 8}
           for index, day in enumerate(days)])
    table("stk_limit",
          {"trade_date": "DATE", "ts_code": "VARCHAR", "up_limit": "DOUBLE",
           "down_limit": "DOUBLE"},
          ("trade_date", "ts_code"),
          [{"trade_date": day, "ts_code": f"{symbol}.SH",
            "up_limit": price * 1.1, "down_limit": price * 0.9}
           for symbol, prices in price_paths.items() for day, price in zip(days, prices)])
    return days


# ---------------------------------------------------------------------- spec
def test_spec_rejects_unknown_field(panel):
    with pytest.raises(BacktestError, match="未知字段"):
        service.run({"query": {"filters": [{"field": "pe_ratio", "op": "<", "value": 1}]}})


def test_spec_rejects_unsupported_field():
    from app.backtest import spec as spec_module

    with pytest.raises(BacktestError, match="回测不支持字段 pe_pct_3y"):
        spec_module.from_dict(
            {"query": {"filters": [{"field": "pe_pct_3y", "op": "<", "value": 30}]}}
        )


def test_spec_rejects_inverted_dates():
    from app.backtest import spec as spec_module

    with pytest.raises(BacktestError, match="必须早于"):
        spec_module.from_dict({"start": "2026-03-01", "end": "2026-01-01"})


def test_spec_rejects_short_window():
    from app.backtest import spec as spec_module

    with pytest.raises(BacktestError, match="太短"):
        spec_module.from_dict({"start": "2026-01-01", "end": "2026-01-20"})


def test_spec_clamps_to_panel_and_defaults():
    from app.backtest import spec as spec_module

    spec, warnings = spec_module.from_dict(
        {"start": "2020-01-01", "end": "2026-03-20"},
        panel_start=date(2026, 1, 2),
        panel_end=date(2026, 3, 20),
    )
    assert spec.start == date(2026, 1, 2)
    assert any("最早" in item for item in warnings)
    assert spec.rebalance == spec_module.DEFAULT_REBALANCE
    assert spec.top_n == spec_module.DEFAULT_TOP_N


def test_spec_bounds_rebalance_and_positions():
    from app.backtest import spec as spec_module

    bounds = {"panel_start": date(2026, 1, 2), "panel_end": date(2026, 6, 30)}
    with pytest.raises(BacktestError, match="调仓周期"):
        spec_module.from_dict({"rebalance": 0}, **bounds)
    with pytest.raises(BacktestError, match="持仓数量"):
        spec_module.from_dict({"top_n": 99}, **bounds)
    with pytest.raises(BacktestError, match="滑点"):
        spec_module.from_dict({"slippage_bps": 500}, **bounds)


def test_spec_parses_fill_mode():
    from app.backtest import spec as spec_module

    bounds = {"panel_start": date(2026, 1, 2), "panel_end": date(2026, 6, 30)}
    default_spec, _ = spec_module.from_dict({}, **bounds)
    assert default_spec.fill == "open"
    assert default_spec.to_dict()["fill"] == "open"

    close_spec, _ = spec_module.from_dict({"fill": "close"}, **bounds)
    assert close_spec.fill == "close"
    assert close_spec.to_dict()["fill"] == "close"

    described = spec_module.describe()
    assert described["defaults"]["fill"] == "open"
    assert "close" in described["limits"]["fill_choices"]


def test_spec_rejects_unknown_fill():
    from app.backtest import spec as spec_module

    bounds = {"panel_start": date(2026, 1, 2), "panel_end": date(2026, 6, 30)}
    with pytest.raises(BacktestError, match="fill"):
        spec_module.from_dict({"fill": "mid"}, **bounds)


# ------------------------------------------------------------------ features
def test_features_respect_announcement_date(panel):
    days = panel
    with store.session() as conn:
        features.build(conn, [days[10], days[30]], days[-1])
        rows = conn.execute(
            "SELECT trade_date, roe FROM bt_feat WHERE symbol = '600001' ORDER BY 1"
        ).fetchall()
        adjusted = conn.execute(
            "SELECT ret5 FROM bt_feat WHERE symbol = '600001' AND trade_date = ?",
            [days[10]],
        ).fetchone()[0]
    assert rows[0][1] is None          # 公布日之前：看不到这条财报
    assert rows[1][1] == pytest.approx(20.0)
    # 5 日收益按 1%/天的路径：约 +5%
    assert adjusted == pytest.approx(4.7619, abs=0.05)


def test_features_returns_use_adjusted_prices(panel):
    days = panel
    # 在第 25 天附近做 2:1 拆股：价格减半、因子加倍，后复权收益应连续。
    with store.session() as conn:
        conn.execute(
            "UPDATE daily SET adj_factor = 2.0 WHERE symbol = '600002' AND trade_date >= ?",
            [days[25]],
        )
        conn.execute(
            "UPDATE daily SET close = close / 2, open = open / 2 "
            "WHERE symbol = '600002' AND trade_date >= ?",
            [days[25]],
        )
        features.build(conn, [days[10], days[20], days[29]], days[-1])
        rows = conn.execute(
            "SELECT trade_date, close, ret5 FROM bt_feat WHERE symbol = '600002' ORDER BY 1"
        ).fetchall()
    # 未复权价会显示 -46% 的假跌；后复权后 5 日收益仍是真实的 +7.8%
    assert rows[2][1] == pytest.approx((20.0 + 0.5 * 29) / 2, abs=0.01)
    assert rows[2][2] == pytest.approx(7.8125, abs=0.05)


# -------------------------------------------------------------------- engine
def test_engine_fills_at_next_open_and_charges_fees():
    days = [date(2026, 3, 2) + timedelta(days=index) for index in range(6)]
    spec = _spec()
    bars = _bars({"600001": [10.0] * 6}, days)
    result = engine.simulate(spec, days, _picks(days[0], "600001"), bars, {}, {}, [])

    period = result["periods"][0]
    assert period["entry_date"] == days[1].isoformat()
    assert period["holdings"][0]["entry_price"] == pytest.approx(10.0)
    assert period["holdings"][0]["return_pct"] < 0  # 只有费用，没有行情
    # 100 股一手：10 万现金 / 10 元 = 1 万股，再扣掉手续费那一点点
    assert result["nav"][-1]["nav"] < 1.0
    assert result["metrics"]["fees"] > 0


def test_engine_skips_a_limit_up_open():
    days = [date(2026, 3, 2) + timedelta(days=index) for index in range(6)]
    spec = _spec()
    bars = _bars({"600001": [10.0] * 6}, days)
    limits = {("600001.SH", days[1]): (10.0, 9.0)}
    result = engine.simulate(spec, days, _picks(days[0], "600001"), bars, limits, {}, [])
    assert result["periods"][0]["holdings"] == []
    assert "涨停" in result["periods"][0]["note"]


def test_engine_defers_a_limit_down_sell():
    days = [date(2026, 3, 2) + timedelta(days=index) for index in range(6)]
    spec = _spec(rebalance=2)
    bars = _bars({"600001": [10.0] * 6}, days)
    picks = {days[0]: [{"symbol": "600001", "ts_code": "600001.SH", "name": "甲", "close": 10.0}],
             days[2]: []}
    # 第 3 天跌停：卖不出去，只能顺延到第 4 天
    limits = {("600001.SH", days[3]): (11.0, 10.0)}
    result = engine.simulate(spec, days, picks, bars, limits, {}, [])
    holding = result["periods"][0]["holdings"][0]
    assert holding["exit_date"] == days[4].isoformat()


def test_engine_fill_mode_picks_open_or_close_on_the_same_bars():
    days = [date(2026, 3, 2) + timedelta(days=index) for index in range(6)]
    opens = [10.0, 10.0, 10.1, 10.2, 10.3, 10.4]
    closes = [10.0, 10.6, 10.7, 10.8, 10.9, 11.0]
    bars = _oc_bars("600001", opens, closes, days)
    picks = _picks(days[0], "600001")

    opened = engine.simulate(_spec(), days, picks, bars, {}, {}, [])
    assert opened["periods"][0]["entry_date"] == days[1].isoformat()
    assert opened["periods"][0]["holdings"][0]["entry_price"] == pytest.approx(opens[1])

    closed = engine.simulate(_spec(fill="close"), days, picks, bars, {}, {}, [])
    assert closed["periods"][0]["entry_date"] == days[1].isoformat()
    assert closed["periods"][0]["holdings"][0]["entry_price"] == pytest.approx(closes[1])
    buy = next(item for item in closed["trades"] if item["side"] == "buy")
    assert buy["price"] == pytest.approx(closes[1])


def test_engine_fill_close_sells_at_the_close():
    days = [date(2026, 3, 2) + timedelta(days=index) for index in range(6)]
    opens = [10.0] * 6
    closes = [10.0, 10.5, 11.0, 11.5, 12.0, 12.5]
    bars = _oc_bars("600001", opens, closes, days)
    picks = {days[0]: [{"symbol": "600001", "ts_code": "600001.SH",
                        "name": "甲", "close": 10.0}],
             days[2]: []}
    result = engine.simulate(_spec(rebalance=2, fill="close"), days, picks, bars, {}, {}, [])
    holding = result["periods"][0]["holdings"][0]
    assert holding["exit_date"] == days[3].isoformat()
    assert holding["exit_price"] == pytest.approx(closes[3])


def test_engine_fill_close_skips_a_limit_up_close():
    days = [date(2026, 3, 2) + timedelta(days=index) for index in range(6)]
    opens = [10.0] * 6
    closes = [10.0, 10.9, 10.5, 10.5, 10.5, 10.5]
    bars = _oc_bars("600001", opens, closes, days)
    # 收盘 10.9 恰好涨停、开盘 10.0 没涨停：只有收盘模式买不进。
    limits = {("600001.SH", days[1]): (10.9, 9.0)}
    warnings: list[str] = []
    result = engine.simulate(_spec(fill="close"), days, _picks(days[0], "600001"),
                             bars, limits, {}, warnings)
    assert result["periods"][0]["holdings"] == []
    assert "收盘涨停" in warnings[0]

    # 同一行情开盘模式仍能成交：涨跌停判断用的是成交价本身。
    opened = engine.simulate(_spec(), days, _picks(days[0], "600001"),
                             bars, limits, {}, [])
    assert opened["periods"][0]["holdings"][0]["entry_price"] == pytest.approx(opens[1])


def test_engine_limit_up_warning_matches_fill_mode():
    days = [date(2026, 3, 2) + timedelta(days=index) for index in range(6)]
    bars = _oc_bars("600001", [10.0] * 6, [10.0] * 6, days)
    limits = {("600001.SH", days[1]): (10.0, 9.0)}

    open_warnings: list[str] = []
    engine.simulate(_spec(), days, _picks(days[0], "600001"),
                    bars, limits, {}, open_warnings)
    assert "开盘涨停" in open_warnings[0]
    assert "收盘" not in open_warnings[0]

    close_warnings: list[str] = []
    engine.simulate(_spec(fill="close"), days, _picks(days[0], "600001"),
                    bars, limits, {}, close_warnings)
    assert "收盘涨停" in close_warnings[0]


def test_budget_caps_count_locked_stock_and_keep_candidates():
    from app.backtest.budget import fixed
    days = [date(2026, 3, 2) + timedelta(days=i) for i in range(7)]
    picks = {**_picks(days[0], "A"), **_picks(days[2], "B"), **_picks(days[4], "A")}
    bars = _bars({"A": [10.] * 7, "B": [10.] * 7}, days)
    limits = {("A.SH", days[3]): (11., 10.)}
    budgets = fixed(picks, 50)
    budgets[days[0]]["cap_pct"] = 30
    budgets[days[4]]["cap_pct"] = 0
    r = engine.simulate(_spec(), days, picks, bars, limits, {}, [], budgets)
    first, second, last = r["periods"]
    assert 28 <= first["entry_exposure_pct"] <= 30.01
    assert 48 <= second["entry_exposure_pct"] <= 50.01
    assert "卖出受限" in second["note"]
    assert last["entry_exposure_pct"] == 0 and last["candidates"][0]["symbol"] == "A"
    assert last["unfilled"] == {"A": "无新增预算"}


def test_fixed_full_is_same_as_original_simulation():
    from app.backtest.budget import fixed
    days = [date(2026, 3, 2) + timedelta(days=i) for i in range(6)]
    picks = _picks(days[0], "A")
    inputs = (_spec(), days, picks, _bars({"A": [10.] * 6}, days), {}, {}, [])
    assert engine.simulate(*inputs) == engine.simulate(*inputs, fixed(picks, 100))
    result = engine.simulate(*inputs, fixed(picks, 100))
    assert result["trades"][0]["shares"] == 9900


def test_old_and_new_empty_signal_contracts():
    from app.backtest.spec import from_dict
    base = {"start": "2025-01-01", "end": "2026-01-01"}
    new = from_dict(base)[0]
    assert (new.budget_mode, new.empty_signal_policy) == ("market_v5_2d", "rebalance")
    assert from_dict({**base, "budget_mode": "market_v4"})[0].budget_mode == "market_v4"
    assert from_dict({**base, "budget_mode": "market_v5"})[0].budget_mode == "market_v5"
    assert from_dict({**base, "fixed_cap_pct": 50})[0].budget_mode == "fixed"
    legacy = from_dict({**base, "budget_mode": "fixed", "empty_signal_policy": "legacy_skip"})[0]
    assert legacy.empty_signal_policy == "legacy_skip"
    assert from_dict({**base, "budget_mode": "fixed"})[0].empty_signal_policy == "rebalance"
    for extra in [{"fixed_cap_pct": 101}, {"budget_mode": "invalid"},
                  {"budget_mode": "market_v1", "empty_signal_policy": "legacy_skip"}]:
        with pytest.raises(BacktestError):
            from_dict({**base, **extra})


def test_dynamic_api_returns_comparisons_and_empty_periods(panel, monkeypatch):
    from app.backtest import budget
    monkeypatch.setattr(budget, "historical", lambda conn, ds, version: budget.fixed(ds, 50))
    result = service.run({"filters": [{"field": "pe_ttm", "op": "<", "value": 0}],
                          "rebalance": 5, "budget_mode": "market_v1"})
    assert result["metrics"]["trades"] == 0 and result["metrics"]["periods"] >= 3
    assert all(p["candidates"] == [] for p in result["periods"])
    assert result["periods"][0]["exit_date"] == result["periods"][1]["entry_date"]
    assert len(result["comparisons"]) == 2


def test_schedule_drops_an_uninvestable_tail():
    days = [date(2026, 1, 2) + timedelta(days=index) for index in range(244)]
    signals = engine.schedule(days, 20)
    assert len(signals) == 12
    assert days.index(signals[-1]) <= len(days) - 4


# ------------------------------------------------------------------- service
def test_run_end_to_end_on_a_small_panel(panel):
    result = service.run(
        {
            "query": {"filters": [{"field": "pe_ttm", "op": "<=", "value": 100}],
                      "sort": [{"field": "ret20", "desc": True}]},
            "start": panel[0].isoformat(),
            "end": panel[-1].isoformat(),
            "rebalance": 5,
            "top_n": 2,
        }
    )
    metrics = result["metrics"]
    assert metrics["periods"] >= 3
    assert len(result["nav"]) == len(panel)
    assert result["coverage"]["rows"] > 0
    assert result["spec"]["rebalance"] == 5
    assert {"total_return_pct", "excess_cagr_pct", "max_drawdown_pct"} <= set(metrics)
    # 净值曲线每个点都应能对上下一天的现金 + 市值
    assert all(point["nav"] > 0 for point in result["nav"])


def test_run_does_not_persist(panel):
    from app.db import connection

    payload = {
        "query": {"filters": [{"field": "pe_ttm", "op": "<=", "value": 100}]},
        "start": panel[0].isoformat(),
        "end": panel[-1].isoformat(),
        "rebalance": 10,
        "top_n": 1,
    }
    result = service.run(payload)
    assert "id" not in result and "created_at" not in result
    with connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM backtest_runs").fetchone()[0] == 0


def test_run_links_back_to_a_research_run(panel):
    from app.db import connection

    with connection() as conn:
        conn.execute(
            "INSERT INTO agent_runs(id, symbol, name, status, model, rounds, started_at) "
            "VALUES(7, '600519', '贵州茅台', 'ok', 'm', 1, '2026-01-02T10:00:00+08:00')"
        )
    payload = {
        "query": {"filters": [{"field": "pe_ttm", "op": "<=", "value": 100}]},
        "start": panel[0].isoformat(),
        "end": panel[-1].isoformat(),
        "rebalance": 10,
        "top_n": 1,
        "source_run_id": 7,
    }
    result = service.run(payload)
    assert result["source_run_id"] == 7

    bad = dict(payload, source_run_id=999)
    with pytest.raises(BacktestError):
        service.run(bad)


def test_http_contract(panel):
    """The response shape the UI is coded against; a rename here breaks the panel."""
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    meta = client.get("/api/backtest/meta").json()
    assert {"defaults", "limits", "panel", "fees", "rebalance_choices"} <= set(meta)
    assert meta["defaults"]["rebalance"] == 20
    assert meta["defaults"]["budget_mode"] == "market_v5_2d"
    profiles = meta["budget_profiles"]
    assert {p["version"] for p in profiles} == {f"market_v{i}" for i in range(1, 6)} | {"market_v5_2d"}
    assert [p["version"] for p in profiles if p["active"]] == ["market_v5_2d", "market_v4", "market_v5"]
    assert profiles[0]["raise_confirmation_days"] == 2
    assert all(p["caps"]["open"] == 100 for p in profiles if p["active"])

    response = client.post(
        "/api/backtest/run",
        json={
            "query": {"filters": [{"field": "pe_ttm", "op": "<=", "value": 100}]},
            "start": panel[0].isoformat(),
            "end": panel[-1].isoformat(),
            "rebalance": 5,
            "top_n": 2,
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["spec"]["budget_mode"] == "market_v5_2d"
    assert all(p["budget"]["version"] == "market_v5_2d" for p in data["periods"])
    assert {"spec", "metrics", "nav", "periods", "trades", "warnings"} <= set(data)
    assert "id" not in data
    assert set(data["nav"][0]) == {"trade_date", "nav", "benchmark", "invested_ratio"}
    assert set(data["periods"][0]) >= {
        "index", "signal_date", "entry_date", "exit_date", "return_pct",
        "benchmark_pct", "excess_pct", "cash_weight", "holdings",
    }
    assert set(data["metrics"]) >= {
        "total_return_pct", "cagr_pct", "excess_cagr_pct", "max_drawdown_pct",
        "sharpe", "hit_rate_pct", "periods", "trades", "fees", "exposure_pct",
    }
    assert client.get("/api/backtest/runs").status_code == 404
    assert client.get("/api/backtest/runs/1").status_code == 404
    assert client.post(
        "/api/backtest/run",
        json={"query": {"filters": [{"field": "pe_pct_3y", "op": "<", "value": 30}]}},
    ).status_code == 400


def test_commentary_uses_displayed_metrics_without_rerunning(monkeypatch):
    from fastapi.testclient import TestClient

    from app.agents import commentary
    from app.main import app

    seen = []

    async def fake_comment(metrics, title):
        seen.append((metrics, title))
        return {"rubric": commentary.rubric_backtest(metrics), "text": "", "error": "模型不可用"}

    monkeypatch.setattr(commentary, "comment_backtest", fake_comment)
    client = TestClient(app)
    metrics = {"periods": 20, "excess_cagr_pct": None, "max_drawdown_pct": -5.0, "hit_rate_pct": None}
    response = client.post("/api/backtest/commentary", json={
        "title": "固定结果", "metrics": {**metrics, "nav": [1, 2]},
    })
    assert response.status_code == 200
    assert seen == [(metrics, "固定结果")]
    assert response.json()["rubric"][1]["passed"] is False
    assert response.json()["error"] == "模型不可用"
    assert client.post("/api/backtest/commentary", json={
        "metrics": {**metrics, "periods": -1},
    }).status_code == 422
