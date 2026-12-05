"""Paper trading: a virtual account settled against the local panel.

Rules that matter for a review to mean anything:

* **Fills happen at the panel's close**, never at a realtime quote — otherwise a
  backtest of the assistant's own advice would compare against prices nobody
  could have traded.
* **Fees are charged** (commission with a 5 yuan floor, stamp duty on sells,
  transfer fee), so a strategy that churns cannot look profitable by accident.
* **NAV is reconstructed from trades**, not stored incrementally, so a re-run of
  the same trade list always yields the same curve.
* **Valuation is adjustment-consistent**: the same ``close × adj_factor / entry``
  ratio as :func:`positions`, so a split moves neither the position page nor the
  curve, and both always add up to the same total.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from app.data import store
from app.db import connection, now_iso
from app.fees import (
    COMMISSION_MIN,
    COMMISSION_RATE,
    LOT,
    STAMP_RATE,
    TRANSFER_RATE,
    fees as _fees,
    shares_for as _shares_from_amount,
)
from app.services.benchmark import BENCHMARK
from app.services import benchmark as benchmark_service

DEFAULT_CASH = 1_000_000.0
MARKET_TZ = timezone(timedelta(hours=8))
CLOSE_HOUR = 15


class PaperError(RuntimeError):
    pass


class PaperGateBlocked(PaperError):
    """Research gate forbids new risk; HTTP maps this to 409."""


def market_now() -> datetime:
    """Wall clock in the A-share timezone. Tests freeze this to stay deterministic."""
    return datetime.now(MARKET_TZ)


# ------------------------------------------------------------------ helpers
def _latest_close(symbol: str) -> tuple[date, float]:
    bars = store.get_daily(symbol, limit=1)
    if not bars:
        raise PaperError(f"面板里没有 {symbol} 的行情，无法成交")
    bar = bars[-1]
    return bar["trade_date"], float(bar["close"])


def _require_session_closed(day: date) -> None:
    """A fill at ``day``'s close is only knowable after that session ended."""
    now = market_now()
    if day > now.date():
        raise PaperError(f"行情日 {day} 晚于今天，不能按收盘价成交")
    if day == now.date() and now.hour < CLOSE_HOUR:
        raise PaperError(
            f"{day} 尚未收盘，{CLOSE_HOUR}:00 后再按收盘价成交（盘中请用实时行情判断）"
        )


# ------------------------------------------------------------------ account
def ensure_account(initial_cash: Optional[float] = None) -> dict[str, Any]:
    with connection() as conn:
        row = conn.execute("SELECT * FROM paper_account WHERE id = 1").fetchone()
        if row is None:
            cash = float(initial_cash or DEFAULT_CASH)
            conn.execute(
                "INSERT INTO paper_account(id, name, initial_cash, cash, created_at) "
                "VALUES(1, ?, ?, ?, ?)",
                ("模拟账户", cash, cash, now_iso()),
            )
            row = conn.execute("SELECT * FROM paper_account WHERE id = 1").fetchone()
    return _account_row(row)


def _account_row(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "initial_cash": row["initial_cash"],
        "cash": row["cash"],
        "created_at": row["created_at"],
    }


def reset(initial_cash: float = DEFAULT_CASH) -> dict[str, Any]:
    """Wipe the manual account.

    The manual book's daily snapshots and their memory rows belong to that
    account, so they go too. Slots 1–5 are independent strategy books with their
    own cash: wiping them would destroy weeks of validation records.
    """
    if initial_cash <= 0:
        raise PaperError("初始资金必须大于 0")
    with connection() as conn:
        conn.execute("DELETE FROM paper_trades")
        conn.execute("DELETE FROM paper_positions")
        conn.execute("DELETE FROM paper_nav")
        conn.execute("DELETE FROM paper_account")
        manual_ids = [
            int(row[0])
            for row in conn.execute("SELECT id FROM paper_book_days WHERE slot = 0")
        ]
        conn.execute("DELETE FROM paper_book_days WHERE slot = 0")
        _forget_book_memories(conn, manual_ids)
        conn.execute(
            "INSERT INTO paper_account(id, name, initial_cash, cash, created_at) "
            "VALUES(1, ?, ?, ?, ?)",
            ("模拟账户", initial_cash, initial_cash, now_iso()),
        )
    return ensure_account()


def _forget_book_memories(conn, ref_ids: list[int]) -> None:
    """Drop the memory index rows for deleted manual snapshots.

    ``memory`` is lazily initialised, so on a fresh database neither table may
    exist yet; deleting from them unconditionally would break ``reset`` there.
    """
    if not ref_ids:
        return
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('memory_index', 'memory_fts')"
        )
    }
    if "memory_index" not in tables:
        return
    for ref in ref_ids:
        if "memory_fts" in tables:
            conn.execute(
                "DELETE FROM memory_fts WHERE rowid IN "
                "(SELECT id FROM memory_index WHERE kind = '组合复盘' AND ref_id = ?)",
                (ref,),
            )
        conn.execute(
            "DELETE FROM memory_index WHERE kind = '组合复盘' AND ref_id = ?", (ref,)
        )


# ------------------------------------------------------------------ trading
def _buy_budget(day: date, symbol: str) -> float:
    from app.backtest import budget
    from app.overall import gate as gate_engine
    from app.overall import store as gate_store

    gate = gate_store.latest_gate()
    if gate and gate.get("as_of") == day.isoformat():
        industry = (store.get_symbol(symbol) or {}).get("industry")
        ok, why = gate_engine.industry_allowed(gate, industry)
        if not ok:
            raise PaperGateBlocked(f"研究闸门：{why}；卖出不受限制")

    with store.session(read_only=True) as market:
        latest = market.execute("SELECT max(trade_date) FROM daily").fetchone()[0]
        if latest != day:
            raise PaperError("该标的没有最新市场交易日收盘价，不能新增仓位")
        snap = budget.historical(market, [day])[day]
    if snap["state"] == "unavailable":
        raise PaperError("市场仓位预算数据不足，暂不能买入；卖出不受限制")
    if not snap["cap_pct"]:
        raise PaperError("市场仓位上限为 0%，暂不能买入；卖出不受限制")
    return float(snap["cap_pct"])


def trade(
    symbol: str,
    side: str,
    shares: Optional[float] = None,
    amount: Optional[float] = None,
    run_id: Optional[int] = None,
    note: str = "",
) -> dict[str, Any]:
    side = side.lower()
    if side not in {"buy", "sell"}:
        raise PaperError("side 只能是 buy 或 sell")

    ensure_account()
    day, price = _latest_close(symbol)
    _require_session_closed(day)
    if not math.isfinite(price) or price <= 0:
        raise PaperError("当前收盘价无效，无法成交")
    by_amount = shares is None
    if shares is None:
        if amount is None:
            raise PaperError("需要指定 shares 或 amount")
        shares = _shares_from_amount(float(amount), price)
    shares = float(shares)
    if not math.isfinite(shares) or not shares.is_integer() or shares <= 0:
        raise PaperError(f"按当前价 {price:.2f} 元，这个金额买不到一手（100 股）")
    if side == "buy" and shares % LOT != 0:
        raise PaperError(f"A 股买入必须是 {LOT} 股的整数倍，收到 {shares:g} 股")

    gross = round(shares * price, 2)
    fee = _fees(side, gross)
    name = (store.get_symbol(symbol) or {}).get("name") or symbol
    buy_cap = _buy_budget(day, symbol) if side == "buy" else None

    post_buy_adj = None
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        account = conn.execute("SELECT cash FROM paper_account WHERE id=1").fetchone()
        if side == "buy":
            if gross + fee > account["cash"] + 1e-6:
                raise PaperError(
                    f"现金不足：需要 {gross + fee:,.2f} 元，可用 {account['cash']:,.2f} 元"
                )
            if buy_cap < 100:
                marked = _mark_positions(conn.execute(
                    "SELECT * FROM paper_positions WHERE status = 'open'"
                ).fetchall(), day)
                if any(p["market_value"] is None for p in marked):
                    raise PaperError("现有持仓估值不完整，无法校验市场仓位上限")
                held = sum(p["market_value"] for p in marked)
                if held + gross > (account["cash"] + held - fee) * buy_cap / 100 + 1e-6:
                    raise PaperError(f"买入后总仓位将超过市场上限 {buy_cap:g}%，请减小买入数量")
            position = conn.execute(
                "SELECT * FROM paper_positions WHERE symbol = ? AND status = 'open'",
                (symbol,),
            ).fetchone()
            entry_adj = _adj_factor(symbol, day)
            if position:
                total_shares = position["shares"] + shares
                avg_cost = (position["avg_cost"] * position["shares"] + gross + fee) / total_shares
                # Preserve sum(shares / entry_factor), including across an ex-date.
                old_adj = position["entry_adj"] if "entry_adj" in position.keys() else None
                if old_adj and entry_adj:
                    blended_adj = total_shares / (position["shares"]/old_adj + shares/entry_adj)
                else:
                    blended_adj = old_adj or entry_adj
                conn.execute(
                    "UPDATE paper_positions SET shares = ?, avg_cost = ?, entry_adj = ? WHERE id = ?",
                    (total_shares, round(avg_cost, 4), blended_adj, position["id"]),
                )
                position_id = position["id"]
                post_buy_adj = blended_adj
            else:
                cursor = conn.execute(
                    "INSERT INTO paper_positions(symbol, name, shares, avg_cost, opened_at, "
                    "status, run_id, note, entry_adj) VALUES(?, ?, ?, ?, ?, 'open', ?, ?, ?)",
                    (symbol, name, shares, round((gross + fee) / shares, 4), day.isoformat(),
                     run_id, note, entry_adj),
                )
                position_id = int(cursor.lastrowid)
                post_buy_adj = entry_adj
            conn.execute(
                "UPDATE paper_account SET cash = cash - ? WHERE id = 1", (gross + fee,)
            )
        else:
            position = conn.execute(
                "SELECT * FROM paper_positions WHERE symbol = ? AND status = 'open'",
                (symbol,),
            ).fetchone()
            if not position:
                raise PaperError(f"没有 {symbol} 的持仓")
            # 手工账用入场份额记股数。兑现与持仓页相同的每份价值，
            # 否则曲线虽然跨除权日连续，却会在卖出时丢失除权差额。
            entry_adj = position["entry_adj"] or _adj_factor(
                symbol, date.fromisoformat(position["opened_at"][:10]))
            current_adj = _adj_factor(symbol, day)
            if entry_adj and current_adj and current_adj != entry_adj:
                raw_close = price
                price *= current_adj / entry_adj
                if by_amount:
                    shares = _shares_from_amount(float(amount), price)
                    if shares <= 0:
                        raise PaperError("按持仓等价份额结算价，不足一手")
                gross = round(shares * price, 2)
                fee = _fees(side, gross)
                note = f"{note} 原始收盘 {raw_close:g}，按持仓等价份额结算".strip()
            if shares > position["shares"] + 1e-6:
                raise PaperError(f"持仓不足：持有 {position['shares']:,.0f} 股，卖出 {shares:,.0f} 股")
            position_id = position["id"]
            remaining = position["shares"] - shares
            if remaining <= 1e-6:
                conn.execute(
                    "UPDATE paper_positions SET shares = 0, status = 'closed', closed_at = ? "
                    "WHERE id = ?",
                    (day.isoformat(), position_id),
                )
            else:
                conn.execute(
                    "UPDATE paper_positions SET shares = ? WHERE id = ?",
                    (remaining, position_id),
                )
            conn.execute("UPDATE paper_account SET cash = cash + ? WHERE id = 1", (gross - fee,))

        conn.execute(
            "INSERT INTO paper_trades(position_id, symbol, side, shares, price, fee, amount, "
            "trade_date, run_id, note, created_at, post_buy_adj) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (position_id, symbol, side, shares, price, fee, gross, day.isoformat(),
             run_id, note, now_iso(), post_buy_adj),
        )

    rebuild_nav()
    return {
        "symbol": symbol,
        "name": name,
        "side": side,
        "shares": shares,
        "price": price,
        "gross": gross,
        "fee": fee,
        "trade_date": day.isoformat(),
    }


# ------------------------------------------------------------------ valuation
def _adj_factor(symbol: str, day: Optional[date] = None) -> Optional[float]:
    """累计复权因子（as of ``day``，不传则取最新）。"""
    with store.session(read_only=True) as conn:
        if day is None:
            row = conn.execute(
                "SELECT adj_factor FROM daily WHERE symbol = ? AND adj_factor IS NOT NULL "
                "ORDER BY trade_date DESC LIMIT 1",
                [symbol],
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT adj_factor FROM daily WHERE symbol = ? AND trade_date <= ? "
                "AND adj_factor IS NOT NULL ORDER BY trade_date DESC LIMIT 1",
                [symbol, day],
            ).fetchone()
    return float(row[0]) if row and row[0] else None


def positions() -> list[dict[str, Any]]:
    ensure_account()
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM paper_positions WHERE status = 'open' ORDER BY opened_at"
        ).fetchall()
    return _mark_positions(rows)


def _mark_positions(rows, day: Optional[date] = None) -> list[dict[str, Any]]:
    output = []
    for row in rows:
        bars = store.get_daily(row["symbol"], end=day, limit=1)
        close = float(bars[-1]["close"]) if bars else None
        # 拆股/分红后用复权因子把"今天的价"折回入场时的口径，否则除权日会凭空
        # 亏掉一个跌停（茅台 2026-11-26 建仓，下次除权就会踩到）。
        entry_adj = row["entry_adj"] if "entry_adj" in row.keys() else None
        if not entry_adj and row["opened_at"]:
            entry_adj = _adj_factor(row["symbol"], date.fromisoformat(str(row["opened_at"])[:10]))
        current_adj = _adj_factor(row["symbol"], day)
        ratio = (
            current_adj / float(entry_adj)
            if current_adj and entry_adj
            else 1.0
        )
        price = close * ratio if close is not None else None
        value = price * row["shares"] if price else None
        cost = row["avg_cost"] * row["shares"]
        output.append(
            {
                "id": row["id"],
                "symbol": row["symbol"],
                "name": row["name"],
                "shares": row["shares"],
                "avg_cost": round(row["avg_cost"], 4),
                "price": price,
                "market_value": round(value, 2) if value else None,
                "cost": round(cost, 2),
                "pnl": round(value - cost, 2) if value else None,
                "pnl_pct": round((value / cost - 1) * 100, 2) if value and cost else None,
                "opened_at": row["opened_at"],
                "run_id": row["run_id"],
                "note": row["note"],
            }
        )
    return output


def summary() -> dict[str, Any]:
    account = ensure_account()
    held = positions()
    market_value = sum(item["market_value"] or 0 for item in held)
    total = account["cash"] + market_value
    return {
        "account": account,
        "cash": round(account["cash"], 2),
        "market_value": round(market_value, 2),
        "total": round(total, 2),
        "pnl": round(total - account["initial_cash"], 2),
        "pnl_pct": round((total / account["initial_cash"] - 1) * 100, 2),
        "positions": held,
        "position_count": len(held),
    }


# ---------------------------------------------------------------------- NAV
def rebuild_nav() -> int:
    """Replay trades against adjusted closes to produce the equity curve.

    Valuation follows :func:`positions`: ``close × 当前复权因子 / 入场复权因子``.
    Without that ratio a split would show up as a -50% day on the curve while the
    position page stayed flat. Suspended symbols carry their last known close
    instead of dropping to zero — a halt is not a -100% move.
    """
    account = ensure_account()
    with connection() as conn:
        trades_rows = conn.execute(
            "SELECT * FROM paper_trades ORDER BY trade_date, id"
        ).fetchall()
    if not trades_rows:
        with connection() as conn:
            conn.execute("DELETE FROM paper_nav")
        return 0

    first_day = date.fromisoformat(trades_rows[0]["trade_date"])
    last_day = store.latest_trade_date() or first_day
    days = store.get_trade_days(first_day, last_day)
    if not days:
        return 0

    symbols = sorted({row["symbol"] for row in trades_rows})
    bars_by_symbol: dict[str, list[tuple[date, float, Optional[float]]]] = {}
    for symbol in symbols:
        bars_by_symbol[symbol] = [
            (
                bar["trade_date"],
                float(bar["close"]),
                float(bar["adj_factor"]) if bar.get("adj_factor") else None,
            )
            for bar in store.get_daily(symbol, start=first_day, limit=5000)
        ]
    benchmark_closes = _benchmark_series(first_day, last_day)

    by_day: dict[date, list] = {}
    for row in trades_rows:
        by_day.setdefault(date.fromisoformat(row["trade_date"]), []).append(row)

    # Forward-filled view per symbol: the last close and factor seen up to today.
    stream: dict[str, dict[str, Any]] = {
        symbol: {"index": 0, "close": None, "adj": None} for symbol in symbols
    }

    def advance(symbol: str, day: date) -> dict[str, Any]:
        state = stream[symbol]
        rows = bars_by_symbol[symbol]
        while state["index"] < len(rows) and rows[state["index"]][0] <= day:
            _, close, adj = rows[state["index"]]
            state["close"] = close
            if adj:
                state["adj"] = adj
            state["index"] += 1
        return state

    cash = account["initial_cash"]
    # symbol -> {"shares": float, "entry_adj": float | None}; entry_adj is blended
    # on buys exactly like ``trade`` does, so the curve and the position page agree.
    held: dict[str, dict[str, Any]] = {}
    benchmark_base = None
    payload = []

    for day in days:
        for symbol in symbols:
            advance(symbol, day)

        for row in by_day.get(day, []):
            symbol = row["symbol"]
            state = stream[symbol]
            if row["side"] == "buy":
                cash -= row["amount"] + row["fee"]
                position = held.setdefault(symbol, {"shares": 0.0, "entry_adj": None})
                entry_adj = state["adj"]
                old_adj = position["entry_adj"]
                if row["post_buy_adj"]:
                    position["entry_adj"] = row["post_buy_adj"]
                elif old_adj and entry_adj:
                    position["entry_adj"] = (
                        old_adj * position["shares"] + entry_adj * row["shares"]
                    ) / (position["shares"] + row["shares"])
                else:
                    position["entry_adj"] = old_adj or entry_adj
                position["shares"] += row["shares"]
            else:
                cash += row["amount"] - row["fee"]
                position = held.get(symbol)
                if position:
                    position["shares"] -= row["shares"]
                    if position["shares"] <= 1e-6:
                        del held[symbol]

        market_value = 0.0
        for symbol, position in held.items():
            state = stream[symbol]
            close = state["close"]
            if close is None:
                continue
            entry_adj = position["entry_adj"]
            # Same fallback as ``positions``: no factor on either side → raw close.
            price = close * state["adj"] / entry_adj if entry_adj and state["adj"] else close
            market_value += position["shares"] * price

        benchmark = benchmark_closes.get(day)
        if benchmark_base is None and benchmark:
            benchmark_base = benchmark
        payload.append(
            {
                "trade_date": day.isoformat(),
                "cash": round(cash, 2),
                "market_value": round(market_value, 2),
                "total": round(cash + market_value, 2),
                "benchmark": round(benchmark / benchmark_base, 6)
                if benchmark and benchmark_base
                else None,
            }
        )

    stamped = now_iso()
    with connection() as conn:
        conn.execute("DELETE FROM paper_nav")
        conn.executemany(
            "INSERT INTO paper_nav(trade_date, cash, market_value, total, benchmark, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            [
                (item["trade_date"], item["cash"], item["market_value"], item["total"],
                 item["benchmark"], stamped)
                for item in payload
            ],
        )
    return len(payload)


def _benchmark_series(start: date, end: date) -> dict[date, float]:
    """沪深300 close per trading day, forward-filled (see app.services.benchmark)."""
    return benchmark_service.series(start, end, BENCHMARK)


def nav_series() -> list[dict[str, Any]]:
    rebuild_nav()
    with connection() as conn:
        rows = conn.execute(
            "SELECT trade_date, cash, market_value, total, benchmark FROM paper_nav "
            "ORDER BY trade_date"
        ).fetchall()
    if not rows:
        return []
    base = rows[0]["total"] or 1.0
    output = []
    for row in rows:
        output.append(
            {
                "trade_date": row["trade_date"],
                "total": row["total"],
                "nav": round(row["total"] / base, 4),
                "benchmark": round(row["benchmark"], 4) if row["benchmark"] else None,
                "cash": row["cash"],
                "market_value": row["market_value"],
            }
        )
    return output


def trades(limit: int = 50) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM paper_trades ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(row) for row in rows]
