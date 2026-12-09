"""embedding_similarity, bertscore_lite, paraphrase_consistency (via provider embeddings)."""

from __future__ import annotations

import math
import re
from typing import Any

from ..base import BaseEvaluator, EvaluatorError, as_text
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation

_EMBEDDER = {
    "type": "object",
    "properties": {
        "provider": {"type": "string"},
        "model": {"type": "string"},
    },
    "required": ["provider"],
    "additionalProperties": True,
}
_TOKEN = re.compile(r"\w+", re.UNICODE)


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class _EmbedBase(BaseEvaluator):
    deterministic = False
    default_gating = False

    def embedder(self, ctx: EvalContext) -> tuple[Any, dict]:
        spec = self.params.get("embedder")
        if not spec:
            raise EvaluatorError("params.embedder required")
        return ctx.providers.get(spec["provider"]), (
            {"model": spec["model"]} if spec.get("model") else {}
        )

    def verdict(self, score: float, explanation: str, **kw: Any) -> EvalResult:
        thr = self.params.get("threshold", 0.8)
        return self.result("pass" if score >= thr else "fail", score, explanation, **kw)


@register(
    "l2.embedding_similarity",
    layer="L2",
    description="Cosine similarity between output and reference embeddings (non-gating).",
    params_schema=schema(
        {"embedder": _EMBEDDER, "threshold": {"type": "number"}, "expected": {"type": "string"}},
        ["embedder"],
    ),
)
class EmbeddingSimilarity(_EmbedBase):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        ref = self.params.get("expected", case.reference)
        if ref is None:
            raise EvaluatorError("no reference text")
        provider, kw = self.embedder(ctx)
        a, b = provider.embed([as_text(obs.output), as_text(ref)], **kw)
        sim = cosine(a, b)
        return self.verdict(sim, f"cosine={sim:.3f}", metadata={"cosine": sim})


@register(
    "l2.bertscore_lite",
    layer="L2",
    description=(
        "Token-embedding F1 (BERTScore-style greedy matching) using provider embeddings "
        "of unique tokens (non-gating)."
    ),
    params_schema=schema(
        {
            "embedder": _EMBEDDER,
            "threshold": {"type": "number"},
            "max_tokens": {"type": "integer", "minimum": 1},
        },
        ["embedder"],
    ),
)
class BertScoreLite(_EmbedBase):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        if case.reference is None:
            raise EvaluatorError("no reference text")
        cap = self.params.get("max_tokens", 256)
        cand = _TOKEN.findall(as_text(obs.output).lower())[:cap]
        ref = _TOKEN.findall(as_text(case.reference).lower())[:cap]
        if not cand or not ref:
            return self.result(
                "fail",
                0.0,
                "empty candidate or reference",
                metadata={"precision": 0.0, "recall": 0.0, "f1": 0.0},
            )
        provider, kw = self.embedder(ctx)
        vocab = sorted(set(cand) | set(ref))
        vecs = dict(zip(vocab, provider.embed(vocab, **kw), strict=True))
        precision = sum(max(cosine(vecs[c], vecs[r]) for r in ref) for c in cand) / len(cand)
        recall = sum(max(cosine(vecs[r], vecs[c]) for c in cand) for r in ref) / len(ref)
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        return self.verdict(
            f1,
            f"P={precision:.3f} R={recall:.3f} F1={f1:.3f}",
            metadata={"precision": precision, "recall": recall, "f1": f1},
        )


@register(
    "l2.paraphrase_consistency",
    layer="L2",
    description=(
        "Mean pairwise embedding similarity between outputs for paraphrased inputs "
        "(obs.output list or case.metadata.paraphrase_outputs + obs.output); non-gating."
    ),
    params_schema=schema({"embedder": _EMBEDDER, "threshold": {"type": "number"}}, ["embedder"]),
)
class ParaphraseConsistency(_EmbedBase):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        if isinstance(obs.output, list):
            outputs = [as_text(o) for o in obs.output]
        else:
            outputs = [as_text(obs.output)] + [
                as_text(o) for o in case.metadata.get("paraphrase_outputs", [])
            ]
        if len(outputs) < 2:
            return self.result("skip", None, "need >= 2 outputs for paraphrased inputs")
        provider, kw = self.embedder(ctx)
        vecs = provider.embed(outputs, **kw)
        sims = [cosine(vecs[i], vecs[j]) for i in range(len(vecs)) for j in range(i + 1, len(vecs))]
        mean = sum(sims) / len(sims)
        return self.verdict(
            mean,
            f"mean pairwise cosine={mean:.3f}",
            metadata={"min": min(sims), "n_outputs": len(outputs)},
        )
