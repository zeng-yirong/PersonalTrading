"""Overall research: deterministic scan + gate + bounded multi-agent memo."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import statistics
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

from app.agents.llm import ChatClient, LLMError
from app.overall import gate as gate_engine
from app.overall import prompts, scan, store
from app.topic.daily import numbers_ok
from app.market.sentiment import SIGNAL_METRICS

ROLE_MAX_TOKENS = 6000
STRATEGIST_MAX_TOKENS = 8000


class OverallError(ValueError):
    """Invalid overall request or unusable model reply."""


async def generate(
    model: str = "",
    force: bool = False,
    progress: Optional[Callable[[str, str], Awaitable[None]]] = None,
) -> dict[str, Any]:
    async def emit(stage: str, message: str) -> None:
        if progress is not None:
            await progress(stage, message)

    await emit("scan", "扫描大盘、情绪、风格与行业…")
    current_scan = await asyncio.to_thread(scan.build)
    current_gate = gate_engine.evaluate(current_scan)
    await emit(
        "gate",
        f"闸门 {current_gate['status']}（{current_gate['score']} 分），"
        f"白名单 {len(current_gate.get('allowed') or [])} 项…",
    )
    digest = hashlib.sha256(
        json.dumps(current_scan, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:16]

    if not force:
        existing = await asyncio.to_thread(store.latest_report, current_scan.get("as_of"))
        if existing:
            existing["cached"] = True
            existing["gate"] = current_gate
            return existing

    saved_gate = await asyncio.to_thread(
        store.save_gate, current_gate, snapshot_digest=digest
    )
    current_gate = saved_gate

    client = ChatClient(model=model)
    available, reason = client.available()
    if not available:
        raise LLMError(reason)

    base_rows = _base_rows(current_scan, current_gate)
    role_payloads = {
        "market": {
            "as_of": current_scan["as_of"],
            "market": current_scan.get("market"),
            "gate": current_gate,
        },
        "sentiment": {
            "as_of": current_scan["as_of"],
            "sentiment": current_scan.get("sentiment"),
            "market": current_scan.get("market"),
        },
        "industry": {
            "as_of": current_scan["as_of"],
            "industries": current_scan.get("industries"),
            "market": {
                "trend": (current_scan.get("market") or {}).get("trend"),
                "indices": (current_scan.get("market") or {}).get("indices"),
            },
        },
        "style": {
            "as_of": current_scan["as_of"],
            "styles": current_scan.get("styles"),
        },
    }
    await emit("agents", "四个领域分析师并行分析…")
    results = await asyncio.gather(
        *[
            _domain_call(client, role, payload)
            for role, payload in role_payloads.items()
        ],
        return_exceptions=True,
    )
    role_results: dict[str, dict[str, Any]] = {}
    role_errors: list[str] = []
    for role, result in zip(role_payloads, results):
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
            prompts.risk_user(
                {
                    "scan": _compact_scan(current_scan),
                    "roles": role_results,
                    "gate": current_gate,
                }
            ),
            max_tokens=ROLE_MAX_TOKENS,
            temperature=0.1,
        )
    except LLMError as exc:
        role_errors.append(f"risk: {exc}")
        risk = {}

    await emit("strategist", "配置经理汇总 13 行结论与三情景…")
    try:
        strategy = await _role_call(
            client,
            prompts.STRATEGIST_SYSTEM,
            prompts.strategist_user(
                {
                    "scan": _compact_scan(current_scan),
                    "base_rows": base_rows,
                    "roles": role_results,
                    "risk": risk,
                    "gate": current_gate,
                }
            ),
            max_tokens=STRATEGIST_MAX_TOKENS,
            temperature=0.15,
        )
    except LLMError as exc:
        role_errors.append(f"strategist: {exc}")
        strategy = {}

    await emit("validate", "确定性汇总、闸门校验与数字审计…")
    report = finalise(
        current_scan,
        current_gate,
        base_rows,
        role_results,
        risk,
        strategy,
        role_errors,
    )
    usage = client.usage.as_dict()
    markdown = render(report, current_scan, current_gate)
    report["markdown"] = markdown
    report["snapshot"] = current_scan
    report["snapshot_digest"] = digest
    report["number_audit"] = _audit(report, current_scan)
    report["model"] = client.model
    report["schema_version"] = "overall.v1"
    report["industry_basis"] = "sw_l1_net_flow"
    report["gate_id"] = current_gate.get("id")
    report["prompt_tokens"] = usage["prompt_tokens"]
    report["completion_tokens"] = usage["completion_tokens"]
    report["usage"] = usage
    await emit("save", "保存整体报告与闸门…")
    record = {
        "as_of": report.get("as_of"),
        "model": client.model,
        "regime": report.get("regime"),
        "markdown": markdown,
        "report": report,
        "snapshot": current_scan,
        "snapshot_digest": digest,
        "number_audit": report["number_audit"],
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "gate_id": current_gate.get("id"),
    }
    record["id"] = await asyncio.to_thread(store.save_report, record)
    report["id"] = record["id"]
    report["created_at"] = _created_at(report["id"])
    return report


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


def _base_rows(current_scan: dict[str, Any], current_gate: dict[str, Any]) -> list[dict[str, Any]]:
    market = current_scan.get("market") or {}
    sentiment = current_scan.get("sentiment") or {}
    trend = market.get("trend") or {}
    breadth = market.get("breadth") or {}
    score = float(sentiment.get("percentile") or sentiment.get("score") or 50)
    rows: list[dict[str, Any]] = [
        {
            "id": "market:market",
            "kind": "market",
            "name": "大盘",
            "score": float(current_gate.get("score") or 50),
            "rating": _rating(float(current_gate.get("score") or 50)),
            "stage": "进攻" if current_gate.get("status") == "open" else "震荡",
            "ret20": trend.get("ret20"),
            "now": f"沪深300 {trend.get('close')}，20日 {trend.get('ret20')}%",
        },
        {
            "id": "sentiment:sentiment",
            "kind": "sentiment",
            "name": "情绪",
            "score": score,
            "rating": _rating(score),
            "stage": sentiment.get("stage"),
            "up_ratio": breadth.get("up_ratio"),
            "now": f"情绪 {sentiment.get('score')}，分位 {sentiment.get('percentile')}",
        },
    ]
    rows.extend(current_scan.get("styles") or [])
    rows.extend(current_scan.get("industries") or [])
    return rows


def finalise(
    current_scan: dict[str, Any],
    current_gate: dict[str, Any],
    base_rows: list[dict[str, Any]],
    role_results: dict[str, dict[str, Any]],
    risk: dict[str, Any],
    strategy: dict[str, Any],
    role_errors: list[str],
) -> dict[str, Any]:
    by_id = {item["id"]: dict(item) for item in base_rows}
    role_views: dict[str, dict[str, Any]] = {}
    for result in role_results.values():
        for item in result.get("themes") or []:
            if isinstance(item, dict) and item.get("id") in by_id:
                role_views[str(item["id"])] = item

    downgrades: dict[str, float] = {}
    for item in risk.get("downgrades") or []:
        if not isinstance(item, dict) or item.get("id") not in by_id:
            continue
        try:
            delta = float(item.get("delta") or 0)
        except (TypeError, ValueError):
            continue
        downgrades[str(item["id"])] = max(-15.0, min(0.0, delta))

    for theme_id, base in by_id.items():
        view = role_views.get(theme_id) or {}
        base_score = float(base.get("score") or 0)
        role_score = _num(view.get("score"))
        score = base_score if role_score is None else 0.55 * base_score + 0.45 * role_score
        score += downgrades.get(theme_id, 0.0)
        base["score"] = round(max(0.0, min(100.0, score)), 1)
        base["rating"] = _rating(base["score"])
        for key in ("stage", "now", "why", "entry", "avoid", "evidence"):
            if view.get(key) not in (None, "", []):
                base[key] = view[key]
        base.setdefault("why", f"确定性评分 {base_score}，角色评分 {role_score if role_score is not None else '—'}")
        base.setdefault("now", "见扫描指标")
        base.setdefault("entry", "等待闸门与主题条件同时满足")
        base.setdefault("avoid", "数据缺口扩大或评分跌破 35")
        base.setdefault("evidence", [])
        if theme_id in downgrades:
            base["risk_note"] = f"风险审查降级 {downgrades[theme_id]:.1f}"

    themes = sorted(
        by_id.values(),
        key=lambda item: (
            {"market": 0, "sentiment": 1, "style": 2, "industry": 3}.get(
                item.get("kind"), 9
            ),
            -float(item.get("score") or 0),
            str(item.get("name") or ""),
        ),
    )
    allowed_ids = {str(item.get("id")) for item in current_gate.get("allowed") or []}
    status = current_gate.get("status")
    buy_raw = strategy.get("buy") or []
    buys: list[dict[str, Any]] = []
    for item in buy_raw:
        if not isinstance(item, dict):
            continue
        theme_id = str(item.get("theme_id") or "")
        if status == "closed" or theme_id not in by_id or theme_id not in allowed_ids:
            continue
        buys.append(
            {
                "theme_id": theme_id,
                "priority": int(item.get("priority") or len(buys) + 1),
                "conditions": str(item.get("conditions") or "等主题评分与闸门同时通过"),
                "position_range": str(item.get("position_range") or "0-2 成"),
            }
        )
        if len(buys) >= 5:
            break
    if status != "closed" and not buys:
        for theme in [item for item in themes if item["id"] in allowed_ids][:3]:
            buys.append(
                {
                    "theme_id": theme["id"],
                    "priority": len(buys) + 1,
                    "conditions": "闸门开放且主题评分在 60 以上",
                    "position_range": "0-2 成",
                }
            )

    avoids: list[dict[str, Any]] = []
    for item in strategy.get("avoid") or []:
        if not isinstance(item, dict):
            continue
        theme_id = str(item.get("theme_id") or "")
        if theme_id not in by_id:
            continue
        avoids.append(
            {
                "theme_id": theme_id,
                "reason": str(item.get("reason") or "评分靠后/拥挤"),
                "trigger": str(item.get("trigger") or "评分继续走弱"),
            }
        )
        if len(avoids) >= 5:
            break
    if not avoids:
        for theme in sorted(themes, key=lambda item: float(item.get("score") or 0))[:3]:
            avoids.append(
                {
                    "theme_id": theme["id"],
                    "reason": "确定性评分靠后或角色结论偏弱",
                    "trigger": "评分跌破 35 或资金转负",
                }
            )

    regime_raw = strategy.get("regime") or {}
    regime = {
        "label": str(regime_raw.get("label") or _gate_label(status)),
        "score": int(round(float(current_gate.get("score") or 0))),
        "summary": str(regime_raw.get("summary") or "市场状态见闸门与主题表。"),
        "drivers": list(regime_raw.get("drivers") or []),
        "risks": list(regime_raw.get("risks") or []),
    }
    scenarios = _scenarios(strategy.get("scenarios") or {}, status)
    watching = _watching(strategy.get("watching") or [])
    gaps = list(current_scan.get("data_gaps") or [])
    for source in list(role_results.values()) + [risk, strategy]:
        for gap in source.get("data_gaps") or []:
            text = str(gap).strip()
            if text and text not in gaps:
                gaps.append(text)
    for error in role_errors:
        gaps.append(f"角色调用失败：{error}")
    return {
        "as_of": current_scan.get("as_of"),
        "regime": regime,
        "themes": themes,
        "buy": buys,
        "avoid": avoids,
        "styles": [item for item in themes if item.get("kind") == "style"],
        "scenarios": scenarios,
        "watching": watching,
        "data_gaps": gaps,
        "gate": current_gate,
        "agents": _agent_cards(role_results, risk, strategy, role_errors),
        "summary_overall": _overall_summary(current_gate, role_results),
        "summary_sections": _summary_sections(role_results, current_gate, current_scan),
        "role_errors": role_errors,
    }


def _overall_summary(
    current_gate: dict[str, Any], role_results: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    market = role_results.get("market") or {}
    theme = _summary_theme("market", market)
    score = _num(current_gate.get("score"))
    stage = str(
        theme.get("stage")
        or ("进攻" if current_gate.get("status") == "open" else "震荡")
    )
    qualitative = str(
        market.get("qualitative")
        or theme.get("qualitative")
        or theme.get("stage")
        or market.get("stance")
        or "—"
    )
    rating = str(
        theme.get("rating")
        or (_rating(score) if score is not None else "—")
    )
    return {
        "stage": stage,
        "qualitative": qualitative,
        "rating": rating,
    }



def _summary_sections(
    role_results: dict[str, dict[str, Any]],
    current_gate: dict[str, Any],
    current_scan: dict[str, Any],
) -> list[dict[str, Any]]:
    """Three conclusion-first cards with explicit stage / qualitative / rating."""
    labels = {"market": "当前大盘状态", "sentiment": "情绪阶段", "style": "当前风格"}
    output: list[dict[str, Any]] = []
    for role, label in labels.items():
        result = role_results.get(role) or {}
        raw = str(result.get("summary") or "").strip()
        text = _concise_conclusion(raw)
        if not text:
            fallback = result.get("qualitative") or result.get("stance") or "—"
            text = f"{fallback}；评分与主题结论见下表。"
        theme = _summary_theme(role, result)
        score = _num(theme.get("score"))
        stage = str(theme.get("stage") or result.get("stage") or "")
        rating = str(theme.get("rating") or (_rating(score) if score is not None else ""))
        sentiment = current_scan.get("sentiment") or {}
        if role == "sentiment":
            stage = stage or str(sentiment.get("stage") or "")
            if not rating:
                sentiment_score = _num(sentiment.get("percentile")) or _num(sentiment.get("score"))
                rating = _rating(sentiment_score) if sentiment_score is not None else ""
        elif role == "market":
            gate_score = _num(current_gate.get("score"))
            stage = stage or ("进攻" if current_gate.get("status") == "open" else "震荡")
            rating = rating or (_rating(gate_score) if gate_score is not None else "")
        elif role == "style":
            styles = current_scan.get("styles") or []
            if not theme and styles:
                theme = max(styles, key=lambda item: _num(item.get("score")) or 0)
                score = _num(theme.get("score"))
                stage = str(theme.get("stage") or stage)
                rating = str(theme.get("rating") or (_rating(score) if score is not None else ""))
        qualitative = str(
            result.get("qualitative")
            or theme.get("qualitative")
            or theme.get("stage")
            or result.get("stance")
            or stage
            or ""
        )
        stage = stage or "—"
        rating = rating or "—"
        qualitative = qualitative or "—"
        output.append(
            {
                "role": role,
                "label": label,
                "stance": result.get("stance") or "",
                "confidence": result.get("confidence"),
                "stage": stage,
                "rating": rating,
                "qualitative": qualitative,
                "text": text,
            }
        )
    return output


def _summary_theme(role: str, result: dict[str, Any]) -> dict[str, Any]:
    themes = [item for item in (result.get("themes") or []) if isinstance(item, dict)]
    if not themes:
        return {}
    if role == "style":
        return max(themes, key=lambda item: _num(item.get("score")) or 0)
    wanted = f"{role}:{role}"
    for item in themes:
        if item.get("id") == wanted:
            return item
    return themes[0]


def _concise_conclusion(raw: str) -> str:
    if not raw:
        return ""
    sentences = [item.strip() for item in re.split(r"(?<=[。；])", raw) if item.strip()]
    known = (
        "闸门", "open", "closed", "score", "仓位上限", "expires_at",
        "上涨占比", "涨停", "跌停", "成交额", "融资余额", "两融",
        "MA20", "MA60", "站上", "净流入", "净流出",
    )
    conclusions = []
    for sentence in sentences:
        numbers = re.findall(r"\d+(?:\.\d+)?", sentence)
        if any(token in sentence for token in known) and len(numbers) >= 2:
            continue
        if len(numbers) >= 5:
            continue
        conclusions.append(sentence)
    text = "".join(conclusions[:1]).strip()
    if len(text) > 90:
        text = text[:88].rstrip("，；、") + "…"
    return text



def _agent_cards(
    role_results: dict[str, dict[str, Any]],
    risk: dict[str, Any],
    strategy: dict[str, Any],
    role_errors: list[str],
) -> list[dict[str, Any]]:
    labels = {
        "market": "大盘/择时",
        "sentiment": "情绪/资金",
        "industry": "行业轮动",
        "style": "风格配置",
        "risk": "反方/风险审查",
        "strategist": "配置经理",
    }
    cards: list[dict[str, Any]] = []
    for role in ("market", "sentiment", "industry", "style"):
        result = role_results.get(role) or {}
        failed = not result
        cards.append(
            {
                "role": role,
                "label": labels[role],
                "status": "failed" if failed else "ok",
                "stance": result.get("stance"),
                "confidence": result.get("confidence"),
                "summary": result.get("summary") or "未返回角色摘要",
                "theme_count": len(result.get("themes") or []),
                "error": next(
                    (item for item in role_errors if item.startswith(f"{role}:")), ""
                ),
            }
        )
    downgrades = risk.get("downgrades") or []
    cards.append(
        {
            "role": "risk",
            "label": labels["risk"],
            "status": "failed" if not risk else "ok",
            "stance": "降级" if downgrades else "无降级",
            "confidence": None,
            "summary": (
                f"降级 {len(downgrades)} 项；风险 {len(risk.get('risks') or [])} 条"
                if risk
                else "风险角色未返回"
            ),
            "theme_count": 0,
            "error": next((item for item in role_errors if item.startswith("risk:")), ""),
        }
    )
    regime = strategy.get("regime") or {}
    cards.append(
        {
            "role": "strategist",
            "label": labels["strategist"],
            "status": "failed" if not strategy else "ok",
            "stance": regime.get("label"),
            "confidence": None,
            "summary": regime.get("summary") or "配置经理未返回结论",
            "theme_count": len(strategy.get("buy") or []) + len(strategy.get("avoid") or []),
            "error": next(
                (item for item in role_errors if item.startswith("strategist:")), ""
            ),
        }
    )
    return cards


def _compact_scan(current_scan: dict[str, Any]) -> dict[str, Any]:
    market = current_scan.get("market") or {}
    return {
        "as_of": current_scan.get("as_of"),
        "market": {
            "trend": market.get("trend"),
            "breadth": market.get("breadth"),
            "turnover": market.get("turnover"),
            "limits": market.get("limits"),
            "margin": market.get("margin"),
        },
        "sentiment": current_scan.get("sentiment"),
        "styles": current_scan.get("styles"),
        "industries": current_scan.get("industries"),
        "data_gaps": current_scan.get("data_gaps"),
    }


def _num(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _rating(score: float) -> str:
    if score >= 70:
        return "超配"
    if score >= 50:
        return "标配"
    if score >= 35:
        return "低配"
    return "回避"


def _gate_label(status: Any) -> str:
    return {"open": "进攻", "selective": "均衡", "closed": "防守"}.get(str(status), "防守")


def _scenarios(raw: dict[str, Any], status: Any) -> dict[str, Any]:
    def one(key: str, default_path: str) -> dict[str, Any]:
        item = raw.get(key) if isinstance(raw.get(key), dict) else {}
        try:
            probability = int(float(item.get("probability")))
        except (TypeError, ValueError):
            probability = 0
        return {
            "probability": max(0, min(100, probability)),
            "path": str(item.get("path") or default_path),
            "triggers": list(item.get("triggers") or []),
        }

    result = {
        "base": one("base", "基准路径：震荡分化，等待资金与宽度确认"),
        "bull": one("bull", "乐观路径：成交额放大、宽度扩散"),
        "bear": one("bear", "悲观路径：跌停增加、两融继续回落"),
    }
    total = sum(item["probability"] for item in result.values())
    if total == 0:
        result["base"]["probability"] = 50 if status != "closed" else 40
        result["bull"]["probability"] = 25
        result["bear"]["probability"] = 25 if status != "closed" else 35
    elif total != 100:
        for item in result.values():
            item["probability"] = int(round(item["probability"] * 100 / total))
        delta = 100 - sum(item["probability"] for item in result.values())
        result["base"]["probability"] += delta
    return result


def _watching(items: list[Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        metric = str(item.get("metric") or "")
        if metric not in SIGNAL_METRICS:
            continue
        op = item.get("op") if item.get("op") in {">=", "<="} else ""
        try:
            value = float(item.get("value"))
        except (TypeError, ValueError):
            continue
        if not op:
            continue
        kind = item.get("kind") if item.get("kind") in {"prediction", "trigger"} else "prediction"
        output.append(
            {
                "kind": kind,
                "metric": metric,
                "op": op,
                "value": value,
                "text": str(item.get("text") or f"{metric} {op} {value}"),
            }
        )
    return output


def _audit(report: dict[str, Any], current_scan: dict[str, Any]) -> dict[str, Any]:
    parts = [str((report.get("regime") or {}).get("summary") or "")]
    for theme in report.get("themes") or []:
        parts.append(str(theme.get("now") or ""))
        parts.append(str(theme.get("why") or ""))
    for scenario in (report.get("scenarios") or {}).values():
        parts.append(str((scenario or {}).get("path") or ""))
    text = " ".join(part for part in parts if part)
    ok, ratio = numbers_ok(text, current_scan, minimum=0.55)
    return {"ok": bool(ok), "ratio": float(ratio), "threshold": 0.55}


def render(report: dict[str, Any], current_scan: dict[str, Any], current_gate: dict[str, Any]) -> str:
    lines = [f"# 整体研究 · {report['as_of']}", ""]
    lines.append(
        f"> 闸门：**{current_gate.get('status')}**（{current_gate.get('score')} 分）｜"
        f"仓位上限 {current_gate.get('position_cap_pct')}%｜"
        f"白名单 {len(current_gate.get('allowed') or [])} 项"
    )
    lines.append("")
    regime = report.get("regime") or {}
    lines.append("## 结论")
    lines.append("")
    lines.append(str(regime.get("summary") or ""))
    lines.append("")
    lines.append("## 多智能体")
    lines.append("")
    for agent in report.get("agents") or []:
        lines.append(
            f"- **{agent.get('label')}**（{agent.get('status')}）："
            f"{agent.get('summary')}"
        )
    lines.append("")
    lines.append("## 子主题总表")
    lines.append("")
    lines.append("| 主题 | 类型 | 评分 | 评级 | 阶段 | 现在 | 买入条件 | 回避条件 |")
    lines.append("|---|---|---:|---|---|---|---|---|")
    for item in report.get("themes") or []:
        lines.append(
            f"| {item.get('name')} | {item.get('kind')} | {item.get('score')} | "
            f"{item.get('rating')} | {item.get('stage') or '—'} | "
            f"{str(item.get('now') or '—').replace('|', '/')} | "
            f"{str(item.get('entry') or '—').replace('|', '/')} | "
            f"{str(item.get('avoid') or '—').replace('|', '/')} |"
        )
    lines.append("")
    lines.append("## 建议入手")
    lines.append("")
    for item in report.get("buy") or []:
        lines.append(
            f"- **{item['theme_id']}**（优先级 {item.get('priority')}）："
            f"{item.get('conditions')}；仓位 {item.get('position_range')}"
        )
    if not report.get("buy"):
        lines.append("- 闸门未放行，本次不给新的买入方向。")
    lines.append("")
    lines.append("## 建议回避")
    lines.append("")
    for item in report.get("avoid") or []:
        lines.append(f"- **{item['theme_id']}**：{item.get('reason')}；触发：{item.get('trigger')}")
    lines.append("")
    lines.append("## 未来情景")
    lines.append("")
    for key, label in (("base", "基准"), ("bull", "乐观"), ("bear", "悲观")):
        item = report.get("scenarios", {}).get(key) or {}
        lines.append(
            f"- **{label} {item.get('probability', 0)}%**：{item.get('path')}"
            + (f"；触发：{'、'.join(item.get('triggers') or [])}" if item.get("triggers") else "")
        )
    lines.append("")
    lines.append("## 观察信号")
    lines.append("")
    for item in report.get("watching") or []:
        lines.append(
            f"- [{item.get('kind')}] {item.get('text')}（{item.get('metric')} {item.get('op')} {item.get('value')}）"
        )
    if not report.get("watching"):
        lines.append("- 本次未生成结构化观察信号。")
    lines.append("")
    lines.append("## 数据缺口")
    lines.append("")
    for gap in report.get("data_gaps") or []:
        lines.append(f"- {gap}")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("> 本报告只给板块/风格方向，不推荐个股；闸门为确定性规则，模型不能修改。")
    return "\n".join(lines).strip() + "\n"


def _created_at(report_id: int) -> str:
    item = store.get_report(report_id)
    return str(item.get("created_at") or "") if item else ""


def run_sync(model: str = "") -> dict[str, Any]:
    return asyncio.run(generate(model=model))
