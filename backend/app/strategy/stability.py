"""Like-for-like rolling-year return grades across every rebalance offset."""
from collections import Counter
from datetime import timedelta
import json
from statistics import median

from app.db import connection, now_iso
from app import exits as exit_rules
from app.backtest import budget, data, engine, features, spec
from app.data import fingerprint, store as panel
from app.screener.query import ScreenQuery
from app.strategy import horizon, store

ACTIVE = ("candidate", "watch", "champion")


def population(include_templates=True):
    # Keep the legacy argument for existing research scripts; templates are no longer graded.
    return [s for s in store.list_strategies() if s["status"] in ACTIVE]


def calculate(start, end, strategies, secondary=None, *, slippage_bps=spec.DEFAULT_SLIPPAGE_BPS):
    """跑一批起点；``secondary`` 是 2 年窗口的默认起点指标（长线胜率用）。"""
    days = panel.get_trade_days(start, end)
    configs = {s["id"]: horizon.params_for(s["horizon"], s["params"])
               for s in strategies}
    schedules = {n: [engine.schedule(days[i:], n) for i in range(n)]
                 for n in {p["rebalance"] for p in configs.values()}}
    if not schedules or any(len(seq) < 3 for group in schedules.values() for seq in group):
        raise ValueError("窗口不足或策略库为空")
    signals = sorted({d for group in schedules.values() for seq in group for d in seq})
    version = budget.DEFAULT_MARKET_BUDGET
    results = []
    with panel.session(read_only=True) as conn:
        if (len(days),) != conn.execute(
            "SELECT count(DISTINCT trade_date) FROM daily WHERE trade_date BETWEEN ? AND ?",
            [start, end],
        ).fetchone():
            raise ValueError("行情与交易日历不一致")
        conn.execute("SET threads=4")
        conn.execute("SET enable_progress_bar=false")
        features.build(conn, signals, end)
        caps = budget.historical(conn, signals, version)
        if any(b["state"] == "unavailable" for b in caps.values()):
            raise ValueError("市场预算数据不完整，保留上次稳定性成绩")
        bench = data.load_benchmark(conn, "000300.SH", days)
        if conn.execute("SELECT count(DISTINCT trade_date) FROM index_daily WHERE ts_code='000300.SH' "
                        "AND trade_date IN (?, ?) AND close > 0", [days[0], days[-1]]).fetchone()[0] != 2:
            raise ValueError("沪深300区间端点不完整，无法计算超额年化")
        for s in strategies:
            query = ScreenQuery.from_dict(s["query"])
            spec._reject_unsupported(query)
            settings = spec.Spec(query, start, end, **configs[s["id"]], budget_mode=version,
                                 slippage_bps=slippage_bps,
                                 exits=exit_rules.recommended(s["horizon"]))
            raw = features.select_picks(conn, query, settings.top_n)
            names = {p["symbol"]: p["ts_code"] for ps in raw.values() for p in ps}
            bars = data.load_bars(conn, names, days[0], days[-1])
            limits = data.load_limits(conn, names.values(), days[0], days[-1])
            phases = []
            for offset, dates in enumerate(schedules[settings.rebalance]):
                picks = {d: raw.get(d, []) for d in dates}
                m = engine.simulate(settings, days, picks, bars, limits, bench, [], caps)["metrics"]
                if offset == 0:
                    base = m
                phases.append(dict(offset=offset, first_signal=dates[0].isoformat(),
                                   signals=len(dates), **{k: m[k] for k in
                                   ("total_return_pct", "excess_cagr_pct", "max_drawdown_pct", "trades", "exposure_pct")}))
            values = [p["total_return_pct"] for p in phases]
            results.append(dict(id=s["id"], name=s["name"], status=s["status"], horizon=s["horizon"],
                                spec=settings.to_dict(), phases=phases, default=values[0],
                                default_metrics=base,
                                excess=base["excess_cagr_pct"],
                                gate=horizon.gate_check(s["horizon"], base,
                                                        secondary=(secondary or {}).get(s["id"]))["passed"],
                                median=median(values), median_excess=median(p["excess_cagr_pct"] for p in phases),
                                low=min(values), high=max(values),
                                spread=round(max(values)-min(values), 4),
                                profitable=sum(v > 0 for v in values)))
    report = dict(panel=fingerprint.current(through=end), window=fingerprint.window(start, end),
                  days=len(days), budget_states=dict(Counter(c["state"] for c in caps.values())),
                  strategies=results)
    return report


def definition(strategy):
    return [ScreenQuery.from_dict(strategy["query"]).to_dict(),
            horizon.params_for(strategy["horizon"], strategy["params"])]


def rebuild():
    """Compute the complete cohort before making any new grade visible."""
    end = panel.latest_trade_date()
    if end is None:
        raise ValueError("尚无交易日行情")
    start = end - timedelta(days=365)
    strategies = population()
    # 先算 2 年窗口，再算 1 年：长线门槛的胜率看 2 年那 24 期
    two = calculate(end - timedelta(days=730), end, strategies)
    year2 = {r["id"]: r for r in two["strategies"]}
    report = calculate(start, end, strategies,
                       secondary={sid: r.get("default_metrics") or {}
                                  for sid, r in year2.items()})
    if strategies != population():
        raise ValueError("回测期间策略库已变更，请重新刷新")
    grades = {}
    for r in report["strategies"]:
        cfg = r["spec"]
        grades[r["id"]] = {
            "definition": [cfg["query"], {k: cfg[k] for k in ("rebalance", "top_n")}],
            "start": cfg["start"], "end": cfg["end"], "budget_mode": cfg["budget_mode"],
            "exits": cfg.get("exits"), "exits_version": exit_rules.VERSION,
            "window_digest": report["window"]["digest"],
            "median_return_pct": r["median"], "default_return_pct": r["default"],
            "median_excess_cagr_pct": r["median_excess"],
            "year2": {"start": year2[r["id"]]["spec"]["start"], "end": cfg["end"],
                      "window_digest": two["window"]["digest"],
                      "median_return_pct": year2[r["id"]]["median"],
                      "median_excess_cagr_pct": year2[r["id"]]["median_excess"]},
            "worst_return_pct": r["low"], "best_return_pct": r["high"],
            "spread_pp": r["spread"], "profitable": r["profitable"], "phases": len(r["phases"]),
            "default_excess_pct": r["excess"], "default_gate_passed": r["gate"],
        }
    with connection() as db:
        db.execute("INSERT INTO strategy_phase_batches(end,budget_mode,created_at,results_json) VALUES (?,?,?,?)",
                   (end.isoformat(), budget.DEFAULT_MARKET_BUDGET, now_iso(), json.dumps(grades)))
    # 这里只算成绩，不碰 strategies.status：升降级由 strategy/ladder.py 统一裁决，
    # 否则两个写入方会在同一周给出互相矛盾的结论。
    return len(grades)


def latest(through=None):
    sql = "SELECT results_json FROM strategy_phase_batches WHERE budget_mode=?"
    params = [budget.DEFAULT_MARKET_BUDGET]
    if through is not None:
        sql += " AND end<=?"
        params.append(through.isoformat())
    with connection() as db:
        row = db.execute(sql + " ORDER BY end DESC,id DESC LIMIT 1", params).fetchone()
    return json.loads(row[0]) if row else {}


def grade(strategy, cohort):
    result = cohort.get(strategy["id"])
    if result and result["definition"] == definition(strategy):
        return {k: v for k, v in result.items() if k != "definition"}
    return None


def sort_key(item):
    s = item.get("stability")
    return (s is None, -s["median_return_pct"] if s else 0, item["id"])
