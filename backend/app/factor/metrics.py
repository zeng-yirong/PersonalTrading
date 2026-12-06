"""Pure metric functions used by evaluation and mining.

The arrays are always date × symbol. Keeping this module free of DuckDB makes it
easy to test on synthetic panels and to reuse from GP/template search.
"""

from __future__ import annotations

import math
import warnings
from typing import Optional

import numpy as np
import pandas as pd

MIN_CROSS_SECTION = 30


def rank_ic(values: np.ndarray, forward: np.ndarray, min_cross: int = MIN_CROSS_SECTION) -> list[float]:
    """Spearman rank IC per date, skipping dates with too few names."""
    return [item["ic"] for item in rank_ic_series(values, forward, min_cross=min_cross)]


def rank_ic_series(
    values: np.ndarray,
    forward: np.ndarray,
    dates: Optional[list] = None,
    min_cross: int = MIN_CROSS_SECTION,
) -> list[dict]:
    """The same IC series, with dates for the frontend chart."""
    values = np.asarray(values, dtype=float)
    forward = np.asarray(forward, dtype=float)
    output: list[dict] = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        for index in range(values.shape[0]):
            mask = np.isfinite(values[index]) & np.isfinite(forward[index])
            if int(mask.sum()) < min_cross:
                continue
            x = pd.Series(values[index][mask]).rank()
            y = pd.Series(forward[index][mask]).rank()
            if x.std() < 1e-12 or y.std() < 1e-12:
                continue
            value = float(x.corr(y))
            if not math.isfinite(value):
                continue
            day = dates[index] if dates is not None and index < len(dates) else index
            output.append({"date": day.isoformat() if hasattr(day, "isoformat") else str(day),
                           "ic": round(value, 6)})
    return output


def newey_west_t(values: list[float] | np.ndarray, lag: int = 0) -> float:
    data = np.asarray(values, dtype=float)
    n = int(data.size)
    if n < 3:
        return 0.0
    mean = float(data.mean())
    centered = data - mean
    variance = float(np.dot(centered, centered) / n)
    for offset in range(1, min(int(lag), n - 1) + 1):
        gamma = float(np.dot(centered[offset:], centered[:-offset]) / n)
        weight = 1.0 - offset / (lag + 1.0)
        variance += 2.0 * weight * gamma
    if variance <= 0:
        return 0.0
    se = math.sqrt(variance / n)
    return mean / se if se > 0 else 0.0


def summarize(ics: list[float], horizon: int = 20, rebalance: int = 20) -> dict:
    if not ics:
        return {
            "n_dates": 0, "ic_mean": None, "ic_std": None,
            "icir": None, "t_nw": None, "positive_ratio": None,
        }
    data = np.asarray(ics, dtype=float)
    mean = float(data.mean())
    std = float(data.std(ddof=0))
    icir = mean / std if std > 0 else 0.0
    lag = max(0, int(horizon) - int(rebalance))
    return {
        "n_dates": int(len(data)),
        "ic_mean": round(mean, 5),
        "ic_std": round(std, 5),
        "icir": round(icir, 4),
        "t_nw": round(newey_west_t(data, lag=lag), 2),
        "positive_ratio": round(float((data > 0).mean() * 100.0), 1),
    }


def quantiles(values: np.ndarray, forward: np.ndarray, groups: int = 5) -> dict:
    """Mean forward return per quantile and the Q5-Q1 spread (percentage points)."""
    values = np.asarray(values, dtype=float)
    forward = np.asarray(forward, dtype=float)
    buckets: dict[int, list[float]] = {index: [] for index in range(1, groups + 1)}
    for index in range(values.shape[0]):
        mask = np.isfinite(values[index]) & np.isfinite(forward[index])
        if int(mask.sum()) < max(groups * 2, MIN_CROSS_SECTION):
            continue
        ranks = pd.Series(values[index][mask]).rank(method="first", pct=True)
        labels = np.ceil(ranks.to_numpy() * groups).clip(1, groups).astype(int)
        for label in range(1, groups + 1):
            chosen = forward[index][mask][labels == label]
            if chosen.size:
                buckets[label].append(float(np.nanmean(chosen)))
    means = {
        label: (float(np.mean(items)) if items else None)
        for label, items in buckets.items()
    }
    spread = None
    if means[1] is not None and means[groups] is not None:
        spread = (means[groups] - means[1]) * 100.0
    return {
        "means": means,
        "spread_pct": None if spread is None else round(spread, 4),
        "monotonicity": _monotonicity([means[i] for i in range(1, groups + 1)]),
    }


def quantile_details(
    values: np.ndarray,
    forward: np.ndarray,
    groups: int = 5,
) -> dict:
    """Per-quantile mean/median/count, matching the single-factor UI shape."""
    values = np.asarray(values, dtype=float)
    forward = np.asarray(forward, dtype=float)
    rows: dict[int, dict[str, list[float]]] = {
        index: {"mean": [], "median": [], "count": []}
        for index in range(1, groups + 1)
    }
    for index in range(values.shape[0]):
        mask = np.isfinite(values[index]) & np.isfinite(forward[index])
        if int(mask.sum()) < max(groups * 2, MIN_CROSS_SECTION):
            continue
        ranks = pd.Series(values[index][mask]).rank(method="first", pct=True)
        labels = np.ceil(ranks.to_numpy() * groups).clip(1, groups).astype(int)
        for label in range(1, groups + 1):
            chosen = forward[index][mask][labels == label]
            if chosen.size:
                rows[label]["mean"].append(float(np.nanmean(chosen)) * 100.0)
                rows[label]["median"].append(float(np.nanmedian(chosen)) * 100.0)
                rows[label]["count"].append(float(chosen.size))
    quantiles = []
    for label in range(1, groups + 1):
        bucket = rows[label]
        quantiles.append({
            "q": label,
            "mean_pct": round(float(np.mean(bucket["mean"])), 4) if bucket["mean"] else None,
            "median_pct": round(float(np.mean(bucket["median"])), 4) if bucket["median"] else None,
            "avg_names": round(float(np.mean(bucket["count"])), 1) if bucket["count"] else 0.0,
            "periods": len(bucket["mean"]),
        })
    means = [item["mean_pct"] for item in quantiles]
    spread = None
    if means[0] is not None and means[-1] is not None:
        spread = round(float(means[-1] - means[0]), 4)
    return {
        "quantiles": quantiles,
        "spread_pct": spread,
        "monotonicity": _monotonicity(means),
    }


def _monotonicity(means: list[Optional[float]]) -> Optional[float]:
    valid = [(index, value) for index, value in enumerate(means) if value is not None]
    if len(valid) < 3:
        return None
    x = np.asarray([index for index, _ in valid], dtype=float)
    y = np.asarray([value for _, value in valid], dtype=float)
    if x.std() < 1e-12 or y.std() < 1e-12:
        return 0.0
    return round(float(np.corrcoef(x, y)[0, 1]), 4)


def coverage(values: np.ndarray) -> float:
    values = np.asarray(values, dtype=float)
    if values.size == 0:
        return 0.0
    return round(float(np.isfinite(values).sum() / values.size), 4)


def p_value(t_stat: float) -> float:
    """Two-sided normal p-value, avoiding a scipy dependency."""
    return math.erfc(abs(float(t_stat)) / math.sqrt(2.0))


def fdr_mask(p_values: list[float], q: float = 0.10) -> list[bool]:
    """Benjamini-Hochberg; returns a boolean mask aligned to ``p_values``."""
    count = len(p_values)
    if count == 0:
        return []
    order = sorted(range(count), key=lambda index: p_values[index])
    accepted = [False] * count
    threshold_index = -1
    for rank, index in enumerate(order, start=1):
        if p_values[index] <= q * rank / count:
            threshold_index = rank
    if threshold_index > 0:
        for rank, index in enumerate(order, start=1):
            if rank <= threshold_index:
                accepted[index] = True
    return accepted
