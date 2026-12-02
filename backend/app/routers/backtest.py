"""Backtest endpoints: run a screener query over history, keep the runs.

The request reuses the screener's query model on purpose: whatever the screener
accepts, the backtest accepts, and the field whitelist is validated in one place.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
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
    persist: bool = True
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


@router.post("/run")
async def run_backtest(payload: RunModel) -> dict[str, Any]:
    body = payload.model_dump(exclude_unset=True)
    persist = bool(body.pop("persist", True))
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
        result = await run_in_threadpool(service.run, body, persist)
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
        if (strategy and strategy["status"] == "candidate" and persist
                and result.get("benchmark_endpoints") is True and result["spec"].get("query")):
            from app.strategy.lifecycle import watch_if_excess

            saved = ScreenQuery.from_dict(strategy["query"]).to_dict()
            tested = ScreenQuery.from_dict(result["spec"]["query"]).to_dict()
            for key in ("title", "explanation", "limit"):
                saved.pop(key, None)
                tested.pop(key, None)
            if (saved == tested and await run_in_threadpool(
                watch_if_excess, strategy_id, (result.get("metrics") or {}).get("excess_cagr_pct"),
                basis="本次回测", evidence={
                    "backtest_run_id": result.get("id"),
                    **{k: result["spec"].get(k) for k in ("start", "end", "benchmark", "budget_mode")},
                },
            )):
                result.setdefault("warnings", []).append("本次超额年化大于 10%，策略已从「候选」自动转为「观察」。")
    return result


@router.get("/runs")
async def runs(limit: int = Query(20, ge=1, le=200)) -> dict[str, Any]:
    items = await run_in_threadpool(service.history, limit)
    return {"count": len(items), "runs": items}


@router.get("/runs/{run_id}")
async def run_detail(run_id: int) -> dict[str, Any]:
    result = await run_in_threadpool(service.detail, run_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"回测 {run_id} 不存在")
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


@router.post("/runs/{run_id}/commentary")
async def run_commentary(run_id: int) -> dict[str, Any]:
    """按 strategy-review 技能复核这次回测：rubric 先跑，模型只做解释。"""
    from app.agents import commentary
    from app.backtest import store as backtest_store

    run = await run_in_threadpool(backtest_store.get_run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"回测 {run_id} 不存在")
    payload = await commentary.comment_backtest(
        run.get("metrics") or {}, run.get("title") or "", ref_id=run_id
    )
    payload["run_id"] = run_id
    return payload
