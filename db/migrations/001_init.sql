-- EvalPlane initial schema. Forward-only; applied by app/migrate.py inside one transaction.
-- Every tenant table carries project_id and is filtered by it in every query.

CREATE TABLE IF NOT EXISTS projects (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    settings jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS api_keys (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name text NOT NULL,
    prefix text NOT NULL,
    key_hash text NOT NULL UNIQUE,
    role text NOT NULL CHECK (role IN ('admin','operator','annotator','ingest')),
    revoked_at timestamptz,
    last_used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS api_keys_project_idx ON api_keys (project_id);

CREATE TABLE IF NOT EXISTS project_secrets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name text NOT NULL,
    value_enc text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, name)
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    key text NOT NULL,
    request_hash text NOT NULL,
    status_code int,
    response jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, key)
);

CREATE TABLE IF NOT EXISTS traces (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    trace_id text NOT NULL,
    root_span jsonb,
    spans jsonb NOT NULL DEFAULT '[]'::jsonb,
    attributes jsonb NOT NULL DEFAULT '{}'::jsonb,
    input jsonb,
    output jsonb,
    feedback jsonb NOT NULL DEFAULT '{}'::jsonb,
    sampled_at timestamptz,
    source text NOT NULL DEFAULT 'api',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, trace_id)
);
CREATE INDEX IF NOT EXISTS traces_project_created_idx ON traces (project_id, created_at);
CREATE INDEX IF NOT EXISTS traces_unsampled_idx ON traces (created_at) WHERE sampled_at IS NULL;

CREATE TABLE IF NOT EXISTS datasets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name text NOT NULL,
    kind text NOT NULL DEFAULT 'golden'
        CHECK (kind IN ('golden','regression','adversarial','synthetic','calibration','holdout')),
    sealed boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, name),
    CHECK (NOT sealed OR kind = 'holdout')
);

CREATE TABLE IF NOT EXISTS dataset_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    dataset_id uuid NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    version int NOT NULL,
    frozen boolean NOT NULL DEFAULT false,
    item_count int NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (dataset_id, version)
);

CREATE TABLE IF NOT EXISTS dataset_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    dataset_version_id uuid NOT NULL REFERENCES dataset_versions(id) ON DELETE CASCADE,
    external_id text NOT NULL,
    input jsonb,
    reference jsonb,
    context jsonb NOT NULL DEFAULT '[]'::jsonb,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    source_trace_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (dataset_version_id, external_id)
);

CREATE TABLE IF NOT EXISTS failure_modes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    key text NOT NULL,
    name text NOT NULL,
    definition text NOT NULL DEFAULT '',
    pass_criterion text NOT NULL DEFAULT '',
    status text NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate','accepted','merged','rejected','retired')),
    version int NOT NULL DEFAULT 1,
    example_trace_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
    merged_into uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, key)
);

CREATE TABLE IF NOT EXISTS evaluators (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name text NOT NULL,
    type text NOT NULL,
    version int NOT NULL DEFAULT 1,
    params jsonb NOT NULL DEFAULT '{}'::jsonb,
    layer text NOT NULL CHECK (layer IN ('L1','L2','L3','L4','L5','L6')),
    status text NOT NULL DEFAULT 'shadow'
        CHECK (status IN ('shadow','report_only','gating','retired')),
    failure_mode_id uuid REFERENCES failure_modes(id),
    created_by text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, name, version)
);

CREATE TABLE IF NOT EXISTS runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    dataset_version_id uuid NOT NULL REFERENCES dataset_versions(id),
    config jsonb NOT NULL DEFAULT '{}'::jsonb,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','running','succeeded','failed','cancelled')),
    epochs int NOT NULL DEFAULT 1 CHECK (epochs BETWEEN 1 AND 100),
    git_sha text,
    label text,
    baseline_run_id uuid REFERENCES runs(id),
    summary jsonb NOT NULL DEFAULT '{}'::jsonb,
    started_at timestamptz,
    finished_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS runs_project_created_idx ON runs (project_id, created_at);

CREATE TABLE IF NOT EXISTS run_observations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    run_id uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    item_id uuid NOT NULL REFERENCES dataset_items(id),
    epoch int NOT NULL DEFAULT 0,
    observation jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, item_id, epoch)
);

CREATE TABLE IF NOT EXISTS eval_results (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    run_id uuid REFERENCES runs(id) ON DELETE CASCADE,
    trace_id uuid REFERENCES traces(id) ON DELETE CASCADE,
    item_id uuid REFERENCES dataset_items(id),
    epoch int NOT NULL DEFAULT 0,
    evaluator_id uuid NOT NULL REFERENCES evaluators(id),
    label text NOT NULL CHECK (label IN ('pass','fail','error','skip')),
    score double precision,
    explanation text NOT NULL DEFAULT '',
    gating boolean NOT NULL DEFAULT false,
    cost_usd double precision NOT NULL DEFAULT 0,
    latency_ms double precision NOT NULL DEFAULT 0,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS eval_results_run_idx ON eval_results (run_id, created_at);
CREATE INDEX IF NOT EXISTS eval_results_trace_idx ON eval_results (trace_id);
CREATE INDEX IF NOT EXISTS eval_results_project_idx ON eval_results (project_id, created_at);

CREATE TABLE IF NOT EXISTS calibration_labels (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    failure_mode_id uuid REFERENCES failure_modes(id),
    evaluator_id uuid REFERENCES evaluators(id),
    item_ref jsonb NOT NULL,
    human_label boolean NOT NULL,
    critique text NOT NULL DEFAULT '',
    split text NOT NULL CHECK (split IN ('train','dev','test')),
    rubric_version int NOT NULL DEFAULT 1,
    labeled_by text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS calibration_labels_project_idx ON calibration_labels (project_id, split);

CREATE TABLE IF NOT EXISTS calibrations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    evaluator_id uuid NOT NULL REFERENCES evaluators(id) ON DELETE CASCADE,
    evaluator_version int NOT NULL,
    split text NOT NULL CHECK (split IN ('train','dev','test')),
    metrics jsonb NOT NULL,
    passed boolean NOT NULL,
    targets jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS calibrations_evaluator_idx ON calibrations (evaluator_id, created_at);

CREATE TABLE IF NOT EXISTS annotation_queue (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    trace_id uuid NOT NULL REFERENCES traces(id) ON DELETE CASCADE,
    reason text NOT NULL CHECK (reason IN
        ('random','flagged','negative_feedback','drift','novelty','calibration')),
    priority int NOT NULL DEFAULT 0,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','skipped')),
    assigned_to text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS annotation_queue_project_idx ON annotation_queue (project_id, status, priority DESC);
CREATE UNIQUE INDEX IF NOT EXISTS annotation_queue_open_uniq
    ON annotation_queue (project_id, trace_id, reason) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS online_rules (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    evaluator_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
    sample_rate double precision NOT NULL DEFAULT 0.1 CHECK (sample_rate BETWEEN 0 AND 1),
    filters jsonb NOT NULL DEFAULT '{}'::jsonb,
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS gate_decisions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    candidate_run_id uuid NOT NULL REFERENCES runs(id),
    baseline_run_id uuid REFERENCES runs(id),
    policy jsonb NOT NULL,
    decision jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS recommendations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    rec_key text NOT NULL,
    trigger text NOT NULL,
    target text NOT NULL DEFAULT '',
    change jsonb NOT NULL DEFAULT '{}'::jsonb,
    why text NOT NULL DEFAULT '',
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
    expected_impact text NOT NULL DEFAULT '',
    risk text NOT NULL DEFAULT '',
    confidence text NOT NULL DEFAULT 'medium' CHECK (confidence IN ('high','medium','low')),
    reversible boolean NOT NULL DEFAULT true,
    status text NOT NULL DEFAULT 'proposed'
        CHECK (status IN ('proposed','approved','rejected','applied','verified')),
    reviewer text,
    review_reason text,
    loosens boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, rec_key)
);

CREATE TABLE IF NOT EXISTS watch_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name text NOT NULL,
    url text NOT NULL,
    kind text NOT NULL DEFAULT 'page',
    last_hash text,
    last_checked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, name)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid REFERENCES projects(id) ON DELETE CASCADE,
    actor text NOT NULL,
    action text NOT NULL,
    entity text NOT NULL,
    entity_id text,
    before jsonb,
    after jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_log_project_idx ON audit_log (project_id, created_at);

CREATE TABLE IF NOT EXISTS jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid REFERENCES projects(id) ON DELETE CASCADE,
    kind text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','succeeded','failed')),
    attempts int NOT NULL DEFAULT 0,
    run_after timestamptz NOT NULL DEFAULT now(),
    locked_by text,
    locked_at timestamptz,
    error text,
    dedupe_key text,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
CREATE INDEX IF NOT EXISTS jobs_claim_idx ON jobs (run_after) WHERE status = 'queued';
CREATE UNIQUE INDEX IF NOT EXISTS jobs_dedupe_uniq ON jobs (dedupe_key) WHERE dedupe_key IS NOT NULL;
