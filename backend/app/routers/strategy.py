"""策略库 API：列表、创建、状态迁移、克隆、单条重跑。"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.strategy import horizon, recommend, stability, store

router = APIRouter(prefix="/api/strategies", tags=["strategies"])


class CreateModel(BaseModel):
    name: str
    query: dict[str, Any]
    source: str = "manual"
    notes: str = ""
    invalidation: str = ""
    horizon: str = "long"
    params: Optional[dict[str, Any]] = None
    provenance: Optional[dict[str, Any]] = None


class StatusModel(BaseModel):
    status: str
    reason: str = ""
    actor: str = "web"


@router.get("")
async def list_all(
    status: str = Query("", description="candidate / watch / champion / retired / paused"),
) -> dict[str, Any]:
    items = await run_in_threadpool(store.list_strategies, status)
    cohort = await run_in_threadpool(stability.latest)
    enriched = await run_in_threadpool(lambda: [store.with_metrics(item, cohort) for item in items])
    enriched.sort(key=stability.sort_key)
    return {
        "count": len(enriched),
        "strategies": enriched,
        "retire_enabled": settings.strategy_retire_enabled,
    }


@router.post("/full-backtest")
async def full_backtest(limit: int = Query(10, ge=1, le=30)) -> dict[str, Any]:
    """启动全量回测（后台线程），立即返回 job_id；12–15 分钟的任务不能同步等。"""
    from app.strategy import jobs, refresh

    job_id = jobs.start("full-backtest", lambda: refresh.full(limit=limit))
    return {"job_id": job_id, "status": "running"}


@router.get("/full-backtest/{job_id}")
async def full_backtest_status(job_id: str) -> dict[str, Any]:
    from app.strategy import jobs

    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"任务 {job_id} 不存在或已过期")
    return job


@router.get("/decisions")
async def ladder_decisions(
    batch_end: Optional[str] = None, limit: int = Query(200, ge=1, le=1000)
) -> dict[str, Any]:
    """自动升降级台账：每周每策略一行，含 reason_code 与证据。"""
    from app.strategy import ladder

    return {"decisions": await run_in_threadpool(ladder.decisions, batch_end, limit)}


@router.get("/retire-suggestions")
async def retire_suggestions() -> dict[str, Any]:
    """只出建议、不改状态（淘汰开关保持关闭）。"""
    from app.strategy import retire_rules

    items = await run_in_threadpool(retire_rules.suggest)
    suggestions = [row for row in items if row["suggest"]]
    return {"total": len(items), "count": len(suggestions), "suggestions": suggestions}


@router.get("/{strategy_id}")
async def detail(strategy_id: str) -> dict[str, Any]:
    item = await run_in_threadpool(store.get, strategy_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"策略 {strategy_id} 不存在")
    enriched = await run_in_threadpool(store.with_metrics, item)
    enriched["recommended"] = await run_in_threadpool(
        lambda: recommend.effective(item, current_fp=recommend.current_fingerprint())
    )
    return enriched


@router.post("/{strategy_id}/scan")
async def scan_params(strategy_id: str) -> dict[str, Any]:
    """跑 15 个网格点（3×5=15 次回测，约 3–5 分钟），落库并给出稳健区间推荐。"""
    from app import exits as exit_rules
    from app.backtest import service as backtest_service

    item = await run_in_threadpool(store.get, strategy_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"策略 {strategy_id} 不存在")

    def runner(query: dict[str, Any], rebalance: int, top_n: int) -> dict[str, Any]:
        result = backtest_service.run(
            {
                "query": query,
                "rebalance": rebalance,
                "top_n": top_n,
                "title": item["name"],
                "exits": exit_rules.recommended(item.get("horizon")).to_dict(),
            },
            with_comparisons=False,
        )
        return result.get("metrics") or {}

    result = await run_in_threadpool(recommend.scan, item, runner)
    result["recommended"] = await run_in_threadpool(recommend.effective, item)
    return result


@router.get("/{strategy_id}/events")
async def event_history(strategy_id: str, limit: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    """状态变更审计：谁（manual/web/auto）在什么时候把策略从哪改到哪、为什么。"""
    return {"events": await run_in_threadpool(store.list_events, strategy_id, limit)}


@router.get("/{strategy_id}/scans")
async def scan_history(strategy_id: str, limit: int = Query(5, ge=1, le=20)) -> dict[str, Any]:
    return {"scans": await run_in_threadpool(recommend.list_scans, strategy_id, limit)}


@router.post("")
async def create(payload: CreateModel) -> dict[str, Any]:
    if not (payload.invalidation or "").strip():
        raise HTTPException(
            status_code=400,
            detail="必须写失效条件（什么情况下停用），否则这条策略永远不会被淘汰",
        )
    try:
        item = await run_in_threadpool(
            lambda: store.create(
                payload.name,
                payload.query,
                source=payload.source,
                params=payload.params,
                notes=payload.notes,
                invalidation=payload.invalidation,
                horizon=payload.horizon,
                provenance=payload.provenance,
            )
        )
    except store.StrategyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return item


@router.post("/{strategy_id}/status")
async def change_status(strategy_id: str, payload: StatusModel) -> dict[str, Any]:
    if payload.status == "retired" and not settings.strategy_retire_enabled:
        raise HTTPException(
            status_code=403,
            detail="策略淘汰功能默认关闭（STRATEGY_RETIRE_ENABLED=false）；"
            "恢复（retired → candidate）不受影响",
        )
    try:
        item = await run_in_threadpool(
            lambda: store.set_status(strategy_id, payload.status, payload.reason, payload.actor)
        )
    except store.StrategyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return item


@router.post("/{strategy_id}/clone")
async def clone(strategy_id: str, name: str = Query("", description="副本名称（可选）")) -> dict[str, Any]:
    try:
        return await run_in_threadpool(store.clone, strategy_id, name)
    except store.StrategyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{strategy_id}/run")
async def run_one(strategy_id: str) -> dict[str, Any]:
    """单独重跑一条（近一年），并写入 strategy_runs。"""
    from app.screener import ranking

    item = await run_in_threadpool(store.get, strategy_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"策略 {strategy_id} 不存在")

    def _run() -> dict[str, Any]:
        from app.backtest import service as backtest_service

        result = backtest_service.run(
            {
                "query": item["query"],
                **horizon.params_for(item["horizon"], item.get("params")),
                "title": item["name"],
            },
            persist=False,
        )
        metrics = ranking._metrics_of(result)
        spec = result.get("spec") or {}
        store.save_run(
            strategy_id,
            "1y",
            metrics,
            start=spec.get("start") or "",
            end=spec.get("end") or "",
            periods=result.get("periods") or None,
            nav=[(item["trade_date"], item["nav"]) for item in result.get("nav") or []],
        )
        return {"strategy": item, "metrics": metrics, "spec": spec}

    return await run_in_threadpool(_run)
