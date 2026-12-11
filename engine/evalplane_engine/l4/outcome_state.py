"""outcome_state: deep compare obs.final_state against the reference state."""

from __future__ import annotations

from typing import Any

from ..base import BaseEvaluator, EvaluatorError
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation


def _ignored(path: str, key: str, ignore: set[str]) -> bool:
    return key in ignore or path in ignore


def diff_state(
    actual: Any,
    expected: Any,
    ignore: set[str] | None = None,
    *,
    subset: bool = False,
    tol: float = 0.0,
    exact_lists: bool = False,
    path: str = "",
) -> tuple[list[str], int]:
    """Return (differences, number of compared leaves). Dotted paths; list indices as ``[i]``."""
    ignore = ignore or set()
    if isinstance(expected, dict) and isinstance(actual, dict):
        diffs: list[str] = []
        leaves = 0
        for key, want in expected.items():
            sub = f"{path}.{key}" if path else str(key)
            if _ignored(sub, str(key), ignore):
                continue
            if key not in actual:
                diffs.append(f"{sub}: missing")
                leaves += 1
                continue
            d, n = diff_state(
                actual[key], want, ignore, subset=subset, tol=tol, exact_lists=exact_lists, path=sub
            )
            diffs += d
            leaves += n
        if not subset:
            for key in actual:
                sub = f"{path}.{key}" if path else str(key)
                if key not in expected and not _ignored(sub, str(key), ignore):
                    diffs.append(f"{sub}: unexpected")
                    leaves += 1
        return diffs, leaves
    if isinstance(expected, list) and isinstance(actual, list):
        diffs = []
        leaves = 0
        # in subset mode lists are prefix-compared unless exact_lists asks for an exact match
        loose = subset and not exact_lists
        if len(actual) != len(expected) and not loose:
            diffs.append(f"{path or '$'}: length {len(actual)} != {len(expected)}")
            leaves += 1
        for i, want in enumerate(expected):
            sub = f"{path}[{i}]"
            if i >= len(actual):
                if loose:
                    diffs.append(f"{sub}: missing")
                    leaves += 1
                continue
            d, n = diff_state(
                actual[i], want, ignore, subset=subset, tol=tol, exact_lists=exact_lists, path=sub
            )
            diffs += d
            leaves += n
        return diffs, leaves
    ok: bool
    if (
        isinstance(actual, (int, float))
        and isinstance(expected, (int, float))
        and not isinstance(actual, bool)
        and not isinstance(expected, bool)
    ):
        ok = abs(actual - expected) <= tol
    else:
        ok = type(actual) is type(expected) and actual == expected
    return ([] if ok else [f"{path or '$'}: {actual!r} != {expected!r}"]), 1


@register(
    "l4.outcome_state",
    layer="L4",
    description=(
        "Deep-compares obs.final_state with the expected state (params.expected or "
        "case.reference), with ignore-keys; score is the fraction of matching leaves. With "
        "subset=true, extra dict keys are allowed and lists are compared as subsets (an empty "
        "expected list matches any list); set exact_lists=true to require lists to match "
        "exactly (same elements, in order) even in subset mode."
    ),
    params_schema=schema(
        {
            "expected": {"type": "object"},
            "ignore_keys": {"type": "array", "items": {"type": "string"}},
            "subset": {"type": "boolean"},
            "exact_lists": {"type": "boolean"},
            "numeric_tolerance": {"type": "number", "minimum": 0},
        }
    ),
)
class OutcomeState(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        expected = self.params.get("expected", case.reference)
        if not isinstance(expected, dict):
            raise EvaluatorError("expected state (params.expected or dict reference) required")
        if obs.final_state is None:
            return self.result("fail", 0.0, "no final_state observed")
        diffs, leaves = diff_state(
            obs.final_state,
            expected,
            set(self.params.get("ignore_keys", [])),
            subset=self.params.get("subset", False),
            tol=self.params.get("numeric_tolerance", 0.0),
            exact_lists=self.params.get("exact_lists", False),
        )
        score = 1.0 if leaves == 0 else max(0.0, 1 - len(diffs) / leaves)
        ok = not diffs
        return self.result(
            "pass" if ok else "fail",
            score,
            "final state matches" if ok else "; ".join(diffs[:5]),
            metadata={"diffs": diffs[:50], "n_diffs": len(diffs)},
        )
