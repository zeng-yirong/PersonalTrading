"""策略的推荐回测参数：显式参数 > 扫描结论 > 周期默认。

推荐不是"网格最优"。在一年样本上从 15 个点里挑超额最高的那个，选出来的是噪声；
这里只认**稳健区间**——连续 2 个以上网格点的超额同为正、回撤不破门槛，取区间中点。
区间立不住就老实退回周期默认，并标 ``steady=False``。
"""

from __future__ import annotations

import json
import time
from datetime import date, timedelta
from typing import Any, Callable, Optional

from app.data import fingerprint as fingerprint_mod
from app.db import connection, now_iso
from app.strategy import horizon as horizon_mod

GRID_REBALANCE = (2, 3, 5, 10, 20)
GRID_TOP_N = (5, 8, 10)
MIN_RUN = 2          # 稳健区间至少连续 2 个网格点


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _mdd_floor(horizon: str) -> float:
    for gate in horizon_mod.GATES.get(horizon_mod.normalise(horizon), []):
        if gate["key"] == "max_drawdown_pct":
            return float(gate["value"])
    return -100.0


def recommend_from_grid(points: list[dict[str, Any]], horizon: str) -> dict[str, Any]:
    """纯函数：给定网格结果，给出稳健区间中点（或 None）。"""
    floor = _mdd_floor(horizon)
    indexed = {(int(p["rebalance"]), int(p["top_n"])): p for p in points}

    def ok(point: dict[str, Any]) -> bool:
        excess = point.get("excess_cagr_pct")
        mdd = point.get("max_drawdown_pct")
        if excess is None or mdd is None:
            return False
        return excess > 0 and float(mdd) >= floor

    best: Optional[dict[str, Any]] = None
    for top_n in GRID_TOP_N:
        run: list[int] = []
        runs: list[list[int]] = []
        for rebalance in GRID_REBALANCE:
            point = indexed.get((rebalance, top_n))
            if point is not None and ok(point):
                run.append(rebalance)
            else:
                if run:
                    runs.append(run)
                run = []
        if run:
            runs.append(run)
        for segment in runs:
            if len(segment) < MIN_RUN:
                continue
            values = [indexed[(r, top_n)]["excess_cagr_pct"] for r in segment]
            score = _median([float(v) for v in values])
            if best is None or score > best["score"]:
                best = {
                    "score": score,
                    "rebalance": segment[(len(segment) - 1) // 2],
                    "top_n": top_n,
                    "interval": [segment[0], segment[-1]],
                    "points": len(segment),
                }

    if best is None:
        return {"steady": False, "rebalance": None, "top_n": None, "reason": "没有连续 2 个通过门槛的网格点"}
    return {
        "steady": True,
        "rebalance": best["rebalance"],
        "top_n": best["top_n"],
        "interval": best["interval"],
        "points": best["points"],
        "median_excess_pct": round(best["score"], 2),
        "reason": f"稳健区间 {best['interval'][0]}–{best['interval'][1]} 日（{best['points']} 个点）",
    }


def latest_scan(strategy_id: str) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM strategy_scans WHERE strategy_id = ? ORDER BY id DESC LIMIT 1",
            (strategy_id,),
        ).fetchone()
    return _row(row) if row else None


def list_scans(strategy_id: str, limit: int = 5) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM strategy_scans WHERE strategy_id = ? ORDER BY id DESC LIMIT ?",
            (strategy_id, limit),
        ).fetchall()
    return [_row(row) for row in rows]


def save_scan(
    strategy_id: str,
    points: list[dict[str, Any]],
    result: dict[str, Any],
    fingerprint: str = "",
) -> int:
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO strategy_scans(strategy_id, params_json, best_rebalance, best_top_n, "
            "steady, evidence_json, fingerprint, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (
                strategy_id,
                json.dumps({"rebalance": list(GRID_REBALANCE), "top_n": list(GRID_TOP_N)}),
                result.get("rebalance"),
                result.get("top_n"),
                1 if result.get("steady") else 0,
                json.dumps(points, ensure_ascii=False),
                fingerprint,
                now_iso(),
            ),
        )
        return int(cursor.lastrowid)


def _row(row: Any) -> dict[str, Any]:
    keys = row.keys()
    return {
        "id": row["id"],
        "strategy_id": row["strategy_id"],
        "best_rebalance": row["best_rebalance"],
        "best_top_n": row["best_top_n"],
        "steady": bool(row["steady"]),
        "evidence": json.loads(row["evidence_json"] or "[]"),
        "fingerprint": row["fingerprint"] if "fingerprint" in keys else None,
        "created_at": row["created_at"],
    }


_FP_CACHE: Optional[tuple[float, str]] = None


def window_bounds() -> tuple[date, date]:
    from app.backtest import service as backtest_service

    _first, last, _coverage = backtest_service.panel_bounds()
    return last - timedelta(days=365), last


def current_fingerprint(force: bool = False) -> str:
    """当前面板在扫描窗口上的指纹（缓存 5 分钟，避免列表接口反复聚合）。

    面板被占用 / 不可用时返回空串：指纹只是"结果可比性"的辅助信息，
    不能因为它让策略列表整个 500。
    """
    global _FP_CACHE
    if not force and _FP_CACHE and time.time() - _FP_CACHE[0] < 300:
        return _FP_CACHE[1]
    try:
        start, end = window_bounds()
        digest = fingerprint_mod.window(start, end)["digest"]
    except Exception:  # noqa: BLE001 - 面板锁定 / 缺表都不该阻断接口
        return ""
    _FP_CACHE = (time.time(), digest)
    return digest


def effective(strategy: dict[str, Any], current_fp: Optional[str] = None) -> dict[str, Any]:
    """解析顺序：策略显式 params > 扫描结论 > 周期默认。"""
    own = {key: value for key, value in (strategy.get("params") or {}).items() if value}
    horizon = horizon_mod.normalise(strategy.get("horizon") or "long")
    defaults = horizon_mod.params_for(horizon, {})
    scan = latest_scan(strategy["id"])

    stale = False
    stale_note = ""
    if scan and scan.get("fingerprint"):
        digest = current_fp if current_fp is not None else current_fingerprint()
        if digest and digest != scan["fingerprint"]:
            stale = True
            stale_note = (
                "数据已变（扫描时 " + scan["fingerprint"] + "，当前 " + digest + "），建议重扫"
            )

    if own.get("rebalance") and own.get("top_n"):
        return {
            "rebalance": int(own["rebalance"]),
            "top_n": int(own["top_n"]),
            "source": "strategy",
            "steady": True,
            "horizon": horizon,
            "reason": "策略自己存的参数",
            "scan": scan,
            "stale": stale,
            "stale_note": stale_note,
        }
    if scan and scan["steady"] and scan["best_rebalance"]:
        return {
            "rebalance": int(scan["best_rebalance"]),
            "top_n": int(scan["best_top_n"]),
            "source": "scan",
            "steady": True,
            "horizon": horizon,
            "reason": scan.get("reason") or "扫描得出的稳健区间",
            "scan": scan,
            "stale": stale,
            "stale_note": stale_note,
        }
    return {
        "rebalance": int(defaults["rebalance"]),
        "top_n": int(defaults["top_n"]),
        "source": "horizon",
        "steady": bool(scan["steady"]) if scan else True,
        "horizon": horizon,
        "reason": (scan.get("reason") if scan else f"{horizon} 默认参数"),
        "scan": scan,
        "stale": stale,
        "stale_note": stale_note,
    }


def scan(
    strategy: dict[str, Any],
    runner: Callable[[dict[str, Any], int, int], dict[str, Any]],
    persist: bool = True,
) -> dict[str, Any]:
    """跑 15 个网格点并给出推荐；``runner(query, rebalance, top_n) -> metrics``。

    指纹在跑之前取：它代表"这 15 个点基于哪份数据"。跑完再取会被自己的回测
    连接干扰（实测取到空串）。
    """
    digest = current_fingerprint(force=True)
    points: list[dict[str, Any]] = []
    for top_n in GRID_TOP_N:
        for rebalance in GRID_REBALANCE:
            try:
                metrics = runner(strategy["query"], rebalance, top_n)
            except Exception as exc:  # noqa: BLE001 - 单点失败不打断扫描
                points.append({
                    "rebalance": rebalance, "top_n": top_n,
                    "error": f"{type(exc).__name__}: {exc}",
                })
                continue
            points.append({
                "rebalance": rebalance,
                "top_n": top_n,
                "excess_cagr_pct": metrics.get("excess_cagr_pct"),
                "max_drawdown_pct": metrics.get("max_drawdown_pct"),
                "total_return_pct": metrics.get("total_return_pct"),
                "trades": metrics.get("trades"),
                "avg_holding_days": metrics.get("avg_holding_days"),
            })
    result = recommend_from_grid(
        [p for p in points if "error" not in p],
        horizon_mod.normalise(strategy.get("horizon") or "long"),
    )
    result["grid"] = {"rebalance": list(GRID_REBALANCE), "top_n": list(GRID_TOP_N)}
    result["points"] = points
    result["fingerprint"] = digest
    if persist:
        result["id"] = save_scan(strategy["id"], points, result, fingerprint=digest)
    return result
