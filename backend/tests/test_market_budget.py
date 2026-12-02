from datetime import date

import duckdb

from app.backtest import budget


def test_two_day_confirmation_uses_calendar_not_previous_signal(monkeypatch):
    fri, mon, tue, wed, thu = [date(2026, 11, d) for d in (20, 23, 24, 25, 26)]
    caps = {fri: 50, tue: 100, wed: 0, thu: 100}
    calls = []

    def raw(_conn, days, profiles, _caps):
        calls.extend(days)
        return {v: {d: dict(version=v, as_of=d.isoformat(), cap_pct=caps[d],
                            state={50:"selective", 100:"open", 0:"closed"}[caps[d]],
                            reasons=[]) for d in days} for v in profiles}

    monkeypatch.setattr(budget, "_raw_historical", raw)
    with duckdb.connect() as conn:
        conn.execute("CREATE TABLE calendar(cal_date DATE, is_open BOOLEAN)")
        conn.executemany("INSERT INTO calendar VALUES (?, ?)",
                         [(d, d != mon) for d in (fri, mon, tue, wed, thu)])
        confirmed = budget.historical(conn, [thu, tue])

    assert calls == [fri, tue, wed, thu]
    assert list(confirmed) == [tue, thu]
    assert [confirmed[d]["raw_caps"] for d in confirmed] == [[50,100], [0,100]]
    assert [confirmed[d]["cap_pct"] for d in confirmed] == [50, 0]


def test_confirmation_missing_prior_fails_closed_without_hiding_todays_veto():
    raw = dict(state="open", cap_pct=100, reasons=[])
    assert budget.confirm_v5(raw, None)["state"] == "unavailable"
    assert budget.confirm_v5(dict(raw, state="closed", cap_pct=0), None)["state"] == "closed"
    assert budget.confirm_v5(raw, raw)["cap_pct"] == 100
