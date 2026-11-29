"""Thematic research endpoints: topic → market snapshot → memo.

``/context`` returns the snapshot without calling a model, which makes it easy to
check what the report would be based on (and is what the tests pin down).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.agents.llm import LLMError
from app.config import settings
from app.data import store
from app.market import sentiment as sentiment_series
from app.topic import service
from app.topic.service import TopicError

router = APIRouter(prefix="/api/topics", tags=["topics"])

EXAMPLES = (
    "市场情绪现在处于什么位置",
    "白酒行业还能拿吗",
    "AI 算力这条线还有多久",
    "大盘会不会继续跌",
)

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _sse(event: dict[str, Any]) -> str:
    payload = json.dumps(event, ensure_ascii=False, default=str)
    return f"event: {event.get('type', 'message')}\ndata: {payload}\n\n"


class ResearchModel(BaseModel):
    topic: str
    model: str = ""
    source_run_id: Optional[int] = None
    force: bool = False


class TodayModel(BaseModel):
    force: bool = False
    model: str = ""


@router.get("/today")
async def today_cached() -> dict[str, Any]:
    """今天的「一键复盘」缓存 + 情绪序列 + 历史。只读，不调用模型。"""
    payload = await run_in_threadpool(service.daily_cached)
    payload["sentiment"] = await run_in_threadpool(sentiment_series.series)
    payload["history"] = await run_in_threadpool(service.daily_history, 8)
    payload["review"] = await run_in_threadpool(service.daily_review, 8)
    return payload


@router.post("/today")
async def today_brief(payload: TodayModel) -> dict[str, Any]:
    """生成今日复盘：情绪温度、所处阶段、板块结构；当天已生成则直接复用。"""
    try:
        result = await service.daily_brief(force=payload.force, model=payload.model)
        result["history"] = await run_in_threadpool(service.daily_history, 8)
        return result
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except TopicError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/meta")
async def meta() -> dict[str, Any]:
    try:
        with store.session(read_only=True) as conn:
            as_of = conn.execute("SELECT MAX(trade_date) FROM daily").fetchone()[0]
            industries = conn.execute(
                "SELECT industry, COUNT(*) FROM symbols "
                "WHERE asset_type = 'stock' AND industry IS NOT NULL "
                "GROUP BY 1 ORDER BY 2 DESC"
            ).fetchall()
    except Exception as exc:  # noqa: BLE001 - panel may not exist yet
        raise HTTPException(status_code=503, detail=f"市场面板不可用：{exc}") from exc
    return {
        "as_of": as_of.isoformat() if as_of else None,
        "model": settings.agent_model or settings.deepseek_model,
        "llm_available": bool(settings.deepseek_api_key),
        "examples": list(EXAMPLES),
        "industries": [{"name": row[0], "stocks": int(row[1])} for row in industries],
    }


@router.get("/context")
async def preview(topic: str = Query(..., min_length=2, max_length=80)) -> dict[str, Any]:
    try:
        return await run_in_threadpool(service.preview, topic)
    except TopicError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/research/stream")
async def research_stream(
    topic: str = Query(..., min_length=2, max_length=80),
    model: str = "",
    source_run_id: Optional[int] = None,
    force: bool = False,
) -> StreamingResponse:
    """SSE: snapshot → memory → model → validate → save → done."""

    async def generate():
        try:
            async for event in service.stream_research(
                topic, model=model, source_run_id=source_run_id, force=force
            ):
                yield _sse(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - last line for SSE
            yield _sse({"type": "error", "message": f"{type(exc).__name__}: {exc}"})

    return StreamingResponse(generate(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/research")
async def research(payload: ResearchModel) -> dict[str, Any]:
    try:
        return await service.research(
            payload.topic,
            model=payload.model,
            source_run_id=payload.source_run_id,
            force=payload.force,
        )
    except TopicError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/reports")
async def reports(limit: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    items = await run_in_threadpool(service.history, limit)
    return {"count": len(items), "reports": items}


@router.get("/reports/{report_id}/review")
async def review_report(report_id: int) -> dict[str, Any]:
    item = await run_in_threadpool(service.review_watching, report_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"主题报告 {report_id} 不存在")
    return item


@router.get("/reports/{report_id}")
async def report(report_id: int) -> dict[str, Any]:
    item = await run_in_threadpool(service.detail, report_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"主题报告 {report_id} 不存在")
    return item
