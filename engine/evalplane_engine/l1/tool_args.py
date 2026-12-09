"""tool_args: exact match on configured keys, free-text keys ignored."""

from __future__ import annotations

from typing import Any

from ..base import BaseEvaluator
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation


def values_equal(a: Any, b: Any, tol: float = 0.0) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= tol
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(values_equal(a[k], b[k], tol) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(values_equal(x, y, tol) for x, y in zip(a, b, strict=True))
    return a == b


def args_match(
    actual: dict, expected: dict, exact_keys: list[str] | None, ignore_keys: list[str], tol: float
) -> tuple[bool, list[str]]:
    keys = exact_keys if exact_keys else [k for k in expected if k not in ignore_keys]
    keys = [k for k in keys if k not in ignore_keys]
    bad = [k for k in keys if k not in actual or not values_equal(actual[k], expected.get(k), tol)]
    return not bad, bad


@register(
    "l1.tool_args",
    layer="L1",
    description=(
        "Tool-call arguments must match expected calls exactly on configured keys "
        "(IDs, amounts); free-text keys are ignored."
    ),
    params_schema=schema(
        {
            "expected_calls": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"tool": {"type": "string"}, "args": {"type": "object"}},
                    "required": ["tool"],
                },
            },
            "exact_keys": {"type": "array", "items": {"type": "string"}},
            "ignore_keys": {"type": "array", "items": {"type": "string"}},
            "numeric_tolerance": {"type": "number", "minimum": 0},
        },
    ),
)
class ToolArgs(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        p = self.params
        expected = p.get("expected_calls") or case.reference
        if not isinstance(expected, list) or not expected:
            return self.result("error", None, "no expected_calls (params or case.reference list)")
        exact = p.get("exact_keys")
        ignore = p.get("ignore_keys", [])
        tol = p.get("numeric_tolerance", 0.0)
        remaining = list(obs.trajectory)
        problems: list[str] = []
        matched = 0
        for exp in expected:
            cands = [c for c in remaining if c.get("tool") == exp["tool"]]
            if not cands:
                problems.append(f"{exp['tool']}: not called")
                continue
            best: tuple[dict, list[str]] | None = None
            for cand in cands:
                ok, bad = args_match(
                    cand.get("args") or {}, exp.get("args") or {}, exact, ignore, tol
                )
                if ok:
                    best = (cand, [])
                    break
                if best is None or len(bad) < len(best[1]):
                    best = (cand, bad)
            assert best is not None
            if best[1]:
                problems.append(f"{exp['tool']}: arg mismatch on {best[1]}")
            else:
                matched += 1
                remaining.remove(best[0])
        ok = not problems
        return self.result(
            "pass" if ok else "fail",
            matched / len(expected),
            "all tool arguments match" if ok else "; ".join(problems),
            metadata={"matched": matched, "expected": len(expected)},
        )
