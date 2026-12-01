"""周度自动生成（周六跑完重跑之后接着做）：生成 → 回测 → 过门槛转观察 → 去重。

    python scripts/weekly_cycle.py                # 完整一轮（重跑 + 生成 + 回测 + 去重）
    python scripts/weekly_cycle.py --no-rerun     # 只做生成/回测/去重
    python scripts/weekly_cycle.py --n 3 --dry-run

约束（写死在代码里）：

* **只跑 B（因子组合）**：0 token、可复现、按固定顺序枚举，重复跑不会漂；
* 每周最多 5 条；候选池超过 ``MAX_CANDIDATES`` 时**本周不生成**（防无限膨胀）；
* 生成后**自动去重**：日收益相关 ≥0.8 的族只留一条，其余转 paused；
* 过门槛自动转 watch（观察 8 周），但**绝不自动转 champion**。
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from app.db import init_db  # noqa: E402
from app.strategy import dedupe, generator, lifecycle, retire_rules, store  # noqa: E402

MAX_CANDIDATES = 80
WEEKLY_LIMIT = 5


def _counts() -> dict[str, int]:
    return {status: len(store.list_strategies(status)) for status in ("champion", "watch", "candidate")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="周度：重跑 + 生成 + 回测 + 去重")
    parser.add_argument("--n", type=int, default=WEEKLY_LIMIT, help="本周生成条数（上限 5）")
    parser.add_argument("--no-rerun", action="store_true", help="跳过既有策略的全量重跑")
    parser.add_argument("--dry-run", action="store_true", help="只看计划，不动库")
    args = parser.parse_args(argv)
    args.n = max(1, min(args.n, WEEKLY_LIMIT))

    init_db()
    before = _counts()
    print(f"起始：正式 {before['champion']} / 观察 {before['watch']} / 候选 {before['candidate']}")

    if not args.no_rerun:
        if args.dry_run:
            print("[计划] 重跑冠军+观察+模板（约 10–12 分钟）")
        else:
            import preset_backtest

            print("── 1/3 重跑既有策略 ──")
            preset_backtest.main([])

    if before["candidate"] >= MAX_CANDIDATES:
        print(f"候选池已到 {before['candidate']} 条（上限 {MAX_CANDIDATES}），本周不生成新策略")
        return 0

    # 只挑库里还没有的组合：否则每周都会拿到同一批（枚举顺序固定）
    pool = generator.from_factors(limit=400)
    items = [item for item in pool if store.get(item['id']) is None][: args.n]
    if not items:
        print('本周没有新的因子组合可生成（84 个组合已全部入库），跳过')
        return 0
    if args.dry_run:
        print(f"[计划] 生成 {len(items)} 条 → 回测 → 过门槛转观察 → 去重")
        for item in items:
            print(f"  {item['id']}  {item['name']}")
        return 0

    print(f"── 2/3 生成并回测 {len(items)} 条 ──")
    written = generator.insert(items, batch=f"weekly-{date.today():%Y-%m-%d}")
    print(f"新入库 {written} 条（已存在跳过 {len(items) - written}）")
    results = generator.backtest([item for item in items if store.get(item["id"])])
    passed = 0
    for row in results:
        if "error" in row:
            print(f"  回测失败 {row['id']}：{str(row['error'])[:60]}")
            continue
        metrics = row["metrics"]
        ok = row["gate"]["passed"]
        print(
            f"  {row['id']} 超额 {metrics['excess_cagr_pct']:+.1f}% "
            f"回撤 {metrics['max_drawdown_pct']:.1f}% {'PASS' if ok else 'FAIL'}"
        )
        if ok:
            passed += 1
            try:
                store.set_status(row["id"], "watch", "周度生成过门槛：" + "；".join(
                    check["label"] for check in row["gate"]["checks"]
                ))
            except store.StrategyError as exc:
                print(f"    晋级失败：{exc}")
    print(f"过门槛转观察：{passed} 条")

    print("── 3/4 自动更新（晋级/降级）──")
    update = lifecycle.run()
    for row in update["promoted"]:
        print(f"  晋级 {row['id']} {row.get('name') or ''}（观察 {row['weeks']} 周）")
    for row in update["demoted"]:
        print(f"  降级 {row['id']} {row.get('name') or ''}：{row['why']}")
    if update["waiting"]:
        print(f"  观察中未满 8 周：{len(update['waiting'])} 条")
    print(f"晋级 {len(update['promoted'])} 条 / 降级 {len(update['demoted'])} 条")

    print("── 4/5 相关性去重 ──")
    decisions = dedupe.plan()
    if not decisions:
        print("没有发现 ≥0.8 的相关族")
    else:
        for decision in decisions:
            print(f"  族（{decision['size']}）保留 {decision['keep']['id']}，其余 {len(decision['drop'])} 条转 paused")
        changed = dedupe.apply(decisions)
        print(f"去重后转 paused：{changed} 条")

    print("── 5/5 淘汰建议（只建议，不改状态）──")
    judged = retire_rules.suggest()
    hits = [row for row in judged if row["suggest"]]
    print(f"建议淘汰 {len(hits)} 条（活跃 {len(judged)} 条）")
    for row in hits:
        print(f"  [{row['status']}] {row['id']} {row['name']}：{'；'.join(row['reasons'])}")

    after = _counts()
    print(f"结束：正式 {after['champion']} / 观察 {after['watch']} / 候选 {after['candidate']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
