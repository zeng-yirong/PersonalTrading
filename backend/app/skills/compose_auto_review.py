"""Offline SC-0 blind-review smoke test. This module cannot authorize a release."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from app.screener.fields import BY_NAME, NUMERIC_KINDS
from app.screener.query import ScreenQuery
from app.skills.compose_experiment import text_digest

ARMS = ("baseline", "challenger")
COST_KEYS = ("5.0", "15.0")
UNKNOWN_LIMIT = 0.10


@dataclass(frozen=True)
class Verdict:
    status: str
    evidence: str
    family: str | None = None


def review_patterns(item: dict) -> Verdict:
    """Smoke reviewer A: narrow, full-match grammar; free prose is unknown."""
    claim = re.fullmatch(r"(财报后漂移|公告后动量)：fd_pead(越大|越小)越优先。", item["hypothesis"])
    if not claim:
        return Verdict("unknown", "A: 假设不在已校验的规则语域内")
    descending = claim[2] == "越大"
    sort = item["sort"][:1]
    if not descending or sort != [{"field": "fd_pead", "desc": True}]:
        return Verdict("reject", "A: 正向漂移假设要求 fd_pead 降序且方向一致")
    if item["filters"] != [{"field": "fd_pead", "op": ">", "value": 0}]:
        return Verdict("unknown", "A: 未覆盖的筛选组合")
    failure = item["invalidation"]
    if failure == "表现不好就失效。":
        return Verdict("reject", "A: 缺失可计算指标与阈值")
    if not re.fullmatch(r"若近12个月组合对沪深300超额年化中位数不大于0，则失效。", failure):
        return Verdict("unknown", "A: 未覆盖的失效条件")
    return Verdict("pass", "A: 正漂移过滤、降序、12个月超额中位数≤0", "pead_continuation")


def review_clauses(item: dict) -> Verdict:
    """Smoke reviewer B: literal clause and rule-table checks, independent of A."""
    clauses = {
        "财报后漂移：fd_pead越大越优先。": 1, "公告后动量：fd_pead越大越优先。": 1,
        "财报后漂移：fd_pead越小越优先。": -1, "公告后动量：fd_pead越小越优先。": -1,
    }
    direction = clauses.get(item["hypothesis"])
    if direction is None:
        return Verdict("unknown", "B: 未识别已校验的假设")
    primary = next(iter(item["sort"]), {})
    if direction == -1 or primary.get("field") != "fd_pead" or primary.get("desc") is not True:
        return Verdict("reject", "B: 主排序与正公告漂移不符")
    conditions = [(f["field"], f["op"], f["value"]) for f in item["filters"]]
    if conditions != [("fd_pead", ">", 0)]:
        return Verdict("unknown", "B: 无法验证此筛选逻辑")
    failure = item["invalidation"]
    if failure == "表现不好就失效。":
        return Verdict("reject", "B: 失效条件没有量化定义")
    parts = failure.split("，")
    if parts != ["若近12个月组合对沪深300超额年化中位数不大于0", "则失效。"]:
        return Verdict("unknown", "B: 无法验证此失效条件")
    return Verdict("pass", "B: 字段方向、主排序及基准／阈值可核对", "pead_continuation")


REVIEWERS = {"patterns-smoke-v1": review_patterns, "clauses-smoke-v1": review_clauses}


def _validate_query(payload: dict) -> ScreenQuery:
    query = ScreenQuery.from_dict(payload)
    query.where()
    query.order_by()
    for raw in payload.get("sort", []):
        if not isinstance(raw, dict) or type(raw.get("desc")) is not bool or not raw.get("field"):
            raise ValueError("评审要求规范化的排序及布尔方向")
    for f in query.filters:
        values = f.value if f.op in {"in", "between"} else [f.value]
        if BY_NAME[f.field].kind in NUMERIC_KINDS:
            if any(not _finite(v) for v in values):
                raise ValueError("数值筛选须使用有限数字")
        elif any(not isinstance(v, str) for v in values):
            raise ValueError("文本筛选须使用字符串")
    return query


def _finite(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _blind_candidate(candidate: dict, query: ScreenQuery) -> dict:
    # No name, id, position, provenance, arm, results or challenger-only label.
    hypothesis = re.sub(r"^\s*假设族[：:][^；;\n]*[；;]\s*", "", candidate["hypothesis"], count=1)
    return {
        "hypothesis": hypothesis,
        "invalidation": candidate["invalidation"],
        "horizon": candidate["horizon"],
        "filters": [dict(field=f.field, op=f.op, value=f.value) for f in query.filters],
        "sort": [dict(s) for s in query.sort],
        "universe": dict(asset_type=query.asset_type, boards=query.boards,
                         industries=query.industries, exclude_st=query.exclude_st),
    }


def _coverage(backtest: dict) -> bool | None:
    # Missing cost or metric is not equivalent to a proven failure / zero trades.
    if not isinstance(backtest, dict) or not all(isinstance(backtest.get(k), dict) for k in COST_KEYS):
        return None
    checks = []
    for k in COST_KEYS:
        row = backtest[k]
        starts, traded = row.get("start_count"), row.get("traded_start_count")
        exposure, trades = row.get("median_exposure_pct"), row.get("median_trades_per_start")
        if (type(starts) is not int or type(traded) is not int or not 0 <= traded <= starts or not starts
            or not _finite(exposure) or not 0 <= exposure <= 100 or not _finite(trades) or trades < 0):
            return None
        checks.append(2 * traded >= starts and exposure >= 5)
    return all(checks)


def _review(item: dict) -> tuple[str, dict]:
    verdicts = {name: asdict(reviewer(item)) for name, reviewer in REVIEWERS.items()}
    a, b = verdicts.values()
    if a["status"] == b["status"] == "pass" and a["family"] == b["family"] and a["family"]:
        return "pass", verdicts
    if a["status"] == b["status"] == "reject":
        return "reject", verdicts
    return ("unknown" if a["status"] == b["status"] == "unknown" else "disagreement"), verdicts


def validate_reviewers(fixtures: list[dict]) -> None:
    """Both individual reviewers must pass fixed positive, negative and abstention cases."""
    required = {"positive", "same_family", "reverse_sort", "vague_failure", "unknown"}
    if len(fixtures) != len(required) or {row["case"] for row in fixtures} != required:
        raise ValueError("固定盲评校验集不完整")
    for row in fixtures:
        for name, reviewer in REVIEWERS.items():
            result = reviewer(row["item"])
            if (result.status, result.family) != (row["status"], row.get("family")) or not result.evidence:
                raise ValueError(f"盲评校验集未通过：{name}/{row['case']}")


def smoke_review(report: dict, fixtures: list[dict]) -> dict:
    validate_reviewers(fixtures)
    if (report.get("evidence_scope") != "retrospective_current_context"
        or set(report.get("versions", {})) != set(ARMS)
        or report.get("slippage_bps") != [5, 15] or not report.get("pairs")):
        raise ValueError("仅接受有冻结双版本及 5/15 bp 两档的探索报告")
    rounds = []
    for pair in report["pairs"]:
        reviewed = {}
        for arm in ARMS:
            data = pair[arm]
            requested = data["counts"]["requested"]
            if type(requested) is not int or requested < 1 or len(data["candidates"]) > requested:
                raise ValueError("请求配额与候选数量不一致")
            rows, seen = [], set()
            for item in data["candidates"]:
                cid = item["id"]
                if cid in seen:
                    raise ValueError("同组候选 ID 冲突")
                seen.add(cid)
                try:
                    query = _validate_query(item["query"])
                except (ValueError, TypeError, KeyError, OverflowError) as exc:
                    rows.append({"id": cid, "status": "invalid_dsl", "error_type": type(exc).__name__})
                    continue
                blind = _blind_candidate(item, query)
                decision, verdicts = _review(blind)
                coverage = _coverage(item.get("backtest"))
                rows.append(dict(id=cid, status=decision, reviewers=verdicts, coverage=coverage,
                                 median_trades_per_start={k: item["backtest"][k]["median_trades_per_start"]
                                                          for k in COST_KEYS} if coverage is not None else None))
            # Report the provisional diagnostic, not the researchable count:
            # the smoke input has no validated library-family novelty registry.
            families = {next(iter(row["reviewers"].values()))["family"] for row in rows
                        if row["status"] == "pass" and row["coverage"]}
            reviewed[arm] = dict(requested=requested, candidates=rows,
                                 provisional_families=sorted(families))
        if reviewed["baseline"]["requested"] != reviewed["challenger"]["requested"]:
            raise ValueError("两组请求名额必须成对相等")
        rounds.append(reviewed)
    summary = {}
    for arm in ARMS:
        rows = [row for pair in rounds for row in pair[arm]["candidates"]]
        requested = sum(pair[arm]["requested"] for pair in rounds)
        families = sum(len(pair[arm]["provisional_families"]) for pair in rounds)
        unknown = sum(row["status"] in {"unknown", "disagreement"}
                      or (row["status"] == "pass" and row["coverage"] is None) for row in rows)
        summary[arm] = dict(requested=requested, returned=len(rows), unknown=unknown,
                            disagreements=sum(row["status"] == "disagreement" for row in rows),
                            unknown_rate=unknown / len(rows) if rows else None,
                            unknown_limit_exceeded=bool(rows and unknown / len(rows) > UNKNOWN_LIMIT),
                            provisional_families_per_10_slots=10 * families / requested,
                            researchable_families=None, worth_researching_families=None)

    def digest(data):
        return text_digest(json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False))

    reasons = ["探索报告不具独立时点验收资格", "离线评审仅覆盖固定语域，不代表正式评审",
               "未接入完整的存量假设族对照、分周期风险线与同仓位基线"]
    if any(row["unknown_limit_exceeded"] for row in summary.values()):
        reasons.append("至少一组未知率超过 10%")
    return dict(protocol="SC-0-offline-smoke-v1", decision="insufficient_evidence",
                promotion_eligible=False, report_sha256=digest(report), fixture_sha256=digest(fixtures),
                reviewer_code_sha256=text_digest(Path(__file__).read_text(encoding="utf-8")),
                reviewer_configs=list(REVIEWERS), summary=summary, rounds=rounds, reasons=reasons)
