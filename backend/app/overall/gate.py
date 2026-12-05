"""Deterministic theme-side gate.

The gate is deliberately not an LLM decision.  It reads the same 18-row scan,
applies pre-registered weights and hard vetoes, and returns open / selective /
closed.  The multi-agent report may explain the gate, but cannot change it.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Optional

from app.data import store

GATE_WEIGHTS = {
    "trend": 0.30,
    "breadth": 0.20,
    "liquidity": 0.15,
    "sentiment": 0.15,
    "risk": 0.20,
}
GATE_SELECTIVE_SCORE = 45
GATE_OPEN_SCORE = 65
GATE_INDUSTRY_MIN_SCORE = 60
GATE_MAX_INDUSTRIES = 5
GATE_MAX_STYLES = 1


def _num(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _scale(value: Optional[float], low: float, high: float) -> float:
    if value is None:
        return 0.0
    if high <= low:
        return 50.0
    return max(0.0, min(100.0, (float(value) - low) / (high - low) * 100))


def _next_trade_day(as_of: str) -> str:
    try:
        day = date.fromisoformat(str(as_of)[:10])
    except ValueError:
        return str(as_of)
    try:
        days = store.get_trade_days()
        later = [item for item in days if item > day]
        if later:
            return later[0].isoformat()
    except Exception:  # noqa: BLE001 - panel may be unavailable in tests
        pass
    return (day + timedelta(days=1)).isoformat()


def evaluate(scan: dict[str, Any]) -> dict[str, Any]:
    """Return a gate decision from a scan snapshot.  Missing data fails closed."""
    day = str(scan.get("as_of") or "")
    return evaluate_at(scan, _latest_trade_date(), _next_trade_day(day) if day else "")


def evaluate_at(scan: dict[str, Any], latest: Optional[str], expires_at: str, *,
                weights: Optional[dict[str, float]] = None) -> dict[str, Any]:
    """Shared pure rule; historical callers supply their own decision clock."""
    trend = scan.get("market", {}).get("trend") or {}
    breadth = scan.get("market", {}).get("breadth") or {}
    turnover = scan.get("market", {}).get("turnover") or {}
    limits = scan.get("market", {}).get("limits") or {}
    margin = scan.get("market", {}).get("margin") or {}
    sentiment = scan.get("sentiment") or {}
    as_of = str(scan.get("as_of") or "")

    reasons: list[str] = []
    hard: list[str] = []
    if not trend or trend.get("ma20") is None:
        hard.append("沪深300 均线数据不足")
    if not breadth:
        hard.append("市场宽度数据为空")
    if not turnover:
        hard.append("成交额数据为空")
    if not limits:
        hard.append("涨跌停数据为空")
    if not margin:
        hard.append("两融数据为空")

    trend_score = 0.0
    if trend.get("above_ma20"):
        trend_score += 25
    if trend.get("above_ma60"):
        trend_score += 25
    if (_num(trend.get("ret20")) or 0) > 0:
        trend_score += 25
    if (_num(trend.get("ret5")) or 0) > 0:
        trend_score += 25

    breadth_score = (
        0.6 * _scale(_num(breadth.get("up_ratio")), 20, 80)
        + 0.4 * _scale(_num(breadth.get("above_ma20_ratio")), 20, 70)
    )
    liquidity_score = _scale(_num(turnover.get("ratio_to_20d_avg")), 0.65, 1.35)
    sentiment_score = _num(sentiment.get("percentile"))
    if sentiment_score is None:
        sentiment_score = _num(sentiment.get("score")) or 50.0

    risk_score = 100.0
    limit_down = _num(limits.get("limit_down")) or 0.0
    risk_score -= min(40.0, max(0.0, limit_down - 20.0) * 1.5)
    margin_chg = _num(margin.get("chg_5d_pct"))
    if margin_chg is None:
        margin_chg = _num(margin.get("chg_20d_pct"))
    if margin_chg is not None and margin_chg < 0:
        risk_score -= min(30.0, abs(margin_chg) * 3.0)
    risk_score = max(0.0, min(100.0, risk_score))

    scores = {
        "trend": round(trend_score, 1),
        "breadth": round(breadth_score, 1),
        "liquidity": round(liquidity_score, 1),
        "sentiment": round(sentiment_score, 1),
        "risk": round(risk_score, 1),
    }
    gate_score = round(
        sum(scores[key] * value for key, value in
            (GATE_WEIGHTS if weights is None else weights).items()), 1
    )

    if trend.get("above_ma20") is False and (_num(breadth.get("above_ma20_ratio")) or 0) < 30:
        hard.append("沪深300 在 MA20 下方且站上 MA20 比例 <30%")
    if limit_down > 50:
        hard.append(f"跌停 {int(limit_down)} 家 >50")
    amount_ratio = _num(turnover.get("ratio_to_20d_avg"))
    if amount_ratio is not None and amount_ratio < 0.65:
        hard.append(f"成交额/20 日均额 {amount_ratio:.2f} <0.65")
    if margin_chg is not None and margin_chg < -5:
        hard.append(f"两融 5 日变化 {margin_chg:.2f}% < -5%")

    if not as_of:
        hard.append("扫描缺少 as_of")
    if latest and as_of and as_of != latest:
        hard.append(f"扫描日期 {as_of} 不是最新交易日 {latest}")

    status = "closed"
    if not hard:
        if gate_score >= GATE_OPEN_SCORE:
            status = "open"
        elif gate_score >= GATE_SELECTIVE_SCORE:
            status = "selective"
        else:
            reasons.append(
                f"闸门分数 {gate_score} < {GATE_SELECTIVE_SCORE}"
            )

    allowed = _allowed(scan)
    needs_industry = status == "selective"
    if needs_industry and not any(item["kind"] != "style" for item in allowed):
        reasons.append("selective 白名单为空，按 closed 处理")
        status = "closed"

    reasons = hard + reasons + [
        f"trend={scores['trend']}",
        f"breadth={scores['breadth']}",
        f"liquidity={scores['liquidity']}",
        f"sentiment={scores['sentiment']}",
        f"risk={scores['risk']}",
    ]
    return {
        "as_of": as_of,
        "status": status,
        "requires_industry": needs_industry,
        "score": gate_score,
        "components": scores,
        "reasons": reasons,
        "allowed": allowed,
        "expires_at": expires_at,
        "stale": bool(latest and as_of and as_of != latest),
    }


def _allowed(scan: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    industries = [
        item
        for item in scan.get("industries") or []
        if item.get("rating") in {"超配", "标配"}
        and (_num(item.get("score")) or 0) >= GATE_INDUSTRY_MIN_SCORE
    ]
    for item in industries[:GATE_MAX_INDUSTRIES]:
        output.append(
            {
                "kind": "industry",
                "key": item["name"],
                "id": item["id"],
                "rating": item.get("rating"),
                "score": item.get("score"),
            }
        )
    styles = sorted(
        scan.get("styles") or [], key=lambda item: _num(item.get("score")) or 0, reverse=True
    )
    for item in styles[:GATE_MAX_STYLES]:
        output.append(
            {
                "kind": "style",
                "key": item["name"],
                "id": item["id"],
                "rating": item.get("rating"),
                "score": item.get("score"),
            }
        )
    return output


def _latest_trade_date() -> Optional[str]:
    try:
        with store.session(read_only=True) as conn:
            row = conn.execute("SELECT MAX(trade_date) FROM daily").fetchone()
        return row[0].isoformat() if row and row[0] else None
    except Exception:  # noqa: BLE001
        return None


def industry_allowed(gate: Optional[dict[str, Any]], industry: Any) -> tuple[bool, str]:
    """Whether a stock's industry passes an existing gate.

    The gate only grants/denies permission; it never sizes the position.
    No gate (never computed) means no restriction.
    """
    if not gate:
        return True, ""
    if gate.get("stale"):
        return False, "闸门已过期，按 closed 处理"
    if gate.get("status") == "closed":
        return False, "闸门 closed，禁止新开/加仓"
    allowed = gate.get("allowed") or []
    industries = {
        str(item.get("key")) for item in allowed if item.get("kind") == "industry"
    }
    if not industries:
        return True, ""
    name = str(industry or "").strip()
    if name and name in industries:
        return True, f"行业「{name}」在白名单"
    return False, f"行业「{name or '未知'}」不在闸门白名单"


def check(gate: dict[str, Any], kind: str, key: str, action: str = "buy") -> dict[str, Any]:
    """Check one theme against an existing gate; sells always pass."""
    if action in {"sell", "reduce"}:
        return {
            "allowed": True,
            "status": gate.get("status"),
            "reason": "卖出/减仓不受主题闸门限制",
            "gate_id": gate.get("id"),
            "as_of": gate.get("as_of"),
            "stale": gate.get("stale", False),
        }
    if gate.get("stale"):
        return _deny(gate, "闸门已过期，按 closed 处理")
    if gate.get("status") == "closed":
        return _deny(gate, "闸门 closed，禁止新开多头")
    wanted = f"{kind}:{key}"
    allowed = {str(item.get("id")) for item in gate.get("allowed") or []}
    if wanted in allowed:
        return {
            "allowed": True,
            "status": gate.get("status"),
            "reason": f"{wanted} 在白名单内",
            "gate_id": gate.get("id"),
            "as_of": gate.get("as_of"),
            "stale": False,
        }
    return _deny(gate, f"{wanted} 不在白名单")


def _deny(gate: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "allowed": False,
        "status": gate.get("status"),
        "reason": reason,
        "gate_id": gate.get("id"),
        "as_of": gate.get("as_of"),
        "stale": gate.get("stale", False),
    }
