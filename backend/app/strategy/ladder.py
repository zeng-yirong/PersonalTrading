"""策略升降级的唯一决策者：按"最近一期全量批次"给每条策略一个裁决。

规则（`ladder-v1`，写死在常量里，改动必须单独提交并写明原因）：

* **候选 → 观察**：过门槛且中位超额 >10%。单期即可——候选没有历史，等两期等于
  让它白白空转两周；
* **观察 → 正式**：观察满 4 周 + 过门槛 + 组内排名进入名额。名额满时只有领先现任
  最弱正式 ≥2pp 的挑战者才能顶替（否则"略好就换人"，换手全是噪声）；
* **观察 → 候选 / 正式 → 观察**：门槛**连续两期**不过才降。降级要更保守——单期失手
  就降会让状态每周来回跳；
* **正式 → 观察** 另有一条：连续两期排名掉出 `名额×2`。

三项刻意的设计：

1. **缺数据不等于通过**：没有本期成绩记 `no_score`，成绩过期记 `stale`，都不改状态；
2. **幂等**：每周每策略只写一行 `strategy_decisions`（`UNIQUE(strategy_id, batch_end)`），
   重复运行直接跳过，不会把同一批数据判两次；
3. **单一写入方**：`stability.rebuild()` 只算成绩，改状态只在这里发生（手动回测的
   即时晋升是唯一例外，走 `lifecycle.watch_if_excess`）。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from app.db import connection, now_iso
from app.strategy import lifecycle, stability, store

RULE_VERSION = "ladder-v1"

# 每组最多几个"正式"。名额不是展示需要，而是挑战者机制的前提。
SLOTS = {"short": 6, "mid": 6, "long": 4}
# 候选→观察 每周每周期最多转多少条（按组内中位收益排序取前 N）。2026-12-18 新增；# 之前没有这个上限（过门槛+超额>10% 一次全升）。名额按月滚动，不累计。
WATCH_SLOTS = {"short": 30, "mid": 40, "long": 30}
DEMOTE_STREAK = 2            # 连续几期不过门槛才降级
CHALLENGER_MARGIN_PP = 2.0   # 挑战者要比现任最弱正式高多少才顶替
RANK_KEEP_MULT = 2           # 正式排名掉出 名额×2 连续两期 → 降级
MAX_STALE_WEEKS = 2          # 成绩比这更旧就不参与判定
ACTOR = "auto:ladder"

ACTION_LABELS = {
    "gate_pass_slot_free": "过门槛且组内有名额 → 升正式",
    "challenger_beats_incumbent": "挑战者领先现任最弱正式 ≥2pp → 顶替",
    "candidate_qualified": "候选过门槛且超额 >0 → 进观察",
    "watch_slots_full": "过门槛但本周观察名额已满，下周再看",
    "gate_fail_streak": "门槛连续两期不过 → 降一级",
    "rank_streak": "排名连续两期掉出名额×2 → 降一级",
    "slots_full": "过门槛但名额已满，且未领先现任 → 继续观察",
    "watch_too_short": "观察期未满 4 周",
    "gate_pass_rank_outside": "过门槛但组内排名在名额之外",
    "gate_fail_first": "本期不过门槛，累计到两期才降级",
    "champion_rank_ok": "正式在名额内，维持",
    "no_score": "本期批次没有该策略的成绩",
    "no_prior": "缺上一期批次，无法判断连续两期",
    "stale": "成绩过期，本轮不判定",
    "already_decided": "本批次已判定过，跳过",
    "state_conflict": "状态在判定后被改动，本批次跳过",
}


def _parse_day(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _cohorts() -> tuple[dict[str, Any], dict[str, Any], Optional[date]]:
    """最近一期与上一期的稳定性批次。"""
    current = stability.latest()
    if not current:
        return {}, {}, None
    ends = [d for d in (_parse_day(item.get("end")) for item in current.values()) if d]
    end = max(ends) if ends else None
    previous = stability.latest(through=end - timedelta(days=1)) if end else {}
    return current, previous, end


def _rank(rows: list[dict[str, Any]]) -> None:
    """组内按中位收益排名（同分看中位超额，再按 id）。"""
    rows.sort(key=lambda row: (
        -(row["median"] if isinstance(row["median"], (int, float)) else -10**9),
        -(row["excess"] if isinstance(row["excess"], (int, float)) else -10**9),
        row["id"],
    ))
    for index, row in enumerate(rows, 1):
        row["rank"] = index


def plan(today: Optional[date] = None) -> dict[str, Any]:
    """算出本周的裁决，不写库。返回 ``{batch_end, decisions, rows}``。"""
    today = today or datetime.now(timezone.utc).date()
    current, previous, end = _cohorts()
    if not end:
        return {"batch_end": None, "decisions": [], "rows": [],
                "reason": "没有稳定性批次，先跑全量回测", "stale": False}

    stale = (today - end).days > MAX_STALE_WEEKS * 7
    with connection() as conn:
        done = {row[0] for row in conn.execute(
            "SELECT strategy_id FROM strategy_decisions WHERE batch_end = ?",
            (end.isoformat(),))}

    groups: dict[str, list[dict[str, Any]]] = {"short": [], "mid": [], "long": []}
    for strategy in store.list_strategies():
        if strategy["status"] not in ("candidate", "watch", "champion"):
            continue
        grade = stability.grade(strategy, current)
        if grade is None:
            continue
        prior = stability.grade(strategy, previous) if previous else None
        horizon = strategy["horizon"] if strategy["horizon"] in groups else "long"
        groups[horizon].append(dict(
            id=strategy["id"], name=strategy["name"], horizon=horizon,
            status=strategy["status"], watch_since=strategy.get("watch_since"),
            gate=grade.get("default_gate_passed"),
            prior_gate=(prior or {}).get("default_gate_passed"),
            median=grade.get("median_return_pct"),
            prior_median=(prior or {}).get("median_return_pct"),
            excess=grade.get("median_excess_cagr_pct"),
            prior_excess=(prior or {}).get("median_excess_cagr_pct"),
            moved=None,
        ))

    prior_rank: dict[str, int] = {}
    for rows in groups.values():
        _rank(rows)
        have_prior = [row for row in rows if isinstance(row["prior_median"], (int, float))]
        have_prior.sort(key=lambda row: (-row["prior_median"],
                                         -(row["prior_excess"] or -10**9), row["id"]))
        for index, row in enumerate(have_prior, 1):
            prior_rank[row["id"]] = index

    if stale:
        for rows in groups.values():
            for row in rows:
                row["moved"] = ("skip", None, "stale")
        return _finish(groups, end, stale=True, done=done)

    for horizon, rows in groups.items():
        slots = SLOTS.get(horizon, 4)

        # 1) 先腾名额：正式连续两期不过门槛，或排名连续两期掉出名额外
        champions = [row for row in rows if row["status"] == "champion"]
        for row in champions:
            if row["id"] in done:
                continue
            streak = row["gate"] is False and row["prior_gate"] is False
            prev_rank = prior_rank.get(row["id"])
            drop_rank = (prev_rank is not None and row["rank"] > slots * RANK_KEEP_MULT
                         and prev_rank > slots * RANK_KEEP_MULT)
            if streak:
                row["moved"] = ("demote", "watch", "gate_fail_streak")
            elif drop_rank:
                row["moved"] = ("demote", "watch", "rank_streak")
            else:
                row["moved"] = ("hold", None, "champion_rank_ok")
        seated = [row for row in champions if (row["moved"] or ("",))[0] != "demote"]

        # 2) 观察：满 4 周且过门槛 → 名额内升；名额满则只有挑战者能顶替
        for row in (item for item in rows if item["status"] == "watch"):
            if row["id"] in done or row["moved"]:
                continue
            if row["gate"] is not True:
                row["moved"] = (("demote", "candidate", "gate_fail_streak")
                                if row["prior_gate"] is False
                                else ("hold", None, "gate_fail_first"))
                continue
            weeks = lifecycle.watch_weeks({"watch_since": row["watch_since"]})
            if (weeks or 0) * 7 < lifecycle.MIN_WATCH_DAYS:
                row["moved"] = ("hold", None, "watch_too_short")
                continue
            weakest = max(seated, key=lambda item: item["rank"], default=None)
            if len(seated) < slots:
                row["moved"] = ("promote", "champion", "gate_pass_slot_free")
                seated.append(row)
            elif (weakest is not None and isinstance(row["excess"], (int, float))
                    and isinstance(weakest["excess"], (int, float))
                    and row["excess"] >= weakest["excess"] + CHALLENGER_MARGIN_PP):
                row["moved"] = ("promote", "champion", "challenger_beats_incumbent")
                weakest["moved"] = ("demote", "watch", "challenger_beats_incumbent")
                seated = [item for item in seated if item is not weakest] + [row]
            else:
                row["moved"] = ("hold", None, "slots_full")

        # 3) 候选：单期合格即可进观察（降级才要两期）。每周每组有 WATCH_SLOTS 名额，
        #    组内已按中位收益排好序，取前 N 条合格的；名额用完的留到下周。
        watch_cap = WATCH_SLOTS.get(horizon, 0)
        watch_promoted = 0
        for row in (item for item in rows if item["status"] == "candidate"):
            if row["id"] in done:
                continue
            qualified = (
                row["gate"] is True and isinstance(row["excess"], (int, float))
                and row["excess"] > lifecycle.WATCH_EXCESS_THRESHOLD
            )
            if not qualified:
                row["moved"] = ("hold", None, "gate_pass_rank_outside" if row["gate"] is True
                                else "gate_fail_first")
                continue
            if watch_promoted >= watch_cap:
                row["moved"] = ("hold", None, "watch_slots_full")
                continue
            row["moved"] = ("promote", "watch", "candidate_qualified")
            watch_promoted += 1

    return _finish(groups, end, stale=False, done=done)


def _finish(groups: dict[str, list[dict[str, Any]]], end: date, *, stale: bool,
            done: set[str]) -> dict[str, Any]:
    decisions: list[dict[str, Any]] = []
    for rows in groups.values():
        for row in rows:
            action, to_status, code = row.get("moved") or ("skip", None, "no_score")
            if row["id"] in done:
                action, to_status, code = "skip", None, "already_decided"
            decisions.append(dict(
                strategy_id=row["id"], name=row["name"], horizon=row["horizon"],
                from_status=row["status"], action=action, to_status=to_status,
                reason_code=code, reason=ACTION_LABELS.get(code, code),
                evidence=dict(rank=row["rank"], slots=SLOTS.get(row["horizon"], 4),
                              median_return_pct=row["median"],
                              median_excess_cagr_pct=row["excess"],
                              prior_median_return_pct=row["prior_median"],
                              gate=row["gate"], prior_gate=row["prior_gate"],
                              watch_weeks=lifecycle.watch_weeks({"watch_since": row["watch_since"]}),
                              watch_slots=WATCH_SLOTS.get(row["horizon"], 0)),
            ))
    return {"batch_end": end.isoformat(), "decisions": decisions,
            "rows": [item for rows in groups.values() for item in rows],
            "reason": "成绩过期（超过两期未更新）" if stale else "", "stale": stale}


def apply(plan_result: dict[str, Any]) -> dict[str, Any]:
    """把裁决写库：先改状态（短事务），再落台账。

    状态变更走 ``store.set_status``，它自己开会话；台账最后一次性写入，
    避免在持有写锁时再开一个连接（SQLite 会直接报 database is locked）。
    """
    batch_end = plan_result.get("batch_end")
    if not batch_end:
        return {"applied": 0, "changed": []}
    changed = []
    for item in plan_result["decisions"]:
        if item["action"] not in ("promote", "demote"):
            continue
        try:
            store.set_status(item["strategy_id"], item["to_status"],
                             f"{item['reason']}（{batch_end} 批次）",
                             actor=ACTOR, metrics=item["evidence"])
            changed.append(item)
        except store.StrategyError:
            item["action"] = "skip"
            item["reason_code"] = "state_conflict"
            item["reason"] = ACTION_LABELS["state_conflict"]
            item["to_status"] = None
    with connection() as conn:
        for item in plan_result["decisions"]:
            conn.execute(
                "INSERT OR IGNORE INTO strategy_decisions(strategy_id, batch_end, action, "
                "from_status, to_status, reason_code, evidence_json, rule_version, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (item["strategy_id"], batch_end, item["action"], item["from_status"],
                 item["to_status"], item["reason_code"],
                 json.dumps(item["evidence"], ensure_ascii=False), RULE_VERSION, now_iso()),
            )
    return {"applied": len(changed), "changed": changed}


def run(apply_changes: bool = True, today: Optional[date] = None) -> dict[str, Any]:
    result = plan(today)
    if not apply_changes:
        return {**result, "applied": 0, "changed": []}
    outcome = apply(result)
    return {**result, **outcome}


def decisions(batch_end: Optional[str] = None, limit: int = 200) -> list[dict[str, Any]]:
    sql = ("SELECT strategy_id, batch_end, action, from_status, to_status, reason_code, "
           "evidence_json, rule_version, created_at FROM strategy_decisions")
    params: list[Any] = []
    if batch_end:
        sql += " WHERE batch_end = ?"
        params.append(batch_end)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit))
    with connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [
        dict(row, evidence=json.loads(row["evidence_json"] or "{}"),
             reason=ACTION_LABELS.get(row["reason_code"], row["reason_code"]))
        for row in rows
    ]
