"""跨窗口重复审计（只读）：1y 和 2y 都判为重复的族。

    python scripts/dedupe_crosswindow.py
    python scripts/dedupe_crosswindow.py --threshold 0.85
    python scripts/dedupe_crosswindow.py --markdown reports/duplicate-crosswindow-2026-12-05.md
    python scripts/dedupe_crosswindow.py --all --json

只出清单，不改任何策略状态。1y 单窗口的重复可能只是同一风格在一年里的共振，
2y 才看到更长路径；两个窗口都重复才值得列进人工复核。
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


def _print_summary(result: dict[str, Any]) -> None:
    summary = result["summary"]
    print(
        "跨窗口重复审计（{} ∩ {}，ρ≥{:.2f}，只读）".format(
            result["window_a"], result["window_b"], result["threshold"],
        )
    )
    print(
        "{}：{} 条 / {} 对；{}：{} 条 / {} 对".format(
            result["window_a"], summary["strategies_a"], summary["duplicate_pairs_a"],
            result["window_b"], summary["strategies_b"], summary["duplicate_pairs_b"],
        )
    )
    print(
        "两边都重复：{} 对 → {} 族；直接可暂停 {} 条，间接同族 {} 条；仅 {}：{} 对；仅 {}：{} 对".format(
            summary["both_pairs"], summary["families"], summary["direct_drops"],
            summary["indirect_drops"],
            result["window_a"], summary["only_a"],
            result["window_b"], summary["only_b"],
        )
    )
    for index, family in enumerate(result["families"], 1):
        keep = family["keep"]
        print(
            "\n族 {}（{} 条）：保留 {}（{}，超额 {}）".format(
                index, family["size"], keep["id"], keep["status"] or "—",
                _num(keep["excess_cagr_pct"]),
            )
        )
        for item in family["direct_drop"]:
            print(
                "  - 建议暂停 {} {}（{}，超额 {}）ρ {} / {}，重叠 {} / {}".format(
                    item["id"], item["name"], item["status"] or "—",
                    _num(item["excess_cagr_pct"]),
                    _num(item["corr_1y"], 3), _num(item["corr_2y"], 3),
                    _num(item["overlap_1y"], 1, "%"), _num(item["overlap_2y"], 1, "%"),
                )
            )
        for item in family["indirect_drop"]:
            print(
                "  - 间接同族 {} {}（{}）ρ {} / {}，人工判断".format(
                    item["id"], item["name"], item["status"] or "—",
                    _num(item["corr_1y"], 3), _num(item["corr_2y"], 3),
                )
            )
    for label, key in ((result["window_a"], "only_1y"), (result["window_b"], "only_2y")):
        pairs = result[key][:5]
        if not pairs:
            continue
        print(f"\n仅 {label} 重复（不处置，仅供对照）：")
        for pair in pairs:
            print(
                "  {} × {} ρ={} 重叠={}".format(
                    pair["a"], pair["b"], _num(pair["corr"], 3),
                    _num(pair["overlap_pct"], 1, "%"),
                )
            )
    print("\n只读：没有改动任何策略状态。")


def _member_row(item: dict[str, Any], label: str) -> str:
    return "| {} | {} | {} | {} | {} | {} | {} | {} |".format(
        label, item["id"], item["name"], item["status"] or "—",
        _num(item.get("excess_cagr_pct")),
        _num(item.get("corr_1y"), 3), _num(item.get("corr_2y"), 3),
        "{} / {}".format(
            _num(item.get("overlap_1y"), 1, "%"), _num(item.get("overlap_2y"), 1, "%"),
        ),
    )


def render_markdown(result: dict[str, Any]) -> str:
    summary = result["summary"]
    lines = [
        "# 跨窗口重复审计（只读）",
        "",
        f"- 生成：{result['generated_at']}",
        "- 口径：{} 与 {} 两个窗口都满足日收益相关 ≥{:.2f}；持仓重叠按调仓期；**不改任何状态**".format(
            result["window_a"], result["window_b"], result["threshold"],
        ),
        "- {}：{} 条 / {} 对；{}：{} 条 / {} 对".format(
            result["window_a"], summary["strategies_a"], summary["duplicate_pairs_a"],
            result["window_b"], summary["strategies_b"], summary["duplicate_pairs_b"],
        ),
        "- 两边都重复：{} 对 → {} 族；直接可暂停 {} 条，间接同族 {} 条；中位 min(ρ) = {}".format(
            summary["both_pairs"], summary["families"], summary["direct_drops"],
            summary["indirect_drops"], _num(summary["median_min_corr"], 3),
        ),
        "- 仅 {}：{} 对；仅 {}：{} 对（不处置，供判断两个窗口的分歧）".format(
            result["window_a"], summary["only_a"],
            result["window_b"], summary["only_b"],
        ),
        "",
        "## 两窗口都重复的族",
        "",
    ]
    if not result["families"]:
        lines.append("没有两个窗口都 ≥ 阈值的配对。")
    for index, family in enumerate(result["families"], 1):
        keep = family["keep"]
        lines += [
            f"### 族 {index}（{family['size']} 条，保留 `{keep['id']}`）",
            "",
            "| 处理 | id | 名称 | 状态 | 超额% | 1y ρ | 2y ρ | 重叠 1y / 2y |",
            "|---|---|---|---|---:|---:|---:|---|",
            _member_row(keep, "保留"),
        ]
        lines.extend(_member_row(item, "建议暂停") for item in family["direct_drop"])
        lines.extend(_member_row(item, "间接同族") for item in family["indirect_drop"])
        lines.append("")

    for label, key in ((result["window_a"], "only_1y"), (result["window_b"], "only_2y")):
        pairs = result[key]
        if not pairs:
            continue
        lines += [
            "## 仅 {} 重复（{} 对，不处置）".format(label, len(pairs)),
            "",
            "| a | b | ρ | 持仓重叠 |",
            "|---|---|---:|---:|",
        ]
        for pair in pairs[:20]:
            lines.append(
                "| {} | {} | {} | {} |".format(
                    pair["a"], pair["b"], _num(pair["corr"], 3),
                    _num(pair["overlap_pct"], 1, "%"),
                )
            )
        if len(pairs) > 20:
            lines.append(f"| … | 另 {len(pairs) - 20} 对 | | |")
        lines.append("")

    lines += [
        "## 怎么用",
        "",
        "- 这张表只用于人工复核，脚本不会写库；确认后再决定是否批量把「建议暂停」转 `paused`。",
        "- **建议暂停**：与保留者在两个窗口都直接 ρ≥阈值；**间接同族**：与保留者的直接相关低于阈值，",
        "  只通过族内其他成员相连，不能按同一批处理，需人工看持仓与逻辑是否真的重复。",
        "- 族按连通分量合并；保留顺序：状态（champion > watch > candidate）优先，再看 1y 超额，同一状态才按 id。",
        "- 两个窗口缺任何一个净值都不进表；1y 或 2y 单边重复单独列出，不当成重复定罪。",
        "",
        "> 1 年同涨同跌可能只是同一风格；2 年才看到更长路径。两个窗口都重复的族，才值得进入暂停名单。",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="跨窗口重复审计（只读）")
    parser.add_argument("--threshold", type=float, default=correlation.DEFAULT_THRESHOLD)
    parser.add_argument("--all", action="store_true", help="含 paused/retired")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--markdown", default="")
    args = parser.parse_args(argv)

    result = correlation.cross_window(
        "1y", "2y",
        threshold=args.threshold,
        statuses=None if args.all else correlation.ACTIVE_STATUSES,
    )

    if args.markdown:
        path = Path(args.markdown)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_markdown(result), encoding="utf-8")
        if not args.json:
            print(f"已写入 {path}")

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_summary(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
