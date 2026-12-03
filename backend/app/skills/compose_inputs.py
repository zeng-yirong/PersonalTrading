"""Frozen, operator-owned input contract for retrospective compose evolution."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.skills.compose_auto_review import _finite
from app.skills.compose_score import HORIZONS
from app.skills.registry import digest

MAX_CONTEXTS = 50
MIN_BLOCKS = 6


def file_sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _read(path, expected):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"冻结摘要不符：{path.name}")
    return json.loads(raw)


def _inside(root, relative):
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("冻结输入必须位于策略目录下的普通文件")
    return path


def _blocks(rows):
    """Merge overlapping market windows or shared source lineages transitively."""
    parent = list(range(len(rows)))

    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i

    for i, row in enumerate(rows):
        for j, other in enumerate(rows[:i]):
            if (row["lineage"] == other["lineage"]
                or (row["start"] <= other["end"] and other["start"] <= row["end"])):
                parent[root(i)] = root(j)
    for i, row in enumerate(rows):
        row["block"] = f"block-{root(i)}"


def cohort_count(path, policy_sha):
    policy = _read(Path(path), policy_sha)
    cohorts = policy.get("cohorts")
    if cohorts is None:
        return 1
    if (not isinstance(cohorts, list) or not 1 <= len(cohorts) <= 12
        or any(not isinstance(c, dict) or set(c) != {"inventory_file", "inventory_sha256"} for c in cohorts)):
        raise ValueError("封存队列格式错误")
    return len(cohorts)


def load(path, policy_sha, today, *, cohort=0, verify_market=True):
    path = Path(path).resolve(strict=True)
    policy = _read(path, policy_sha)
    if "cohorts" in policy:
        policy.update(policy["cohorts"][cohort])
    if policy.get("schema") != "compose-evolution-v1" or policy.get("external_data_scope") != "anonymized_rules_only":
        raise ValueError("未授权自动评审的数据范围或政策格式不符")
    models = [policy["generator_model"], *policy["review_models"]]
    if len(models) != 3 or len(set(models)) != 3 or any(not isinstance(m, str) or not m.strip() for m in models):
        raise ValueError("生成器和两套独立评审必须固定为三个不同实际模型")
    if type(policy["quota"]) is not int or not 2 <= policy["quota"] <= 10:
        raise ValueError("自动实验配额不合法")
    if type(policy["window_days"]) is not int or not 180 <= policy["window_days"] <= 730:
        raise ValueError("回测窗口须预注册为 180–730 天")
    for h in HORIZONS:
        if not all(_finite(v) and -100 < v < 0 for v in
                   [policy["risk"][h]["worst_return_pct"], policy["risk"][h]["max_drawdown_pct"]]):
            raise ValueError("短中长周期风险线必须分别预注册")
    if not all(_finite(policy["simple_gain"][k]) and 0 < policy["simple_gain"][k] <= 100
               for k in ("excess_pp", "drawdown_pp")):
        raise ValueError("简单基线的改善幅度必须预注册")
    if not isinstance(policy["threshold_basis"], str) or not policy["threshold_basis"].strip():
        raise ValueError("必须记录开发集风险线和基线定标依据")
    if policy.get("market_provenance") != "certified_point_in_time":
        raise ValueError("缺少可追溯的时点行情快照")
    root = path.parent
    archive = _inside(root, policy["market_file"])
    inventory = _read(_inside(root, policy["inventory_file"]), policy["inventory_sha256"])
    if not isinstance(inventory, list) or len(inventory) > MAX_CONTEXTS + 12:
        raise ValueError("冻结历史上下文数量不合法")
    rows, keys, ids, as_of_keys = [], set(), set(), set()
    for receipt in inventory:
        blob = _read(_inside(root, receipt["file"]), receipt["sha256"])
        as_of = date.fromisoformat(blob["as_of"])
        if blob.get("schema") != "compose-pit-v1" or blob["source_type"] not in {"contemporaneous", "archived_as_of"}:
            raise ValueError("不接受借用当前上下文回看历史")
        captured = datetime.fromisoformat(blob["captured_at"])
        if captured.tzinfo is None:
            raise ValueError("历史快照必须保存时区")
        local_capture = captured.astimezone(timezone(timedelta(hours=8))).date()
        if (not as_of <= local_capture <= today or date.fromisoformat(blob["max_input_date"]) > as_of
            or (blob["source_type"] == "contemporaneous" and local_capture != as_of)
            or not all(isinstance(blob.get(k), str) and blob[k].strip()
                       for k in ("context_id", "lineage", "source_ref"))):
            raise ValueError("生成输入的历史时点不可核查")
        content_key = digest(blob["context"])
        if blob["context_id"] in ids or content_key in keys or as_of in as_of_keys:
            raise ValueError("历史上下文的日期、标识或实质内容重复")
        ids.add(blob["context_id"])
        keys.add(content_key)
        as_of_keys.add(as_of)
        start, end = as_of + timedelta(days=1), as_of + timedelta(days=policy["window_days"])
        if end > today or receipt["partition"] not in {"development", "holdout", "confirmation"}:
            raise ValueError("仅接受已结束窗口和确定的历史分区")
        rows.append(dict(context_id=blob["context_id"], context_sha=content_key, snapshot_sha=receipt["sha256"],
                         lineage=blob["lineage"], as_of=as_of, start=start, end=end,
                         partition=receipt["partition"], context=blob["context"]))
    rows.sort(key=lambda r: (r["as_of"], r["context_id"]))
    _blocks(rows)
    development = [r for r in rows if r["partition"] == "development"]
    holdout = [r for r in rows if r["partition"] == "holdout"]
    confirmation = [r for r in rows if r["partition"] == "confirmation"]
    partitions = [{r["block"] for r in part} for part in (development, holdout, confirmation)]
    if (not 3 <= len(development) <= 12 or not 30 <= len(holdout) or not 6 <= len(confirmation)
        or len(holdout) + len(confirmation) > MAX_CONTEXTS
        or len({r["block"] for r in development}) < 3 or len({r["block"] for r in holdout}) < MIN_BLOCKS
        or len(partitions[2]) < 3 or sum(map(len, partitions)) != len(set.union(*partitions))):
        raise ValueError("历史样本不足，或开发、主验收、隔离复核的行情块／来源不隔离")
    if verify_market and (archive.with_name(archive.name + ".wal").exists() or file_sha(archive) != policy["market_sha256"]):
        raise ValueError("行情快照不是已 checkpoint 的冻结文件或摘要不符")
    return policy, archive, development, holdout, confirmation
