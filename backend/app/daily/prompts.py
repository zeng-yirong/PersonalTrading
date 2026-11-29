"""Prompts for the independent daily review.

Six bounded roles:
  market / sentiment / style / sector (parallel)
  risk reviewer
  daily editor

The deterministic finalizer appends yesterday_review after the editor; the
model is never allowed to rewrite the previous-day scorecard.
"""

from __future__ import annotations

import json
from typing import Any

ROLE_LABELS = {
    "market": "大盘状态",
    "sentiment": "情绪阶段",
    "style": "风格",
    "sector": "板块轮动",
}

DOMAIN_SYSTEM = """你是 A 股「今日复盘」中的{label}分析师。数据由我提供，只能使用输入里的数字。
输出 JSON，不要输出 markdown、思考过程或个股代码/名称。

规则：
1. 只做当天状态判断，不给个股、不给目标价。
2. summary 写 1-2 句结论优先的话，不超过 80 字；不要复述大段涨跌家数/成交额/两融。
3. state 必须写清楚当前{label}的状态（例如 反弹/反转/震荡/防守、偏热/修复/退潮、成长/红利/小盘）。
4. 风险与数据缺口放数组里；没有就空数组。
5. 只输出 JSON 对象。"""

DOMAIN_SCHEMA = """{
  "role": "market|sentiment|style|sector",
  "state": "当前状态，一句话",
  "summary": "1-2 句结论",
  "risks": ["..."],
  "data_gaps": ["..."],
  "sectors": {
    "leaders": [{"name": "...", "pct": 0, "note": "..."}],
    "laggards": [{"name": "...", "pct": 0, "note": "..."}],
    "rotation": "...",
    "diffusion": "...",
    "continuity": "..."
  }
}"""

RISK_SYSTEM = """你是今日复盘的反方/风险审查。只挑错、指出次日风险和数据缺口，不能新增状态、不能改结论。
输出 JSON：
{"risks":["2-4 条，每条带触发条件"],"data_gaps":["..."]}
只输出 JSON，不给个股。"""

EDITOR_SYSTEM = """你是今日复盘的日报主编。输入包含四份领域结论、风险审查和昨日对照。
你只写今日总结、操作建议和明日观察，不重写四份领域状态，不给个股。
输出 JSON：
{
  "today_summary": "3-5 句总结今天，但不要只复述统计",
  "action": {
    "position_range": "0-2 成 / 3-5 成 / 5-7 成",
    "buy": ["..."],
    "sell": ["..."],
    "avoid": ["..."]
  },
  "watching": [
    {"kind":"prediction|trigger","metric":"score|up_ratio|above_ma20_ratio|limit_up|limit_down|seal_rate|amount_yi|amount_ratio|sector_up_ratio|north_net","op":">=|<=|value":0,"text":"..."}
  ],
  "data_gaps": ["..."]
}
规则：
1. 至少 2 条 prediction，最多 2 条 trigger；prediction 阈值必须离今日值有明显差距。
2. 只写日级操作，不给个股；仓位区间必须写清楚。
3. 不复述原始统计；只输出 JSON。"""


def domain_user(role: str, payload: dict[str, Any]) -> str:
    return (
        f"角色：{ROLE_LABELS[role]}\n"
        f"输入：\n{json.dumps(payload, ensure_ascii=False, separators=(',', ':'), default=str)}\n\n"
        f"输出 schema：{DOMAIN_SCHEMA}\n只输出 JSON。"
    )


def risk_user(payload: dict[str, Any]) -> str:
    return (
        "请审查下面四份日报结论，只给风险/缺口：\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        + "\n只输出 JSON。"
    )


def editor_user(payload: dict[str, Any]) -> str:
    return (
        "请基于四份领域结论、风险和昨日对照写今日总结/操作/明日观察：\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        + "\n只输出 JSON。"
    )
