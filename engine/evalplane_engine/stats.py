"""Paired-difference statistics with cluster-robust SEs and seeded cluster bootstrap."""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Hashable, Mapping, Sequence
from statistics import NormalDist
from typing import Any


def _mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs)


def naive_se(values: Sequence[float]) -> float | None:
    n = len(values)
    if n < 2:
        return None
    m = _mean(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / (n - 1) / n)


def clustered_se(values: Sequence[float], clusters: Sequence[Hashable]) -> float | None:
    """Cluster-robust SE of the mean (CR1): sqrt(G/(G-1) * sum_g (sum_{i in g}(v_i - mean))^2) / n.

    With every item its own cluster this equals the naive SE of the mean.
    """
    n = len(values)
    if n != len(clusters):
        raise ValueError("values and clusters must have equal length")
    groups: dict[Hashable, float] = defaultdict(float)
    m = _mean(values) if n else 0.0
    for v, c in zip(values, clusters, strict=True):
        groups[c] += v - m
    g = len(groups)
    if g < 2:
        return None
    return math.sqrt(g / (g - 1) * sum(s * s for s in groups.values())) / n


def cluster_bootstrap_ci(
    values: Sequence[float],
    clusters: Sequence[Hashable],
    *,
    n_boot: int = 2000,
    seed: int = 0,
    alpha: float = 0.05,
) -> tuple[float, float]:
    """Percentile CI of the mean, resampling whole clusters with replacement (seeded)."""
    if not values:
        raise ValueError("no values")
    groups: dict[Hashable, list[float]] = defaultdict(list)
    for v, c in zip(values, clusters, strict=True):
        groups[c].append(v)
    keys = list(groups)
    sums = [sum(groups[k]) for k in keys]
    sizes = [len(groups[k]) for k in keys]
    rng = random.Random(seed)
    g = len(keys)
    means: list[float] = []
    for _ in range(n_boot):
        s = c = 0
        for _ in range(g):
            j = rng.randrange(g)
            s += sums[j]
            c += sizes[j]
        means.append(s / c)
    means.sort()
    lo = means[int(alpha / 2 * n_boot)]
    hi = means[min(n_boot - 1, int((1 - alpha / 2) * n_boot) - 1)]
    return (lo, hi)


def _per_item(scores: Mapping[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in scores.items():
        if isinstance(v, (list, tuple)):
            vals = [x for x in v if x is not None]
            if vals:
                out[k] = _mean([float(x) for x in vals])
        elif v is not None:
            out[k] = float(v)
    return out


def paired_diff(
    candidate: Mapping[str, Any],
    baseline: Mapping[str, Any],
    clusters: Mapping[str, Hashable] | None = None,
    *,
    n_boot: int = 2000,
    seed: int = 0,
) -> dict[str, Any]:
    """Paired candidate-minus-baseline difference on items present in both runs.

    Scores (a number, or a list over epochs) are averaged per item first. The CI is a cluster
    bootstrap (``n_boot`` resamples, seeded); items without a cluster are their own cluster.
    """
    cand, base = _per_item(candidate), _per_item(baseline)
    ids = sorted(set(cand) & set(base))
    if not ids:
        return {
            "mean_diff": None,
            "se_naive": None,
            "se_clustered": None,
            "ci95": None,
            "n_items": 0,
            "n_clusters": 0,
        }
    diffs = [cand[i] - base[i] for i in ids]
    cl = [(clusters or {}).get(i, i) for i in ids]
    ci = cluster_bootstrap_ci(diffs, cl, n_boot=n_boot, seed=seed)
    return {
        "mean_diff": _mean(diffs),
        "se_naive": naive_se(diffs),
        "se_clustered": clustered_se(diffs, cl),
        "ci95": [ci[0], ci[1]],
        "n_items": len(ids),
        "n_clusters": len(set(cl)),
    }


def power_n(effect: float, sd: float, alpha: float = 0.05, power: float = 0.8) -> int:
    """Items needed for a two-sided paired test: ceil(((z_{1-a/2} + z_power) * sd / effect)^2)."""
    if effect == 0:
        raise ValueError("effect must be non-zero")
    nd = NormalDist()
    z = nd.inv_cdf(1 - alpha / 2) + nd.inv_cdf(power)
    return math.ceil((z * sd / abs(effect)) ** 2)
