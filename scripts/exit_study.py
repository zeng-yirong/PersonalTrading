"""止损 / 止盈 / 移动止损 / 时间出场的量化对照：直接从历史回测量化，不经过模拟盘。

    python scripts/exit_study.py                       # 每个周期取 6 个策略，720 日
    python scripts/exit_study.py --days 500 --per-horizon 4 --horizons short,mid
    python scripts/exit_study.py --out reports/exits-2026-12-03/report.md

为什么要单独一个脚本：`/api/backtest` 每次调用都会重建特征表，跑十几组参数就是十几倍
的加载开销。这里每个策略只加载一次（特征 + 候选 + 行情 + 预算），之后每组规则只做纯
Python 回放，因此可以把"参数网格"铺开而不必等半天。

口径与线上回测完全一致：信号日收盘选股、次日按 `--fill` 成交、涨跌停/停牌/费用/预算
都走同一套引擎；唯一的变量是 `exits`。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.backtest import budget as budget_module  # noqa: E402
from app.backtest import data as bt_data  # noqa: E402
from app.backtest import engine, features  # noqa: E402
from app.backtest import service as bt_service  # noqa: E402
from app.backtest import spec as spec_module  # noqa: E402
from app.backtest.budget import DEFAULT_MARKET_BUDGET  # noqa: E402
from app.data import store as panel  # noqa: E402
from app.exits import parse as parse_exits  # noqa: E402
from app.strategy import stability, store as strategy_store  # noqa: E402
from app.strategy.horizon import params_for  # noqa: E402

HORIZONS = ("short", "mid", "long")
HORIZON_LABEL = {"short": "短线", "mid": "中线", "long": "长线"}
DEFAULT_ARMS = (
    "none,stop5,stop8,stop10,stop12,stop15,take10,take15,take20,"
    "trail8,trail10,trail15,stop10_take20,stop10_trail15,time_eq,time_half"
)
# 规则的参数在脚本里一次说清，避免"结果对了但不知道跑的是哪组"。
ARM_RULES = {
    "none": {},
    "stop5": {"stop_loss_pct": 5},
    "stop8": {"stop_loss_pct": 8},
    "stop10": {"stop_loss_pct": 10},
    "stop12": {"stop_loss_pct": 12},
    "stop15": {"stop_loss_pct": 15},
    "take10": {"take_profit_pct": 10},
    "take15": {"take_profit_pct": 15},
    "take20": {"take_profit_pct": 20},
    "trail8": {"trailing_stop_pct": 8},
    "trail10": {"trailing_stop_pct": 10},
    "trail15": {"trailing_stop_pct": 15},
    "stop10_take20": {"stop_loss_pct": 10, "take_profit_pct": 20},
    "stop10_trail15": {"stop_loss_pct": 10, "trailing_stop_pct": 15},
    "stop12_trail15": {"stop_loss_pct": 12, "trailing_stop_pct": 15},
    "stop15_trail15": {"stop_loss_pct": 15, "trailing_stop_pct": 15},
}
ARM_LABEL = {
    "none": "无退出（基线）",
    "stop5": "止损 5%", "stop8": "止损 8%", "stop10": "止损 10%",
    "stop12": "止损 12%", "stop15": "止损 15%",
    "take10": "止盈 10%", "take15": "止盈 15%", "take20": "止盈 20%",
    "trail8": "移动止损 8%", "trail10": "移动止损 10%", "trail15": "移动止损 15%",
    "stop10_take20": "止损 10% + 止盈 20%",
    "stop10_trail15": "止损 10% + 移动止损 15%",
    "stop12_trail15": "止损 12% + 移动止损 15%",
    "stop15_trail15": "止损 15% + 移动止损 15%",
    "time_eq": "时间出场 = 调仓周期",
    "time_half": "时间出场 = 半个调仓周期",
}


def arms_for(name: str, rebalance: int):
    if name in ARM_RULES:
        return ARM_RULES[name]
    if name == "time_eq":
        return {"max_holding_days": max(1, rebalance)}
    if name == "time_half":
        return {"max_holding_days": max(2, rebalance // 2)}
    raise SystemExit(f"不认识的对照组：{name}")


# --------------------------------------------------------------------- 选样本
def pick_strategies(per_horizon: int, through: date | None = None) -> dict[str, list[dict]]:
    library = [item for item in strategy_store.list_strategies()
               if item["status"] in ("watch", "champion")]
    grades = stability.latest(through=through) or {}
    output: dict[str, list[dict]] = {name: [] for name in HORIZONS}
    for horizon in HORIZONS:
        cohort = [item for item in library if item["horizon"] == horizon]
        # 有成绩的排前面（按近一年中位收益），没有的按 id 兜底，保证可复现。
        def key(item):
            grade = stability.grade(item, grades) or {}
            value = grade.get("median_return_pct")
            return (-(value if isinstance(value, (int, float)) else -1e9), item["id"])
        cohort.sort(key=key)
        output[horizon] = cohort[:per_horizon]
    return output


# --------------------------------------------------------------------- 一次性加载
def _spec_for(strategy: dict, params: dict, start, end, fill: str):
    payload = {
        "title": strategy["name"],
        "query": strategy["query"],
        "start": start.isoformat(),
        "end": end.isoformat(),
        "rebalance": params["rebalance"],
        "top_n": params["top_n"],
        "fill": fill,
        "budget_mode": DEFAULT_MARKET_BUDGET,
    }
    spec, _warnings = spec_module.from_dict(payload)
    return spec


def prepare_group(members: list[tuple[dict, dict]], start, end, fill: str) -> dict[str, dict]:
    """同一 (周期, 调仓) 的一批策略共享一次特征物化。

    ``bt_feat`` 是连接级临时表，只能活在同一连接里。所以这里一个连接内先 build 一次，
    再对每个策略跑 ``select_picks``：8 个中线策略从 8 次物化降到 1 次，耗时按策略数
    线性下降为一次性开销 + 每策略几秒。
    """
    if not members:
        return {}
    first, last, _ = bt_service.panel_bounds()
    specs = {}
    for strategy, params in members:
        specs[strategy["id"]] = _spec_for(strategy, params, start, end, fill)
    sample = next(iter(specs.values()))
    days = panel.get_trade_days(sample.start, sample.end)
    if len(days) < 20:
        raise ValueError("区间内交易日太少")
    signals = engine.schedule(days, sample.rebalance)
    if len(signals) < 3:
        raise ValueError(f"只有 {len(signals)} 次调仓")

    output: dict[str, dict] = {}
    with bt_service.RUN_LOCK:
        with panel.session() as conn:
            features.build(conn, signals, sample.end)
            budgets = (budget_module.historical(conn, signals, sample.budget_mode)
                       if sample.budget_mode != "fixed"
                       else budget_module.fixed(signals, sample.fixed_cap_pct))
            benchmark = bt_data.load_benchmark(conn, sample.benchmark, days)
            for strategy, params in members:
                spec = specs[strategy["id"]]
                picks = features.select_picks(conn, spec.query, spec.top_n)
                if spec.empty_signal_policy == "rebalance":
                    picks = {day: picks.get(day, []) for day in signals}
                symbols = {item["symbol"] for rows in picks.values() for item in rows}
                codes = {item["ts_code"] for rows in picks.values() for item in rows}
                output[strategy["id"]] = {
                    "spec": spec, "days": days, "picks": picks,
                    "bars": bt_data.load_bars(conn, symbols, days[0], spec.end),
                    "limits": bt_data.load_limits(conn, codes, days[0], spec.end),
                    "benchmark": benchmark, "budgets": budgets,
                    "rebalance": params["rebalance"], "params": params,
                }
    return output


def replay(inputs: dict, rule: dict) -> dict:
    spec = replace(inputs["spec"], exits=parse_exits(rule))
    result = engine.simulate(
        spec, inputs["days"], inputs["picks"], inputs["bars"], inputs["limits"],
        inputs["benchmark"], [], inputs["budgets"],
    )
    return result


# --------------------------------------------------------------------- 汇总
def _median(values):
    return statistics.median(values) if values else None


def _fmt(value, digits=2, suffix=""):
    return "—" if value is None else f"{value:+.{digits}f}{suffix}"


def _improved(item) -> str:
    if item["arm"] == "none" or item["improved"] is None:
        return "—"
    return f"{item['improved']:.0f}%"


def _row_line(label: str, item, width: int = 6) -> str:
    return (f"{label:<{width}}{ARM_LABEL.get(item['arm'], item['arm']):<22}"
            f"{_fmt(item['median_cagr']):>9}{_fmt(item['median_delta']):>8}"
            f"{_improved(item):>9}{_fmt(item['median_dd_delta']):>8}"
            f"{_fmt(item['median_turnover_delta'], 0):>9}{item['exits']:>6}")


def summarise(rows: list[dict], arm: str, window: int | None = None) -> dict:
    cells = [row for row in rows
             if row["arm"] == arm and (window is None or row["window"] == window)]
    deltas = [cell["cagr_delta"] for cell in cells if cell["cagr_delta"] is not None]
    dd = [cell["dd_delta"] for cell in cells if cell["dd_delta"] is not None]
    turnover = [cell["turnover_delta"] for cell in cells if cell["turnover_delta"] is not None]
    return {
        "arm": arm,
        "n": len(cells),
        "median_cagr": _median([cell["cagr"] for cell in cells]),
        "median_delta": _median(deltas),
        "improved": (100 * sum(1 for value in deltas if value > 0) / len(deltas)) if deltas else None,
        "median_dd_delta": _median(dd),
        "median_turnover_delta": _median(turnover),
        "exits": sum(sum((cell["exits"] or {}).values()) for cell in cells),
    }



def _window_ranges(all_days, days: int, count: int) -> list[tuple[int, list]]:
    """把最近 ``days`` 个交易日切成 ``count`` 个相邻窗口。"""
    span = all_days[-days:] if days < len(all_days) else list(all_days)
    size = len(span) // max(1, count)
    if size < 60:
        raise SystemExit(f"每个窗口只有 {size} 个交易日，太短")
    return [(index + 1, span[index * size:(index + 1) * size]) for index in range(count)]


def _phase_windows(all_days, days: int, count: int, offsets: int, *, complete: bool):
    tail = max(0, offsets - 1) if complete else 0
    if complete and len(all_days) < days + tail:
        raise ValueError(f"完整相位需要 {days + tail} 个交易日，实际只有 {len(all_days)} 个")
    return _window_ranges(all_days[:-tail] if tail else all_days, days, count)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="止损止盈参数网格（回测量化）")
    parser.add_argument("--days", type=int, default=720)
    parser.add_argument("--windows", type=int, default=1, help="切成几个相邻窗口做同号检验")
    parser.add_argument("--offsets", type=int, default=1,
                        help="起点相位：窗口起点依次后移几个交易日，检验结论是否依赖调仓日历")
    parser.add_argument("--as-of", type=date.fromisoformat, help="固定数据截止日 YYYY-MM-DD")
    parser.add_argument("--complete-phases", action="store_true", help="为最后窗口保留后移相位所需的交易日")
    parser.add_argument("--per-horizon", type=int, default=6)
    parser.add_argument("--horizons", default="short,mid,long")
    parser.add_argument("--fill", choices=("close", "open"), default="close")
    parser.add_argument("--arms", default=DEFAULT_ARMS)
    parser.add_argument("--out", default="")
    parser.add_argument("--out-json", type=Path, help="另存逐策略/窗口/相位结果及跳过项")
    args = parser.parse_args(argv)
    if min(args.days, args.windows, args.offsets, args.per_horizon) < 1:
        parser.error("--days、--windows、--offsets、--per-horizon 必须为正数")

    horizons = [name.strip() for name in args.horizons.split(",") if name.strip()]
    arms = [name.strip() for name in args.arms.split(",") if name.strip()]
    if "none" not in arms:
        arms = ["none", *arms]
    latest = panel.latest_trade_date()
    if latest is None:
        raise SystemExit("面板里没有行情")
    end = args.as_of or latest
    if end > latest:
        raise SystemExit(f"截止日 {end} 晚于面板最新日 {latest}，请先同步数据")
    all_days = panel.get_trade_days(end=end)
    try:
        windows = _phase_windows(all_days, args.days, args.windows, args.offsets,
                                 complete=args.complete_phases)
    except ValueError as exc:
        parser.error(str(exc))

    picked = pick_strategies(args.per_horizon, through=args.as_of)
    print("窗口：" + " / ".join(f"W{no} {chunk[0]}→{chunk[-1]}" for no, chunk in windows))
    print("样本：" + "、".join(f"{HORIZON_LABEL[h]} {len(picked[h])} 个" for h in horizons))

    rows: list[dict] = []
    skipped: list[str] = []
    baselines: list[dict] = []
    used: list[dict] = []

    for offset in range(max(1, args.offsets)):
        for window_no, chunk in windows:
            if offset:
                # 起点后移 offset 个交易日：整块挪一格，调仓日历随之改变。
                index = all_days.index(chunk[0]) + offset
                if index + len(chunk) > len(all_days):
                    continue
                chunk = all_days[index:index + len(chunk)]
            start, stop = chunk[0], chunk[-1]
            print(f"\n[W{window_no} · 相位 {offset}] {start} → {stop}（{len(chunk)} 个交易日）")
            for horizon in horizons:
                # 同一调仓周期的策略共享一次特征物化，避免 8 个策略建 8 遍。
                groups: dict[int, list[tuple[dict, dict]]] = {}
                for strategy in picked[horizon]:
                    params = params_for(strategy["horizon"], strategy.get("params"))
                    groups.setdefault(params["rebalance"], []).append((strategy, params))
                for rebalance, members in sorted(groups.items()):
                    try:
                        prepared = prepare_group(members, start, stop, args.fill)
                    except Exception as exc:  # noqa: BLE001 - 一组不可回测不影响其他组
                        skipped.append(f"W{window_no}/{offset} {horizon}/{rebalance}日（{type(exc).__name__}: {exc}）")
                        continue
                    for strategy, _params in members:
                        inputs = prepared.get(strategy["id"])
                        if not inputs:
                            continue
                        if not any(item["id"] == strategy["id"] for item in used):
                            used.append({"id": strategy["id"], "name": strategy["name"],
                                         "horizon": horizon, "rebalance": inputs["rebalance"],
                                         "top_n": inputs["params"]["top_n"]})
                        results = {}
                        for arm in arms:
                            try:
                                results[arm] = replay(inputs, arms_for(arm, inputs["rebalance"]))
                            except Exception as exc:  # noqa: BLE001
                                skipped.append(f"W{window_no}/{offset} {strategy['id']}/{arm}（{type(exc).__name__}: {exc}）")
                        base = results.get("none", {}).get("metrics")
                        if base:
                            baselines.extend(results["none"]["periods"])
                        for arm, result in results.items():
                            metric = result["metrics"]
                            rows.append({
                                "window": window_no, "offset": offset,
                                "window_start": start.isoformat(), "window_end": stop.isoformat(),
                                "strategy": strategy["id"], "name": strategy["name"], "horizon": horizon,
                                "arm": arm, "cagr": metric["cagr_pct"],
                                "total": metric["total_return_pct"], "dd": metric["max_drawdown_pct"],
                                "turnover": metric["turnover_pct"], "trades": metric["trades"],
                                "exits": metric.get("exits") or {},
                                "cagr_delta": (metric["cagr_pct"] - base["cagr_pct"]) if base else None,
                                "dd_delta": (metric["max_drawdown_pct"] - base["max_drawdown_pct"]) if base else None,
                                "turnover_delta": (metric["turnover_pct"] - base["turnover_pct"]) if base else None,
                            })
                        print(f"  · {horizon:<5} {strategy['id']:<26} 完成 {len(results)} 组")

    if not rows:
        print("没有可用的对照结果")
        return 1

    header = (f"{'周期':<6}{'组':<22}{'中位年化':>9}{'Δ年化':>8}{'改善占比':>9}"
              f"{'Δ回撤':>8}{'Δ换手':>9}{'触发':>6}")
    summaries: dict[int, dict[str, list[dict]]] = {}
    for window_no, _chunk in windows:
        print(f"\n=== 窗口 {window_no}（相对「无退出」的中位数差）===")
        print(header)
        print("-" * len(header))
        summaries[window_no] = {}
        for horizon in horizons:
            summaries[window_no][horizon] = [
                summarise(rows, arm, window_no) if False else
                summarise([row for row in rows if row["window"] == window_no and row["horizon"] == horizon], arm)
                for arm in arms
            ]
            for item in summaries[window_no][horizon]:
                print(_row_line(HORIZON_LABEL[horizon], item))

    # ---- 同号检验：候选规则必须在两个窗口同向
    stability: list[dict] = []
    if len(windows) > 1:
        print("\n=== 同号检验（Δ年化，pp）===")
        print(f"{'周期':<6}{'组':<22}" + "".join(f"{'ΔW'+str(no):>9}" for no, _ in windows) + f"{'同号':>6}{'两窗均改善':>10}")
        for horizon in horizons:
            for arm in arms:
                if arm == "none":
                    continue
                values = [summarise([row for row in rows
                                     if row["window"] == no and row["horizon"] == horizon], arm)["median_delta"]
                          for no, _ in windows]
                if any(value is None for value in values):
                    continue
                same = all(value > 0 for value in values) or all(value < 0 for value in values)
                both = all(value > 0 for value in values)
                stability.append({"horizon": horizon, "arm": arm, "values": values,
                                  "same_sign": same, "both_improved": both})
                print(f"{HORIZON_LABEL[horizon]:<6}{ARM_LABEL.get(arm, arm):<22}"
                      + "".join(f"{value:>+9.2f}" for value in values)
                      + f"{('是' if same else '否'):>6}{('是' if both else '否'):>10}")

    # ---- 相位稳健：把「窗口 × 起点相位 × 策略」的 Δ 合起来看
    phase: list[dict] = []
    if args.offsets > 1:
        print("\n=== 相位稳健（跨窗口 × 起点相位的全部策略 Δ年化）===")
        header2 = f"{'周期':<6}{'组':<22}{'中位Δ':>8}{'Δ>0占比':>9}{'最好':>8}{'最差':>8}{'样本':>6}"
        print(header2)
        print("-" * len(header2))
        for horizon in horizons:
            for arm in arms:
                if arm == "none":
                    continue
                values = [row["cagr_delta"] for row in rows
                          if row["horizon"] == horizon and row["arm"] == arm
                          and row["cagr_delta"] is not None]
                if not values:
                    continue
                item = dict(horizon=horizon, arm=arm, n=len(values),
                            median=_median(values),
                            share=100 * sum(1 for value in values if value > 0) / len(values),
                            best=max(values), worst=min(values))
                phase.append(item)
                print(f"{HORIZON_LABEL[horizon]:<6}{ARM_LABEL.get(arm, arm):<22}"
                      f"{item['median']:>+8.2f}{item['share']:>8.0f}%"
                      f"{item['best']:>+8.2f}{item['worst']:>+8.2f}{item['n']:>6}")

    holdings = [item for period in baselines for item in period["holdings"]]
    maes = [item["mae_pct"] for item in holdings if item["mae_pct"] is not None]
    mfes = [item["mfe_pct"] for item in holdings if item["mfe_pct"] is not None]
    print(f"\n基线持仓 {len(holdings)} 笔（{len(used)} 个策略，{len(windows)} 个窗口）的极值分布")
    for threshold in (5, 8, 10, 12, 15):
        share = 100 * sum(1 for value in maes if value <= -threshold) / len(maes) if maes else 0
        taken = 100 * sum(1 for value in mfes if value >= threshold) / len(mfes) if mfes else 0
        print(f"  浮亏到过 {-threshold:>4}%：{share:5.1f}%    浮盈到过 {threshold:>4}%：{taken:5.1f}%")
    if maes and mfes:
        print(f"  中位数：最大浮亏 {statistics.median(maes):.1f}% / 最大浮盈 {statistics.median(mfes):.1f}%")

    if skipped:
        print(f"\n跳过 {len(skipped)} 项，前 3 条：")
        for line in skipped[:3]:
            print("  -", line)

    if args.out:
        write_report(Path(args.out), args, windows, used, summaries, stability, maes, mfes, phase)
        print(f"\n报告已写入 {args.out}")
    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps({
            "as_of": end.isoformat(), "fill": args.fill,
            "offsets_requested": args.offsets, "complete_phases": args.complete_phases,
            "picked": {h: [item["id"] for item in picked[h]] for h in horizons},
            "rows": rows, "skipped": skipped,
        }, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        print(f"明细已写入 {args.out_json}")
    return 0


def write_report(path: Path, args, windows, used, summaries, stability, maes, mfes, phase=()) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# 退出规则回测：候选参数的同号检验",
        "",
        f"- 窗口：{'、'.join(f'W{no} {chunk[0]}→{chunk[-1]}' for no, chunk in windows)}",
        f"- 样本：{len(used)} 个活跃策略（" + "、".join(
            f"{HORIZON_LABEL[h]} {sum(1 for u in used if u['horizon'] == h)}" for h in HORIZONS) + "）",
        f"- 口径：信号日收盘选股、次日 {args.fill} 成交，涨跌停/停牌/费用/`{DEFAULT_MARKET_BUDGET}` 预算与线上一致；唯一变量 `exits`",
        "",
        "## 样本",
        "",
        "| 周期 | 策略 | 调仓 | 持仓 |",
        "|---|---|---|---|",
    ]
    for item in used:
        lines.append(f"| {HORIZON_LABEL[item['horizon']]} | {item['name']}（{item['id']}） | "
                     f"{item['rebalance']} 日 | {item['top_n']} 只 |")

    for no, chunk in windows:
        lines += ["", f"## 窗口 {no}（{chunk[0]} → {chunk[-1]}）", ""]
        for horizon in HORIZONS:
            rows = summaries.get(no, {}).get(horizon)
            if not rows:
                continue
            lines += [f"### {HORIZON_LABEL[horizon]}", "",
                      "| 组 | 中位年化 | Δ年化 | 改善占比 | Δ回撤 | Δ换手 | 触发 |",
                      "|---|---|---|---|---|---|---|"]
            for item in rows:
                improved = "—" if item["improved"] is None or item["arm"] == "none" else f"{item['improved']:.0f}%"
                lines.append(
                    f"| {ARM_LABEL.get(item['arm'], item['arm'])} | {_fmt(item['median_cagr'])}% | "
                    f"{_fmt(item['median_delta'])}pp | {improved} | {_fmt(item['median_dd_delta'])}pp | "
                    f"{_fmt(item['median_turnover_delta'], 0)}pp | {item['exits']} |"
                )

    if stability:
        lines += ["", "## 同号检验", "",
                  "| 周期 | 组 | " + " | ".join(f"ΔW{no}" for no, _ in windows) + " | 同号 | 两窗均改善 |",
                  "|---|---|" + "|".join("---" for _ in windows) + "|---|---|"]
        for item in stability:
            lines.append(
                f"| {HORIZON_LABEL[item['horizon']]} | {ARM_LABEL.get(item['arm'], item['arm'])} | "
                + " | ".join(f"{value:+.2f}pp" for value in item["values"])
                + f" | {'是' if item['same_sign'] else '否'} | {'是' if item['both_improved'] else '否'} |"
            )

    if phase:
        lines += ["", "## 相位稳健（跨窗口 × 起点相位）", "",
                  "| 周期 | 组 | 中位 Δ年化 | Δ>0 占比 | 最好 | 最差 | 样本 |",
                  "|---|---|---|---|---|---|---|"]
        for item in phase:
            lines.append(
                f"| {HORIZON_LABEL[item['horizon']]} | {ARM_LABEL.get(item['arm'], item['arm'])} | "
                f"{item['median']:+.2f}pp | {item['share']:.0f}% | {item['best']:+.2f}pp | "
                f"{item['worst']:+.2f}pp | {item['n']} |"
            )

    lines += ["", "## 规则是否有机会触发（基线持仓极值）", "",
              f"共 {len(maes)} 笔。", "",
              "| 阈值 | 浮亏到过 | 浮盈到过 |", "|---|---|---|"]
    for threshold in (5, 8, 10, 12, 15):
        low = 100 * sum(1 for value in maes if value <= -threshold) / len(maes) if maes else 0
        high = 100 * sum(1 for value in mfes if value >= threshold) / len(mfes) if mfes else 0
        lines.append(f"| ±{threshold}% | {low:.1f}% | {high:.1f}% |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
