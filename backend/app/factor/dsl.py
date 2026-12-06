"""A small, constrained factor DSL.

Factors are expression trees, not SQL strings. The same tree can be rendered for
humans, hashed for deduplication, validated against a whitelist, and evaluated
with NumPy for mining. Keeping the grammar closed is what makes automatic
generation safe.

AST shape::

    {"var": "ret_20"}
    {"const": 0.5}
    {"op": "ts_mean", "args": [{"var": "ret_1"}, 20]}

Text form uses ordinary function calls and arithmetic::

    cs_rank(ts_mean(ret_1, 20) / (ts_std(ret_1, 20) + 0.001))
"""

from __future__ import annotations

import ast as pyast
import hashlib
import json
import math
import warnings
from dataclasses import dataclass
from typing import Any, Iterable, Optional

import numpy as np
import pandas as pd

MAX_DEPTH = 5
MAX_NODES = 20
MAX_LOOKBACK = 250
MAX_CONSTANT = 1000.0


class DslError(ValueError):
    """Invalid factor expression."""


# Variables exposed by ``Panel``. Keeping this list closed is deliberate: a
# generated formula cannot reference an arbitrary column or a table.
VARIABLES: tuple[str, ...] = (
    "open", "high", "low", "close", "volume", "amount", "vwap",
    "pct_chg", "ret_1", "ret_5", "ret_20", "ret_60",
    "ret5", "ret20", "ret60",
    "turnover_rate", "volume_ratio",
    "total_mv", "circ_mv", "log_mv",
    "pe_ttm", "pb", "ps_ttm", "dv_ttm",
    "roe", "gross_margin", "net_margin", "debt_ratio",
    "revenue_yoy", "profit_yoy",
    "gap_ma20", "gap_ma60", "drawdown_52w",
    "rsi12", "macd_hist", "boll_pos", "kdj_k", "kdj_d", "kdj_j", "cci",
    "a_vstd_20", "a_vstd_5", "a_qtl20_60", "a_corr_20", "a_corr_5",
    "a_mingap_60", "a_kbar_kup", "fd_pead",
    "mf_net_1d", "mf_net_20d", "elg_net_1d",
    "margin_bal", "margin_chg_20d", "chip_winner",
    "limit_up_90d", "limit_up_5d", "lhb_90d", "north_90d", "hot_rank",
    "avg_amount_20d", "industry",
)

# op -> (arity, window_positions)
# A window position is an integer constant, not an expression.
OPS: dict[str, tuple[int, tuple[int, ...]]] = {
    "add": (2, ()),
    "sub": (2, ()),
    "mul": (2, ()),
    "div_safe": (2, ()),
    "neg": (1, ()),
    "abs": (1, ()),
    "log": (1, ()),
    "sqrt": (1, ()),
    "sign": (1, ()),
    "power": (2, ()),
    "maximum": (2, ()),
    "minimum": (2, ()),
    "delay": (2, (1,)),
    "delta": (2, (1,)),
    "ts_mean": (2, (1,)),
    "ts_std": (2, (1,)),
    "ts_min": (2, (1,)),
    "ts_max": (2, (1,)),
    "ts_sum": (2, (1,)),
    "ts_rank": (2, (1,)),
    "ts_corr": (3, (2,)),
    "ts_cov": (3, (2,)),
    "decay_linear": (2, (1,)),
    "cs_rank": (1, ()),
    "cs_zscore": (1, ()),
    "cs_demean": (1, ()),
    "cs_winsor": (1, ()),
    "cs_scale": (1, ()),
    "cs_neutralize": (2, ()),   # second arg: {"var": "industry"}
    "where": (3, ()),
    "gt": (2, ()),
    "lt": (2, ()),
    "ge": (2, ()),
    "le": (2, ()),
    "eq": (2, ()),
}


# --------------------------------------------------------------------- helpers
def var(name: str) -> dict[str, Any]:
    if name not in VARIABLES:
        raise DslError(f"未知变量 {name}")
    return {"var": name}


def const(value: float) -> dict[str, Any]:
    return {"const": float(value)}


def node(op: str, *args: Any) -> dict[str, Any]:
    if op not in OPS:
        raise DslError(f"未知算子 {op}")
    return {"op": op, "args": list(args)}


def _children(ast: dict[str, Any]) -> list[dict[str, Any]]:
    return list(ast.get("args") or [])


def complexity(ast: dict[str, Any]) -> int:
    if "var" in ast or "const" in ast:
        return 1
    return 1 + sum(complexity(child) for child in _children(ast) if isinstance(child, dict))


def _depth(ast: dict[str, Any]) -> int:
    if "var" in ast or "const" in ast:
        return 1
    children = [child for child in _children(ast) if isinstance(child, dict)]
    return 1 + max((_depth(child) for child in children), default=0)


def lookback(ast: dict[str, Any]) -> int:
    """Calendar/bar lookback required by an expression."""
    if "var" in ast or "const" in ast:
        return 0
    op = ast.get("op")
    args = _children(ast)
    window = 0
    _, window_positions = OPS[op]
    for position in window_positions:
        if position < len(args) and isinstance(args[position], (int, float)):
            window = max(window, int(args[position]))
    child = max((lookback(arg) for arg in args if isinstance(arg, dict)), default=0)
    return window + child


def _sort_key(ast: dict[str, Any]) -> str:
    return json.dumps(canonical(ast), sort_keys=True, ensure_ascii=False)


def canonical(ast: dict[str, Any]) -> dict[str, Any]:
    """Normalise commutative nodes and float constants for stable hashing."""
    if "var" in ast:
        return {"var": str(ast["var"])}
    if "const" in ast:
        return {"const": round(float(ast["const"]), 6)}
    op = str(ast.get("op"))
    args = [canonical(arg) if isinstance(arg, dict) else arg for arg in _children(ast)]
    if op in {"add", "mul", "maximum", "minimum"} and len(args) == 2:
        args = sorted(args, key=_sort_key)
    return {"op": op, "args": args}


def formula_hash(ast: dict[str, Any]) -> str:
    payload = json.dumps(canonical(ast), sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


# --------------------------------------------------------------------- parser
_BIN_OPS = {
    pyast.Add: "add",
    pyast.Sub: "sub",
    pyast.Mult: "mul",
    pyast.Div: "div_safe",
    pyast.Pow: "power",
}


def _from_python(raw: pyast.AST) -> dict[str, Any]:
    if isinstance(raw, pyast.Expression):
        return _from_python(raw.body)
    if isinstance(raw, pyast.Constant):
        if isinstance(raw.value, bool) or not isinstance(raw.value, (int, float)):
            raise DslError("只允许数字常量")
        return const(float(raw.value))
    if isinstance(raw, pyast.Name):
        return var(raw.id)
    if isinstance(raw, pyast.UnaryOp) and isinstance(raw.op, pyast.USub):
        return node("neg", _from_python(raw.operand))
    if isinstance(raw, pyast.BinOp):
        op = _BIN_OPS.get(type(raw.op))
        if op is None:
            raise DslError(f"不支持的运算符 {type(raw.op).__name__}")
        return node(op, _from_python(raw.left), _from_python(raw.right))
    if isinstance(raw, pyast.Call) and isinstance(raw.func, pyast.Name):
        name = raw.func.id
        windows = OPS.get(name, (0, ()))[1]
        args: list[Any] = []
        for position, arg in enumerate(raw.args):
            if position in windows and isinstance(arg, pyast.Constant) and isinstance(
                arg.value, (int, float)
            ):
                args.append(float(arg.value))
            else:
                args.append(_from_python(arg))
        return node(name, *args)
    raise DslError(f"不支持的语法 {type(raw).__name__}")


def parse(text: str) -> dict[str, Any]:
    """Parse an infix/function expression into an AST (without validating)."""
    text = (text or "").strip()
    if not text:
        raise DslError("表达式为空")
    try:
        tree = pyast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise DslError(f"表达式语法错误：{exc.msg}") from exc
    return _from_python(tree)


# --------------------------------------------------------------------- render
def to_text(ast: dict[str, Any]) -> str:
    if "var" in ast:
        return str(ast["var"])
    if "const" in ast:
        value = float(ast["const"])
        return f"{value:g}"
    op = str(ast.get("op"))
    args = [arg for arg in _children(ast)]
    if op in {"add", "sub", "mul"}:
        symbol = {"add": "+", "sub": "-", "mul": "*"}[op]
        left = to_text(args[0])
        right = to_text(args[1])
        return f"({left} {symbol} {right})"
    if op == "div_safe":
        return f"({to_text(args[0])} / {to_text(args[1])})"
    if op == "neg":
        return f"(-{to_text(args[0])})"
    rendered = ", ".join(
        to_text(arg) if isinstance(arg, dict) else f"{int(arg)}" for arg in args
    )
    return f"{op}({rendered})"


# --------------------------------------------------------------------- validate
def _validate_node(ast: dict[str, Any], depth: int) -> None:
    if not isinstance(ast, dict):
        raise DslError("表达式节点必须是对象")
    if depth > MAX_DEPTH:
        raise DslError(f"表达式深度超过 {MAX_DEPTH}")
    if "var" in ast:
        if ast["var"] not in VARIABLES:
            raise DslError(f"未知变量 {ast['var']}")
        return
    if "const" in ast:
        value = ast["const"]
        if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise DslError("常量必须是有限数字")
        if abs(float(value)) > MAX_CONSTANT:
            raise DslError(f"常量绝对值不能超过 {MAX_CONSTANT:g}")
        return
    op = ast.get("op")
    if op not in OPS:
        raise DslError(f"未知算子 {op}")
    args = ast.get("args")
    if not isinstance(args, list):
        raise DslError(f"算子 {op} 缺少参数列表")
    arity, window_positions = OPS[op]
    if len(args) != arity:
        raise DslError(f"算子 {op} 需要 {arity} 个参数，实际 {len(args)} 个")
    for position, arg in enumerate(args):
        if position in window_positions:
            if not isinstance(arg, (int, float)) or isinstance(arg, bool):
                raise DslError(f"算子 {op} 的第 {position + 1} 个参数必须是窗口整数")
            if int(arg) != arg or not 1 <= int(arg) <= MAX_LOOKBACK:
                raise DslError(f"窗口必须在 1...{MAX_LOOKBACK} 之间")
            continue
        if op == "cs_neutralize" and position == 1:
            if not (isinstance(arg, dict) and arg.get("var") == "industry"):
                raise DslError("cs_neutralize 的第二个参数必须是 industry")
            continue
        _validate_node(arg, depth + 1)


def validate(ast: dict[str, Any], require_operator: bool = False) -> dict[str, Any]:
    _validate_node(ast, 1)
    if complexity(ast) > MAX_NODES:
        raise DslError(f"表达式节点数超过 {MAX_NODES}")
    if lookback(ast) > MAX_LOOKBACK:
        raise DslError(f"回看窗口超过 {MAX_LOOKBACK} 日")
    if require_operator and "op" not in ast:
        raise DslError("因子必须至少包含一个算子")
    return canonical(ast)


# --------------------------------------------------------------------- panel
@dataclass
class Panel:
    """A date × symbol matrix bundle used by the NumPy evaluator."""

    dates: list[Any]
    symbols: list[str]
    fields: dict[str, np.ndarray]
    industry: Optional[np.ndarray] = None

    def __post_init__(self) -> None:
        if self.industry is None:
            self.industry = np.full(len(self.symbols), "NA", dtype=object)
        self.fields = {
            name: np.asarray(values, dtype=float)
            for name, values in self.fields.items()
        }
        # Aliases that make formulas readable across sources.
        if "pct_chg" in self.fields and "ret_1" not in self.fields:
            self.fields["ret_1"] = self.fields["pct_chg"] / 100.0
        if "ret5" in self.fields and "ret_5" not in self.fields:
            self.fields["ret_5"] = self.fields["ret5"] / 100.0
        if "ret20" in self.fields and "ret_20" not in self.fields:
            self.fields["ret_20"] = self.fields["ret20"] / 100.0
        if "ret60" in self.fields and "ret_60" not in self.fields:
            self.fields["ret_60"] = self.fields["ret60"] / 100.0
        if "total_mv" in self.fields and "log_mv" not in self.fields:
            mv = np.asarray(self.fields["total_mv"], dtype=float)
            self.fields["log_mv"] = np.where(mv > 0, np.log(np.maximum(mv, 1e-12)), np.nan)
        if "amount" in self.fields and "volume" in self.fields:
            volume = self.fields["volume"]
            with np.errstate(divide="ignore", invalid="ignore"):
                self.fields.setdefault(
                    "vwap",
                    np.where(np.abs(volume) > 0, self.fields["amount"] / volume, np.nan),
                )


def _field(panel: Panel, name: str) -> np.ndarray:
    try:
        return panel.fields[name]
    except KeyError as exc:
        raise DslError(f"面板里没有变量 {name}") from exc


# --------------------------------------------------------------------- elementwise
def _safe_div(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    out = np.full(np.broadcast(a, b).shape, np.nan, dtype=float)
    np.divide(a, b, out=out, where=np.abs(b) > 1e-12)
    return out


def _where(cond: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.where(cond > 0, a, np.where(np.isnan(cond), np.nan, b))


# --------------------------------------------------------------------- rolling
def _window_view(values: np.ndarray, window: int) -> Optional[np.ndarray]:
    if window < 1 or values.shape[0] < window:
        return None
    return np.lib.stride_tricks.sliding_window_view(values, window, axis=0)


def _rolling(
    values: np.ndarray, window: int, reducer, *, fill: float = np.nan
) -> np.ndarray:
    out = np.full(values.shape, fill, dtype=float)
    windows = _window_view(values, window)
    if windows is None:
        return out
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        out[window - 1:] = reducer(windows)
    return out


def _ts_rank(values: np.ndarray, window: int) -> np.ndarray:
    out = np.full(values.shape, np.nan, dtype=float)
    windows = _window_view(values, window)
    if windows is None:
        return out
    current = windows[..., -1]
    valid = ~np.isnan(windows)
    less = np.sum(windows < current[..., None], axis=-1)
    count = np.sum(valid, axis=-1)
    with np.errstate(divide="ignore", invalid="ignore"):
        ranked = np.where(count > 0, less / count, np.nan)
        out[window - 1:] = np.where(np.isnan(current), np.nan, ranked)
    return out


def _decay_linear(values: np.ndarray, window: int) -> np.ndarray:
    out = np.full(values.shape, np.nan, dtype=float)
    windows = _window_view(values, window)
    if windows is None:
        return out
    weights = np.arange(1, window + 1, dtype=float)
    valid = ~np.isnan(windows)
    numerator = np.nansum(windows * weights, axis=-1)
    denominator = np.sum(valid * weights, axis=-1)
    with np.errstate(divide="ignore", invalid="ignore"):
        out[window - 1:] = np.where(denominator > 0, numerator / denominator, np.nan)
    return out


def _ts_corr(x: np.ndarray, y: np.ndarray, window: int) -> np.ndarray:
    out = np.full(x.shape, np.nan, dtype=float)
    wx = _window_view(x, window)
    wy = _window_view(y, window)
    if wx is None or wy is None:
        return out
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        mx = np.nanmean(wx, axis=-1, keepdims=True)
        my = np.nanmean(wy, axis=-1, keepdims=True)
        cov = np.nanmean((wx - mx) * (wy - my), axis=-1)
        sx = np.nanstd(wx, axis=-1, ddof=1)
        sy = np.nanstd(wy, axis=-1, ddof=1)
        corr = np.where((sx > 1e-12) & (sy > 1e-12), cov / (sx * sy), np.nan)
    out[window - 1:] = corr
    return out


def _ts_cov(x: np.ndarray, y: np.ndarray, window: int) -> np.ndarray:
    out = np.full(x.shape, np.nan, dtype=float)
    wx = _window_view(x, window)
    wy = _window_view(y, window)
    if wx is None or wy is None:
        return out
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        mx = np.nanmean(wx, axis=-1, keepdims=True)
        my = np.nanmean(wy, axis=-1, keepdims=True)
        cov = np.nanmean((wx - mx) * (wy - my), axis=-1)
    out[window - 1:] = cov
    return out


# --------------------------------------------------------------------- cross-section
def _cs_rank(values: np.ndarray) -> np.ndarray:
    if values.shape[0] == 0:
        return values
    return pd.DataFrame(values).rank(axis=1, pct=True).to_numpy(dtype=float)


def _cs_zscore(values: np.ndarray) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        mean = np.nanmean(values, axis=1, keepdims=True)
        std = np.nanstd(values, axis=1, keepdims=True, ddof=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(std > 1e-12, (values - mean) / std, np.nan)


def _cs_demean(values: np.ndarray) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        return values - np.nanmean(values, axis=1, keepdims=True)


def _cs_winsor(values: np.ndarray, lower: float = 0.01, upper: float = 0.99) -> np.ndarray:
    out = np.array(values, dtype=float, copy=True)
    for index in range(out.shape[0]):
        row = out[index]
        valid = row[~np.isnan(row)]
        if valid.size < 3:
            continue
        low, high = np.quantile(valid, [lower, upper])
        row[:] = np.clip(row, low, high)
    return out


def _cs_scale(values: np.ndarray) -> np.ndarray:
    denominator = np.nansum(np.abs(values), axis=1, keepdims=True)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(denominator > 1e-12, values / denominator, np.nan)


def _cs_neutralize(values: np.ndarray, industry: np.ndarray) -> np.ndarray:
    out = np.full(values.shape, np.nan, dtype=float)
    codes = pd.Categorical(industry).codes
    unique = codes.max() + 1 if codes.size else 0
    if unique <= 0:
        return _cs_demean(values)
    dummies = np.zeros((values.shape[1], unique), dtype=float)
    dummies[np.arange(values.shape[1]), codes] = 1.0
    for index in range(values.shape[0]):
        row = values[index]
        valid = ~np.isnan(row)
        if valid.sum() < 3:
            continue
        design = dummies[valid]
        # Drop the intercept: industry dummies already span it.
        beta, *_ = np.linalg.lstsq(design, row[valid], rcond=None)
        out[index, valid] = row[valid] - design @ beta
    return out


# --------------------------------------------------------------------- evaluator
def evaluate(ast: dict[str, Any], panel: Panel) -> np.ndarray:
    """Evaluate a validated AST on a panel; returns a (T, N) float array."""
    if "var" in ast:
        return _field(panel, str(ast["var"]))
    if "const" in ast:
        shape = next(iter(panel.fields.values())).shape
        return np.full(shape, float(ast["const"]), dtype=float)

    op = str(ast.get("op"))
    raw_args = list(ast.get("args") or [])
    # Window/group arguments are literals, not sub-expressions.
    if op in {"delay", "delta"}:
        values = evaluate(raw_args[0], panel)
        window = int(raw_args[1])
        out = np.full(values.shape, np.nan, dtype=float)
        if window < values.shape[0]:
            out[window:] = values[:-window]
        return values - out if op == "delta" else out
    if op in {"ts_mean", "ts_std", "ts_min", "ts_max", "ts_sum", "ts_rank", "decay_linear"}:
        values = evaluate(raw_args[0], panel)
        window = int(raw_args[1])
        if op == "ts_mean":
            return _rolling(values, window, lambda w: np.nanmean(w, axis=-1))
        if op == "ts_std":
            return _rolling(values, window, lambda w: np.nanstd(w, axis=-1, ddof=1))
        if op == "ts_min":
            return _rolling(values, window, lambda w: np.nanmin(w, axis=-1))
        if op == "ts_max":
            return _rolling(values, window, lambda w: np.nanmax(w, axis=-1))
        if op == "ts_sum":
            return _rolling(values, window, lambda w: np.nansum(w, axis=-1))
        if op == "ts_rank":
            return _ts_rank(values, window)
        return _decay_linear(values, window)
    if op in {"ts_corr", "ts_cov"}:
        left = evaluate(raw_args[0], panel)
        right = evaluate(raw_args[1], panel)
        window = int(raw_args[2])
        return _ts_corr(left, right, window) if op == "ts_corr" else _ts_cov(left, right, window)
    if op == "cs_neutralize":
        return _cs_neutralize(evaluate(raw_args[0], panel), panel.industry)

    args = [evaluate(arg, panel) for arg in raw_args]
    if op == "add":
        return args[0] + args[1]
    if op == "sub":
        return args[0] - args[1]
    if op == "mul":
        return args[0] * args[1]
    if op == "div_safe":
        return _safe_div(args[0], args[1])
    if op == "neg":
        return -args[0]
    if op == "abs":
        return np.abs(args[0])
    if op == "log":
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.where(args[0] > 0, np.log(args[0]), np.nan)
    if op == "sqrt":
        return np.where(args[0] >= 0, np.sqrt(args[0]), np.nan)
    if op == "sign":
        return np.sign(args[0])
    if op == "power":
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.power(args[0], args[1])
    if op == "maximum":
        return np.maximum(args[0], args[1])
    if op == "minimum":
        return np.minimum(args[0], args[1])
    if op in {"gt", "lt", "ge", "le", "eq"}:
        compare = {
            "gt": args[0] > args[1],
            "lt": args[0] < args[1],
            "ge": args[0] >= args[1],
            "le": args[0] <= args[1],
            "eq": args[0] == args[1],
        }[op]
        return compare.astype(float)
    if op == "where":
        return _where(args[0], args[1], args[2])
    if op == "cs_rank":
        return _cs_rank(args[0])
    if op == "cs_zscore":
        return _cs_zscore(args[0])
    if op == "cs_demean":
        return _cs_demean(args[0])
    if op == "cs_winsor":
        return _cs_winsor(args[0])
    if op == "cs_scale":
        return _cs_scale(args[0])
    if op == "cs_neutralize":
        return _cs_neutralize(args[0], panel.industry)
    raise DslError(f"算子 {op} 没有实现")


def evaluate_text(text: str, panel: Panel) -> np.ndarray:
    return evaluate(validate(parse(text), require_operator=True), panel)


def make_panel(
    dates: Iterable[Any],
    symbols: Iterable[str],
    fields: dict[str, np.ndarray],
    industry: Optional[Iterable[str]] = None,
) -> Panel:
    return Panel(
        dates=list(dates),
        symbols=list(symbols),
        fields=fields,
        industry=np.asarray(list(industry), dtype=object) if industry is not None else None,
    )
