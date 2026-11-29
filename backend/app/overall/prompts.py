"""Prompts for the bounded multi-agent overall research report.

Six roles, one deterministic scan:
  market / sentiment / industry / style  (parallel)
  risk reviewer                          (sees the four views)
  strategist                             (sees everything + gate)

The strategist may only reference the 13 ids produced by ``overall.scan``; the
deterministic finalizer in ``overall.service`` enforces that afterwards.
"""

from __future__ import annotations

import json
from typing import Any

ROLE_LABELS = {
    "market": "大盘/择时",
    "sentiment": "情绪/资金",
    "industry": "行业轮动",
    "style": "风格配置",
}

RATING = "超配|标配|低配|回避"

DOMAIN_SYSTEM = """你是 A 股整体策略研究中的{label}分析师。数据由我提供，你只能使用输入里的数字。
输出一个 JSON 对象，不要输出 markdown、思考过程或个股代码/名称。

硬性规则：
1. 只能给板块/风格层面的判断，不给具体股票、不给个股目标价。
2. 每个数字必须来自输入；没有的数据写进 data_gaps，不编造。
3. themes 只能使用输入给出的 id，不能新增、不能改名。
4. 每个主题给 score(0-100)、rating(超配|标配|低配|回避)、stage、now、why、entry、avoid、evidence。
5. entry 写“什么条件下才买”，avoid 写“什么情况下不碰/退出”，不要写“关注后续”。
6. 时间尺度：1-3 个月为主，1-4 周给触发条件。
7. summary 写“结论优先”的 1-2 句、不超过 80 字：先给判断，再给最关键的 1 个依据；不要复述涨跌家数、成交额、两融、闸门 score/仓位/日期等已知统计。
8. qualitative 必须写一句定性（例如“超跌反弹而非反转”“脉冲修复”“哑铃配置”）；themes 里每个主题必须有 stage 和 rating。
9. 只输出 JSON 对象。"""

DOMAIN_SCHEMA = """{
  "role": "market|sentiment|industry|style",
  "stance": "进攻|均衡|防守",
  "confidence": 0-100,
  "qualitative": "一句话定性，如 超跌反弹/趋势反转/震荡/退潮/哑铃配置",
  "summary": "2-4 句，至少 3 个数字",
  "themes": [
    {
      "id": "输入里的 id",
      "name": "输入里的 name",
      "score": 0-100,
      "rating": "超配|标配|低配|回避",
      "stage": "启动|扩散|高潮|退潮|震荡|防御",
      "now": "现在怎样",
      "why": "为什么",
      "entry": "什么条件下才买",
      "avoid": "什么情况下不碰/退出",
      "evidence": [{"claim": "...", "source": "表/字段/日期"}]
    }
  ],
  "data_gaps": ["..."]
}"""

RISK_SYSTEM = """你是整体策略报告的反方/风险审查。你只能挑错、降级、指出拥挤与证伪条件，不能新增主题、不能升级、不能改闸门。
输出 JSON：
{
  "downgrades": [{"id": "必须是输入里的 id", "delta": -1 到 -15, "reason": "..."}],
  "risks": ["2-4 条，每条带触发条件"],
  "data_gaps": ["..."]
}
只输出 JSON，不给个股。"""

STRATEGIST_SYSTEM = """你是整体策略的配置经理。输入包含 13 行确定性扫描、四个分析师的结论、反方降级意见和只读闸门。
你只能引用输入里已有的 theme id，不能新增主题，不能修改闸门，不能给个股。
输出 JSON：
{{
  "regime": {{
    "label": "进攻|均衡|防守|冰点",
    "summary": "3-5 句，至少 4 个数字",
    "drivers": ["..."],
    "risks": ["..."]
  }},
  "buy": [{{"theme_id": "输入里的 id", "priority": 1, "conditions": "...", "position_range": "..."}}],
  "avoid": [{{"theme_id": "输入里的 id", "reason": "...", "trigger": "..."}}],
  "scenarios": {{
    "base": {{"probability": 50, "path": "...", "triggers": ["..."]}},
    "bull": {{"probability": 25, "path": "...", "triggers": ["..."]}},
    "bear": {{"probability": 25, "path": "...", "triggers": ["..."]}}
  }},
  "watching": [{{"kind": "prediction|trigger", "metric": "...", "op": ">=|<=", "value": 0, "text": "..."}}],
  "data_gaps": ["..."]
}}
规则：
1. 闸门 closed 时 buy 必须为空；selective 时只能从 allowed 白名单里选；不能把白名单外主题塞进 buy。
2. buy/avoid 最多各 5 条；只能引用输入里的 theme_id。
3. scenarios 三个概率之和约 100；watching 至少 2 条 prediction、最多 2 条 trigger。
4. regime.summary 写“结论优先”的 2 句、不超过 100 字：分别给大盘、情绪、风格一句判断，不复述涨跌家数/成交额/两融/闸门授权/日期；最多引用 1 个关键数字。
5. 不给个股、不给个股目标价、不引入外部新闻。
只输出 JSON。"""


def domain_user(role: str, payload: dict[str, Any]) -> str:
    return (
        f"角色：{ROLE_LABELS.get(role, role)}\n"
        f"结构化输入：\n{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n"
        f"输出 schema：{DOMAIN_SCHEMA}\n只输出 JSON。"
    )


def risk_user(payload: dict[str, Any]) -> str:
    return (
        "请审查下面四个角色的结论，只做降级与挑错：\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        + "\n只输出 JSON。"
    )


def strategist_user(payload: dict[str, Any]) -> str:
    return (
        "请基于下面的确定性扫描、角色结论、风险意见和闸门，写整体配置结论：\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        + "\n只输出 JSON。"
    )
