"""Evolution API: cards distilled from paper books, and proposals to change a module."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from app.evolution import observe, proposals

router = APIRouter(prefix="/api/evolution", tags=["evolution"])


@router.get("/cards")
async def cards(scope: str = "", limit: int = Query(50, ge=1, le=200)):
    return {"cards": await run_in_threadpool(observe.cards, scope, limit)}


@router.get("/proposals")
async def proposal_list(limit: int = Query(50, ge=1, le=200)):
    return {"proposals": await run_in_threadpool(proposals.list_proposals, limit)}


@router.post("/observe")
async def observe_now() -> dict:
    return await run_in_threadpool(observe.sync)


@router.post("/propose")
async def propose_now() -> dict:
    try:
        return await run_in_threadpool(proposals.propose)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc)) from exc
