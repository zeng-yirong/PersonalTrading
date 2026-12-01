"""预设刷新与全量回测的服务层（脚本与 API 共用）。

* ``refresh(limit)``：重跑「近一年收益前 N」的策略，让预设排序基于最新数据；
* ``full(limit)``：先跑一遍策略库周度批次（champion/watch/template，1 年 + 2 年），
  再刷新前 N——「全量回测」按钮用这个，耗时约 12–15 分钟。
"""

from __future__ import annotations

from typing import Any

from app.backtest import service
from app.screener import ranking
from app.strategy import horizon as horizon_mod
from app.strategy import store, top_presets


def _params(strategy: dict[str, Any]) -> dict[str, int]:
    return horizon_mod.params_for(strategy.get("horizon") or "long", strategy.get("params") or {})


def backtest_one(strategy: dict[str, Any]) -> dict[str, Any]:
    params = _params(strategy)
    result = service.run(
        {
            "query": strategy["query"],
            "rebalance": params["rebalance"],
            "top_n": params["top_n"],
            "title": strategy["name"],
        },
        persist=False,
    )
    metrics = ranking._metrics_of(result)
    metrics["gate"] = horizon_mod.gate_check(strategy.get("horizon") or "long", metrics)
    store.save_run(
        strategy["id"],
        "1y",
        metrics,
        start=(result.get("spec") or {}).get("start") or "",
        end=(result.get("spec") or {}).get("end") or "",
        periods=result.get("periods") or None,
        nav=[(item["trade_date"], item["nav"]) for item in result.get("nav") or []],
    )
    return metrics


def refresh(limit: int = 10) -> dict[str, Any]:
    """重跑收益前 N 条（预设备选），返回刷新结果与新预设。"""
    picked = top_presets.top(limit=limit)
    refreshed: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    for row in picked:
        strategy = store.get(row["id"])
        if not strategy:
            continue
        try:
            metrics = backtest_one(strategy)
        except Exception as exc:  # noqa: BLE001 - 单条失败不打断
            failed.append({"id": row["id"], "error": f"{type(exc).__name__}: {exc}"})
            continue
        refreshed.append(
            {
                "id": row["id"],
                "name": strategy["name"],
                "total_return_pct": metrics.get("total_return_pct"),
                "excess_cagr_pct": metrics.get("excess_cagr_pct"),
            }
        )
    presets = top_presets.describe(limit=limit)
    return {
        "picked": [row["id"] for row in picked],
        "refreshed": refreshed,
        "failed": failed,
        "presets": presets["presets"],
        "source": presets["source"],
    }


def full(limit: int = 10) -> dict[str, Any]:
    """全量回测：周度批次 + 刷新前 N。"""
    batch = ranking.run_all(persist=True)
    summary = refresh(limit=limit)
    return {
        "batch_id": batch.get("id"),
        "rows": len(batch.get("rows") or []),
        "refreshed": len(summary["refreshed"]),
        "failed": summary["failed"],
        "presets": summary["presets"],
        "source": summary["source"],
    }
