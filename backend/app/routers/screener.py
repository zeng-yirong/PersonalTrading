"""Stock screener: natural language or structured JSON → cross-section query."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.agents.llm import LLMError
from app.overall import gate as gate_engine
from app.overall import store as gate_store
from app.screener import nl, query as screen_query, snapshot
from app.screener.query import QueryError

router = APIRouter(prefix="/api/screener", tags=["screener"])


def _gate_context() -> Optional[dict[str, Any]]:
    """Screener is research, not execution: attach the gate, never block rows."""
    current = gate_store.latest_gate()
    if current is None:
        return None
    latest = gate_engine._latest_trade_date()
    current["stale"] = bool(
        current.get("as_of") and latest and current["as_of"] != latest
    )
    return current


class FilterModel(BaseModel):
    field: str
    op: str
    value: Any = None


class UniverseModel(BaseModel):
    asset_type: str = "stock"
    boards: list[str] = Field(default_factory=list)
    industries: list[str] = Field(default_factory=list)
    exclude_st: bool = True


class QueryModel(BaseModel):
    title: str = ""
    explanation: str = ""
    universe: UniverseModel = Field(default_factory=UniverseModel)
    filters: list[FilterModel] = Field(default_factory=list)
    sort: list[dict[str, Any]] = Field(default_factory=list)
    limit: int = 30


class AskModel(BaseModel):
    text: str
    limit: int = 30


@router.get("/fields")
async def fields() -> dict:
    return {
        "count": len(screen_query.field_catalog()),
        "fields": screen_query.field_catalog(),
        "operators": screen_query.describe_ops(),
    }


@router.get("/meta")
async def meta() -> dict:
    info = await run_in_threadpool(snapshot.ensure_built)
    return {
        "as_of": info["trade_date"],
        "symbols": info["symbols"],
        "cached": info.get("cached", False),
        "sources": info.get("sources"),
    }


@router.post("/refresh")
async def refresh() -> dict:
    info = await run_in_threadpool(snapshot.build)
    return info


@router.post("/parse")
async def parse(payload: AskModel) -> dict:
    try:
        parsed = await nl.parse(payload.text, limit=payload.limit)
    except QueryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return parsed.to_dict()


@router.post("/run")
async def run_query(payload: QueryModel) -> dict:
    try:
        parsed = screen_query.ScreenQuery.from_dict(payload.model_dump())
    except QueryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await _execute(parsed)


@router.post("/presets/{strategy_id}/run")
async def run_preset(strategy_id: str) -> dict:
    """Run the saved rule verbatim; notes are not an executable specification."""
    from app.strategy import store

    item = await run_in_threadpool(store.get, strategy_id)
    if item is None:
        raise HTTPException(status_code=404, detail="预设策略不存在，请刷新预设列表")
    try:
        parsed = screen_query.ScreenQuery.from_dict(item["query"])
    except QueryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await _execute(parsed)


async def _execute(parsed: screen_query.ScreenQuery) -> dict:
    try:
        result = await run_in_threadpool(screen_query.run, parsed)
    except QueryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # 前端「用这些条件回测」要拿回解析后的条件，不能只给行。
    result["query"] = parsed.to_dict()
    gate = _gate_context()
    result["gate"] = gate
    rows = result.get("rows") or []
    allowed = 0
    first_reason = ""
    for row in rows:
        ok, why = gate_engine.industry_allowed(gate, row.get("industry"))
        row["executable"] = ok
        row["gate_reason"] = why
        if ok:
            allowed += 1
        else:
            first_reason = first_reason or why
    if gate is None:
        result["executable"] = True
        result["gate_reason"] = ""
    else:
        result["executable"] = bool(gate.get("status") != "closed" and (allowed > 0 or not rows))
        result["gate_reason"] = (
            first_reason if not result["executable"] else ""
        ) or ("闸门 closed：结果只研究，不可执行" if not result["executable"] else "")
    return result


@router.post("/ask")
async def ask(payload: AskModel) -> dict:
    """Natural language in, result rows out — the one call the UI needs."""
    if not payload.text.strip():
        raise HTTPException(status_code=400, detail="请描述筛选条件")
    try:
        parsed = await nl.parse(payload.text, limit=payload.limit)
    except QueryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return await _execute(parsed)
