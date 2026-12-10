"""The only place the API touches evalplane_engine. Imports are lazy so the API can boot without it."""

from __future__ import annotations

import concurrent.futures
import time
from dataclasses import asdict
from typing import Any

LAYER_ORDER = {"L1": 1, "L2": 2, "L3": 3, "L4": 4, "L5": 5, "L6": 6}


class EngineUnavailable(RuntimeError):
    pass


def _engine():
    try:
        import evalplane_engine
    except ImportError as exc:  # pragma: no cover - environment problem
        raise EngineUnavailable(
            "evalplane_engine is not installed (pip install -e ../engine)"
        ) from exc
    return evalplane_engine


def engine_available() -> bool:
    try:
        _engine()
        return True
    except EngineUnavailable:
        return False


def list_types() -> list[dict]:
    return _engine().registry.list_types()


class BuildError(ValueError):
    pass


def build(spec: dict):
    eng = _engine()
    try:
        return eng.registry.build(spec)
    except (ValueError, TypeError, KeyError) as exc:
        raise BuildError(str(exc)) from exc


def spec_from_row(row: dict) -> dict:
    return {
        "type": row["type"],
        "name": row["name"],
        "params": row["params"] or {},
        "version": row["version"],
    }


def to_messages(value: Any) -> Any:
    """list[dict{role,content}] -> list[Message]; anything else untouched."""
    eng = _engine()
    if (
        isinstance(value, list)
        and value
        and all(isinstance(m, dict) and "role" in m for m in value)
    ):
        return [
            eng.types.Message(
                role=str(m["role"]),
                content=_text(m.get("content")),
                tool_calls=list(m.get("tool_calls") or []),
            )
            for m in value
        ]
    return value


def _text(content: Any) -> str:
    if content is None:
        return ""
    return content if isinstance(content, str) else __import__("json").dumps(content, default=str)


def make_case(case: dict, sut_family: str | None = None):
    eng = _engine()
    meta = dict(case.get("metadata") or {})
    if sut_family and "sut_family" not in meta:
        meta["sut_family"] = sut_family
    return eng.types.EvalCase(
        id=str(case.get("id") or case.get("external_id") or "case"),
        input=to_messages(case.get("input")),
        reference=case.get("reference"),
        context=[c if isinstance(c, str) else _text(c) for c in (case.get("context") or [])],
        metadata=meta,
    )


def make_observation(obs: dict):
    eng = _engine()
    obs = obs or {}
    return eng.types.Observation(
        output=obs.get("output"),
        trajectory=list(obs.get("trajectory") or []),
        retrieved=[r if isinstance(r, str) else _text(r) for r in (obs.get("retrieved") or [])],
        final_state=obs.get("final_state"),
        usage=dict(obs.get("usage") or {}),
        transcript=to_messages(list(obs.get("transcript") or [])) or [],
        trace_id=obs.get("trace_id"),
        span_id=obs.get("span_id"),
    )


_providers = None


def _provider_factory(name: str):
    """Engine default factory, except Azure OpenAI gets the cluster-wide Postgres limiter."""
    from evalplane_engine.l3.providers import create_provider

    provider = create_provider(name)
    if name == "azure_openai":
        from app.ratelimit import build_azure_limiter

        limiter = build_azure_limiter(provider.max_wait_s)
        if limiter is not None:
            provider.limiter = limiter
    return provider


def make_context(sut_family: str | None = None, timeout_s: float = 60.0, seed: int = 0):
    global _providers
    eng = _engine()
    if _providers is None:
        _providers = eng.types.ProviderRegistry(factory=_provider_factory)
    return eng.types.EvalContext(
        providers=_providers, rng_seed=seed, timeout_s=timeout_s, sut_family=sut_family
    )


def register_provider(name: str, provider: Any) -> None:
    """Hook for tests and embedders: make a provider resolvable by name."""
    global _providers
    eng = _engine()
    if _providers is None:
        _providers = eng.types.ProviderRegistry(factory=_provider_factory)
    _providers.register(name, provider)


def result_dict(res) -> dict:
    d = asdict(res)
    d["score"] = None if d.get("score") is None else float(d["score"])
    return d


def safe_evaluate(ev, case, obs, ctx):
    """Evaluators never raise per contract; guard anyway."""
    eng = _engine()
    t0 = time.perf_counter()
    try:
        return ev.evaluate(case, obs, ctx)
    except Exception as exc:  # noqa: BLE001
        return eng.types.EvalResult(
            evaluator=getattr(ev, "name", "?"),
            evaluator_version=str(getattr(ev, "version", "?")),
            layer=getattr(ev, "layer", "L1"),
            label="error",
            explanation=f"{type(exc).__name__}: {exc}",
            latency_ms=(time.perf_counter() - t0) * 1000,
        )


def run_cascade(
    entries: list[tuple[dict, Any]],
    case,
    obs,
    ctx,
    short_circuit: bool = True,
    budget_ms: float | None = None,
) -> list[tuple[dict, dict]]:
    """entries: [(evaluator_row, built_evaluator)]. Returns [(row, result_dict)] in L1->L4 order.

    A gating L1 `fail` with short_circuit records `skip` for all later layers. A gating result is one
    the evaluator flags gating AND whose row status is `gating`.
    """
    ordered = sorted(entries, key=lambda e: (LAYER_ORDER.get(e[0]["layer"], 9), e[0]["name"]))
    out: list[tuple[dict, dict]] = []
    tripped: str | None = None
    deadline = None if budget_ms is None else time.perf_counter() + budget_ms / 1000.0
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1) if budget_ms is not None else None
    try:
        for row, ev in ordered:
            if tripped and row["layer"] != "L1":
                out.append(
                    (
                        row,
                        _skip(row, ev, f"short-circuited: gating L1 evaluator '{tripped}' failed"),
                    )
                )
                continue
            if pool is not None:
                remaining = max(0.0, deadline - time.perf_counter())
                fut = pool.submit(safe_evaluate, ev, case, obs, ctx)
                try:
                    res = result_dict(fut.result(timeout=remaining))
                except concurrent.futures.TimeoutError:
                    res = _error(row, ev, f"guardrail budget of {budget_ms:.0f} ms exceeded")
            else:
                res = result_dict(safe_evaluate(ev, case, obs, ctx))
            if row["layer"] == "L2":
                res["gating"] = False
            res["gating"] = bool(res.get("gating")) and row["status"] == "gating"
            out.append((row, res))
            if short_circuit and row["layer"] == "L1" and res["gating"] and res["label"] == "fail":
                tripped = row["name"]
    finally:
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
    return out


def _skip(row, ev, why):
    return {
        "evaluator": row["name"],
        "evaluator_version": str(row["version"]),
        "layer": row["layer"],
        "label": "skip",
        "score": None,
        "explanation": why,
        "gating": False,
        "cost_usd": 0.0,
        "latency_ms": 0.0,
        "metadata": {"short_circuited": True},
    }


def _error(row, ev, why):
    return {
        "evaluator": row["name"],
        "evaluator_version": str(row["version"]),
        "layer": row["layer"],
        "label": "error",
        "score": None,
        "explanation": why,
        "gating": False,
        "cost_usd": 0.0,
        "latency_ms": 0.0,
        "metadata": {},
    }


def pass_at_k(n: int, c: int, k: int) -> float:
    _engine()
    from evalplane_engine.l4 import passk

    return float(passk.pass_at_k(n, c, k))


def pass_hat_k(n: int, c: int, k: int) -> float:
    _engine()
    from evalplane_engine.l4 import passk

    return float(passk.pass_hat_k(n, c, k))


def evaluate_judge(pairs: list[tuple[bool, bool]]) -> dict:
    _engine()
    from evalplane_engine import calibration

    return calibration.evaluate_judge(pairs)


def bias_corrected_rate(p_obs: float, tpr: float, tnr: float):
    _engine()
    from evalplane_engine import calibration

    return calibration.bias_corrected_rate(p_obs, tpr, tnr)
