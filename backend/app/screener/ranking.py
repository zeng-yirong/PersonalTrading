"""每周把策略库里的 champion 跑一遍（近一年 + 近两年），按超额排序留档。

两个约束写在代码里：

* **同一口径**：所有策略共用同一段区间、同一调仓周期、同一持仓数、同一份费用模型，
  否则排名毫无意义；
* **失败不吞**：某个策略跑空（命中太少或报错）也进结果，标 ``failed`` 排最后——
  "今年这条策略选不出票"是可见的事实，不是悄悄消失。

排名字段是**超额年化**（相对沪深300）：只看绝对收益的话，普涨年份所有策略都"很好"。
"""

from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import date, timedelta
from typing import Any, Optional

from app.db import connection, now_iso
from app.strategy import store as strategy_store

KEEP_BATCHES = 20
RANK_FIELD = "excess_cagr_pct"
WINDOWS = {"1y": 365, "2y": 730}


def _metrics_of(result: Optional[dict[str, Any]]) -> dict[str, Any]:
    metrics = (result or {}).get("metrics") or {}
    keys = (
        "periods",
        "total_return_pct",
        "cagr_pct",
        RANK_FIELD,
        "max_drawdown_pct",
        "hit_rate_pct",
        "exposure_pct",
        "trades",
        "empty_periods",
        "avg_holding_days",
        "turnover_pct",
        "fee_drag_pct",
        "win_loss_ratio",
        "skipped_buys",
    )
    return {**{key: metrics.get(key) for key in keys},
            "budget_mode": ((result or {}).get("spec") or {}).get("budget_mode")}


def _sort_key(row: dict[str, Any]) -> tuple:
    value = row.get(RANK_FIELD)
    if row["status"] != "ok" or value is None:
        return (1, 0.0)
    return (0, -float(value))


def _panel_end() -> Optional[date]:
    from app.backtest import service as backtest_service

    try:
        _first, last, _coverage = backtest_service.panel_bounds()
        return last
    except Exception:  # noqa: BLE001 - 面板不可用时让 backtest 自己报错
        return None


def run_all(
    rebalance: int = 20, top_n: int = 10, persist: bool = True
) -> dict[str, Any]:
    """跑全部 champion（两个窗口），**按 horizon 分组**用各自的参数与门槛。

    ``rebalance`` / ``top_n`` 只在策略自己的 params 与分类默认值都缺时兜底。
    """
    from app.backtest import service as backtest_service
    from app.strategy import horizon as horizon_mod

    strategies = strategy_store.list_testable()
    rows: list[dict[str, Any]] = []
    end = _panel_end()

    for strategy in strategies:
        horizon = horizon_mod.normalise(strategy.get("horizon") or "long")
        params = horizon_mod.params_for(horizon, strategy.get("params") or {})
        base = {
            "query": strategy["query"],
            "rebalance": int(params["rebalance"]),
            "top_n": int(params["top_n"]),
            "title": strategy["name"],
        }
        result: Optional[dict[str, Any]] = None
        error = ""
        try:
            result = backtest_service.run({**base, "end": end.isoformat()} if end else base,
                                          persist=False)
        except Exception as exc:  # noqa: BLE001 - 一条策略失败不打断整批
            error = f"{type(exc).__name__}: {exc}"

        metrics = _metrics_of(result)
        gate = horizon_mod.gate_check(horizon, metrics)
        spec = (result or {}).get("spec") or {}
        row = {
            "id": strategy["id"],
            "label": strategy["name"],
            "horizon": horizon,
            "params": params,
            "query": strategy["query"],
            "benchmark_endpoints": bool((result or {}).get("benchmark_endpoints")),
            "status": "ok" if result else "failed",
            "error": error,
            "start": spec.get("start"),
            "end": spec.get("end"),
            **metrics,
            "gate": gate,
        }

        long_metrics: dict[str, Any] = {}
        if result and end:
            start_2y = (end - timedelta(days=WINDOWS["2y"])).isoformat()
            try:
                long_result = backtest_service.run(
                    {**base, "start": start_2y, "end": end.isoformat()}, persist=False
                )
                long_metrics = _metrics_of(long_result)
                long_spec = long_result.get("spec") or {}
                long_metrics.update(
                    start=long_spec.get("start"), end=long_spec.get("end"),
                    benchmark_endpoints=bool(long_result.get("benchmark_endpoints")),
                )
            except Exception as exc:  # noqa: BLE001
                long_metrics = {"error": f"{type(exc).__name__}: {exc}"}

        row["year2"] = long_metrics
        row["_periods"] = (result or {}).get("periods")
        row["_nav"] = [(item["trade_date"], item["nav"]) for item in (result or {}).get("nav") or []]
        rows.append(row)

    rank_rows(rows)
    batch = {
        "created_at": now_iso(),
        "as_of": end.isoformat() if end else None,
        "start": rows[0].get("start") if rows else None,
        "end": rows[0].get("end") if rows else None,
        "rebalance": rebalance,
        "top_n": top_n,
        "grouped": True,
        "rows": rows,
    }
    if persist:
        batch["id"] = save(batch)
        _persist_runs(batch)
    return batch


def rank_rows(rows):
    """设定当前集合内的短/中/长线名次；不跨组比较。"""
    order = {name: index for index, name in enumerate(("short", "mid", "long"))}
    rows.sort(key=lambda row: (order.get(row.get("horizon"), 9), _sort_key(row)))
    rank = 0
    current = None
    for row in rows:
        if row.get("horizon") != current:      # 换组就重新从 1 开始
            current = row.get("horizon")
            rank = 0
        if row["status"] != "ok":
            row["rank"] = None
            continue
        rank += 1
        row["rank"] = rank


def _persist_runs(batch: dict[str, Any], conn=None) -> None:
    for row in batch["rows"]:
        if row["status"] != "ok":
            continue
        strategy_store.save_run(
            row["id"],
            "1y",
            {
                key: row.get(key)
                for key in (
                    "periods", "total_return_pct", "cagr_pct", RANK_FIELD,
                    "max_drawdown_pct", "hit_rate_pct", "exposure_pct", "trades",
                    "empty_periods", "avg_holding_days", "turnover_pct", "fee_drag_pct",
                    "win_loss_ratio", "skipped_buys", "horizon", "params", "gate", "budget_mode",
                )
            },
            batch_id=batch.get("id"),
            rank=row.get("rank"),
            start=row.get("start") or "",
            end=row.get("end") or "",
            periods=row.get("_periods") or None,
            nav=row.get("_nav") or None,
            conn=conn,
        )
        long_metrics = row.get("year2") or {}
        if long_metrics.get("excess_cagr_pct") is not None or long_metrics.get("periods"):
            strategy_store.save_run(
                row["id"],
                "2y",
                long_metrics,
                batch_id=batch.get("id"),
                rank=row.get("rank"),
                start=long_metrics.get("start") or "",
                end=long_metrics.get("end") or "",
                conn=conn,
            )


def save(batch: dict[str, Any], conn=None) -> int:
    with (connection() if conn is None else nullcontext(conn)) as conn:
        cursor = conn.execute(
            "INSERT INTO preset_batches(created_at, as_of, start, end, rebalance, top_n, "
            "rows_json) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (
                batch["created_at"],
                batch.get("as_of"),
                batch.get("start"),
                batch.get("end"),
                batch.get("rebalance"),
                batch.get("top_n"),
                json.dumps(batch.get("rows") or [], ensure_ascii=False),
            ),
        )
        batch_id = int(cursor.lastrowid)
        conn.execute(
            "DELETE FROM preset_batches WHERE id NOT IN "
            "(SELECT id FROM preset_batches ORDER BY id DESC LIMIT ?)",
            (KEEP_BATCHES,),
        )
    return batch_id


def latest(as_of: Optional[date] = None) -> Optional[dict[str, Any]]:
    where = "WHERE as_of <= ? " if as_of else ""
    order = "as_of DESC, id DESC" if as_of else "id DESC"
    with connection() as conn:
        row = conn.execute(
            "SELECT id, created_at, as_of, start, end, rebalance, top_n, rows_json "
            f"FROM preset_batches {where}ORDER BY {order} LIMIT 1",
            [as_of.isoformat()] if as_of else [],
        ).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "as_of": row["as_of"],
        "start": row["start"],
        "end": row["end"],
        "rebalance": row["rebalance"],
        "top_n": row["top_n"],
        "rows": json.loads(row["rows_json"] or "[]"),
    }


def describe() -> dict[str, Any]:
    """选股预设按相位中位收益；附带的历史周榜仍按原口径。"""
    from app.strategy import top_presets

    picks = top_presets.describe()
    return {
        "presets": [
            {
                "id": item["id"],
                "label": item["label"],
                "text": item.get("text") or "",
                "horizon": item.get("horizon") or "long",
                "status": item.get("status"),
                "total_return_pct": item.get("total_return_pct"),
                "median_return_pct": item.get("median_return_pct"),
                "stability": item.get("stability"),
                "excess_cagr_pct": item.get("excess_cagr_pct"),
                "gate_passed": item.get("gate_passed"),
            }
            for item in picks["presets"]
        ],
        "preset_source": picks["source"],
        "preset_rank_field": "median_return_pct",
        "batch": latest(),
        "rank_field": RANK_FIELD,
    }
