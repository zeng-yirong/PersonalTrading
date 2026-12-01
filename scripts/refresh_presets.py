"""重跑策略库里收益最高的 10 条，并更新选股页预设。

    python scripts/refresh_presets.py            # 回测前 10 并打印新预设
    python scripts/refresh_presets.py --top 20   # 多跑几条再来排

预设 = 活跃策略中「近一年区间收益」最高的 10 条（`total_return_pct` 降序，同分看超额）。
回测只跑 1 年窗口，够回答"现在谁收益最高"；2 年窗口由周六任务负责。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import init_db  # noqa: E402
from app.strategy import refresh, top_presets  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="刷新预设策略（收益前 10）")
    parser.add_argument("--top", type=int, default=10, help="先回测前 N 条再取前 10")
    parser.add_argument("--dry-run", action="store_true", help="只打印当前前 10，不回测")
    args = parser.parse_args(argv)

    init_db()
    current = top_presets.top(limit=args.top)
    print(f"当前收益前 {len(current)} 条：")
    for row in current:
        print(f"  {row['label'][:26]:<28} 收益 {row['total_return_pct']:+.2f}%")
    if args.dry_run:
        return 0

    print("\n逐条重跑 1 年窗口…")
    outcome = refresh.refresh(limit=args.top)
    for row in outcome["refreshed"]:
        print(
            f"  {row['name'][:26]:<28} 收益 {row['total_return_pct']:+.2f}% "
            f"超额 {row['excess_cagr_pct']:+.2f}%"
        )
    for row in outcome["failed"]:
        print(f"  {row['id']} 回测失败：{row['error']}")

    final = top_presets.describe()
    print(f"\n更新后的预设（来源 {final['source']}）：")
    for index, item in enumerate(final["presets"], start=1):
        print(
            f"  {index:>2}. {item['label'][:30]:<32} {item.get('status')} "
            f"收益 {item.get('total_return_pct', 0):+.2f}%"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
