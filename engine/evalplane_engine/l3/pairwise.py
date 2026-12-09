"""pairwise_swap: both orders judged; a win counts only if both agree, else tie."""

from __future__ import annotations

from ..base import EvaluatorError, as_text
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation
from .common import JUDGE_SCHEMA, UNTRUSTED, JudgeEvaluator, JudgeSession

SYSTEM = (
    "[task:pairwise] You compare two candidate answers, A and B, to the same INPUT using the "
    "CRITERIA. Do not prefer an answer for its position or length. Write `reasoning` first, then "
    'the `winner`. Reply with JSON: {"reasoning": "...", "winner": "A"|"B"|"tie"}.\n'
    "CRITERIA:\n%s\n" + UNTRUSTED
)


def _ask_winner(sess: JudgeSession, criteria: str, question: str, a: str, b: str) -> str:
    user = (
        f"<INPUT>\n{question}\n</INPUT>\n\n<ANSWER_A>\n{a}\n</ANSWER_A>\n\n"
        f"<ANSWER_B>\n{b}\n</ANSWER_B>"
    )
    data = sess.ask_json(SYSTEM % criteria, user)
    w = str(data.get("winner", "")).strip().upper()
    if w in {"A", "B"}:
        return w
    if w in {"TIE", "DRAW", "EQUAL"}:
        return "tie"
    raise EvaluatorError(f"invalid winner: {data.get('winner')!r}")


def pairwise_outcome(
    sess: JudgeSession, criteria: str, question: str, cand: str, base: str
) -> dict:
    first = _ask_winner(sess, criteria, question, cand, base)  # candidate in position A
    second = _ask_winner(sess, criteria, question, base, cand)  # candidate in position B
    first_c = {"A": "cand", "B": "base", "tie": "tie"}[first]
    second_c = {"A": "base", "B": "cand", "tie": "tie"}[second]
    consistent = first_c == second_c
    outcome = {"cand": "win", "base": "loss"}.get(first_c, "tie") if consistent else "tie"
    return {"outcome": outcome, "consistent": consistent, "order1": first_c, "order2": second_c}


@register(
    "l3.pairwise_swap",
    layer="L3",
    description=(
        "Pairwise comparison of output vs a baseline answer, judged in both orders; a win or "
        "loss is recorded only when both orders agree, otherwise tie."
    ),
    params_schema=schema(
        {
            "judge": JUDGE_SCHEMA,
            "criteria": {"type": "string"},
            "baseline": {"enum": ["metadata", "reference"]},
            "tie_is_fail": {"type": "boolean"},
        },
        ["judge", "criteria"],
    ),
)
class PairwiseSwap(JudgeEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        src = self.params.get("baseline", "metadata")
        base = case.metadata.get("baseline_output") if src == "metadata" else case.reference
        if base is None:
            raise EvaluatorError("no baseline answer (metadata.baseline_output or reference)")
        sess = self.session(case, ctx)
        res = pairwise_outcome(
            sess, self.params["criteria"], as_text(case.input), as_text(obs.output), as_text(base)
        )
        score = {"win": 1.0, "tie": 0.5, "loss": 0.0}[res["outcome"]]
        bad = res["outcome"] == "loss" or (
            res["outcome"] == "tie" and self.params.get("tie_is_fail")
        )
        return self.finish(
            "fail" if bad else "pass",
            score,
            f"outcome={res['outcome']}",
            sess,
            swap_consistent=res["consistent"],
            **res,
        )
