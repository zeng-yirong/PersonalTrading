"""Load a ``bt_feat`` cross-section into a NumPy panel for the DSL.

The caller is responsible for materialising ``bt_feat`` first (``features.build``).
This module only pivots the requested dates into date × symbol matrices.
"""

from __future__ import annotations

from datetime import date
from typing import Iterable, Sequence

import numpy as np
import pandas as pd

from app.data import store
from app.factor import dsl

# Fields the DSL may use; only those present in ``bt_feat`` are loaded.
FIELDS: tuple[str, ...] = (
    "close", "open", "o_adj", "adj_factor", "volume", "amount",
    "pct_chg", "ret5", "ret20", "ret60",
    "gap_ma20", "gap_ma60", "drawdown_52w",
    "rsi12", "macd_hist", "boll_pos", "kdj_k", "kdj_d", "kdj_j", "cci",
    "a_vstd_20", "a_vstd_5", "a_qtl20_60", "a_corr_20", "a_corr_5",
    "a_mingap_60", "a_kbar_kup", "fd_pead",
    "pe_ttm", "pb", "ps_ttm", "dv_ttm", "total_mv", "circ_mv",
    "roe", "gross_margin", "net_margin", "debt_ratio",
    "revenue_yoy", "profit_yoy",
    "mf_net_1d", "mf_net_20d", "elg_net_1d",
    "margin_bal", "margin_chg_20d", "chip_winner",
    "limit_up_90d", "limit_up_5d", "lhb_90d", "north_90d", "hot_rank",
    "avg_amount_20d", "turnover_rate", "volume_ratio", "industry",
)


class PanelError(ValueError):
    """The panel could not be built."""


def _placeholders(values: Sequence[object]) -> str:
    return ", ".join("?" for _ in values)


def load_bt_feat(
    conn,
    dates: Iterable[date],
    fields: Sequence[str] = FIELDS,
) -> dsl.Panel:
    """Pivot ``bt_feat`` rows into a ``dsl.Panel``.

    Rows missing for a date/symbol stay NaN. The returned ``dates`` preserve the
    input order, and ``symbols`` are sorted so callers can align forward returns
    by index.
    """
    ordered = list(dict.fromkeys(dates))
    if not ordered:
        raise PanelError("没有可加载的交易日")
    available = set(store.table_columns(conn, "bt_feat"))
    if "trade_date" not in available or "symbol" not in available:
        raise PanelError("bt_feat 还没有构建，请先调用 features.build")
    use_fields = [name for name in fields if name in available and name not in {
        "trade_date", "symbol", "industry",
    }]
    if not use_fields:
        raise PanelError("bt_feat 里没有可用的因子字段")

    columns = ", ".join(f'"{name}"' for name in use_fields)
    sql = (
        f"SELECT trade_date, symbol, industry, {columns} "
        f"FROM bt_feat WHERE trade_date IN ({_placeholders(ordered)}) "
        "AND asset_type = 'stock' "
        "ORDER BY trade_date, symbol"
    )
    frame = conn.execute(sql, ordered).df()
    if frame.empty:
        raise PanelError("bt_feat 在指定日期没有数据")

    symbols = sorted(frame["symbol"].dropna().unique().tolist())
    index = pd.to_datetime(ordered)
    matrices: dict[str, np.ndarray] = {}
    for name in use_fields:
        pivot = frame.pivot_table(
            index="trade_date", columns="symbol", values=name, aggfunc="last"
        ).reindex(index=index, columns=symbols)
        matrices[name] = pivot.to_numpy(dtype=float)

    industry = (
        frame.drop_duplicates("symbol")
        .set_index("symbol")["industry"]
        .reindex(symbols)
        .fillna("NA")
        .astype(str)
        .to_numpy()
    )
    return dsl.Panel(
        dates=ordered,
        symbols=symbols,
        fields=matrices,
        industry=industry,
    )


def forward_returns(
    conn,
    dates: Sequence[date],
    symbols: Sequence[str],
    horizon: int,
    *,
    execution: str = "next_open",
) -> np.ndarray:
    """(T, N) forward returns aligned to ``dates`` and ``symbols``.

    The next-open convention matches ``evaluate._build_forward``: enter at the
    next market open, exit ``horizon`` market opens later. Missing bars are NaN,
    not silently skipped.
    """
    if execution != "next_open":
        raise PanelError("panel.forward_returns 目前只支持 next_open")
    ordered = list(dates)
    if not ordered:
        return np.empty((0, len(symbols)))
    sql = (
        "SELECT symbol, trade_date, open * COALESCE(adj_factor, 1) AS px "
        "FROM daily WHERE trade_date >= ? AND trade_date <= ?"
    )
    end = ordered[-1]
    from datetime import timedelta

    frame = conn.execute(
        sql, [ordered[0], end + timedelta(days=max(120, horizon * 3))]
    ).df()
    if frame.empty:
        return np.full((len(ordered), len(symbols)), np.nan)
    # Global market row number is needed to reject suspensions: a stock missing
    # the next open must be NaN, not rolled forward to a later bar.
    cal = conn.execute(
        "SELECT cal_date AS trade_date, row_number() OVER (ORDER BY cal_date) AS market_rn "
        "FROM calendar WHERE is_open ORDER BY cal_date"
    ).df()
    frame = frame.merge(cal, on="trade_date", how="left")
    frame = frame.dropna(subset=["market_rn"]).copy()
    frame["market_rn"] = frame["market_rn"].astype(int)
    frame = frame.sort_values(["symbol", "market_rn"])
    grouped = frame.groupby("symbol", sort=False)
    frame["entry"] = grouped["px"].shift(-1)
    frame["exit_px"] = grouped["px"].shift(-(1 + int(horizon)))
    frame["entry_rn"] = grouped["market_rn"].shift(-1)
    frame["exit_rn"] = grouped["market_rn"].shift(-(1 + int(horizon)))
    valid = (
        (frame["entry_rn"] == frame["market_rn"] + 1)
        & (frame["exit_rn"] == frame["market_rn"] + 1 + int(horizon))
        & frame["entry"].notna()
        & frame["exit_px"].notna()
    )
    frame = frame[valid]
    frame["fwd"] = frame["exit_px"] / frame["entry"] - 1.0

    pivot = frame.pivot_table(
        index="trade_date", columns="symbol", values="fwd", aggfunc="last"
    ).reindex(index=pd.to_datetime(ordered), columns=list(symbols))
    return pivot.to_numpy(dtype=float)
