"""Compare three frozen market-budget rules using the production backtest engine."""
from collections import Counter, deque
from datetime import timedelta
import json
from statistics import mean, median

from audit_v4_timing import ScreenQuery, budget, data, engine, features, fingerprint, horizon, panel, spec, stability
from research_budget_stability import ROOT, WINDOWS, quantile

KEYS = ("v5_2d", "smooth", "trend")
OUT = ROOT / "reports" / "budget-rules-2026-12-02"
FIELDS = dict(ret="total_return_pct", dd="max_drawdown_pct", exp="exposure_pct",
              turn="turnover_pct", fee="fee_drag_pct")


def smooth_cap(snapshot):
    if snapshot["state"] == "unavailable":
        raise ValueError(f"Unavailable v5 budget: {snapshot}")
    if snapshot["state"] == "closed":
        return 0
    score = snapshot["score"]
    return 25 if score < 50 else 50 if score < 60 else 75 if score < 70 else 100


def trend_caps(conn, dates):
    """Same-day close vs trailing MA20 and MA60, including that close."""
    trailing = deque(maxlen=60)
    requested = set(dates)
    caps = {}
    for day, close in conn.execute(
        "SELECT cal.cal_date, idx.close FROM calendar cal LEFT JOIN index_daily idx "
        "ON idx.trade_date = cal.cal_date AND idx.ts_code = '000300.SH' "
        "WHERE cal.is_open AND cal.cal_date BETWEEN ? AND ? ORDER BY cal.cal_date",
        [min(dates) - timedelta(days=170), max(dates)],
    ).fetchall():
        trailing.append(close if close is not None and close > 0 else None)
        if day in requested and len(trailing) == 60 and None not in trailing:
            caps[day] = 50 * (int(close > mean(list(trailing)[-20:])) + int(close > mean(trailing)))
    if missing := requested - caps.keys():
        raise ValueError(f"Unavailable index signals: {sorted(missing)}")
    return caps


def replay(start, end, library):
    days = panel.get_trade_days(start, end)
    warm = panel.get_trade_days(start - timedelta(days=40), days[0] - timedelta(days=1))[-2:]
    if len(warm) != 2:
        raise ValueError("Missing prior sessions")
    seq = warm + days
    prior = dict(zip(seq[1:], seq))
    config = {s["id"]: horizon.params_for(s["horizon"], s["params"]) for s in library}
    schedule = {n: [engine.schedule(days[i:], n) for i in range(n)]
                for n in sorted({p["rebalance"] for p in config.values()})}
    signals = sorted({d for group in schedule.values() for dates in group for d in dates})
    rows = []
    with panel.session(read_only=True) as conn:
        conn.execute("SET threads=4")
        conn.execute("SET enable_progress_bar=false")
        observed = [d for d, in conn.execute(
            "SELECT DISTINCT trade_date FROM daily WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date",
            [seq[0], seq[-1]],
        ).fetchall()]
        if observed != seq:
            raise ValueError("Stock prices and trading calendar do not align")
        print(start, "building budgets", flush=True)
        raw = budget.historical(conn, seq, "market_v5")
        gaps = [str(day) for day, snapshot in raw.items() if snapshot["state"] == "unavailable"]
        if gaps:
            raise ValueError(f"Unavailable v5 dates: {gaps}")
        plain = {k: {} for k in KEYS}
        trend = trend_caps(conn, seq)
        for d, prev in prior.items():
            plain["v5_2d"][d] = budget.confirm_v5(raw[d], raw[prev])["cap_pct"]
            plain["smooth"][d] = min(smooth_cap(raw[d]), smooth_cap(raw[prev]))
            plain["trend"][d] = min(trend[d], trend[prev])
        variants = {}
        for k in KEYS:
            variants[k] = {d: {"cap_pct": plain[k][d]} for d in signals}
            variants[k + "_lag"] = {d: {"cap_pct": plain[k][prior[d]]} for d in signals}
        print(start, "building stock-selection features", flush=True)
        features.build(conn, signals, end)
        bench = data.load_benchmark(conn, "000300.SH", days)
        if not all(day in bench for day in days):
            raise ValueError("Benchmark dates are incomplete")
        for s in library:
            query = ScreenQuery.from_dict(s["query"])
            spec._reject_unsupported(query)
            settings = spec.Spec(query, start, end, **config[s["id"]])
            chosen = features.select_picks(conn, query, settings.top_n)
            names = {p["symbol"]: p["ts_code"] for picks in chosen.values() for p in picks}
            bars = data.load_bars(conn, names, days[0], days[-1])
            limits = data.load_limits(conn, names.values(), days[0], days[-1])
            phases = []
            for dates in schedule[settings.rebalance]:
                picks = {d: chosen.get(d, []) for d in dates}
                phase = {}
                for k, caps in variants.items():
                    m = engine.simulate(settings, days, picks, bars, limits, bench, [], caps)["metrics"]
                    phase[k] = {key: m[field] for key, field in FIELDS.items()}
                phases.append(phase)
            rows.append(dict(id=s["id"], name=s["name"], n=settings.rebalance, phases=phases))
            if len(rows) % 15 == 0:
                print(end, len(rows), "strategies", flush=True)
    return dict(start=start.isoformat(), end=end.isoformat(), window=fingerprint.window(start, end),
                days=len(days), caps={k: dict(Counter(plain[k][d] for d in signals)) for k in KEYS},
                strategies=rows)


def measure(phases, k):
    m = {field: median(p[k][field] for p in phases) for field in FIELDS}
    returns = [p[k]["ret"] for p in phases]
    m.update(p20=quantile(returns, .2), spread=max(returns)-min(returns))
    if not k.endswith("_lag"):
        m["drift"] = median(abs(p[k]["ret"] - p[k+"_lag"]["ret"]) for p in phases)
    return m


def aggregate(rows, k, base=None, group=None):
    buckets = {}
    for row in rows:
        n = row["n"]
        if group is not None and n != group:
            continue
        m = measure(row["phases"], k)
        if base:
            b = measure(row["phases"], base)
            m = {field: v - b[field] for field, v in m.items()}
        buckets.setdefault(n, []).append(m)
    return {field: mean(median(x[field] for x in bucket) for bucket in buckets.values())
            for field in m}


def describe(results):
    cols = ("ret", "p20", "dd", "spread", "exp", "turn", "fee", "drift")
    lines = [
        "# 三种市场仓位规则：历史配对回测",
        "",
        "- **v5_2d**：现行 v5 0/50/100，升仓两日确认。",
        "- **smooth**：复用 v5 的有效结果；关闭仍为 0%，其余按分数 `<50 / <60 / <70 / ≥70` 映射为 25/50/75/100%。不绕过硬否决和行业资格。",
        "- **trend**：只看沪深300收盘价严格高于 MA20、MA60 的个数，0/1/2 个对应 0/50/100%；不加 v5 否决或行业门槛。",
        "- 三组均取当日和上一交易日上限的较低值，仅在预定调仓日读取，次日按原引擎成交。延迟测试仅推迟仓位信号一交易日。",
        "- 每年、每个起点从空仓开始。股票名单、持仓数、成交、滑点及费用相同。不含 Agent，不改变生产配置。",
        "- 策略内先聚合各调仓起点，周期内取策略中位，再对短／中／长周期等权。P20 是该策略的起点收益第 20 百分位，不是置信区间。回撤为负，越接近 0 越好；极差和延迟变动越小越好。",
        "- 使用当前活跃策略库回放历史，不代表当年已能选择这一策略库。已看过的历史窗口不当作独立验证，结果不推断未来表现。",
        "",
    ]
    header = ("|窗口或周期|规则|收益中位|P20|最大回撤|起点极差|实际仓位|年化换手|费用拖累|延迟一天收益绝对变化|")
    sep = "|" + "---|" * 10
    def row(period, key, m):
        return f"|{period}|{key}|" + "|".join(f"{m[f]:+.2f}" for f in cols) + "|"

    lines += ["## 各窗口绝对结果（% / 百分点）", "", header, sep]
    for r in results:
        for k in KEYS:
            lines.append(row(r["end"], k, aggregate(r["strategies"], k)))
    lines += ["", "## 相对现行规则的配对差（百分点）", "", header, sep]
    for r in results:
        for k in KEYS[1:]:
            lines.append(row(r["end"], k, aggregate(r["strategies"], k, KEYS[0])))
    for k in KEYS[1:]:
        comparisons = [aggregate(r["strategies"], k, KEYS[0]) for r in results]
        lines.append(row("跨窗口中位", k, {f: median(m[f] for m in comparisons) for f in cols}))

    latest = results[-1]["strategies"]
    lines += ["", "## 最近窗口按周期相对现行规则（百分点）", "", header, sep]
    for n in sorted({s["n"] for s in latest}):
        for k in KEYS[1:]:
            lines.append(row(f"{n} 日", k, aggregate(latest, k, KEYS[0], n)))
    lines += ["", "## 三组信号均延迟一天：相对延迟后的现行规则（百分点）", "",
              "|窗口|规则|收益中位差|P20 差|回撤差|", "|---|---|---|---|---|"]
    for r in results:
        for k in KEYS[1:]:
            m = aggregate(r["strategies"], k+"_lag", KEYS[0]+"_lag")
            lines.append(f"|{r['end']}|{k}|{m['ret']:+.2f}|{m['p20']:+.2f}|{m['dd']:+.2f}|")
    lines += ["", "## 覆盖范围", ""]
    for r in results:
        n = sum(len(s["phases"]) for s in r["strategies"])
        lines.append(f"- {r['start']} → {r['end']}：{r['days']} 个交易日、{len(r['strategies'])} 条策略、"
                     f"每组 {n} 条起点路径；仓位档位计数：`{json.dumps(r['caps'], sort_keys=True)}`。")
    return "\n".join(lines) + "\n"


def main():
    library = stability.population(include_templates=False)
    if not library:
        raise ValueError("No active stock-selection strategies")
    OUT.mkdir(exist_ok=True, parents=True)
    results = []
    for start, end in WINDOWS:
        r = replay(start, end, library)
        (OUT / (r["end"] + ".json")).write_text(json.dumps(r, ensure_ascii=False), encoding="utf8")
        results.append(r)
    (OUT / "report.md").write_text(describe(results), encoding="utf8")
    print("Finished:", OUT, flush=True)


if __name__ == "__main__":
    main()
