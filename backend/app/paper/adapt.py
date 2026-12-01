"""The self-adaptation loop for the five autonomous paper agents.

Everything here is automatic — no human approves a change — so the safeguards
have to live in code:

* **pre-registered gates**: a challenger replaces the incumbent only if it beats
  it in *both* walk-forward windows, with enough trades and no worse drawdown;
* **a shadow book**: the replaced policy keeps trading on the same fills, so
  "did the change help?" is a measured pair, not a story;
* **automatic revert**: if the new version trails its own shadow after a full
  window, the old policy comes back;
* **risk tripwires**: drawdown or a large benchmark gap only ever *reduces*
  exposure, and they are not subject to the change-rate limit.

Scores come from the backtest engine with ``fill="close"`` — the same "signal at
the close, fill at the next close" rule the paper books use, so a candidate is
judged on the execution it will actually get.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any, Optional

from app.backtest import service as backtest_service
from app.data import store
from app.db import connection, now_iso
from app.paper import agents, books, service
from app.strategy import store as strategy_store

WINDOW_DAYS = {"short": 60, "mid": 60, "long": 120}
PROMOTE_MARGIN_PCT = 2.0       # challenger must beat the incumbent by 2pp annualised
MAX_DD_SLIP_PCT = 3.0          # ...and may not be 3pp deeper in drawdown
MIN_TRADES = 20
DRAWDOWN_TRIPWIRE = {"short": -12.0, "mid": -15.0, "long": -18.0}
BENCH_GAP_TRIPWIRE = -10.0
REVERT_MARGIN_PCT = 3.0
REVERT_MIN_DAYS = 15


# --------------------------------------------------------------------- scoring
def _params(policy: dict[str, Any]) -> dict[str, int]:
    from app.strategy.horizon import params_for

    return params_for(str(policy["horizon"]), (policy.get("spec") or {}).get("params"))


def _backtest_payload(policy: dict[str, Any], start: date, end: date) -> dict[str, Any]:
    params = _params(policy)
    return {
        "query": policy["spec"]["query"],
        "start": start.isoformat(),
        "end": end.isoformat(),
        "rebalance": int(params["rebalance"]),
        "top_n": int(params["top_n"]),
        "fill": "close",           # same execution as the paper books
        "slippage_bps": 0,         # the paper account charges no slippage
        "initial_cash": service.DEFAULT_CASH,
        "title": f"{policy['slot']}#v{policy['version']}",
    }


def _window(policy: dict[str, Any], start: date, end: date) -> Optional[dict[str, Any]]:
    try:
        result = backtest_service.run(_backtest_payload(policy, start, end), persist=False)
    except Exception:  # noqa: BLE001 - a candidate that cannot be scored is simply rejected
        return None
    metrics = dict(result.get("metrics") or {})
    metrics["window"] = [start.isoformat(), end.isoformat()]
    return metrics


def score(policy: dict[str, Any], day: date) -> dict[str, Any]:
    """Two adjacent walk-forward windows ending on ``day``."""
    span = WINDOW_DAYS.get(str(policy["horizon"]), 60)
    days = store.get_trade_days(end=day)
    windows: list[Optional[dict[str, Any]]] = []
    if len(days) >= 2 * span + 2:
        split = len(days) - span
        windows.append(_window(policy, days[split - span], days[split - 1]))
        windows.append(_window(policy, days[split], days[-1]))
    elif len(days) >= span + 2:
        windows.append(_window(policy, days[-span], days[-1]))
    usable = [item for item in windows if item]
    if not usable:
        return {"ok": False, "windows": windows, "reason": "区间内没有可评分的调仓日"}
    excess = [float(item.get("excess_cagr_pct") or 0.0) for item in usable]
    return {
        "ok": True,
        "windows": windows,
        "window_excess": [round(value, 4) for value in excess],
        "worst_excess": round(min(excess), 4),
        "trades": min(int(item.get("trades") or 0) for item in usable),
        "max_drawdown": min(float(item.get("max_drawdown_pct") or 0.0) for item in usable),
        "periods": min(int(item.get("periods") or 0) for item in usable),
    }


def _gate(challenger: dict[str, Any], incumbent: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    if len(challenger["window_excess"]) != len(incumbent["window_excess"]):
        return {"passed": False, "checks": [{"label": "窗口数不一致", "ok": False}]}
    for index, (new, old) in enumerate(
        zip(challenger["window_excess"], incumbent["window_excess"]), start=1
    ):
        checks.append({
            "label": f"第{index}窗口净超额 {new:+.2f}% vs {old:+.2f}%",
            "ok": new >= old + PROMOTE_MARGIN_PCT,
        })
    checks.append({
        "label": f"成交数 {challenger['trades']} ≥ {MIN_TRADES}",
        "ok": challenger["trades"] >= MIN_TRADES,
    })
    checks.append({
        "label": f"回撤 {challenger['max_drawdown']:.2f}% 不劣于 {incumbent['max_drawdown'] - MAX_DD_SLIP_PCT:.2f}%",
        "ok": challenger["max_drawdown"] >= incumbent["max_drawdown"] - MAX_DD_SLIP_PCT,
    })
    return {"passed": all(item["ok"] for item in checks), "checks": checks}


# ------------------------------------------------------------------ proposals
def _spec_with(spec: dict[str, Any], **changes: Any) -> dict[str, Any]:
    updated = json.loads(json.dumps(spec))
    for key, value in changes.items():
        if key == "top_n":
            updated.setdefault("params", {})["top_n"] = int(value)
        else:
            updated[key] = value
    return updated


def _candidates(active: dict[str, Any], mandate: dict[str, Any]) -> list[dict[str, Any]]:
    spec = active["spec"]
    current = int(_params(active)["top_n"])
    levers = mandate.get("levers") or {}
    low, high = (levers.get("top_n") or [max(3, current - 2), current + 2])[:2]
    output: list[dict[str, Any]] = []
    for top_n in sorted({int(low), current, int(high)}):
        if top_n == current:
            continue
        output.append({
            "spec": _spec_with(spec, top_n=top_n),
            "name": active["name"],
            "strategy_id": active["strategy_id"],
            "kind": "tune",
            "note": f"持仓数 {current}→{top_n}",
        })
    if float(spec.get("limit_pct", 95)) > 80:
        output.append({
            "spec": _spec_with(spec, limit_pct=80.0),
            "name": active["name"],
            "strategy_id": active["strategy_id"],
            "kind": "tune",
            "note": "仓位上限 95%→80%，留更多现金",
        })
    used = {
        str(row[0])
        for row in _rows("SELECT strategy_id FROM paper_policies WHERE strategy_id IS NOT NULL")
        if row[0]
    }
    library = [
        item
        for item in strategy_store.list_strategies()
        if item["horizon"] == active["horizon"]
        and item["status"] in {"champion", "watch", "candidate"}
        and item["id"] not in used
    ]
    for strategy in library[:2]:
        output.append({
            "spec": agents.spec_from_strategy(strategy, active.get("profile")),
            "name": strategy["name"],
            "strategy_id": strategy["id"],
            "kind": "rotate",
            "note": f"轮换到策略库 {strategy['status']} · {strategy['name']}",
        })
    try:
        from app.evolution import proposals

        for item in proposals.pending_paper_params(active["slot"]):
            target = _spec_with(spec, limit_pct=item["limit_pct"])
            if abs(float(target.get("limit_pct", 95)) - float(spec.get("limit_pct", 95))) < 0.01:
                continue
            output.append({
                "spec": target,
                "name": active["name"],
                "strategy_id": active["strategy_id"],
                "kind": "evolve",
                "note": f"进化提案 #{item['id']}：仓位上限→{item['limit_pct']:.0f}%",
                "proposal_id": item["id"],
            })
    except Exception:  # noqa: BLE001 - evolution is an add-on, never a blocker
        pass
    return output[:6]


def _rows(query: str, params: Optional[list[Any]] = None):
    with connection() as conn:
        return conn.execute(query, params or []).fetchall()


def _trading_day_gap(day: date, earlier: Optional[str]) -> Optional[int]:
    if not earlier:
        return None
    days = store.get_trade_days()
    try:
        return days.index(day) - days.index(date.fromisoformat(str(earlier)[:10]))
    except ValueError:
        return None


def _blocked(slot: int, day: date) -> Optional[str]:
    rows = _rows(
        "SELECT day FROM paper_adaptations WHERE slot = ? AND decision IN "
        "('tune', 'rotate', 'revert') ORDER BY id DESC LIMIT 1",
        [slot],
    )
    if not rows:
        return None
    gap = _trading_day_gap(day, rows[0][0])
    if gap is not None and gap < 20:
        return f"距上次改策略仅 {gap} 个交易日，未到冷却期"
    return None


# ------------------------------------------------------------------- lifecycle
def _retire_old_shadows(slot: int, day: str) -> None:
    rows = agents.replaced_shadows(slot)
    for policy in rows[1:]:
        agents.retire_shadow(policy, day=day, reason="被更新的影子版本取代")


def adapt_slot(slot: int, day: date, *, dry_run: bool = False) -> dict[str, Any]:
    active = agents.active_policy(slot)
    if active is None:
        agents.ensure_policies(day)
        active = agents.active_policy(slot)
    if active is None:  # pragma: no cover - seeding above should always succeed
        return {"slot": slot, "decision": "keep", "reason": "没有在建策略"}
    mandate = agents.ensure_mandates()[slot]
    blocked = _blocked(slot, day)
    if blocked:
        return {"slot": slot, "decision": "blocked", "reason": blocked}

    age = _trading_day_gap(day, active.get("effective_from"))
    min_days = int((mandate.get("levers") or {}).get("min_evidence_days") or 20)
    if age is not None and age < min_days:
        return {
            "slot": slot,
            "decision": "keep",
            "reason": f"版本仅运行 {age} 个交易日，未到 {min_days} 天的评估门槛",
        }

    incumbent = score(active, day)
    if not incumbent.get("ok"):
        return {"slot": slot, "decision": "keep", "reason": incumbent.get("reason") or "无法评分"}

    scored: list[dict[str, Any]] = []
    for candidate in _candidates(active, mandate):
        result = score(
            {**active, "spec": candidate["spec"], "name": candidate["name"]}, day
        )
        if not result.get("ok"):
            continue
        gate = _gate(result, incumbent)
        scored.append({**candidate, "score": result, "gate": gate})

    passed = [item for item in scored if item["gate"]["passed"]]
    summary = {
        "slot": slot,
        "day": day.isoformat(),
        "policy": active["id"],
        "incumbent": incumbent,
        "candidates": [
            {
                "note": item["note"],
                "kind": item["kind"],
                "worst_excess": item["score"]["worst_excess"],
                "trades": item["score"]["trades"],
                "passed": item["gate"]["passed"],
                "checks": item["gate"]["checks"],
            }
            for item in scored
        ],
    }
    if not passed:
        best = max(scored, key=lambda item: item["score"]["worst_excess"], default=None)
        reason = "没有候选在两个窗口同时跑赢现任 +2pp"
        if best:
            reason += f"（最好候选 {best['note']}：{best['score']['worst_excess']:+.2f}%）"
        if not dry_run:
            agents.log_adaptation(
                slot, day=day.isoformat(), trigger="weekly", decision="keep",
                reason=reason, from_policy=active["id"], metrics=summary,
            )
        return {**summary, "decision": "keep", "reason": reason}

    best = max(passed, key=lambda item: item["score"]["worst_excess"])
    decision = "rotate" if best["kind"] == "rotate" else "tune"
    rationale = (
        f"自动{('轮换' if decision == 'rotate' else '调参')}：{best['note']}；"
        f"两个窗口净超额 {best['score']['window_excess']} vs 现任 {incumbent['window_excess']}；"
        f"成交 {best['score']['trades']} 笔，回撤 {best['score']['max_drawdown']:.2f}%。"
    )
    if dry_run:
        return {**summary, "decision": decision, "would_promote": best["note"], "reason": rationale}
    new_policy = agents.promote(
        slot,
        spec=best["spec"],
        name=best["name"],
        strategy_id=best["strategy_id"],
        parent_id=active["id"],
        rationale=rationale,
        evidence=summary,
        day=day.isoformat(),
    )
    _retire_old_shadows(slot, day.isoformat())
    if best.get("proposal_id"):
        try:
            from app.evolution import proposals as evolution_proposals

            evolution_proposals.mark_promoted(
                int(best["proposal_id"]), new_policy["id"], day.isoformat()
            )
        except Exception:  # noqa: BLE001 - proposal bookkeeping must not block a fill
            pass
    agents.log_adaptation(
        slot, day=day.isoformat(), trigger="weekly", decision=decision,
        reason=rationale, from_policy=active["id"], to_policy=new_policy["id"],
        metrics=summary, gate={"checks": best["gate"]["checks"]},
    )
    return {**summary, "decision": decision, "to_policy": new_policy["id"], "reason": rationale}


# --------------------------------------------------------------------- shadows
def _latest_trial(policy_id: int) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT report FROM paper_trials WHERE policy_id = ? ORDER BY day DESC LIMIT 1",
            (policy_id,),
        ).fetchone()
    return json.loads(row[0]) if row else None


def _write_trial(policy_id: int, day: date, report: dict[str, Any]) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO paper_trials(policy_id, day, report, created_at) "
            "VALUES(?, ?, ?, ?)",
            (policy_id, day.isoformat(), json.dumps(report, ensure_ascii=False), now_iso()),
        )


def _future_day(day: date) -> Optional[date]:
    days = store.get_trade_days()
    try:
        index = days.index(day)
    except ValueError:
        return None
    return days[index + 1] if index + 1 < len(days) else None


def tick_shadows(day: date, risk=None) -> list[str]:
    """Advance every shadow policy by one close; failures are reported, not fatal."""
    errors: list[str] = []
    days = store.get_trade_days()
    future = _future_day(day)
    if future is None:
        return ["缺少下一交易日，影子账未推进"]
    if risk is None:
        risk = books.risk_snapshot(day)
    for slot in range(1, 6):
        for shadow in agents.shadows(slot):
            try:
                prev = _latest_trial(shadow["id"])
                report = books.simulate(prev, shadow, day, days, risk)
                report.update(day=day.isoformat(), next_day=future.isoformat(),
                              title=f'影子 v{shadow["version"]} · {shadow["name"]}')
                _write_trial(shadow["id"], day, report)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"影子 {slot}#v{shadow['version']}：{exc}")
    return errors


# ------------------------------------------------------------------ risk guard
def _book_series(slot: int, since: Optional[str]) -> list[tuple[str, float]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT day, report FROM paper_book_days WHERE slot = ? ORDER BY day",
            (slot,),
        ).fetchall()
    output = []
    for row in rows:
        if since and str(row["day"]) <= str(since)[:10]:
            continue
        output.append((str(row["day"]), float(json.loads(row["report"]).get("total") or 0)))
    return [(day, total) for day, total in output if total > 0]


def _drawdown(series: list[tuple[str, float]]) -> float:
    peak, worst = 0.0, 0.0
    for _, total in series:
        peak = max(peak, total)
        if peak:
            worst = min(worst, total / peak - 1)
    return round(worst * 100, 2)


def guard(slot: int, day: date) -> Optional[dict[str, Any]]:
    """De-risk only. Runs every close, independent of the weekly adapt cadence."""
    active = agents.active_policy(slot)
    if active is None:
        return None
    if float((active.get("spec") or {}).get("limit_pct", 95)) <= 30:
        return None  # already de-risked; don't spawn a version per close
    gap = _trading_day_gap(day, active.get("effective_from"))
    if gap is None or gap < 5:
        return None
    series = _book_series(slot, active.get("effective_from"))
    if len(series) < 3:
        return None
    drawdown = _drawdown(series)
    profile = active.get("profile") or {}
    budget = float(profile.get("risk_budget_pct") or 0.0)
    limit = -abs(budget) if budget else DRAWDOWN_TRIPWIRE.get(str(active["horizon"]), -15.0)
    benchmark_gap = None
    try:
        from app.services import benchmark as benchmark_service

        bench = benchmark_service.series(date.fromisoformat(series[0][0]), day)
        first = bench.get(date.fromisoformat(series[0][0]))
        last = bench.get(day)
        if first and last:
            book_return = series[-1][1] / series[0][1] - 1
            benchmark_gap = round((book_return - (last / first - 1)) * 100, 2)
    except Exception:  # noqa: BLE001 - missing index data only disables this trigger
        benchmark_gap = None
    triggered = drawdown <= limit or (
        benchmark_gap is not None and benchmark_gap <= BENCH_GAP_TRIPWIRE
    )
    if not triggered:
        return None
    spec = _spec_with(active["spec"], limit_pct=30.0)
    if drawdown <= limit:
        reason = f"回撤 {drawdown:.2f}% 触及 {limit:.0f}% 阈值，自动降仓到 30%"
    else:
        reason = (
            f"策略区间落后沪深300 {benchmark_gap:.2f}pp（阈值 {BENCH_GAP_TRIPWIRE:.0f}pp），"
            "自动降仓到 30%"
        )
    new_policy = agents.promote(
        slot, spec=spec, name=active["name"], strategy_id=active["strategy_id"],
        parent_id=active["id"], rationale=reason,
        evidence={"drawdown_pct": drawdown, "threshold": limit,
                  "benchmark_gap_pct": benchmark_gap, "series": series},
        day=day.isoformat(), keep_shadow=False,
    )
    agents.log_adaptation(
        slot, day=day.isoformat(), trigger="risk_tripwire", decision="derisk",
        reason=reason, from_policy=active["id"], to_policy=new_policy["id"],
        metrics={"drawdown_pct": drawdown, "threshold": limit,
                 "benchmark_gap_pct": benchmark_gap},
    )
    return {"slot": slot, "decision": "derisk", "reason": reason, "to_policy": new_policy["id"]}


# --------------------------------------------------------------------- reverts
def revert_check(slot: int, day: date) -> Optional[dict[str, Any]]:
    active = agents.active_policy(slot)
    shadows = agents.replaced_shadows(slot)  # the permanent twin is not a revert target
    if active is None or not shadows:
        return None
    gap = _trading_day_gap(day, active.get("effective_from"))
    if gap is None or gap < REVERT_MIN_DAYS:
        return None
    shadow = shadows[0]
    since = active.get("effective_from")
    active_series = dict(_book_series(slot, since))
    with connection() as conn:
        rows = conn.execute(
            "SELECT day, report FROM paper_trials WHERE policy_id = ? AND day >= ? ORDER BY day",
            (shadow["id"], str(since)[:10] if since else ""),
        ).fetchall()
    shadow_series = {
        str(row["day"]): float(json.loads(row["report"]).get("total") or 0) for row in rows
    }
    common = sorted(set(active_series) & set(shadow_series))
    if len(common) < REVERT_MIN_DAYS:
        return None
    active_return = active_series[common[-1]] / active_series[common[0]] - 1
    shadow_return = shadow_series[common[-1]] / shadow_series[common[0]] - 1
    delta = (shadow_return - active_return) * 100
    if delta < REVERT_MARGIN_PCT:
        return None
    reason = (
        f"新版本 {len(common)} 个交易日落后影子 v{shadow['version']} "
        f"{delta:.2f}pp，自动回滚"
    )
    new_policy = agents.revert(
        slot, shadow, day=day.isoformat(), reason=reason,
        evidence={"active_return": round(active_return * 100, 4),
                  "shadow_return": round(shadow_return * 100, 4), "days": len(common)},
    )
    try:
        from app.evolution import proposals as evolution_proposals

        evolution_proposals.mark_rolled_back_for_policy(active["id"], reason)
    except Exception:  # noqa: BLE001
        pass
    agents.log_adaptation(
        slot, day=day.isoformat(), trigger="shadow_lag", decision="revert",
        reason=reason, from_policy=active["id"], to_policy=new_policy["id"],
        metrics={"delta_pct": round(delta, 4), "days": len(common)},
    )
    return {"slot": slot, "decision": "revert", "reason": reason, "to_policy": new_policy["id"]}


# ------------------------------------------------------------- execution fixes
def cash_shortage_days(slot: int, day: date, lookback_days: int = 90) -> set[str]:
    """Trading days with a rejected buy because the order did not fit the cash."""
    since = (day - timedelta(days=lookback_days)).isoformat()
    with connection() as conn:
        rows = conn.execute(
            "SELECT day, report FROM paper_book_days WHERE slot = ? AND day >= ? AND day < ? "
            "ORDER BY day",
            (slot, since, day.isoformat()),
        ).fetchall()
    days: set[str] = set()
    for row in rows:
        fills = json.loads(row["report"]).get("fills") or []
        if any(str(fill.get("status")) == "可用现金不足" for fill in fills):
            days.add(str(row["day"]))
    return days


def cash_shortage_fix(slot: int, day: date) -> Optional[dict[str, Any]]:
    """Auto-tighten the cash buffer when buys keep failing for lack of cash.

    This is an execution-rule fix, not an alpha claim, so it does not wait for the
    weekly gate: after three distinct days the position cap drops 5pp (never below
    80%) and the change is logged like any other adaptation.
    """
    active = agents.active_policy(slot)
    if active is None:
        return None
    current = float((active.get("spec") or {}).get("limit_pct", 95))
    if current <= 80:
        return None
    days = cash_shortage_days(slot, day)
    if len(days) < 3:
        return None
    spec = _spec_with(active["spec"], limit_pct=max(80.0, current - 5.0))
    reason = (
        f"近 90 天有 {len(days)} 个交易日因现金不足未成交，"
        f"自动把仓位上限从 {current:.0f}% 降到 {spec['limit_pct']:.0f}%"
    )
    new_policy = agents.promote(
        slot, spec=spec, name=active["name"], strategy_id=active["strategy_id"],
        parent_id=active["id"], rationale=reason,
        evidence={"cash_shortage_days": sorted(days)},
        day=day.isoformat(), keep_shadow=False,
    )
    agents.log_adaptation(
        slot, day=day.isoformat(), trigger="cash_shortage", decision="tune",
        reason=reason, from_policy=active["id"], to_policy=new_policy["id"],
        metrics={"days": len(days), "from": current, "to": spec["limit_pct"]},
    )
    return {"slot": slot, "decision": "tune", "reason": reason,
            "to_policy": new_policy["id"]}


def daily(day: date, risk=None) -> list[str]:
    """Per-close duties: advance shadows, trip risk guards, fix execution, revert."""
    errors = tick_shadows(day, risk)
    for slot in range(1, 6):
        try:
            guard(slot, day)
            cash_shortage_fix(slot, day)
            revert_check(slot, day)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"风控/执行/回滚 {slot}：{exc}")
    try:
        from app.evolution import proposals as evolution_proposals

        evolution_proposals.sync_status()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"进化状态同步：{exc}")
    return errors


def run_all(day: Optional[date] = None, *, dry_run: bool = False) -> dict[str, Any]:
    day = day or store.latest_trade_date()
    if day is None:
        raise service.PaperError("面板里还没有交易日")
    agents.ensure_policies(day)
    if not dry_run:
        try:
            from app.evolution import observe, proposals

            observe.sync()
            proposals.propose(day)
        except Exception:  # noqa: BLE001 - evolution is derived, never the critical path
            pass
    results = [adapt_slot(slot, day, dry_run=dry_run) for slot in range(1, 6)]
    return {"day": day.isoformat(), "dry_run": dry_run, "results": results}
