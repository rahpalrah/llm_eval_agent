EvalPlane scores what your LLM app or agent produces, and blocks a release when quality or safety drops. Everything below passed the full test suite (engine, API on Postgres, both SDKs, lint, OpenAPI compatibility) before this release was published.

## API

| | |
|---|---|
| Base URL | Your own instance: `http://localhost:8000` with `docker compose up` (see the README), or your deployment's URL |
| Auth | `Authorization: Bearer ep_live_...`: create a project with your bootstrap token (`POST /v1/projects`), which returns its first key |
| Spec | `openapi.json` attached below (OpenAPI 3.1); interactive docs at `/docs` |
| Health | `GET /health/ready`, no key |

```bash
curl -X POST "$EP/v1/evaluate?mode=guardrail" \
  -H "Authorization: Bearer $EVALPLANE_API_KEY" -H 'Content-Type: application/json' \
  -d '{"case":{"id":"1","input":"Who owns valve V-101?"},
       "observation":{"output":"Call Priya on +91 98765 43210."},
       "evaluators":[{"type":"l1.pii","name":"no_pii"}]}'
```

Generate a client in any language from the spec, for example `npx @openapitools/openapi-generator-cli generate -i openapi.json -g java -o client`.

## Python SDK

```bash
pip install https://github.com/{{REPO}}/releases/download/{{TAG}}/evalplane_sdk-{{VERSION}}-py3-none-any.whl
```
```python
from evalplane_sdk import EvalPlane
ep = EvalPlane(api_key="ep_live_...", base_url="http://localhost:8000")
res = ep.guardrail(case={"id": "1", "input": q}, observation={"output": answer},
                   evaluators=[{"type": "l1.pii", "name": "no_pii"}])
```

Includes the `evalplane-gate` CLI for any CI system (exit 0 pass, 1 gate failed, 2 error).

## JavaScript SDK (Node 18+)

```bash
npm install https://github.com/{{REPO}}/releases/download/{{TAG}}/evalplane-sdk-{{VERSION}}.tgz
```
```js
import { EvalPlane } from "@evalplane/sdk";
const ep = new EvalPlane({ apiKey: process.env.EVALPLANE_API_KEY, baseUrl: process.env.EVALPLANE_API_URL });
```

## GitHub Action

```yaml
- uses: {{REPO}}/ci/action@{{TAG}}
  with:
    api-url: ${{ vars.EVALPLANE_URL }}
    api-key: ${{ secrets.EVALPLANE_API_KEY }}
    dataset: my-golden-set
    evaluators: no_pii,faithfulness
    observations-file: evals/observations.jsonl
    policy-file: evals/gate.json
```

Full guide: [`docs/INTEGRATION.md`](https://github.com/{{REPO}}/blob/{{TAG}}/docs/INTEGRATION.md). Worked example suite: [`evals/golden-t2`](https://github.com/{{REPO}}/tree/{{TAG}}/evals/golden-t2). Checksums: `SHA256SUMS`.
