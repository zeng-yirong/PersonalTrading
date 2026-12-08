"""止损 / 止盈 / 移动止损 / 时间出场——回测与模拟盘共用的同一份规则。

**只有一种判定口径：收盘判定，次日按成交模式成交。**

理由不是保守，是这三条约束绕不过去：

* **T+1**：当天买入的股票当天不能卖。任何"买入当日触价止损"的回测都是假单。
* **日线不知道先后**：给定 open/high/low/close，无法判断最低点是在最高点之前还是之后。
  用"触价即按止损价成交"会系统性地高估收益——尤其是先冲高再砸盘的票。
* **跳空**：真要按触价成交，开盘直接低开 5% 时你拿到的是开盘价，不是止损价。

收盘价判断、次日开盘/收盘卖出，是账户真正做得到的顺序，也是
:mod:`app.paper.books` 一直在用的口径。两边调用同一个 ``Rule``，回测才是模拟盘的
真实预演。

0 表示关闭。默认全关，不改变任何既有回测结果。
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Optional

# 批量成绩（策略库、稳定性、预设）从这一版起按周期套退出规则；写进成绩里做版本标记，
# 旧的无退出成绩因此可以被识别、不被混在一起比较。
VERSION = "exits-2026-12-05"

FIELDS = ("stop_loss_pct", "take_profit_pct", "trailing_stop_pct", "max_holding_days")
BOUNDS = {
    "stop_loss_pct": (0.0, 50.0),
    "take_profit_pct": (0.0, 200.0),
    "trailing_stop_pct": (0.0, 50.0),
    "max_holding_days": (0, 250),
}
LABELS = {
    "stop_loss_pct": "止损",
    "take_profit_pct": "止盈",
    "trailing_stop_pct": "移动止损",
    "max_holding_days": "最长持有",
}


class ExitError(ValueError):
    """非法退出参数；调用方转成自己的错误类型（回测是 BacktestError）。"""


@dataclass(frozen=True)
class Hit:
    """一次出场判定：``code`` 供统计，``label`` 供人读。"""

    code: str          # stop / take / trail / time
    label: str         # 「止损 -8.2%」
    pnl_pct: float


@dataclass(frozen=True)
class Rule:
    stop_loss_pct: float = 0.0
    take_profit_pct: float = 0.0
    trailing_stop_pct: float = 0.0
    max_holding_days: int = 0

    @property
    def active(self) -> bool:
        return any(getattr(self, name) for name in FIELDS)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def check(
        self,
        *,
        entry: float,
        price: float,
        peak: Optional[float] = None,
        held_days: int = 0,
    ) -> Optional[Hit]:
        """判定一只持仓今天收盘是否该出。

        ``entry``/``price`` 是同口径（都按入场时的复权基准折算）；``peak`` 是建仓以来
        最高的同口径价，用于移动止损；``held_days`` 含建仓日为 1。
        """
        if entry <= 0 or price <= 0:
            return None
        pnl = (price / entry - 1) * 100
        if self.stop_loss_pct and pnl <= -self.stop_loss_pct:
            return Hit("stop", f"止损 {pnl:+.1f}%", pnl)
        if self.take_profit_pct and pnl >= self.take_profit_pct:
            return Hit("take", f"止盈 {pnl:+.1f}%", pnl)
        if self.trailing_stop_pct and peak and peak > 0:
            drawdown = (price / peak - 1) * 100
            if drawdown <= -self.trailing_stop_pct:
                return Hit("trail", f"移动止损 {drawdown:+.1f}%", pnl)
        if self.max_holding_days and held_days >= self.max_holding_days:
            return Hit("time", f"持有 {held_days} 日到期", pnl)
        return None


EMPTY = Rule()

# P6-17 两窗口历史配对复核通过，仅登记中线预设，不改变回测缺省行为。
# 证据与限制：reports/exits-p6-17-2026-12-08/report.md。
PREREGISTERED_MID_STOP_LOSS_PCT = 10.0

# 按周期预设：短线不设退出；中线只设止损；长线用移动止损代替止盈。
PRESETS = {
    "none": {},
    "short": {},
    "mid": {"stop_loss_pct": PREREGISTERED_MID_STOP_LOSS_PCT},
    "long": {"trailing_stop_pct": 15.0},
}
PRESET_LABELS = {
    "none": "全关",
    "short": "短线：不设退出",
    "mid": "中线：止损 10%",
    "long": "长线：移动止损 15%",
}
PRESET_EVIDENCE = {
    "none": "无退出，作为所有对照的基线",
    "short": "3 日调仓本身就是退出；相位中位 Δ +0.00~+0.42pp，58% 改善≈随机",
    "mid": "P6-17：15 策略 × 两窗口 × 5 相位；配对年化中位 +0.49/+0.44pp，"
           "回撤收窄 0.91/1.04pp，年化换手相对变化 +0.61%/-0.18%；历史复核通过，非独立验证",
    "long": "收益效应约 0（相位中位 -0.01pp），只用来降回撤；止盈在长线是 -2.7~-3.4pp",
}


PRESET_CONFIDENCE = {"none": "baseline", "short": "high", "mid": "medium", "long": "medium"}


def presets() -> list[dict[str, Any]]:
    """给回测表单用的周期预设；``evidence`` 说明依据和置信度。"""
    return [
        {"key": key, "label": PRESET_LABELS[key], "rule": parse(PRESETS[key]).to_dict(),
         "evidence": PRESET_EVIDENCE[key], "confidence": PRESET_CONFIDENCE[key]}
        for key in ("none", "short", "mid", "long")
    ]


def recommended(horizon: Optional[str]) -> Rule:
    """按周期取推荐值；未知周期一律全关。"""
    key = (horizon or "").strip().lower()
    if key not in PRESETS or key == "none":
        return EMPTY
    return parse(PRESETS[key])


def _number(raw: Any, name: str) -> float:
    if raw in (None, ""):
        return 0.0
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ExitError(f"{LABELS[name]} 必须是数字：{raw}")
    try:
        return float(raw)
    except (TypeError, ValueError) as exc:
        raise ExitError(f"{LABELS[name]} 必须是数字：{raw}") from exc


def parse(payload: Any) -> Rule:
    """从请求或档案解析退出规则；0/空 = 不启用，未知键报错而不是静默忽略。"""
    if payload in (None, "", {}):
        return EMPTY
    if isinstance(payload, Rule):
        return payload
    if not isinstance(payload, dict):
        raise ExitError("exits 必须是一个对象")
    unknown = sorted(set(payload) - set(FIELDS))
    if unknown:
        raise ExitError(f"不认识的退出参数：{'、'.join(unknown)}（可用：{'、'.join(FIELDS)}）")
    values: dict[str, Any] = {}
    for name in FIELDS:
        number = _number(payload.get(name), name)
        low, high = BOUNDS[name]
        if not low <= number <= high:
            raise ExitError(f"{LABELS[name]}必须在 {low:g}–{high:g} 之间：{number:g}")
        if name == "max_holding_days":
            if number != int(number):
                raise ExitError(f"{LABELS[name]}必须是整数天：{number:g}")
            values[name] = int(number)
        else:
            values[name] = float(number)
    return Rule(**values)


def from_profile(profile: Optional[dict[str, Any]]) -> Rule:
    """模拟盘的档案用的就是这几个键；取不到或为 0 就是关闭。"""
    if not profile:
        return EMPTY
    return parse({name: profile.get(name, 0) for name in FIELDS})
