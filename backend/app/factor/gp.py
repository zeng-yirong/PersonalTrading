"""A small genetic-programming generator for novel factor expressions.

The generator is deliberately constrained: it only produces trees that pass
``dsl.validate`` (whitelisted operators, bounded depth/lookback). Evaluation and
promotion are handled by ``mining``; GP never bypasses the gates.
"""

from __future__ import annotations

import random
from typing import Any

from app.factor import dsl

VARS = (
    "ret_1", "ret_5", "ret_20", "ret_60",
    "turnover_rate", "amount", "avg_amount_20d", "total_mv",
    "pe_ttm", "pb", "dv_ttm", "gap_ma20", "drawdown_52w",
    "rsi12", "macd_hist", "boll_pos", "a_vstd_20", "a_corr_20",
    "mf_net_20d", "margin_chg_20d", "chip_winner", "fd_pead",
)
UNARY = ("neg", "abs", "log", "sqrt", "cs_rank", "cs_zscore", "cs_demean")
BINARY = ("add", "sub", "mul", "div_safe", "maximum", "minimum")
WINDOWS = (5, 10, 20, 60, 120)


def _leaf(rng: random.Random) -> dict[str, Any]:
    return dsl.var(rng.choice(VARS))


def _random(rng: random.Random, depth: int) -> dict[str, Any]:
    if depth <= 0 or rng.random() < 0.35:
        return _leaf(rng)
    kind = rng.random()
    if kind < 0.25:
        op = rng.choice(UNARY)
        return dsl.node(op, _random(rng, depth - 1))
    if kind < 0.45:
        op = rng.choice(BINARY)
        return dsl.node(op, _random(rng, depth - 1), _random(rng, depth - 1))
    if kind < 0.70:
        op = rng.choice(("ts_mean", "ts_std", "ts_min", "ts_max", "ts_sum", "ts_rank", "decay_linear"))
        return dsl.node(op, _random(rng, depth - 1), rng.choice(WINDOWS))
    if kind < 0.85:
        return dsl.node("delta", _random(rng, depth - 1), rng.choice(WINDOWS))
    if kind < 0.95:
        return dsl.node("ts_corr", _random(rng, depth - 1), _random(rng, depth - 1),
                        rng.choice(WINDOWS))
    return dsl.node(
        "where",
        dsl.node("gt", _random(rng, depth - 1), _random(rng, depth - 1)),
        _random(rng, depth - 1),
        _random(rng, depth - 1),
    )


def generate(limit: int = 300, seed: int = 42) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    attempts = 0
    while len(output) < limit and attempts < limit * 30:
        attempts += 1
        ast = _random(rng, rng.choice((2, 2, 3)))
        try:
            ast = dsl.validate(ast, require_operator=True)
        except dsl.DslError:
            continue
        digest = dsl.formula_hash(ast)
        if digest in seen:
            continue
        seen.add(digest)
        output.append({"ast": ast, "text": dsl.to_text(ast), "hash": digest})
    return output
