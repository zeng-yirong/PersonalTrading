"""Independent simulation books. Each committed close is an immutable checkpoint."""
import json
import math
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from app import skills
from app.agents import memory
from app.data import store
from app.db import connection
from app.fees import fees, shares_for
from app.paper import service
from app.screener.query import ScreenQuery, run
from app.services import benchmark
from app.strategy import store as strategies
from app.strategy.horizon import params_for


def bindings():
    library = strategies.list_strategies()
    with connection() as c:
        c.execute('BEGIN IMMEDIATE')
        rows = dict(c.execute('SELECT slot,strategy_id FROM paper_books').fetchall())
        available = iter(s for s in library if s['status'] not in ('paused', 'retired') and s['id'] not in rows.values())
        for slot in range(1, 6):
            if slot not in rows and (s := next(available, None)):
                c.execute('INSERT INTO paper_books(slot,strategy_id) VALUES(?,?)', (slot, s['id']))
                rows[slot] = s['id']
    lookup = {s['id']: s for s in library}
    return {i: lookup.get(rows.get(i)) for i in range(1, 6)}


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
        for slot in range(6):
            s = books.get(slot) or {}
            report = latest(c, slot) or blank()
            if not slot:
                report.update(cash=manual['cash'], total=manual['total'], positions=manual['positions'], pnl=manual['pnl_pct'])
            result.append(dict(**report, slot=slot, name=s.get('name', '未绑定策略') if slot else '我的手动组合', error=errors.get(slot)))
        return {'books': result}


def history(slot):
    with connection() as c:
        return [json.loads(r[0]) for r in c.execute('SELECT report FROM paper_book_days WHERE slot=? ORDER BY day DESC', (slot,))]


def candidates(s, day, count):
    query = ScreenQuery.from_dict(s['query'])
    query.limit = min(count, query.limit)
    data = run(query)
    if str(data['as_of']) != str(day):
        raise service.PaperError('选股快照日期不匹配')
    return data['rows']


def simulate(prev, strategy, day, days):
    prior = prev or blank()
    cash = prior['cash']
    positions = {p['symbol']: dict(p) for p in prior['positions']}
    bars = {}
    def bar(symbol):
        if symbol not in bars:
            rows = store.get_daily(symbol, start=day, end=day, limit=1)
            bars[symbol] = rows[0] if rows else {}
        return bars[symbol]
    fills = []
    for order in sorted(prior['orders'], key=lambda o: o['delta']):
        qty, symbol = order['delta'], order['symbol']
        if not qty:
            continue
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
            pos['shares'] += qty
            cash = round(cash + (gross if qty < 0 else -gross) - fee, 2)
            if not pos['shares']:
                del positions[symbol]
        fills.append(dict(symbol=symbol, delta=qty, plan_day=prior['day'],
                          status=reason or '已成交', price=None if reason else price,
                          fee=0 if reason else fee))
    for symbol, p in positions.items():
        p['price'] = bar(symbol).get('close') or p['price']
        p['market_value'] = round(p['shares'] * p['price'], 2)
    total = round(cash + sum(p['market_value'] for p in positions.values()), 2)
    params = params_for(strategy['horizon'], strategy['params'])
    last = prior.get('rebalance')
    due = not last or sum(str(d) > last and d <= day for d in days) >= params['rebalance']
    orders = []
    if strategy['status'] in ('paused', 'retired'):
        note = '策略已暂停或淘汰，不生成新委托'
    elif due:
        count = max(1, params['top_n'])
        selected = {r['symbol']: r for r in candidates(strategy, day, count) if r.get('close') and r['close'] > 0}
        for symbol in sorted(positions.keys() | selected.keys()):
            p = positions.get(symbol, {})
            row = selected.get(symbol)
            weight = 95 / count if row else 0
            target = shares_for(total * weight / 100, row['close']) if row else 0
            orders.append(dict(symbol=symbol, name=(row or p)['name'], current=round(100*p.get('market_value', 0)/total, 2), target=round(weight, 2), delta=target-p.get('shares', 0)))
        last = str(day)
        note = f'调仓日 · {sum(o["delta"] != 0 for o in orders)} 笔计划' if orders else '未选中标的，保持现金'
    else:
        note = '非调仓日，维持现仓'
    return dict(cash=cash, positions=list(positions.values()), total=total, daily=round((total/prior['total']-1)*100, 2), pnl=round((total/service.DEFAULT_CASH-1)*100, 2), orders=orders, fills=fills, rebalance=last, note=note)


def upgrade_proposal(c, day, fills):
    """Only propose a review of execution rules, never infer alpha from a few trades."""
    reason = '可用现金不足'
    if not any(f['status'] == reason for f in fills):
        return None
    evidence = {str(day)}
    for row in c.execute(
        'SELECT day,report FROM paper_book_days WHERE slot>0 AND day<? AND day>=? ORDER BY day DESC',
        (str(day), str(day-timedelta(days=90))),
    ):
        if any(f['status'] == reason for f in json.loads(row['report'])['fills']):
            evidence.add(row['day'])
        if len(evidence) >= 3:
            return {'status': '待人工评审', 'rule': '复核买单现金预留：不同交易日反复出现现金不足',
                    'evidence': sorted(evidence)}
    return None


def review_all():
    day = store.latest_trade_date()
    days = store.get_trade_days()
    now = datetime.now(timezone(timedelta(hours=8)))
    if not day or day not in days or day > now.date() or (day == now.date() and now.hour < 15):
        raise service.PaperError('没有已收盘的交易日行情')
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
    index = benchmark.series(day, day).get(day)
    books = bindings()
    memory.sync()
    service.ensure_account()
    references = memory.search('组合复盘', as_of=str(day-timedelta(days=1)), limit=3)
    for slot in range(6):
        try:
            with connection() as c:
                c.execute('BEGIN IMMEDIATE')
                prev = latest(c, slot)
                if prev and prev['day'] >= str(day):
                    continue
                if slot:
                    s = books[slot]
                    if not s:
                        raise service.PaperError('策略库没有足够的可用策略')
                    r = simulate(prev, s, day, days)
                    title = f'组合 {slot} · {s["name"]}'
                    r.update(strategy_id=s['id'], skill=skills.for_role('portfolio').label)
                else:
                    # Manual orders remain exclusively in the original account.
                    m = service.summary()
                    fills = [dict(symbol=t['symbol'], delta=t['shares']*(1 if t['side']=='buy' else -1), price=t['price'], fee=t['fee'], status='已成交') for t in c.execute('SELECT * FROM paper_trades WHERE trade_date=? ORDER BY id', (str(day),))]
                    r = dict(total=m['total'], cash=m['cash'], positions=m['positions'], pnl=m['pnl_pct'], daily=round((m['total']/prev['total']-1)*100, 2) if prev and previous and prev['day']==str(previous) else None, fills=fills, orders=[], note='由用户决定，不自动下单')
                    title = '我的手动组合'
                if prev and prev['day'] != str(previous):
                    r['daily'] = None
                base = prev.get('benchmark_base') if prev else index
                excess = round(r['pnl']-(index/base-1)*100, 2) if slot and base and index else None
                n = sum(f['status']=='已成交' for f in r['fills'])
                lesson = f'{title}：成交 {n} 笔，未成交 {len(r["fills"])-n} 笔；累计收益 {r["pnl"]:.2f}%。{r["note"]}。'
                misses = Counter(f['status'] for f in r['fills'] if f['status'] != '已成交')
                if misses:
                    lesson += '执行偏差：' + '；'.join(f'{reason} {count} 笔' for reason, count in misses.items())
                r['proposal'] = upgrade_proposal(c, day, r['fills']) if slot else None
                r.update(day=str(day), next_day=str(future), title=title, lesson=lesson, memories=references, benchmark_base=base, excess=excess)
                c.execute('INSERT INTO paper_book_days(slot,day,title,lesson,report) VALUES(?,?,?,?,?)', (slot,str(day),'组合复盘｜'+title,lesson,json.dumps(r,ensure_ascii=False)))
                c.execute('UPDATE paper_books SET last_error=NULL WHERE slot=?',(slot,))
        except Exception as exc:
            errors.append(f'组合 {slot}：{exc}')
            with connection() as c:
                c.execute('UPDATE paper_books SET last_error=? WHERE slot=?',(f'{day}：{exc}',slot))
    memory.sync()
    return {'day':str(day), 'errors':errors}
