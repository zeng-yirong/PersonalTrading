"""Technical quick-diagnosis API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from app.quick import service
from app.quick.service import QuickError
from app.services.symbols import normalize_code

router = APIRouter(prefix="/api/quick", tags=["quick"])


@router.post("/review")
async def review() -> dict[str, Any]:
    return await run_in_threadpool(service.review)


@router.get("/review")
async def review_stats() -> dict[str, Any]:
    return await run_in_threadpool(service.stats)


@router.get("/watchlist")
async def watchlist_scan(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    return await run_in_threadpool(service.batch_watchlist, limit)


@router.post("/{symbol}")
async def diagnose(symbol: str) -> dict[str, Any]:
    code = normalize_code(symbol)
    if not code:
        raise HTTPException(status_code=400, detail="股票代码无效")
    try:
        return await run_in_threadpool(service.diagnose, code)
    except QuickError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{symbol}/history")
async def history(symbol: str, limit: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    code = normalize_code(symbol)
    if not code:
        raise HTTPException(status_code=400, detail="股票代码无效")
    items = await run_in_threadpool(service.history, code, limit)
    return {"count": len(items), "rows": items}
