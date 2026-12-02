"""Paired forward paper experiment, separate from the five portfolio books."""
from datetime import datetime, time
import json

from app.backtest import budget
from app.data import store
from app.db import connection
from app.paper import agents, books, service
from app.strategy.horizon import params_for

CONTROL = "market_v4"
CHALLENGER = budget.CONFIRMED_V5
_TABLE = """CREATE TABLE IF NOT EXISTS paper_budget_pilot_days (
    day TEXT PRIMARY KEY,
    report TEXT NOT NULL
)"""


def two_day(current, prior, reference):
    confirmed = budget.confirm_v5(current, prior)
    if confirmed["state"] == "unavailable":
        raise service.PaperError("v5 当日或上一交易日预算数据不足")
    return dict(confirmed, version=CHALLENGER,
                allow_add=confirmed["cap_pct"] > 0 and reference.get("gate_status") != "closed",
                gate_id=reference.get("gate_id"), gate_status=reference.get("gate_status"))


def _recent(conn, limit):
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='paper_budget_pilot_days'").fetchone() is None:
        return []
    return [json.loads(row[0]) for row in conn.execute(
        "SELECT report FROM paper_budget_pilot_days ORDER BY day DESC LIMIT ?", (limit,))]


def recent(limit=10):
    with connection() as conn:
        return _recent(conn, limit)


def summaries(rows):
    result = []
    for row in rows:
        left, right = row[CONTROL], row[CHALLENGER]

        def arm(state):
            return dict(cap_pct=state["risk"]["cap_pct"], pnl_pct=state["pnl"],
                        actual_pct=(round(100 * (1 - state["cash"] / state["total"]), 2)
                                    if state["total"] else None),
                        total=state["total"], fills=len(state["fills"]))

        result.append(dict(day=row["day"], strategy=row["policy"]["name"],
                           plan_on_time=row["plan_on_time"], gap=row["gap"],
                           pnl_diff_pp=round(right["pnl"]-left["pnl"], 2),
                           **{CONTROL:arm(left), CHALLENGER:arm(right)}))
    return result


def _plan_window(day, future):
    now = service.market_now()
    return (day < now.date() or day == now.date() and now.time() >= time(15),
            now < datetime.combine(future, time(9, 15), now.tzinfo))


def advance(day=None, days=None, *, reference=None, policy=None):
    """Advance two independent accounts, using one immutable policy & candidate list.

    A late close may settle orders already planned on time but may never create a
    new past order. A skipped session is flagged, not filled at a later price.
    """
    day = day or store.latest_trade_date()
    days = days if days is not None else store.get_trade_days()
    if day not in days or days.index(day) in (0, len(days)-1):
        return {"reason": "缺当日行情或相邻交易日日历，未建账"}
    i = days.index(day)
    previous, future = days[i-1], days[i+1]
    current = recent(1)
    prior = current[0] if current else None
    if prior and prior["day"] >= str(day):
        return {"reason": "当日已记账"}
    closed, on_time = _plan_window(day, future)
    if not closed or not prior and not on_time:
        reason = "尚未收盘" if not closed else f"行情截至 {day}，已错过 {future} 盘前下单窗口"
        return {"reason": f"{reason}，等待下一个完整交易日"}
    if prior:
        policy = prior["policy"]
    else:
        policy = policy or agents.active_policy(1)
        if (not policy or policy["horizon"] != "short"
                or params_for("short", policy["spec"].get("params"))["rebalance"] != 3):
            return {"reason": "尚无可冻结的 Agent 01 三日选股策略"}
        policy = {**policy, "status": "shadow", "profile": {**policy["profile"], "rebalance_offset": 0}}
    if not reference or reference.get("version") != CONTROL:
        reference = books.risk_snapshot(day, version=CONTROL)
    if reference.get("cap_pct") is None:
        raise service.PaperError("缺少有效 v4 当日预算")
    with store.session(read_only=True) as conn:
        sizes = dict(conn.execute(
            "SELECT trade_date,count(*) FROM daily WHERE trade_date IN (?,?) GROUP BY trade_date",
            [previous, day]).fetchall())
        if not sizes.get(day) or sizes.get(day, 0) < .9 * sizes.get(previous, 0):
            raise service.PaperError("行情截面疑似未写完")
        v5 = budget.historical(conn, [previous, day], "market_v5")
    challenger = two_day(v5[day], v5[previous], reference)

    left = books.simulate(prior[CONTROL] if prior else None, policy, day, days, reference, capture=True)
    evidence = left.pop("decision_input")
    right = books.simulate(prior[CHALLENGER] if prior else None, policy, day, days,
                           challenger, frozen_rows=evidence["candidates"])
    on_time = on_time and _plan_window(day, future)[1]
    if not on_time and not prior:
        return {"reason": "首日已过下单窗口，未建账"}
    for state in (left, right):
        state.update(day=str(day), next_day=str(future))
        if not on_time:
            state["orders"] = []
            state["note"] += " · 已过盘前期限，不产生委托"
    row = dict(day=str(day), policy=policy, paired=True, plan_on_time=on_time,
               gap=bool(prior and prior["day"] != str(previous)),
               **{CONTROL:left, CHALLENGER:right})
    with connection() as conn:
        conn.execute(_TABLE)
        conn.execute("BEGIN IMMEDIATE")
        latest = _recent(conn, 1)
        if [r["day"] for r in latest] != [r["day"] for r in current]:
            return {"reason": "对照账已由另一个运行推进"}
        conn.execute("INSERT INTO paper_budget_pilot_days(day, report) VALUES (?,?)",
                     (str(day), json.dumps(row, ensure_ascii=False, allow_nan=False)))
    return {"day": str(day), "start": not prior}
