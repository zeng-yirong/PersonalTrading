"""个股推演深度模式的判断诊断（只读）。

回答两个问题，不调用模型、不改 skill：

1. 评审样本到底有多少个**独立**上下文，T+5/T+20 覆盖多少；
2. “判断差”是研究主管方向错，还是方向对但交易员/风控把仓位压成 0。

数据只来自 ``agent_runs`` / ``agent_messages`` / ``agent_reviews``。
"""

from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from typing import Any, Optional

from app.db import connection


def _json(raw: Any, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def _direction(value: Any, leaning: Any = None) -> Optional[int]:
    """1 看多 / -1 看空 / 0 中性 / None 无判断。"""
    text = str(value or "")
    if any(token in text for token in ("偏多", "看多", "买入", "增持", "多头")):
        return 1
    if any(token in text for token in ("偏空", "看空", "卖出", "减持", "空头")):
        return -1
    if any(token in text for token in ("中性", "观望", "无法评估", "数据不足")):
        return 0
    try:
        score = float(leaning)
    except (TypeError, ValueError):
        return None
    if score > 5:
        return 1
    if score < -5:
        return -1
    return 0


def _action(value: Any) -> str:
    text = str(value or "")
    if "批准" in text:
        return "批准"
    if "否决" in text:
        return "否决"
    if "观望" in text:
        return "观望"
    return "未评估"


def _number(value: Any) -> Optional[float]:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def parse_record(run: dict[str, Any], messages: list[dict[str, Any]]) -> dict[str, Any]:
    """把一条 run + 已存消息压成诊断行。"""
    analysts: list[dict[str, Any]] = []
    debate = {"bull": 0, "bear": 0}
    manager: dict[str, Any] = {}
    trader: dict[str, Any] = {}
    risk: list[Any] = []
    risk_manager: dict[str, Any] = {}
    for message in messages:
        node = str(message.get("node") or "")
        payload = _json(message.get("payload_json"), {})
        if node.startswith("analyst_"):
            analysts.append(
                {
                    "node": node,
                    "stance": payload.get("stance"),
                    "score": _number(payload.get("score")),
                    "confidence": _number(payload.get("confidence")),
                }
            )
        elif node in {"bull", "bear"}:
            debate[node] += 1
        elif node == "research_manager":
            manager = payload if isinstance(payload, dict) else {}
        elif node == "trader":
            trader = payload if isinstance(payload, dict) else {}
        elif node == "risk":
            risk = payload if isinstance(payload, list) else []
        elif node == "risk_manager":
            risk_manager = payload if isinstance(payload, dict) else {}

    verdict = _json(run.get("verdict"), {})
    direction = _direction(
        manager.get("verdict") or manager.get("winner"), manager.get("leaning_score"),
    )
    final_action = run.get("action") or risk_manager.get("decision") or trader.get("action")
    final_position = _number(run.get("position_pct"))
    if final_position is None:
        final_position = _number(risk_manager.get("final_position_pct"))
        if final_position is None:
            final_position = _number(trader.get("position_pct"))
    d5_return = _number(run.get("d5_return"))
    d5_excess = _number(run.get("d5_excess"))
    d20_return = _number(run.get("d20_return"))
    d20_excess = _number(run.get("d20_excess"))
    as_of = str(run.get("as_of") or run.get("entry_date") or run.get("started_at") or "")[:10]
    return {
        "run_id": run.get("id"),
        "has_review": bool(run.get("review_id")),
        "symbol": run.get("symbol"),
        "name": run.get("name"),
        "as_of": as_of,
        "entry_date": run.get("entry_date"),
        "status": run.get("status"),
        "model": run.get("model"),
        "rounds": run.get("rounds"),
        "skill_version": run.get("skill_version"),
        "analysts": analysts,
        "analyst_score_mean": round(statistics.fmean(
            item["score"] for item in analysts if item["score"] is not None
        ), 2) if any(item["score"] is not None for item in analysts) else None,
        "bull_rounds": debate["bull"],
        "bear_rounds": debate["bear"],
        "rm_verdict": manager.get("verdict") or manager.get("winner"),
        "rm_leaning": _number(manager.get("leaning_score")),
        "direction": direction,
        "trader_action": trader.get("action"),
        "trader_position": _number(trader.get("position_pct")),
        "risk_votes": [
            {
                "persona": item.get("persona"),
                "position": _number(item.get("position_advice_pct")),
                "verdict": item.get("verdict"),
            }
            for item in risk if isinstance(item, dict)
        ] if isinstance(risk, list) else [],
        "final_action": final_action,
        "action_class": _action(final_action),
        "final_position": final_position,
        "conviction": _number(run.get("conviction")),
        "d5_return": d5_return, "d5_excess": d5_excess,
        "d20_return": d20_return, "d20_excess": d20_excess,
        "run_decision": verdict.get("decision"),
    }


def load_records(limit: Optional[int] = None) -> list[dict[str, Any]]:
    with connection() as db:
        rows = db.execute(
            "SELECT r.*, v.run_id AS review_id, v.action, v.position_pct, v.conviction,"
            "v.entry_date, v.d5_return, v.d5_excess, v.d20_return, v.d20_excess"
            " FROM agent_runs r LEFT JOIN agent_reviews v ON v.run_id = r.id"
            " ORDER BY r.id" + (" DESC LIMIT ?" if limit else ""),
            (int(limit),) if limit else (),
        ).fetchall()
        messages: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for message in db.execute(
            "SELECT run_id,node,payload_json FROM agent_messages ORDER BY id"
        ):
            messages[message["run_id"]].append(dict(message))
    return [parse_record(dict(row), messages.get(row["id"], [])) for row in rows]


def dedupe(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """同一 symbol + as_of 只留最新一条有评审的 run；重复数单独记录。"""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        groups[(str(record["symbol"]), str(record["as_of"]))].append(record)
    kept: list[dict[str, Any]] = []
    dropped = 0
    for items in groups.values():
        reviewed = [item for item in items if item["has_review"]]
        pool = reviewed or items
        chosen = max(pool, key=lambda item: int(item["run_id"] or 0))
        chosen = dict(chosen)
        chosen["duplicate_runs"] = len(items) - 1
        chosen["position_values"] = sorted({
            item["final_position"] for item in items if item["final_position"] is not None
        })
        chosen["action_values"] = sorted({str(item["action_class"]) for item in items})
        chosen["direction_values"] = sorted({
            item["direction"] for item in items if item["direction"] is not None
        })
        kept.append(chosen)
        dropped += len(items) - 1
    kept.sort(key=lambda item: (str(item["as_of"]), str(item["symbol"])))
    return kept, dropped


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    kept, dropped = dedupe(records)
    reviewed = [item for item in kept if item["has_review"]]
    with_d5 = [item for item in reviewed if item["d5_return"] is not None]
    with_d20 = [item for item in reviewed if item["d20_return"] is not None]

    directional: dict[str, Any] = {}
    for horizon in ("d5", "d20"):
        rows = [
            item for item in reviewed
            if item["direction"] in (1, -1) and item.get(f"{horizon}_return") is not None
        ]
        correct = [
            item for item in rows
            if (item["direction"] > 0) == (float(item[f"{horizon}_return"]) > 0)
        ]
        long_rows = [item for item in rows if item["direction"] > 0]
        short_rows = [item for item in rows if item["direction"] < 0]
        directional[horizon] = {
            "claims": len(rows),
            "correct": len(correct),
            "hit_rate": round(len(correct) / len(rows), 3) if rows else None,
            "long": len(long_rows),
            "short": len(short_rows),
            "long_correct": sum(
                1 for item in long_rows if float(item[f"{horizon}_return"]) > 0
            ),
            "short_correct": sum(
                1 for item in short_rows if float(item[f"{horizon}_return"]) < 0
            ),
        }

    approved = [item for item in reviewed if item["action_class"] == "批准"]
    rejected = [item for item in reviewed if item["action_class"] == "否决"]
    observed = [item for item in reviewed if item["d5_return"] is not None]
    approved_zero = [
        item for item in approved if (item["final_position"] or 0) <= 0
    ]
    conflict = [
        item for item in reviewed
        if item["direction"] is not None
        and (
            (item["direction"] > 0 and item["action_class"] == "否决")
            or (
                item["direction"] < 0
                and item["action_class"] == "批准"
                and (item["final_position"] or 0) > 0
            )
        )
    ]
    weighted: dict[str, Any] = {}
    all_reviewed = [item for item in records if item["has_review"]]
    for horizon in ("d5", "d20"):
        values = [
            (item["final_position"] or 0) / 100.0 * float(item[f"{horizon}_excess"])
            for item in all_reviewed
            if item.get(f"{horizon}_excess") is not None and (item["final_position"] or 0) > 0
        ]
        weighted[horizon] = {
            "n": len(values),
            "mean_pct": round(statistics.fmean(values), 3) if values else None,
            "scope": "run_level_includes_duplicates",
        }
    all_reviewed_positions = [
        item["final_position"] for item in all_reviewed if item["final_position"] is not None
    ]

    readiness = {
        "unique_contexts": len(kept),
        "unique_reviewed": len(reviewed),
        "with_d5": len(with_d5),
        "with_d20": len(with_d20),
        "blocks": len({str(item["as_of"]) for item in reviewed}),
        "symbols": len({str(item["symbol"]) for item in reviewed}),
        "enough_for_promotion": len(reviewed) >= 30 and len(with_d20) >= 30,
        "reason": (
            "可进入配对评估"
            if len(reviewed) >= 30 and len(with_d20) >= 30
            else f"独立评审 {len(reviewed)}/30，T+20 {len(with_d20)}/30"
        ),
    }
    return {
        "runs": len(records),
        "duplicate_runs": dropped,
        "kept": kept,
        "reviewed": reviewed,
        "approved": approved,
        "rejected": rejected,
        "approved_zero": approved_zero,
        "direction_execution_conflict": conflict,
        "observed_d5": observed,
        "directional": directional,
        "weighted": weighted,
        "readiness": readiness,
        "actions": dict(Counter(item["action_class"] for item in reviewed)),
        "positions": {
            "positive": sum(1 for item in reviewed if (item["final_position"] or 0) > 0),
            "zero": sum(1 for item in reviewed if (item["final_position"] or 0) <= 0),
            "all_runs": {
                "positive": sum(1 for value in all_reviewed_positions if value > 0),
                "zero": sum(1 for value in all_reviewed_positions if value <= 0),
                "values": all_reviewed_positions,
            },
        },
        "rm_directions": dict(Counter(item["direction"] for item in reviewed)),
    }


def render_markdown(result: dict[str, Any]) -> str:
    readiness = result["readiness"]
    lines = [
        "# 个股推演深度模式：判断 vs 执行诊断（只读）",
        "",
        "- 不调用模型、不改 skill、不写库；只读 `agent_runs` / `agent_messages` / `agent_reviews`",
        f"- 共 {result['runs']} 条 run，去重后 {readiness['unique_contexts']} 个上下文；"
        f"重复 run {result['duplicate_runs']} 条",
        f"- 有评审 {readiness['unique_reviewed']} 个；T+5 {readiness['with_d5']} 个；"
        f"T+20 {readiness['with_d20']} 个；覆盖 {readiness['blocks']} 个日期、"
        f"{readiness['symbols']} 个标的",
        f"- 样本结论：**{readiness['reason']}**",
        "",
        "## 结论",
        "",
    ]
    if not readiness["enough_for_promotion"]:
        lines += [
            "当前**不足以**判断 `equity-desk` 该不该进化：独立样本和 T+20 都不够。",
            "在这个样本上改 prompt，只会拟合 T+5 噪音。",
        ]
    else:
        lines += [
            "样本量已够，可以进入决策层 A/B；但仍建议只改 1–2 条规则，并预注册主指标。",
        ]
    if result["approved_zero"]:
        lines += [
            "",
            f"- **代表仓位为 0 的批准上下文：{len(result['approved_zero'])} 个**。"
            "这不等于所有 run 都是 0 仓；`600519 / 2026-11-20` 同一上下文还有 10–35% 的重复运行。"
            "因此不能把 0 仓直接算成方向错误。",
        ]
    if result["direction_execution_conflict"]:
        lines += [
            f"- **方向与执行冲突：{len(result['direction_execution_conflict'])} 条**。"
            "先看这些案例，再决定是改交易员/风控 skill，还是改辩论/研究主管。",
        ]
    varied = [
        item for item in result["kept"]
        if len(set(item.get("position_values") or [])) > 1
    ]
    if varied:
        lines += [
            "",
            f"- **同一上下文仓位不一致：{len(varied)} 个**。"
            "模型重复运行本身就会给出 0–35% 的不同仓位；诊断不能用一条 run 代表整个上下文。",
        ]

    lines += [
        "",
        "## 方向命中（研究主管）",
        "",
        "| 窗口 | 有效声明 | 命中 | 命中率 | 看多/命中 | 看空/命中 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for horizon in ("d5", "d20"):
        item = result["directional"][horizon]
        lines.append(
            f"| {horizon} | {item['claims']} | {item['correct']} | "
            f"{item['hit_rate'] if item['hit_rate'] is not None else '—'} | "
            f"{item['long']}/{item['long_correct']} | {item['short']}/{item['short_correct']} |"
        )

    lines += [
        "",
        "## 执行状态",
        "",
        f"- 动作分布：{result['actions']}",
        f"- 最终仓位（去重代表）：正仓 {result['positions']['positive']} 条，"
        f"0 仓 {result['positions']['zero']} 条；"
        f"全部 run：正仓 {result['positions']['all_runs']['positive']} 条，"
        f"0 仓 {result['positions']['all_runs']['zero']} 条",
        f"- 研究主管方向：{result['rm_directions']}",
        f"- 仓位加权超额（run 级、含重复，仅正仓）：T+5 {result['weighted']['d5']}；"
        f"T+20 {result['weighted']['d20']}",
        "",
        "## 去重后的上下文",
        "",
        "| run | 标的 | as_of | 研究主管 | 动作 | 最终仓位 | 该上下文仓位取值 | T+5 | T+20 | 重复 run |",
        "|---:|---|---|---|---|---:|---|---:|---:|---:|",
    ]
    for item in result["kept"]:
        lines.append(
            "| {run} | {symbol} | {as_of} | {rm} | {action} | {pos} | "
            "{values} | {d5} | {d20} | {dup} |".format(
                run=item["run_id"], symbol=item["symbol"], as_of=item["as_of"],
                rm=item["rm_verdict"] or "—", action=item["action_class"],
                pos="—" if item["final_position"] is None else f"{item['final_position']:.1f}%",
                values=", ".join(f"{value:.1f}%" for value in item["position_values"]) or "—",
                d5="—" if item["d5_return"] is None else f"{item['d5_return']:.2f}%",
                d20="—" if item["d20_return"] is None else f"{item['d20_return']:.2f}%",
                dup=item["duplicate_runs"],
            )
        )

    if result["approved_zero"]:
        lines += ["", "## 批准但 0 仓的案例", ""]
        for item in result["approved_zero"]:
            values = ", ".join(f"{value:.1f}%" for value in item["position_values"])
            lines.append(
                f"- run {item['run_id']} / {item['symbol']} / {item['as_of']}："
                f"研究主管 {item['rm_verdict'] or '—'}，动作 {item['action_class']}，"
                f"代表仓位 {item['final_position']}%；该上下文全部仓位 {values or '—'}；T+5 "
                f"{item['d5_return'] if item['d5_return'] is not None else '—'}%"
            )
    debates = [
        (item["bull_rounds"], item["bear_rounds"]) for item in result["reviewed"]
    ]
    lines += [
        "",
        "## 阶段计数",
        "",
        "| 阶段 | 结果 |",
        "|---|---|",
        f"| 分析师平均分 | {[item['analyst_score_mean'] for item in result['reviewed']]} |",
        f"| 多空辩论轮次 | {debates} |",
        f"| 研究主管方向 | {result['rm_directions']} |",
        f"| 最终动作 | {result['actions']} |",
        "",
        "> 本报告只做诊断；不判断哪条 prompt 应改，也不发布任何版本。",
    ]
    return "\n".join(lines) + "\n"
