"""Load the small, read-only slice the quick diagnosis needs from the panel."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Optional

from app.data import store
from app.services.symbols import normalize_code


class QuickError(RuntimeError):
    """The symbol or panel cannot support a diagnosis."""


def _date_text(value: Any) -> Optional[str]:
    return str(value)[:10] if value is not None else None


def _rows(conn, sql: str, params: list[Any]) -> list[tuple]:
    try:
        return conn.execute(sql, params).fetchall()
    except Exception:  # noqa: BLE001 - optional datasets may be absent
        return []


def _one(conn, sql: str, params: list[Any]) -> Optional[tuple]:
    rows = _rows(conn, sql, params)
    return rows[0] if rows else None


def load(symbol: str, *, bars: int = 500) -> dict[str, Any]:
    code = normalize_code(symbol)
    if not code:
        raise QuickError("股票代码无效")
    if not store.is_ready():
        raise QuickError("本地市场面板尚未建立，请先运行 scripts/sync_market.py")

    with store.session(read_only=True) as conn:
        profile = _one(
            conn,
            "SELECT symbol, ts_code, name, industry, asset_type FROM symbols WHERE symbol = ?",
            [code],
        )
        if not profile:
            raise QuickError(f"面板里没有 {code} 的标的信息")
        rows = _rows(
            conn,
            "SELECT trade_date, open, high, low, close, pre_close, volume, amount "
            "FROM daily WHERE symbol = ? ORDER BY trade_date DESC LIMIT ?",
            [code, max(bars, 60)],
        )
        if not rows:
            raise QuickError(f"面板里没有 {code} 的日线数据")
        rows.reverse()
        daily = [
            {
                "trade_date": _date_text(row[0]),
                "open": row[1],
                "high": row[2],
                "low": row[3],
                "close": row[4],
                "pre_close": row[5],
                "volume": row[6],
                "amount": row[7],
            }
            for row in rows
        ]
        end = daily[-1]["trade_date"]

        basic_row = _one(
            conn,
            "SELECT pe_ttm, pb, dv_ttm, turnover_rate, volume_ratio, total_mv "
            "FROM daily_basic WHERE symbol = ? ORDER BY trade_date DESC LIMIT 1",
            [code],
        )
        basic = (
            {
                "pe_ttm": basic_row[0],
                "pb": basic_row[1],
                "dv_ttm": basic_row[2],
                "turnover_rate": basic_row[3],
                "volume_ratio": basic_row[4],
                "total_mv": basic_row[5],
            }
            if basic_row
            else {}
        )

        index_rows = _rows(
            conn,
            "SELECT trade_date, close FROM index_daily WHERE ts_code = '000300.SH' "
            "ORDER BY trade_date DESC LIMIT ?",
            [max(bars, 60)],
        )
        index_rows.reverse()
        index_bars = [
            {"trade_date": _date_text(row[0]), "close": row[1]} for row in index_rows
        ]

        flow: dict[str, Any] = {}
        if store.table_exists(conn, "moneyflow"):
            flow_rows = _rows(
                conn,
                "SELECT trade_date, net_mf_amount, buy_elg_amount, sell_elg_amount "
                "FROM moneyflow WHERE ts_code = ? ORDER BY trade_date DESC LIMIT 20",
                [profile[1]],
            )
            if flow_rows:
                flow["as_of"] = _date_text(flow_rows[0][0])
                flow["net_mf_amount_1d"] = flow_rows[0][1]
                flow["net_mf_amount_20d"] = sum(
                    row[1] for row in flow_rows if row[1] is not None
                )
                flow["elg_net"] = (
                    (flow_rows[0][2] or 0) - (flow_rows[0][3] or 0)
                    if flow_rows[0][2] is not None and flow_rows[0][3] is not None
                    else None
                )

        if store.table_exists(conn, "margin_detail"):
            margin_rows = _rows(
                conn,
                "SELECT trade_date, rzye FROM margin_detail WHERE ts_code = ? "
                "ORDER BY trade_date DESC LIMIT 21",
                [profile[1]],
            )
            if len(margin_rows) >= 2 and margin_rows[-1][1]:
                flow["margin_change_20d_pct"] = (
                    margin_rows[0][1] / margin_rows[-1][1] - 1.0
                ) * 100.0

        chips: dict[str, Any] = {}
        if store.table_exists(conn, "cyq_perf"):
            chip_row = _one(
                conn,
                "SELECT trade_date, cost_50pct, cost_85pct, winner_rate FROM cyq_perf "
                "WHERE ts_code = ? ORDER BY trade_date DESC LIMIT 1",
                [profile[1]],
            )
            if chip_row:
                chips = {
                    "as_of": _date_text(chip_row[0]),
                    "cost_50pct": chip_row[1],
                    "cost_85pct": chip_row[2],
                    "winner_rate": chip_row[3],
                }

        industry_ret20 = None
        if profile[3]:
            end_date = date.fromisoformat(end)
            start = end_date - timedelta(days=45)
            industry_row = _one(
                conn,
                """
                WITH w AS (
                    SELECT s.symbol, d.trade_date,
                           d.close * COALESCE(d.adj_factor, 1) AS c,
                           LAG(d.close * COALESCE(d.adj_factor, 1), 20)
                               OVER (PARTITION BY s.symbol ORDER BY d.trade_date) AS c20
                    FROM daily d JOIN symbols s USING(symbol)
                    WHERE s.asset_type = 'stock' AND s.industry = ?
                      AND d.trade_date BETWEEN ? AND ?
                )
                SELECT AVG(c / NULLIF(c20, 0) - 1) * 100
                FROM w WHERE trade_date = ? AND c20 IS NOT NULL
                """,
                [profile[3], start, end_date, end_date],
            )
            if industry_row:
                industry_ret20 = industry_row[0]

    return {
        "symbol": profile[0],
        "ts_code": profile[1],
        "name": profile[2],
        "industry": profile[3],
        "asset_type": profile[4],
        "as_of": end,
        "bars": daily,
        "basic": basic,
        "flow": flow,
        "chips": chips,
        "index_bars": index_bars,
        "industry_ret20": industry_ret20,
    }
