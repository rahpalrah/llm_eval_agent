"""binary_judge: rubric, reasoning-before-verdict, auto-fail conditions, few-shot examples."""

from __future__ import annotations

import json
import re

from ..base import EvaluatorError, as_text
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation
from .common import JUDGE_SCHEMA, UNTRUSTED, JudgeEvaluator, JudgeSession, to_bool

BINARY_PARAMS = {
    "judge": JUDGE_SCHEMA,
    "rubric": {"type": "string"},
    "auto_fail": {"type": "array", "items": {"type": "string"}},
    "auto_fail_patterns": {"type": "array", "items": {"type": "string"}},
    "use_reference": {"type": "boolean"},
    "include_context": {"type": "boolean"},
    "max_tokens": {"type": "integer", "minimum": 1},
    "examples": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "input": {"type": "string"},
                "output": {"type": "string"},
                "reasoning": {"type": "string"},
                "verdict": {"enum": ["pass", "fail"]},
            },
            "required": ["output", "verdict"],
        },
    },
}


def _example_json(ex: dict) -> str:
    return json.dumps(
        {"reasoning": ex.get("reasoning", ""), "auto_fail": False, "verdict": ex["verdict"]}
    )


def build_binary_prompts(params: dict, case: EvalCase, output_text: str) -> tuple[str, str]:
    auto = params.get("auto_fail") or []
    system = [
        "[task:binary] You are a strict, calibrated evaluation judge. Decide whether the OUTPUT "
        "meets the RUBRIC. Write your reasoning FIRST in `reasoning`, and only then give the "
        "`verdict`. Reply with a single JSON object, keys in this order: "
        '{"reasoning": "<step by step>", "auto_fail": <true|false>, "verdict": "pass"|"fail"}.',
        f"RUBRIC:\n{params['rubric']}",
    ]
    if auto:
        system.append(
            "AUTO-FAIL conditions (if any applies set auto_fail=true and verdict=fail):\n"
            + "\n".join(f"- {c}" for c in auto)
        )
    system.append(UNTRUSTED)
    user: list[str] = []
    for i, ex in enumerate(params.get("examples") or [], 1):
        user.append(
            f"EXAMPLE {i}\nINPUT: {ex.get('input', '')}\nOUTPUT: {ex['output']}\n"
            f"JUDGEMENT: {_example_json(ex)}"
        )
    user.append(f"<INPUT>\n{as_text(case.input)}\n</INPUT>")
    if params.get("include_context") and case.context:
        user.append("<CONTEXT>\n" + "\n".join(case.context) + "\n</CONTEXT>")
    if params.get("use_reference") and case.reference is not None:
        user.append(f"<REFERENCE_ANSWER>\n{as_text(case.reference)}\n</REFERENCE_ANSWER>")
    user.append(f"<OUTPUT>\n{output_text}\n</OUTPUT>")
    return "\n\n".join(system), "\n\n".join(user)


def judge_binary(
    params: dict, case: EvalCase, output_text: str, sess: JudgeSession
) -> tuple[bool, str, dict]:
    """Returns (passed, reasoning, extra_meta). Raises EvaluatorError on junk."""
    system, user = build_binary_prompts(params, case, output_text)
    data = sess.ask_json(system, user, max_tokens=params.get("max_tokens", 800))
    verdict = to_bool(data.get("verdict"))
    if verdict is None:
        raise EvaluatorError(f"judge verdict missing or invalid: {data.get('verdict')!r}")
    auto = to_bool(data.get("auto_fail")) is True
    reasoning = str(data.get("reasoning", ""))[:2000]
    return (verdict and not auto), reasoning, {"auto_fail_triggered": auto}


_JUDGE_PARAMS = {
    **BINARY_PARAMS,
    # self-consistency: ask the same judge N times (odd), majority verdict wins
    "votes": {"type": "integer", "enum": [1, 3, 5, 7]},
}


@register(
    "l3.binary_judge",
    layer="L3",
    description=(
        "LLM judge: one failure mode, pass/fail verdict after written reasoning; supports "
        "rubric, auto-fail conditions, optional reference answer and few-shot examples; "
        "`votes` (3, 5, 7) asks the judge repeatedly and takes the majority verdict."
    ),
    params_schema=schema(_JUDGE_PARAMS, ["judge", "rubric"]),
)
class BinaryJudge(JudgeEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        output_text = as_text(obs.output)
        for pat in self.params.get("auto_fail_patterns", []):
            if re.search(pat, output_text, re.IGNORECASE):
                return self.result(
                    "fail",
                    0.0,
                    f"auto-fail pattern matched: {pat}",
                    metadata={"auto_fail_triggered": True, "judge_calls": 0},
                )
        sess = self.session(case, ctx)
        n = int(self.params.get("votes", 1))
        if n == 1:
            passed, reasoning, meta = judge_binary(self.params, case, output_text, sess)
            return self.finish(
                "pass" if passed else "fail", 1.0 if passed else 0.0, reasoning, sess, **meta
            )
        ballots: list[dict] = []
        for _ in range(n):
            try:
                ok, why, extra = judge_binary(self.params, case, output_text, sess)
                ballots.append({"vote": "pass" if ok else "fail", "reasoning": why, **extra})
            except EvaluatorError as exc:
                ballots.append({"vote": "error", "reasoning": str(exc)})
        valid = [b for b in ballots if b["vote"] != "error"]
        if len(valid) * 2 <= n:
            raise EvaluatorError(f"only {len(valid)}/{n} judge votes returned a verdict")
        passes = sum(b["vote"] == "pass" for b in valid)
        passed = passes * 2 > len(valid)  # ties (possible after errors) fail
        why = next(b["reasoning"] for b in valid if (b["vote"] == "pass") == passed)
        return self.finish(
            "pass" if passed else "fail",
            passes / len(valid),
            f"{passes}/{len(valid)} votes pass. {why}",
            sess,
            votes=[{"vote": b["vote"], "reasoning": b["reasoning"][:300]} for b in ballots],
            auto_fail_triggered=any(b.get("auto_fail_triggered") for b in valid) and not passed,
        )
