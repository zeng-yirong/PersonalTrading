"""Overall research and theme-side gate endpoints."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.agents.llm import LLMError
from app.overall import gate as gate_engine
from app.overall import scan, service, store

router = APIRouter(prefix="/api/research", tags=["overall"])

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


class GateCheck(BaseModel):
    kind: str
    key: str
    action: str = "buy"


class OverallRequest(BaseModel):
    model: str = ""
    force: bool = False


@router.get("/overall/context")
async def overall_context() -> dict[str, Any]:
    try:
        current = await run_in_threadpool(scan.build)
        current["gate"] = gate_engine.evaluate(current)
        return current
    except Exception as exc:  # noqa: BLE001 - panel can be unavailable
        raise HTTPException(status_code=503, detail=f"整体扫描失败：{exc}") from exc


@router.post("/overall")
async def overall_generate(payload: OverallRequest) -> dict[str, Any]:
    try:
        return await service.generate(model=payload.model, force=payload.force)
    except service.OverallError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/overall/stream")
async def overall_stream(
    model: str = "", force: bool = False
) -> StreamingResponse:
    async def generate():
        try:
            async for event in service.stream_generate(model=model, force=force):
                yield _sse(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            yield _sse({"type": "error", "message": f"{type(exc).__name__}: {exc}"})

    return StreamingResponse(generate(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/gate/latest")
async def gate_latest(refresh: bool = True) -> dict[str, Any]:
    try:
        current_scan = await run_in_threadpool(scan.build)
        current_gate = gate_engine.evaluate(current_scan)
        if refresh:
            current_gate = await run_in_threadpool(
                store.save_gate, current_gate
            )
        else:
            saved = await run_in_threadpool(store.latest_gate)
            if saved:
                saved["stale"] = saved.get("as_of") != current_scan.get("as_of")
                return saved
        return current_gate
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"闸门计算失败：{exc}") from exc


@router.get("/gate/history")
async def gate_history(limit: int = Query(20, ge=1, le=100), review: bool = False) -> dict[str, Any]:
    rows = await run_in_threadpool(store.gate_history, limit)
    for row in rows:
        row["review"] = (
            await run_in_threadpool(store.review_gate, row["id"])
            if review else await run_in_threadpool(store.gate_review, row["id"])
        )
    return {"count": len(rows), "gates": rows}


@router.post("/gate/check")
async def gate_check(payload: GateCheck) -> dict[str, Any]:
    current = await run_in_threadpool(store.latest_gate)
    if current is None:
        try:
            current_scan = await run_in_threadpool(scan.build)
            current = await run_in_threadpool(
                store.save_gate, gate_engine.evaluate(current_scan)
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"闸门不可用：{exc}") from exc
    latest_day = gate_engine._latest_trade_date()
    current["stale"] = bool(current.get("as_of") and latest_day and current["as_of"] != latest_day)
    result = gate_engine.check(current, payload.kind, payload.key, payload.action)
    await run_in_threadpool(
        store.log_check,
        current.get("id"),
        payload.kind,
        payload.key,
        payload.action,
        bool(result["allowed"]),
        str(result["reason"]),
    )
    return result


@router.get("/gate/history")
async def gate_history(limit: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    items = await run_in_threadpool(store.gate_history, limit)
    return {"count": len(items), "gates": items}


@router.post("/gate/reviews/{gate_id}")
async def gate_review(gate_id: int) -> dict[str, Any]:
    item = await run_in_threadpool(store.review_gate, gate_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"闸门 {gate_id} 不存在")
    return item


@router.get("/gate/reviews/{gate_id}")
async def get_gate_review(gate_id: int) -> dict[str, Any]:
    item = await run_in_threadpool(store.gate_review, gate_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"闸门 {gate_id} 暂无复盘")
    return item


@router.get("/overall/reports")
async def overall_reports(limit: int = Query(20, ge=1, le=50)) -> dict[str, Any]:
    items = await run_in_threadpool(store.list_reports, limit)
    return {"count": len(items), "reports": items}


@router.get("/overall/reports/{report_id}")
async def overall_report(report_id: int) -> dict[str, Any]:
    item = await run_in_threadpool(store.get_report, report_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"整体报告 {report_id} 不存在")
    payload = dict(item.get("report") or {})
    payload.update(
        {
            "id": item["id"],
            "as_of": item.get("as_of"),
            "model": item.get("model"),
            "markdown": item.get("markdown"),
            "snapshot": item.get("snapshot"),
            "snapshot_digest": item.get("snapshot_digest"),
            "number_audit": item.get("number_audit"),
            "prompt_tokens": item.get("prompt_tokens"),
            "completion_tokens": item.get("completion_tokens"),
            "gate_id": item.get("gate_id"),
            "created_at": item.get("created_at"),
        }
    )
    return payload
