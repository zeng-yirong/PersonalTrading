"""退出规则的 A/B：同一候选、同一预算、同一区间，只改止损/止盈/移动止损。

    python scripts/exit_ab.py --strategy a14-below-book-repair
    python scripts/exit_ab.py --preset 破净 --days 730 --stop 10 --take 20
    python scripts/exit_ab.py --strategy a01-deep-value --arms none,stop,trail

为什么必须先跑这个再谈参数：8% 止损在一只从来只跌 6% 的票上永远不会触发，设了等于
没设；而一个"止盈 15%"可能只是把右尾砍掉、把年化压低。脚本除了收益回撤，还输出
每笔持仓的 MAE / MFE 分布，直接回答"规则 binding 不 binding"。
"""

from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.backtest import service as backtest_service  # noqa: E402
from app.backtest.budget import DEFAULT_MARKET_BUDGET  # noqa: E402
from app.data import store as panel  # noqa: E402
from app.strategy import store as strategy_store  # noqa: E402
from app.strategy.horizon import params_for  # noqa: E402

DEFAULT_ARMS = "none,stop,take,both,trail"


def arms_from(args) -> list[tuple[str, dict]]:
    """每条对照只改退出参数，其他一切共享。"""
    stop = {"stop_loss_pct": args.stop}
    take = {"take_profit_pct": args.take}
    trail = {"trailing_stop_pct": args.trail}
    catalog = {
        "none": ("无退出", {}),
        "stop": (f"止损 {args.stop:g}%", stop),
        "take": (f"止盈 {args.take:g}%", take),
        "both": (f"止损 {args.stop:g}% + 止盈 {args.take:g}%", {**stop, **take}),
        "trail": (f"移动止损 {args.trail:g}%", trail),
        "stop_trail": (f"止损 {args.stop:g}% + 移动止损 {args.trail:g}%", {**stop, **trail}),
    }
    picked = [name.strip() for name in args.arms.split(",") if name.strip()]
    unknown = [name for name in picked if name not in catalog]
    if unknown:
        raise SystemExit(f"不认识的对照组：{'、'.join(unknown)}（可用：{'、'.join(catalog)}）")
    return [(catalog[name][0], catalog[name][1]) for name in picked]


def find_strategy(args) -> dict:
    library = strategy_store.list_strategies()
    if args.strategy:
        for item in library:
            if item["id"] == args.strategy:
                return item
        raise SystemExit(f"策略库里没有 {args.strategy}")
    if args.preset:
        matches = [item for item in library if args.preset in item["name"]]
        if not matches:
            raise SystemExit(f"没有名称包含「{args.preset}」的策略")
        matches.sort(key=lambda item: item["id"])
        return matches[0]
    raise SystemExit("请用 --strategy <id> 或 --preset <名称片段> 指定一个策略")


def payload_for(strategy: dict, rule: dict, args, start, end, label: str) -> dict:
    params = params_for(strategy["horizon"], strategy.get("params"))
    return {
        "title": f"{strategy['name']} · {label}",
        "query": strategy["query"],
        "start": start.isoformat(),
        "end": end.isoformat(),
        "rebalance": args.rebalance or params["rebalance"],
        "top_n": args.top_n or params["top_n"],
        "fill": args.fill,
        "budget_mode": DEFAULT_MARKET_BUDGET,
        "exits": rule,
    }


def _pct(value, digits=2):
    return "—" if value is None else f"{value:+.{digits}f}"


def _share(values, predicate):
    return 0.0 if not values else 100 * sum(1 for value in values if predicate(value)) / len(values)


def _forward_return(symbol: str, exit_date: str, exit_price: float, horizon: int):
    """出场后第 N 个交易日相对出场价的涨跌（未复权，短窗口足够）。"""
    if not exit_price:
        return None
    with panel.session(read_only=True) as conn:
        rows = conn.execute(
            "SELECT close FROM daily WHERE symbol = ? AND trade_date >= ? "
            "ORDER BY trade_date LIMIT ?",
            [symbol, exit_date, horizon + 1],
        ).fetchall()
    if len(rows) <= horizon or not rows[horizon][0]:
        return None
    return (float(rows[horizon][0]) / exit_price - 1) * 100


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="退出规则 A/B")
    parser.add_argument("--strategy")
    parser.add_argument("--preset")
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--rebalance", type=int, default=0)
    parser.add_argument("--top-n", type=int, default=0)
    parser.add_argument("--fill", choices=("close", "open"), default="close")
    parser.add_argument("--stop", type=float, default=8.0)
    parser.add_argument("--take", type=float, default=15.0)
    parser.add_argument("--trail", type=float, default=5.0)
    parser.add_argument("--arms", default=DEFAULT_ARMS)
    args = parser.parse_args(argv)

    strategy = find_strategy(args)
    end = panel.latest_trade_date()
    if end is None:
        raise SystemExit("面板里没有行情")
    days = panel.get_trade_days(end=end)
    if not days:
        raise SystemExit("面板里没有交易日")
    start = days[max(0, len(days) - args.days)]
    params = params_for(strategy["horizon"], strategy.get("params"))
    print(
        f"策略 {strategy['id']}「{strategy['name']}」· {strategy['horizon']} · "
        f"调仓 {args.rebalance or params['rebalance']} 日 · 持仓 {args.top_n or params['top_n']} 只\n"
        f"区间 {start} → {end}（{args.days} 个交易日）· 成交 {args.fill} · 预算 {DEFAULT_MARKET_BUDGET}\n"
    )

    results = []
    for label, rule in arms_from(args):
        payload = payload_for(strategy, rule, args, start, end, label)
        try:
            result = backtest_service.run(payload)
        except Exception as exc:  # noqa: BLE001 - 一条对照失败不掩盖其他对照
            print(f"[失败] {label}：{type(exc).__name__}: {exc}")
            continue
        results.append((label, result))

    if not results:
        return 1

    header = (f"{'组':<22}{'年化':>8}{'总收益':>9}{'超额年化':>10}{'最大回撤':>10}"
              f"{'换手':>8}{'费用':>7}{'成交':>6}  出场(stop/take/trail/time)")
    print(header)
    print("-" * len(header))
    for label, result in results:
        metric = result["metrics"]
        exits = metric.get("exits") or {}
        print(
            f"{label:<22}{_pct(metric['cagr_pct']):>8}{_pct(metric['total_return_pct']):>9}"
            f"{_pct(metric['excess_cagr_pct']):>10}{metric['max_drawdown_pct']:>10.2f}"
            f"{metric['turnover_pct']:>8.0f}{metric['fee_drag_pct']:>7.2f}{metric['trades']:>6}"
            f"  {exits.get('stop', 0)}/{exits.get('take', 0)}/{exits.get('trail', 0)}/{exits.get('time', 0)}"
        )

    # 规则到底 binding 不 binding：看基线里每笔持仓的浮亏浮盈分布。
    baseline = results[0][1]
    holdings = [item for row in baseline["periods"] for item in row["holdings"]]
    if holdings:
        maes = [item["mae_pct"] for item in holdings if item["mae_pct"] is not None]
        mfes = [item["mfe_pct"] for item in holdings if item["mfe_pct"] is not None]
        if maes and mfes:
            print("\n基线持仓的极值分布（决定规则是否有机会触发）")
            print(f"  浮亏曾达到 -{args.stop:g}% 的持仓：{_share(maes, lambda v: v <= -args.stop):.0f}%")
            print(f"  浮盈曾达到 +{args.take:g}% 的持仓：{_share(mfes, lambda v: v >= args.take):.0f}%")
            print(f"  中位数：最大浮亏 {statistics.median(maes):.1f}% / 最大浮盈 {statistics.median(mfes):.1f}%")

    # 被止损赶出去之后，价格是不是又涨回来了（同一笔只算一次）。
    stopped = {
        (item["symbol"], item["exit_date"], item["exit_price"])
        for label, result in results if "止损" in label
        for row in result["periods"]
        for item in row["holdings"]
        if str(item.get("exit_reason") or "").startswith("止损")
    }
    if stopped:
        print("\n止损之后发生了什么")
        for horizon in (5, 10):
            values = [value for symbol, day, price in sorted(stopped)
                      if (value := _forward_return(symbol, day, price, horizon)) is not None]
            if values:
                print(f"  止损后 {horizon} 个交易日：平均 {statistics.fmean(values):+.2f}%，"
                      f"上涨占比 {_share(values, lambda v: v > 0):.0f}%（{len(values)} 笔）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
