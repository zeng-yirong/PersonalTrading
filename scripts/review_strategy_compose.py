"""Export a version experiment for blind review and score its reviewed hypothesis families."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from secrets import token_hex

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.skills.compose_experiment import text_digest  # noqa: E402

SMOKE_FIXTURES = Path(__file__).with_name("strategy_compose_review_fixtures.json")

ARMS = ("baseline", "challenger")
REVIEW_FIELDS = ("semantics_ok", "invalidation_testable")


def _digest(report):
    return text_digest(json.dumps(report, sort_keys=True, ensure_ascii=False))


def _index(report):
    if set(report.get("versions", {})) != set(ARMS):
        raise ValueError("只能盲审明确区分基线与挑战版的报告")
    return {
        (round_id, arm, candidate["id"]): candidate
        for round_id, pair in enumerate(report["pairs"], start=1)
        for arm in ARMS for candidate in pair[arm]["candidates"]
    }


def export_review(report):
    """Return a review packet with no arm, version, returns, or original ordering."""
    key = {"report_sha256": _digest(report), "mapping": {}}
    packet = []
    for location, candidate in _index(report).items():
        token = token_hex(12)
        key["mapping"][token] = list(location)
        # v0.2 asks for a marker. Do not let it identify the arm to the reviewer.
        hypothesis = re.sub(r"^\s*假设族[：:][^；;\n]*[；;]\s*", "", candidate["hypothesis"], count=1)
        packet.append({
            "review_id": token,
            "hypothesis": hypothesis,
            "invalidation": candidate["invalidation"],
            "horizon": candidate["horizon"],
            "filters": candidate["query"]["filters"],
            "sort": candidate["query"].get("sort", []),
            "family": "",
            "semantics_ok": None,
            "invalidation_testable": None,
            "note": "",
        })
    return sorted(packet, key=lambda item: item["review_id"]), key


def score_review(report, key, reviews):
    if key["report_sha256"] != _digest(report):
        raise ValueError("盲审密钥与原始报告不匹配")
    indexed = _index(report)
    mapping = {token: tuple(location) for token, location in key["mapping"].items()}
    by_review = {entry["review_id"]: entry for entry in reviews}
    if (len(by_review) != len(reviews) or set(by_review) != set(mapping)
        or len(mapping) != len(indexed) or set(mapping.values()) != set(indexed)):
        raise ValueError("盲审条目不完整、有重复或不对应原报告")
    families = {(i, arm): set() for i, _ in enumerate(report["pairs"], start=1) for arm in ARMS}
    for token, location in mapping.items():
        entry = by_review[token]
        if any(type(entry.get(field)) is not bool for field in REVIEW_FIELDS):
            raise ValueError(f"盲审未完成：{token}")
        family = entry.get("family")
        if not isinstance(family, str) or not family.strip():
            raise ValueError(f"缺少人工判定的假设族：{token}")
        if not isinstance(entry.get("note"), str) or not entry["note"].strip():
            raise ValueError(f"缺少人工判定依据：{token}")
        if (all(entry[field] for field in REVIEW_FIELDS)
            and all(b["eligible_for_comparison"] for b in indexed[location]["backtest"].values())):
            families[location[:2]].add(family.strip().casefold())

    rounds = []
    for i, pair in enumerate(report["pairs"], start=1):
        rounds.append({arm: {
            "requested": pair[arm]["counts"]["requested"],
            "usable_families": len(families[i, arm]),
            "families": sorted(families[i, arm]),
        } for arm in ARMS})
    summary = {}
    for arm in ARMS:
        requested = sum(pair[arm]["requested"] for pair in rounds)
        usable = sum(pair[arm]["usable_families"] for pair in rounds)
        summary[arm] = {"requested": requested, "usable_families": usable,
                        "usable_families_per_10_slots": 10 * usable / requested if requested else None}
    return {
        "versions": report["versions"], "report_sha256": key["report_sha256"],
        "summary": summary, "rounds": rounds,
        "promotion_status": "manual_review_only_not_eligible_from_this_trial",
        "caveat": "按同轮同组去重，分母是请求配额。当前上下文历史对照不具备独立晋级证据。",
    }


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, content):
    with path.open("x", encoding="utf-8") as out:
        json.dump(content, out, ensure_ascii=False, indent=2)
        out.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("export", "score", "auto-smoke"))
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--key", type=Path, help="仅由实验组织者保存，不交给盲审人")
    parser.add_argument("--labels", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.action in {"export", "score"} and args.key is None:
        parser.error("export / score 需要 --key")
    report = _read(args.report)
    if args.action == "auto-smoke":
        if args.key is not None or args.labels is not None:
            parser.error("auto-smoke 不接受人工密钥或标签")
        from app.skills import compose_auto_review

        _write(args.output, compose_auto_review.smoke_review(report, _read(SMOKE_FIXTURES)))
    elif args.action == "export":
        if args.key.resolve() == args.output.resolve() or args.key.exists() or args.output.exists():
            parser.error("盲审输出与密钥必须是两个不同的新文件")
        packet, key = export_review(report)
        _write(args.key, key)
        _write(args.output, packet)
    else:
        if args.labels is None:
            parser.error("score 需要 --labels 指定填写后的盲审文件")
        _write(args.output, score_review(report, _read(args.key), _read(args.labels)))


if __name__ == "__main__":
    main()
