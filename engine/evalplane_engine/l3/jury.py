"""jury: multi-provider majority vote; needs >= 2 distinct judge families."""

from __future__ import annotations

from ..base import EvaluatorError, as_text
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation
from .binary import BINARY_PARAMS, judge_binary
from .common import JUDGE_SCHEMA, JudgeEvaluator, JudgeSession

_PARAMS = {k: v for k, v in BINARY_PARAMS.items() if k != "judge"}
_PARAMS["judges"] = {"type": "array", "items": JUDGE_SCHEMA, "minItems": 2}


@register(
    "l3.jury",
    layer="L3",
    description=(
        "Panel of binary judges from at least two distinct model families; majority of pass "
        "votes wins (ties fail)."
    ),
    params_schema=schema(_PARAMS, ["judges", "rubric"]),
)
class Jury(JudgeEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        sessions: list[JudgeSession] = [
            self.session(case, ctx, spec) for spec in self.params["judges"]
        ]
        families = {s.family for s in sessions}
        if len(families) < 2:
            raise EvaluatorError(f"jury needs >= 2 distinct judge families, got {sorted(families)}")
        text = as_text(obs.output)
        votes: list[dict] = []
        for sess in sessions:
            try:
                passed, reasoning, _ = judge_binary(self.params, case, text, sess)
                votes.append(
                    {
                        "family": sess.family,
                        "vote": "pass" if passed else "fail",
                        "reasoning": reasoning[:300],
                    }
                )
            except EvaluatorError as exc:
                votes.append({"family": sess.family, "vote": "error", "reasoning": str(exc)})
        valid = [v for v in votes if v["vote"] != "error"]
        cost = sum(s.cost_usd for s in sessions)
        latency = sum(s.latency_ms for s in sessions)
        meta = {
            "votes": votes,
            "families": sorted(families),
            "judge_calls": sum(s.calls for s in sessions),
        }
        if len(valid) * 2 <= len(votes):
            return self.result(
                "error",
                None,
                "majority of jurors failed to return a verdict",
                cost_usd=cost,
                latency_ms=latency,
                metadata=meta,
            )
        passes = sum(v["vote"] == "pass" for v in valid)
        ok = passes * 2 > len(valid)
        return self.result(
            "pass" if ok else "fail",
            passes / len(valid),
            f"{passes}/{len(valid)} jurors pass",
            cost_usd=cost,
            latency_ms=latency,
            metadata=meta,
        )
