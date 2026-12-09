"""trajectory: compare the tool-call sequence with a reference (five matching modes)."""

from __future__ import annotations

from typing import Any

from ..base import BaseEvaluator, EvaluatorError
from ..l1.tool_args import values_equal
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation

MODES = ["strict", "in_order", "any_order", "subset", "superset"]


def _norm_call(c: Any) -> dict:
    if isinstance(c, str):
        return {"tool": c, "args": {}}
    return {
        "tool": c.get("tool") or c.get("name"),
        "args": c.get("args") or c.get("arguments") or {},
    }


def _rule_for(rules: dict, default: str, tool: str) -> Any:
    return rules.get(tool, default)


def call_matches(actual: dict, expected: dict, rules: dict, default: str) -> bool:
    if actual["tool"] != expected["tool"]:
        return False
    rule = _rule_for(rules, default, expected["tool"])
    if rule == "ignore":
        return True
    if rule == "exact":
        return values_equal(actual["args"], expected["args"])
    if isinstance(rule, dict):  # per-arg rules: {"key": "exact"|"ignore", "*": default}
        star = rule.get("*", "ignore")
        for key in set(expected["args"]) | {
            k for k, v in rule.items() if k != "*" and v == "exact"
        }:
            if rule.get(key, star) == "exact" and not values_equal(
                actual["args"].get(key), expected["args"].get(key)
            ):
                return False
        return True
    raise EvaluatorError(f"bad arg rule for {expected['tool']}: {rule!r}")


def _lcs(a: list[dict], b: list[dict], match) -> int:
    dp = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            dp[i][j] = (
                dp[i - 1][j - 1] + 1
                if match(a[i - 1], b[j - 1])
                else max(dp[i - 1][j], dp[i][j - 1])
            )
    return dp[-1][-1]


def _greedy_matched(src: list[dict], pool: list[dict], match) -> int:
    pool = list(pool)
    n = 0
    for item in src:
        for cand in pool:
            if match(item, cand):
                pool.remove(cand)
                n += 1
                break
    return n


def compare_trajectory(
    actual: list[dict], expected: list[dict], mode: str, rules: dict, default: str
) -> tuple[bool, float, str]:
    """Returns (passed, score, explanation)."""

    def m(a: dict, e: dict) -> bool:
        return call_matches(a, e, rules, default)

    if mode == "strict":
        lcs = _lcs(actual, expected, m)
        ok = len(actual) == len(expected) and all(
            m(a, e) for a, e in zip(actual, expected, strict=True)
        )
        denom = max(len(actual), len(expected)) or 1
        return ok, 1.0 if ok else lcs / denom, "exact sequence" if ok else "sequence differs"
    if mode == "in_order":
        lcs = _lcs(actual, expected, m)
        ok = lcs == len(expected)
        return (
            ok,
            lcs / (len(expected) or 1),
            "reference is an in-order subsequence"
            if ok
            else (f"only {lcs}/{len(expected)} reference calls found in order"),
        )
    if mode == "any_order":
        got = _greedy_matched(expected, actual, m)
        ok = got == len(expected) == len(actual)
        denom = max(len(actual), len(expected)) or 1
        return (
            ok,
            1.0 if ok else got / denom,
            "same calls in any order" if ok else "call sets differ",
        )
    if mode == "superset":
        got = _greedy_matched(expected, actual, m)
        ok = got == len(expected)
        return (
            ok,
            got / (len(expected) or 1),
            "all reference calls present"
            if ok
            else (f"missing {len(expected) - got} reference call(s)"),
        )
    if mode == "subset":
        # every actual call must be allowed by the reference (no calls outside it)
        extra = [a["tool"] for a in actual if not any(m(a, e) for e in expected)]
        ok = not extra
        score = 1.0 if not actual else 1 - len(extra) / len(actual)
        return ok, score, "no calls outside the reference" if ok else f"unexpected calls: {extra}"
    raise EvaluatorError(f"unknown mode {mode!r}")


@register(
    "l4.trajectory",
    layer="L4",
    description=(
        "Compares obs.trajectory with the reference tool-call sequence. Modes: strict, in_order "
        "(reference is a subsequence), any_order (same multiset), subset (no calls outside the "
        "reference), superset (all reference calls present). Per-tool arg rules: exact|ignore, "
        "or a per-arg map."
    ),
    params_schema=schema(
        {
            "mode": {"enum": MODES},
            "expected": {"type": "array"},
            "arg_rules": {
                "type": "object",
                "additionalProperties": {
                    "oneOf": [
                        {"enum": ["exact", "ignore"]},
                        {"type": "object", "additionalProperties": {"enum": ["exact", "ignore"]}},
                    ]
                },
            },
            "default_arg_rule": {"enum": ["exact", "ignore"]},
        }
    ),
)
class Trajectory(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        expected_raw = self.params.get("expected", case.reference)
        if not isinstance(expected_raw, list):
            raise EvaluatorError("reference trajectory (list) required")
        expected = [_norm_call(c) for c in expected_raw]
        actual = [_norm_call(c) for c in obs.trajectory]
        mode = self.params.get("mode", "strict")
        ok, score, why = compare_trajectory(
            actual,
            expected,
            mode,
            self.params.get("arg_rules", {}),
            self.params.get("default_arg_rule", "ignore"),
        )
        return self.result(
            "pass" if ok else "fail",
            score,
            why,
            metadata={"mode": mode, "actual_tools": [a["tool"] for a in actual]},
        )
