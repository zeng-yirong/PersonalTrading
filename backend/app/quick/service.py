"""Technical quick-diagnosis service: load → analyse → persist → render."""

from __future__ import annotations

from typing import Any

from app.db import list_watchlist
from app.quick import context, engine, store


class QuickError(RuntimeError):
    pass


def diagnose(symbol: str, *, persist: bool = True) -> dict[str, Any]:
    try:
        ctx = context.load(symbol)
        result = engine.build_diagnosis(ctx)
        if persist:
            result["forecast_ids"] = store.save(result)
        return result
    except context.QuickError as exc:
        raise QuickError(str(exc)) from exc


def batch_watchlist(limit: int = 50) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    as_of = ""
    for item in list_watchlist()[:limit]:
        try:
            diagnosis = diagnose(item["symbol"], persist=False)
            levels = diagnosis["levels"]
            t5 = diagnosis["scenarios"]["t5"]
            rows.append(
                {
                    "symbol": diagnosis["symbol"],
                    "name": diagnosis["name"] or item.get("name"),
                    "as_of": diagnosis["as_of"],
                    "close": diagnosis["close"],
                    "stage": diagnosis["stage"]["key"],
                    "stage_label": diagnosis["stage"]["label"],
                    "stage_confidence": diagnosis["stage"]["confidence"],
                    "stage_rank": diagnosis["stage"]["rank"],
                    "direction_score": diagnosis["direction_score"],
                    "prob_up": t5["probabilities"]["up"],
                    "prob_flat": t5["probabilities"]["flat"],
                    "prob_down": t5["probabilities"]["down"],
                    "nearest_support": levels.get("nearest_support"),
                    "nearest_resistance": levels.get("nearest_resistance"),
                    "excess_20d": diagnosis["relative_strength"].get("excess_20d"),
                    "resonance": diagnosis["resonance"],
                    "anomalies": [item["label"] for item in diagnosis["anomalies"]],
                    "one_liner": diagnosis["one_liner"],
                }
            )
            as_of = max(as_of, diagnosis["as_of"])
        except Exception as exc:  # noqa: BLE001 - one bad symbol must not kill the scan
            errors.append({"symbol": item.get("symbol") or "", "error": str(exc)})
    rows.sort(key=lambda item: (item["stage_rank"], item["direction_score"]), reverse=True)
    return {
        "count": len(rows),
        "as_of": as_of or None,
        "rows": rows,
        "errors": errors,
    }


def history(symbol: str, limit: int = 20) -> list[dict[str, Any]]:
    return store.history(symbol, limit)


def review() -> dict[str, Any]:
    return store.review()


def stats() -> dict[str, Any]:
    return store.stats()


def _price(value: Any) -> str:
    return "—" if value is None else f"{float(value):,.2f}"


def _pct(value: Any) -> str:
    return "—" if value is None else f"{float(value):+.2f}%"


def render_markdown(diagnosis: dict[str, Any]) -> str:
    stage = diagnosis["stage"]
    levels = diagnosis["levels"]
    lines = [
        f"# {diagnosis['name']}（{diagnosis['symbol']}）技术快诊",
        "",
        f"> 截止 {diagnosis['as_of']} ｜ 收盘 {_price(diagnosis['close'])} ｜ "
        f"{stage['label']}（置信 {stage['confidence']}）",
        "",
        f"**{diagnosis['one_liner']}**",
        "",
        "## 技术阶段",
        "",
    ]
    lines += [f"- {item}" for item in stage.get("evidence") or []]
    lines += ["", "## 关键位", ""]
    for item in levels.get("resistances") or []:
        lines.append(f"- 压力 {_price(item['price'])}（{item['label']}，{_pct(item['distance_pct'])}）")
    for item in levels.get("supports") or []:
        lines.append(f"- 支撑 {_price(item['price'])}（{item['label']}，{_pct(item['distance_pct'])}）")
    lines += ["", "## 情景（推算，不是承诺）", ""]
    for key in ("t5", "t20"):
        block = diagnosis["scenarios"][key]
        probs = block["probabilities"]
        lines.append(
            f"### {block['horizon']}：上行 {probs['up']}% / 震荡 {probs['flat']}% / 下行 {probs['down']}%"
        )
        for scenario in block["scenarios"].values():
            lines.append(
                f"- {scenario['label']} {scenario['probability']}%："
                f"{scenario['trigger']}；目标 {scenario['target']}；失效 {scenario['invalidation']}"
            )
        lines.append("")
    lines += ["## 观察信号", ""]
    lines += [f"- {item['text']}" for item in diagnosis.get("signals") or []]
    lines += ["", "## 多周期", ""]
    for frame in diagnosis.get("timeframes") or []:
        lines.append(f"- {frame['label']}：{frame['trend']}（MA20 {_price(frame['ma20'])}）")
    lines.append(f"- 共振：{diagnosis.get('resonance')}")
    lines += ["", "## 相对强弱", ""]
    relative = diagnosis.get("relative_strength") or {}
    lines.append(
        f"- 20 日：个股 {_pct(relative.get('stock_ret20'))}，沪深300 "
        f"{_pct(relative.get('index_ret20'))}，超额 {_pct(relative.get('excess_20d'))}"
    )
    if diagnosis.get("data_gaps"):
        lines += ["", "## 数据缺口", ""]
        lines += [f"- {item}" for item in diagnosis["data_gaps"]]
    lines += ["", "---", "", "规则引擎计算，不含模型判断；仅供个人研究。"]
    return "\n".join(lines)
