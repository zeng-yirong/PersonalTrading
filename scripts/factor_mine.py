"""Run one automated factor-mining batch.

    python scripts/factor_mine.py --source templates --budget 300
    python scripts/factor_mine.py --source gp --budget 300 --seed 7
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.data import store  # noqa: E402
from app.factor import mining, zoo  # noqa: E402


def _date(text: str | None) -> date | None:
    return date.fromisoformat(text) if text else None


def main() -> int:
    parser = argparse.ArgumentParser(description="PersonalTrading 自动因子挖掘")
    parser.add_argument("--source", default="templates", choices=["templates", "gp", "ai"])
    parser.add_argument("--budget", type=int, default=300)
    parser.add_argument("--horizon", type=int, default=20, choices=[1, 2, 5, 10, 20, 60])
    parser.add_argument("--rebalance", type=int, default=20, choices=[5, 10, 20, 60])
    parser.add_argument("--start", help="YYYY-MM-DD")
    parser.add_argument("--end", help="YYYY-MM-DD")
    parser.add_argument("--promote", type=int, default=3)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--batch", help="批次名，默认 source-YYYY-MM-DD")
    args = parser.parse_args()

    store.init_schema()
    result = mining.run_batch(
        source=args.source,
        budget=args.budget,
        horizon=args.horizon,
        rebalance=args.rebalance,
        start=_date(args.start),
        end=_date(args.end),
        promote=args.promote,
        seed=args.seed,
        batch=args.batch,
    )
    stats = result["stats"]
    print(
        f"批次 {result['batch']}｜生成 {stats['generated']}｜评估 {stats['evaluated']}｜"
        f"FDR 接受 {stats['fdr_accept']}｜合格 {stats['qualified']}｜晋级 {stats['promoted']}"
    )
    for item in result["promoted"]:
        print(
            f"  {item['name']}  IS ICIR {item['is_icir']:+.3f} / "
            f"OOS {item['oos_icir']:+.3f}  {item['formula'][:100]}"
        )
    print(f"当前动物园：{zoo.summary()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
