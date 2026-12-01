"""相关性去重：把「同一份风险的多个副本」标成重复，避免观察期被重复计数。

    python scripts/dedupe.py --dry-run          # 先看有哪些族
    python scripts/dedupe.py --corr 0.9         # 更严的阈值
    python scripts/dedupe.py                    # 执行（多出来的转 paused）

只处理有日净值序列的策略（2026-12-01 之后跑过的回测才会落 nav）。
paused 不是淘汰：条件本身没错，只是重复；随时可以恢复。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import init_db  # noqa: E402
from app.strategy import dedupe  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="策略相关性去重")
    parser.add_argument("--corr", type=float, default=dedupe.DEFAULT_THRESHOLD)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    init_db()
    decisions = dedupe.plan(threshold=args.corr)
    if not decisions:
        print("没有发现相关性 ≥ {:.2f} 的策略族（也可能还没落 nav）".format(args.corr))
        return 0

    for decision in decisions:
        keep = decision["keep"]
        print(f"族（{decision['size']} 条）：保留 {keep['id']}（超额 {keep['excess']}）")
        for item in decision["drop"]:
            print(f"  - {item['id']} {item['name']}（相关 {item['correlation']}）")

    if args.dry_run:
        print("dry-run：没有改动")
        return 0

    changed = dedupe.apply(decisions)
    print(f"已把 {changed} 条转为 paused（相关性去重）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
