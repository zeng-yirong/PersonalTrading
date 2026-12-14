"""Factor mining endpoints: library, evaluation run, history."""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.data.store import StoreError
from app.factor import auto_mine, service
from app.factor.evaluate import FactorError

router = APIRouter(prefix="/api/factors", tags=["factors"])


class RunModel(BaseModel):
    start: Optional[date] = None
    end: Optional[date] = None
    rebalance: int = 20
    horizon: int = 20
    factors: list[str] = Field(default_factory=list)
    oos_months: int = 0
    source: str = "panel"
    category: str = ""
    auto_params: bool = False
    incremental: bool = False
    execution: str = "next_open"


class MineModel(BaseModel):
    source: str = "templates"
    budget: int = 300
    horizon: int = 20
    rebalance: int = 20
    start: Optional[date] = None
    end: Optional[date] = None
    promote: int = 3
    seed: int = 42
    batch: Optional[str] = None


class PortfolioModel(BaseModel):
    factors: list[str] = Field(default_factory=list)
    rebalance: int = 20
    top_n: int = 30
    start: Optional[date] = None
    end: Optional[date] = None
    cost_bps: float = 20.0
    composite: bool = False


class PromoteModel(BaseModel):
    status: str = "watch"
    reason: str = "manual promote"


@router.get("/library")
async def library() -> dict[str, Any]:
    return await run_in_threadpool(service.meta)


@router.post("/run")
async def run_factors(payload: RunModel) -> dict[str, Any]:
    try:
        return await run_in_threadpool(service.run, payload.model_dump())
    except FactorError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"市场数据库正被占用（可能正在同步），请稍后重试：{exc}",
        ) from exc


@router.get("/governance")
async def governance_list() -> dict[str, Any]:
    from app.factor import governance

    return await run_in_threadpool(governance.list_rows)


@router.post("/governance/review")
async def governance_review() -> dict[str, Any]:
    from app.factor import governance

    return await run_in_threadpool(governance.review)


@router.post("/governance/{name}")
async def governance_update(name: str, payload: GovernanceModel) -> dict[str, Any]:
    from app.factor import governance

    try:
        return await run_in_threadpool(
            lambda: governance.update(
                name, status=payload.status, note=payload.note, owner=payload.owner
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/governance/{name}/events")
async def governance_events(name: str) -> dict[str, Any]:
    from app.factor import governance

    rows = await run_in_threadpool(governance.events, name)
    return {"count": len(rows), "events": rows}


@router.get("/auto-mine/status")
async def auto_mine_status() -> dict[str, Any]:
    return await run_in_threadpool(auto_mine.status)


@router.post("/auto-mine/run")
async def auto_mine_run(mode: str = Query("daily", pattern="^(daily|weekly)$")) -> dict[str, Any]:
    return await run_in_threadpool(auto_mine.run, mode)


@router.post("/auto-mine/config")
async def auto_mine_config(enabled: bool = Query(...)) -> dict[str, Any]:
    await run_in_threadpool(auto_mine.set_enabled, enabled)
    return await run_in_threadpool(auto_mine.status)


@router.get("/runs")
async def runs(limit: int = Query(5, ge=1, le=100)) -> dict[str, Any]:
    items = await run_in_threadpool(service.history, limit)
    return {"count": len(items), "runs": items}


@router.get("/runs/{run_id}")
async def run_detail(run_id: int) -> dict[str, Any]:
    result = await run_in_threadpool(service.detail, run_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"因子评估 {run_id} 不存在")
    return result


@router.get("/zoo")
async def zoo_list(status: str = Query("", description="candidate/validated/watch/champion/retired")) -> dict[str, Any]:
    from app.factor import lifecycle, zoo

    zoo.init_schema()
    rows = await run_in_threadpool(lifecycle.zoo_rows, status or None)
    return {"count": len(rows), "factors": rows, "summary": zoo.summary()}


@router.get("/zoo/{name}")
async def zoo_detail(name: str) -> dict[str, Any]:
    from app.factor import zoo

    zoo.init_schema()
    row = await run_in_threadpool(zoo.get, name)
    if row is None:
        raise HTTPException(status_code=404, detail=f"未知因子 {name}")
    row["metrics"] = await run_in_threadpool(zoo.metrics, name)
    row["events"] = await run_in_threadpool(zoo.events, name)
    return row


@router.post("/zoo/{name}/promote")
async def zoo_promote(name: str, payload: PromoteModel) -> dict[str, Any]:
    from app.factor import zoo

    zoo.init_schema()
    try:
        await run_in_threadpool(
            zoo.set_status, name, payload.status, payload.reason, actor="manual"
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"name": name, "status": payload.status}


class WatchModel(BaseModel):
    rebalance: Optional[int] = None
    top_n: int = 30


class NoteModel(BaseModel):
    note: str = ""


class GovernanceModel(BaseModel):
    status: Optional[str] = None
    note: Optional[str] = None
    owner: Optional[str] = None


@router.post("/zoo/{name}/watch")
async def zoo_watch(name: str, payload: WatchModel) -> dict[str, Any]:
    from app.factor import lifecycle

    try:
        return await run_in_threadpool(
            lambda: lifecycle.watch(name, rebalance=payload.rebalance, top_n=payload.top_n)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/watch")
async def factor_watch_list() -> dict[str, Any]:
    from app.db import connection

    def load() -> list[dict[str, Any]]:
        with connection() as db:
            rows = db.execute(
                "SELECT factor_name, start_date, rebalance, top_n, status, "
                "last_return, last_date, detail_json FROM factor_watch "
                "ORDER BY updated_at DESC"
            ).fetchall()
        output = []
        for row in rows:
            item = dict(row)
            item["detail"] = json.loads(item.pop("detail_json") or "{}")
            output.append(item)
        return output

    rows = await run_in_threadpool(load)
    return {"count": len(rows), "watch": rows}


@router.post("/zoo/{name}/note")
async def zoo_note(name: str, payload: NoteModel) -> dict[str, Any]:
    from app.factor import zoo

    if zoo.get(name) is None:
        raise HTTPException(status_code=404, detail=f"未知因子 {name}")
    await run_in_threadpool(zoo.set_note, name, payload.note)
    return {"name": name, "note": payload.note}


@router.get("/zoo/{name}/attribution")
async def factor_attribution(name: str, rebalance: int = 20, top_n: int = 30) -> dict[str, Any]:
    from app.factor import lifecycle

    try:
        return await run_in_threadpool(
            lambda: lifecycle.attribution(name, rebalance=rebalance, top_n=top_n)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/manage-all")
async def factor_manage_all() -> dict[str, Any]:
    from app.factor import lifecycle

    return await run_in_threadpool(lifecycle.manage_all)


@router.post("/review")
async def factor_review() -> dict[str, Any]:
    from app.factor import lifecycle

    return await run_in_threadpool(lifecycle.review)


@router.post("/watch/update")
async def factor_watch_update() -> dict[str, Any]:
    from app.factor import lifecycle

    return await run_in_threadpool(lifecycle.update_watch)


@router.post("/mine", status_code=202)
async def mine(payload: MineModel) -> dict[str, Any]:
    """Enqueue a mining batch. A separate worker process executes it.

    The API never runs the heavy batch itself. Jobs live in SQLite
    (``mining_jobs``), so they survive an API restart; ``factor_worker.py``
    claims them atomically and heartbeats while running.
    """
    from app.factor import zoo

    zoo.init_schema()
    batch = payload.batch or f"{payload.source}-{date.today():%Y-%m-%d}"
    job_id = zoo.enqueue_job(
        batch,
        payload.source,
        payload.budget,
        payload.seed,
        payload.model_dump(mode="json"),
    )
    return {"job_id": job_id, "status": "queued", "batch": batch}


@router.get("/mine")
async def mine_jobs(limit: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    from app.factor import zoo

    zoo.init_schema()
    rows = await run_in_threadpool(zoo.list_jobs, limit)
    return {"count": len(rows), "jobs": rows}


@router.get("/mine/{job_id}")
async def mine_status(job_id: int) -> dict[str, Any]:
    from app.factor import zoo

    zoo.init_schema()
    job = await run_in_threadpool(zoo.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"挖掘任务 {job_id} 不存在")
    rows = await run_in_threadpool(zoo.candidates, job_id)
    return {"job": job, "candidates": rows}


@router.get("/qualified")
async def qualified_pool(limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    from app.factor import zoo

    rows = await run_in_threadpool(zoo.qualified_pool, limit)
    return {"count": len(rows), "candidates": rows}


@router.post("/qualified/auto-promote")
async def auto_promote_qualified(limit: int = Query(10, ge=1, le=10)) -> dict[str, Any]:
    from app.factor import lifecycle

    return await run_in_threadpool(lifecycle.auto_promote_qualified, limit)


@router.post("/qualified/{formula_hash}/promote")
async def promote_qualified(formula_hash: str) -> dict[str, Any]:
    from app.factor import lifecycle

    try:
        return await run_in_threadpool(lifecycle.promote_qualified, formula_hash)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/portfolio/backtest")
async def portfolio_backtest(payload: PortfolioModel) -> dict[str, Any]:
    from app.factor import governance, portfolio

    blocked = [name for name in payload.factors if not governance.is_qualified(name)]
    if blocked:
        raise HTTPException(
            status_code=400,
            detail=f"以下因子不是「合格」状态，不能用于组合：{', '.join(blocked)}",
        )
    try:
        return await run_in_threadpool(
            lambda: portfolio.backtest(
                payload.factors,
                rebalance=payload.rebalance,
                top_n=payload.top_n,
                start=payload.start,
                end=payload.end,
                cost_bps=payload.cost_bps,
                composite=payload.composite,
            )
        )
    except (portfolio.PortfolioError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/monitor")
async def factor_monitor() -> dict[str, Any]:
    from app.factor import daily

    return await run_in_threadpool(daily.monitor)


@router.post("/runs/{run_id}/commentary")
async def run_commentary(
    run_id: int, name: str = Query("", description="因子名，默认取 |ICIR| 最大的")
) -> dict[str, Any]:
    """按 strategy-review 技能复核单个因子（三道门 rubric + 模型解释）。"""
    from app.agents import commentary
    from app.factor import store as factor_store

    run = await run_in_threadpool(factor_store.get, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"因子评估 {run_id} 不存在")
    rows = [row for row in (run.get("factors") or []) if isinstance(row, dict)]
    if not rows:
        raise HTTPException(status_code=400, detail="这次评估没有因子结果")
    if name:
        rows = [row for row in rows if row.get("name") == name]
        if not rows:
            raise HTTPException(status_code=404, detail=f"这次评估里没有因子 {name}")
    row = max(rows, key=lambda item: abs(float(item.get("icir") or 0)))
    payload = await commentary.comment_factor(
        commentary.factor_metrics(row),
        f"{row.get('name')} {row.get('label') or ''}".strip(),
        ref_id=run_id,
    )
    payload["run_id"] = run_id
    payload["factor"] = row.get("name")
    return payload
