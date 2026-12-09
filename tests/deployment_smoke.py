#!/usr/bin/env python3
"""EvalPlane deployment smoke test (stdlib only).

Checks health, OpenAPI, dataset create, a tiny run with client-supplied observations against an
L1 evaluator, completion polling, and a gate decision. Prints PASS/FAIL per step and a final verdict;
exit code 0 on PASS, 1 on FAIL.

    python tests/deployment_smoke.py --base-url https://host --api-key ep_live_...
    (or EVALPLANE_BASE_URL / EVALPLANE_API_KEY)

Contract assumptions (docs/ARCHITECTURE.md): dataset items are created with `external_id`, run
`observations` are [{item_id|external_id, epoch, observation:{output}}]. Resource IDs are read from the
response `id` field; the dataset version from `version`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

RESULTS: list[tuple[str, bool, str]] = []


class Client:
    def __init__(self, base: str, key: str, timeout: float) -> None:
        self.base, self.key, self.timeout = base.rstrip("/"), key, timeout

    def call(self, method: str, path: str, body=None, auth: bool = True):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json", "Idempotency-Key": str(uuid.uuid4())}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if auth:
            headers["Authorization"] = f"Bearer {self.key}"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, raw.decode("utf-8", "replace")


def step(name: str):
    def deco(fn):
        def run(*a, **k):
            try:
                detail = fn(*a, **k) or ""
                RESULTS.append((name, True, str(detail)))
                print(f"PASS  {name} {detail}")
                return True
            except Exception as exc:  # noqa: BLE001 - report every failure, never crash the harness
                RESULTS.append((name, False, str(exc)))
                print(f"FAIL  {name}: {exc}")
                return False

        return run

    return deco


def expect(status: int, body, ok=(200, 201, 202)):
    if status not in ok:
        raise AssertionError(f"HTTP {status}: {str(body)[:300]}")
    return body


def main() -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--base-url", default=os.environ.get("EVALPLANE_BASE_URL"))
    p.add_argument("--api-key", default=os.environ.get("EVALPLANE_API_KEY"))
    p.add_argument("--timeout", type=float, default=20.0)
    p.add_argument("--run-timeout", type=float, default=120.0)
    a = p.parse_args()
    if not a.base_url or not a.api_key:
        p.error("--base-url and --api-key (or EVALPLANE_BASE_URL / EVALPLANE_API_KEY) are required")
    c = Client(a.base_url, a.api_key, a.timeout)
    ctx: dict = {}
    tag = uuid.uuid4().hex[:8]

    @step("health/live")
    def _live():
        expect(*c.call("GET", "/health/live", auth=False))

    @step("health/ready")
    def _ready():
        expect(*c.call("GET", "/health/ready", auth=False))

    @step("openapi loads")
    def _openapi():
        spec = expect(*c.call("GET", "/openapi.json", auth=False))
        if (
            not isinstance(spec, dict)
            or "paths" not in spec
            or not any(k.startswith("/v1/") for k in spec["paths"])
        ):
            raise AssertionError("OpenAPI document has no /v1 paths")
        return f"({len(spec['paths'])} paths)"

    @step("auth: projects/me")
    def _me():
        expect(*c.call("GET", "/v1/projects/me"))
        status, _ = c.call("GET", "/v1/projects/me", auth=False)
        if status != 401:
            raise AssertionError(f"unauthenticated request returned {status}, expected 401")

    @step("create dataset + items + freeze")
    def _dataset():
        ds = expect(*c.call("POST", "/v1/datasets", {"name": f"smoke-{tag}", "kind": "golden"}))
        ctx["dataset_id"] = ds["id"]
        items = [
            {"external_id": f"q{i}", "input": f"What is {i}+{i}?", "reference": str(i + i)}
            for i in range(1, 4)
        ]
        res = expect(*c.call("POST", f"/v1/datasets/{ds['id']}/items", {"items": items}))
        version = (
            (res or {}).get("version") or (res or {}).get("dataset_version", {}).get("version") or 1
        )
        ctx["version"] = version
        expect(*c.call("POST", f"/v1/datasets/{ds['id']}/versions/{version}/freeze", {}))
        return f"(dataset {ds['id']} v{version})"

    @step("create L1 evaluator")
    def _evaluator():
        ev = expect(
            *c.call(
                "POST",
                "/v1/evaluators",
                {"name": f"exact-{tag}", "type": "l1.exact_match", "params": {}},
            )
        )
        ctx["evaluator_id"] = ev["id"]

    def make_run(label: str, wrong: bool) -> str:
        obs = [
            {
                "item_id": f"q{i}",
                "external_id": f"q{i}",
                "epoch": 0,
                "observation": {"output": "wrong" if (wrong and i == 1) else str(i + i)},
            }
            for i in range(1, 4)
        ]
        body = {
            "dataset_id": ctx["dataset_id"],
            "version": ctx["version"],
            "evaluator_ids": [ctx["evaluator_id"]],
            "epochs": 1,
            "label": f"smoke-{label}-{tag}",
            "observations": obs,
        }
        run = expect(*c.call("POST", "/v1/runs", body))
        return run["id"]

    def wait_run(run_id: str) -> dict:
        deadline = time.monotonic() + a.run_timeout
        while time.monotonic() < deadline:
            run = expect(*c.call("GET", f"/v1/runs/{run_id}"))
            if run.get("status") == "succeeded":
                return run
            if run.get("status") in ("failed", "cancelled"):
                raise AssertionError(f"run {run_id} ended {run.get('status')}")
            time.sleep(2)
        raise AssertionError(f"run {run_id} did not finish in {a.run_timeout}s")

    @step("baseline run completes")
    def _baseline():
        ctx["baseline"] = make_run("base", wrong=False)
        wait_run(ctx["baseline"])

    @step("candidate run completes with results")
    def _candidate():
        ctx["candidate"] = make_run("cand", wrong=False)
        wait_run(ctx["candidate"])
        res = expect(*c.call("GET", f"/v1/runs/{ctx['candidate']}/results"))
        rows = res.get("data", res) if isinstance(res, dict) else res
        if not rows:
            raise AssertionError("run has no eval results")
        return f"({len(rows)} results)"

    @step("gate evaluates")
    def _gate():
        policy = {"checks": [{"evaluator": f"exact-{tag}", "kind": "absolute", "max_failures": 0}]}
        d = expect(
            *c.call(
                "POST",
                "/v1/gates/evaluate",
                {
                    "candidate_run_id": ctx["candidate"],
                    "baseline_run_id": ctx["baseline"],
                    "policy": policy,
                },
            )
        )
        decision = d.get("decision", d)
        if "passed" not in decision:
            raise AssertionError(f"no `passed` in gate decision: {str(d)[:200]}")
        if decision["passed"] is not True:
            raise AssertionError(f"gate unexpectedly blocked identical run: {str(decision)[:300]}")

    _live()
    _ready()
    _openapi()
    if _me():
        if _dataset() and _evaluator() and _baseline():
            _candidate() and _gate()

    failed = [r for r in RESULTS if not r[1]]
    print("\n" + ("PASS" if not failed else f"FAIL ({len(failed)}/{len(RESULTS)} steps failed)"))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
