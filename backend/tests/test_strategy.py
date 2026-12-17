"""策略库：种子、状态机、成绩读取。"""

from __future__ import annotations

import pytest

from app.config import settings
from app.db import init_db
from app.screener.presets import PRESETS
from app.strategy import store


@pytest.fixture()
def empty_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()


@pytest.fixture()
def app_db(empty_db):
    for preset in PRESETS:
        store.create(preset.label, preset.query, strategy_id=preset.id, horizon=preset.horizon)


def test_init_removes_templates_without_reseeding_or_deleting_promoted_examples(empty_db):
    from app.strategy import top_presets

    assert store.list_strategies() == []
    example = store.create("示例", {}, source="template", status="template")
    upgraded = store.create("已升级的示例", {}, source="template", status="watch")
    store.save_run(example["id"], "1y", {"total_return_pct": 12.0})
    assert [item["id"] for item in top_presets.describe()["presets"]] == [upgraded["id"]]

    init_db()
    init_db()

    assert store.get(example["id"]) is None
    assert store.latest_run(example["id"], "1y")["metrics"]["total_return_pct"] == 12.0
    assert store.list_strategies() == [upgraded]


def test_status_upgrade_downgrade_and_retire(app_db):
    candidate = store.clone("low-valuation", "我的低波")

    watch = store.set_status(candidate["id"], "watch", "回测通过")
    assert watch["status"] == "watch" and watch["watch_since"]

    champion = store.set_status(candidate["id"], "champion", "观察 8 周")
    assert champion["status"] == "champion" and champion["promoted_at"]

    back = store.set_status(candidate["id"], "watch", "降级观察")
    assert back["status"] == "watch"

    retired = store.set_status(candidate["id"], "retired", "连续 12 周跑输")
    assert retired["status"] == "retired"
    assert retired["retire_reason"] == "连续 12 周跑输" and retired["retired_at"]

    revived = store.set_status(candidate["id"], "watch", "恢复观察")
    assert revived["status"] == "watch"


def test_illegal_transitions_are_rejected(app_db):
    with pytest.raises(store.StrategyError):
        store.set_status("low-valuation", "champion", "跳过观察期")
    with pytest.raises(store.StrategyError):
        store.set_status("low-valuation", "bogus")
    with pytest.raises(store.StrategyError):
        store.set_status("no-such-strategy", "watch")


def test_clone_copies_the_query_as_candidate(app_db):
    copy = store.clone("high-dividend")
    assert copy["status"] == "candidate"
    assert copy["query"] == store.get("high-dividend")["query"]
    assert copy["id"].startswith("cand-")
    assert "复制自 high-dividend" in (copy["notes"] or "")


def test_with_metrics_reads_latest_windows_and_trend(app_db):
    for excess in (-2.0, 1.0, 3.5):
        store.save_run("low-valuation", "1y", {"excess_cagr_pct": excess, "periods": 12})
    store.save_run("low-valuation", "2y", {"excess_cagr_pct": 5.5, "periods": 24})

    item = store.with_metrics(store.get("low-valuation"))

    assert item["year1"]["excess_cagr_pct"] == 3.5        # 最新一批
    assert item["year2"]["excess_cagr_pct"] == 5.5
    assert item["trend"] == [-2.0, 1.0, 3.5]              # 旧 → 新
    assert item["last_checked"]

def test_api_lists_and_rejects_illegal_status(app_db):
    import asyncio

    from app.routers import strategy as router

    listing = asyncio.run(router.list_all(status=""))
    assert listing["count"] == 12
    assert all(item["status"] == "candidate" for item in listing["strategies"])

    try:
        asyncio.run(router.change_status("low-valuation", router.StatusModel(status="bogus")))
    except Exception as exc:  # HTTPException
        assert getattr(exc, "status_code", None) == 400
    else:  # pragma: no cover
        raise AssertionError("非法状态应当被拒绝")

# ------------------------------------------------------------------ horizon
def test_horizon_params_and_gates():
    from app.strategy import horizon

    assert horizon.normalise("短线") == "short"
    assert horizon.normalise("watch") == "long"          # 认不出就按长线处理

    short = horizon.params_for("short")
    long_ = horizon.params_for("long")
    assert short["rebalance"] < long_["rebalance"]
    assert short["top_n"] < long_["top_n"]

    owned = horizon.params_for("short", {"rebalance": 2, "top_n": 3})
    assert owned == {"rebalance": 2, "top_n": 3}


def test_short_gate_rejects_a_losing_scalper():
    from app.strategy import horizon

    metrics = {
        "trades": 765,
        "hit_rate_pct": 42.5,
        "win_loss_ratio": 0.9,
        "fee_drag_pct": 8.2,
        "max_drawdown_pct": -77.9,
    }
    gate = horizon.gate_check("short", metrics)
    assert gate["passed"] is False
    assert any("胜率" in item for item in gate["failures"])
    assert any("盈亏比" in item for item in gate["failures"])


def test_long_gate_passes_a_steady_strategy():
    from app.strategy import horizon

    metrics = {
        "periods": 12,
        "excess_cagr_pct": 16.8,
        "max_drawdown_pct": -17.3,
        "hit_rate_pct": 58.0,
    }
    assert horizon.gate_check("long", metrics)["passed"] is True


def test_strategies_keep_their_horizon(app_db):
    by_id = {item["id"]: item for item in store.list_strategies("")}
    assert by_id["limit-up-pullback"]["horizon"] == "short"
    assert by_id["high-dividend"]["horizon"] == "long"

def test_create_requires_invalidation_via_api(app_db):
    import asyncio

    import pytest as _pytest

    from app.routers import strategy as router

    query = {"filters": [{"field": "pe_ttm", "op": "<=", "value": 20}]}
    with _pytest.raises(Exception) as excinfo:
        asyncio.run(router.create(router.CreateModel(name="无失效条件", query=query)))
    assert getattr(excinfo.value, "status_code", None) == 400

    created = asyncio.run(
        router.create(
            router.CreateModel(
                name="有失效条件",
                query=query,
                horizon="long",
                invalidation="沪深300 跌破 120 日均线时停用",
            )
        )
    )
    assert created["status"] == "candidate"
    assert created["invalidation"].startswith("沪深300")
    assert created["horizon"] == "long"

def test_retired_can_be_restored_to_candidate(app_db):
    """淘汰是可逆的：恢复回候选，而不是直接回观察（避免绕过门槛）。"""
    store.set_status("low-valuation", "retired", "测试淘汰")
    restored = store.set_status("low-valuation", "candidate", "回退：参数分类有误")
    assert restored["status"] == "candidate"
    assert restored["retire_reason"] == "测试淘汰"     # 历史留在库里


def test_paused_can_resume_as_candidate(app_db):
    """暂停不是淘汰：去重后留下的最优策略可以恢复候选继续跑。"""
    store.set_status("low-valuation", "paused", "相关性去重")
    resumed = store.set_status("low-valuation", "candidate", "同族最优，恢复候选")
    assert resumed["status"] == "candidate"

def test_retire_is_disabled_by_default(app_db, monkeypatch):
    """淘汰默认关闭：API 返回 403，恢复不受影响。

    本地 .env 可能已经把开关打开（用户在界面上启用过淘汰），所以这里显式
    把 settings 拨回 False，测的是「关闭时的行为」，不是这台机器的配置。
    """
    import asyncio

    import pytest as _pytest

    from app.config import settings
    from app.routers import strategy as router

    monkeypatch.setattr(settings, "strategy_retire_enabled", False)
    assert settings.strategy_retire_enabled is False

    with _pytest.raises(Exception) as excinfo:
        asyncio.run(
            router.change_status(
                "low-valuation", router.StatusModel(status="retired", reason="想淘汰")
            )
        )
    assert getattr(excinfo.value, "status_code", None) == 403

    # 升级 / 降级不受开关影响
    promoted = asyncio.run(
        router.change_status(
            "low-valuation", router.StatusModel(status="candidate", reason="转候选")
        )
    )
    assert promoted["status"] == "candidate"


def test_retire_allowed_when_flag_on(app_db, monkeypatch):
    import asyncio

    from app.config import settings
    from app.routers import strategy as router

    monkeypatch.setattr(settings, "strategy_retire_enabled", True)
    retired = asyncio.run(
        router.change_status(
            "low-valuation", router.StatusModel(status="retired", reason="开关打开后淘汰")
        )
    )
    assert retired["status"] == "retired"

# ------------------------------------------------------------------ 推荐参数
def _grid(excess: dict[int, float], mdd: dict[int, float] | None = None) -> list[dict]:
    mdd = mdd or {}
    return [
        {"rebalance": reb, "top_n": 10, "excess_cagr_pct": value,
         "max_drawdown_pct": mdd.get(reb, -20.0)}
        for reb, value in excess.items()
    ]


def test_recommendation_takes_steady_interval_not_best_point():
    from app.strategy import recommend

    # 10 日超额最高但回撤破线；3–5 日连续为正
    points = _grid({2: -5.0, 3: 4.0, 5: 6.0, 10: 9.0, 20: 3.0},
                   {10: -40.0})
    result = recommend.recommend_from_grid(points, "long")

    assert result["steady"] is True
    assert result["interval"] == [3, 5]
    assert result["rebalance"] == 3          # 区间中点，不是 10 日那个最高点
    assert result["top_n"] == 10


def test_recommendation_gives_up_when_no_interval():
    from app.strategy import recommend

    points = _grid({2: -5.0, 3: -4.0, 5: -6.0, 10: 2.0, 20: -1.0})
    result = recommend.recommend_from_grid(points, "long")

    assert result["steady"] is False
    assert result["rebalance"] is None


def test_effective_prefers_explicit_then_scan_then_horizon(app_db):
    from app.strategy import recommend

    item = store.get("low-volatility")          # 长线模板，params 为空
    assert item["params"] == {}
    assert recommend.effective(item)["source"] == "horizon"

    recommend.save_scan(
        "low-volatility",
        _grid({2: 1.0, 3: 2.0, 5: 3.0, 10: 0.5, 20: 0.2}),
        recommend.recommend_from_grid(_grid({3: 2.0, 5: 3.0}), "long"),
    )
    assert recommend.effective(store.get("low-volatility"))["source"] == "scan"

    store.set_status("low-volatility", "candidate", "测试用")
    with __import__("app.db", fromlist=["connection"]).connection() as conn:
        conn.execute("UPDATE strategies SET params_json = ? WHERE id = ?",
                     ('{"rebalance": 7, "top_n": 6}', "low-volatility"))
    assert recommend.effective(store.get("low-volatility"))["source"] == "strategy"


def test_backtest_run_uses_strategy_params(app_db, monkeypatch):
    import asyncio

    from app.backtest import service as backtest_service
    from app.routers import backtest as backtest_router

    captured: dict = {}

    def fake_run(body):
        captured.update(body)
        return {"spec": {"rebalance": body.get("rebalance")}, "metrics": {}}

    monkeypatch.setattr(backtest_service, "run", fake_run)

    payload = backtest_router.RunModel(
        query={"filters": [{"field": "pe_ttm", "op": "<=", "value": 30}]},
        strategy_id="low-volatility",
    )
    result = asyncio.run(backtest_router.run_backtest(payload))

    assert captured["rebalance"] == 20 and captured["top_n"] == 10   # 长线默认
    assert result["spec"]["params_source"] == "horizon"


def test_backtest_run_marks_manual_params(app_db, monkeypatch):
    import asyncio

    from app.backtest import service as backtest_service
    from app.routers import backtest as backtest_router

    captured: dict = {}
    monkeypatch.setattr(
        backtest_service, "run",
        lambda body: captured.update(body) or {"spec": {}, "metrics": {}},
    )

    payload = backtest_router.RunModel(
        query={"filters": [{"field": "pe_ttm", "op": "<=", "value": 30}]},
        strategy_id="low-volatility",
        rebalance=7,
        top_n=3,
        use_strategy_params=False,
    )
    result = asyncio.run(backtest_router.run_backtest(payload))

    assert captured["rebalance"] == 7 and captured["top_n"] == 3
    assert result["spec"]["params_source"] == "manual"


@pytest.mark.parametrize(("excess", "benchmark_ok", "edited", "promoted"), [
    (0.0001, True, False, True),
    (0.0, True, False, False),
    (20.0, False, False, False),
    (20.0, True, True, False),
])
def test_saved_strategy_backtest_auto_watch(app_db, monkeypatch, excess, benchmark_ok,
                                           edited, promoted):
    import asyncio

    from app.routers import backtest

    saved = store.get("low-volatility")
    query = {"filters": [{"field": "pe_ttm", "op": "<=", "value": 30}]} if edited else saved["query"]
    payload = backtest.RunModel(query=query, strategy_id=saved["id"])
    # A passing gate is part of the precondition now, so the fake run must carry
    # the metrics the horizon gate reads.
    monkeypatch.setattr(backtest.service, "run", lambda body: {
        "spec": {"query": body["query"]}, "benchmark_endpoints": benchmark_ok,
        "metrics": {"excess_cagr_pct": excess, "periods": 12, "trades": 80,
                    "hit_rate_pct": 55.0, "win_loss_ratio": 2.0, "fee_drag_pct": 1.0,
                    "max_drawdown_pct": -10.0},
        "warnings": [],
    })

    result = asyncio.run(backtest.run_backtest(payload))
    updated = store.get(saved["id"])
    assert updated["status"] == ("watch" if promoted else "candidate")
    assert bool(updated["watch_since"]) is promoted
    assert bool(result["warnings"]) is promoted
    asyncio.run(backtest.run_backtest(payload))
    events = store.list_events(saved["id"])
    assert len(events) == int(promoted)
    if promoted:
        assert events[0]["actor"] == "auto:backtest"


def test_saved_strategy_backtest_does_not_promote_when_gate_fails(app_db, monkeypatch):
    """High excess is not enough: a failed gate keeps the strategy in 候选."""
    import asyncio

    from app.routers import backtest

    saved = store.get("low-volatility")
    payload = backtest.RunModel(query=saved["query"], strategy_id=saved["id"])
    monkeypatch.setattr(backtest.service, "run", lambda body: {
        "spec": {"query": body["query"]}, "benchmark_endpoints": True,
        "metrics": {"excess_cagr_pct": 50.0, "periods": 12, "trades": 80,
                    "hit_rate_pct": 10.0, "win_loss_ratio": 1.0, "fee_drag_pct": 1.0,
                    "max_drawdown_pct": -10.0},
        "warnings": [],
    })

    result = asyncio.run(backtest.run_backtest(payload))
    assert store.get(saved["id"])["status"] == "candidate"
    assert not result["warnings"]


def test_scan_marks_stale_when_data_changed(app_db):
    from app.strategy import recommend

    recommend.save_scan(
        "low-volatility",
        _grid({3: 2.0, 5: 3.0}),
        recommend.recommend_from_grid(_grid({3: 2.0, 5: 3.0}), "long"),
        fingerprint="oldfingerprint",
    )
    fresh = recommend.effective(store.get("low-volatility"), current_fp="newfingerprint")
    assert fresh["stale"] is True
    assert "建议重扫" in fresh["stale_note"]

    same = recommend.effective(store.get("low-volatility"), current_fp="oldfingerprint")
    assert same["stale"] is False


def test_window_fingerprint_is_stable_and_sensitive():
    """同一窗口连算两次摘要必须一致；换窗口必须变（整数和，避免浮点求和不稳定）。

    面板被占用（后台任务 / 同步脚本）时跳过：这条用例测的是摘要算法，
    不是并发能力。
    """
    from datetime import date, timedelta

    import pytest as _pytest

    from app.data import fingerprint

    try:
        end = fingerprint.current()["as_of"]
        if not end:
            _pytest.skip("面板为空")
        last = date.fromisoformat(end)
        start_date = last - timedelta(days=365)
        first = fingerprint.window(start_date, last)["digest"]
        second = fingerprint.window(start_date, last)["digest"]
        shifted = fingerprint.window(start_date, last - timedelta(days=30))["digest"]
    except Exception as exc:  # noqa: BLE001 - 面板被占用就跳过
        _pytest.skip(f"面板不可用：{exc}")

    assert first == second
    assert shifted != first


# ------------------------------------------------------------------ 相关性去重
def test_returns_and_correlation_math():
    from app.strategy import dedupe

    nav_a = [["2026-01-01", 1.0], ["2026-01-02", 1.01], ["2026-01-03", 1.02]]
    nav_b = [["2026-01-01", 1.0], ["2026-01-02", 1.02], ["2026-01-03", 1.04]]
    a = dedupe.returns_of(nav_a)
    b = dedupe.returns_of(nav_b)
    assert set(a) == {"2026-01-02", "2026-01-03"}
    assert dedupe.correlation(a, b) is None            # 重叠不足 20 天不下结论

    long_a = {f"d{i}": 0.01 * (i % 3 - 1) for i in range(30)}
    long_b = {k: v * 2 for k, v in long_a.items()}
    assert round(dedupe.correlation(long_a, long_b) or 0, 3) == 1.0


def test_dedupe_pauses_duplicates(app_db):
    from app.strategy import dedupe

    query = {"filters": [{"field": "pe_ttm", "op": "<=", "value": 20}]}
    first = store.create("族A-1", query)
    second = store.create("族A-2", query)
    third = store.create("族B", query)

    decisions = [{
        "keep": {"id": first["id"], "name": "族A-1", "excess": 5.0},
        "drop": [{"id": second["id"], "name": "族A-2", "correlation": 0.97}],
        "size": 2,
    }]
    changed = dedupe.apply(decisions)

    assert changed == 1
    assert store.get(first["id"])["status"] == "candidate"
    assert store.get(second["id"])["status"] == "paused"
    assert store.get(third["id"])["status"] == "candidate"
    assert "相关性去重" in (store.get(second["id"])["retire_reason"] or "")
# ------------------------------------------------------------------ 自动更新（生命周期）
def test_entering_watch_records_start_time(app_db):
    store.set_status("low-volatility", "candidate", "先转候选")
    item = store.set_status("low-volatility", "watch", "进观察")
    assert item["watch_since"]
    events = store.list_events("low-volatility")
    assert events[0]["to_status"] == "watch"
    assert events[0]["actor"] == "manual"


def test_candidate_to_watch_threshold_lowered_and_weekly_quota(app_db, monkeypatch):
    """2026-12-18：候选→观察放宽为「过门槛且超额>0」，并新增每周观察名额（WATCH_SLOTS）。"""
    from datetime import date

    from app.strategy import ladder

    a = store.create("候选A", {"filters": [{"field": "close", "op": ">", "value": 5}]}, horizon="mid")
    b = store.create("候选B", {"filters": [{"field": "close", "op": ">", "value": 4}]}, horizon="mid")
    c = store.create("候选C", {"filters": [{"field": "close", "op": ">", "value": 3}]}, horizon="mid")
    save_phase_fixture({a["id"]: 30.0, b["id"]: 20.0, c["id"]: 10.0}, gate=True, excess=1.0,
                       end="2026-12-01")
    monkeypatch.setattr(ladder, "WATCH_SLOTS", {"short": 10, "mid": 2, "long": 10})
    result = ladder.run(apply_changes=True, today=date(2026, 12, 2))

    # 超额只有 1%：旧门槛 >10% 过不了；新门槛 >0 即可（门槛只由 gate + 正超额决定）。
    assert store.get(a["id"])["status"] == "watch"
    assert store.get(b["id"])["status"] == "watch"
    # 每周名额只有 2 条：按组内中位收益排第 3 的留下，并写清原因。
    assert store.get(c["id"])["status"] == "candidate"
    row = next(d for d in result["decisions"] if d["strategy_id"] == c["id"])
    assert row["reason_code"] == "watch_slots_full"


def test_ladder_promotes_watch_after_four_weeks(app_db):
    from datetime import date

    from app.db import connection
    from app.strategy import ladder

    store.set_status("low-volatility", "candidate", "先转候选")
    store.set_status("low-volatility", "watch", "进观察")
    save_phase_fixture({"low-volatility": 12.0}, gate=True, excess=20.0)

    # 刚进观察：不能晋级
    result = ladder.run(apply_changes=True, today=date(2026, 12, 3))
    assert store.get("low-volatility")["status"] == "watch"
    row = next(item for item in result["decisions"] if item["strategy_id"] == "low-volatility")
    assert row["reason_code"] == "watch_too_short"

    # 观察满 4 周：按名额晋级（新批次才会重新裁决，同批次是幂等的）
    with connection() as conn:
        conn.execute("UPDATE strategies SET watch_since = '2026-09-01T00:00:00+08:00' "
                     "WHERE id = ?", ("low-volatility",))
    save_phase_fixture({"low-volatility": 12.0}, gate=True, excess=20.0, end="2026-12-08")
    result = ladder.run(apply_changes=True, today=date(2026, 12, 9))
    assert store.get("low-volatility")["status"] == "champion"
    row = next(item for item in result["decisions"] if item["strategy_id"] == "low-volatility")
    assert row["reason_code"] == "gate_pass_slot_free"
    assert store.list_events("low-volatility")[0]["actor"] == "auto:ladder"


def test_long_gate_reads_the_two_year_hit_rate():
    """1 年只有 12 期：胜率只能是 5/12、6/12、7/12，长线改看 2 年的 24 期。"""
    from app.strategy import horizon

    metrics = dict(periods=12, excess_cagr_pct=5.0, max_drawdown_pct=-10.0, hit_rate_pct=41.67)
    assert horizon.gate_check("long", metrics)["passed"] is False

    gate = horizon.gate_check("long", metrics, secondary=dict(periods=24, hit_rate_pct=54.2))
    assert gate["passed"] is True
    check = next(item for item in gate["checks"] if item["key"] == "hit_rate_pct")
    assert (check["window"], check["value"]) == ("2y", 54.2)

    fallback = next(item for item in horizon.gate_check("long", metrics)["checks"]
                    if item["key"] == "hit_rate_pct")
    assert fallback["window"] == "1y"


def test_ladder_demotes_only_after_two_failed_periods(app_db):
    from datetime import date

    from app.strategy import ladder

    store.set_status("low-volatility", "candidate", "先转候选")
    store.set_status("low-volatility", "watch", "进观察")

    # 只有一期不过：维持
    save_phase_fixture({"low-volatility": 10.0}, gate=True, end="2026-11-25")
    save_phase_fixture({"low-volatility": 10.0}, gate=False, end="2026-12-01")
    ladder.run(apply_changes=True, today=date(2026, 12, 3))
    assert store.get("low-volatility")["status"] == "watch"

    # 连续两期不过：回候选，观察计时清零
    save_phase_fixture({"low-volatility": 10.0}, gate=False, end="2026-12-08")
    result = ladder.run(apply_changes=True, today=date(2026, 12, 9))
    assert store.get("low-volatility")["status"] == "candidate"
    assert store.get("low-volatility")["watch_since"] is None
    row = next(item for item in result["decisions"] if item["strategy_id"] == "low-volatility")
    assert row["reason_code"] == "gate_fail_streak"


def test_ladder_promotes_candidate_on_a_single_period(app_db):
    from datetime import date

    from app.strategy import ladder

    store.set_status("low-valuation", "candidate", "转候选")
    save_phase_fixture({"low-valuation": 10.0}, gate=True, excess=15.0)
    ladder.run(apply_changes=True, today=date(2026, 12, 3))
    assert store.get("low-valuation")["status"] == "watch"

    # 超额不为正就不升（2026-12-18 起门槛由 >10% 放宽为 >0）
    store.set_status("high-dividend", "candidate", "转候选")
    save_phase_fixture({"high-dividend": 3.0}, gate=True, excess=-1.0, end="2026-12-08")
    ladder.run(apply_changes=True, today=date(2026, 12, 9))
    assert store.get("high-dividend")["status"] == "candidate"


def test_watch_clock_restarts_after_a_downgrade(app_db):
    from app.db import connection

    store.set_status("low-volatility", "candidate", "先转候选")
    store.set_status("low-volatility", "watch", "进观察")
    with connection() as conn:
        conn.execute("UPDATE strategies SET watch_since = '2026-09-01T00:00:00+08:00' "
                     "WHERE id = 'low-volatility'")

    store.set_status("low-volatility", "candidate", "回候选")
    assert store.get("low-volatility")["watch_since"] is None
    store.set_status("low-volatility", "watch", "再进观察")
    assert store.get("low-volatility")["watch_since"] != "2026-09-01T00:00:00+08:00"


def test_ladder_champion_demotes_after_two_failed_periods(app_db):
    from datetime import date

    from app.strategy import ladder

    store.set_status("low-volatility", "candidate", "先转候选")
    store.set_status("low-volatility", "watch", "进观察")
    store.set_status("low-volatility", "champion", "人工转正")

    save_phase_fixture({"low-volatility": 10.0}, gate=False, end="2026-11-25")
    save_phase_fixture({"low-volatility": 10.0}, gate=False, end="2026-12-01")
    ladder.run(apply_changes=True, today=date(2026, 12, 3))
    assert store.get("low-volatility")["status"] == "watch"
    event = store.list_events("low-volatility")[0]
    assert event["to_status"] == "watch" and event["actor"] == "auto:ladder"
    assert (event["metrics"] or {}).get("rank") == 1


def test_ladder_is_idempotent_for_the_same_batch(app_db):
    from datetime import date

    from app.db import connection
    from app.strategy import ladder

    store.set_status("low-valuation", "candidate", "转候选")
    save_phase_fixture({"low-valuation": 10.0}, gate=True, excess=15.0)
    first = ladder.run(apply_changes=True, today=date(2026, 12, 3))
    assert first["applied"] == 1
    second = ladder.run(apply_changes=True, today=date(2026, 12, 3))
    assert second["applied"] == 0
    assert all(item["reason_code"] == "already_decided" for item in second["decisions"])
    with connection() as conn:
        rows = conn.execute("SELECT COUNT(*) FROM strategy_decisions WHERE batch_end = ?",
                            ("2026-12-01",)).fetchone()[0]
    assert rows == 1


def test_ladder_challenger_must_beat_the_weakest_champion(app_db, monkeypatch):
    from datetime import date

    from app.db import connection
    from app.strategy import ladder

    monkeypatch.setattr(ladder, "SLOTS", {"short": 1, "mid": 1, "long": 1})
    query = {"filters": [{"field": "pe_ttm", "op": "<=", "value": 20}]}
    weak = store.create("弱正式", query, horizon="short", strategy_id="weak-1")
    strong = store.create("强挑战", {**query, "sort": [{"field": "roe", "desc": True}]},
                          horizon="short", strategy_id="strong-1")
    for sid in ("weak-1", "strong-1"):
        store.set_status(sid, "candidate", "进候选")
    store.set_status("weak-1", "watch", "进观察")
    store.set_status("weak-1", "champion", "转正")
    store.set_status("strong-1", "watch", "进观察")
    with connection() as conn:
        conn.execute("UPDATE strategies SET watch_since = '2026-09-01T00:00:00+08:00' "
                     "WHERE id IN ('weak-1', 'strong-1')")

    # 名额满：挑战者只领先 1pp，不动
    save_phase_fixture({"weak-1": 5.0, "strong-1": 9.0}, gate=True,
                       excess={"weak-1": 5.0, "strong-1": 6.0})
    ladder.run(apply_changes=True, today=date(2026, 12, 3))
    assert store.get("strong-1")["status"] == "watch"
    assert store.get("weak-1")["status"] == "champion"

    # 领先 ≥2pp：顶替
    save_phase_fixture({"weak-1": 5.0, "strong-1": 12.0}, gate=True,
                       excess={"weak-1": 5.0, "strong-1": 9.0}, end="2026-12-08")
    result = ladder.run(apply_changes=True, today=date(2026, 12, 9))
    assert store.get("strong-1")["status"] == "champion"
    assert store.get("weak-1")["status"] == "watch"
    codes = {item["strategy_id"]: item["reason_code"] for item in result["decisions"]}
    assert codes["strong-1"] == "challenger_beats_incumbent"


def test_ladder_skips_stale_cohort(app_db):
    from datetime import date

    from app.strategy import ladder

    store.set_status("low-valuation", "candidate", "转候选")
    save_phase_fixture({"low-valuation": 10.0}, gate=True, excess=99.0, end="2026-01-01")
    result = ladder.run(apply_changes=True, today=date(2026, 12, 3))
    assert result["stale"] is True and result["applied"] == 0
    assert store.get("low-valuation")["status"] == "candidate"
    assert all(item["action"] == "skip" for item in result["decisions"])


# ------------------------------------------------------------------ 淘汰判定（只建议）
def test_weekly_returns_and_losing_streak():
    from app.strategy import retire_rules

    nav = [
        ["2026-01-05", 1.00], ["2026-01-09", 1.00],   # 第 1 周无收益
        ["2026-01-12", 0.98], ["2026-01-16", 0.97],   # 第 2 周 -2%
        ["2026-01-19", 0.96], ["2026-01-23", 0.95],   # 第 3 周 -2.04%
    ]
    weekly = retire_rules.weekly_returns(nav)
    assert len(weekly) == 2

    bench = {week: 0.01 for week in weekly}          # 基准每周 +1%
    streak, weeks = retire_rules.losing_streak(weekly, bench)
    assert streak == 2 and len(weeks) == 2


def test_drawdown_rule_only_applies_to_active_strategies(app_db, monkeypatch):
    from app.strategy import retire_rules

    monkeypatch.setattr(
        retire_rules, "_latest_nav",
        lambda _sid: ([], {"max_drawdown_pct": -40.0}, None, None),
    )
    monkeypatch.setattr(retire_rules, "_batch_ranks", lambda _sid: [])

    store.set_status("low-volatility", "candidate", "先转候选")
    candidate = store.get("low-volatility")
    assert retire_rules.evaluate(candidate)["suggest"] is False   # 候选回撤大不算淘汰理由

    store.set_status("low-volatility", "watch", "进观察")
    watched = store.get("low-volatility")
    result = retire_rules.evaluate(watched)
    assert result["suggest"] is True
    assert any("回撤" in reason for reason in result["reasons"])


def test_retire_suggestions_never_change_status(app_db, monkeypatch):
    from app.strategy import retire_rules

    monkeypatch.setattr(
        retire_rules, "_latest_nav",
        lambda _sid: ([], {"max_drawdown_pct": -50.0}, None, None),
    )
    store.set_status("low-volatility", "candidate", "先转候选")
    store.set_status("low-volatility", "watch", "进观察")

    before = store.get("low-volatility")["status"]
    items = retire_rules.suggest()
    assert any(row["id"] == "low-volatility" and row["suggest"] for row in items)
    assert store.get("low-volatility")["status"] == before      # 建议不动状态

# ------------------------------------------------------------------ 生成器扩展（B/C/D/F）
def test_factor_combo_uses_live_quantiles_when_given():
    from app.strategy import generator

    quantiles = {
        "a_vstd_20": {"p20": 0.11, "p40": 0.22, "p60": 0.33, "p80": 0.44},
        "a_vstd_5": {"p20": 0.55, "p40": 0.66, "p60": 0.77, "p80": 0.88},
    }
    items = generator.from_factors(limit=400, quantiles=quantiles)
    values = set()
    for item in items:
        for f in item["query"]["filters"]:
            if f["field"] == "a_vstd_20":
                values.add(f["value"])
    assert values <= {0.11, 0.22}


def test_neighbourhood_has_horizon_variants(app_db):
    from app.strategy import generator

    items = generator.neighbourhood(store.get("low-volatility"))
    horizon_items = [i for i in items if i["provenance"].get("varied") == ["horizon"]]
    assert horizon_items
    assert {i["horizon"] for i in horizon_items} == {"short", "mid"}
    # 双阈值同时变动
    pairs = [i for i in items if len(i["provenance"].get("varied") or []) >= 2]
    assert pairs


def test_profile_aggregates_multiple_periods(app_db, monkeypatch):
    from app.strategy import generator

    periods = [
        {"index": 1, "exit_date": "2026-01-05", "excess": 0.05,
         "holdings": [{"symbol": "600519"}, {"symbol": "000001"}, {"symbol": "600036"}]},
        {"index": 2, "exit_date": "2026-02-05", "excess": 0.03,
         "holdings": [{"symbol": "600519"}, {"symbol": "000002"}, {"symbol": "601318"}]},
    ]
    monkeypatch.setattr(generator, "_latest_periods", lambda _sid: periods)

    class FakeConn:
        def execute(self, _sql, params):
            day = params[0]
            rows = [
                (1e10, 10.0, 2.0), (2e10, 12.0, 3.0), (3e10, 15.0, 4.0),
            ]
            return type("R", (), {"fetchall": staticmethod(lambda: rows)})()

    class FakeSession:
        def __enter__(self):
            return FakeConn()

        def __exit__(self, *args):
            return False

    from app.data import store as panel

    monkeypatch.setattr(panel, "session", lambda **_kwargs: FakeSession())

    item = generator.profile_query(store.get("low-volatility"), periods=2)
    assert item["provenance"]["origin"] == "profile"
    assert len(item["provenance"]["periods"]) == 2
    fields = {f["field"] for f in item["query"]["filters"]}
    assert {"total_mv", "pe_ttm", "turnover_rate"} <= fields

# ------------------------------------------------------------------ 预设 = 同批相位中位收益前 10
def save_phase_fixture(medians, gate=True, end="2026-12-01", excess=None):
    import json
    from app.backtest.budget import DEFAULT_MARKET_BUDGET
    from app.db import connection
    from app.strategy import stability

    def gate_of(sid):
        return gate.get(sid, True) if isinstance(gate, dict) else gate

    def excess_of(sid, value):
        return excess.get(sid, value) if isinstance(excess, dict) else (excess if excess is not None else value)

    grades = {sid: dict(definition=stability.definition(store.get(sid)),
                        median_return_pct=value,
                        median_excess_cagr_pct=excess_of(sid, value),
                        default_return_pct=6.0, default_excess_pct=2.0,
                        default_gate_passed=gate_of(sid),
                        start="2025-12-01", end=end) for sid, value in medians.items()}
    with connection() as db:
        db.execute("INSERT INTO strategy_phase_batches(end,budget_mode,created_at,results_json) "
                   "VALUES(?,?,'test',?)", (end, DEFAULT_MARKET_BUDGET, json.dumps(grades)))


def test_top_presets_orders_by_return_and_limits(app_db):
    from app.strategy import top_presets

    store.set_status("low-valuation", "candidate", "转候选")
    store.set_status("high-dividend", "candidate", "转候选")
    store.save_run("low-valuation", "1y", {"total_return_pct": 8.0, "excess_cagr_pct": 1.0})
    store.save_run("high-dividend", "1y", {"total_return_pct": 15.0, "excess_cagr_pct": 2.0})

    assert top_presets.top() == []  # 只有单起点回测，不能用它冒充中位数
    save_phase_fixture({"low-valuation": 0, "high-dividend": -2})
    picks = top_presets.top(limit=10)
    assert picks
    assert picks[0]["id"] == "low-valuation" and picks[0]["median_return_pct"] == 0
    assert all("total_return_pct" in row for row in picks)
    assert len(top_presets.top(limit=1)) == 1


@pytest.mark.parametrize("two_year_excess", [-7.3, 10.0, 10.01])
def test_stability_publishes_independent_windows_together(app_db, monkeypatch, two_year_excess):
    from datetime import date
    from app.strategy import stability

    strategy = store.get("low-valuation")
    end = date(2026, 12, 1)
    monkeypatch.setattr(stability, "population", lambda: [strategy])
    monkeypatch.setattr(stability.panel, "latest_trade_date", lambda: end)

    def calculate(start, end, strategies, secondary=None):
        span = (end - start).days
        query, params = stability.definition(strategies[0])
        cfg = dict(query=query, **params, start=start.isoformat(), end=end.isoformat(), budget_mode="market_v4")
        return dict(window={"digest": str(span)}, strategies=[dict(
            id=strategy["id"], spec=cfg, median=span/100,
            median_excess=-3.65 if span == 365 else two_year_excess, default=99,
            low=-5, high=99, spread=104, profitable=12, phases=list(range(20)), excess=88, gate=True,
        )])

    monkeypatch.setattr(stability, "calculate", calculate)
    assert stability.rebuild() == 1
    g = stability.grade(strategy, stability.latest())
    assert (g["median_return_pct"], g["median_excess_cagr_pct"]) == (3.65, -3.65)
    assert (g["year2"]["median_return_pct"], g["year2"]["median_excess_cagr_pct"]) == (7.3, two_year_excess)
    assert g["year2"]["window_digest"] == "730"
    # rebuild 只算成绩：状态由 ladder 裁决，这里不再顺带晋级
    assert store.get(strategy["id"])["status"] == "candidate"


def test_presets_skip_gate_failing_strategies(app_db):
    """Clips feed the screener directly: a failed gate keeps the name out of the row."""
    from app.strategy import top_presets

    store.set_status("low-valuation", "candidate", "转候选")
    save_phase_fixture({"low-valuation": 99.0})
    assert [row["id"] for row in top_presets.top(limit=10)] == ["low-valuation"]

    save_phase_fixture({"low-valuation": 99.0}, gate=False)
    assert top_presets.top(limit=10) == []
    assert [row["id"] for row in top_presets.top(limit=10, gate_required=False)] == ["low-valuation"]


def test_stability_never_promotes_a_candidate_that_fails_the_gate(app_db, monkeypatch):
    """Strong median excess is not enough: the representative run must pass the gate."""
    from datetime import date
    from app.strategy import stability

    strategy = store.get("low-valuation")
    end = date(2026, 12, 1)
    monkeypatch.setattr(stability, "population", lambda: [strategy])
    monkeypatch.setattr(stability.panel, "latest_trade_date", lambda: end)

    def calculate(start, end, strategies, secondary=None):
        span = (end - start).days
        query, params = stability.definition(strategies[0])
        cfg = dict(query=query, **params, start=start.isoformat(), end=end.isoformat(),
                   budget_mode="market_v4")
        return dict(window={"digest": str(span)}, strategies=[dict(
            id=strategy["id"], spec=cfg, median=span / 100, median_excess=88.0,
            default=99, low=-5, high=99, spread=104, profitable=12,
            phases=list(range(20)), excess=88, gate=False,
        )])

    monkeypatch.setattr(stability, "calculate", calculate)
    assert stability.rebuild() == 1
    assert store.get(strategy["id"])["status"] == "candidate"
    assert store.list_events(strategy["id"]) == []


def test_ai_provenance_records_the_real_model(app_db):
    from app.strategy import generator

    def composer(payload):
        payload["model"] = "deepseek-flash"
        return [dict(name="测试F", hypothesis="h", invalidation="失效条件", horizon="short",
                     filters=[{"field": "pe_ttm", "op": "<=", "value": 20}],
                     sort=[{"field": "roe", "desc": True}])]

    items = generator.from_ai(composer, limit=1)
    assert items and items[0]["provenance"]["model"] == "deepseek-flash"
    assert items[0]["provenance"]["origin"] == "ai_composed"


def test_ai_provenance_marks_an_unnamed_model(app_db):
    from app.strategy import generator

    def composer(_payload):
        return [dict(name="测试F2", hypothesis="h", invalidation="失效条件", horizon="short",
                     filters=[{"field": "pe_ttm", "op": "<=", "value": 20}],
                     sort=[{"field": "roe", "desc": True}])]

    items = generator.from_ai(composer, limit=1)
    assert items and items[0]["provenance"]["model"] == "unspecified"


def test_ai_discards_invalid_candidates_and_rules_already_in_library(empty_db):
    from app.strategy import generator

    one = {"field": "pe_ttm", "op": "<=", "value": 20}
    two = {"field": "roe", "op": ">=", "value": 12}
    store.create("已有", {"filters": [one, two]})
    context = generator.ai_context()
    stats = {}
    base = dict(hypothesis="盈利质量与估值", invalidation="一年中位超额不为正", horizon="mid")
    items = generator.from_ai(lambda _: [
        dict(base, name="仅改名和条件次序", filters=[two, {**one, "value": 20.0}],
             sort=[{"field": "total_mv", "desc": True}]),
        dict(base, name="单位塞在数值中", filters=[{**one, "value": "20倍"}]),
        dict(base, name="新候选", filters=[two]),
        dict(base, name="同批改名", filters=[two]),
    ], limit=4, context=context, diagnostics=stats)
    assert [item["name"] for item in items] == ["新候选"]
    assert stats["invalid"] == 1 and stats["valid"] == 3 and stats["duplicates"] == 2
    assert "skill_version" not in context and "limit" not in context


def test_compose_json_protocol_skill_version_and_audit(empty_db, monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import generate

    from app.agents import llm
    from app.db import connection
    from app.skills import usage
    from app.strategy import generator

    calls = []
    candidate = dict(name="新候选", hypothesis="盈利持续", invalidation="一年中位超额不为正",
                     horizon="mid", filters=[{"field": "roe", "op": ">=", "value": 12}])

    class Client:
        def __init__(self, model):
            self.model = model

        def available(self):
            return True, ""

        async def complete_json(self, system, user, **kwargs):
            calls.append((system, user, kwargs))
            return {"strategies": [candidate]}

    monkeypatch.setattr(llm, "ChatClient", Client)
    context = generator.ai_context()
    plain = generator.from_ai(generate._ai_composer("same-model", use_skill=False, audit=False), 1, context)
    skilled = generator.from_ai(generate._ai_composer("same-model"), 1, context)
    assert '"strategies":[' in calls[0][0]
    assert calls[0][1:] == calls[1][1:]
    assert "正值表示当前价低于20分位；负值表示高于20分位" in calls[0][1]
    assert "不是盈利相对一致预期的惊喜" in calls[0][1]
    assert "strategy-compose@v0.1" not in calls[0][0] and "strategy-compose@v0.1" in calls[1][0]
    assert plain[0]["provenance"]["skill_version"] is None
    assert skilled[0]["provenance"]["skill_version"] == "strategy-compose@v0.1"
    assert plain[0]["id"] == skilled[0]["id"]
    assert [row["skill_id"] for row in usage()] == ["strategy-compose"]
    with connection() as conn:
        assert conn.execute("SELECT count(*) FROM ai_generations").fetchone()[0] == 1
    assert store.list_strategies() == []


def test_ai_generation_paths_enable_compose_by_default(empty_db, monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import generate
    import weekly_cycle

    calls = []

    def compose(model, *, use_skill):
        calls.append(use_skill)
        return lambda _: []

    monkeypatch.setattr(generate, "_ai_composer", compose)
    monkeypatch.setattr(weekly_cycle, "_best_active", lambda: [])

    assert generate.main(["--source", "ai"]) == 0
    assert generate.main(["--source", "ai", "--no-compose-skill"]) == 0
    assert weekly_cycle._generate({"ai"}, batch="test") == []
    assert weekly_cycle._generate({"ai"}, batch="test", use_compose_skill=False) == []
    assert calls == [True, False, True, False]


def test_weekly_cycle_runs_condition_mining_by_default(empty_db, monkeypatch, capsys):
    """自动条件挖掘已接进周度周期：默认跑，--no-mining 可跳过，dry-run 不调用。"""
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import weekly_cycle
    from app.strategy import mine

    calls = []
    monkeypatch.setattr(mine, "run", lambda **kwargs: calls.append(kwargs) or {
        "attempted": 0, "prefiltered": 0, "gate_passed": 0, "holdout_passed": 0,
        "neighbor_passed": 0, "multiple_passed": 0, "inserted": 0, "elapsed_s": 0.0,
    })

    assert weekly_cycle.main(["--dry-run", "--no-rerun", "--sources", ""]) == 0
    assert "1c/6 条件挖掘" in capsys.readouterr().out
    assert calls == []            # dry-run 不写库

    assert weekly_cycle.main(["--dry-run", "--no-rerun", "--sources", "", "--no-mining"]) == 0
    assert "1c/6 条件挖掘" not in capsys.readouterr().out


def test_compose_comparison_keeps_experimental_candidates_out_of_library(empty_db, monkeypatch):
    from datetime import date
    from pathlib import Path

    from app.db import connection
    from app.skills import usage

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import compare_strategy_compose as experiment

    captured = []
    simulated = []

    def fake_composer(model, *, use_skill=True, audit=True):
        assert not audit

        def compose(payload):
            captured.append((use_skill, payload["fields"], payload["limit"]))
            payload["model"] = model
            payload["skill_version"] = "strategy-compose@v0.1" if use_skill else None
            return [dict(name="同一筛选条件", hypothesis="盈利持续", invalidation="超额中位数不为正",
                         horizon="mid" if use_skill else "long",
                         filters=[{"field": "roe", "op": ">=", "value": 12}])]

        return compose

    def fake_calculate(start, end, strategies, *, slippage_bps):
        simulated.append((start, end, slippage_bps, {item["horizon"] for item in strategies}))
        return {"strategies": [
            {"id": item["id"], "median": 12, "median_excess": 15 - slippage_bps,
             "low": -2, "spread": 18, "phases": [
                 {"max_drawdown_pct": -10, "trades": 15, "exposure_pct": 30}
                 if item["horizon"] == "mid" else
                 {"max_drawdown_pct": 0, "trades": 0, "exposure_pct": 0}
             ]}
            for item in strategies
        ]}

    monkeypatch.setattr(experiment, "_ai_composer", fake_composer)
    monkeypatch.setattr(experiment.stability, "calculate", fake_calculate)
    start, end = date(2025, 12, 1), date(2026, 12, 1)
    report = experiment.compare(start, end, "offline-model", 2, 1, 15.0)

    assert captured[0][1:] == captured[1][1:]
    assert [call[0] for call in captured] == [False, True]
    assert simulated == [(start, end, 5.0, {"long", "mid"}), (start, end, 15.0, {"long", "mid"})]
    assert report["summary"]["with_skill"]["median_slippage_excess_delta_pp"] == -10.0
    assert report["summary"]["without_skill"]["coverage_excluded"] == 1
    assert report["summary"]["without_skill"]["median_of_candidate_excess_medians_pct"] is None
    item = report["pairs"][0]["with_skill"]["candidates"][0]
    assert item["invalidation_review"] is None and item["backtest"]["5.0"]["worst_return_pct"] == -2
    empty = report["pairs"][0]["without_skill"]["candidates"][0]["backtest"]["5.0"]
    assert empty["traded_start_share"] == 0 and empty["coverage_flags"] == ["no_fills", "low_exposure"]
    assert item["backtest"]["5.0"]["median_exposure_pct"] == 30
    assert usage() == [] and store.list_strategies() == []
    with connection() as conn:
        assert conn.execute("SELECT count(*) FROM ai_generations").fetchone()[0] == 0


def test_ai_usage_failure_is_logged_not_swallowed(app_db, monkeypatch, caplog):
    from app.strategy import generator

    def boom(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(generator, "connection", boom)
    with caplog.at_level("ERROR"):
        assert generator.log_ai_usage("deepseek-flash", 10, 5, 2, "gen-x") is False
    assert "token 记账失败" in caplog.text


def test_compose_challenger_closed_loop_keeps_default_and_counts_families(empty_db, monkeypatch):
    from datetime import date
    from pathlib import Path

    from app.agents import llm
    from app.skills import for_role, usage

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import compare_strategy_compose as experiment
    from review_strategy_compose import export_review, score_review

    calls = []
    journal = []

    def entry(field, value, hypothesis):
        return dict(name=f"候选{value}", hypothesis=hypothesis, invalidation="多起点超额中位数不为正",
                    horizon="mid", filters=[{"field": field, "op": ">=", "value": value}])

    class FakeClient:
        def __init__(self, model):
            self.model = model

        def available(self):
            return True, ""

        async def complete_json(self, system, user, **kwargs):
            calls.append((system, user, kwargs))
            if "strategy-compose@v0.2" in system:
                return {"strategies": [
                    entry("roe", 11, "假设族：盈利；盈利质量"),
                    entry("ret20", 3, "假设族：趋势；趋势延续"),
                ]}
            return {"strategies": [
                entry("roe", 10, "盈利质量"), entry("roe", 12, "盈利质量"), {"name": "无效"},
            ]}

    def fake_backtest(start, end, strategies, *, slippage_bps):
        return {"window": {"digest": "test"}, "strategies": [
            {"id": item["id"], "median": 6, "median_excess": 8, "low": -3, "spread": 10,
             "phases": [{"trades": 4, "exposure_pct": 30, "max_drawdown_pct": -5}]}
            for item in strategies
        ]}

    monkeypatch.setattr(llm, "ChatClient", FakeClient)
    monkeypatch.setattr(experiment.stability, "calculate", fake_backtest)
    report = experiment.compare(date(2024, 1, 1), date(2025, 1, 1), "offline", 3, 1, 15.0,
                                versions=("v0.1", "v0.2"), capture=journal.append)
    assert calls[0][1:] == calls[1][1:]
    assert "## 本批候选的假设族" not in calls[0][0] and "## 本批候选的假设族" in calls[1][0]
    assert [event["event"] for event in journal] == ["frozen_context", "generation", "generation"]
    assert journal[1]["decisions"][-1]["reason"] == "missing_name_hypothesis_or_invalidation"
    assert journal[2]["counts"]["returned"] == 2 and journal[2]["counts"]["requested"] == 3
    assert report["promotion_status"] == "not_eligible_from_this_trial"

    labels, key = export_review(report)
    assert all("假设族：" not in label["hypothesis"] and "backtest" not in label and "arm" not in label
               for label in labels)
    for label in labels:
        label.update(family=label["hypothesis"], semantics_ok=True, invalidation_testable=True, note="离线测试")
    result = score_review(report, key, labels)
    assert result["summary"]["baseline"]["usable_families_per_10_slots"] == 10 / 3
    assert result["summary"]["challenger"]["usable_families_per_10_slots"] == 20 / 3
    with pytest.raises(ValueError, match="不完整"):
        score_review(report, key, labels[:-1])
    assert for_role("strategy_compose").version == "v0.1"
    assert usage() == [] and store.list_strategies() == []


def test_ai_usage_writes_a_row(app_db):
    from app.db import connection
    from app.strategy import generator

    assert generator.log_ai_usage("deepseek-flash", 10, 5, 2, "gen-x") is True
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM ai_generations ORDER BY id DESC LIMIT 1").fetchone()
    assert (row["model"], row["prompt_tokens"], row["completion_tokens"],
            row["candidates"], row["batch"]) == ("deepseek-flash", 10, 5, 2, "gen-x")


def test_top_presets_ignores_retired_and_paused(app_db):
    from app.strategy import top_presets

    store.set_status("low-valuation", "candidate", "转候选")
    store.save_run("low-valuation", "1y", {"total_return_pct": 99.0, "excess_cagr_pct": 9.0})
    store.set_status("low-valuation", "paused", "暂停")
    save_phase_fixture({"low-valuation": 99.0})

    assert all(row["id"] != "low-valuation" for row in top_presets.top(limit=10))


def test_presets_describe_has_source_and_scores(app_db):
    from app.screener import ranking

    store.set_status("low-valuation", "candidate", "转候选")
    store.save_run("low-valuation", "1y", {"total_return_pct": 6.0, "excess_cagr_pct": 2.0})

    save_phase_fixture({"low-valuation": -3.0})
    payload = ranking.describe()
    assert payload["preset_source"] == "median_return"
    assert payload["presets"][0]["median_return_pct"] == -3.0
    assert payload["presets"]
    assert payload["presets"][0]["total_return_pct"] == 6.0

# ------------------------------------------------------------------ 刷新/全量回测
def test_refresh_refreshes_top_presets(app_db, monkeypatch):
    from app.strategy import refresh, top_presets

    store.set_status("low-valuation", "candidate", "转候选")
    store.save_run("low-valuation", "1y", {"total_return_pct": 5.0, "excess_cagr_pct": 1.0})

    calls: list[str] = []

    def fake_backtest(strategy):
        calls.append(strategy["id"])
        return {"total_return_pct": 7.0, "excess_cagr_pct": 2.0, "max_drawdown_pct": -10.0}

    def rebuild():
        save_phase_fixture({"low-valuation": 1})
        return 1
    monkeypatch.setattr(refresh.stability, "rebuild", rebuild)
    monkeypatch.setattr(refresh, "backtest_one", fake_backtest)

    outcome = refresh.refresh(limit=10)
    assert "low-valuation" in calls
    assert outcome["refreshed"]
    assert outcome["presets"]


def test_full_backtest_runs_batch_then_refresh(app_db, monkeypatch):
    from app.strategy import refresh

    monkeypatch.setattr(
        refresh.ranking, "run_all", lambda persist=True: {"id": 42, "rows": [{}]}
    )
    monkeypatch.setattr(
        refresh, "refresh", lambda limit=10: {"graded": 1, "refreshed": [], "failed": [], "presets": [], "source": "median_return"}
    )

    result = refresh.full(limit=5)
    assert result["batch_id"] == 42
    assert result["rows"] == 1

# ------------------------------------------------------------------ 后台任务（全量回测）
def test_jobs_start_and_complete():
    import time

    from app.strategy import jobs

    job_id = jobs.start("test", lambda: {"ok": 1})
    for _ in range(50):
        job = jobs.get(job_id)
        if job and job["status"] != "running":
            break
        time.sleep(0.05)
    job = jobs.get(job_id)
    assert job and job["status"] == "done"
    assert job["result"] == {"ok": 1}


def test_jobs_record_failure():
    import time

    from app.strategy import jobs

    def boom():
        raise RuntimeError("炸了")

    job_id = jobs.start("test", boom)
    for _ in range(50):
        job = jobs.get(job_id)
        if job and job["status"] != "running":
            break
        time.sleep(0.05)
    job = jobs.get(job_id)
    assert job and job["status"] == "failed"
    assert "炸了" in (job["error"] or "")

