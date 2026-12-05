"""经验记忆（P8-0）：从复盘里抽可复用的经验卡，决策时影子召回。

范围刻意收窄：

* **写**：只从 ``agent_reviews`` 抽候选卡；不调用模型，纯规则、可复现。
* **读**：只在“作出新决策”时召回；P8-0 只记录（``experience_recalls``），
  **不改 prompt**。等影子召回的精确率被证明后，P8-2 才注入。
* **门槛**：1–2 条证据的卡只是 candidate，永不注入；≥3 条独立证据且人工确认
  才 active。反证达到 2 条则 retired，留档不删。

卡片是结构化的（trigger / lesson / action / evidence），不是复盘摘要：没有
触发条件无法召回，没有证伪条件无法淘汰。
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from typing import Any, Optional

from app.db import connection, now_iso
from app.config import settings

MAX_EVIDENCE_JSON = 12000
STATUSES = ("candidate", "active", "retired")
ACTIVE_MIN_EVIDENCE = 3
TRANSITIONS = {
    "candidate": {"active", "retired"},
    "active": {"candidate", "retired"},
    "retired": {"candidate"},
}

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS experiences (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fingerprint TEXT NOT NULL UNIQUE,
        scope TEXT NOT NULL,
        scope_key TEXT,
        source TEXT NOT NULL,
        trigger_json TEXT NOT NULL,
        lesson TEXT NOT NULL,
        action_json TEXT,
        evidence_json TEXT NOT NULL,
        confidence INTEGER NOT NULL DEFAULT 40,
        status TEXT NOT NULL DEFAULT 'candidate',
        status_reason TEXT,
        status_changed_at TEXT,
        graduated_to TEXT,
        graduated_at TEXT,
        hits INTEGER NOT NULL DEFAULT 0,
        misses INTEGER NOT NULL DEFAULT 0,
        last_feedback_at TEXT,
        as_of TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1
    )""",
    "CREATE INDEX IF NOT EXISTS idx_experience_status ON experiences(status, scope)",
    "CREATE INDEX IF NOT EXISTS idx_experience_asof ON experiences(as_of DESC)",
    """CREATE TABLE IF NOT EXISTS experience_recalls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER NOT NULL,
        experience_id INTEGER NOT NULL,
        score REAL,
        status TEXT,
        injected INTEGER NOT NULL DEFAULT 0,
        features_json TEXT,
        judged INTEGER NOT NULL DEFAULT 0,
        hit INTEGER,
        feedback_at TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(run_id, experience_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_experience_recalls_run ON experience_recalls(run_id)",
)


def ensure_schema() -> None:
    with connection() as conn:
        for statement in _SCHEMA:
            conn.execute(statement)
        existing = {row[1] for row in conn.execute("PRAGMA table_info(experiences)")}
        for column in (
            "status_reason",
            "status_changed_at",
            "graduated_to",
            "graduated_at",
            "hits",
            "misses",
            "last_feedback_at",
        ):
            if column not in existing:
                kind = "INTEGER NOT NULL DEFAULT 0" if column in {"hits", "misses"} else "TEXT"
                conn.execute(f"ALTER TABLE experiences ADD COLUMN {column} {kind}")
        recall_columns = {row[1] for row in conn.execute("PRAGMA table_info(experience_recalls)")}
        for column, kind in (
            ("judged", "INTEGER NOT NULL DEFAULT 0"),
            ("hit", "INTEGER"),
            ("feedback_at", "TEXT"),
        ):
            if column not in recall_columns:
                conn.execute(f"ALTER TABLE experience_recalls ADD COLUMN {column} {kind}")


def _iso(value: Any) -> Optional[str]:
    if value in (None, ""):
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()[:10]
    return str(value)[:10]


def _fingerprint(
    scope: str,
    scope_key: Optional[str],
    trigger: dict[str, Any],
    lesson: str,
    stable_key: Optional[str] = None,
) -> str:
    payload = json.dumps(
        {
            "scope": scope,
            "key": scope_key,
            "trigger": trigger,
            "lesson": stable_key if stable_key else lesson,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def _confidence(evidence: int, contradictions: int = 0) -> int:
    return max(0, min(90, 40 + 10 * evidence - 15 * contradictions))


# ------------------------------------------------------------------ features
def features_from_context(ctx: dict[str, Any]) -> dict[str, Any]:
    """Features available *before* a decision; retrieval only uses these."""
    market = ctx.get("market") or {}
    benchmarks = market.get("benchmarks") or []
    benchmark = next(
        (item for item in benchmarks if item.get("ts_code") == "000300.SH"), {}
    )
    regime = ctx.get("regime") or {}
    breadth = regime.get("breadth") or {}
    technical = ctx.get("technical") or {}
    price = ctx.get("price") or {}
    profile = ctx.get("profile") or {}
    return {
        "index_20d": benchmark.get("return_20d"),
        "index_5d": benchmark.get("return_5d"),
        "rsi14": technical.get("rsi14"),
        "close_vs_ma20": technical.get("close_vs_ma20_pct"),
        "drawdown_from_high": price.get("drawdown_from_high"),
        "ret20": price.get("return_20d"),
        "industry": profile.get("industry"),
        "board": profile.get("board"),
        "limit_up": breadth.get("limit_up"),
        "limit_down": breadth.get("limit_down"),
    }


def _as_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def match(trigger: dict[str, Any], features: dict[str, Any]) -> bool:
    """All trigger conditions must hold; a missing feature never matches."""
    if not isinstance(trigger, dict) or not trigger:
        return False
    for key, expected in trigger.items():
        base, _, op = key.rpartition("_")
        if not base:
            return False
        actual = _as_float(features.get(base))
        target = _as_float(expected)
        if actual is None or target is None:
            return False
        if op == "lt" and not actual < target:
            return False
        if op == "lte" and not actual <= target:
            return False
        if op == "gt" and not actual > target:
            return False
        if op == "gte" and not actual >= target:
            return False
        if op == "eq" and actual != target:
            return False
    return True


def _scope_match(item: dict[str, Any], features: dict[str, Any]) -> bool:
    scope = item.get("scope")
    if scope == "industry":
        return bool(item.get("scope_key")) and item.get("scope_key") == features.get(
            "industry"
        )
    return scope in {"market", "decision", "role"}


def _recency(as_of: Optional[str], today: Optional[str]) -> float:
    if not as_of or not today:
        return 0.0
    try:
        days = (date.fromisoformat(today) - date.fromisoformat(as_of)).days
    except ValueError:
        return 0.0
    return math.exp(-max(0, days) / 90.0)


def _horizon(item: dict[str, Any]) -> int:
    try:
        return int(item.get("horizon") or 20)
    except (TypeError, ValueError):
        return 20


def _mature_count(items: list[dict[str, Any]]) -> int:
    return sum(1 for item in items if _horizon(item) >= 20)


def _item(row: Any) -> dict[str, Any]:
    evidence = json.loads(row["evidence_json"] or "[]")
    return {
        "id": row["id"],
        "fingerprint": row["fingerprint"],
        "scope": row["scope"],
        "scope_key": row["scope_key"],
        "source": row["source"],
        "trigger": json.loads(row["trigger_json"] or "{}"),
        "lesson": row["lesson"],
        "action": json.loads(row["action_json"] or "{}"),
        "confidence": row["confidence"],
        "status": row["status"],
        "status_reason": row["status_reason"] if "status_reason" in row.keys() else None,
        "status_changed_at": (
            row["status_changed_at"] if "status_changed_at" in row.keys() else None
        ),
        "graduated_to": row["graduated_to"] if "graduated_to" in row.keys() else None,
        "graduated_at": row["graduated_at"] if "graduated_at" in row.keys() else None,
        "hits": row["hits"] if "hits" in row.keys() else 0,
        "misses": row["misses"] if "misses" in row.keys() else 0,
        "last_feedback_at": (
            row["last_feedback_at"] if "last_feedback_at" in row.keys() else None
        ),
        "as_of": row["as_of"],
        "evidence_count": len(evidence),
        "mature_evidence": _mature_count(evidence),
        "can_activate": (
            row["status"] == "candidate"
            and _mature_count(evidence) >= ACTIVE_MIN_EVIDENCE
        ),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "version": row["version"],
    }


# ------------------------------------------------------------------- extract
def upsert_card(
    *,
    scope: str,
    scope_key: str,
    trigger: dict[str, Any],
    lesson: str,
    action: dict[str, Any],
    evidence: dict[str, Any],
    source: str = "paper",
    as_of: Optional[str] = None,
    confidence_cap: Optional[int] = None,
    fingerprint_key: Optional[str] = None,
) -> dict[str, Any]:
    """Create/merge a candidate card from any non-review source.

    Evidence is deduplicated by ``(kind, ref_id)`` so replaying the same source
    cannot inflate the count. A T+5 observation may later be upgraded in place by
    the same run's T+20 evidence; the count does not double.
    """
    ensure_schema()
    fingerprint = _fingerprint(scope, scope_key, trigger, lesson, fingerprint_key)
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM experiences WHERE fingerprint = ?", (fingerprint,)
        ).fetchone()
        if row is None:
            confidence = _confidence(1)
            if confidence_cap is not None:
                confidence = min(confidence, confidence_cap)
            conn.execute(
                "INSERT INTO experiences(fingerprint, scope, scope_key, source, trigger_json, "
                "lesson, action_json, evidence_json, confidence, status, as_of, created_at, "
                "updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 'candidate', ?, ?, ?)",
                (
                    fingerprint, scope, scope_key, source,
                    json.dumps(trigger, ensure_ascii=False), lesson,
                    json.dumps(action, ensure_ascii=False),
                    json.dumps([evidence], ensure_ascii=False),
                    confidence, _iso(as_of), now_iso(), now_iso(),
                ),
            )
            return {"created": True, "status": "candidate", "fingerprint": fingerprint}
        items = json.loads(row["evidence_json"] or "[]")
        key = (evidence.get("kind"), evidence.get("ref_id"))
        index = next(
            (i for i, item in enumerate(items)
             if (item.get("kind"), item.get("ref_id")) == key),
            None,
        )
        if index is not None:
            old = items[index]
            if _horizon(evidence) <= _horizon(old):
                return {"created": False, "merged": False, "status": row["status"],
                        "fingerprint": fingerprint}
            items[index] = evidence
            upgraded = True
        else:
            items.append(evidence)
            upgraded = False
        payload = json.dumps(items[-80:], ensure_ascii=False)
        confidence = _confidence(len(items))
        if confidence_cap is not None:
            confidence = min(confidence, confidence_cap)
        latest = max(filter(None, [_iso(row["as_of"]), _iso(as_of)]), default=None)
        conn.execute(
            "UPDATE experiences SET evidence_json = ?, confidence = ?, as_of = ?, "
            "lesson = ?, action_json = ?, updated_at = ?, version = version + 1 WHERE id = ?",
            (
                payload,
                confidence,
                latest,
                lesson,
                json.dumps(action, ensure_ascii=False),
                now_iso(),
                row["id"],
            ),
        )
        return {"created": False, "merged": True, "upgraded": upgraded,
                "status": row["status"], "fingerprint": fingerprint,
                "evidence_count": len(items)}


def _patterns(features: dict[str, Any], position: float, outcome: str) -> list[dict]:
    """Deterministic failure patterns; every card must be decision-actionable."""
    index_20d = _as_float(features.get("index_20d"))
    rsi = _as_float(features.get("rsi14"))
    gap = _as_float(features.get("close_vs_ma20"))
    wrong = "错误" in outcome
    cards: list[dict] = []

    if wrong and position > 0 and index_20d is not None and index_20d <= -3:
        cards.append(
            {
                "scope": "market",
                "scope_key": "weak_tape",
                "trigger": {"index_20d_lte": -3},
                "lesson": "沪深300 20 日跌幅达到 3% 以上时，逆势批准正仓位的事后错误率偏高；仓位应降一档",
                "action": {"position_multiplier": 0.6},
            }
        )
    if wrong and position <= 0 and index_20d is not None and index_20d >= 3:
        cards.append(
            {
                "scope": "market",
                "scope_key": "strong_tape_miss",
                "trigger": {"index_20d_gte": 3},
                "lesson": "沪深300 20 日涨幅达到 3% 以上时，空仓/否决错过上涨的概率偏高；至少保留观察仓",
                "action": {"min_position_pct": 10},
            }
        )
    if (
        wrong
        and position > 0
        and rsi is not None
        and rsi >= 65
        and gap is not None
        and gap >= 3
    ):
        cards.append(
            {
                "scope": "decision",
                "scope_key": "chase_overbought",
                "trigger": {"rsi14_gte": 65, "close_vs_ma20_gte": 3},
                "lesson": "RSI14 ≥65 且偏离 MA20 ≥3% 时追多，事后错误率偏高；等回踩再建仓",
                "action": {"entry": "wait_pullback"},
            }
        )
    return cards


def _review_stance(action: Any, position: float) -> str:
    text = str(action or "")
    if "批准" in text and position > 0:
        return "看多"
    if "否决" in text:
        return "否决"
    if position <= 0:
        return "空仓"
    return "未定"


def _review_judge(stance: str, ret: Optional[float]) -> str:
    if ret is None:
        return "待验证"
    if abs(ret) < 1.0:
        return "中性区间"
    if stance == "看多":
        return "正确" if ret > 0 else "错误"
    if stance in {"否决", "空仓"}:
        return "正确" if ret < 0 else "错误"
    return "未定"


def _reconcile_t5(run_ids: set[int]) -> int:
    """Drop T+5 evidence for runs that T+20 later judged correct."""
    if not run_ids:
        return 0
    ensure_schema()
    changed = 0
    with connection() as conn:
        rows = conn.execute("SELECT * FROM experiences").fetchall()
        for row in rows:
            items = json.loads(row["evidence_json"] or "[]")
            kept = [
                item
                for item in items
                if not (
                    _horizon(item) == 5
                    and int(item.get("ref_id") or -1) in run_ids
                )
            ]
            if len(kept) == len(items):
                continue
            changed += 1
            if not kept:
                conn.execute(
                    "UPDATE experiences SET evidence_json='[]', confidence=0, "
                    "status='retired', status_reason=?, status_changed_at=?, "
                    "updated_at=?, version=version + 1 WHERE id=?",
                    (
                        "T+20 证伪：T+5 候选无剩余证据",
                        now_iso(),
                        now_iso(),
                        row["id"],
                    ),
                )
            else:
                conn.execute(
                    "UPDATE experiences SET evidence_json=?, confidence=?, "
                    "updated_at=?, version=version + 1 WHERE id=?",
                    (
                        json.dumps(kept[-80:], ensure_ascii=False),
                        _confidence(len(kept)),
                        now_iso(),
                        row["id"],
                    ),
                )
    return changed


def extract(limit: Optional[int] = None, horizon: int = 20) -> dict[str, int]:
    """Build/merge candidate cards from reviews at T+5 or T+20. Idempotent."""
    ensure_schema()
    if horizon not in (5, 20):
        raise ValueError("horizon 只能是 5 或 20")
    if horizon == 20:
        sql = (
            "SELECT v.run_id, v.symbol, v.action, v.position_pct, "
            "v.d20_return AS ret, v.d20_excess AS excess, v.d20_date AS outcome_date, "
            "v.outcome AS stored_outcome, v.entry_date, r.context_json, r.verdict "
            "FROM agent_reviews v JOIN agent_runs r ON r.id = v.run_id "
            "WHERE v.d20_return IS NOT NULL AND r.context_json IS NOT NULL "
            "ORDER BY v.run_id"
        )
    else:
        sql = (
            "SELECT v.run_id, v.symbol, v.action, v.position_pct, "
            "v.d5_return AS ret, v.d5_excess AS excess, v.d5_date AS outcome_date, "
            "NULL AS stored_outcome, v.entry_date, r.context_json, r.verdict "
            "FROM agent_reviews v JOIN agent_runs r ON r.id = v.run_id "
            "WHERE v.d5_return IS NOT NULL AND r.context_json IS NOT NULL "
            "ORDER BY v.run_id"
        )
    params: list[Any] = []
    if limit:
        sql += " LIMIT ?"
        params.append(int(limit))
    with connection() as conn:
        rows = conn.execute(sql, params).fetchall()

    created = merged = skipped = 0
    correct_runs: set[int] = set()
    for row in rows:
        try:
            ctx = json.loads(row["context_json"] or "{}")
        except (TypeError, ValueError):
            skipped += 1
            continue
        verdict = json.loads(row["verdict"]) if row["verdict"] else {}
        position = _as_float(row["position_pct"])
        if position is None:
            position = _as_float(verdict.get("final_position_pct")) or 0.0
        features = features_from_context(ctx)
        outcome = str(row["stored_outcome"] or "")
        if "正确" not in outcome and "错误" not in outcome:
            outcome = _review_judge(
                _review_stance(row["action"], position), _as_float(row["ret"])
            )
        if "正确" not in outcome and "错误" not in outcome:
            skipped += 1
            continue
        if "正确" in outcome:
            correct_runs.add(int(row["run_id"]))
            continue
        learned_at = _iso(row["outcome_date"]) or _iso(row["entry_date"])
        evidence = {
            "kind": "review",
            "ref_id": int(row["run_id"]),
            "symbol": row["symbol"],
            "date": _iso(row["entry_date"]),
            "outcome_date": learned_at,
            "metric": row["ret"],
            "excess": row["excess"],
            "outcome": outcome,
            "horizon": horizon,
        }
        for card in _patterns(features, position, outcome):
            result = upsert_card(
                scope=card["scope"],
                scope_key=card["scope_key"],
                trigger=card["trigger"],
                lesson=card["lesson"],
                action=card["action"],
                evidence=evidence,
                source="review",
                as_of=learned_at,
                confidence_cap=55 if horizon == 5 else None,
            )
            if result.get("created"):
                created += 1
            elif result.get("merged"):
                merged += 1
            else:
                skipped += 1
    reconciled = _reconcile_t5(correct_runs) if horizon == 20 else 0
    return {"created": created, "merged": merged, "skipped": skipped,
            "reconciled": reconciled}


def extract_strategy(limit: int = 20) -> dict[str, int]:
    """Archive decision-scope cards for strategies that failed 2-year validation.

    These cards deliberately use a trigger that decision-time features cannot
    match. They are human-review knowledge, not auto-injected advice.
    """
    ensure_schema()
    with connection() as conn:
        rows = conn.execute(
            "SELECT r.*, s.name AS strategy_name, s.horizon, s.status AS strategy_status "
            "FROM strategy_runs r JOIN strategies s ON s.id = r.strategy_id "
            "WHERE r.window = '2y' AND s.status IN ('candidate', 'watch', 'champion') "
            "AND r.id = (SELECT MAX(r2.id) FROM strategy_runs r2 "
            "            WHERE r2.strategy_id = r.strategy_id AND r2.window = '2y') "
            "ORDER BY r.id DESC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
    created = merged = skipped = 0
    for row in rows:
        try:
            metrics = json.loads(row["metrics_json"] or "{}")
        except (TypeError, ValueError):
            skipped += 1
            continue
        trades = _as_float(metrics.get("trades")) or 0
        excess = _as_float(metrics.get("excess_cagr_pct"))
        drawdown = _as_float(metrics.get("max_drawdown_pct"))
        hit = _as_float(metrics.get("hit_rate_pct"))
        failed = (
            trades >= 20
            and (
                (excess is not None and excess <= -2)
                or (drawdown is not None and drawdown <= -30)
                or (hit is not None and hit < 45)
            )
        )
        if not failed:
            continue
        lesson = (
            f"策略「{row['strategy_name']}」2 年验证未过，不要复用其选股方向；先回观察池"
        )
        evidence = {
            "kind": "strategy_run",
            "ref_id": int(row["id"]),
            "strategy_id": row["strategy_id"],
            "date": _iso(row["end"]),
            "metric": excess,
            "excess": excess,
            "drawdown": drawdown,
            "hit_rate": hit,
            "outcome": "验证失败",
            "horizon": 20,
            "window": row["window"],
        }
        result = upsert_card(
            scope="decision",
            scope_key="strategy_validation",
            trigger={"strategy_validation_failed": 1},
            lesson=lesson,
            action={
                "target": "strategy",
                "strategy_id": row["strategy_id"],
                "action": "observe_only",
                "metrics": {"excess": excess, "drawdown": drawdown, "hit_rate": hit},
            },
            evidence=evidence,
            source="strategy",
            as_of=_iso(row["end"]),
            confidence_cap=55,
            fingerprint_key=f"strategy:{row['strategy_id']}",
        )
        if result.get("created"):
            created += 1
        elif result.get("merged"):
            merged += 1
        else:
            skipped += 1
    return {"created": created, "merged": merged, "skipped": skipped}


def extract_factors(limit: int = 5) -> dict[str, int]:
    """Archive cards for factors whose out-of-sample IC flipped or failed.

    Same rule as strategy cards: trigger is intentionally non-matching, so these
    stay review material instead of leaking into every decision prompt.
    """
    ensure_schema()
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM factor_runs ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit), 50)),),
        ).fetchall()
    created = merged = skipped = 0
    for row in rows:
        try:
            summary = json.loads(row["summary_json"] or "{}")
        except (TypeError, ValueError):
            skipped += 1
            continue
        period = summary.get("out_of_sample_period") or {}
        day = _iso(period.get("end")) or _iso((summary.get("config") or {}).get("end"))
        for factor in summary.get("factors") or []:
            if not isinstance(factor, dict):
                continue
            name = factor.get("name")
            full_ic = _as_float(factor.get("ic_mean"))
            oos = factor.get("out_of_sample") or {}
            oos_ic = _as_float(oos.get("ic_mean"))
            flipped = (
                full_ic is not None and oos_ic is not None
                and full_ic * oos_ic < 0
                and abs(full_ic) >= 0.01 and abs(oos_ic) >= 0.01
            )
            oos_failed = oos.get("passed") is False
            if not name or not (flipped or oos_failed):
                continue
            lesson = (
                f"因子「{factor.get('label') or name}」样本外 IC 符号翻转，"
                "方向不稳，不能单独作为买卖依据"
                if flipped
                else f"因子「{factor.get('label') or name}」样本外复核未过，先停用或观察"
            )
            evidence = {
                "kind": "factor_run",
                "ref_id": int(row["id"]),
                "factor": name,
                "date": day,
                "metric": oos_ic,
                "excess": None,
                "full_ic": full_ic,
                "oos_ic": oos_ic,
                "outcome": "样本外失败",
                "horizon": 20,
            }
            result = upsert_card(
                scope="decision",
                scope_key=f"factor:{name}",
                trigger={"factor_oos_failed": 1},
                lesson=lesson,
                action={
                    "target": "factor",
                    "factor": name,
                    "action": "observe_only",
                    "metrics": {"full_ic": full_ic, "oos_ic": oos_ic},
                },
                evidence=evidence,
                source="factor",
                as_of=day,
                confidence_cap=55,
                fingerprint_key=f"factor:{name}",
            )
            if result.get("created"):
                created += 1
            elif result.get("merged"):
                merged += 1
            else:
                skipped += 1
    return {"created": created, "merged": merged, "skipped": skipped}


def extract_all(limit: Optional[int] = None) -> dict[str, Any]:
    """Full write path: T+5 early candidates, T+20 maturity, strategy, factor."""
    early = extract(limit=limit, horizon=5)
    review = extract(limit=limit, horizon=20)
    strategy = extract_strategy()
    factor = extract_factors()
    return {
        "created": sum(x["created"] for x in (early, review, strategy, factor)),
        "merged": sum(x["merged"] for x in (early, review, strategy, factor)),
        "skipped": sum(x["skipped"] for x in (early, review, strategy, factor)),
        "reconciled": sum(
            x.get("reconciled", 0) for x in (early, review, strategy, factor)
        ),
        "review_t5": early,
        "review_t20": review,
        "strategy": strategy,
        "factor": factor,
    }


# -------------------------------------------------------------------- recall
SCOPE_PRIORITY = {"role": 0, "decision": 1, "industry": 2, "market": 3}


def recall(
    features: dict[str, Any],
    as_of: Optional[str] = None,
    limit: int = 3,
    include_candidate: bool = False,
    max_age_days: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Match active cards (optionally candidates) against decision-time features."""
    ensure_schema()
    statuses = ["active"] + (["candidate"] if include_candidate else [])
    marks = ",".join("?" for _ in statuses)
    sql = f"SELECT * FROM experiences WHERE status IN ({marks})"
    params: list[Any] = list(statuses)
    cutoff = _iso(as_of)
    days = settings.experience_max_age_days if max_age_days is None else int(max_age_days)
    if cutoff:
        sql += " AND as_of IS NOT NULL AND date(as_of) <= date(?)"
        params.append(cutoff)
        if days > 0:
            sql += " AND date(as_of) >= date(?, ?)"
            params.extend([cutoff, f"-{days} days"])
    with connection() as conn:
        rows = conn.execute(sql, params).fetchall()

    scored = []
    for row in rows:
        item = _item(row)
        if not _scope_match(item, features):
            continue
        if not match(item["trigger"], features):
            continue
        score = (
            0.55
            + 0.25 * (item["confidence"] / 100.0)
            + 0.20 * _recency(item["as_of"], cutoff)
        )
        item["score"] = round(score, 4)
        scored.append(item)
    scored.sort(
        key=lambda item: (
            SCOPE_PRIORITY.get(item.get("scope"), 9),
            -item["score"],
            item["as_of"] or "",
            -item["id"],
        )
    )
    return scored[: max(1, limit)]


EXPERIENCE_LABEL = "经验（不是事实）"


def render(items: list[dict[str, Any]], max_chars: Optional[int] = None) -> str:
    """Prompt block for the decision layer. Empty when there is nothing."""
    if not items:
        return ""
    cap = max(120, int(max_chars or settings.experience_block_chars))
    lines = [
        f"【{EXPERIENCE_LABEL}】来自历史复盘，只能对照，不能当作今天的数字或事实："
    ]
    for item in items:
        lines.append(
            f"- {item.get('as_of') or '—'}｜{item.get('evidence_count') or 0} 次复盘"
            f"｜{str(item.get('lesson') or '')[:120]}"
        )
    while len("\n".join(lines)) > cap and len(lines) > 2:
        lines.pop()
    return "\n".join(lines)


def ids(items: list[dict[str, Any]]) -> list[str]:
    seen: set[int] = set()
    result = []
    for item in items:
        marker = int(item["id"])
        if marker in seen:
            continue
        seen.add(marker)
        result.append(f"experience:{marker}")
    return result


def recall_topic(
    keyword: str, as_of: Optional[str] = None, limit: int = 1
) -> list[dict[str, Any]]:
    """Industry-scoped experience for a thematic report.

    Topic research has no single stock's RSI/MA20, so this only matches active
    industry cards whose ``scope_key`` appears in the topic text. It is a small,
    deliberately narrow addition to 3.1 topic memory.
    """
    text = (keyword or "").strip()
    if not text:
        return []
    ensure_schema()
    cutoff = _iso(as_of)
    sql = "SELECT * FROM experiences WHERE status='active' AND scope='industry'"
    params: list[Any] = []
    if cutoff:
        sql += " AND as_of IS NOT NULL AND date(as_of) <= date(?)"
        params.append(cutoff)
        if settings.experience_max_age_days > 0:
            sql += " AND date(as_of) >= date(?, ?)"
            params.extend([cutoff, f"-{settings.experience_max_age_days} days"])
    with connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    scored = []
    for row in rows:
        item = _item(row)
        key = str(item.get("scope_key") or "")
        if not key or key not in text:
            continue
        item["score"] = round(
            0.55 + 0.25 * (item["confidence"] / 100.0)
            + 0.20 * _recency(item["as_of"], cutoff),
            4,
        )
        scored.append(item)
    scored.sort(key=lambda item: (-item["score"], item["as_of"] or "", -item["id"]))
    return scored[: max(1, limit)]



def shadow_recall(run_id: int, ctx: dict[str, Any]) -> int:
    """Log what would be recalled for this run; never changes the prompt."""
    ensure_schema()
    features = features_from_context(ctx)
    items = recall(features, as_of=ctx.get("as_of"), limit=5, include_candidate=True)
    if not items:
        return 0
    with connection() as conn:
        for item in items:
            conn.execute(
                "INSERT OR IGNORE INTO experience_recalls(run_id, experience_id, score, "
                "status, injected, features_json, created_at) VALUES(?, ?, ?, ?, 0, ?, ?)",
                (
                    int(run_id),
                    int(item["id"]),
                    float(item["score"]),
                    item["status"],
                    json.dumps(features, ensure_ascii=False),
                    now_iso(),
                ),
            )
    return len(items)


# -------------------------------------------------------------------- status
def change_status(
    experience_id: int, status: str, reason: str
) -> Optional[dict[str, Any]]:
    """Manual promotion / retirement. Evidence gate and reason are enforced."""
    ensure_schema()
    target = (status or "").strip()
    if target not in STATUSES:
        raise ValueError(f"未知状态：{status}")
    note = (reason or "").strip()
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM experiences WHERE id = ?", (int(experience_id),)
        ).fetchone()
        if row is None:
            return None
        current = row["status"]
        if target == current:
            return _item(row)
        if target not in TRANSITIONS.get(current, set()):
            raise ValueError(f"不允许 {current} → {target}")
        if target == "active":
            evidence = json.loads(row["evidence_json"] or "[]")
            mature = _mature_count(evidence)
            if mature < ACTIVE_MIN_EVIDENCE:
                raise ValueError(
                    f"T+20 证据不足：{mature}/{ACTIVE_MIN_EVIDENCE}，T+5 候选不能升 active"
                )
        if not note:
            raise ValueError("状态变更必须写理由")
        conn.execute(
            "UPDATE experiences SET status = ?, status_reason = ?, status_changed_at = ?, "
            "updated_at = ?, version = version + 1 WHERE id = ?",
            (target, note, now_iso(), now_iso(), int(experience_id)),
        )
        updated = conn.execute(
            "SELECT * FROM experiences WHERE id = ?", (int(experience_id),)
        ).fetchone()
    return _item(updated)


def graduate(experience_id: int, target: str, reason: str) -> Optional[dict[str, Any]]:
    """Mark an active card as graduated into a skill / guard, then retire it."""
    ensure_schema()
    where = (target or "").strip()
    note = (reason or "").strip()
    if not where:
        raise ValueError("必须写固化目标（skill / guard / manual）")
    if not note:
        raise ValueError("固化必须写理由")
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM experiences WHERE id = ?", (int(experience_id),)
        ).fetchone()
        if row is None:
            return None
        if row["status"] != "active":
            raise ValueError("只有 active 经验可以固化")
        conn.execute(
            "UPDATE experiences SET status = 'retired', graduated_to = ?, graduated_at = ?, "
            "status_reason = ?, status_changed_at = ?, updated_at = ?, "
            "version = version + 1 WHERE id = ?",
            (where, now_iso(), note, now_iso(), now_iso(), int(experience_id)),
        )
        updated = conn.execute(
            "SELECT * FROM experiences WHERE id = ?", (int(experience_id),)
        ).fetchone()
    return _item(updated)


# ----------------------------------------------------------------- evaluation
def preflight() -> dict[str, Any]:
    """Sample counts for the shadow precision / paired evaluation gates."""
    ensure_schema()
    with connection() as conn:
        active = conn.execute(
            "SELECT COUNT(*) FROM experiences WHERE status = 'active'"
        ).fetchone()[0]
        judged = conn.execute(
            "SELECT COUNT(*) FROM agent_reviews WHERE outcome IS NOT NULL "
            "AND d20_return IS NOT NULL"
        ).fetchone()[0]
        pairable = conn.execute(
            "SELECT COUNT(*) FROM agent_runs r JOIN agent_reviews v ON v.run_id = r.id "
            "WHERE r.status IN ('ok', 'partial') AND r.context_json IS NOT NULL "
            "AND r.as_of IS NOT NULL AND v.d20_return IS NOT NULL"
        ).fetchone()[0]
        recalls = conn.execute(
            "SELECT COUNT(*) FROM experience_recalls WHERE injected = 0"
        ).fetchone()[0]
    return {
        "active_cards": int(active or 0),
        "judged_runs": int(judged or 0),
        "pairable_runs": int(pairable or 0),
        "shadow_recalls": int(recalls or 0),
        "min_judged": 30,
        "min_pairable": 30,
    }


def _warning_card(action: dict[str, Any]) -> bool:
    """Current P8 cards are failure-derived; a hit means the run was wrong."""
    if not isinstance(action, dict):
        return True
    multiplier = _as_float(action.get("position_multiplier"))
    if multiplier is not None and multiplier < 1:
        return True
    if action.get("entry") == "wait_pullback":
        return True
    return action.get("min_position_pct") is not None


def _evaluate_group(injected: int, limit: int) -> dict[str, Any]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT r.run_id, r.experience_id, r.status, r.score, "
            "v.outcome, v.d20_return, v.d20_excess, e.lesson, e.action_json "
            "FROM experience_recalls r JOIN experiences e ON e.id = r.experience_id "
            "LEFT JOIN agent_reviews v ON v.run_id = r.run_id "
            "WHERE r.injected = ? ORDER BY r.id DESC LIMIT ?",
            (injected, max(1, min(int(limit), 2000))),
        ).fetchall()
        judged_runs = conn.execute(
            "SELECT COUNT(*) FROM agent_reviews WHERE d20_return IS NOT NULL"
        ).fetchone()[0]
        runs_with_recall = conn.execute(
            "SELECT COUNT(DISTINCT run_id) FROM experience_recalls WHERE injected = ?",
            (injected,),
        ).fetchone()[0]

    judged = hits = pending = unknown = 0
    by_status: dict[str, dict[str, int]] = {}
    cards: dict[int, dict[str, Any]] = {}
    for row in rows:
        outcome = str(row["outcome"] or "")
        bucket = by_status.setdefault(row["status"], {"recalls": 0, "judged": 0, "hits": 0})
        bucket["recalls"] += 1
        card = cards.setdefault(
            int(row["experience_id"]),
            {
                "id": int(row["experience_id"]),
                "lesson": row["lesson"],
                "recalls": 0,
                "judged": 0,
                "hits": 0,
            },
        )
        card["recalls"] += 1
        if "正确" not in outcome and "错误" not in outcome:
            pending += 1
            continue
        try:
            action = json.loads(row["action_json"] or "{}")
        except (TypeError, ValueError):
            action = {}
        if not _warning_card(action):
            unknown += 1
            continue
        judged += 1
        bucket["judged"] += 1
        card["judged"] += 1
        if "错误" in outcome:
            hits += 1
            bucket["hits"] += 1
            card["hits"] += 1

    precision = round(hits / judged * 100, 1) if judged else None
    coverage = (
        round(int(runs_with_recall or 0) / int(judged_runs or 1) * 100, 1)
        if judged_runs
        else None
    )
    for bucket in cards.values():
        bucket["precision_pct"] = (
            round(bucket["hits"] / bucket["judged"] * 100, 1) if bucket["judged"] else None
        )
    return {
        "recalls": len(rows),
        "judged": judged,
        "hits": hits,
        "false_alarm": judged - hits,
        "pending": pending,
        "unknown": unknown,
        "precision_pct": precision,
        "coverage_pct": coverage,
        "runs_with_recall": int(runs_with_recall or 0),
        "judged_runs": int(judged_runs or 0),
        "by_status": by_status,
        "cards": sorted(cards.values(), key=lambda item: (-item["recalls"], item["id"])),
    }


def evaluation(limit: int = 500) -> dict[str, Any]:
    """Precision for shadow and injected recalls, separately."""
    ensure_schema()
    shadow = _evaluate_group(0, limit)
    injected = _evaluate_group(1, limit)
    return {**shadow, "shadow": shadow, "injected": injected}


# ------------------------------------------------------------------- feedback
def _confidence_with_feedback(evidence: int, hits: int, misses: int) -> int:
    base = 40 + 10 * min(evidence, 5)
    return max(0, min(95, base + 4 * hits - 8 * misses))


def feedback(limit: int = 2000) -> dict[str, Any]:
    """Join unjudged shadow recalls to review outcomes and update their cards.

    A failure-type card is a *hit* when the recalled run was later judged wrong,
    and a *miss* when it was right. Cards with enough misses are demoted
    automatically; this is what closes the read → outcome → update loop.
    """
    ensure_schema()
    with connection() as conn:
        rows = conn.execute(
            "SELECT r.id AS recall_id, r.experience_id, r.run_id, "
            "v.outcome, e.action_json, e.status, e.evidence_json, e.hits, e.misses "
            "FROM experience_recalls r JOIN experiences e ON e.id = r.experience_id "
            "LEFT JOIN agent_reviews v ON v.run_id = r.run_id "
            "WHERE r.judged = 0 ORDER BY r.id LIMIT ?",
            (max(1, min(int(limit), 5000)),),
        ).fetchall()
        if not rows:
            return {"judged": 0, "hits": 0, "misses": 0, "retired": 0, "skipped": 0, "cards": []}

        changed: dict[int, dict[str, int]] = {}
        judged = hits = misses = skipped = 0
        for row in rows:
            outcome = str(row["outcome"] or "")
            if "正确" not in outcome and "错误" not in outcome:
                skipped += 1
                continue
            try:
                action = json.loads(row["action_json"] or "{}")
            except (TypeError, ValueError):
                action = {}
            warning = _warning_card(action)
            hit = 1 if ("错误" in outcome if warning else "正确" in outcome) else 0
            conn.execute(
                "UPDATE experience_recalls SET judged = 1, hit = ?, feedback_at = ? WHERE id = ?",
                (hit, now_iso(), row["recall_id"]),
            )
            judged += 1
            hits += hit
            misses += 0 if hit else 1
            bucket = changed.setdefault(
                int(row["experience_id"]), {"hits": 0, "misses": 0}
            )
            bucket["hits"] += hit
            bucket["misses"] += 0 if hit else 1

        retired = 0
        cards: list[dict[str, Any]] = []
        for experience_id, delta in changed.items():
            current = conn.execute(
                "SELECT * FROM experiences WHERE id = ?", (experience_id,)
            ).fetchone()
            if current is None or current["status"] == "retired":
                continue
            new_hits = int(current["hits"] or 0) + delta["hits"]
            new_misses = int(current["misses"] or 0) + delta["misses"]
            evidence = len(json.loads(current["evidence_json"] or "[]"))
            confidence = _confidence_with_feedback(evidence, new_hits, new_misses)
            status = current["status"]
            reason = current["status_reason"]
            if status == "active" and new_misses >= 2 and new_misses >= max(1, new_hits):
                status = "retired"
                reason = (
                    f"自动反证：命中 {new_hits} / 误报 {new_misses}，命中率不超过 50%"
                )
                retired += 1
            conn.execute(
                "UPDATE experiences SET hits = ?, misses = ?, confidence = ?, status = ?, "
                "status_reason = ?, status_changed_at = ?, last_feedback_at = ?, "
                "updated_at = ?, version = version + 1 WHERE id = ?",
                (
                    new_hits,
                    new_misses,
                    confidence,
                    status,
                    reason,
                    now_iso() if status != current["status"] else current["status_changed_at"],
                    now_iso(),
                    now_iso(),
                    experience_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM experiences WHERE id = ?", (experience_id,)
            ).fetchone()
            cards.append(_item(updated))
    return {
        "judged": judged,
        "hits": hits,
        "misses": misses,
        "retired": retired,
        "skipped": skipped,
        "cards": cards,
    }


# --------------------------------------------------------------------- reads
def list_experiences(
    status: str = "", scope: str = "", q: str = "", limit: int = 50, source: str = ""
) -> list[dict[str, Any]]:
    ensure_schema()
    sql = "SELECT * FROM experiences WHERE 1 = 1"
    params: list[Any] = []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if scope:
        sql += " AND scope = ?"
        params.append(scope)
    if source:
        sql += " AND source = ?"
        params.append(source)
    if q.strip():
        sql += " AND lesson LIKE ?"
        params.append(f"%{q.strip()}%")
    sql += " ORDER BY as_of DESC, id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 200)))
    with connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_item(row) for row in rows]


def details(experience_id: int) -> Optional[dict[str, Any]]:
    ensure_schema()
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM experiences WHERE id = ?", (int(experience_id),)
        ).fetchone()
        if not row:
            return None
        item = _item(row)
        item["evidence"] = json.loads(row["evidence_json"] or "[]")
        item["recalls"] = [
            dict(recall_row)
            for recall_row in conn.execute(
                "SELECT run_id, score, status, injected, created_at "
                "FROM experience_recalls WHERE experience_id = ? ORDER BY id DESC LIMIT 50",
                (int(experience_id),),
            ).fetchall()
        ]
        return item


def recalls(limit: int = 50, run_id: Optional[int] = None) -> list[dict[str, Any]]:
    ensure_schema()
    sql = (
        "SELECT r.*, e.scope, e.scope_key, e.lesson, e.confidence, e.status AS card_status "
        "FROM experience_recalls r JOIN experiences e ON e.id = r.experience_id"
    )
    params: list[Any] = []
    if run_id is not None:
        sql += " WHERE r.run_id = ?"
        params.append(int(run_id))
    sql += " ORDER BY r.id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 200)))
    with connection() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


_DEMO_EVIDENCE = [
    {
        "kind": "demo",
        "ref_id": -1,
        "symbol": "DEMO",
        "date": "2026-11-20",
        "metric": -5.0,
        "excess": -3.0,
        "outcome": "看多/错误",
    },
    {
        "kind": "demo",
        "ref_id": -2,
        "symbol": "DEMO",
        "date": "2026-11-21",
        "metric": -3.0,
        "excess": -2.0,
        "outcome": "看多/错误",
    },
    {
        "kind": "demo",
        "ref_id": -3,
        "symbol": "DEMO",
        "date": "2026-11-22",
        "metric": -6.0,
        "excess": -4.0,
        "outcome": "看多/错误",
    },
]

_DEMO_CARDS = (
    {
        "key": "weak_tape",
        "scope": "market",
        "scope_key": "weak_tape",
        "status": "candidate",
        "trigger": {"index_20d_lte": -3},
        "lesson": "【演示】沪深300 20 日跌幅达到 3% 以上时，逆势批准正仓位的事后错误率偏高；仓位应降一档",
        "action": {"position_multiplier": 0.6},
    },
    {
        "key": "chase_overbought",
        "scope": "decision",
        "scope_key": "chase_overbought",
        "status": "candidate",
        "trigger": {"rsi14_gte": 65, "close_vs_ma20_gte": 3},
        "lesson": "【演示】RSI14 ≥65 且偏离 MA20 ≥3% 时追多，20 日事后错误率偏高；等回踩再建仓",
        "action": {"entry": "wait_pullback"},
    },
    {
        "key": "market_mild",
        "scope": "market",
        "scope_key": "mild_expansion",
        "status": "active",
        "trigger": {"index_20d_lte": 3},
        "lesson": "【演示】沪深300 20 日涨幅不足 3% 时，单股仓位上限压到 50%；本卡仅用于验证注入，测试后请退役",
        "action": {"position_multiplier": 0.5},
    },
    {
        "key": "baijiu_leader",
        "scope": "industry",
        "scope_key": "白酒",
        "status": "active",
        "trigger": {"index_20d_lte": 5},
        "lesson": "【演示】白酒在弱扩张期优先选现金流为正的龙头；本卡仅用于验证行业召回，测试后请退役",
        "action": {"sector": "prefer_leader"},
    },
)


def seed_demo() -> list[dict[str, Any]]:
    """Insert clearly-labelled demo cards; removable with ``clear_demo``.

    Evidence uses ``kind=demo`` and negative ref ids, so it never pretends to be
    a real review. Two cards are active on purpose: that is the only way to see
    the decision-layer block without waiting for T+20.
    """
    ensure_schema()
    created: list[dict[str, Any]] = []
    with connection() as conn:
        for card in _DEMO_CARDS:
            fingerprint = f"demo:{card['scope']}:{card['key']}"
            evidence = json.dumps(_DEMO_EVIDENCE, ensure_ascii=False)
            conn.execute(
                "INSERT INTO experiences(fingerprint, scope, scope_key, source, trigger_json, "
                "lesson, action_json, evidence_json, confidence, status, as_of, created_at, "
                "updated_at, version) VALUES(?, ?, ?, 'demo', ?, ?, ?, ?, 70, ?, '2026-11-27', "
                "?, ?, 1) "
                "ON CONFLICT(fingerprint) DO UPDATE SET status=excluded.status, "
                "trigger_json=excluded.trigger_json, lesson=excluded.lesson, "
                "action_json=excluded.action_json, evidence_json=excluded.evidence_json, "
                "confidence=excluded.confidence, as_of=excluded.as_of, "
                "updated_at=excluded.updated_at, version=version + 1",
                (
                    fingerprint,
                    card["scope"],
                    card["scope_key"],
                    json.dumps(card["trigger"], ensure_ascii=False),
                    card["lesson"],
                    json.dumps(card["action"], ensure_ascii=False),
                    evidence,
                    card["status"],
                    now_iso(),
                    now_iso(),
                ),
            )
            row = conn.execute(
                "SELECT * FROM experiences WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            created.append(_item(row))
    return created


def clear_demo() -> int:
    ensure_schema()
    with connection() as conn:
        rows = conn.execute(
            "SELECT id FROM experiences WHERE source = 'demo'"
        ).fetchall()
        ids = [int(row["id"]) for row in rows]
        if ids:
            marks = ",".join("?" for _ in ids)
            conn.execute(
                f"DELETE FROM experience_recalls WHERE experience_id IN ({marks})", ids
            )
            conn.execute(f"DELETE FROM experiences WHERE id IN ({marks})", ids)
    return len(ids)


def stats() -> dict[str, Any]:
    ensure_schema()
    with connection() as conn:
        total = conn.execute("SELECT COUNT(*) FROM experiences").fetchone()[0]
        by_status = {
            row["status"]: row["n"]
            for row in conn.execute(
                "SELECT status, COUNT(*) AS n FROM experiences GROUP BY status"
            ).fetchall()
        }
        by_scope = {
            row["scope"]: row["n"]
            for row in conn.execute(
                "SELECT scope, COUNT(*) AS n FROM experiences GROUP BY scope"
            ).fetchall()
        }
        recall_count = conn.execute(
            "SELECT COUNT(*) FROM experience_recalls WHERE injected = 0"
        ).fetchone()[0]
        injected = conn.execute(
            "SELECT COUNT(*) FROM experience_recalls WHERE injected = 1"
        ).fetchone()[0]
    return {
        "total": int(total or 0),
        "by_status": by_status,
        "by_scope": by_scope,
        "shadow_recalls": int(recall_count or 0),
        "injected_recalls": int(injected or 0),
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
