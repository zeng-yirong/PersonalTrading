"""挖掘模块的边界：日期切分、签名去重、挖掘门槛比升降级门槛严。"""

from __future__ import annotations

from datetime import date

from app.strategy import horizon, mine


def test_subtract_months_clamps_to_month_end():
    assert mine.subtract_months(date(2026, 12, 15), 6) == date(2026, 6, 15)
    assert mine.subtract_months(date(2026, 8, 31), 6) == date(2026, 2, 28)
    assert mine.subtract_months(date(2026, 1, 15), 6) == date(2025, 7, 15)


def test_split_keeps_holdout_after_mining_window(monkeypatch):
    days = [date(2025, 6, 1), date(2026, 6, 11), date(2026, 6, 12), date(2026, 6, 15),
            date(2026, 12, 15)]

    class FakePanel:
        latest = date(2026, 12, 15)

        def latest_trade_date(self):
            return self.latest

        def get_trade_days(self, start=None, end=None):
            return [day for day in days
                    if (start is None or day >= start) and (end is None or day <= end)]

    fake = FakePanel()
    import app.data.store as real_panel
    monkeypatch.setattr(real_panel, "latest_trade_date", fake.latest_trade_date)
    monkeypatch.setattr(real_panel, "get_trade_days", fake.get_trade_days)

    result = mine.split()
    assert result["holdout_start"] == date(2026, 6, 15)
    assert result["mining_end"] == date(2026, 6, 12)
    assert result["mining_end"] < result["holdout_start"]
    assert result["in_start"] < result["mining_end"]


def test_field_start_respects_coverage():
    assert mine.field_start("hot_rank") == date(2025, 1, 2)
    assert mine.field_start("chip_winner") == date(2018, 1, 2)
    assert mine.field_start("a_corr_20") == date(2021, 10, 13)
    assert mine.field_start("ret20") == date(2016, 11, 22)


def test_signature_is_order_independent():
    first = {"filters": [{"field": "ret20", "op": ">=", "value": 10},
                         {"field": "amount", "op": ">=", "value": 1e8}],
             "sort": [{"field": "amount", "desc": True}]}
    second = {"filters": [{"field": "amount", "op": ">=", "value": 1e8},
                          {"field": "ret20", "op": ">=", "value": 10}],
              "sort": [{"field": "amount", "desc": True}]}
    third = {"filters": [{"field": "ret20", "op": ">=", "value": 10}],
             "sort": [{"field": "amount", "desc": True}]}
    assert mine.signature(first) == mine.signature(second)
    assert mine.signature(first) != mine.signature(third)


def test_mining_gates_are_stricter_than_promotion_gates():
    metrics = {"trades": 250, "hit_rate_pct": 46.0, "win_loss_ratio": 1.35,
               "fee_drag_pct": 22.0, "max_drawdown_pct": -32.0,
               "excess_cagr_pct": 2.0, "periods": 12}
    assert horizon.gate_check("short", metrics)["passed"] is True
    # 同一组成绩在原门槛下过关，在挖掘门槛下不应通过（笔数与胜率都不够）
    assert horizon.mining_gate_check("short", metrics)["passed"] is False
    assert horizon.mining_gate_check("mid", metrics)["passed"] is False
    good = {"trades": 400, "hit_rate_pct": 50.0, "win_loss_ratio": 1.6,
            "fee_drag_pct": 18.0, "max_drawdown_pct": -28.0, "excess_cagr_pct": 8.0,
            "periods": 12}
    assert horizon.mining_gate_check("short", good)["passed"] is True


def test_mining_gate_table_covers_every_horizon():
    for name in horizon.HORIZONS:
        assert name in horizon.MINING_GATES
        assert horizon.MINING_GATES[name]


def test_neighbors_step_each_threshold_by_20_percent():
    query = {"filters": [{"field": "ret20", "op": ">=", "value": 10},
                         {"field": "amount", "op": ">=", "value": 100000000}],
             "sort": [{"field": "ret20", "desc": True}]}
    variants = mine._neighbors(query)
    assert len(variants) == 4
    first = sorted(item["filters"][0]["value"] for item in variants
                   if item["filters"][1]["value"] == 100000000)
    assert first == [8.0, 12.0]
    second = sorted(item["filters"][1]["value"] for item in variants
                    if item["filters"][0]["value"] == 10)
    assert second == [80000000.0, 120000000.0]


def test_multiple_testing_needs_t_or_fdr():
    items = [{"t_stat": 3.0}, {"t_stat": 1.0}, {"t_stat": None}]
    selected, fdr = mine._multiple_testing(items, attempts=100)
    assert [item["t_stat"] for item in selected] == [3.0]
    assert fdr == 0
    assert items[0]["multiple"]["t_pass"] is True
    assert items[1]["multiple"]["t_pass"] is False
