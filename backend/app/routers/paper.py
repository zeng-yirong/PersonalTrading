"""Paper account: virtual positions settled on panel closes, plus run review."""

from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.paper import adapt, agents, compare, runtime
from app.paper import review as review_module
from app.paper import books, service
from app.paper.advice import service as advice_service
from app.paper.advice import store as advice_store

router = APIRouter(prefix="/api/paper", tags=["paper"])


@router.get("/books")
async def book_overview():
    # Self-healing: if today's close is not recorded, kick a throttled background
    # catch-up; the response itself is never blocked by it.
    await run_in_threadpool(runtime.maybe_kick)
    return await run_in_threadpool(books.dashboard)


@router.get("/health")
async def paper_health():
    """Health bar: data day, last recorded close, which slots are behind, why."""
    return await run_in_threadpool(runtime.status)


@router.post("/catchup")
async def paper_catchup():
    try:
        return await run_in_threadpool(runtime.catch_up, attempts=1)
    except service.PaperError as exc:
        raise HTTPException(400, str(exc)) from exc


# ------------------------------------------------------ manual advisor
class ManualProfileModel(BaseModel):
    risk_level: str


class AdviceRequest(BaseModel):
    force: bool = False


@router.get("/manual-profile")
async def manual_profile():
    return await run_in_threadpool(advice_store.get_profile)


@router.put("/manual-profile")
async def set_manual_profile(payload: ManualProfileModel):
    try:
        return await run_in_threadpool(advice_store.set_profile, payload.risk_level)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/advice")
async def manual_advice(payload: AdviceRequest):
    try:
        return await advice_service.generate(payload.force)
    except service.PaperError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/advice/latest")
async def manual_advice_latest():
    return await run_in_threadpool(advice_service.latest)


@router.get("/advice")
async def manual_advice_history(limit: int = Query(20, ge=1, le=100)):
    return {"items": await run_in_threadpool(advice_service.history, limit)}


@router.post("/advice/refresh")
async def manual_advice_refresh():
    return {"written": await run_in_threadpool(advice_service.refresh_outcomes)}


@router.get("/advice/stats")
async def manual_advice_stats():
    return await run_in_threadpool(advice_service.stats)


# ------------------------------------------------------------- agent layer
@router.get("/agents")
async def agent_overview():
    """Five agents: horizon, active policy version and the statistical spread."""
    return await run_in_threadpool(compare.overview)


@router.get("/books/{slot}/policies")
async def book_policies(slot: int):
    if slot not in agents.SLOTS:
        raise HTTPException(404, "组合不存在")
    return {"policies": await run_in_threadpool(agents.policies, slot)}


@router.get("/books/{slot}/journal")
async def book_journal(slot: int, limit: int = Query(20, ge=1, le=100)):
    if slot not in agents.SLOTS:
        raise HTTPException(404, "组合不存在")
    return {"journal": await run_in_threadpool(agents.journal, slot, limit)}


class AdaptModel(BaseModel):
    day: Optional[str] = None
    dry_run: bool = False


@router.post("/adapt")
async def adapt_now(payload: AdaptModel) -> dict:
    from datetime import date

    day = date.fromisoformat(payload.day) if payload.day else None
    try:
        return await run_in_threadpool(adapt.run_all, day, dry_run=payload.dry_run)
    except service.PaperError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/books/{slot}/history")
async def book_history(slot: int):
    if slot not in (0, *agents.SLOTS):
        raise HTTPException(404, "组合不存在")
    return await run_in_threadpool(books.history, slot)


@router.get("/intent-pilot/{day}")
async def intent_pilot(day: date, slot: int = Query(1, ge=1, le=5)):
    """③→④ checkpoint of one book: what it decided and what actually executed."""
    from app.paper.intent import trace
    if slot not in agents.SLOTS:
        raise HTTPException(404, "组合不存在")
    return await run_in_threadpool(trace, day, slot)


@router.get("/intent-trial")
async def intent_trial_status():
    from app.paper.intent_trial import status
    return await run_in_threadpool(status)


class SkillReleaseModel(BaseModel):
    reason: str


@router.get("/skill-evolution")
async def portfolio_skill_evolution():
    from app.paper import skill_evolution

    return await run_in_threadpool(skill_evolution.status)


@router.post("/skill-evolution/{proposal_id}/rollback")
async def portfolio_skill_rollback(proposal_id: int, payload: SkillReleaseModel):
    from app.paper import skill_evolution

    try:
        return await run_in_threadpool(skill_evolution.rollback, proposal_id, payload.reason)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/books/review")
async def book_review():
    try:
        return await run_in_threadpool(books.review_all)
    except service.PaperError as exc:
        raise HTTPException(400, str(exc)) from exc


class TradeModel(BaseModel):
    symbol: str
    side: Optional[str] = None          # buy / sell
    shares: Optional[float] = None
    amount: Optional[float] = None
    note: str = ""


class ResetModel(BaseModel):
    initial_cash: float = service.DEFAULT_CASH


@router.get("/summary")
async def summary() -> dict:
    return await run_in_threadpool(service.summary)


@router.post("/account/reset")
async def reset(payload: ResetModel) -> dict:
    try:
        return await run_in_threadpool(service.reset, payload.initial_cash)
    except service.PaperError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/trade")
async def trade(payload: TradeModel) -> dict:
    if not payload.side:
        raise HTTPException(status_code=400, detail="需要 side（buy / sell）")
    try:
        return await run_in_threadpool(
            service.trade,
            payload.symbol,
            payload.side,
            payload.shares,
            payload.amount,
            None,
            payload.note,
        )
    except service.PaperGateBlocked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except service.PaperError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/positions")
async def positions() -> dict:
    items = await run_in_threadpool(service.positions)
    return {"count": len(items), "positions": items}


@router.get("/nav")
async def nav() -> dict:
    series = await run_in_threadpool(service.nav_series)
    return {"count": len(series), "series": series}


@router.get("/trades")
async def trades(limit: int = Query(50, ge=1, le=500)) -> dict:
    items = await run_in_threadpool(service.trades, limit)
    return {"count": len(items), "trades": items}


@router.post("/review/refresh")
async def refresh_reviews(limit: int = Query(200, ge=1, le=1000)) -> dict:
    return await run_in_threadpool(review_module.refresh, limit)


@router.get("/reviews")
async def reviews(limit: int = Query(50, ge=1, le=500)) -> dict:
    items = await run_in_threadpool(review_module.list_reviews, limit)
    return {"count": len(items), "reviews": items}


@router.get("/review/stats")
async def review_stats() -> dict:
    return await run_in_threadpool(review_module.stats)
