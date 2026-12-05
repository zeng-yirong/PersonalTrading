"""Independent daily review endpoints (P11)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.agents.llm import LLMError
from app.daily import context, service

router = APIRouter(prefix="/api/daily", tags=["daily"])

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _sse(event: dict[str, Any]) -> str:
    return (
        f"event: {event.get('type', 'message')}\n"
        f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
    )


class DailyRequest(BaseModel):
    model: str = ""
    force: bool = False


@router.get("/context")
async def daily_context() -> dict[str, Any]:
    try:
        return await run_in_threadpool(context.build)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"日报扫描失败：{exc}") from exc


@router.get("/market-budget")
async def daily_market_budget(
    as_of: str | None = None,
    days: int = Query(60, ge=2, le=1200),
    step: int = Query(1, ge=1, le=20),
) -> dict[str, Any]:
    """Lightweight budget endpoint; ``days=500&step=5`` gives a two-year weekly view."""
    try:
        if as_of is None:
            from app.data import store as market_store

            latest = await run_in_threadpool(market_store.latest_trade_date)
            as_of = latest.isoformat() if latest else None
        return {
            "as_of": as_of,
            "market_budget": await run_in_threadpool(context.market_budget, as_of),
            "market_budget_series": await run_in_threadpool(
                context.market_budget_series, as_of, days, step
            ),
        }
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"仓位预算读取失败：{exc}") from exc


@router.get("/today")
async def daily_today() -> dict[str, Any]:
    try:
        ctx = await run_in_threadpool(context.build)
        as_of = ctx.get("as_of")
        report = await run_in_threadpool(service.latest_cached, as_of, "")
        return {
            "as_of": as_of,
            "report": report,
            "market_budget": await run_in_threadpool(context.market_budget, as_of),
            "market_budget_series": await run_in_threadpool(
                context.market_budget_series, as_of
            ),
            "sentiment": _chart_sentiment(ctx.get("sentiment")),
            "history": await run_in_threadpool(service.history, 12),
            "yesterday_review": await run_in_threadpool(
                service.yesterday_review, as_of
            ),
        }
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"日报读取失败：{exc}") from exc


@router.post("/today")
async def daily_generate(payload: DailyRequest) -> dict[str, Any]:
    try:
        return await service.generate(model=payload.model, force=payload.force)
    except service.DailyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/stream")
async def daily_stream(model: str = "", force: bool = False) -> StreamingResponse:
    async def generate():
        try:
            async for event in service.stream_generate(model=model, force=force):
                yield _sse(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            yield _sse({"type": "error", "message": f"{type(exc).__name__}: {exc}"})

    return StreamingResponse(generate(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/reports")
async def daily_reports(limit: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    items = await run_in_threadpool(service.history, limit)
    return {"count": len(items), "reports": items}


@router.get("/reports/{report_id}")
async def daily_report(report_id: int) -> dict[str, Any]:
    item = await run_in_threadpool(service.detail, report_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"日报 {report_id} 不存在")
    return {
        **item,
        "market_budget": await run_in_threadpool(context.market_budget, item.get("as_of")),
        "market_budget_series": await run_in_threadpool(
            context.market_budget_series, item.get("as_of")
        ),
    }


def _chart_sentiment(value: Any) -> dict[str, Any]:
    """Only the fields the chart needs; keep the payload small."""
    if not isinstance(value, dict):
        return {"as_of": None, "score": None, "stage": "", "points": []}
    return {
        "as_of": value.get("as_of"),
        "score": value.get("score"),
        "stage": value.get("stage") or "",
        "change": value.get("change"),
        "change_5d": value.get("change_5d"),
        "percentile": value.get("percentile"),
        "points": [
            {
                "date": point.get("date"),
                "score": point.get("score"),
                "up_ratio": point.get("up_ratio"),
                "limit_up": point.get("limit_up"),
                "limit_down": point.get("limit_down"),
            }
            for point in (value.get("points") or [])[-30:]
            if isinstance(point, dict)
        ],
    }
