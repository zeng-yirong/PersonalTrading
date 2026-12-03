"""Deterministic two-stage strategy-compose score, independent of model or market IO."""

from __future__ import annotations

import random
from collections import defaultdict
from statistics import mean, median

from app.skills.compose_auto_review import COST_KEYS, _coverage, _finite

HORIZONS = ("short", "mid", "long")
ARMS = ("baseline", "challenger")


def select_representatives(rows):
    """Select by canonical rule digest, never by backtest data or candidate ordering."""
    families = defaultdict(list)
    for row in rows:
        if row["review"] == "pass" and row["novel"]:
            families[row["family"]].append(row)
    return [min(rows, key=lambda r: r["rule_sha"]) for _, rows in sorted(families.items())]


def _grades(metrics):
    if _coverage(metrics) is None:
        raise ValueError("收益报告缺少双成本覆盖证据")
    out = []
    for key in COST_KEYS:
        record = metrics[key]
        numbers = [record.get(k) for k in ("median_return_pct", "median_excess_pct",
                                          "worst_return_pct", "worst_drawdown_pct")]
        if not all(_finite(v) for v in numbers) or not -100 <= numbers[-1] <= 0:
            raise ValueError("收益／风险报告缺少可比指标")
        out.append(numbers)
    return out


def score_arm(data, risks, gains):
    requested, rows = data["requested"], data["rows"]
    if type(requested) is not int or not 0 < requested or len(rows) > requested:
        raise ValueError("请求配额无效")
    reps = select_representatives(rows)
    usable, worthwhile, metrics, details = [], [], [], []
    for row in reps:
        scores = row.get("backtest")
        if _coverage(scores) is None:
            raise ValueError("同族代表缺少可比覆盖数据")
        if not _coverage(scores):
            continue
        default, stress = _grades(scores)
        metrics.append([default[0], default[2], default[3], max(0, default[1] - stress[1])])
        usable.append(row["family"])
        risk = risks[row["horizon"]]
        baseline_scores = row.get("simple_baseline")
        improvement = False
        if baseline_scores is not None and _coverage(baseline_scores):
            _, simple = _grades(baseline_scores)
            excess_diff, drawdown_diff = stress[1] - simple[1], stress[3] - simple[3]
            improvement = ((excess_diff >= gains["excess_pp"] and drawdown_diff >= 0)
                           or (drawdown_diff >= gains["drawdown_pp"] and excess_diff >= 0))
        ok = (default[0] > 0 and stress[1] > 0
              and min(default[2], stress[2]) >= risk["worst_return_pct"]
              and min(default[3], stress[3]) >= risk["max_drawdown_pct"] and improvement)
        if ok:
            worthwhile.append(row["family"])
        details.append({"id": row["id"], "family": row["family"], "risk_and_return_pass": ok,
                        "simple_baseline_improves": improvement})
    coverage = sum(_coverage(r.get("backtest")) is True for r in rows if r["review"] != "invalid")
    if any(_coverage(r.get("backtest")) is None for r in rows if r["review"] != "invalid"):
        raise ValueError("候选缺少成交检查")
    return dict(requested=requested, returned=len(rows),
                unknown=sum(row["review"] in {"unknown", "disagreement"} for row in rows),
                disagreements=sum(row["review"] == "disagreement" for row in rows),
                errors=data.get("invalid_dsl", 0) + sum(row["review"] == "semantic_error" for row in rows),
                covered=coverage, researchable=usable, worthwhile=worthwhile, family_details=details,
                metrics=metrics, score=10 * len(worthwhile) / requested)


def adjudicate(pairs, risks, gains, *, seed=8010, confirmation=False):
    """Use paired context differences and resample dependent contexts as a single block."""
    grades, blocks = [], defaultdict(list)
    seen = set()
    for pair in pairs:
        if pair["context_id"] in seen:
            raise ValueError("已留档的裁决输入包含重复上下文")
        seen.add(pair["context_id"])
        a, b = (score_arm(pair[name], risks, gains) for name in ARMS)
        if a["requested"] != b["requested"]:
            raise ValueError("配对名额不同")
        delta = b["score"] - a["score"]
        blocks[pair["block"]].append(delta)
        grades.append(dict(context_id=pair["context_id"], block=pair["block"], baseline=a, challenger=b))
    if len(grades) < (6 if confirmation else 30) or len(blocks) < (3 if confirmation else 6):
        return {"decision": "insufficient_evidence", "reason": "independent_contexts_or_blocks", "grades": grades}
    sums = {}
    for arm in ARMS:
        items = [p[arm] for p in grades]
        n, returned = sum(p["requested"] for p in items), sum(p["returned"] for p in items)
        metrics = [r for p in items for r in p["metrics"]]
        unknown = sum(p["unknown"] for p in items)
        if not returned or unknown / returned > 0.1 or not metrics:
            return {"decision": "insufficient_evidence", "reason": f"{arm}_unknown_or_missing_metrics",
                    "grades": grades}
        sums[arm] = dict(error_rate=sum(p["errors"] for p in items) / n,
                         coverage_rate=sum(p["covered"] for p in items) / n,
                         unknown_rate=unknown / returned, metrics=list(map(median, zip(*metrics))))
    a, b = (sums[arm] for arm in ARMS)
    guards = dict(semantic=b["error_rate"] <= a["error_rate"], coverage=b["coverage_rate"] >= a["coverage_rate"],
                  median_return=b["metrics"][0] >= a["metrics"][0] - 2,
                  worst_start=b["metrics"][1] >= a["metrics"][1] - 3,
                  drawdown=b["metrics"][2] >= a["metrics"][2] - 3,
                  slippage=b["metrics"][3] <= a["metrics"][3] + 1)
    grouped = [blocks[k] for k in sorted(blocks)]
    rng = random.Random(seed)
    draws = sorted(mean(v for block in rng.choices(grouped, k=len(grouped)) for v in block)
                   for _ in range(4000))
    lower, upper = draws[100], draws[3899]
    delta = mean(v for block in grouped for v in block)
    return dict(decision="pass" if all(guards.values()) and delta >= 1 and lower > 0 else "retain",
                delta_per_10_slots=delta, ci95=[lower, upper], independent_blocks=len(grouped),
                guards=guards, arms=sums, grades=grades)
