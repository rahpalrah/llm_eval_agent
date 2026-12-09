from fastapi import APIRouter, Depends

from app import audit, auth, db, schemas
from app.errors import ApiError, forbidden
from app.routers._util import COMMON_RESPONSES, Cursor, Limit, get_or_404
from app.services import jobs, target_client

router = APIRouter(prefix="/v1", tags=["L6"], responses=COMMON_RESPONSES)


@router.post(
    "/l6/run", status_code=202, summary="Run the L6 advisor and learner now", response_model=dict
)
def run_now(p: auth.Principal = Depends(auth.OPERATOR)):
    with db.tx() as conn:
        ids = [
            jobs.enqueue(conn, k, {"on_demand": True}, p.project_id)
            for k in ("l6.advisor", "l6.learner")
        ]
        audit.log(
            conn, p.project_id, p.actor, "l6.run", "project", p.project_id, None, {"jobs": ids}
        )
    return {"job_ids": ids, "status": "queued"}


@router.get("/recommendations", summary="List recommendations")
def list_recs(
    limit: Limit = 50,
    cursor: Cursor = None,
    status: str | None = None,
    p: auth.Principal = Depends(auth.READER),
) -> schemas.Page:
    where, params = ["t.project_id=%s"], [p.project_id]
    if status:
        where.append("t.status=%s")
        params.append(status)
    return db.list_page("SELECT t.* FROM recommendations t", where, params, limit, cursor)


@router.get("/recommendations/{rec_id}", summary="One recommendation")
def get_rec(rec_id: str, p: auth.Principal = Depends(auth.READER)) -> dict:
    return get_or_404("recommendations", p.project_id, rec_id, "Recommendation")


@router.post("/recommendations/{rec_id}/approve", summary="Approve (loosens=true requires admin)")
def approve(
    rec_id: str, body: schemas.Decision | None = None, p: auth.Principal = Depends(auth.OPERATOR)
) -> dict:
    with db.tx() as conn:
        rec = get_or_404(
            "recommendations", p.project_id, rec_id, "Recommendation", conn, "FOR UPDATE"
        )
        if rec["loosens"] and not p.is_admin:
            raise forbidden(
                "Approving a recommendation that loosens a gate requires the admin role",
                "governance_violation",
            )
        if rec["status"] != "proposed":
            raise ApiError(409, "conflict", f"Recommendation is {rec['status']}, not proposed")
        row = conn.execute(
            "UPDATE recommendations SET status='approved', reviewer=%s, review_reason=%s WHERE id=%s RETURNING *",
            (p.actor, body.reason if body else None, rec["id"]),
        ).fetchone()
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "recommendation.approve",
            "recommendation",
            rec["id"],
            {"status": rec["status"]},
            {
                "status": "approved",
                "reason": body.reason if body else None,
                "loosens": rec["loosens"],
            },
        )
    return row


@router.post("/recommendations/{rec_id}/reject", summary="Reject (reason required)")
def reject(
    rec_id: str, body: schemas.RejectDecision, p: auth.Principal = Depends(auth.OPERATOR)
) -> dict:
    with db.tx() as conn:
        rec = get_or_404(
            "recommendations", p.project_id, rec_id, "Recommendation", conn, "FOR UPDATE"
        )
        if rec["loosens"] and not p.is_admin:
            raise forbidden(
                "Reviewing a recommendation that loosens a gate requires the admin role",
                "governance_violation",
            )
        if rec["status"] != "proposed":
            raise ApiError(409, "conflict", f"Recommendation is {rec['status']}, not proposed")
        row = conn.execute(
            "UPDATE recommendations SET status='rejected', reviewer=%s, review_reason=%s WHERE id=%s RETURNING *",
            (p.actor, body.reason, rec["id"]),
        ).fetchone()
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "recommendation.reject",
            "recommendation",
            rec["id"],
            {"status": rec["status"]},
            {"status": "rejected", "reason": body.reason},
        )
    return row


@router.post("/recommendations/{rec_id}/apply", summary="Apply an approved recommendation")
def apply(rec_id: str, p: auth.Principal = Depends(auth.OPERATOR)) -> dict:
    """Executes the machine-actionable part, if any: an `evaluator_draft` creates a shadow evaluator and accepts
    its failure mode. Everything else is advisory and is only marked applied (a human made the change)."""
    with db.tx() as conn:
        rec = get_or_404(
            "recommendations", p.project_id, rec_id, "Recommendation", conn, "FOR UPDATE"
        )
        if rec["status"] != "approved":
            raise ApiError(409, "conflict", "Only approved recommendations can be applied")
        if rec["loosens"] and not p.is_admin:
            raise forbidden(
                "Applying a loosening recommendation requires the admin role",
                "governance_violation",
            )
        effects = {}
        draft = (rec["evidence"] or {}).get("evaluator_draft")
        if draft:
            from app.services import engine_adapter as ea

            fm_id = (rec["evidence"] or {}).get("failure_mode_id")
            try:
                built = ea.build(
                    {
                        "type": draft["type"],
                        "name": draft["name"],
                        "params": draft.get("params", {}),
                    }
                )
            except ea.BuildError as exc:
                raise ApiError(
                    422, "invalid_evaluator", f"Draft evaluator is invalid: {exc}"
                ) from exc
            if not conn.execute(
                "SELECT 1 FROM evaluators WHERE project_id=%s AND name=%s",
                (p.project_id, draft["name"]),
            ).fetchone():
                ev = conn.execute(
                    "INSERT INTO evaluators (project_id, name, type, version, params, layer, status, failure_mode_id, created_by) "
                    "VALUES (%s,%s,%s,1,%s,%s,'shadow',%s,%s) RETURNING id",
                    (
                        p.project_id,
                        draft["name"],
                        draft["type"],
                        db.J(draft.get("params", {})),
                        getattr(built, "layer", draft["type"].split(".")[0].upper()),
                        fm_id,
                        p.actor,
                    ),
                ).fetchone()
                effects["evaluator_id"] = str(ev["id"])
            if fm_id:
                conn.execute(
                    "UPDATE failure_modes SET status='accepted' WHERE project_id=%s AND id=%s AND status='candidate'",
                    (p.project_id, fm_id),
                )
                effects["failure_mode_accepted"] = fm_id
        row = conn.execute(
            "UPDATE recommendations SET status='applied' WHERE id=%s RETURNING *", (rec["id"],)
        ).fetchone()
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "recommendation.apply",
            "recommendation",
            rec["id"],
            {"status": "approved"},
            {"status": "applied", **effects},
        )
    return {**row, "effects": effects}


# ---- failure modes ----


@router.get("/failure-modes", summary="List failure modes")
def list_fm(
    limit: Limit = 50,
    cursor: Cursor = None,
    status: str | None = None,
    p: auth.Principal = Depends(auth.READER),
) -> schemas.Page:
    where, params = ["t.project_id=%s"], [p.project_id]
    if status:
        where.append("t.status=%s")
        params.append(status)
    return db.list_page("SELECT t.* FROM failure_modes t", where, params, limit, cursor)


@router.post("/failure-modes", status_code=201, summary="Create an accepted failure mode manually")
def create_fm(body: schemas.FailureModeCreate, p: auth.Principal = Depends(auth.OPERATOR)) -> dict:
    with db.tx() as conn:
        if conn.execute(
            "SELECT 1 FROM failure_modes WHERE project_id=%s AND key=%s", (p.project_id, body.key)
        ).fetchone():
            raise ApiError(409, "conflict", f"Failure mode '{body.key}' exists")
        row = conn.execute(
            "INSERT INTO failure_modes (project_id, key, name, definition, pass_criterion, status, "
            "example_trace_ids) VALUES (%s,%s,%s,%s,%s,'accepted',%s) RETURNING *",
            (
                p.project_id,
                body.key,
                body.name,
                body.definition,
                body.pass_criterion,
                db.J(body.example_trace_ids),
            ),
        ).fetchone()
        audit.log(
            conn, p.project_id, p.actor, "failure_mode.create", "failure_mode", row["id"], None, row
        )
    return row


def _fm_transition(p, fm_id, new_status: str, action: str, merged_into=None) -> dict:
    with db.tx() as conn:
        fm = get_or_404("failure_modes", p.project_id, fm_id, "Failure mode", conn, "FOR UPDATE")
        if fm["status"] not in ("candidate", "accepted"):
            raise ApiError(409, "conflict", f"Failure mode is {fm['status']}")
        if new_status == "accepted" and fm["status"] != "candidate":
            raise ApiError(409, "conflict", "Only candidates can be accepted")
        if merged_into:
            tgt = get_or_404(
                "failure_modes", p.project_id, merged_into, "Target failure mode", conn
            )
            if str(tgt["id"]) == str(fm["id"]):
                raise ApiError(422, "validation_error", "Cannot merge a failure mode into itself")
        row = conn.execute(
            "UPDATE failure_modes SET status=%s, merged_into=%s WHERE id=%s RETURNING *",
            (new_status, merged_into, fm["id"]),
        ).fetchone()
        audit.log(
            conn,
            p.project_id,
            p.actor,
            action,
            "failure_mode",
            fm["id"],
            {"status": fm["status"]},
            {"status": new_status, "merged_into": merged_into},
        )
    return row


@router.post("/failure-modes/{fm_id}/accept", summary="Accept a candidate failure mode")
def accept_fm(fm_id: str, p: auth.Principal = Depends(auth.OPERATOR)) -> dict:
    return _fm_transition(p, fm_id, "accepted", "failure_mode.accept")


@router.post("/failure-modes/{fm_id}/reject", summary="Reject a failure mode")
def reject_fm(fm_id: str, p: auth.Principal = Depends(auth.OPERATOR)) -> dict:
    return _fm_transition(p, fm_id, "rejected", "failure_mode.reject")


@router.post("/failure-modes/{fm_id}/merge", summary="Merge into another failure mode")
def merge_fm(
    fm_id: str, body: schemas.FailureModeMerge, p: auth.Principal = Depends(auth.OPERATOR)
) -> dict:
    return _fm_transition(p, fm_id, "merged", "failure_mode.merge", str(body.into))


# ---- watch items ----


@router.get("/watch-items", summary="List watched external sources")
def list_watch(
    limit: Limit = 50, cursor: Cursor = None, p: auth.Principal = Depends(auth.READER)
) -> schemas.Page:
    return db.list_page(
        "SELECT t.* FROM watch_items t", ["t.project_id=%s"], [p.project_id], limit, cursor
    )


@router.post(
    "/watch-items", status_code=201, summary="Watch a URL (changes open a recommendation weekly)"
)
def create_watch(body: schemas.WatchItemCreate, p: auth.Principal = Depends(auth.OPERATOR)) -> dict:
    try:
        target_client.check_url(body.url)
    except target_client.SSRFBlocked as exc:
        raise ApiError(422, "ssrf_blocked", str(exc)) from exc
    with db.tx() as conn:
        if conn.execute(
            "SELECT 1 FROM watch_items WHERE project_id=%s AND name=%s", (p.project_id, body.name)
        ).fetchone():
            raise ApiError(409, "conflict", f"Watch item '{body.name}' exists")
        row = conn.execute(
            "INSERT INTO watch_items (project_id, name, url, kind) VALUES (%s,%s,%s,%s) RETURNING *",
            (p.project_id, body.name, body.url, body.kind),
        ).fetchone()
        audit.log(
            conn, p.project_id, p.actor, "watch_item.create", "watch_item", row["id"], None, row
        )
    return row


# ---- sealed holdout audit ----


@router.get(
    "/l6/audit", summary="Sealed-holdout audit (admin only; the only way to read sealed datasets)"
)
def sealed_audit(p: auth.Principal = Depends(auth.ADMIN)) -> dict:
    with db.tx() as conn:
        out = []
        for d in conn.execute(
            "SELECT * FROM datasets WHERE project_id=%s AND sealed ORDER BY created_at",
            (p.project_id,),
        ).fetchall():
            versions = conn.execute(
                "SELECT * FROM dataset_versions WHERE dataset_id=%s ORDER BY version", (d["id"],)
            ).fetchall()
            for v in versions:
                v["items"] = conn.execute(
                    "SELECT id, external_id, input, reference, context, metadata FROM dataset_items "
                    "WHERE dataset_version_id=%s ORDER BY created_at, id",
                    (v["id"],),
                ).fetchall()
            out.append({**d, "versions": versions})
        trail = conn.execute(
            "SELECT actor, action, entity, entity_id, created_at FROM audit_log WHERE project_id=%s "
            "ORDER BY created_at DESC LIMIT 100",
            (p.project_id,),
        ).fetchall()
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "sealed.read",
            "dataset",
            None,
            None,
            {"datasets": len(out)},
        )
    return {"datasets": out, "audit_log": trail}
