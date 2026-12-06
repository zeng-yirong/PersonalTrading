"""Daily production factor panel.

    python scripts/factor_daily.py compute --days 1
    python scripts/factor_daily.py compute --days 20 --end 2026-11-30
    python scripts/factor_daily.py backfill --days 1250
    python scripts/factor_daily.py monitor
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.data import store  # noqa: E402
from app.factor import daily, daily_sql  # noqa: E402


def _date(text: str | None) -> date | None:
    return date.fromisoformat(text) if text else None


def main() -> int:
    parser = argparse.ArgumentParser(description="PersonalTrading 日频因子面板")
    sub = parser.add_subparsers(dest="command", required=True)

    compute = sub.add_parser("compute", help="计算并写入最近 N 个交易日")
    compute.add_argument("--days", type=int, default=1)
    compute.add_argument("--end", help="结束日期 YYYY-MM-DD（默认面板最新）")
    compute.add_argument("--factor", help="只算指定因子，逗号分隔")
    compute.add_argument("--legacy", action="store_true", help="走 features.build 旧路径（对照用）")

    backfill = sub.add_parser("backfill", help="回填长历史（按 60 日分块）")
    backfill.add_argument("--days", type=int, default=1250)
    backfill.add_argument("--end", help="结束日期 YYYY-MM-DD")
    backfill.add_argument("--legacy", action="store_true", help="走 features.build 旧路径")

    materialize = sub.add_parser("materialize", help="把动物园因子写入日频面板")
    materialize.add_argument("name")
    materialize.add_argument("--days", type=int, default=1)
    materialize.add_argument("--end", help="结束日期 YYYY-MM-DD")

    sub.add_parser("monitor", help="查看日频面板状态")

    args = parser.parse_args()
    store.init_schema()
    if args.command == "monitor":
        print(daily.monitor())
        return 0
    if args.command == "backfill":
        backend = daily if args.legacy else daily_sql
        print(backend.backfill(days=args.days, end=_date(args.end)))
        return 0
    if args.command == "materialize":
        print(daily.materialize(args.name, days=args.days, end=_date(args.end)))
        return 0

    names = [item.strip() for item in (args.factor or "").split(",") if item.strip()] or None
    result = (
        daily.compute(days=args.days, end=_date(args.end), names=names)
        if args.legacy else daily_sql.compute(days=args.days, end=_date(args.end), names=names)
    )
    print(
        f"写入 {result['rows']} 行 / {len(result['dates'])} 个交易日 / "
        f"{result['symbols']} 只 / 覆盖 {result['coverage'] * 100:.1f}%"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
