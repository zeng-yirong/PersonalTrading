"""Backtest a pure factor portfolio at monthly/weekly rebalance.

    python scripts/factor_backtest.py --factor m_mom20 --rebalance 20 --top 30
    python scripts/factor_backtest.py --factor m_mom20,m_lowvol20 --composite
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.data import store  # noqa: E402
from app.factor import portfolio, zoo  # noqa: E402


def _date(text: str | None) -> date | None:
    return date.fromisoformat(text) if text else None


def main() -> int:
    parser = argparse.ArgumentParser(description="PersonalTrading 因子组合回测")
    parser.add_argument("--factor", required=True, help="逗号分隔；多个时必须 --composite")
    parser.add_argument("--rebalance", type=int, default=20, choices=[5, 10, 20, 60])
    parser.add_argument("--top", type=int, default=30)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--cost-bps", type=float, default=20.0)
    parser.add_argument("--composite", action="store_true")
    parser.add_argument("--no-persist", action="store_true")
    args = parser.parse_args()

    names = [item.strip() for item in args.factor.split(",") if item.strip()]
    if len(names) > 1 and not args.composite:
        parser.error("多个因子请加 --composite")
    store.init_schema()
    zoo.init_schema()
    result = portfolio.backtest(
        names,
        rebalance=args.rebalance,
        top_n=args.top,
        start=_date(args.start),
        end=_date(args.end),
        cost_bps=args.cost_bps,
        composite=args.composite,
        persist=not args.no_persist,
    )
    print(json.dumps(result["metrics"], ensure_ascii=False, indent=2))
    print(f"期末净值 {result['equity'][-1]:.4f}｜期数 {len(result['period_returns'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
