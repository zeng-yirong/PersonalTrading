"""Frozen market-budget tournament. Research files only, no new production grades."""
from collections import Counter
from datetime import date, timedelta
import json
from pathlib import Path
from statistics import median, mean

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "budget-stability-2026-12-02"
WINDOWS = [(date(y,12,1), date(y+1,11,30) if y < 2025 else date(2026,12,1))
           for y in range(2022,2026)]
WEIGHTS = {
    "v4":dict(trend=.40,breadth=.15,liquidity=.30,sentiment=.05,risk=.10),
    "v5":dict(trend=.25,breadth=.15,liquidity=.40,sentiment=.10,risk=.10),
}
WEIGHTS["mix"] = {k:(v+WEIGHTS["v5"][k])/2 for k,v in WEIGHTS["v4"].items()}
CANDIDATES = [k+s for k in WEIGHTS for s in ("","_2d")]


def quantile(values, q):
    x = sorted(values)
    i = (len(x)-1)*q
    j = int(i)
    return x[j]+(x[min(j+1,len(x)-1)]-x[j])*(i-j)


def metrics(phases, k):
    ret = [p[k]["ret"] for p in phases]
    r, tail, dd = median(ret), quantile(ret,.2), median(p[k]["dd"] for p in phases)
    return dict(ret=r, p20=tail, dd=dd, spread=max(ret)-min(ret),
                exp=median(p[k]["exp"] for p in phases), score=(r+tail+dd)/2)


def aggregate(rows, k, base=None, only=None):
    groups = {}
    for row in rows:
        n = row["n"]
        if only is not None and n!=only:
            continue
        m = metrics(row["phases"],k)
        if base:
            b = metrics(row["phases"],base)
            m = {key:v-b[key] for key,v in m.items()}
        groups.setdefault(n,[]).append(m)
    return {key:mean(median(x[key] for x in group) for group in groups.values()) for key in m}


def replay(start,end,lib,champ=None):
    from audit_v4_timing import (ScreenQuery, budget, data, engine, features,
                                 fingerprint, horizon, match, panel, spec)
    assert all(WEIGHTS[k] == budget.VERSION_WEIGHTS["market_"+k] for k in ("v4","v5"))
    keys = list(dict.fromkeys([champ,"v4"])) if champ else CANDIDATES
    profiles = {k.split("_")[0]:WEIGHTS[k.split("_")[0]] for k in keys}
    days = panel.get_trade_days(start,end)
    warm = panel.get_trade_days(start-timedelta(days=30),days[0]-timedelta(days=1))[-2:]
    assert len(warm)==2
    seq = warm + days
    cfg = {s["id"]:horizon.params_for(s["horizon"],s["params"]) for s in lib}
    schedule = {n:[engine.schedule(days[i:],n) for i in range(n)]
                for n in {p["rebalance"] for p in cfg.values()}}
    signals = sorted({d for phases in schedule.values() for dates in phases for d in dates})
    rows = []
    with panel.session(read_only=True) as conn:
        conn.execute("SET threads=4")
        conn.execute("SET enable_progress_bar=false")
        print(start,"budgets",flush=True)
        raw = budget.historical_many(conn,seq,profiles,budget.CAPS["market_v4"])
        gaps = {k:[str(d) for d,b in bs.items() if b["state"]=="unavailable"] for k,bs in raw.items()}
        print("gaps",gaps,flush=True)
        # Do not optimize on unavailable-as-cash years.
        if any(gaps.values()):
            raise ValueError(gaps)
        series = {}
        for k in keys:
            bs = raw[k.split("_")[0]]
            series[k] = {d:{"cap_pct":min(bs[d]["cap_pct"],bs[seq[i-1]]["cap_pct"])
                            if k.endswith("_2d") else bs[d]["cap_pct"]} for i,d in enumerate(seq) if i}
        if champ:
            series["lag"] = {d:series[champ][seq[i-1]] for i,d in enumerate(seq) if i>=2}
        for cap in (50,100):
            series[f"fix{cap}"] = budget.fixed(signals,cap)
        print(start,"building features",flush=True)
        features.build(conn,signals,end)
        bench = dict(conn.execute("SELECT trade_date,close FROM index_daily WHERE ts_code='000300.SH' "
                                  "AND trade_date BETWEEN ? AND ? AND close>0",[start,end]).fetchall())
        assert all(d in bench for d in days)
        for s in lib:
            query = ScreenQuery.from_dict(s["query"])
            spec._reject_unsupported(query)
            settings = spec.Spec(query,start,end,**cfg[s["id"]],budget_mode="market_v4")
            all_picks = features.select_picks(conn,query,settings.top_n)
            names = {p["symbol"]:p["ts_code"] for ps in all_picks.values() for p in ps}
            bars = data.load_bars(conn,names,days[0],days[-1])
            limits = data.load_limits(conn,names.values(),days[0],days[-1])
            phases = []
            for dates in schedule[settings.rebalance]:
                picks = {d:all_picks.get(d,[]) for d in dates}
                def run(bs):
                    m = engine.simulate(settings,days,picks,bars,limits,bench,[],bs)["metrics"]
                    return dict(ret=m["total_return_pct"],dd=m["max_drawdown_pct"],exp=m["exposure_pct"])
                p = {k:run(bs) for k,bs in series.items()}
                if champ:
                    p["matched"] = match(lambda c:run(budget.fixed(dates,c)),p["fix100"],p[champ]["exp"])
                phases.append(p)
            rows.append(dict(id=s["id"],name=s["name"],n=settings.rebalance,phases=phases))
            if len(rows)%15==0:
                print(end,len(rows),flush=True)
    return dict(window=fingerprint.window(start,end),days=len(days),champ=champ,
                caps={k:dict(Counter(bs[d]["cap_pct"] for d in signals)) for k,bs in series.items()},
                strategies=rows)


def save(name, obj):
    (OUT/name).write_text(json.dumps(obj,ensure_ascii=False,separators=(",",":")),encoding="utf8")


def main():
    from audit_v4_timing import stability
    OUT.mkdir(exist_ok=True,parents=True)
    lib = stability.population(include_templates=False)
    train = []
    for start,end in WINDOWS[:3]:
        result = replay(start,end,lib)
        save(f"{end}.json",result)
        train.append({k:aggregate(result["strategies"],k,"v4")["score"] for k in CANDIDATES})
    # Tie-break: better worst training year, then candidate order (incumbent first).
    champ = max(CANDIDATES,key=lambda k:(median(t[k] for t in train),min(t[k] for t in train)))
    save("selection.json",dict(weights=WEIGHTS,training=train,champ=champ))
    print("frozen winner",champ,train,flush=True)
    start,end = WINDOWS[-1]
    save(f"{end}.json",replay(start,end,lib,champ))
    print("finished validation",end,flush=True)


if __name__=="__main__":
    main()
