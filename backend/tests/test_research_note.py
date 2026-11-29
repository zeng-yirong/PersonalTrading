"""Quick-mode research note data block: growth fields and full recent bars."""

from __future__ import annotations

from app.services import research


def test_quick_note_data_block_has_growth_and_all_recent_bars():
    quote = {
        "name": "贵州茅台",
        "symbol": "600519",
        "asset_type": "stock",
        "price": 1472.36,
        "pct_chg": 0.23,
        "open": 1452.99,
        "high": 1481.41,
        "low": 1452.99,
        "volume": 39808.0,
        "amount": 5849112431.0,
        "trade_date": "2026-11-27",
        "turnover_rate": 0.54,
    }
    candles = [
        {"trade_date": f"2026-11-{day:02d}", "close": 1400.0 + day}
        for day in range(1, 21)
    ]
    indicators = {
        "latest": {
            "ma5": 1463.04,
            "ma10": 1461.54,
            "ma20": 1450.89,
            "ma60": 1346.58,
            "dif": 30.643,
            "dea": 32.926,
            "macd_hist": -4.566,
            "rsi14": 61.13,
            "boll_upper": 1492.01,
            "boll_mid": 1450.89,
            "boll_lower": 1409.77,
        }
    }
    fundamentals = {
        "report_date": "2026-09-30",
        "revenue": 133283652508.95,
        "net_profit": 64467425981.95,
        "roe": 24.47,
        "gross_margin": 89.58,
        "debt_ratio": 11.90,
        "eps": 51.53,
        "bps": 216.95,
        "pe": 21.41,
        "pb": 6.79,
        "total_mv": 1840570146048.36,
    }
    panel = {
        "report_period": "2026-09-30",
        "revenue_yoy": 1.9595,
        "profit_yoy": -0.2465,
        "net_margin": 50.94,
        "operating_cashflow": 840.59e8,
        "dv_ttm": 3.50,
        "turnover_rate": 0.54,
        "pe_ttm": 22.40,
        "pb": 6.79,
    }

    text = research._build_data_block(quote, candles, indicators, fundamentals, panel)

    assert "营收同比：+1.96%" in text
    assert "净利同比：-0.25%" in text
    assert "经营现金流：" in text
    assert "股息率(TTM)：3.50%" in text
    assert "换手率：0.54%" in text
    # The old block printed only the first and last five bars, which made the
    # model report a fake gap.  Every bar must be present now.
    assert "2026-11-01 收" in text
    assert "2026-11-10 收" in text
    assert "2026-11-20 收" in text
    assert "最近 20 个交易日" in text
