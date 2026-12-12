import json

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import Response

from app import audit, auth, db, schemas
from app.errors import ApiError, forbidden, not_found
from app.idempotency import Idem, IdemDep
from app.routers._util import COMMON_RESPONSES, Cursor, Limit, as_uuid, get_or_404
from app.services import jobs, otel_export, spend, target_client

router = APIRouter(prefix="/v1/runs", tags=["Runs"], responses=COMMON_RESPONSES)


def _run_with_sealed(project_id: str, run_id: str, conn=None) -> dict:
    row = db.fetchone(
        "SELECT r.*, d.sealed FROM runs r JOIN dataset_versions v ON v.id=r.dataset_version_id "
        "JOIN datasets d ON d.id=v.dataset_id WHERE r.project_id=%s AND r.id=%s",
        (project_id, as_uuid(run_id, "Run")),
        conn,
    )
    if not row:
        raise not_found("Run")
    return row


def _guard(run: dict, p: auth.Principal) -> None:
    if run["sealed"] and not p.is_admin:
        raise forbidden("Runs on sealed holdout datasets are admin-only", "sealed_dataset")


def _public(run: dict) -> dict:
    return {k: v for k, v in run.items() if k != "sealed"}


@router.post(
    "",
    response_model=schemas.RunOut,
    status_code=202,
    summary="Create a run (queued; processed by the worker)",
    description="Supply `observations`, or a `target` callback, or neither (client-driven: push via "
    "`POST /v1/runs/{id}/observations` then `POST /v1/runs/{id}/complete`).",
)
def create(
    body: schemas.RunCreate, p: auth.Principal = Depends(auth.OPERATOR), idem: Idem = IdemDep
):
    if body.observations is not None and body.target is not None:
        raise ApiError(422, "validation_error", "Provide either observations or target, not both")
    if body.target:
        try:
            target_client.check_url(body.target.url)
        except target_client.SSRFBlocked as exc:
            raise ApiError(422, "ssrf_blocked", str(exc)) from exc

    def go():
        with db.tx() as conn:
            d = get_or_404("datasets", p.project_id, body.dataset_id, "Dataset", conn)
            if d["sealed"] and not p.is_admin:
                raise forbidden("Runs on sealed holdout datasets are admin-only", "sealed_dataset")
            if body.version is None:
                v = conn.execute(
                    "SELECT * FROM dataset_versions WHERE dataset_id=%s AND frozen ORDER BY version DESC LIMIT 1",
                    (d["id"],),
                ).fetchone()
                if not v:
                    raise ApiError(
                        409,
                        "dataset_version_not_frozen",
                        "Dataset has no frozen version; freeze one first",
                    )
            else:
                v = conn.execute(
                    "SELECT * FROM dataset_versions WHERE dataset_id=%s AND version=%s",
                    (d["id"], body.version),
                ).fetchone()
                if not v:
                    raise not_found("Dataset version")
                if not v["frozen"]:
                    raise ApiError(
                        409, "dataset_version_not_frozen", "Runs require a frozen dataset version"
                    )
            evs = conn.execute(
                "SELECT id, status FROM evaluators WHERE project_id=%s AND id = ANY(%s::uuid[])",
                (p.project_id, [str(e) for e in body.evaluator_ids]),
            ).fetchall()
            if len(evs) != len(set(body.evaluator_ids)):
                raise ApiError(
                    422, "unknown_evaluator", "Some evaluator_ids do not exist in this project"
                )
            if any(e["status"] == "retired" for e in evs):
                raise ApiError(
                    422,
                    "retired_evaluator",
                    "Retired evaluator versions cannot be used in new runs",
                )
            if (
                body.target
                and body.target.headers_secret_ref
                and not conn.execute(
                    "SELECT 1 FROM project_secrets WHERE project_id=%s AND name=%s",
                    (p.project_id, body.target.headers_secret_ref),
                ).fetchone()
            ):
                raise ApiError(
                    422,
                    "unknown_secret",
                    f"Secret '{body.target.headers_secret_ref}' does not exist",
                )
            if body.baseline_run_id:
                get_or_404("runs", p.project_id, body.baseline_run_id, "Baseline run", conn)
            client_driven = body.observations is None and body.target is None
            if not client_driven:
                spend.check(p.project_id, conn=conn)
            cfg = {
                "evaluator_ids": [str(e) for e in body.evaluator_ids],
                "short_circuit": body.short_circuit,
                "sut_family": body.sut_family,
                "client_driven": client_driven,
                "concurrency": body.concurrency,
                "target": body.target.model_dump() if body.target else None,
            }
            run = conn.execute(
                "INSERT INTO runs (project_id, dataset_version_id, config, status, epochs, git_sha, label, baseline_run_id) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
                (
                    p.project_id,
                    v["id"],
                    db.J(cfg),
                    "running" if client_driven else "queued",
                    body.epochs,
                    body.git_sha,
                    body.label,
                    body.baseline_run_id,
                ),
            ).fetchone()
            if body.observations is not None:
                _store_observations(conn, p.project_id, run, body.observations)
            if not client_driven:
                jobs.enqueue(conn, "run.execute", {"run_id": str(run["id"])}, p.project_id)
            audit.log(
                conn,
                p.project_id,
                p.actor,
                "run.create",
                "run",
                run["id"],
                None,
                {
                    "dataset_version_id": v["id"],
                    "epochs": body.epochs,
                    "label": body.label,
                    "client_driven": client_driven,
                },
            )
        return run

    return idem.run(p, "runs", body.model_dump(mode="json"), go)


def _store_observations(conn, project_id, run: dict, observations) -> int:
    items = {}
    for r in conn.execute(
        "SELECT id, external_id FROM dataset_items WHERE dataset_version_id=%s",
        (run["dataset_version_id"],),
    ):
        items[str(r["id"])] = r["id"]
        items[r["external_id"]] = r["id"]
    rows = []
    for o in observations:
        iid = items.get(o.item_id)
        if iid is None:
            raise ApiError(
                422, "unknown_item", f"Item '{o.item_id}' is not in this run's dataset version"
            )
        if o.epoch >= run["epochs"]:
            raise ApiError(
                422, "validation_error", f"epoch {o.epoch} out of range (epochs={run['epochs']})"
            )
        rows.append(
            (
                project_id,
                run["id"],
                iid,
                o.epoch,
                db.J(jsonable_encoder(o.observation.model_dump())),
            )
        )
    conn.cursor().executemany(
        "INSERT INTO run_observations (project_id, run_id, item_id, epoch, observation) VALUES (%s,%s,%s,%s,%s) "
        "ON CONFLICT (run_id, item_id, epoch) DO UPDATE SET observation=EXCLUDED.observation",
        rows,
    )
    return len(rows)


@router.get("", summary="List runs, newest first")
def list_runs(
    limit: Limit = 50,
    cursor: Cursor = None,
    label: str | None = None,
    status: str | None = None,
    p: auth.Principal = Depends(auth.READER),
) -> schemas.Page:
    where, params = ["t.project_id=%s"], [p.project_id]
    if label:
        where.append("t.label=%s")
        params.append(label)
    if status:
        where.append("t.status=%s")
        params.append(status)
    if not p.is_admin:
        where.append(
            "NOT EXISTS (SELECT 1 FROM dataset_versions v JOIN datasets d ON d.id=v.dataset_id "
            "WHERE v.id=t.dataset_version_id AND d.sealed)"
        )
    return db.list_page("SELECT t.* FROM runs t", where, params, limit, cursor)


@router.get("/{run_id}", response_model=schemas.RunOut, summary="Run status and summary")
def get_run(run_id: str, p: auth.Principal = Depends(auth.READER)):
    run = _run_with_sealed(p.project_id, run_id)
    _guard(run, p)
    return _public(run)


@router.get("/{run_id}/results", summary="Evaluation results of a run")
def results(
    run_id: str,
    limit: Limit = 100,
    cursor: Cursor = None,
    evaluator: str | None = None,
    label: str | None = None,
    p: auth.Principal = Depends(auth.READER),
) -> schemas.Page:
    run = _run_with_sealed(p.project_id, run_id)
    _guard(run, p)
    where, params = ["t.project_id=%s", "t.run_id=%s"], [p.project_id, run["id"]]
    if evaluator:
        where.append("e.name=%s")
        params.append(evaluator)
    if label:
        where.append("t.label=%s")
        params.append(label)
    return db.list_page(
        "SELECT t.*, e.name AS evaluator_name, e.layer AS layer, i.external_id AS item_external_id "
        "FROM eval_results t JOIN evaluators e ON e.id=t.evaluator_id "
        "LEFT JOIN dataset_items i ON i.id=t.item_id",
        where,
        params,
        limit,
        cursor,
    )


@router.post(
    "/{run_id}/cancel", response_model=schemas.RunOut, summary="Cancel a queued or running run"
)
def cancel(run_id: str, p: auth.Principal = Depends(auth.OPERATOR)):
    with db.tx() as conn:
        run = _run_with_sealed(p.project_id, run_id, conn)
        _guard(run, p)
        if run["status"] not in ("queued", "running"):
            raise ApiError(409, "conflict", f"Run is already {run['status']}")
        new = conn.execute(
            "UPDATE runs SET status='cancelled', finished_at=now() WHERE id=%s RETURNING *",
            (run["id"],),
        ).fetchone()
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "run.cancel",
            "run",
            run["id"],
            {"status": run["status"]},
            {"status": "cancelled"},
        )
    return new


@router.post(
    "/{run_id}/observations", summary="Client-driven runs: push observations", response_model=dict
)
def push_observations(
    run_id: str, body: schemas.RunObservationsPush, p: auth.Principal = Depends(auth.OPERATOR)
):
    with db.tx() as conn:
        run = _run_with_sealed(p.project_id, run_id, conn)
        _guard(run, p)
        if run["status"] != "running" or not run["config"].get("client_driven"):
            raise ApiError(
                409, "conflict", "Observations can only be pushed to an open client-driven run"
            )
        n = _store_observations(conn, p.project_id, run, body.observations)
    return {"accepted": n}


@router.post(
    "/{run_id}/complete",
    response_model=schemas.RunOut,
    status_code=202,
    summary="Client-driven runs: all observations pushed, start evaluation",
)
def complete(run_id: str, p: auth.Principal = Depends(auth.OPERATOR)):
    with db.tx() as conn:
        run = _run_with_sealed(p.project_id, run_id, conn)
        _guard(run, p)
        if run["status"] != "running" or not run["config"].get("client_driven"):
            raise ApiError(409, "conflict", "Run is not an open client-driven run")
        n = conn.execute(
            "SELECT count(*) AS n FROM run_observations WHERE run_id=%s", (run["id"],)
        ).fetchone()["n"]
        if n == 0:
            raise ApiError(422, "no_observations", "Push observations before completing")
        spend.check(p.project_id, conn=conn)
        new = conn.execute(
            "UPDATE runs SET status='queued', config = config || '{\"client_driven\": false}'::jsonb "
            "WHERE id=%s RETURNING *",
            (run["id"],),
        ).fetchone()
        jobs.enqueue(conn, "run.execute", {"run_id": str(run["id"])}, p.project_id)
        audit.log(
            conn, p.project_id, p.actor, "run.complete", "run", run["id"], None, {"observations": n}
        )
    return new


@router.post(
    "/{run_id}/resume",
    response_model=schemas.RunOut,
    status_code=202,
    summary="Resume a run that stopped at the monthly spending cap",
    description="Only for runs that failed with reason `spend_cap_exceeded`. Cells already scored "
    "are kept and not evaluated (or paid for) again. Refused with `402` while the project is "
    "still at its cap.",
)
def resume(run_id: str, p: auth.Principal = Depends(auth.OPERATOR)):
    with db.tx() as conn:
        run = _run_with_sealed(p.project_id, run_id, conn)
        _guard(run, p)
        if (
            run["status"] != "failed"
            or (run["summary"] or {}).get("reason") != "spend_cap_exceeded"
        ):
            raise ApiError(409, "conflict", "Only a run stopped by the spending cap can be resumed")
        spend.check(p.project_id, conn=conn)
        new = conn.execute(
            "UPDATE runs SET status='queued', finished_at=NULL, "
            "summary = summary - 'reason' - 'error' WHERE id=%s RETURNING *",
            (run["id"],),
        ).fetchone()
        jobs.enqueue(conn, "run.execute", {"run_id": str(run["id"])}, p.project_id)
        audit.log(
            conn, p.project_id, p.actor, "run.resume", "run", run["id"], {"status": "failed"}, None
        )
    return new


@router.get(
    "/{run_id}/export", summary="Export results as JSONL or OTLP logs (gen_ai.evaluation.result)"
)
def export(
    run_id: str,
    format: str = Query("jsonl", pattern="^(jsonl|otlp)$"),
    p: auth.Principal = Depends(auth.OPERATOR),
):
    run = _run_with_sealed(p.project_id, run_id)
    _guard(run, p)
    rows = db.fetchall(
        "SELECT r.*, e.name AS evaluator_name, e.layer, i.external_id, o.observation FROM eval_results r "
        "JOIN evaluators e ON e.id=r.evaluator_id LEFT JOIN dataset_items i ON i.id=r.item_id "
        "LEFT JOIN run_observations o ON o.run_id=r.run_id AND o.item_id=r.item_id AND o.epoch=r.epoch "
        "WHERE r.project_id=%s AND r.run_id=%s ORDER BY r.created_at, r.id",
        (p.project_id, run["id"]),
    )
    if format == "otlp":
        recs = []
        for r in rows:
            md = r["metadata"] or {}
            res = {
                "evaluator": r["evaluator_name"],
                "label": r["label"],
                "score": r["score"],
                "explanation": r["explanation"],
            }
            t, s = otel_export._ids(md.get("otel_trace_id"), md.get("otel_span_id"))
            recs.append(otel_export.build_record(res, t, s))
        return Response(json.dumps(otel_export.build_payload(recs)), media_type="application/json")
    lines = [
        json.dumps(jsonable_encoder({k: v for k, v in r.items() if k != "project_id"}), default=str)
        for r in rows
    ]
    return Response("\n".join(lines) + ("\n" if lines else ""), media_type="application/x-ndjson")
