import { test } from "node:test";
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { EvalPlane, EvalPlaneError, parseRetryAfter, otlpConfig, verifyWebhook } from "../src/index.js";

function jsonRes(status, body, headers = {}) {
  return new Response(body === null ? null : JSON.stringify(body), {
    status, headers: { "content-type": "application/json", ...headers },
  });
}

function mock(handlers) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, init });
    const h = handlers.shift();
    if (!h) throw new Error("unexpected call " + url);
    return typeof h === "function" ? h(url, init) : h;
  };
  return { fn, calls };
}

const client = (m, extra = {}) =>
  new EvalPlane({ apiKey: "ep_live_x", baseUrl: "http://api.test/", fetch: m.fn, sleep: async () => {}, ...extra });

test("sends bearer auth, query string and parses JSON", async () => {
  const m = mock([jsonRes(200, { id: "p1" })]);
  const out = await client(m).get("/v1/projects/me", { a: 1, b: undefined });
  assert.equal(out.id, "p1");
  assert.equal(m.calls[0].url, "http://api.test/v1/projects/me?a=1");
  assert.equal(m.calls[0].init.headers.Authorization, "Bearer ep_live_x");
  assert.equal(m.calls[0].init.headers["Idempotency-Key"], undefined);
});

test("POST gets Idempotency-Key, reused across retries", async () => {
  const m = mock([jsonRes(503, { error: { code: "unavailable", message: "x" } }), jsonRes(201, { id: "d1" })]);
  const out = await client(m).createDataset({ name: "n" });
  assert.equal(out.id, "d1");
  assert.equal(m.calls.length, 2);
  const k1 = m.calls[0].init.headers["Idempotency-Key"];
  assert.ok(k1);
  assert.equal(m.calls[1].init.headers["Idempotency-Key"], k1);
});

test("429 honors Retry-After", async () => {
  const sleeps = [];
  const m = mock([jsonRes(429, { error: { code: "rate_limited", message: "slow" } }, { "Retry-After": "2" }), jsonRes(200, { ok: 1 })]);
  const c = client(m, { sleep: async (ms) => sleeps.push(ms) });
  await c.get("/v1/x");
  assert.deepEqual(sleeps, [2000]);
});

test("gives up after maxRetries and throws error envelope", async () => {
  const body = { error: { code: "server_error", message: "boom", details: { a: 1 } } };
  const m = mock([jsonRes(500, body), jsonRes(500, body), jsonRes(500, body)]);
  await assert.rejects(client(m, { maxRetries: 2 }).get("/v1/x"), (e) => {
    assert.ok(e instanceof EvalPlaneError);
    assert.equal(e.status, 500);
    assert.equal(e.code, "server_error");
    assert.deepEqual(e.details, { a: 1 });
    return true;
  });
  assert.equal(m.calls.length, 3);
});

test("4xx is not retried", async () => {
  const m = mock([jsonRes(404, { error: { code: "not_found", message: "no" } })]);
  await assert.rejects(client(m).getRun("r1"), (e) => e.code === "not_found" && e.status === 404);
  assert.equal(m.calls.length, 1);
});

test("network errors are retried", async () => {
  const m = mock([() => { throw new TypeError("fetch failed"); }, jsonRes(200, { ok: true })]);
  assert.deepEqual(await client(m).get("/v1/x"), { ok: true });
});

test("paginate follows next_cursor", async () => {
  const m = mock([
    jsonRes(200, { data: [1, 2], next_cursor: "c2" }),
    jsonRes(200, { data: [3], next_cursor: null }),
  ]);
  const items = await client(m).collect(client(m).paginate("/v1/runs"));
  assert.deepEqual(items, [1, 2, 3]);
  assert.match(m.calls[1].url, /cursor=c2/);
});

test("evaluate() guardrail blocks on gating failure and sets mode", async () => {
  const m = mock([jsonRes(200, { results: [
    { evaluator: "no_pii", label: "fail", gating: true },
    { evaluator: "sim", label: "fail", gating: false },
  ] })]);
  const r = await client(m).evaluate({ input: "q", output: "a", evaluators: ["no_pii"] });
  assert.equal(r.allowed, false);
  assert.equal(r.blocked.length, 1);
  assert.match(m.calls[0].url, /mode=guardrail/);
  assert.equal(JSON.parse(m.calls[0].init.body).observation.output, "a");
});

test("evaluate() fails open on transport errors unless disabled", async () => {
  const m1 = mock([jsonRes(500, { error: { code: "x", message: "y" } })]);
  const r = await client(m1, { maxRetries: 0 }).evaluate({ input: "q", output: "a", evaluators: ["e"] });
  assert.equal(r.allowed, true);
  const m2 = mock([jsonRes(500, { error: { code: "x", message: "y" } })]);
  await assert.rejects(client(m2, { maxRetries: 0 }).evaluate({ input: "q", output: "a", evaluators: ["e"], failOpen: false }));
});

test("traceExporter batches and reports errors without throwing", async () => {
  const m = mock([jsonRes(202, { accepted: 2 }), jsonRes(400, { error: { code: "bad", message: "bad" } })]);
  const errors = [];
  const ex = client(m).traceExporter({ flushIntervalMs: 0, maxBatch: 2, onError: (e) => errors.push(e) });
  ex.export({ trace_id: "a" });
  ex.export({ trace_id: "b" });
  await ex.flush();
  ex.export({ trace_id: "c" });
  await ex.shutdown();
  assert.equal(JSON.parse(m.calls[0].init.body).traces.length, 2);
  assert.equal(errors.length, 1);
});

test("rejectRecommendation requires a reason", () => {
  assert.throws(() => client(mock([])).rejectRecommendation("r", ""), /reason/);
});

test("waitForRun polls until terminal", async () => {
  const m = mock([jsonRes(200, { status: "queued" }), jsonRes(200, { status: "running" }), jsonRes(200, { status: "succeeded" })]);
  assert.equal((await client(m).waitForRun("r")).status, "succeeded");
});

test("helpers: parseRetryAfter, otlpConfig, verifyWebhook", async () => {
  assert.equal(parseRetryAfter("3"), 3000);
  assert.equal(parseRetryAfter(null), null);
  assert.equal(parseRetryAfter("Thu, 01 Jan 2026 00:00:10 GMT", Date.parse("Thu, 01 Jan 2026 00:00:00 GMT")), 10000);
  const c = otlpConfig({ baseUrl: "https://x.io/", apiKey: "k" });
  assert.equal(c.tracesUrl, "https://x.io/v1/otlp/v1/traces");
  const sig = createHmac("sha256", "s").update("{}").digest("hex");
  assert.equal(await verifyWebhook("{}", sig, "s"), true);
  assert.equal(await verifyWebhook("{}", "sha256=" + sig, "s"), true);
  assert.equal(await verifyWebhook("{}", "bad", "s"), false);
});
