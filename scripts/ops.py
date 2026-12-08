"""Operator CLI: decision ledger, token usage, data health.

    python scripts/ops.py ledger --limit 20
    python scripts/ops.py ledger --kind 推演
    python scripts/ops.py summary
    python scripts/ops.py usage --days 30
    python scripts/ops.py health
"""

from __future__ import annotations

import argparse
import sys
import unicodedata
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import init_db  # noqa: E402
from app.ops import health as data_health  # noqa: E402
from app.ops import ledger  # noqa: E402


def _width(text: str) -> int:
    total = 0
    for char in text:
        total += 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
    return total


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _width(text))


def _table(headers: list[str], rows: list[list[str]]) -> None:
    widths = [
        max(_width(headers[i]), max((_width(row[i]) for row in rows), default=0))
        for i in range(len(headers))
    ]
    print("  ".join(_pad(headers[i], widths[i]) for i in range(len(headers))))
    print("-" * (sum(widths) + 2 * (len(widths) - 1)))
    for row in rows:
        print("  ".join(_pad(row[i], widths[i]) for i in range(len(row))))


def cmd_ledger(args: argparse.Namespace) -> int:
    items = ledger.entries(args.limit, args.kind)
    if not items:
        print("账本还是空的：先跑一次推演 / 主题 / 回测")
        return 0
    rows = [
        [
            item["kind"],
            str(item["created_at"])[:16],
            item["title"][:24],
            item["as_of"] or "—",
            str(item["stance"] or "—")[:18],
            "—" if item["score"] is None else f"{item['score']:.2f}",
            str(item["review"] or "—")[:12],
            f"{item['tokens']:,}" if item["tokens"] else "—",
        ]
        for item in items
    ]
    _table(["类型", "时间", "标题", "数据日", "结论", "仓位/分数", "复盘", "tokens"], rows)
    return 0


def cmd_summary(args: argparse.Namespace) -> int:
    summary = ledger.summary()
    counts = summary["counts"]
    reviews = summary["reviews"]
    tokens = summary["tokens"]
    print("记录：", "｜".join(f"{key} {value}" for key, value in counts.items()))
    print(
        f"复盘：{reviews['runs']} 次推演 → {reviews['reviews']} 条已建"
        f"（覆盖 {reviews['covered_pct']}%，缺 {reviews['runs_without_review']} 条）"
    )
    rate = reviews["hit_rate_pct"]
    print(
        f"判定：待验证 {reviews['pending']} / 已判定 {reviews['judged']}"
        f" / 正确 {reviews['correct']} / 错误 {reviews['wrong']}"
        + (f"，命中率 {rate}%" if rate is not None else "")
    )
    print(f"最近刷新：{reviews['last_refreshed_at'] or '尚未刷新'}")
    print(f"tokens：推演 {tokens['agent']:,}，主题 {tokens['topic']:,}，合计 {tokens['total']:,}")
    return 0


def cmd_chain(args: argparse.Namespace) -> int:
    payload = ledger.chain(args.run_id)
    if payload is None:
        print(f"推演 #{args.run_id} 不存在", file=sys.stderr)
        return 1
    run = payload["run"]
    print(
        f"推演 #{run['id']} {run['name']}（{run['symbol']}）"
        f"｜{run['status']}｜{run['started_at']}"
    )
    print(
        f"裁定：{run['decision']}｜仓位 {run['final_position_pct']}%"
        f"｜tokens {run['tokens']:,}"
    )
    review = payload["review"]
    if review:
        print(
            f"复盘：{review['outcome']}｜入场 {review['entry_price']}"
            f"｜T+20 {review.get('d20_return') if review.get('d20_return') is not None else '待验证'}"
        )
    else:
        print("复盘：尚未建立")
    for item in payload["backtests"]:
        print(
            f"回测 #{item['id']} {item['title']}｜收益 {item['total_return_pct']:+.2f}%"
            f"｜超额年化 {item['excess_cagr_pct']:+.2f}%｜{item['periods']} 期"
        )
    for item in payload["topics"]:
        print(f"主题 #{item['id']} {item['topic']}｜{item['verdict']}｜信心 {item['confidence']}")
    for item in payload["trades"]:
        print(
            f"成交 #{item['id']} {item['side']} {item['shares']:.0f} 股"
            f" @ {item['price']:.2f}（{item['trade_date']}）"
        )
    if not any(payload[key] for key in ("backtests", "topics", "trades")):
        print("这条推演还没有派生动作（回测 / 主题 / 成交）。")
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    from app.ops import review as review_job

    if args.refresh:
        result = review_job.run(args.limit)
        refreshed = result.pop("refreshed")
        print(
            f"刷新完成：扫描 {refreshed['runs']} 次推演，写入 {refreshed['written']} 条，"
            f"跳过 {refreshed['skipped']} 条（缺 as_of 或价格）"
        )
    else:
        result = review_job.status()

    print(
        f"复盘：{result['runs']} 次推演 → {result['reviews']} 条已建"
        f"（覆盖 {result['covered_pct']}%）"
    )
    rate = result["hit_rate_pct"]
    print(
        f"判定：待验证 {result['pending']} / 已判定 {result['judged']}"
        f" / 正确 {result['correct']} / 错误 {result['wrong']}"
        + (f"，命中率 {rate}%" if rate is not None else "")
    )
    print(f"最近刷新：{result['last_refreshed_at'] or '尚未刷新'}")
    if result["pending"]:
        print("提示：待验证的推演要等 T+20 走完才会判定，属正常状态。")
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    payload = ledger.usage(args.days)
    series = payload["series"]
    if not series:
        print("最近没有调用记录")
        return 0
    rows = [
        [
            item["date"],
            str(item["runs"]),
            str(item["topics"]),
            str(item["backtests"]),
            str(item["factors"]),
            f"{item['tokens']:,}",
            f"{item['seconds']:.0f}s",
        ]
        for item in series
    ]
    _table(["日期", "推演", "主题", "回测", "因子", "tokens", "推演耗时"], rows)
    print(f"\n合计 {payload['total_tokens']:,} tokens，{payload['total_tasks']} 个任务")
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    payload = data_health.snapshot()
    fingerprint = payload.get("fingerprint") or {}
    expected = payload.get("expected_as_of") or "无法判断"
    print(f"面板截至 {payload.get('as_of')}｜应同步到 {expected}｜指纹 {fingerprint.get('digest')}｜检查于 {payload.get('checked_at')}\n")
    rows = [
        [
            item["label"],
            item["table"],
            item["last_date"] or "—",
            f"{item['rows']:,}" if item["rows"] else "0",
            "—" if item["lag_days"] is None else str(item["lag_days"]),
            {"ok": "正常", "stale": "滞后", "empty": "空", "missing": "缺表", "unknown": "无法判断"}.get(item["status"], item["status"]),
        ]
        for item in payload["tables"]
    ]
    _table(["表", "名称", "最新日期", "行数", "相对日线滞后", "状态"], rows)
    calendar = payload.get("calendar") or {}
    if calendar.get("last"):
        print(
            f"\n交易日历：覆盖到 {calendar['last']}，之后还有 {calendar['open_days_left']} 个交易日"
        )
    if payload["issues"]:
        print("\n问题：")
        for issue in payload["issues"]:
            print(f"  ! {issue}")
    else:
        print("\n所有关键表都在预期滞后内。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="PersonalTrading 运维视图")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ledger = sub.add_parser("ledger", help="统一决策账本")
    p_ledger.add_argument("--limit", type=int, default=30)
    p_ledger.add_argument("--kind", default="", choices=["", "推演", "主题", "回测", "成交"])
    p_ledger.set_defaults(func=cmd_ledger)

    p_summary = sub.add_parser("summary", help="账本汇总与 token 总量")
    p_summary.set_defaults(func=cmd_summary)

    p_review = sub.add_parser("review", help="复盘状态；--refresh 重新计算 T+5/T+20")
    p_review.add_argument("--refresh", action="store_true", help="先重算再汇报")
    p_review.add_argument("--limit", type=int, default=200, help="最多扫描多少次推演")
    p_review.set_defaults(func=cmd_review)

    p_chain = sub.add_parser("chain", help="一条推演派生出的回测/主题/成交")
    p_chain.add_argument("run_id", type=int, help="推演编号")
    p_chain.set_defaults(func=cmd_chain)

    p_usage = sub.add_parser("usage", help="按日 token 与任务量")
    p_usage.add_argument("--days", type=int, default=30)
    p_usage.set_defaults(func=cmd_usage)

    p_health = sub.add_parser("health", help="数据健康检查")
    p_health.set_defaults(func=cmd_health)

    args = parser.parse_args()
    init_db()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
