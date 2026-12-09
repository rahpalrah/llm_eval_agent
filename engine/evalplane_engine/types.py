"""Core dataclasses shared by every evaluator (the engine contract)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Label = Literal["pass", "fail", "error", "skip"]
Layer = Literal["L1", "L2", "L3", "L4", "L5", "L6"]


@dataclass
class Message:
    role: str
    content: str
    tool_calls: list[dict] = field(default_factory=list)


@dataclass
class EvalCase:
    """One dataset item."""

    id: str
    input: Any
    reference: Any = None
    context: list[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


@dataclass
class Observation:
    """What the system under test produced."""

    output: Any
    trajectory: list[dict] = field(default_factory=list)
    retrieved: list[str] = field(default_factory=list)
    final_state: dict | None = None
    usage: dict = field(default_factory=dict)
    transcript: list[Message] = field(default_factory=list)
    trace_id: str | None = None
    span_id: str | None = None


@dataclass
class EvalResult:
    evaluator: str
    evaluator_version: str
    layer: Layer
    label: Label
    score: float | None = None
    explanation: str = ""
    gating: bool = True
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    metadata: dict = field(default_factory=dict)


class ProviderRegistry:
    """Resolves judge/embedding providers by name.

    Providers are registered explicitly (tests, API start-up) or created lazily from the
    environment through ``factory`` (defaults to ``providers.create_provider``).
    """

    def __init__(self, factory: Callable[[str], Any] | None = None) -> None:
        self._providers: dict[str, Any] = {}
        self._factory = factory

    def register(self, name: str, provider: Any) -> None:
        self._providers[name] = provider

    def get(self, name: str) -> Any:
        if name in self._providers:
            return self._providers[name]
        factory = self._factory
        if factory is None:
            from .l3.providers import create_provider

            factory = create_provider
        provider = factory(name)
        self._providers[name] = provider
        return provider

    def names(self) -> list[str]:
        return sorted(self._providers)


@dataclass
class EvalContext:
    providers: ProviderRegistry
    rng_seed: int = 0
    timeout_s: float = 60.0
    # Additive to the contract: run-level SUT family (case.metadata["sut_family"] wins).
    sut_family: str | None = None


class Evaluator(Protocol):
    name: str
    version: str
    layer: Layer
    deterministic: bool

    def evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult: ...
