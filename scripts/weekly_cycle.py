"""周度策略周期（周六 09:00）：重跑 → 多来源生成 → 回测 → 自动更新 → 去重 → 淘汰建议。

    python scripts/weekly_cycle.py                # 完整一轮
    python scripts/weekly_cycle.py --no-rerun     # 只做生成/回测/更新/去重
    python scripts/weekly_cycle.py --dry-run
    python scripts/weekly_cycle.py --sources factor_combo,ai

六个来源里的四个自动跑（A 靠人工、E 已下线）：

* **B 因子组合**：实时分位切点，3 条；
* **C 参数邻域**：拿本周最好的观察策略做阈值/周期邻域，2 条；
* **D 反向画像**：拿最好的观察/正式策略做多期画像，1 条；
* **F AI 自构建**：2 条（**允许不可复现**，靠 hash 去重 + 门槛 + 人工复核兜底）。

硬约束：每周新增 ≤8 条；候选池 ≥1000 时不生成；F 的 token 记入 `ai_generations`。
另含一步「1c 条件挖掘（自动）」：调用 `strategy.mine.run` 做一批条件组合搜索（≤1000 条候选、t≥1.5、保留期否决），在 1b 稳定性刷新之前入池，使新 mined 策略当轮就有相位成绩。`--no-mining` 可跳过。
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
from app.strategy import dedupe, generator, ladder, lifecycle, retire_rules, store  # noqa: E402

MAX_CANDIDATES = 1000
WEEKLY_LIMIT = 8
WEEKLY_MINING_LIMIT = 1000      # 每周自动条件挖掘生成的候选数
WEEKLY_MINING_MIN_T = 1.5       # 自动条件挖掘的 t 门槛（与放宽后的实验一致）


def _counts() -> dict[str, int]:
    return {status: len(store.list_strategies(status)) for status in ("champion", "watch", "candidate")}


def _best_active() -> list[dict]:
    """活跃策略按近一年超额排序（champion 优先），用于 C/D 的父策略。"""
    rows = []
    for status in ("champion", "watch"):
        for item in store.list_strategies(status):
            enriched = store.with_metrics(item)
            rows.append(
                {
                    "item": item,
                    "excess": ((enriched.get("year1") or {}).get("excess_cagr_pct") or -999),
                }
            )
    rows.sort(key=lambda row: (row["item"]["status"] != "champion", -row["excess"]))
    return rows


def _generate(sources: set[str], batch: str, *, use_compose_skill: bool = True) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()

    def take(candidates: list[dict], quota: int) -> None:
        added = 0
        for item in candidates:
            if added >= quota:
                return
            if item["id"] in seen or store.get(item["id"]):
                continue
            seen.add(item["id"])
            items.append(item)
            added += 1

    if "factor_combo" in sources:
        live = generator.live_quantiles()
        pool = generator.from_factors(limit=400, quantiles=live)
        take(pool, 3)
        print(f"  B 因子组合：实时分位 {'有' if live else '无（回落写死切点）'}")

    parents = _best_active()
    if "neighbourhood" in sources and parents:
        take(generator.neighbourhood(parents[0]["item"]), 2)
        print(f"  C 参数邻域：父策略 {parents[0]['item']['id']}")

    if "profile" in sources and parents:
        for parent in parents[:5]:
            try:
                take([generator.profile_query(parent["item"], periods=3)], 1)
                print(f"  D 反向画像：父策略 {parent['item']['id']}")
                break
            except ValueError:
                continue
        else:
            print("  D 反向画像：跳过（前 5 条都没有落库的每期持仓）")

    if "ai" in sources:
        try:
            import generate as generate_cli

            take(generator.from_ai(
                generate_cli._ai_composer("", use_skill=use_compose_skill), limit=2,
            ), 2)
            print("  F AI 自构建：已请求模型")
        except SystemExit as exc:
            print(f"  F AI 自构建：跳过（{exc}）")
        except Exception as exc:  # noqa: BLE001 - 模型/网络问题不该打断周度任务
            print(f"  F AI 自构建：跳过（{type(exc).__name__}: {exc}）")

    # 注意：这里**只生成、不入库**。入库放在 main 里、dry-run 之后，
    # 否则 --dry-run 也会往库里塞数据（踩过：dry-run 插了 4 条）。
    for item in items:
        item["_batch"] = batch
    return items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="周度：重跑 + 多来源生成 + 回测 + 更新 + 去重")
    parser.add_argument("--n", type=int, default=WEEKLY_LIMIT, help="本周生成上限（≤8）")
    parser.add_argument("--no-rerun", action="store_true", help="跳过既有策略的全量重跑")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--compose-skill", "--with-compose-skill", dest="with_compose_skill",
                        action=argparse.BooleanOptionalAction, default=True,
                        help="F 默认使用 strategy-compose；用 --no-compose-skill 关闭")
    parser.add_argument(
        "--sources", default="factor_combo,neighbourhood,profile,ai",
        help="逗号分隔：factor_combo,neighbourhood,profile,ai",
    )
    parser.add_argument("--mining-limit", type=int, default=WEEKLY_MINING_LIMIT,
                        help="自动条件挖掘每轮生成多少条候选（默认 1000）")
    parser.add_argument("--mining-min-t", type=float, default=WEEKLY_MINING_MIN_T,
                        help="自动条件挖掘的 t 门槛（默认 1.5）")
    parser.add_argument("--no-mining", action="store_true", help="跳过自动条件挖掘")
    args = parser.parse_args(argv)
    sources = {s.strip() for s in args.sources.split(",") if s.strip()}
    cap = max(1, min(args.n, WEEKLY_LIMIT))

    init_db()
    before = _counts()
    print(f"起始：正式 {before['champion']} / 观察 {before['watch']} / 候选 {before['candidate']}")

    if not args.no_rerun:
        if args.dry_run:
            print("[计划] 重跑冠军+观察+模板（约 10–12 分钟）")
        else:
            import preset_backtest

            print("── 1/6 重跑既有策略 ──")
            preset_backtest.main([])

    if not args.no_mining:
        print("── 1c/6 条件挖掘（自动）──")
        if args.dry_run:
            print(f"[计划] 条件挖掘 limit={args.mining_limit}、min_t={args.mining_min_t}、保留期否决、不入池")
        else:
            from app.strategy import mine

            try:
                outcome = mine.run(
                    limit=args.mining_limit,
                    seed=int(date.today().strftime("%Y%m%d")),
                    min_t=args.mining_min_t,
                    insert_limit=MAX_CANDIDATES,
                )
                print(
                    f"  尝试 {outcome['attempted']} → 候选 {outcome['prefiltered']} "
                    f"→ 门槛 {outcome['gate_passed']} → 保留期 {outcome['holdout_passed']} "
                    f"→ 邻域 {outcome['neighbor_passed']} → 多重检验 {outcome['multiple_passed']} "
                    f"→ 入池 {outcome['inserted']}（{outcome['elapsed_s']}s）"
                )
            except Exception as exc:  # noqa: BLE001 - 挖掘失败不阻断周度其余步骤
                print(f"  条件挖掘失败（继续其余步骤）：{type(exc).__name__}: {exc}")

    print("── 1b/6 刷新预设（重跑收益前 10）──")
    if args.dry_run:
        print("[计划] 重跑当前收益前 10，再据此更新选股页预设")
    else:
        import refresh_presets

        refresh_presets.main(["--top", "10"])

    candidate_now = len(store.list_strategies("candidate"))
    if candidate_now >= MAX_CANDIDATES:
        print(f"候选池已到 {candidate_now} 条（上限 {MAX_CANDIDATES}），本周不生成")
        items: list[dict] = []
    else:
        print("── 2/6 多来源生成 ──")
        batch = f"weekly-{date.today():%Y-%m-%d}"
        items = _generate(sources, batch=batch, use_compose_skill=args.with_compose_skill)[:cap]
        for item in items:
            item.setdefault("_batch", batch)
        print(f"共生成 {len(items)} 条")

    if args.dry_run:
        for item in items:
            print(f"  {item['id']}  [{item['provenance']['origin']}] {item['name']}")
        print("dry-run：没有改动")
        return 0

    if items:
        generator.insert(items, batch=batch)

    results = generator.backtest(items) if items else []
    print("── 3/6 回测 ──")
    passed = 0
    for row in results:
        if "error" in row:
            print(f"  {row['id']} 回测失败：{str(row['error'])[:60]}")
            continue
        metrics = row["metrics"]
        ok = row["gate"]["passed"]
        print(
            f"  {row['id']} 超额 {metrics['excess_cagr_pct']:+.1f}% "
            f"回撤 {metrics['max_drawdown_pct']:.1f}% {'PASS' if ok else 'FAIL'}"
        )
        # 与「全量回测 / 手动回测」同一条规则：门槛 + 超额 > 10% 才进观察
        if lifecycle.watch_if_excess(
            row["id"], metrics.get("excess_cagr_pct"),
            basis="周度生成回测", gate_passed=row["gate"]["passed"],
            evidence={"start": metrics.get("start"), "end": metrics.get("end"),
                      "gate": row["gate"].get("failures")},
            actor="auto:cycle",
        ):
            passed += 1
    print(f"过门槛且超额 >10% 转观察：{passed} 条")

    print("── 4/6 自动更新（晋级/降级/名额）──")
    update = ladder.run(apply_changes=True)
    if not update.get("batch_end"):
        print(f"  跳过：{update.get('reason')}")
    else:
        for item in update.get("changed") or []:
            print(f"  {item['from_status']}→{item['to_status']} {item['strategy_id']} "
                  f"{item['name']}：{item['reason']}")
        counts: dict[str, int] = {}
        for item in update.get("decisions") or []:
            counts[item["action"]] = counts.get(item["action"], 0) + 1
        print(f"  批次 {update['batch_end']}：裁决 {len(update.get('decisions') or [])} 条"
              f"（升 {counts.get('promote', 0)} / 降 {counts.get('demote', 0)} / "
              f"维持 {counts.get('hold', 0)} / 跳过 {counts.get('skip', 0)}）")
        if update.get("stale"):
            print(f"  ⚠ {update.get('reason')}，本轮不做任何变更")

    print("── 5/6 相关性去重 ──")
    decisions = dedupe.plan()
    if not decisions:
        print("没有发现 ≥0.8 的相关族")
    else:
        for decision in decisions:
            print(f"  族（{decision['size']}）保留 {decision['keep']['id']}，其余 {len(decision['drop'])} 条转 paused")
        print(f"去重后转 paused：{dedupe.apply(decisions)} 条")

    print("── 6/6 淘汰建议（只建议，不改状态）──")
    hits = [row for row in retire_rules.suggest() if row["suggest"]]
    print(f"建议淘汰 {len(hits)} 条")
    for row in hits:
        print(f"  [{row['status']}] {row['id']} {row['name']}：{'；'.join(row['reasons'])}")

    after = _counts()
    print(f"结束：正式 {after['champion']} / 观察 {after['watch']} / 候选 {after['candidate']}")
    from app.config import settings

    if settings.compose_evolution_enabled:
        try:
            import evolve_strategy_compose

            result = evolve_strategy_compose.run()
            print(f"strategy-compose 进化：{result['state']} {result.get('reason') or ''}")
        except Exception as exc:  # do not invalidate completed weekly work
            print(f"strategy-compose 进化未运行：{type(exc).__name__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
