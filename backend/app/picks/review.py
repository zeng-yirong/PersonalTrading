"""Replay next-session open fills and measure two fixed trading-day horizons."""

from datetime import date, timedelta

from app.backtest.engine import LIMIT_TOLERANCE
from app.data import store as panel
from app.picks import service, store

BENCHMARK = "000300.SH"


def evaluate(pick, entry_day, fifth_day, latest, bars, up_limit, index):
    result = {
        "entry_date": entry_day.isoformat(),
        "entry_status": "pending", "entry_price": None, "reason": "",
        "t1": {"date": entry_day.isoformat(), "status": "pending"},
        "t5": {"date": fifth_day.isoformat() if fifth_day else None, "status": "pending"},
    }
    if latest is None or latest < entry_day:
        return result
    bar = bars.get(entry_day)
    price = bar.get("open") if bar else None
    result["entry_price"] = price
    reason = ""
    if bar and bar.get("volume") == 0:
        reason = "停牌或无成交"
    elif not bar or not service.positive(price) or not service.positive(bar.get("volume")):
        result.update(entry_status="missing", reason="缺开盘行情或停牌证据")
        return result
    elif service.positive(up_limit) and price >= up_limit * LIMIT_TOLERANCE:
        reason = "开盘涨停不可买"
    elif price > pick["close"] * 1.03:
        reason = "高开超过 3%，不追"
    elif not pick["entry_low"] <= price <= pick["entry_high"]:
        reason = "开盘价不在入场区间"
    if reason:
        result.update(entry_status="unfillable", reason=reason)
        result["t1"]["status"] = result["t5"]["status"] = "not_applicable"
        return result
    if not service.positive(up_limit):
        result.update(entry_status="missing", reason="缺涨停价，无法验证开盘可成交性")
        return result
    result["entry_status"] = "filled"
    bench_entry = (index.get(entry_day) or {}).get("open")
    for key, end in (("t1", entry_day), ("t5", fifth_day)):
        if end is None or end > latest:
            continue
        mark = bars.get(end) or {}
        values = (bar.get("adj"), mark.get("close"), mark.get("adj"),
                  bench_entry, (index.get(end) or {}).get("close"))
        if not all(map(service.positive, values)):
            result[key].update(status="missing", reason="缺复权、收盘价或基准行情")
            continue
        entry_adj, close, close_adj, base_open, base_close = values
        ret = (close * close_adj / (price * entry_adj) - 1) * 100
        excess = ret - (base_close / base_open - 1) * 100
        result[key].update(status="complete", return_pct=round(ret, 8), excess_pct=round(excess, 8))
        if key == "t5":
            value = result[key]["excess_pct"]
            result[key]["outcome"] = "correct" if value > 1 else "wrong" if value < -1 else "neutral"
    return result


def _targets(days, batch):
    return [day for day in days if day > date.fromisoformat(batch["trade_date"])][:5]


def refresh():
    cutoff = service.cutoff(service.clock())
    days = panel.get_trade_days()
    updates = []
    with panel.session(read_only=True) as conn:
        latest = conn.execute("SELECT MAX(trade_date) FROM daily WHERE trade_date <= ?", [cutoff]).fetchone()[0]
        has_index = panel.table_exists(conn, "index_daily")
        has_limits = panel.table_exists(conn, "stk_limit")
        for batch in store.records(generated=True):
            if not batch["picks"] or not batch["for_date"]:
                continue
            entry = date.fromisoformat(batch["for_date"])
            targets = _targets(days, batch)
            fifth = targets[4] if len(targets) >= 5 and targets[0] == entry else None
            if latest is None or latest < entry:
                continue
            marks = [entry, fifth] if fifth and fifth <= latest else [entry]
            placeholders = ", ".join("?" for _ in marks)
            index = {
                day: {"open": open_price, "close": close}
                for day, open_price, close in conn.execute(
                    f"SELECT trade_date, open, close FROM index_daily "
                    f"WHERE ts_code = ? AND trade_date IN ({placeholders})", [BENCHMARK, *marks]
                ).fetchall()
            } if has_index else {}
            symbols = [item["symbol"] for item in batch["picks"]]
            bars = {key: {} for key in symbols}
            for symbol, day, opening, close, volume, adj in conn.execute(
                f"SELECT symbol, trade_date, open, close, volume, adj_factor FROM daily "
                f"WHERE trade_date IN ({placeholders}) AND symbol IN ({', '.join('?' for _ in symbols)})",
                [*marks, *symbols],
            ).fetchall():
                bars[symbol][day] = {"open": opening, "close": close, "volume": volume, "adj": adj}
            codes = [item["ts_code"] for item in batch["picks"]]
            limits = dict(conn.execute(
                f"SELECT ts_code, up_limit FROM stk_limit WHERE trade_date = ? "
                f"AND ts_code IN ({', '.join('?' for _ in codes)})", [entry, *codes],
            ).fetchall()) if has_limits else {}
            for item in batch["picks"]:
                result = evaluate(item, entry, fifth, latest, bars[item["symbol"]], limits.get(item["ts_code"]), index)
                if item["review"] != result:
                    updates.append((item["id"], result))
    store.save_reviews(updates)
    return {"updated": len(updates)}


def summarize(batch, expected_t5=None):
    reviews = [pick["review"] or {} for pick in batch["picks"]]
    fills = [item for item in reviews if item.get("entry_status") == "filled"]
    unfilled = sum(item.get("entry_status") == "unfillable" for item in reviews)
    unknown = len(reviews) - len(fills) - unfilled
    t1 = [item["t1"]["excess_pct"] for item in fills if item["t1"]["status"] == "complete"]
    t5 = [item["t5"] for item in fills if item["t5"]["status"] == "complete"]
    hits = sum(item["outcome"] == "correct" for item in t5)
    misses = sum(item["outcome"] == "wrong" for item in t5)
    checked = len(fills) + unfilled
    return {
        **batch,
        "expected_t5": expected_t5.isoformat() if expected_t5 else None,
        "summary": {
            "recommended": len(reviews), "filled": len(fills), "unfillable": unfilled,
            "unknown_entry": unknown, "fill_rate_pct": 100 * len(fills) / checked if checked else None,
            "t1_count": len(t1), "t1_excess_pct": sum(t1) / len(t1) if t1 else None,
            "t5_count": len(t5), "t5_excess_pct": sum(item["excess_pct"] for item in t5) / len(t5) if t5 else None,
            "t5_complete": bool(fills) and not unknown and len(t5) == len(fills),
            "correct": hits, "wrong": misses, "neutral": len(t5) - hits - misses,
            "hit_rate_pct": 100 * hits / (hits + misses) if hits + misses else None,
            "sample_insufficient": hits + misses < 20,
        },
    }


def history(count=10):
    days = panel.get_trade_days()
    recent = [day for day in days if day <= service.cutoff(service.clock())][-count:]
    if not recent:
        return {"days": [], "latest_complete": None, "recent_summary": _rollup([])}
    records = {row["trade_date"]: row for row in store.records(recent[0])}
    def with_targets(batch):
        targets = _targets(days, batch)
        return summarize(batch, targets[4] if len(targets) == 5 else None)
    timeline = []
    for day in reversed(recent):
        key = day.isoformat()
        next_day = next((item for item in days if item > day), None)
        batch = records.get(key) or {
            "trade_date": key, "for_date": next_day.isoformat() if next_day else None,
            "status": "not_generated", "reason": "该交易日未生成", "picks": [],
        }
        timeline.append(with_targets(batch))
    latest = next((row for row in timeline if row["summary"]["t5_complete"]), None)
    if latest is None:
        latest = next(
            (row for batch in store.records(before=recent[0], generated=True)
             if (row := with_targets(batch))["summary"]["t5_complete"]),
            None,
        )
    return {"days": timeline, "latest_complete": latest, "recent_summary": _rollup(timeline)}


def _rollup(days):
    hits = sum(day["summary"]["correct"] for day in days)
    misses = sum(day["summary"]["wrong"] for day in days)
    neutral = sum(day["summary"]["neutral"] for day in days)
    return {"correct": hits, "wrong": misses, "neutral": neutral,
            "hit_rate_pct": 100 * hits / (hits + misses) if hits + misses else None,
            "sample_insufficient": hits + misses < 20}
