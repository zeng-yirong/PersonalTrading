"""每日采集深度模式与手动建议样本（默认只打印计划）。

    python scripts/collect_evolution_samples.py --status
    python scripts/collect_evolution_samples.py --refresh-only  # 只写到期判定，不调用模型
    python scripts/collect_evolution_samples.py --run          # 真正调用模型
    python scripts/collect_evolution_samples.py --run --per-day 3 --rounds 2

默认 dry-run：不调用模型、不写库。`--run` 每天最多跑 3 个不同 symbol，
同一天已跑过的会跳过；收盘后调用复盘刷新 T+5/T+20 与手动建议判定。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.agents import collection  # noqa: E402


async def _deep(symbol: str, rounds: int) -> dict:
    from app.agents import runner

    run_id = None
    as_of = ""
    events = 0
    error = ""
    async for event in runner.stream_research(symbol, rounds):
        events += 1
        kind = event.get("type")
        if kind == "run_start":
            run_id = event.get("run_id")
            as_of = event.get("as_of") or ""
        elif kind == "error":
            error = str(event.get("message") or "未知错误")
        elif kind == "run_end":
            as_of = event.get("as_of") or as_of
    return {"symbol": symbol, "run_id": run_id, "as_of": as_of,
            "events": events, "error": error or ("未生成推演记录" if run_id is None else "")}


async def _advice() -> dict:
    from app.paper.advice import service

    try:
        result = await service.generate(force=False)
        return {"ok": True, "id": result.get("id"), "degraded": result.get("degraded")}
    except Exception as exc:  # noqa: BLE001 - 采集失败要可见但不阻断后续
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _plan(args: argparse.Namespace) -> dict:
    symbols = [item.strip() for item in args.symbols.split(",") if item.strip()]
    pool = symbols or list(collection.DEFAULT_POOL)
    chosen = collection.choose_symbols(pool, per_day=args.per_day)
    return {
        "agent": collection.agent_progress(),
        "manual": collection.manual_progress(),
        "chosen": chosen,
        "per_day": args.per_day,
        "advice_exists_today": collection.today_advice_exists(),
        "will_advice": not args.no_advice,
    }


def _print_progress(plan: dict) -> None:
    agent = plan["agent"]
    manual = plan["manual"]
    print(
        "equity-desk：上下文 {contexts}/{target_contexts}，评审 {reviewed}/{target_contexts}，"
        "T+5 {d5}，T+20 {d20}/{target_d20}，blocks {blocks}".format(**agent)
    )
    print(
        "manual-advisor：建议日 {days}/{target_days}，已判定 {judged}/{target_judged}，"
        "最近 {latest}".format(**manual)
    )
    print(
        "今日待跑：{}（per_day {}）".format(
            ", ".join(plan["chosen"]) if plan["chosen"] else "无（当天已跑或池子用尽）",
            plan["per_day"],
        )
    )
    advice_state = (
        "跳过（今日已有）" if plan["advice_exists_today"]
        else "跳过" if not plan["will_advice"] else "执行"
    )
    print(f"手动建议：{advice_state}")


def _refresh() -> dict:
    result = collection.refresh()
    print(f"复盘刷新：{result['reviews']} 条推演，{result['advice']} 条手动建议动作", flush=True)
    for name, error in result["errors"].items():
        print(f"  ! {name}: {error}", file=sys.stderr, flush=True)
    return result


async def _run(args: argparse.Namespace) -> int:
    plan = _plan(args)
    if not plan["chosen"] and (args.no_advice or plan["advice_exists_today"]):
        print("没有需要采集的样本。")

    results = []
    for symbol in plan["chosen"]:
        print(f"深度模式：{symbol}（{args.rounds} 轮）…", flush=True)
        try:
            result = await _deep(symbol, args.rounds)
        except Exception as exc:  # noqa: BLE001 - 单标的失败不阻断到期复盘
            result = {"symbol": symbol, "error": f"{type(exc).__name__}: {exc}"}
        results.append(result)
        if result["error"]:
            print(f"  ! {result['error']}", flush=True)
        else:
            print(f"  run #{result['run_id']}，as_of {result['as_of']}", flush=True)

    advice = None
    if not args.no_advice and not plan["advice_exists_today"]:
        print("手动建议：生成一次…", flush=True)
        advice = await _advice()
        message = ("完成（规则降级）" if advice.get("degraded") else "完成")
        print("  " + (message if advice["ok"] else advice.get("error", "失败")), flush=True)

    refreshed = {}
    if not args.no_refresh:
        refreshed = _refresh()

    after = _plan(args)
    after["chosen"] = []
    _print_progress(after)
    payload = {"deep": results, "advice": advice, "refresh": refreshed, "after": after}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    failed = (any(item["error"] for item in results)
              or (advice is not None and not advice["ok"])
              or bool(refreshed.get("errors")))
    return int(failed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="每日采集深度模式/手动建议样本")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true", help="只看进度")
    mode.add_argument("--run", action="store_true", help="真正调用模型；否则只打印计划")
    mode.add_argument("--refresh-only", action="store_true", help="只刷新到期复盘，不调用模型")
    parser.add_argument("--symbols", default="", help="逗号分隔的标的池；默认内置 30 只")
    parser.add_argument("--per-day", type=int, default=3)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--no-advice", action="store_true")
    parser.add_argument("--no-refresh", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.refresh_only:
        if args.no_refresh:
            parser.error("--refresh-only 不能与 --no-refresh 同用")
        refreshed = _refresh()
        if args.json:
            print(json.dumps(refreshed, ensure_ascii=False, indent=2))
        return int(bool(refreshed["errors"]))

    if args.status:
        plan = _plan(args)
        _print_progress(plan)
        if args.json:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    if not args.run:
        plan = _plan(args)
        _print_progress(plan)
        print("\ndry-run：未调用模型、未写库；加 --run 才会执行。")
        if args.json:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
