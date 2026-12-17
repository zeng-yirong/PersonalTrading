"""从历史横截面批量挖掘策略（P1：一次生成 → 漏斗 → 入池）。

    python scripts/mine_strategies.py --limit 1000 --seed 7            # 完整跑一遍
    python scripts/mine_strategies.py --limit 1000 --dry-run           # 只看漏斗，不入池
    python scripts/mine_strategies.py --limit 300 --no-holdout         # 快速试跑（不跑保留期）

窗口自动切分：保留期（默认最近 6 个月）只做否决检查，不参与生成与调参。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.strategy import mine  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="条件组合挖掘策略")
    parser.add_argument("--limit", type=int, default=1000, help="生成候选数（预检前）")
    parser.add_argument("--seed", type=int, default=7, help="随机种子（可复现）")
    parser.add_argument("--insert-limit", type=int, default=1000, help="候选池总上限（含已有候选）")
    parser.add_argument("--no-holdout", action="store_true", help="不跑保留期否决")
    parser.add_argument("--dry-run", action="store_true", help="只跑漏斗，不入池")
    parser.add_argument("--min-t", type=float, default=2.5,
                        help="每期超额 t 统计量下限（放宽会多收策略，默认 2.5）")
    args = parser.parse_args(argv)

    summary = mine.run(
        limit=args.limit,
        seed=args.seed,
        holdout=not args.no_holdout,
        dry_run=args.dry_run,
        insert_limit=args.insert_limit,
        min_t=args.min_t,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
