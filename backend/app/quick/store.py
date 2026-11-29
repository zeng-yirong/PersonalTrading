"""Persistence and T+5 / T+20 scoring for quick-mode forecasts."""

from __future__ import annotations

import json
from typing import Any, Optional

from app.data import store as market_store
from app.db import connection, init_db, now_iso

HORIZON_DAYS = {"T+5": 5, "T+20": 20}
HORIZON_THRESHOLDS = {"T+5": 1.5, "T+20": 3.0}


def _ensure() -> None:
    init_db()


def save(diagnosis: dict[str, Any]) -> dict[str, int]:
    """Persist both horizons; re-running the same panel date is idempotent."""
    _ensure()
    payload = json.dumps(diagnosis, ensure_ascii=False, default=str)
    ids: dict[str, int] = {}
    with connection() as conn:
        for horizon, key in (("T+5", "t5"), ("T+20", "t20")):
            block = diagnosis["scenarios"][key]
            probabilities = block["probabilities"]
            if sum(probabilities.values()) == 0:
                # Data-insufficient diagnoses are shown in the card but should
                # not enter the scoreable ledger.
                continue
            conn.execute(
                """
                INSERT INTO quick_forecasts(
                    symbol, name, as_of, close, stage, stage_label, stage_confidence,
                    horizon, prob_up, prob_flat, prob_down, bias, engine_version,
                    payload_json, created_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, as_of, horizon, engine_version) DO UPDATE SET
                    name=excluded.name,
                    close=excluded.close,
                    stage=excluded.stage,
                    stage_label=excluded.stage_label,
                    stage_confidence=excluded.stage_confidence,
                    prob_up=excluded.prob_up,
                    prob_flat=excluded.prob_flat,
                    prob_down=excluded.prob_down,
                    bias=excluded.bias,
                    payload_json=excluded.payload_json,
                    created_at=excluded.created_at
                """,
                (
                    diagnosis["symbol"],
                    diagnosis.get("name"),
                    diagnosis["as_of"],
                    diagnosis.get("close"),
                    diagnosis["stage"]["key"],
                    diagnosis["stage"]["label"],
                    diagnosis["stage"]["confidence"],
                    horizon,
                    probabilities["up"],
                    probabilities["flat"],
                    probabilities["down"],
                    diagnosis.get("direction_score"),
                    diagnosis["engine_version"],
                    payload,
                    now_iso(),
                ),
            )
            row = conn.execute(
                "SELECT id FROM quick_forecasts WHERE symbol=? AND as_of=? AND horizon=? "
                "AND engine_version=?",
                (
                    diagnosis["symbol"],
                    diagnosis["as_of"],
                    horizon,
                    diagnosis["engine_version"],
                ),
            ).fetchone()
            if row:
                ids[horizon] = int(row[0])
    return ids


def _trade_dates() -> list[str]:
    with market_store.session(read_only=True) as conn:
        rows = conn.execute(
            "SELECT DISTINCT trade_date FROM daily ORDER BY trade_date"
        ).fetchall()
    return [str(row[0])[:10] for row in rows if row[0]]


def _close_on(symbol: str, day: str) -> Optional[float]:
    with market_store.session(read_only=True) as conn:
        row = conn.execute(
            "SELECT close FROM daily WHERE symbol = ? AND trade_date = ?",
            [symbol, day],
        ).fetchone()
    return float(row[0]) if row and row[0] is not None else None


def review(limit: int = 2000) -> dict[str, Any]:
    """Score every forecast whose T+5 / T+20 date is now available."""
    _ensure()
    dates = _trade_dates()
    if not dates:
        return stats()
    index = {day: position for position, day in enumerate(dates)}
    latest = dates[-1]
    with connection() as conn:
        rows = conn.execute(
            """
            SELECT f.* FROM quick_forecasts f
            LEFT JOIN quick_reviews r ON r.forecast_id = f.id
            WHERE r.forecast_id IS NULL
            ORDER BY f.id
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    for row in rows:
        horizon = str(row["horizon"])
        days = HORIZON_DAYS.get(horizon)
        position = index.get(str(row["as_of"]))
        if days is None or position is None or position + days >= len(dates):
            continue
        eval_day = dates[position + days]
        if eval_day > latest:
            continue
        entry = row["close"]
        exit_price = _close_on(str(row["symbol"]), eval_day)
        if entry in (None, 0) or exit_price is None:
            continue
        ret = (float(exit_price) / float(entry) - 1.0) * 100.0
        threshold = HORIZON_THRESHOLDS[horizon]
        outcome = "up" if ret > threshold else "down" if ret < -threshold else "flat"
        probabilities = {
            "up": int(row["prob_up"] or 0),
            "flat": int(row["prob_flat"] or 0),
            "down": int(row["prob_down"] or 0),
        }
        if sum(probabilities.values()) == 0:
            continue
        hit = 1 if max(probabilities, key=probabilities.get) == outcome else 0
        brier = sum(
            (probabilities[item] / 100.0 - (1.0 if item == outcome else 0.0)) ** 2
            for item in ("up", "flat", "down")
        )
        with connection() as conn:
            conn.execute(
                """
                INSERT INTO quick_reviews(
                    forecast_id, symbol, horizon, as_of, entry_price, eval_date,
                    eval_price, ret_pct, outcome, hit, brier, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(forecast_id) DO UPDATE SET
                    eval_date=excluded.eval_date,
                    eval_price=excluded.eval_price,
                    ret_pct=excluded.ret_pct,
                    outcome=excluded.outcome,
                    hit=excluded.hit,
                    brier=excluded.brier,
                    updated_at=excluded.updated_at
                """,
                (
                    row["id"],
                    row["symbol"],
                    horizon,
                    row["as_of"],
                    entry,
                    eval_day,
                    exit_price,
                    round(ret, 2),
                    outcome,
                    hit,
                    round(brier, 4),
                    now_iso(),
                ),
            )
    return stats()


def stats() -> dict[str, Any]:
    _ensure()
    with connection() as conn:
        total = int(conn.execute("SELECT COUNT(*) FROM quick_forecasts").fetchone()[0] or 0)
        reviewed = int(conn.execute("SELECT COUNT(*) FROM quick_reviews").fetchone()[0] or 0)
        row = conn.execute(
            "SELECT SUM(hit), AVG(brier) FROM quick_reviews"
        ).fetchone()
        by_stage = conn.execute(
            """
            SELECT f.stage_label, COUNT(*) AS n, SUM(r.hit) AS hits, AVG(r.brier) AS brier
            FROM quick_reviews r JOIN quick_forecasts f ON f.id = r.forecast_id
            GROUP BY f.stage_label ORDER BY n DESC
            """
        ).fetchall()
    hits = int(row[0] or 0) if row else 0
    brier = float(row[1]) if row and row[1] is not None else None
    return {
        "total": total,
        "reviewed": reviewed,
        "pending": max(0, total - reviewed),
        "accuracy": round(hits / reviewed * 100, 1) if reviewed else None,
        "brier": round(brier, 4) if brier is not None else None,
        "by_stage": [
            {
                "stage": item[0],
                "n": int(item[1] or 0),
                "accuracy": round((item[2] or 0) / item[1] * 100, 1) if item[1] else None,
                "brier": round(item[3], 4) if item[3] is not None else None,
            }
            for item in by_stage
        ],
        "note": "样本 < 30 条只展示、不下结论",
    }


def history(symbol: str, limit: int = 20) -> list[dict[str, Any]]:
    _ensure()
    with connection() as conn:
        rows = conn.execute(
            """
            SELECT f.id, f.symbol, f.name, f.as_of, f.close, f.stage, f.stage_label,
                   f.stage_confidence, f.horizon, f.prob_up, f.prob_flat, f.prob_down,
                   f.created_at, r.outcome, r.hit, r.ret_pct, r.brier
            FROM quick_forecasts f
            LEFT JOIN quick_reviews r ON r.forecast_id = f.id
            WHERE f.symbol = ?
            ORDER BY f.as_of DESC, f.id DESC LIMIT ?
            """,
            (symbol, limit),
        ).fetchall()
    return [dict(row) for row in rows]
