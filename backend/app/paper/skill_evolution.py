"""Paper-only feedback. Discovery, prospective evaluation and release are separate."""
from dataclasses import replace
import json
import logging
from statistics import mean

from app import skills
from app.data import store
from app.db import connection, now_iso
from app.paper.reset_auto import SLOTS
from app.skills import registry

log = logging.getLogger(__name__)
HORIZON = 5
MIN_PAIRS = 20
MAX_PAIRS = 40
MIN_CHANGED = 8
RULE = (
    "对已有仓位：如果本股近期走势恶化，先用当日价格与成本或近期价格路径核对下行证据，"
    "再比较继续持有、减持和退出；只有本股的失效证据足够具体时才给出退出意向。"
    "历史经验不授权自动退出，既有风控判定不受本条影响。"
)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def baseline():
    current = skills.for_role("portfolio")
    if current is not None:
        return current
    return next(s for s in skills.all_skills()
                if s.id == "portfolio-decision" and s.status == "champion")


def _active(c, base):
    row = c.execute(
        "SELECT p.version,p.body FROM paper_skill_releases r "
        "JOIN paper_skill_proposals p ON p.id=r.proposal_id "
        "WHERE r.action='publish' AND p.status='active' ORDER BY r.id DESC LIMIT 1"
    ).fetchone()
    return replace(base, version=row["version"], text=row["body"]) if row else base


def _block(skill):
    return {"label": skill.label, "prompt": skill.prompt_block()}


def _quote(symbol, day):
    bars = store.get_daily(symbol, start=day, end=day, limit=1)
    return bars[0] if bars else {}


def _return(start, end):
    if not start.get("close") or not end.get("close"):
        return None
    a, b = start.get("adj_factor"), end.get("adj_factor")
    # If adjustment metadata is missing on only one end, do not make a claim.
    if bool(a) != bool(b):
        return None
    return (end["close"] * (b or 1)) / (start["close"] * (a or 1)) - 1


def _experience(day, days):
    """T+5 counterfactual on actual discretionary exits, strictly before day."""
    available = [d for d in days if d < day]
    if len(available) <= HORIZON:
        return []
    clock = {str(d): i for i, d in enumerate(available)}
    with connection() as c:
        reports = c.execute(
            "SELECT id,day,slot,report FROM paper_book_days WHERE slot IN (1,3,5) "
            "AND day BETWEEN ? AND ? ORDER BY day DESC,slot",
            (str(available[max(0, len(available) - 90)]), str(available[-1-HORIZON])),
        ).fetchall()
    examples = {}
    for row in reports:
        if row["day"] not in clock:
            continue
        report = json.loads(row["report"])
        if report.get("initial_seed"):
            continue
        i = clock[row["day"]]
        for fill in report.get("fills", []):
            if (fill.get("status"), fill.get("reason")) != ("已成交", "Agent 建议退出"):
                continue
            if fill.get("delta", 0) >= 0:
                continue
            sym = fill["symbol"]
            if (row["day"], sym) in examples:
                continue
            end = available[i + HORIZON]
            ret = _return(_quote(sym, available[i]), _quote(sym, end))
            if ret is not None:
                examples[row["day"], sym] = {
                    "report_id": row["id"], "slot": row["slot"], "symbol": sym,
                    "exit_day": row["day"], "observed_through": str(end),
                    "hold_return_pct": round(ret * 100, 4),
                }
    records = list(examples.values())
    wins = [r for r in records if r["hold_return_pct"] <= -1]
    if (not records or len({r["exit_day"] for r in wins}) < 3
            or len({r["symbol"] for r in wins}) < 3
            or len({r["slot"] for r in wins}) < 2 or len(wins) / len(records) < .7):
        return []
    return records


def context(day, days):
    """Build one shared context for the close; only evidence mature before day."""
    base = baseline()
    with connection() as c:
        champion = _active(c, base)
    try:
        records = _experience(day, days)
    except Exception:
        log.exception("Could not refresh portfolio skill evidence")
        records = []
    lessons = []
    if records:
        lessons.append({
            "id": "discretionary-exit-t5", "sample_count": len(records),
            "declines": sum(r["hold_return_pct"] <= -1 for r in records),
            "sources": sorted({r["slot"] for r in records}),
            "observed_through": max(r["observed_through"] for r in records),
            "report_ids": sorted({r["report_id"] for r in records}),
            "observation": "已执行的自主退出样本中，多数标的随后五个交易日继续下跌；这是历史反事实，不证明某一退出依据有效。",
        })
        with connection() as c:
            c.execute("BEGIN IMMEDIATE")
            if _active(c, base).label == champion.label and champion.label == base.label:
                body = base.text.rstrip() + "\n\n" + RULE + "\n"
                if len(body) <= skills.MAX_CHARS:
                    c.execute(
                        "INSERT OR IGNORE INTO paper_skill_proposals(parent,version,day,body,evidence) "
                        "VALUES(?,?,?,?,?)",
                        (base.label, f"{base.version}-paper-exit-1", str(day), body, _json(records)),
                    )
    return {"decision_skill": _block(champion), "verified_experience": lessons}


def _score(f, orders, execution, target):
    """Same settlement code as live, then mark the frozen post-trade holdings at T+5."""
    from app.paper import books

    policy = dict(f["policy"], status="retired")
    prior = dict(f, policy_id=policy["id"], orders=orders, next_day=str(execution))
    result = books.simulate(prior, policy, execution, [execution])
    value = result["cash"]
    for p in result["positions"]:
        mark = _quote(p["symbol"], target)
        # No stale close imputation for a trial outcome.
        ret = _return({"close": p["price"], "adj_factor": p.get("adj_factor")}, mark)
        if ret is None:
            return None
        value += p["market_value"] * (1 + ret)
    return value


def _gate(results):
    valid = [r for r in results if r.get("edge_bps") is not None]
    edges = [r["edge_bps"] for r in valid]
    changed = [e for e in edges if abs(e) >= 1]
    ready = (len(valid) >= MIN_PAIRS and len({r["slot"] for r in valid}) >= 2
             and len(changed) >= MIN_CHANGED and mean(edges) >= 2
             and sum(e > 0 for e in changed) / len(changed) >= .6 and min(edges) >= -50)
    return {"passed": ready, "pairs": len(valid), "changed": len(changed),
            "mean_edge_bps": round(mean(edges), 3) if edges else None,
            "worst_edge_bps": min(edges) if edges else None}


def _results(c, proposal_id):
    return [dict(json.loads(r["result"]), slot=r["slot"])
            for r in c.execute("SELECT slot,result FROM paper_skill_trials "
                               "WHERE proposal_id=? AND result IS NOT NULL", (proposal_id,))]


def _complete(votes):
    return (any(v["action"] != "未评估" for v in votes.values()) and
            all(v["action"] != "未评估" or v.get("reason") == "超出单日评估数量上限"
                for v in votes.values()))


def advance(day, days, deadline, checkpoints):
    """At most one paired model assessment per close, always on a later date."""
    from app.paper import books, intent

    deadline = str(deadline)
    with connection() as c:
        proposal = c.execute("SELECT * FROM paper_skill_proposals WHERE status IN ('testing','ready') "
                             "AND day<? ORDER BY id LIMIT 1", (str(day),)).fetchone()
        if not proposal:
            return
        pid = proposal["id"]
        rows = c.execute("SELECT day,frozen FROM paper_skill_trials WHERE proposal_id=? "
                         "AND result IS NULL", (pid,)).fetchall()
    clock = {str(d): i for i, d in enumerate(days)}
    for row in rows:
        record = json.loads(row["frozen"])
        idx = clock.get(record["execution"])
        if idx is None or idx + HORIZON >= len(days) or days[idx + HORIZON] > day:
            continue
        target = days[idx + HORIZON]
        f = record["input"]
        a = _score(f, record["baseline"], days[idx], target)
        b = _score(f, record["challenger"], days[idx], target)
        edge = None if a is None or b is None else round((b-a) / f["total"] * 10000, 6)
        with connection() as c:
            c.execute("UPDATE paper_skill_trials SET result=? WHERE proposal_id=? AND day=? AND result IS NULL",
                      (_json({"edge_bps": edge, "through": str(target)}), pid, row["day"]))
    with connection() as c:
        c.execute("BEGIN IMMEDIATE")
        current = c.execute("SELECT * FROM paper_skill_proposals WHERE id=?", (pid,)).fetchone()
        if not current or current["status"] not in ("testing", "ready"):
            return
        summary = _gate(_results(c, pid))
        n, pending = c.execute(
            "SELECT COUNT(*),COUNT(*)-COUNT(result) FROM paper_skill_trials WHERE proposal_id=?", (pid,)
        ).fetchone()
        if current["parent"] != _active(c, baseline()).label:
            c.execute("UPDATE paper_skill_proposals SET status='stale' WHERE id=?", (pid,))
            return
        if summary["passed"]:
            c.execute("UPDATE paper_skill_proposals SET status='active' WHERE id=?", (pid,))
            c.execute("INSERT INTO paper_skill_releases(proposal_id,action,at,detail) VALUES(?,?,?,?)",
                      (pid, "publish", now_iso(), _json({"reason": "前瞻对照达到发布门槛",
                                                       "by": "auto", "day": str(day), "gate": summary})))
            published = (proposal["version"], proposal["body"], summary)
        else:
            published = None
            if n >= MAX_PAIRS and not pending:
                c.execute("UPDATE paper_skill_proposals SET status='rejected' WHERE id=?", (pid,))
                return
            if n >= MAX_PAIRS or c.execute(
                "SELECT 1 FROM paper_skill_trials WHERE proposal_id=? AND day=?", (pid, str(day))
            ).fetchone():
                return
    if published:
        version, body, gate = published
        challenger = replace(baseline(), version=version, text=body)
        try:
            registry.publish_manual(
                challenger, baseline(), "paper_prospective_gate",
                {"proposal_id": pid, "gate": gate},
            )
        except Exception:  # noqa: BLE001 - 本地发布已成功，registry 桥接失败不能丢记录
            log.exception("Could not publish paper skill to registry")
        return
    if not checkpoints or not intent._before_open(deadline):
        return
    start = clock[str(day)] % len(SLOTS)
    challenger = replace(baseline(), version=proposal["version"], text=proposal["body"])
    for slot in (*SLOTS[start:], *SLOTS[:start]):
        if slot not in checkpoints:
            continue
        f, votes, meta = checkpoints[slot]
        if (not _complete(votes)
                or meta["late"] or f["decision_skill"]["label"] != proposal["parent"]):
            continue
        trial_input = dict(f, decision_skill=_block(challenger))
        other, other_meta = books._assess_book(trial_input, deadline)
        if (other_meta["late"] or meta["model"] != other_meta["model"]
                or votes.keys() != other.keys() or not _complete(other)
                or any((v["action"] == "未评估") != (other[s]["action"] == "未评估")
                       for s, v in votes.items())):
            return
        record = dict(input=f, execution=str(deadline), model=meta["model"],
                      baseline=intent.allocate(f, votes), challenger=intent.allocate(f, other),
                      baseline_votes=votes, challenger_votes=other)
        with connection() as c:
            c.execute(
                "INSERT OR IGNORE INTO paper_skill_trials(proposal_id,day,slot,frozen) "
                "SELECT id,?,?,? FROM paper_skill_proposals WHERE id=? AND status IN ('testing','ready')",
                (str(day), slot, _json(record), pid),
            )
        return


def status():
    registry_label = baseline().label
    with connection() as c:
        return {
            "active": _active(c, baseline()).label,
            "registry": registry_label,
            "proposals": [dict(dict(r), evidence=json.loads(r["evidence"]), gate=_gate(_results(c, r["id"])))
                          for r in c.execute("SELECT * FROM paper_skill_proposals ORDER BY id DESC")],
            "releases": [dict(r) for r in c.execute("SELECT * FROM paper_skill_releases ORDER BY id DESC")],
        }


def rollback(proposal_id, reason):
    base = baseline()
    with connection() as c:
        c.execute("BEGIN IMMEDIATE")
        p = c.execute("SELECT * FROM paper_skill_proposals WHERE id=?", (proposal_id,)).fetchone()
        if not p or not reason.strip():
            raise ValueError("未知提案或缺少回滚原因")
        if p["status"] != "active" or _active(c, base).version != p["version"]:
            raise ValueError("只能回滚当前生效的版本")
        c.execute("UPDATE paper_skill_proposals SET status='rolled_back' WHERE id=?", (proposal_id,))
        c.execute("INSERT INTO paper_skill_releases(proposal_id,action,at,detail) VALUES(?,?,?,?)",
                  (proposal_id, "rollback", now_iso(), _json({"reason": reason.strip(), "by": "manual"})))
        version = p["version"]
    try:
        registry.rollback_skill(base.id, reason.strip(), expect=version)
    except Exception:  # noqa: BLE001 - 本地回滚完成即可，registry 指针稍后由审计发现
        log.exception("Could not roll back paper skill in registry")
    return status()
