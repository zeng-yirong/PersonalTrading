"""The first production factor set: 20 scale-free, daily-computable factors.

Each entry is a DSL formula. Direct panel fields are allowed here because these
are curated production factors; generated candidates must contain an operator
(``require_operator=True``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import numpy as np

from app.factor import dsl


@dataclass(frozen=True)
class ProductionFactor:
    name: str
    label: str
    category: str
    direction: int
    formula: str
    note: str


DEFINITIONS: tuple[ProductionFactor, ...] = (
    ProductionFactor("m_mom20", "20日动量", "动量", 1, "ret_20", "20 日累计涨幅"),
    ProductionFactor("m_rev5", "5日反转", "动量", 1, "neg(ret_5)", "短期反转：5 日跌幅越大越大"),
    ProductionFactor("m_lowvol20", "20日低波", "技术", 1, "neg(ts_std(ret_1, 20))", "20 日收益波动越低得分越高"),
    ProductionFactor("m_turn20", "20日换手", "流动性", -1, "ts_mean(turnover_rate, 20)", "20 日平均换手，过高拥挤"),
    ProductionFactor("m_amt20", "20日成交额", "流动性", 0, "avg_amount_20d", "20 日平均成交额"),
    ProductionFactor("m_gap20", "偏离20日线", "技术", 1, "gap_ma20", "收盘相对 MA20 偏离"),
    ProductionFactor("m_gap60", "偏离60日线", "技术", 1, "gap_ma60", "收盘相对 MA60 偏离"),
    ProductionFactor("m_dd52", "距52周高点", "技术", 1, "drawdown_52w", "回撤越小越接近新高"),
    ProductionFactor("m_rsi12", "RSI12", "技术", 0, "rsi12", "超买超卖，方向不预设"),
    ProductionFactor("m_macd", "MACD柱", "技术", 1, "macd_hist", "红柱代表多头动能"),
    ProductionFactor("m_boll", "布林带位置", "技术", 0, "boll_pos", "0 下轨 / 1 上轨"),
    ProductionFactor("m_pe", "市盈率TTM", "估值", -1, "pe_ttm", "低估值溢价"),
    ProductionFactor("m_pb", "市净率", "估值", -1, "pb", "低 PB 溢价"),
    ProductionFactor("m_dv", "股息率TTM", "估值", 1, "dv_ttm", "高股息"),
    ProductionFactor("m_size", "对数市值", "规模", -1, "log_mv", "小市值效应"),
    ProductionFactor("m_mf1", "当日主力净流入", "资金", 1, "mf_net_1d", "单日资金"),
    ProductionFactor("m_mf20", "20日主力净流入", "资金", 1, "mf_net_20d", "月度资金"),
    ProductionFactor("m_margin", "融资余额20日变化", "资金", 1, "margin_chg_20d", "杠杆资金加仓"),
    ProductionFactor("m_chip", "筹码获利比例", "资金", 1, "chip_winner", "获利盘占比"),
    ProductionFactor("m_pead", "公告后漂移", "基本面", 1, "fd_pead", "财报公告后相对沪深300 的超额"),
)


def _ast(factor: ProductionFactor) -> dict:
    try:
        return dsl.validate(dsl.parse(factor.formula), require_operator=False)
    except dsl.DslError as exc:  # pragma: no cover - import-time configuration error
        raise ValueError(f"生产因子 {factor.name} 的公式无效：{exc}") from exc


BY_NAME = {factor.name: factor for factor in DEFINITIONS}


def compute(panel: dsl.Panel, names: Iterable[str] | None = None) -> dict[str, np.ndarray]:
    wanted = set(names) if names else None
    output: dict[str, np.ndarray] = {}
    for factor in DEFINITIONS:
        if wanted is not None and factor.name not in wanted:
            continue
        output[factor.name] = dsl.evaluate(_ast(factor), panel)
    return output


def columns() -> list[str]:
    return [factor.name for factor in DEFINITIONS]
