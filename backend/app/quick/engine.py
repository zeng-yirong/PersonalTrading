"""Deterministic technical quick-diagnosis engine.

Quick mode deliberately does not call an LLM.  It classifies the current
technical stage, maps the nearest support/resistance, and turns a rule-based
trend score into T+5 / T+20 scenario probabilities.  The same panel input must
always produce the same card, which is what makes the forecast scorable later.
"""

from __future__ import annotations

import math
from datetime import date
from typing import Any, Optional

from app.services.indicators import compute_all, sma

ENGINE_VERSION = "quick-v1"

STAGE_BIAS = {
    "主升趋势": 2,
    "加速/过热": 1,
    "突破待确认": 1,
    "上升中回调": 1,
    "筑底/反转尝试": 1,
    "高位震荡/滞涨": 0,
    "震荡/方向不明": 0,
    "超跌反弹": 0,
    "跌破待确认": -1,
    "下跌趋势": -2,
    "数据不足": 0,
}

STAGE_RANK = {
    "主升趋势": 5,
    "突破待确认": 4,
    "上升中回调": 3,
    "筑底/反转尝试": 3,
    "高位震荡/滞涨": 2,
    "震荡/方向不明": 1,
    "超跌反弹": 1,
    "加速/过热": 0,
    "跌破待确认": -2,
    "下跌趋势": -3,
    "数据不足": -9,
}

HORIZONS = {"T+5": 5, "T+20": 20}
THRESHOLDS = {"T+5": 1.5, "T+20": 3.0}


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pct(value: Optional[float], digits: int = 2) -> str:
    return "数据不足" if value is None else f"{value:+.{digits}f}%"


def _price(value: Optional[float]) -> str:
    return "数据不足" if value is None else f"{value:,.2f}"


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _return_pct(closes: list[float], days: int) -> Optional[float]:
    if len(closes) <= days or not closes[-1 - days]:
        return None
    return (closes[-1] / closes[-1 - days] - 1.0) * 100.0


def _series_change(series: list[Optional[float]], days: int = 5) -> Optional[float]:
    values = [value for value in series if value is not None]
    if len(values) <= days or not values[-1 - days]:
        return None
    return (values[-1] / values[-1 - days] - 1.0) * 100.0


def _mean(values: list[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


def _atr(bars: list[dict[str, Any]], window: int = 14) -> Optional[float]:
    if len(bars) <= 1:
        return None
    rows = bars[-window:]
    ranges: list[float] = []
    for index, bar in enumerate(rows):
        high = _num(bar.get("high"))
        low = _num(bar.get("low"))
        if high is None or low is None:
            continue
        if index == 0:
            ranges.append(high - low)
            continue
        prev_close = _num(rows[index - 1].get("close"))
        if prev_close is None:
            ranges.append(high - low)
            continue
        ranges.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    return _mean(ranges)


def _technical(bars: list[dict[str, Any]]) -> dict[str, Any]:
    bars = [bar for bar in bars if _num(bar.get("close")) is not None]
    if not bars:
        return {
            "bars": 0,
            "last_date": "",
            "close": None,
            "prev_close": None,
            "pct_chg": None,
            "open": None,
            "high": None,
            "low": None,
            "volume": None,
            "volume_ratio": None,
            "gap_pct": None,
            "close_history": [],
            "ma5": None,
            "ma10": None,
            "ma20": None,
            "ma60": None,
            "ma20_slope": None,
            "ma60_slope": None,
            "dif": None,
            "dea": None,
            "macd_hist": None,
            "prev_macd_hist": None,
            "rsi14": None,
            "boll_upper": None,
            "boll_mid": None,
            "boll_lower": None,
            "boll_width": None,
            "ret5": None,
            "ret20": None,
            "ret60": None,
            "high_52w": None,
            "low_52w": None,
            "high_20_prior": None,
            "low_20_prior": None,
            "high_60": None,
            "low_60": None,
            "drawdown_52w": None,
            "pos52": None,
            "atr": None,
            "atr_pct": None,
            "close_vs_ma20": None,
            "close_vs_ma60": None,
        }
    closes = [float(bar["close"]) for bar in bars]
    highs = [float(bar["high"]) for bar in bars if _num(bar.get("high")) is not None]
    lows = [float(bar["low"]) for bar in bars if _num(bar.get("low")) is not None]
    volumes = [float(bar["volume"]) for bar in bars if _num(bar.get("volume")) is not None]
    last_bar = bars[-1]

    candles = [{"close": close} for close in closes]
    indicators = compute_all(candles)
    latest = indicators.get("latest") or {}
    ma20_series = indicators.get("ma20") or []
    ma60_series = indicators.get("ma60") or []
    hist_series = (indicators.get("macd") or {}).get("hist") or []
    hist_values = [value for value in hist_series if value is not None]

    close = closes[-1] if closes else None
    ma20 = _num(latest.get("ma20"))
    ma60 = _num(latest.get("ma60"))
    prev_close = closes[-2] if len(closes) > 1 else _num(last_bar.get("pre_close"))
    pct_chg = (
        (close / prev_close - 1.0) * 100.0
        if close is not None and prev_close not in (None, 0)
        else None
    )
    high_52w = max(highs[-250:]) if highs else None
    low_52w = min(lows[-250:]) if lows else None
    high_20_prior = max(highs[-21:-1]) if len(highs) >= 21 else None
    low_20_prior = min(lows[-21:-1]) if len(lows) >= 21 else None
    high_60 = max(highs[-60:]) if highs else None
    low_60 = min(lows[-60:]) if lows else None
    volume_20 = _mean(volumes[-21:-1]) if len(volumes) >= 21 else None
    volume_ratio = volumes[-1] / volume_20 if volume_20 else None
    atr = _atr(bars)
    boll_upper = _num(latest.get("boll_upper"))
    boll_mid = _num(latest.get("boll_mid"))
    boll_lower = _num(latest.get("boll_lower"))
    boll_width = (
        (boll_upper - boll_lower) / boll_mid * 100.0
        if boll_upper is not None and boll_lower is not None and boll_mid
        else None
    )
    pos52 = (
        (close - low_52w) / (high_52w - low_52w) * 100.0
        if close is not None and low_52w is not None and high_52w not in (None, low_52w)
        else None
    )
    gap_pct = (
        (_num(last_bar.get("open")) / prev_close - 1.0) * 100.0
        if _num(last_bar.get("open")) is not None and prev_close not in (None, 0)
        else None
    )

    return {
        "bars": len(bars),
        "last_date": str(last_bar.get("trade_date") or "")[:10],
        "close": close,
        "prev_close": prev_close,
        "pct_chg": pct_chg,
        "open": _num(last_bar.get("open")),
        "high": _num(last_bar.get("high")),
        "low": _num(last_bar.get("low")),
        "volume": _num(last_bar.get("volume")),
        "volume_ratio": volume_ratio,
        "gap_pct": gap_pct,
        "close_history": closes,
        "ma5": _num(latest.get("ma5")),
        "ma10": _num(latest.get("ma10")),
        "ma20": ma20,
        "ma60": ma60,
        "ma20_slope": _series_change(ma20_series, 5),
        "ma60_slope": _series_change(ma60_series, 5),
        "dif": _num(latest.get("dif")),
        "dea": _num(latest.get("dea")),
        "macd_hist": _num(latest.get("macd_hist")),
        "prev_macd_hist": hist_values[-2] if len(hist_values) >= 2 else None,
        "rsi14": _num(latest.get("rsi14")),
        "boll_upper": boll_upper,
        "boll_mid": boll_mid,
        "boll_lower": boll_lower,
        "boll_width": boll_width,
        "ret5": _return_pct(closes, 5),
        "ret20": _return_pct(closes, 20),
        "ret60": _return_pct(closes, 60),
        "high_52w": high_52w,
        "low_52w": low_52w,
        "high_20_prior": high_20_prior,
        "low_20_prior": low_20_prior,
        "high_60": high_60,
        "low_60": low_60,
        "drawdown_52w": (close / high_52w - 1.0) * 100.0 if close and high_52w else None,
        "pos52": pos52,
        "atr": atr,
        "atr_pct": (atr / close * 100.0) if atr is not None and close else None,
        "close_vs_ma20": (close / ma20 - 1.0) * 100.0 if close and ma20 else None,
        "close_vs_ma60": (close / ma60 - 1.0) * 100.0 if close and ma60 else None,
    }


def _stage(data: dict[str, Any]) -> dict[str, Any]:
    close = data["close"]
    ma5, ma10, ma20, ma60 = data["ma5"], data["ma10"], data["ma20"], data["ma60"]
    rsi, hist, prev_hist = data["rsi14"], data["macd_hist"], data["prev_macd_hist"]
    slope, ret5, ret20 = data["ma20_slope"], data["ret5"], data["ret20"]
    vol_ratio = data["volume_ratio"]
    evidence: list[str] = []

    if data["bars"] < 60 or None in (ma20, ma60) or close is None:
        return {
            "key": "数据不足",
            "label": "数据不足",
            "bias": 0,
            "rank": STAGE_RANK["数据不足"],
            "confidence": 0,
            "summary": "日线不足 60 根，无法判断中期技术阶段。",
            "evidence": ["需要至少 60 根日线计算 MA60 与趋势。"],
        }

    if data["high_20_prior"] and close >= data["high_20_prior"] * 0.995 and (vol_ratio or 0) >= 1.2 and close > ma20:
        key, label = "突破待确认", "突破待确认"
        evidence.append(f"收盘 {_price(close)} 逼近/突破 20 日高点 {_price(data['high_20_prior'])}，量比 {_fmt(vol_ratio)}。")
    elif data["low_20_prior"] and close <= data["low_20_prior"] * 1.005 and close < ma20 and (vol_ratio or 0) >= 1.1:
        key, label = "跌破待确认", "跌破待确认"
        evidence.append(f"收盘 {_price(close)} 逼近/跌破 20 日低点 {_price(data['low_20_prior'])}，量比 {_fmt(vol_ratio)}。")
    else:
        extended = close > ma20 > ma60 and (
            (rsi or 0) >= 70 or (data["close_vs_ma20"] or 0) >= 8
        )
        weakening = (
            (prev_hist is not None and hist is not None and hist < prev_hist)
            or (ret5 or 0) < 3
        )
        if extended and weakening:
            key, label = "加速/过热", "加速/过热"
            evidence.append(f"价格偏离 MA20 {_pct(data['close_vs_ma20'])}，RSI14 {_fmt(rsi)}。")
            evidence.append("MACD 柱走弱或 5 日涨幅收敛，追高赔率下降。")
        elif extended:
            key, label = "加速/过热", "加速/过热"
            evidence.append(f"价格偏离 MA20 {_pct(data['close_vs_ma20'])}，RSI14 {_fmt(rsi)}。")
        elif ma5 > ma10 > ma20 > ma60 and (slope or 0) > 0 and close > ma20:
            key, label = "主升趋势", "主升趋势"
            evidence.append(f"MA5>MA10>MA20>MA60，MA20 近 5 日 {_pct(slope)}。")
            evidence.append(f"收盘 {_price(close)} 在 MA20 上方 {_pct(data['close_vs_ma20'])}。")
            if hist is not None and hist < 0:
                evidence.append(f"MACD 柱为负（{_fmt(hist, 3)}），动能与均线趋势不一致，需防高位震荡。")
        elif ma20 > ma60 and (slope or 0) > 0 and close < ma20 and close >= ma60 * 0.97 and (rsi or 100) < 55:
            key, label = "上升中回调", "上升中回调"
            evidence.append(f"MA20 仍高于 MA60 且上行，收盘回踩 MA20 下方 {_pct(data['close_vs_ma20'])}。")
            evidence.append(f"RSI14 {_fmt(rsi)}，属于趋势内回调而非破位。")
        elif close > ma60 and abs(data["close_vs_ma20"] or 0) <= 3 and 45 <= (rsi or 0) <= 70 and -8 <= (ret20 or 0) <= 8:
            key, label = "高位震荡/滞涨", "高位震荡/滞涨"
            evidence.append(f"收盘距 MA20 {_pct(data['close_vs_ma20'])}，20 日收益 {_pct(ret20)}。")
            evidence.append(f"RSI14 {_fmt(rsi)}，方向尚未选择。")
        elif ma5 < ma10 < ma20 < ma60 and (slope or 0) < 0 and close < ma20:
            key, label = "下跌趋势", "下跌趋势"
            evidence.append(f"MA5<MA10<MA20<MA60，MA20 近 5 日 {_pct(slope)}。")
            evidence.append(f"收盘 {_price(close)} 在 MA20 下方 {_pct(data['close_vs_ma20'])}。")
        elif ((rsi or 100) <= 30 or (data["boll_lower"] and close < data["boll_lower"])) and (ret5 or 0) > 0 and (slope or 0) < 0:
            key, label = "超跌反弹", "超跌反弹"
            evidence.append(f"RSI14 {_fmt(rsi)} / 收盘接近 BOLL 下轨，5 日 {_pct(ret5)}。")
            evidence.append("MA20 仍在下行，反弹尚未升级为反转。")
        elif close > ma20 and (slope or 0) >= -0.5 and (data["ma60_slope"] or 0) < 0 and (ret20 or 0) > 0:
            key, label = "筑底/反转尝试", "筑底/反转尝试"
            evidence.append(f"收盘站上 MA20 {_pct(data['close_vs_ma20'])}，MA20 走平。")
            evidence.append(f"MA60 仍下行，20 日收益 {_pct(ret20)}，属于左侧反转尝试。")
        else:
            key, label = "震荡/方向不明", "震荡/方向不明"
            evidence.append(f"收盘距 MA20 {_pct(data['close_vs_ma20'])}，20 日收益 {_pct(ret20)}。")
            evidence.append("均线未形成一致排列，方向暂不明确。")

    return {
        "key": key,
        "label": label,
        "bias": STAGE_BIAS.get(key, 0),
        "rank": STAGE_RANK.get(key, 0),
        "confidence": _stage_confidence(data, key),
        "summary": evidence[0],
        "evidence": evidence[:4],
    }


def _fmt(value: Optional[float], digits: int = 2) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def _stage_confidence(data: dict[str, Any], stage: str) -> int:
    checks = [
        1 if (data["ma5"] or 0) > (data["ma10"] or 0) else -1,
        1 if (data["ma10"] or 0) > (data["ma20"] or 0) else -1,
        1 if (data["ma20"] or 0) > (data["ma60"] or 0) else -1,
        1 if (data["close"] or 0) > (data["ma20"] or 0) else -1,
        1 if (data["ma20_slope"] or 0) > 0 else -1,
        1 if (data["macd_hist"] or 0) > 0 else -1,
    ]
    agreement = abs(sum(checks)) / len(checks)
    confidence = 50 + 32 * agreement
    if stage in {"震荡/方向不明", "高位震荡/滞涨"}:
        confidence = min(confidence, 62)
    if (data["rsi14"] or 50) >= 75 or (data["rsi14"] or 50) <= 25:
        confidence -= 4
    return int(round(_clamp(confidence, 35, 85)))


def _key_levels(data: dict[str, Any], chips: dict[str, Any]) -> dict[str, Any]:
    close = data["close"]
    if close is None:
        return {"supports": [], "resistances": [], "nearest_support": None, "nearest_resistance": None}
    atr = data["atr"] or close * 0.02
    tolerance = max(atr * 0.3, close * 0.003)

    support_candidates = [
        ("MA20", data["ma20"]),
        ("MA60", data["ma60"]),
        ("BOLL 中轨", data["boll_mid"]),
        ("BOLL 下轨", data["boll_lower"]),
        ("50% 筹码成本", _num(chips.get("cost_50pct"))),
        ("20 日低点", data["low_20_prior"]),
        ("60 日低点", data["low_60"]),
        ("52 周低点", data["low_52w"]),
    ]
    resistance_candidates = [
        ("MA20", data["ma20"]),
        ("MA60", data["ma60"]),
        ("BOLL 上轨", data["boll_upper"]),
        ("85% 筹码成本", _num(chips.get("cost_85pct"))),
        ("20 日高点", data["high_20_prior"]),
        ("60 日高点", data["high_60"]),
        ("52 周高点", data["high_52w"]),
    ]

    def pack(candidates, side: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for label, value in candidates:
            value = _num(value)
            if value is None or value <= 0:
                continue
            if side == "support" and value >= close:
                continue
            if side == "resistance" and value <= close:
                continue
            rows.append(
                {
                    "price": round(value, 2),
                    "label": label,
                    "distance_pct": round((value / close - 1.0) * 100.0, 2),
                }
            )
        rows.sort(key=lambda item: abs(item["distance_pct"]))
        deduped: list[dict[str, Any]] = []
        for row in rows:
            if any(abs(row["price"] - kept["price"]) <= tolerance for kept in deduped):
                continue
            deduped.append(row)
        for row in deduped:
            row["strength"] = (
                "近端"
                if abs(row["distance_pct"]) <= max(1.5, (data["atr_pct"] or 0) * 0.8)
                else "远端"
            )
        return deduped[:3]

    supports = pack(support_candidates, "support")
    resistances = pack(resistance_candidates, "resistance")
    return {
        "supports": supports,
        "resistances": resistances,
        "nearest_support": supports[0] if supports else None,
        "nearest_resistance": resistances[0] if resistances else None,
        "atr": round(atr, 2),
        "atr_pct": round((atr / close) * 100.0, 2),
    }


def _direction_score(data: dict[str, Any], relative: dict[str, Any]) -> float:
    score = 0.0
    score += 1.0 if (data["close"] or 0) > (data["ma20"] or 0) else -1.0
    if (data["ma5"] or 0) > (data["ma10"] or 0) > (data["ma20"] or 0):
        score += 1.0
    elif (data["ma5"] or 0) < (data["ma10"] or 0) < (data["ma20"] or 0):
        score -= 1.0
    score += 1.0 if (data["ma20"] or 0) > (data["ma60"] or 0) else -1.0
    score += 1.0 if (data["ma20_slope"] or 0) > 0 else -1.0
    score += 1.0 if (data["macd_hist"] or 0) > 0 else -1.0
    rsi = data["rsi14"] or 50
    if 45 <= rsi <= 70:
        score += 0.5
    elif rsi >= 75:
        score -= 0.75
    elif rsi <= 30:
        score -= 0.5
    score += 0.5 if (data["ret20"] or 0) > 0 else -0.5
    score += 0.5 if (relative.get("excess_20d") or 0) > 0 else -0.5
    if (data["volume_ratio"] or 0) >= 1.2:
        score += 0.5 if (data["pct_chg"] or 0) > 0 else -0.5
    return _clamp(score, -6.0, 6.0)


def _probabilities(score: float, horizon: str) -> dict[str, int]:
    strength = math.tanh(score / 3.0)
    if horizon == "T+20":
        base, spread, flat = 0.40, 0.24, 0.20
    else:
        base, spread, flat = 0.35, 0.22, 0.30
    up = base + spread * strength
    down = base - spread * strength
    values = {
        "up": max(5, round(up * 100)),
        "flat": max(5, round(flat * 100)),
        "down": max(5, round(down * 100)),
    }
    diff = 100 - sum(values.values())
    key = max(values, key=values.get)
    values[key] += diff
    return values


def _scenario_block(
    data: dict[str, Any], levels: dict[str, Any], probabilities: dict[str, int], horizon: str
) -> dict[str, Any]:
    close = data["close"] or 0.0
    atr = levels.get("atr") or close * 0.02
    support = levels.get("nearest_support") or {}
    resistance = levels.get("nearest_resistance") or {}
    support_price = support.get("price")
    resistance_price = resistance.get("price")
    up_trigger = resistance_price if resistance_price else close + atr
    down_trigger = support_price if support_price else close - atr

    higher = [
        item["price"] for item in levels.get("resistances", [])
        if item["price"] > up_trigger
    ]
    lower = [
        item["price"] for item in levels.get("supports", [])
        if item["price"] < down_trigger
    ]
    threshold = THRESHOLDS[horizon]
    # The target must at least clear the horizon's own definition; otherwise
    # "上行 55%" would point at +1.1% for a T+5 up-move that needs +1.5%.
    up_target = max(
        [up_trigger + atr, close * (1.0 + threshold / 100.0)]
        + ([min(higher)] if higher else [])
    )
    down_target = min(
        [down_trigger - atr, close * (1.0 - threshold / 100.0)]
        + ([max(lower)] if lower else [])
    )

    definition = (
        f"{horizon} 收益 > +{threshold:.1f}% 为上行，"
        f"在 ±{threshold:.1f}% 内为震荡，< -{threshold:.1f}% 为下行。"
    )
    scenarios = {
        "up": {
            "label": "上行",
            "probability": probabilities["up"],
            "trigger": f"收盘站上 {_price(up_trigger)}",
            "target": _price(up_target),
            "invalidation": f"跌回 {_price(support_price)}" if support_price else "跌回区间下沿",
        },
        "flat": {
            "label": "震荡",
            "probability": probabilities["flat"],
            "trigger": (
                f"在 {_price(support_price)}–{_price(resistance_price)} 区间内"
                if support_price and resistance_price
                else "维持当前区间"
            ),
            "target": "区间内",
            "invalidation": "放量突破区间上沿或跌破下沿",
        },
        "down": {
            "label": "下行",
            "probability": probabilities["down"],
            "trigger": f"收盘跌破 {_price(down_trigger)}",
            "target": _price(down_target),
            "invalidation": f"重新站上 {_price(resistance_price)}" if resistance_price else "重新站上区间上沿",
        },
    }
    dominant = max(scenarios, key=lambda key: scenarios[key]["probability"])
    summary = (
        f"{horizon} 基准情景为{scenarios[dominant]['label']}"
        f"（{scenarios[dominant]['probability']}%），"
        f"上行 {probabilities['up']}% / 震荡 {probabilities['flat']}% / 下行 {probabilities['down']}%。"
    )
    return {
        "horizon": horizon,
        "definition": definition,
        "probabilities": probabilities,
        "scenarios": scenarios,
        "dominant": dominant,
        "summary": summary,
    }


def _signals(
    data: dict[str, Any],
    levels: dict[str, Any],
    relative: dict[str, Any],
    flow: dict[str, Any],
) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    resistance = levels.get("nearest_resistance")
    support = levels.get("nearest_support")
    if resistance:
        signals.append(
            {
                "kind": "price",
                "text": f"收盘站上 {_price(resistance['price'])}，且量比 > 1.2",
                "direction": "up",
            }
        )
    if support:
        signals.append(
            {
                "kind": "price",
                "text": f"收盘跌破 {_price(support['price'])}，且成交量放大",
                "direction": "down",
            }
        )
    hist = data.get("macd_hist")
    prev_hist = data.get("prev_macd_hist")
    if hist is not None:
        if prev_hist is not None and hist < prev_hist:
            text = (
                f"MACD 红柱收窄（{_fmt(prev_hist, 3)} → {_fmt(hist, 3)}）"
                if hist >= 0
                else f"MACD 绿柱扩大（{_fmt(prev_hist, 3)} → {_fmt(hist, 3)}）"
            )
            signals.append({"kind": "momentum", "text": text, "direction": "down"})
        else:
            text = (
                f"MACD 红柱维持/扩大（当前 {_fmt(hist, 3)}）"
                if hist >= 0
                else f"MACD 绿柱收窄/转正（当前 {_fmt(hist, 3)}）"
            )
            signals.append({"kind": "momentum", "text": text, "direction": "up"})
    if relative.get("excess_20d") is not None:
        direction = "up" if relative["excess_20d"] > 0 else "down"
        signals.append(
            {
                "kind": "relative",
                "text": f"20 日相对沪深300 超额 {_pct(relative['excess_20d'])}",
                "direction": direction,
            }
        )
    net = _num(flow.get("net_mf_amount_20d"))
    if net is not None:
        signals.append(
            {
                "kind": "flow",
                "text": f"20 日主力净流入 {net / 1e4:.2f} 亿元",
                "direction": "up" if net > 0 else "down",
            }
        )
    return signals[:4]


def _resample(bars: list[dict[str, Any]], period: str) -> list[dict[str, Any]]:
    buckets: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for bar in bars:
        try:
            day = date.fromisoformat(str(bar["trade_date"])[:10])
        except (KeyError, TypeError, ValueError):
            continue
        key = (day.isocalendar().year, day.isocalendar().week) if period == "week" else (day.year, day.month)
        buckets.setdefault(key, []).append(bar)
    output: list[dict[str, Any]] = []
    for key in sorted(buckets):
        group = buckets[key]
        closes = [_num(item.get("close")) for item in group]
        highs = [_num(item.get("high")) for item in group]
        lows = [_num(item.get("low")) for item in group]
        volumes = [_num(item.get("volume")) or 0.0 for item in group]
        output.append(
            {
                "trade_date": str(group[-1]["trade_date"])[:10],
                "open": _num(group[0].get("open")),
                "high": max((value for value in highs if value is not None), default=None),
                "low": min((value for value in lows if value is not None), default=None),
                "close": closes[-1] if closes else None,
                "volume": sum(volumes),
            }
        )
    return output


def _timeframe(bars: list[dict[str, Any]], label: str) -> dict[str, Any]:
    closes = [_num(item.get("close")) for item in bars if _num(item.get("close")) is not None]
    if len(closes) < 20:
        return {
            "label": label,
            "trend": "数据不足",
            "close": closes[-1] if closes else None,
            "ma20": None,
            "slope_pct": None,
        }
    ma20_series = sma([float(value) for value in closes], 20)
    ma20 = ma20_series[-1]
    slope = _series_change(ma20_series, 5)
    above = closes[-1] > (ma20 or closes[-1])
    trend = "上行" if above and (slope or 0) > 0 else "下行" if not above and (slope or 0) < 0 else "震荡"
    return {
        "label": label,
        "trend": trend,
        "close": closes[-1],
        "ma20": ma20,
        "slope_pct": slope,
    }


def _multi_timeframe(bars: list[dict[str, Any]]) -> dict[str, Any]:
    frames = [
        _timeframe(bars, "日线"),
        _timeframe(_resample(bars, "week"), "周线"),
        _timeframe(_resample(bars, "month"), "月线"),
    ]
    trends = [frame["trend"] for frame in frames]
    if "数据不足" in trends:
        resonance = "周期数据不足"
        score = 0
    elif all(trend == "上行" for trend in trends):
        resonance = "多头共振"
        score = 3
    elif all(trend == "下行" for trend in trends):
        resonance = "空头共振"
        score = -3
    else:
        resonance = "周期分歧"
        score = sum(1 if trend == "上行" else -1 if trend == "下行" else 0 for trend in trends)
    return {"frames": frames, "resonance": resonance, "score": score}


def _anomalies(data: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if (data["volume_ratio"] or 0) >= 2:
        items.append({"kind": "volume", "label": "放量", "detail": f"量比 {data['volume_ratio']:.2f}", "severity": "high"})
    if abs(data["pct_chg"] or 0) >= 9.8:
        items.append({"kind": "limit", "label": "涨跌停附近", "detail": f"当日 {_pct(data['pct_chg'])}", "severity": "high"})
    if abs(data["gap_pct"] or 0) >= 2:
        items.append({"kind": "gap", "label": "跳空", "detail": f"开盘缺口 {_pct(data['gap_pct'])}", "severity": "medium"})
    if (data["rsi14"] or 50) >= 70:
        items.append({"kind": "rsi", "label": "RSI 超买", "detail": f"RSI14 {_fmt(data['rsi14'])}", "severity": "medium"})
    elif (data["rsi14"] or 50) <= 30:
        items.append({"kind": "rsi", "label": "RSI 超卖", "detail": f"RSI14 {_fmt(data['rsi14'])}", "severity": "medium"})
    if data["boll_width"] is not None and data["boll_width"] <= 8:
        items.append({"kind": "boll", "label": "布林收口", "detail": f"带宽 {data['boll_width']:.1f}%", "severity": "info"})
    if data["high_52w"] and data["close"] and data["close"] >= data["high_52w"] * 0.98:
        items.append({"kind": "high", "label": "接近 52 周高点", "detail": _price(data["close"]), "severity": "medium"})
    if data["low_52w"] and data["close"] and data["close"] <= data["low_52w"] * 1.02:
        items.append({"kind": "low", "label": "接近 52 周低点", "detail": _price(data["close"]), "severity": "medium"})
    prev_hist = data.get("prev_macd_hist")
    hist = data.get("macd_hist")
    if prev_hist is not None and hist is not None and prev_hist * hist < 0:
        items.append(
            {
                "kind": "macd",
                "label": "MACD 金叉" if hist > 0 else "MACD 死叉",
                "detail": f"柱 {_fmt(prev_hist, 3)} → {_fmt(hist, 3)}",
                "severity": "medium",
            }
        )
    return items[:6]


def _relative_strength(ctx: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    stock20, stock60 = data["ret20"], data["ret60"]
    index_closes = [
        float(item["close"])
        for item in (ctx.get("index_bars") or [])
        if _num(item.get("close")) is not None
    ]
    index20 = _return_pct(index_closes, 20)
    index60 = _return_pct(index_closes, 60)
    excess20 = stock20 - index20 if stock20 is not None and index20 is not None else None
    excess60 = stock60 - index60 if stock60 is not None and index60 is not None else None
    industry20 = _num(ctx.get("industry_ret20"))
    industry_excess = stock20 - industry20 if stock20 is not None and industry20 is not None else None
    label = "数据不足"
    if excess20 is not None:
        label = "强于沪深300" if excess20 > 2 else "弱于沪深300" if excess20 < -2 else "与沪深300同步"
    return {
        "stock_ret20": stock20,
        "stock_ret60": stock60,
        "index_ret20": index20,
        "index_ret60": index60,
        "excess_20d": excess20,
        "excess_60d": excess60,
        "industry": ctx.get("industry"),
        "industry_ret20": industry20,
        "industry_excess_20d": industry_excess,
        "label": label,
    }


def _data_gaps(ctx: dict[str, Any], data: dict[str, Any], relative: dict[str, Any]) -> list[str]:
    gaps: list[str] = []
    if data["bars"] < 60:
        gaps.append("日线不足 60 根，MA60 与中期阶段不可用")
    if data["ma60"] is None:
        gaps.append("MA60 缺失")
    if not ctx.get("index_bars"):
        gaps.append("沪深300 指数数据缺失，无法计算相对强弱")
    if ctx.get("industry_ret20") is None:
        gaps.append("行业同侪数据缺失，无法计算行业相对强弱")
    if not ctx.get("flow"):
        gaps.append("资金流数据缺失")
    if not ctx.get("chips"):
        gaps.append("筹码成本数据缺失")
    if not ctx.get("basic"):
        gaps.append("估值/换手率数据缺失")
    return gaps


def _empty_scenario(horizon: str) -> dict[str, Any]:
    return {
        "horizon": horizon,
        "definition": "数据不足，无法给出情景概率。",
        "probabilities": {"up": 0, "flat": 0, "down": 0},
        "scenarios": {},
        "dominant": "flat",
        "summary": "数据不足，无法给出情景概率。",
    }


def build_diagnosis(ctx: dict[str, Any]) -> dict[str, Any]:
    bars = ctx.get("bars") or []
    data = _technical(bars)
    chips = ctx.get("chips") or {}
    flow = ctx.get("flow") or {}
    levels = _key_levels(data, chips)
    stage = _stage(data)
    relative = _relative_strength(ctx, data)
    gaps = _data_gaps(ctx, data, relative)
    timeframe = _multi_timeframe(bars)
    anomalies = _anomalies(data)

    if stage["key"] == "数据不足":
        return {
            "symbol": ctx.get("symbol"),
            "name": ctx.get("name"),
            "industry": ctx.get("industry"),
            "as_of": data["last_date"],
            "close": data["close"],
            "pct_chg": data["pct_chg"],
            "stage": stage,
            "one_liner": stage["summary"],
            "levels": levels,
            "scenarios": {"t5": _empty_scenario("T+5"), "t20": _empty_scenario("T+20")},
            "signals": [],
            "timeframes": timeframe["frames"],
            "resonance": timeframe["resonance"],
            "resonance_score": timeframe["score"],
            "anomalies": anomalies,
            "relative_strength": relative,
            "basic": ctx.get("basic") or {},
            "flow": {
                "net_mf_amount_1d": _num(flow.get("net_mf_amount_1d")),
                "net_mf_amount_20d": _num(flow.get("net_mf_amount_20d")),
                "margin_change_20d_pct": _num(flow.get("margin_change_20d_pct")),
            },
            "data_gaps": gaps,
            "engine_version": ENGINE_VERSION,
            "direction_score": 0.0,
        }

    score = _direction_score(data, relative)
    probabilities = {horizon: _probabilities(score, horizon) for horizon in HORIZONS}
    scenarios = {
        "t5": _scenario_block(data, levels, probabilities["T+5"], "T+5"),
        "t20": _scenario_block(data, levels, probabilities["T+20"], "T+20"),
    }
    signals = _signals(data, levels, relative, flow)

    support = levels.get("nearest_support")
    resistance = levels.get("nearest_resistance")
    one_liner = (
        f"{stage['label']}："
        + (
            f"{_price(support['price'])} 是近端支撑，"
            if support
            else ""
        )
        + (
            f"{_price(resistance['price'])} 是近端压力；"
            if resistance
            else ""
        )
        + scenarios["t5"]["summary"]
    )

    return {
        "symbol": ctx.get("symbol"),
        "name": ctx.get("name"),
        "industry": ctx.get("industry"),
        "as_of": data["last_date"],
        "close": data["close"],
        "pct_chg": data["pct_chg"],
        "stage": stage,
        "one_liner": one_liner,
        "levels": levels,
        "scenarios": scenarios,
        "signals": signals,
        "timeframes": timeframe["frames"],
        "resonance": timeframe["resonance"],
        "resonance_score": timeframe["score"],
        "anomalies": anomalies,
        "relative_strength": relative,
        "basic": ctx.get("basic") or {},
        "flow": {
            "net_mf_amount_1d": _num(flow.get("net_mf_amount_1d")),
            "net_mf_amount_20d": _num(flow.get("net_mf_amount_20d")),
            "margin_change_20d_pct": _num(flow.get("margin_change_20d_pct")),
        },
        "data_gaps": gaps,
        "engine_version": ENGINE_VERSION,
        "direction_score": round(score, 2),
    }
