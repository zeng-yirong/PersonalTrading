"""Inspect and manage the factor zoo.

    python scripts/factor_zoo.py list
    python scripts/factor_zoo.py show m_xxxx
    python scripts/factor_zoo.py promote m_xxxx
    python scripts/factor_zoo.py retire m_xxxx
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import init_db  # noqa: E402
from app.factor import zoo  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="PersonalTrading 因子动物园")
    sub = parser.add_subparsers(dest="command", required=True)

    listing = sub.add_parser("list", help="列出因子")
    listing.add_argument("--status", choices=zoo.STATUSES)

    show = sub.add_parser("show", help="查看单个因子")
    show.add_argument("name")

    promote = sub.add_parser("promote", help="晋级到下一状态")
    promote.add_argument("name")
    promote.add_argument("--to", choices=["validated", "watch", "champion"], default="watch")

    retire = sub.add_parser("retire", help="退役")
    retire.add_argument("name")

    watch = sub.add_parser("watch", help="进入模拟观察")
    watch.add_argument("name")
    watch.add_argument("--rebalance", type=int, default=20)
    watch.add_argument("--top", type=int, default=30)

    sub.add_parser("review", help="自动晋级/降级/退役")

    args = parser.parse_args()
    init_db()
    zoo.init_schema()

    if args.command == "list":
        rows = zoo.list_factors(args.status)
        if not rows:
            print("（空）")
            return 0
        for row in rows:
            print(
                f"{row['name']:<16} {row['status']:<10} {row['category']:<8} "
                f"dir={row['direction']:+d} {row['formula_text'][:70]}"
            )
        print(f"\n汇总：{zoo.summary()}")
        return 0

    if args.command == "show":
        row = zoo.get(args.name)
        if row is None:
            print(f"未知因子 {args.name}")
            return 1
        print(f"{row['name']}｜{row['label']}｜{row['status']}｜{row['formula_text']}")
        for item in zoo.metrics(args.name, limit=5):
            print(f"  {item['window']}: {item['metrics']}")
        for item in zoo.events(args.name, limit=5):
            print(f"  event {item['to_status']}: {item['reason']}")
        return 0

    if args.command == "promote":
        zoo.set_status(args.name, args.to, "manual promote", actor="manual")
        print(f"{args.name} → {args.to}")
        return 0

    if args.command == "watch":
        from app.factor import lifecycle

        print(lifecycle.watch(args.name, rebalance=args.rebalance, top_n=args.top))
        return 0

    if args.command == "review":
        from app.factor import lifecycle

        print(lifecycle.review())
        return 0

    zoo.set_status(args.name, "retired", "manual retire", actor="manual")
    print(f"{args.name} → retired")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
