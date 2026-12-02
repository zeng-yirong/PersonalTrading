"""Generate recommendations from the latest closed trading session."""

import logging
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from math import isfinite

from app.data import fingerprint, store as panel
from app.overall import store as overall
from app.picks import store
from app.screener import snapshot
from app.screener.query import ScreenQuery
from app.strategy import stability, store as strategies

CN = timezone(timedelta(hours=8))
CLOSE = time(15)
VERSION = "picks-v3"
GROUPS = ("short", "mid", "long")
ELIGIBLE_STATUSES = {"watch", "champion"}
MIN_AMOUNT = 50_000_000
LOG = logging.getLogger(__name__)


def clock():
    return datetime.now(CN)


def cutoff(now):
    """Today's session becomes eligible at close."""
    return now.date() if now.time() >= CLOSE else now.date() - timedelta(days=1)


def _recommendation_window(now):
    days = panel.get_trade_days()
    as_of = cutoff(now)
    past = [day for day in days if day <= as_of]
    target = next((day for day in days if day > as_of), None)
    return past, target


def qualified(cohort, day, library):
    """Status sets eligibility; valid available grades order the candidates."""
    eligible = []
    for strategy in library:
        if strategy["status"] not in ELIGIBLE_STATUSES:
            continue
        query = strategy["query"]
        if (query.get("universe") or {}).get("asset_type", query.get("asset_type")) == "etf":
            continue  # this module only recommends stocks
        row = stability.grade(strategy, cohort) or {}
        try:
            end = date.fromisoformat(row["end"])
        except (KeyError, TypeError, ValueError):
            end = None
        value = row.get("median_return_pct")
        if end is None or end > day or not isinstance(value, (int, float)) or not isfinite(value):
            row = {}
        eligible.append((strategy, row))
    selected = sorted(eligible, key=lambda item: stability.sort_key({**item[0], "stability": item[1] or None}))[:1]
    return selected, "" if selected else "策略库没有处于观察或正式状态的选股策略"


def candidates(conn, day, days, strategy, grade):
    if len(days) < 60:
        return []
    query = ScreenQuery.from_dict(strategy["query"])
    query.asset_type = "stock"
    query.exclude_st = True
    where, params = query.where()
    fields = sorted({f.field for f in query.filters} | {item["field"] for item in query.sort})
    select = ", ".join(f'"{field}"' for field in fields)
    sort = query.order_columns()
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
                "horizon": strategy["horizon"], "strategy_rank": rank,
                "one_year_excess": grade.get("median_excess_cagr_pct"),
                "two_year_excess": (grade.get("year2") or {}).get("median_excess_cagr_pct"),
                "one_year_median_return": grade.get("median_return_pct"),
                "grade_end": grade.get("end"),
                "query": strategy["query"],
                "matches": [{**condition, "observed": actuals[condition["field"]]}
                            for condition in query.to_dict()["filters"]],
                "invalidation": strategy.get("invalidation") or "",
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
        horizon = source["horizon"]
        return (source["strategy_rank"], GROUPS.index(horizon) if horizon in GROUPS else len(GROUPS))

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
    selected, reason = qualified(stability.latest(through=day), day, strategies.list_strategies())
    picks = []
    selection = None
    if selected:
        strategy, grade = selected[0]
        selection = {"strategy_id": strategy["id"], "name": strategy["name"], "horizon": strategy["horizon"],
                     "definition": stability.definition(strategy), "grade": grade}
        existing = store.get(day)
        if (existing and existing["status"] == "generated" and existing["picks"]
                and existing["rule_version"] == VERSION
                and (existing["fingerprint"] or {}).get("selection") == selection):
            return existing
        if len(past) < 60:
            return store.save(day, target, "not_ready", "交易日历不足 60 日", version=VERSION)
        # A snapshot cached earlier on the same day may predate the completed sync.
        snapshot.build(day)
        with panel.session(read_only=True) as conn:
            snap_day = conn.execute("SELECT trade_date FROM screen_meta").fetchone()[0]
            panel_day = conn.execute("SELECT MAX(trade_date) FROM daily WHERE trade_date <= ?", [day]).fetchone()[0]
            if snap_day != day or panel_day != day:
                return store.save(day, target, "not_ready", "面板日期变动，请重试", version=VERSION)
            picks = combine([candidates(conn, day, past, strategy, grade)])
        reason = "" if picks else f"榜首策略「{strategy['name']}」没有命中可推荐标的，不用其他策略补位"
    identity["selection"] = selection
    return store.save(day, target, "generated", reason, version=VERSION,
                      fingerprint=identity, gate=gate, picks=picks, refresh_selection=True)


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
