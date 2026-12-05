"""Deterministic context for the manual-account advisor.

Everything here is a fact with a date attached: the market regime, the account,
each position's technical/flow state and its constraints. The model only narrates
these facts; it never fetches or invents numbers.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any, Optional

from app.agents import store as agent_store
from app.data import store
from app.db import connection
from app.market import overview as market_overview
from app.paper import service
from app.paper.advice import profiles as profile_mod


def _trade_days(start: Optional[date] = None, end: Optional[date] = None) -> list[date]:
    try:
        return store.get_trade_days(start, end)
    except Exception:  # noqa: BLE001
        return []


def _index_stats(code: str = "000300.SH") -> dict[str, Any]:
    try:
        with store.session(read_only=True) as conn:
            rows = conn.execute(
                "SELECT trade_date, close, amount FROM index_daily "
                "WHERE ts_code = ? ORDER BY trade_date DESC LIMIT 61",
                [code],
            ).fetchall()
    except Exception:  # noqa: BLE001
        return {}
    rows = list(reversed(rows))
    closes = [float(row[1]) for row in rows if row[1] is not None]
    amounts = [float(row[2]) for row in rows if row[2] is not None]
    if not closes:
        return {}
    close = closes[-1]
    ma20 = sum(closes[-20:]) / min(20, len(closes)) if closes else None
    ma60 = sum(closes[-60:]) / min(60, len(closes)) if closes else None
    ret20 = (close / closes[-21] - 1) * 100 if len(closes) > 20 else None
    amount = amounts[-1] if amounts else None
    avg_amount = sum(amounts[-20:]) / min(20, len(amounts)) if amounts else None
    return {
        "code": code,
        "close": round(close, 2),
        "ma20": round(ma20, 2) if ma20 else None,
        "ma60": round(ma60, 2) if ma60 else None,
        "ret20_pct": round(ret20, 2) if ret20 is not None else None,
        "amount": amount,
        "avg_amount_20": avg_amount,
        "above_ma20": bool(ma20 and close > ma20),
        "above_ma60": bool(ma60 and close > ma60),
    }


def regime(index: dict[str, Any], breadth: dict[str, Any], limits: dict[str, Any]) -> tuple[str, str, list[str]]:
    """Risk-on / neutral / risk-off from index trend, breadth and limit-up count."""
    stock = (breadth or {}).get("stock") or {}
    up = int(stock.get("up") or 0)
    down = int(stock.get("down") or 0)
    total = up + down
    limit_up = int((limits or {}).get("up") or 0)
    close = index.get("close")
    ma20 = index.get("ma20")
    ma60 = index.get("ma60")
    amount = index.get("amount")
    avg_amount = index.get("avg_amount_20")
    if close is None or ma20 is None or not total:
        return "unknown", "数据不足", ["缺指数趋势或市场广度，暂不叠加市场约束"]
    down_ratio = down / total
    risk_off = close < ma20 and (limit_up < 30 or down_ratio > 0.65)
    risk_on = (
        close > ma20
        and ma60 is not None
        and close > ma60
        and limit_up >= 60
        and amount is not None
        and avg_amount is not None
        and amount >= avg_amount
    )
    reasons = [
        f"沪深300 {close:.0f} / MA20 {ma20:.0f} / MA60 {ma60:.0f}",
        f"上涨 {up} 家、下跌 {down} 家、涨停 {limit_up} 家",
    ]
    if risk_off:
        return "risk_off", "偏防守", reasons + ["指数在 MA20 下方且广度/涨停偏弱"]
    if risk_on:
        return "risk_on", "偏进攻", reasons + ["指数在 MA20/MA60 上方、涨停与成交额走强"]
    return "neutral", "中性", reasons + ["多空信号不极端"]


def _limit_flags(symbol: str, day: date, close: Optional[float]) -> dict[str, Any]:
    info = store.get_symbol(symbol) or {}
    ts_code = info.get("ts_code")
    if not ts_code or close is None:
        return {"limit_up": False, "limit_down": False}
    try:
        with store.session(read_only=True) as conn:
            row = conn.execute(
                "SELECT up_limit, down_limit FROM stk_limit WHERE ts_code = ? AND trade_date = ?",
                [ts_code, day],
            ).fetchone()
    except Exception:  # noqa: BLE001
        return {"limit_up": False, "limit_down": False}
    if not row:
        return {"limit_up": False, "limit_down": False}
    up, down = row[0], row[1]
    return {
        "limit_up": bool(up and close >= float(up) * 0.999),
        "limit_down": bool(down and close <= float(down) * 1.001),
    }


def _metrics(symbol: str) -> dict[str, Any]:
    try:
        bars = store.get_daily(symbol, limit=70, adjust="qfq")
    except Exception:  # noqa: BLE001
        bars = []
    closes = [float(bar["close"]) for bar in bars if bar.get("close") is not None]
    amounts = [float(bar.get("amount") or 0) for bar in bars]
    if not closes:
        return {}
    close = closes[-1]
    ma20 = sum(closes[-20:]) / min(20, len(closes))
    ma60 = sum(closes[-60:]) / min(60, len(closes))
    return {
        "close": round(close, 3),
        "ma20": round(ma20, 3),
        "ma60": round(ma60, 3),
        "above_ma20": close > ma20,
        "above_ma60": close > ma60,
        "ret5_pct": round((close / closes[-6] - 1) * 100, 2) if len(closes) > 5 else None,
        "ret20_pct": round((close / closes[-21] - 1) * 100, 2) if len(closes) > 20 else None,
        "avg_amount_20": round(sum(amounts[-20:]) / min(20, len(amounts)), 2) if amounts else None,
        "last_volume": float(bars[-1].get("volume") or 0) if bars else None,
    }


def _hold_days(opened_at: Optional[str], day: date) -> int:
    if not opened_at:
        return 0
    try:
        start = date.fromisoformat(str(opened_at)[:10])
    except ValueError:
        return 0
    days = _trade_days(start, day)
    return max(0, len(days) - 1)


def _recent_buy_days(symbol: str, day: date) -> Optional[int]:
    try:
        with connection() as conn:
            rows = conn.execute(
                "SELECT trade_date FROM paper_trades WHERE symbol = ? AND side = 'buy' "
                "ORDER BY id DESC LIMIT 5",
                (symbol,),
            ).fetchall()
    except Exception:  # noqa: BLE001
        return None
    days = _trade_days()
    index_of = {item: index for index, item in enumerate(days)}
    today = index_of.get(day)
    for row in rows:
        try:
            bought = date.fromisoformat(str(row["trade_date"])[:10])
        except ValueError:
            continue
        position = index_of.get(bought)
        if today is not None and position is not None:
            return today - position
    return None


def _run_context(run_id: Optional[int]) -> dict[str, Any]:
    if not run_id:
        return {}
    try:
        run = agent_store.get_run(int(run_id))
    except Exception:  # noqa: BLE001
        return {}
    if not run:
        return {}
    verdict = run.get("verdict") or {}
    outcome = None
    try:
        with connection() as conn:
            row = conn.execute(
                "SELECT outcome, d5_return, d20_return FROM agent_reviews WHERE run_id = ?",
                (int(run_id),),
            ).fetchone()
        if row:
            outcome = dict(row)
    except Exception:  # noqa: BLE001
        outcome = None
    return {
        "run_id": int(run_id),
        "decision": verdict.get("decision"),
        "final_position_pct": verdict.get("final_position_pct"),
        "confidence": verdict.get("confidence"),
        "review": outcome,
    }


def market_snapshot(day: date) -> dict[str, Any]:
    gaps: list[str] = []
    try:
        overview = market_overview.overview()
    except Exception:  # noqa: BLE001
        overview = {}
        gaps.append("市场总览不可用")
    index = _index_stats()
    if not index:
        gaps.append("缺沪深300 指数序列")
    breadth = overview.get("breadth") or {}
    limits = overview.get("limit") or {}
    state, label, reasons = regime(index, breadth, limits)
    sectors = overview.get("sectors") or {}
    money = overview.get("money") or {}
    return {
        "day": day.isoformat(),
        "as_of": overview.get("as_of"),
        "regime": state,
        "label": label,
        "reasons": reasons,
        "index": index,
        "breadth": {
            "stock": breadth.get("stock"),
            "up": (breadth.get("stock") or {}).get("up"),
            "down": (breadth.get("stock") or {}).get("down"),
        },
        "limits": {
            "up": limits.get("up"),
            "down": limits.get("down"),
            "seal_rate": limits.get("seal_rate"),
        },
        "sectors": {
            "top": (sectors.get("top") or [])[:5],
            "bottom": (sectors.get("bottom") or [])[:5],
        },
        "money": {
            "net_mf_amount": money.get("net_mf_amount"),
            "date": money.get("date"),
        },
        "data_gaps": gaps,
    }


def account_snapshot(day: date) -> dict[str, Any]:
    summary = service.summary()
    total = float(summary.get("total") or 0.0) or 1.0
    cash = float(summary.get("cash") or 0.0)
    positions = []
    gaps: list[str] = []
    for item in summary.get("positions") or []:
        symbol = item["symbol"]
        info = store.get_symbol(symbol) or {}
        metrics = _metrics(symbol)
        if not metrics:
            gaps.append(f"{symbol} 缺行情")
        flags = _limit_flags(symbol, day, metrics.get("close") or item.get("price"))
        run = _run_context(item.get("run_id"))
        market_value = float(item.get("market_value") or 0.0)
        positions.append({
            "symbol": symbol,
            "name": item.get("name") or symbol,
            "industry": info.get("industry"),
            "shares": float(item.get("shares") or 0.0),
            "avg_cost": float(item.get("avg_cost") or 0.0),
            "price": float(item.get("price") or 0.0),
            "market_value": round(market_value, 2),
            "weight_pct": round(market_value / total * 100, 2),
            "pnl_pct": item.get("pnl_pct"),
            "opened_at": item.get("opened_at"),
            "hold_days": _hold_days(item.get("opened_at"), day),
            "recent_buy_days": _recent_buy_days(symbol, day),
            "t1": str(item.get("opened_at") or "")[:10] == day.isoformat(),
            "limit_up": flags.get("limit_up", False),
            "limit_down": flags.get("limit_down", False),
            "suspended": float(metrics.get("last_volume") or 0) <= 0,
            "metrics": metrics,
            "run": run,
        })
    return {
        "cash": round(cash, 2),
        "cash_pct": round(cash / total * 100, 2),
        "total": round(total, 2),
        "pnl_pct": summary.get("pnl_pct"),
        "positions": positions,
        "data_gaps": gaps,
    }


def build(level: str) -> dict[str, Any]:
    day = store.latest_trade_date()
    if day is None:
        raise service.PaperError("面板里还没有交易日，无法生成建议")
    profile = profile_mod.get(level)
    market = market_snapshot(day)
    account = account_snapshot(day)
    payload = {
        "day": day.isoformat(),
        "profile": {"level": profile["level"], "version": profile["version"]},
        "market": {"day": market["as_of"], "regime": market["regime"]},
        "account": {
            "cash": account["cash"],
            "total": account["total"],
            "positions": [
                {
                    "symbol": item["symbol"],
                    "shares": item["shares"],
                    "avg_cost": item["avg_cost"],
                    "price": item["price"],
                    "opened_at": item["opened_at"],
                }
                for item in account["positions"]
            ],
        },
    }
    snapshot_hash = hashlib.sha1(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:20]
    return {
        "day": day.isoformat(),
        "as_of": day.isoformat(),
        "profile": profile,
        "market": market,
        "account": account,
        "snapshot_hash": snapshot_hash,
        "data_gaps": sorted(set(market.get("data_gaps", []) + account.get("data_gaps", []))),
    }
