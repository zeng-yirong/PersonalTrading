"""Factor mining orchestration: validate the request, evaluate, keep the run."""

from __future__ import annotations

import threading
from datetime import date, timedelta
from typing import Any, Optional

from app.factor import evaluate, library, store
from app.factor.evaluate import FactorError, HORIZONS, Spec

RUN_LOCK = threading.Lock()   # one writer at a time: the panel is a single file
DEFAULT_YEARS = 3
MAX_YEARS = 5


def _latest_factor_metrics() -> dict[str, dict[str, Any]]:
    """The newest evaluation's per-factor metrics, keyed by factor name.

    The library page uses this to show "last evaluated" columns without opening
    the run history. A factor absent from the newest run has no entry, which is
    different from "evaluated and weak".
    """
    try:
        return store.latest_metrics()
    except Exception:  # noqa: BLE001 - metadata must render before the first run
        return {}


def meta() -> dict[str, Any]:
    from app.data import store as panel

    with panel.session(read_only=True) as conn:
        row = conn.execute("SELECT MIN(trade_date), MAX(trade_date) FROM daily").fetchone()
        universe = dict(evaluate.UNIVERSE)
        if panel.table_exists(conn, "symbols"):
            universe["symbols"] = int(conn.execute(
                "SELECT COUNT(*) FROM symbols WHERE asset_type = 'stock'"
            ).fetchone()[0] or 0)
            universe["delisted"] = int(conn.execute(
                "SELECT COUNT(*) FROM symbols WHERE asset_type = 'stock' "
                "AND (delist_date IS NOT NULL OR is_active = FALSE)"
            ).fetchone()[0] or 0)
    latest = _latest_factor_metrics()
    factors = library.catalogue(include_imported=True)
    for item in factors:
        item["latest"] = latest.get(item["name"])
    return {
        "panel": {
            "start": row[0].isoformat() if row and row[0] else None,
            "end": row[1].isoformat() if row and row[1] else None,
        },
        "defaults": {
            "start_years": DEFAULT_YEARS,
            "rebalance": 20,
            "horizon": 20,
            "execution": "next_open",
        },
        "universe": universe,
        "limits": {
            "max_years": MAX_YEARS,
            "rebalance": [5, 10, 20, 60],
            "horizons": list(HORIZONS),
            "executions": list(evaluate.EXECUTIONS),
            "min_sections": 12,
        },
        "factors": factors,
        "defaults_by_category": {
            category: {"rebalance": rebalance, "horizon": horizon}
            for category, (rebalance, horizon) in library.RECOMMENDED_BY_CATEGORY.items()
        },
        "imported": {
            "alpha158": len(library.alpha158_factors()),
            "academic": len(library.academic_factors()),
            "gtja": len(library.gtja_factors()),
            "fundamental": len(library.fundamental_factors()),
            "note": "用 source=alpha158 / academic / gtja / fundamental 分别评估；all 全跑",
        },
        "metrics": {
            "ic": "每个截面因子值与未来收益的 Spearman 秩相关（平均秩处理并列值）",
            "icir": "IC 均值 / IC 标准差；|ICIR| < 0.1 基本等同于噪音",
            "t_stat": "Newey-West 调整后的 t（lag=max(0, 前瞻-调仓间隔)）；|t| < 2 时不要下结论",
            "spread": "第 5 分组减第 1 分组的平均前瞻收益（百分点）",
        },
    }


def _run_per_factor_params(
    *,
    start,
    end,
    factors,
    oos_months: int,
    incremental: bool,
    execution: str,
) -> dict[str, Any]:
    """Run each factor with its own category/name default parameters.

    ``evaluate.run`` takes one horizon/rebalance for a batch, so factors are
    grouped by their recommended pair and the resulting factor rows are merged
    into a single run. This keeps one history entry and one ``factor_latest``
    update while allowing each factor to use its own horizon.
    """
    groups: dict[tuple[int, int], list[Any]] = {}
    params_by_factor: dict[str, dict[str, int]] = {}
    for factor in factors:
        rebalance, horizon = library.recommended(factor)
        groups.setdefault((rebalance, horizon), []).append(factor)
        params_by_factor[factor.name] = {"rebalance": rebalance, "horizon": horizon}

    chunks: list[dict[str, Any]] = []
    for (rebalance, horizon), group in sorted(groups.items()):
        spec = Spec(
            start=start, end=end, rebalance=rebalance, horizon=horizon,
            factors=group, oos_months=oos_months, incremental=incremental,
            execution=execution,
        )
        try:
            chunk = evaluate.run(spec)
        except FactorError as exc:
            # A short window can be too short for the 60/60 group. Skip that
            # group instead of failing the whole mixed-parameter run.
            if "没有任何因子" in str(exc) or "区间太短" in str(exc):
                continue
            raise
        if chunk.get("factors"):
            chunks.append(chunk)

    if not chunks:
        raise FactorError("当前区间太短，没有任何因子拿到足够截面")
    merged: list[dict[str, Any]] = []
    for chunk in chunks:
        for item in chunk.get("factors") or []:
            params = params_by_factor.get(item["name"], {})
            item["rebalance"] = params.get("rebalance", chunk["config"]["rebalance"])
            item["horizon"] = params.get("horizon", chunk["config"]["horizon"])
            merged.append(item)
    merged.sort(key=lambda item: (not item.get("passed", True), -abs(item.get("icir") or 0)))

    first = chunks[0]
    config = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "rebalance": 0,
        "horizon": 0,
        "factors": [factor.name for factor in factors],
        "oos_months": oos_months,
        "incremental": incremental,
        "execution": execution,
        "auto_params": True,
        "params_by_factor": params_by_factor,
    }
    output: dict[str, Any] = {
        "config": config,
        "universe": first.get("universe") or {},
        "lookback": first.get("lookback"),
        "sections": max((chunk.get("sections") or 0) for chunk in chunks),
        "evaluated_dates": max((item.get("n_dates") or 0) for item in merged),
        "factors": merged,
    }
    if oos_months:
        output["out_of_sample_period"] = first.get("out_of_sample_period")
        output["oos_sections"] = max((chunk.get("oos_sections") or 0) for chunk in chunks)
        output["oos_evaluated_dates"] = max(
            (chunk.get("oos_evaluated_dates") or 0) for chunk in chunks
        )
        output["gate_passed"] = sum(chunk.get("gate_passed") or 0 for chunk in chunks)
    return output


def run(payload: dict[str, Any]) -> dict[str, Any]:
    from app.data import store as panel

    with panel.session(read_only=True) as conn:
        row = conn.execute("SELECT MIN(trade_date), MAX(trade_date) FROM daily").fetchone()
    panel_start = row[0] if row else None
    panel_end = row[1] if row else None
    if panel_end is None:
        raise FactorError("面板里还没有行情，请先运行 scripts/sync_market.py")

    end = _date(payload.get("end")) or panel_end
    start = _date(payload.get("start")) or (end - timedelta(days=365 * DEFAULT_YEARS))
    if panel_start and start < panel_start:
        start = panel_start
    if end > panel_end:
        end = panel_end
    if start >= end:
        raise FactorError(f"开始日 {start} 必须早于结束日 {end}")
    if (end - start).days > 365 * MAX_YEARS:
        raise FactorError(f"区间最长 {MAX_YEARS} 年")
    if (end - start).days < 365:
        raise FactorError("至少需要一年数据，否则 IC 的统计意义不足")

    rebalance = int(payload.get("rebalance") or 20)
    if not 1 <= rebalance <= 250:
        raise FactorError("调仓周期必须在 1-250 个交易日之间")

    horizon = int(payload.get("horizon") or 20)
    if horizon not in HORIZONS:
        raise FactorError(f"前瞻期只能是 {'、'.join(str(h) for h in HORIZONS)} 个交易日")

    oos_months = int(payload.get("oos_months") or 0)
    if oos_months and not 3 <= oos_months <= 24:
        raise FactorError("样本外区间只能是 0（关闭）或 3-24 个月")

    source = str(payload.get("source") or "panel").strip().lower()
    if source not in {"panel", "alpha158", "academic", "gtja", "fundamental", "all"}:
        raise FactorError("source 只能是 panel / alpha158 / academic / gtja / fundamental / all")
    incremental = bool(payload.get("incremental"))

    execution = str(payload.get("execution") or "next_open").strip().lower()
    if execution not in {"next_open", "close"}:
        raise FactorError("execution 只能是 next_open（次日开盘，默认）或 close（收盘，仅对照）")

    names = [str(item) for item in (payload.get("factors") or [])]
    try:
        if names:
            factors = library.validate(names)
        elif source == "alpha158":
            factors = library.alpha158_factors()
        elif source == "academic":
            factors = library.academic_factors()
        elif source == "gtja":
            factors = library.gtja_factors()
        elif source == "fundamental":
            factors = library.fundamental_factors()
        elif source == "all":
            factors = list(library.panel_factors()) + library.imported()
        else:
            factors = list(library.panel_factors())
    except ValueError as exc:
        raise FactorError(str(exc)) from exc

    category = str(payload.get("category") or "").strip()
    # An explicit factor list wins over the category shortcut: selecting one
    # factor must not be filtered out because an old category is still in the form.
    if category and not names:
        factors = [factor for factor in factors if factor.category == category]
        if not factors:
            raise FactorError(f"来源里没有类别为 {category} 的因子")

    auto_params = bool(payload.get("auto_params"))
    with RUN_LOCK:
        if auto_params:
            result = _run_per_factor_params(
                start=start, end=end, factors=factors,
                oos_months=oos_months, incremental=incremental,
                execution=execution,
            )
        else:
            spec = Spec(
                start=start,
                end=end,
                rebalance=rebalance,
                horizon=horizon,
                factors=factors,
                oos_months=oos_months,
                incremental=incremental,
                execution=execution,
            )
            result = evaluate.run(spec)
    result["id"] = store.save(result)
    try:
        from app.agents import experience

        experience.extract_factors()
    except Exception:  # noqa: BLE001 - derived archive must not fail the factor run
        pass
    result["created_at"] = _created_at(result["id"])
    return result


def history(limit: int = 5) -> list[dict[str, Any]]:
    return store.list_runs(limit)


def detail(run_id: int) -> Optional[dict[str, Any]]:
    return store.get(run_id)


def _date(raw: Any) -> Optional[date]:
    if raw in (None, ""):
        return None
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw))
    except ValueError as exc:
        raise FactorError(f"日期格式应为 YYYY-MM-DD：{raw}") from exc


def _created_at(run_id: int) -> str:
    record = store.get(run_id)
    return record["created_at"] if record else ""
