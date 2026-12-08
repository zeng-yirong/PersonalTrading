"""P8-0 经验记忆：抽取、去重、as-of、影子召回不注入。"""

from __future__ import annotations

import copy
import json

import pytest

from app.agents import experience
from app.config import settings
from app.db import connection, init_db


@pytest.fixture()
def app_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()


@pytest.mark.asyncio
async def test_evaluation_endpoint_returns_both_groups(app_db):
    from app.routers.experiences import experience_evaluation

    result = await experience_evaluation(limit=25)
    groups = experience.evaluation(limit=25)
    assert result["preflight"] == experience.preflight()
    assert result["shadow"] == groups["shadow"]
    assert result["injected"] == groups["injected"]
    assert result["injected"]["precision_pct"] is None


def _context(
    day: str,
    *,
    industry: str = "白酒",
    index_20d: float = -5.0,
    rsi: float = 55.0,
    gap: float = -1.0,
) -> dict:
    return {
        "as_of": day,
        "profile": {
            "symbol": "600519",
            "industry": industry,
            "board": "主板",
            "asset_type": "stock",
        },
        "market": {
            "benchmarks": [
                {"name": "沪深300", "ts_code": "000300.SH", "return_20d": index_20d}
            ]
        },
        "technical": {"rsi14": rsi, "close_vs_ma20_pct": gap},
        "price": {"drawdown_from_high": -8.0, "return_20d": -2.0},
        "regime": {"breadth": {"limit_up": 30, "limit_down": 10}},
    }


def _seed(
    conn,
    run_id: int,
    symbol: str,
    day: str,
    *,
    position: float,
    ret20: float,
    outcome: str,
    ctx: dict,
    d20_date: str = "2026-12-18",
) -> None:
    conn.execute(
        "INSERT INTO agent_runs(id, symbol, name, status, model, rounds, started_at, as_of, "
        "context_json, verdict) VALUES(?, ?, ?, 'ok', 'fake', 1, ?, ?, ?, ?)",
        (
            run_id,
            symbol,
            symbol,
            f"{day}T18:00:00+08:00",
            day,
            json.dumps(ctx, ensure_ascii=False),
            json.dumps(
                {"decision": "批准", "final_position_pct": position}, ensure_ascii=False
            ),
        ),
    )
    conn.execute(
        "INSERT INTO agent_reviews(run_id, symbol, name, action, position_pct, conviction, "
        "entry_date, entry_price, d20_date, d20_return, d20_excess, outcome, updated_at) "
        "VALUES(?, ?, ?, '批准', ?, 60, ?, 10.0, ?, ?, ?, ?, ?)",
        (
            run_id,
            symbol,
            symbol,
            position,
            day,
            d20_date,
            ret20,
            ret20 - 1,
            outcome,
            "2026-12-18T18:00:00+08:00",
        ),
    )


def test_extract_merges_same_pattern_and_is_idempotent(app_db):
    with connection() as conn:
        _seed(conn, 1, "600519", "2026-11-20", position=30, ret20=-5, outcome="看多/错误", ctx=_context("2026-11-20"))
        _seed(conn, 2, "000001", "2026-11-21", position=25, ret20=-3, outcome="看多/错误", ctx=_context("2026-11-21"))
        _seed(conn, 3, "000858", "2026-11-22", position=40, ret20=-6, outcome="看多/错误", ctx=_context("2026-11-22"))

    result = experience.extract()
    assert result["created"] == 1
    assert result["merged"] == 2
    assert result["skipped"] == 0
    assert result["reconciled"] == 0

    cards = experience.list_experiences()
    assert len(cards) == 1
    card = cards[0]
    assert card["status"] == "candidate"
    assert card["scope"] == "market"
    assert card["evidence_count"] == 3
    assert card["confidence"] == 70
    assert card["as_of"] == "2026-12-18"

    again = experience.extract()
    assert again["created"] == 0
    assert again["merged"] == 0
    assert again["skipped"] == 3
    assert again["reconciled"] == 0
    assert experience.list_experiences()[0]["evidence_count"] == 3


def test_recall_is_as_of_bounded_and_candidates_are_not_used(app_db):
    with connection() as conn:
        _seed(conn, 1, "600519", "2026-11-20", position=30, ret20=-5, outcome="看多/错误", ctx=_context("2026-11-20"))
    experience.extract()

    features = experience.features_from_context(_context("2026-12-20"))
    assert features["index_20d"] == -5.0

    # 候选卡永不进入正常召回
    assert experience.recall(features, as_of="2026-12-20") == []
    assert len(experience.recall(features, as_of="2026-12-20", include_candidate=True)) == 1
    # 经验在 12-18 才学到，12-17 不可见
    assert experience.recall(features, as_of="2026-12-17", include_candidate=True) == []


def test_shadow_recall_logs_without_touching_context(app_db):
    with connection() as conn:
        _seed(conn, 1, "600519", "2026-11-20", position=30, ret20=-5, outcome="看多/错误", ctx=_context("2026-11-20"))
    experience.extract()
    with connection() as conn:
        conn.execute("UPDATE experiences SET status = 'active'")

    ctx = _context("2026-12-20")
    before = copy.deepcopy(ctx)
    assert experience.shadow_recall(99, ctx) == 1
    assert ctx == before

    rows = experience.recalls(run_id=99)
    assert len(rows) == 1
    assert rows[0]["injected"] == 0
    assert rows[0]["status"] == "active"

    # 重复影子召回不产生重复行
    experience.shadow_recall(99, ctx)
    assert len(experience.recalls(run_id=99)) == 1


def test_strong_tape_and_overbought_patterns(app_db):
    with connection() as conn:
        _seed(
            conn,
            1,
            "600519",
            "2026-11-20",
            position=0,
            ret20=4,
            outcome="空仓/错误",
            ctx=_context("2026-11-20", index_20d=5.0),
        )
        _seed(
            conn,
            2,
            "000001",
            "2026-11-21",
            position=20,
            ret20=-4,
            outcome="看多/错误",
            ctx=_context("2026-11-21", index_20d=0.0, rsi=70.0, gap=4.0),
        )
    result = experience.extract()
    assert result["created"] == 2
    scopes = {(item["scope"], item["scope_key"]) for item in experience.list_experiences()}
    assert scopes == {("market", "strong_tape_miss"), ("decision", "chase_overbought")}


def test_match_requires_every_feature(app_db):
    assert experience.match({"index_20d_lte": -3}, {"index_20d": -5})
    assert not experience.match({"index_20d_lte": -3}, {})
    assert not experience.match({"rsi14_gte": 65, "close_vs_ma20_gte": 3}, {"rsi14": 70})
    assert experience.match(
        {"rsi14_gte": 65, "close_vs_ma20_gte": 3}, {"rsi14": 70, "close_vs_ma20": 4}
    )


def test_status_gate_requires_evidence_and_reason(app_db):
    with connection() as conn:
        _seed(conn, 1, "600519", "2026-11-20", position=30, ret20=-5, outcome="看多/错误", ctx=_context("2026-11-20"))
        _seed(conn, 2, "000001", "2026-11-21", position=25, ret20=-3, outcome="看多/错误", ctx=_context("2026-11-21"))
    experience.extract()
    card = experience.list_experiences()[0]

    with pytest.raises(ValueError, match="证据不足"):
        experience.change_status(card["id"], "active", "人工确认")

    with connection() as conn:
        _seed(conn, 3, "000858", "2026-11-22", position=40, ret20=-6, outcome="看多/错误", ctx=_context("2026-11-22"))
    experience.extract()
    card = experience.list_experiences()[0]
    assert card["evidence_count"] == 3 and card["can_activate"] is True

    with pytest.raises(ValueError, match="必须写理由"):
        experience.change_status(card["id"], "active", "")

    active = experience.change_status(card["id"], "active", "3 条独立复盘")
    assert active is not None and active["status"] == "active"

    features = experience.features_from_context(_context("2026-12-20"))
    assert len(experience.recall(features, as_of="2026-12-20")) == 1

    with pytest.raises(ValueError, match="必须写理由"):
        experience.change_status(card["id"], "retired", "")
    retired = experience.change_status(card["id"], "retired", "后续两次反证")
    assert retired is not None and retired["status"] == "retired"
    assert experience.recall(features, as_of="2026-12-20") == []


def test_status_transition_whitelist(app_db):
    with connection() as conn:
        _seed(conn, 1, "600519", "2026-11-20", position=30, ret20=-5, outcome="看多/错误", ctx=_context("2026-11-20"))
    experience.extract()
    card = experience.list_experiences()[0]

    with pytest.raises(ValueError, match="未知状态"):
        experience.change_status(card["id"], "bogus", "x")
    assert experience.change_status(card["id"], "candidate", "noop") is not None

    with connection() as conn:
        conn.execute("UPDATE experiences SET status = 'retired'")
    with pytest.raises(ValueError, match="不允许"):
        experience.change_status(card["id"], "active", "想复活但证据不够")


def test_feedback_updates_hits_and_auto_retires(app_db):
    with connection() as conn:
        for run_id, day in ((1, "2026-11-20"), (2, "2026-11-21"), (3, "2026-11-22")):
            _seed(
                conn,
                run_id,
                f"60000{run_id}",
                day,
                position=30,
                ret20=-5,
                outcome="看多/错误",
                ctx=_context(day),
            )
    experience.extract()
    card = experience.list_experiences()[0]
    experience.change_status(card["id"], "active", "3 条独立复盘")

    experience.shadow_recall(1, _context("2026-12-20"))
    first = experience.feedback()
    assert first["judged"] == 1 and first["hits"] == 1 and first["misses"] == 0
    assert experience.list_experiences()[0]["hits"] == 1
    assert experience.feedback()["judged"] == 0

    with connection() as conn:
        _seed(conn, 4, "000001", "2026-11-23", position=30, ret20=3, outcome="看多/正确", ctx=_context("2026-11-23"))
        _seed(conn, 5, "000858", "2026-11-24", position=30, ret20=2, outcome="看多/正确", ctx=_context("2026-11-24"))
    experience.shadow_recall(4, _context("2026-12-20"))
    experience.shadow_recall(5, _context("2026-12-20"))
    second = experience.feedback()
    assert second["judged"] == 2 and second["misses"] == 2 and second["retired"] == 1
    retired = experience.list_experiences()[0]
    assert retired["status"] == "retired"
    assert retired["misses"] == 2
    assert "自动反证" in (retired["status_reason"] or "")
    assert experience.recall(
        experience.features_from_context(_context("2026-12-20")), as_of="2026-12-20"
    ) == []


def test_t5_candidate_matures_into_t20_without_double_counting(app_db):
    with connection() as conn:
        for run_id, day in ((1, "2026-11-20"), (2, "2026-11-21"), (3, "2026-11-22")):
            _seed(
                conn,
                run_id,
                f"60000{run_id}",
                day,
                position=30,
                ret20=-5,
                outcome="看多/错误",
                ctx=_context(day),
            )
        conn.execute(
            "UPDATE agent_reviews SET d20_date=NULL, d20_return=NULL, d20_excess=NULL, "
            "outcome='待验证', d5_date='2026-12-04', d5_return=-5, d5_excess=-3"
        )
    experience.extract(horizon=5)
    card = experience.list_experiences()[0]
    assert card["evidence_count"] == 3
    assert card["mature_evidence"] == 0
    assert card["can_activate"] is False
    with pytest.raises(ValueError, match="T\\+20 证据不足"):
        experience.change_status(card["id"], "active", "T+5 还不能确认")

    with connection() as conn:
        conn.execute(
            "UPDATE agent_reviews SET d20_date='2026-12-18', d20_return=-5, "
            "d20_excess=-4, outcome='看多/错误'"
        )
    experience.extract(horizon=20)
    card = experience.list_experiences()[0]
    assert card["evidence_count"] == 3
    assert card["mature_evidence"] == 3
    assert card["can_activate"] is True


def test_strategy_and_factor_failures_become_archive_cards(app_db):
    with connection() as conn:
        conn.execute(
            "INSERT INTO strategies(id,name,query_json,params_json,source,status,created_at,horizon) "
            "VALUES('s1','测试弱势策略','{}','{}','preset','watch','2026-12-05','mid')"
        )
        conn.execute(
            "INSERT INTO strategy_runs(strategy_id,window,start,end,metrics_json,created_at) "
            "VALUES('s1','2y','2024-12-04','2026-12-04',?,'2026-12-05')",
            (
                json.dumps(
                    {
                        "trades": 30,
                        "excess_cagr_pct": -5.0,
                        "max_drawdown_pct": -35.0,
                        "hit_rate_pct": 40.0,
                    }
                ),
            ),
        )
        conn.execute(
            "INSERT INTO factor_runs(created_at,spec_json,summary_json) "
            "VALUES('2026-12-05',?,?)",
            (
                json.dumps({"end": "2026-12-05"}),
                json.dumps(
                    {
                        "out_of_sample_period": {"end": "2026-12-05"},
                        "factors": [
                            {
                                "name": "fd_test",
                                "label": "测试因子",
                                "ic_mean": 0.10,
                                "out_of_sample": {"ic_mean": -0.06, "passed": False},
                            }
                        ],
                    }
                ),
            ),
        )

    strategy = experience.extract_strategy()
    factor = experience.extract_factors()
    assert strategy["created"] == 1
    assert factor["created"] == 1
    cards = {item["source"]: item for item in experience.list_experiences()}
    assert cards["strategy"]["status"] == "candidate"
    assert cards["factor"]["status"] == "candidate"
    assert "策略" in cards["strategy"]["lesson"]
    assert "样本外" in cards["factor"]["lesson"]
    # Archive cards intentionally use a trigger that decision features cannot match.
    assert experience.recall(
        experience.features_from_context(_context("2026-12-20")), as_of="2026-12-20"
    ) == []


def test_strategy_card_keeps_identity_when_metrics_change(app_db):
    with connection() as conn:
        conn.execute(
            "INSERT INTO strategies(id,name,query_json,params_json,source,status,created_at,horizon) "
            "VALUES('s2','滚动策略','{}','{}','preset','watch','2026-12-05','mid')"
        )
        conn.execute(
            "INSERT INTO strategy_runs(strategy_id,window,start,end,metrics_json,created_at) "
            "VALUES('s2','2y','2024-12-04','2026-12-04',?,'2026-12-05')",
            (json.dumps({"trades": 30, "excess_cagr_pct": -5.0,
                         "max_drawdown_pct": -35.0, "hit_rate_pct": 40.0}),),
        )
    experience.extract_strategy()
    first = experience.list_experiences(source="strategy")
    assert len(first) == 1 and first[0]["evidence_count"] == 1

    with connection() as conn:
        conn.execute(
            "INSERT INTO strategy_runs(strategy_id,window,start,end,metrics_json,created_at) "
            "VALUES('s2','2y','2024-12-05','2026-12-05',?,'2026-12-06')",
            (json.dumps({"trades": 31, "excess_cagr_pct": -8.0,
                         "max_drawdown_pct": -40.0, "hit_rate_pct": 30.0}),),
        )
    result = experience.extract_strategy()
    cards = experience.list_experiences(source="strategy")
    assert result["merged"] == 1
    assert len(cards) == 1
    assert cards[0]["evidence_count"] == 2
    assert "-8.0" not in cards[0]["lesson"]


def test_t20_correct_retires_t5_only_candidate(app_db):
    with connection() as conn:
        for run_id, day in ((1, "2026-11-20"), (2, "2026-11-21"), (3, "2026-11-22")):
            _seed(conn, run_id, f"60000{run_id}", day, position=30, ret20=-5,
                  outcome="看多/错误", ctx=_context(day))
        conn.execute(
            "UPDATE agent_reviews SET d20_date=NULL, d20_return=NULL, d20_excess=NULL, "
            "outcome='待验证', d5_date='2026-12-04', d5_return=-5, d5_excess=-3"
        )
    experience.extract(horizon=5)
    assert experience.list_experiences()[0]["mature_evidence"] == 0

    with connection() as conn:
        conn.execute(
            "UPDATE agent_reviews SET d20_date='2026-12-18', d20_return=5, "
            "d20_excess=4, outcome='看多/正确'"
        )
    result = experience.extract(horizon=20)
    card = experience.list_experiences()[0]
    assert result["reconciled"] == 1
    assert card["status"] == "retired"
    assert card["evidence_count"] == 0
    assert "T+20 证伪" in (card["status_reason"] or "")


def test_evaluation_separates_shadow_and_injected(app_db):
    with connection() as conn:
        for run_id, day in ((1, "2026-11-20"), (2, "2026-11-21"), (3, "2026-11-22")):
            _seed(conn, run_id, f"60000{run_id}", day, position=30, ret20=-5,
                  outcome="看多/错误", ctx=_context(day))
    experience.extract()
    card = experience.list_experiences()[0]
    experience.change_status(card["id"], "active", "3 条独立复盘")
    experience.shadow_recall(1, _context("2026-12-20"))
    with connection() as conn:
        conn.execute("UPDATE experience_recalls SET injected = 1 WHERE run_id = 1")
    result = experience.evaluation()
    assert result["shadow"]["recalls"] == 0
    assert result["injected"]["recalls"] == 1
    assert result["injected"]["precision_pct"] == 100.0


def test_recall_topic_matches_industry_only(app_db):
    for ref in (1, 2, 3):
        experience.upsert_card(
            scope="industry",
            scope_key="白酒",
            trigger={"index_20d_lte": 3},
            lesson="白酒弱扩张期优先现金流龙头",
            action={"sector": "prefer_leader"},
            evidence={"kind": "review", "ref_id": ref, "horizon": 20},
            source="review",
            as_of="2026-11-27",
            fingerprint_key="industry:baijiu",
        )
    card = experience.list_experiences()[0]
    experience.change_status(card["id"], "active", "3 条行业复盘")

    assert len(experience.recall_topic("白酒行业还能拿吗", as_of="2026-12-20")) == 1
    assert experience.recall_topic("银行", as_of="2026-12-20") == []


def test_details_include_evidence(app_db):
    with connection() as conn:
        _seed(conn, 1, "600519", "2026-11-20", position=30, ret20=-5, outcome="看多/错误", ctx=_context("2026-11-20"))
    experience.extract()
    card = experience.list_experiences()[0]

    detail = experience.details(card["id"])
    assert detail is not None
    assert detail["lesson"] == card["lesson"]
    assert detail["evidence"][0]["ref_id"] == 1
    assert detail["evidence"][0]["kind"] == "review"


def test_render_labels_caps_and_keeps_conflicts(app_db):
    cards = [
        {
            "id": index,
            "as_of": "2026-12-18",
            "evidence_count": 3,
            "lesson": "逆风期应降仓" if index == 1 else "逆风期可加仓",
        }
        for index in (1, 2)
    ]
    block = experience.render(cards, max_chars=300)
    assert block.startswith("【经验（不是事实）】")
    assert "逆风期应降仓" in block and "逆风期可加仓" in block
    assert len(block) <= 300

    many = [
        {"id": i, "as_of": "2026-12-18", "evidence_count": 3, "lesson": "教训" * 60}
        for i in range(8)
    ]
    capped = experience.render(many, max_chars=200)
    assert len(capped) <= 200
    assert "【经验（不是事实）】" in capped


def test_demo_seed_and_clear(app_db):
    first = experience.seed_demo()
    assert len(first) == 4
    assert {item["status"] for item in first} == {"candidate", "active"}
    assert len(experience.list_experiences()) == 4

    features = experience.features_from_context(_context("2026-11-27", index_20d=2.0))
    active = experience.recall(features, as_of="2026-11-27")
    assert len(active) == 2
    assert all(item["status"] == "active" for item in active)

    again = experience.seed_demo()
    assert len(again) == 4
    assert len(experience.list_experiences()) == 4

    assert experience.clear_demo() == 4
    assert experience.list_experiences() == []
    assert experience.recall(features, as_of="2026-11-27") == []


def test_shadow_precision_and_graduation(app_db):
    with connection() as conn:
        for run_id, day in ((1, "2026-11-20"), (2, "2026-11-21"), (3, "2026-11-22")):
            _seed(
                conn,
                run_id,
                f"60000{run_id}",
                day,
                position=30,
                ret20=-5,
                outcome="看多/错误",
                ctx=_context(day),
            )
    experience.extract()
    card = experience.list_experiences()[0]
    experience.change_status(card["id"], "active", "3 条独立复盘")

    for run_id in (1, 2, 3):
        experience.shadow_recall(run_id, _context("2026-12-20"))

    payload = experience.evaluation()
    assert payload["recalls"] == 3
    assert payload["judged"] == 3
    assert payload["hits"] == 3
    assert payload["precision_pct"] == 100.0
    assert payload["coverage_pct"] == 100.0

    retired = experience.graduate(card["id"], "guard", "连续 5 次验证有效")
    assert retired is not None
    assert retired["status"] == "retired"
    assert retired["graduated_to"] == "guard"

    with connection() as conn:
        _seed(
            conn,
            4,
            "600519",
            "2026-11-23",
            position=0,
            ret20=4,
            outcome="空仓/错误",
            ctx=_context("2026-11-23", index_20d=5.0),
        )
    experience.extract()
    candidate = next(item for item in experience.list_experiences() if item["id"] != card["id"])
    with pytest.raises(ValueError, match="只有 active"):
        experience.graduate(candidate["id"], "guard", "x")
