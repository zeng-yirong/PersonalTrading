"""条件组合挖掘：从历史横截面生成大量策略候选，过「加严门槛 + 保留期否决」再入池。

口径（与 DESIGN 的落地建议一致）：

* **挖掘窗口**在保留期之前：最近 ``HOLDOUT_MONTHS``（默认 6）个月只做否决检查，
  不参与生成、阈值或选择；
* 候选用 **2–6 个条件**（字段 × 分位阈值）组合，阈值取挖掘窗口最后一天的
  横截面分位数，不读保留期数据；
* 样本内 1 年回测后过 ``horizon.MINING_GATES``（比升降级门槛更严）；长线的
  胜率用 2 年窗口复核，与策略库同一条规则；
* 通过门槛的候选再用保留期 6 个月跑一次：超额 ≤0 或回撤破线即否决；
* 邻域稳健：每个条件阈值 ±20%，至少 75% 变体仍「超额>0 且回撤不破线」；
* 多重检验：每期超额 t ≥2.5，或按本轮真实尝试数做 BH-FDR（5%）；
* 入池前按「条件签名」去重（库内已有同条件组合直接跳过），并记录本轮
  尝试了多少条（多重检验的分母）。
"""

from __future__ import annotations

import calendar
import hashlib
import json
import math
import random
import time
from datetime import date, timedelta
from typing import Any, Optional

from app.db import connection, init_db, now_iso
from app.screener.fields import BY_NAME, NUMERIC_KINDS

HOLDOUT_MONTHS = 6
MIN_FILTERS = 2
MAX_FILTERS = 6
MIN_MATCHES = 10          # 挖掘端截面命中少于此数就不送回测
NEIGHBOR_PP = 20.0        # 邻域稳健性：每个条件阈值 ±20%
MIN_NEIGHBOR_RATE = 0.75  # 变体中「超额>0 且回撤不破线」的比例下限
MIN_T_STAT = 2.5          # 每期超额 t 统计量下限（可用 --min-t 覆盖）
FDR_ALPHA = 0.05          # BH-FDR 水平（按本轮真实尝试数校正）

# 字段在面板里的起始日期：晚于窗口起点的候选直接跳过（数据不补，只能避开）
FIELD_START = {
    "chip_winner": date(2018, 1, 2),
    "limit_up_90d": date(2019, 11, 28),
    "limit_up_5d": date(2019, 11, 28),
    "north_90d": date(2018, 1, 2),
    "hot_rank": date(2025, 1, 2),
}
PANEL_START = date(2016, 11, 22)
FACTOR_START = date(2021, 10, 13)

ANCHOR_FIELDS = (
    "ret5", "ret20", "ret60", "turnover_rate", "volume_ratio", "amount",
    "gap_ma20", "gap_ma60", "rsi12", "macd_hist", "boll_pos", "drawdown_52w",
    "pe_ttm", "pb", "dv_ttm", "roe", "gross_margin", "revenue_yoy", "profit_yoy",
    "mf_net_1d", "mf_net_20d", "margin_chg_20d", "chip_winner",
    "limit_up_5d", "a_corr_20", "a_vstd_20", "m_mom20", "m_rev5", "m_lowvol20",
)

SIZES = (2, 3, 4, 5, 6)
SIZE_WEIGHTS = (30, 30, 20, 12, 8)
ROUTES = ("guided", "factor", "neighbour", "random")
ROUTE_WEIGHTS = (55, 25, 12, 8)
POOL_TOP = 40            # 单条件预筛后每个周期保留的强条件数
FACTOR_MIN_T = 2.0       # factor_latest 里 |t| 至少这么大才当种子


def subtract_months(day: date, months: int) -> date:
    """日历月减法（超出月长时夹到月末）。"""
    total = day.year * 12 + (day.month - 1) - int(months)
    year, month0 = divmod(total, 12)
    month = month0 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def field_start(name: str) -> date:
    if name in FIELD_START:
        return FIELD_START[name]
    if name.startswith(("a_", "m_")):
        return FACTOR_START
    return PANEL_START


def split(end: Optional[date] = None) -> dict[str, date]:
    """切出挖掘窗口与保留期；保留期不能出现在挖掘的任何输入里。"""
    from app.data import store as panel

    end = end or panel.latest_trade_date()
    if end is None:
        raise ValueError("面板没有交易日数据")
    raw = subtract_months(end, HOLDOUT_MONTHS)
    days = panel.get_trade_days(raw, end)
    if not days:
        raise ValueError("保留期为空")
    holdout_start = days[0]
    mining_days = panel.get_trade_days(None, holdout_start - timedelta(days=1))
    if not mining_days:
        raise ValueError("挖掘窗口为空")
    mining_end = mining_days[-1]
    return {
        "panel_end": end,
        "holdout_start": holdout_start,
        "holdout_end": end,
        "mining_end": mining_end,
        "in_start": subtract_months(mining_end, 12),
        "in2_start": subtract_months(mining_end, 24),
    }


def _number(value: float) -> float:
    magnitude = abs(value)
    if magnitude >= 1000:
        return round(value, 2)
    if magnitude >= 1:
        return round(value, 3)
    return round(value, 4)


def vocabulary(conn, end: date) -> list[dict[str, Any]]:
    """挖掘端横截面的条件词表（字段 × 四档分位阈值）。

    需要调用方先在同一连接上 ``features.build(conn, [end], end)``。
    """
    from app.backtest import features
    from app.screener.fields import FIELDS

    names = [f.name for f in FIELDS
             if f.kind in NUMERIC_KINDS and f.name not in features.UNSUPPORTED]
    out: list[dict[str, Any]] = []
    for name in names:
        try:
            row = conn.execute(
                f'SELECT quantile_cont("{name}", 0.1), quantile_cont("{name}", 0.25), '
                f'quantile_cont("{name}", 0.75), quantile_cont("{name}", 0.9) '
                f'FROM bt_feat WHERE trade_date = ? AND "{name}" IS NOT NULL', [end]).fetchone()
        except Exception:  # noqa: BLE001 - 单字段缺失/不支持就跳过
            continue
        if not row or any(value is None for value in row):
            continue
        q10, q25, q75, q90 = (float(value) for value in row)
        if q75 == q10:
            continue  # 常量字段没有区分力
        for value, op in ((q75, ">="), (q90, ">="), (q25, "<="), (q10, "<=")):
            label = BY_NAME[name].label if name in BY_NAME else name
            out.append({
                "field": name,
                "op": op,
                "value": _number(value),
                "label": f'{label}{"高" if op == ">=" else "低"}',
            })
    return out


def signature(query: dict[str, Any]) -> str:
    """条件签名：只看 filters（与顺序无关）+ sort；用于去重。"""
    filters = sorted(
        (str(item.get("field")), str(item.get("op")),
         json.dumps(item.get("value"), sort_keys=True, ensure_ascii=False))
        for item in query.get("filters") or []
    )
    sort = sorted(
        (str(item.get("field")), bool(item.get("desc", True)))
        for item in query.get("sort") or []
    )
    payload = json.dumps([filters, sort], ensure_ascii=False)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def library_signatures() -> set[str]:
    from app.strategy import store

    out: set[str] = set()
    for row in store.list_strategies():
        query = row.get("query") if isinstance(row.get("query"), dict) else {}
        out.add(signature(query))
    return out


def rank_conditions(dates: dict[str, date], vocab: list[dict[str, Any]],
                    top_n: int = POOL_TOP) -> dict[str, list[dict[str, Any]]]:
    """单条件各自跑一遍样本内 1 年，每个周期留超额最高的 top_n 个条件。

    这是「引导」的来源：组合时优先从强条件池挑，而不是从 280 个条件里均匀碰运气。
    """
    from app.backtest import service as backtest_service
    from app.strategy.horizon import params_for

    pools: dict[str, list[dict[str, Any]]] = {}
    with backtest_service.Batch() as batch:
        for horizon in ("short", "mid", "long"):
            params = params_for(horizon)
            scored: list[tuple[float, dict[str, Any]]] = []
            for cond in vocab:
                query = {"filters": [{"field": cond["field"], "op": cond["op"], "value": cond["value"]}],
                         "sort": [{"field": cond["field"], "desc": cond["op"] == ">="}]}
                payload = {
                    "query": query, "rebalance": params["rebalance"], "top_n": params["top_n"],
                    "title": cond["label"], "start": dates["in_start"].isoformat(),
                    "end": dates["mining_end"].isoformat(),
                }
                try:
                    result = backtest_service.run(payload, context=batch, with_comparisons=False)
                except Exception:  # noqa: BLE001
                    continue
                metrics = result.get("metrics") or {}
                excess = metrics.get("excess_cagr_pct")
                if excess is not None:
                    scored.append((float(excess), cond))
            scored.sort(key=lambda item: item[0], reverse=True)
            pools[horizon] = [cond for _score, cond in scored[:top_n]]
    return pools


def _simple_formula_field(formula: str) -> Optional[tuple[str, int]]:
    """只认两种简单因子公式：``cs_rank(x)`` 与 ``(-x)`` / ``neg(x)``。"""
    text = (formula or "").strip()
    if text.startswith("cs_rank(") and text.endswith(")"):
        inner = text[len("cs_rank("):-1].strip()
        if inner in BY_NAME:
            return inner, 1
    if text.startswith("(-") and text.endswith(")"):
        inner = text[2:-1].strip()
        if inner in BY_NAME:
            return inner, -1
    if text.startswith("neg(") and text.endswith(")"):
        inner = text[len("neg("):-1].strip()
        if inner in BY_NAME:
            return inner, -1
    return None


def factor_seeds(vocab: list[dict[str, Any]], limit: int = 25) -> list[dict[str, Any]]:
    """因子库 → 条件：factor_latest 里显著的屏幕字段 + 因子动物园里的简单公式因子。"""
    by_field: dict[str, list[dict[str, Any]]] = {}
    for cond in vocab:
        by_field.setdefault(cond["field"], []).append(cond)

    def pick(field: str, sign: int) -> Optional[dict[str, Any]]:
        entries = by_field.get(field) or []
        wanted = ">=" if sign > 0 else "<="
        return next((cond for cond in entries if cond["op"] == wanted), None)

    out: list[dict[str, Any]] = []
    seen_fields: set[str] = set()
    try:
        with connection() as conn:
            rows = conn.execute(
                "SELECT name, ic_mean, t_stat, coverage FROM factor_latest "
                "ORDER BY ABS(t_stat) DESC").fetchall()
            for name, ic_mean, t_stat, coverage in rows:
                if name not in BY_NAME or abs(float(t_stat or 0)) < FACTOR_MIN_T:
                    continue
                if float(coverage or 0) < 0.9:
                    continue
                sign = 1 if float(ic_mean or 0) >= 0 else -1
                cond = pick(name, sign)
                if cond and name not in seen_fields:
                    seen_fields.add(name)
                    out.append({**cond, "seed": "factor", "t_stat": float(t_stat)})
                if len(out) >= limit:
                    break
            zoo = conn.execute(
                "SELECT name, formula_text, direction, note FROM factor_zoo "
                "WHERE status IN ('watch', 'champion', 'validated', 'candidate')").fetchall()
            for fname, formula, direction, note in zoo:
                parsed = _simple_formula_field(formula)
                if not parsed:
                    continue
                field, sign = parsed
                if int(direction or 1) < 0:
                    sign = -sign
                cond = pick(field, sign)
                if cond and field not in seen_fields:
                    seen_fields.add(field)
                    out.append({**cond, "seed": "factor_zoo", "zoo": fname,
                                "formula": formula, "note": note})
    except Exception:  # noqa: BLE001 - 因子库不可用就不走这条路
        pass
    return out


def _mutate(query: dict[str, Any], rng: random.Random, vocab: list[dict[str, Any]]
            ) -> Optional[dict[str, Any]]:
    """邻域变异：阈值 ±10/20%、加一个条件、或删一个条件。"""
    filters = [dict(item) for item in query.get("filters") or []]
    if not filters:
        return None
    action = rng.choice(("threshold", "threshold", "add", "drop"))
    if action == "threshold":
        index = rng.randrange(len(filters))
        try:
            base = float(filters[index].get("value"))
        except (TypeError, ValueError):
            return None
        delta = rng.choice((-0.2, -0.1, 0.1, 0.2))
        filters[index]["value"] = _number(base * (1 + delta))
    elif action == "add":
        if len(filters) >= MAX_FILTERS:
            return None
        used = {item["field"] for item in filters}
        pool = [cond for cond in vocab if cond["field"] not in used]
        if not pool:
            return None
        cond = rng.choice(pool)
        filters.append({"field": cond["field"], "op": cond["op"], "value": cond["value"]})
    else:
        if len(filters) <= MIN_FILTERS:
            return None
        filters.pop(rng.randrange(len(filters)))
    if not MIN_FILTERS <= len(filters) <= MAX_FILTERS:
        return None
    return {"filters": filters, "sort": [dict(item) for item in query.get("sort") or []]}


def _condition_query(conditions: list[dict[str, Any]]) -> dict[str, Any]:
    anchor = conditions[0]
    return {
        "filters": [
            {"field": item["field"], "op": item["op"], "value": item["value"]}
            for item in conditions
        ],
        # 排序字段用锚点条件：高条件降序、低条件升序，和策略习惯一致
        "sort": [{"field": anchor["field"], "desc": anchor["op"] == ">="}],
    }


def _name(index: int, conditions: list[dict[str, Any]]) -> str:
    parts = []
    for item in conditions[:3]:
        label = BY_NAME[item["field"]].label if item["field"] in BY_NAME else item["field"]
        parts.append(f'{label}{"≥" if item["op"] == ">=" else "≤"}')
    suffix = f"等{len(conditions)}项" if len(conditions) > 3 else ""
    return f"挖掘{index:04d}：{'·'.join(parts)}{suffix}"


def generate(
    limit: int, seed: int, conn, end: date, *,
    exclude: Optional[set[str]] = None,
    window_starts: Optional[dict[str, date]] = None,
    pools: Optional[dict[str, list[dict[str, Any]]]] = None,
    factor_conds: Optional[list[dict[str, Any]]] = None,
    neighbours: Optional[list[dict[str, Any]]] = None,
) -> tuple[list[dict[str, Any]], int]:
    """在 ``conn``（已建好 ``end`` 日 bt_feat）上生成至多 ``limit`` 条候选。

    四条路由按 ``ROUTE_WEIGHTS`` 混合：

    * **guided**：锚点从单条件预筛出的强条件池里挑，逐层加条件（弱束搜索）；
    * **factor**：因子库（``factor_latest`` 显著字段 + 简单公式的 zoo 因子）作锚点；
    * **neighbour**：现有策略的阈值 ±10~20%、增删一个条件；
    * **random**：随机锚点 + 随机加条件，保留多样性。

    预检：DSL 合法、字段覆盖窗口、挖掘端命中 ≥ ``MIN_MATCHES``、签名不重复。
    """
    from app.backtest import features
    from app.screener.query import ScreenQuery

    features.build(conn, [end], end)
    vocab = vocabulary(conn, end)
    anchors = [item for item in vocab if item["field"] in ANCHOR_FIELDS]
    if not anchors:
        raise RuntimeError("条件词表为空：字段分位数没有算出来")

    rng = random.Random(seed)
    seen = set(exclude or ())
    out: list[dict[str, Any]] = []
    attempts = 0
    max_attempts = max(limit * 50, 1000)

    def accept(query: dict[str, Any], horizon: str, route: str, meta: dict[str, Any]) -> None:
        filters = query.get("filters") or []
        if not MIN_FILTERS <= len(filters) <= MAX_FILTERS:
            return
        sig = signature(query)
        if sig in seen:
            return
        try:
            parsed = ScreenQuery.from_dict(query)
        except Exception:  # noqa: BLE001 - 非法组合直接丢
            return
        start = (window_starts or {}).get(horizon)
        if start is not None and any(field_start(str(item["field"])) > start for item in filters):
            return
        where, params = parsed.where()
        try:
            matches = conn.execute(
                f"SELECT COUNT(*) FROM bt_feat WHERE trade_date = ? AND {where}",
                [end, *params]).fetchone()[0]
        except Exception:  # noqa: BLE001
            return
        if not matches or matches < MIN_MATCHES:
            return
        seen.add(sig)
        conditions = [
            {"field": item["field"], "op": item["op"], "value": item["value"],
             "label": f'{BY_NAME[item["field"]].label if item["field"] in BY_NAME else item["field"]}'
                      f'{"高" if item["op"] in (">=", ">") else "低"}'}
            for item in filters
        ]
        out.append({
            "name": _name(len(out) + 1, conditions),
            "signature": sig,
            "horizon": horizon,
            "query": query,
            "conditions": conditions,
            "matches_at_end": int(matches),
            "route": route,
            **meta,
        })

    while len(out) < limit and attempts < max_attempts:
        attempts += 1
        route = rng.choices(ROUTES, weights=ROUTE_WEIGHTS, k=1)[0]
        if route == "neighbour" and neighbours:
            parent = rng.choice(neighbours)
            query = _mutate(parent["query"], rng, vocab)
            if query is None:
                continue
            accept(query, parent.get("horizon") or "long", route,
                   {"parent": parent.get("id"), "parent_name": parent.get("name")})
            continue
        horizon = rng.choice(("short", "mid", "long"))
        if route == "factor" and factor_conds:
            anchor = rng.choice(factor_conds)
        elif route == "guided" and pools and pools.get(horizon):
            anchor = rng.choice(pools[horizon])
        else:
            route = "random" if route not in ("guided", "factor") else route
            anchor = rng.choice(anchors)
        size = rng.choices(SIZES, weights=SIZE_WEIGHTS, k=1)[0]
        conditions = [anchor]
        used_fields = {anchor["field"]}
        while len(conditions) < size:
            if route in ("guided", "factor") and pools and pools.get(horizon) and rng.random() < 0.6:
                options = [item for item in pools[horizon] if item["field"] not in used_fields]
            else:
                options = [item for item in vocab if item["field"] not in used_fields]
            if not options:
                break
            pick = rng.choice(options)
            conditions.append(pick)
            used_fields.add(pick["field"])
        if len(conditions) < MIN_FILTERS:
            continue
        meta: dict[str, Any] = {}
        if route == "factor":
            meta = {"factor": anchor.get("seed"), "factor_source": anchor.get("source_factor")
                    or anchor.get("zoo")}
        accept(_condition_query(conditions), horizon, route, meta)
    return out, attempts


def _payload(candidate: dict[str, Any], start: date, end: date) -> dict[str, Any]:
    from app import exits as exit_rules
    from app.strategy.horizon import params_for

    params = params_for(candidate["horizon"])
    return {
        "query": candidate["query"],
        "rebalance": params["rebalance"],
        "top_n": params["top_n"],
        "title": candidate["name"],
        "start": start.isoformat(),
        "end": end.isoformat(),
        "exits": exit_rules.recommended(candidate["horizon"]).to_dict(),
    }


def _t_stat(periods: Optional[list[dict[str, Any]]]) -> Optional[float]:
    """每期超额（%）的 t 统计量；期数 <4 不给值。"""
    values = []
    for item in periods or []:
        value = item.get("excess_pct")
        if value is None:
            continue
        try:
            values.append(float(value))
        except (TypeError, ValueError):
            continue
    n = len(values)
    if n < 4:
        return None
    mean = sum(values) / n
    var = sum((value - mean) ** 2 for value in values) / (n - 1)
    if var <= 0:
        return None
    return round(mean / math.sqrt(var / n), 2)


def _neighbors(query: dict[str, Any]) -> list[dict[str, Any]]:
    """把每个条件的阈值分别 ±20%，返回邻居 query（其余条件不变）。"""
    filters = query.get("filters") or []
    out: list[dict[str, Any]] = []
    for index, item in enumerate(filters):
        if item.get("op") not in (">=", "<=", ">", "<"):
            continue
        try:
            base = float(item.get("value"))
        except (TypeError, ValueError):
            continue
        for sign in (-1, 1):
            value = _number(base * (1 + sign * NEIGHBOR_PP / 100.0))
            variant = [dict(entry) for entry in filters]
            variant[index]["value"] = value
            out.append({"filters": variant, "sort": query.get("sort") or []})
    return out


def _p_value(t_stat: Optional[float]) -> float:
    if t_stat is None:
        return 1.0
    return math.erfc(abs(float(t_stat)) / math.sqrt(2.0))


def _multiple_testing(items: list[dict[str, Any]], attempts: int,
                      min_t: float = MIN_T_STAT) -> tuple[list[dict[str, Any]], int]:
    """t ≥ min_t 或 BH-FDR（分母=本轮真实尝试数）通过；返回 (通过的条目, FDR 通过数)。"""
    for item in items:
        t_value = item.get("t_stat")
        item["p_value"] = _p_value(t_value)
    ranked = sorted(items, key=lambda row: row["p_value"])
    cut = 0
    for rank, row in enumerate(ranked, 1):
        if row["p_value"] <= rank / max(1, int(attempts)) * FDR_ALPHA:
            cut = rank
    fdr_ids = {id(row) for row in ranked[:cut]}
    selected = []
    for item in items:
        t_pass = (item.get("t_stat") or -1e9) >= min_t
        fdr_pass = id(item) in fdr_ids
        item["multiple"] = {"t_pass": bool(t_pass), "fdr_pass": bool(fdr_pass),
                            "p_value": round(item["p_value"], 6)}
        if t_pass or fdr_pass:
            selected.append(item)
    return selected, len(fdr_ids)


def run(
    limit: int = 1000,
    seed: int = 7,
    *,
    holdout: bool = True,
    dry_run: bool = False,
    insert_limit: int = 1000,
    min_t: float = MIN_T_STAT,
    today: Optional[date] = None,
) -> dict[str, Any]:
    """一次挖掘：生成 → 样本内回测 → 加严门槛 → 保留期否决 → 入池。"""
    from app.backtest import service as backtest_service
    from app.data import store as panel
    from app.screener import ranking
    from app.strategy import horizon as horizon_mod
    from app.strategy import store

    init_db()
    dates = split(today)
    started = time.time()
    window_starts = {
        "short": dates["in_start"], "mid": dates["in_start"], "long": dates["in2_start"],
    }
    with panel.session(read_only=True) as conn:
        from app.backtest import features
        features.build(conn, [dates["mining_end"]], dates["mining_end"])
        vocab = vocabulary(conn, dates["mining_end"])
    print(f"[挖掘] 条件词表 {len(vocab)} 个，单条件预筛（每个周期留前 {POOL_TOP}）…", flush=True)
    pools = rank_conditions(dates, vocab)
    factor_conds = factor_seeds(vocab)
    neighbours = [
        {"id": row["id"], "name": row["name"], "horizon": row.get("horizon") or "long",
         "query": row.get("query")}
        for row in store.list_strategies()
        if row.get("status") in ("candidate", "watch", "champion")
        and isinstance(row.get("query"), dict) and row["query"].get("filters")
    ]
    print(f"[挖掘] 引导池 {sum(len(v) for v in pools.values())} 个条件；因子种子 {len(factor_conds)} 条；"
          f"邻域父策略 {len(neighbours)} 条", flush=True)
    with panel.session(read_only=True) as conn:
        from app.backtest import features
        features.build(conn, [dates["mining_end"]], dates["mining_end"])
        vocab = vocabulary(conn, dates["mining_end"])
        candidates, attempts = generate(
            limit, seed, conn, dates["mining_end"],
            exclude=library_signatures(), window_starts=window_starts,
            pools=pools, factor_conds=factor_conds, neighbours=neighbours,
        )
    attempted = attempts
    prefiltered = len(candidates)
    print(f"[挖掘] 尝试 {attempted} 个组合，生成 {prefiltered} 条候选；"
          f"样本内 {dates['in_start']} → {dates['mining_end']}，"
          f"保留期 {dates['holdout_start']} → {dates['holdout_end']}", flush=True)

    records: list[dict[str, Any]] = []
    rejected_errors = 0
    with backtest_service.Batch() as batch:
        ordered = sorted(candidates, key=lambda c: horizon_mod.params_for(c["horizon"])["rebalance"])
        for index, candidate in enumerate(ordered, 1):
            try:
                result = backtest_service.run(
                    _payload(candidate, dates["in_start"], dates["mining_end"]),
                    context=batch, with_comparisons=False,
                )
            except Exception as exc:  # noqa: BLE001 - 单条失败不打断整批
                rejected_errors += 1
                records.append({**candidate, "error": f"{type(exc).__name__}: {exc}"})
                continue
            records.append({**candidate, "result": result, "metrics": result.get("metrics") or {}})
            if index % 100 == 0:
                print(f"[挖掘] 样本内回测 {index}/{len(ordered)}（{int(time.time() - started)}s）",
                      flush=True)

        long_rows = [item for item in records if item.get("metrics") and item["horizon"] == "long"]
        if long_rows:
            print(f"[挖掘] 长线 2 年复核 {len(long_rows)} 条…", flush=True)
            for item in long_rows:
                try:
                    result2 = backtest_service.run(
                        _payload(item, dates["in2_start"], dates["mining_end"]),
                        context=batch, with_comparisons=False,
                    )
                except Exception as exc:  # noqa: BLE001
                    item["error2"] = f"{type(exc).__name__}: {exc}"
                    continue
                item["result2"] = result2
                item["metrics2"] = result2.get("metrics") or {}

    gate_passed: list[dict[str, Any]] = []
    for item in records:
        metrics = item.get("metrics")
        if not metrics or item.get("error"):
            continue
        gate = horizon_mod.mining_gate_check(item["horizon"], metrics, secondary=item.get("metrics2"))
        item["gate"] = gate
        if not gate["passed"]:
            continue
        item["t_stat"] = _t_stat((item.get("result") or {}).get("periods"))
        gate_passed.append(item)
    print(f"[挖掘] 加严门槛通过 {len(gate_passed)} 条", flush=True)

    survivors: list[dict[str, Any]] = []
    if holdout and gate_passed:
        with backtest_service.Batch() as batch2:
            ordered2 = sorted(gate_passed, key=lambda c: horizon_mod.params_for(c["horizon"])["rebalance"])
            for item in ordered2:
                try:
                    result = backtest_service.run(
                        _payload(item, dates["holdout_start"], dates["holdout_end"]),
                        context=batch2, with_comparisons=False,
                    )
                except Exception as exc:  # noqa: BLE001
                    item["holdout"] = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
                    continue
                metrics = result.get("metrics") or {}
                floor = next(
                    (gate["value"] for gate in horizon_mod.MINING_GATES[item["horizon"]]
                     if gate["key"] == "max_drawdown_pct"), -30.0,
                )
                ok = (metrics.get("excess_cagr_pct") or 0) > 0 and \
                    (metrics.get("max_drawdown_pct") is not None
                     and metrics["max_drawdown_pct"] >= floor)
                item["holdout"] = {"passed": bool(ok), "metrics": metrics,
                                   "window": [dates["holdout_start"].isoformat(),
                                              dates["holdout_end"].isoformat()]}
                if ok:
                    survivors.append(item)
        print(f"[挖掘] 保留期否决后剩 {len(survivors)} 条", flush=True)
    else:
        survivors = gate_passed

    # ---- 邻域稳健性：每个条件阈值 ±20%，至少 75% 变体仍「超额>0 且回撤不破线」
    robust: list[dict[str, Any]] = []
    if survivors:
        with backtest_service.Batch() as batch3:
            ordered3 = sorted(survivors, key=lambda c: horizon_mod.params_for(c["horizon"])["rebalance"])
            for item in ordered3:
                floor = next(
                    (gate["value"] for gate in horizon_mod.MINING_GATES[item["horizon"]]
                     if gate["key"] == "max_drawdown_pct"), -30.0,
                )
                variants = _neighbors(item["query"])
                ok_count = 0
                for variant_query in variants:
                    variant = {**item, "query": variant_query}
                    try:
                        result = backtest_service.run(
                            _payload(variant, dates["in_start"], dates["mining_end"]),
                            context=batch3, with_comparisons=False,
                        )
                    except Exception:  # noqa: BLE001 - 单变体失败只算不通过
                        continue
                    metrics = result.get("metrics") or {}
                    if ((metrics.get("excess_cagr_pct") or 0) > 0
                            and metrics.get("max_drawdown_pct") is not None
                            and metrics["max_drawdown_pct"] >= floor):
                        ok_count += 1
                total = len(variants)
                rate = ok_count / total if total else 0.0
                item["robustness"] = {"variants": total, "ok": ok_count, "rate": round(rate, 3)}
                if total and rate >= MIN_NEIGHBOR_RATE:
                    robust.append(item)
        print(f"[挖掘] 邻域稳健性后剩 {len(robust)} 条", flush=True)
    else:
        robust = []

    accepted, fdr_count = _multiple_testing(robust, attempted, min_t=min_t)
    print(f"[挖掘] 多重检验后剩 {len(accepted)} 条（t≥{min_t} 或 FDR 通过 {fdr_count}）", flush=True)

    inserted: list[dict[str, Any]] = []
    if not dry_run and accepted:
        room = max(0, int(insert_limit) - len(store.list_strategies("candidate")))
        batch_tag = f"mine-{dates['mining_end']:%Y%m%d}-s{seed}"
        # 名额有限时按 t 从高到低取，不按回测顺序（short 在前会偏置）
        ranked_insert = sorted(
            accepted,
            key=lambda row: ((row.get("t_stat") or 0),
                             (row.get("metrics") or {}).get("excess_cagr_pct") or 0),
            reverse=True,
        )
        for item in ranked_insert[:room]:
            # 两个挖掘进程可能同时入池：每次插入前重查一次总数，避免越过上限
            if len(store.list_strategies("candidate")) >= int(insert_limit):
                break
            strategy_id = f"m-{item['signature']}"
            if store.get(strategy_id):
                continue
            gate = item.get("gate") or {}
            hold = item.get("holdout") or {}
            provenance = {
                "origin": "condition_search",
                "method": "quantile_condition_combo",
                "route": item.get("route"),
                "parent": item.get("parent"),
                "factor": item.get("factor"),
                "batch": batch_tag,
                "seed": seed,
                "attempted": attempted,
                "min_t": min_t,
                "signature": item["signature"],
                "mining_window": [dates["in_start"].isoformat(), dates["mining_end"].isoformat()],
                "gate": gate,
                "t_stat": item.get("t_stat"),
                "robustness": item.get("robustness"),
                "multiple": item.get("multiple"),
                "holdout": {"window": hold.get("window"),
                            "excess_cagr_pct": (hold.get("metrics") or {}).get("excess_cagr_pct"),
                            "max_drawdown_pct": (hold.get("metrics") or {}).get("max_drawdown_pct"),
                            "passed": hold.get("passed")},
                "matches_at_end": item.get("matches_at_end"),
            }
            store.create(
                item["name"], item["query"], source="mined", status="candidate",
                horizon=item["horizon"],
                notes="历史横截面条件组合挖掘；样本内过加严门槛 + 保留期否决",
                invalidation="样本内 1 年超额转负或回撤破线",
                provenance=provenance, strategy_id=strategy_id,
            )
            metrics = ranking._metrics_of(item["result"])
            metrics["gate"] = horizon_mod.gate_check(
                item["horizon"], metrics, secondary=item.get("metrics2"))
            store.save_run(
                strategy_id, "1y", metrics,
                start=(item["result"].get("spec") or {}).get("start") or "",
                end=(item["result"].get("spec") or {}).get("end") or "",
                periods=item["result"].get("periods") or None,
                nav=[(point["trade_date"], point["nav"]) for point in item["result"].get("nav") or []],
            )
            if item.get("result2"):
                metrics2 = ranking._metrics_of(item["result2"])
                store.save_run(
                    strategy_id, "2y", metrics2,
                    start=(item["result2"].get("spec") or {}).get("start") or "",
                    end=(item["result2"].get("spec") or {}).get("end") or "",
                    periods=item["result2"].get("periods") or None,
                    nav=[(point["trade_date"], point["nav"]) for point in item["result2"].get("nav") or []],
                )
            inserted.append({
                "id": strategy_id, "name": item["name"], "horizon": item["horizon"],
                "excess_cagr_pct": (item.get("metrics") or {}).get("excess_cagr_pct"),
                "holdout_excess": ((item.get("holdout") or {}).get("metrics") or {}).get("excess_cagr_pct"),
                "t_stat": item.get("t_stat"),
            })

    elapsed = round(time.time() - started, 1)
    config = {
        "limit": limit, "seed": seed, "holdout": holdout, "dry_run": dry_run,
        "insert_limit": insert_limit, "min_t": min_t,
        "windows": {key: value.isoformat() for key, value in dates.items()},
        "mining_gates": horizon_mod.MINING_GATES,
    }
    with connection() as conn:
        conn.execute(
            "INSERT INTO strategy_mining_runs(created_at, config_json, attempted, prefiltered, "
            "backtested, gate_passed, holdout_passed, inserted, elapsed_s, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now_iso(), json.dumps(config, ensure_ascii=False), attempted, prefiltered,
             len(records) - rejected_errors, len(gate_passed),
             len(survivors) if holdout else 0, len(inserted), elapsed,
             f"seed={seed} limit={limit}"),
        )
    return {
        "elapsed_s": elapsed,
        "attempted": attempted,
        "prefiltered": prefiltered,
        "routes": {
            name: sum(1 for item in candidates if item.get("route") == name)
            for name in sorted({item.get("route") for item in candidates})
        },
        "backtested": len(records) - rejected_errors,
        "gate_passed": len(gate_passed),
        "holdout_passed": len(survivors) if holdout else None,
        "neighbor_passed": len(robust),
        "multiple_passed": len(accepted),
        "fdr_passed": fdr_count,
        "inserted": len(inserted),
        "windows": {key: value.isoformat() for key, value in dates.items()},
        "top": sorted(
            [{"id": item["id"], "name": item["name"], "horizon": item["horizon"],
              "excess_cagr_pct": item["excess_cagr_pct"], "t_stat": item.get("t_stat")}
             for item in inserted],
            key=lambda row: (row["t_stat"] or 0, row["excess_cagr_pct"] or 0), reverse=True)[:20],
        "survivors": sorted(
            [{"name": item["name"], "horizon": item["horizon"],
              "excess_cagr_pct": (item.get("metrics") or {}).get("excess_cagr_pct"),
              "max_drawdown_pct": (item.get("metrics") or {}).get("max_drawdown_pct"),
              "trades": (item.get("metrics") or {}).get("trades"),
              "t_stat": item.get("t_stat"),
              "neighbor_rate": (item.get("robustness") or {}).get("rate"),
              "p_value": item.get("p_value"),
              "holdout_excess": ((item.get("holdout") or {}).get("metrics") or {}).get("excess_cagr_pct"),
              "holdout_drawdown": ((item.get("holdout") or {}).get("metrics") or {}).get("max_drawdown_pct")}
             for item in accepted],
            key=lambda row: row["excess_cagr_pct"] or 0, reverse=True)[:20],
        "errors": rejected_errors,
    }
