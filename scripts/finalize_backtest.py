"""只保留最新一次回测结果，并把最新批次导出成 repo 内报告。

    python scripts/finalize_backtest.py            # 执行（删除历史，保留最新）
    python scripts/finalize_backtest.py --keep-runs 4

保留规则：
* ``strategy_phase_batches``：只留最新 1 批；
* ``preset_batches``：只留最新 1 批（今日推荐 / 预设榜单只读最新）；
* ``strategy_runs``：每个 (策略, 窗口) 只留最新 N 条（默认 1，N=1 时趋势退化为单点）；
* 导出 ``reports/latest-backtest.md``（最新批次的成绩摘要），可提交到 git。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import connection, now_iso  # noqa: E402


def _prune(conn, table: str, keep_ids: list[int]) -> int:
    if not keep_ids:
        return 0
    marks = ",".join("?" for _ in keep_ids)
    cursor = conn.execute(f"DELETE FROM {table} WHERE id NOT IN ({marks})", keep_ids)
    return cursor.rowcount


def _prune_runs(conn, keep: int) -> int:
    removed = 0
    groups = conn.execute(
        "SELECT strategy_id, window FROM strategy_runs GROUP BY strategy_id, window"
    ).fetchall()
    for strategy_id, window in groups:
        ids = [row[0] for row in conn.execute(
            "SELECT id FROM strategy_runs WHERE strategy_id = ? AND window = ? "
            "ORDER BY id DESC LIMIT ?",
            (strategy_id, window, keep),
        )]
        if not ids:
            continue
        marks = ",".join("?" for _ in ids)
        removed += conn.execute(
            f"DELETE FROM strategy_runs WHERE strategy_id = ? AND window = ? "
            f"AND id NOT IN ({marks})",
            (strategy_id, window, *ids),
        ).rowcount
    return removed


def _write_report(conn) -> Path:
    row = conn.execute(
        "SELECT id, end, budget_mode, created_at, results_json "
        "FROM strategy_phase_batches ORDER BY id DESC LIMIT 1"
    ).fetchone()
    target = PROJECT_ROOT / "reports" / "latest-backtest.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    if not row:
        target.write_text("# 最新回测\n\n尚无批次。\n", encoding="utf-8")
        return target
    grades = json.loads(row["results_json"] or "{}")
    ranked = sorted(
        grades.items(),
        key=lambda item: -(
            (item[1] or {}).get("median_excess_cagr_pct")
            if isinstance((item[1] or {}).get("median_excess_cagr_pct"), (int, float))
            else -999
        ),
    )
    lines = [
        "# 最新策略库回测",
        "",
        f"- 批次：#{row['id']}（{row['created_at']}）",
        f"- 截止交易日：{row['end']}｜预算：{row['budget_mode']}｜策略数：{len(grades)}",
        "- 口径：每个策略按一年内的所有起点回放，取中位数；`median_excess` 为相对沪深 300 的超额年化。",
        "",
        "| # | 策略 | 1 年超额（中位） | 2 年超额（中位） | 盈利起点占比 | 起点数 |",
        "|---:|---|---:|---:|---:|---:|",
    ]
    for index, (sid, grade) in enumerate(ranked[:15], 1):
        grade = grade or {}
        year2 = grade.get("year2") or {}
        one = grade.get("median_excess_cagr_pct")
        two = year2.get("median_excess_cagr_pct")
        lines.append(
            f"| {index} | `{sid}` | {one:.2f}% | "
            f"{two:.2f}% | {grade.get('profitable')} | {grade.get('phases')} |"
            if isinstance(one, (int, float)) and isinstance(two, (int, float))
            else f"| {index} | `{sid}` | — | — | {grade.get('profitable')} | {grade.get('phases')} |"
        )
    lines += ["", f"生成时间：{now_iso()}（`scripts/finalize_backtest.py`）", ""]
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="只保留最新回测结果")
    parser.add_argument("--keep-runs", type=int, default=1,
                        help="每个 (策略, 窗口) 保留几条 strategy_runs（默认 1）")
    args = parser.parse_args()
    keep = max(1, args.keep_runs)

    with connection() as conn:
        phase = conn.execute("SELECT id FROM strategy_phase_batches ORDER BY id DESC LIMIT 1").fetchone()
        preset = conn.execute("SELECT id FROM preset_batches ORDER BY id DESC LIMIT 1").fetchone()
        removed_phase = _prune(conn, "strategy_phase_batches", [phase[0]] if phase else [])
        removed_preset = _prune(conn, "preset_batches", [preset[0]] if preset else [])
        removed_runs = _prune_runs(conn, keep)
        report = _write_report(conn)

    print(f"strategy_phase_batches 删除 {removed_phase}，preset_batches 删除 {removed_preset}，"
          f"strategy_runs 删除 {removed_runs}（每策略每窗口保留 {keep} 条）")
    print(f"最新成绩摘要：{report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
