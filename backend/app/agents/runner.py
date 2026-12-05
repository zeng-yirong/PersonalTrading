"""Run the research team and stream what happens.

``stream_research`` is the only entry point: it builds the context from the local
panel, runs the graph, yields one event per state change, persists every node
payload, and finishes with a markdown report. The HTTP layer turns that generator
into SSE; the CLI turns it into progress lines.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from typing import Any, AsyncIterator, Optional

from app.agents import context as ctxmod
from app.agents import experience
from app.agents import guards
from app.agents import store as agent_store
from app.agents.graph import NODE_LABELS, build_graph
from app.agents.llm import ChatClient
from app.agents.nodes import normalise_trader
from app.config import settings
from app.services.symbols import normalize_code
from app import skills

DISCLAIMER = (
    "目标价、期望收益与买卖动作均为模型基于本地面板的推算，不保证准确；"
    "全部内容仅供个人研究使用，据此操作风险自担。"
)


def _price(value: Any) -> Optional[float]:
    """Parse a price the model wrote as a number, '1480 元' or '数据不足'."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        match = re.search(r"\d+(?:\.\d+)?", value.replace(",", ""))
        if match:
            return float(match.group())
    return None


def build_plan(proposal: dict[str, Any], last_close: Optional[float]) -> dict[str, Any]:
    """Turn the trader's target/stop into expected return and reward/risk.

    The percentages are computed here, not by the model, so the report cannot
    disagree with itself about what a target price implies.
    """
    target = _price(proposal.get("target_price"))
    stop = _price(proposal.get("stop_price"))
    close = float(last_close) if last_close else None
    plan: dict[str, Any] = {
        "target_price": target,
        "stop_price": stop,
        "expected_return_pct": None,
        "downside_pct": None,
        "reward_risk": None,
        "stop_distance_pct": None,
        "risk_budget_pct": _price(proposal.get("risk_budget_pct")),
        "max_loss_pct": None,
        "risk_budget_ok": None,
        "price_scenarios": proposal.get("price_scenarios"),
    }
    if target and close:
        plan["expected_return_pct"] = round((target / close - 1) * 100, 2)
    if stop and close:
        plan["downside_pct"] = round((stop / close - 1) * 100, 2)
    if stop and close:
        plan["stop_distance_pct"] = round(abs((stop / close - 1) * 100), 2)
    if target and stop and close and close > stop:
        plan["reward_risk"] = round((target - close) / (close - stop), 2)
    position = _price(proposal.get("position_pct"))
    if position is not None and plan["stop_distance_pct"] is not None:
        plan["max_loss_pct"] = round(position / 100.0 * plan["stop_distance_pct"], 2)
    if plan["risk_budget_pct"] is not None and plan["max_loss_pct"] is not None:
        plan["risk_budget_ok"] = plan["max_loss_pct"] <= plan["risk_budget_pct"] + 0.05
    return plan


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "—"
    if isinstance(value, (int, float)):
        return f"{value:,.{digits}f}"
    return str(value)


def build_evidence(ctx: dict[str, Any]) -> list[dict[str, str]]:
    """A compact “value → table/field → as-of” map for the report header and UI."""
    price = ctx.get("price") or {}
    valuation = ctx.get("valuation") or {}
    fundamental = ctx.get("fundamental") or {}
    flow = ctx.get("flow") or {}
    sentiment = ctx.get("sentiment") or {}
    regime = ctx.get("regime") or {}
    sector = (ctx.get("sector") or {}).get("peer") or {}
    events = ctx.get("events") or {}
    attention = ctx.get("attention") or {}
    as_of = str(ctx.get("as_of") or "")

    rows: list[dict[str, str]] = []

    def add(label: str, value: str, source: str, date: str | None = None) -> None:
        rows.append(
            {
                "label": label,
                "value": value,
                "source": source,
                "as_of": str(date or as_of or "—")[:10],
            }
        )

    add(
        "收盘价",
        f"{_fmt(price.get('last_close'))} 元",
        "daily.close",
        price.get("trade_date"),
    )
    add(
        "均线 / 动量",
        f"MA20 {_fmt((ctx.get('technical') or {}).get('ma20'))}，"
        f"RSI14 {_fmt((ctx.get('technical') or {}).get('rsi14'), 1)}",
        "daily.close → MA/MACD/RSI/BOLL 计算",
    )
    add(
        "估值",
        f"PE(TTM) {_fmt(valuation.get('pe_ttm'))}，PB {_fmt(valuation.get('pb'))}",
        "daily_basic.pe_ttm / daily_basic.pb",
        valuation.get("as_of"),
    )
    add(
        "财务",
        f"ROE {_fmt(fundamental.get('roe'))}%，营收同比 {_fmt(fundamental.get('revenue_yoy'))}%，"
        f"净利同比 {_fmt(fundamental.get('profit_yoy'))}%",
        "fina_indicator_vip / income_vip",
        fundamental.get("report_period"),
    )
    add(
        "资金",
        f"20 日主力净流入 {_fmt(flow.get('net_mf_amount_20d'), 0)} 万元，"
        f"融资变化 {_fmt(flow.get('margin_change_20d_pct'))}%",
        "moneyflow / margin_detail",
        flow.get("as_of"),
    )
    add(
        "情绪",
        f"90 日涨停 {_fmt(sentiment.get('limit_up_90d'), 0)} 次，"
        f"龙虎榜 {_fmt(sentiment.get('lhb_count_90d'), 0)} 次",
        "limit_list_d / top_list / hsgt_top10",
    )
    benchmarks = (regime.get("indices") or [])
    benchmark = next((item for item in benchmarks if item.get("name") == "沪深300"), None)
    if benchmark:
        add(
            "大盘",
            f"沪深300 近 20 日 {_fmt(benchmark.get('return_20d'))}%",
            "index_daily / limit_list_d / margin_detail",
            regime.get("as_of"),
        )
    if sector:
        add(
            "同业",
            f"{sector.get('industry')} 中位 PE {_fmt(sector.get('median_pe_ttm'))}，"
            f"本股 {_fmt(sector.get('own_pe_ttm'))}",
            "sw_daily / symbols.industry",
        )
    add(
        "事件",
        f"业绩预告 {(events.get('forecasts') or [{}])[0].get('type') or '无记录'}，"
        f"解禁 {(events.get('lockup_90d') or {}).get('count', 0)} 批",
        "forecast_vip / dividend / share_float / stk_holdertrade",
        events.get("as_of"),
    )
    hot = (attention.get("hot") or {}).get("同花顺") or {}
    add(
        "热度",
        f"同花顺热榜 {hot.get('rank') or '—'}",
        "ths_hot / dc_hot / limit_cpt_list",
        attention.get("as_of"),
    )
    memory = ctx.get("memory") or []
    if memory:
        add(
            "历史结论",
            f"{len(memory)} 条（仅对照，不是今日事实）",
            "agent_runs / agent_reviews / memory_fts",
        )
    return rows


def _as_confidence(value: Any) -> Optional[int]:
    """把模型给的 0–100 把握程度收成整数；缺省/非法一律 None（不写 0）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(round(max(0.0, min(100.0, number))))


def final_confidence(
    proposal: dict[str, Any], verdict: dict[str, Any]
) -> tuple[Optional[int], Optional[str]]:
    """最终置信度：风控负责人 confidence → 交易员 conviction → 未给出。"""
    for source, value in (
        ("风控负责人", (verdict or {}).get("confidence")),
        ("交易员", (proposal or {}).get("conviction")),
    ):
        number = _as_confidence(value)
        if number is not None:
            return number, source
    return None, None


def build_report(state: dict[str, Any], ctx: dict[str, Any], usage: dict[str, int]) -> str:
    profile = ctx["profile"]
    price = ctx["price"]
    consensus = state.get("consensus") or {}
    proposal = state.get("proposal") or {}
    verdict = state.get("verdict") or {}
    analyses = state.get("analyses") or {}
    debate = state.get("debate") or []
    risks = state.get("risk_reviews") or []
    errors = state.get("errors") or []
    plan = build_plan(proposal, price.get("last_close"))
    experience_count = len(ctx.get("experience") or [])

    lines = [
        f"# {profile['name']}（{profile['symbol']}）多智能体研究",
        "",
        f"> 截止 {ctx['as_of']} ｜ 收盘 {_fmt(price['last_close'])} ｜ "
        f"模型 `{state.get('model', '')}` ｜ 辩论 {state.get('rounds', 0)} 轮 ｜ "
        f"调用 {usage.get('calls', 0)} 次 / {usage.get('total_tokens', 0)} tokens"
        + (f" ｜ 技能 `{state.get('skill_version')}`" if state.get("skill_version") else "")
        + (f" ｜ 经验 {experience_count} 条" if experience_count else ""),
        "",
        "> 本报告不读取实际持仓；分仓位建议按空仓 / 轻仓 / 重仓三种假设给出。",
        "",
        "## 结论",
        "",
    ]
    if consensus:
        lines.append(
            f"**{consensus.get('verdict', '—')}**（倾向分 {consensus.get('leaning_score', '—')}，"
            f"置信 {consensus.get('confidence', '—')}）—— {consensus.get('reasoning', '')}"
        )
    else:
        lines.append("研究主管未能给出结论。")
    if verdict:
        lines.extend(
            [
                "",
                f"**风控裁定：{verdict.get('decision', '—')}**，最终仓位 "
                f"{verdict.get('final_position_pct', '—')}%；{verdict.get('rationale', '')}",
            ]
        )
    confidence, confidence_source = final_confidence(proposal, verdict)
    lines.append("")
    if confidence is None:
        lines.append("**最终置信度：未给出**")
    else:
        lines.append(f"**最终置信度：{confidence}/100（来源：{confidence_source}）**")

    lines.extend(["", "## 分析师观点", "", "| 角色 | 立场 | 评分 | 置信 | 核心判断 |", "|---|---|---:|---:|---|"])
    for role, payload in analyses.items():
        lines.append(
            f"| {payload.get('label', role)} | {payload.get('stance', '—')} | "
            f"{payload.get('score', '—')} | {payload.get('confidence', '—')} | "
            f"{str(payload.get('summary', '')).replace('|', '/')} |"
        )
    if not analyses:
        lines.append("| （无） | — | — | — | — |")

    if debate:
        lines.extend(["", "## 多空辩论", ""])
        for entry in debate:
            payload = entry.get("payload") or {}
            label = "多头" if entry["role"] == "bull" else "空头"
            lines.append(f"### {label} · 第 {entry.get('round')} 轮（信心 {payload.get('conviction', '—')}）")
            lines.append(f"- **主张**：{payload.get('thesis', '—')}")
            for item in payload.get("evidence") or []:
                lines.append(f"- 证据：{item}")
            for item in payload.get("rebuttals") or []:
                lines.append(f"- 回应「{item.get('target', '')}」：{item.get('rebuttal', '')}")
            lines.append(f"- **证伪条件**：{payload.get('invalidation', '—')}")
            lines.append("")

    if consensus.get("key_disagreements"):
        lines.extend(["### 真正的分歧点", ""])
        for item in consensus["key_disagreements"]:
            lines.append(f"- {item}")
        lines.append("")

    lines.extend(["## 交易员草案（基准）", ""])
    if proposal:
        lines.extend(
            [
                f"- 动作：**{proposal.get('action', '—')}**，仓位 {proposal.get('position_pct', '—')}%，"
                f"信心 {proposal.get('conviction', '—')}",
                f"- 理由：{proposal.get('rationale', '—')}",
                f"- 入场区间：{proposal.get('entry_zone', '—')}",
                f"- 失效条件：{proposal.get('stop_condition', '—')}",
                f"- 周期：{proposal.get('horizon', '—')}",
                f"- 改变信号：{proposal.get('what_would_change_my_mind', '—')}",
            ]
        )
    else:
        lines.append("交易员未给出草案。")

    lines.extend(["", "## 目标与赔率（推算）", ""])
    if plan.get("target_price") or plan.get("stop_price"):
        if plan.get("target_price"):
            expected = plan.get("expected_return_pct")
            suffix = f"（较收盘 {expected:+.2f}%）" if expected is not None else ""
            lines.append(f"- 目标价：**{_fmt(plan['target_price'])} 元**{suffix}")
        else:
            lines.append("- 目标价：模型未给出（数据不足）")
        if plan.get("stop_price"):
            downside = plan.get("downside_pct")
            suffix = f"（较收盘 {downside:+.2f}%）" if downside is not None else ""
            lines.append(f"- 止损价：{_fmt(plan['stop_price'])} 元{suffix}")
        else:
            lines.append("- 止损价：模型未给出（数据不足）")
        if plan.get("reward_risk") is not None:
            lines.append(f"- 赔率：{plan['reward_risk']:.2f} : 1（潜在空间 / 潜在亏损）")
            if plan["reward_risk"] < 1.5:
                lines.append("- 赔率不足 1.5:1，按交易员规则本应观望，请以风控裁定为准。")
        lines.append("")
    else:
        lines.append("交易员没有给出目标价与止损价（可能判定数据不足）。")

    lines.extend(["", "## 风险预算", ""])
    if plan.get("risk_budget_pct") is not None:
        budget_note = ""
        if plan.get("risk_budget_ok") is True:
            budget_note = "（预算内）"
        elif plan.get("risk_budget_ok") is False:
            budget_note = "（超预算，应下调仓位或收紧止损）"
        lines.append(
            f"- 单笔最大亏损预算：计划仓位的 **{_fmt(plan['risk_budget_pct'])}%**；"
            f"按仓位 {_fmt(proposal.get('position_pct'))}%、止损距 "
            f"{_fmt(plan.get('stop_distance_pct'))}% 计，最大亏损约 "
            f"**{_fmt(plan.get('max_loss_pct'))}%**（计划仓位口径）{budget_note}"
        )
    else:
        lines.append("- 交易员未给出 risk_budget_pct，无法校验单笔最大亏损。")

    scenarios = proposal.get("price_scenarios")
    lines.extend(["", "## 多情景目标（推算）", ""])
    if isinstance(scenarios, dict):
        lines.extend(["| 情景 | 目标价 | 触发 / 条件 |", "|---|---:|---|"])
        for key, label in (("bear", "下行情景"), ("base", "基准情景"), ("bull", "上行情景")):
            item = scenarios.get(key) if isinstance(scenarios.get(key), dict) else {}
            lines.append(
                f"| {label} | {_price(item.get('target')) if _price(item.get('target')) else '—'} | "
                f"{str(item.get('condition', '—')).replace('|', '/')} |"
            )
    else:
        lines.append("交易员未给出 price_scenarios（bear / base / bull）。")

    lines.extend(["", "## 风控审查", "", "| 视角 | 裁定 | 建议仓位上限 | 主要关切 |", "|---|---|---:|---|"])
    for item in risks:
        concerns = "；".join(str(x) for x in (item.get("concerns") or [])[:3]).replace("|", "/")
        lines.append(
            f"| {item.get('persona', '—')} | {item.get('verdict', '—')} | "
            f"{item.get('position_advice_pct', '—')}% | {concerns or '—'} |"
        )
    if not risks:
        lines.append("| （无） | — | — | — |")

    if verdict.get("adjustments") or verdict.get("monitor"):
        lines.append("")
        for item in verdict.get("adjustments") or []:
            lines.append(f"- 调整：{item}")
        for item in verdict.get("monitor") or []:
            lines.append(f"- 监控：{item}")

    lines.extend(
        [
            "",
            "## 分仓位建议（最终裁定）",
            "",
            "> 以下按假设仓位状态给出，不读取你的实际持仓；目标仓位不超过最终仓位上限。",
            "",
        ]
    )
    advice = verdict.get("position_advice")
    if isinstance(advice, dict):
        lines.extend(
            [
                "| 当前状态 | 建议动作 | 目标仓位 | 说明 |",
                "|---|---|---:|---|",
            ]
        )
        for state_key, label in (("empty", "空仓（0%）"), ("light", "轻仓（1%–30%）"), ("heavy", "重仓（>30%）")):
            item = advice.get(state_key) if isinstance(advice.get(state_key), dict) else {}
            lines.append(
                f"| {label} | {item.get('action', '—')} | "
                f"{item.get('target_position_pct', '—')}% | "
                f"{str(item.get('advice', '—')).replace('|', '/')} |"
            )
    else:
        lines.append("风控负责人未给出分仓位建议。")
    lines.append("")

    lines.extend(
        [
            "",
            "## 数据快照",
            "",
            f"- 价格：收盘 {_fmt(price['last_close'])}，5/20/60 日 "
            f"{_fmt(price['return_5d'])}% / {_fmt(price['return_20d'])}% / {_fmt(price['return_60d'])}%，"
            f"距 52 周高点 {_fmt(price['drawdown_from_high'])}%",
            f"- 估值：PE(TTM) {_fmt(ctx['valuation']['pe_ttm'])}（三年分位 "
            f"{_fmt(ctx['valuation']['pe_ttm_percentile_3y'])}%），PB {_fmt(ctx['valuation']['pb'])}",
            f"- 基本面：ROE {_fmt(ctx['fundamental']['roe'])}%，营收同比 "
            f"{_fmt(ctx['fundamental']['revenue_yoy'])}%，净利同比 {_fmt(ctx['fundamental']['profit_yoy'])}%",
            f"- 资金：20 日主力净流入 {_fmt(ctx['flow']['net_mf_amount_20d'], 0)} 万元，"
            f"融资余额变化 {_fmt(ctx['flow']['margin_change_20d_pct'])}%",
        ]
    )
    regime = (ctx.get("regime") or {}).get("indices") or []
    if regime:
        benchmark = next((item for item in regime if item["name"] == "沪深300"), regime[0])
        lines.append(
            f"- 大盘：{benchmark['name']} 近 20 日 {_fmt(benchmark['return_20d'])}%"
            + (
                f"，涨停 {(ctx['regime'].get('breadth') or {}).get('limit_up', '—')} 家 / "
                f"跌停 {(ctx['regime'].get('breadth') or {}).get('limit_down', '—')} 家"
                if ctx["regime"].get("breadth")
                else ""
            )
        )
    sector = (ctx.get("sector") or {}).get("peer")
    if sector:
        lines.append(
            f"- 同业：{sector['industry']} 共 {sector['count']} 只，中位 PE "
            f"{_fmt(sector['median_pe_ttm'])}，本股 {_fmt(sector['own_pe_ttm'])}"
        )
    hot = (ctx.get("attention") or {}).get("hot") or {}
    rank = (hot.get("同花顺") or {}).get("rank")
    if rank:
        lines.append(f"- 热度：同花顺热榜第 {int(rank)} 名")
    lines.append("")

    lines.extend(["## 数据证据", "", "| 数字 | 值 | 来源 | 日期 |", "|---|---|---|---|"])
    for row in build_evidence(ctx):
        lines.append(
            f"| {row['label']} | {row['value'].replace('|', '/')} | "
            f"{row['source']} | {row['as_of']} |"
        )
    lines.append("")

    guards_found = guards.check_proposal(proposal, price.get("last_close"))
    guards_found += guards.check_verdict(verdict, proposal)
    fixes = state.get("guard_fixes") or []
    if guards_found or fixes:
        lines.extend(["## 决策体检（自动校验）", ""])
        for item in fixes:
            lines.append(f"- 已修正：{item}")
        for item in guards_found:
            lines.append(f"- 仅提示：{item}")
        lines.append("")
    if errors:
        lines.extend(["## 运行异常", ""])
        for item in errors:
            lines.append(f"- {item}")
        lines.append("")
    lines.extend(["---", ""])
    return "\n".join(lines)


async def stream_research(
    symbol: str,
    rounds: Optional[int] = None,
    *,
    persist: bool = True,
) -> AsyncIterator[dict[str, Any]]:
    code = normalize_code(symbol)
    if not code:
        yield {"type": "error", "message": "股票代码无效"}
        return

    client = ChatClient()
    ok, reason = client.available()
    if not ok:
        yield {"type": "error", "message": reason}
        return

    rounds = max(1, min(int(rounds or settings.agent_debate_rounds), 4))
    started = time.perf_counter()

    yield {"type": "stage", "message": "读取本地面板数据…"}
    try:
        ctx = await asyncio.to_thread(ctxmod.build_context, code)
    except ctxmod.ContextError as exc:
        yield {"type": "error", "message": str(exc)}
        return

    name = ctx["profile"]["name"]
    skill_label = skills.labels_for(("trader", "risk_manager"))
    run_id = None
    if persist:
        run_id = await asyncio.to_thread(
            agent_store.create_run, code, name, client.model, rounds, ctx, skill_label
        )
        if run_id and skill_label:
            await asyncio.to_thread(skills.record, "agents", run_id, "trader")
        if run_id:
            # P8-0 影子召回：只记录“当时会召回哪些经验”，不改 prompt。
            try:
                await asyncio.to_thread(experience.shadow_recall, run_id, ctx)
            except Exception:  # noqa: BLE001 - 影子失败不该挡住推演
                pass

    yield {
        "type": "run_start",
        "run_id": run_id,
        "symbol": code,
        "name": name,
        "as_of": ctx["as_of"],
        "model": client.model,
        "rounds": rounds,
        "skill_version": skill_label,
    }

    queue: asyncio.Queue = asyncio.Queue()
    graph = build_graph(client, queue)
    state = {
        "symbol": code,
        "name": name,
        "rounds": rounds,
        "context": ctx,
        "analyses": {},
        "debate": [],
        "errors": [],
        "model": client.model,
        "skill_version": skill_label,
    }

    task = asyncio.create_task(graph.ainvoke(state))
    final_state: dict[str, Any] = {}
    debate_counts = {"bull": 0, "bear": 0}
    finished = False

    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=0.25)
            except asyncio.TimeoutError:
                if task.done():
                    break
                continue
            if persist and event["type"] == "node_end":
                payload = event.get("payload")
                role = event["node"].split("_", 1)[1] if event["node"].startswith("analyst_") else event["node"]
                round_no = None
                if event["node"] in {"bull", "bear"}:
                    debate_counts[event["node"]] += 1
                    round_no = debate_counts[event["node"]]
                await asyncio.to_thread(
                    agent_store.append_message,
                    run_id,
                    event["node"],
                    event.get("label"),
                    role,
                    round_no,
                    event.get("status", "ok"),
                    payload,
                )
            yield event

        try:
            final_state = await task
        except Exception as exc:  # noqa: BLE001 - graph-level failure
            message = f"{type(exc).__name__}: {exc}"
            if persist and run_id:
                await asyncio.to_thread(
                    agent_store.finish_run,
                    run_id,
                    "failed",
                    error=message,
                    usage=client.usage.as_dict(),
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )
            finished = True
            yield {"type": "error", "message": message}
            return

        usage = client.usage.as_dict()
        final_state["model"] = client.model
        final_state["rounds"] = rounds
        # 硬约束：自相矛盾的数字在落库前就被改掉（仓位钳制、目标价/止损非法的
        # 降级为"数据不足"），而不是只写一行"体检提示"然后原样存下去。
        # 先做一次归一化：模型偶尔把交易员字段包在 {"decision": {...}} 里，
        # 直接交给 sanitize 会读不到 action/target_price，误报"数据不足"。
        proposal = normalise_trader(final_state.get("proposal") or {})
        proposal, verdict, fixes = guards.sanitize(
            proposal,
            final_state.get("verdict") or {},
            ctx["price"].get("last_close"),
        )
        final_state["proposal"] = proposal
        final_state["verdict"] = verdict
        final_state["guard_fixes"] = fixes
        report = build_report(final_state, ctx, usage)
        duration_ms = int((time.perf_counter() - started) * 1000)

        if persist and run_id:
            await asyncio.to_thread(
                agent_store.finish_run,
                run_id,
                "ok" if not final_state.get("errors") else "partial",
                verdict=final_state.get("verdict"),
                report=report,
                usage=usage,
                duration_ms=duration_ms,
            )

        finished = True
        yield {
            "type": "run_end",
            "run_id": run_id,
            "report": report,
            "usage": usage,
            "duration_ms": duration_ms,
            "as_of": ctx["as_of"],
            "verdict": final_state.get("verdict"),
            "proposal": final_state.get("proposal"),
            "plan": build_plan(
                final_state.get("proposal") or {}, ctx["price"].get("last_close")
            ),
            "consensus": final_state.get("consensus"),
            "evidence": build_evidence(ctx),
            "memory": ctx.get("memory") or [],
            "experience": ctx.get("experience") or [],
            "errors": final_state.get("errors") or [],
            "finished_at": datetime.now().isoformat(timespec="seconds"),
        }
    finally:
        # 客户端断开（GeneratorExit / CancelledError）时，图还在后台跑就会继续烧
        # token，账本也会永远停在 running。这里兜底取消并落一条 cancelled。
        if not finished:
            if not task.done():
                task.cancel()
            if persist and run_id:
                try:
                    await asyncio.to_thread(
                        agent_store.finish_run,
                        run_id,
                        "cancelled",
                        error="客户端断开，已取消",
                        usage=client.usage.as_dict(),
                        duration_ms=int((time.perf_counter() - started) * 1000),
                    )
                except Exception:  # noqa: BLE001 - 断开时尽力记录
                    pass


async def run_research(symbol: str, rounds: Optional[int] = None) -> dict[str, Any]:
    """Non-streaming helper for the CLI and tests."""
    events: list[dict[str, Any]] = []
    final: dict[str, Any] = {}
    async for event in stream_research(symbol, rounds):
        events.append({"type": event["type"]})
        if event["type"] in {"run_end", "error"}:
            final = event
    return {"final": final, "events": events}
