"""RAG triad: faithfulness (claim decomposition), answer relevance, context relevance."""

from __future__ import annotations

from ..base import EvaluatorError, as_text
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation
from .common import JUDGE_SCHEMA, UNTRUSTED, JudgeEvaluator, JudgeSession, to_bool

METRICS = ["faithfulness", "answer_relevance", "context_relevance"]


def decompose_claims(sess: JudgeSession, answer: str) -> list[str]:
    data = sess.ask_json(
        "[task:claims] Split the ANSWER into a list of atomic, self-contained factual claims. "
        'Reply with JSON {"claims": ["..."]}. ' + UNTRUSTED,
        f"ANSWER:\n{answer}",
    )
    return [str(c).strip() for c in data.get("claims", []) if str(c).strip()]


def _numbered(items: list[str]) -> str:
    return "\n".join(f"{i}. {' '.join(x.split())}" for i, x in enumerate(items, 1))


def _flags(data: dict, key: str, n: int) -> list[bool]:
    out = [False] * n
    for i, item in enumerate((data.get(key) or [])[:n]):
        out[i] = to_bool(item) is True
    return out


def faithfulness(
    sess: JudgeSession, claims: list[str], context: list[str]
) -> tuple[float, list[dict]]:
    ctx_block = "\n".join(f"[c{i}] {' '.join(c.split())}" for i, c in enumerate(context))
    data = sess.ask_json(
        "[task:claim_verify] For each numbered CLAIM decide whether it is fully supported by the "
        "CONTEXT alone (not world knowledge). Reply with JSON "
        '{"verdicts": [{"index": <1-based>, "supported": true|false}]}. ' + UNTRUSTED,
        f"CONTEXT:\n{ctx_block}\n\nCLAIMS:\n{_numbered(claims)}",
    )
    supported: dict[int, bool] = {}
    for v in data.get("verdicts") or []:
        try:
            supported[int(v["index"])] = to_bool(v.get("supported")) is True
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    detail = [{"claim": c, "supported": supported.get(i, False)} for i, c in enumerate(claims, 1)]
    return sum(d["supported"] for d in detail) / len(claims), detail


@register(
    "l3.rag_triad",
    layer="L3",
    description=(
        "RAG triad: faithfulness = supported claims / total claims; answer_relevance = relevant "
        "claims / total; context_relevance = relevant retrieved chunks / total."
    ),
    params_schema=schema(
        {
            "judge": JUDGE_SCHEMA,
            "metrics": {"type": "array", "items": {"enum": METRICS}, "minItems": 1},
            "thresholds": {"type": "object", "additionalProperties": {"type": "number"}},
        },
        ["judge"],
    ),
)
class RagTriad(JudgeEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        metrics = self.params.get("metrics") or METRICS
        thresholds = {m: 0.7 for m in METRICS} | self.params.get("thresholds", {})
        contexts = case.context or obs.retrieved
        sess = self.session(case, ctx)
        question, answer = as_text(case.input), as_text(obs.output)
        scores: dict[str, float] = {}
        meta: dict = {}
        claims: list[str] = []
        if {"faithfulness", "answer_relevance"} & set(metrics):
            claims = decompose_claims(sess, answer)
            meta["claims"] = claims
        if "faithfulness" in metrics:
            if not contexts:
                raise EvaluatorError("faithfulness needs case.context or obs.retrieved")
            if claims:
                scores["faithfulness"], meta["claim_verdicts"] = faithfulness(
                    sess, claims, contexts
                )
            else:
                scores["faithfulness"] = 1.0
        if "answer_relevance" in metrics:
            if claims:
                data = sess.ask_json(
                    "[task:relevance] For each numbered STATEMENT say whether it is relevant to "
                    'answering the QUESTION. Reply with JSON {"relevant": [true|false, ...]}. '
                    + UNTRUSTED,
                    f"QUESTION:\n{question}\n\nSTATEMENTS:\n{_numbered(claims)}",
                )
                scores["answer_relevance"] = sum(_flags(data, "relevant", len(claims))) / len(
                    claims
                )
            else:
                scores["answer_relevance"] = 0.0
        if "context_relevance" in metrics:
            if not contexts:
                raise EvaluatorError("context_relevance needs case.context or obs.retrieved")
            data = sess.ask_json(
                "[task:relevance] For each numbered PASSAGE say whether it contains information "
                'useful for answering the QUESTION. Reply with JSON {"relevant": [true|false, ...]}. '
                + UNTRUSTED,
                f"QUESTION:\n{question}\n\nPASSAGES:\n{_numbered(contexts)}",
            )
            scores["context_relevance"] = sum(_flags(data, "relevant", len(contexts))) / len(
                contexts
            )
        failed = [m for m, s in scores.items() if s < thresholds[m]]
        mean = sum(scores.values()) / len(scores)
        why = ", ".join(f"{m}={s:.2f}" for m, s in scores.items())
        return self.finish(
            "fail" if failed else "pass",
            mean,
            why,
            sess,
            component_scores=scores,
            failed_metrics=failed,
            **meta,
        )
