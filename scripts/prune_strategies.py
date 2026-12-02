"""清理策略库：删除来源 E、同族副本只留「回测效果最好」的一条，并恢复被保留的暂停策略。

    python scripts/prune_strategies.py            # 只看计划（默认 dry-run）
    python scripts/prune_strategies.py --apply    # 执行；先自动备份 SQLite

规则：
* 来源 ``theme``（来源 E）全部删除；
* 按策略日收益相关性（默认 0.8）分族，每族保留**近一年超额最高**的一条，
  其余物理删除（含它的 strategy_runs / strategy_events / strategy_scans）；
* 被保留的暂停策略恢复为 candidate，继续参与观察期；
* 被 paper_books / paper_policies 绑定的策略不删除（避免模拟盘悬空）。

产物：``reports/strategy-prune-<date>.json``（可提交到 git 留档）。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import connection, now_iso  # noqa: E402
from app.strategy import dedupe, store  # noqa: E402

DEPENDENT_TABLES = ("strategy_runs", "strategy_events", "strategy_scans")
PROTECTED_TABLES = ("paper_books", "paper_policies")
CONSIDERED = ("champion", "watch", "candidate", "paused")


def _protected(conn) -> set[str]:
    ids: set[str] = set()
    for table in PROTECTED_TABLES:
        rows = conn.execute(
            f"SELECT DISTINCT strategy_id FROM {table} WHERE strategy_id IS NOT NULL"
        ).fetchall()
        ids.update(str(row[0]) for row in rows)
    return ids


def _items(conn):
    rows = conn.execute(
        "SELECT id, name, status, source, horizon FROM strategies "
        "WHERE status IN ('champion','watch','candidate','paused')"
    ).fetchall()
    items = []
    for row in rows:
        run = conn.execute(
            "SELECT nav_json, metrics_json FROM strategy_runs "
            "WHERE strategy_id = ? AND window = '1y' ORDER BY id DESC LIMIT 1",
            (row["id"],),
        ).fetchone()
        if not run or not run["nav_json"]:
            continue
        metrics = json.loads(run["metrics_json"] or "{}")
        items.append({
            "id": row["id"],
            "name": row["name"],
            "status": row["status"],
            "source": row["source"],
            "horizon": row["horizon"],
            "excess": metrics.get("excess_cagr_pct"),
            "returns": dedupe.returns_of(json.loads(run["nav_json"])),
        })
    return items


def plan(conn, threshold: float) -> dict:
    protected = _protected(conn)
    items = _items(conn)
    theme_rows = conn.execute(
        "SELECT id, name, status, source FROM strategies WHERE source = 'theme' "
        "AND status != 'retired'"
    ).fetchall()
    themes = [{"id": row["id"], "name": row["name"], "status": row["status"],
               "source": "theme", "excess": None} for row in theme_rows]
    theme_ids = {item["id"] for item in themes}
    pool = [item for item in items if item["id"] not in theme_ids]

    groups: list[list[dict]] = []
    for item in pool:
        for group in groups:
            value = dedupe.correlation(group[0]["returns"], item["returns"])
            if value is not None and value >= threshold:
                group.append(item)
                break
        else:
            groups.append([item])

    keep, drop, restore, families = [], [], [], []
    for group in groups:
        group.sort(key=lambda row: (-(row["excess"] if row["excess"] is not None else -999),
                                    dedupe.RANK.get(row["status"], 9), row["id"]))
        keeper = group[0]
        if keeper["status"] == "paused" and keeper["id"] not in {item["id"] for item in restore}:
            restore.append(keeper)
        if len(group) == 1:
            continue
        family = {
            "size": len(group),
            "keep": {"id": keeper["id"], "name": keeper["name"],
                     "status": keeper["status"], "excess": keeper["excess"]},
            "drop": [],
        }
        for other in group[1:]:
            correlation = dedupe.correlation(keeper["returns"], other["returns"])
            entry = {"id": other["id"], "name": other["name"], "status": other["status"],
                     "excess": other["excess"],
                     "correlation": round(correlation or 0, 3)}
            if other["id"] in protected:
                entry["kept"] = "模拟盘绑定，跳过删除"
            else:
                drop.append(other)
            family["drop"].append(entry)
        families.append(family)

    for item in themes:
        if item["id"] in protected:
            continue
        drop.append(item)

    return {
        "threshold": threshold,
        "families": families,
        "keep": [{"id": item["id"], "name": item["name"], "status": item["status"],
                  "excess": item["excess"]} for item in keep],
        "restore": [{"id": item["id"], "name": item["name"], "excess": item["excess"]}
                    for item in restore],
        "drop": [{"id": item["id"], "name": item["name"], "status": item["status"],
                  "source": item["source"], "excess": item["excess"]} for item in drop],
        "themes": [{"id": item["id"], "name": item["name"], "status": item["status"]}
                   for item in themes],
        "protected": sorted(protected),
    }


def apply_plan(data: dict) -> dict:
    deleted = []
    with connection() as conn:
        for item in data["drop"]:
            for table in DEPENDENT_TABLES:
                conn.execute(f'DELETE FROM {table} WHERE strategy_id = ?', (item["id"],))
            conn.execute("DELETE FROM strategies WHERE id = ?", (item["id"],))
            deleted.append(item["id"])

    restored = []
    for item in data["restore"]:
        store.set_status(
            item["id"], "candidate",
            f"同族去重保留：近一年超额 {item['excess']:.2f}% 为该族最高，恢复候选",
        )
        restored.append(item["id"])
    return {"deleted": deleted, "restored": restored}


def main() -> int:
    parser = argparse.ArgumentParser(description="清理策略库（来源 E / 同族副本）")
    parser.add_argument("--apply", action="store_true", help="真正执行；默认只看计划")
    parser.add_argument("--threshold", type=float, default=dedupe.DEFAULT_THRESHOLD)
    args = parser.parse_args()

    with connection() as conn:
        data = plan(conn, args.threshold)

    print(f"阈值 {args.threshold}：删除 {len(data['drop'])} 条，恢复 {len(data['restore'])} 条")
    for family in data["families"]:
        keep = family["keep"]
        print(f"  族（{family['size']}）保留 {keep['id']} 1y={keep['excess']}%"
              f"（{keep['status']}）")
        for item in family["drop"]:
            note = f"  [{item['kept']}]" if item.get("kept") else ""
            print(f"    - {item['id']} 1y={item['excess']}% corr={item['correlation']}{note}")
    for item in data["themes"]:
        print(f"  来源 E：{item['id']}（{item['status']}）删除")
    for item in data["restore"]:
        print(f"  恢复：{item['id']} → candidate（1y={item['excess']}%）")

    if not args.apply:
        print("dry-run：未改动数据库")
        return 0

    backup = PROJECT_ROOT / "data" / f"personaltrading-before-prune-{date.today():%Y%m%d}.db"
    if not backup.exists():
        shutil.copy2(PROJECT_ROOT / "data" / "personaltrading.db", backup)
    print(f"备份：{backup}")

    result = apply_plan(data)

    report = {
        "created_at": now_iso(),
        "threshold": args.threshold,
        "deleted": result["deleted"],
        "restored": result["restored"],
        "plan": data,
    }
    target = PROJECT_ROOT / "reports" / f"strategy-prune-{date.today():%Y-%m-%d}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"删除 {len(result['deleted'])} 条，恢复 {len(result['restored'])} 条；报告 {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
