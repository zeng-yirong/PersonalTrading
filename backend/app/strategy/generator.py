"""策略来源 B / C / D / E / F：把"候选从哪来"变成可执行的生成器。

统一约定（与 spec §3.5 一致）：

* 每个候选都是 ``ScreenQuery`` + ``horizon`` + **失效条件** + ``provenance.origin``；
* 生成器**不调模型**（F 除外）、可复现（同一输入两次生成同样的条件）；
* 生成物只是 candidate，生死仍由分组门槛 + 观察期决定。

B 因子组合的阈值用的是各因子在评估里的 ICIR 符号（负 → 取低分位）。
C 只做稳健性：阈值 ×0.8/×1.2，看邻域是否同向，不选最优。
D 从某一期持仓反推画像（需要 ``strategy_runs.periods_json``）。
E 从最近主题报告的 ``scope`` 找行业，拼成条件。
F 让模型读「策略库 + 记忆 + 技能 + 因子库 + 字段目录」写条件，一轮生成统一回测。
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any, Callable, Optional

from app.db import connection
from app.screener import query as screen_query
from app.strategy import horizon as horizon_mod
from app.strategy import store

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


def from_factors(limit: int = 10) -> list[dict[str, Any]]:
    """两个因子 × 各自切点 × 兜底条件，按固定顺序枚举（可复现）。"""
    names = sorted(FACTOR_CUTS)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, first in enumerate(names):
        for second in names[i + 1:]:
            for cut_a in FACTOR_CUTS[first]["cuts"]:
                for cut_b in FACTOR_CUTS[second]["cuts"]:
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
    """每个数值阈值生成 ±ratio 两个变体；只用于稳健性判断，不选最优。"""
    base = strategy["query"]
    filters = list(base.get("filters") or [])
    items: list[dict[str, Any]] = []
    for index, item in enumerate(filters):
        if not isinstance(item.get("value"), (int, float)):
            continue
        for factor, tag in ((1 - ratio, "down"), (1 + ratio, "up")):
            value = item["value"] * factor
            value = round(value, 4) if isinstance(item["value"], float) else int(round(value))
            varied = [dict(f) for f in filters]
            varied[index] = {**item, "value": value}
            query = {**base, "filters": varied}
            items.append(
                {
                    "id": f"c-{_hash(query)}",
                    "name": f"{strategy['name']}（{item['field']} {tag}）",
                    "hypothesis": (
                        f"若策略真的有效，把 {item['field']} 的阈值 {item['op']} {item['value']} "
                        f"放宽/收紧 20% 到 {value}，结论不应翻转。"
                    ),
                    "invalidation": "邻域内多数变体转为亏损，说明结论依赖单点阈值时停用。",
                    "horizon": strategy.get("horizon") or "long",
                    "query": query,
                    "provenance": {
                        "origin": "neighbourhood",
                        "parent": strategy["id"],
                        "varied": item["field"],
                        "direction": tag,
                        "value": value,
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
    strategy: dict[str, Any], best: bool = True, min_sample: int = 5
) -> dict[str, Any]:
    """从某一期持仓反推条件；样本不足直接拒绝。"""
    periods = _latest_periods(strategy["id"])
    if not periods:
        raise ValueError("这条策略还没有落库的每期持仓，先跑一次回测（P6-12a）")
    chosen = max(periods, key=lambda p: p.get("excess") or 0) if best else min(
        periods, key=lambda p: p.get("excess") or 0
    )
    holdings = chosen.get("holdings") or []
    if len(holdings) < min_sample:
        raise ValueError(f"这一期只有 {len(holdings)} 只持仓，样本不足以支撑画像（需 ≥{min_sample}）")
    symbols = [item["symbol"] for item in holdings]
    marks = ",".join("?" for _ in symbols)
    with connection() as conn:
        pass  # SQLite 连接不查面板；画像走 DuckDB
    from app.data import store as panel

    exit_date = chosen.get("exit_date") or chosen.get("entry_date")
    with panel.session(read_only=True) as conn:
        rows = conn.execute(
            f"SELECT symbol, total_mv, pe_ttm, turnover_rate FROM daily_basic "
            f"WHERE trade_date = ? AND symbol IN ({marks})",
            [exit_date, *symbols],
        ).fetchall()
    if len(rows) < min_sample:
        raise ValueError(f"画像数据不足：{exit_date} 只有 {len(rows)} 只可查")

    def quantile(values: list[float], q: float) -> float:
        ordered = sorted(values)
        return ordered[min(len(ordered) - 1, int(q * (len(ordered) - 1)))]

    mv = [float(r[1]) for r in rows if r[1]]
    pe = [float(r[2]) for r in rows if r[2] and float(r[2]) > 0]
    turnover = [float(r[3]) for r in rows if r[3]]
    filters: list[dict[str, Any]] = []
    if mv:
        filters.append({"field": "total_mv", "op": ">=", "value": quantile(mv, 0.2)})
        filters.append({"field": "total_mv", "op": "<=", "value": quantile(mv, 0.8)})
    if pe:
        filters.append({"field": "pe_ttm", "op": "<=", "value": round(quantile(pe, 0.8), 2)})
    if turnover:
        filters.append({"field": "turnover_rate", "op": ">=", "value": round(quantile(turnover, 0.2), 2)})

    return {
        "id": f"d-{_hash({'s': strategy['id'], 'best': best, 'period': chosen.get('index')})}",
        "name": f"{strategy['name']}（{'最优' if best else '最差'}期画像）",
        "hypothesis": (
            f"「{strategy['name']}」{(chosen.get('entry_date') or '')} 那一期"
            f"{'跑赢' if best else '跑输'}基准 {round((chosen.get('excess') or 0) * 100, 2)}%，"
            "持仓画像（市值/估值/换手）反推成条件后仍应有类似暴露。"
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
            "period": chosen.get("index"),
            "sample": len(rows),
            "verified": False,
        },
    }


# ---------------------------------------------------------------------------
# E：主题/行业驱动
# ---------------------------------------------------------------------------

def from_topic(limit: int = 2) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, topic, scope, as_of, markdown FROM topic_reports "
            "ORDER BY id DESC LIMIT 5"
        ).fetchall()
    if not rows:
        raise ValueError("还没有主题报告，先跑一次主题研究")
    from app.data import store as panel

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    with panel.session(read_only=True) as conn:
        industries = {
            row[0].strip()
            for row in conn.execute("SELECT DISTINCT industry FROM symbols").fetchall()
            if row[0]
        }
    for row in rows:
        scope = (row["scope"] or "").strip()
        matched = [name for name in industries if scope and (scope in name or name in scope)]
        if not matched:
            # 复盘/情绪类报告的 scope 是"大盘"，不是行业；退一步从正文里找行业名，
            # 出现 ≥2 次才算数（只提一次的多半是顺带一提）。
            body = f"{row['topic'] or ''}\n{row['markdown'] or ''}"
            counts = {
                name: body.count(name) for name in industries if len(name) >= 2 and name in body
            }
            matched = [name for name, times in sorted(counts.items(), key=lambda kv: -kv[1]) if times >= 2][:3]
        for industry in matched[:limit]:
            query = {
                "title": f"{industry}·主题",
                "universe": {"industries": [industry]},
                "filters": [
                    {"field": "amount", "op": ">=", "value": 50_000_000},
                    {"field": "pe_ttm", "op": "<=", "value": 60},
                ],
                "sort": [{"field": "ret20", "desc": True}],
            }
            identifier = f"e-{_hash(query)}"
            if identifier in seen:
                continue
            seen.add(identifier)
            items.append(
                {
                    "id": identifier,
                    "name": query["title"],
                    "hypothesis": (
                        f"主题报告「{row['topic']}」（{row['as_of']}）指向 {industry}，"
                        "行业内的资金流入与估值约束条件应能跑出超额。"
                    ),
                    "invalidation": "行业指数相对沪深300 连续 4 周跑输，或主题报告结论被后续报告推翻时停用。",
                    "horizon": "mid",
                    "query": query,
                    "provenance": {
                        "origin": "theme",
                        "report_id": row["id"],
                        "sector": industry,
                        "verified": False,
                    },
                }
            )
    if not items:
        raise ValueError("最近的主题报告里没有可匹配的行业（scope 不是行业名），不硬凑")
    return items[:limit]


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
                    "model": payload.get("model") or "injected",
                    "prompt_id": payload.get("prompt_id") or "strategy-compose@v0.1",
                    "inputs": {
                        "champions": len(payload["champions"]),
                        "watch": len(payload["watch"]),
                        "factors": payload["factors"],
                    },
                    "verified": False,
                },
            }
        )
    return items


# ---------------------------------------------------------------------------
# 共用：入库 + 回测
# ---------------------------------------------------------------------------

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
        gate = horizon_mod.gate_check(item["horizon"], metrics)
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
