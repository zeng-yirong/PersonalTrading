"""End-to-end checkpoints against isolated SQLite and DuckDB files."""
from datetime import date, timedelta

import pytest

from app.agents import memory
from app.config import settings
from app.data import store
from app.db import init_db
from app.paper import books, service


@pytest.fixture
def panel(tmp_path, monkeypatch):
    monkeypatch.setattr(books, 'risk_snapshot', lambda d: dict(as_of=str(d), allow_add=True, cap_pct=100))
    monkeypatch.setattr(settings, 'market_db_path', str(tmp_path / 'panel.duckdb'))
    monkeypatch.setattr(settings, 'database_path', str(tmp_path / 'test.sqlite'))
    init_db()
    store.init_schema()
    start = date(2024, 6, 3)
    days = [start + timedelta(days=i) for i in range(5)]
    store.upsert_calendar([(d, True) for d in days], 'test')
    store.upsert_symbols([{'symbol':'600000', 'name':'测试标的'}])
    def close(i, volume=10000):
        store.upsert_daily([dict(symbol='600000', trade_date=days[i], close=10, volume=volume)], 'test')
    close(0)
    return close, days


def test_books_daily_cycle(panel, monkeypatch):
    close, days = panel
    monkeypatch.setattr(books, 'candidates', lambda *args: [dict(symbol='600000', name='测试标的', close=10)])
    service.trade('600000','buy',shares=100)
    initial = books.dashboard()['books']
    assert len(initial) == 6 and len({b['name'] for b in initial}) == 6
    assert initial[0]['positions'][0]['shares'] == 100
    assert not books.review_all()['errors']
    assert not books.review_all()['errors']
    d1 = books.history(1)[0]
    assert not d1['fills'] and d1['orders'][0]['delta'] > 0
    assert d1['next_day'] == str(days[1])
    assert d1['skill'] == 'portfolio-decision@v0.1'
    assert '归因' in d1['lesson'] and d1['attribution']['drivers']
    assert len(books.history(1)) == 1
    assert len(memory.search('组合复盘')) == 6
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
    assert len(memory.search('组合复盘', as_of=str(days[0]))) == 6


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
    assert books.dashboard()['books'][3]['error'] and not books.history(3)
    monkeypatch.setattr(books, 'candidates', lambda *args: [])
    assert not books.review_all()['errors']
    assert all(len(books.history(i)) == 1 for i in range(6))
    assert not books.dashboard()['books'][3]['error']


def test_reset_clears_only_the_manual_book(panel, monkeypatch):
    monkeypatch.setattr(books, 'candidates', lambda *args: [])
    service.trade('600000', 'buy', shares=100)
    assert not books.review_all()['errors']
    assert len(books.history(0)) == 1
    assert len(memory.search('组合复盘')) == 6

    service.reset()

    # 手动账户与它的快照/记忆一起清空，1–5 号策略组合保留自己的成绩。
    assert books.history(0) == []
    assert all(len(books.history(i)) == 1 for i in range(1, 6))
    assert len(memory.search('组合复盘')) == 5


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
    assert all(books.history(i)[0]['skill'] for i in range(1, 6))
