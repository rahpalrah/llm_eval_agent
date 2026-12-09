from fastapi import APIRouter, Depends

from app import audit, auth, db, schemas
from app.errors import ApiError, forbidden
from app.idempotency import Idem, IdemDep
from app.routers._util import COMMON_RESPONSES, Cursor, Limit, get_or_404
from app.services import engine_adapter as ea

router = APIRouter(prefix="/v1", tags=["Evaluators"], responses=COMMON_RESPONSES)


def _layer_for(spec: dict, built) -> str:
    return getattr(built, "layer", None) or spec["type"].split(".")[0].upper()


def _build_or_422(spec: dict):
    try:
        return ea.build(spec)
    except ea.BuildError as exc:
        raise ApiError(422, "invalid_evaluator", str(exc)) from exc
    except ea.EngineUnavailable as exc:
        raise ApiError(503, "engine_unavailable", str(exc)) from exc


@router.get("/evaluator-types", summary="Evaluator types with JSON Schema for params")
def evaluator_types(p: auth.Principal = Depends(auth.READER)) -> dict:
    try:
        return {"data": ea.list_types(), "next_cursor": None}
    except ea.EngineUnavailable as exc:
        raise ApiError(503, "engine_unavailable", str(exc)) from exc


@router.post(
    "/evaluators",
    response_model=schemas.EvaluatorOut,
    status_code=201,
    summary="Create an evaluator (always starts in `shadow`)",
)
def create(
    body: schemas.EvaluatorCreate, p: auth.Principal = Depends(auth.OPERATOR), idem: Idem = IdemDep
):
    spec = {"type": body.type, "name": body.name, "params": body.params}
    built = _build_or_422(spec)

    def go():
        with db.tx() as conn:
            if body.failure_mode_id:
                get_or_404(
                    "failure_modes", p.project_id, body.failure_mode_id, "Failure mode", conn
                )
            if conn.execute(
                "SELECT 1 FROM evaluators WHERE project_id=%s AND name=%s",
                (p.project_id, body.name),
            ).fetchone():
                raise ApiError(
                    409,
                    "conflict",
                    f"Evaluator '{body.name}' exists; PATCH it to create a new version",
                )
            row = conn.execute(
                "INSERT INTO evaluators (project_id, name, type, version, params, layer, status, failure_mode_id, created_by) "
                "VALUES (%s,%s,%s,1,%s,%s,'shadow',%s,%s) RETURNING *",
                (
                    p.project_id,
                    body.name,
                    body.type,
                    db.J(body.params),
                    _layer_for(spec, built),
                    body.failure_mode_id,
                    p.actor,
                ),
            ).fetchone()
            audit.log(
                conn, p.project_id, p.actor, "evaluator.create", "evaluator", row["id"], None, row
            )
        return row

    return idem.run(p, "evaluators", body.model_dump(mode="json"), go)


@router.get("/evaluators", summary="List evaluators (latest version of each by default)")
def list_evaluators(
    limit: Limit = 50,
    cursor: Cursor = None,
    status: str | None = None,
    layer: str | None = None,
    all_versions: bool = False,
    p: auth.Principal = Depends(auth.READER),
) -> schemas.Page:
    where, params = ["t.project_id=%s"], [p.project_id]
    if not all_versions:
        where.append(
            "t.version = (SELECT max(version) FROM evaluators x WHERE x.project_id=t.project_id AND x.name=t.name)"
        )
    if status:
        where.append("t.status=%s")
        params.append(status)
    if layer:
        where.append("t.layer=%s")
        params.append(layer.upper())
    return db.list_page("SELECT t.* FROM evaluators t", where, params, limit, cursor)


@router.get(
    "/evaluators/{evaluator_id}",
    response_model=schemas.EvaluatorOut,
    summary="One evaluator version",
)
def get_evaluator(evaluator_id: str, p: auth.Principal = Depends(auth.READER)):
    return get_or_404("evaluators", p.project_id, evaluator_id, "Evaluator")


@router.get(
    "/evaluators/{evaluator_id}/versions", summary="All versions of this evaluator, newest first"
)
def versions(evaluator_id: str, p: auth.Principal = Depends(auth.READER)) -> schemas.Page:
    e = get_or_404("evaluators", p.project_id, evaluator_id, "Evaluator")
    rows = db.fetchall(
        "SELECT * FROM evaluators WHERE project_id=%s AND name=%s ORDER BY version DESC",
        (p.project_id, e["name"]),
    )
    return {"data": rows, "next_cursor": None}


@router.patch(
    "/evaluators/{evaluator_id}",
    response_model=schemas.EvaluatorOut,
    summary="Change params: creates a new immutable version in `shadow`",
)
def patch(
    evaluator_id: str, body: schemas.EvaluatorPatch, p: auth.Principal = Depends(auth.OPERATOR)
):
    old = get_or_404("evaluators", p.project_id, evaluator_id, "Evaluator")
    spec = {"type": old["type"], "name": old["name"], "params": body.params}
    built = _build_or_422(spec)
    with db.tx() as conn:
        latest = conn.execute(
            "SELECT version AS v FROM evaluators WHERE project_id=%s AND name=%s "
            "ORDER BY version DESC LIMIT 1 FOR UPDATE",
            (p.project_id, old["name"]),
        ).fetchone()["v"]
        row = conn.execute(
            "INSERT INTO evaluators (project_id, name, type, version, params, layer, status, failure_mode_id, created_by) "
            "VALUES (%s,%s,%s,%s,%s,%s,'shadow',%s,%s) RETURNING *",
            (
                p.project_id,
                old["name"],
                old["type"],
                latest + 1,
                db.J(body.params),
                _layer_for(spec, built),
                body.failure_mode_id or old["failure_mode_id"],
                p.actor,
            ),
        ).fetchone()
        # the superseded version stays readable and immutable; it just stops being active
        if old["status"] != "retired":
            conn.execute(
                "UPDATE evaluators SET status='retired' WHERE project_id=%s AND name=%s AND version < %s "
                "AND status <> 'retired'",
                (p.project_id, old["name"], row["version"]),
            )
        audit.log(
            conn, p.project_id, p.actor, "evaluator.new_version", "evaluator", row["id"], old, row
        )
    return row


def check_promotion(conn, p: auth.Principal, body: schemas.EvaluatorStatusChange, ev: dict) -> dict:
    """Governance: promotion to gating needs an approved recommendation id, or admin + reason."""
    basis: dict = {}
    if body.status != "gating":
        return basis
    if body.recommendation_id:
        rec = conn.execute(
            "SELECT * FROM recommendations WHERE project_id=%s AND id=%s",
            (p.project_id, str(body.recommendation_id)),
        ).fetchone()
        if not rec or rec["status"] not in ("approved", "applied", "verified"):
            raise forbidden("The recommendation is missing or not approved", "governance_violation")
        return {"recommendation_id": str(rec["id"]), "rec_key": rec["rec_key"]}
    if p.is_admin and body.reason and body.reason.strip():
        return {"admin_override_reason": body.reason.strip()}
    raise forbidden(
        "Promotion to gating requires an approved recommendation id, or admin role with a reason",
        "governance_violation",
    )


@router.post(
    "/evaluators/{evaluator_id}/status",
    response_model=schemas.EvaluatorOut,
    summary="Change status (promotion to gating is governed)",
)
def set_status(
    evaluator_id: str,
    body: schemas.EvaluatorStatusChange,
    p: auth.Principal = Depends(auth.OPERATOR),
):
    with db.tx() as conn:
        ev = get_or_404("evaluators", p.project_id, evaluator_id, "Evaluator", conn, "FOR UPDATE")
        basis = check_promotion(conn, p, body, ev)
        if ev["status"] == "retired" and body.status != "retired":
            raise ApiError(
                409,
                "conflict",
                "Retired evaluator versions cannot be reactivated; PATCH to create a new version",
            )
        row = conn.execute(
            "UPDATE evaluators SET status=%s WHERE id=%s RETURNING *", (body.status, ev["id"])
        ).fetchone()
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "evaluator.status",
            "evaluator",
            ev["id"],
            {"status": ev["status"]},
            {"status": body.status, "reason": body.reason, **basis},
        )
    return row
