"""B 的融合器（v1）：把两条已有策略按固定算子拼成一条新规则。

这不是组合加权：输出仍是一条 ``ScreenQuery``，进入现有策略库状态机，回测、
门槛、观察期、去重规则都不变。Agent 只能选父策略和算子，不能写权重、参数或
自由 SQL。

v1 只有两种算子：
* ``and``：合并两条父策略的筛选条件（全部 AND），排序继承其中一条；
* ``select_sort``：选股条件和 universe 来自一条，排序来自另一条。

设计约束：父策略只用 champion/watch；每条父策略的 query 在融合时快照，之后
父策略被改也不影响血缘。构建是纯函数，不写库。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable, Optional

from app.screener import query as screen_query
from app.screener.fields import BY_NAME, NUMERIC_KINDS
from app.strategy import horizon as horizon_mod

ORIGIN = "ai_fused"
OPERATORS = ("and", "select_sort")
PARENT_STATUSES = ("champion", "watch")
PROMPT_ID = "strategy-fusion-prompt@v0.1"


class FusionError(ValueError):
    """融合提案不合法：父策略、算子、条件冲突或规则重复。"""


def _hash(payload: Any) -> str:
    return hashlib.sha1(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:10]


def _query(strategy: dict[str, Any]) -> screen_query.ScreenQuery:
    raw = strategy.get("query")
    if not isinstance(raw, dict):
        raise FusionError(f"父策略 {strategy.get('id')} 缺少 query")
    try:
        return screen_query.ScreenQuery.from_dict(raw)
    except screen_query.QueryError as exc:
        raise FusionError(f"父策略 {strategy.get('id')} 的 query 不合法：{exc}") from exc


def rule_key(parsed: screen_query.ScreenQuery) -> tuple:
    from app.strategy.generator import _rule_key

    return _rule_key(parsed)


def rule_id(key: tuple) -> str:
    return f"x-{_hash({'rule': key})}"


def _unique(items: Iterable[screen_query.Filter]) -> list[screen_query.Filter]:
    seen: set[str] = set()
    out: list[screen_query.Filter] = []
    for item in items:
        token = json.dumps(
            [item.field, item.op, item.value], ensure_ascii=False, sort_keys=True,
        )
        if token in seen:
            continue
        seen.add(token)
        out.append(item)
    return out


def _lower(current: Optional[tuple[float, bool]], value: float, inclusive: bool):
    if current is None or value > current[0] or (value == current[0] and not inclusive):
        return (value, inclusive)
    return current


def _upper(current: Optional[tuple[float, bool]], value: float, inclusive: bool):
    if current is None or value < current[0] or (value == current[0] and not inclusive):
        return (value, inclusive)
    return current


def _merge_numeric(field: str, items: list[screen_query.Filter]) -> list[screen_query.Filter]:
    equals: set[float] = set()
    in_sets: list[set[float]] = []
    lower: Optional[tuple[float, bool]] = None
    upper: Optional[tuple[float, bool]] = None
    rest: list[screen_query.Filter] = []
    for item in _unique(items):
        op = item.op
        if op == "==":
            equals.add(float(item.value))
        elif op == "in":
            in_sets.append({float(value) for value in item.value})
        elif op == "between":
            lower = _lower(lower, float(item.value[0]), True)
            upper = _upper(upper, float(item.value[1]), True)
        elif op in (">", ">="):
            lower = _lower(lower, float(item.value), op == ">=")
        elif op in ("<", "<="):
            upper = _upper(upper, float(item.value), op == "<=")
        else:
            rest.append(item)

    def within(value: float) -> bool:
        if lower and (value < lower[0] or (value == lower[0] and not lower[1])):
            return False
        if upper and (value > upper[0] or (value == upper[0] and not upper[1])):
            return False
        return True

    if len(equals) > 1:
        raise FusionError(f"{field} 同时要求多个相等值")
    if equals:
        value = next(iter(equals))
        if in_sets and value not in set.intersection(*in_sets):
            raise FusionError(f"{field} 的相等值与 in 列表不相交")
        if not within(value):
            raise FusionError(f"{field} 的相等值越出区间")
        if any(item.op == "!=" and float(item.value) == value for item in rest):
            raise FusionError(f"{field} 的相等值与 != 冲突")
        return [screen_query.Filter(field, "==", value)] + rest

    if in_sets:
        values = set.intersection(*in_sets)
        values = {value for value in values if within(value)}
        values = {
            value for value in values
            if not any(item.op == "!=" and float(item.value) == value for item in rest)
        }
        if not values:
            raise FusionError(f"{field} 的 in 列表与区间/!= 没有交集")
        return [screen_query.Filter(field, "in", sorted(values))] + rest

    if lower and upper:
        if lower[0] > upper[0] or (
            lower[0] == upper[0] and not (lower[1] and upper[1])
        ):
            raise FusionError(f"{field} 的上下界没有交集")
        if lower[0] == upper[0]:
            if any(item.op == "!=" and float(item.value) == lower[0] for item in rest):
                raise FusionError(f"{field} 的边界值与 != 冲突")
            return [screen_query.Filter(field, "==", lower[0])] + rest
        if lower[1] and upper[1]:
            return [screen_query.Filter(field, "between", [lower[0], upper[0]])] + rest

    out: list[screen_query.Filter] = []
    if lower:
        out.append(screen_query.Filter(field, ">=" if lower[1] else ">", lower[0]))
    if upper:
        out.append(screen_query.Filter(field, "<=" if upper[1] else "<", upper[0]))
    return out + rest


def _merge_text(field: str, items: list[screen_query.Filter]) -> list[screen_query.Filter]:
    equals = [item for item in items if item.op == "=="]
    values = {str(item.value) for item in equals}
    if len(values) > 1:
        raise FusionError(f"{field} 同时要求多个文本相等值")
    in_sets = [
        {str(value) for value in item.value} for item in items if item.op == "in"
    ]
    rest = [
        item for item in _unique(items) if item.op not in ("==", "in")
    ]
    if values:
        value = next(iter(values))
        if in_sets and value not in set.intersection(*in_sets):
            raise FusionError(f"{field} 的相等值与 in 列表不相交")
        return [screen_query.Filter(field, "==", value)] + rest
    if in_sets:
        common = set.intersection(*in_sets)
        if not common:
            raise FusionError(f"{field} 的 in 列表没有交集")
        return [screen_query.Filter(field, "in", sorted(common))] + rest
    return _unique(items)


def merge_filters(
    queries: Iterable[screen_query.ScreenQuery],
) -> list[screen_query.Filter]:
    grouped: dict[str, list[screen_query.Filter]] = {}
    for parsed in queries:
        for item in parsed.filters:
            grouped.setdefault(item.field, []).append(item)
    out: list[screen_query.Filter] = []
    for field, items in grouped.items():
        spec = BY_NAME.get(field)
        if spec is None:
            raise FusionError(f"未知字段 {field}")
        if spec.kind in NUMERIC_KINDS:
            out.extend(_merge_numeric(field, items))
        else:
            out.extend(_merge_text(field, items))
    if len(out) > screen_query.MAX_FILTERS:
        raise FusionError(f"融合后筛选条件 {len(out)} 条，超过上限 {screen_query.MAX_FILTERS}")
    return out


def merge_universe(queries: list[screen_query.ScreenQuery]) -> dict[str, Any]:
    assets = {item.asset_type for item in queries}
    if "all" in assets:
        assets.discard("all")
        if len(assets) > 1:
            raise FusionError("父策略的 asset_type 无法合并")
        asset_type = next(iter(assets)) if assets else "all"
    elif len(assets) == 1:
        asset_type = next(iter(assets))
    else:
        raise FusionError("父策略的 asset_type 不一致")

    def intersect(label: str, values: list[list[str]]) -> list[str]:
        present = [set(value) for value in values if value]
        if not present:
            return []
        common = set.intersection(*present)
        if not common:
            raise FusionError(f"父策略的 {label} 没有交集")
        return sorted(common)

    return {
        "asset_type": asset_type,
        "boards": intersect("boards", [item.boards for item in queries]),
        "industries": intersect("industries", [item.industries for item in queries]),
        "exclude_st": any(item.exclude_st for item in queries),
    }


def _sort_of(parsed: screen_query.ScreenQuery) -> list[dict[str, Any]]:
    if not parsed.sort:
        raise FusionError("父策略没有排序条件，无法继承")
    return [dict(item) for item in parsed.sort]


def _snapshot(strategy: dict[str, Any], parsed: screen_query.ScreenQuery) -> dict[str, Any]:
    return {
        "id": strategy["id"],
        "name": strategy.get("name") or strategy["id"],
        "status": strategy.get("status") or "",
        "horizon": strategy.get("horizon") or "long",
        "query_hash": _hash(parsed.to_dict()),
        "params": strategy.get("params") or {},
    }


def build(
    parents: list[dict[str, Any]],
    *,
    operator: str,
    sort_from: str,
    select_from: Optional[str] = None,
    horizon: str,
    name: str = "",
    hypothesis: str = "",
    invalidation: str = "",
    model: str = "unspecified",
) -> dict[str, Any]:
    """构建融合候选；不写库。父策略必须是两条不同的 champion/watch。"""
    if len(parents) != 2:
        raise FusionError("v1 只支持恰好两条父策略")
    if operator not in OPERATORS:
        raise FusionError(f"不支持的算子 {operator}")
    if horizon not in horizon_mod.HORIZONS:
        raise FusionError(f"不支持的周期 {horizon}")
    if not invalidation.strip():
        raise FusionError("融合策略必须有可验证的失效条件")

    by_id = {item["id"]: item for item in parents}
    if len(by_id) != 2:
        raise FusionError("父策略不能重复")
    for item in parents:
        if item.get("status") not in PARENT_STATUSES:
            raise FusionError(f"父策略 {item['id']} 不是 champion/watch")
    if sort_from not in by_id:
        raise FusionError(f"sort_from {sort_from} 不在父策略中")

    parsed = {item["id"]: _query(item) for item in parents}
    if operator == "and":
        queries = [parsed[item["id"]] for item in parents]
        universe = merge_universe(queries)
        filters = merge_filters(queries)
        sort = _sort_of(parsed[sort_from])
    else:
        if select_from not in by_id:
            raise FusionError("select_sort 需要有效的 select_from")
        if select_from == sort_from:
            raise FusionError("select_from 与 sort_from 必须是两条不同策略")
        universe = merge_universe([parsed[select_from]])
        filters = merge_filters([parsed[select_from]])
        sort = _sort_of(parsed[sort_from])

    title = (name.strip() or f"{parents[0]['name']} × {parents[1]['name']}")[:40]
    raw = {
        "title": title,
        "explanation": hypothesis.strip(),
        "universe": universe,
        "filters": [
            {"field": item.field, "op": item.op, "value": item.value}
            for item in filters
        ],
        "sort": sort,
        "limit": max(parsed[item["id"]].limit for item in parents),
    }
    try:
        candidate_query = screen_query.ScreenQuery.from_dict(raw)
        candidate_query.where()
        key = rule_key(candidate_query)
    except (screen_query.QueryError, ValueError) as exc:
        raise FusionError(f"融合 query 不合法：{exc}") from exc

    return {
        "id": rule_id(key),
        "name": title,
        "hypothesis": hypothesis.strip(),
        "invalidation": invalidation.strip(),
        "horizon": horizon,
        "query": candidate_query.to_dict(),
        "params": horizon_mod.params_for(horizon),
        "provenance": {
            "origin": ORIGIN,
            "operator": operator,
            "parents": [_snapshot(item, parsed[item["id"]]) for item in parents],
            "select_from": select_from,
            "sort_from": sort_from,
            "model": model,
            "prompt_id": PROMPT_ID,
            "verified": False,
        },
    }


def validate(
    candidate: dict[str, Any], *, existing_keys: Iterable[tuple] = (),
) -> dict[str, Any]:
    """结构、规则重复与血缘检查；不判断策略好坏。"""
    reasons: list[str] = []
    try:
        parsed = screen_query.ScreenQuery.from_dict(candidate.get("query") or {})
        parsed.where()
        key = rule_key(parsed)
    except (screen_query.QueryError, ValueError, TypeError) as exc:
        return {"ok": False, "reasons": [f"query 不合法：{exc}"], "rule_key": None, "rule_id": None}
    if key in set(existing_keys):
        reasons.append("与已有策略规则重复")
    if candidate.get("id") != rule_id(key):
        reasons.append("id 与规则 hash 不一致")
    if not candidate.get("invalidation"):
        reasons.append("缺少失效条件")
    parents = (candidate.get("provenance") or {}).get("parents") or []
    if len(parents) != 2:
        reasons.append("父策略快照数量不是 2")
    return {
        "ok": not reasons,
        "reasons": reasons,
        "rule_key": key,
        "rule_id": rule_id(key),
    }
