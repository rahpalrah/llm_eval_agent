from fastapi import APIRouter, Depends

from app import audit, auth, db, schemas
from app.errors import ApiError
from app.routers._util import COMMON_RESPONSES, Cursor, Limit, get_or_404
from app.services import calibration as cal

router = APIRouter(prefix="/v1/annotations", tags=["Annotations"], responses=COMMON_RESPONSES)


@router.get("/queue", summary="Open L5 annotation queue (highest priority first)")
def queue(
    limit: Limit = 50,
    cursor: Cursor = None,
    status: str = "open",
    reason: str | None = None,
    p: auth.Principal = Depends(auth.ANNOTATOR),
) -> schemas.Page:
    where, params = ["t.project_id=%s", "t.status=%s"], [p.project_id, status]
    if reason:
        where.append("t.reason=%s")
        params.append(reason)
    page = db.list_page(
        "SELECT t.*, tr.trace_id AS otel_trace_id, tr.input, tr.output FROM annotation_queue t "
        "JOIN traces tr ON tr.id=t.trace_id",
        where,
        params,
        limit,
        cursor,
    )
    page["data"].sort(key=lambda r: -r["priority"])
    return page


@router.post("/{item_id}", summary="Submit a human label for a queued trace", response_model=dict)
def submit(
    item_id: str, body: schemas.AnnotationSubmit, p: auth.Principal = Depends(auth.ANNOTATOR)
):
    with db.tx() as conn:
        q = get_or_404(
            "annotation_queue", p.project_id, item_id, "Annotation item", conn, "FOR UPDATE"
        )
        if q["status"] != "open":
            raise ApiError(409, "conflict", f"Item is already {q['status']}")
        fm_id = None
        if body.failure_mode_key:
            fm = conn.execute(
                "SELECT id FROM failure_modes WHERE project_id=%s AND key=%s",
                (p.project_id, body.failure_mode_key),
            ).fetchone()
            if not fm:
                raise ApiError(
                    422, "unknown_failure_mode", f"Failure mode '{body.failure_mode_key}' not found"
                )
            fm_id = fm["id"]
        new_status = "skipped" if body.label == "skip" else "done"
        label_id = None
        if body.label != "skip":
            ref = {"trace_id": str(q["trace_id"])}
            label_id = conn.execute(
                "INSERT INTO calibration_labels (project_id, failure_mode_id, item_ref, human_label, critique, split, "
                "labeled_by) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                (
                    p.project_id,
                    fm_id,
                    db.J(ref),
                    body.label == "pass",
                    body.critique,
                    cal.assign_split(ref),
                    p.actor,
                ),
            ).fetchone()["id"]
        conn.execute(
            "UPDATE annotation_queue SET status=%s, assigned_to=%s WHERE id=%s",
            (new_status, p.actor, q["id"]),
        )
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "annotation.submit",
            "annotation_queue",
            q["id"],
            {"status": "open"},
            {"status": new_status, "label": body.label, "label_id": label_id},
        )
    return {"id": item_id, "status": new_status, "label_id": str(label_id) if label_id else None}
