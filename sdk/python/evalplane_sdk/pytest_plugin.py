"""pytest plugin (auto-registered). Provides fixtures `evalplane_client` and `evalplane_gate`.

Configure via EVALPLANE_API_URL / EVALPLANE_API_KEY. Tests skip when no key is set.
"""

import pytest

from .client import EvalPlane
from .gate import assert_gate, run_and_gate


@pytest.fixture(scope="session")
def evalplane_client():
    import os

    if not os.environ.get("EVALPLANE_API_KEY"):
        pytest.skip("EVALPLANE_API_KEY not set")
    with EvalPlane() as c:
        yield c


@pytest.fixture
def evalplane_gate(evalplane_client):
    """Callable: evalplane_gate(dataset=..., observations_fn=..., policy=..., evaluator_ids=[...]) -> decision;
    fails the test with a readable table if the gate does not pass."""

    def _run(**kwargs):
        return assert_gate(client=evalplane_client, **kwargs)

    return _run


__all__ = ["assert_gate", "run_and_gate"]
