"""Pydantic models: the OpenAPI contract integrators generate clients from."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Role = Literal["admin", "operator", "annotator", "ingest"]
DatasetKind = Literal["golden", "regression", "adversarial", "synthetic", "calibration", "holdout"]
EvaluatorStatus = Literal["shadow", "report_only", "gating", "retired"]
Label = Literal["pass", "fail", "error", "skip"]


class Out(BaseModel):
    """Response base: unknown columns pass through so additive changes never break clients."""

    model_config = ConfigDict(extra="allow", from_attributes=True)


class ErrorBody(BaseModel):
    code: str = Field(examples=["not_found"])
    message: str
    details: Any = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class Page(BaseModel):
    data: list[Any]
    next_cursor: str | None = Field(None, description="Pass as ?cursor= for the next page")


# ---- projects / keys ----


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200, examples=["Support Copilot"])
    settings: dict = Field(default_factory=dict)


class SpendOut(BaseModel):
    month: date = Field(description="UTC calendar month the spend covers (first day)")
    used_usd: float
    cap_usd: float | None = Field(None, description="Monthly cap; null = no cap")


class SpendCapSet(BaseModel):
    cap_usd: float | None = Field(
        None, ge=0, description="Monthly spending cap in USD; null removes the cap"
    )


class ProjectOut(Out):
    id: UUID
    name: str
    settings: dict = {}
    spend: SpendOut | None = Field(
        None, description="Month-to-date judge spend and the monthly cap (calling project only)"
    )
    created_at: datetime


class ProjectCreated(BaseModel):
    project: ProjectOut
    api_key: str = Field(description="Admin key, shown once", examples=["ep_live_xxxxxxxx"])
    key_id: UUID


class WebhookConfig(BaseModel):
    url: str = Field(examples=["https://hooks.example.com/evalplane"])
    secret: str | None = Field(None, min_length=8, description="HMAC secret; stored encrypted")
    events: list[
        Literal["run.completed", "gate.decided", "recommendation.created", "spend.threshold"]
    ] = Field(
        default_factory=lambda: [
            "run.completed",
            "gate.decided",
            "recommendation.created",
            "spend.threshold",
        ]
    )


class SecretPut(BaseModel):
    headers: dict[str, str] = Field(
        examples=[{"Authorization": "Bearer sk-target"}],
        description="Headers sent to the target endpoint; stored encrypted",
    )


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100, examples=["ci"])
    role: Role = "operator"
    expires_in_days: int | None = Field(
        None,
        ge=1,
        le=365,
        description="Key lifetime in days. Omit for the server default "
        "(EVALPLANE_KEY_DEFAULT_TTL_DAYS; no expiry when unset).",
    )


class ApiKeyRotate(BaseModel):
    grace_hours: int = Field(
        24,
        ge=0,
        le=720,
        description="How long the old key keeps working. 0 revokes it immediately.",
    )


class ApiKeyOut(Out):
    id: UUID
    name: str
    prefix: str
    role: Role
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None
    created_at: datetime
    expires_at: datetime | None = None
    rotated_from: UUID | None = None


class ApiKeyCreated(ApiKeyOut):
    key: str = Field(description="Plaintext key, shown once")


# ---- traces ----


class TraceIn(BaseModel):
    trace_id: str = Field(
        min_length=1, max_length=64, examples=["4bf92f3577b34da6a3ce929d0e0e4736"]
    )
    spans: list[dict] = Field(default_factory=list)
    input: Any = None
    output: Any = None
    attributes: dict = Field(default_factory=dict)
    feedback: dict = Field(default_factory=dict)
    source: str = "api"


class TraceBatch(BaseModel):
    traces: list[TraceIn] = Field(max_length=500)

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "traces": [
                    {
                        "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
                        "input": "Where is my order?",
                        "output": "It ships tomorrow.",
                        "spans": [{"span_id": "00f067aa0ba902b7", "name": "chat", "kind": "chat"}],
                    }
                ]
            }
        }
    )


class TraceBatchResult(BaseModel):
    accepted: int
    ids: list[UUID]


class TraceOut(Out):
    id: UUID
    trace_id: str
    root_span: dict | None = None
    spans: list = []
    attributes: dict = {}
    input: Any = None
    output: Any = None
    feedback: dict = {}
    sampled_at: datetime | None = None
    source: str
    created_at: datetime


class TraceFeedback(BaseModel):
    rating: Literal["up", "down"] | None = None
    score: float | None = None
    comment: str | None = Field(None, max_length=4000)
    flagged: bool = False


# ---- datasets ----


class DatasetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200, examples=["support-golden"])
    kind: DatasetKind = "golden"
    sealed: bool | None = Field(
        None, description="Holdout only. Defaults to true for kind=holdout."
    )


class DatasetOut(Out):
    id: UUID
    name: str
    kind: DatasetKind
    sealed: bool
    created_at: datetime
    latest_version: int | None = None
    latest_frozen_version: int | None = None


class ItemIn(BaseModel):
    external_id: str = Field(min_length=1, max_length=200, examples=["q-001"])
    input: Any
    reference: Any = None
    context: list[str] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)


class ItemsAdd(BaseModel):
    items: list[ItemIn] = Field(min_length=1, max_length=1000)
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "items": [
                    {
                        "external_id": "q-001",
                        "input": "2+2?",
                        "reference": "4",
                        "metadata": {"cluster": "math"},
                    }
                ]
            }
        }
    )


class ItemsAdded(BaseModel):
    dataset_id: UUID
    version: int
    frozen: bool
    added: int
    item_count: int


class VersionOut(Out):
    id: UUID
    dataset_id: UUID
    version: int
    frozen: bool
    item_count: int
    created_at: datetime


class ItemOut(Out):
    id: UUID
    external_id: str
    input: Any = None
    reference: Any = None
    context: list = []
    metadata: dict = {}
    source_trace_id: UUID | None = None


class FromTraces(BaseModel):
    trace_ids: list[str] = Field(
        min_length=1, max_length=1000, description="Trace ids or trace UUIDs"
    )
    reference_from_output: bool = Field(False, description="Use the trace output as the reference")


# ---- evaluators ----


class EvaluatorSpec(BaseModel):
    type: str = Field(examples=["l1.json_schema"])
    name: str | None = None
    params: dict = Field(default_factory=dict)


class EvaluatorCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120, examples=["no_pii"])
    type: str = Field(examples=["l1.pii"])
    params: dict = Field(default_factory=dict)
    failure_mode_id: UUID | None = None


class EvaluatorPatch(BaseModel):
    params: dict
    failure_mode_id: UUID | None = None


class EvaluatorStatusChange(BaseModel):
    status: EvaluatorStatus
    recommendation_id: UUID | None = Field(
        None, description="Approved recommendation authorising promotion"
    )
    reason: str | None = Field(
        None, max_length=2000, description="Required with admin role when no recommendation"
    )


class EvaluatorOut(Out):
    id: UUID
    name: str
    type: str
    version: int
    params: dict
    layer: str
    status: EvaluatorStatus
    failure_mode_id: UUID | None = None
    created_by: str | None = None
    created_at: datetime


class CaseIn(BaseModel):
    id: str = "case-1"
    input: Any = None
    reference: Any = None
    context: list[str] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)


class ObservationIn(BaseModel):
    output: Any = None
    trajectory: list[dict] = Field(default_factory=list)
    retrieved: list[str] = Field(default_factory=list)
    final_state: dict | None = None
    usage: dict = Field(default_factory=dict)
    transcript: list[dict] = Field(default_factory=list)
    trace_id: str | None = None
    span_id: str | None = None


class EvaluateRequest(BaseModel):
    case: CaseIn
    observation: ObservationIn
    evaluators: list[UUID | EvaluatorSpec] = Field(
        min_length=1, max_length=50, description="Evaluator ids or inline specs"
    )
    sut_family: str | None = None
    short_circuit: bool = True
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "case": {"id": "c1", "input": "hi", "reference": "hello"},
                "observation": {"output": "hello"},
                "evaluators": [{"type": "l1.exact_match", "name": "exact", "params": {}}],
            }
        }
    )


class ResultOut(Out):
    evaluator: str
    evaluator_version: str
    layer: str
    label: Label
    score: float | None = None
    explanation: str = ""
    gating: bool = False
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    metadata: dict = {}


class EvaluateResponse(BaseModel):
    results: list[ResultOut]
    passed: bool = Field(description="No gating result failed or errored")
    latency_ms: float
    mode: Literal["full", "guardrail"]


# ---- runs ----


class TargetConfig(BaseModel):
    url: str = Field(examples=["https://sut.example.com/invoke"])
    headers_secret_ref: str | None = Field(
        None, description="Name of a secret stored via PUT /v1/secrets/{name}"
    )
    timeout_s: float = Field(30.0, gt=0, le=300)
    mode: Literal["single", "multiturn"] = "single"


class RunObservation(BaseModel):
    item_id: str = Field(description="Dataset item id (uuid) or its external_id")
    epoch: int = Field(0, ge=0)
    observation: ObservationIn


class RunCreate(BaseModel):
    dataset_id: UUID
    version: int | None = Field(None, description="Frozen dataset version; default latest frozen")
    evaluator_ids: list[UUID] = Field(min_length=1, max_length=100)
    epochs: int = Field(1, ge=1, le=50)
    observations: list[RunObservation] | None = None
    target: TargetConfig | None = None
    short_circuit: bool = True
    sut_family: str | None = None
    git_sha: str | None = None
    label: str | None = None
    baseline_run_id: UUID | None = None
    concurrency: int = Field(4, ge=1, le=32)
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "dataset_id": "00000000-0000-0000-0000-000000000000",
                "evaluator_ids": ["00000000-0000-0000-0000-000000000001"],
                "epochs": 3,
                "git_sha": "abc1234",
                "short_circuit": True,
                "target": {
                    "url": "https://sut.example.com/invoke",
                    "timeout_s": 30,
                    "mode": "single",
                },
            }
        }
    )


class RunOut(Out):
    id: UUID
    dataset_version_id: UUID
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    epochs: int
    config: dict = {}
    git_sha: str | None = None
    label: str | None = None
    baseline_run_id: UUID | None = None
    summary: dict = {}
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime


class RunObservationsPush(BaseModel):
    observations: list[RunObservation] = Field(min_length=1, max_length=1000)


class EvalResultOut(Out):
    id: UUID
    run_id: UUID | None = None
    trace_id: UUID | None = None
    item_id: UUID | None = None
    epoch: int
    evaluator_id: UUID
    evaluator_name: str | None = None
    label: Label
    score: float | None = None
    explanation: str = ""
    gating: bool
    cost_usd: float
    latency_ms: float
    metadata: dict = {}
    created_at: datetime


# ---- gates ----


class GateRequest(BaseModel):
    candidate_run_id: UUID
    baseline_run_id: UUID | None = None
    policy: dict = Field(
        examples=[
            {
                "checks": [{"evaluator": "no_pii", "kind": "absolute", "max_failures": 0}],
                "require_calibrated_judges": True,
            }
        ]
    )


class GateOut(Out):
    id: UUID
    candidate_run_id: UUID
    baseline_run_id: UUID | None = None
    policy: dict
    decision: dict
    created_at: datetime


# ---- calibration ----


class LabelIn(BaseModel):
    failure_mode_id: UUID | None = None
    evaluator_id: UUID | None = None
    item_ref: dict = Field(
        description="One of {trace_id}, {run_id,item_id,epoch}, {case, observation}"
    )
    human_label: bool = Field(description="true = pass")
    critique: str = ""
    split: Literal["train", "dev", "test"] | None = Field(
        None, description="Assigned deterministically if omitted"
    )
    rubric_version: int = 1


class LabelsBatch(BaseModel):
    labels: list[LabelIn] = Field(min_length=1, max_length=1000)


class CalibrateRequest(BaseModel):
    split: Literal["dev", "test"] = "dev"
    targets: dict = Field(default_factory=lambda: {"kappa": 0.6, "tpr": 0.8, "tnr": 0.8})


class CalibrationOut(Out):
    id: UUID
    evaluator_id: UUID
    evaluator_version: int
    split: str
    metrics: dict
    passed: bool
    targets: dict
    created_at: datetime


# ---- annotations / online ----


class AnnotationSubmit(BaseModel):
    label: Literal["pass", "fail", "skip"]
    critique: str = ""
    failure_mode_key: str | None = None


class OnlineRuleIn(BaseModel):
    evaluator_ids: list[UUID] = Field(default_factory=list)
    sample_rate: float = Field(0.1, ge=0, le=1)
    filters: dict = Field(default_factory=dict, examples=[{"source": "otlp"}])
    enabled: bool = True


class OnlineRulePatch(BaseModel):
    evaluator_ids: list[UUID] | None = None
    sample_rate: float | None = Field(None, ge=0, le=1)
    filters: dict | None = None
    enabled: bool | None = None


# ---- L6 ----


class Decision(BaseModel):
    reason: str | None = Field(None, max_length=2000)


class RejectDecision(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


class FailureModeCreate(BaseModel):
    key: str = Field(
        min_length=1,
        max_length=80,
        pattern=r"^[a-z0-9][a-z0-9_.-]*$",
        examples=["hallucinated_policy"],
    )
    name: str
    definition: str = ""
    pass_criterion: str = ""
    example_trace_ids: list[str] = Field(default_factory=list)


class FailureModeMerge(BaseModel):
    into: UUID


class WatchItemCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: str
    kind: str = "page"
