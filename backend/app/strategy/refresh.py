"""预设刷新与全量回测的服务层（脚本与 API 共用）。

* ``refresh(limit)``：全库更新同批次稳定性成绩，再重跑中位收益前 N 的单起点成绩；
* ``full(limit)``：先跑一遍策略库周度批次（champion/watch，1 年 + 2 年），
  再刷新前 N——「全量回测」按钮用这个，耗时约 12–15 分钟。
"""

from __future__ import annotations

from typing import Any

from app.backtest import service
from app.screener import ranking
from app import exits as exit_rules
from app.strategy import horizon as horizon_mod
from app.strategy import stability, store, top_presets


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
            # 与全量回测同一口径：批量成绩按周期套退出规则
            "exits": exit_rules.recommended(strategy.get("horizon") or "long").to_dict(),
        },
        with_comparisons=False,
    )
    metrics = ranking._metrics_of(result)
    # 长线胜率看 2 年窗口（1 年只有 12 期）。这里不重跑 2 年，用最近一次已有成绩，
    # 周度批次每周都会刷新它；缺失时 gate_check 自动退回 1 年。
    two = store.latest_run(strategy["id"], "2y") or {}
    metrics["gate"] = horizon_mod.gate_check(
        strategy.get("horizon") or "long", metrics, secondary=two.get("metrics") or None)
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
    graded = stability.rebuild()
    # Re-test every contender, including ones that just failed a gate: the preset
    # row hides them, but hiding must not stop them from being re-scored later.
    picked = top_presets.top(limit=limit, gate_required=False)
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
                "median_return_pct": row["median_return_pct"],
                "total_return_pct": metrics.get("total_return_pct"),
                "excess_cagr_pct": metrics.get("excess_cagr_pct"),
            }
        )
    presets = top_presets.describe(limit=limit)
    try:
        from app.agents import experience

        experience.extract_strategy()
    except Exception:  # noqa: BLE001 - experience refresh is derived, not critical
        pass
    return {
        "picked": [row["id"] for row in picked],
        "graded": graded,
        "refreshed": refreshed,
        "failed": failed,
        "presets": presets["presets"],
        "source": presets["source"],
    }


def full(limit: int = 10) -> dict[str, Any]:
    """全量回测：周度批次 + 刷新前 N + 自动升降级。"""
    from app.strategy import ladder

    batch = ranking.run_all(persist=True)
    summary = refresh(limit=limit)
    decided = ladder.run(apply_changes=True)
    return {
        "batch_id": batch.get("id"),
        "rows": len(batch.get("rows") or []),
        "graded": summary["graded"],
        "refreshed": len(summary["refreshed"]),
        "failed": summary["failed"],
        "presets": summary["presets"],
        "source": summary["source"],
        "ladder": {"batch_end": decided.get("batch_end"),
                   "changed": [{"id": item["strategy_id"], "to": item["to_status"],
                                "why": item["reason_code"]}
                               for item in decided.get("changed") or []]},
    }
