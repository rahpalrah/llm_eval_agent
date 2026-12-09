"""Judge calibration statistics. Positive class = pass."""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Callable, Hashable, Sequence
from typing import Any, TypeVar

T = TypeVar("T")

Z95 = 1.959963984540054


def confusion(pairs: Sequence[tuple[bool, bool]]) -> dict[str, int]:
    """Counts from ``(bool_human, bool_judge)`` pairs; positive = pass."""
    tp = sum(1 for h, j in pairs if h and j)
    tn = sum(1 for h, j in pairs if not h and not j)
    fp = sum(1 for h, j in pairs if not h and j)
    fn = sum(1 for h, j in pairs if h and not j)
    return {"tp": tp, "tn": tn, "fp": fp, "fn": fn}


def tpr(c: dict[str, int]) -> float | None:
    d = c["tp"] + c["fn"]
    return c["tp"] / d if d else None


def tnr(c: dict[str, int]) -> float | None:
    d = c["tn"] + c["fp"]
    return c["tn"] / d if d else None


def wilson_ci(successes: int, n: int, z: float = Z95) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion (95% by default)."""
    if n <= 0:
        return (0.0, 1.0)
    p = successes / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    lo = 0.0 if successes == 0 else max(0.0, center - half)
    hi = 1.0 if successes == n else min(1.0, center + half)
    return (lo, hi)


def _chance_corrected(po: float, pe: float) -> float:
    if pe >= 1.0:
        return 1.0 if po >= 1.0 else 0.0
    return (po - pe) / (1 - pe)


def cohen_kappa(pairs: Sequence[tuple[bool, bool]]) -> float | None:
    c = confusion(pairs)
    n = sum(c.values())
    if n == 0:
        return None
    po = (c["tp"] + c["tn"]) / n
    h_pos = (c["tp"] + c["fn"]) / n
    j_pos = (c["tp"] + c["fp"]) / n
    pe = h_pos * j_pos + (1 - h_pos) * (1 - j_pos)
    return _chance_corrected(po, pe)


def scott_pi(pairs: Sequence[tuple[bool, bool]]) -> float | None:
    c = confusion(pairs)
    n = sum(c.values())
    if n == 0:
        return None
    po = (c["tp"] + c["tn"]) / n
    pos = ((c["tp"] + c["fn"]) + (c["tp"] + c["fp"])) / (2 * n)
    pe = pos * pos + (1 - pos) * (1 - pos)
    return _chance_corrected(po, pe)


def evaluate_judge(pairs: Sequence[tuple[bool, bool]]) -> dict[str, Any]:
    """``{n, tp, tn, fp, fn, tpr, tnr, tpr_ci, tnr_ci, kappa, scott_pi, agreement}``."""
    c = confusion(pairs)
    n = sum(c.values())
    pos, neg = c["tp"] + c["fn"], c["tn"] + c["fp"]
    return {
        "n": n,
        **c,
        "tpr": tpr(c),
        "tnr": tnr(c),
        "tpr_ci": list(wilson_ci(c["tp"], pos)),
        "tnr_ci": list(wilson_ci(c["tn"], neg)),
        "kappa": cohen_kappa(pairs),
        "scott_pi": scott_pi(pairs),
        "agreement": (c["tp"] + c["tn"]) / n if n else None,
    }


def bias_corrected_rate(p_obs: float, tpr: float | None, tnr: float | None) -> float | None:
    """Rogan-Gladen correction: clip((p_obs + tnr - 1) / (tpr + tnr - 1), 0, 1).

    Undefined (None) when the judge is barely better than chance: tpr + tnr - 1 <= 0.05.
    """
    if tpr is None or tnr is None:
        return None
    youden = round(tpr + tnr - 1, 12)
    if youden <= 0.05:
        return None
    return min(1.0, max(0.0, (p_obs + tnr - 1) / youden))


def _default_label(item: Any) -> Hashable:
    if isinstance(item, dict):
        return bool(item.get("human_label"))
    return bool(getattr(item, "human_label", False))


def split_labels(
    items: Sequence[T],
    *,
    label: Callable[[T], Hashable] = _default_label,
    seed: int = 0,
    ratios: tuple[float, float, float] = (0.15, 0.425, 0.425),
) -> dict[str, list[T]]:
    """Stratified (by label) seeded split into train 15% / dev 42.5% / test 42.5%.

    Per stratum, shuffles with ``random.Random(seed)`` and takes round-half-up counts for
    train and dev; the remainder is test. Output order within a split follows input order.
    """
    strata: dict[Hashable, list[int]] = defaultdict(list)
    for i, item in enumerate(items):
        strata[label(item)].append(i)
    rng = random.Random(seed)
    assign: dict[int, str] = {}
    for key in sorted(strata, key=repr):
        idx = strata[key][:]
        rng.shuffle(idx)
        n_train = int(len(idx) * ratios[0] + 0.5)
        n_dev = int(len(idx) * ratios[1] + 0.5)
        for pos, i in enumerate(idx):
            assign[i] = "train" if pos < n_train else "dev" if pos < n_train + n_dev else "test"
    out: dict[str, list[T]] = {"train": [], "dev": [], "test": []}
    for i, item in enumerate(items):
        out[assign[i]].append(item)
    return out
