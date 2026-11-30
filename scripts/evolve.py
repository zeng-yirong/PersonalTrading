"""Evolution CLI: observe paper books, propose changes, list status.

    python scripts/evolve.py observe
    python scripts/evolve.py propose
    python scripts/evolve.py list
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import init_db  # noqa: E402
from app.evolution import observe, proposals  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="模拟盘经验 → 进化提案")
    parser.add_argument("command", choices=["observe", "propose", "list"])
    args = parser.parse_args()
    init_db()
    if args.command == "observe":
        print(observe.sync())
        return 0
    if args.command == "propose":
        print(proposals.propose())
        return 0
    rows = proposals.list_proposals()
    if not rows:
        print("（暂无提案）")
        return 0
    for row in rows:
        print(
            f"#{row['id']} {row['status']:<11} {row['target']}.{row['target_key']} "
            f"slot={row['slot']} {row['rationale'][:60]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
