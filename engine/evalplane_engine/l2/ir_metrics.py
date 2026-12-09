"""Retrieval metrics: recall@k, MRR, nDCG against case.reference relevant doc ids."""

from __future__ import annotations

import math

from ..base import BaseEvaluator, EvaluatorError
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation


def recall_at_k(retrieved: list[str], relevant: set[str], k: int) -> float:
    return len(set(retrieved[:k]) & relevant) / len(relevant) if relevant else 0.0


def mrr(retrieved: list[str], relevant: set[str]) -> float:
    for i, doc in enumerate(retrieved, 1):
        if doc in relevant:
            return 1.0 / i
    return 0.0


def ndcg_at_k(retrieved: list[str], gains: dict[str, float], k: int) -> float:
    dcg = sum(gains.get(d, 0.0) / math.log2(i + 2) for i, d in enumerate(retrieved[:k]))
    ideal = sorted(gains.values(), reverse=True)[:k]
    idcg = sum(g / math.log2(i + 2) for i, g in enumerate(ideal))
    return dcg / idcg if idcg else 0.0


@register(
    "l2.ir_metrics",
    layer="L2",
    description=(
        "recall@k, MRR and nDCG@k of obs.retrieved against the relevant doc ids in "
        "case.reference (list, or {id: gain} for graded relevance). Non-gating."
    ),
    params_schema=schema(
        {
            "k": {"type": "integer", "minimum": 1},
            "primary": {"enum": ["recall", "mrr", "ndcg"]},
            "threshold": {"type": "number"},
        }
    ),
)
class IrMetrics(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        ref = case.reference
        if isinstance(ref, dict):
            gains = {str(k): float(v) for k, v in ref.items()}
        elif isinstance(ref, (list, tuple, set)):
            gains = {str(d): 1.0 for d in ref}
        else:
            raise EvaluatorError("case.reference must be a list of relevant doc ids")
        relevant = {d for d, g in gains.items() if g > 0}
        k = self.params.get("k", 5)
        got = [str(d) for d in obs.retrieved]
        metrics = {
            f"recall@{k}": recall_at_k(got, relevant, k),
            "mrr": mrr(got, relevant),
            f"ndcg@{k}": ndcg_at_k(got, gains, k),
        }
        primary = self.params.get("primary", "recall")
        score = {
            "recall": metrics[f"recall@{k}"],
            "mrr": metrics["mrr"],
            "ndcg": metrics[f"ndcg@{k}"],
        }[primary]
        label = "pass" if score >= self.params.get("threshold", 0.5) else "fail"
        return self.result(
            label, score, ", ".join(f"{n}={v:.3f}" for n, v in metrics.items()), metadata=metrics
        )
