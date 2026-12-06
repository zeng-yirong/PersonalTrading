"""每日采集脚本的选标的与进度逻辑。"""

from __future__ import annotations

from app.agents import collection
from app.config import settings
from app.db import init_db


def test_choose_symbols_skips_today_and_prefers_less_used(monkeypatch):
    monkeypatch.setattr(collection, "existing_today", lambda day=None: {"B"})
    monkeypatch.setattr(collection, "run_counts", lambda: {"A": 5, "B": 0, "C": 1})

    assert collection.choose_symbols(["A", "B", "C"], per_day=2) == ["C", "A"]


def test_choose_symbols_returns_empty_when_all_done(monkeypatch):
    monkeypatch.setattr(collection, "existing_today", lambda day=None: {"A", "B"})
    monkeypatch.setattr(collection, "run_counts", lambda: {})

    assert collection.choose_symbols(["A", "B"], per_day=3) == []


def test_manual_progress_is_empty_on_a_fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()

    result = collection.manual_progress()
    assert result["days"] == 0
    assert result["judged"] == 0
    assert result["ready"] is False
    assert collection.today_advice_exists() is False
