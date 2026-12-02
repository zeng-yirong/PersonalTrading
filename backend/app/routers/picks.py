"""Recommendations based on closed sessions and their read-only history."""

from datetime import date

from fastapi import APIRouter, Query
from starlette.concurrency import run_in_threadpool

from app.picks import service

router = APIRouter(prefix="/api/picks", tags=["picks"])


@router.get("")
async def current(date_: date | None = Query(None, alias="date")):
    return await run_in_threadpool(service.current, date_)


@router.post("/generate")
async def generate(force: bool = Query(False, description="忽略当天缓存，强制重新生成")):
    return await run_in_threadpool(service.generate, force)


@router.get("/history")
async def history():
    return await run_in_threadpool(service.history)
