"""Post-close picks and their read-only history."""

from datetime import date

from fastapi import APIRouter, Query
from starlette.concurrency import run_in_threadpool

from app.picks import review, service

router = APIRouter(prefix="/api/picks", tags=["picks"])


@router.get("")
async def current(date_: date | None = Query(None, alias="date")):
    return await run_in_threadpool(service.current, date_)


@router.post("/generate")
async def generate():
    return await run_in_threadpool(service.generate)


@router.get("/review")
async def history(days: int = Query(10, ge=1, le=60)):
    return await run_in_threadpool(review.history, days)


@router.post("/review/refresh")
async def refresh():
    return await run_in_threadpool(review.refresh)
