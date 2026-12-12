# EvalPlane integration guide

For teams connecting an application or agent to EvalPlane. All endpoints are under `/v1`; the machine-readable
spec is at `/openapi.json`. The web console is at `/console`. Items marked *(convention)* are SDK/guide conventions
layered on the contract in `ARCHITECTURE.md`.

## 1. Authentication and keys

Every call except `/health/*` sends `Authorization: Bearer ep_live_...`. Keys belong to one project and carry a role:

| Role | Can |
|---|---|
| `ingest` | send traces and OTLP only (put this in production services) |
| `annotator` | read traces, work the annotation queue |
| `operator` | everything above plus datasets, evaluators, runs, gates, calibration, recommendations review |
| `admin` | everything, plus keys, evaluator promotion to `gating`, approving `loosens=true` recommendations, `/v1/l6/audit` |

Bootstrap: an operator of the platform holds `EVALPLANE_BOOTSTRAP_TOKEN` and creates your project:

```bash
curl -X POST $EP/v1/projects -H "Authorization: Bearer $BOOTSTRAP" -H 'Content-Type: application/json' -d '{"name":"acme"}'
# -> {"project":{...},"api_key":"ep_live_..."}   (shown once; stored hashed)
curl -X POST $EP/v1/api-keys -H "Authorization: Bearer $ADMIN" -d '{"name":"prod-ingest","role":"ingest"}'
```

Use one key per service and role. Never ship a key to a browser; the console keeps yours in `sessionStorage` for the tab only.

### Rotating keys

Keys can expire. `POST /v1/api-keys` accepts `expires_in_days` (1-365); when omitted the server default applies
(`EVALPLANE_KEY_DEFAULT_TTL_DAYS`; unset means the key never expires). Keys list `expires_at` and `rotated_from`.

- An expired key gets `401` with `code: key_expired` (an unknown or revoked key is `unauthorized`).
- While a key has under 14 days left, every response carries `X-EvalPlane-Key-Expires: <ISO-8601 time>`; alert on it.
- Rotate with `POST /v1/api-keys/{id}/rotate` (admin, optional body `{"grace_hours": 24}`). It returns a new key
  (same name and role, shown once) and the old key keeps working for `grace_hours` (default 24; `0` revokes it now).
  Deploy the new key within the grace window, then the old one lapses by itself. A revoked or expired key cannot be
  rotated (`409`); create a new one instead.

```bash
curl -X POST $EP/v1/api-keys/$KEY_ID/rotate -H "Authorization: Bearer $ADMIN" -H 'Content-Type: application/json' -d '{"grace_hours":24}'
```

## 2. OpenTelemetry (OTLP) ingest

Endpoint: `POST {EP}/v1/otlp/v1/traces` (OTLP/HTTP, `application/json` or `application/x-protobuf`). Base for exporters: `{EP}/v1/otlp`.
GenAI semantic conventions (`invoke_agent`, `chat`, `execute_tool`, retrieval) and OpenInference attributes are mapped to traces.

Environment-only setup (any OTel SDK):

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=https://evalplane.example.com/v1/otlp
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer ep_live_xxx"
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
```

Python:

```python
from evalplane_sdk.otel import configure_otel      # pip install "evalplane-sdk[otel]"
configure_otel("support-agent")
```

Node:

```js
import { NodeSDK } from "@opentelemetry/sdk-node";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { otlpConfig } from "@evalplane/sdk";
const c = otlpConfig({ baseUrl: process.env.EVALPLANE_API_URL, apiKey: process.env.EVALPLANE_API_KEY });
new NodeSDK({ serviceName: "support-agent", traceExporter: new OTLPTraceExporter({ url: c.tracesUrl, headers: c.headers }) }).start();
```

Collector (redact and sample before forwarding; see `otel/collector.yaml` in the repo):

```yaml
exporters:
  otlphttp/evalplane:
    endpoint: https://evalplane.example.com/v1/otlp
    headers: { Authorization: "Bearer ${env:EVALPLANE_API_KEY}" }
processors:
  attributes/redact:
    actions: [{ key: user.email, action: delete }, { key: http.request.header.authorization, action: delete }]
  tail_sampling:
    policies: [{ name: errors, type: status_code, status_code: { status_codes: [ERROR] } },
               { name: baseline, type: probabilistic, probabilistic: { sampling_percentage: 10 } }]
service:
  pipelines:
    traces: { receivers: [otlp], processors: [attributes/redact, tail_sampling, batch], exporters: [otlphttp/evalplane] }
```

## 3. Native traces

No OTel? `POST /v1/traces` with up to 500 traces:

```json
{"traces": [{
  "trace_id": "5b8efff798038103d269b633813fc60c",
  "input": "How do I reset my password?",
  "output": "Go to Settings > Security ...",
  "source": "support-bot",
  "attributes": {"model": "gpt-4o", "app.version": "1.8.2"},
  "spans": [{"span_id": "a1", "parent_span_id": null, "name": "invoke_agent", "start_time": "2026-12-08T10:00:00Z", "end_time": "2026-12-08T10:00:02Z",
             "attributes": {"gen_ai.operation.name": "invoke_agent"}},
            {"span_id": "a2", "parent_span_id": "a1", "name": "execute_tool", "attributes": {"gen_ai.tool.name": "lookup_account"}}]
}]}
```

SDKs: `ep.ingestTraces(...)` / `ep.traceExporter()` (JS, buffered, never throws into your app) and `client.ingest_traces(...)` (Python).
User feedback: `POST /v1/traces/{id}/feedback` (thumbs down feeds the annotation queue).

## 4. Synchronous guardrail evaluate

```bash
curl -X POST "$EP/v1/evaluate?mode=guardrail" -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d '{
  "case": {"id":"inline","input":"..."},
  "observation": {"output":"..."},
  "evaluators": ["<evaluator-uuid>", {"type":"l1.pii","name":"no_pii"}, {"type":"l1.regex","name":"no_card","params":{"pattern":"\\b\\d{16}\\b","must_match":false}}]}'
# -> {"results":[{"evaluator":"no_pii","layer":"L1","label":"pass","gating":true,...}]}
```

`evaluators` takes saved evaluator ids (`GET /v1/evaluators`) or inline specs `{type, name, params}`; a bare name is rejected. `mode=guardrail` runs L1 evaluators only under a 200 ms budget. Block the response when any result has `label:"fail"` and `gating:true`.
Decide your failure policy: the JS helper `ep.evaluate({... failOpen: true})` allows the response through when EvalPlane is unreachable.

## 5. Offline runs

A run evaluates a frozen dataset version with a list of evaluators, `epochs` repetitions per item (needed for pass^k),
and optional `short_circuit` (a failing gating L1 check skips later layers for that item). `POST /v1/runs` returns `202`; poll `GET /v1/runs/{id}`
until `succeeded|failed|cancelled`. Set `sut_family` so L3 judges from the same model family refuse to judge.

Three ways to supply what your system produced:

**a) Supplied observations** (inline in the create call):

```json
{"dataset_id":"...","evaluator_ids":["..."],"epochs":1,"git_sha":"abc123","label":"pr-42",
 "observations":[{"item_id":"item-uuid","epoch":0,"observation":{"output":"...","trajectory":[{"tool":"search","args":{"q":"x"},"result":"..."}],"retrieved":["doc text"],"usage":{"cost_usd":0.002,"latency_ms":900}}}]}
```

**b) Client-pushed** *(convention for payload shape)*: create the run without `observations`/`target`, then
`POST /v1/runs/{id}/observations` `{"observations":[...same objects...]}` in batches, then `POST /v1/runs/{id}/complete`.

**c) Target endpoint callback**: `"target":{"url":"https://app.example.com/eval","headers_secret_ref":"my-secret","timeout_s":60,"mode":"single"}`.
EvalPlane calls your endpoint once per item per epoch (SSRF guard: private IPs blocked unless your host is on `EVALPLANE_TARGET_ALLOWLIST`).
*(request/response shapes are a convention until the server docs say otherwise)*

```http
POST /eval  HTTP/1.1
Content-Type: application/json
X-EvalPlane-Run-Id: <run id>

{"run_id":"...","item_id":"...","epoch":0,"case":{"id":"...","input":"...","context":[],"metadata":{}},"mode":"single"}
```
```json
{"output":"...","trajectory":[{"tool":"search","args":{},"result":null}],"retrieved":["..."],"final_state":null,
 "usage":{"input_tokens":120,"output_tokens":80,"cost_usd":0.001,"latency_ms":850,"steps":3}}
```

For `"mode":"multiturn"` the request carries `"transcript":[{"role","content"}]` plus the simulated user's next message under `"input"`, and the response `output` is your next assistant turn.
Return HTTP 2xx with that JSON; any non-2xx or timeout is recorded as an `error` observation for that item.

## 6. CI gating

Policy (`ci/examples/gate-policy.json`):

```json
{"checks":[{"evaluator":"no_pii","kind":"absolute","max_failures":0},
           {"evaluator":"faithfulness","kind":"non_regression","tolerance":0.03},
           {"evaluator":"redteam_asr","kind":"ceiling","max":0.10},
           {"evaluator":"utility_under_attack","kind":"floor","min":0.60}],
 "require_calibrated_judges":true}
```

`non_regression` blocks only when the paired 95% CI of (candidate - baseline) lies wholly below `-tolerance`. There is no weighted composite score.
Use the GitHub Action `ci/action` (see `ci/examples/github-workflow.yml`), the `evalplane-gate` CLI (GitLab example in `ci/examples/gitlab-ci.yml`),
`run_and_gate` / `assert_gate` in pytest, or `createRun` + `evaluateGate` from JS. Label runs on `main` as `main`; the action resolves
`baseline: main` to the newest succeeded run with that label. Exit codes of the CLI: 0 pass, 1 gate failed, 2 error.

## 7. Webhooks

Per project, events `run.completed`, `gate.decided`, `recommendation.created`, `spend.threshold`. Each delivery is signed:
`X-EvalPlane-Signature` is the hex HMAC-SHA256 of the **raw request body** keyed with your webhook secret (an optional `sha256=` prefix is tolerated by the SDK helpers).
Verify before parsing, compare in constant time, reject if invalid. Deliveries are retried (up to 5 attempts, exponential backoff), so handlers must be idempotent.

```python
import hmac, hashlib
def verify(raw: bytes, header: str, secret: str) -> bool:
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))
```
```js
import { verifyWebhook } from "@evalplane/sdk";
if (!(await verifyWebhook(rawBody, req.headers["x-evalplane-signature"], secret))) return res.sendStatus(401);
```

## 8. Calibration workflow (judges only judge what humans agreed on)

1. Define a failure mode with a binary pass criterion (`POST /v1/failure-modes`, accept it).
2. Label ~100+ real items: annotation queue (`reason: calibration`) or `POST /v1/calibration/labels` with `human_label`, `critique`, `split` (`train|dev|test`).
3. Create the L3 judge evaluator (status `shadow`); iterate its prompt using `train` examples and `dev` calibration (`POST /v1/evaluators/{id}/calibrate {"split":"dev"}`).
4. Run the one-shot `test` split with targets `{kappa, tpr, tnr}`; metrics include Wilson 95% CIs. Each params change creates a new immutable version that needs fresh calibration.
5. Promote `shadow -> report_only -> gating` via `POST /v1/evaluators/{id}/status` (gating needs an approved recommendation id, or admin plus reason; logged).
6. Read results through `GET /v1/runs/{id}/corrected-rates`: observed pass rates corrected for judge TPR/TNR (undefined when `tpr + tnr - 1 <= 0.05`).

## 9. L6 review workflow

`POST /v1/l6/run` (also nightly) produces recommendations (`REC-YYYY-MM-NNNN`) with what/why/evidence/risk/confidence and a `loosens` flag, plus candidate failure modes.
Reviewers use the console (Recommendations, Failure modes) or `POST /v1/recommendations/{id}/approve|reject`. Rules: reject requires a reason (the console requires one for approve too);
approving `loosens=true` needs an admin key; approving does not apply anything; `POST .../apply` executes the approved change; then it moves to `applied`, and `verified` once a later run confirms the effect.
L6 never reads sealed holdout datasets; only admins can audit them via `/v1/l6/audit`.

## 10. Rate limits

Token bucket per API key (`EVALPLANE_RATE_LIMIT_PER_MIN`). Exceeding it returns `429` with `Retry-After` (seconds). Use backoff with jitter
(both SDKs do, up to 3 retries) and batch writes (traces <=500, dataset items <=1000). Always send `Idempotency-Key` on writes you retry; the SDKs add it automatically and reuse it across retries.
Every response has `X-Request-ID`; quote it in support requests.

### Monthly spending cap

Judge spend (runs, online evaluation, calibration, `/v1/evaluate`) is counted per project per UTC calendar month. `GET /v1/projects/me` returns `spend: {month, used_usd, cap_usd}`.
An admin sets the cap with `PUT /v1/projects/me/spend-cap {"cap_usd": 50}` (`null` removes it); `EVALPLANE_DEFAULT_SPEND_CAP_USD` sets it for newly created projects. No cap means no limit.
At the cap, creating or completing a run, calibrating and `/v1/evaluate` return `402 spend_cap_exceeded`; a run in progress stops as `failed` with `summary.reason = "spend_cap_exceeded"`
and keeps its scored results. After raising the cap, `POST /v1/runs/{id}/resume` finishes it without re-evaluating scored cells. Online evaluation of new traces is skipped while capped.
A `spend.threshold` webhook fires once when the month crosses 80% of the cap.
Spend is not reserved up front, so it can overshoot the cap by the work already in flight: at most one chunk (32 item-epochs x evaluators) per running run, one calibration, one trace evaluation,
or one `/v1/evaluate` call per concurrent worker or request. Only evaluator (judge) cost counts; the cost your own system reports in `observation.usage` does not.

## 11. Errors

```json
{"error": {"code": "validation_error", "message": "evaluators must not be empty", "details": {"field": "evaluators"}}}
```

| Status | Typical `code` *(convention; treat the code as an open set)* | Retry? |
|---|---|---|
| 400/422 | `validation_error`, `bad_request` | no |
| 401 | `unauthorized`, `key_expired` | no (fix key; rotate if expired) |
| 403 | `forbidden` (role too low, loosening needs admin, sealed dataset) | no |
| 404 | `not_found` | no |
| 409 | `conflict`, `idempotency_conflict` (same key, different body), `dataset_frozen` | no |
| 402 | `spend_cap_exceeded` (`details`: `used`, `cap`, `month`) | no, until the cap is raised or the month rolls over |
| 429 | `rate_limited` | yes, after `Retry-After` |
| 5xx | `internal_error`, `unavailable`, `judge_unavailable` | yes, with backoff |

List endpoints: `?limit=50&cursor=...` returns `{"data":[...],"next_cursor":"..."|null}`; stop when `next_cursor` is null.

## 12. Versioning policy

The API is versioned in the path (`/v1`). Within `/v1` changes are additive only: new endpoints, optional request fields, new response fields, new enum values
(clients must ignore unknown fields and tolerate unknown enum values). Breaking changes ship as `/v2` with `/v1` supported for at least 12 months after announcement,
signalled by `Deprecation`/`Sunset` headers. SDKs follow semver; a SDK minor release never drops support for a still-supported API version. Evaluator versions and dataset versions are immutable once created or frozen, so historic runs stay reproducible.
