"""EvalPlane evaluation engine: pure library, no web or database imports."""

from .registry import build, list_types
from .types import (
    EvalCase,
    EvalContext,
    EvalResult,
    Evaluator,
    Message,
    Observation,
    ProviderRegistry,
)

__all__ = [
    "EvalCase",
    "EvalContext",
    "EvalResult",
    "Evaluator",
    "Message",
    "Observation",
    "ProviderRegistry",
    "build",
    "list_types",
]
__version__ = "0.1.0"
