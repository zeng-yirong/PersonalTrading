from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace

import pytest

from app.config import settings
from app.paper import budget_pilot as pilot
from app.paper.service import PaperError


def snap(cap, state="open"):
    return dict(cap_pct=cap, state=state, reasons=[])


def test_fast_cut_slow_raise_and_fail_closed():
    assert pilot.two_day(snap(100), snap(50), {})["cap_pct"] == 50
    assert pilot.two_day(snap(0), snap(100), {})["state"] == "closed"
    assert pilot.two_day(snap(100), snap(100), {})["allow_add"]
    assert not pilot.two_day(snap(100), snap(100), {"gate_status":"closed"})["allow_add"]
    with pytest.raises(PaperError, match="数据不足"):
        pilot.two_day(snap(100), snap(0, "unavailable"), {})


def test_pair_uses_same_candidates_and_freezes_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path/"pilot.db"))
    days = [date(2026,12,i) for i in range(1,5)]
    ref = {**snap(100), "version":pilot.CONTROL}
    policy = dict(id=1, name="test", horizon="short", spec={"params":{"rebalance":3}}, profile={})

    @contextmanager
    def panel(**_kwargs):
        yield SimpleNamespace(execute=lambda _sql, ds: SimpleNamespace(
            fetchall=lambda: [(d,100) for d in ds]))

    calls = []
    def simulate(prev, policy, day, days, risk, *, frozen_rows=None, capture=False):
        calls.append((prev, policy, day, risk["cap_pct"], frozen_rows))
        state = dict(total=100, cash=80, pnl=0, risk=risk, orders=[{"delta":100}], fills=[], note="")
        if capture:
            state["decision_input"] = {"candidates":[{"symbol":"600001"}]}
        return state

    monkeypatch.setattr(pilot.store, "session", panel)
    monkeypatch.setattr(pilot.budget, "historical", lambda _c, ds, _v: {
        ds[0]:snap(50), ds[1]:snap(100)})
    monkeypatch.setattr(pilot.books, "simulate", simulate)
    monkeypatch.setattr(pilot, "_plan_window", lambda *args: (True, False))
    assert "reason" in pilot.advance(days[1], days, reference=ref, policy=policy)
    assert not calls and not pilot.recent()
    monkeypatch.setattr(pilot, "_plan_window", lambda *args: (True, True))
    assert pilot.advance(days[1], days, reference=ref, policy=policy)["start"]
    assert [c[3] for c in calls] == [100,50]
    assert calls[1][-1] == [{"symbol":"600001"}]
    assert "reason" in pilot.advance(days[1], days, reference=ref)
    monkeypatch.setattr(pilot, "_plan_window", lambda *args: (True, False))
    assert not pilot.advance(days[2], days, reference=ref, policy={"id":2})["start"]
    assert calls[2][0] and calls[2][1]["id"] == calls[3][1]["id"] == 1
    latest = pilot.recent()[0]
    assert latest["policy"]["id"] == 1 and not latest["plan_on_time"]
    assert latest[pilot.CONTROL]["orders"] == latest[pilot.CHALLENGER]["orders"] == []
    assert pilot.summaries([latest])[0][pilot.CHALLENGER]["actual_pct"] == 20
