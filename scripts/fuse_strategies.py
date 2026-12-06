"""B 的融合 CLI（v1）：两条已有策略 → 一条新规则。

    python scripts/fuse_strategies.py --parents a08-small-value,c-ff67365ccc \
        --operator and --sort-from a08-small-value --horizon mid \
        --hypothesis "..." --invalidation "..."

    python scripts/fuse_strategies.py --parents ... --operator select_sort \
        --select-from a08-small-value --sort-from c-ff67365ccc ...

默认只构建、校验、打印；加 ``--evaluate`` 才跑 1y/2y。两种模式都不写库、不改
状态。父策略必须 champion/watch，且 1y/2y 日收益相关都 <0.8；否则融合只是
第三个副本。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.screener import query as screen_query  # noqa: E402
from app.strategy import (  # noqa: E402
    correlation, dedupe, fusion, fusion_eval, generator, store,
)


def _load_parent(strategy_id: str) -> dict[str, Any]:
    parent = store.get(strategy_id)
    if not parent:
        raise fusion.FusionError(f"找不到父策略 {strategy_id}")
    if parent["status"] not in fusion.PARENT_STATUSES:
        raise fusion.FusionError(
            f"父策略 {strategy_id} 状态是 {parent['status']}，v1 只允许 champion/watch"
        )
    return parent


def _parent_corr(left: str, right: str) -> dict[str, float]:
    result: dict[str, float] = {}
    for window in ("1y", "2y"):
        rows = {row["id"]: row for row in correlation.load_series(window)}
        if left not in rows or right not in rows:
            raise fusion.FusionError(f"{window} 缺少 {left} 或 {right} 的净值")
        if rows[left]["end"] != rows[right]["end"]:
            raise fusion.FusionError(f"{window} 两条父策略的结束日不一致")
        value = dedupe.correlation(
            dedupe.returns_of(rows[left]["nav"]),
            dedupe.returns_of(rows[right]["nav"]),
            min_overlap=correlation.DEFAULT_MIN_OVERLAP,
        )
        if value is None:
            raise fusion.FusionError(f"{window} 两条父策略共同交易日不足，无法判断重复")
        if value >= correlation.DEFAULT_THRESHOLD:
            raise fusion.FusionError(
                f"{window} 两条父策略相关 {value:.3f} ≥ {correlation.DEFAULT_THRESHOLD}，"
                "融合只会产生副本"
            )
        result[window] = round(value, 3)
    return result


def _existing_keys() -> list[tuple]:
    keys: list[tuple] = []
    for strategy in store.list_strategies():
        try:
            keys.append(generator._rule_key(screen_query.ScreenQuery.from_dict(strategy["query"])))
        except Exception:  # noqa: BLE001 - 旧策略脏数据不阻塞本次构建
            continue
    return keys


def _print_candidate(candidate: dict[str, Any], corr: dict[str, float]) -> None:
    provenance = candidate["provenance"]
    print("父策略：{}".format(", ".join(
        f"{item['id']}（{item['status']}）" for item in provenance["parents"]
    )))
    print("相关性：1y ρ={:.3f}，2y ρ={:.3f}（均 < {:.2f}，通过）".format(
        corr["1y"], corr["2y"], correlation.DEFAULT_THRESHOLD,
    ))
    print(f"融合：{candidate['id']}  {candidate['name']}")
    print(f"算子：{provenance['operator']}；sort_from={provenance['sort_from']}；"
          f"select_from={provenance.get('select_from') or '—'}")
    print("\nquery:")
    print(json.dumps(candidate["query"], ensure_ascii=False, indent=2))
    print("\nprovenance:")
    print(json.dumps(provenance, ensure_ascii=False, indent=2))


def _print_evaluation(report: dict[str, Any]) -> None:
    print(f"\n评估：{report['status']}")
    fused = report.get("fused") or {}
    for window in ("1y", "2y"):
        metrics = fused.get(window) or {}
        if not metrics:
            print(f"  {window}：未评估")
            continue
        print(
            "  {}：超额 {}%，回撤 {}%，换手 {}%，交易 {}，空仓 {} 期".format(
                window,
                _fmt(metrics.get("excess_cagr_pct")),
                _fmt(metrics.get("max_drawdown_pct")),
                _fmt(metrics.get("turnover_pct")),
                metrics.get("trades"),
                metrics.get("empty_periods"),
            )
        )
    for item in report.get("checks") or []:
        if item.get("ok") is False:
            print(f"  未过：{item['label']}（{item.get('value')}，要求 {item.get('threshold')}）")
    for reason in report.get("reasons") or []:
        print(f"  拒绝原因：{reason}")
    if report.get("status") == "pass":
        print("  结论：通过 Step 2 门槛")
    elif report.get("status") == "insufficient":
        print("  结论：证据不足，缺：" + "；".join(report.get("missing") or []))
    else:
        print("  结论：不通过")


def _fmt(value: Any) -> str:
    return "—" if value is None else f"{float(value):.2f}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="B 融合器 v1（只构建，不写库）")
    parser.add_argument("--parents", required=True, help="两条策略 id，逗号分隔")
    parser.add_argument("--operator", required=True, choices=fusion.OPERATORS)
    parser.add_argument("--sort-from", required=True)
    parser.add_argument("--select-from", default="")
    parser.add_argument("--horizon", required=True, choices=("short", "mid", "long"))
    parser.add_argument("--name", default="")
    parser.add_argument("--hypothesis", required=True)
    parser.add_argument("--invalidation", required=True)
    parser.add_argument("--model", default="manual")
    parser.add_argument("--evaluate", action="store_true", help="跑 1y/2y 并与父策略对比")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    ids = [item.strip() for item in args.parents.split(",") if item.strip()]
    if len(ids) != 2:
        print("--parents 必须正好两条策略", file=sys.stderr)
        return 2
    try:
        parents = [_load_parent(item) for item in ids]
        corr = _parent_corr(*ids)
        candidate = fusion.build(
            parents,
            operator=args.operator,
            sort_from=args.sort_from,
            select_from=args.select_from or None,
            horizon=args.horizon,
            name=args.name,
            hypothesis=args.hypothesis,
            invalidation=args.invalidation,
            model=args.model,
        )
        check = fusion.validate(candidate, existing_keys=_existing_keys())
    except fusion.FusionError as exc:
        print(f"拒绝：{exc}", file=sys.stderr)
        return 1
    if not check["ok"]:
        print("拒绝：" + "；".join(check["reasons"]), file=sys.stderr)
        return 1

    report: dict[str, Any] | None = None
    if args.evaluate:
        try:
            report = fusion_eval.evaluate(candidate, parents)
        except Exception as exc:  # noqa: BLE001 - 回测失败要显式报出来
            print(f"评估失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1

    if args.json:
        payload = {"candidate": candidate, "validation": check, "corr": corr}
        if report is not None:
            payload["evaluation"] = report
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_candidate(candidate, corr)
        if report is not None:
            _print_evaluation(report)
            print("\n未写库、未改状态。")
        elif not args.evaluate:
            print("\ndry-run：未写库，未回测。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
