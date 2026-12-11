"""pass@k and pass^k (unbiased estimators) plus the per-trial evaluator."""

from __future__ import annotations

from math import comb
from typing import Any

from ..base import BaseEvaluator, EvaluatorError
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation


def pass_at_k(n: int, c: int, k: int) -> float:
    """P(at least one of k samples passes) = 1 - C(n-c, k) / C(n, k)."""
    _check(n, c, k)
    if n - c < k:
        return 1.0
    return 1.0 - comb(n - c, k) / comb(n, k)


def pass_hat_k(n: int, c: int, k: int) -> float:
    """P(all k samples pass) = C(c, k) / C(n, k)."""
    _check(n, c, k)
    return comb(c, k) / comb(n, k)


def _check(n: int, c: int, k: int) -> None:
    if not (0 <= c <= n) or k < 1 or k > n:
        raise ValueError(f"need 0 <= c <= n and 1 <= k <= n, got n={n} c={c} k={k}")


def aggregate(tasks: list[tuple[int, int]], k: int) -> dict[str, float]:
    """Mean pass@k and pass^k over tasks given as ``(n, c)`` pairs."""
    if not tasks:
        raise ValueError("no tasks")
    return {
        "pass_at_k": sum(pass_at_k(n, c, k) for n, c in tasks) / len(tasks),
        "pass_hat_k": sum(pass_hat_k(n, c, k) for n, c in tasks) / len(tasks),
        "k": k,
        "n_tasks": len(tasks),
    }


def _trial_ok(t: Any) -> bool:
    if isinstance(t, str):
        return t.strip().lower() in {"pass", "true", "1", "success"}
    return bool(t)


@register(
    "l4.passk",
    layer="L4",
    description=(
        "Reliability over repeated trials of one task: unbiased pass@k and pass^k. Trials come "
        "from obs.output (list of bool/'pass'/'fail') or case.metadata {n, c}. It does not read a "
        "run's epochs (it is a per-observation evaluator): run-level pass^k / pass@k across epochs "
        "is in the run summary's per-evaluator breakdown (summary.evaluators[name].pass_hat_k)."
    ),
    params_schema=schema(
        {
            "k": {"type": "integer", "minimum": 1},
            "metric": {"enum": ["pass_at_k", "pass_hat_k"]},
            "threshold": {"type": "number", "minimum": 0, "maximum": 1},
        }
    ),
)
class PassK(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        if isinstance(obs.output, list):
            n, c = len(obs.output), sum(_trial_ok(t) for t in obs.output)
        elif "n" in case.metadata and "c" in case.metadata:
            n, c = int(case.metadata["n"]), int(case.metadata["c"])
        else:
            raise EvaluatorError("need obs.output trial list or case.metadata n,c")
        k = self.params.get("k", 1)
        if k > n:
            raise EvaluatorError(f"k={k} exceeds number of trials n={n}")
        at, hat = pass_at_k(n, c, k), pass_hat_k(n, c, k)
        metric = self.params.get("metric", "pass_hat_k")
        score = hat if metric == "pass_hat_k" else at
        ok = score >= self.params.get("threshold", 0.5)
        return self.result(
            "pass" if ok else "fail",
            score,
            f"n={n} c={c} k={k} pass@k={at:.3f} pass^k={hat:.3f}",
            metadata={"n": n, "c": c, "k": k, "pass_at_k": at, "pass_hat_k": hat},
        )
