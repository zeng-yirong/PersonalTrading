"""自动升降级：看裁决、单人解释、或直接跑一轮。

    python scripts/ladder.py --dry-run            # 只打印本周裁决，不改状态
    python scripts/ladder.py                      # 真正执行（与周度任务第 4 步同一条路径）
    python scripts/ladder.py --explain a14-below-book-repair
    python scripts/ladder.py --history --limit 30

判定规则见 ``backend/app/strategy/ladder.py`` 顶部注释；每次裁决都写
``strategy_decisions``，同一批次重复跑不会重复生效。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import init_db  # noqa: E402
from app.strategy import ladder  # noqa: E402


def _row(item: dict, with_evidence: bool = False) -> str:
    head = f"{item['strategy_id']:<32} {item['horizon']:<5} {item['from_status']:<9}"
    tail = f"{item['action']:<7} {item.get('to_status') or '—':<9} {item['reason_code']}"
    if not with_evidence:
        return f"{head} {tail}"
    evidence = item.get("evidence") or {}
    extra = (f"rank={evidence.get('rank')}/{evidence.get('slots')} "
             f"median={evidence.get('median_return_pct')} "
             f"excess={evidence.get('median_excess_cagr_pct')} "
             f"gate={evidence.get('gate')} prior={evidence.get('prior_gate')} "
             f"weeks={evidence.get('watch_weeks')}")
    return f"{head} {tail}\n    {extra}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="策略自动升降级")
    parser.add_argument("--dry-run", action="store_true", help="只算不写")
    parser.add_argument("--explain", default="", help="只看这条策略的裁决")
    parser.add_argument("--history", action="store_true", help="读台账历史")
    parser.add_argument("--batch", default="", help="按批次日筛选台账")
    parser.add_argument("--limit", type=int, default=30)
    args = parser.parse_args(argv)

    init_db()
    if args.history:
        rows = ladder.decisions(batch_end=args.batch or None, limit=args.limit)
        print(f"台账 {len(rows)} 条")
        for item in rows:
            print(f"{item['batch_end']} {item['strategy_id']:<32} {item['action']:<7} "
                  f"{item['reason_code']:<28} {item['reason']}")
        return 0

    result = ladder.run(apply_changes=not args.dry_run)
    if not result.get("batch_end"):
        print(f"跳过：{result.get('reason')}")
        return 0
    print(f"批次 {result['batch_end']}｜规则 {ladder.RULE_VERSION}｜名额 {ladder.SLOTS}"
          f"｜{'dry-run' if args.dry_run else '已执行'}")
    if result.get("stale"):
        print(f"⚠ {result.get('reason')}：本轮不做任何变更")
    decisions = result.get("decisions") or []
    if args.explain:
        decisions = [item for item in decisions if item["strategy_id"] == args.explain]
        if not decisions:
            print(f"该批次没有 {args.explain} 的成绩（可能没跑回测或已停用）")
            return 1
    for item in sorted(decisions, key=lambda d: (d["action"] == "hold", d["horizon"], d["strategy_id"])):
        print(_row(item, with_evidence=bool(args.explain)))
    counts: dict[str, int] = {}
    for item in decisions:
        counts[item["action"]] = counts.get(item["action"], 0) + 1
    print("裁决合计：" + "｜".join(f"{key} {value}" for key, value in sorted(counts.items())))
    if result.get("changed"):
        print(f"已生效 {len(result['changed'])} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
