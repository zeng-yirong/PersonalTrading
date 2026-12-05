"""Read-only, paired whole-library replay. Run from the repository root."""
import argparse
from collections import Counter
from datetime import date, timedelta
import json
from pathlib import Path
from statistics import mean, median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.backtest import budget, data, engine, features, spec
from app.data import fingerprint, store as panel
from app.overall import gate
from app.screener.query import ScreenQuery
from app.strategy import horizon, store

KEYS = ("trend", "breadth", "liquidity", "sentiment", "risk")
PROFILES = {k: dict(zip(KEYS, [v/100 for v in values])) for k, values in {
    "v2": (30, 20, 15, 15, 20),
    "balanced": (20, 20, 20, 20, 20),
    "trend_breadth": (40, 25, 10, 10, 15),
    "defensive": (20, 20, 15, 10, 35),
    "participation": (20, 30, 20, 20, 10),
}.items()}
METRICS = ("total_return_pct", "max_drawdown_pct", "exposure_pct", "fees", "trades", "sharpe")


def add_pe(conn, dates):
    """Offline-only expensive field: match snapshot's PERCENT_RANK on latest non-null PE."""
    for day in dates:
        conn.execute("""
            UPDATE bt_feat AS f SET pe_pct_3y = p.pct FROM (
              SELECT symbol, round(100 * percent_rank() OVER (PARTITION BY symbol ORDER BY pe_ttm),2) pct
              FROM daily_basic WHERE trade_date BETWEEN ? AND ? AND pe_ttm IS NOT NULL
              QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY trade_date DESC)=1
            ) p WHERE f.symbol=p.symbol AND f.trade_date=?
        """, [day-timedelta(days=1095), day, day])


def run_window(conn, lib, start, end, profiles, match_to=None, legacy_v1=False, *,
               metric_keys=METRICS, caps=None, series_keys=()):
    days = panel.get_trade_days(start, end)
    configs = {s["id"]: horizon.params_for(s["horizon"], s["params"]) for s in lib}
    schedules = {p["rebalance"]: engine.schedule(days, p["rebalance"]) for p in configs.values()}
    signals = sorted(set().union(*schedules.values()))
    print(start, end, "signal dates", len(signals), flush=True)
    budgets = budget.historical_many(conn, signals, profiles, caps or budget.CAPS["market_v2"])
    if legacy_v1:
        budgets["v1"] = {d: {**b, "version": "v1", "cap_pct": 80 if b["state"] == "open" else b["cap_pct"]}
                         for d, b in budgets["v2"].items()}
    budgets["fixed100"] = budget.fixed(signals, 100)
    coverage = {k: dict(Counter(b["state"] for b in bs.values())) for k, bs in budgets.items()}
    print("market states", coverage, flush=True)
    features.build(conn, signals, end)
    pe_days = set()
    for s in lib:
        if "pe_pct_3y" in json.dumps(s["query"]):
            pe_days.update(schedules[configs[s["id"]]["rebalance"]])
    add_pe(conn, sorted(pe_days))
    bench = data.load_benchmark(conn, "000300.SH", days)
    rows = []
    for s in lib:
        conf = configs[s["id"]]
        query = ScreenQuery.from_dict(s["query"])
        settings = spec.Spec(query, start, end, **conf, empty_signal_policy="rebalance")
        schedule = schedules[settings.rebalance]
        raw = features.select_picks(conn, query, settings.top_n)
        picks = {d: raw.get(d, []) for d in schedule}
        names = {p["symbol"]: p["ts_code"] for group in picks.values() for p in group}
        bars = data.load_bars(conn, names, days[0], days[-1])
        limits = data.load_limits(conn, set(names.values()), days[0], days[-1])
        results = {}
        series = {}
        for k, bs in budgets.items():
            sim = engine.simulate(settings, days, picks, bars, limits, bench, [], bs)
            met = sim["metrics"]
            results[k] = met if metric_keys is None else {m: met[m] for m in metric_keys}
            if k in series_keys:
                series[k] = {
                    "nav": sim.get("nav") or [],
                    "periods": sim.get("periods") or [],
                }
        if match_to:
            # Diagnostic only, NOT part of selection. Scale v2's exposure down;
            # never exceed 100% and preserve each historical zero signal.
            target = results[match_to]["exposure_pct"]
            best, scale = results["v2"], 1.
            lo, hi = 0., 1.
            for _ in range(10):
                if abs(best["exposure_pct"]-target) < .05 or target >= results["v2"]["exposure_pct"]:
                    break
                mid = (lo+hi)/2
                bs = {d: {**budgets["v2"][d], "cap_pct": budgets["v2"][d]["cap_pct"]*mid} for d in schedule}
                trial = engine.simulate(settings, days, picks, bars, limits, bench, [], bs)["metrics"]
                if abs(trial["exposure_pct"]-target) < abs(best["exposure_pct"]-target):
                    best, scale = trial, mid
                if trial["exposure_pct"] < target:
                    lo = mid
                else:
                    hi = mid
            results["matched_v2"] = {**{m: best[m] for m in METRICS}, "scale": scale}
        entry = dict(id=s["id"], name=s["name"], status=s["status"], horizon=s["horizon"],
                     params=conf, candidate_periods=sum(bool(x) for x in picks.values()),
                     periods=len(picks), metrics=results)
        if series:
            entry["series"] = series
        rows.append(entry)
    return dict(start=str(days[0]), end=str(days[-1]), coverage=coverage, rows=rows)


def summary(window, name):
    grouped = {}
    for h in horizon.HORIZONS:
        rs = [r["metrics"] for r in window["rows"] if r["horizon"] == h and r["metrics"]["fixed100"]["trades"]]
        if not rs:
            raise ValueError(f"{h}: no tradable strategies")
        def delta(r, key):
            return r[name][key] - r["v2"][key]
        ret = [delta(r, "total_return_pct") for r in rs]
        dd = [delta(r, "max_drawdown_pct") for r in rs]  # less negative is better
        grouped[h] = {"n": len(rs), "return_delta": median(ret), "dd_delta": median(dd),
                      "exposure_delta": median(delta(r, "exposure_pct") for r in rs),
                      "utility": median(a+.5*b for a,b in zip(ret,dd))}
    return {"groups": grouped, **{key: mean(g[key] for g in grouped.values())
                                  for key in ("return_delta", "dd_delta", "exposure_delta", "utility")}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--exposure-check", action="store_true",
                        help="Only append a post-selection exposure diagnostic to a completed report")
    args = parser.parse_args()
    assert PROFILES["v2"] == gate.GATE_WEIGHTS
    lib = store.list_strategies()
    end = args.end
    def shift(years):
        return end.replace(year=end.year-years)
    windows = [(shift(i+1)+timedelta(days=1), shift(i)) for i in (2,1,0)]
    if args.exposure_check:
        saved = json.loads(args.output.read_text(encoding="utf-8"))
        k = saved["train_winner"]
        assert saved["panel"]["digest"] == fingerprint.current(through=end)["digest"]
        with panel.session(read_only=True) as conn:
            conn.execute("SET threads=4")
            conn.execute("SET enable_progress_bar=false")
            replay = run_window(conn, saved["library"], *windows[-1], {m: PROFILES[m] for m in ("v2", k)}, k)
        for old, new in zip(saved["windows"][-1]["rows"], replay["rows"], strict=True):
            assert old["id"] == new["id"] and old["metrics"][k] == new["metrics"][k]
            old["metrics"]["matched_v2"] = new["metrics"]["matched_v2"]
        args.output.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
        return
    report = dict(panel=fingerprint.current(through=end), profiles=PROFILES, library=lib, windows=[],
                  rule="Two training years: positive paired utility in both, maximize mean. "
                  "Holdout: utility >=0.5pp, return delta >0, drawdown delta >=-0.5pp, "
                  "at least 2/3 horizons with positive utility and >=90% valid market dates.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    def save():
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    with panel.session(read_only=True) as conn:
        conn.execute("SET threads=4")
        conn.execute("SET enable_progress_bar=false")
        for start, stop in windows[:2]:
            w = run_window(conn, lib, start, stop, PROFILES)
            w["scores"] = {k: summary(w, k) for k in PROFILES}
            report["windows"].append(w)
            save()
        train = report["windows"]
        candidates = [k for k in PROFILES if all(w["scores"][k]["utility"] > 0 for w in train)]
        pick = max(candidates, key=lambda k: mean(w["scores"][k]["utility"] for w in train), default="v2")
        report["train_winner"] = pick
        save()
        print("locked before holdout:", pick, flush=True)
        w = run_window(conn, lib, *windows[-1], {k: PROFILES[k] for k in ("v2", pick)})
        w["scores"] = {k: summary(w,k) for k in ("v2",pick)}
        report["windows"].append(w)
        score = w["scores"][pick]
        coverage_ok = all(x["coverage"][pick].get("unavailable",0) <= .1*sum(x["coverage"][pick].values())
                          for x in report["windows"])
        passed = (pick != "v2" and score["utility"] >= .5 and score["return_delta"] > 0
                  and score["dd_delta"] >= -.5 and sum(g["utility"] > 0 for g in score["groups"].values()) >= 2
                  and coverage_ok)
        report["accepted"] = pick if passed else "v2"
        save()
        print("accepted", report["accepted"], score, flush=True)


if __name__ == "__main__":
    main()
