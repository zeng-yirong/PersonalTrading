"""策略来源 B / C / D / F：把"候选从哪来"变成可执行的生成器。

统一约定（与 spec §3.5 一致）：

* 每个候选都是 ``ScreenQuery`` + ``horizon`` + **失效条件** + ``provenance.origin``；
* 生成器**不调模型**（F 除外）、可复现（同一输入两次生成同样的条件）；
* 生成物只是 candidate，生死仍由分组门槛 + 观察期决定。

B 因子组合的阈值用的是各因子在评估里的 ICIR 符号（负 → 取低分位）。
C 只做稳健性：阈值 ×0.8/×1.2，看邻域是否同向，不选最优。
D 从某一期持仓反推画像（需要 ``strategy_runs.periods_json``）。
F 让模型读「策略库 + 记忆 + 技能 + 因子库 + 字段目录」写条件，一轮生成统一回测。

（原 E「事件/主题驱动」于 2026-12-01 下线：报告 scope 多为"大盘/情绪"，从正文猜行业
等于把话题当信号，产出不可靠。）
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date
from typing import Any, Callable, Optional

from app.db import connection, now_iso
from app.screener import query as screen_query
from app.strategy import horizon as horizon_mod
from app.strategy import store

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# B：因子组合
# ---------------------------------------------------------------------------

# (字段, 方向, 两个切点, 说明)；方向 -1 表示"越低越好"（ICIR 为负）
FACTOR_CUTS: dict[str, dict[str, Any]] = {
    "a_vstd_20": {"sign": -1, "cuts": (0.25, 0.35), "label": "量能波动 20 日"},
    "a_vstd_5": {"sign": -1, "cuts": (0.30, 0.45), "label": "量能波动 5 日"},
    "a_corr_20": {"sign": -1, "cuts": (-0.10, 0.00), "label": "量价相关 20 日"},
    "a_corr_5": {"sign": -1, "cuts": (-0.10, 0.05), "label": "量价相关 5 日"},
    "a_qtl20_60": {"sign": 1, "cuts": (5.0, 12.0), "label": "距 60 日 20 分位偏离"},
    "a_mingap_60": {"sign": -1, "cuts": (4.0, 8.0), "label": "距 60 日低点"},
    "a_kbar_kup": {"sign": -1, "cuts": (2.0, 4.0), "label": "上影线占比"},
}

GUARDS = (
    {"field": "pe_ttm", "op": "<=", "value": 40},
    {"field": "amount", "op": ">=", "value": 100_000_000},
)


def _hash(payload: dict[str, Any]) -> str:
    return hashlib.sha1(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:10]


def live_quantiles() -> dict[str, dict[str, float]]:
    """从当前快照取分位切点（同一数据指纹下可复现）。

    负向因子取 p20/p40（越低越好），正向因子取 p60/p80（越高越好）。
    取不到就返回空字典，调用方回落到写死的切点。
    """
    from app.data import store as panel

    fields = list(FACTOR_CUTS)
    try:
        with panel.session(read_only=True) as conn:
            row = conn.execute(
                "SELECT " + ", ".join(
                    f"quantile_cont({name}, [0.2, 0.4, 0.6, 0.8])" for name in fields
                ) + " FROM screen_snapshot"
            ).fetchone()
    except Exception:  # noqa: BLE001 - 没快照 / 面板被占用就回落
        return {}
    if row is None:
        return {}
    out: dict[str, dict[str, float]] = {}
    for index, name in enumerate(fields):
        values = row[index]
        if not values or len(values) != 4:
            continue
        out[name] = {"p20": float(values[0]), "p40": float(values[1]),
                     "p60": float(values[2]), "p80": float(values[3])}
    return out


def from_factors(
    limit: int = 10, quantiles: dict[str, dict[str, float]] | None = None
) -> list[dict[str, Any]]:
    """两个因子 × 各自切点 × 兜底条件，按固定顺序枚举（可复现）。

    ``quantiles`` 有值时用实时分位（p20/p40 或 p60/p80），否则用 ``FACTOR_CUTS`` 里
    写死的切点——写死的那套只是"没有快照时的退路"。
    """
    live = quantiles or {}

    def cuts_of(name: str) -> tuple[float, float]:
        spec = FACTOR_CUTS[name]
        q = live.get(name)
        if not q:
            return spec["cuts"]
        low, high = (q["p20"], q["p40"]) if spec["sign"] < 0 else (q["p60"], q["p80"])
        return (round(low, 4), round(high, 4))

    names = sorted(FACTOR_CUTS)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, first in enumerate(names):
        for second in names[i + 1:]:
            for cut_a in cuts_of(first):
                for cut_b in cuts_of(second):
                    filters = [
                        {
                            "field": first,
                            "op": "<=" if FACTOR_CUTS[first]["sign"] < 0 else ">=",
                            "value": cut_a,
                        },
                        {
                            "field": second,
                            "op": "<=" if FACTOR_CUTS[second]["sign"] < 0 else ">=",
                            "value": cut_b,
                        },
                        dict(GUARDS[0]),
                        dict(GUARDS[1]),
                    ]
                    query = {
                        "title": (
                            f"{FACTOR_CUTS[first]['label']}{'≤' if FACTOR_CUTS[first]['sign'] < 0 else '≥'}{cut_a}"
                            f"·{FACTOR_CUTS[second]['label']}{'≤' if FACTOR_CUTS[second]['sign'] < 0 else '≥'}{cut_b}"
                        ),
                        "filters": filters,
                        "sort": [{"field": first, "desc": FACTOR_CUTS[first]["sign"] > 0}],
                    }
                    digest = _hash({"origin": "factor_combo", "query": query})
                    if digest in seen:
                        continue
                    seen.add(digest)
                    items.append(
                        {
                            "id": f"b-{digest}",
                            "name": query["title"],
                            "hypothesis": (
                                f"{FACTOR_CUTS[first]['label']} 与 {FACTOR_CUTS[second]['label']} "
                                "同时处于有利分位，且估值/流动性兜底，横截面上应能选出胜率更高的组合。"
                            ),
                            "invalidation": (
                                "组合超额年化转负，或两个因子同时失效（各自 ICIR 跌破 0.3）时停用。"
                            ),
                            "horizon": "mid",
                            "query": query,
                            "provenance": {
                                "origin": "factor_combo",
                                "factors": [first, second],
                                "cuts": [cut_a, cut_b],
                                "verified": False,
                            },
                        }
                    )
                    if len(items) >= limit:
                        return items
    return items


# ---------------------------------------------------------------------------
# C：参数邻域（阈值 ×0.8/×1.2）
# ---------------------------------------------------------------------------

def neighbourhood(strategy: dict[str, Any], ratio: float = 0.2) -> list[dict[str, Any]]:
    """阈值 ±ratio、双阈值同时变动、以及周期变体；只用于稳健性判断，不选最优。"""
    base = strategy["query"]
    filters = list(base.get("filters") or [])
    items: list[dict[str, Any]] = []

    def variant(values: dict[int, float], tag: str, fields: list[str]) -> dict[str, Any]:
        varied = [dict(f) for f in filters]
        for index, value in values.items():
            varied[index] = {**varied[index], "value": value}
        query = {**base, "filters": varied}
        return {
            "id": f"c-{_hash(query)}",
            "name": f"{strategy['name']}（{'/'.join(fields)} {tag}）",
            "hypothesis": (
                f"把 {'/'.join(fields)} 的阈值同向{'放宽' if tag == 'down' else '收紧'} 20%，"
                "结论不应翻转；翻转说明策略依赖单点。"
            ),
            "invalidation": "邻域内多数变体转为亏损，说明结论依赖单点阈值时停用。",
            "horizon": strategy.get("horizon") or "long",
            "query": query,
            "provenance": {
                "origin": "neighbourhood",
                "parent": strategy["id"],
                "varied": fields,
                "direction": tag,
                "verified": False,
            },
        }

    numeric = [
        (index, item.get("field"))
        for index, item in enumerate(filters)
        if isinstance(item.get("value"), (int, float))
    ]
    # 1) 单阈值 ±20%
    for index, field in numeric:
        for factor, tag in ((1 - ratio, "down"), (1 + ratio, "up")):
            value = filters[index]["value"] * factor
            value = round(value, 4) if isinstance(filters[index]["value"], float) else int(round(value))
            items.append(variant({index: value}, tag, [field]))
    # 2) 双阈值同时变动（只取前两个数值条件）
    if len(numeric) >= 2:
        for factor, tag in ((1 - ratio, "down"), (1 + ratio, "up")):
            values = {}
            for index, _field in numeric[:2]:
                raw = filters[index]["value"]
                value = raw * factor
                values[index] = round(value, 4) if isinstance(raw, float) else int(round(value))
            items.append(variant(values, tag, [field for _i, field in numeric[:2]]))

    # 3) 周期变体：条件不变，换观察窗口（短线/中线/长线各留一条）
    current = strategy.get("horizon") or "long"
    for horizon in horizon_mod.HORIZONS:
        if horizon == current:
            continue
        items.append(
            {
                "id": f"c-{_hash({'q': base, 'h': horizon, 'p': strategy['id']})}",
                "name": f"{strategy['name']}（{horizon} 周期）",
                "hypothesis": (
                    f"同一条条件换到 {horizon} 周期仍成立，说明信号不依赖某个调仓节奏。"
                ),
                "invalidation": "换周期后超额转负，说明收益来自节奏而非信号本身时停用。",
                "horizon": horizon,
                "query": base,
                "provenance": {
                    "origin": "neighbourhood",
                    "parent": strategy["id"],
                    "varied": ["horizon"],
                    "direction": "switch",
                    "horizon": horizon,
                    "verified": False,
                },
            }
        )
    return items


# ---------------------------------------------------------------------------
# D：反向构造画像
# ---------------------------------------------------------------------------

def _latest_periods(strategy_id: str) -> list[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT periods_json FROM strategy_runs WHERE strategy_id = ? AND window = '1y' "
            "ORDER BY id DESC LIMIT 1",
            (strategy_id,),
        ).fetchone()
    if not row or not row["periods_json"]:
        return []
    return json.loads(row["periods_json"])


def profile_query(
    strategy: dict[str, Any],
    best: bool = True,
    periods: int = 3,
    min_sample: int = 5,
) -> dict[str, Any]:
    """从「最好的 N 期」或「最差的 N 期」持仓画像反推条件（多期聚合，降低单期偶然）。"""
    recorded = _latest_periods(strategy["id"])
    if not recorded:
        raise ValueError("这条策略还没有落库的每期持仓，先跑一次回测（P6-12a）")
    ordered = sorted(recorded, key=lambda p: p.get("excess") or 0, reverse=best)[: max(1, periods)]

    symbols: list[str] = []
    dates: list[str] = []
    for period in ordered:
        day = period.get("exit_date") or period.get("entry_date")
        if day:
            dates.append(day)
        symbols.extend(item["symbol"] for item in period.get("holdings") or [])
    symbols = sorted(set(symbols))
    if len(symbols) < min_sample:
        raise ValueError(f"{len(ordered)} 期合计只有 {len(symbols)} 只持仓，样本不足以支撑画像（需 ≥{min_sample}）")

    from app.data import store as panel

    rows: list[tuple] = []
    with panel.session(read_only=True) as conn:
        for day in dates:
            marks = ",".join("?" for _ in symbols)
            rows.extend(
                conn.execute(
                    f"SELECT total_mv, pe_ttm, turnover_rate FROM daily_basic "
                    f"WHERE trade_date = ? AND symbol IN ({marks})",
                    [day, *symbols],
                ).fetchall()
            )
    if len(rows) < min_sample:
        raise ValueError(f"画像数据不足：{len(rows)} 条可用记录")

    def quantile(values: list[float], q: float) -> float:
        ordered_values = sorted(values)
        return ordered_values[min(len(ordered_values) - 1, int(q * (len(ordered_values) - 1)))]

    mv = [float(r[0]) for r in rows if r[0]]
    pe = [float(r[1]) for r in rows if r[1] and float(r[1]) > 0]
    turnover = [float(r[2]) for r in rows if r[2]]
    filters: list[dict[str, Any]] = []
    if mv:
        filters.append({"field": "total_mv", "op": ">=", "value": quantile(mv, 0.2)})
        filters.append({"field": "total_mv", "op": "<=", "value": quantile(mv, 0.8)})
    if pe:
        filters.append({"field": "pe_ttm", "op": "<=", "value": round(quantile(pe, 0.8), 2)})
    if turnover:
        filters.append({"field": "turnover_rate", "op": ">=", "value": round(quantile(turnover, 0.2), 2)})

    label = "最优" if best else "最差"
    return {
        "id": f"d-{_hash({'s': strategy['id'], 'best': best, 'periods': len(ordered), 'q': filters})}",
        "name": f"{strategy['name']}（{label} {len(ordered)} 期画像）",
        "hypothesis": (
            f"「{strategy['name']}」{label}的 {len(ordered)} 期持仓在市值/估值/换手上高度一致，"
            "把这组特征写成条件后仍应有类似暴露。"
        ),
        "invalidation": "画像条件在样本外无法复现超额，或持仓特征随市场漂移（市值中位数翻倍）时停用。",
        "horizon": strategy.get("horizon") or "long",
        "query": {
            "title": f"{strategy['name']} 画像",
            "filters": filters,
            "sort": [{"field": "total_mv", "desc": True}],
        },
        "provenance": {
            "origin": "profile",
            "parent": strategy["id"],
            "periods": [p.get("index") for p in ordered],
            "sample": len(rows),
            "verified": False,
        },
    }


# ---------------------------------------------------------------------------
# F：AI 自构建（注入 composer，便于测试；生产用 ChatClient）
# ---------------------------------------------------------------------------

AI_FIELDS = (
    "pe_ttm, pb, dv_ttm, total_mv, roe, gross_margin, net_margin, debt_ratio, "
    "revenue_yoy, profit_yoy, ret5, ret20, ret60, turnover_rate, volume_ratio, amount, "
    "amount, a_vstd_20, a_vstd_5, a_qtl20_60, a_corr_20, a_corr_5, a_mingap_60, "
    "a_kbar_kup, fd_pead, mf_net_20d, limit_up_5d"
)


def from_ai(
    composer: Callable[[dict[str, Any]], list[dict[str, Any]]],
    limit: int = 5,
    context: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """``composer`` 返回原始候选（可能不合法），这里负责校验与拒收。"""
    payload = context or {}
    payload.setdefault("fields", AI_FIELDS)
    payload.setdefault("champions", [item["name"] for item in store.list_strategies("champion")])
    payload.setdefault("watch", [item["name"] for item in store.list_strategies("watch")])
    payload.setdefault("factors", list(FACTOR_CUTS))
    # 记忆：最近的经验/复盘结论（只给几行，别把 prompt 撑爆）
    try:
        from app.agents import memory

        payload.setdefault("memory", [item.get("body", "")[:120] for item in memory.recent(4)])
    except Exception:  # noqa: BLE001 - 记忆不可用不影响生成
        payload.setdefault("memory", [])
    # 技能：把策略评审口径的头几行塞进 system，约束模型别写"赌一把"的假设
    try:
        skill = Path(__file__).resolve().parents[1] / "skills" / "strategy-review.md"
        payload.setdefault("skill", skill.read_text(encoding="utf-8")[:700])
    except Exception:  # noqa: BLE001
        payload.setdefault("skill", "")
    raw = composer(payload)
    items: list[dict[str, Any]] = []
    for entry in raw[:limit]:
        if not isinstance(entry, dict):
            continue
        query = {
            "title": str(entry.get("name") or "")[:40],
            "filters": entry.get("filters") or [],
            "sort": entry.get("sort") or [],
        }
        if not query["title"] or not query["filters"]:
            continue
        if not str(entry.get("invalidation") or "").strip():
            continue                     # 没有失效条件 → 拒收
        try:
            parsed = screen_query.ScreenQuery.from_dict(query)
            parsed.where()
            parsed.order_by()
        except screen_query.QueryError:
            continue                     # 字段/单位不合法 → 拒收
        items.append(
            {
                "id": f"f-{_hash(query)}",
                "name": query["title"],
                "hypothesis": str(entry.get("hypothesis") or "")[:200],
                "invalidation": str(entry["invalidation"])[:200],
                "horizon": horizon_mod.normalise(str(entry.get("horizon") or "mid")),
                "query": query,
                "provenance": {
                    "origin": "ai_composed",
                    # ``injected`` used to be the fallback for every real run because
                    # the composer never reported its model; unnamed now says so.
                    "model": payload.get("model") or "unspecified",
                    "prompt_id": payload.get("prompt_id") or "strategy-compose@v0.1",
                    "inputs": {
                        "champions": len(payload["champions"]),
                        "watch": len(payload["watch"]),
                        "factors": payload["factors"],
                        "memory": len(payload.get("memory") or []),
                        "skill": bool(payload.get("skill")),
                    },
                    "verified": False,
                },
            }
        )
    return items


# ---------------------------------------------------------------------------
# 共用：入库 + 回测
# ---------------------------------------------------------------------------

def log_ai_usage(
    model: str, prompt_tokens: int, completion_tokens: int, candidates: int, batch: str = ""
) -> bool:
    """F 的 token 记账：不记的话，"AI 生成很便宜"就只是一句感觉。

    Returns ``True`` when the row landed. A swallowed failure once made a real
    generation look like a test stub (``ai_generations`` empty, provenance
    ``model: injected``), so the failure is logged and reported instead.
    """
    try:
        with connection() as conn:
            conn.execute(
                "INSERT INTO ai_generations(model, prompt_tokens, completion_tokens, "
                "candidates, batch, created_at) VALUES(?, ?, ?, ?, ?, ?)",
                (model, prompt_tokens, completion_tokens, candidates, batch, now_iso()),
            )
        return True
    except Exception:  # noqa: BLE001 - 记账失败不该影响已生成的候选，但必须留痕
        log.exception("F 的 token 记账失败（model=%s, batch=%s）", model, batch)
        return False


def insert(items: list[dict[str, Any]], batch: str = "") -> int:
    """入库；``provenance.batch`` 记批次，方便以后按批复盘。"""
    written = 0
    tag = batch or f"gen-{date.today():%Y-%m-%d}"
    for item in items:
        if store.get(item["id"]):
            continue
        item["provenance"].setdefault("batch", tag)
        store.create(
            item["name"],
            item["query"],
            source=item["provenance"]["origin"],
            status="candidate",
            horizon=item["horizon"],
            notes=item["hypothesis"],
            invalidation=item["invalidation"],
            provenance=item["provenance"],
            strategy_id=item["id"],
        )
        written += 1
    return written


def backtest(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from app.backtest import service
    from app.screener import ranking

    results = []
    end = ranking._panel_end()
    for item in items:
        params = horizon_mod.params_for(item["horizon"])
        payload = {
            "query": item["query"],
            "rebalance": params["rebalance"],
            "top_n": params["top_n"],
            "title": item["name"],
        }
        if end:
            payload["end"] = end.isoformat()
        try:
            result = service.run(payload, persist=False)
        except Exception as exc:  # noqa: BLE001
            results.append({"id": item["id"], "error": str(exc)})
            continue
        metrics = ranking._metrics_of(result)
        two = store.latest_run(item["id"], "2y") or {}
        gate = horizon_mod.gate_check(item["horizon"], metrics,
                                      secondary=two.get("metrics") or None)
        store.save_run(
            item["id"],
            "1y",
            {**metrics, "gate": gate},
            start=(result.get("spec") or {}).get("start") or "",
            end=(result.get("spec") or {}).get("end") or "",
            periods=result.get("periods") or [],
            nav=[(item["trade_date"], item["nav"]) for item in result.get("nav") or []],
        )
        results.append({"id": item["id"], "metrics": metrics, "gate": gate})
    return results
