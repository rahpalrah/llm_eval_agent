// @evalplane/sdk — zero-dependency client for the EvalPlane /v1 API (uses global fetch).

export const DEFAULT_BASE_URL = "http://localhost:8000";
const RETRY_STATUS = new Set([429, 500, 502, 503, 504]);

export class EvalPlaneError extends Error {
  constructor({ status, code, message, details, requestId }) {
    super(message || `HTTP ${status}`);
    this.name = "EvalPlaneError";
    this.status = status;
    this.code = code || "unknown";
    this.details = details ?? null;
    this.requestId = requestId ?? null;
  }
}

function uuid() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
  });
}

function qs(query) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(query || {})) {
    if (v === undefined || v === null) continue;
    if (Array.isArray(v)) v.forEach((x) => p.append(k, String(x)));
    else p.append(k, String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

const enc = encodeURIComponent;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Parse a Retry-After header (seconds or HTTP date) into milliseconds, or null. */
export function parseRetryAfter(value, now = Date.now()) {
  if (value === null || value === undefined || value === "") return null;
  const secs = Number(value);
  if (Number.isFinite(secs)) return Math.max(0, secs * 1000);
  const t = Date.parse(value);
  return Number.isNaN(t) ? null : Math.max(0, t - now);
}

export class EvalPlane {
  /**
   * @param {{apiKey: string, baseUrl?: string, maxRetries?: number, timeoutMs?: number,
   *          fetch?: typeof fetch, sleep?: (ms:number)=>Promise<void>, backoffBaseMs?: number}} opts
   */
  constructor(opts = {}) {
    const env = typeof process !== "undefined" ? process.env : {};
    this.apiKey = opts.apiKey ?? env.EVALPLANE_API_KEY;
    this.baseUrl = (opts.baseUrl ?? env.EVALPLANE_API_URL ?? DEFAULT_BASE_URL).replace(/\/+$/, "");
    this.maxRetries = opts.maxRetries ?? 3;
    this.timeoutMs = opts.timeoutMs ?? 30000;
    this.backoffBaseMs = opts.backoffBaseMs ?? 250;
    this._fetch = opts.fetch ?? globalThis.fetch?.bind(globalThis);
    this._sleep = opts.sleep ?? sleep;
    if (!this._fetch) throw new Error("No fetch available: use Node >=18 or pass opts.fetch");
  }

  /** Low-level request with retries. POST/PUT/PATCH/DELETE get an Idempotency-Key automatically. */
  async request(method, path, { query, body, headers = {}, idempotencyKey, auth = true, raw = false } = {}) {
    const url = `${this.baseUrl}${path}${qs(query)}`;
    const h = { Accept: "application/json", ...headers };
    if (auth && this.apiKey) h.Authorization = `Bearer ${this.apiKey}`;
    if (body !== undefined && !h["Content-Type"]) h["Content-Type"] = "application/json";
    if (method !== "GET" && method !== "HEAD") h["Idempotency-Key"] = idempotencyKey ?? uuid(); // same key reused across retries
    const payload = body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body);

    let attempt = 0;
    for (;;) {
      let res;
      const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timer = ctrl && this.timeoutMs ? setTimeout(() => ctrl.abort(), this.timeoutMs) : null;
      try {
        res = await this._fetch(url, { method, headers: h, body: payload, signal: ctrl?.signal });
      } catch (err) {
        if (timer) clearTimeout(timer);
        if (attempt >= this.maxRetries) throw err;
        await this._sleep(this._backoff(attempt++, null));
        continue;
      }
      if (timer) clearTimeout(timer);
      if (res.ok) {
        if (raw) return res;
        if (res.status === 204) return null;
        const text = await res.text();
        return text ? JSON.parse(text) : null;
      }
      if (RETRY_STATUS.has(res.status) && attempt < this.maxRetries) {
        const ra = parseRetryAfter(res.headers?.get?.("Retry-After"));
        await this._sleep(this._backoff(attempt++, ra));
        continue;
      }
      let env = null;
      try { env = (await res.json())?.error ?? null; } catch { /* non-JSON body */ }
      throw new EvalPlaneError({
        status: res.status,
        code: env?.code,
        message: env?.message || res.statusText,
        details: env?.details,
        requestId: res.headers?.get?.("X-Request-ID"),
      });
    }
  }

  _backoff(attempt, retryAfterMs) {
    if (retryAfterMs !== null) return retryAfterMs;
    const exp = this.backoffBaseMs * 2 ** attempt;
    return exp / 2 + Math.random() * (exp / 2); // jittered
  }

  get(path, query) { return this.request("GET", path, { query }); }
  post(path, body, opts = {}) { return this.request("POST", path, { body, ...opts }); }

  /** Async iterator over every item of a cursor-paginated list endpoint. */
  async *paginate(path, query = {}) {
    let cursor = query.cursor;
    do {
      const page = await this.get(path, { limit: 100, ...query, cursor });
      for (const item of page.data ?? []) yield item;
      cursor = page.next_cursor ?? null;
    } while (cursor);
  }

  /** Collect an async iterator into an array (optionally capped). */
  async collect(iter, max = Infinity) {
    const out = [];
    for await (const x of iter) {
      out.push(x);
      if (out.length >= max) break;
    }
    return out;
  }

  // ---- Health / projects / keys
  health() { return this.request("GET", "/health/ready", { auth: false }); }
  createProject(name, bootstrapToken, settings) {
    return this.request("POST", "/v1/projects", {
      body: { name, settings }, headers: { Authorization: `Bearer ${bootstrapToken}` }, auth: false,
    });
  }
  me() { return this.get("/v1/projects/me"); }
  createApiKey({ name, role }) { return this.post("/v1/api-keys", { name, role }); }
  listApiKeys(query) { return this.paginate("/v1/api-keys", query); }
  revokeApiKey(id) { return this.request("DELETE", `/v1/api-keys/${enc(id)}`); }

  // ---- Traces
  /** Send native traces (batches of <=500 are chunked automatically). */
  async ingestTraces(traces) {
    const results = [];
    for (let i = 0; i < traces.length; i += 500) {
      results.push(await this.post("/v1/traces", { traces: traces.slice(i, i + 500) }));
    }
    return results.length === 1 ? results[0] : results;
  }
  listTraces(query) { return this.paginate("/v1/traces", query); }
  listTracesPage(query) { return this.get("/v1/traces", query); }
  getTrace(id) { return this.get(`/v1/traces/${enc(id)}`); }
  traceFeedback(id, feedback) { return this.post(`/v1/traces/${enc(id)}/feedback`, feedback); }

  // ---- Datasets
  createDataset(body) { return this.post("/v1/datasets", body); }
  listDatasets(query) { return this.paginate("/v1/datasets", query); }
  addDatasetItems(id, items) { return this.post(`/v1/datasets/${enc(id)}/items`, { items }); }
  freezeDatasetVersion(id, version) { return this.post(`/v1/datasets/${enc(id)}/versions/${enc(version)}/freeze`, {}); }
  listDatasetItems(id, query) { return this.paginate(`/v1/datasets/${enc(id)}/items`, query); }
  datasetItemsFromTraces(id, body) { return this.post(`/v1/datasets/${enc(id)}/items/from-traces`, body); }

  // ---- Evaluators
  evaluatorTypes() { return this.get("/v1/evaluator-types"); }
  createEvaluator(body) { return this.post("/v1/evaluators", body); }
  listEvaluators(query) { return this.paginate("/v1/evaluators", query); }
  updateEvaluator(id, patch) { return this.request("PATCH", `/v1/evaluators/${enc(id)}`, { body: patch }); }
  setEvaluatorStatus(id, body) { return this.post(`/v1/evaluators/${enc(id)}/status`, body); }
  calibrateEvaluator(id, { split = "dev", targets } = {}) {
    return this.post(`/v1/evaluators/${enc(id)}/calibrate`, { split, targets });
  }
  listCalibrations(id, query) { return this.paginate(`/v1/evaluators/${enc(id)}/calibrations`, query); }

  // ---- Evaluate (sync)
  evaluateRaw({ case: c, observation, evaluators }, { mode } = {}) {
    return this.request("POST", "/v1/evaluate", { body: { case: c, observation, evaluators }, query: { mode } });
  }

  /**
   * Guardrail helper: L1-only synchronous evaluation with a short budget.
   * Returns {allowed, blocked: [...failing gating results], results}. Fails open on transport errors
   * unless failOpen=false, so a platform outage never blocks your users.
   */
  async evaluate({ input, output, reference, context, metadata, observation, evaluators, failOpen = true }) {
    const body = {
      case: { id: "inline", input, reference: reference ?? null, context: context ?? [], metadata: metadata ?? {} },
      observation: { output, ...(observation || {}) },
      evaluators,
    };
    try {
      const res = await this.evaluateRaw(body, { mode: "guardrail" });
      const results = res.results ?? res.data ?? [];
      const blocked = results.filter((r) => r.label === "fail" && r.gating !== false);
      return { allowed: blocked.length === 0, blocked, results };
    } catch (err) {
      if (!failOpen) throw err;
      return { allowed: true, blocked: [], results: [], error: err };
    }
  }

  // ---- Runs
  createRun(body) { return this.post("/v1/runs", body); }
  getRun(id) { return this.get(`/v1/runs/${enc(id)}`); }
  listRunResults(id, query) { return this.paginate(`/v1/runs/${enc(id)}/results`, query); }
  cancelRun(id) { return this.post(`/v1/runs/${enc(id)}/cancel`, {}); }
  pushObservations(id, observations) { return this.post(`/v1/runs/${enc(id)}/observations`, { observations }); }
  completeRun(id) { return this.post(`/v1/runs/${enc(id)}/complete`, {}); }
  correctedRates(id) { return this.get(`/v1/runs/${enc(id)}/corrected-rates`); }
  exportRun(id, format = "jsonl") {
    return this.request("GET", `/v1/runs/${enc(id)}/export`, { query: { format }, raw: true }).then((r) => r.text());
  }
  /** Poll until a run reaches a terminal status. */
  async waitForRun(id, { intervalMs = 2000, timeoutMs = 30 * 60 * 1000 } = {}) {
    const start = Date.now();
    for (;;) {
      const run = await this.getRun(id);
      if (["succeeded", "failed", "cancelled"].includes(run.status)) return run;
      if (Date.now() - start > timeoutMs) throw new Error(`Run ${id} did not finish within ${timeoutMs}ms`);
      await this._sleep(intervalMs);
    }
  }

  // ---- Gates
  evaluateGate({ candidate_run_id, baseline_run_id, policy }) {
    return this.post("/v1/gates/evaluate", { candidate_run_id, baseline_run_id, policy });
  }
  getGate(id) { return this.get(`/v1/gates/${enc(id)}`); }

  // ---- Calibration labels
  addCalibrationLabels(labels) { return this.post("/v1/calibration/labels", { labels }); }
  listCalibrationLabels(query) { return this.paginate("/v1/calibration/labels", query); }

  // ---- Annotations
  annotationQueue(query) { return this.paginate("/v1/annotations/queue", query); }
  annotate(id, { label, critique, failure_mode_key }) {
    return this.post(`/v1/annotations/${enc(id)}`, { label, critique, failure_mode_key });
  }

  // ---- Online rules
  createOnlineRule(body) { return this.post("/v1/online-rules", body); }
  listOnlineRules(query) { return this.paginate("/v1/online-rules", query); }
  updateOnlineRule(id, patch) { return this.request("PATCH", `/v1/online-rules/${enc(id)}`, { body: patch }); }

  // ---- L6
  runL6() { return this.post("/v1/l6/run", {}); }
  listRecommendations(query) { return this.paginate("/v1/recommendations", query); }
  approveRecommendation(id, reason) { return this.post(`/v1/recommendations/${enc(id)}/approve`, { reason }); }
  rejectRecommendation(id, reason) {
    if (!reason) throw new Error("A reason is required to reject a recommendation");
    return this.post(`/v1/recommendations/${enc(id)}/reject`, { reason });
  }
  applyRecommendation(id) { return this.post(`/v1/recommendations/${enc(id)}/apply`, {}); }
  listFailureModes(query) { return this.paginate("/v1/failure-modes", query); }
  createFailureMode(body) { return this.post("/v1/failure-modes", body); }
  failureModeAction(id, action, body = {}) {
    if (!["accept", "merge", "reject"].includes(action)) throw new Error(`Unknown action ${action}`);
    return this.post(`/v1/failure-modes/${enc(id)}/${action}`, body);
  }
  listWatchItems(query) { return this.paginate("/v1/watch-items", query); }
  createWatchItem(body) { return this.post("/v1/watch-items", body); }
  l6Audit() { return this.get("/v1/l6/audit"); }

  /**
   * Native-trace exporter. `exporter.export(trace)` buffers; `flush()` sends batches (<=500).
   * Call `shutdown()` on exit. Errors are passed to onError and never thrown into app code.
   */
  traceExporter(opts = {}) { return new TraceExporter(this, opts); }
}

export class TraceExporter {
  constructor(client, { maxBatch = 100, flushIntervalMs = 5000, onError = () => {}, maxQueue = 10000 } = {}) {
    this.client = client;
    this.maxBatch = Math.min(maxBatch, 500);
    this.onError = onError;
    this.maxQueue = maxQueue;
    this.queue = [];
    this.timer = null;
    if (flushIntervalMs > 0) {
      this.timer = setInterval(() => { this.flush(); }, flushIntervalMs);
      this.timer.unref?.();
    }
  }
  /** Queue a trace: {trace_id, input, output, spans:[...], attributes, source}. */
  export(trace) {
    if (this.queue.length >= this.maxQueue) this.queue.shift(); // drop oldest, never grow unbounded
    this.queue.push(trace);
    if (this.queue.length >= this.maxBatch) void this.flush();
  }
  async flush() {
    while (this.queue.length) {
      const batch = this.queue.splice(0, this.maxBatch);
      try {
        await this.client.ingestTraces(batch);
      } catch (err) {
        this.onError(err, batch);
      }
    }
  }
  async shutdown() {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
    await this.flush();
  }
}

/**
 * OpenTelemetry note: for OTel-instrumented apps prefer the OTLP/HTTP endpoint instead of this
 * helper. Point any OTLP exporter at `${baseUrl}/v1/otlp` with header `Authorization: Bearer <key>`;
 * the exporter appends `/v1/traces`. See otlpConfig().
 */
export function otlpConfig({ baseUrl = DEFAULT_BASE_URL, apiKey }) {
  const root = baseUrl.replace(/\/+$/, "");
  return {
    endpoint: `${root}/v1/otlp`,
    tracesUrl: `${root}/v1/otlp/v1/traces`,
    headers: { Authorization: `Bearer ${apiKey}` },
    env: {
      OTEL_EXPORTER_OTLP_ENDPOINT: `${root}/v1/otlp`,
      OTEL_EXPORTER_OTLP_HEADERS: `Authorization=Bearer ${apiKey}`,
      OTEL_EXPORTER_OTLP_PROTOCOL: "http/json",
    },
  };
}

/** Verify an `X-EvalPlane-Signature` webhook header (hex HMAC-SHA256 of the raw body). Node only. */
export async function verifyWebhook(rawBody, signatureHeader, secret) {
  const { createHmac, timingSafeEqual } = await import("node:crypto");
  const sig = String(signatureHeader || "").replace(/^sha256=/, "");
  const expected = createHmac("sha256", secret).update(rawBody).digest("hex");
  const a = Buffer.from(sig), b = Buffer.from(expected);
  return a.length === b.length && timingSafeEqual(a, b);
}

export default EvalPlane;
