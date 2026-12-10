"""Shared evaluator base class: timing, never-raise wrapper, text helpers."""

from __future__ import annotations

import json
import time
from typing import Any, ClassVar

from .types import EvalCase, EvalContext, EvalResult, Layer, Observation


def as_text(value: Any) -> str:
    """Render any case input/output as text for matching and prompting."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(hasattr(m, "role") for m in value):
        return "\n".join(f"{m.role}: {m.content}" for m in value)
    try:
        return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)


class EvaluatorError(Exception):
    """Raised inside evaluators for configuration/runtime problems; becomes label=error."""


class BaseEvaluator:
    type: ClassVar[str] = ""
    layer: ClassVar[Layer] = "L1"
    deterministic: ClassVar[bool] = True
    default_gating: ClassVar[bool] = True

    def __init__(
        self,
        name: str | None = None,
        params: dict | None = None,
        version: str = "1",
        gating: bool | None = None,
    ) -> None:
        self.name = name or self.type
        self.params: dict = dict(params or {})
        self.version = str(version)
        self.gating = self.default_gating if gating is None else gating
        if self.layer == "L2":
            self.gating = False

    # -- subclass hook -------------------------------------------------------------------
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        raise NotImplementedError

    # -- helpers -------------------------------------------------------------------------
    def result(self, label: str, score: float | None = None, explanation: str = "", **kw: Any):
        return EvalResult(
            evaluator=self.name,
            evaluator_version=self.version,
            layer=self.layer,
            label=label,  # type: ignore[arg-type]
            score=score,
            explanation=explanation,
            gating=self.gating,
            **kw,
        )

    def text_of(self, case: EvalCase, obs: Observation) -> str:
        target = self.params.get("target", "output")
        if target == "input":
            return as_text(case.input)
        return as_text(obs.output)

    def applies(self, case: EvalCase) -> bool:
        """params.applies_to = {metadata_key: [allowed values]}; every key must match."""
        rules = self.params.get("applies_to") or {}
        return all(case.metadata.get(k) in allowed for k, allowed in rules.items())

    # -- public --------------------------------------------------------------------------
    def evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        start = time.perf_counter()
        if not self.applies(case):
            return self.result("skip", None, f"not applicable: {self.params['applies_to']}")
        try:
            res = self._evaluate(case, obs, ctx)
        except Exception as exc:  # noqa: BLE001 - contract: evaluators never raise
            res = self.result("error", None, f"{type(exc).__name__}: {exc}")
        if not res.latency_ms:
            res.latency_ms = (time.perf_counter() - start) * 1000.0
        if self.layer == "L2":
            res.gating = False
        return res
