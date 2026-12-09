# evalplane-sdk (Python)

Sync and async clients for the EvalPlane `/v1` API, CI gate helpers, a pytest plugin and an OpenTelemetry helper.

```bash
pip install evalplane-sdk            # httpx only
pip install "evalplane-sdk[otel]"    # + OpenTelemetry SDK and OTLP/HTTP exporter
```

```python
from evalplane_sdk import EvalPlane, AsyncEvalPlane

with EvalPlane(
    api_key="ep_live_...", base_url="https://evalplane.example.com"
) as ep:  # or EVALPLANE_API_KEY / EVALPLANE_API_URL
    ep.ingest_traces([{"input": "hi", "output": "hello", "source": "app"}])
    for run in ep.list_runs(status="succeeded"):  # cursor pagination handled for you
        print(run["id"])

async with AsyncEvalPlane() as ep:
    async for t in ep.list_traces(limit=50):
        ...
    res = await ep.guardrail({"id": "x", "input": "q"}, {"output": "a"}, ["no_pii"])
```

Retries: 429/5xx/transport errors, jittered exponential backoff, `Retry-After` honored. POSTs carry an
auto `Idempotency-Key` that is reused across retries. Errors raise `EvalPlaneError(status, code, message, details, request_id)`.

## CI gate

```python
from evalplane_sdk import run_and_gate, gate_markdown

decision, run = run_and_gate(
    "ds_123",
    lambda item: {"output": my_app(item["input"])},  # called per item and epoch
    policy={"checks": [{"evaluator": "no_pii", "kind": "absolute", "max_failures": 0}]},
    evaluator_ids=["ev_1"],
    epochs=3,
    baseline="main",  # baseline: run id or run label
    git_sha=os.environ.get("GITHUB_SHA"),
    label="pr-42",
)
print(gate_markdown(decision, run))
```

Other observation sources: `observations=[...]` (sent with the run) or `target={"url": ...}` (EvalPlane calls your endpoint).
Command line, used by the GitHub Action: `evalplane-gate --dataset ... --evaluators ... --policy-file gate-policy.json --observations-file obs.jsonl`
(exit 0 pass, 1 gate failed, 2 error).

## pytest

The plugin registers automatically. `assert_gate` accepts a decision, or runs the suite first:

```python
from evalplane_sdk import assert_gate


def test_quality_gate(evalplane_client):
    assert_gate(
        client=evalplane_client,
        dataset="ds_123",
        observations_fn=lambda i: {"output": my_app(i["input"])},
        policy=POLICY,
        evaluator_ids=["ev_1"],
        baseline="main",
    )
```

Failures raise `GateFailed` (an `AssertionError`) listing the failing checks. Fixtures skip when `EVALPLANE_API_KEY` is unset.

## OpenTelemetry

```python
from evalplane_sdk.otel import configure_otel

configure_otel(
    "my-agent"
)  # BatchSpanProcessor + OTLPSpanExporter -> {EVALPLANE_API_URL}/v1/otlp/v1/traces
```

`otlp_settings()` returns the endpoint/headers/env if you configure the exporter yourself.

Tests: `pip install -e .[dev] && pytest`.
