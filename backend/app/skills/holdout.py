"""技能留出评估审计 + 晋级留档（P4-2）。

模块只负责“把已经跑完的留出评估核对清楚并留档”，不重新调用模型、不改策略。
协议和报告由具体 Skill 模块产出（首个是 ``strategy-compose``）；这里检查：

* 开发 / 留出 / 隔离复核三段的上下文与块是否互斥；
* 报告里的配对是否与冻结协议逐条一致；
* 留出区间是否登记、是否与其他运行重叠；
* 报告摘要、协议摘要、发布记录是否自洽。

``archive_run`` 把审计结果和留出/复核指标写成 JSON + Markdown，放在
``reports/skill-releases/``；不写数据库、不改正式指针。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from app.db import connection
from app.skills import registry

MIN_HOLDOUT = 30
MIN_CONFIRMATION = 6
MIN_BLOCKS = 3
MAX_DEVELOPMENT = 12
PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _load(run_id: int) -> Optional[dict[str, Any]]:
    with connection() as db:
        row = db.execute("SELECT * FROM skill_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["protocol_obj"] = json.loads(data["protocol"] or "{}")
        data["report_obj"] = json.loads(data["report"] or "null")
        return data


def _pairs(report: dict[str, Any], key: str) -> list[tuple[str, str]]:
    return [
        (str(item.get("context_id")), str(item.get("block")))
        for item in report.get(key) or []
    ]


def _meta(protocol: dict[str, Any], key: str) -> list[tuple[str, str]]:
    return [
        (str(item.get("context_id")), str(item.get("block")))
        for item in protocol.get(key) or []
    ]


def _overlap(left: tuple[str, str], right: tuple[str, str]) -> bool:
    return not (left[1] < right[0] or right[1] < left[0])


def audit_run(run_id: int) -> dict[str, Any]:
    """核对一次留出评估；返回 checks 与 pass/fail。"""
    run = _load(run_id)
    if run is None:
        return {"run_id": run_id, "ok": False, "status": "fail", "checks": [],
                "reason": "run_missing"}

    checks: list[dict[str, Any]] = []

    def add(name: str, ok: Optional[bool], detail: Any = None) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    protocol = run["protocol_obj"]
    report = run["report_obj"]
    add("report_present", report is not None)
    if not isinstance(report, dict):
        return {"run_id": run_id, "ok": False, "status": "fail", "checks": checks,
                "reason": "report_missing", "run": run}

    add("report_sha", registry.digest(report) == run["report_sha"],
        "报告摘要与落库 SHA 不一致" if registry.digest(report) != run["report_sha"] else None)

    development = _meta(protocol, "development")
    holdout = _meta(protocol, "holdout")
    confirmation = _meta(protocol, "confirmation")
    add(
        "partition_counts",
        3 <= len(development) <= MAX_DEVELOPMENT
        and len(holdout) >= MIN_HOLDOUT and len(confirmation) >= MIN_CONFIRMATION,
        {"development": len(development), "holdout": len(holdout),
         "confirmation": len(confirmation)},
    )
    blocks = [
        {block for _, block in development},
        {block for _, block in holdout},
        {block for _, block in confirmation},
    ]
    add(
        "block_isolation",
        len({item for group in blocks for item in group}) == sum(len(group) for group in blocks)
        and all(len(group) >= MIN_BLOCKS for group in blocks),
        [sorted(group) for group in blocks],
    )
    add("development_pairs", _pairs(report, "pairs") == holdout)
    add("confirmation_pairs", _pairs(report, "confirmation_pairs") == confirmation)

    expected = {(item.get("start"), item.get("end")) for item in protocol.get("holdout", [])}
    expected |= {(item.get("start"), item.get("end")) for item in protocol.get("confirmation", [])}
    with connection() as db:
        rows = db.execute(
            "SELECT start,end FROM skill_eval_windows WHERE skill_id=? AND run_id=?",
            (run["skill_id"], run_id),
        ).fetchall()
        recorded = {(row["start"], row["end"]) for row in rows}
        others = db.execute(
            "SELECT start,end FROM skill_eval_windows WHERE skill_id=? AND run_id<>?",
            (run["skill_id"], run_id),
        ).fetchall()
        reused = any(
            _overlap((row["start"], row["end"]), (start, end))
            for row in others
            for start, end in expected
        )
    add("windows_recorded", recorded == expected,
        {"expected": sorted(expected), "recorded": sorted(recorded)})
    add("windows_not_reused", not reused, "留出区间与其他运行重叠" if reused else None)

    bindings = report.get("bindings") or {}
    add("protocol_binding", bindings.get("protocol_sha") == registry.digest(protocol))
    if run["state"] == "published":
        with connection() as db:
            release = db.execute(
                "SELECT new_version FROM skill_releases WHERE run_id=? AND action='publish' "
                "ORDER BY id DESC LIMIT 1", (run_id,),
            ).fetchone()
        add("release_recorded", bool(release) and release["new_version"] == run["challenger"])
        add("primary_pass", report.get("primary_decision") == "pass")
        add(
            "confirmation_pass",
            (report.get("confirmation_result") or {}).get("decision") == "pass",
        )

    failed = [item["name"] for item in checks if item["ok"] is False]
    status = "fail" if failed else "pass"
    return {
        "run_id": run_id,
        "skill_id": run["skill_id"],
        "state": run["state"],
        "baseline": run["baseline"],
        "challenger": run["challenger"],
        "ok": status == "pass",
        "status": status,
        "checks": checks,
        "failed": failed,
        "run": run,
    }


def promotion_record(run_id: int) -> dict[str, Any]:
    audit = audit_run(run_id)
    if "run" not in audit:
        return {
            "schema": "skill-holdout-v1", "run_id": run_id,
            "audit": {"ok": False, "status": "fail", "reason": audit.get("reason")},
            "holdout": {}, "confirmation": None, "release": None,
        }
    run = audit["run"]
    protocol = run["protocol_obj"]
    report = run["report_obj"] or {}
    release = None
    with connection() as db:
        row = db.execute(
            "SELECT created,action,old_version,new_version,reason FROM skill_releases "
            "WHERE run_id=? ORDER BY id DESC LIMIT 1", (run_id,),
        ).fetchone()
        if row:
            release = dict(row)
    return {
        "schema": "skill-holdout-v1",
        "run_id": run_id,
        "skill_id": run["skill_id"],
        "state": run["state"],
        "started": run["started"],
        "baseline": run["baseline"],
        "challenger": run["challenger"],
        "protocol_sha": registry.digest(protocol),
        "report_sha": run["report_sha"],
        "audit": {key: audit[key] for key in ("ok", "status", "failed", "checks")},
        "holdout": {
            "contexts": len(protocol.get("holdout") or []),
            "blocks": len({item.get("block") for item in protocol.get("holdout") or []}),
            "decision": report.get("primary_decision"),
            "delta_per_10_slots": report.get("delta_per_10_slots"),
            "ci95": report.get("ci95"),
            "guards": report.get("guards"),
        },
        "confirmation": report.get("confirmation_result"),
        "release": release,
    }


def _markdown(record: dict[str, Any]) -> str:
    audit = record["audit"]
    holdout = record.get("holdout") or {}
    lines = [
        f"# Skill 留出评估留档：{record.get('skill_id', 'unknown')} run {record['run_id']}",
        "",
        f"- 状态：{record.get('state', 'missing')}",
        f"- 基线 → 挑战版：`{record.get('baseline')}` → `{record.get('challenger')}`",
        f"- 审计：{audit['status']}",
        f"- 留出：{holdout.get('contexts', 0)} 个上下文 / {holdout.get('blocks', 0)} 块；"
        f"裁决 {holdout.get('decision')}；Δ/10 名额 {holdout.get('delta_per_10_slots')}；"
        f"95% CI {holdout.get('ci95')}",
    ]
    confirmation = record.get("confirmation") or {}
    if confirmation:
        lines.append(
            f"- 隔离复核：{confirmation.get('decision')}；"
            f"Δ/10 名额 {confirmation.get('delta_per_10_slots')}；"
            f"95% CI {confirmation.get('ci95')}"
        )
    release = record.get("release")
    if release:
        lines.append(f"- 发布：{release.get('action')} {release.get('old_version')} → "
                     f"{release.get('new_version')}（{release.get('reason')}）")
    lines += ["", "## 审计项", "", "| 检查 | 结果 | 细节 |", "|---|---|---|"]
    for item in audit.get("checks") or []:
        value = "✅" if item.get("ok") is True else "❌" if item.get("ok") is False else "—"
        lines.append(f"| {item.get('name')} | {value} | `{item.get('detail')}` |")
    lines += ["", "> 只读留档：不调用模型、不写数据库、不改正式指针。"]
    return "\n".join(lines) + "\n"


def archive_run(run_id: int, output_dir: Optional[Path] = None) -> dict[str, Any]:
    record = promotion_record(run_id)
    root = Path(output_dir) if output_dir else PROJECT_ROOT / "reports" / "skill-releases"
    root.mkdir(parents=True, exist_ok=True)
    slug = f"{record.get('skill_id', 'unknown')}-run-{run_id:04d}"
    json_path = root / f"{slug}.json"
    md_path = root / f"{slug}.md"
    json_path.write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    md_path.write_text(_markdown(record), encoding="utf-8")
    return {"record": record, "json": str(json_path), "markdown": str(md_path)}
