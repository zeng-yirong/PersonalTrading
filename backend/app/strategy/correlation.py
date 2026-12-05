"""策略相关性审计：日收益相关、持仓重叠与跨窗口重复。

这不是组合加权：它只回答「两个策略是不是同一份风险」。B 的融合生成用它筛选
父策略，避免把两个近亲拼成第三个副本。

本模块**只读**：不写库、不改策略状态。输出给融合器做父策略准入，也给去重判定。

规则与边界：
* 每个策略只取指定窗口最新一条已落 ``nav_json`` 的回测；
* 只比较 ``start/end/budget_mode`` 相同的 run，不一致的列入 ``excluded``；
* 相关至少 ``min_overlap`` 个共同交易日（1y 默认 60），不足不下结论；
* 持仓重叠按调仓期 ``entry_date`` 对齐，取 ``|A∩B| / min(|A|,|B|)``；
* 相关性只用于「是否重复」的准入，不做权重优化——1 年日频噪音大，
  且现金占比高的策略天然「低相关」，不等于分散有效（输出里带 ``exposure_pct``）。
"""

from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from itertools import combinations
from typing import Any, Iterable, Optional

from app.db import connection, now_iso
from app.strategy import dedupe

DEFAULT_THRESHOLD = 0.8
DEFAULT_MIN_OVERLAP = 60
ACTIVE_STATUSES = ("champion", "watch", "candidate")
STATUS_RANK = {"champion": 0, "watch": 1, "candidate": 2}
HIGH_OVERLAP_PCT = 80.0


def _loads(raw: Any, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def _budget_mode(metrics: dict[str, Any], periods: Iterable[dict[str, Any]]) -> str:
    mode = metrics.get("budget_mode")
    if mode:
        return str(mode)
    for period in periods:
        budget = period.get("budget") or {}
        if budget.get("version"):
            return str(budget["version"])
    return ""


def _holding_sets(periods: Iterable[dict[str, Any]]) -> dict[str, set[str]]:
    """调仓期 → 持仓代码集合。同一期可能有空仓，保留空集用于对齐。"""
    out: dict[str, set[str]] = {}
    for period in periods:
        key = period.get("entry_date") or period.get("signal_date") \
            or f"period-{period.get('index')}"
        out[str(key)] = {
            str(item.get("symbol"))
            for item in (period.get("holdings") or [])
            if item.get("symbol")
        }
    return out


def _series(row: dict[str, Any]) -> Optional[dict[str, Any]]:
    """把一条 run 变成可比较序列；没有 nav 的 run 直接丢弃。"""
    nav = row.get("nav") or []
    if not nav:
        return None
    metrics = row.get("metrics") or {}
    periods = row.get("periods") or []
    exposure = metrics.get("exposure_pct")
    return {
        "id": str(row["id"]),
        "name": row.get("name") or str(row["id"]),
        "status": row.get("status") or "",
        "source": row.get("source") or "",
        "run_id": row.get("run_id"),
        "start": row.get("start") or "",
        "end": row.get("end") or "",
        "budget_mode": _budget_mode(metrics, periods),
        "days": len(nav),
        "returns": dedupe.returns_of(nav),
        "holdings": _holding_sets(periods),
        "periods": len(periods),
        "cagr_pct": metrics.get("cagr_pct"),
        "excess_cagr_pct": metrics.get("excess_cagr_pct"),
        "max_drawdown_pct": metrics.get("max_drawdown_pct"),
        "exposure_pct": exposure,
        "cash_weight": (100.0 - float(exposure)) / 100.0 if exposure is not None else None,
    }


def _public(item: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "id", "name", "status", "source", "run_id", "start", "end", "budget_mode",
        "days", "periods", "cagr_pct", "excess_cagr_pct", "max_drawdown_pct",
        "exposure_pct", "cash_weight",
    )
    return {key: item.get(key) for key in keys}


def _overlap(
    left: dict[str, set[str]], right: dict[str, set[str]],
) -> tuple[Optional[float], int]:
    """平均持仓重叠率（%）与共同调仓期数；只统计两边都有持仓的期。"""
    values: list[float] = []
    for day in sorted(set(left) & set(right)):
        a, b = left[day], right[day]
        if not a or not b:
            continue
        values.append(len(a & b) / min(len(a), len(b)))
    if not values:
        return None, 0
    return round(statistics.fmean(values) * 100.0, 1), len(values)


def _common_days(a: dict[str, float], b: dict[str, float]) -> int:
    return len(set(a) & set(b))


def build(
    rows: Iterable[dict[str, Any]],
    *,
    threshold: float = DEFAULT_THRESHOLD,
    min_overlap: int = DEFAULT_MIN_OVERLAP,
) -> dict[str, Any]:
    """纯计算：输入 run 行，输出矩阵。不碰数据库，便于测试。"""
    prepared = [item for item in (_series(row) for row in rows) if item]
    if not prepared:
        return {
            "start": "", "end": "", "budget_mode": "",
            "threshold": threshold, "min_overlap": min_overlap,
            "summary": {
                "strategies": 0, "pairs": 0, "comparable_pairs": 0,
                "duplicate_pairs": 0, "median_corr": None, "max_corr": None,
                "median_overlap_pct": None, "high_overlap_pairs": 0,
            },
            "strategies": [], "pairs": [], "duplicates": [], "excluded": [],
        }

    groups = Counter((item["start"], item["end"], item["budget_mode"]) for item in prepared)
    # 基准组取条数最多的一组；同票取 end 更晚的（滚动窗口更近）。
    base = max(groups, key=lambda key: (groups[key], key[1]))
    kept = [
        item for item in prepared
        if (item["start"], item["end"], item["budget_mode"]) == base
    ]
    excluded = [
        {
            "id": item["id"],
            "name": item["name"],
            "reason": "窗口不一致：{}~{} / {}（基准 {}~{} / {}）".format(
                item["start"], item["end"], item["budget_mode"] or "未知预算",
                base[0], base[1], base[2] or "未知预算",
            ),
        }
        for item in prepared
        if (item["start"], item["end"], item["budget_mode"]) != base
    ]
    kept.sort(key=lambda item: item["id"])

    pairs: list[dict[str, Any]] = []
    for a, b in combinations(kept, 2):
        common = _common_days(a["returns"], b["returns"])
        corr = dedupe.correlation(a["returns"], b["returns"], min_overlap=min_overlap)
        overlap_pct, overlap_periods = _overlap(a["holdings"], b["holdings"])
        corr_reason = None
        if corr is None:
            corr_reason = (
                f"重叠交易日 {common} < {min_overlap}，不下结论"
                if common < min_overlap
                else "收益序列方差为 0，无法计算相关"
            )
        overlap_reason = None
        if overlap_pct is None:
            overlap_reason = "没有共同的调仓期（或两边均为空仓），不算重叠"
        pairs.append(
            {
                "a": a["id"], "b": b["id"],
                "a_name": a["name"], "b_name": b["name"],
                "corr": None if corr is None else round(corr, 3),
                "common_days": common,
                "a_days": len(a["returns"]), "b_days": len(b["returns"]),
                "overlap_pct": overlap_pct,
                "common_periods": overlap_periods,
                "duplicate": corr is not None and corr >= threshold,
                "corr_reason": corr_reason,
                "overlap_reason": overlap_reason,
            }
        )
    pairs.sort(
        key=lambda row: (
            row["corr"] is None,
            -(row["corr"] if row["corr"] is not None else 0.0),
            -(row["overlap_pct"] if row["overlap_pct"] is not None else -1.0),
            row["a"], row["b"],
        )
    )

    corrs = [row["corr"] for row in pairs if row["corr"] is not None]
    overlaps = [row["overlap_pct"] for row in pairs if row["overlap_pct"] is not None]
    duplicates = [row for row in pairs if row["duplicate"]]
    summary = {
        "strategies": len(kept),
        "pairs": len(pairs),
        "comparable_pairs": len(corrs),
        "duplicate_pairs": len(duplicates),
        "median_corr": round(statistics.median(corrs), 3) if corrs else None,
        "max_corr": round(max(corrs), 3) if corrs else None,
        "median_overlap_pct": round(statistics.median(overlaps), 1) if overlaps else None,
        "high_overlap_pairs": sum(1 for value in overlaps if value >= HIGH_OVERLAP_PCT),
    }
    kept.sort(
        key=lambda item: (
            STATUS_RANK.get(item["status"], 9),
            -(item["excess_cagr_pct"] if item["excess_cagr_pct"] is not None else -999.0),
            item["id"],
        )
    )
    return {
        "start": base[0], "end": base[1], "budget_mode": base[2],
        "threshold": threshold, "min_overlap": min_overlap,
        "summary": summary,
        "strategies": [_public(item) for item in kept],
        "pairs": pairs,
        "duplicates": duplicates,
        "excluded": excluded,
    }


def _statuses_clause(statuses: Optional[Iterable[str]]) -> tuple[str, list[Any]]:
    allowed = tuple(statuses) if statuses else ()
    if not allowed:
        return "", []
    placeholders = ", ".join("?" for _ in allowed)
    return f" AND s.status IN ({placeholders})", list(allowed)


def load_series(
    window: str = "1y", statuses: Optional[Iterable[str]] = ACTIVE_STATUSES,
) -> list[dict[str, Any]]:
    """每个策略取该窗口最新一条已落 nav 的 run。"""
    clause, params = _statuses_clause(statuses)
    sql = (
        "SELECT r.id AS run_id, r.strategy_id, r.start, r.end, r.metrics_json, "
        "r.periods_json, r.nav_json, s.name, s.status, s.source "
        "FROM strategy_runs r JOIN strategies s ON s.id = r.strategy_id "
        "WHERE r.window = ? AND r.nav_json IS NOT NULL AND r.nav_json != ''"
        + clause
        + " ORDER BY r.id DESC"
    )
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    with connection() as conn:
        for row in conn.execute(sql, [window] + params):
            strategy_id = row["strategy_id"]
            if strategy_id in seen:
                continue
            seen.add(strategy_id)
            rows.append(
                {
                    "id": strategy_id,
                    "name": row["name"],
                    "status": row["status"],
                    "source": row["source"],
                    "run_id": row["run_id"],
                    "start": row["start"],
                    "end": row["end"],
                    "metrics": _loads(row["metrics_json"], {}),
                    "periods": _loads(row["periods_json"], []),
                    "nav": _loads(row["nav_json"], []),
                }
            )
    return rows


def coverage(
    window: str = "1y", statuses: Optional[Iterable[str]] = ACTIVE_STATUSES,
) -> dict[str, Any]:
    """该窗口有多少策略跑过、多少落下了 nav（2y 目前为 0，用于显式声明缺口）。"""
    clause, params = _statuses_clause(statuses)
    base = (
        "SELECT DISTINCT r.strategy_id, r.nav_json FROM strategy_runs r "
        "JOIN strategies s ON s.id = r.strategy_id WHERE r.window = ?"
        + clause
    )
    total: set[str] = set()
    with_nav: set[str] = set()
    with connection() as conn:
        for row in conn.execute(base, [window] + params):
            total.add(row["strategy_id"])
            if row["nav_json"]:
                with_nav.add(row["strategy_id"])
    return {
        "window": window,
        "strategies_with_run": len(total),
        "strategies_with_nav": len(with_nav),
        "missing_nav": len(total - with_nav),
    }


def snapshot(
    window: str = "1y",
    *,
    threshold: float = DEFAULT_THRESHOLD,
    min_overlap: int = DEFAULT_MIN_OVERLAP,
    statuses: Optional[Iterable[str]] = ACTIVE_STATUSES,
) -> dict[str, Any]:
    """读库 → 矩阵 → 带元信息的结果（CLI / 报告直接用）。"""
    result = build(load_series(window, statuses), threshold=threshold, min_overlap=min_overlap)
    result["window"] = window
    result["generated_at"] = now_iso()
    result["coverage"] = coverage(window, statuses)
    return result


def _pair_key(left: str, right: str) -> tuple[str, str]:
    return tuple(sorted((left, right)))  # type: ignore[return-value]


def compare(
    snapshots: dict[str, dict[str, Any]],
    *,
    window_a: str = "1y",
    window_b: str = "2y",
) -> dict[str, Any]:
    """两个窗口都判为重复的配对，按连通分量组成族；纯计算，不改状态。

    只保留两边 ``duplicate`` 都为真的配对：1y 同涨同跌可能只是同一种风格，
    2y 才看到更长的共同路径；反过来，2y 的短期共振也不该单独定罪。
    """
    snap_a, snap_b = snapshots[window_a], snapshots[window_b]
    meta: dict[str, dict[str, Any]] = {}
    for snapshot in (snap_a, snap_b):
        for item in snapshot["strategies"]:
            meta.setdefault(item["id"], item)
    pairs_a = {_pair_key(pair["a"], pair["b"]): pair for pair in snap_a["pairs"]}
    pairs_b = {_pair_key(pair["a"], pair["b"]): pair for pair in snap_b["pairs"]}

    both: list[dict[str, Any]] = []
    for key in sorted(set(pairs_a) & set(pairs_b)):
        one, two = pairs_a[key], pairs_b[key]
        if not (one["duplicate"] and two["duplicate"]):
            continue
        both.append(
            {
                "a": key[0], "b": key[1],
                "a_name": (meta.get(key[0]) or {}).get("name") or key[0],
                "b_name": (meta.get(key[1]) or {}).get("name") or key[1],
                "corr_1y": one.get("corr"), "corr_2y": two.get("corr"),
                "common_days_1y": one.get("common_days"), "common_days_2y": two.get("common_days"),
                "overlap_1y": one.get("overlap_pct"), "overlap_2y": two.get("overlap_pct"),
            }
        )
    both.sort(key=lambda row: (
        -min(row["corr_1y"] or 0.0, row["corr_2y"] or 0.0), row["a"], row["b"],
    ))

    parent: dict[str, str] = {}

    def find(item: str) -> str:
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def union(left: str, right: str) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    for pair in both:
        union(pair["a"], pair["b"])

    groups: dict[str, set[str]] = defaultdict(set)
    for pair in both:
        groups[find(pair["a"])].update((pair["a"], pair["b"]))

    def rank(item_id: str) -> tuple[int, float, str]:
        item = meta.get(item_id) or {}
        excess = item.get("excess_cagr_pct")
        return (
            STATUS_RANK.get(item.get("status") or "", 9),
            -(excess if excess is not None else -999.0),
            item_id,
        )

    both_keys = {_pair_key(pair["a"], pair["b"]) for pair in both}

    def pair_detail(keep: str, member: str) -> dict[str, Any]:
        key = _pair_key(keep, member)
        one, two = pairs_a.get(key), pairs_b.get(key)
        return {
            "id": member,
            "name": (meta.get(member) or {}).get("name") or member,
            "status": (meta.get(member) or {}).get("status") or "",
            "excess_cagr_pct": (meta.get(member) or {}).get("excess_cagr_pct"),
            "direct": key in both_keys,
            "corr_1y": one.get("corr") if one else None,
            "corr_2y": two.get("corr") if two else None,
            "overlap_1y": one.get("overlap_pct") if one else None,
            "overlap_2y": two.get("overlap_pct") if two else None,
        }

    families: list[dict[str, Any]] = []
    for members in groups.values():
        ordered = sorted(members, key=rank)
        keep = ordered[0]
        drops = [pair_detail(keep, member) for member in ordered[1:]]
        families.append(
            {
                "keep": {
                    "id": keep,
                    "name": (meta.get(keep) or {}).get("name") or keep,
                    "status": (meta.get(keep) or {}).get("status") or "",
                    "excess_cagr_pct": (meta.get(keep) or {}).get("excess_cagr_pct"),
                },
                "size": len(ordered),
                "drop": drops,
                "direct_drop": [item for item in drops if item["direct"]],
                "indirect_drop": [item for item in drops if not item["direct"]],
            }
        )
    families.sort(key=lambda item: (-item["size"], item["keep"]["id"]))

    only_a = [
        pair for key, pair in pairs_a.items()
        if pair["duplicate"] and not (pairs_b.get(key) or {}).get("duplicate")
    ]
    only_b = [
        pair for key, pair in pairs_b.items()
        if pair["duplicate"] and not (pairs_a.get(key) or {}).get("duplicate")
    ]
    corrs = [min(row["corr_1y"] or 0.0, row["corr_2y"] or 0.0) for row in both]
    return {
        "window_a": window_a,
        "window_b": window_b,
        "threshold": snap_a.get("threshold", DEFAULT_THRESHOLD),
        "summary": {
            "strategies_a": len(snap_a["strategies"]),
            "strategies_b": len(snap_b["strategies"]),
            "duplicate_pairs_a": snap_a["summary"]["duplicate_pairs"],
            "duplicate_pairs_b": snap_b["summary"]["duplicate_pairs"],
            "both_pairs": len(both),
            "families": len(families),
            "direct_drops": sum(len(item["direct_drop"]) for item in families),
            "indirect_drops": sum(len(item["indirect_drop"]) for item in families),
            "only_a": len(only_a),
            "only_b": len(only_b),
            "median_min_corr": round(statistics.median(corrs), 3) if corrs else None,
        },
        "pairs": both,
        "families": families,
        "only_1y": only_a,
        "only_2y": only_b,
    }


def cross_window(
    window_a: str = "1y",
    window_b: str = "2y",
    *,
    threshold: float = DEFAULT_THRESHOLD,
    statuses: Optional[Iterable[str]] = ACTIVE_STATUSES,
) -> dict[str, Any]:
    """只读审计：两窗口都重复的族。不写数据库、不改策略状态。"""
    snapshots = {
        window: snapshot(window, threshold=threshold, statuses=statuses)
        for window in (window_a, window_b)
    }
    result = compare(snapshots, window_a=window_a, window_b=window_b)
    result["generated_at"] = now_iso()
    result["coverage"] = {
        window: snapshots[window]["coverage"] for window in (window_a, window_b)
    }
    return result
