"""Rule layer: hard constraints the advisor cannot override.

The model may phrase and prioritise, but the allowed action set and the minimum
trim shares are computed here. In particular, a stop-loss breach always removes
"add" from the allowed set, even when the profile allows adding to losers.
"""

from __future__ import annotations

from typing import Any, Optional

MIN_ADD_AMOUNT = 20_000_000.0  # 20 日均成交额下限（元）
ACTION_ORDER = ("加仓", "减仓", "清仓", "持有", "观察")


def _trim_shares(excess_value: float, price: float, shares: float) -> int:
    if price <= 0 or excess_value <= 0:
        return 0
    lots = int(excess_value / price / 100) * 100
    if lots < 100:
        lots = 100
    return min(int(shares), lots)


def evaluate(context: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    total = float(context["account"]["total"]) or 1.0
    cash = float(context["account"]["cash"])
    cash_pct = cash / total * 100
    positions = [dict(item) for item in context["account"]["positions"]]
    max_single = float(profile["max_single_pct"])
    max_sector = float(profile["max_sector_pct"])
    cash_floor = float(profile["cash_floor_pct"])
    stop = float(profile["stop_loss_pct"])
    take = float(profile["take_profit_pct"])
    max_hold = int(profile["max_holding_days"])
    add_ratio = float(profile["add_loser_ratio"])
    add_above = str(profile["add_above"])
    market = context["market"]
    regime = market.get("regime")

    sector_weights: dict[str, float] = {}
    for item in positions:
        sector = item.get("industry") or "未分类"
        sector_weights[sector] = sector_weights.get(sector, 0.0) + float(item["weight_pct"])
    sector_over = {
        sector: round(value, 2)
        for sector, value in sector_weights.items()
        if value > max_sector + 0.01
    }

    portfolio_flags: list[str] = []
    if cash_pct < cash_floor:
        portfolio_flags.append(f"现金 {cash_pct:.1f}% 低于下限 {cash_floor:.0f}%")
    for item in positions:
        if float(item["weight_pct"]) > max_single + 0.01:
            portfolio_flags.append(
                f"{item['name']} 权重 {item['weight_pct']:.1f}% 超过单票上限 {max_single:.0f}%"
            )
    for sector, value in sector_over.items():
        portfolio_flags.append(f"{sector} 行业权重 {value:.1f}% 超过上限 {max_sector:.0f}%")
    if regime == "risk_off":
        portfolio_flags.append("市场偏防守：本轮禁止加仓")

    required_by_symbol: dict[str, list[dict[str, Any]]] = {}
    for sector, value in sector_over.items():
        members = [item for item in positions if (item.get("industry") or "未分类") == sector]
        members.sort(key=lambda item: float(item["market_value"]), reverse=True)
        excess = (value - max_sector) / 100 * total
        if members:
            target = members[0]
            shares = _trim_shares(excess, float(target["price"]), float(target["shares"]))
            if shares:
                required_by_symbol.setdefault(target["symbol"], []).append({
                    "action": "减仓", "min_shares": shares,
                    "reason": f"{sector} 行业超配 {value - max_sector:.1f}pp",
                })

    output = []
    for item in positions:
        pnl = float(item.get("pnl_pct") or 0.0)
        price = float(item.get("price") or 0.0)
        shares = float(item.get("shares") or 0.0)
        weight = float(item.get("weight_pct") or 0.0)
        metrics = item.get("metrics") or {}
        flags: list[str] = []
        required = list(required_by_symbol.get(item["symbol"], []))
        sellable = not item.get("suspended") and not item.get("limit_down") and not item.get("t1")
        buyable = not item.get("suspended") and not item.get("limit_up")

        stop_hit = pnl <= -stop
        take_hit = pnl >= take
        time_hit = int(item.get("hold_days") or 0) >= max_hold
        weight_over = weight > max_single + 0.01

        if stop_hit:
            flags.append(f"跌破止损 {stop:.0f}%（当前 {pnl:+.1f}%）")
            if sellable:
                required = [{"action": "清仓", "min_shares": int(shares),
                             "reason": "跌破止损线"}]
            else:
                flags.append("当前不可卖（T+1/跌停/停牌）")
        elif take_hit:
            flags.append(f"达到止盈 {take:.0f}%（当前 {pnl:+.1f}%）")
        if time_hit:
            flags.append(f"持有 {item['hold_days']} 日达到上限 {max_hold}")
        if weight_over:
            excess = (weight - max_single) / 100 * total
            shares_to_trim = _trim_shares(excess, price, shares)
            if sellable and shares_to_trim:
                required.append({
                    "action": "减仓", "min_shares": shares_to_trim,
                    "reason": f"单票权重 {weight:.1f}% 超过 {max_single:.0f}%",
                })
        if item.get("t1"):
            flags.append("T+1：当日买入不可卖")
        if item.get("limit_up"):
            flags.append("涨停：不可买")
        if item.get("limit_down"):
            flags.append("跌停：不可卖")
        if item.get("suspended"):
            flags.append("停牌：不可交易")
        if (metrics.get("avg_amount_20") or 0) < MIN_ADD_AMOUNT:
            flags.append("流动性不足，不建议加仓")

        allowed = {"持有", "观察"}
        if sellable and shares > 0:
            allowed |= {"减仓", "清仓"}
        add_reason = None
        add_shares = 0
        add_ok = False
        if not stop_hit and buyable and regime != "risk_off" and shares > 0 and price > 0:
            room_value = total * max_single / 100 - float(item["market_value"])
            cash_room = cash - total * cash_floor / 100
            sector = item.get("industry") or "未分类"
            sector_room = (max_sector - sector_weights.get(sector, 0.0)) / 100 * total
            base_value = min(
                room_value, cash_room, sector_room,
                float(item["market_value"]) * add_ratio,
            )
            add_shares = int(max(0.0, base_value) / price / 100) * 100
            above = metrics.get("above_ma60") if add_above == "ma60" else metrics.get("above_ma20")
            reasons = []
            if add_shares < 100:
                reasons.append("没有可加仓额度")
            if sector_room <= 0:
                reasons.append(f"{sector} 行业额度已满")
            if not above:
                reasons.append(f"价格不在 {add_above.upper()} 上方")
            if (metrics.get("avg_amount_20") or 0) < MIN_ADD_AMOUNT:
                reasons.append("流动性不足")
            recent = item.get("recent_buy_days")
            if recent is not None and recent < 20:
                reasons.append(f"{recent} 个交易日内已加过")
            decision = (item.get("run") or {}).get("decision")
            if decision in {"否决", "无法评估"}:
                reasons.append(f"原推演裁定为「{decision}」")
            if reasons:
                add_reason = "；".join(reasons)
            else:
                add_ok = True
                allowed.add("加仓")
        if stop_hit:
            allowed.discard("加仓")
        if not add_ok and not add_reason:
            add_reason = "当前不满足加仓条件"

        output.append({
            **item,
            "stop_hit": stop_hit,
            "take_hit": take_hit,
            "time_hit": time_hit,
            "weight_over": weight_over,
            "flags": flags,
            "allowed_actions": [action for action in ACTION_ORDER if action in allowed],
            "required": required,
            "add_ok": add_ok,
            "add_shares_max": add_shares if add_ok else 0,
            "add_blocked_reason": None if add_ok else add_reason,
        })

    return {
        "profile": profile,
        "market": {"regime": regime, "label": market.get("label")},
        "portfolio": {
            "cash_pct": round(cash_pct, 2),
            "flags": portfolio_flags,
            "sector_weights": {key: round(value, 2) for key, value in sector_weights.items()},
        },
        "positions": output,
        "constraints": portfolio_flags,
    }


def fallback_action(item: dict[str, Any]) -> dict[str, Any]:
    """Deterministic advice when the model is unavailable or invalid."""
    required = item.get("required") or []
    if required:
        first = required[0]
        return {
            "action": first["action"],
            "shares": int(first.get("min_shares") or 0),
            "reasons": [first["reason"]],
            "invalidates_if": "",
        }
    if item.get("take_hit") and "减仓" in item.get("allowed_actions", []):
        return {"action": "减仓", "shares": 0, "reasons": ["达到止盈线，按纪律减仓"], "invalidates_if": ""}
    if item.get("add_ok"):
        return {"action": "持有", "shares": 0, "reasons": ["满足加仓条件，但规则输出不加仓"], "invalidates_if": ""}
    return {"action": "持有", "shares": 0, "reasons": item.get("flags") or ["未触发硬约束"], "invalidates_if": ""}
