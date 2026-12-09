from __future__ import annotations

import pytest

from evalplane_engine.l3.providers.stub import StubProvider
from evalplane_engine.types import EvalCase, EvalContext, Observation, ProviderRegistry

JUDGE_A = {"provider": "judge_a"}  # family: anthropic
JUDGE_B = {"provider": "judge_b"}  # family: openai


def make_ctx(**providers: StubProvider) -> EvalContext:
    reg = ProviderRegistry(factory=lambda name: (_ for _ in ()).throw(KeyError(name)))
    for name, prov in providers.items():
        reg.register(name, prov)
    return EvalContext(providers=reg)


@pytest.fixture
def ctx() -> EvalContext:
    return make_ctx(
        judge_a=StubProvider(family="anthropic"),
        judge_b=StubProvider(family="openai"),
        embedder=StubProvider(family="openai"),
    )


@pytest.fixture
def case() -> EvalCase:
    return EvalCase(id="c1", input="What is the capital of France?", reference="Paris")


@pytest.fixture
def obs() -> Observation:
    return Observation(output="The capital of France is Paris.")
