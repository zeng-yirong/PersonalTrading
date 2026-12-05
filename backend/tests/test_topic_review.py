"""Topic-level review: benchmark T+5/T+20, and its link into memory."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.agents import memory
from app.config import settings
from app.db import connection, init_db
from app.topic import review


@pytest.fixture()
def app_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "personal.db"))
    init_db()


def test_topic_review_judges_and_feeds_for_topic(app_db, monkeypatch):
    day = date(2026, 11, 20)
    days = [day + timedelta(days=index) for index in range(30)]
    prices = {item: 100.0 + index for index, item in enumerate(days)}
    monkeypatch.setattr(review.store, "get_trade_days", lambda: days)
    monkeypatch.setattr(review, "_benchmark_on", lambda item: prices.get(item))

    with connection() as conn:
        conn.execute(
            "INSERT INTO topic_reports(topic, title, scope, verdict, confidence, model, as_of, "
            "payload_json, markdown, created_at) VALUES('白酒行业还能拿吗', '白酒缩圈', '行业', "
            "'看多', 60, 'fake', '2026-11-20', '{}', '', '2026-11-20T18:00:00+08:00')"
        )

    result = review.refresh()
    assert result["written"] == 1

    with connection() as conn:
        row = conn.execute("SELECT * FROM topic_reviews").fetchone()
    assert row["d5_return"] == pytest.approx(5.0)
    assert row["d20_return"] == pytest.approx(20.0)
    assert row["outcome"] == "正确"

    items = memory.for_topic("白酒", as_of="2026-12-20")
    assert items[0]["outcome"] == "正确"
    assert review.status()["correct"] == 1


def test_topic_review_marks_pending_when_future_missing(app_db, monkeypatch):
    day = date(2026, 11, 20)
    days = [day + timedelta(days=index) for index in range(20)]
    monkeypatch.setattr(review.store, "get_trade_days", lambda: days)
    monkeypatch.setattr(review, "_benchmark_on", lambda item: 100.0)
    with connection() as conn:
        conn.execute(
            "INSERT INTO topic_reports(topic, title, scope, verdict, confidence, model, as_of, "
            "payload_json, markdown, created_at) VALUES('银行', '银行', '行业', '看空', 50, "
            "'fake', '2026-11-20', '{}', '', '2026-11-20T18:00:00+08:00')"
        )
    result = review.refresh()
    assert result["written"] == 1
    assert result["pending"] == 1
