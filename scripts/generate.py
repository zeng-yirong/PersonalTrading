"""生成候选策略：B 因子组合 / C 参数邻域 / D 反向画像 / F AI 自构建。

    python scripts/generate.py --source factor_combo --n 10 --backtest
    python scripts/generate.py --source neighbourhood --strategy a06-lowvol-dividend
    python scripts/generate.py --source profile --strategy a14-below-book-repair --best
    python scripts/generate.py --source ai --n 5 --backtest

生成物一律进 candidate 池（带失效条件与 provenance），生死仍由门槛 + 观察期决定。
B/C/D/E 不调模型；F 需要 `.env` 里的 DeepSeek key。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import init_db  # noqa: E402
from app.strategy import generator, store  # noqa: E402

SOURCES = ("factor_combo", "neighbourhood", "profile", "ai")


def _ai_composer(model: str = ""):
    """把模型回复转成候选 JSON 数组；失败就返回空（由 from_ai 全部拒收）。"""
    from app.agents.llm import ChatClient

    system = (
        "你是 A 股量化策略设计者。只输出 JSON 数组，每个元素形如 "
        '{"name":"", "hypothesis":"", "invalidation":"", "horizon":"short|mid|long", '
        '"filters":[{"field":"pe_ttm","op":"<=","value":20}], '
        '"sort":[{"field":"roe","desc":true}]}。'
        "硬规则：只能使用给定字段；必须写失效条件；不要重复已有策略的思路；"
        "不要输出解释文字。"
    )

    def compose(payload: dict) -> list[dict]:
        client = ChatClient(model=model or "")
        available, _reason = client.available()
        if not available:
            raise SystemExit("模型不可用：检查 .env 里的 DEEPSEEK_API_KEY")
        # ``from_ai`` reads the model back off the payload: without this every
        # real generation was filed as provenance.model == "injected".
        payload["model"] = getattr(client, "model", "") or ""
        user = json.dumps(
            {
                "已有正式策略": payload["champions"],
                "观察中": payload["watch"],
                "可用因子": payload["factors"],
                "可用字段": payload["fields"],
                "历史结论（不是事实）": payload.get("memory") or [],
                "评审口径": payload.get("skill") or "",
                "要求": "给 3–5 条与现有策略思路不同的候选",
            },
            ensure_ascii=False,
        )
        try:
            reply = asyncio.run(
                client.complete_json(system, user, max_tokens=1600, temperature=0.2)
            )
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(f"模型调用失败：{exc}") from exc
        items: list[dict] = []
        if isinstance(reply, dict):
            for key in ("strategies", "data", "items", "candidates"):
                value = reply.get(key)
                if isinstance(value, list):
                    items = value
                    break
        usage = getattr(client, "usage", None)
        if not generator.log_ai_usage(
            getattr(client, "model", "") or "default",
            getattr(usage, "prompt_tokens", 0) or 0,
            getattr(usage, "completion_tokens", 0) or 0,
            len(items),
        ):
            print("[警告] token 记账失败，本次生成没有写入 ai_generations", file=sys.stderr)
        return items

    return compose


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按来源生成候选策略")
    parser.add_argument("--source", required=True, choices=SOURCES)
    parser.add_argument("--n", type=int, default=10, help="最多生成多少条")
    parser.add_argument("--strategy", default="", help="C/D 需要的父策略 id")
    parser.add_argument("--best", action="store_true", help="D：用最好的一期（默认最差）")
    parser.add_argument("--model", default="", help="F 使用的模型（默认取配置）")
    parser.add_argument("--backtest", action="store_true", help="入库后立即回测")
    parser.add_argument("--promote", action="store_true", help="回测后把过门槛的转 watch")
    args = parser.parse_args(argv)

    init_db()
    try:
        if args.source == "factor_combo":
            items = generator.from_factors(limit=args.n)
        elif args.source == "neighbourhood":
            if not args.strategy:
                raise SystemExit("--source neighbourhood 需要 --strategy <id>")
            parent = store.get(args.strategy)
            if not parent:
                raise SystemExit(f"策略 {args.strategy} 不存在")
            items = generator.neighbourhood(parent)[: args.n]
        elif args.source == "profile":
            if not args.strategy:
                raise SystemExit("--source profile 需要 --strategy <id>")
            parent = store.get(args.strategy)
            if not parent:
                raise SystemExit(f"策略 {args.strategy} 不存在")
            items = [generator.profile_query(parent, best=args.best)]
        else:
            items = generator.from_ai(_ai_composer(args.model), limit=args.n)
    except ValueError as exc:
        print(f"生成失败：{exc}")
        return 1

    written = generator.insert(items)
    print(f"生成 {len(items)} 条，入库 {written} 条（已存在跳过 {len(items) - written} 条）")
    for item in items[:10]:
        print(f"  {item['id']}  {item['name']}")
    if args.backtest and items:
        results = generator.backtest(items)
        for row in results:
            if "error" in row:
                print(f"  回测失败 {row['id']}：{row['error'][:80]}")
                continue
            metrics = row["metrics"]
            print(
                f"  回测 {row['id']}：超额 {metrics['excess_cagr_pct']:+.1f}% "
                f"回撤 {metrics['max_drawdown_pct']:.1f}% "
                f"{'PASS' if row['gate']['passed'] else 'FAIL'}"
            )
            if args.promote and row["gate"]["passed"]:
                try:
                    store.set_status(row["id"], "watch", "首轮回测过门槛：" + "；".join(
                        check["label"] for check in row["gate"]["checks"]
                    ))
                    print(f"    → 转观察 {row['id']}")
                except store.StrategyError as exc:
                    print(f"    → 晋级失败：{exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
