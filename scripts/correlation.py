"""策略相关性审计：两两日收益相关 + 调仓期持仓重叠。

    python scripts/correlation.py                          # 1y 快照，打印摘要
    python scripts/correlation.py --threshold 0.9          # 更严的重复阈值
    python scripts/correlation.py --all                    # 含 paused/retired
    python scripts/correlation.py --json                   # 完整 JSON（管道用）
    python scripts/correlation.py --markdown reports/portfolio-matrix-latest.md

只读脚本：不写数据库。1y/2y 都要求已落 nav；2y 缺失会显式标出。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.strategy import correlation  # noqa: E402


def _num(value: Optional[float], digits: int = 2, suffix: str = "") -> str:
    if value is None:
        return "—"
    return f"{value:.{digits}f}{suffix}"


def _print_summary(result: dict[str, Any], top: int) -> None:
    summary = result["summary"]
    coverage = result.get("coverage") or {}
    print(
        "策略相关性审计 · 窗口 {} · {} ~ {} · 预算 {}".format(
            result["window"], result["start"] or "—", result["end"] or "—",
            result["budget_mode"] or "—",
        )
    )
    print(
        "覆盖：{} 条策略跑过，{} 条有净值（缺 {}）".format(
            coverage.get("strategies_with_run", 0),
            coverage.get("strategies_with_nav", 0),
            coverage.get("missing_nav", 0),
        )
    )
    print(
        "规模：{} 条策略 / {} 对，可比 {}；相关中位数 {}，最高 {}".format(
            summary["strategies"], summary["pairs"], summary["comparable_pairs"],
            _num(summary["median_corr"], 3), _num(summary["max_corr"], 3),
        )
    )
    print(
        "重复（相关 ≥{:.2f}）：{} 对；持仓重叠中位数 {}，≥80% 的 {} 对".format(
            result["threshold"], summary["duplicate_pairs"],
            _num(summary["median_overlap_pct"], 1, "%"), summary["high_overlap_pairs"],
        )
    )
    if not result["pairs"]:
        print("没有可比的对（检查窗口/预算是否一致、是否落 nav）")
        return
    print("\n相关最高 {} 对：".format(min(top, len(result["pairs"]))))
    print(f"  {'相关':>6}  {'重叠':>6}  {'共同日':>6}  策略")
    for pair in result["pairs"][:top]:
        flag = "*" if pair["duplicate"] else " "
        print(
            f"  {_num(pair['corr'], 3):>6}  {_num(pair['overlap_pct'], 1, '%'):>6}  "
            f"{pair['common_days']:>6}{flag} {pair['a']} × {pair['b']}"
        )
    if result["duplicates"]:
        print("\n重复对（同一份风险，组合里不应重复计入）：")
        for pair in result["duplicates"]:
            print(
                f"  {pair['corr']:.3f}  {pair['a']} × {pair['b']}"
                f"（重叠 {_num(pair['overlap_pct'], 1, '%')}）"
            )
    if result["excluded"]:
        print("\n未纳入（窗口/预算不一致）：")
        for item in result["excluded"]:
            print(f"  - {item['id']} {item['name']}：{item['reason']}")


def _row(pair: dict[str, Any]) -> str:
    return "| {a} | {b} | {corr} | {days} | {overlap} |".format(
        a=pair["a"], b=pair["b"],
        corr=_num(pair["corr"], 3),
        days=pair["common_days"],
        overlap=_num(pair["overlap_pct"], 1, "%"),
    )


def _member_row(item: dict[str, Any]) -> str:
    return "| {id} | {name} | {status} | {cagr} | {excess} | {dd} | {exp} |".format(
        id=item["id"], name=item["name"], status=item["status"] or "—",
        cagr=_num(item["cagr_pct"], 2), excess=_num(item["excess_cagr_pct"], 2),
        dd=_num(item["max_drawdown_pct"], 2), exp=_num(item["exposure_pct"], 1, "%"),
    )


def render_markdown(result: dict[str, Any], top: int = 20) -> str:
    summary = result["summary"]
    coverage = result.get("coverage") or {}
    lines = [
        "# 策略相关性审计",
        "",
        f"- 生成：{result['generated_at']}",
        f"- 窗口：{result['window']}（{result['start'] or '—'} ~ {result['end'] or '—'}）",
        f"- 预算：{result['budget_mode'] or '—'}",
        "- 覆盖：{} 条策略跑过该窗口，{} 条有净值（缺 {}）".format(
            coverage.get("strategies_with_run", 0),
            coverage.get("strategies_with_nav", 0),
            coverage.get("missing_nav", 0),
        ),
        "- 规模：{} 条策略 / {} 对，可比 {}；相关中位数 {}，最高 {}".format(
            summary["strategies"], summary["pairs"], summary["comparable_pairs"],
            _num(summary["median_corr"], 3), _num(summary["max_corr"], 3),
        ),
        "- 重复（相关 ≥{:.2f}）：{} 对；持仓重叠中位数 {}，≥80% 的 {} 对".format(
            result["threshold"], summary["duplicate_pairs"],
            _num(summary["median_overlap_pct"], 1, "%"), summary["high_overlap_pairs"],
        ),
        "",
        f"## 相关最高 {min(top, len(result['pairs']))} 对",
        "",
        "| a | b | 相关 | 共同交易日 | 持仓重叠 |",
        "|---|---|---:|---:|---:|",
    ]
    lines.extend(_row(pair) for pair in result["pairs"][:top])
    if result["duplicates"]:
        lines += ["", "## 重复对（同一份风险）", "",
                  "| a | b | 相关 | 共同交易日 | 持仓重叠 |",
                  "|---|---|---:|---:|---:|"]
        lines.extend(_row(pair) for pair in result["duplicates"])
    lines += [
        "",
        "## 成员",
        "",
        "| id | 名称 | 状态 | 年化% | 超额% | 回撤% | 仓位% |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    lines.extend(_member_row(item) for item in result["strategies"])
    lines += [
        "",
        "> 相关性只用于判断「是否重复」；1 年日频噪音大，不用于权重优化。",
        "> 持仓重叠按调仓期计，不是逐日；现金占比高的策略会天然低相关。",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="策略相关性审计")
    parser.add_argument("--window", default="1y", choices=("1y", "2y"))
    parser.add_argument("--threshold", type=float, default=correlation.DEFAULT_THRESHOLD)
    parser.add_argument("--min-overlap", type=int, default=correlation.DEFAULT_MIN_OVERLAP)
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--all", action="store_true", help="含 paused/retired")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    parser.add_argument("--markdown", default="", help="另写一份 markdown 摘要")
    args = parser.parse_args(argv)

    result = correlation.snapshot(
        args.window,
        threshold=args.threshold,
        min_overlap=args.min_overlap,
        statuses=None if args.all else correlation.ACTIVE_STATUSES,
    )

    if args.markdown:
        path = Path(args.markdown)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_markdown(result, args.top), encoding="utf-8")
        print(f"已写入 {path}")

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_summary(result, args.top)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
