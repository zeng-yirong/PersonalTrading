"""淘汰建议（只建议，不改状态；淘汰开关保持关闭）。

    python scripts/retire_suggest.py              # 列出建议淘汰的策略
    python scripts/retire_suggest.py --all        # 连"数据不足/正常"的一起看
    python scripts/retire_suggest.py --id <id>    # 看单条的判定依据

规则见 `app/strategy/retire_rules.py`：连续 12 周跑输、回撤 ≤-30%、连续 12 批后 25%。
数据不足（<8 周且 <3 批）不下结论。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import init_db  # noqa: E402
from app.strategy import retire_rules  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="淘汰建议（只读）")
    parser.add_argument("--all", action="store_true", help="连没有建议的一起列")
    parser.add_argument("--id", default="", help="只看某一条")
    args = parser.parse_args(argv)

    init_db()
    items = retire_rules.suggest()
    if args.id:
        items = [row for row in items if row["id"] == args.id]
    suggestions = [row for row in items if row["suggest"]]
    print(f"活跃策略 {len(items)} 条，建议淘汰 {len(suggestions)} 条（只建议，未改动）")
    for row in suggestions:
        print(f"  [{row['status']}] {row['id']} {row['name']}")
        for reason in row["reasons"]:
            print(f"    - {reason}")
    if args.all:
        rest = [row for row in items if not row["suggest"]]
        print(f"\n其余 {len(rest)} 条：")
        for row in rest:
            tag = "数据不足" if row["insufficient"] else "正常"
            evidence = row["evidence"]
            print(
                f"  [{row['status']}] {row['id']} {tag}"
                f"（{evidence.get('weeks', 0)} 周 / {evidence.get('batches', 0)} 批）"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
