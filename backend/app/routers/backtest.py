"""Backtest endpoints: run a screener query over history.

The request reuses the screener's query model on purpose: whatever the screener
accepts, the backtest accepts, and the field whitelist is validated in one place.
回测结果不落库，也不提供历史列表——同一份面板与参数随时可以重算。
"""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, FiniteFloat
from starlette.concurrency import run_in_threadpool

from app.backtest import service
from app.backtest.budget import DEFAULT_MARKET_BUDGET
from app.backtest.spec import BacktestError
from app.data.store import StoreError
from app.routers.screener import QueryModel
from app.screener.query import ScreenQuery

router = APIRouter(prefix="/api/backtest", tags=["backtest"])


class RunModel(BaseModel):
    query: QueryModel
    start: Optional[date] = None
    end: Optional[date] = None
    rebalance: int = 20
    top_n: int = 10
    initial_cash: float = 1_000_000
    slippage_bps: float = 5
    benchmark: str = "000300.SH"
    title: str = ""
    source_run_id: Optional[int] = None
    budget_mode: str = DEFAULT_MARKET_BUDGET
    fixed_cap_pct: float = 100.0
    empty_signal_policy: Optional[str] = None
    # 选中策略时带上 id，服务端按「显式参数 > 扫描结论 > 周期默认」解析
    strategy_id: Optional[str] = None
    use_strategy_params: bool = True


@router.get("/meta")
async def meta() -> dict[str, Any]:
    return await run_in_threadpool(service.meta)


class CommentaryMetrics(BaseModel):
    periods: int = Field(ge=0)
    excess_cagr_pct: FiniteFloat | None = None
    max_drawdown_pct: FiniteFloat
    hit_rate_pct: FiniteFloat | None = None


class CommentaryModel(BaseModel):
    title: str = Field(default="", max_length=250)
    metrics: CommentaryMetrics


@router.post("/commentary")
async def backtest_commentary(payload: CommentaryModel) -> dict[str, Any]:
    """Comment on the displayed result without rerunning or persisting the backtest."""
    from app.agents import commentary

    return await commentary.comment_backtest(payload.metrics.model_dump(), payload.title)


class BudgetCurveModel(BaseModel):
    start: Optional[date] = None
    end: Optional[date] = None


@router.post("/budget-compare")
async def compare_budgets(payload: BudgetCurveModel) -> dict[str, Any]:
    """Read-only daily position-cap curves; no stock query or trades."""
    body = payload.model_dump(exclude_unset=True)
    try:
        return await run_in_threadpool(service.compare_budgets, body)
    except BacktestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"市场数据库正被占用（可能正在同步），请稍后重试：{exc}",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/run")
async def run_backtest(payload: RunModel) -> dict[str, Any]:
    body = payload.model_dump(exclude_unset=True)
    strategy_id = body.pop("strategy_id", None)
    use_strategy = bool(body.pop("use_strategy_params", True))

    params_source = "manual"
    strategy = None
    if strategy_id:
        from app.strategy import recommend, store

        strategy = await run_in_threadpool(store.get, strategy_id)
        if strategy is None:
            raise HTTPException(status_code=404, detail=f"策略 {strategy_id} 不存在")
        effective = await run_in_threadpool(recommend.effective, strategy)
        params_source = effective["source"]
        if use_strategy:
            body["rebalance"] = effective["rebalance"]
            body["top_n"] = effective["top_n"]
            body.setdefault("title", strategy["name"])
        else:
            params_source = "manual"
    try:
        result = await run_in_threadpool(service.run, body)
    except BacktestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"市场数据库正被占用（可能正在同步），请稍后重试：{exc}",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(result, dict) and isinstance(result.get("spec"), dict):
        result["spec"]["params_source"] = params_source
        if (strategy and strategy["status"] == "candidate"
                and result.get("benchmark_endpoints") is True and result["spec"].get("query")):
            from app.strategy import horizon as horizon_mod
            from app.strategy.lifecycle import watch_if_excess

            saved = ScreenQuery.from_dict(strategy["query"]).to_dict()
            tested = ScreenQuery.from_dict(result["spec"]["query"]).to_dict()
            for key in ("title", "explanation", "limit"):
                saved.pop(key, None)
                tested.pop(key, None)
            metrics = result.get("metrics") or {}
            # Long-horizon 胜率 uses the 2-year window when we have one on file.
            secondary = None
            if strategy:
                from app.strategy import store as strategy_store

                two = await run_in_threadpool(strategy_store.latest_run, strategy_id, "2y")
                secondary = (two or {}).get("metrics") or None
            gate = horizon_mod.gate_check(strategy.get("horizon") or "long", metrics,
                                          secondary=secondary)
            if (saved == tested and await run_in_threadpool(
                watch_if_excess, strategy_id, metrics.get("excess_cagr_pct"),
                basis="本次回测（即时晋升例外）", gate_passed=gate["passed"],
                evidence={
                    **{k: result["spec"].get(k) for k in ("start", "end", "benchmark", "budget_mode")},
                },
            )):
                result.setdefault("warnings", []).append("本次超额年化大于 10% 且过门槛，策略已从「候选」自动转为「观察」（即时晋升例外）。")
    return result


@router.get("/presets")
async def presets() -> dict[str, Any]:
    """预设清单 + 最近一批全量回测排名。"""
    from app.screener import ranking

    return await run_in_threadpool(ranking.describe)


@router.post("/presets/run")
async def presets_run(
    rebalance: int = Query(20, ge=1, le=250), top_n: int = Query(10, ge=1, le=50)
) -> dict[str, Any]:
    """手动触发一次全量回测（约 30–90 秒；每周定时任务跑的是同一个函数）。"""
    from app.screener import ranking

    return await run_in_threadpool(
        lambda: ranking.run_all(rebalance=rebalance, top_n=top_n, persist=True)
    )
