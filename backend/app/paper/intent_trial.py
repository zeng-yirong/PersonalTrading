"""Prospective 2×2 comparison for Agent 01; no writes to primary or manual accounts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from app.config import PROJECT_ROOT, settings
from app.db import connection, now_iso
from app.paper import books, intent

VERSION = 'intent-factorial-v1'
ARMS = ('fixed_rank', 'fixed_agent', 'dynamic_rank', 'dynamic_agent')
MIN_PAIRED_SESSIONS = 20


def _dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _fixed_input(f):
    risk = f['risk']
    # Both budget arms retain the same independent data-readiness/research veto.
    # Only the numerical market cap (and its own zero-cap veto) is removed.
    veto = (risk.get('cap_pct') is None or risk.get('gate_status') == 'closed'
            or (risk['cap_pct'] > 0 and not risk['allow_add']))
    return dict(f, limit_pct=books.policy_cap(f['policy']),
                risk=dict(risk, version='fixed', cap_pct=100, allow_add=not veto))


def _rank_votes(f):
    # Same allocator: ranked eligible candidates get consideration in rank
    # order, incumbents outside the list are retained, no discretionary exits.
    return {s: dict(action=('加仓' if r['held'] else '买入') if r['rank'] else '持有',
                    priority=r['rank'] or 101)
            for s, r in intent.universe(f).items()}


def _model_key(f):
    return _dump([f['day'], f['policy']['profile'], f['policy']['spec'],
                  f.get('decision_skill'), f.get('verified_experience'),
                  list(intent.universe(f).values())])


def _prepare(day, days, live, previous):
    source = live['decision_input']
    states = {}
    for arm in ARMS:
        prior = previous['arms'][arm] if previous else None
        if prior:
            prior = dict(prior, day=previous['day'], next_day=previous['next_day'],
                         orders=[] if previous['late_plan'] else prior['orders'])
            state = books.simulate(prior, source['policy'], day, days, source['risk'],
                                   frozen_rows=source['candidates'], capture=True)
        else:
            # All four start from exactly the same settled capital, with no
            # inherited pending orders or fictitious first-day fills.
            state = dict(live, fills=[])
        states[arm] = {k: state[k] for k in
                       ('cash', 'total', 'positions', 'fills', 'rebalance', 'policy_id')}
        f = dict(state['decision_input'])
        for key in ('decision_skill', 'verified_experience'):
            if key in source:
                f[key] = source[key]
        if f['candidates'] != source['candidates'] or f['due'] != source['due']:
            raise ValueError('试验调仓时钟或候选与冻结截面不一致')
        states[arm]['decision_input'] = _fixed_input(f) if arm.startswith('fixed_') else f
    return dict(version=VERSION, day=str(day), next_day=live['next_day'], arms=states)


def _decide(report, source=None, interrupted=False):
    """``source`` is the slot-1 book report of the same close, if it has intents.

    The primary book now runs ③ itself, so the trial reuses that verdict instead
    of paying for a second identical model call. It never *writes* to the book.
    """
    cached = {}
    model = intent.ChatClient().model
    meta = (source or {}).get('intent') or {}
    if source and source.get('intents') and not meta.get('late') and meta.get('model') == model:
        cached[_model_key(source['decision_input'])] = source['intents']
    deadline = report['next_day']
    for arm in ('dynamic_agent', 'fixed_agent'):
        state = report['arms'][arm]
        f = state['decision_input']
        reason = '上次运行中断' if interrupted else '已过次日盘前评估截止时间'
        votes = {s: intent.unassessed(reason) for s in intent.universe(f)}
        if not interrupted and intent._before_open(deadline):
            key = _model_key(f)
            if key not in cached:
                # The daily runner may already own an asyncio loop. No SQLite
                # transaction is held while waiting for the model.
                with ThreadPoolExecutor(max_workers=1) as pool:
                    cached[key] = pool.submit(intent.assess, f).result()
            if intent._before_open(deadline):
                votes = cached[key]
        state['votes'] = votes
    report['late_plan'] = not intent._before_open(deadline)
    report['model'] = model
    for arm, state in report['arms'].items():
        f = state['decision_input']
        if arm.endswith('_rank'):
            state['votes'] = _rank_votes(f)
        elif report['late_plan']:
            state['votes'] = {s: intent.unassessed('已过次日盘前评估截止时间')
                              for s in intent.universe(f)}
        state['orders'] = intent.allocate(f, state['votes'])
    return report


def _finish(report, source=None, interrupted=False):
    result = _dump(_decide(report, source=source, interrupted=interrupted))
    with connection() as c:
        c.execute('UPDATE paper_intent_trial_days SET report=? WHERE day=? AND report IS NULL',
                  (result, report['day']))


def _read(c, sql, params=()):
    row = c.execute(sql, params).fetchone()
    return dict(row) if row else None


def advance(day, days):
    """Freeze one common close then finalize four ledgers atomically."""
    day_key = str(day)
    with connection() as c:
        latest = _read(c, 'SELECT * FROM paper_intent_trial_days ORDER BY day DESC LIMIT 1')
        if latest and (latest['day'] > day_key or (latest['day'] == day_key and latest['report'])):
            return
        live = books.latest(c, intent.SLOT)
        if not live or live['day'] != day_key or 'decision_input' not in live:
            return
    if latest and not latest['report']:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(latest['created_at'])
        if age.total_seconds() < 1200:
            return
        _finish(json.loads(latest['frozen']), interrupted=True)
        if latest['day'] < day_key:
            advance(day, days)
        return
    report = _prepare(day, days, live, json.loads(latest['report']) if latest else None)
    frozen = _dump(report)
    with connection() as c:
        c.execute('BEGIN IMMEDIATE')
        current = c.execute('SELECT MAX(day) FROM paper_intent_trial_days').fetchone()[0]
        primary = c.execute('SELECT MAX(day) FROM paper_book_days WHERE slot=?', (intent.SLOT,)).fetchone()[0]
        if current != (latest['day'] if latest else None) or primary != day_key:
            return
        claimed = c.execute('INSERT OR IGNORE INTO paper_intent_trial_days(day,frozen,created_at) VALUES(?,?,?)',
                            (day_key, frozen, now_iso())).rowcount
    if claimed:
        _finish(report, live)


def _metrics(reports, arm):
    states = [r['arms'][arm] for r in reports]
    base = peak = states[0]['total']
    drawdown, turnover, fees, fills, unfilled = 0, 0, 0, 0, 0
    exposures = []
    for idx, state in enumerate(states):
        value = state['total']
        peak = max(peak, value)
        drawdown = max(drawdown, 100 * (1 - value / peak))
        exposures.append(100 * sum(p['market_value'] for p in state['positions']) / value)
        for fill in state['fills']:
            if fill['status'] == '已成交':
                fills += 1
                fees += fill['fee']
                turnover += 100 * abs(fill['delta'] * fill['price']) / states[max(0, idx-1)]['total']
            else:
                unfilled += 1
    return dict(return_pct=round(100 * (states[-1]['total'] / base - 1), 4),
                max_drawdown_pct=round(drawdown, 4), mean_exposure_pct=round(sum(exposures) / len(exposures), 4),
                gross_turnover_pct=round(turnover, 4), fees=round(fees, 2), fills=fills, unfilled=unfilled)


def summarize(reports, pending=0):
    """Descriptive results only. Never label P&L differences as proven gains."""
    coverage = {}
    for arm in ('fixed_agent', 'dynamic_agent'):
        votes = [r['arms'][arm]['votes'] for r in reports]
        coverage[arm] = dict(requested=sum(map(len, votes)),
                             assessed=sum(v['action'] != '未评估' for day in votes for v in day.values()))
    replay_mismatches = sum(
        r['version'] != VERSION or intent.allocate(s['decision_input'], s['votes']) != s['orders']
        for r in reports for s in r['arms'].values()
    )
    paired = gaps = incomplete = mismatches = 0
    for previous, current in zip(reports, reports[1:]):
        for arm in ARMS:
            planned, settled = previous['arms'][arm], current['arms'][arm]
            expected = set() if (previous['late_plan'] or planned['policy_id'] != settled['policy_id']) else {
                o['symbol'] for o in planned['orders'] if o['delta']
            }
            actual = {f['symbol'] for f in settled['fills'] if f['plan_day'] == previous['day']}
            if expected != actual or len(settled['fills']) != len(actual):
                mismatches += 1
        if previous['next_day'] != current['day']:
            gaps += 1
            continue
        votes = [v for a in ('fixed_agent', 'dynamic_agent') for v in previous['arms'][a]['votes'].values()]
        if previous['late_plan'] or any(v['action'] == '未评估' for v in votes):
            incomplete += 1
        elif votes:
            paired += 1
    metrics = {arm: _metrics(reports, arm) for arm in ARMS} if reports else {}
    contrasts = {}
    if len(reports) > 1:
        pairs = {
            'budget_at_rank': ('dynamic_rank', 'fixed_rank'),
            'budget_at_agent': ('dynamic_agent', 'fixed_agent'),
            'agent_at_fixed': ('fixed_agent', 'fixed_rank'),
            'agent_at_dynamic': ('dynamic_agent', 'dynamic_rank'),
        }
        contrasts = {key: {f'{metric}_difference_pp': round(metrics[a][metric] - metrics[b][metric], 4)
                           for metric in ('return_pct', 'max_drawdown_pct', 'mean_exposure_pct',
                                          'gross_turnover_pct')}
                     for key, (a, b) in pairs.items()}
    complete = paired >= MIN_PAIRED_SESSIONS and not (gaps or incomplete or pending or mismatches or replay_mismatches)
    status = ('collecting' if reports or pending else 'awaiting_close') if not complete else 'ready_for_review'
    return dict(status=status, version=VERSION, sessions=len(reports), pending=pending,
                first_day=reports[0]['day'] if reports else None,
                last_day=reports[-1]['day'] if reports else None, coverage=coverage,
                fully_assessed_paired_sessions=paired, minimum_paired_sessions=MIN_PAIRED_SESSIONS,
                incomplete_transitions=incomplete, gap_transitions=gaps, fill_reconciliation_mismatches=mismatches,
                plan_replay_mismatches=replay_mismatches,
                metrics=metrics, contrasts=contrasts,
                equal_exposure='deferred', interpretation='descriptive_only')


def status():
    """Read-only: safe before deployment, does not initialize or update a ledger."""
    path = (PROJECT_ROOT / Path(settings.database_path)).resolve()
    if not path.is_file():
        return dict(summarize([]), status='not_initialized')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_intent_trial_days'").fetchone():
            return dict(summarize([]), status='not_initialized')
        rows = c.execute('SELECT report FROM paper_intent_trial_days ORDER BY day').fetchall()
    return summarize([json.loads(raw) for (raw,) in rows if raw], sum(raw is None for (raw,) in rows))
