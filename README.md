# EvalPlane

EvalPlane is an evaluation platform for LLM applications and agents. It runs evaluators in cost order, so that LLM judges only decide what cheaper checks cannot:

| Layer | What runs | Gates releases? |
|---|---|---|
| L1 Deterministic | exact match, regex, JSON Schema, PII, forbidden content, tool-argument checks, token/cost/latency/step budgets, executed tests | yes |
| L2 Semantic | embedding similarity, BERTScore-style F1, IR metrics (recall@k, MRR, nDCG), paraphrase consistency | no, drift and triage only (IR metrics excepted) |
| L3 LLM judges | binary per-failure-mode judge, pairwise with order swap, G-Eval, multi-family jury, decision graph, RAG triad | only after calibration against human labels |
| L4 System | environment end-state, trajectory matching, pass@k and pass^k, simulated multi-turn users, red-team attack success paired with utility | yes |
| L5 Human | annotation queue and calibration labels | sign-off |
| L6 Control loop | Advisor (deterministic triggers that recommend what to change and why) and Learner (detects new failure modes and drafts evaluators) | proposes only; people approve |

Every judge is treated as a classifier: EvalPlane measures its TPR, TNR and Cohen's κ on held-out human labels, and corrects observed pass rates for judge bias. CI gates use paired, cluster-robust confidence intervals instead of raw thresholds. Results are emitted as OpenTelemetry `gen_ai.evaluation.result` events.

## Integrate

- **REST API** under `/v1`, described by `/openapi.json`, authenticated with per-project API keys.
- **OpenTelemetry**: send traces to `/v1/otlp/v1/traces` (OTLP/HTTP, JSON or protobuf). GenAI semantic conventions and OpenInference attributes are both understood.
- **SDKs**: Python (`sdk/python`, package `evalplane_sdk`) and JavaScript (`sdk/js`, package `@evalplane/sdk`).
- **CI gate**: the GitHub composite action in `ci/action` runs a suite and fails the job when the gate fails. A GitLab example is in `ci/examples`.
- **Webhooks**: `run.completed`, `gate.decided` and `recommendation.created`, signed with HMAC-SHA256.

The integration guide is [docs/INTEGRATION.md](docs/INTEGRATION.md).

### Install from a release

Every `v*` tag publishes a [GitHub Release](../../releases/latest) after the full test suite passes. It carries the Python wheel, the npm package, `openapi.json` and checksums:

```bash
pip install https://github.com/rahpalrah/llm_eval_agent/releases/download/v0.1.7/evalplane_sdk-0.1.7-py3-none-any.whl
npm install https://github.com/rahpalrah/llm_eval_agent/releases/download/v0.1.7/evalplane-sdk-0.1.7.tgz
```

Use `openapi.json` from the release to generate a client in any other language (Java, Go, C#, …) with OpenAPI Generator.

## Run locally

Requires Docker. Either copy [.env.example](.env.example) to `.env` and fill in the two required values (plus a judge provider if you want LLM judges), then run `docker compose up --build -d --wait`; or set the two values in your shell:

```powershell
$env:EVALPLANE_BOOTSTRAP_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:EVALPLANE_SECRET_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))"
docker compose up --build -d --wait
```

The API listens on `http://127.0.0.1:8000` (set `EVALPLANE_PORT` to change it) and the web console is at `/console`. Create a project and its first admin key:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/v1/projects `
  -Headers @{ 'X-Bootstrap-Token' = $env:EVALPLANE_BOOTSTRAP_TOKEN } `
  -ContentType 'application/json' -Body '{"name":"my-project"}'
```

The response contains an `ep_live_...` key, shown once. Then run the end-to-end smoke test:

```powershell
python tests/deployment_smoke.py --base-url http://127.0.0.1:8000 --api-key <key>
```

LLM judges need a provider. Azure OpenAI is the default (`AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEFAULT_DEPLOYMENT`, and a key or managed identity); OpenAI-compatible and Anthropic providers are also available. All environment variables are listed in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#configuration-env).

Need a key for a hosted instance, or a fresh local setup? See [docs/GETTING_ACCESS.md](docs/GETTING_ACCESS.md).

## Deploy

Azure Container Apps with PostgreSQL Flexible Server, Key Vault and Log Analytics, defined in Bicep. Releases are revision-based with smoke tests and automatic rollback. See [infra/README.md](infra/README.md).

## Repository layout

| Path | Contents |
|---|---|
| `engine/` | Evaluation library: evaluators, calibration, statistics, gating, L6 |
| `api/` | FastAPI service, background worker, web console |
| `db/migrations/` | PostgreSQL schema |
| `sdk/` | Python and JavaScript clients |
| `ci/` | GitHub Action and CI examples |
| `infra/`, `otel/` | Azure Bicep, release script, OpenTelemetry Collector config |
| `docs/` | Architecture contract and integration guide |

## Tests

```powershell
cd engine; python -m pytest            # no network
cd api; $env:DATABASE_URL = '<postgres url>'; python -m pytest tests
cd sdk/python; python -m pytest
cd sdk/js; node --test
```

## License

MIT
