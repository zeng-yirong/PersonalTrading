"""Generate recommendations from the latest closed trading session."""

import logging
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from math import isfinite

from app.config import settings
from app.data import fingerprint, store as panel
from app.overall import gate as gate_engine
from app.overall import store as overall
from app.picks import agent as picks_agent
from app.picks import store
from app.screener import snapshot
from app.screener.query import ScreenQuery
from app.strategy import stability, store as strategies

CN = timezone(timedelta(hours=8))
CLOSE = time(15)
VERSION = "picks-v4"
GROUPS = ("short", "mid", "long")
ELIGIBLE_STATUSES = {"watch", "champion"}
MAX_STRATEGIES = 3          # 今日推荐取「策略榜」前 3 名观察/正式策略（不再只取第 1 名）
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
    selected = sorted(eligible, key=lambda item: stability.sort_key({**item[0], "stability": item[1] or None}))[:MAX_STRATEGIES]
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
            # 策略实际读到的字段值也留在候选里：Agent 判「买入/观察/放弃」时引用它们，
            # 落库后还能按同一份材料重放，不必再查快照。
            **actuals,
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


def _source_order(source):
    horizon = source["horizon"]
    return (source["strategy_rank"], GROUPS.index(horizon) if horizon in GROUPS else len(GROUPS))


def _items(groups):
    """Merge rows into per-symbol items, keeping every strategy that hit."""
    items = {}
    for group in groups:
        for row in group:
            item = items.setdefault(row["symbol"], {key: value for key, value in row.items()
                                                   if key != "source"})
            item.setdefault("sources", []).append(row["source"])
    for item in items.values():
        item["sources"].sort(key=_source_order)
    return items


def _ordered(items, key=None):
    values = list(items.values())
    if key is None:
        return sorted(values, key=lambda item: (_source_order(item["sources"][0]), item["symbol"]))
    return sorted(values, key=key)


def _fill(rows):
    """Apply the deterministic portfolio rules to an ordered list of items.

    The Agent may reorder and drop names; it does not change these caps, the
    reference size or the entry interval.
    """
    total_cap = max(1, int(settings.picks_max_total))
    per_strategy = max(1, int(settings.picks_max_per_strategy))
    per_industry = max(1, int(settings.picks_max_per_industry))
    industry_counts, strategy_counts, picks = {}, {}, []
    for item in rows:
        source = item["sources"][0]
        strategy, industry = source["strategy_id"], item["industry"]
        if strategy_counts.get(strategy, 0) >= per_strategy or industry_counts.get(industry, 0) >= per_industry:
            continue
        strategy_counts[strategy] = strategy_counts.get(strategy, 0) + 1
        industry_counts[industry] = industry_counts.get(industry, 0) + 1
        low, high = _price_range(item["close"])
        picks.append({**item, "rank": len(picks) + 1, "primary_strategy_id": strategy,
                      "entry_low": low, "entry_high": high,
                      "invalidation": source["invalidation"],
                      "risk": "仅尝试次日开盘；停牌、涨停不可买或越出入场区间则不买"})
        if len(picks) == total_cap:
            break
    for pick in picks:
        pick["max_position_pct"] = min(10, 100 / len(picks))
    return picks


def combine(groups):
    return _fill(_ordered(_items(groups)))


def _watch_row(row, intent):
    source = row.get("source") or {}
    return {"symbol": row["symbol"], "name": row.get("name") or row["symbol"],
            "industry": row.get("industry") or "未知",
            "rank": source.get("strategy_rank"), "close": row.get("close"), "intent": intent}


def review(pool, day, strategy):
    """Layer ③ → ④: the Agent judges, these rules size and cap.

    A degraded verdict (off, no key, call failure) falls back to the rank list so
    the morning sheet is never empty for an infrastructure reason — but every
    pick then carries 「未评估」 and the batch says why.
    """
    pool = list(pool)[: max(1, int(settings.picks_agent_pool))]
    verdict = picks_agent.assess(pool, day=day, strategy=strategy)
    items = verdict["items"]
    meta = {
        "version": verdict["version"], "model": verdict["model"], "status": verdict["status"],
        "reason": verdict["reason"], "pool": len(pool),
        "evaluated": sum(1 for intent in items.values() if intent["action"] != picks_agent.UNASSESSED),
        "calls": verdict["calls"], "prompt_tokens": verdict["prompt_tokens"],
        "completion_tokens": verdict["completion_tokens"],
        "buy": 0, "watch": 0, "abandon": 0, "unassessed": 0,
        "watch_list": [], "abandon_list": [], "unassessed_list": [],
    }
    if verdict["status"] in ("disabled", "unavailable", "failed"):
        picks = combine([pool])
        for pick in picks:
            pick["intent"] = picks_agent.unassessed(verdict["reason"] or "Agent 未参与判断")
        meta.update(buy=len(picks), unassessed=len(pool),
                    unassessed_list=[_watch_row(row, items[row["symbol"]]) for row in pool])
        return picks, meta

    buckets = {"观察": [], "放弃": [], picks_agent.UNASSESSED: []}
    bought = []
    for row in pool:
        intent = items.get(row["symbol"]) or picks_agent.unassessed("未评估")
        if intent["action"] == "买入":
            bought.append((intent["priority"], row))
        else:
            buckets.setdefault(intent["action"], []).append(_watch_row(row, intent))
    merged = _items([[row for _, row in bought]])
    intent_of = {row["symbol"]: items[row["symbol"]] for _, row in bought}
    ordered = _ordered(merged, key=lambda item: (intent_of[item["symbol"]]["priority"],
                                                 _source_order(item["sources"][0]), item["symbol"]))
    picks = _fill(ordered)
    chosen = {pick["symbol"] for pick in picks}
    for pick in picks:
        pick["intent"] = intent_of[pick["symbol"]]
    # 被策略/行业配额挡在清单外的「买入」也留在观察里，说明原因，不悄悄丢掉。
    for row in pool:
        intent = items.get(row["symbol"]) or {}
        if intent.get("action") == "买入" and row["symbol"] not in chosen:
            buckets["观察"].append(_watch_row(row, {**intent, "reason": intent["reason"] + "（配额已满，未进入清单）"}))
    meta.update(buy=len(picks), watch=len(buckets["观察"]), abandon=len(buckets["放弃"]),
                unassessed=len(buckets[picks_agent.UNASSESSED]),
                watch_list=buckets["观察"], abandon_list=buckets["放弃"],
                unassessed_list=buckets[picks_agent.UNASSESSED])
    if not picks:
        if meta["unassessed"] == len(pool):
            meta["reason"] = meta["reason"] or "模型没有给出可用的逐股判断，清单为空"
        elif not bought:
            meta["reason"] = meta["reason"] or "Agent 放弃全部候选"
        else:
            meta["reason"] = meta["reason"] or "买入意向均被策略/行业配额挡下"
    return picks, meta


def generate(force: bool = False):
    """生成（或复用）当天的清单。

    ``force=False`` 时，同一信号日、同一策略、同一份面板数据、同一规则版本
    直接返回已存的清单，不再问模型——刷新页面、重复点按钮都不该花钱。
    """
    try:
        past, target = _recommendation_window(clock())
    except Exception as exc:  # noqa: BLE001 - 面板被占用时不写库，只回报
        LOG.warning("今日推荐生成读取面板失败：%s", exc)
        return {"status": "not_ready", "reason": PANEL_DOWN, "picks": []}
    if not past:
        return {"status": "not_ready", "reason": "缺少已收盘交易日日历，无法确定信号日", "picks": []}
    day = past[-1]
    if not target:
        return store.save(day, None, "not_ready", "缺少目标交易日日历", version=VERSION)
    panel_day = panel.latest_trade_date()
    if panel_day is None or panel_day < day:
        return store.save(day, target, "not_ready", f"信号日 {day} 的收盘数据尚未就绪", version=VERSION)
    try:
        return _build_batch(day, target, past, force=force)
    except Exception as exc:
        LOG.exception("今日推荐生成失败：%s", day)
        return store.save(day, target, "not_ready", f"生成失败（{type(exc).__name__}），可重试",
                          version=VERSION)


def _build_batch(day, target, past, force: bool = False):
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
    if gate and gate.get("status") == "closed":
        identity["selection"] = None
        return _attach_since_returns(store.save(
            day, target, "generated",
            "研究闸门 closed：禁止新开仓（卖出不受限制），今日不生成买入清单",
            version=VERSION, fingerprint=identity, gate=gate, picks=[], agent=None, force=True,
        ))
    selected, reason = qualified(stability.latest(through=day), day, strategies.list_strategies())
    picks = []
    gate_reason = ""
    selection = None
    agent_meta = None
    retry = False
    if selected:
        strategy, grade = selected[0]
        strategy_ids = [item["id"] for item, _ in selected]
        selection = {"strategy_id": strategy["id"], "name": strategy["name"], "horizon": strategy["horizon"],
                     "definition": stability.definition(strategy), "grade": grade,
                     "strategy_ids": strategy_ids,
                     "strategies": [
                         {"strategy_id": item["id"], "name": item["name"], "horizon": item["horizon"],
                          "definition": stability.definition(item), "grade": item_grade}
                         for item, item_grade in selected
                     ]}
        existing = store.get(day)
        prior_agent = (existing or {}).get("agent") or {}
        prior = (existing or {}).get("fingerprint") or {}
        prior_selection = prior.get("selection") or {}
        prior_ids = prior_selection.get("strategy_ids")
        if prior_ids is None:  # 兼容旧指纹（单策略时期只有 strategy_id）
            prior_ids = [prior_selection.get("strategy_id")] if prior_selection.get("strategy_id") else []
        # 缓存键只看「同一信号日 / 同一组策略 / 同一份面板数据 / 同一规则版本」。
        # 以前比整个 selection（含中位收益等会随每次重建变化的成绩），导致只要重跑
        # 一次稳定性批次，当天清单就会被判定"变了"而重新问模型。
        cacheable = (
            bool(existing) and existing["status"] == "generated" and bool(existing["picks"])
            and existing["rule_version"] == VERSION
            and prior_ids == strategy_ids
            and prior.get("as_of") == identity.get("as_of")
            and prior.get("digest") == identity.get("digest")
            and prior_agent.get("status") in ("ok", "disabled")
        )
        if cacheable and not force:
            return _attach_since_returns(dict(existing, cached=True))
        # 上一次是「没拿到判断」（没 key、调用失败、部分失败）时允许重试，
        # 否则当天就再也不会有机会问模型。
        retry = bool(existing) and prior_agent.get("status") not in (None, "ok", "disabled")
        if len(past) < 60:
            return store.save(day, target, "not_ready", "交易日历不足 60 日", version=VERSION)
        # A snapshot cached earlier on the same day may predate the completed sync.
        snapshot.build(day)
        with panel.session(read_only=True) as conn:
            snap_day = conn.execute("SELECT trade_date FROM screen_meta").fetchone()[0]
            panel_day = conn.execute("SELECT MAX(trade_date) FROM daily WHERE trade_date <= ?", [day]).fetchone()[0]
            if snap_day != day or panel_day != day:
                return store.save(day, target, "not_ready", "面板日期变动，请重试", version=VERSION)
            pools = [candidates(conn, day, past, item, item_grade) for item, item_grade in selected]
        if gate:
            filtered = []
            for rows in pools:
                kept = []
                for item in rows:
                    ok, why = gate_engine.industry_allowed(gate, item.get("industry"))
                    if ok:
                        kept.append(item)
                    else:
                        gate_reason = gate_reason or why
                filtered.append(kept)
            pools = filtered
        # 候选池 = 前 3 条策略各自靠前的若干只；同一代码只保留最优先来源的那一条。
        pool_limit = max(1, int(settings.picks_agent_pool))
        per = max(1, pool_limit // max(1, len(selected)))
        merged: list[dict] = []
        seen_symbols: set[str] = set()
        for rows in pools:
            for row in rows[:per]:
                symbol = row.get("symbol")
                if symbol in seen_symbols:
                    continue
                seen_symbols.add(symbol)
                merged.append(row)
        pool = merged[:pool_limit]
        if pool:
            agent_strategy = {
                "name": "、".join(item["name"] for item, _ in selected),
                "horizon": "/".join(dict.fromkeys(item["horizon"] for item, _ in selected)),
                "invalidation": "；".join(
                    str(item.get("invalidation") or "")
                    for item, _ in selected if item.get("invalidation")),
            }
            picks, agent_meta = review(pool, day, agent_strategy)
        if not picks:
            reason = gate_reason or (agent_meta or {}).get("reason") or (
                f"榜单前 {len(selected)} 条观察/正式策略没有命中可推荐标的，不用其他策略补位")
    identity["selection"] = selection
    saved = store.save(day, target, "generated", reason, version=VERSION,
                       fingerprint=identity, gate=gate, picks=picks, agent=agent_meta,
                       refresh_selection=True, force=force or retry)
    return _attach_since_returns(dict(saved, cached=False))


PANEL_DOWN = "市场数据库被其他进程占用（可能正在同步），先显示最近一次保存的清单"


def _attach_since_returns(batch):
    """按推荐日收盘价 → 最新收盘价，给每只推荐补一个「推荐日至今」涨幅。"""
    if not batch or not batch.get("picks"):
        return batch
    symbols = [str(pick.get("symbol")) for pick in batch["picks"] if pick.get("symbol")]
    if not symbols:
        return batch
    try:
        with panel.session(read_only=True) as conn:
            latest = conn.execute("SELECT MAX(trade_date) FROM daily").fetchone()
            latest_day = latest[0] if latest else None
            if latest_day is None:
                return batch
            rows = conn.execute(
                f"SELECT symbol, close FROM daily WHERE trade_date = ? "
                f"AND symbol IN ({', '.join('?' for _ in symbols)})",
                [latest_day, *symbols],
            ).fetchall()
    except Exception as exc:  # noqa: BLE001 - 涨幅只是附加信息，不能拖垮清单
        LOG.warning("推荐日至今涨幅读取失败：%s", exc)
        return batch
    closes = {str(symbol): close for symbol, close in rows}
    output = dict(batch)
    output["since_as_of"] = latest_day.isoformat()
    output["picks"] = []
    for pick in batch["picks"]:
        enriched = dict(pick)
        latest_close = closes.get(str(pick.get("symbol")))
        base = pick.get("close")
        try:
            base_value = float(base)
            latest_value = float(latest_close)
            enriched["since_return_pct"] = (
                round((latest_value / base_value - 1) * 100, 2)
                if latest_close is not None and base_value > 0 else None
            )
        except (TypeError, ValueError):
            enriched["since_return_pct"] = None
        output["picks"].append(enriched)
    return output


def current(day=None):
    if day:
        return _attach_since_returns(store.get(day))
    now = clock()
    try:
        past, target = _recommendation_window(now)
    except Exception as exc:  # noqa: BLE001 - 面板被占用时不该让整页报错
        LOG.warning("今日推荐读取面板失败，回退到最近一次清单：%s", exc)
        latest = store.get(None)
        if latest is None:
            return {"trade_date": None, "status": "not_generated",
                    "reason": PANEL_DOWN, "picks": [], "degraded": PANEL_DOWN}
        for_date = latest.get("for_date")
        return _attach_since_returns(
            {**latest, "target_is_today": for_date == now.date().isoformat(),
             "degraded": PANEL_DOWN}
        )
    if not past:
        return None
    latest = past[-1]
    batch = store.get(latest) or {
        "trade_date": latest.isoformat(), "status": "not_generated", "reason": "该信号日尚未生成", "picks": [],
    }
    target_date = batch["for_date"] if batch["status"] == "generated" else (target.isoformat() if target else None)
    return _attach_since_returns(
        {**batch, "for_date": target_date, "target_is_today": target_date == now.date().isoformat()}
    )


def history():
    try:
        past, _ = _recommendation_window(clock())
    except Exception as exc:  # noqa: BLE001 - 面板被占用时用库里已有的批次撑住页面
        LOG.warning("今日推荐历史读取面板失败，回退到最近批次：%s", exc)
        rows = store.recent(6)
        return {"days": [_attach_since_returns({**row, "target_is_today": False}) for row in rows],
                "degraded": PANEL_DOWN}
    window = past[-6:]
    # The latest closed signal day belongs to the current card, even before generation.
    recent = list(zip(window, window[1:]))
    if not recent:
        return {"days": []}
    saved = {row["trade_date"]: row for row in store.records(recent[0][0], recent[-1][0])}
    return {"days": [
        _attach_since_returns(saved.get(day.isoformat()) or {
            "trade_date": day.isoformat(), "for_date": target.isoformat() if target else None,
            "status": "not_generated", "reason": "该交易日尚未生成", "picks": [],
        })
        for day, target in reversed(recent)
    ]}
