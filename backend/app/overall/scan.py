"""Deterministic 18-row overall scan.

The model never ranks the market: this module produces the cross-section
(market, sentiment, six styles, the five largest industry flow shocks and the
five hottest concepts) from the local panel.  The gate and the multi-agent
report both consume this one snapshot.
"""

from __future__ import annotations

import math
import statistics
from datetime import date, timedelta
from typing import Any, Optional

from app.data import store
from app.market import sentiment as sentiment_series
from app.topic.context import (
    SW_L1,
    _breadth,
    _data_dates,
    _indices,
    _limits,
    _margin,
    _north,
    _turnover,
)

INDUSTRY_TOP_N = 5
MIN_INDUSTRY_STOCKS = 5
MIN_INDUSTRY_AMOUNT_YI = 50.0

# Tushare industry names → 申万一级。The panel has no SW member table, so the
# daily money-flow is aggregated by this explicit mapping instead of silently
# treating a Tushare sub-industry as a SW sector.
TUSHARE_TO_SW1: dict[str, str] = {
    "IT设备": "计算机", "专用机械": "机械设备", "中成药": "医药生物",
    "乳制品": "食品饮料", "互联网": "传媒", "仓储物流": "交通运输",
    "供气供热": "公用事业", "保险": "非银金融", "元器件": "电子",
    "全国地产": "房地产", "公共交通": "交通运输", "公路": "交通运输",
    "其他商业": "商贸零售", "其他建材": "建筑材料", "农业综合": "农林牧渔",
    "农用机械": "机械设备", "农药化肥": "基础化工", "出版业": "传媒",
    "化学制药": "医药生物", "化工原料": "基础化工", "化工机械": "机械设备",
    "化纤": "基础化工", "区域地产": "房地产", "医疗保健": "医药生物",
    "医药商业": "医药生物", "半导体": "电子", "商品城": "商贸零售",
    "商贸代理": "商贸零售", "啤酒": "食品饮料", "园区开发": "房地产",
    "塑料": "基础化工", "多元金融": "非银金融", "家居用品": "轻工制造",
    "家用电器": "家用电器", "小金属": "有色金属", "工程机械": "机械设备",
    "广告包装": "传媒", "影视音像": "传媒", "房产服务": "房地产",
    "批发业": "商贸零售", "摩托车": "汽车", "文教休闲": "轻工制造",
    "新型电力": "公用事业", "旅游景点": "社会服务", "旅游服务": "社会服务",
    "日用化工": "美容护理", "普钢": "钢铁", "服饰": "纺织服饰",
    "机场": "交通运输", "机床制造": "机械设备", "机械基件": "机械设备",
    "林业": "农林牧渔", "染料涂料": "基础化工", "橡胶": "基础化工",
    "水力发电": "公用事业", "水务": "公用事业", "水泥": "建筑材料",
    "水运": "交通运输", "汽车整车": "汽车", "汽车服务": "汽车",
    "汽车配件": "汽车", "渔业": "农林牧渔", "港口": "交通运输",
    "火力发电": "公用事业", "焦炭加工": "煤炭", "煤炭开采": "煤炭",
    "特种钢": "钢铁", "环境保护": "环保", "玻璃": "建筑材料",
    "生物制药": "医药生物", "电信运营": "通信", "电器仪表": "机械设备",
    "电器连锁": "商贸零售", "电气设备": "电力设备", "白酒": "食品饮料",
    "百货": "商贸零售", "石油加工": "石油石化", "石油开采": "石油石化",
    "石油贸易": "石油石化", "矿物制品": "建筑材料", "种植业": "农林牧渔",
    "空运": "交通运输", "红黄酒": "食品饮料", "纺织": "纺织服饰",
    "纺织机械": "机械设备", "综合类": "综合", "航空": "国防军工",
    "船舶": "国防军工", "建筑工程": "建筑装饰", "装修装饰": "建筑装饰", "证券": "非银金融",
    "超市连锁": "商贸零售", "路桥": "建筑装饰", "软件服务": "计算机",
    "软饮料": "食品饮料", "轻工机械": "机械设备", "运输设备": "机械设备",
    "通信设备": "通信", "造纸": "轻工制造", "酒店餐饮": "社会服务",
    "钢加工": "钢铁", "铁路": "交通运输", "铅锌": "有色金属",
    "铜": "有色金属", "铝": "有色金属", "银行": "银行",
    "陶瓷": "建筑材料", "食品": "食品饮料", "饲料": "农林牧渔",
    "黄金": "有色金属",
}
STYLE_MIN_AMOUNT_YI = 0.5
STYLE_MIN_STOCKS = 20
STYLE_MIN_BUCKET_STOCKS = 3


def _num(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def _z(values: list[Optional[float]]) -> list[float]:
    clean = [float(value) for value in values if value is not None]
    if not clean:
        return [0.0 for _ in values]
    mean = statistics.fmean(clean)
    std = statistics.pstdev(clean) if len(clean) > 1 else 0.0
    return [0.0 if value is None or std == 0 else (float(value) - mean) / std for value in values]


def _pct_rank(values: list[float], value: float) -> float:
    """Percentile rank in 0–100; stable and no scipy dependency."""
    if not values:
        return 50.0
    ordered = sorted(values)
    below = sum(1 for item in ordered if item < value)
    equal = sum(1 for item in ordered if item == value)
    return round((below + max(0, equal - 1) / 2) / max(1, len(ordered) - 1) * 100, 1)


def _cut(values: list[float], ratio: float) -> Optional[float]:
    clean = sorted(value for value in values if value is not None)
    if not clean:
        return None
    index = max(0, min(len(clean) - 1, int(round((len(clean) - 1) * ratio))))
    return clean[index]


def _rating(score: float) -> str:
    if score >= 70:
        return "超配"
    if score >= 50:
        return "标配"
    if score >= 35:
        return "低配"
    return "回避"


def _median(values: list[Optional[float]]) -> Optional[float]:
    clean = [float(value) for value in values if value is not None]
    return round(statistics.median(clean), 2) if clean else None


def build() -> dict[str, Any]:
    """Build the full 18-row scan from the latest local panel date."""
    with store.session(read_only=True) as conn:
        as_of = conn.execute("SELECT MAX(trade_date) FROM daily").fetchone()[0]
        if as_of is None:
            raise RuntimeError("面板为空，请先运行 scripts/sync_market.py")
        start = as_of - timedelta(days=220)
        trade_days = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT trade_date FROM daily WHERE trade_date <= ? "
                "ORDER BY trade_date DESC LIMIT 20",
                [as_of],
            ).fetchall()
        ]
        indices = _indices(conn, as_of)
        trend = _hs300_trend(conn, as_of)
        industries = _sw_industry_rows(conn, as_of)
        data_dates = _data_dates(conn, as_of)
        styles = _style_metrics(conn, as_of, trade_days, indices)
        margin = _margin(conn, as_of)
        margin["chg_5d_pct"] = _margin_5d(conn, as_of, margin)
        market = {
            "indices": indices,
            "trend": trend,
            "breadth": _breadth(conn, start, as_of),
            "turnover": _turnover(conn, as_of),
            "limits": _limits(conn, as_of),
            "margin": margin,
            "north": _north(conn, as_of),
        }
        sentiment = sentiment_series.series()

    industry_rows = industries
    style_rows = styles
    gaps = _gaps(market, data_dates, industry_rows, style_rows)
    with store.session(read_only=True) as conn:
        unmapped = _unmapped_industries(conn)
    if unmapped:
        gaps.append(
            "申万映射缺口：以下 Tushare 行业未映射到申万一级，未计入行业资金流 Top5："
            + "、".join(unmapped)
        )
    return {
        "as_of": as_of.isoformat(),
        "market": market,
        "sentiment": sentiment,
        "styles": style_rows,
        "industries": industry_rows,
        "data_dates": data_dates,
        "data_gaps": gaps,
    }


def _margin_5d(conn, as_of: date, margin: dict[str, Any]) -> Optional[float]:
    """Five complete trading days of margin balance, not the 20-day number."""
    if not margin:
        return None
    rows = conn.execute(
        """
        SELECT trade_date, COUNT(*) AS n, SUM(rzye) AS total
        FROM margin_detail
        WHERE trade_date BETWEEN ? AND ?
        GROUP BY 1 ORDER BY 1 DESC LIMIT 30
        """,
        [as_of - timedelta(days=60), as_of],
    ).fetchall()
    if len(rows) < 6:
        return None
    counts = sorted(int(row[1] or 0) for row in rows)
    median = counts[len(counts) // 2]
    complete = [row for row in rows if int(row[1] or 0) >= median * 0.95]
    if len(complete) < 6:
        return None
    latest = float(complete[0][2] or 0)
    base = float(complete[5][2] or 0)
    return round((latest / base - 1) * 100, 2) if base else None


def _hs300_trend(conn, as_of: date) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT trade_date, close FROM index_daily WHERE ts_code = '000300.SH' "
        "AND trade_date <= ? ORDER BY trade_date DESC LIMIT 60",
        [as_of],
    ).fetchall()
    if not rows:
        return {}
    closes = [float(row[1]) for row in rows if row[1] is not None]
    if not closes:
        return {}
    latest = closes[0]
    ma20 = statistics.fmean(closes[:20]) if len(closes) >= 20 else None
    ma60 = statistics.fmean(closes[:60]) if len(closes) >= 60 else None
    return {
        "date": rows[0][0].isoformat(),
        "close": round(latest, 2),
        "ma20": round(ma20, 2) if ma20 is not None else None,
        "ma60": round(ma60, 2) if ma60 is not None else None,
        "above_ma20": bool(ma20 is not None and latest > ma20),
        "above_ma60": bool(ma60 is not None and latest > ma60),
        "ret20": _ret(closes, 20),
        "ret5": _ret(closes, 5),
    }


def _ret(closes: list[float], back: int) -> Optional[float]:
    if len(closes) <= back:
        return None
    base = closes[back]
    return round((closes[0] / base - 1) * 100, 2) if base else None


def _industry_flow(conn, as_of: date, days: list[date]) -> dict[str, dict[str, Any]]:
    """Daily net main-force flow per industry, keyed by industry."""
    if not days:
        return {}
    placeholders = ", ".join("?" for _ in days)
    rows = conn.execute(
        f"""
        SELECT s.industry, m.trade_date, SUM(m.net_mf_amount)
        FROM moneyflow m JOIN symbols s ON s.ts_code = m.ts_code
        WHERE s.asset_type = 'stock' AND s.industry IS NOT NULL
          AND m.trade_date IN ({placeholders})
        GROUP BY 1, 2 ORDER BY 1, 2
        """,
        [*days],
    ).fetchall()
    series: dict[str, list[tuple[date, float]]] = {}
    for industry, day, value in rows:
        series.setdefault(str(industry), []).append((day, float(value or 0)))
    output: dict[str, dict[str, Any]] = {}
    for industry, values in series.items():
        values.sort(key=lambda item: item[0])
        recent = [value for _, value in values[-20:]]
        if len(recent) < 5:
            continue
        flow_5d = sum(recent[-5:])
        flow_20d = sum(recent)
        expected = flow_20d * 5 / 20
        std = statistics.pstdev(recent) if len(recent) > 1 else 0.0
        denom = std * math.sqrt(5)
        flow_z = (flow_5d - expected) / denom if denom else 0.0
        output[industry] = {
            "flow_5d_yi": round(flow_5d / 1e4, 2),
            "flow_20d_yi": round(flow_20d / 1e4, 2),
            "flow_z": round(flow_z, 2),
            "flow_shock": round(abs(flow_z), 2),
            "flow_vol_yi": round(std / 1e4, 2),
            "days": len(recent),
        }
    return output


def _industry_amount(conn, as_of: date, days: list[date]) -> dict[str, float]:
    if not days:
        return {}
    placeholders = ", ".join("?" for _ in days)
    rows = conn.execute(
        f"""
        SELECT s.industry, SUM(d.amount)
        FROM daily d JOIN symbols s USING (symbol)
        WHERE s.asset_type = 'stock' AND s.industry IS NOT NULL
          AND d.trade_date IN ({placeholders})
        GROUP BY 1
        """,
        [*days],
    ).fetchall()
    return {str(row[0]): float(row[1] or 0) / 1e8 for row in rows}


def _industry_rows(
    industries: list[dict[str, Any]],
    flow: dict[str, dict[str, Any]],
    amounts: dict[str, float],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in industries:
        industry = str(item.get("industry") or "")
        extra = flow.get(industry) or {}
        amount = amounts.get(industry)
        if item.get("stocks", 0) < MIN_INDUSTRY_STOCKS:
            continue
        if amount is None or amount < MIN_INDUSTRY_AMOUNT_YI:
            continue
        if not extra:
            continue
        rows.append(
            {
                "id": f"industry:{industry}",
                "kind": "industry",
                "name": industry,
                "stocks": int(item.get("stocks") or 0),
                "ret5": item.get("ret5"),
                "ret20": item.get("ret20"),
                "ret60": item.get("ret60"),
                "up_ratio": item.get("up_ratio"),
                "pe_median": item.get("pe_median"),
                "amount_20d_yi": round(float(amount), 2),
                **extra,
            }
        )
    rows.sort(key=lambda item: (-float(item.get("flow_shock") or 0), item["name"]))
    selected = rows[:INDUSTRY_TOP_N]
    _score_industries(selected)
    return selected


def _score_industries(rows: list[dict[str, Any]]) -> None:
    rets = [float(item["ret20"]) for item in rows if item.get("ret20") is not None]
    flows = [float(item["flow_z"]) for item in rows if item.get("flow_z") is not None]
    for item in rows:
        ret = float(item["ret20"]) if item.get("ret20") is not None else 0.0
        flow = float(item["flow_z"]) if item.get("flow_z") is not None else 0.0
        breadth = float(item["up_ratio"]) if item.get("up_ratio") is not None else 50.0
        score = 0.5 * _pct_rank(rets, ret) + 0.3 * _pct_rank(flows, flow) + 0.2 * breadth
        item["score"] = round(_clamp(score), 1)
        item["rating"] = _rating(item["score"])


def _unmapped_industries(conn) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT industry FROM symbols "
        "WHERE asset_type = 'stock' AND industry IS NOT NULL AND industry <> '' "
        "ORDER BY 1"
    ).fetchall()
    return [str(row[0]) for row in rows if str(row[0]) not in TUSHARE_TO_SW1]


def _sw_net_flow(conn, as_of: date) -> dict[str, dict[str, Any]]:
    """Daily stock net main-force flow, mapped from Tushare industry to SW L1."""
    row = conn.execute(
        "SELECT MAX(trade_date) FROM moneyflow WHERE trade_date <= ?", [as_of]
    ).fetchone()
    if not row or row[0] is None:
        return {}
    flow_date = row[0]
    rows = conn.execute(
        """
        SELECT s.industry, SUM(m.net_mf_amount)
        FROM moneyflow m
        JOIN symbols s ON s.symbol = split_part(m.ts_code, '.', 1)
        WHERE s.asset_type = 'stock' AND m.trade_date = ?
          AND s.industry IS NOT NULL
        GROUP BY 1
        """,
        [flow_date],
    ).fetchall()
    totals: dict[str, float] = {}
    for industry, value in rows:
        sw_name = TUSHARE_TO_SW1.get(str(industry))
        if not sw_name:
            continue
        totals[sw_name] = totals.get(sw_name, 0.0) + float(value or 0)
    return {
        name: {"net_yi": round(value / 1e4, 2), "date": flow_date.isoformat()}
        for name, value in totals.items()
    }


def _sw_industry_rows(conn, as_of: date) -> list[dict[str, Any]]:
    """Top 5 SW level-1 industries by absolute **same-day** net main-force flow.

    Stock-level ``moneyflow`` is mapped to SW L1 through ``TUSHARE_TO_SW1``;
    SW index data supplies returns, PE/PB and turnover.  Both large inflow and
    large outflow can enter the top 5; the sign is kept in ``net_flow_yi``.
    """
    codes = list(SW_L1)
    placeholders = ", ".join("?" for _ in codes)
    rows = conn.execute(
        f"""
        SELECT ts_code, trade_date, close, amount, pe, pb, pct_change
        FROM sw_daily
        WHERE ts_code IN ({placeholders}) AND trade_date <= ?
        ORDER BY ts_code, trade_date
        """,
        [*codes, as_of],
    ).fetchall()
    series: dict[str, list[dict[str, Any]]] = {}
    for code, day, close, amount, pe, pb, pct in rows:
        if close is None:
            continue
        series.setdefault(str(code), []).append(
            {
                "date": day,
                "close": float(close),
                "amount": float(amount or 0),
                "pe": _num(pe),
                "pb": _num(pb),
                "pct": _num(pct),
            }
        )
    output: list[dict[str, Any]] = []
    net_flow = _sw_net_flow(conn, as_of)
    for code, name in SW_L1.items():
        values = series.get(code) or []
        if len(values) < 60:
            continue
        net = net_flow.get(name)
        if net is None:
            continue
        closes = [item["close"] for item in values]
        amounts = [item["amount"] for item in values[-20:]]
        latest = values[-1]
        amount_20d = sum(amounts)
        closes_desc = list(reversed(closes))
        pcts = [item["pct"] for item in values[-20:] if item["pct"] is not None]
        net_yi = float(net["net_yi"])
        output.append(
            {
                "id": f"industry:{name}",
                "kind": "industry",
                "name": name,
                "code": code,
                "ret5": _ret(closes_desc, 5),
                "ret20": _ret(closes_desc, 20),
                "ret60": _ret(closes_desc, 60),
                "up_ratio": round(
                    sum(1 for value in pcts if value > 0) / len(pcts) * 100, 1
                )
                if pcts
                else None,
                "pe": latest.get("pe"),
                "pb": latest.get("pb"),
                "amount_20d_yi": round(amount_20d / 1e4, 2),
                "net_flow_yi": net_yi,
                "flow_date": net.get("date"),
                "flow_z": net_yi,
                "flow_shock": round(abs(net_yi), 2),
                "value_basis": "sw_l1_net_flow",
            }
        )
    output.sort(key=lambda item: (-float(item["flow_shock"] or 0), item["name"]))
    selected = output[:INDUSTRY_TOP_N]
    rets = [float(item["ret20"]) for item in selected if item.get("ret20") is not None]
    flows = [float(item["flow_z"]) for item in selected if item.get("flow_z") is not None]
    for item in selected:
        ret = float(item["ret20"]) if item.get("ret20") is not None else 0.0
        flow = float(item["flow_z"]) if item.get("flow_z") is not None else 0.0
        breadth = float(item["up_ratio"]) if item.get("up_ratio") is not None else 50.0
        score = 0.55 * _pct_rank(rets, ret) + 0.30 * _pct_rank(flows, flow) + 0.15 * breadth
        item["score"] = round(_clamp(score), 1)
        item["rating"] = _rating(item["score"])
    return selected


def _style_metrics(    conn, as_of: date, days: list[date], indices: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    start = as_of - timedelta(days=130)
    latest_basic = conn.execute(
        "SELECT MAX(trade_date) FROM daily_basic WHERE trade_date <= ?", [as_of]
    ).fetchone()[0]
    if latest_basic is None:
        return []
    rows = conn.execute(
        """
        WITH w AS (
            SELECT s.symbol, s.name, s.industry, d.trade_date,
                   d.close * COALESCE(d.adj_factor, 1) AS c_adj,
                   LAG(d.close * COALESCE(d.adj_factor, 1), 5) OVER w AS c5,
                   LAG(d.close * COALESCE(d.adj_factor, 1), 20) OVER w AS c20,
                   LAG(d.close * COALESCE(d.adj_factor, 1), 60) OVER w AS c60,
                   STDDEV_SAMP(d.close * COALESCE(d.adj_factor, 1)) OVER (
                       PARTITION BY s.symbol ORDER BY d.trade_date
                       ROWS BETWEEN 19 PRECEDING AND CURRENT ROW
                   ) AS vol20,
                   SUM(d.amount) OVER (
                       PARTITION BY s.symbol ORDER BY d.trade_date
                       ROWS BETWEEN 19 PRECEDING AND CURRENT ROW
                   ) AS amount20
            FROM daily d JOIN symbols s USING (symbol)
            WHERE s.asset_type = 'stock' AND d.trade_date BETWEEN ? AND ?
            WINDOW w AS (PARTITION BY s.symbol ORDER BY d.trade_date)
        ), latest AS (
            SELECT * FROM w WHERE trade_date = ?
        ), basic AS (
            SELECT symbol, total_mv, pe_ttm, pb, dv_ttm
            FROM daily_basic WHERE trade_date = ?
        )
        SELECT l.symbol, l.name, l.industry,
               l.c_adj / NULLIF(l.c5, 0) - 1 AS ret5,
               l.c_adj / NULLIF(l.c20, 0) - 1 AS ret20,
               l.c_adj / NULLIF(l.c60, 0) - 1 AS ret60,
               l.vol20, l.amount20,
               b.total_mv, b.pe_ttm, b.pb, b.dv_ttm
        FROM latest l LEFT JOIN basic b ON b.symbol = l.symbol
        WHERE l.c60 IS NOT NULL AND l.amount20 >= ?
          AND COALESCE(l.name, '') NOT LIKE '%ST%'
        """,
        [start, as_of, as_of, latest_basic, STYLE_MIN_AMOUNT_YI * 1e8],
    ).fetchall()
    stocks = [
        {
            "symbol": row[0],
            "name": row[1],
            "industry": row[2],
            "ret5": _num(row[3]) * 100 if row[3] is not None else None,
            "ret20": _num(row[4]) * 100 if row[4] is not None else None,
            "ret60": _num(row[5]) * 100 if row[5] is not None else None,
            "vol20": _num(row[6]),
            "amount20": _num(row[7]) or 0.0,
            "total_mv": _num(row[8]),
            "pe_ttm": _num(row[9]),
            "pb": _num(row[10]),
            "dv_ttm": _num(row[11]),
        }
        for row in rows
    ]
    if len(stocks) < STYLE_MIN_STOCKS:
        return []
    flow = _stock_flow(conn, days)
    for stock in stocks:
        stock["flow20"] = flow.get(stock["symbol"], 0.0)

    hs300 = next((item for item in indices if item.get("name") == "沪深300"), {})
    hs300_ret20 = _num(hs300.get("ret_20d")) or 0.0
    mv = [item["total_mv"] for item in stocks if item.get("total_mv") is not None]
    pe = [item["pe_ttm"] for item in stocks if item.get("pe_ttm") is not None and item["pe_ttm"] > 0]
    pb = [item["pb"] for item in stocks if item.get("pb") is not None and item["pb"] > 0]
    dv = [item["dv_ttm"] for item in stocks if item.get("dv_ttm") is not None]
    vol = [item["vol20"] for item in stocks if item.get("vol20") is not None]

    mv_cut_high = _cut(mv, 0.8)
    mv_cut_low = _cut(mv, 0.2)
    vol_cut = _cut(vol, 0.2)
    dv_cut = _cut(dv, 0.8)
    pe_z = _z([item["pe_ttm"] for item in stocks])
    pb_z = _z([item["pb"] for item in stocks])
    dv_z = _z([item["dv_ttm"] for item in stocks])
    ret60_z = _z([item["ret60"] for item in stocks])
    for index, stock in enumerate(stocks):
        price_ok = bool(
            stock.get("pe_ttm") and stock["pe_ttm"] > 0
            and stock.get("pb") and stock["pb"] > 0
        )
        stock["value_score"] = (
            -pe_z[index] - pb_z[index] + dv_z[index] if price_ok else None
        )
        stock["growth_score"] = ret60_z[index] + pe_z[index]
    value_cut = _cut([item["value_score"] for item in stocks if item.get("value_score") is not None], 0.8)
    growth_cut = _cut([item["growth_score"] for item in stocks], 0.8)

    buckets = [
        ("大盘", [item for item in stocks if mv_cut_high is not None and item.get("total_mv") is not None and item["total_mv"] >= mv_cut_high]),
        ("小盘", [item for item in stocks if mv_cut_low is not None and item.get("total_mv") is not None and item["total_mv"] <= mv_cut_low]),
        ("价值", [item for item in stocks if value_cut is not None and item.get("value_score") is not None and item["value_score"] >= value_cut]),
        ("成长代理", [item for item in stocks if growth_cut is not None and item["growth_score"] >= growth_cut]),
        ("红利", [item for item in stocks if dv_cut is not None and item.get("dv_ttm") is not None and item["dv_ttm"] >= dv_cut]),
        ("低波", [item for item in stocks if vol_cut is not None and item.get("vol20") is not None and item["vol20"] <= vol_cut]),
    ]
    output = []
    for name, members in buckets:
        stats = _bucket_stats(name, members, hs300_ret20)
        if stats:
            output.append(stats)
    _score_styles(output)
    return output


def _stock_flow(conn, days: list[date]) -> dict[str, float]:
    if not days:
        return {}
    placeholders = ", ".join("?" for _ in days)
    rows = conn.execute(
        f"""
        SELECT s.symbol, SUM(m.net_mf_amount)
        FROM moneyflow m JOIN symbols s ON s.ts_code = m.ts_code
        WHERE s.asset_type = 'stock' AND m.trade_date IN ({placeholders})
        GROUP BY 1
        """,
        [*days],
    ).fetchall()
    return {str(row[0]): float(row[1] or 0) / 1e4 for row in rows}


def _bucket_stats(
    name: str, members: list[dict[str, Any]], hs300_ret20: float
) -> Optional[dict[str, Any]]:
    if len(members) < STYLE_MIN_BUCKET_STOCKS:
        return None
    ret5 = statistics.fmean(item["ret5"] for item in members)
    ret20 = statistics.fmean(item["ret20"] for item in members)
    ret60 = statistics.fmean(item["ret60"] for item in members)
    return {
        "id": f"style:{name}",
        "kind": "style",
        "name": name,
        "stocks": len(members),
        "ret5": round(ret5, 2),
        "ret20": round(ret20, 2),
        "ret60": round(ret60, 2),
        "excess20": round(ret20 - hs300_ret20, 2),
        "up_ratio": round(
            sum(1 for item in members if (item.get("ret20") or 0) > 0) / len(members) * 100, 1
        ),
        "flow_20d_yi": round(sum(item.get("flow20") or 0 for item in members), 2),
        "pe_median": _median([item.get("pe_ttm") for item in members]),
        "dv_median": _median([item.get("dv_ttm") for item in members]),
        "vol20": round(statistics.fmean(item["vol20"] for item in members), 4),
    }


def _score_styles(rows: list[dict[str, Any]]) -> None:
    rets = [float(item["ret20"]) for item in rows]
    excess = [float(item["excess20"]) for item in rows]
    for item in rows:
        score = (
            0.45 * _pct_rank(rets, float(item["ret20"]))
            + 0.35 * _pct_rank(excess, float(item["excess20"]))
            + 0.20 * float(item["up_ratio"])
        )
        item["score"] = round(_clamp(score), 1)
        item["rating"] = _rating(item["score"])


def _gaps(
    market: dict[str, Any],
    dates: dict[str, Any],
    industries: list[dict[str, Any]],
    styles: list[dict[str, Any]],
) -> list[str]:
    gaps: list[str] = []
    if not market.get("north"):
        gaps.append("北向资金：hsgt_top10 净额为空，不给出全市场北向结论")
    if not market.get("margin"):
        gaps.append("两融：margin_detail 为空，闸门风险项降级")
    if len(industries) < INDUSTRY_TOP_N:
        gaps.append(f"行业：满足股票数/成交额门槛的只有 {len(industries)} 个，不足 5 个")
    if len(styles) < 6:
        gaps.append(f"风格：可用风格只有 {len(styles)} 类，缺财报/估值数据的分桶未补位")
    if not market.get("trend"):
        gaps.append("沪深300 均线：index_daily 数据不足，闸门 fail-closed")
    if dates.get("margin_detail") and dates.get("daily") and dates["margin_detail"] < dates["daily"]:
        gaps.append(f"两融日期 {dates['margin_detail']} 落后于个股面板 {dates['daily']}，按旧数据标注")
    if dates.get("moneyflow") and dates.get("daily") and dates["moneyflow"] < dates["daily"]:
        gaps.append(
            f"行业资金流：moneyflow 最新只到 {dates['moneyflow']}，"
            f"比个股面板 {dates['daily']} 落后，行业 Top5 用的是最近可用资金流"
        )
    return gaps
