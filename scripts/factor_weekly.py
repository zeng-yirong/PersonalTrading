"""Weekly factor-mining batch: templates + GP, then automatic lifecycle review.

    python scripts/factor_weekly.py
    python scripts/factor_weekly.py --budget 500 --no-gp
    python scripts/factor_weekly.py --dry-run

Schedule it for Saturday after the market data is refreshed. It never asks for
human approval; every promotion/demotion is written to ``factor_events``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.data import store  # noqa: E402
from app.factor import lifecycle, mining, zoo  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="PersonalTrading 周度因子挖掘")
    parser.add_argument("--budget", type=int, default=300)
    parser.add_argument("--gp-budget", type=int, default=100)
    parser.add_argument("--no-gp", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.dry_run:
        print(
            f"[计划] templates={args.budget} / gp={0 if args.no_gp else args.gp_budget} / "
            "然后 lifecycle.review"
        )
        return 0

    store.init_schema()
    zoo.init_schema()
    results = []
    for source, budget in (("templates", args.budget), ("gp", args.gp_budget)):
        if source == "gp" and args.no_gp:
            continue
        result = mining.run_batch(source=source, budget=budget, promote=2)
        results.append(result)
        print(
            f"{source}: 生成 {result['stats']['generated']} / "
            f"评估 {result['stats']['evaluated']} / 晋级 {result['stats']['promoted']}"
        )

    print(f"review: {lifecycle.review()}")
    print(f"动物园：{zoo.summary()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
