"""Export or import a portable strategy library without copying either database."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import settings

DEFAULT = ROOT / "strategy-library" / "snapshot.json"
STRATEGY = (
    "id", "name", "query_json", "params_json", "source", "horizon", "status",
    "created_at", "promoted_at", "retired_at", "watch_since", "invalidation",
)
GRADE = ("end", "budget_mode", "created_at", "results_json")
BATCH = (
    "trade_date", "for_date", "status", "reason", "fingerprint_json", "rule_version",
    "gate_json", "agent_json", "created_at",
)
PICK = ("symbol", "rank", "evidence_json")


def read_recommendations(db):
    columns = ", ".join(BATCH)
    batches = []
    for row in db.execute(f"SELECT id, {columns} FROM pick_batches ORDER BY trade_date"):
        batch = dict(row)
        batch_id = batch.pop("id")
        batch["picks"] = [dict(p) for p in db.execute(
            "SELECT symbol, rank, evidence_json FROM daily_picks WHERE batch_id=? ORDER BY rank",
            (batch_id,),
        )]
        batches.append(batch)
    return batches


def read_snapshot(db):
    columns = ", ".join(STRATEGY)
    rows = [dict(r) for r in db.execute(f"SELECT {columns} FROM strategies ORDER BY id")]
    ids = {r["id"] for r in rows}
    grades = []
    for r in db.execute("""
        SELECT end, budget_mode, created_at, results_json FROM (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY budget_mode ORDER BY end DESC, id DESC) AS rank
            FROM strategy_phase_batches
        ) WHERE rank = 1 ORDER BY budget_mode
    """):
        grade = dict(r)
        grade["results_json"] = json.dumps(
            {key: value for key, value in json.loads(r["results_json"]).items() if key in ids},
            ensure_ascii=False, sort_keys=True,
        )
        grades.append(grade)
    return {"version": 1, "strategies": rows, "grades": grades,
            "recommendations": read_recommendations(db)}


def recommendation_changes(db, batches):
    from datetime import date

    if not isinstance(batches, list):
        raise ValueError("Invalid recommendation collection")
    local = {batch["trade_date"]: batch for batch in read_recommendations(db)}
    seen, new, conflicts = set(), [], []
    for batch in batches:
        if set(batch) != {*BATCH, "picks"} or not isinstance(batch["picks"], list):
            raise ValueError("Invalid recommendation batch")
        day = batch["trade_date"]
        if date.fromisoformat(day).isoformat() != day or day in seen:
            raise ValueError("Invalid or duplicate recommendation date")
        seen.add(day)
        target = batch["for_date"]
        if target is not None and (date.fromisoformat(target).isoformat() != target or target <= day):
            raise ValueError(f"Invalid target date for {day}")
        if batch["status"] not in {"generated", "not_ready"}:
            raise ValueError(f"Invalid batch status for {day}")
        symbols, ranks = set(), set()
        for pick in batch["picks"]:
            if set(pick) != set(PICK):
                raise ValueError(f"Invalid recommendation for {day}")
            symbol, rank = pick["symbol"], pick["rank"]
            evidence = json.loads(pick["evidence_json"])
            if (not isinstance(symbol, str) or not symbol or symbol in symbols
                    or type(rank) is not int or rank <= 0 or rank in ranks
                    or not isinstance(evidence, dict) or evidence.get("symbol") != symbol
                    or evidence.get("rank") != rank):
                raise ValueError(f"Inconsistent recommendation for {day}")
            symbols.add(symbol)
            ranks.add(rank)
        if day not in local:
            new.append(batch)
        elif batch != local[day]:
            conflicts.append(batch)
    return new, conflicts


def write_recommendation(db, batch):
    columns = ", ".join(BATCH)
    updates = ", ".join(f"{key}=excluded.{key}" for key in BATCH if key != "trade_date")
    db.execute(
        f"INSERT INTO pick_batches ({columns}) VALUES ({','.join('?' for _ in BATCH)}) "
        f"ON CONFLICT(trade_date) DO UPDATE SET {updates}, ranking_batch_id=NULL",
        [batch[key] for key in BATCH],
    )
    batch_id = db.execute(
        "SELECT id FROM pick_batches WHERE trade_date=?", (batch["trade_date"],),
    ).fetchone()[0]
    db.execute("DELETE FROM daily_picks WHERE batch_id=?", (batch_id,))
    db.executemany(
        "INSERT INTO daily_picks (batch_id, symbol, rank, evidence_json) VALUES (?, ?, ?, ?)",
        [(batch_id, *(p[key] for key in PICK)) for p in batch["picks"]],
    )


def import_snapshot(db, payload, *, apply=False, overwrite=False):
    if type(payload.get("version")) is not int or payload["version"] != 1:
        raise ValueError("Unsupported snapshot version")
    rows, grades = payload["strategies"], payload["grades"]
    if not isinstance(rows, list) or not isinstance(grades, list):
        raise ValueError("Invalid snapshot collections")
    ids = set()
    for row in rows:
        if set(row) != set(STRATEGY) or not isinstance(row["id"], str) or not row["id"] or row["id"] in ids:
            raise ValueError("Invalid or duplicate strategy")
        ids.add(row["id"])
        if not isinstance(json.loads(row["query_json"]), dict) or not isinstance(json.loads(row["params_json"] or "{}"), dict):
            raise ValueError(f"Invalid query or parameters: {row['id']}")
    for grade in grades:
        if set(grade) != set(GRADE):
            raise ValueError("Invalid rating batch")
        results = json.loads(grade["results_json"])
        if not isinstance(results, dict) or not results.keys() <= ids:
            raise ValueError("Rating batch references an unknown strategy")

    columns = ", ".join(STRATEGY)
    existing = {r["id"]: dict(r) for r in db.execute(f"SELECT {columns} FROM strategies")}
    new = [r for r in rows if r["id"] not in existing]
    conflicts = [r for r in rows if r["id"] in existing and r != existing[r["id"]]]
    new_picks, pick_conflicts = recommendation_changes(db, payload.get("recommendations", []))
    if (conflicts or pick_conflicts) and apply and not overwrite:
        details = [r["id"] for r in conflicts] + [b["trade_date"] for b in pick_conflicts]
        raise ValueError("Local conflicts: " + ", ".join(details) + ". Review before using --overwrite.")

    # A newer local batch wins. On the same date, timestamp breaks ties.
    # Store source data without reusing IDs from another database.
    pending = []
    for grade in grades:
        current = db.execute(
            "SELECT end, created_at FROM strategy_phase_batches WHERE budget_mode=? "
            "ORDER BY end DESC, created_at DESC LIMIT 1", (grade["budget_mode"],),
        ).fetchone()
        if current is None or (grade["end"], grade["created_at"]) > tuple(current):
            pending.append(grade)
    plan = {"new": [r["id"] for r in new], "conflicts": [r["id"] for r in conflicts],
            "local_only": sorted(existing.keys() - ids), "new_grade_batches": len(pending),
            "new_recommendation_dates": [b["trade_date"] for b in new_picks],
            "recommendation_conflicts": [b["trade_date"] for b in pick_conflicts]}
    if apply:
        updates = ", ".join(f"{key}=excluded.{key}" for key in STRATEGY if key != "id")
        db.executemany(
            f"INSERT INTO strategies ({columns}) VALUES ({','.join('?' for _ in STRATEGY)}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}",
            [tuple(row[key] for key in STRATEGY) for row in new + conflicts],
        )
        db.executemany(
            f"INSERT INTO strategy_phase_batches ({', '.join(GRADE)}) VALUES (?, ?, ?, ?)",
            [tuple(row[key] for key in GRADE) for row in pending],
        )
        for batch in new_picks + pick_conflicts:
            write_recommendation(db, batch)
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("export", "import"))
    parser.add_argument("--file", type=Path, default=DEFAULT)
    parser.add_argument("--apply", action="store_true", help="Write changes; import defaults to preview")
    parser.add_argument("--overwrite", action="store_true", help="Allow overwriting conflicting strategy fields")
    args = parser.parse_args()
    path = Path(settings.database_path).resolve()
    if args.action == "import" and args.apply and not path.exists():
        from app.db import init_db
        init_db()
    mode = "rw" if args.action == "import" and args.apply else "ro"
    with closing(sqlite3.connect(path.as_uri() + f"?mode={mode}", uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if mode == "rw" else "BEGIN")
        if args.action == "export":
            payload = read_snapshot(db)
            if not payload["strategies"]:
                raise ValueError("Refusing to export an empty strategy library")
            args.file.parent.mkdir(parents=True, exist_ok=True)
            args.file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"{args.file}: {len(payload['strategies'])} strategies, {len(payload['grades'])} rating batches, "
                  f"{len(payload['recommendations'])} recommendation batches")
        else:
            payload = json.loads(args.file.read_text(encoding="utf-8"))
            print(json.dumps(import_snapshot(db, payload, apply=args.apply, overwrite=args.overwrite),
                             ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
