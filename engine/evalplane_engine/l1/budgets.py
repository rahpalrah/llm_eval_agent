"""Budgets from obs.usage: tokens, cost_usd, latency_ms, steps."""

from __future__ import annotations

from ..base import BaseEvaluator
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation

_LIMITS = {
    "max_tokens": ("tokens", "tokens"),
    "max_cost_usd": ("cost_usd", "cost_usd"),
    "max_latency_ms": ("latency_ms", "latency_ms"),
    "max_steps": ("steps", "steps"),
}


def observed_usage(usage: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    tokens = usage.get("total_tokens")
    if tokens is None and ("input_tokens" in usage or "output_tokens" in usage):
        tokens = (usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0)
    if tokens is not None:
        out["tokens"] = float(tokens)
    for key in ("cost_usd", "latency_ms", "steps"):
        if usage.get(key) is not None:
            out[key] = float(usage[key])
    return out


@register(
    "l1.budgets",
    layer="L1",
    description="Run stays within token, cost, latency and step budgets from obs.usage.",
    params_schema=schema({k: {"type": "number", "minimum": 0} for k in _LIMITS}),
)
class Budgets(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        seen = observed_usage(obs.usage)
        violations: list[str] = []
        checked: dict[str, dict] = {}
        for param, (usage_key, label) in _LIMITS.items():
            if param not in self.params:
                continue
            limit = self.params[param]
            if usage_key not in seen:
                checked[label] = {"limit": limit, "observed": None}
                continue
            checked[label] = {"limit": limit, "observed": seen[usage_key]}
            if seen[usage_key] > limit:
                violations.append(f"{label} {seen[usage_key]:g} > {limit:g}")
        if not any(v["observed"] is not None for v in checked.values()):
            return self.result("skip", None, "no budgeted usage fields present", metadata=checked)
        ok = not violations
        return self.result(
            "pass" if ok else "fail",
            1.0 if ok else 0.0,
            "within budget" if ok else "; ".join(violations),
            metadata=checked,
        )
