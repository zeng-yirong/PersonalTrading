"""B 融合器 v1：条件合并、算子、冲突检测与血缘。"""

from __future__ import annotations

import pytest

from app.screener import query as screen_query
from app.strategy import fusion


def _parent(
    strategy_id: str,
    filters: list[dict],
    sort: list[dict] | None = None,
    *,
    boards: list[str] | None = None,
    industries: list[str] | None = None,
    status: str = "watch",
    horizon: str = "mid",
) -> dict:
    return {
        "id": strategy_id,
        "name": strategy_id,
        "status": status,
        "horizon": horizon,
        "params": {},
        "query": {
            "filters": filters,
            "sort": sort or [{"field": "pe_ttm", "desc": False}],
            "universe": {
                "asset_type": "stock",
                "boards": boards or [],
                "industries": industries or [],
                "exclude_st": True,
            },
        },
    }


def _build(parents, **overrides):
    options = dict(
        operator="and",
        sort_from=parents[0]["id"],
        horizon="mid",
        name="融合测试",
        hypothesis="两个条件同时成立",
        invalidation="2 年超额转负时停用",
    )
    options.update(overrides)
    return fusion.build(parents, **options)


def test_and_merges_filters_and_keeps_stricter_bounds():
    left = _parent("a", [{"field": "pe_ttm", "op": "<=", "value": 20},
                         {"field": "roe", "op": ">=", "value": 10}])
    right = _parent("b", [{"field": "pe_ttm", "op": "<=", "value": 15},
                          {"field": "dv_ttm", "op": ">=", "value": 3}])
    candidate = _build([left, right])
    filters = {item["field"]: item for item in candidate["query"]["filters"]}

    assert filters["pe_ttm"] == {"field": "pe_ttm", "op": "<=", "value": 15.0}
    assert filters["roe"]["op"] == ">="
    assert filters["dv_ttm"]["op"] == ">="
    assert candidate["query"]["sort"] == [{"field": "pe_ttm", "desc": False}]


def test_duplicate_filter_is_removed():
    left = _parent("a", [{"field": "pe_ttm", "op": "<=", "value": 20}])
    right = _parent("b", [{"field": "pe_ttm", "op": "<=", "value": 20}])
    candidate = _build([left, right])
    assert len(candidate["query"]["filters"]) == 1


def test_conflicting_equalities_are_rejected():
    left = _parent("a", [{"field": "industry", "op": "==", "value": "银行"}])
    right = _parent("b", [{"field": "industry", "op": "==", "value": "券商"}])
    with pytest.raises(fusion.FusionError, match="相等值"):
        _build([left, right])


def test_between_and_in_intersect():
    left = _parent("a", [
        {"field": "pe_ttm", "op": "between", "value": [10, 30]},
        {"field": "industry", "op": "in", "value": ["银行", "券商"]},
    ])
    right = _parent("b", [
        {"field": "pe_ttm", "op": "between", "value": [20, 25]},
        {"field": "industry", "op": "in", "value": ["券商", "保险"]},
    ])
    candidate = _build([left, right])
    filters = {item["field"]: item for item in candidate["query"]["filters"]}

    assert filters["pe_ttm"] == {"field": "pe_ttm", "op": "between", "value": [20.0, 25.0]}
    assert filters["industry"] == {"field": "industry", "op": "in", "value": ["券商"]}


def test_disjoint_boards_are_rejected():
    left = _parent("a", [{"field": "pe_ttm", "op": "<=", "value": 20}], boards=["主板"])
    right = _parent("b", [{"field": "pe_ttm", "op": "<=", "value": 20}], boards=["创业板"])
    with pytest.raises(fusion.FusionError, match="boards"):
        _build([left, right])


def test_too_many_filters_are_rejected():
    fields = ("pe_ttm", "pb", "dv_ttm", "total_mv", "roe", "gross_margin", "net_margin")
    left = _parent("a", [{"field": field, "op": ">=", "value": 1} for field in fields])
    right = _parent(
        "b",
        [{"field": field, "op": ">=", "value": 1}
         for field in ("debt_ratio", "revenue_yoy", "profit_yoy", "ret5", "ret20",
                       "ret60", "turnover_rate")],
    )
    with pytest.raises(fusion.FusionError, match="上限"):
        _build([left, right])


def test_select_sort_takes_filters_from_one_and_sort_from_the_other():
    selector = _parent("a", [{"field": "pe_ttm", "op": "<=", "value": 20}],
                       sort=[{"field": "pe_ttm", "desc": False}])
    ranker = _parent("b", [{"field": "roe", "op": ">=", "value": 10}],
                     sort=[{"field": "roe", "desc": True}])
    candidate = _build(
        [selector, ranker], operator="select_sort",
        select_from="a", sort_from="b",
    )
    assert candidate["query"]["filters"] == [
        {"field": "pe_ttm", "op": "<=", "value": 20}
    ]
    assert candidate["query"]["sort"] == [{"field": "roe", "desc": True}]


def test_select_sort_rejects_same_parent():
    parent = _parent("a", [{"field": "pe_ttm", "op": "<=", "value": 20}])
    other = _parent("b", [{"field": "roe", "op": ">=", "value": 10}])
    with pytest.raises(fusion.FusionError, match="两条不同策略"):
        _build([parent, other], operator="select_sort", select_from="a", sort_from="a")


def test_build_requires_two_distinct_valid_parents():
    parent = _parent("a", [{"field": "pe_ttm", "op": "<=", "value": 20}])
    other = _parent("b", [{"field": "roe", "op": ">=", "value": 10}])
    with pytest.raises(fusion.FusionError, match="两条父策略"):
        _build([parent])
    with pytest.raises(fusion.FusionError, match="不能重复"):
        _build([parent, parent])
    with pytest.raises(fusion.FusionError, match="champion/watch"):
        _build([parent, {**other, "status": "candidate"}])


def test_invalidation_is_required_and_id_is_deterministic():
    left = _parent("a", [{"field": "pe_ttm", "op": "<=", "value": 20}])
    right = _parent("b", [{"field": "roe", "op": ">=", "value": 10}])
    first = _build([left, right])
    second = _build([left, right])
    assert first["id"] == second["id"]
    assert first["provenance"]["origin"] == "ai_fused"
    assert len(first["provenance"]["parents"]) == 2
    assert first["provenance"]["parents"][0]["query_hash"]
    with pytest.raises(fusion.FusionError, match="失效条件"):
        _build([left, right], invalidation="")


def test_validate_flags_duplicate_rule_and_id_mismatch():
    left = _parent("a", [{"field": "pe_ttm", "op": "<=", "value": 20}])
    right = _parent("b", [{"field": "roe", "op": ">=", "value": 10}])
    candidate = _build([left, right])
    key = fusion.rule_key(screen_query.ScreenQuery.from_dict(candidate["query"]))

    assert fusion.validate(candidate, existing_keys=[]).get("ok") is True
    duplicate = fusion.validate(candidate, existing_keys=[key])
    assert duplicate["ok"] is False
    assert "重复" in duplicate["reasons"][0]

    candidate["id"] = "x-wrong"
    mismatch = fusion.validate(candidate)
    assert any("id" in reason for reason in mismatch["reasons"])
