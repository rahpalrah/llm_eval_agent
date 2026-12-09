# @evalplane/sdk

Zero-dependency JavaScript client for EvalPlane. Node >= 18 (uses global `fetch`), ESM only, ships TypeScript types.

```js
import { EvalPlane } from "@evalplane/sdk";
const ep = new EvalPlane({ apiKey: process.env.EVALPLANE_API_KEY, baseUrl: "https://evalplane.example.com" });
```

Behaviour: retries 429/5xx and network errors with jittered exponential backoff (honors `Retry-After`);
every POST/PATCH/DELETE carries an auto-generated `Idempotency-Key`, reused across retries; list endpoints
are async iterators over cursor pagination; errors throw `EvalPlaneError` (`status`, `code`, `message`, `details`, `requestId`).

```js
for await (const run of ep.paginate("/v1/runs", { limit: 50 })) console.log(run.id, run.status);
```

## Node / Express: guardrail + trace export

```js
import express from "express";
import { EvalPlane } from "@evalplane/sdk";

const ep = new EvalPlane({ apiKey: process.env.EVALPLANE_API_KEY, baseUrl: process.env.EVALPLANE_API_URL });
const exporter = ep.traceExporter({ onError: (e) => console.error("evalplane export", e.message) });
const app = express();
app.use(express.json());

app.post("/chat", async (req, res) => {
  const answer = await myLlm(req.body.message);

  // Synchronous L1 guardrail (200 ms budget). Fails open if EvalPlane is unreachable.
  const g = await ep.evaluate({
    input: req.body.message, output: answer,
    evaluators: ["no_pii", { type: "l1.forbidden", params: { terms: ["internal use only"] } }],
  });
  if (!g.allowed) return res.status(422).json({ error: "blocked", checks: g.blocked.map((b) => b.evaluator) });

  exporter.export({ input: req.body.message, output: answer, source: "express",
    spans: [], attributes: { "app.route": "/chat" } });
  res.json({ answer });
});

process.on("SIGTERM", async () => { await exporter.shutdown(); process.exit(0); });
app.listen(3000);
```

## Next.js route handler

```js
// app/api/chat/route.js
import { EvalPlane } from "@evalplane/sdk";
const ep = new EvalPlane({ apiKey: process.env.EVALPLANE_API_KEY, baseUrl: process.env.EVALPLANE_API_URL });

export async function POST(req) {
  const { message } = await req.json();
  const answer = await generate(message);
  const verdict = await ep.evaluate({ input: message, output: answer, evaluators: ["no_pii"] });
  if (!verdict.allowed) return Response.json({ error: "blocked" }, { status: 422 });
  // On serverless, await the send before returning:
  await ep.ingestTraces([{ input: message, output: answer, source: "nextjs" }]);
  return Response.json({ answer });
}
```

## CI gate (script)

```js
// scripts/gate.mjs  — run with: node scripts/gate.mjs
import { EvalPlane } from "@evalplane/sdk";
import { readFileSync } from "node:fs";

const ep = new EvalPlane({ apiKey: process.env.EVALPLANE_API_KEY, baseUrl: process.env.EVALPLANE_API_URL });
const policy = JSON.parse(readFileSync("gate-policy.json", "utf8"));
const run = await ep.createRun({ dataset_id: process.env.DATASET_ID, evaluator_ids: JSON.parse(process.env.EVALUATOR_IDS),
  epochs: 3, git_sha: process.env.GITHUB_SHA,
  target: { url: process.env.TARGET_URL, timeout_s: 60 } });
const done = await ep.waitForRun(run.id);
if (done.status !== "succeeded") { console.error("run", done.status); process.exit(2); }
const decision = await ep.evaluateGate({ candidate_run_id: run.id, baseline_run_id: process.env.BASELINE_RUN_ID, policy });
for (const c of decision.checks) console.log(c.passed ? "PASS" : "FAIL", c.evaluator, c.observed, c.reason ?? "");
process.exit(decision.passed ? 0 : 1);
```

Client-driven runs: `createRun({... })` without `observations`/`target`, then `pushObservations(id, [...])` and `completeRun(id)`.

## OpenTelemetry

If your app is already instrumented with OpenTelemetry (GenAI semantic conventions or OpenInference), skip
`traceExporter` and send OTLP/HTTP directly. `otlpConfig({baseUrl, apiKey})` returns the endpoint, headers and
`OTEL_EXPORTER_OTLP_*` environment variables to use.

## Webhooks

```js
import { verifyWebhook } from "@evalplane/sdk";
const ok = await verifyWebhook(rawBodyString, req.headers["x-evalplane-signature"], process.env.WEBHOOK_SECRET);
```

Run tests: `node --test`.
