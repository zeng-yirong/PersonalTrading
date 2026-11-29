"""Role-level confidence calibration for deep-mode research runs.

Confidence is “把握程度”, not a promised win rate.  This module answers the
only useful question: when a role said 70/100, how often was its directional
call right, and how far is that from 70%?  Only directional views are scored;
neutral/“分歧过大” messages are skipped because there is no side to be right
or wrong about.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any, Optional

from app.agents import prompts
from app.db import connection, init_db


def _direction(role: str, payload: dict[str, Any]) -> tuple[int, Optional[float]]:
    if role.startswith("analyst_"):
        stance = str(payload.get("stance") or "")
        return {"看多": 1, "看空": -1}.get(stance, 0), _confidence(payload.get("confidence"))
    if role == "bull":
        return 1, _confidence(payload.get("conviction"))
    if role == "bear":
        return -1, _confidence(payload.get("conviction"))
    if role == "research_manager":
        verdict = str(payload.get("verdict") or "")
        if verdict == "偏多":
            direction = 1
        elif verdict == "偏空":
            direction = -1
        else:
            direction = 0
        return direction, _confidence(payload.get("confidence"))
    if role == "trader":
        action = str(payload.get("action") or "")
        direction = 1 if action in {"买入", "加仓", "持有"} else -1 if action in {"减仓", "卖出"} else 0
        return direction, _confidence(payload.get("conviction"))
    if role == "risk_manager":
        decision = str(payload.get("decision") or "")
        direction = 1 if decision in {"批准", "调整后批准"} else -1 if decision == "否决" else 0
        return direction, _confidence(payload.get("confidence"))
    return 0, None


def _confidence(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(100.0, number))


def role_calibration(days: int = 365, min_sample: int = 30) -> dict[str, Any]:
    init_db()
    cutoff = (date.today() - timedelta(days=max(1, days))).isoformat()
    with connection() as conn:
        rows = conn.execute(
            """
            SELECT r.run_id, r.d20_return, r.entry_date, m.node, m.payload_json
            FROM agent_reviews r
            JOIN agent_messages m ON m.run_id = r.run_id
            WHERE r.d20_return IS NOT NULL AND r.entry_date >= ?
            ORDER BY r.run_id, m.id
            """,
            (cutoff,),
        ).fetchall()

    # One message per (run, node): use the last round, not every debate turn.
    latest: dict[tuple[int, str], dict[str, Any]] = {}
    for row in rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        latest[(int(row["run_id"]), str(row["node"]))] = {
            "payload": payload,
            "return": float(row["d20_return"]),
            "entry_date": row["entry_date"],
        }

    aggregates: dict[str, dict[str, Any]] = {}
    for (_, role), item in latest.items():
        direction, confidence = _direction(role, item["payload"])
        if direction == 0 or confidence is None:
            continue
        ret = item["return"]
        hit = 1 if (direction > 0 and ret > 0) or (direction < 0 and ret < 0) else 0
        bucket = min(90, int(confidence // 10) * 10)
        role_data = aggregates.setdefault(
            role, {"bins": {}, "n": 0, "hits": 0, "brier": 0.0, "sum_conf": 0.0}
        )
        bin_data = role_data["bins"].setdefault(
            bucket, {"n": 0, "hits": 0, "brier": 0.0, "sum_conf": 0.0}
        )
        error = (confidence / 100.0 - hit) ** 2
        for target in (role_data, bin_data):
            target["n"] += 1
            target["hits"] += hit
            target["brier"] += error
            target["sum_conf"] += confidence

    output: list[dict[str, Any]] = []
    for role, data in aggregates.items():
        n = data["n"]
        if not n:
            continue
        bins = []
        for bucket in sorted(data["bins"]):
            item = data["bins"][bucket]
            bins.append(
                {
                    "bucket": f"{bucket}–{bucket + 9}%",
                    "n": item["n"],
                    "avg_confidence": round(item["sum_conf"] / item["n"], 1),
                    "hit_rate": round(item["hits"] / item["n"] * 100, 1),
                    "brier": round(item["brier"] / item["n"], 4),
                }
            )
        output.append(
            {
                "role": role,
                "label": prompts.ROLE_LABELS.get(role, role),
                "n": n,
                "avg_confidence": round(data["sum_conf"] / n, 1),
                "hit_rate": round(data["hits"] / n * 100, 1),
                "brier": round(data["brier"] / n, 4),
                "reliable": n >= min_sample,
                "bins": bins,
            }
        )
    output.sort(key=lambda item: item["n"], reverse=True)
    return {
        "days": days,
        "min_sample": min_sample,
        "roles": output,
        "note": "只校准有方向的观点；中性/分歧过大不计；样本 <30 只展示、不下结论",
    }
