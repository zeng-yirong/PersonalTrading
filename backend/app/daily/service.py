"""Daily review: compact deterministic scan + six bounded roles + daily editor.

The model writes five sections; yesterday_review is appended by code after the
editor so a later regeneration can never rewrite the scorecard.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

from app.agents.llm import ChatClient, LLMError
from app.data import store as market_store
from app.daily import context as daily_context
from app.daily import prompts
from app.market import sentiment as sentiment_series
from app.market.sentiment import SIGNAL_METRICS, SIGNAL_STEPS
from app.topic import store as topic_store
from app.topic.daily import judge, numbers_ok

DAILY_TOPIC = "今日复盘"
SCHEMA_VERSION = "daily.v1"
ROLE_MAX_TOKENS = 5000
EDITOR_MAX_TOKENS = 7000


class DailyError(ValueError):
    """Invalid daily request or unusable model reply."""


async def generate(
    model: str = "",
    force: bool = False,
    progress: Optional[Callable[[str, str], Awaitable[None]]] = None,
) -> dict[str, Any]:
    async def emit(stage: str, message: str) -> None:
        if progress is not None:
            await progress(stage, message)

    await emit("scan", "扫描大盘、情绪、风格与行业…")
    ctx = await asyncio.to_thread(daily_context.build)
    as_of = ctx.get("as_of")
    digest = hashlib.sha256(
        json.dumps(ctx, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:16]

    if not force:
        cached = await asyncio.to_thread(_cached, as_of, digest)
        if cached:
            cached["yesterday_review"] = await asyncio.to_thread(
                yesterday_review, as_of
            )
            return cached

    client = ChatClient(model=model)
    available, reason = client.available()
    if not available:
        raise LLMError(reason)

    payloads = {
        "market": {
            "as_of": as_of,
            "market": ctx.get("market"),
            "sentiment": _slim_sentiment(ctx.get("sentiment")),
        },
        "sentiment": {
            "as_of": as_of,
            "sentiment": _slim_sentiment(ctx.get("sentiment")),
            "market": ctx.get("market"),
        },
        "style": {
            "as_of": as_of,
            "styles": ctx.get("styles"),
            "spread": ctx.get("style_spread"),
        },
        "sector": {
            "as_of": as_of,
            "sectors": ctx.get("sectors"),
            "industries": ctx.get("industries"),
        },
    }
    await emit("agents", "四个领域角色并行分析…")
    results = await asyncio.gather(
        *[
            _domain_call(client, role, payload)
            for role, payload in payloads.items()
        ],
        return_exceptions=True,
    )
    role_results: dict[str, dict[str, Any]] = {}
    role_errors: list[str] = []
    for role, result in zip(payloads, results):
        if isinstance(result, Exception):
            role_errors.append(f"{role}: {type(result).__name__}: {result}")
            role_results[role] = {}
        else:
            role_results[role] = result

    await emit("risk", "反方审查挑错与降级…")
    try:
        risk = await _role_call(
            client,
            prompts.RISK_SYSTEM,
            prompts.risk_user({"context": _compact(ctx), "roles": role_results}),
            max_tokens=ROLE_MAX_TOKENS,
            temperature=0.1,
        )
    except LLMError as exc:
        role_errors.append(f"risk: {exc}")
        risk = {}

    await emit("editor", "日报主编汇总今日总结、操作与明日观察…")
    previous_review = await asyncio.to_thread(yesterday_review, as_of)
    try:
        editor = await _role_call(
            client,
            prompts.EDITOR_SYSTEM,
            prompts.editor_user(
                {
                    "context": _compact(ctx),
                    "roles": role_results,
                    "risk": risk,
                    "yesterday_review": previous_review,
                }
            ),
            max_tokens=EDITOR_MAX_TOKENS,
            temperature=0.15,
        )
    except LLMError as exc:
        role_errors.append(f"editor: {exc}")
        editor = {}

    await emit("validate", "确定性汇总与数字审计…")
    report = finalise(ctx, role_results, risk, editor, role_errors, previous_review)
    report["model"] = client.model
    report["schema_version"] = SCHEMA_VERSION
    report["snapshot"] = ctx
    report["snapshot_digest"] = digest
    report["markdown"] = render(report)
    report["number_audit"] = _audit(report, ctx)
    usage = client.usage.as_dict()
    report["prompt_tokens"] = usage["prompt_tokens"]
    report["completion_tokens"] = usage["completion_tokens"]
    report["usage"] = usage

    await emit("save", "保存今日复盘…")
    record = {
        "topic": DAILY_TOPIC,
        "title": report.get("title") or "今日复盘",
        "scope": "大盘",
        "verdict": _verdict(report),
        "confidence": int(round(float((ctx.get("sentiment") or {}).get("score") or 0))),
        "model": client.model,
        "as_of": as_of,
        "report": report,
        "markdown": report["markdown"],
        "snapshot": ctx,
        "snapshot_digest": digest,
        "number_audit": report["number_audit"],
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
    }
    record["id"] = await asyncio.to_thread(topic_store.save, record)
    report["id"] = record["id"]
    report["created_at"] = _created_at(report["id"])
    return _yesterday_last(report)


async def stream_generate(
    model: str = "", force: bool = False
) -> AsyncIterator[dict[str, Any]]:
    queue: asyncio.Queue = asyncio.Queue()

    async def progress(stage: str, message: str) -> None:
        await queue.put({"type": "stage", "stage": stage, "message": message})

    task = asyncio.create_task(generate(model=model, force=force, progress=progress))
    try:
        while True:
            if task.done():
                while not queue.empty():
                    yield queue.get_nowait()
                break
            try:
                yield await asyncio.wait_for(queue.get(), timeout=0.25)
            except asyncio.TimeoutError:
                continue
        exc = task.exception()
        if exc is not None:
            yield {"type": "error", "message": f"{type(exc).__name__}: {exc}"}
        else:
            yield {"type": "done", "result": task.result()}
    finally:
        if not task.done():
            task.cancel()


def latest_cached(as_of: Any = None, digest: str = "") -> Optional[dict[str, Any]]:
    item = topic_store.latest_for_topic(DAILY_TOPIC)
    if not item:
        return None
    report = item.get("report") or {}
    if report.get("schema_version") != SCHEMA_VERSION:
        return None
    if as_of is not None and str(item.get("as_of")) != str(as_of):
        return None
    if digest and str(item.get("snapshot_digest") or "") != digest:
        return None
    report["id"] = item.get("id")
    report["created_at"] = item.get("created_at")
    report["cached"] = True
    report["yesterday_review"] = yesterday_review(item.get("as_of"))
    return _yesterday_last(report)


def history(limit: int = 12) -> list[dict[str, Any]]:
    return topic_store.list_for_topic(DAILY_TOPIC, limit)


def detail(report_id: int) -> Optional[dict[str, Any]]:
    item = topic_store.get(report_id)
    if not item:
        return None
    report = item.get("report") or {}
    report["id"] = item.get("id")
    report["as_of"] = item.get("as_of")
    report["created_at"] = item.get("created_at")
    report["snapshot"] = item.get("snapshot")
    report["number_audit"] = item.get("number_audit")
    report["yesterday_review"] = report.get("yesterday_review") or yesterday_review(
        item.get("as_of")
    )
    return _yesterday_last(report)


def _yesterday_last(report: dict[str, Any]) -> dict[str, Any]:
    if "yesterday_review" in report:
        value = report.pop("yesterday_review")
        report["yesterday_review"] = value
    return report


def _cached(as_of: Any, digest: str) -> Optional[dict[str, Any]]:
    return latest_cached(as_of=as_of, digest=digest)


async def _domain_call(
    client: ChatClient, role: str, payload: dict[str, Any]
) -> dict[str, Any]:
    return await _role_call(
        client,
        prompts.DOMAIN_SYSTEM.format(label=prompts.ROLE_LABELS[role]),
        prompts.domain_user(role, payload),
        max_tokens=ROLE_MAX_TOKENS,
        temperature=0.2,
    )


async def _role_call(
    client: ChatClient,
    system: str,
    user: str,
    *,
    max_tokens: int,
    temperature: float,
) -> dict[str, Any]:
    return await client.complete_json(
        system, user, max_tokens=max_tokens, temperature=temperature
    )


def finalise(
    ctx: dict[str, Any],
    roles: dict[str, dict[str, Any]],
    risk: dict[str, Any],
    editor: dict[str, Any],
    role_errors: list[str],
    previous_review: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    market = roles.get("market") or {}
    sentiment = roles.get("sentiment") or {}
    style = roles.get("style") or {}
    sector = roles.get("sector") or {}
    market_state = _state(role=market, fallback=_fallback_market(ctx), label="大盘状态")
    sentiment_state = _state(
        role=sentiment, fallback=_fallback_sentiment(ctx), label="情绪阶段"
    )
    style_state = _state(role=style, fallback=_fallback_style(ctx), label="当前风格")
    sectors = _normalise_sectors(sector.get("sectors"), ctx)
    action = _normalise_action(editor.get("action"), ctx)
    watching = _normalise_watching(editor.get("watching"), ctx)
    fallback = bool(role_errors or not editor)
    if not watching:
        watching = _fallback_watching(ctx)
        fallback = True

    gaps: list[str] = []
    for value in (
        ctx.get("data_gaps") or [],
        market.get("data_gaps") or [],
        sentiment.get("data_gaps") or [],
        style.get("data_gaps") or [],
        sector.get("data_gaps") or [],
        risk.get("data_gaps") or [],
        editor.get("data_gaps") or [],
    ):
        for item in value:
            text = str(item or "").strip()
            if text and text not in gaps:
                gaps.append(text)
    if role_errors:
        gaps.append("角色调用失败：" + "；".join(role_errors))

    today_summary = str(editor.get("today_summary") or "").strip()
    if not today_summary:
        today_summary = _fallback_summary(ctx)
    risks = [
        str(item).strip()
        for item in (risk.get("risks") or [])
        if str(item).strip()
    ][:6]

    return {
        "as_of": ctx.get("as_of"),
        "title": f"今日复盘 · {ctx.get('as_of')}",
        "today_summary": today_summary,
        "market_state": market_state,
        "sentiment_state": sentiment_state,
        "style_state": style_state,
        "sectors": sectors,
        "action": action,
        "watching": watching,
        "risks": risks,
        "data_gaps": gaps,
        "agents": _agent_cards(roles, risk, editor, role_errors),
        "fallback": fallback,
        "yesterday_review": previous_review or _empty_review(),
    }


def _state(role: dict[str, Any], fallback: dict[str, str], label: str) -> dict[str, str]:
    state = str(role.get("state") or fallback.get("state") or "—").strip()
    state = re.split(r"[，；。、,]", state)[0].strip()
    if len(state) > 16:
        state = state[:16].rstrip("，；、") + "…"
    summary = str(role.get("summary") or fallback.get("text") or "").strip()
    if len(summary) > 100:
        summary = summary[:98].rstrip("，；、") + "…"
    return {"state": state, "text": summary or f"{label}待确认。"}


def _fallback_market(ctx: dict[str, Any]) -> dict[str, str]:
    market = ctx.get("market") or {}
    trend = market.get("trend") or {}
    breadth = market.get("breadth") or {}
    ret5 = _num(trend.get("ret5"))
    above_ma20 = trend.get("above_ma20")
    above_ma60 = trend.get("above_ma60")
    up_ratio = _num(breadth.get("up_ratio"))
    if above_ma20 and above_ma60:
        state = "反转/多头"
    elif above_ma20 and (ret5 or 0) > 0:
        state = "反弹"
    elif (ret5 or 0) < 0 and (up_ratio or 0) < 50:
        state = "防守"
    else:
        state = "震荡"
    text = (
        f"沪深300 {trend.get('close')}，"
        f"{'站上' if above_ma20 else '低于'} MA20，"
        f"5 日 {ret5 if ret5 is not None else '—'}%；"
        f"上涨占比 {up_ratio if up_ratio is not None else '—'}%。"
    )
    return {"state": state, "text": text}


def _fallback_sentiment(ctx: dict[str, Any]) -> dict[str, str]:
    item = ctx.get("sentiment") or {}
    stage = str(item.get("stage") or "中性")
    score = item.get("score")
    return {
        "state": stage,
        "text": f"情绪 {score if score is not None else '—'}，处于{stage}阶段。",
    }


def _fallback_style(ctx: dict[str, Any]) -> dict[str, str]:
    styles = sorted(
        ctx.get("styles") or [], key=lambda item: _num(item.get("score")) or 0, reverse=True
    )
    top = styles[0] if styles else {}
    return {
        "state": str(top.get("name") or "均衡"),
        "text": f"当前相对占优的是{top.get('name') or '均衡'}。",
    }


def _fallback_sectors(ctx: dict[str, Any]) -> dict[str, Any]:
    sectors = ctx.get("sectors") or {}
    leaders = [
        {
            "name": item.get("name"),
            "pct": item.get("pct_chg"),
            "note": "当日强势",
        }
        for item in (sectors.get("leaders") or [])[:5]
        if isinstance(item, dict)
    ]
    laggards = [
        {
            "name": item.get("name"),
            "pct": item.get("pct_chg"),
            "note": "当日偏弱",
        }
        for item in (sectors.get("laggards") or [])[:5]
        if isinstance(item, dict)
    ]
    continuity = sectors.get("continuity") or []
    return {
        "leaders": leaders,
        "laggards": laggards,
        "rotation": "强势方向集中，弱方向仍在低位。",
        "diffusion": f"行业上涨占比 {_sentiment_component(ctx, 'sector_up_ratio')}。",
        "continuity": (
            "昨日强势方向今日延续性一般。"
            if continuity
            else "缺少连续性数据。"
        ),
    }


def _normalise_sectors(raw: Any, ctx: dict[str, Any]) -> dict[str, Any]:
    fallback = _fallback_sectors(ctx)
    if not isinstance(raw, dict):
        return fallback
    def rows(key: str) -> list[dict[str, Any]]:
        value = raw.get(key)
        if not isinstance(value, list):
            return fallback[key]
        output = []
        for item in value[:8]:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            output.append(
                {
                    "name": str(item.get("name")),
                    "pct": _num(item.get("pct", item.get("pct_chg"))),
                    "note": str(item.get("note") or ""),
                }
            )
        return output or fallback[key]
    return {
        "leaders": rows("leaders"),
        "laggards": rows("laggards"),
        "rotation": str(raw.get("rotation") or fallback["rotation"]),
        "diffusion": str(raw.get("diffusion") or fallback["diffusion"]),
        "continuity": str(raw.get("continuity") or fallback["continuity"]),
    }


def _normalise_action(raw: Any, ctx: dict[str, Any]) -> dict[str, Any]:
    fallback = _fallback_action(ctx)
    if not isinstance(raw, dict):
        return fallback
    output = {
        "position_range": str(raw.get("position_range") or fallback["position_range"]),
    }
    for key in ("buy", "sell", "avoid"):
        value = raw.get(key)
        if isinstance(value, str):
            value = [value]
        if isinstance(value, list):
            items = [str(item).strip() for item in value if str(item).strip()]
        else:
            items = []
        output[key] = items or fallback[key]
    return output


def _fallback_action(ctx: dict[str, Any]) -> dict[str, Any]:
    item = ctx.get("sentiment") or {}
    stage = str(item.get("stage") or "中性")
    if stage in {"偏热", "亢奋", "扩散"}:
        return {
            "position_range": "5-7 成",
            "buy": ["只做有资金承接的强势方向回踩"],
            "sell": ["封板率明显回落或涨停家数腰斩时减仓"],
            "avoid": ["不追高位连板", "不满仓押单一方向"],
        }
    if stage in {"冰点", "退潮"}:
        return {
            "position_range": "0-2 成",
            "buy": ["等缩量止跌、涨停家数回升再考虑"],
            "sell": ["反弹到短期均线附近先减仓"],
            "avoid": ["不抄跌停板", "不接高位补跌"],
        }
    return {
        "position_range": "3-5 成",
        "buy": ["只做有资金流入的低位方向"],
        "sell": ["冲高不放量时减仓"],
        "avoid": ["不追一日游题材"],
    }


def _fallback_watching(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    item = ctx.get("sentiment") or {}
    score = _num(item.get("score")) or 50
    above = _num((ctx.get("market") or {}).get("breadth", {}).get("above_ma20_ratio")) or 20
    return [
        {
            "kind": "prediction",
            "metric": "score",
            "op": ">=",
            "value": round(min(100, score + 5), 1),
            "text": "情绪分继续回升，说明修复没有一日游。",
        },
        {
            "kind": "prediction",
            "metric": "above_ma20_ratio",
            "op": ">=",
            "value": round(min(100, above + 5), 1),
            "text": "站上 MA20 个股比例继续修复，结构才算改善。",
        },
    ]


def _normalise_watching(raw: Any, ctx: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    today = _metrics_from_context(ctx)
    output: list[dict[str, Any]] = []
    predictions = 0
    triggers = 0
    for item in raw:
        if not isinstance(item, dict):
            return []
        kind = str(item.get("kind") or "")
        metric = str(item.get("metric") or "")
        op = str(item.get("op") or "")
        value = _num(item.get("value"))
        if kind not in {"prediction", "trigger"} or metric not in SIGNAL_METRICS:
            return []
        if op not in {">=", "<="} or value is None:
            return []
        if kind == "prediction":
            predictions += 1
            step = SIGNAL_STEPS.get(metric)
            current = today.get(metric)
            if step and current is not None and abs(value - float(current)) < step:
                return []
        else:
            triggers += 1
        text = str(item.get("text") or "").strip()
        if not text:
            return []
        output.append(
            {"kind": kind, "metric": metric, "op": op, "value": value, "text": text}
        )
    if predictions < 2 or triggers > 2:
        return []
    return output[:6]


def _agent_cards(
    roles: dict[str, dict[str, Any]],
    risk: dict[str, Any],
    editor: dict[str, Any],
    errors: list[str],
) -> list[dict[str, Any]]:
    cards = []
    for role, label in prompts.ROLE_LABELS.items():
        result = roles.get(role) or {}
        cards.append(
            {
                "role": role,
                "label": label,
                "status": "ok" if result else "failed",
                "state": result.get("state"),
                "summary": str(result.get("summary") or ""),
                "error": next((item for item in errors if item.startswith(role + ":")), ""),
            }
        )
    cards.append(
        {
            "role": "risk",
            "label": "风险审查",
            "status": "ok" if risk else "failed",
            "state": "",
            "summary": "；".join(str(x) for x in (risk.get("risks") or [])[:3]),
            "error": next((item for item in errors if item.startswith("risk:")), ""),
        }
    )
    cards.append(
        {
            "role": "editor",
            "label": "日报主编",
            "status": "ok" if editor else "failed",
            "state": "",
            "summary": str(editor.get("today_summary") or ""),
            "error": next((item for item in errors if item.startswith("editor:")), ""),
        }
    )
    return cards


def yesterday_review(as_of: Any) -> dict[str, Any]:
    """Only the immediately previous trading day; code-owned, never model-written."""
    days = market_store.get_trade_days()
    if not days:
        return _empty_review()
    index = {day.isoformat(): pos for pos, day in enumerate(days)}
    pos = index.get(str(as_of))
    if pos is None or pos == 0:
        return _empty_review()
    prev_day = days[pos - 1].isoformat()
    report = None
    for row in topic_store.list_for_topic(DAILY_TOPIC, 20):
        if str(row.get("as_of")) == prev_day:
            report = topic_store.get(int(row["id"]))
            break
    if not report:
        return {
            "as_of": prev_day,
            "evaluated_as_of": None,
            "signals": [],
            "status": "上一交易日无复盘",
            "accuracy": {"hits": 0, "total": 0, "rate": None},
        }
    payload = report.get("report") or {}
    metrics = sentiment_series.metrics_on(days[pos])
    judged = judge(payload.get("watching") or [], metrics)
    predictions = [
        item for item in judged
        if item.get("kind") == "prediction" and item.get("status") in {"兑现", "落空"}
    ]
    triggers = [
        item for item in judged
        if item.get("kind") == "trigger" and item.get("status") in {"已触发", "未触发"}
    ]
    hits = sum(1 for item in predictions if item.get("status") == "兑现")
    return {
        "as_of": prev_day,
        "evaluated_as_of": as_of,
        "signals": judged,
        "status": "已判定" if judged else "无可判定信号",
        "accuracy": {
            "hits": hits,
            "total": len(predictions),
            "rate": round(hits / len(predictions) * 100, 1) if predictions else None,
            "triggered": sum(1 for item in triggers if item.get("status") == "已触发"),
            "trigger_total": len(triggers),
        },
    }


def _empty_review() -> dict[str, Any]:
    return {
        "as_of": None,
        "evaluated_as_of": None,
        "signals": [],
        "status": "无上一交易日复盘",
        "accuracy": {"hits": 0, "total": 0, "rate": None},
    }


def render(report: dict[str, Any]) -> str:
    lines = [f"# {report.get('title') or '今日复盘'}", ""]
    lines += ["## 今日总结", "", str(report.get("today_summary") or ""), ""]
    for key, title in (
        ("market_state", "大盘状态"),
        ("sentiment_state", "情绪状态"),
        ("style_state", "风格状态"),
    ):
        item = report.get(key) or {}
        lines += [f"## {title}", "", f"**{item.get('state') or '—'}**：{item.get('text') or ''}", ""]
    sectors = report.get("sectors") or {}
    lines += ["## 板块分析", ""]
    for label, rows in (("领涨", sectors.get("leaders") or []), ("领跌", sectors.get("laggards") or [])):
        text = "、".join(
            f"{item.get('name')}({item.get('pct')}%)"
            for item in rows[:5]
            if isinstance(item, dict)
        )
        lines.append(f"- {label}：{text or '—'}")
    lines += [
        f"- 轮动：{sectors.get('rotation') or '—'}",
        f"- 扩散：{sectors.get('diffusion') or '—'}",
        f"- 连续性：{sectors.get('continuity') or '—'}",
        "",
    ]
    action = report.get("action") or {}
    lines += ["## 操作建议", "", f"- 仓位：{action.get('position_range') or '—'}"]
    for key, label in (("buy", "买入"), ("sell", "卖出/减仓"), ("avoid", "回避")):
        lines.append(f"- {label}：" + ("；".join(action.get(key) or []) or "—"))
    lines += ["", "## 明日观察", ""]
    for item in report.get("watching") or []:
        tag = "预测" if item.get("kind") == "prediction" else "触发"
        lines.append(
            f"- [{tag}] {item.get('text') or ''}（{item.get('metric')} {item.get('op')} {item.get('value')}）"
        )
    lines += ["", "## 昨日观察对照（最后）", ""]
    review = report.get("yesterday_review") or {}
    lines.append(f"- 状态：{review.get('status') or '—'}")
    for item in review.get("signals") or []:
        lines.append(f"- {item.get('status')}：{item.get('signal') or item.get('text') or ''}")
    lines += ["", "## 数据缺口", ""]
    lines += [f"- {item}" for item in (report.get("data_gaps") or [])] or ["- 无"]
    return "\n".join(lines).strip() + "\n"


def _audit(report: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    text = " ".join(
        [
            str(report.get("today_summary") or ""),
            str((report.get("market_state") or {}).get("text") or ""),
            str((report.get("sentiment_state") or {}).get("text") or ""),
            str((report.get("style_state") or {}).get("text") or ""),
            str((report.get("sectors") or {}).get("rotation") or ""),
        ]
    )
    ok, ratio = numbers_ok(text, ctx, minimum=0.6)
    return {"ok": ok, "ratio": round(ratio, 4)}


def _verdict(report: dict[str, Any]) -> str:
    state = str((report.get("market_state") or {}).get("state") or "")
    if any(token in state for token in ("反攻", "多头", "反转")):
        return "看多"
    if any(token in state for token in ("防守", "退潮", "下跌")):
        return "看空"
    return "中性"


def _metrics_from_context(ctx: dict[str, Any]) -> dict[str, Any]:
    market = ctx.get("market") or {}
    sentiment = ctx.get("sentiment") or {}
    breadth = market.get("breadth") or {}
    limits = market.get("limits") or {}
    turnover = market.get("turnover") or {}
    return {
        "score": sentiment.get("score"),
        "up_ratio": breadth.get("up_ratio"),
        "above_ma20_ratio": breadth.get("above_ma20_ratio"),
        "limit_up": limits.get("limit_up"),
        "limit_down": limits.get("limit_down"),
        "amount_yi": turnover.get("amount_yi"),
        "amount_ratio": turnover.get("ratio_to_20d_avg"),
        "sector_up_ratio": (sentiment.get("components") or {}).get("sector_up_ratio"),
    }


def _fallback_summary(ctx: dict[str, Any]) -> str:
    market = ctx.get("market") or {}
    breadth = market.get("breadth") or {}
    sentiment = ctx.get("sentiment") or {}
    return (
        f"今日上涨占比 {breadth.get('up_ratio')}%，"
        f"情绪处于{sentiment.get('stage') or '中性'}阶段；"
        "按反弹而非趋势反转处理，控制仓位并等待次日确认。"
    )


def _slim_sentiment(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    return {key: item.get(key) for key in (
        "as_of", "score", "prev_score", "change", "change_5d", "stage",
        "percentile", "amount_percentile", "components",
    )}


def _compact(ctx: dict[str, Any]) -> dict[str, Any]:
    return {
        "as_of": ctx.get("as_of"),
        "market": ctx.get("market"),
        "sentiment": _slim_sentiment(ctx.get("sentiment")),
        "styles": ctx.get("styles"),
        "sectors": ctx.get("sectors"),
        "money": ctx.get("money"),
        "north": ctx.get("north"),
        "margin": ctx.get("margin"),
    }


def _sentiment_component(ctx: dict[str, Any], key: str) -> Any:
    return ((ctx.get("sentiment") or {}).get("components") or {}).get(key)


def _num(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _created_at(report_id: int) -> str:
    item = topic_store.get(report_id) or {}
    return str(item.get("created_at") or "")
