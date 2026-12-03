"""Each paper book is an autonomous, self-adapting trading agent.

The **mandate** is fixed: one horizon (short / mid / long) and hard risk limits.
What may change is the **policy**: the screener conditions, how many names, how
much cash to keep. Every change becomes a numbered version, and the version it
replaced keeps running as a *shadow* book — so the only claim that matters,
"adaptation beat standing still", is measured instead of asserted.

Slots 1, 3 and 5 are pinned to short, mid and long horizons respectively.
"""

from __future__ import annotations

import json
from datetime import date
from math import isfinite
from typing import Any, Optional

from app.data import store
from app.db import connection, now_iso
from app.paper import service
from app.paper.reset_auto import SLOTS
from app.strategy import stability
from app.strategy import store as strategy_store
from app.strategy.horizon import params_for

SLOT_HORIZONS: dict[int, str] = dict(zip(SLOTS, ("short", "mid", "long")))
HORIZON_LABELS = {"short": "短线", "mid": "中线", "long": "长线"}
CASH_FLOOR_PCT = 5.0
DEFAULT_LIMIT_PCT = 95.0
TWIN_KIND = "static_twin"  # permanent frozen control, never replaced

# 各周期保留原有风险约束和持仓宽度。
PROFILES: dict[int, dict[str, Any]] = {
    1: {
        "style": "突破动量",
        "thesis": "放量突破后 3 日内仍有惯性，集中持有少数强势股",
        "invalidation": "连续 3 日涨停家数低于 40，或突破次日跌回区间",
        "evaluation_focus": "hit_rate",
        "risk_budget_pct": 12.0,
        "max_weight_pct": 30.0,
        "rebalance_offset": 0,
        "top_n": 3,
        "limit_pct": 95.0,
        # 短线不设个股退出：3 日调仓本身就是退出（相位中位 Δ≈0，58% 改善≈随机）
        "stop_loss_pct": 0.0,
        "take_profit_pct": 0.0,
        "trailing_stop_pct": 0.0,
        "max_holding_days": 0,
        "sector_cap_pct": 40.0,
        "min_amount": 100_000_000.0,
    },
    3: {
        "style": "趋势资金",
        "thesis": "资金流入与趋势延续，跟随而不是预测",
        "invalidation": "资金流因子 IC 连续两周为负",
        "evaluation_focus": "excess",
        "risk_budget_pct": 15.0,
        "max_weight_pct": 20.0,
        "rebalance_offset": 0,
        "top_n": 8,
        "limit_pct": 90.0,
        # 中线唯一有证据的一档：10% 止损（相位中位 +4.11pp、78% 样本改善，候选）
        "stop_loss_pct": 10.0,
        "take_profit_pct": 0.0,
        "trailing_stop_pct": 0.0,
        "max_holding_days": 0,
        "sector_cap_pct": 35.0,
        "min_amount": 50_000_000.0,
    },
    5: {
        "style": "质量低估",
        "thesis": "质量与破净修复的均值回归，低换手长期持有",
        "invalidation": "破净组合两年超额转负",
        "evaluation_focus": "cagr",
        "risk_budget_pct": 18.0,
        "max_weight_pct": 12.0,
        "rebalance_offset": 0,
        "top_n": 10,
        "limit_pct": 95.0,
        # 长线收益效应≈0，固定止损与止盈都关；移动止损 15% 只作为降回撤的工具
        "stop_loss_pct": 0.0,
        "take_profit_pct": 0.0,
        "trailing_stop_pct": 15.0,
        "max_holding_days": 0,
        "sector_cap_pct": 30.0,
        "min_amount": 20_000_000.0,
    },
}

# 2026-12-03 之前种子写入的退出参数；只用来识别「还没被手工改过」的行（1/3/5 三本账）。
LEGACY_EXITS = {
    1: (8.0, 15.0, 6),
    3: (10.0, 20.0, 25),
    5: (15.0, 0.0, 90),
}

FOCUS_LABELS = {
    "hit_rate": "命中率",
    "cost": "成本",
    "excess": "超额",
    "drawdown": "回撤",
    "cagr": "长期年化",
}


def _twin_name(name: str) -> str:
    return f"{name}（静态对照）"


# ------------------------------------------------------------------ mandates
def _mandate(row: Any) -> dict[str, Any]:
    return {
        "slot": int(row["slot"]),
        "horizon": str(row["horizon"]),
        "label": HORIZON_LABELS.get(str(row["horizon"]), str(row["horizon"])),
        "benchmark": row["benchmark"] or "000300.SH",
        "max_positions": int(row["max_positions"]),
        "cash_floor_pct": float(row["cash_floor_pct"] or 0.0),
        "levers": json.loads(row["levers_json"]) if row["levers_json"] else {},
        "created_at": row["created_at"],
    }


def ensure_mandates() -> dict[int, dict[str, Any]]:
    """Create the active charters once; never rewrite them afterwards."""
    with connection() as conn:
        rows = {int(row["slot"]): _mandate(row) for row in conn.execute("SELECT * FROM paper_mandates")}
        for slot, horizon in SLOT_HORIZONS.items():
            if slot in rows:
                continue
            params = params_for(horizon)
            top_n = int(params["top_n"])
            levers = {
                "top_n": [max(3, top_n - 2), min(12, top_n + 2)],
                "limit_pct": [80.0, DEFAULT_LIMIT_PCT],
                # A live policy needs a few rebalances before its shadow can say
                # anything: 3-day books get there in ~2 weeks, 20-day books don't.
                "min_evidence_days": {"short": 10, "mid": 20, "long": 40}[horizon],
                "max_changes": {  # per horizon, inside one evaluation window
                    "short": 1,
                    "mid": 1,
                    "long": 1,
                },
            }
            conn.execute(
                "INSERT INTO paper_mandates(slot, horizon, benchmark, max_positions, "
                "cash_floor_pct, levers_json, created_at) VALUES(?, ?, '000300.SH', ?, ?, ?, ?)",
                (slot, horizon, top_n, CASH_FLOOR_PCT,
                 json.dumps(levers, ensure_ascii=False), now_iso()),
            )
            rows[slot] = {
                "slot": slot, "horizon": horizon,
                "label": HORIZON_LABELS[horizon], "benchmark": "000300.SH",
                "max_positions": top_n, "cash_floor_pct": CASH_FLOOR_PCT,
                "levers": levers, "created_at": now_iso(),
            }
    return {slot: rows[slot] for slot in SLOTS}


# ------------------------------------------------------------------- profiles
def _profile(row: Any) -> dict[str, Any]:
    focus = str(row["evaluation_focus"])
    return {
        "slot": int(row["slot"]),
        "style": row["style"],
        "thesis": row["thesis"],
        "invalidation": row["invalidation"],
        "evaluation_focus": focus,
        "focus_label": FOCUS_LABELS.get(focus, focus),
        "risk_budget_pct": float(row["risk_budget_pct"]),
        "max_weight_pct": float(row["max_weight_pct"]),
        "rebalance_offset": int(row["rebalance_offset"]),
        "top_n": int(row["top_n"]),
        "limit_pct": float(row["limit_pct"]),
        "stop_loss_pct": float(row["stop_loss_pct"] or 0.0),
        "take_profit_pct": float(row["take_profit_pct"] or 0.0),
        "trailing_stop_pct": float(row["trailing_stop_pct"] or 0.0)
        if "trailing_stop_pct" in row.keys() else 0.0,
        "max_holding_days": int(row["max_holding_days"] or 0),
        "sector_cap_pct": float(row["sector_cap_pct"] or 0.0),
        "min_amount": float(row["min_amount"] or 0.0),
        "created_at": row["created_at"],
    }


def ensure_profiles() -> dict[int, dict[str, Any]]:
    """Seed each agent's personality once; existing rows are never overwritten."""
    with connection() as conn:
        # Old databases predate the exit/constraint fields; add them in place.
        columns = {row[1] for row in conn.execute("PRAGMA table_info(paper_profiles)")}
        for name, kind in (
            ("stop_loss_pct", "REAL NOT NULL DEFAULT 0"),
            ("take_profit_pct", "REAL NOT NULL DEFAULT 0"),
            ("trailing_stop_pct", "REAL NOT NULL DEFAULT 0"),
            ("max_holding_days", "INTEGER NOT NULL DEFAULT 0"),
            ("sector_cap_pct", "REAL NOT NULL DEFAULT 0"),
            ("min_amount", "REAL NOT NULL DEFAULT 0"),
        ):
            if name not in columns:
                conn.execute(f"ALTER TABLE paper_profiles ADD COLUMN {name} {kind}")
        # 2026-12-03 的退出规则结论：止盈一律关，短线不设退出，中线只留 10% 止损，
        # 长线改用 15% 移动止损。只迁移「仍是旧默认值」的行；手工改过的不动。
        for slot, legacy in LEGACY_EXITS.items():
            data = PROFILES[slot]
            conn.execute(
                "UPDATE paper_profiles SET stop_loss_pct=?, take_profit_pct=?, "
                "trailing_stop_pct=?, max_holding_days=? "
                "WHERE slot=? AND stop_loss_pct=? AND take_profit_pct=? "
                "AND max_holding_days=? AND trailing_stop_pct=0",
                (data["stop_loss_pct"], data["take_profit_pct"], data["trailing_stop_pct"],
                 data["max_holding_days"], slot, legacy[0], legacy[1], legacy[2]),
            )
        # Profiles seeded before this migration carry zeros for the new fields;
        # fill them from the defaults only when every new field is still zero.
        for slot in SLOTS:
            data = PROFILES[slot]
            conn.execute(
                "UPDATE paper_profiles SET stop_loss_pct=?, take_profit_pct=?, "
                "max_holding_days=?, sector_cap_pct=?, min_amount=? "
                "WHERE slot=? AND stop_loss_pct=0 AND take_profit_pct=0 "
                "AND max_holding_days=0 AND sector_cap_pct=0 AND min_amount=0",
                (data["stop_loss_pct"], data["take_profit_pct"], data["max_holding_days"],
                 data["sector_cap_pct"], data["min_amount"], slot),
            )
        rows = {
            int(row["slot"]): _profile(row)
            for row in conn.execute("SELECT * FROM paper_profiles")
        }
        for slot in SLOTS:
            data = PROFILES[slot]
            if slot in rows:
                continue
            conn.execute(
                "INSERT INTO paper_profiles(slot, style, thesis, invalidation, "
                "evaluation_focus, risk_budget_pct, max_weight_pct, rebalance_offset, "
                "top_n, limit_pct, stop_loss_pct, take_profit_pct, trailing_stop_pct, "
                "max_holding_days, sector_cap_pct, min_amount, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (slot, data["style"], data["thesis"], data["invalidation"],
                 data["evaluation_focus"], data["risk_budget_pct"], data["max_weight_pct"],
                 data["rebalance_offset"], data["top_n"], data["limit_pct"],
                 data["stop_loss_pct"], data["take_profit_pct"], data["trailing_stop_pct"],
                 data["max_holding_days"], data["sector_cap_pct"], data["min_amount"],
                 now_iso()),
            )
            rows[slot] = {
                **data,
                "slot": slot,
                "focus_label": FOCUS_LABELS.get(data["evaluation_focus"],
                                                data["evaluation_focus"]),
                "created_at": now_iso(),
            }
    return {slot: rows[slot] for slot in SLOTS}


def profile(slot: int) -> dict[str, Any]:
    return ensure_profiles().get(slot, {})


# ------------------------------------------------------------------- policies
def _policy(
    row: Any,
    horizon: str,
    profile: Optional[dict[str, Any]] = None,
    cash_floor_pct: float = 0.0,
) -> dict[str, Any]:
    evidence = json.loads(row["evidence_json"]) if row["evidence_json"] else {}
    return {
        "id": int(row["id"]),
        "slot": int(row["slot"]),
        "version": int(row["version"]),
        "parent_id": row["parent_id"],
        "strategy_id": row["strategy_id"],
        "name": row["name"],
        "status": row["status"],
        "kind": evidence.get("kind") or "policy",
        "spec": json.loads(row["spec_json"]),
        "rationale": row["rationale"] or "",
        "evidence": evidence,
        "effective_from": row["effective_from"],
        "retired_at": row["retired_at"],
        "retire_reason": row["retire_reason"],
        "horizon": horizon,
        "label": HORIZON_LABELS.get(horizon, horizon),
        "profile": profile or {},
        "cash_floor_pct": float(cash_floor_pct or 0.0),
        "created_at": row["created_at"],
    }


def _policy_rows(where: str, params: list[Any]) -> list[dict[str, Any]]:
    mandates = ensure_mandates()
    profiles = ensure_profiles()
    with connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM paper_policies WHERE {where} ORDER BY slot, version DESC", params
        ).fetchall()
    output = []
    for row in rows:
        slot = int(row["slot"])
        mandate = mandates[slot]
        output.append(
            _policy(row, mandate["horizon"], profiles.get(slot), mandate["cash_floor_pct"])
        )
    return output


def policies(slot: int) -> list[dict[str, Any]]:
    return _policy_rows("slot = ?", [slot])


def policy_by_id(policy_id: int) -> Optional[dict[str, Any]]:
    rows = _policy_rows("id = ?", [policy_id])
    return rows[0] if rows else None


def active_policy(slot: int) -> Optional[dict[str, Any]]:
    rows = _policy_rows("slot = ? AND status = 'active'", [slot])
    return rows[0] if rows else None


def shadows(slot: int) -> list[dict[str, Any]]:
    return _policy_rows("slot = ? AND status = 'shadow'", [slot])


def replaced_shadows(slot: int) -> list[dict[str, Any]]:
    """Shadow versions created by an adaptation (i.e. everything but the twin)."""
    return [item for item in shadows(slot) if item["kind"] != TWIN_KIND]


def twin(slot: int) -> Optional[dict[str, Any]]:
    """The permanent frozen control created alongside version 1."""
    return next((item for item in shadows(slot) if item["kind"] == TWIN_KIND), None)


def _rank(strategy: dict[str, Any]) -> tuple[int, str]:
    order = {"champion": 0, "watch": 1, "candidate": 2}
    return order.get(str(strategy["status"]), 9), str(strategy["name"])


def _pick_strategy(horizon: str, library, cohort) -> Optional[dict[str, Any]]:
    library = [
        item
        for item in library
        if item["horizon"] == horizon and item["status"] in {"champion", "watch", "candidate"}
    ]
    def key(item):
        grade = stability.grade(item, cohort)
        median = (grade or {}).get("median_return_pct")
        if not isinstance(median, (int, float)) or not isfinite(median):
            median = None
        # Prefer valid comparable grades. Fall back to status/name, not a
        # retired or paused strategy, when there are no current grades.
        return (median is None, -(median or 0), *_rank(item), item["id"])
    return min(library, key=key, default=None)


def spec_from_strategy(
    strategy: dict[str, Any], profile: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    """A policy spec that keeps the agent's breadth and position cap.

    Rotating to another strategy changes *what* is selected, not *how wide* the
    agent is allowed to be — those are profile settings, not alpha.
    """
    params = params_for(str(strategy["horizon"]), strategy.get("params"))
    top_n = int((profile or {}).get("top_n") or params["top_n"])
    limit_pct = float((profile or {}).get("limit_pct") or DEFAULT_LIMIT_PCT)
    return {
        "query": strategy["query"],
        "params": {"rebalance": int(params["rebalance"]), "top_n": top_n},
        "limit_pct": limit_pct,
    }


def _insert_policy(
    conn,
    *,
    slot: int,
    spec: dict[str, Any],
    name: str,
    strategy_id: Optional[str],
    parent_id: Optional[int],
    rationale: str,
    evidence: Optional[dict[str, Any]],
    effective_from: str,
    status: str = "active",
) -> int:
    version = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 FROM paper_policies WHERE slot = ?", (slot,)
    ).fetchone()[0]
    cursor = conn.execute(
        "INSERT INTO paper_policies(slot, version, parent_id, strategy_id, name, status, "
        "spec_json, rationale, evidence_json, effective_from, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (slot, version, parent_id, strategy_id, name, status,
         json.dumps(spec, ensure_ascii=False), rationale,
         json.dumps(evidence or {}, ensure_ascii=False), effective_from, now_iso()),
    )
    return int(cursor.lastrowid)


def _insert_twin(conn, slot: int, base: dict[str, Any]) -> int:
    """Freeze ``base`` as the permanent control; it never gets promoted or retired."""
    return _insert_policy(
        conn,
        slot=slot,
        spec=base["spec"],
        name=_twin_name(str(base["name"])),
        strategy_id=base["strategy_id"],
        parent_id=base["id"],
        rationale=(
            f"永久静态对照：冻结建账版本 v{base['version']}，只记账不参与自适应。"
            "它回答的是“不改策略会怎样”。"
        ),
        evidence={"kind": TWIN_KIND, "base_version": base["version"]},
        effective_from=str(base.get("effective_from") or ""),
        status="shadow",
    )


def ensure_twins() -> int:
    """Backfill the permanent control for slots seeded before it existed."""
    created = 0
    for slot in SLOTS:
        rows = policies(slot)
        if not rows or any(item["kind"] == TWIN_KIND for item in rows):
            continue
        base = min(rows, key=lambda item: item["version"])
        with connection() as conn:
            _insert_twin(conn, slot, base)
        created += 1
    return created


def _point_book_at_policy(conn, slot: int, policy_id: int) -> None:
    """Keep the legacy ``paper_books`` row in sync (it still holds last_error)."""
    row = conn.execute(
        "SELECT strategy_id FROM paper_policies WHERE id = ?", (policy_id,)
    ).fetchone()
    conn.execute(
        "UPDATE paper_books SET policy_id = ?, strategy_id = ? WHERE slot = ?",
        (policy_id, row[0] if row else None, slot),
    )


def ensure_policies(day: Optional[date] = None) -> dict[int, dict[str, Any]]:
    """Seed version 1 for every slot that has no active policy yet."""
    day = day or store.latest_trade_date() or service.market_now().date()
    mandates = ensure_mandates()
    active = {policy["slot"]: policy for slot in mandates if (policy := active_policy(slot))}
    profiles = ensure_profiles()
    library = strategy_store.list_strategies() if len(active) < len(mandates) else []
    cohort = stability.latest(through=day) if library else {}
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for slot, mandate in mandates.items():
            if slot in active or conn.execute(
                "SELECT 1 FROM paper_policies WHERE slot=? AND status='active'", (slot,)
            ).fetchone():
                continue
            strategy = _pick_strategy(mandate["horizon"], library, cohort)
            if strategy is None:
                continue
            agent_profile = profiles.get(slot)
            spec = spec_from_strategy(strategy, agent_profile)
            policy_id = _insert_policy(
                conn,
                slot=slot,
                spec=spec,
                name=str(strategy["name"]),
                strategy_id=str(strategy["id"]),
                parent_id=None,
                rationale=(
                    f"建账种子：策略库 {strategy['status']} · {mandate['label']}"
                    f" · {agent_profile['style'] if agent_profile else ''}"
                ),
                evidence={"library_grade": stability.grade(strategy, cohort)},
                effective_from=str(day),
            )
            conn.execute("DELETE FROM paper_books WHERE slot = ?", (slot,))
            conn.execute(
                "INSERT INTO paper_books(slot, strategy_id, policy_id) VALUES(?, ?, ?)",
                (slot, strategy["id"], policy_id),
            )
            _insert_twin(
                conn,
                slot,
                {
                    "id": policy_id,
                    "version": 1,
                    "name": strategy["name"],
                    "strategy_id": strategy["id"],
                    "spec": spec,
                    "effective_from": str(day),
                },
            )
    # Refresh after the write transaction closes: opening another connection while
    # holding SQLite's write lock would fail.
    for slot in mandates:
        if slot not in active:
            policy = active_policy(slot)
            if policy:
                active[slot] = policy
    ensure_twins()
    return active


def _sql(query: str, params: Optional[list[Any]] = None):
    with connection() as conn:
        return conn.execute(query, params or []).fetchall()


# ------------------------------------------------------------------ lifecycle
def promote(
    slot: int,
    *,
    spec: dict[str, Any],
    name: str,
    strategy_id: Optional[str],
    parent_id: Optional[int],
    rationale: str,
    evidence: dict[str, Any],
    day: str,
    keep_shadow: bool = True,
) -> dict[str, Any]:
    """Make ``spec`` the active policy; the old one becomes a shadow (or retires)."""
    old = active_policy(slot)
    if old is None:
        raise service.PaperError(f"模拟盘 {slot} 还没有在建的策略")
    with connection() as conn:
        if keep_shadow:
            conn.execute(
                "UPDATE paper_policies SET status = 'shadow' WHERE id = ? AND status = 'active'",
                (old["id"],),
            )
        else:
            conn.execute(
                "UPDATE paper_policies SET status = 'retired', retired_at = ?, "
                "retire_reason = ? WHERE id = ?",
                (day, "被新版本替换", old["id"]),
            )
        policy_id = _insert_policy(
            conn,
            slot=slot,
            spec=spec,
            name=name,
            strategy_id=strategy_id if strategy_id is not None else old["strategy_id"],
            parent_id=parent_id if parent_id is not None else old["id"],
            rationale=rationale,
            evidence=evidence,
            effective_from=str(day),
        )
        _point_book_at_policy(conn, slot, policy_id)
    return policy_by_id(policy_id)


def revert(slot: int, shadow: dict[str, Any], *, day: str, reason: str,
           evidence: dict[str, Any]) -> dict[str, Any]:
    """Bring a shadow policy back as a new active version."""
    old = active_policy(slot)
    with connection() as conn:
        for policy in (old, shadow):
            if policy:
                conn.execute(
                    "UPDATE paper_policies SET status = 'retired', retired_at = ?, "
                    "retire_reason = ? WHERE id = ? AND status IN ('active', 'shadow')",
                    (day, reason, policy["id"]),
                )
        policy_id = _insert_policy(
            conn,
            slot=slot,
            spec=shadow["spec"],
            name=shadow["name"],
            strategy_id=shadow["strategy_id"],
            parent_id=shadow["id"],
            rationale=f"回滚到 v{shadow['version']}：{reason}",
            evidence=evidence,
            effective_from=str(day),
        )
        _point_book_at_policy(conn, slot, policy_id)
    return policy_by_id(policy_id)


def retire_shadow(policy: dict[str, Any], *, day: str, reason: str) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE paper_policies SET status = 'retired', retired_at = ?, retire_reason = ? "
            "WHERE id = ? AND status = 'shadow'",
            (day, reason, policy["id"]),
        )


def log_adaptation(
    slot: int,
    *,
    day: str,
    trigger: str,
    decision: str,
    reason: str,
    from_policy: Optional[int],
    to_policy: Optional[int] = None,
    metrics: Optional[dict[str, Any]] = None,
    gate: Optional[dict[str, Any]] = None,
) -> int:
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO paper_adaptations(slot, day, trigger, from_policy, to_policy, "
            "decision, reason, metrics_json, gate_json, decided_by, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 'auto', ?)",
            (slot, day, trigger, from_policy, to_policy, decision, reason,
             json.dumps(metrics or {}, ensure_ascii=False),
             json.dumps(gate or {}, ensure_ascii=False), now_iso()),
        )
        return int(cursor.lastrowid)


def journal(slot: int, limit: int = 20) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM paper_adaptations WHERE slot = ? ORDER BY id DESC LIMIT ?",
            (slot, limit),
        ).fetchall()
    return [
        {
            "id": row["id"], "slot": row["slot"], "day": row["day"],
            "trigger": row["trigger"], "decision": row["decision"],
            "reason": row["reason"], "from_policy": row["from_policy"],
            "to_policy": row["to_policy"], "decided_by": row["decided_by"],
            "metrics": json.loads(row["metrics_json"]) if row["metrics_json"] else {},
            "gate": json.loads(row["gate_json"]) if row["gate_json"] else {},
            "created_at": row["created_at"],
        }
        for row in rows
    ]
