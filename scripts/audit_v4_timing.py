"""Paired timing diagnostic. Reads the panel; never replaces production grades."""
import argparse
from collections import Counter
from datetime import date, timedelta
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.backtest import budget, data, engine, features, spec
from app.data import fingerprint, store as panel
from app.screener.query import ScreenQuery
from app.strategy import horizon, stability


def match(run, full, target):
    """Ex-post constant cap targeting the same mean actual invested ratio, not a trading rule."""
    lo, hi = 0., 100.
    best = full
    cap = min(100., 100 * target / full["exp"]) if full["exp"] else 0.
    for _ in range(10):
        if abs(best["exp"] - target) <= .15:
            break
        m = run(cap)
        if abs(m["exp"] - target) < abs(best["exp"] - target):
            best = m
        if m["exp"] < target:
            lo = cap
        else:
            hi = cap
        est = cap + (target - m["exp"]) * 100 / max(full["exp"], 1.)
        cap = est if lo + .01 < est < hi - .01 else (lo+hi)/2
    return best


def index_run(days, quotes, targets):
    """Frictionless HS300 price-index proxy, fills at next open, marks daily closes."""
    shares, cash, peak, dd, exposures = 0., 1., 1., 0., []
    for day in days:
        op, cl = quotes[day]
        if day in targets:
            nav = cash + shares * op
            shares = nav * targets[day] / 100 / op
            cash = nav * (1-targets[day]/100)
        nav = cash + shares*cl
        peak = max(peak, nav)
        dd = min(dd, nav/peak-1)
        exposures.append(shares*cl/nav)
    return dict(ret=100*(nav-1), dd=100*dd, exp=100*sum(exposures)/len(exposures))


def audit(start, end, out):
    lib = stability.population(include_templates=False)
    days = panel.get_trade_days(start, end)
    prev = panel.get_trade_days(start-timedelta(days=20), days[0]-timedelta(days=1))[-1]
    prior = dict(zip(days, [prev]+days[:-1]))
    ix = {day:i for i, day in enumerate(days)}
    cfg = {s["id"]: horizon.params_for(s["horizon"], s["params"]) for s in lib}
    schedules = {n:[engine.schedule(days[i:], n) for i in range(n)] for n in {p["rebalance"] for p in cfg.values()}}
    signals = sorted({d for group in schedules.values() for ds in group for d in ds})
    rows, index = [], {}
    with panel.session(read_only=True) as conn:
        conn.execute("SET threads=4")
        conn.execute("SET enable_progress_bar=false")
        print(start, "computing budgets", flush=True)
        v4 = budget.historical(conn, sorted(set(signals) | {prior[d] for d in signals}), "market_v4")
        assert all(b["state"] != "unavailable" for b in v4.values())
        delayed = {d:v4[prior[d]] for d in signals}
        quotes = {d:(o,c) for d,o,c in conn.execute(
            "SELECT trade_date,open,close FROM index_daily WHERE ts_code='000300.SH' "
            "AND trade_date BETWEEN ? AND ? AND open>0 AND close>0", [start,end]).fetchall()}
        assert all(d in quotes for d in days)
        bench = {d:quotes[d][1] for d in days}
        for n, phases in schedules.items():
            index[n] = []
            for dates in phases:
                fills = [days[ix[d]+1] for d in dates]
                def constant(cap):
                    return index_run(days, quotes, dict.fromkeys(fills,cap))
                active = index_run(days, quotes, {f:v4[d]["cap_pct"] for d,f in zip(dates,fills)})
                full = constant(100.)
                index[n].append(dict(v4=active, full=full, matched=match(constant,full,active["exp"])))
        print(start, "building features", flush=True)
        features.build(conn, signals, end)
        for s in lib:
            query = ScreenQuery.from_dict(s["query"])
            spec._reject_unsupported(query)
            settings = spec.Spec(query,start,end,**cfg[s["id"]],budget_mode="market_v4")
            raw = features.select_picks(conn,query,settings.top_n)
            names = {p["symbol"]:p["ts_code"] for ps in raw.values() for p in ps}
            bars = data.load_bars(conn,names,days[0],days[-1])
            limits = data.load_limits(conn,names.values(),days[0],days[-1])
            phases = []
            for dates in schedules[settings.rebalance]:
                picks = {d:raw.get(d,[]) for d in dates}
                def run(bs):
                    m = engine.simulate(settings,days,picks,bars,limits,bench,[],bs)["metrics"]
                    return dict(ret=m["total_return_pct"],dd=m["max_drawdown_pct"],exp=m["exposure_pct"],
                                fees=m["fees"],trades=m["trades"])
                def constant(cap):
                    return run(budget.fixed(dates,cap))
                active, full = run(v4), constant(100.)
                phases.append(dict(v4=active,full=full,matched=match(constant,full,active["exp"]),
                                   lag=run(delayed)))
            rows.append(dict(id=s["id"],name=s["name"],n=settings.rebalance,phases=phases))
            if len(rows)%15==0:
                print(start, len(rows), "/", len(lib), flush=True)
    out.mkdir(parents=True,exist_ok=True)
    report = dict(window=fingerprint.window(start,end), days=len(days), index=index, strategies=rows,
                  caps=dict(Counter(v4[d]["cap_pct"] for d in signals)))
    (out/f"{end}.json").write_text(json.dumps(report,ensure_ascii=False,indent=1),encoding="utf-8")
    print("saved",end,flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("start",type=date.fromisoformat)
    p.add_argument("end",type=date.fromisoformat)
    p.add_argument("out",type=Path)
    a = p.parse_args()
    audit(a.start,a.end,a.out)
