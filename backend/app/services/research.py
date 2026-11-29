"""AI research notes powered by a DeepSeek-compatible chat API."""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.config import settings
from app.db import save_note
from app.services.fundamentals import get_fundamentals
from app.services.indicators import compute_all
from app.services.market import get_kline, get_quote
from app.services.symbols import normalize_code


class ResearchError(RuntimeError):
    pass


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "数据不足"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _pct(value: Any, digits: int = 2, *, signed: bool = False) -> str:
    if value is None:
        return "数据不足"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    sign = "+" if signed and number > 0 else ""
    return f"{sign}{number:.{digits}f}%"


def _first(*values: Any) -> Any:
    for value in values:
        if value is not None and value != "":
            return value
    return None


def _panel_fundamentals(symbol: str) -> dict[str, Any]:
    """Growth / cash-flow / yield fields that the network snapshot does not carry.

    The quick note deliberately uses the quote API for speed, but ``get_fundamentals``
    only maps a small subset of the income statement.  The local panel already has
    the rest, so enrich the prompt instead of asking the model to write
    "数据不足" for fields we actually own.
    """
    try:
        from app.data import store
        from app.services.symbols import exchange

        ts_code = f"{symbol}.{exchange(symbol)}"
        with store.session(read_only=True) as conn:
            data: dict[str, Any] = {}
            if store.table_exists(conn, "fina_indicator_vip"):
                row = conn.execute(
                    "SELECT end_date, roe, or_yoy, netprofit_yoy, grossprofit_margin, "
                    "netprofit_margin, debt_to_assets FROM fina_indicator_vip "
                    "WHERE ts_code = ? ORDER BY end_date DESC LIMIT 1",
                    [ts_code],
                ).fetchone()
                if row:
                    data.update(
                        {
                            "report_period": str(row[0])[:10] if row[0] else None,
                            "roe": row[1],
                            "revenue_yoy": row[2],
                            "profit_yoy": row[3],
                            "gross_margin": row[4],
                            "net_margin": row[5],
                            "debt_ratio": row[6],
                        }
                    )
            if store.table_exists(conn, "cashflow_vip"):
                row = conn.execute(
                    "SELECT n_cashflow_act FROM cashflow_vip WHERE ts_code = ? "
                    "AND report_type = '1' ORDER BY end_date DESC LIMIT 1",
                    [ts_code],
                ).fetchone()
                if row:
                    data["operating_cashflow"] = row[0]
            if store.table_exists(conn, "daily_basic"):
                row = conn.execute(
                    "SELECT dv_ttm, turnover_rate, pe_ttm, pb FROM daily_basic "
                    "WHERE symbol = ? ORDER BY trade_date DESC LIMIT 1",
                    [symbol],
                ).fetchone()
                if row:
                    data.update(
                        {
                            "dv_ttm": row[0],
                            "turnover_rate": row[1],
                            "pe_ttm": row[2],
                            "pb": row[3],
                        }
                    )
        return data
    except Exception:  # noqa: BLE001 - quick mode must still work without the panel
        return {}


def _build_data_block(
    quote: dict[str, Any],
    candles: list[dict[str, Any]],
    indicators: dict[str, Any],
    fundamentals: dict[str, Any],
    panel: dict[str, Any] | None = None,
) -> str:
    panel = panel or {}
    latest = indicators.get("latest") or {}
    recent = candles[-20:]
    # Show every bar.  Printing only the first and last five created a fake
    # "missing 11/7-11/22" data gap in the model's eyes.
    recent_text = (
        "；".join(
            f"{item['trade_date']} 收 {_fmt(item['close'])}"
            for item in recent
        )
        if recent
        else "数据不足"
    )

    report_date = _first(panel.get("report_period"), fundamentals.get("report_date"))
    roe = _first(panel.get("roe"), fundamentals.get("roe"))
    gross_margin = _first(panel.get("gross_margin"), fundamentals.get("gross_margin"))
    debt_ratio = _first(panel.get("debt_ratio"), fundamentals.get("debt_ratio"))
    pe = _first(panel.get("pe_ttm"), fundamentals.get("pe"))
    pb = _first(panel.get("pb"), fundamentals.get("pb"))
    turnover = _first(panel.get("turnover_rate"), quote.get("turnover_rate"))

    return f"""
【标的】
名称：{quote.get('name')}（{quote.get('symbol')}）
类型：{'ETF 基金' if quote.get('asset_type') == 'etf' else 'A 股'}
最新价：{_fmt(quote.get('price'))} 元
涨跌幅：{_pct(quote.get('pct_chg'), signed=True)}
今日开盘/最高/最低：{_fmt(quote.get('open'))} / {_fmt(quote.get('high'))} / {_fmt(quote.get('low'))}
成交量：{_fmt(quote.get('volume'))} 手
成交额：{_fmt(quote.get('amount'))} 元
行情日期：{quote.get('trade_date') or '数据不足'}

【技术指标】
MA5 / MA10 / MA20 / MA60：{_fmt(latest.get('ma5'))} / {_fmt(latest.get('ma10'))} / {_fmt(latest.get('ma20'))} / {_fmt(latest.get('ma60'))}
MACD DIF / DEA / 柱：{_fmt(latest.get('dif'), 4)} / {_fmt(latest.get('dea'), 4)} / {_fmt(latest.get('macd_hist'), 4)}
RSI14：{_fmt(latest.get('rsi14'))}
BOLL 上/中/下：{_fmt(latest.get('boll_upper'))} / {_fmt(latest.get('boll_mid'))} / {_fmt(latest.get('boll_lower'))}

【近期收盘（最近 {len(recent)} 个交易日）】
{recent_text}

【基本面快照】
报告期：{_fmt(report_date)}
营业收入：{_fmt(fundamentals.get('revenue'), 0)} 元
归母净利润：{_fmt(fundamentals.get('net_profit'), 0)} 元
ROE：{_pct(roe)}
毛利率：{_pct(gross_margin)}
净利率：{_pct(panel.get('net_margin'))}
资产负债率：{_pct(debt_ratio)}
EPS / BPS：{_fmt(fundamentals.get('eps'))} / {_fmt(fundamentals.get('bps'))}
PE / PB：{_fmt(pe)} / {_fmt(pb)}
总市值：{_fmt(fundamentals.get('total_mv'), 0)} 元
营收同比：{_pct(panel.get('revenue_yoy'), signed=True)}
净利同比：{_pct(panel.get('profit_yoy'), signed=True)}
经营现金流：{_fmt(panel.get('operating_cashflow'), 0)} 元
股息率(TTM)：{_pct(panel.get('dv_ttm'))}
换手率：{_pct(turnover)}
""".strip()


SYSTEM_PROMPT = """你是一名严谨、克制的 A 股研究助手。
你的任务是基于用户提供的数据写一份中文研究笔记。
必须遵守：
1. 只使用给定数据。数据缺失时明确写“数据不足”，禁止编造。
2. 可以给目标价、期望收益、止损止盈与买卖时点，但必须标注为“推算”并写明依据（估值锚、技术位、赔率）；不得写成保证或“必涨必跌”。
3. 区分“数据事实”和“你的推断”，推断要说明依据。
4. 结构固定为：数据概览 / 技术面观察 / 基本面观察 / 目标价与操作建议（推算） / 风险与不确定性 / 后续观察点。
5. 语言简洁，总长度 500-900 字。
"""


async def generate_research(symbol: str) -> dict[str, Any]:
    code = normalize_code(symbol)
    if not code:
        raise ResearchError("股票代码无效")
    if not settings.deepseek_api_key:
        raise ResearchError(
            "未配置 DeepSeek API Key。请在项目根目录 .env 中设置 "
            "PERSONALTRADING_DEEPSEEK_API_KEY。"
        )

    quote = await get_quote(code)
    candles = await get_kline(code, "day", 120)
    indicators = compute_all(candles)
    fundamentals = await get_fundamentals(code)
    panel = _panel_fundamentals(code)
    data_block = _build_data_block(quote, candles, indicators, fundamentals, panel)

    payload = {
        "model": settings.deepseek_model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"请基于以下数据写研究笔记：\n\n{data_block}",
            },
        ],
        "temperature": 0.3,
        "max_tokens": 3000,
    }
    url = settings.deepseek_base_url.rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.deepseek_api_key}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=120) as client:
            response = await client.post(url, headers=headers, json=payload)
            if response.status_code >= 400:
                detail = response.text[:300]
                raise ResearchError(f"模型接口返回 {response.status_code}: {detail}")
            body = response.json()
    except ResearchError:
        raise
    except Exception as exc:
        raise ResearchError(f"模型调用失败：{exc}") from exc

    choices = body.get("choices") or []
    message = (choices[0].get("message") if choices else {}) or {}
    content = (message.get("content") or "").strip()
    if not content:
        content = (message.get("reasoning_content") or "").strip()
    if not content:
        raise ResearchError("模型没有返回内容，请稍后重试或检查模型配置")

    note = save_note(code, settings.deepseek_model, content)
    return {
        "symbol": code,
        "name": quote.get("name"),
        "model": settings.deepseek_model,
        "note": note,
        "snapshot": {
            "quote": quote,
            "indicators": indicators.get("latest") or {},
            "fundamentals": fundamentals,
            "panel": panel,
        },
    }