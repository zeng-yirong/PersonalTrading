"""Generate recommendations from the latest closed trading session."""

import logging
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from math import isfinite

from app.data import fingerprint, store as panel
from app.overall import store as overall
from app.picks import store
from app.screener import ranking, snapshot
from app.screener.query import ScreenQuery
from app.strategy import store as strategies

CN = timezone(timedelta(hours=8))
CLOSE = time(15)
VERSION = "picks-v1"
GROUPS = ("short", "mid", "long")
MAX_BATCH_AGE = 10
MIN_AMOUNT = 50_000_000
LOG = logging.getLogger(__name__)


def clock():
    return datetime.now(CN)


def positive(value):
    return isinstance(value, (int, float)) and isfinite(value) and value > 0


def cutoff(now):
    """Today's session becomes eligible at close."""
    return now.date() if now.time() >= CLOSE else now.date() - timedelta(days=1)


def _recommendation_window(now):
    days = panel.get_trade_days()
    as_of = cutoff(now)
    past = [day for day in days if day <= as_of]
    target = next((day for day in days if day > as_of), None)
    return past, target


def _full_window(record, end, length):
    try:
        start = date.fromisoformat(record.get("start") or "")
        return record.get("end") == end.isoformat() and (end - start).days >= length
    except ValueError:
        return False


def qualified(batch, day, days, champions):
    if not champions:
        return [], "还没有正式策略（champion）：请先在策略库把观察期结束的策略升为正式"
    if batch is None:
        return [], "没有有效的整批策略回测"
    end = date.fromisoformat(batch["as_of"])
    if sum(end < session <= day for session in days) > MAX_BATCH_AGE:
        return [], "策略回测批次超过 10 个交易日"
    if not any(row.get("benchmark_endpoints") for row in batch["rows"]):
        return [], "策略回测批次缺少完整窗口依据：请重跑 python scripts/preset_backtest.py"
    active = {item["id"]: item for item in champions}
    winners = {}
    for row in batch["rows"]:
        group = row.get("horizon")
        strategy = active.get(row["id"])
        two = row.get("year2") or {}
        if (strategy is None or group not in GROUPS or strategy["horizon"] != group
                or row.get("status") != "ok" or row.get("query") != strategy["query"]
                or not strategy.get("invalidation")
                or (strategy["query"].get("universe") or {}).get(
                    "asset_type", strategy["query"].get("asset_type")
                ) == "etf"
                or not row.get("benchmark_endpoints") or not two.get("benchmark_endpoints")
                or not positive(row.get("excess_cagr_pct")) or not positive(two.get("excess_cagr_pct"))
                or not _full_window(row, end, 365) or not _full_window(two, end, 730)):
            continue
        key = (-row["excess_cagr_pct"], row["id"])
        if group not in winners or key < winners[group][0]:
            winners[group] = (key, strategy, row)
    return (
        [(winners[group][1], winners[group][2]) for group in GROUPS if group in winners],
        "没有合格正式策略（须用新版批量回测，且两个完整窗口超额均为正）",
    )


def candidates(conn, day, days, strategy, grade):
    if len(days) < 60:
        return []
    query = ScreenQuery.from_dict(strategy["query"])
    query.asset_type = "stock"
    query.exclude_st = True
    where, params = query.where()
    fields = sorted({f.field for f in query.filters} | {item["field"] for item in query.sort})
    select = ", ".join(f'"{field}"' for field in fields)
    sort = query.order_columns() if query.sort else "amount DESC NULLS LAST, symbol ASC"
    rows = conn.execute(
        f"""SELECT symbol, name, industry, close, ts_code{', ' + select if fields else ''}
            FROM screen_snapshot
            WHERE trade_date = ? AND ({where}) AND isfinite(close) AND close > 0
              AND symbol IN (
                SELECT d.symbol FROM daily d JOIN symbols s ON d.symbol = s.symbol
                 WHERE d.trade_date IN ({', '.join('?' for _ in range(20))})
                   AND d.amount IS NOT NULL AND isfinite(d.amount)
                   AND s.list_date <= ?
                 GROUP BY d.symbol
                HAVING COUNT(*) = 20 AND AVG(d.amount) >= ?
                   AND COUNT(*) FILTER (WHERE d.trade_date = ? AND d.close > 0
                                         AND d.volume > 0) = 1
              )
            ORDER BY {sort}""",
        [day, *params, *days[-20:], days[-60], MIN_AMOUNT, day],
    ).fetchall()
    result = []
    for rank, (symbol, name, industry, close, ts_code, *values) in enumerate(rows, 1):
        actuals = dict(zip(fields, values))
        result.append({
            "symbol": symbol, "name": name, "industry": industry or "未知", "close": close,
            "ts_code": ts_code,
            "source": {
                "strategy_id": strategy["id"], "name": strategy["name"],
                "horizon": grade["horizon"], "strategy_rank": rank,
                "one_year_excess": grade["excess_cagr_pct"],
                "two_year_excess": grade["year2"]["excess_cagr_pct"],
                "query": strategy["query"],
                "matches": [{**condition, "observed": actuals[condition["field"]]}
                            for condition in query.to_dict()["filters"]],
                "invalidation": strategy["invalidation"],
            },
        })
    return result


def _price_range(close):
    price = Decimal(str(close))
    low = (price * Decimal("0.985")).quantize(Decimal("0.01"), rounding=ROUND_CEILING)
    high = (price * Decimal("1.015")).quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
    return float(low), float(high)


def combine(groups):
    items = {}
    for group in groups:
        for row in group:
            item = items.setdefault(row["symbol"], {key: value for key, value in row.items()
                                                   if key != "source"})
            item.setdefault("sources", []).append(row["source"])
    def order(source):
        return (source["strategy_rank"], GROUPS.index(source["horizon"]))

    industry_counts, strategy_counts, picks = {}, {}, []
    for item in items.values():
        item["sources"].sort(key=order)
    for item in sorted(items.values(), key=lambda item: (order(item["sources"][0]), item["symbol"])):
        source = item["sources"][0]
        strategy, industry = source["strategy_id"], item["industry"]
        if strategy_counts.get(strategy, 0) >= 4 or industry_counts.get(industry, 0) >= 3:
            continue
        strategy_counts[strategy] = strategy_counts.get(strategy, 0) + 1
        industry_counts[industry] = industry_counts.get(industry, 0) + 1
        low, high = _price_range(item["close"])
        picks.append({**item, "rank": len(picks) + 1, "primary_strategy_id": strategy,
                      "entry_low": low, "entry_high": high,
                      "invalidation": source["invalidation"],
                      "risk": "仅尝试次日开盘；停牌、涨停不可买或越出入场区间则不买"})
        if len(picks) == 10:
            break
    for pick in picks:
        pick["max_position_pct"] = min(10, 100 / len(picks))
    return picks


def generate():
    past, target = _recommendation_window(clock())
    if not past:
        return {"status": "not_ready", "reason": "缺少已收盘交易日日历，无法确定信号日", "picks": []}
    day = past[-1]
    existing = store.get(day)
    if existing and existing["status"] == "generated" and existing["picks"]:
        return existing
    # 空清单不冻结信号日：策略升正式或回测批次更新后允许重算。
    if not target:
        return store.save(day, None, "not_ready", "缺少目标交易日日历", version=VERSION)
    panel_day = panel.latest_trade_date()
    if panel_day is None or panel_day < day:
        return store.save(day, target, "not_ready", f"信号日 {day} 的收盘数据尚未就绪", version=VERSION)
    try:
        return _build_batch(day, target, past)
    except Exception as exc:
        LOG.exception("今日推荐生成失败：%s", day)
        return store.save(day, target, "not_ready", f"生成失败（{type(exc).__name__}），可重试",
                          version=VERSION)


def _build_batch(day, target, past):
    identity = fingerprint.current(through=day)
    if identity["as_of"] != day.isoformat():
        return store.save(day, target, "not_ready", "面板日期变动，请重试", version=VERSION)
    if len(past) >= 2:
        with panel.session(read_only=True) as conn:
            coverage = dict(conn.execute(
                "SELECT trade_date, COUNT(*) FROM daily WHERE trade_date IN (?, ?) GROUP BY trade_date",
                past[-2:],
            ).fetchall())
        if coverage.get(day, 0) < coverage.get(past[-2], 0) * 0.9:
            return store.save(day, target, "not_ready", "当日日线行数不足前一交易日的 90%，疑似未写完",
                              version=VERSION)
    gate = overall.latest_gate()
    if gate and gate["as_of"] != day.isoformat():
        gate = None
    batch = ranking.latest(day)
    selected, reason = qualified(batch, day, past, strategies.list_strategies("champion"))
    picks = []
    if selected:
        if len(past) < 60:
            return store.save(day, target, "not_ready", "交易日历不足 60 日", version=VERSION)
        # A snapshot cached earlier on the same day may predate the completed sync.
        snapshot.build(day)
        with panel.session(read_only=True) as conn:
            snap_day = conn.execute("SELECT trade_date FROM screen_meta").fetchone()[0]
            panel_day = conn.execute("SELECT MAX(trade_date) FROM daily WHERE trade_date <= ?", [day]).fetchone()[0]
            if snap_day != day or panel_day != day:
                return store.save(day, target, "not_ready", "面板日期变动，请重试", version=VERSION)
            picks = combine(candidates(conn, day, past, strategy, grade) for strategy, grade in selected)
        reason = "" if picks else "正式策略没有命中可推荐标的"
    return store.save(day, target, "generated", reason, version=VERSION,
                      fingerprint=identity, ranking_id=batch["id"] if batch else None,
                      gate=gate, picks=picks)


def current(day=None):
    if day:
        return store.get(day)
    now = clock()
    past, target = _recommendation_window(now)
    if not past:
        return None
    latest = past[-1]
    batch = store.get(latest) or {
        "trade_date": latest.isoformat(), "status": "not_generated", "reason": "该信号日尚未生成", "picks": [],
    }
    target_date = batch["for_date"] if batch["status"] == "generated" else (target.isoformat() if target else None)
    return {**batch, "for_date": target_date, "target_is_today": target_date == now.date().isoformat()}


def history():
    past, _ = _recommendation_window(clock())
    window = past[-6:]
    # The latest closed signal day belongs to the current card, even before generation.
    recent = list(zip(window, window[1:]))
    if not recent:
        return {"days": []}
    saved = {row["trade_date"]: row for row in store.records(recent[0][0], recent[-1][0])}
    return {"days": [
        saved.get(day.isoformat()) or {
            "trade_date": day.isoformat(), "for_date": target.isoformat() if target else None,
            "status": "not_generated", "reason": "该交易日尚未生成", "picks": [],
        }
        for day, target in reversed(recent)
    ]}
