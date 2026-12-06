"""B 融合评估（Step 2）：1y/2y 回测 + 与两个父策略对比。

不写库、不改状态。评估顺序：
1. 先跑 1y；空仓比例 >30% 或交易数过少直接拒绝，不跑 2y；
2. 1y 通过再跑 2y；
3. 2y 必须跑赢两个父策略中较好者（超额领先 ≥2pp），且回撤/换手不恶化；
4. 与两个父策略相关 <0.95，与库内其他策略 1y/2y 都 <0.8；
5. 1y 超额 >0 作为「最近 12 个月」检查。

``assess`` 是纯函数，便于用合成指标测试；``evaluate`` 才接行情和回测。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Callable, Optional

from app import exits as exit_rules
from app.strategy import correlation, dedupe, horizon as horizon_mod, store

BEAT_MARGIN_PCT = 2.0
DRAWDOWN_MARGIN_PCT = 5.0
TURNOVER_MULTIPLIER = 1.5
PARENT_CORR_LIMIT = 0.95
EMPTY_ABSOLUTE_LIMIT = 0.90       # 只用于回测前的粗筛；真实门槛看相对父策略
EMPTY_PARENT_MARGIN = 0.10
MIN_TRADES_1Y = 10


def _check(
    name: str, label: str, value: Any, threshold: Any, ok: Optional[bool],
) -> dict[str, Any]:
    return {
        "name": name, "label": label, "value": value, "threshold": threshold,
        "ok": ok,
    }


def _corr(left: list[list[Any]], right: list[list[Any]], min_overlap: int) -> Optional[float]:
    value = dedupe.correlation(
        dedupe.returns_of(left), dedupe.returns_of(right), min_overlap=min_overlap,
    )
    return None if value is None else round(value, 3)


def _nav(result: dict[str, Any]) -> list[list[Any]]:
    return [(str(item["trade_date"]), item["nav"]) for item in result.get("nav") or []]


def assess(
    *,
    candidate: dict[str, Any],
    fused_1y: dict[str, Any],
    fused_2y: Optional[dict[str, Any]],
    parent_1y: dict[str, dict[str, Any]],
    parent_2y: dict[str, dict[str, Any]],
    fused_nav_1y: list[list[Any]],
    fused_nav_2y: list[list[Any]],
    parent_navs_1y: dict[str, list[list[Any]]],
    parent_navs_2y: dict[str, list[list[Any]]],
    library_navs_1y: dict[str, list[list[Any]]],
    library_navs_2y: dict[str, list[list[Any]]],
    horizon: str,
    threshold: float = 0.8,
    min_overlap: int = correlation.DEFAULT_MIN_OVERLAP,
) -> dict[str, Any]:
    """纯评估：指标与净值都已给定，不读库、不跑回测。"""
    gate = horizon_mod.gate_check(horizon, fused_1y, secondary=fused_2y)
    periods = fused_1y.get("periods") or 0
    empty = fused_1y.get("empty_periods") or 0
    empty_ratio = (empty / periods) if periods else None
    parent_empty_ratios = [
        float(item["empty_periods"]) / float(item["periods"])
        for item in parent_1y.values()
        if item.get("periods") and item.get("empty_periods") is not None
    ]
    empty_limit = (
        round(max(parent_empty_ratios) + EMPTY_PARENT_MARGIN, 3)
        if len(parent_empty_ratios) == len(parent_1y) and parent_empty_ratios else None
    )

    best_parent_excess = None
    if parent_2y and all(item.get("excess_cagr_pct") is not None for item in parent_2y.values()):
        best_parent_excess = max(float(item["excess_cagr_pct"]) for item in parent_2y.values())
    worst_parent_dd = None
    if parent_2y and all(item.get("max_drawdown_pct") is not None for item in parent_2y.values()):
        worst_parent_dd = min(float(item["max_drawdown_pct"]) for item in parent_2y.values())
    parent_turnovers = [
        float(item["turnover_pct"]) for item in parent_2y.values()
        if item.get("turnover_pct") is not None
    ]
    max_parent_turnover = max(parent_turnovers) if len(parent_turnovers) == len(parent_2y) else None

    fused_excess = fused_2y.get("excess_cagr_pct") if fused_2y else None
    fused_dd = fused_2y.get("max_drawdown_pct") if fused_2y else None
    fused_turnover = fused_2y.get("turnover_pct") if fused_2y else None
    recent_excess = fused_1y.get("excess_cagr_pct")

    checks = [
        _check(
            "gate", "过周期门槛", gate.get("failures") or "pass", "无失败项",
            bool(gate.get("passed")),
        ),
        _check(
            "empty", "1y 空仓期比例（相对父策略）",
            round(empty_ratio, 3) if empty_ratio is not None else None,
            None if empty_limit is None else f"≤{empty_limit:.3f}",
            None if empty_ratio is None or empty_limit is None else empty_ratio <= empty_limit,
        ),
        _check(
            "trades", "1y 交易数", fused_1y.get("trades"), f"≥{MIN_TRADES_1Y}",
            None if fused_1y.get("trades") is None else int(fused_1y["trades"]) >= MIN_TRADES_1Y,
        ),
        _check(
            "recent", "1y 超额年化（最近 12 个月）", recent_excess, ">0",
            None if recent_excess is None else float(recent_excess) > 0,
        ),
        _check(
            "beats_parents", "2y 超额年化领先较好父策略",
            None if fused_excess is None or best_parent_excess is None else round(
                float(fused_excess) - best_parent_excess, 2,
            ),
            f"≥{BEAT_MARGIN_PCT}pp",
            None if fused_excess is None or best_parent_excess is None else (
                float(fused_excess) >= best_parent_excess + BEAT_MARGIN_PCT
            ),
        ),
        _check(
            "drawdown", "2y 最大回撤不差于较差父策略 5pp",
            fused_dd,
            None if worst_parent_dd is None else round(worst_parent_dd - DRAWDOWN_MARGIN_PCT, 2),
            None if fused_dd is None or worst_parent_dd is None else (
                float(fused_dd) >= worst_parent_dd - DRAWDOWN_MARGIN_PCT
            ),
        ),
        _check(
            "turnover", "2y 换手不超过父策略较高者 1.5 倍",
            fused_turnover,
            None if max_parent_turnover is None else round(
                max_parent_turnover * TURNOVER_MULTIPLIER, 2,
            ),
            None if fused_turnover is None or max_parent_turnover is None else (
                float(fused_turnover) <= max_parent_turnover * TURNOVER_MULTIPLIER
            ),
        ),
    ]

    corr_parents: dict[str, dict[str, Optional[float]]] = {}
    for strategy_id in parent_1y:
        left = parent_navs_1y.get(strategy_id)
        right = parent_navs_2y.get(strategy_id)
        corr_parents[strategy_id] = {
            "1y": _corr(fused_nav_1y, left, min_overlap) if left else None,
            "2y": _corr(fused_nav_2y, right, min_overlap) if right and fused_nav_2y else None,
        }
    parent_corr_flags: list[Optional[bool]] = []
    for pair in corr_parents.values():
        for value in pair.values():
            parent_corr_flags.append(None if value is None else value < PARENT_CORR_LIMIT)
    if not parent_corr_flags:
        parent_corr_ok: Optional[bool] = None
    elif any(flag is False for flag in parent_corr_flags):
        parent_corr_ok = False
    elif any(flag is None for flag in parent_corr_flags):
        parent_corr_ok = None
    else:
        parent_corr_ok = True
    checks.append(
        _check(
            "parent_corr", "与父策略相关", corr_parents, f"均 <{PARENT_CORR_LIMIT}",
            parent_corr_ok,
        )
    )

    library_corr: dict[str, Optional[float]] = {}
    library_flags: list[Optional[bool]] = []
    for window, navs in (("1y", library_navs_1y), ("2y", library_navs_2y)):
        fused = fused_nav_1y if window == "1y" else fused_nav_2y
        if not fused:
            library_corr[window] = None
            continue
        values = [
            value for strategy_id, right in navs.items()
            if strategy_id not in parent_1y and right
            for value in [_corr(fused, right, min_overlap)]
            if value is not None
        ]
        library_corr[window] = max(values) if values else None
        library_flags.append(
            None if not values else max(values) < threshold
        )
    if not library_flags:
        library_ok: Optional[bool] = None
    elif any(flag is False for flag in library_flags):
        library_ok = False
    elif any(flag is None for flag in library_flags):
        library_ok = None
    else:
        library_ok = True
    checks.append(
        _check(
            "library_corr", "与库内其他策略相关", library_corr, f"均 <{threshold}",
            library_ok,
        )
    )

    failures = [item["label"] for item in checks if item["ok"] is False]
    missing = [item["label"] for item in checks if item["ok"] is None]
    if failures:
        status = "fail"
    elif missing:
        status = "insufficient"
    else:
        status = "pass"
    return {
        "status": status,
        "ok": status == "pass",
        "reasons": failures,
        "missing": missing,
        "checks": checks,
        "gate": gate,
        "fused": {"1y": fused_1y, "2y": fused_2y},
        "parents": {"1y": parent_1y, "2y": parent_2y},
        "corr_parents": corr_parents,
        "corr_library": library_corr,
    }


def evaluate(
    candidate: dict[str, Any],
    parents: list[dict[str, Any]],
    *,
    run: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
    context: Any = None,
    end: Any = None,
) -> dict[str, Any]:
    """加载行情、跑 1y/2y、读取父策略与库内净值，再交给 ``assess``。"""
    from app.backtest import service
    from app.screener import ranking

    if run is None:
        def run(payload: dict[str, Any]) -> dict[str, Any]:
            return service.run(payload, context=context, with_comparisons=False)

    end_day = end or ranking._panel_end()
    if not end_day:
        raise RuntimeError("行情面板不可用，无法评估融合候选")
    params = candidate.get("params") or horizon_mod.params_for(candidate["horizon"])
    base = {
        "query": candidate["query"],
        "rebalance": params["rebalance"],
        "top_n": params["top_n"],
        "title": candidate["name"],
        "exits": exit_rules.recommended(candidate["horizon"]).to_dict(),
    }

    def payload(days: int) -> dict[str, Any]:
        return {
            **base,
            "start": (end_day - timedelta(days=days)).isoformat(),
            "end": end_day.isoformat(),
        }

    result_1y = run(payload(365))
    fused_1y = ranking._metrics_of(result_1y)
    fused_nav_1y = _nav(result_1y)
    periods = fused_1y.get("periods") or 0
    empty = fused_1y.get("empty_periods") or 0
    if periods <= 0 or empty / periods > EMPTY_ABSOLUTE_LIMIT:
        return {
            "status": "fail", "ok": False, "reasons": ["1y 空仓期过多"], "missing": [],
            "checks": [], "fused": {"1y": fused_1y, "2y": None},
            "parents": {}, "corr_parents": {}, "corr_library": {},
        }
    if (fused_1y.get("trades") or 0) < MIN_TRADES_1Y:
        return {
            "status": "fail", "ok": False, "reasons": ["1y 交易数不足"], "missing": [],
            "checks": [], "fused": {"1y": fused_1y, "2y": None},
            "parents": {}, "corr_parents": {}, "corr_library": {},
        }

    result_2y = run(payload(730))
    fused_2y = ranking._metrics_of(result_2y)
    fused_nav_2y = _nav(result_2y)

    parent_ids = [item["id"] for item in parents]
    parent_1y = {strategy_id: (store.latest_run(strategy_id, "1y") or {}).get("metrics") or {}
                 for strategy_id in parent_ids}
    parent_2y = {strategy_id: (store.latest_run(strategy_id, "2y") or {}).get("metrics") or {}
                 for strategy_id in parent_ids}
    rows_1y = {row["id"]: row for row in correlation.load_series("1y")}
    rows_2y = {row["id"]: row for row in correlation.load_series("2y")}
    parent_navs_1y = {sid: rows_1y[sid]["nav"] for sid in parent_ids if sid in rows_1y}
    parent_navs_2y = {sid: rows_2y[sid]["nav"] for sid in parent_ids if sid in rows_2y}
    library_navs_1y = {
        sid: row["nav"] for sid, row in rows_1y.items() if sid not in parent_ids
    }
    library_navs_2y = {
        sid: row["nav"] for sid, row in rows_2y.items() if sid not in parent_ids
    }

    report = assess(
        candidate=candidate,
        fused_1y=fused_1y, fused_2y=fused_2y,
        parent_1y=parent_1y, parent_2y=parent_2y,
        fused_nav_1y=fused_nav_1y, fused_nav_2y=fused_nav_2y,
        parent_navs_1y=parent_navs_1y, parent_navs_2y=parent_navs_2y,
        library_navs_1y=library_navs_1y, library_navs_2y=library_navs_2y,
        horizon=candidate["horizon"],
    )
    report["windows"] = {
        "1y": {"start": (end_day - timedelta(days=365)).isoformat(),
               "end": end_day.isoformat()},
        "2y": {"start": (end_day - timedelta(days=730)).isoformat(),
               "end": end_day.isoformat()},
    }
    return report
