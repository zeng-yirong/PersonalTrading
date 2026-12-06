"""LLM hypothesis generation for factor formulas.

The model only proposes expressions. Parsing, validation and evaluation are done
by the same deterministic pipeline as templates/GP; a model response can never
bypass the gates. Without an API key this module returns an empty list.
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.factor import dsl, zoo

SYSTEM = (
    "你是 A 股量化因子研究员。只输出 JSON："
    '{"factors":[{"formula":"...","hypothesis":"...","direction":1}]}。'
    "formula 只能使用给定变量和算子，不能有未来函数，不能是裸价格/市值水平；"
    "每个因子必须有经济假设。没有合理新想法时返回空数组。"
)


def _variables() -> str:
    return "、".join(dsl.VARIABLES)


def _operators() -> str:
    return "、".join(sorted(dsl.OPS))


def generate(limit: int = 10, model: str = "") -> list[dict[str, Any]]:
    try:
        from app.agents.llm import ChatClient
    except Exception:  # noqa: BLE001 - optional dependency
        return []
    client = ChatClient(model=model or "")
    available, _reason = client.available()
    if not available:
        return []

    prompt = (
        f"可用变量：{_variables()}\n可用算子：{_operators()}\n"
        f"请给出最多 {int(limit)} 个与常见动量/价值/规模因子不同的日频候选。"
        "窗口只能用 5/10/20/60/120。公式示例：cs_rank(ts_mean(mf_net_20d, 20))。"
    )
    try:
        reply = asyncio.run(
            client.complete_json(SYSTEM, prompt, max_tokens=1600, temperature=0.3)
        )
    except Exception:  # noqa: BLE001 - model/network failure must not break mining
        return []

    usage = client.usage.as_dict()
    try:
        zoo.record_ai_usage(
            model=client.last_response_model or client.model,
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            candidates=len(reply.get("factors") or []) if isinstance(reply, dict) else 0,
        )
    except Exception:  # noqa: BLE001 - accounting must not break generation
        pass

    items = reply.get("factors") if isinstance(reply, dict) else None
    if not isinstance(items, list):
        return []
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        formula = str(item.get("formula") or "").strip()
        if not formula:
            continue
        try:
            ast = dsl.validate(dsl.parse(formula), require_operator=True)
        except dsl.DslError:
            continue
        digest = dsl.formula_hash(ast)
        if digest in seen:
            continue
        seen.add(digest)
        output.append({
            "ast": ast,
            "text": dsl.to_text(ast),
            "hash": digest,
            "hypothesis": str(item.get("hypothesis") or ""),
            "direction": int(item.get("direction") or 0),
        })
        if len(output) >= int(limit):
            break
    return output
