from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder

from app import audit, auth, db, schemas
from app.errors import not_found
from app.idempotency import Idem, IdemDep
from app.routers._util import COMMON_RESPONSES, Cursor, Limit
from app.services import sampler

router = APIRouter(prefix="/v1/traces", tags=["Traces"], responses=COMMON_RESPONSES)


def find_trace(conn, project_id: str, ident: str) -> dict:
    row = conn.execute(
        "SELECT * FROM traces WHERE project_id=%s AND (id::text=%s OR trace_id=%s)",
        (project_id, ident, ident),
    ).fetchone()
    if not row:
        raise not_found("Trace")
    return row


def upsert_traces(conn, project_id, traces: list[dict], merge_spans: bool = False) -> list:
    ids = []
    for t in traces:
        spans = t.get("spans") or []
        if merge_spans:
            old = conn.execute(
                "SELECT spans FROM traces WHERE project_id=%s AND trace_id=%s FOR UPDATE",
                (project_id, t["trace_id"]),
            ).fetchone()
            if old:
                seen = {s.get("span_id"): s for s in old["spans"]}
                seen.update({s.get("span_id"): s for s in spans})
                spans = list(seen.values())
                t = {**t, "spans": spans}
        row = conn.execute(
            """INSERT INTO traces (project_id, trace_id, root_span, spans, attributes, input, output, feedback, source)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (project_id, trace_id) DO UPDATE SET
                 root_span = COALESCE(EXCLUDED.root_span, traces.root_span), spans = EXCLUDED.spans,
                 attributes = traces.attributes || EXCLUDED.attributes,
                 input = COALESCE(EXCLUDED.input, traces.input), output = COALESCE(EXCLUDED.output, traces.output),
                 feedback = traces.feedback || EXCLUDED.feedback
               RETURNING id""",
            (
                project_id,
                t["trace_id"],
                db.J(jsonable_encoder(t.get("root_span"))) if t.get("root_span") else None,
                db.J(jsonable_encoder(spans)),
                db.J(jsonable_encoder(t.get("attributes") or {})),
                db.J(jsonable_encoder(t.get("input"))) if t.get("input") is not None else None,
                db.J(jsonable_encoder(t.get("output"))) if t.get("output") is not None else None,
                db.J(jsonable_encoder(t.get("feedback") or {})),
                t.get("source", "api"),
            ),
        ).fetchone()
        ids.append(row["id"])
    return ids


@router.post(
    "",
    response_model=schemas.TraceBatchResult,
    status_code=201,
    summary="Ingest a batch of native traces (<=500)",
)
def ingest(
    body: schemas.TraceBatch, p: auth.Principal = Depends(auth.INGEST), idem: Idem = IdemDep
):
    def go():
        with db.tx() as conn:
            ids = upsert_traces(conn, p.project_id, [t.model_dump() for t in body.traces])
        return {"accepted": len(ids), "ids": ids}

    return idem.run(p, "traces", body.model_dump(), go)


@router.get("", summary="List traces, newest first")
def list_traces(
    limit: Limit = 50,
    cursor: Cursor = None,
    source: str | None = None,
    since: Annotated[datetime | None, Query(description="Only traces created at/after")] = None,
    p: auth.Principal = Depends(auth.READER),
) -> schemas.Page:
    where, params = ["t.project_id=%s"], [p.project_id]
    if source:
        where.append("t.source=%s")
        params.append(source)
    if since:
        where.append("t.created_at >= %s")
        params.append(since)
    page = db.list_page(
        "SELECT t.id, t.project_id, t.trace_id, t.root_span, t.attributes, t.input, t.output, "
        "t.feedback, t.sampled_at, t.source, t.created_at FROM traces t",
        where,
        params,
        limit,
        cursor,
    )
    return page


@router.get("/{trace_id}", summary="One trace with spans and evaluation results")
def get_trace(trace_id: str, p: auth.Principal = Depends(auth.READER)) -> schemas.TraceOut:
    with db.tx() as conn:
        t = find_trace(conn, p.project_id, trace_id)
        results = conn.execute(
            "SELECT r.id, r.evaluator_id, e.name AS evaluator_name, e.layer, r.label, r.score, r.explanation, "
            "r.gating, r.cost_usd, r.latency_ms, r.metadata, r.created_at FROM eval_results r "
            "JOIN evaluators e ON e.id=r.evaluator_id WHERE r.project_id=%s AND r.trace_id=%s "
            "ORDER BY r.created_at",
            (p.project_id, t["id"]),
        ).fetchall()
    return {**t, "results": results}


@router.post(
    "/{trace_id}/feedback",
    response_model=schemas.TraceOut,
    summary="Attach user feedback to a trace",
)
def feedback(trace_id: str, body: schemas.TraceFeedback, p: auth.Principal = Depends(auth.INGEST)):
    with db.tx() as conn:
        t = find_trace(conn, p.project_id, trace_id)
        fb = {**(t["feedback"] or {}), **body.model_dump(exclude_none=True)}
        t = conn.execute(
            "UPDATE traces SET feedback=%s WHERE id=%s RETURNING *", (db.J(fb), t["id"])
        ).fetchone()
        reasons = sampler.on_feedback(conn, p.project_id, t)
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "trace.feedback",
            "trace",
            t["id"],
            None,
            {"feedback": fb, "queued": reasons},
        )
    return t
