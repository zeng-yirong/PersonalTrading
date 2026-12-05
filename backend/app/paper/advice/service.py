"""Generate read-only advice for the manual paper account.

The deterministic rules decide what is *allowed*; the model writes the narrative.
Any model failure, invalid action or constraint violation falls back to the rule
output, so the feature still works without an API key.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Optional

from app import skills
from app.agents.llm import ChatClient
from app.paper import service
from app.paper.advice import context, prompts, rules, store

MAX_ACTIONS = 20
_refresh_kick = 0.0


def _kick_refresh() -> None:
    """Refresh outcomes in the background; never block a page load on the panel."""
    global _refresh_kick
    now = time.monotonic()
    if now - _refresh_kick < 120:
        return
    _refresh_kick = now

    def run() -> None:
        try:
            from app.paper.advice import outcomes

            outcomes.refresh()
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=run, name="manual-outcomes", daemon=True).start()


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _normalise_action(item: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
    """Clamp one model action to the rule envelope; returns a display action."""
    allowed = list(item.get("allowed_actions") or ["持有"])
    required = item.get("required") or []
    action = str(raw.get("action") or "")
    adjustments: list[str] = []
    if required and action not in {entry["action"] for entry in required}:
        action = required[0]["action"]
        adjustments.append(f"必须执行 {action}")
    if action not in allowed:
        fallback = rules.fallback_action(item)
        action = fallback["action"]
        adjustments.append(f"动作越界，改为 {action}")
    shares = _int(raw.get("shares"), 0)
    position_shares = int(item.get("shares") or 0)
    if action == "加仓":
        shares = min(shares, int(item.get("add_shares_max") or 0))
        shares = max(0, shares // 100 * 100)
        if shares < 100:
            action = "持有"
            shares = 0
            adjustments.append("加仓额度不足一手，改为持有")
    elif action == "减仓":
        floor = max([_int(entry.get("min_shares")) for entry in required] or [0])
        shares = max(shares, floor)
        if shares <= 0:
            shares = min(100, position_shares)
        shares = min(shares, position_shares)
        shares = max(0, shares // 100 * 100)
        if shares <= 0:
            action = "持有"
            adjustments.append("减仓股数为 0，改为持有")
    elif action == "清仓":
        shares = position_shares
    else:
        shares = 0

    reasons = [str(text)[:120] for text in (raw.get("reasons") or []) if str(text).strip()]
    if not reasons:
        reasons = item.get("flags") or ["未触发硬约束"]
    evidence = [str(text)[:80] for text in (raw.get("evidence") or []) if str(text).strip()]
    if not evidence:
        evidence = [
            f"weight:{item.get('weight_pct')}%",
            f"pnl:{item.get('pnl_pct')}%",
        ]
    confidence = max(0, min(100, _int(raw.get("confidence"), 50)))
    return {
        "symbol": item["symbol"],
        "name": item.get("name") or item["symbol"],
        "action": action,
        "shares": shares,
        "price": float(item.get("price") or 0.0),
        "urgency": str(raw.get("urgency") or ("下一交易日" if action in {"减仓", "清仓"} else "观察"))[:20],
        "reasons": reasons[:4],
        "evidence": evidence[:5],
        "invalidates_if": str(raw.get("invalidates_if") or "")[:160],
        "confidence": confidence,
        "adjustments": adjustments,
    }


def _validate(raw: dict[str, Any], ctx: dict[str, Any], rule_data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("模型输出不是 JSON 对象")
    raw_actions = [item for item in (raw.get("actions") or []) if isinstance(item, dict)]
    by_symbol = {str(item.get("symbol")): item for item in raw_actions}
    actions = []
    for item in rule_data["positions"]:
        actions.append(_normalise_action(item, by_symbol.get(item["symbol"]) or {}))
    priority = {"清仓": 0, "减仓": 1, "加仓": 2, "持有": 3, "观察": 4}
    actions.sort(key=lambda item: (priority.get(item["action"], 9), -item["confidence"]))
    portfolio = raw.get("portfolio") if isinstance(raw.get("portfolio"), dict) else {}
    return {
        "portfolio": {
            "risk": str(portfolio.get("risk") or "中")[:4],
            "summary": str(portfolio.get("summary") or "")[:300],
        },
        "actions": actions[:MAX_ACTIONS],
        "cash_plan": str(raw.get("cash_plan") or "")[:300],
        "data_gaps": [str(item)[:80] for item in (raw.get("data_gaps") or [])][:8],
        "degraded": False,
    }


def _fallback(ctx: dict[str, Any], rule_data: dict[str, Any], reason: str) -> dict[str, Any]:
    actions = []
    for item in rule_data["positions"]:
        choice = rules.fallback_action(item)
        normalized = _normalise_action(item, choice)
        actions.append(normalized)
    priority = {"清仓": 0, "减仓": 1, "加仓": 2, "持有": 3, "观察": 4}
    actions.sort(key=lambda item: priority.get(item["action"], 9))
    flags = rule_data["portfolio"].get("flags") or []
    return {
        "portfolio": {
            "risk": "中",
            "summary": "规则模式：" + ("；".join(flags[:3]) if flags else "未触发硬约束，维持仓位"),
        },
        "actions": actions,
        "cash_plan": f"现金 {rule_data['portfolio']['cash_pct']:.1f}%；仅可用于现有持仓加仓。",
        "data_gaps": ctx.get("data_gaps") or [],
        "degraded": True,
        "degraded_reason": reason[:200],
    }


def _payload(ctx: dict[str, Any], rule_data: dict[str, Any]) -> dict[str, Any]:
    return {
        "day": ctx["day"],
        "profile": {
            "level": ctx["profile"]["level"],
            "label": ctx["profile"]["label"],
            "max_single_pct": ctx["profile"]["max_single_pct"],
            "max_sector_pct": ctx["profile"]["max_sector_pct"],
            "cash_floor_pct": ctx["profile"]["cash_floor_pct"],
            "stop_loss_pct": ctx["profile"]["stop_loss_pct"],
            "take_profit_pct": ctx["profile"]["take_profit_pct"],
        },
        "market": ctx["market"],
        "account": {
            "cash": ctx["account"]["cash"],
            "cash_pct": ctx["account"]["cash_pct"],
            "total": ctx["account"]["total"],
        },
        "rules": {
            "portfolio": rule_data["portfolio"],
            "positions": [
                {
                    "symbol": item["symbol"],
                    "name": item["name"],
                    "industry": item.get("industry"),
                    "shares": item["shares"],
                    "avg_cost": item["avg_cost"],
                    "price": item["price"],
                    "weight_pct": item["weight_pct"],
                    "pnl_pct": item["pnl_pct"],
                    "hold_days": item["hold_days"],
                    "allowed_actions": item["allowed_actions"],
                    "required": item["required"],
                    "add_ok": item["add_ok"],
                    "add_shares_max": item["add_shares_max"],
                    "add_blocked_reason": item["add_blocked_reason"],
                    "flags": item["flags"],
                    "metrics": item.get("metrics"),
                    "run": item.get("run"),
                }
                for item in rule_data["positions"]
            ],
        },
        "data_gaps": ctx.get("data_gaps") or [],
    }


async def generate(force: bool = False) -> dict[str, Any]:
    profile = store.get_profile()
    ctx = context.build(profile["level"])
    rule_data = rules.evaluate(ctx, ctx["profile"])
    cached = store.find(ctx["snapshot_hash"])
    if cached and not force:
        return cached

    skill = skills.for_role("manual")
    skill_label = skill.label if skill else ""
    model = ""
    prompt_tokens = completion_tokens = 0
    degraded = False
    try:
        client = ChatClient()
        ok, reason = client.available()
        if not ok:
            raise RuntimeError(reason)
        system = prompts.SYSTEM + (f"\n\n{skill.prompt_block()}" if skill else "")
        raw = await client.complete_json(
            system, json.dumps(_payload(ctx, rule_data), ensure_ascii=False),
            max_tokens=3000,
        )
        advice = _validate(raw, ctx, rule_data)
        model = client.model
        usage = client.usage.as_dict()
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
    except Exception as exc:  # noqa: BLE001 - rule fallback is a feature, not an error
        advice = _fallback(ctx, rule_data, str(exc))
        degraded = True

    advice.update({
        "day": ctx["day"],
        "as_of": ctx["as_of"],
        "profile": {"level": ctx["profile"]["level"], "version": ctx["profile"]["version"],
                    "label": ctx["profile"]["label"]},
        "market": ctx["market"],
        "rules": {"portfolio": rule_data["portfolio"],
                  "constraints": rule_data["constraints"]},
        "snapshot_hash": ctx["snapshot_hash"],
        "skill": skill_label,
    })
    if force:
        advice_id = store.replace(
            snapshot_hash=ctx["snapshot_hash"], day=ctx["day"], as_of=ctx["as_of"],
            profile=ctx["profile"], market=ctx["market"], context=ctx,
            advice=advice, model=model, prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens, degraded=degraded, skill=skill_label,
        )
    else:
        advice_id = store.save(
            day=ctx["day"], as_of=ctx["as_of"], snapshot_hash=ctx["snapshot_hash"],
            profile=ctx["profile"], market=ctx["market"], context=ctx,
            advice=advice, model=model, prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens, degraded=degraded, skill=skill_label,
        )
    if skill_label:
        try:
            skills.record("paper_advice", advice_id, "manual")
        except Exception:  # noqa: BLE001 - skill bookkeeping never blocks advice
            pass
    from app.paper.advice import outcomes

    _kick_refresh()
    return outcomes.attach(store.get(advice_id)) or {}


def latest() -> Optional[dict[str, Any]]:
    from app.paper.advice import outcomes

    _kick_refresh()
    return outcomes.attach(store.latest())


def history(limit: int = 20) -> list[dict[str, Any]]:
    from app.paper.advice import outcomes

    _kick_refresh()
    return [outcomes.attach(item) for item in store.history(limit)]


def refresh_outcomes() -> int:
    from app.paper.advice import outcomes

    return outcomes.refresh()


def stats() -> dict[str, Any]:
    from app.paper.advice import outcomes

    _kick_refresh()
    return outcomes.stats()
