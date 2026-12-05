"""Independent, self-adapting simulation books.

Each slot has a fixed mandate (horizon) and a versioned policy. A committed close
is an immutable checkpoint; a policy change never rewrites yesterday's report.
"""
import json
import math
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from app import exits
from app.agents import memory
from app.config import settings
from app.backtest.budget import CONFIRMED_V5
from app.data import store
from app.db import connection
from app.fees import fees, shares_for
from app.paper import agents, service
from app.paper import reset_auto
from app.screener.query import ScreenQuery, run
from app.services import benchmark
from app.strategy.horizon import params_for

_REVIEW_LOCK = threading.Lock()


def bindings():
    """Active policy per automatic slot; seeds version 1 on first use."""
    return agents.ensure_policies()


def blank():
    return dict(cash=service.DEFAULT_CASH, total=service.DEFAULT_CASH, positions=[], orders=[], fills=[], pnl=0, daily=None, excess=None)


def latest(c, slot):
    row = c.execute('SELECT report FROM paper_book_days WHERE slot=? ORDER BY day DESC LIMIT 1', (slot,)).fetchone()
    return json.loads(row[0]) if row else None


def dashboard():
    books = bindings()
    manual = service.summary()
    with connection() as c:
        errors = dict(c.execute('SELECT slot,last_error FROM paper_books'))
        result = []
        for slot in (0, *agents.SLOTS):
            s = books.get(slot) or {}
            report = (latest(c, slot) if slot else None) or blank()
            if not slot:
                report.update(cash=manual['cash'], total=manual['total'], positions=manual['positions'], pnl=manual['pnl_pct'])
            row = dict(report)
            row.pop('decision_input', None)  # full evidence is audit data, not dashboard payload
            row.pop('intents', None)         # per-stock reasons live in the day's trace
            row.update(
                slot=slot,
                name=s.get('name', '未绑定策略') if slot else '我的手动组合',
                version=s.get('version') if slot else None,
                horizon=s.get('horizon') if slot else None,
                label=(s.get('label') or agents.HORIZON_LABELS[agents.SLOT_HORIZONS[slot]]) if slot else '手动',
                policy_id=s.get('id') if slot else None,
                error=errors.get(slot) or ('策略库没有可用的同周期策略' if slot and not s else None),
            )
            result.append(row)
        return {'books': result}


def history(slot):
    if slot == 0:
        return []  # manual accounts have trade history, not daily strategy reports
    with connection() as c:
        reports = []
        for row in c.execute("SELECT report FROM paper_book_days WHERE slot=? ORDER BY day DESC", (slot,)):
            report = json.loads(row[0])
            report.pop('decision_input', None)
            # One action per symbol keeps the timeline small; the full verdict
            # (reason, evidence, invalidation) is served by ``intent.trace``.
            intents = report.pop('intents', None)
            if intents:
                report['intent_actions'] = {sym: item.get('action')
                                            for sym, item in intents.items()}
            reports.append(report)
        return reports


def candidates(policy, day, count):
    """Let the shared screener rank the full snapshot before limiting candidates.

    Policy sort first, then total market cap descending, then symbol. Preserve
    that order when applying book constraints in _select_targets.
    """
    query = ScreenQuery.from_dict(policy['spec']['query'])
    query.limit = min(count, query.limit)
    data = run(query)
    if str(data['as_of']) != str(day):
        raise service.PaperError('选股快照日期不匹配')
    return data['rows']


def _select_targets(rows, count, limit_pct, max_weight, sector_cap):
    """Pick names in rank order while respecting per-name and per-sector caps.

    A blocked sector simply leaves cash uninvested instead of silently exceeding
    the cap; the next candidate gets its room.
    """
    chosen: dict[str, tuple[dict, float]] = {}
    sector_weight: dict[str, float] = {}
    blocked = 0
    base = limit_pct / count
    for row in rows:
        if len(chosen) >= count:
            break
        symbol = row.get('symbol')
        if not symbol or symbol in chosen:
            continue
        industry = row.get('industry') or '未分类'
        room = base
        if sector_cap:
            room = min(room, sector_cap - sector_weight.get(industry, 0.0))
        weight = min(room, max_weight)
        if weight <= 0.01:
            if sector_cap:
                blocked += 1
            continue
        chosen[symbol] = (row, weight)
        sector_weight[industry] = sector_weight.get(industry, 0.0) + weight
    return chosen, blocked


def _exit_reasons(positions, day, days, profile):
    """Stop / take-profit / trailing / time exit, evaluated on the close for the next fill.

    与回测共用 :mod:`app.exits`：同一份判定，回测才是模拟盘的真实预演。
    """
    rule = exits.from_profile(profile)
    if not rule.active:
        return {}
    index_of = {str(item): index for index, item in enumerate(days)}
    today = index_of.get(str(day))
    reasons: dict[str, str] = {}
    for symbol, position in positions.items():
        shares = float(position.get('shares') or 0)
        if shares <= 0:
            continue
        average = float(position.get('avg_cost') or position.get('price') or 0)
        price = float(position.get('price') or 0)
        if average <= 0 or price <= 0:
            continue
        entry = index_of.get(str(position.get('entry_day') or ''))
        held = (today - entry + 1) if today is not None and entry is not None else 0
        hit = rule.check(entry=average, price=price,
                         peak=float(position.get('peak_price') or price), held_days=held)
        if hit:
            reasons[symbol] = hit.label
    return reasons


def risk_snapshot(day, *, version=None):
    """Same dated budget as the backtest. A research veto is not a liquidation order."""
    from app.backtest.budget import historical
    with store.session(read_only=True) as market:
        budgets = historical(market, [day]) if version is None else historical(market, [day], version)
        snap = budgets[day]
    with connection() as c:
        gate = c.execute('SELECT id,status,allowed_json FROM gate_states WHERE as_of=? ORDER BY id DESC LIMIT 1',
                         (str(day),)).fetchone()
    gate_industries = []
    if gate:
        try:
            gate_industries = [
                str(item.get('key')) for item in json.loads(gate['allowed_json'] or '[]')
                if item.get('kind') == 'industry'
            ]
        except (TypeError, ValueError):
            gate_industries = []
    available = snap['state'] != 'unavailable'
    return dict(snap, cap_pct=snap['cap_pct'] if available else None,
                allow_add=available and snap['cap_pct'] > 0 and not (gate and gate['status']=='closed'),
                gate_status=gate['status'] if gate else None, gate_id=gate['id'] if gate else None,
                gate_industries=gate_industries)

def policy_cap(policy):
    spec = policy.get('spec') or {}
    return min(float(spec.get('limit_pct', 95.0)),
               max(0.0, 100.0 - float(policy.get('cash_floor_pct') or 0.0)))


def simulate(prev, policy, day, days, risk=None, *, frozen_rows=None, capture=False,
             intents=None):
    """One trading day for one policy. ``policy`` is versioned, not a strategy row.

    ``intents`` is the frozen per-stock Agent verdict (③). When it is given, the
    targets come from :func:`app.paper.intent.allocate` — a pure function of the
    same frozen input — instead of the ranked screener baseline (④). The ranked
    path stays for the backtest, the four-arm control and the permanent twins.
    """
    prior = prev or blank()
    # A new policy never inherits the previous policy's pending plan: those orders
    # were sized for another strategy, and the new version starts with a clean
    # rebalance clock. Statements after a switch therefore begin from cash/positions,
    # not from someone else's to-do list.
    switched = bool(prev) and prior.get('policy_id') != policy['id']
    if switched:
        prior = dict(prior)
        prior['orders'] = []
        prior['rebalance'] = None
        prior['next_day'] = str(day)
    spec = policy.get('spec') or {}
    profile = policy.get('profile') or {}
    params = params_for(str(policy['horizon']), spec.get('params'))
    limit_pct = policy_cap(policy)
    allow_add = not risk or risk['allow_add']
    max_weight = float(profile.get('max_weight_pct') or 100.0)
    offset = int(profile.get('rebalance_offset') or 0)
    cash = prior['cash']
    positions = {p['symbol']: dict(p) for p in prior['positions']}
    # Older snapshots predate cost/entry metadata; seed them so exits have a basis.
    for position in positions.values():
        position.setdefault('avg_cost', position.get('price'))
        position.setdefault('entry_day', str(prior.get('day') or day))
        position.setdefault('industry', None)
    bars = {}
    def bar(symbol):
        if symbol not in bars:
            rows = store.get_daily(symbol, start=day, end=day, limit=1)
            bars[symbol] = rows[0] if rows else {}
        return bars[symbol]
    # Total-return equivalent units: convert carried holdings and their basis
    # before today's raw-price fills. Never apply a later factor to earlier days.
    ratios = {}
    adjustments = []
    for symbol, p in positions.items():
        factor = bar(symbol).get('adj_factor')
        if not factor or factor <= 0:
            continue
        old = p.get('adj_factor')
        if not old and prior.get('day'):
            old = service._adj_factor(symbol, date.fromisoformat(prior['day']))
        ratio = factor / old if old else 1.0
        if ratio != 1.0:
            p['shares'] *= ratio
            p['avg_cost'] /= ratio
            # 峰值与 avg_cost 同口径，除权后一起折算，否则移动止损会假触发。
            if p.get('peak_price'):
                p['peak_price'] = p['peak_price'] / ratio
            ratios[symbol] = ratio
            adjustments.append(dict(symbol=symbol, ratio=ratio, units=p['shares']))
        p['adj_factor'] = factor
    fills = []
    for order in sorted(prior['orders'], key=lambda o: o['delta']):
        qty, symbol = order['delta'], order['symbol']
        if not qty:
            continue
        if qty < 0 and symbol in ratios:
            qty = max(qty * ratios[symbol], -positions[symbol]['shares'])
        quote = bar(symbol)
        price = quote.get('close') or 0
        reason = None
        if prior['next_day'] != str(day):
            reason = '计划已过期，未补单'
        elif not math.isfinite(price) or price <= 0 or not (quote.get('volume') or 0) > 0:
            reason = '缺行情或停牌'
        side = 'buy' if qty > 0 else 'sell'
        gross = round(abs(qty) * price, 2) if not reason else 0
        fee = fees(side, gross)
        if not reason and qty > 0 and gross + fee > cash:
            reason = '可用现金不足'
        if not reason:
            pos = positions.setdefault(symbol, dict(symbol=symbol, name=order['name'], shares=0, price=price))
            if qty > 0:
                if pos['shares'] <= 0:
                    pos['avg_cost'] = price
                    pos['entry_day'] = str(day)
                else:
                    pos['avg_cost'] = round(
                        (float(pos.get('avg_cost') or price) * pos['shares'] + price * qty)
                        / (pos['shares'] + qty),
                        4,
                    )
                if order.get('industry'):
                    pos['industry'] = order['industry']
            if quote.get('adj_factor'):
                pos['adj_factor'] = quote['adj_factor']
            pos['shares'] += qty
            cash = round(cash + (gross if qty < 0 else -gross) - fee, 2)
            if pos['shares'] <= 1e-8:
                del positions[symbol]
        fills.append(dict(symbol=symbol, delta=qty, plan_day=prior['day'],
                          status=reason or '已成交', price=None if reason else price,
                          fee=0 if reason else fee, reason=order.get('reason'), target=order.get('target')))
    for symbol, p in positions.items():
        p['price'] = bar(symbol).get('close') or p['price']
        p['market_value'] = round(p['shares'] * p['price'], 2)
        # 移动止损要的峰值：建仓以来最高的收盘价，与 avg_cost 同一口径。
        p['peak_price'] = round(max(float(p.get('peak_price') or p['price']), p['price']), 4)
    total = round(cash + sum(p['market_value'] for p in positions.values()), 2)
    exits = _exit_reasons(positions, day, days, profile)
    last = prior.get('rebalance')
    if last is None:
        # Stagger the first rebalance so five agents do not all trade the same day.
        index_of = {str(item): index for index, item in enumerate(days)}
        position = index_of.get(str(day), 0)
        due = offset == 0 or (position + offset) % max(1, params['rebalance']) == 0
    else:
        due = sum(str(d) > last and d <= day for d in days) >= params['rebalance']
    if risk:
        # Market timing follows the backtested schedule. Daily exit rules and
        # portfolio constraints still act independently between rebalances.
        use_market_cap = due or risk.get('version') != CONFIRMED_V5
        if use_market_cap and risk.get('cap_pct') is not None:
            limit_pct = min(limit_pct, risk['cap_pct'])
        risk = dict(risk, applied=use_market_cap and risk.get('cap_pct') is not None)
    orders = []
    selection = None
    selected = {}
    sector_cap = float(profile.get('sector_cap_pct') or 0.0)
    min_amount = float(profile.get('min_amount') or 0.0)
    raw_rows = []
    count = max(1, params['top_n'])
    # A retired policy never plans, with or without intents.
    by_intent = intents is not None and policy['status'] in ('active', 'shadow')
    if policy['status'] not in ('active', 'shadow'):
        note = '策略已退役，不生成新委托'
    elif due or by_intent:
        if due:
            raw_rows = (candidates(policy, day, count * 3) if frozen_rows is None else frozen_rows)
        rows = [
            row for row in raw_rows
            if row.get('close') and row['close'] > 0
        ]
        if min_amount:
            # Missing turnover is treated as unknown, not as zero: old snapshots
            # and tests without the field should not silently lose every name.
            rows = [
                row for row in rows
                if not (row.get('avg_amount_20d') or row.get('amount'))
                or float(row.get('avg_amount_20d') or row.get('amount')) >= min_amount
            ]
        if by_intent:
            note = ('调仓日' if due else '非调仓日') + '·按 Agent 意向分配'
            selection = dict(
                candidates=len(rows), selected=len(intents),
                evaluated=sum(1 for item in intents.values()
                              if item.get('action') != '未评估'),
                sector_blocked=0, eligible_pct=round(limit_pct, 2),
            )
            if due:
                last = str(day)
        else:
            selected, sector_blocked = _select_targets(rows, count, limit_pct, max_weight, sector_cap)
            selection = dict(candidates=len(rows), selected=len(selected), sector_blocked=sector_blocked,
                             eligible_pct=round(limit_pct, 2))
            last = str(day)
            note = '调仓日'
    else:
        note = '非调仓日，维持现仓'

    # The frozen input of ③/④ is the same object the Agent judged; build it once.
    frozen = None
    if capture or by_intent:
        frozen = dict(
            day=str(day), policy=policy, risk=risk, candidates=[
                {k: (None if isinstance(v,float) and not math.isfinite(v) else v)
                 for k,v in row.items()} for row in raw_rows],
            positions=list(positions.values()), cash=cash, total=total, exits=exits,
            held_quotes={sym:{k:bar(sym).get(k) for k in ('open','high','low','close','pre_close','volume','amount')}
                         for sym in positions},
            due=due and policy['status'] in ('active', 'shadow'), count=params['top_n'],
            limit_pct=limit_pct, sector_cap=sector_cap, max_weight=max_weight, min_amount=min_amount,
        )

    # Reserve existing (non-selected) holdings first; a missing ranking is not
    # an exit signal. Explicit exits, then portfolio caps, take precedence.
    # With intents the whole plan comes from the allocator instead.
    remaining = limit_pct
    sectors = Counter()
    occupied = {sym for sym in positions if sym not in exits}
    retained = sorted(positions.keys() - selected.keys())
    for symbol in ([] if by_intent else [*retained, *selected]):
        p = positions.get(symbol, {})
        row, suggested = selected.get(symbol, (p, None))
        current = 100 * p.get('market_value', 0) / total
        held = p.get('shares', 0)
        industry = row.get('industry') or p.get('industry') or '未分类'
        weight = current if suggested is None else suggested
        reason = exits.get(symbol)
        if reason or limit_pct == 0:
            weight, reason = 0, reason or '总仓位上限为零，目标清仓'
        elif not allow_add and weight > current:
            weight, reason = current, '禁止新增风险'
        elif (risk or {}).get('gate_industries') and industry not in risk['gate_industries'] and weight > current:
            weight, reason = current, f'闸门白名单不含行业「{industry}」'
        elif not held and len(occupied) >= params['top_n']:
            weight, reason = 0, '旧仓保留，无空余持仓席位'
        if not reason and suggested is None and selection is not None:
            reason = '未再入选，保留旧仓'
        room = min(remaining, max_weight, max(0, sector_cap-sectors[industry]) if sector_cap else 100)
        if weight > room + 1e-8:
            weight, reason = room, '总仓位、单股或行业上限约束'
        price = row.get('close') or p.get('price')
        target = (held if abs(weight-current)<1e-8 and weight>0
                  else shares_for(total*weight/100, price) if weight else 0)
        if not allow_add:
            target = min(target, held)
        if target:
            occupied.add(symbol)
        else:
            occupied.discard(symbol)
        remaining = max(0, remaining-weight)
        sectors[industry] += weight
        if selection is not None or target != held or reason:
            orders.append(dict(symbol=symbol, name=row.get('name') or symbol, industry=industry,
                               current=round(current,2), target=round(weight,2), delta=target-held, reason=reason))
    if by_intent:
        from app.paper.intent import allocate

        orders = allocate(frozen, intents)
    if exits:
        note += f' · 退出 {len(exits)} 笔'
    if selection is not None:
        note += f' · {sum(o["delta"] != 0 for o in orders)} 笔计划'
    if risk and not allow_add:
        note += ' · 禁止加仓'
    if limit_pct == 0:
        note += ' · 目标清仓'
    for fill in fills:
        fill['actual_pct'] = round(100*positions.get(fill['symbol'], {}).get('market_value', 0)/total, 2)
    snapshot = {}
    if capture and frozen is not None:
        snapshot['decision_input'] = frozen
    return dict(
        **snapshot,
        cash=cash,
        positions=list(positions.values()),
        total=total,
        daily=round((total/prior['total']-1)*100, 2) if prior.get('total') else None,
        pnl=round((total/service.DEFAULT_CASH-1)*100, 2),
        orders=orders,
        fills=fills,
        rebalance=last,
        note=note,
        selection=selection, risk=risk, adjustments=adjustments,
        intents=intents if by_intent else None,
        intended=by_intent,
        policy_id=policy['id'],
        policy_version=policy['version'],
        horizon=policy['horizon'],
        label=policy['label'],
        switched=switched,
    )


def execution_flags(c, day, fills):
    """Repeated cash shortfalls are an execution rule problem, fixed automatically.

    No human review: the adaptive layer tightens the cash buffer (see
    ``adapt.cash_shortage_fix``). This helper only records the evidence on the day's
    snapshot so the reason survives even if the weekly job has not run yet.
    """
    reason = '可用现金不足'
    if not any(f['status'] == reason for f in fills):
        return None
    days = {str(day)}
    for row in c.execute(
        'SELECT day,report FROM paper_book_days WHERE slot>0 AND day<? AND day>=? ORDER BY day DESC',
        (str(day), str(day-timedelta(days=90))),
    ):
        if any(f['status'] == reason for f in json.loads(row['report'])['fills']):
            days.add(row['day'])
    if len(days) < 3:
        return None
    return {'cash_shortage_days': len(days), 'note': '反复现金不足，自适应将自动收紧仓位上限'}


def _attribution(prev, report, previous, day, bench, slot=0, policy=None) -> dict:
    """Split the day into execution, cost and exposure; no fake precision.

    Besides the human-readable ``drivers`` this emits **typed codes** — the
    machine-readable layer the evolution pipeline builds hypotheses from.
    """
    fills = report.get('fills') or []
    executed = [fill for fill in fills if fill['status'] == '已成交']
    misses = Counter(fill['status'] for fill in fills if fill['status'] != '已成交')
    fee = round(sum(float(fill.get('fee') or 0) for fill in executed), 2)
    day_return = None
    if prev and previous and str(prev.get('day')) == str(previous) and prev.get('total'):
        day_return = round((float(report['total']) / float(prev['total']) - 1) * 100, 4)
    benchmark_return = None
    start, end = bench.get(previous), bench.get(day)
    if start and end:
        benchmark_return = round((end / start - 1) * 100, 4)
    excess = (
        round(day_return - benchmark_return, 4)
        if day_return is not None and benchmark_return is not None
        else None
    )
    total = float(report.get('total') or 0)
    fee_drag = round(fee / total * 100, 4) if total else None
    drivers: list[str] = []
    if misses:
        drivers.append(
            '执行偏差：' + '、'.join(f'{reason} {count} 笔' for reason, count in misses.items())
        )
    if excess is not None and abs(excess) >= 0.3:
        drivers.append(
            '持仓偏离（选股/仓位）' + ('贡献正超额' if excess > 0 else '拖累')
            + f' {excess:+.2f}pp'
        )
    if fee_drag is not None and fee_drag >= 0.05:
        drivers.append(f'成本吃掉 {fee_drag:.2f}%')
    if not drivers:
        drivers.append('无显著偏差')

    codes: list[dict] = []
    reason_codes = {
        '可用现金不足': 'execution.cash_shortage',
        '计划已过期，未补单': 'execution.plan_expired',
        '缺行情或停牌': 'execution.suspended',
    }
    for reason, count in misses.items():
        codes.append({'code': reason_codes.get(reason, 'execution.other'), 'count': count})
    for fill in executed:
        reason = str(fill.get('reason') or '')
        if reason.startswith('止损'):
            codes.append({'code': 'exit.stop_hit', 'count': 1})
        elif reason.startswith('止盈'):
            codes.append({'code': 'exit.take_profit', 'count': 1})
        elif '到期' in reason:
            codes.append({'code': 'exit.time_exit', 'count': 1})
    selection = report.get('selection') or {}
    if selection.get('sector_blocked'):
        codes.append({
            'code': 'exposure.sector_blocked',
            'count': int(selection['sector_blocked']),
            'value': selection.get('eligible_pct'),
        })
    if fee_drag is not None and fee_drag >= 0.05:
        codes.append({'code': 'cost.fee_drag', 'value': fee_drag})
    if excess is not None:
        codes.append({'code': 'result.excess', 'value': excess})

    context = {
        'slot': int(slot),
        'policy_id': (policy or {}).get('id'),
        'policy_version': (policy or {}).get('version'),
        'horizon': (policy or {}).get('horizon') or 'manual',
        'profile': ((policy or {}).get('profile') or {}).get('style'),
    }
    return {
        'buys': sum(1 for fill in executed if fill['delta'] > 0),
        'sells': sum(1 for fill in executed if fill['delta'] < 0),
        'executed': len(executed),
        'missed': sum(misses.values()),
        'misses': dict(misses),
        'fee': fee,
        'fee_drag_pct': fee_drag,
        'day_return_pct': day_return,
        'benchmark_return_pct': benchmark_return,
        'excess_pct': excess,
        'drivers': drivers,
        'codes': codes,
        'context': context,
    }


def _lesson_text(title, report, attribution) -> str:
    parts = [
        f'{title}：成交 {attribution["executed"]} 笔'
        f'（买 {attribution["buys"]} / 卖 {attribution["sells"]}）'
    ]
    if attribution['missed']:
        parts.append(f'未成交 {attribution["missed"]} 笔')
    if attribution['day_return_pct'] is not None:
        parts.append(f'当日 {attribution["day_return_pct"]:+.2f}%')
    if attribution['benchmark_return_pct'] is not None:
        parts.append(f'基准 {attribution["benchmark_return_pct"]:+.2f}%')
    if attribution['excess_pct'] is not None:
        parts.append(f'超额 {attribution["excess_pct"]:+.2f}pp')
    if attribution['fee']:
        parts.append(f'费用 {attribution["fee"]:.0f} 元（{attribution["fee_drag_pct"]:.3f}%）')
    parts.append('归因：' + '；'.join(attribution['drivers']))
    return '；'.join(parts)


def _assess_book(frozen, deadline):
    """③ for one book. Called outside any transaction; never raises.

    A model outage must not lose the day's settlement: the book then plans from
    「未评估」, which the allocator reads as "keep what is held, open nothing new".
    """
    from app.paper import intent

    votes = {symbol: intent.unassessed('评估未运行') for symbol in intent.universe(frozen)}
    meta = {'version': intent.VERSION, 'model': intent.ChatClient().model,
            'late': False, 'assessed': 0, 'requested': len(votes), 'error': None,
            'skill': (frozen.get('decision_skill') or {}).get('label')}
    if not intent._before_open(deadline):
        votes = {symbol: intent.unassessed('已过次日盘前评估截止时间')
                 for symbol in intent.universe(frozen)}
        meta['late'] = True
    else:
        try:
            votes = intent.assess(frozen)
            if not intent._before_open(deadline):
                meta['late'] = True
                votes = {symbol: intent.unassessed('评估完成时已过次日盘前截止时间')
                         for symbol in intent.universe(frozen)}
        except Exception as exc:  # noqa: BLE001 - a model failure holds, it does not raise
            votes = {symbol: intent.unassessed(f'评估失败：{type(exc).__name__}')
                     for symbol in intent.universe(frozen)}
            meta['error'] = f'{type(exc).__name__}: {exc}'
    meta['requested'] = len(votes)
    meta['assessed'] = sum(1 for item in votes.values()
                           if item.get('action') != '未评估')
    return votes, meta


def review_all():
    """Run the close once. Concurrent calls (page + catch-up) are rejected, not interleaved."""
    if not _REVIEW_LOCK.acquire(blocking=False):
        raise service.PaperError('已有收盘复盘在运行，请稍后重试')
    try:
        return _review_once()
    finally:
        _REVIEW_LOCK.release()


def _review_once():
    day = store.latest_trade_date()
    days = store.get_trade_days()
    now = service.market_now()
    if not day or day not in days or day > now.date() or (day == now.date() and now.hour < 15):
        raise service.PaperError('没有已收盘的交易日行情')
    cutoff = (reset_auto.summary() or {}).get('last_day')
    if cutoff and str(day) <= cutoff:
        return {'day': str(day), 'errors': [], 'warnings': ['旧账已归档，等待下一条收盘记录']}
    future = next((d for d in days if d > day), None)
    if not future:
        raise service.PaperError('缺少下一交易日日历，暂不生成计划')
    previous = next((d for d in reversed(days) if d < day), None)
    if previous:
        with store.session(read_only=True) as market:
            sizes = dict(market.execute('SELECT trade_date,count(*) FROM daily WHERE trade_date IN (?,?) GROUP BY trade_date', [previous, day]).fetchall())
        if sizes.get(day, 0) < .9 * sizes.get(previous, 0):
            raise service.PaperError('当日日线疑似未写完，请稍后重试')
    errors = []
    warnings = []
    index = benchmark.series(day, day).get(day)
    day_bench = benchmark.series(previous, day) if previous else {}
    books = bindings()
    risk = risk_snapshot(day)
    memory.sync()
    from app.paper import skill_evolution

    try:
        decision_context = skill_evolution.context(day, days)
    except Exception as exc:  # learning must not prevent settlement
        warnings.append(f'决策经验未能加载：{exc}')
        decision_context = dict(decision_skill=skill_evolution._block(skill_evolution.baseline()),
                                verified_experience=[])

    # Phase 1 — settle yesterday's plan and freeze today's input for every book.
    # No model call and no long transaction happens here.
    pending = {}
    for slot in agents.SLOTS:
        try:
            with connection() as c:
                prev = latest(c, slot)
                if prev and prev['day'] >= str(day):
                    continue
                s = books.get(slot)
                if not s:
                    raise service.PaperError('策略库没有足够的可用策略')
                state = simulate(prev, s, day, days, risk, capture=True)
                pending[slot] = (prev, s, dict(state['decision_input'], **decision_context))
        except Exception as exc:
            errors.append(f'组合 {slot}：{exc}')
            with connection() as c:
                c.execute('UPDATE paper_books SET last_error=? WHERE slot=?', (f'{day}：{exc}', slot))

    # Phase 2 — ③ for every book at once, still outside any transaction: the
    # model is slow and a write lock held for minutes would block the whole app.
    verdicts = {}
    if pending:
        with ThreadPoolExecutor(max_workers=len(pending)) as pool:
            jobs = {slot: pool.submit(_assess_book, item[2], str(future))
                    for slot, item in pending.items()}
            verdicts = {slot: job.result() for slot, job in jobs.items()}

    # Phase 3 — ④ from the frozen intents, then persist one checkpoint per book.
    skill_checkpoints = {}
    for slot, (_, s, frozen) in pending.items():
        try:
            with connection() as c:
                c.execute('BEGIN IMMEDIATE')
                prev = latest(c, slot)
                if prev and prev['day'] >= str(day):
                    continue
                votes, meta = verdicts[slot]
                r = simulate(prev, s, day, days, risk, capture=True, intents=votes)
                title = f'组合 {slot} · {s["name"]} v{s["version"]}（{s["label"]}）'
                r['decision_input'].update(decision_context)
                r.update(strategy_id=s['strategy_id'], skill=meta['skill'],
                         verified_experience=decision_context['verified_experience'])
                if prev and prev['day'] != str(previous):
                    r['daily'] = None
                base = (prev.get('benchmark_base') if prev else None) or index
                excess = round(r['pnl']-(index/base-1)*100, 2) if base and index else None
                attribution = _attribution(
                    prev, r, previous, day, day_bench,
                    slot=slot, policy=s,
                )
                lesson = _lesson_text(title, r, attribution)
                # Raw review text is only used for attribution. Only the curated
                # cross-book evidence in decision_context enters the model.
                references = memory.search(
                    '组合复盘',
                    as_of=str(day - timedelta(days=1)),
                    limit=settings.memory_paper_limit,
                    book_slot=slot,
                    window_days=settings.memory_paper_window_days,
                )
                r['execution'] = execution_flags(c, day, r['fills'])
                r['attribution'] = attribution
                r.update(day=str(day), next_day=str(future), title=title, lesson=lesson, memories=references, benchmark_base=base, excess=excess)
                r['intent'] = meta
                c.execute(
                    'INSERT INTO paper_book_days(slot,day,title,lesson,report,policy_id) '
                    'VALUES(?,?,?,?,?,?)',
                    (slot, str(day), '组合复盘｜'+title, lesson,
                     json.dumps(r, ensure_ascii=False), r.get('policy_id')),
                )
                c.execute('UPDATE paper_books SET last_error=NULL WHERE slot=?',(slot,))
            skill_checkpoints[slot] = (frozen, votes, meta)
            if meta['error']:
                errors.append(f'组合 {slot}：逐股意向失败（{meta["error"]}），本日只维持现仓')
            elif meta['assessed'] == 0 and meta['requested']:
                warnings.append(
                    f'组合 {slot}：逐股意向未评估（{meta["late"] and "已过次日盘前截止" or "模型未配置或未给出判断"}），本日只维持现仓')
        except Exception as exc:
            errors.append(f'组合 {slot}：{exc}')
            with connection() as c:
                c.execute('UPDATE paper_books SET last_error=? WHERE slot=?',(f'{day}：{exc}',slot))

    try:
        skill_evolution.advance(day, days, future, skill_checkpoints)
    except Exception as exc:
        warnings.append(f'决策 Skill 对照未推进：{exc}')

    # 四组对照、风控熔断与回滚：每天都要推进，才能回答“换策略有没有用”。
    try:
        from app.paper import intent_trial

        intent_trial.advance(day, days)
    except Exception as exc:
        errors.append(f'Agent 01 四组对照：{exc}')
    try:
        from app.paper import adapt

        errors.extend(adapt.daily(day, risk))
    except Exception as exc:  # noqa: BLE001 - 影子账失败不该回滚正账
        errors.append(f'影子账：{exc}')
    # 退出反事实：卖出后 5/10 日走势，供进化层判断退出规则是否有效。
    try:
        from app.paper import outcomes

        outcomes.backfill()
    except Exception as exc:  # noqa: BLE001 - 回填失败不影响当日账本
        errors.append(f'退出反事实：{exc}')
    memory.sync()
    return {'day':str(day), 'errors':errors, 'warnings':warnings}
