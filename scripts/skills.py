"""技能版本 / 留出评估 / 晋级留档的只读管理 CLI。

    python scripts/skills.py versions
    python scripts/skills.py runs
    python scripts/skills.py audit --run 3
    python scripts/skills.py archive --run 3
    python scripts/skills.py releases

不调用模型、不写数据库、不改正式指针。``archive`` 只写
``reports/skill-releases/`` 下的 JSON + Markdown。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import connection  # noqa: E402
from app.skills import holdout, registry, tournament  # noqa: E402


def _rows(sql: str, params: tuple = ()) -> list[dict]:
    with connection() as db:
        return [dict(row) for row in db.execute(sql, params).fetchall()]


def _versions() -> list[dict]:
    return _rows(
        "SELECT skill_id,version,parent,blocked,proposal IS NOT NULL AS has_proposal "
        "FROM skill_versions ORDER BY skill_id,version"
    )


def _runs() -> list[dict]:
    return _rows(
        "SELECT id,skill_id,baseline,challenger,state,started,calls FROM skill_runs "
        "ORDER BY id DESC LIMIT 100"
    )


def _releases() -> list[dict]:
    return _rows(
        "SELECT id,skill_id,old_version,new_version,action,reason,created FROM skill_releases "
        "ORDER BY id DESC LIMIT 100"
    )


def _print_audit(result: dict) -> None:
    print(f"run {result['run_id']}：{result['status']}")
    for item in result.get("checks") or []:
        mark = "✅" if item["ok"] is True else "❌" if item["ok"] is False else "—"
        print(f"  {mark} {item['name']}  {item.get('detail') or ''}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="技能留出评估与晋级留档")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("versions")
    sub.add_parser("runs")
    sub.add_parser("releases")
    audit = sub.add_parser("audit")
    audit.add_argument("--run", type=int, required=True)
    audit.add_argument("--json", action="store_true")
    archive = sub.add_parser("archive")
    archive.add_argument("--run", type=int, required=True)
    archive.add_argument("--output", default="")
    archive.add_argument("--json", action="store_true")
    tour = sub.add_parser("tournament")
    tour.add_argument("--skill", default="strategy-compose")
    tour.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    registry.install()
    if args.action == "versions":
        print(json.dumps(_versions(), ensure_ascii=False, indent=2))
        return 0
    if args.action == "runs":
        print(json.dumps(_runs(), ensure_ascii=False, indent=2))
        return 0
    if args.action == "releases":
        print(json.dumps(_releases(), ensure_ascii=False, indent=2))
        return 0
    if args.action == "audit":
        result = holdout.audit_run(args.run)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            _print_audit(result)
        return 0 if result.get("ok") else 1
    if args.action == "tournament":
        result = tournament.standings(args.skill)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        champion = result.get("champion") or {}
        print(f"{args.skill}：champion {champion.get('label') or '—'}")
        for item in result["challengers"]:
            print(
                "  challenger {}：{}，裁决 {}，run {}".format(
                    item["version"], item["state"], item["decision"] or "—",
                    item["run_id"] or "—",
                )
            )
        print(
            "名额：champion {}/{}，challenger {}/{}".format(
                result["used"]["champion"], result["slots"]["champion"],
                result["used"]["challenger"], result["slots"]["challenger"],
            )
        )
        if result["overflow"]:
            print(f"  超额 {len(result['overflow'])} 个历史挑战版留在审计表，不占赛程")
        return 0
    if args.action == "archive":
        output = Path(args.output) if args.output else None
        result = holdout.archive_run(args.run, output)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"已写入 {result['json']}")
            print(f"已写入 {result['markdown']}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
