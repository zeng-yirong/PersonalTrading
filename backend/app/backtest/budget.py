"""Signal-close stock exposure budgets; no account, model, or live gate reads."""
from bisect import bisect_left, bisect_right
from datetime import timedelta

from app.market import sentiment
from app.overall import gate, scan


def fixed(days, cap):
    return {d: {"version": "fixed_v1", "as_of": d.isoformat(), "cap_pct": cap,
                "state": "fixed", "reasons": ["固定仓位上限"]} for d in days}


# Version the execution budget independently of the live research gate.
CAPS = {
    "market_v1": {"closed": 0, "selective": 50, "open": 80},
    "market_v2": {"closed": 0, "selective": 50, "open": 100},
    "market_v3": {"closed": 0, "selective": 50, "open": 100},
    "market_v4": {"closed": 0, "selective": 50, "open": 100},
    "market_v5": {"closed": 0, "selective": 50, "open": 100},
}
PARTICIPATION_WEIGHTS = {"trend": .20, "breadth": .30, "liquidity": .20,
                         "sentiment": .20, "risk": .10}
VERSION_WEIGHTS = {
    "market_v1": gate.GATE_WEIGHTS, "market_v2": gate.GATE_WEIGHTS,
    "market_v3": PARTICIPATION_WEIGHTS,
    "market_v4": {"trend": .40, "breadth": .15, "liquidity": .30, "sentiment": .05, "risk": .10},
    "market_v5": {"trend": .25, "breadth": .15, "liquidity": .40, "sentiment": .10, "risk": .10},
}
PROFILE_LABELS = {
    "market_v1": "v1 · 旧版上限 80%", "market_v2": "v2 · 原始权重",
    "market_v3": "v3 · 市场参与度", "market_v4": "v4 · 趋势优先、量能确认",
    "market_v5": "v5 · 量能优先、趋势确认",
}
CONFIRMED_V5 = "market_v5_2d"
CAPS[CONFIRMED_V5] = CAPS["market_v5"]
VERSION_WEIGHTS[CONFIRMED_V5] = VERSION_WEIGHTS["market_v5"]
PROFILE_LABELS[CONFIRMED_V5] = "v5 · 升仓两日确认"
# Default for new runs and paper-book decisions; old version IDs remain stable.
DEFAULT_MARKET_BUDGET = CONFIRMED_V5
ACTIVE_VERSIONS = (DEFAULT_MARKET_BUDGET, "market_v4", "market_v5")


def profile_catalog():
    order = dict.fromkeys((*ACTIVE_VERSIONS, *VERSION_WEIGHTS))
    return [{"version": v, "label": PROFILE_LABELS[v], "active": v in ACTIVE_VERSIONS,
             "weights": VERSION_WEIGHTS[v], "caps": CAPS[v],
             "raise_confirmation_days": 2 if v == CONFIRMED_V5 else 1} for v in order]


def historical(conn, days, version=DEFAULT_MARKET_BUDGET):
    weights = VERSION_WEIGHTS[version]
    return historical_many(conn, days, {version: weights}, CAPS[version])[version]


def confirm_v5(today, prior):
    """Compare final valid budgets, including hard veto and industry checks."""
    if today["state"] == "unavailable":
        return dict(today)
    if prior is None or prior["state"] == "unavailable":
        why = "上一交易日预算数据不足，无法确认"
        if prior is not None:
            why += "：" + "、".join(prior["reasons"])
        if today["cap_pct"] == 0:
            return dict(today, reasons=[*today["reasons"], why + "；当日关闭立即生效"])
        return dict(today, state="unavailable", cap_pct=0, reasons=[why])
    cap = min(today["cap_pct"], prior["cap_pct"])
    return dict(today, state={0: "closed", 50: "selective", 100: "open"}[cap],
                cap_pct=cap, raw_caps=[prior["cap_pct"], today["cap_pct"]],
                reasons=[*today["reasons"],
                         f'升仓两日确认：上一交易日 {prior["cap_pct"]}% / 当日 {today["cap_pct"]}%'])


def historical_many(conn, days, profiles, caps):
    days = sorted(set(days))
    if not days:
        return {version: {} for version in profiles}
    if CONFIRMED_V5 not in profiles:
        return _raw_historical(conn, days, profiles, caps)
    # Use the actual previous open session, including one before the start of a
    # run. Never use the previous scheduled signal or skip over a missing day.
    calendar = [d for d, in conn.execute(
        "SELECT cal_date FROM calendar WHERE is_open AND cal_date BETWEEN ? AND ? ORDER BY cal_date",
        [days[0], days[-1]]).fetchall()]
    anchor = conn.execute("SELECT max(cal_date) FROM calendar WHERE is_open AND cal_date < ?",
                          [days[0]]).fetchone()[0]
    if anchor is not None:
        calendar.insert(0, anchor)
    prior = {}
    for d in days:
        i = bisect_left(calendar, d)
        prior[d] = calendar[i-1] if i and i < len(calendar) and calendar[i] == d else None
    raw = _raw_historical(conn, sorted(set(days) | {p for p in prior.values() if p}), profiles, caps)
    return {k: {d: confirm_v5(bs[d], bs.get(prior[d])) if k == CONFIRMED_V5 else bs[d]
                for d in days} for k, bs in raw.items()}


def _raw_historical(conn, days, profiles, caps):
    """Research variants share inputs, not tier decisions or industry vetoes."""
    tables = {r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    required = {"daily", "symbols", "sw_daily", "index_daily", "margin_detail", "limit_list_d"}
    missing_tables = sorted(required - tables)
    if missing_tables:
        return {version: {day: {"as_of": day.isoformat(), "version": version, "state": "unavailable",
                      "cap_pct": 0, "reasons": ["缺少市场数据表：" + "、".join(missing_tables)]}
                for day in days} for version in profiles}
    # Windows in load_points are trailing. Cut the series at each decision
    # BEFORE computing its percentile; never use the live 5-minute cache.
    points = sentiment.load_points(conn, days[0] - timedelta(days=800), days[-1])
    dates = [p["date"] for p in points]
    budgets = {version: {} for version in profiles}
    for day in days:
        iso = day.isoformat()
        end = bisect_right(dates, iso)
        sample = points[max(0, end - sentiment.PERCENTILE_WINDOW):end]
        mood = sentiment.summarise(sample)
        trend = scan._hs300_trend(conn, day)
        breadth = scan._breadth(conn, day - timedelta(days=220), day)
        turnover = scan._turnover(conn, day)
        limits = scan._limits(conn, day)
        margin = scan._margin(conn, day)
        if margin:
            margin["chg_5d_pct"] = scan._margin_5d(conn, day, margin)
        market = dict(trend=trend, breadth=breadth, turnover=turnover, limits=limits, margin=margin)
        gaps = []
        for ok, label in (
            (trend.get("date") == iso and trend.get("ma60") is not None, "指数/均线"),
            (breadth.get("stocks"), "市场宽度"),
            (turnover.get("date") == iso and turnover.get("ratio_to_20d_avg") is not None, "成交额"),
            (limits.get("date") == iso, "涨跌停"),
            (margin.get("date") in dates[max(0, end-2):end] and margin.get("chg_5d_pct") is not None, "完整两融"),
            (mood.get("as_of") == iso and (mood.get("components") or {}).get("industries"), "市场情绪/行业扩散"),
        ):
            if not ok:
                gaps.append(label)
        snapshot = {"as_of": iso, "market": market, "sentiment": mood}
        # Only the selective tier needs industry eligibility. Style never
        # rescues an empty industry whitelist and never changes the candidates.
        industries = None
        for version, weights in profiles.items():
            missing = list(gaps)
            decision = gate.evaluate_at(snapshot, iso, "", weights=weights)
            if not missing and decision["requires_industry"]:
                if industries is None:
                    industries = scan._sw_industry_rows(conn, day) if "moneyflow" in tables else []
                if not industries or any(i.get("flow_date") != iso for i in industries):
                    missing.append("行业资金截面")
                else:
                    decision = gate.evaluate_at({**snapshot, "industries": industries}, iso, "", weights=weights)
            budgets[version][day] = {
                "as_of": iso, "version": version,
                "state": "unavailable" if missing else decision["status"],
                "cap_pct": 0 if missing else caps[decision["status"]],
                "score": None if missing else decision["score"],
                "reasons": ["数据不足：" + "、".join(missing)] if missing else decision["reasons"],
                "components": decision["components"] if not missing else {},
                "margin_date": margin.get("date"),
            }
    return budgets
