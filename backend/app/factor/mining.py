"""Template/GP factor mining pipeline.

The pipeline is intentionally staged:

1. generate a bounded candidate set (templates or GP);
2. evaluate on a monthly grid with next-open forward returns;
3. require in-sample and out-of-sample IC to agree;
4. apply Benjamini-Hochberg FDR across the batch;
5. promote at most a few factors into ``factor_zoo`` as ``validated``.

Only metadata/metrics are persisted for candidates; their values are recomputed
on demand. This keeps the DuckDB factor table for production factors only.
"""

from __future__ import annotations

import json
import random
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Optional

import numpy as np

from app.backtest import features
from app.data import store
from app.factor import ai, dsl, gp, metrics, panel, zoo

TEMPLATE_BASES: tuple[str, ...] = (
    # Scale-free / already-normalised quantities. Raw levels (amount, total_mv,
    # pe, pb, ...) are deliberately absent: ranking them just rediscovers a
    # size/liquidity proxy that the production zoo already contains.
    "ret_5", "ret_20", "ret_60",
    "ts_std(ret_1, 20)", "ts_std(ret_1, 60)",
    "ts_mean(turnover_rate, 20)",
    "gap_ma20", "gap_ma60", "drawdown_52w",
    "rsi12", "macd_hist", "boll_pos",
    "a_vstd_20", "a_corr_20",
    "mf_net_1d", "mf_net_20d", "margin_chg_20d", "chip_winner", "fd_pead",
)

TRANSFORMS: tuple[str, ...] = (
    "{x}",
    "neg({x})",
    "cs_rank({x})",
    "cs_zscore({x})",
)


class MiningError(ValueError):
    """A mining batch could not be run."""


def templates(limit: int = 1000) -> list[dict[str, Any]]:
    """Deterministic template enumeration, deduplicated by formula hash."""
    output: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(text: str) -> None:
        if len(output) >= limit:
            return
        try:
            ast = dsl.validate(dsl.parse(text), require_operator=True)
        except dsl.DslError:
            return
        digest = dsl.formula_hash(ast)
        if digest in seen:
            return
        seen.add(digest)
        output.append({"ast": ast, "text": dsl.to_text(ast), "hash": digest})

    bases = list(TEMPLATE_BASES)
    for base in bases:
        for transform in TRANSFORMS:
            add(transform.format(x=base))

    # Ratios/differences of two economically related bases (not all pairs).
    pairs = [
        ("ret_20", "ret_60"), ("ret_5", "ret_20"), ("ret_60", "ret_5"),
        ("pe_ttm", "pb"), ("mf_net_20d", "amount"), ("margin_chg_20d", "turnover_rate"),
        ("gap_ma20", "gap_ma60"), ("total_mv", "amount"), ("a_vstd_20", "turnover_rate"),
        ("ret_20", "ts_std(ret_1, 20)"), ("mf_net_1d", "mf_net_20d"),
        ("chip_winner", "drawdown_52w"), ("rsi12", "macd_hist"),
        ("a_corr_20", "a_vstd_20"), ("fd_pead", "ret_20"),
    ]
    for left, right in pairs:
        for expression in (f"div_safe({left}, {right})", f"sub({left}, {right})"):
            for transform in TRANSFORMS:
                add(transform.format(x=expression))

    # Window sweeps for the most reusable operators.
    for window in (5, 10, 20, 60, 120):
        for expression in (
            f"ts_mean(ret_1, {window})",
            f"ts_std(ret_1, {window})",
            f"ts_mean(turnover_rate, {window})",
            f"ts_rank(ret_20, {window})",
            f"delta(ret_20, {window})",
            f"ts_corr(ret_1, volume, {window})",
            f"decay_linear(ret_20, {window})",
        ):
            add(expression)
    return output


def _evaluate_one(
    ast: dict[str, Any],
    values: np.ndarray,
    forward: np.ndarray,
    split: int,
    *,
    horizon: int,
    rebalance: int,
) -> Optional[dict[str, Any]]:
    if not np.isfinite(values).any():
        return None
    all_ic = metrics.rank_ic(values, forward)
    summary = metrics.summarize(all_ic, horizon=horizon, rebalance=rebalance)
    if not summary["n_dates"]:
        return None
    is_ic = metrics.rank_ic(values[:split], forward[:split])
    oos_ic = metrics.rank_ic(values[split:], forward[split:])
    is_summary = metrics.summarize(is_ic, horizon=horizon, rebalance=rebalance)
    oos_summary = metrics.summarize(oos_ic, horizon=horizon, rebalance=rebalance)
    quantile = metrics.quantiles(values, forward)
    return {
        **summary,
        "is": is_summary,
        "oos": oos_summary,
        "monotonicity": quantile["monotonicity"],
        "spread_pct": quantile["spread_pct"],
        "coverage": metrics.coverage(values),
        "complexity": dsl.complexity(ast),
        "formula": dsl.to_text(ast),
        "family": _family(dsl.to_text(ast)),
    }


def _passes(item: dict[str, Any]) -> bool:
    is_stats = item.get("is") or {}
    oos_stats = item.get("oos") or {}
    if not is_stats.get("ic_mean") or not oos_stats.get("ic_mean"):
        return False
    if (is_stats["ic_mean"] > 0) != (oos_stats["ic_mean"] > 0):
        return False
    if abs(is_stats.get("icir") or 0.0) < 0.30:
        return False
    if abs(oos_stats.get("icir") or 0.0) < 0.20:
        return False
    if abs(item.get("ic_mean") or 0.0) < 0.01:
        return False
    if (item.get("monotonicity") or 0.0) < 0.30:
        return False
    if (item.get("coverage") or 0.0) < 0.60:
        return False
    if (item.get("n_dates") or 0) < 8:
        return False
    return True


def _family(formula: str) -> str:
    """A coarse economic family, used for the one-per-category weekly cap."""
    text = formula.lower()
    if any(token in text for token in ("pe_ttm", "pb", "ps_ttm", "dv_ttm")):
        return "估值"
    if any(token in text for token in ("roe", "roa", "gross_margin", "debt_ratio")):
        return "质量"
    if any(token in text for token in ("revenue", "profit", "yoy", "sue")):
        return "成长"
    if any(token in text for token in ("mf_", "elg_", "margin_chg", "north")):
        return "资金"
    if any(token in text for token in ("limit_up", "lhb", "chip")):
        return "情绪"
    if any(token in text for token in ("turnover", "amount", "volume")):
        return "流动性"
    if any(token in text for token in ("ret_", "mom", "gap_ma", "macd", "rsi")):
        return "动量/技术"
    return "自动挖掘"


def _max_correlation(item: dict[str, Any], loaded, existing: list[dict[str, Any]]) -> float:
    """Largest absolute correlation with an existing validated/champion factor."""
    try:
        candidate = dsl.evaluate(dsl.validate(json.loads(item["formula_json"])), loaded)
    except Exception:  # noqa: BLE001
        return 0.0
    max_corr = 0.0
    for row in existing:
        try:
            other = dsl.evaluate(dsl.validate(json.loads(row["formula_json"])), loaded)
        except Exception:  # noqa: BLE001
            continue
        mask = np.isfinite(candidate) & np.isfinite(other)
        if int(mask.sum()) < 100:
            continue
        x = candidate[mask]
        y = other[mask]
        if float(np.std(x)) < 1e-12 or float(np.std(y)) < 1e-12:
            continue
        corr = abs(float(np.corrcoef(x, y)[0, 1]))
        if np.isfinite(corr):
            max_corr = max(max_corr, corr)
    return max_corr


def _week_start() -> str:
    now = datetime.now(timezone.utc).astimezone()
    monday = now - timedelta(days=now.weekday())
    return monday.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def run_batch(
    *,
    source: str = "templates",
    budget: int = 300,
    horizon: int = 20,
    rebalance: int = 20,
    start: Optional[date] = None,
    end: Optional[date] = None,
    promote: int = 3,
    seed: int = 42,
    batch: Optional[str] = None,
    job_id: Optional[int] = None,
) -> dict[str, Any]:
    """Run one mining batch and return a compact report."""
    if budget < 1:
        raise MiningError("budget 必须 >= 1")
    batch = batch or f"{source}-{date.today():%Y-%m-%d}"
    zoo.init_schema()
    with store.session() as conn:
        latest = end or conn.execute("SELECT MAX(trade_date) FROM daily").fetchone()[0]
        if latest is None:
            raise MiningError("面板没有行情")
        end = latest
        start = start or (end - timedelta(days=365 * 5))
        days = [
            row[0] for row in conn.execute(
                "SELECT cal_date FROM calendar WHERE is_open AND cal_date BETWEEN ? AND ? "
                "ORDER BY cal_date",
                [start, end],
            ).fetchall()
        ]
        if len(days) < rebalance * 12:
            raise MiningError("区间太短，至少需要 12 个调仓截面")
        grid = days[::rebalance]
        features.build(conn, grid, end)
        loaded = panel.load_bt_feat(conn, grid)
        forward = panel.forward_returns(conn, loaded.dates, loaded.symbols, horizon)
        split = max(1, int(len(loaded.dates) * 0.7))

        if source == "templates":
            candidates = templates(limit=budget)
        elif source == "gp":
            candidates = gp.generate(limit=budget, seed=seed)
        elif source == "ai":
            candidates = ai.generate(limit=min(int(budget), 20))
        else:
            raise MiningError("source 只能是 templates / gp / ai")

        job_id = job_id or zoo.create_job(batch, source, budget, seed)
        evaluated: list[dict[str, Any]] = []
        for candidate in candidates:
            ast = candidate["ast"]
            try:
                values = dsl.evaluate(ast, loaded)
            except Exception:  # noqa: BLE001 - one bad formula must not stop the batch
                continue
            item = _evaluate_one(
                ast, values, forward, split, horizon=horizon, rebalance=rebalance
            )
            if item is None:
                continue
            item.update({
                "hash": candidate["hash"],
                "formula_json": json.dumps(dsl.canonical(ast), ensure_ascii=False),
                "ast": ast,
            })
            evaluated.append(item)

        # FDR across the batch, then the pre-registered economic gates.
        p_values = []
        for item in evaluated:
            t_value = (item.get("is") or {}).get("t_nw") or 0.0
            p_values.append(metrics.p_value(t_value))
        accepted = metrics.fdr_mask(p_values, q=0.10)
        qualified = [
            item for item, passed in zip(evaluated, accepted)
            if passed and _passes(item) and not zoo.get(f"m_{item['hash']}")
        ]
        qualified.sort(
            key=lambda item: min(
                abs((item.get("is") or {}).get("icir") or 0.0),
                abs((item.get("oos") or {}).get("icir") or 0.0),
            ),
            reverse=True,
        )

        week_promotions = zoo.promotions_since(_week_start())
        week_count = len(week_promotions)
        category_counts = Counter(row.get("category") or "" for row in week_promotions)
        existing = [
            row for row in zoo.list_factors()
            if row.get("status") in {"validated", "watch", "champion"}
        ]
        promoted = 0
        promoted_items: list[dict[str, Any]] = []
        correlation_skipped = 0
        for item in qualified:
            if promoted >= promote or week_count >= 5:
                break
            family = item.get("family") or "自动挖掘"
            if category_counts.get(family, 0) >= 1:
                continue
            if _max_correlation(item, loaded, existing) > 0.9:
                correlation_skipped += 1
                continue
            name = f"m_{item['hash']}"
            direction = 1 if (item.get("ic_mean") or 0) >= 0 else -1
            zoo.upsert(
                name=name,
                label=f"挖掘·{item['hash'][:6]}",
                category=family,
                direction=direction,
                formula_json=item["formula_json"],
                formula_text=item["formula"],
                complexity=int(item["complexity"]),
                source=source,
                status="validated",
                provenance={"job_id": job_id, "batch": batch, "hash": item["hash"]},
            )
            zoo.save_metrics(
                name, "is", item["is"], rebalance=rebalance, horizon=horizon
            )
            zoo.save_metrics(
                name, "oos", item["oos"], rebalance=rebalance, horizon=horizon
            )
            zoo.event(
                name, "candidate", "validated",
                f"{source} 批次通过 IS/OOS 与 FDR：IS ICIR "
                f"{item['is']['icir']:+.3f} / OOS {item['oos']['icir']:+.3f}",
                metrics=item,
                actor="auto:mining",
            )
            zoo.add_candidate(
                job_id, item["hash"], item["formula_json"], item["formula"],
                "promoted", item, "validated",
            )
            existing.append({"formula_json": item["formula_json"]})
            promoted_items.append(item)
            promoted += 1
            week_count += 1
            category_counts[family] = category_counts.get(family, 0) + 1

        promoted_hashes = {item["hash"] for item in promoted_items}
        for item in evaluated:
            if item["hash"] in promoted_hashes:
                continue
            zoo.add_candidate(
                job_id, item["hash"], item["formula_json"], item["formula"],
                "coarse", item, "rejected",
            )

        stats = {
            "generated": len(candidates),
            "evaluated": len(evaluated),
            "qualified": len(qualified),
            "promoted": promoted,
            "fdr_accept": int(sum(accepted)),
            "weekly_promotions": week_count,
            "correlation_skipped": correlation_skipped,
        }
        zoo.finish_job(job_id, "ok", stats)
        return {
            "job_id": job_id,
            "batch": batch,
            "dates": [day.isoformat() for day in loaded.dates],
            "symbols": len(loaded.symbols),
            "stats": stats,
            "promoted": [
                {"name": f"m_{item['hash']}", "formula": item["formula"],
                 "is_icir": item["is"]["icir"], "oos_icir": item["oos"]["icir"]}
                for item in promoted_items
            ],
        }
