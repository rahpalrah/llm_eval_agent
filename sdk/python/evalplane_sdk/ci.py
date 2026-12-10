"""CLI used by the GitHub composite action: `python -m evalplane_sdk.ci` (or `evalplane-gate`).

Reads configuration from flags or INPUT_* / EVALPLANE_* environment variables, runs the suite,
waits, evaluates the gate, writes a Markdown summary (to $GITHUB_STEP_SUMMARY if set) and exits
0 (pass), 1 (gate failed), 2 (infrastructure/run error).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .client import EvalPlane
from .errors import EvalPlaneError
from .gate import gate_markdown, resolve_dataset_id, resolve_evaluator_ids, run_and_gate


def _env(*names: str, default: str | None = None) -> str | None:
    for n in names:
        v = os.environ.get(n)
        if v:
            return v
    return default


def _split(v: str | None) -> list[str]:
    return [x.strip() for x in (v or "").replace("\n", ",").split(",") if x.strip()]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="evalplane-gate")
    p.add_argument("--api-url", default=_env("EVALPLANE_API_URL", "INPUT_API_URL"))
    p.add_argument("--api-key", default=_env("EVALPLANE_API_KEY", "INPUT_API_KEY"))
    p.add_argument(
        "--dataset",
        default=_env("INPUT_DATASET", "EVALPLANE_DATASET"),
        help="dataset id or name",
    )
    p.add_argument(
        "--evaluators",
        default=_env("INPUT_EVALUATORS", "EVALPLANE_EVALUATORS"),
        help="comma/newline separated evaluator ids or names",
    )
    p.add_argument("--policy-file", default=_env("INPUT_POLICY_FILE", "EVALPLANE_POLICY_FILE"))
    p.add_argument(
        "--baseline", default=_env("INPUT_BASELINE", "EVALPLANE_BASELINE", default="main")
    )
    p.add_argument(
        "--epochs", type=int, default=int(_env("INPUT_EPOCHS", "EVALPLANE_EPOCHS", default="1"))
    )
    p.add_argument("--observations-file", default=_env("INPUT_OBSERVATIONS_FILE"))
    p.add_argument("--target-url", default=_env("INPUT_TARGET_URL"))
    p.add_argument("--label", default=_env("INPUT_LABEL", "EVALPLANE_LABEL"))
    p.add_argument("--git-sha", default=_env("GITHUB_SHA", "CI_COMMIT_SHA"))
    p.add_argument("--timeout", type=float, default=float(_env("INPUT_TIMEOUT", default="1800")))
    p.add_argument("--summary-file", default=_env("GITHUB_STEP_SUMMARY"))
    a = p.parse_args(argv)

    missing = [
        n
        for n, v in (
            ("api-url", a.api_url),
            ("api-key", a.api_key),
            ("dataset", a.dataset),
            ("evaluators", a.evaluators),
            ("policy-file", a.policy_file),
        )
        if not v
    ]
    if missing or not (a.observations_file or a.target_url):
        print(
            "evalplane-gate: missing "
            + ", ".join(
                missing
                + (
                    []
                    if (a.observations_file or a.target_url)
                    else ["observations-file or target-url"]
                )
            ),
            file=sys.stderr,
        )
        return 2
    try:
        with open(a.policy_file, encoding="utf-8") as f:
            policy = json.load(f)
        observations = None
        if a.observations_file:
            with open(a.observations_file, encoding="utf-8") as f:
                text = f.read()
            observations = (
                json.loads(text)
                if text.lstrip().startswith("[")
                else [json.loads(line) for line in text.splitlines() if line.strip()]
            )
        target = (
            {"url": a.target_url, "timeout_s": 60}
            if a.target_url and observations is None
            else None
        )
        with EvalPlane(api_key=a.api_key, base_url=a.api_url) as client:
            decision, run = run_and_gate(
                resolve_dataset_id(client, a.dataset),
                None,
                policy,
                client=client,
                evaluator_ids=resolve_evaluator_ids(client, _split(a.evaluators)),
                epochs=a.epochs,
                baseline=a.baseline,
                label=a.label,
                git_sha=a.git_sha,
                observations=observations,
                target=target,
                wait_timeout=a.timeout,
            )
    except (EvalPlaneError, RuntimeError, TimeoutError, OSError, ValueError) as exc:
        print(f"evalplane-gate: error: {exc}", file=sys.stderr)
        return 2

    md = gate_markdown(decision, run)
    print(md)
    if a.summary_file:
        with open(a.summary_file, "a", encoding="utf-8") as f:
            f.write(md)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"run-id={run['id']}\npassed={'true' if decision.get('passed') else 'false'}\n")
    return 0 if decision.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
