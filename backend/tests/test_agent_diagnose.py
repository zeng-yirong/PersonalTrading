"""深度模式诊断：阶段解析、去重和判断/执行区分。"""

from __future__ import annotations

from app.agents import diagnose


def _run(**overrides):
    run = {
        "id": 1, "symbol": "600519", "name": "贵州茅台", "status": "ok",
        "model": "m", "rounds": 1, "as_of": "2026-11-20", "skill_version": "equity-desk@v0.1",
        "verdict": "{}", "action": "调整后批准", "position_pct": 20.0, "conviction": 70.0,
        "entry_date": "2026-11-20", "d5_return": -1.0, "d5_excess": -2.0,
        "d20_return": None, "d20_excess": None, "review_id": 1,
    }
    run.update(overrides)
    return run


def _messages():
    return [
        {
            "node": "analyst_fundamental",
            "payload_json": '{"stance":"中性","score":10,"confidence":60}',
        },
        {"node": "bull", "payload_json": '{"thesis":"看多"}'},
        {"node": "bear", "payload_json": '{"thesis":"看空"}'},
        {"node": "research_manager", "payload_json": '{"verdict":"偏空","leaning_score":-20}'},
        {"node": "trader", "payload_json": '{"action":"观望","position_pct":0}'},
        {"node": "risk", "payload_json": '[{"persona":"激进","position_advice_pct":10}]'},
        {"node": "risk_manager", "payload_json": '{"decision":"调整后批准","final_position_pct":20}'},
    ]


def test_parse_record_extracts_stages_and_direction():
    record = diagnose.parse_record(_run(), _messages())
    assert record["direction"] == -1
    assert record["rm_verdict"] == "偏空"
    assert record["final_action"] == "调整后批准"
    assert record["action_class"] == "批准"
    assert record["final_position"] == 20.0
    assert record["bull_rounds"] == 1 and record["bear_rounds"] == 1
    assert record["analyst_score_mean"] == 10.0


def test_dedupe_keeps_position_variance():
    first = diagnose.parse_record(_run(id=1, position_pct=0.0), _messages())
    second = diagnose.parse_record(_run(id=2, position_pct=20.0), _messages())
    kept, dropped = diagnose.dedupe([first, second])

    assert dropped == 1
    assert len(kept) == 1
    assert kept[0]["run_id"] == 2
    assert kept[0]["position_values"] == [0.0, 20.0]
    assert kept[0]["duplicate_runs"] == 1


def test_summarize_flags_approved_zero_and_direction():
    records = [
        diagnose.parse_record(
            _run(id=1, position_pct=0.0, d5_return=5.0, d5_excess=6.0), _messages()
        ),
        diagnose.parse_record(_run(id=2, symbol="000001", position_pct=20.0, d5_return=-2.0,
                                   d5_excess=-3.0), _messages()),
    ]
    result = diagnose.summarize(records)

    assert result["readiness"]["unique_reviewed"] == 2
    assert result["readiness"]["enough_for_promotion"] is False
    assert len(result["approved_zero"]) == 1
    assert result["directional"]["d5"]["claims"] == 2
    assert result["directional"]["d5"]["correct"] == 1
    assert result["positions"]["all_runs"]["positive"] == 1


def test_render_markdown_reports_sample_gap():
    result = diagnose.summarize([diagnose.parse_record(_run(), _messages())])
    text = diagnose.render_markdown(result)

    assert "不足以" in text
    assert "T+20" in text
    assert "判断 vs 执行" in text
