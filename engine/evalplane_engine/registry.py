"""Evaluator registry: ``build(spec)`` and ``list_types()``."""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any

import jsonschema

from .base import BaseEvaluator


class UnknownEvaluatorType(ValueError):
    pass


class InvalidParams(ValueError):
    pass


@dataclass
class _Entry:
    type: str
    layer: str
    description: str
    params_schema: dict
    cls: type[BaseEvaluator]


_REGISTRY: dict[str, _Entry] = {}
_MODULES = [
    "evalplane_engine.l1",
    "evalplane_engine.l2",
    "evalplane_engine.l3",
    "evalplane_engine.l4",
]
_loaded = False


def register(type_: str, *, layer: str, description: str, params_schema: dict):
    """Class decorator registering an evaluator type."""

    def deco(cls: type[BaseEvaluator]) -> type[BaseEvaluator]:
        cls.type = type_
        cls.layer = layer  # type: ignore[assignment]
        _REGISTRY[type_] = _Entry(type_, layer, description, params_schema, cls)
        return cls

    return deco


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    for mod in _MODULES:
        importlib.import_module(mod)


# Optional on every evaluator: run it only on items whose case.metadata matches, else record
# `skip` (e.g. {"cluster": ["rag_qa"]}). Skips are dropped from gate aggregates and judge cost.
APPLIES_TO = {
    "type": "object",
    "minProperties": 1,
    "additionalProperties": {
        "type": "array",
        "minItems": 1,
        "items": {"type": ["string", "number", "boolean"]},
    },
}


def schema(properties: dict[str, Any] | None = None, required: list[str] | None = None) -> dict:
    out: dict[str, Any] = {
        "type": "object",
        "properties": {**(properties or {}), "applies_to": APPLIES_TO},
        "additionalProperties": False,
    }
    if required:
        out["required"] = required
    return out


def list_types() -> list[dict]:
    _load()
    return [
        {
            "type": e.type,
            "layer": e.layer,
            "params_schema": e.params_schema,
            "description": e.description,
        }
        for e in sorted(_REGISTRY.values(), key=lambda e: e.type)
    ]


def build(spec: dict) -> BaseEvaluator:
    """Build an evaluator from ``{"type", "name", "params", "version"?, "gating"?}``."""
    _load()
    type_ = spec.get("type")
    entry = _REGISTRY.get(type_ or "")
    if entry is None:
        raise UnknownEvaluatorType(f"unknown evaluator type: {type_!r}")
    params = spec.get("params") or {}
    try:
        jsonschema.validate(params, entry.params_schema)
    except jsonschema.ValidationError as exc:
        raise InvalidParams(f"invalid params for {type_}: {exc.message}") from exc
    return entry.cls(
        name=spec.get("name") or type_,
        params=params,
        version=str(spec.get("version", "1")),
        gating=spec.get("gating"),
    )
