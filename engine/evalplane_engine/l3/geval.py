"""G-Eval: evaluation steps + probability-weighted score (logprobs) or mean of n samples."""

from __future__ import annotations

import math
import re

from ..base import EvaluatorError, as_text
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation
from .common import JUDGE_SCHEMA, UNTRUSTED, JudgeEvaluator, JudgeSession

_SCORE_KEY = re.compile(r"\"score\"\s*:\s*$")


def weighted_score_from_logprobs(logprobs: list[dict], lo: int, hi: int) -> float | None:
    """Probability-weighted score over the digit token that follows ``"score":``."""
    text = ""
    for tok in logprobs:
        if not tok.get("token", "").strip():
            text += tok.get("token", "")
            continue
        if _SCORE_KEY.search(text.rstrip()):
            cands: dict[int, float] = {}
            alts = tok.get("top_logprobs") or [{"token": tok.get("token", ""), "logprob": 0.0}]
            for alt in alts:
                t = alt["token"].strip()
                if t.isdigit() and lo <= int(t) <= hi:
                    cands[int(t)] = cands.get(int(t), 0.0) + math.exp(alt["logprob"])
            total = sum(cands.values())
            return sum(s * p for s, p in cands.items()) / total if total > 0 else None
        text += tok.get("token", "")
    return None


def _system(criteria: str, steps: list[str], lo: int, hi: int) -> str:
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
    return (
        f"[task:geval] You are an evaluator. CRITERIA:\n{criteria}\n\n"
        f"EVALUATION STEPS:\n{numbered}\n\n"
        f"Follow the steps, then rate the OUTPUT with an integer from {lo} to {hi}. Reply with "
        'JSON: {"reasoning": "...", "score": <integer>}. ' + UNTRUSTED
    )


@register(
    "l3.geval",
    layer="L3",
    description=(
        "G-Eval: criteria expanded into evaluation steps; score is probability-weighted over "
        "score-token logprobs when the provider returns them, else the mean of n samples."
    ),
    params_schema=schema(
        {
            "judge": JUDGE_SCHEMA,
            "criteria": {"type": "string"},
            "evaluation_steps": {"type": "array", "items": {"type": "string"}},
            "scale": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
            "n_samples": {"type": "integer", "minimum": 1, "maximum": 20},
            "temperature": {"type": "number"},
            "pass_threshold": {"type": "number", "minimum": 0, "maximum": 1},
        },
        ["judge", "criteria"],
    ),
)
class GEval(JudgeEvaluator):
    def _steps(self, sess: JudgeSession) -> list[str]:
        given = self.params.get("evaluation_steps")
        if given:
            return given
        data = sess.ask_json(
            "[task:geval_steps] Break the CRITERIA into 3-6 concrete evaluation steps. "
            'Reply with JSON {"steps": ["..."]}.',
            self.params["criteria"],
        )
        steps = [str(s) for s in data.get("steps", []) if str(s).strip()]
        if not steps:
            raise EvaluatorError("judge produced no evaluation steps")
        return steps

    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        lo, hi = self.params.get("scale", [1, 5])
        if hi <= lo:
            raise EvaluatorError("scale must be [min, max] with max > min")
        sess = self.session(case, ctx)
        steps = self._steps(sess)
        system = _system(self.params["criteria"], steps, lo, hi)
        user = f"<INPUT>\n{as_text(case.input)}\n</INPUT>\n\n<OUTPUT>\n{as_text(obs.output)}\n</OUTPUT>"
        first = sess.ask_json(system, user, logprobs=True)
        weighted = weighted_score_from_logprobs(first["_raw"].get("logprobs") or [], lo, hi)
        samples: list[float] = []
        if weighted is not None:
            method, raw = "logprobs", weighted
        else:
            method = "mean_samples"
            if isinstance(first.get("score"), (int, float)):
                samples.append(float(first["score"]))
            n = self.params.get("n_samples", 3)
            temp = self.params.get("temperature", 0.7)
            attempts = 0
            while len(samples) < n and attempts < 2 * n:
                attempts += 1
                d = sess.ask_json(system, user, temperature=temp)
                if isinstance(d.get("score"), (int, float)):
                    samples.append(float(d["score"]))
            if not samples:
                raise EvaluatorError("judge returned no numeric scores")
            raw = sum(samples) / len(samples)
        raw = min(max(raw, lo), hi)
        norm = (raw - lo) / (hi - lo)
        ok = norm >= self.params.get("pass_threshold", 0.6)
        return self.finish(
            "pass" if ok else "fail",
            norm,
            f"raw score {raw:.2f} on {lo}-{hi}",
            sess,
            raw_score=raw,
            method=method,
            samples=samples,
            steps=steps,
        )
