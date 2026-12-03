"""Compare generation with/without strategy-compose, without saving candidates or audits."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from statistics import median

from generate import _ai_composer, generator
from app.backtest import spec
from app.skills.compose_experiment import BASE_VERSION, CHALLENGER_VERSION, pinned_skill, text_digest
from app.strategy import stability

MIN_TRADE_START_SHARE = 0.5
MIN_MEDIAN_EXPOSURE_PCT = 5.0


def compare(start, end, model, quota, rounds, stress_bps, *, versions=None, capture=None):
    context = generator.ai_context()
    version_info = None
    if versions:
        if capture is None:
            raise ValueError("版本对照须写入独立的实验留档")
        if versions[0] == versions[1]:
            raise ValueError("基线与挑战版必须不同")
        version_skills = dict(zip(("baseline", "challenger"), map(pinned_skill, versions)))
        arms = {
            arm: _ai_composer(model, audit=False, experiment_skill=skill)
            for arm, skill in version_skills.items()
        }
        version_info = {
            arm: {"label": skill.label, "sha256": text_digest(skill.text)}
            for arm, skill in version_skills.items()
        }
        snapshot = dict(context, rule_keys=sorted(context["rule_keys"], key=repr))
        encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
        context_sha256 = text_digest(encoded)
        capture({"event": "frozen_context", "context": snapshot, "context_sha256": context_sha256,
                 "versions": version_info, "start": start.isoformat(), "end": end.isoformat(),
                 "quota": quota, "rounds": rounds, "requested_model": model,
                 "slippage_bps": [spec.DEFAULT_SLIPPAGE_BPS, stress_bps]})
    else:
        arms = {
            "without_skill": _ai_composer(model, use_skill=False, audit=False),
            "with_skill": _ai_composer(model, use_skill=True, audit=False),
        }
    pairs = []
    actual_models = set()
    for index in range(rounds):
        pair = {}
        # Alternate ordering to reduce effects of changing provider load.
        order = list(arms) if index % 2 == 0 else list(reversed(arms))
        for arm in order:
            stats = {}
            trace = {} if capture else None
            try:
                items = generator.from_ai(arms[arm], quota, context, diagnostics=stats, trace=trace)
            except (Exception, SystemExit) as exc:
                if capture:
                    capture({"event": "generation_failed", "round": index + 1, "arm": arm,
                             "error_type": type(exc).__name__})
                raise
            pair[arm] = {"counts": stats, "candidates": [
                {**item, "params": {}, "status": "candidate",
                 "invalidation_review": None} for item in items
            ]}
            if capture:
                capture({"event": "generation", "round": index + 1, "arm": arm,
                         **pair[arm], **trace})
            if version_info and stats["skill_version"] != version_info[arm]["label"]:
                raise ValueError("实际注入的 Skill 与冻结实验版本不一致")
            actual_models.add(stats["model"])
        if len(actual_models) != 1:
            raise ValueError("实验使用了不同的实际模型，不能对照")
        pairs.append(pair)
    report = evaluate(start, end, pairs, stress_bps)
    if version_info:
        report.update(versions=version_info, context_sha256=context_sha256,
                      evidence_scope="retrospective_current_context",
                      promotion_status="not_eligible_from_this_trial")
    return report


def _grade(row):
    phases = row["phases"]
    filled = sum(p["trades"] > 0 for p in phases)
    share = filled / len(phases)
    exposure = median(p["exposure_pct"] for p in phases)
    flags = []
    if not filled:
        flags.append("no_fills")
    elif share < MIN_TRADE_START_SHARE:
        flags.append("low_trade_start_coverage")
    if exposure < MIN_MEDIAN_EXPOSURE_PCT:
        flags.append("low_exposure")
    return {
        "median_return_pct": row["median"],
        "median_excess_pct": row["median_excess"],
        "worst_return_pct": row["low"],
        "worst_drawdown_pct": min(p["max_drawdown_pct"] for p in phases),
        "start_spread_pp": row["spread"],
        "start_count": len(phases),
        "traded_start_count": filled,
        "traded_start_share": share,
        "median_trades_per_start": median(p["trades"] for p in phases),
        "median_exposure_pct": exposure,
        "coverage_flags": flags,
        "eligible_for_comparison": not flags,
    }


def evaluate(start, end, pairs, stress_bps):
    costs = (spec.DEFAULT_SLIPPAGE_BPS, stress_bps)
    # One feature build per cost level, rather than one per cost level per round.
    # A rule ID ignores horizon, so use the (rule, horizon) pair as the backtest key.
    items = [s for pair in pairs for arm in pair.values() for s in arm["candidates"]]
    by_config = {f"{s['id']}:{s['horizon']}": {**s, "id": f"{s['id']}:{s['horizon']}"}
                 for s in items}
    metrics = {}
    data_window = None
    if by_config:
        for bps in costs:
            report = stability.calculate(start, end, list(by_config.values()), slippage_bps=bps)
            if data_window is not None and data_window != report.get("window"):
                raise ValueError("两档滑点回测的行情窗口指纹不同，不能对照")
            data_window = report.get("window")
            metrics[bps] = {row["id"]: _grade(row) for row in report["strategies"]}
    for item in items:
        key = f"{item['id']}:{item['horizon']}"
        item["backtest"] = {str(bps): metrics[bps][key] for bps in costs}
        item["slippage_excess_delta_pp"] = (
            metrics[stress_bps][key]["median_excess_pct"] -
            metrics[costs[0]][key]["median_excess_pct"]
        )
    summary = {}
    for arm in pairs[0]:
        counts = [p[arm]["counts"] for p in pairs]
        candidates = [s for p in pairs for s in p[arm]["candidates"]]
        covered = [
            s for s in candidates
            if all(s["backtest"][str(bps)]["eligible_for_comparison"] for bps in costs)
        ]
        requested, checked, valid, repeated = [
            sum(c[k] for c in counts) for k in ("requested", "checked", "valid", "duplicates")
        ]
        summary[arm] = {
            "requested": requested, "checked": checked, "valid": valid,
            "valid_rate": valid / checked if checked else None,
            "duplicate_rate_among_valid": repeated / valid if valid else None,
            "accepted": len(candidates),
            "unique_accepted_rules": len({s["id"] for s in candidates}),
            "coverage_qualified": len(covered),
            "coverage_excluded": len(candidates) - len(covered),
            "positive_median_absolute_return": sum(
                s["backtest"][str(costs[0])]["median_return_pct"] > 0 for s in covered
            ),
            "median_of_candidate_absolute_return_medians_pct": median(
                s["backtest"][str(costs[0])]["median_return_pct"] for s in covered
            ) if covered else None,
            "median_of_candidate_excess_medians_pct": median(
                s["backtest"][str(costs[0])]["median_excess_pct"] for s in covered
            ) if covered else None,
            "median_slippage_excess_delta_pp": median(
                s["slippage_excess_delta_pp"] for s in covered
            ) if covered else None,
        }
    return {
        "start": start.isoformat(), "end": end.isoformat(),
        "window": data_window,
        "coverage_rules": {
            "min_traded_start_share": MIN_TRADE_START_SHARE,
            "min_median_exposure_pct": MIN_MEDIAN_EXPOSURE_PCT,
            "aggregation": "覆盖须在两档滑点下都达标；只影响本报告组内收益汇总，不影响策略库晋级。",
        },
        "slippage_bps": costs, "summary": summary, "pairs": pairs,
        "caveat": "使用当前策略库上下文的历史对照，不是样本外验证；失效条件的可验证性需人工复核。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--regrade", type=Path, help="使用现有对照报告的候选、日期和滑点重新评估，不调用模型")
    parser.add_argument("--baseline", choices=(BASE_VERSION, CHALLENGER_VERSION))
    parser.add_argument("--challenger", choices=(BASE_VERSION, CHALLENGER_VERSION))
    parser.add_argument("--capture", type=Path, help="版本对照的本地 JSONL 留档（包含输入摘要与原始候选）")
    parser.add_argument("--model", default="")
    parser.add_argument("--quota", type=int, default=3, choices=range(1, 6))
    parser.add_argument("--rounds", type=int, default=3, choices=range(1, 11))
    parser.add_argument("--stress-bps", type=float, default=15.0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("输出须为已存在目录中的新文件")
    version_trial = bool(args.baseline or args.challenger or args.capture)
    if version_trial and (
        args.regrade or not args.baseline or not args.challenger or not args.capture
        or args.baseline == args.challenger or args.capture.exists()
        or args.capture.resolve() == args.output.resolve() or not args.capture.parent.is_dir()
    ):
        parser.error("版本对照须指定两个不同版本和单独的新 --capture 文件，不能与 --regrade 并用")
    if args.regrade:
        if args.start or args.end:
            parser.error("--regrade 沿用原报告日期，请勿另外指定 --start 或 --end")
        original = json.loads(args.regrade.read_text(encoding="utf-8"))
        if original["slippage_bps"][0] != spec.DEFAULT_SLIPPAGE_BPS:
            parser.error("原报告基准滑点与当前默认值不同，不能用当前口径复评")
        report = evaluate(date.fromisoformat(original["start"]), date.fromisoformat(original["end"]),
                          original["pairs"], original["slippage_bps"][1])
        for key in ("versions", "context_sha256", "evidence_scope", "promotion_status"):
            if key in original:
                report[key] = original[key]
        report["regraded_from"] = str(args.regrade)
    else:
        if not args.start or not args.end or args.end <= args.start:
            parser.error("须给出起止日期，且结束日期晚于开始日期")
        if not spec.DEFAULT_SLIPPAGE_BPS < args.stress_bps <= 200:
            parser.error("压力滑点须高于默认且不大于 200 bp")
        if version_trial:
            with args.capture.open("x", encoding="utf-8") as log:
                def write_event(event):
                    log.write(json.dumps(event, ensure_ascii=False) + "\n")
                    log.flush()

                report = compare(args.start, args.end, args.model, args.quota, args.rounds,
                                 args.stress_bps, versions=(args.baseline, args.challenger),
                                 capture=write_event)
        else:
            report = compare(args.start, args.end, args.model, args.quota, args.rounds, args.stress_bps)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(report, out, ensure_ascii=False, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
