"""CI helpers: run a suite, gate it, render a Markdown summary, assert in pytest."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .client import AsyncEvalPlane, EvalPlane
from .errors import GateFailed

_UUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def unwrap_decision(resp: dict) -> dict:
    """POST /v1/gates/evaluate returns the stored gate record {id, ..., decision: {passed,
    checks, pass_all_rate}}; callers want the decision. A bare decision is returned as is."""
    inner = resp.get("decision") if isinstance(resp, dict) else None
    if isinstance(inner, dict):
        return {**inner, "gate_id": resp.get("id")}
    return resp


def gate_markdown(decision: dict, run: dict | None = None, title: str = "EvalPlane gate") -> str:
    """Markdown table: one row per check with observed value, 95% CI and pass/fail."""
    ok = decision.get("passed")
    lines = [f"## {title}: {'PASSED' if ok else 'FAILED'}", ""]
    if run:
        lines.append(
            f"Run `{run.get('id')}` (status `{run.get('status')}`)"
            + (f", label `{run['label']}`" if run.get("label") else "")
        )
        lines.append("")
    if decision.get("pass_all_rate") is not None:
        lines += [f"Pass-all rate: **{_fmt(decision['pass_all_rate'])}**", ""]
    lines += ["| Check | Kind | Observed | 95% CI | Result | Reason |", "|---|---|---|---|---|---|"]
    for c in decision.get("checks", []):
        ci = c.get("ci95")
        ci_s = f"[{_fmt(ci[0])}, {_fmt(ci[1])}]" if ci else "-"
        reason = str(c.get("reason") or "").replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {c.get('evaluator')} | {c.get('kind')} | {_fmt(c.get('observed'))} | {ci_s} | "
            f"{'pass' if c.get('passed') else '**FAIL**'} | {reason} |"
        )
    return "\n".join(lines) + "\n"


def assert_gate(decision: dict | None = None, **run_kwargs: Any) -> dict:
    """Pytest helper. Either pass a gate decision, or the arguments of run_and_gate
    (dataset=, observations_fn=, policy=, ...) to run the suite first. Raises GateFailed
    (an AssertionError) with a readable table when the gate does not pass. Returns the decision."""
    if decision is None:
        decision, _run = run_and_gate(**run_kwargs)
    if not decision.get("passed"):
        failing = [c for c in decision.get("checks", []) if not c.get("passed")]
        msg = (
            "EvalPlane gate failed:\n"
            + "\n".join(
                f"  - {c.get('evaluator')} ({c.get('kind')}): observed={_fmt(c.get('observed'))} {c.get('reason') or ''}"
                for c in failing
            )
            or "EvalPlane gate failed"
        )
        raise GateFailed(msg, decision)
    return decision


def _chunks(seq: list[Any], n: int):
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


def _run_body(
    dataset,
    version,
    evaluator_ids,
    epochs,
    label,
    git_sha,
    short_circuit,
    sut_family,
    baseline_id,
    target,
    observations,
):
    body: dict[str, Any] = {
        "dataset_id": dataset,
        "evaluator_ids": list(evaluator_ids),
        "epochs": epochs,
        "short_circuit": short_circuit,
    }
    for k, v in (
        ("version", version),
        ("label", label),
        ("git_sha", git_sha),
        ("sut_family", sut_family),
        ("baseline_run_id", baseline_id),
        ("target", target),
        ("observations", observations),
    ):
        if v is not None:
            body[k] = v
    return body


def resolve_dataset_id(client: EvalPlane, dataset: str) -> str:
    """A dataset id, or a dataset name (looked up with GET /v1/datasets)."""
    if _UUID.match(dataset):
        return dataset
    for d in client.list_datasets():
        if d.get("name") == dataset:
            return d["id"]
    raise ValueError(f"no dataset named {dataset!r}")


def resolve_evaluator_ids(client: EvalPlane, evaluators: list[str]) -> list[str]:
    """Evaluator ids, or names (latest non-retired version of each, GET /v1/evaluators)."""
    if all(_UUID.match(e) for e in evaluators):
        return list(evaluators)
    by_name = {e["name"]: e["id"] for e in client.list_evaluators() if e.get("status") != "retired"}
    missing = [e for e in evaluators if not _UUID.match(e) and e not in by_name]
    if missing:
        raise ValueError(f"no evaluator named {', '.join(map(repr, missing))}")
    return [e if _UUID.match(e) else by_name[e] for e in evaluators]


def resolve_baseline(client: EvalPlane, baseline: str | None) -> str | None:
    """A run id, or a run label (newest succeeded run with that label; assumes GET /v1/runs?label=)."""
    if not baseline:
        return None
    if _UUID.match(baseline):
        return baseline
    for run in client.list_runs(label=baseline, status="succeeded", limit=1):
        return run["id"]
    return None


def run_and_gate(
    dataset: str,
    observations_fn: Callable[[dict], dict] | None = None,
    policy: dict | None = None,
    *,
    client: EvalPlane | None = None,
    evaluator_ids: list[str],
    epochs: int = 1,
    version: int | None = None,
    baseline: str | None = None,
    label: str | None = None,
    git_sha: str | None = None,
    short_circuit: bool = True,
    sut_family: str | None = None,
    target: dict | None = None,
    observations: list[dict] | None = None,
    wait_timeout: float = 1800.0,
    poll_interval: float = 2.0,
) -> tuple[dict, dict]:
    """Create a run, supply observations, wait, evaluate the gate. Returns (decision, run).

    Observation sources, first match wins:
      observations      pre-built [{item_id, epoch, observation}] sent with the run
      target            server calls your endpoint (target={"url": ..., "timeout_s": 60})
      observations_fn   called as fn(item) for every dataset item and epoch; results are pushed
                        in batches and the run is completed (client-driven run)
    """
    if policy is None:
        raise ValueError("policy is required")
    own = client is None
    client = client or EvalPlane()
    try:
        baseline_id = resolve_baseline(client, baseline)
        if observations is not None or target is not None:
            run = client.create_run(
                **_run_body(
                    dataset,
                    version,
                    evaluator_ids,
                    epochs,
                    label,
                    git_sha,
                    short_circuit,
                    sut_family,
                    baseline_id,
                    target,
                    observations,
                )
            )
        elif observations_fn is not None:
            run = client.create_run(
                **_run_body(
                    dataset,
                    version,
                    evaluator_ids,
                    epochs,
                    label,
                    git_sha,
                    short_circuit,
                    sut_family,
                    baseline_id,
                    None,
                    None,
                )
            )
            obs = []
            for item in client.list_dataset_items(
                dataset, **({"version": version} if version else {})
            ):
                for epoch in range(epochs):
                    obs.append(
                        {
                            "item_id": item["id"],
                            "epoch": epoch,
                            "observation": observations_fn(item),
                        }
                    )
            for chunk in _chunks(obs, 100):
                client.push_observations(run["id"], chunk)
            client.complete_run(run["id"])
        else:
            raise ValueError("provide observations_fn, observations or target")
        run = client.wait_for_run(run["id"], interval=poll_interval, timeout=wait_timeout)
        if run.get("status") != "succeeded":
            raise RuntimeError(f"run {run['id']} ended with status {run.get('status')}")
        decision = client.evaluate_gate(run["id"], policy, baseline_run_id=baseline_id)
        return unwrap_decision(decision), run
    finally:
        if own:
            client.close()


async def arun_and_gate(
    dataset: str,
    observations_fn: Callable[[dict], Any],
    policy: dict,
    *,
    client: AsyncEvalPlane,
    evaluator_ids: list[str],
    epochs: int = 1,
    version: int | None = None,
    baseline: str | None = None,
    label: str | None = None,
    git_sha: str | None = None,
    short_circuit: bool = True,
    sut_family: str | None = None,
    wait_timeout: float = 1800.0,
    poll_interval: float = 2.0,
) -> tuple[dict, dict]:
    """Async variant (client-driven). observations_fn may be sync or async."""
    import inspect

    baseline_id = None
    if baseline:
        if _UUID.match(baseline):
            baseline_id = baseline
        else:
            async for r in client.list_runs(label=baseline, status="succeeded", limit=1):
                baseline_id = r["id"]
                break
    run = await client.create_run(
        **_run_body(
            dataset,
            version,
            evaluator_ids,
            epochs,
            label,
            git_sha,
            short_circuit,
            sut_family,
            baseline_id,
            None,
            None,
        )
    )
    obs = []
    async for item in client.list_dataset_items(
        dataset, **({"version": version} if version else {})
    ):
        for epoch in range(epochs):
            o = observations_fn(item)
            if inspect.isawaitable(o):
                o = await o
            obs.append({"item_id": item["id"], "epoch": epoch, "observation": o})
    for chunk in _chunks(obs, 100):
        await client.push_observations(run["id"], chunk)
    await client.complete_run(run["id"])
    run = await client.wait_for_run(run["id"], interval=poll_interval, timeout=wait_timeout)
    if run.get("status") != "succeeded":
        raise RuntimeError(f"run {run['id']} ended with status {run.get('status')}")
    decision = await client.evaluate_gate(run["id"], policy, baseline_run_id=baseline_id)
    return unwrap_decision(decision), run
