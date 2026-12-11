# EvalPlane — architecture and build contract

EvalPlane is a production evaluation platform for LLM applications and agents. It implements the
L1–L6 cascade from "Layer evaluations so judges only judge" (reference doc, v1.1, 2026-12-08).
Companies integrate over a versioned REST API (`/v1`, OpenAPI at `/openapi.json`), OTLP trace
ingest, a Python SDK, a JavaScript SDK and a CI gate action.

This file is the contract every implementer builds against. Change it before changing an interface.

## ADR-001 Decisions

| Decision | Choice | Why | Revisit when |
|---|---|---|---|
| Shape | Modular monolith: one API image + one worker image built from the same code | One team, unclear load; module boundaries enforced by package layout | A module needs its own scaling or release cadence |
| Language | Python 3.11 (API, engine, worker); JavaScript ESM (console, JS SDK) | Matches aegisx; eval ecosystem is Python | — |
| Store | PostgreSQL 16 (JSONB for payloads). Job queue = Postgres table with `FOR UPDATE SKIP LOCKED` | One stateful dependency; transactional enqueue | Sustained >200 jobs/s |
| Web | FastAPI + uvicorn, sync psycopg 3 pool in a threadpool | Same as aegisx | — |
| Judges | Provider interface; default **Azure OpenAI**; also `openai_compatible`, `anthropic`, `stub` | Data residency in tenant; family-diversity rule needs pluggability | — |
| Auth | Per-project API keys (`ep_live_…`), SHA-256 hashed at rest, roles `admin` / `operator` / `annotator` / `ingest`; optional OIDC JWT | Machine-to-machine integration first | SSO request |
| Deploy | Azure Container Apps (api, worker, otel-collector) + Postgres Flexible Server + Key Vault + Log Analytics, Bicep | Same pattern as aegisx | — |
| Governance | "The loop proposes, humans promote": L6 never loosens a gate, deletes a case or promotes an evaluator without an approved recommendation | Goodhart guard from the reference doc | — |

## Repository layout

```
evalplane/
  engine/evalplane_engine/       pure library, no web or DB imports
    types.py                     dataclasses below
    registry.py                  build(spec) -> Evaluator ; list_types()
    l1/                          exact_match, regex, json_schema, contains/forbidden, pii, tool_args, budgets, exec_python (sandboxed subprocess, timeout)
    l2/                          embedding_similarity, bertscore-lite (token-embedding F1 via provider embeddings), ir_metrics (recall@k, mrr, ndcg), paraphrase_consistency
    l3/                          providers/{base,azure_openai,openai_compat,anthropic,stub}.py, binary_judge, pairwise_swap, geval, jury, dag, rag_triad (faithfulness via claim decomposition, answer_relevance, context_relevance)
    l4/                          outcome_state, trajectory (strict|in_order|any_order|subset|superset, per-arg rules), passk (pass@k, pass^k unbiased), multiturn (simulated user loop), redteam (ASR + benign utility + utility under attack, OWASP agentic tags)
    calibration.py               confusion, tpr, tnr, cohen_kappa, scott_pi, wilson_ci, bias_corrected_rate, split_labels
    stats.py                     paired_diff, clustered_se, cluster_bootstrap_ci, power_n
    gating.py                    evaluate_gate(policy, candidate, baseline) -> GateDecision
    l6/advisor.py                trigger catalogue (deterministic rules) -> Recommendation drafts
    l6/learner.py                novelty clustering of failing traces, candidate failure modes, evaluator drafts
  api/app/
    main.py  config.py  db.py  auth.py  errors.py  migrate.py
    routers/ projects.py traces.py otlp.py datasets.py evaluators.py runs.py evaluate.py gates.py calibration.py annotations.py online.py l6.py health.py
    services/ jobs.py (queue), runner.py (run executor), target_client.py (calls customer endpoint), otel_export.py (gen_ai.evaluation.result), sampler.py
    worker.py                    `python -m app.worker`
    web/                         static console (served at /console)
  db/migrations/NNN_*.sql
  sdk/python/evalplane_sdk/      httpx client + pytest plugin helpers
  sdk/js/                        ESM package `@evalplane/sdk`, zero deps (fetch), index.d.ts
  ci/action/                     GitHub composite action: run suite + gate
  infra/                         Bicep: foundation.bicep, app.bicep, migration-job.bicep, monitoring.bicep, release.ps1
  otel/collector.yaml            redaction + tail sampling + forward to EvalPlane OTLP
  Dockerfile  compose.yaml  .github/workflows/ci.yml  README.md
```

## Engine contract (`evalplane_engine.types`)

```python
Label = Literal["pass", "fail", "error", "skip"]
Layer = Literal["L1", "L2", "L3", "L4", "L5", "L6"]

@dataclass
class Message: role: str; content: str; tool_calls: list[dict] = field(default_factory=list)

@dataclass
class EvalCase:                       # one dataset item
    id: str
    input: Any                        # str | list[Message] | dict
    reference: Any = None             # expected answer / expected state / reference trajectory
    context: list[str] = field(default_factory=list)   # retrieved docs for RAG
    metadata: dict = field(default_factory=dict)       # incl. "cluster" for clustered SEs, "tags"

@dataclass
class Observation:                    # what the system under test produced
    output: Any
    trajectory: list[dict] = field(default_factory=list)   # [{"tool": str, "args": dict, "result": Any}]
    retrieved: list[str] = field(default_factory=list)
    final_state: dict | None = None
    usage: dict = field(default_factory=dict)              # input_tokens, output_tokens, cost_usd, latency_ms, steps
    transcript: list[Message] = field(default_factory=list)
    trace_id: str | None = None
    span_id: str | None = None

@dataclass
class EvalResult:
    evaluator: str; evaluator_version: str; layer: Layer
    label: Label
    score: float | None = None
    explanation: str = ""
    gating: bool = True               # L2 results are always gating=False
    cost_usd: float = 0.0; latency_ms: float = 0.0
    metadata: dict = field(default_factory=dict)

class Evaluator(Protocol):
    name: str; version: str; layer: Layer
    deterministic: bool
    def evaluate(self, case: EvalCase, obs: Observation, ctx: "EvalContext") -> EvalResult: ...

@dataclass
class EvalContext:
    providers: "ProviderRegistry"     # judge/embedding providers resolved by name
    rng_seed: int = 0
    timeout_s: float = 60.0
```

* `registry.build({"type": "l1.json_schema", "name": "...", "params": {...}}) -> Evaluator`.
  `registry.list_types()` returns `[{"type", "layer", "params_schema"(JSON Schema), "description"}]`.
* Cascade order is L1 → L2 → L3 → L4. If any **gating L1** result is `fail` and the run policy has
  `short_circuit: true`, later layers record `skip` for that item (saves judge cost).
* An evaluator never raises: exceptions become `label="error"` with the message in `explanation`.
* L3 judge evaluators require `params.judge` = `{provider, model, deployment?}` and refuse (error
  result) if `judge.family == ctx sut_family` (passed via `case.metadata["sut_family"]` or run config).
* Pairwise judges run both orders and score a win only when both agree; otherwise `tie`.
* Provider interface: `complete(messages, *, temperature=0, max_tokens, response_format=None) ->
  {text, usage:{input_tokens, output_tokens}, cost_usd}` and `embed(texts) -> list[list[float]]`.
  Azure OpenAI uses env `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY` (or managed identity via
  `azure-identity`), `AZURE_OPENAI_API_VERSION`. All providers use `httpx` with retry/backoff on 429/5xx.

## Statistics contract

* `calibration.evaluate_judge(pairs: list[tuple[bool_human, bool_judge]]) -> {n, tp, tn, fp, fn, tpr, tnr, tpr_ci, tnr_ci, kappa, scott_pi, agreement}` (Wilson 95% CIs). Positive class = **pass**.
* `bias_corrected_rate(p_obs, tpr, tnr) = clip((p_obs + tnr - 1) / (tpr + tnr - 1), 0, 1)`; undefined (None) when `tpr + tnr - 1 <= 0.05`.
* `passk.pass_at_k(n, c, k) = 1 - C(n-c,k)/C(n,k)`; `pass_hat_k(n, c, k) = C(c,k)/C(n,k)`; aggregate = mean over tasks.
* `l4.passk` is a per-observation evaluator: it reads trials from `obs.output` or `case.metadata {n, c}` and has no view of a run's epochs. Run-level pass^k / pass@k across epochs is computed by the run summary: `summary.evaluators[<name>].pass_hat_k` / `.pass_at_k` (dicts keyed `"1"`..`"<epochs>"`), the mean over items of the estimators above with `c` = passes and `n` = scored epochs of that item (skip and error results are excluded; items with fewer than k scored epochs drop out of that k).
* The combined `summary.pass_hat_k` / `pass_at_k` (unchanged) fold all gating evaluators per (item, epoch): an epoch passes only if every non-skip gating result passes. Nothing but skips is excluded, so judges, `l4.passk` itself and errored results (counted as not passing) all take part; with no gating evaluators it uses all non-skip non-L2 results.
* `stats.paired_diff(candidate: dict[item_id->score], baseline, clusters: dict[item_id->cluster]) -> {mean_diff, se_naive, se_clustered, ci95, n_items, n_clusters}`; scores averaged over epochs per item first; CI via cluster bootstrap (2,000 resamples, seeded).
* `stats.power_n(effect, sd, alpha=0.05, power=0.8)` — items needed for a paired test.
* Gate policy JSON:
  ```json
  {"checks": [
     {"evaluator": "no_pii", "kind": "absolute", "max_failures": 0},
     {"evaluator": "faithfulness", "kind": "non_regression", "tolerance": 0.03},
     {"evaluator": "redteam_asr", "kind": "ceiling", "max": 0.10},
     {"evaluator": "utility_under_attack", "kind": "floor", "min": 0.60}],
   "require_calibrated_judges": true}
  ```
  `non_regression` blocks only when the paired-difference 95% CI lies wholly below `-tolerance`.
  `require_calibrated_judges` blocks if a gating L3 evaluator lacks a passing calibration (κ ≥ target, TPR/TNR ≥ floors) for its current version.
  Decision = `{passed: bool, checks: [{evaluator, kind, passed, observed, ci95?, reason}], pass_all_rate}`. No weighted composite.

## Data model (PostgreSQL)

All tables carry `project_id` and are filtered by it in every query (tenant isolation). UUID v4 PKs, `created_at timestamptz default now()`.

* `projects(id, name, settings jsonb)`; `api_keys(id, project_id, name, prefix, key_hash, role, revoked_at, last_used_at)`
* `traces(id, project_id, trace_id, root_span jsonb, spans jsonb, attributes jsonb, input, output, feedback jsonb, sampled_at, source)` — index (project_id, created_at), (project_id, trace_id) unique
* `datasets(id, project_id, name, kind golden|regression|adversarial|synthetic|calibration|holdout, sealed bool)`; `dataset_versions(id, dataset_id, version int, frozen bool, item_count)`; `dataset_items(id, dataset_version_id, external_id, input, reference, context, metadata, source_trace_id)`
  * `sealed=true` (holdout): readable only by role `admin` via `/v1/l6/audit`; never by L6 jobs.
* `evaluators(id, project_id, name, type, version int, params jsonb, layer, status shadow|report_only|gating|retired, failure_mode_id, created_by)` — new version on every params change; old versions immutable.
* `failure_modes(id, project_id, key, name, definition, pass_criterion, status candidate|accepted|merged|rejected|retired, version, example_trace_ids)`
* `runs(id, project_id, dataset_version_id, config jsonb, status queued|running|succeeded|failed|cancelled, epochs, git_sha, label, baseline_run_id, summary jsonb, started_at, finished_at)`
* `run_observations(id, run_id, item_id, epoch, observation jsonb)`; `eval_results(id, project_id, run_id?, trace_id?, item_id?, epoch, evaluator_id, label, score, explanation, gating, cost_usd, latency_ms, metadata)`
* `calibration_labels(id, project_id, failure_mode_id, evaluator_id?, item_ref jsonb, human_label bool, critique, split train|dev|test, rubric_version, labeled_by)`; `calibrations(id, evaluator_id, evaluator_version, split, metrics jsonb, passed bool, targets jsonb)`
* `annotation_queue(id, project_id, trace_id, reason random|flagged|negative_feedback|drift|novelty|calibration, priority, status open|done|skipped, assigned_to)`
* `online_rules(id, project_id, evaluator_ids, sample_rate, filters jsonb, enabled)`
* `gate_decisions(id, project_id, candidate_run_id, baseline_run_id, policy jsonb, decision jsonb)`
* `recommendations(id, project_id, rec_key "REC-YYYY-MM-NNNN", trigger, target, change, why, evidence jsonb, expected_impact, risk, confidence high|medium|low, reversible, status proposed|approved|rejected|applied|verified, reviewer, review_reason, loosens bool)`
* `watch_items(id, project_id, name, url, kind, last_hash, last_checked_at)`; `audit_log(id, project_id, actor, action, entity, entity_id, before jsonb, after jsonb)`
* `jobs(id, project_id, kind, payload jsonb, status, attempts, run_after, locked_by, locked_at, error)` — worker uses SKIP LOCKED, max 5 attempts with exponential backoff.

## HTTP API (`/v1`, bearer API key)

Envelope: success returns the resource JSON directly; errors return
`{"error": {"code", "message", "details"}}` with proper status. Lists are cursor paginated:
`?limit=50&cursor=…` → `{"data": [...], "next_cursor": …}`. Writes accept `Idempotency-Key`.
Rate limit per key (token bucket, 429 with `Retry-After`). Request IDs in `X-Request-ID`.

| Area | Endpoints |
|---|---|
| Health | `GET /health/live`, `GET /health/ready` (no auth) |
| Projects/keys | `POST /v1/projects` (bootstrap admin key), `GET /v1/projects/me`, `POST/GET/DELETE /v1/api-keys` |
| Traces | `POST /v1/traces` (batch ≤500 native JSON), `GET /v1/traces`, `GET /v1/traces/{id}` (with results), `POST /v1/traces/{id}/feedback` |
| OTLP | `POST /v1/otlp/v1/traces` (OTLP/HTTP, `application/json` and `application/x-protobuf`); maps OTel GenAI semconv (`invoke_agent`, `chat`, `execute_tool`, retrieval) and OpenInference to traces; role `ingest` suffices |
| Datasets | `POST/GET /v1/datasets`, `POST /v1/datasets/{id}/items` (≤1000, creates draft version), `POST /v1/datasets/{id}/versions/{v}/freeze`, `GET …/items`, `POST /v1/datasets/{id}/items/from-traces` |
| Evaluators | `GET /v1/evaluator-types`, `POST/GET /v1/evaluators`, `PATCH /v1/evaluators/{id}` (new version), `POST /v1/evaluators/{id}/status` (promotion to `gating` requires an approved recommendation id or admin + reason; logged) |
| Evaluate (sync) | `POST /v1/evaluate` `{case, observation, evaluators:[id|spec]}` → results; L1-only guardrail mode `?mode=guardrail` with 200 ms budget |
| Runs | `POST /v1/runs` `{dataset_id, version?, evaluator_ids, epochs, observations? | target:{url, headers_secret_ref, timeout_s, mode:"single"|"multiturn"}, short_circuit, sut_family, git_sha, baseline_run_id?}` → 202; `GET /v1/runs/{id}`, `GET /v1/runs/{id}/results`, `POST /v1/runs/{id}/cancel`, `POST /v1/runs/{id}/observations` (client-driven runs: client pushes outputs then `POST …/complete`) |
| Gates | `POST /v1/gates/evaluate` `{candidate_run_id, baseline_run_id, policy}` → decision (also stored); `GET /v1/gates/{id}` |
| Calibration | `POST /v1/calibration/labels` (batch), `GET /v1/calibration/labels`, `POST /v1/evaluators/{id}/calibrate` `{split:"dev"|"test", targets:{kappa, tpr, tnr}}` → runs judge on labelled items, stores metrics; `GET /v1/evaluators/{id}/calibrations`; `GET /v1/runs/{id}/corrected-rates` |
| Annotations (L5) | `GET /v1/annotations/queue`, `POST /v1/annotations/{id}` `{label, critique, failure_mode_key?}` |
| Online | `POST/GET/PATCH /v1/online-rules`; worker samples newly ingested traces (random + flagged + negative feedback), runs reference-free evaluators, emits `gen_ai.evaluation.result` |
| L6 | `POST /v1/l6/run` (advisor + learner now), `GET /v1/recommendations`, `POST /v1/recommendations/{id}/approve|reject` (reject requires reason; approve of `loosens=true` requires role admin), `POST /v1/recommendations/{id}/apply`, `GET/POST /v1/failure-modes`, `POST /v1/failure-modes/{id}/accept|merge|reject`, `GET/POST /v1/watch-items`, `GET /v1/l6/audit` (sealed-holdout audit, admin) |
| Export | `GET /v1/runs/{id}/export?format=jsonl|otlp` |

Webhooks (optional per project): `run.completed`, `gate.decided`, `recommendation.created`, signed with HMAC-SHA256 header `X-EvalPlane-Signature`.

## Worker jobs

`run.execute` (per run: fetch/collect observations, epochs, cascade, persist), `online.evaluate`,
`calibration.run`, `l6.advisor` (nightly cron + on demand), `l6.learner` (daily), `l6.watch` (weekly:
fetch watch URLs, hash, open recommendation on change), `webhook.deliver`. Scheduler loop inside the
worker enqueues cron jobs idempotently (`kind + period` unique).

## Configuration (env)

`DATABASE_URL`, `EVALPLANE_BOOTSTRAP_TOKEN` (required to call `POST /v1/projects`),
`EVALPLANE_SECRET_KEY` (webhook/target secret encryption, Fernet), `AZURE_OPENAI_ENDPOINT`,
`AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_API_VERSION`, `AZURE_OPENAI_DEFAULT_DEPLOYMENT`,
`OPENAI_COMPAT_BASE_URL/API_KEY`, `ANTHROPIC_API_KEY`, `OTEL_EXPORTER_OTLP_ENDPOINT` (for exporting
evaluation results), `EVALPLANE_TARGET_ALLOWLIST` (comma host list; SSRF guard: block private IPs
unless allow-listed), `EVALPLANE_ENV` (`dev|prod`), `EVALPLANE_RATE_LIMIT_PER_MIN`.

Azure OpenAI judge provider extras: `AZURE_OPENAI_ENDPOINT` ending in `/openai/v1` selects the v1 API
(`{endpoint}/chat/completions`, `model` in body, no `api-version`); a bare resource URL keeps the legacy
`/openai/deployments/{d}/...?api-version=` form. `AZURE_OPENAI_REASONING_MODEL` (`true|false|auto`,
default auto: deployment or `AZURE_OPENAI_MODEL` matches `^(gpt-5|o\d)`) sends `max_completion_tokens`
and omits `temperature`/logprobs (results carry `temperature_unsupported: true`; geval falls back to
n-sample mean). `AZURE_OPENAI_RPM` / `AZURE_OPENAI_TPM` (unset = unlimited) configure a process-wide
limiter; the provider also accepts a `limiter` object with `acquire(tokens_estimate)` for a
cross-process limiter (estimate = prompt chars/4 + max completion tokens). On 429 `Retry-After` /
`retry-after-ms` are honoured; `AZURE_OPENAI_MAX_WAIT_S` (default 180) bounds total waiting, then
`ProviderError`. `AZURE_OPENAI_MAX_COMPLETION_TOKENS` (default 800; when set it overrides the per-call
value) caps completion tokens; an empty reply with `finish_reason=length` is a `ProviderError`.
`AZURE_OPENAI_RATELIMIT_SCOPE` (`cluster|process`, default `cluster`): with `cluster` the API and worker
replicas share one RPM/TPM budget through Postgres (`api/app/ratelimit.py`, table
`provider_ratelimit_reservations`, bucket = endpoint + default deployment, window measured with the
database clock, serialised by `pg_advisory_xact_lock`; `AZURE_OPENAI_MAX_WAIT_S` still applies). If the
database cannot be used the limiter logs a warning and falls back to the per-process limiter, which is
also what `process` selects. The engine itself has no database dependency. `AZURE_OPENAI_EMBEDDING_DEPLOYMENT`
(Bicep `azureOpenAiEmbeddingDeployment`, default `text-embedding-3-large`) selects the embedding deployment
for the L2 embedding evaluators (no fixed vector dimension is assumed).

## Quality bar

* `pytest` for engine (unit, no network: stub provider) and API (testcontainers-free: tests use
  `DATABASE_URL` of a real Postgres; CI provides a service container).
* Every L3 evaluator tested with the stub provider; statistics tested against hand-computed values.
* `ruff` clean. No secrets in code. Non-root container. Migrations idempotent and forward-only.
