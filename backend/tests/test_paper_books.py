"""End-to-end checkpoints against isolated SQLite and DuckDB files."""
from datetime import date, datetime, time, timedelta

import pytest

from app.agents import memory
from app.backtest import budget
from app.config import settings
from app.data import store
from app.db import connection, init_db
from app.paper import agents, books, service
from app.screener.presets import PRESETS
from app.strategy import store as strategies


@pytest.fixture
def panel(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'deepseek_api_key', '')
    monkeypatch.setattr(books, 'risk_snapshot', lambda d: dict(as_of=str(d), allow_add=True, cap_pct=100))
    monkeypatch.setattr(budget, 'historical', lambda _market, days: {
        d: dict(state='open', cap_pct=100) for d in days})
    monkeypatch.setattr(settings, 'market_db_path', str(tmp_path / 'panel.duckdb'))
    monkeypatch.setattr(settings, 'database_path', str(tmp_path / 'test.sqlite'))
    init_db()
    for preset in PRESETS:
        strategies.create(preset.label, preset.query, strategy_id=preset.id, horizon=preset.horizon)
    store.init_schema()
    # Every book now runs ③ per close, so the close needs a deterministic verdict.
    # This stub mirrors the ranked baseline: candidates first, incumbents held.
    from app.paper import intent

    def stub(f):
        return {s: dict(action='持有' if x['held'] else '买入', priority=x['rank'] or 1,
                        reason='测试依据', invalid='测试条件', evidence=['close'])
                for s, x in intent.universe(f).items()}

    monkeypatch.setattr(intent, 'assess', stub)
    start = date(2024, 6, 3)
    days = [start + timedelta(days=i) for i in range(5)]
    store.upsert_calendar([(d, True) for d in days], 'test')
    store.upsert_symbols([{'symbol':'600000', 'name':'测试标的'}])
    def close(i, volume=10000):
        monkeypatch.setattr(service, 'market_now', lambda: datetime.combine(days[i], time(16)))
        store.upsert_daily([dict(symbol='600000', trade_date=days[i], close=10, volume=volume)], 'test')
    close(0)
    return close, days


def test_cutover_archives_all_five_and_starts_three_fresh(panel, monkeypatch):
    import json
    from app.agents import memory
    from app.paper import reset_auto, runtime
    from app.strategy import stability

    close, days = panel
    latest_short = strategies.create("更新后的短线榜首", {"filters":[]}, horizon="short")
    monkeypatch.setattr(stability, "latest", lambda through=None: {
        latest_short["id"]: {"definition": stability.definition(latest_short), "median_return_pct": 40}
    })
    service.trade("600000", "buy", shares=100)
    manual = service.summary()
    with connection() as c:
        c.execute("DELETE FROM paper_auto_archive")  # emulate upgrading an old installation
        for slot in (0, 1, 2, 3, 4, 5):
            c.execute("INSERT INTO paper_book_days(slot,day,title,lesson,report) VALUES(?,?,?,?,?)",
                      (slot, str(days[0]), "旧账", "旧复盘", json.dumps({"positions": [], "fills": []})))
        c.execute("INSERT INTO paper_intent_trial_days(day,frozen,report,created_at) VALUES(?,?,?,?)",
                  (str(days[0]), "{}", "{}", str(days[0])))
    memory.sync()
    with connection() as c:
        manual_ref = c.execute("SELECT id FROM paper_book_days WHERE slot=0").fetchone()[0]
        row = c.execute("INSERT INTO memory_index(kind,ref_id,book_slot,body) VALUES('组合复盘',?,0,'历史手动记录')",
                        (manual_ref,))
        c.execute("INSERT INTO memory_fts(rowid,body) VALUES(?,'历史手动记录')", (row.lastrowid,))
    init_db()
    archived = reset_auto.summary()
    assert archived["counts"]["paper_book_days"] == 5
    assert len(reset_auto.archived_rows("paper_intent_trial_days")) == 1
    assert {row["slot"] for row in reset_auto.archived_rows("paper_book_days")} == {1, 2, 3, 4, 5}
    assert not memory.search("旧复盘")
    with connection() as c:
        assert c.execute("SELECT slot FROM paper_book_days").fetchall()[0]["slot"] == 0
        assert c.execute("SELECT ref_id FROM memory_index WHERE book_slot=0").fetchone()[0] == manual_ref
    assert service.summary() == manual
    rows = books.dashboard()["books"]
    assert [r["slot"] for r in rows] == [0, 1, 3, 5]
    assert rows[1]["name"] == latest_short["name"]
    assert all(not r["positions"] and r["cash"] == service.DEFAULT_CASH for r in rows[1:])
    assert runtime.status()["waiting_first_close"]
    assert books.review_all()["warnings"]
    init_db()
    assert reset_auto.summary() == archived
    close(1)
    monkeypatch.setattr(books, "candidates", lambda *args: [])
    assert not books.review_all()["errors"]
    assert all(len(books.history(slot)) == 1 for slot in agents.SLOTS)


def test_books_daily_cycle(panel, monkeypatch):
    close, days = panel
    monkeypatch.setattr(books, 'candidates', lambda *args: [dict(symbol='600000', name='测试标的', close=10)])
    service.trade('600000','buy',shares=100)
    initial = books.dashboard()['books']
    assert [b['slot'] for b in initial] == [0, 1, 3, 5]
    assert initial[0]['positions'][0]['shares'] == 100
    assert not books.review_all()['errors']
    assert not books.review_all()['errors']
    d1 = books.history(1)[0]
    assert not d1['fills'] and d1['orders'][0]['delta'] > 0
    assert d1['next_day'] == str(days[1])
    assert d1['skill'] == d1['intent']['skill'] == 'portfolio-decision@v0.2'
    assert '归因' in d1['lesson'] and d1['attribution']['drivers']
    assert len(books.history(1)) == 1
    assert len(memory.search('组合复盘')) == 3
    assert all(item['book_slot'] == 1 for item in memory.search('组合复盘', book_slot=1))
    close(1)
    assert not books.review_all()['errors']
    d2 = books.history(1)[0]
    assert d2['fills'][0]['status'] == '已成交'
    assert d2['fills'][0]['fee'] > 0 and 0 < d2['cash'] < service.DEFAULT_CASH
    assert d2['positions'][0]['shares'] == d1['orders'][0]['delta']
    assert d2['memories'] and all(m['as_of'] == str(days[0]) for m in d2['memories'])
    assert all(m.get('book_slot') == 1 for m in d2['memories'])
    assert not books.review_all()['errors'] and len(books.history(1)) == 2
    assert service.positions()[0]['shares'] == 100
    memory.rebuild()
    assert len(memory.search('组合复盘', as_of=str(days[0]))) == 3


def test_missing_run_expires_orders(panel, monkeypatch):
    close, _ = panel
    monkeypatch.setattr(books, 'candidates', lambda *args: [dict(symbol='600000', name='测试', close=10)])
    assert not books.review_all()['errors']
    close(2)
    assert not books.review_all()['errors']
    report = books.history(1)[0]
    assert report['cash'] == service.DEFAULT_CASH and not report['positions']
    assert '过期' in report['fills'][0]['status']
    assert report['daily'] is None


def test_failed_strategy_is_retryable(panel, monkeypatch):
    strategies = books.bindings()
    def choose(s, *args):
        if s['id'] == strategies[3]['id']:
            raise service.PaperError('缺筛选字段')
        return []
    monkeypatch.setattr(books, 'candidates', choose)
    assert len(books.review_all()['errors']) == 1
    assert next(b for b in books.dashboard()['books'] if b['slot'] == 3)['error'] and not books.history(3)
    monkeypatch.setattr(books, 'candidates', lambda *args: [])
    assert not books.review_all()['errors']
    assert all(len(books.history(i)) == 1 for i in agents.SLOTS)
    assert not next(b for b in books.dashboard()['books'] if b['slot'] == 3)['error']


def test_reset_clears_only_the_manual_book(panel, monkeypatch):
    monkeypatch.setattr(books, 'candidates', lambda *args: [])
    service.trade('600000', 'buy', shares=100)
    assert not books.review_all()['errors']
    with connection() as conn:
        assert conn.execute('SELECT count(*) FROM paper_book_days WHERE slot=0').fetchone()[0] == 0
    assert not books.history(0)
    assert len(memory.search('组合复盘')) == 3

    service.reset()

    # 手动账户与它的快照/记忆一起清空，1–5 号策略组合保留自己的成绩。
    assert books.history(0) == []
    assert all(len(books.history(i)) == 1 for i in agents.SLOTS)
    assert len(memory.search('组合复盘')) == 3


def test_real_strategy_snapshot(panel):
    # Real seeded queries on an intentionally tiny universe may legitimately select nothing.
    from app.screener.snapshot import COLUMNS, SNAPSHOT_NAME
    day = panel[1][0]
    text = {'symbol', 'ts_code', 'name', 'industry', 'board', 'asset_type'}
    types = {name: 'VARCHAR' if name in text else 'DOUBLE' for name in COLUMNS}
    types['trade_date'] = 'DATE'
    store.ensure_dataset_table(SNAPSHOT_NAME, types, ('trade_date', 'symbol'))
    row = dict(trade_date=day, symbol='600000', name='测试', close=10, asset_type='stock')
    store.write_dataset(SNAPSHOT_NAME, list(COLUMNS), ('trade_date', 'symbol'), [row])
    with store.session() as conn:
        conn.execute("CREATE TABLE screen_meta AS SELECT ?::DATE trade_date, now() built_at, '{}' sources_json", [day])
    assert books.review_all()['errors'] == []
    assert all(books.history(i)[0]['skill'] for i in agents.SLOTS)


def test_shadow_intents_independent_idempotent_trace(panel, monkeypatch):
    from app.paper import intent
    close,days=panel
    monkeypatch.setattr(books,'candidates',lambda *args:[dict(symbol='600000',name='测试',close=10,industry='银行')])
    calls=[]
    def judge(f):
        # A competing writer can obtain a transaction during assessment.
        with connection() as c: c.execute('BEGIN IMMEDIATE')
        calls.append(f['day'])
        return {s:dict(action='买入' if not x['held'] else '持有',priority=1,reason='测试依据',invalid='测试条件',evidence=['close']) for s,x in intent.universe(f).items()}
    monkeypatch.setattr(intent,'assess',judge)
    assert not books.review_all()['errors']
    t=intent.trace(days[0]); assert t['replay_ok'] and t['rows'][0]['execution']=='待执行'
    assert t['rows'][0]['rank']==1 and t['rows'][0]['delta']>0
    assert not books.review_all()['errors'] and calls==[str(days[0])]*3  # 每本账一次，四组共用
    close(1,volume=0); assert not books.review_all()['errors']
    assert intent.trace(days[0])['rows'][0]['fill']['status']=='缺行情或停牌'
    assert intent.trace(days[0])['rows'][0]['fill']['actual_pct']==0
    assert 'decision_input' not in books.history(1)[0]


def test_intent_allocator_contracts():
    from app.paper.intent import allocate
    rows=[dict(symbol=s,name=s,close=10,industry='银行') for s in ('A','B','C')]
    old=dict(symbol='D',name='D',price=10,market_value=1000,shares=100,industry='公用')
    f=dict(candidates=rows,positions=[old],total=10000,limit_pct=90,max_weight=40,sector_cap=35,count=4,
           min_amount=0,risk={'allow_add':True},due=True,exits={})
    votes={s:dict(action='买入',priority=i) for i,s in enumerate('ABC',1)}; votes['D']=dict(action='持有',priority=1)
    result=allocate(f,votes)
    assert result==allocate(f,votes)==allocate(f,votes)
    assert sum(r['target'] for r in result if r['symbol']!='D')==35
    assert result[-1]['delta']==0 and result[-1]['target']==10
    f['risk']['allow_add']=False
    assert all(r['delta']==0 for r in allocate(f,votes))
    f['limit_pct']=0
    assert allocate(f,votes)[-1]['delta']==-100
    f['limit_pct']=90; f['exits']={'D':'止损'}; votes['D']['action']='未评估'
    assert allocate(f,votes)[-1]['reason']=='止损'
    # A symbol with no verdict at all is not an exit signal.
    assert all(r['delta']==0 for r in allocate({**f, 'exits': {}}, {}))


def test_no_model_means_hold_not_rank_baseline(panel, monkeypatch):
    """No verdict is not the same as a verdict: the book holds, it does not fall back to ranks."""
    from app.paper import intent
    close, days = panel
    monkeypatch.setattr(books, 'candidates', lambda *a: [dict(symbol='600000', name='测试', close=10)])
    monkeypatch.setattr(intent, 'assess', lambda f: {
        s: intent.unassessed('模型未配置') for s in intent.universe(f)})
    result = books.review_all()
    assert not result['errors'] and result['warnings']
    assert all('未评估' in line for line in result['warnings'])
    trace = intent.trace(days[0])
    assert trace['evaluated'] == 0 and trace['rows'][0]['intent']['action'] == '未评估'
    assert all(row['delta'] == 0 for row in trace['rows'])
    report = books.history(1)[0]
    assert report['orders'][0]['delta'] == 0 and report['intent']['assessed'] == 0
    assert report['intent_actions'] == {'600000': '未评估'}
    assert 'intents' not in report  # 时间线只带动作，完整判定按日走 trace
    close(1)
    assert not books.review_all()['errors']
    assert books.history(1)[0]['intent']['assessed'] == 0


def test_every_book_runs_the_agent_chain(panel, monkeypatch):
    """③④ are not a pilot: each active book stores verdicts and derives targets from them."""
    import json
    from app.paper import intent
    close, days = panel
    monkeypatch.setattr(books, 'candidates',
                        lambda *a: [dict(symbol='600000', name='测试', close=10, industry='银行')])
    assert not books.review_all()['errors']
    for slot in agents.SLOTS:
        with connection() as c:
            raw = c.execute('SELECT report FROM paper_book_days WHERE slot=? AND day=?',
                            (slot, str(days[0]))).fetchone()['report']
        report = json.loads(raw)
        meta = report['intent']
        assert report['intended'] is True
        assert meta['assessed'] == meta['requested']  # 三本账都在同一天做了判断（无未评估）
        assert report['orders'] == intent.allocate(report['decision_input'], report['intents'])
        assert intent.trace(days[0], slot)['replay_ok'] is True
        if meta['assessed']:  # 错峰调仓：只有当天到期的账才有候选可买
            assert report['selection']['evaluated'] == meta['assessed']
            assert any(order['delta'] > 0 for order in report['orders'])


def test_one_model_failure_does_not_block_the_other_books(panel, monkeypatch):
    import json
    from app.paper import intent
    close, days = panel
    monkeypatch.setattr(books, 'candidates',
                        lambda *a: [dict(symbol='600000', name='测试', close=10, industry='银行')])

    def assess(f):
        if f['policy']['slot'] == 3:
            raise RuntimeError('模型超时')
        return {s: dict(action='观察', priority=1, reason='测试', invalid='条件', evidence=['close'])
                for s in intent.universe(f)}

    monkeypatch.setattr(intent, 'assess', assess)
    result = books.review_all()
    assert [line for line in result['errors'] if line.startswith('组合 3')]
    assert not [line for line in result['errors'] if line.startswith('组合 1')]
    for slot in agents.SLOTS:
        with connection() as c:
            report = json.loads(c.execute(
                'SELECT report FROM paper_book_days WHERE slot=? AND day=?',
                (slot, str(days[0]))).fetchone()['report'])
        if slot == 3:
            assert report['intent']['error'].startswith('RuntimeError')
            assert all(order['delta'] == 0 for order in report['orders'])
        else:
            assert report['intent']['assessed'] == report['intent']['requested']
            assert report['intent']['error'] is None


def test_intent_delayed_close_never_queries_model(panel, monkeypatch):
    from app.paper import intent, intent_trial
    close, days = panel
    monkeypatch.setattr(books, 'candidates', lambda *a: [dict(symbol='600000', close=10)])
    monkeypatch.setattr(service, 'market_now', lambda: datetime.combine(days[1], time(9, 15)))
    monkeypatch.setattr(intent, 'assess', lambda *a: pytest.fail('late model call'))
    assert not books.review_all()['errors']
    assert '截止时间' in intent.trace(days[0])['rows'][0]['intent']['reason']
    close(1)
    monkeypatch.setattr(intent, 'assess', lambda f: {s: intent.unassessed('测试') for s in intent.universe(f)})
    assert not books.review_all()['errors']
    report = intent_trial.status()
    assert report['incomplete_transitions'] == 1
    assert all(x['fills'] == 0 for x in report['metrics'].values())
    assert report['fill_reconciliation_mismatches'] == 0


def test_shadow_exit_target_and_actual_are_distinct(panel, monkeypatch):
    from app.paper import intent
    close, days = panel
    monkeypatch.setattr(books, 'candidates', lambda *a: [dict(symbol='600000', name='测试', close=10)])
    monkeypatch.setattr(intent, 'assess', lambda f: {
        s: dict(action='持有' if x['held'] else '买入', priority=1, evidence=['close'],
                reason='测试', invalid='测试') for s, x in intent.universe(f).items()})
    assert not books.review_all()['errors']
    close(1)
    monkeypatch.setattr(books, 'risk_snapshot', lambda d: dict(allow_add=False, cap_pct=0))
    assert not books.review_all()['errors']
    assert intent.trace(days[1])['rows'][0]['delta'] < 0
    close(2, volume=0)
    assert not books.review_all()['errors']
    r = intent.trace(days[1])['rows'][0]
    assert r['target'] == 0 and r['fill']['actual_pct'] > 0 and r['execution'] == '缺行情或停牌'


def test_intent_rejects_unsubstantiated_decisions(monkeypatch):
    import json
    from app.paper import intent
    f = dict(day='2026-12-01', policy=dict(profile={}, spec={}), positions=[],
             candidates=[dict(symbol=s, close=10) for s in 'ABC'])
    monkeypatch.setattr(intent.ChatClient, 'available', lambda self: (True, ''))
    async def respond(*args, **kwargs):
        return json.dumps(dict(items=[
            dict(symbol=s, action='买入', priority=1, evidence=[ref], reason='理由', invalid='条件')
            for s, ref in [('A','close'), ('B','symbol'), ('C','missing')]
        ]))
    monkeypatch.setattr(intent.ChatClient, 'complete', respond)
    votes = intent.assess(f)
    assert [votes[s]['action'] for s in 'ABC'] == ['买入','未评估','未评估']


def test_paper_skill_evidence_is_cross_book_mature_and_gated(panel, monkeypatch):
    import json
    from app.paper import skill_evolution as ev

    start = date(2026, 1, 1)
    days = [start + timedelta(days=i) for i in range(38)]
    monkeypatch.setattr(ev, '_quote', lambda s, d: {
        'close': 20 - (d - start).days, 'adj_factor': 1.0,
    })
    with connection() as c:
        for i, slot in enumerate((1, 3, 1, 0, 5)):
            fill = dict(symbol=str(i), delta=-100, status='已成交', reason='Agent 建议退出')
            report = dict(fills=[fill])
            if slot == 5:
                report['initial_seed'] = {'source': 'user_initial_seed'}
            c.execute('INSERT INTO paper_book_days(slot,day,title,lesson,report) VALUES(?,?,\'\',\'\',?)',
                      (slot, str(days[i]), json.dumps(report)))
    assert ev.context(days[7], days)['verified_experience'] == []
    context = ev.context(days[8], days)
    assert context['verified_experience'][0]['sources'] == [1, 3]
    assert context['verified_experience'][0]['sample_count'] == 3
    assert context['verified_experience'][0]['observed_through'] == str(days[7])
    proposal, = ev.status()['proposals']
    assert proposal['status'] == 'testing'
    ev.advance(days[9], days, days[10], {})
    assert ev.status()['active'] == ev.baseline().label
    assert ev.status()['releases'] == []
    with connection() as c:
        for i in range(ev.MIN_PAIRS):
            c.execute("INSERT INTO paper_skill_trials VALUES(?,?,?,'{}',?)",
                      (proposal['id'], str(days[8] + timedelta(days=i+1)),
                       (1, 3, 5)[i % 3], json.dumps({'edge_bps': 3})))
    ev.advance(days[36], days, days[37], {})
    ev.advance(days[36], days, days[37], {})
    published = ev.status()
    assert published['proposals'][0]['status'] == 'active'
    assert published['active'].endswith(proposal['version'])
    assert published['registry'].endswith(proposal['version'])
    event, = published['releases']
    assert event['action'] == 'publish'
    assert json.loads(event['detail'])['by'] == 'auto'
    assert ev.context(days[37], days)['decision_skill']['label'] == published['active']
    assert ev.rollback(proposal['id'], '撤销')['active'] == ev.baseline().label
    assert ev.status()['registry'] == ev.baseline().label
    ev.advance(days[36], days, days[37], {})
    assert [r['action'] for r in ev.status()['releases']] == ['rollback', 'publish']


def test_paper_skill_scores_real_simulated_fees(panel):
    from app.paper import skill_evolution as ev

    close, days = panel
    close(1)
    close(2)
    f = dict(policy=books.bindings()[1], total=10000, cash=10000, positions=[], day=str(days[0]))
    order = dict(delta=100, symbol='600000', name='测试标的')
    assert ev._score(f, [], days[1], days[2]) == 10000
    assert 9900 < ev._score(f, [order], days[1], days[2]) < 10000


def test_paper_skill_trial_freezes_both_arms_and_waits_for_horizon(panel, monkeypatch):
    import json
    from app.paper import intent, skill_evolution as ev

    _, days = panel
    days = [days[0] + timedelta(days=i) for i in range(12)]
    base = ev.baseline()
    with connection() as c:
        c.execute("INSERT INTO paper_skill_proposals(parent,version,day,body,evidence) VALUES(?,?,?,?,?)",
                  (base.label, 'test-b', str(days[0]), base.text + '\n测试', '[]'))
    f = dict(policy=books.bindings()[1], day=str(days[1]), cash=10000, total=10000, positions=[],
             candidates=[dict(symbol='A', close=10)], limit_pct=90, sector_cap=90,
             max_weight=30, due=True, count=3, risk={'allow_add': True}, min_amount=0, exits={},
             decision_skill=ev._block(base), verified_experience=[{'id': 'same-for-both'}])
    def before_open(deadline):
        assert isinstance(deadline, str)
        return True

    monkeypatch.setattr(intent, '_before_open', before_open)
    assess_calls = []

    def assess(challenger, _):
        assert challenger['decision_skill']['label'].endswith('test-b')
        assert challenger['verified_experience'] == f['verified_experience']
        assess_calls.append(challenger)
        return {'A': dict(action='观察', priority=1)}, {'model': 'same', 'late': False}

    monkeypatch.setattr(books, '_assess_book', assess)
    checkpoint = {1: (f, {'A': dict(action='买入', priority=1)}, {'model': 'same', 'late': False})}
    ev.advance(days[1], days, days[2], checkpoint)
    ev.advance(days[1], days, days[2], checkpoint)
    assert len(assess_calls) == 1
    with connection() as c:
        row, = c.execute('SELECT * FROM paper_skill_trials').fetchall()
        record = json.loads(row['frozen'])
        assert record['baseline'][0]['delta'] > 0 and record['challenger'][0]['delta'] == 0
        assert c.execute('SELECT COUNT(*) FROM paper_book_days').fetchone()[0] == 0
    monkeypatch.setattr(ev, '_score', lambda f, orders, execution, end: 10004 if not orders[0]['delta'] else 10000)
    ev.advance(days[6], days, days[7], {})
    assert ev.status()['proposals'][0]['gate']['pairs'] == 0
    ev.advance(days[7], days, days[8], {})
    assert ev.status()['proposals'][0]['gate']['mean_edge_bps'] == 4


def test_paper_skill_is_used_by_agent_but_memory_is_not_stock_evidence(monkeypatch):
    import json
    from app.paper import intent, skill_evolution as ev

    f = dict(day='2026-12-01', policy=dict(profile={}, spec={}), positions=[],
             candidates=[dict(symbol='A', close=10)], decision_skill=ev._block(ev.baseline()),
             verified_experience=[{'id': 'test', 'sample_count': 3}])
    monkeypatch.setattr(intent.ChatClient, 'available', lambda self: (True, ''))

    async def respond(self, prompt, content, **kwargs):
        assert ev.baseline().label in prompt
        assert json.loads(content)['historical_experience'] == f['verified_experience']
        return {'items': [dict(symbol='A', action='买入', priority=1,
                               reason='测试', invalid='测试', evidence=['historical_experience'])]}

    monkeypatch.setattr(intent.ChatClient, 'complete_json', respond)
    assert intent.assess(f)['A']['action'] == '未评估'


def test_intent_accepts_nested_evidence_paths(monkeypatch):
    """The model names nested fields with dots; the validator must resolve them.

    The first real close after the truncation fix still recorded 未评估 for all
    three stocks because every ``quote.close``-style reference was rejected.
    """
    import json
    from app.paper import intent

    position = dict(symbol='A', name='甲', price=10.1, market_value=10100, shares=1000,
                    avg_cost=10.0, entry_day='2026-11-30', industry='银行')
    f = dict(day='2026-12-01', policy=dict(profile={}, spec={}), exits={}, due=False,
             candidates=[], positions=[position], total=100000, limit_pct=90,
             max_weight=30, sector_cap=0, count=3, min_amount=0,
             risk={'allow_add': True},
             held_quotes={'A': dict(open=9.9, high=10.2, low=9.8, close=10.1,
                                    pre_close=9.9, volume=1, amount=2)})
    monkeypatch.setattr(intent.ChatClient, 'available', lambda self: (True, ''))

    async def respond(*args, **kwargs):
        return json.dumps(dict(items=[dict(
            symbol='A', action='持有', priority=1, reason='理由', invalid='条件',
            evidence=['quote.close', 'position.avg_cost'])]))
    monkeypatch.setattr(intent.ChatClient, 'complete', respond)
    assert intent.assess(f)['A']['action'] == '持有'

    async def respond_missing(*args, **kwargs):
        return json.dumps(dict(items=[dict(
            symbol='A', action='持有', priority=1, reason='理由', invalid='条件',
            evidence=['quote.close', 'quote.missing'])]))
    monkeypatch.setattr(intent.ChatClient, 'complete', respond_missing)
    assert intent.assess(f)['A']['action'] == '未评估'


def test_evidence_paths_resolve_nested_fields():
    from app.paper import intent
    row = dict(symbol='A', name='甲', rank=1, held=False, close=10,
               quote=dict(open=9.9, close=10, missing=None))
    assert intent._has_evidence(row, 'close')
    assert intent._has_evidence(row, 'quote.close')
    assert intent._has_evidence(row, 'quote')            # 整块引用，里面有值即可
    assert not intent._has_evidence(row, 'quote.missing')
    assert not intent._has_evidence(row, 'quote..close')
    assert not intent._has_evidence(row, 'symbol')       # 元数据不算证据
    assert not intent._has_evidence(row, 'a.b.c.d.e')    # 路径过深
    assert not intent._has_evidence(row, '')


def test_intent_retries_a_truncated_reply_with_a_bigger_budget(monkeypatch):
    """A reply clipped at ``max_tokens`` is retried, not recorded as 未评估.

    The real 2026-12-02 close failed exactly here: 3 incumbents needed ~2 900
    completion tokens (reasoning included), the old 3 000 cap clipped the JSON,
    and ``complete()`` parsed the fragment with ``json.loads``.
    """
    import json
    from app.paper import intent
    f = dict(day='2026-12-01', policy=dict(profile={}, spec={}), positions=[],
             candidates=[dict(symbol=s, close=10) for s in 'ABC'])
    monkeypatch.setattr(intent.ChatClient, 'available', lambda self: (True, ''))
    budgets = []

    async def respond(self, *args, **kwargs):
        budgets.append(kwargs['max_tokens'])
        if len(budgets) == 1:
            self.last_finish_reason = 'length'
            return '{"items":[{"symbol":"A","action":"买'
        self.last_finish_reason = 'stop'
        return json.dumps(dict(items=[
            dict(symbol=s, action='买入', priority=1, evidence=['close'], reason='理由', invalid='条件')
            for s in 'ABC']))

    monkeypatch.setattr(intent.ChatClient, 'complete', respond)
    votes = intent.assess(f)
    assert [votes[s]['action'] for s in 'ABC'] == ['买入'] * 3
    assert budgets[0] == intent.batch_tokens(3) >= intent.MIN_BATCH_TOKENS
    assert budgets[1] > budgets[0]


def test_intent_parses_a_fenced_reply_with_prose(monkeypatch):
    import json
    from app.paper import intent
    f = dict(day='2026-12-01', policy=dict(profile={}, spec={}), positions=[],
             candidates=[dict(symbol=s, close=10) for s in 'AB'])
    monkeypatch.setattr(intent.ChatClient, 'available', lambda self: (True, ''))

    async def respond(*args, **kwargs):
        body = json.dumps(dict(items=[
            dict(symbol=s, action='观察', priority=2, evidence=['close'], reason='理由', invalid='条件')
            for s in 'AB']))
        return '好的，评估如下：\n```json\n' + body + '\n```'

    monkeypatch.setattr(intent.ChatClient, 'complete', respond)
    votes = intent.assess(f)
    assert [votes[s]['action'] for s in 'AB'] == ['观察', '观察']


def test_intent_one_failed_batch_does_not_block_the_next(monkeypatch):
    import json
    from app.agents.llm import LLMError
    from app.paper import intent
    f = dict(day='2026-12-01', policy=dict(profile={}, spec={}), positions=[],
             candidates=[dict(symbol=s, close=10) for s in 'ABCDEFGHI'])
    monkeypatch.setattr(intent.ChatClient, 'available', lambda self: (True, ''))
    calls = []

    async def respond(self, *args, **kwargs):
        calls.append(len(json.loads(args[1])['evidence']))
        if len(calls) == 1:
            raise LLMError('模型没有返回合法 JSON')
        return json.dumps(dict(items=[
            dict(symbol='I', action='买入', priority=1, evidence=['close'], reason='理由', invalid='条件')]))

    monkeypatch.setattr(intent.ChatClient, 'complete', respond)
    votes = intent.assess(f)
    assert calls == [8, 1]
    assert [votes[s]['action'] for s in 'ABCDEFGH'] == ['未评估'] * 8
    assert votes['A']['reason'].startswith('模型调用或输出失败')
    assert votes['I']['action'] == '买入'


def test_four_arm_trial_is_paired_independent_and_idempotent(panel, monkeypatch):
    import json
    from app.paper import intent, intent_trial

    close, days = panel
    monkeypatch.setattr(books, 'risk_snapshot', lambda d: dict(cap_pct=0, allow_add=False))
    monkeypatch.setattr(books, 'candidates', lambda *a: [dict(symbol='600000', name='测试', close=10)])
    calls = []

    def assess(f):
        calls.append(f['day'])
        with connection() as c:
            c.execute('BEGIN IMMEDIATE')
        return {s: dict(action='观察', priority=1, reason='测试', invalid='测试', evidence=['close'])
                for s in intent.universe(f)}

    monkeypatch.setattr(intent, 'assess', assess)
    assert not books.review_all()['errors']
    assert not books.review_all()['errors']
    assert calls == [str(days[0])] * 3  # 三本账各评一次；四组对照复用第 1 本账的判定
    close(1)
    assert not books.review_all()['errors']
    assert not books.history(1)[0]['positions']
    with connection() as c:
        reports = [json.loads(r[0]) for r in c.execute('SELECT report FROM paper_intent_trial_days ORDER BY day')]
    first, second = reports
    assert len({s['total'] for s in first['arms'].values()}) == 1
    assert {arm for arm, s in first['arms'].items() if any(o['delta'] for o in s['orders'])} == {'fixed_rank'}
    assert {arm for arm, s in second['arms'].items() if s['positions']} == {'fixed_rank'}
    result = intent_trial.status()
    assert result['status'] == 'collecting' and result['sessions'] == 2
    assert result['fill_reconciliation_mismatches'] == result['plan_replay_mismatches'] == 0
    assert result['fully_assessed_paired_sessions'] == 1
    assert result['metrics']['fixed_rank']['fills'] == 1
    assert result['contrasts']['agent_at_fixed']['mean_exposure_pct_difference_pp'] < 0


def test_trial_fixed_budget_preserves_non_budget_veto():
    from app.paper.intent_trial import _fixed_input

    f = dict(policy=dict(cash_floor_pct=10, spec={'limit_pct': 95}), limit_pct=0)
    for risk, expected in [
        (dict(cap_pct=0, allow_add=False), True),
        (dict(cap_pct=0, allow_add=False, gate_status='closed'), False),
        (dict(cap_pct=None, allow_add=False), False),
    ]:
        fixed = _fixed_input(dict(f, risk=risk))
        assert fixed['risk']['allow_add'] is expected
        assert fixed['limit_pct'] == 90


def test_trial_agent_votes_follow_each_arms_own_positions(monkeypatch):
    from app.paper import intent, intent_trial

    base = dict(day='2024-06-03', policy=dict(profile={}, spec={}),
                candidates=[dict(symbol='A', close=10)], positions=[], exits={},
                risk=dict(allow_add=True), total=10_000, min_amount=0, due=True,
                count=1, sector_cap=0, max_weight=100, limit_pct=80)
    holding = dict(symbol='A', name='A', price=10, market_value=1000, shares=100)
    report = dict(next_day='2024-06-04', arms={
        arm: dict(decision_input=dict(base, positions=[holding] if arm == 'fixed_agent' else []))
        for arm in intent_trial.ARMS
    })
    monkeypatch.setattr(intent, '_before_open', lambda _: True)
    calls = []

    def assess(f):
        held = bool(f['positions'])
        calls.append(held)
        return {'A': dict(action='退出' if held else '买入', priority=1)}

    monkeypatch.setattr(intent, 'assess', assess)
    arms = intent_trial._decide(report)['arms']
    assert calls == [False, True]
    assert arms['dynamic_agent']['orders'][0]['delta'] > 0
    assert arms['fixed_agent']['orders'][0]['delta'] == -100
