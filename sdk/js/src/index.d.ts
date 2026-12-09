export type Json = null | boolean | number | string | Json[] | { [k: string]: Json };
export type Label = "pass" | "fail" | "error" | "skip";
export type Page<T> = { data: T[]; next_cursor: string | null };

export interface ClientOptions {
  apiKey?: string;
  baseUrl?: string;
  maxRetries?: number;
  timeoutMs?: number;
  backoffBaseMs?: number;
  fetch?: typeof fetch;
  sleep?: (ms: number) => Promise<void>;
}

export class EvalPlaneError extends Error {
  status: number;
  code: string;
  details: unknown;
  requestId: string | null;
}

export interface EvalCase { id: string; input: unknown; reference?: unknown; context?: string[]; metadata?: Record<string, unknown> }
export interface Observation {
  output: unknown;
  trajectory?: { tool: string; args: Record<string, unknown>; result?: unknown }[];
  retrieved?: string[];
  final_state?: Record<string, unknown> | null;
  usage?: { input_tokens?: number; output_tokens?: number; cost_usd?: number; latency_ms?: number; steps?: number };
  trace_id?: string;
  span_id?: string;
}
export interface EvalResult {
  evaluator: string; evaluator_version: string | number; layer: string; label: Label;
  score?: number | null; explanation?: string; gating?: boolean; cost_usd?: number; latency_ms?: number;
  metadata?: Record<string, unknown>;
}
export type EvaluatorRef = string | { type: string; name?: string; params?: Record<string, unknown> };

export interface GateCheck { evaluator: string; kind: "absolute" | "non_regression" | "ceiling" | "floor"; [k: string]: unknown }
export interface GatePolicy { checks: GateCheck[]; require_calibrated_judges?: boolean }
export interface GateDecision {
  id?: string;
  passed: boolean;
  pass_all_rate?: number;
  checks: { evaluator: string; kind: string; passed: boolean; observed?: number | null; ci95?: [number, number] | null; reason?: string }[];
}
export interface Run {
  id: string; status: "queued" | "running" | "succeeded" | "failed" | "cancelled";
  label?: string; epochs?: number; git_sha?: string; baseline_run_id?: string | null; summary?: Record<string, unknown>;
  [k: string]: unknown;
}
export interface CreateRunBody {
  dataset_id: string; version?: number; evaluator_ids: string[]; epochs?: number;
  observations?: { item_id: string; epoch?: number; observation: Observation }[];
  target?: { url: string; headers_secret_ref?: string; timeout_s?: number; mode?: "single" | "multiturn" };
  short_circuit?: boolean; sut_family?: string; git_sha?: string; baseline_run_id?: string; label?: string;
}
export interface TraceInput {
  trace_id?: string; input?: unknown; output?: unknown; spans?: Record<string, unknown>[];
  attributes?: Record<string, unknown>; source?: string; [k: string]: unknown;
}
export interface GuardrailResult { allowed: boolean; blocked: EvalResult[]; results: EvalResult[]; error?: unknown }

export class TraceExporter {
  constructor(client: EvalPlane, opts?: { maxBatch?: number; flushIntervalMs?: number; maxQueue?: number; onError?: (e: unknown, batch: TraceInput[]) => void });
  export(trace: TraceInput): void;
  flush(): Promise<void>;
  shutdown(): Promise<void>;
}

export class EvalPlane {
  constructor(opts?: ClientOptions);
  apiKey?: string;
  baseUrl: string;
  request<T = any>(method: string, path: string, opts?: { query?: Record<string, unknown>; body?: unknown; headers?: Record<string, string>; idempotencyKey?: string; auth?: boolean; raw?: boolean }): Promise<T>;
  get<T = any>(path: string, query?: Record<string, unknown>): Promise<T>;
  post<T = any>(path: string, body?: unknown, opts?: { idempotencyKey?: string }): Promise<T>;
  paginate<T = any>(path: string, query?: Record<string, unknown>): AsyncGenerator<T, void, undefined>;
  collect<T>(iter: AsyncIterable<T>, max?: number): Promise<T[]>;

  health(): Promise<any>;
  createProject(name: string, bootstrapToken: string, settings?: Record<string, unknown>): Promise<any>;
  me(): Promise<any>;
  createApiKey(b: { name: string; role: "admin" | "operator" | "annotator" | "ingest" }): Promise<any>;
  listApiKeys(q?: Record<string, unknown>): AsyncGenerator<any>;
  revokeApiKey(id: string): Promise<any>;

  ingestTraces(traces: TraceInput[]): Promise<any>;
  listTraces(q?: Record<string, unknown>): AsyncGenerator<any>;
  listTracesPage(q?: Record<string, unknown>): Promise<Page<any>>;
  getTrace(id: string): Promise<any>;
  traceFeedback(id: string, feedback: Record<string, unknown>): Promise<any>;

  createDataset(b: { name: string; kind?: string; [k: string]: unknown }): Promise<any>;
  listDatasets(q?: Record<string, unknown>): AsyncGenerator<any>;
  addDatasetItems(id: string, items: Record<string, unknown>[]): Promise<any>;
  freezeDatasetVersion(id: string, version: number): Promise<any>;
  listDatasetItems(id: string, q?: Record<string, unknown>): AsyncGenerator<any>;
  datasetItemsFromTraces(id: string, body: Record<string, unknown>): Promise<any>;

  evaluatorTypes(): Promise<any>;
  createEvaluator(b: Record<string, unknown>): Promise<any>;
  listEvaluators(q?: Record<string, unknown>): AsyncGenerator<any>;
  updateEvaluator(id: string, patch: Record<string, unknown>): Promise<any>;
  setEvaluatorStatus(id: string, b: { status: string; recommendation_id?: string; reason?: string }): Promise<any>;
  calibrateEvaluator(id: string, o?: { split?: "dev" | "test"; targets?: { kappa?: number; tpr?: number; tnr?: number } }): Promise<any>;
  listCalibrations(id: string, q?: Record<string, unknown>): AsyncGenerator<any>;

  evaluateRaw(b: { case: EvalCase; observation: Observation; evaluators: EvaluatorRef[] }, o?: { mode?: "guardrail" }): Promise<{ results: EvalResult[] }>;
  evaluate(o: { input: unknown; output: unknown; reference?: unknown; context?: string[]; metadata?: Record<string, unknown>; observation?: Partial<Observation>; evaluators: EvaluatorRef[]; failOpen?: boolean }): Promise<GuardrailResult>;

  createRun(b: CreateRunBody): Promise<Run>;
  getRun(id: string): Promise<Run>;
  listRunResults(id: string, q?: Record<string, unknown>): AsyncGenerator<any>;
  cancelRun(id: string): Promise<Run>;
  pushObservations(id: string, obs: { item_id: string; epoch?: number; observation: Observation }[]): Promise<any>;
  completeRun(id: string): Promise<Run>;
  correctedRates(id: string): Promise<any>;
  exportRun(id: string, format?: "jsonl" | "otlp"): Promise<string>;
  waitForRun(id: string, o?: { intervalMs?: number; timeoutMs?: number }): Promise<Run>;

  evaluateGate(b: { candidate_run_id: string; baseline_run_id?: string; policy: GatePolicy }): Promise<GateDecision>;
  getGate(id: string): Promise<GateDecision>;

  addCalibrationLabels(labels: Record<string, unknown>[]): Promise<any>;
  listCalibrationLabels(q?: Record<string, unknown>): AsyncGenerator<any>;
  annotationQueue(q?: Record<string, unknown>): AsyncGenerator<any>;
  annotate(id: string, b: { label: "pass" | "fail" | "skip"; critique?: string; failure_mode_key?: string }): Promise<any>;

  createOnlineRule(b: Record<string, unknown>): Promise<any>;
  listOnlineRules(q?: Record<string, unknown>): AsyncGenerator<any>;
  updateOnlineRule(id: string, patch: Record<string, unknown>): Promise<any>;

  runL6(): Promise<any>;
  listRecommendations(q?: Record<string, unknown>): AsyncGenerator<any>;
  approveRecommendation(id: string, reason?: string): Promise<any>;
  rejectRecommendation(id: string, reason: string): Promise<any>;
  applyRecommendation(id: string): Promise<any>;
  listFailureModes(q?: Record<string, unknown>): AsyncGenerator<any>;
  createFailureMode(b: Record<string, unknown>): Promise<any>;
  failureModeAction(id: string, action: "accept" | "merge" | "reject", body?: Record<string, unknown>): Promise<any>;
  listWatchItems(q?: Record<string, unknown>): AsyncGenerator<any>;
  createWatchItem(b: Record<string, unknown>): Promise<any>;
  l6Audit(): Promise<any>;

  traceExporter(opts?: ConstructorParameters<typeof TraceExporter>[1]): TraceExporter;
}

export function parseRetryAfter(value: string | number | null | undefined, now?: number): number | null;
export function otlpConfig(o: { baseUrl?: string; apiKey: string }): {
  endpoint: string; tracesUrl: string; headers: Record<string, string>; env: Record<string, string>;
};
export function verifyWebhook(rawBody: string | Buffer, signatureHeader: string, secret: string): Promise<boolean>;
export const DEFAULT_BASE_URL: string;
export default EvalPlane;
