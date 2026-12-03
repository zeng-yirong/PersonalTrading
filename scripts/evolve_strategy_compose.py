"""Weekly, historical-only evolution of strategy-compose; never inserts research candidates."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
from collections import defaultdict
from dataclasses import replace
from datetime import date
from pathlib import Path

from generate import _ai_composer, generator
from compare_strategy_compose import _grade
from app import db, skills
from app.agents.llm import ChatClient
from app.backtest import budget, spec
from app.config import Settings, settings
from app.data import store as market
from app.screener.fields import BY_NAME
from app.screener.query import ScreenQuery
from app.skills import compose_inputs as inputs, compose_judge as judge, compose_score as score, registry
from app.skills.compose_auto_review import _validate_query
from app.skills.compose_experiment import BASE_SHA256, text_digest
from app.strategy import horizon, stability

SID = "strategy-compose"
FIXTURES = Path(__file__).with_name("strategy_compose_formal_fixtures.json")
PATCHES = {
    "duplicates": ("不同候选要有实质不同的选股逻辑，不要把同一个想法拆成几条相近策略。",
                   "先按主要收益逻辑和主排序分组；只改阈值或辅助过滤时，同组只给一个代表。"),
    "semantic_error": ("排序应对应同一个假设，不为凑指标而叠加条件。",
                       "逐条用字段公式核对正负、量纲及阈值；再核对主排序的优先方向。"),
    "untestable": ("写可实际复核的失效条件，交代观察范围、指标和失败阈值。",
                   "写失效条件时，明确可计算的样本、时间窗、指标、方向和数值阈值。"),
}


def _transport(model, system, user):
    client = ChatClient(model=model)
    if not client.available()[0]:
        raise ValueError("模型未配置")
    # Bypass multi-request repair/retry: one reservation = at most one billing event.
    text = asyncio.run(client.complete(system, user, max_tokens=2400, temperature=0.0, retries=1))
    if client.last_response_model != model or client.last_finish_reason == "length":
        raise ValueError("实际模型与冻结版本不符或输出截断")
    return judge.exact_json(text)


def _field_meta():
    return {name: dict(name=name, label=BY_NAME[name].label, unit=BY_NAME[name].unit or "无量纲",
                       definition=BY_NAME[name].description,
                       **({"interpretation": generator.AI_FIELD_INTERPRETATION[name]}
                          if name in generator.AI_FIELD_INTERPRETATION else {}))
            for name in generator.AI_FIELD_NAMES}


def _context(archived):
    names = archived["field_names"]
    meta = _field_meta()
    if not isinstance(names, list) or not names or len(set(names)) != len(names) or any(n not in meta for n in names):
        raise ValueError("归档字段目录不可复现")
    fields = {name: meta[name] for name in names}
    if registry.digest(fields) != archived["field_catalogue_sha256"]:
        raise ValueError("历史字段定义与当前实现不兼容")
    if not isinstance(archived["library"], list):
        raise ValueError("归档存量策略不合法")
    known, families, examples = set(), set(), []
    for old in archived["library"]:
        parsed = ScreenQuery.from_dict(old["query"])
        key = generator._rule_key(parsed)
        known.add(key)
        primary = parsed.sort[0] if parsed.sort else {"field": "total_mv", "desc": True}
        # An unclassified known primary direction is conservatively treated as non-novel.
        motif = old.get("motif")
        if motif is not None and motif not in judge.MOTIFS:
            raise ValueError("历史假设族目录不合法")
        families.add((primary["field"], primary["desc"], motif))
        used = {f.field for f in parsed.filters} | {f["field"] for f in parsed.sort}
        if used <= fields.keys() and old["horizon"] in score.HORIZONS:
            rule = parsed.to_dict()
            # Since these rules leave the machine, verify scalar types and project only DSL.
            _validate_query(rule)
            examples.append((registry.digest(key), {"horizon": old["horizon"],
                             "filters": rule["filters"], "sort": rule["sort"]}))
    # No names, notes, memory, returns or unknown fields ever go to an experimental model.
    payload = dict(fields=list(fields.values()), champions=[], watch=[], memory=[], factors=[],
                   examples=[r for _, r in sorted(examples, key=lambda e: e[0])[:12]], rule_keys=known)
    return payload, fields, families


def _generate(snapshot, skill, policy, request):
    payload, fields, known = snapshot
    traces, counts = {}, {}
    composer = _ai_composer(policy["generator_model"], audit=False, experiment_skill=skill, frozen_request=request)
    candidates = generator.from_ai(composer, policy["quota"], payload, diagnostics=counts, trace=traces)
    if counts["skill_version"] != skill.label or counts["model"] != policy["generator_model"]:
        raise ValueError("实际生成设置不匹配")
    rows = []
    candidates.sort(key=lambda r: registry.digest(r["id"]))
    for item in candidates:
        key = registry.digest(generator._rule_key(ScreenQuery.from_dict(item["query"])))
        row = dict(id=item["id"], horizon=item["horizon"], rule_sha=key, item=item,
                   novel=False, review="invalid")
        try:
            judge._projection(item, fields)
        except (ValueError, TypeError, KeyError):
            rows.append(row)
            continue
        decision, motif, evidence = judge.verdict(item, fields, policy["review_models"], request)
        primary = item["query"].get("sort", [])
        primary = primary[0] if primary else {"field": "total_mv", "desc": True}
        signature = (primary["field"], primary["desc"], motif)
        row.update(review=decision, evidence=evidence, family=":".join(map(str, signature)),
                   novel=(decision == "pass" and signature not in known and (*signature[:2], None) not in known),
                   primary=primary)
        rows.append(row)
    return dict(requested=policy["quota"], rows=rows, generation=counts, trace=traces,
                invalid_dsl=counts["invalid"] + sum(row["review"] == "invalid" for row in rows))


def _propose(base, dev_runs):
    findings = defaultdict(dict)
    for snapshot, arm in dev_runs:
        judged = arm["rows"]
        families = [r["family"] for r in judged if r["review"] == "pass"]
        if arm["generation"]["duplicates"] or len(set(families)) < len(families):
            findings["duplicates"][snapshot["block"]] = snapshot["snapshot_sha"]
        for reason in ("semantic_error", "untestable"):
            if any(r["review"] == reason for r in judged):
                findings[reason][snapshot["block"]] = snapshot["snapshot_sha"]
    for reason in sorted(findings, key=lambda k: (-len(findings[k]), k)):
        evidence = sorted(findings[reason].values())
        before, after = PATCHES[reason]
        if len(evidence) < 3 or base.text.count(before) != 1:
            continue
        text = base.text.strip().replace(before, after, 1)
        proposal = dict(reason=reason, evidence=evidence, edits=[dict(before=before, after=after)],
                        expected="more_worthwhile_families_per_10_slots",
                        falsifier="paired_primary_or_quality_guard_fails")
        return replace(base, version=f"evo-{text_digest(text)[:16]}", status="experiment",
                       summary=f"自动改进：{reason}", text=text), proposal
    return None


def _backtest(snapshot, pair):
    by_config, alternatives = {}, {}
    for arm in pair.values():
        reps = {r["rule_sha"] for r in score.select_representatives(arm["rows"])}
        for row in arm["rows"]:
            if row["review"] == "invalid":
                continue
            key = f"candidate:{row['rule_sha']}:{row['horizon']}"
            row["metric_key"] = key
            item = row["item"]
            by_config[key] = {**item, "params": {}, "status": "candidate", "id": key}
            if row["rule_sha"] not in reps or not item["query"].get("sort"):
                continue
            primary = row["primary"]
            query = ScreenQuery.from_dict(item["query"]).to_dict()
            # Same stock universe/exclusions; the comparator is the primary signal alone.
            query.update(filters=[], sort=[primary])
            simple_key = "simple:" + registry.digest([query["universe"], primary, row["horizon"]])
            alternatives[key] = simple_key
            by_config[simple_key] = {**by_config[key], "id": simple_key, "query": query}
    panel_window, metrics = None, {}
    if by_config:
        for bps in (5.0, 15.0):
            report = stability.calculate(snapshot["start"], snapshot["end"],
                                         list(by_config.values()), slippage_bps=bps)
            if panel_window and panel_window != report["window"]:
                raise ValueError("两档成本的行情窗口不一致")
            panel_window = report["window"]
            for row in report["strategies"]:
                metrics.setdefault(row["id"], {})[str(bps)] = _grade(row)
    for arm in pair.values():
        for row in arm["rows"]:
            key = row.pop("metric_key", None)
            if key:
                row["backtest"] = metrics[key]
                row["simple_baseline"] = metrics.get(alternatives.get(key))
    return panel_window


def _manifest_seed():
    seed = next(s for s in skills.all_skills() if s.id == SID and s.status == "champion")
    if seed.version != "v0.1" or text_digest(seed.text) != BASE_SHA256:
        raise ValueError("manifest 初始正文不再匹配已冻结的 v0.1")
    return seed


def _binding(base, contender, protocol):
    return dict(protocol_sha=registry.digest(protocol), baseline_sha=registry._identity(base),
                challenger_sha=registry._identity(contender))


def _protocol(policy, development, holdout, confirmation, fixtures):
    seeds = [8010, 37]
    sources = [Path(__file__), Path(judge.__file__), Path(score.__file__), Path(inputs.__file__),
               Path(stability.__file__), Path(spec.__file__), Path(budget.__file__), Path(horizon.__file__)]
    from app.backtest import data as backtest_data, engine, features
    from app import fees
    import generate

    sources += [Path(m.__file__) for m in (backtest_data, engine, features, fees, generate, generator)]
    meta = lambda s: {**{k: s[k] for k in ("context_id", "context_sha", "snapshot_sha", "block")},
                       "as_of": s["as_of"].isoformat(), "start": s["start"].isoformat(), "end": s["end"].isoformat()}
    return dict(kind="sealed_historical", generator_model=policy["generator_model"], judges=policy["review_models"],
                prompt=generator.AI_PROMPT_ID, quota=policy["quota"], temperature=0.0, market_sha=policy["market_sha256"],
                endpoint_sha=registry.digest(settings.deepseek_base_url.rstrip("/")),
                code={p.name: inputs.file_sha(p) for p in sources}, costs=[5, 15], market_budget=budget.CONFIRMED_V5,
                threshold_basis=policy["threshold_basis"], fixtures_sha=registry.digest(fixtures),
                inventory_sha=policy["inventory_sha256"],
                risk=policy["risk"], simple_gain=policy["simple_gain"], bootstrap_seeds=seeds,
                development=list(map(meta, development)), holdout=list(map(meta, holdout)),
                confirmation=list(map(meta, confirmation)))


def _replay(examples, prepared, base, contender, policy, request, pairs):
    for i, snapshot in enumerate(examples):
        versions = {"baseline": base, "challenger": contender}
        order = tuple(versions) if i % 2 == 0 else tuple(reversed(versions))
        pair = {arm: _generate(prepared[snapshot["context_id"]], versions[arm],
                               policy, request) for arm in order}
        window = _backtest(snapshot, pair)
        pairs.append(dict(context_id=snapshot["context_id"], block=snapshot["block"],
                          panel_window=window, **pair))


def _decisions(data, protocol):
    result = score.adjudicate(data["pairs"], protocol["risk"], protocol["simple_gain"])
    independent = score.adjudicate(data["confirmation_pairs"], protocol["risk"],
                                    protocol["simple_gain"], seed=37, confirmation=True)
    return result, independent


def _safe_failure(value):
    # An invalid financial metric must not also prevent writing the rejection.
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: _safe_failure(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_failure(v) for v in value]
    return value


def _still_allowed(policy_path, expected):
    fresh = Settings()
    return (fresh.compose_evolution_enabled
            and fresh.compose_evolution_policy_sha256 == expected
            and Path(fresh.compose_evolution_policy).resolve() == Path(policy_path).resolve()
            and inputs.file_sha(Path(policy_path)) == expected
            and fresh.deepseek_base_url.rstrip("/") == settings.deepseek_base_url.rstrip("/")
            and fresh.compose_evolution_monthly_calls >= settings.compose_evolution_monthly_calls)


def _next_cohort(path, policy_sha, today):
    errors = []
    for i in range(inputs.cohort_count(path, policy_sha)):
        try:
            val = inputs.load(path, policy_sha, today, cohort=i, verify_market=False)
            policy, archive, development, holdout, confirmation = val
            evaluation = holdout + confirmation
            prepared = {s["context_id"]: _context(s["context"]) for s in development + evaluation}
            effective = {cid: registry.digest([fields, sorted(payload["rule_keys"], key=repr)])
                         for cid, (payload, fields, _) in prepared.items()}
            if len(set(effective.values())) != len(prepared):
                raise ValueError("去除非规则信息后历史上下文重复")
            keys = sorted({k for s in evaluation for k in
                           ("context:" + effective[s["context_id"]], "date:" + s["as_of"].isoformat())})
            windows = [(s["start"].isoformat(), s["end"].isoformat()) for s in evaluation]
            evidence_id = registry.digest([[r["snapshot_sha"] for r in part]
                                           for part in (development, holdout, confirmation)])
            if not registry.evidence_available(SID, evidence_id, keys, windows):
                continue
            if (archive == market.db_path().resolve() or archive.with_name(archive.name + ".wal").exists()
                or inputs.file_sha(archive) != policy["market_sha256"]):
                raise ValueError("行情快照摘要不符")
            return i, val, evidence_id, keys, windows, prepared
        except (ValueError, TypeError, KeyError, OSError) as exc:
            errors.append(type(exc).__name__)
    return None if not errors else {"invalid_cohorts": errors}


def run(*, transport=None, allow=None):
    if not settings.compose_evolution_enabled:
        return {"state": "skipped", "reason": "disabled"}
    registry.install()
    current_run, call_gate, data = None, None, {}

    def skip(reason):
        registry.event(SID, reason)
        return {"state": "skipped", "reason": reason}

    try:
        policy_path, policy_sha = settings.compose_evolution_policy, settings.compose_evolution_policy_sha256
        if not policy_path or not policy_sha or settings.compose_evolution_monthly_calls < 1 or not settings.deepseek_api_key:
            return skip("missing_policy_model_authorization_or_budget")
        if budget.DEFAULT_MARKET_BUDGET != budget.CONFIRMED_V5 or spec.DEFAULT_SLIPPAGE_BPS != 5:
            return skip("unexpected_market_or_cost_defaults")
        today = date.fromisoformat(registry.stamp()[:10])
        choice = _next_cohort(policy_path, policy_sha, today)
        if choice is None:
            return skip("no_unused_non_overlapping_holdout")
        if isinstance(choice, dict):
            return skip("no_valid_sealed_cohort:" + ",".join(choice["invalid_cohorts"]))
        cohort_index, cohort, evidence_id, keys, windows, prepared = choice
        policy, archive, development, holdout, confirmation = cohort
        evaluation = holdout + confirmation
        fixtures = json.loads(FIXTURES.read_text(encoding="utf-8"))
        protocol = _protocol(policy, development, holdout, confirmation, fixtures)
        protocol["cohort_index"] = cohort_index
        seed = _manifest_seed()
        registry.seed(seed)
        base = registry.resolve(seed)
        models = (policy["generator_model"], *policy["review_models"])
        # Unlimited implicit retries are disallowed. Reserve the worst case before calling.
        calls = len(fixtures) * 2 + (len(development) + 2 * len(evaluation)) * (1 + 2 * policy["quota"])
        current_run, reason = registry.reserve(base, evidence_id,
                                                policy_sha, protocol, calls,
                                                settings.compose_evolution_monthly_calls, keys, windows)
        if current_run is None:
            return skip(reason)
        permitted = lambda: (allow or _still_allowed)(policy_path, policy_sha)
        call_gate = judge.CallGate(transport or _transport, calls, models, permitted=permitted)
        errors = judge.calibrate(fixtures, _field_meta(), policy["review_models"], call_gate)
        if errors:
            data = dict(decision="insufficient_evidence", reason="review_calibration_failed", failed_cases=errors)
        else:
            dev_runs = [(r, _generate(prepared[r["context_id"]], base, policy, call_gate)) for r in development]
            data["development"] = [dict(context_id=r["context_id"], evaluation=a) for r, a in dev_runs]
            proposed = _propose(base, dev_runs)
            if not proposed:
                data.update(decision="retain", reason="no_repeated_development_failure_with_eligible_edit")
            else:
                contender, proposal = proposed
                registry.register(current_run, base, contender, proposal, keys, windows)
                data["bindings"] = _binding(base, contender, protocol)
                pairs = []
                data["pairs"] = pairs
                confirmation_pairs = []
                data["confirmation_pairs"] = confirmation_pairs
                with market.read_archive(archive):
                    _replay(holdout, prepared, base, contender, policy, call_gate, pairs)
                    first = score.adjudicate(pairs, policy["risk"], policy["simple_gain"])
                    if first["decision"] == "pass":
                        _replay(confirmation, prepared, base, contender, policy, call_gate, confirmation_pairs)
                if inputs.file_sha(archive) != policy["market_sha256"] or archive.with_name(archive.name + ".wal").exists():
                    raise ValueError("隔离行情快照在评估期间变化")
                data.update(first)
                data["primary_decision"] = first["decision"]
                if first["decision"] == "pass":
                    _, replicate = _decisions(data, protocol)
                    data["confirmation_result"] = replicate
                    if replicate["decision"] != "pass":
                        data.update(decision=replicate["decision"], reason="sealed_confirmation_not_passed")
        data["calls"] = call_gate.audit
        release_ok = data["decision"] == "pass" and permitted()
        def trade_days_since(last):
            return sum(d > date.fromisoformat(last) for d in market.get_trade_days(date.fromisoformat(last), today))

        state = registry.finish(current_run, data, allow_release=release_ok, policy_sha=policy_sha,
                                trade_days_since=trade_days_since)
        return dict(state=state, run_id=current_run, reason=data.get("reason"))
    except (Exception, SystemExit) as exc:
        # Diagnostics never dump credentials, raw provider errors or private inputs to the console.
        reason = f"preflight_or_replay_failed:{type(exc).__name__}"
        if current_run is None:
            return skip(reason)
        data.update(decision="insufficient_evidence", reason=reason, calls=call_gate.audit if call_gate else [])
        registry.finish(current_run, _safe_failure(data))
        return {"state": "insufficient_evidence", "run_id": current_run, "reason": reason}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "status", "recompute", "catalogue", "preflight"))
    parser.add_argument("--id", type=int, help="重算的已留档运行编号")
    parser.add_argument("--fields", help="catalogue：逗号分隔的历史可用字段")
    args = parser.parse_args(argv)
    if args.action == "catalogue":
        catalogue = _field_meta()
        names = args.fields.split(",") if args.fields else list(catalogue)
        if not names or len(set(names)) != len(names) or any(n not in catalogue for n in names):
            parser.error("历史字段不在版本化 AI 字段目录内")
        print(json.dumps(dict(field_names=names, field_catalogue_sha256=registry.digest({n: catalogue[n] for n in names})),
                         ensure_ascii=False, indent=2))
        return 0
    registry.install()
    if args.action == "run":
        result = run()
    elif args.action == "preflight":
        path, sha = settings.compose_evolution_policy, settings.compose_evolution_policy_sha256
        try:
            choice = _next_cohort(path, sha, date.fromisoformat(registry.stamp()[:10])) if path and sha else None
            if not choice or isinstance(choice, dict):
                result = {"ready": False, "reason": choice or "no_configured_or_unused_cohort"}
            else:
                index, (policy, _, dev, holdout, confirmation), _, _, _, _ = choice
                fixture_count = len(json.loads(FIXTURES.read_text(encoding="utf-8")))
                minimum_budget = 2 * fixture_count + (len(dev) + 2 * (len(holdout) + len(confirmation))) * (
                    1 + 2 * policy["quota"])
                configured = settings.compose_evolution_enabled and bool(settings.deepseek_api_key)
                result = dict(ready=configured and settings.compose_evolution_monthly_calls >= minimum_budget,
                              cohort=index, development=len(dev), holdout=len(holdout),
                              confirmation=len(confirmation), max_requests_this_run=minimum_budget,
                              enabled=settings.compose_evolution_enabled)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            result = {"ready": False, "reason": f"invalid_policy_or_archive:{type(exc).__name__}"}
    else:
        with db.connection() as conn:
            if args.action == "status":
                result = {k: [dict(r) for r in conn.execute(sql, (SID,)).fetchall()] for k, sql in {
                    "pointer": "SELECT version,previous,release_id FROM skill_pointers WHERE skill_id=?",
                    "runs": "SELECT id,started,state,baseline,challenger,calls,report_sha FROM skill_runs WHERE skill_id=? ORDER BY id DESC LIMIT 10",
                    "events": "SELECT created,reason FROM skill_evolution_events WHERE skill_id=? ORDER BY id DESC LIMIT 10",
                    "releases": "SELECT created,action,old_version,new_version,reason FROM skill_releases WHERE skill_id=? ORDER BY id DESC LIMIT 10",
                }.items()}
                if not result["pointer"]:
                    result["pointer"] = [{"version": _manifest_seed().version, "source": "manifest"}]
                result["enabled"] = settings.compose_evolution_enabled
            else:
                row = conn.execute("SELECT * FROM skill_runs WHERE skill_id=? AND id=?", (SID, args.id)).fetchone()
                if not row or not row["report"]:
                    parser.error("找不到已留档的运行业绩")
                report, protocol = json.loads(row["report"]), json.loads(row["protocol"])
                if registry.digest(report) != row["report_sha"] or not report.get("pairs"):
                    parser.error("报告摘要不符或没有完整的历史对照")
                primary, confirmation = _decisions(report, protocol)
                result = {name: {k: v for k, v in decision.items() if k != "grades"}
                          for name, decision in (("primary", primary), ("confirmation", confirmation))}
                result["release_state"] = row["state"]
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
