"""Research-only: keep the 20-day stock schedule; test next-open risk reductions."""
import argparse
import json
from statistics import mean, median

from research_budget_stability import OUT, WINDOWS, aggregate

FOLDER = OUT.parent / "daily-trim-2026-12-02"


def replay(start, end, lib, *, matched=False):
    from audit_v4_timing import (ScreenQuery, budget, data, engine, features,
                                 horizon, match, panel, spec)
    days = panel.get_trade_days(start, end)
    schedules = [engine.schedule(days[i:], 20) for i in range(20)]
    signals = sorted({d for phase in schedules for d in phase})
    rows = []
    with panel.session(read_only=True) as conn:
        conn.execute("SET threads=4")
        conn.execute("SET enable_progress_bar=false")
        print(start, "budgets", flush=True)
        budgets = budget.historical(conn, days, "market_v4")
        gaps = [str(day) for day, b in budgets.items() if b["state"] == "unavailable"]
        if gaps:
            raise ValueError(f"预算数据不完整：{gaps}")
        caps = {d: b["cap_pct"] for d, b in budgets.items()}
        print(start, "features", flush=True)
        features.build(conn, signals, end)
        bench = dict(conn.execute(
            "SELECT trade_date,close FROM index_daily WHERE ts_code='000300.SH' "
            "AND trade_date BETWEEN ? AND ? AND close>0", [start, end]).fetchall())
        assert all(d in bench for d in days)
        for strategy in lib:
            query = ScreenQuery.from_dict(strategy["query"])
            spec._reject_unsupported(query)
            config = horizon.params_for(strategy["horizon"], strategy["params"])
            settings = spec.Spec(query, start, end, **config, budget_mode="market_v4")
            raw = features.select_picks(conn, query, settings.top_n)
            names = {p["symbol"]:p["ts_code"] for ps in raw.values() for p in ps}
            bars = data.load_bars(conn, names, days[0], days[-1])
            limits = data.load_limits(conn, names.values(), days[0], days[-1])
            phases = []
            for dates in schedules:
                picks = {d: raw.get(d, []) for d in dates}
                def run(bs, overlay=None):
                    r = engine.simulate(settings, days, picks, bars, limits, bench, [], bs,
                                        daily_trim_caps=overlay)
                    m = r["metrics"]
                    return dict(ret=m["total_return_pct"], dd=m["max_drawdown_pct"],
                                exp=m["exposure_pct"], fees=m["fees"],
                                trims=sum(t.get("reason") == "daily_risk_trim" for t in r["trades"]))
                result = dict(v4=run(budgets), trim=run(budgets, caps),
                              fixed50=run(budget.fixed(dates, 50)))
                if matched:
                    def constant(cap):
                        return run(budget.fixed(dates, cap))
                    result["matched"] = match(constant, constant(100), result["trim"]["exp"])
                phases.append(result)
            rows.append(dict(id=strategy["id"], name=strategy["name"], n=20, phases=phases))
    return rows


def main(matched_only=False, report_only=False):
    if report_only:
        return render()
    from audit_v4_timing import horizon, stability
    FOLDER.mkdir(exist_ok=True, parents=True)
    lib = [s for s in stability.population(include_templates=False)
           if horizon.params_for(s["horizon"], s["params"])["rebalance"] == 20]
    if matched_only:
        start, end = WINDOWS[-1]
        rows = replay(start, end, lib, matched=True)
        (FOLDER/"matched-latest.json").write_text(json.dumps(rows,ensure_ascii=False),encoding="utf8")
        phases = [p for s in rows for p in s["phases"]]
        errors = [abs(p["trim"]["exp"]-p["matched"]["exp"]) for p in phases]
        print("paired trim − matched",aggregate(rows,"trim","matched"),flush=True)
        print("exposure matching error median/max",median(errors),max(errors),flush=True)
        return
    for start, end in WINDOWS:
        rows = replay(start, end, lib)
        (FOLDER/f"{end}.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf8")
        print(end, len(rows), "strategies", flush=True)
    render()


def render():
    lines = ["# 长周期：20 日选股 + 市场层每日只降仓", "",
             "候选只测一组：沿用 v4、0/50/100% 档位。调仓间取本持有段迄今的最低预算；"
             "预算降档次日开盘尝试按比例、按整手减仓。遇停牌或跌停不假设成交，仍超限则下一交易日继续尝试。"
             "预算走高不补仓，下次原定调仓才允许加仓。持仓报告按实际分批结算，费用按原引擎计。", "",
             "固定 50% 只作为可交易参考，并不匹配实际仓位。所有百分比先在单策略跨起点取统计量，再跨策略取中位。"
             "P20 越高越好；极差越小越好。不以这些同样已见过的历史年份作为前瞻证据。", "",
             "|窗口|方案|收益中位|较差起点 P20|最大回撤|起点极差（百分点）|实际仓位|减仓笔数/路径（平均）|",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    annual = []
    for start,end in WINDOWS:
        rows = json.loads((FOLDER/f"{end}.json").read_text(encoding="utf8"))
        incumbent = {s["id"]: s["phases"] for s in json.loads(
            (OUT/f"{end}.json").read_text(encoding="utf8"))["strategies"]}
        assert all(p["v4"][k] == incumbent[s["id"]][i]["v4"][k]
                   for s in rows for i,p in enumerate(s["phases"]) for k in ("ret","dd","exp"))
        for mode in ("v4","trim","fixed50"):
            m = aggregate(rows, mode)
            trim_count = mean(p[mode]["trims"] for s in rows for p in s["phases"])
            lines.append(f"|{start} 至 {end}|{mode}|"+"|".join(
                f"{m[k]:+.2f}" for k in ("ret","p20","dd","spread","exp"))+f"|{trim_count:.2f}|")
        annual.append({mode:aggregate(rows, mode) for mode in ("v4","trim","fixed50")})
    tighter = sum(a["trim"]["spread"] < a["v4"]["spread"] for a in annual)
    shallower = sum(a["trim"]["dd"] > a["v4"]["dd"] for a in annual)
    higher = sum(a["trim"]["ret"] > a["v4"]["ret"] for a in annual)
    lines += ["", f"与当前 v4 相比，{tighter}/{len(annual)} 个年度起点极差更小，"
              f"{shallower}/{len(annual)} 个年度回撤更浅，{higher}/{len(annual)} 个年度收益中位数更高。"]
    lines += ["", f"{len(rows)} 条当前活跃 20 日选股策略，每年 {len(rows)*20} 条路径。"
              "基线 v4 的收益、回撤、实际仓位在所有路径精确重现。"
              "未更改策略库、默认配置、手动回测记录或现有模拟账户。"]
    path = FOLDER/"matched-latest.json"
    if path.is_file():
        matched = json.loads(path.read_text(encoding="utf8"))
        assert {s["id"]: s["phases"] for s in rows} == {
            s["id"]: [{k:v for k,v in p.items() if k!="matched"} for p in s["phases"]]
            for s in matched}
        errors = [abs(p["trim"]["exp"]-p["matched"]["exp"]) for s in matched for p in s["phases"]]
        lines += ["", "## 最新窗口的同仓位归因", "",
                  "逐路径事后匹配日均实际仓位，不是可直接部署的策略。"
                  f"仓位匹配误差中位 / 最大：{median(errors):.3f} / {max(errors):.3f} 个百分点。", "",
                  "|方案|收益中位|P20|最大回撤|起点极差 pp|实际仓位|",
                  "|---|---:|---:|---:|---:|---:|"]
        for name, m in (("每日降仓",aggregate(matched,"trim")),
                        ("同仓位固定",aggregate(matched,"matched")),
                        ("配对差（百分点）",aggregate(matched,"trim","matched"))):
            lines.append(f"|{name}|"+"|".join(f"{m[k]:+.2f}" for k in ("ret","p20","dd","spread","exp"))+"|")
        lines += ["", "配对差先按同一策略相减，再取中位；并非上两行直接相减。回撤改善为正，极差收窄为负。"]
        delta = aggregate(matched, "trim", "matched")
        if delta["ret"] <= 0 or delta["dd"] <= 0 or delta["spread"] >= 0:
            lines += ["", "**结论：不启用为长周期默认。** 相较 v4 的改善不能证明每日择时占优；"
                      "最近年度同仓位下并未同时改善收益、回撤和起点稳定性。"]
    (FOLDER/"report.md").write_text("\n".join(lines)+"\n",encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--matched-only", action="store_true", help="diagnose latest year at matched exposure")
    mode.add_argument("--report-only", action="store_true", help="render completed replays")
    args = parser.parse_args()
    main(args.matched_only, args.report_only)
