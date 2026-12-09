from fastapi import APIRouter, Depends

from app import audit, auth, db, schemas
from app.errors import ApiError, forbidden
from app.idempotency import Idem, IdemDep
from app.routers._util import COMMON_RESPONSES, Cursor, Limit, as_uuid, get_or_404
from app.services import events
from app.services.gates import run_gate_view

router = APIRouter(prefix="/v1/gates", tags=["Gates"], responses=COMMON_RESPONSES)


def _load_run(conn, p, run_id, what):
    run = conn.execute(
        "SELECT r.*, d.sealed FROM runs r JOIN dataset_versions v ON v.id=r.dataset_version_id "
        "JOIN datasets d ON d.id=v.dataset_id WHERE r.project_id=%s AND r.id=%s",
        (p.project_id, as_uuid(run_id, what)),
    ).fetchone()
    if not run:
        raise ApiError(404, "not_found", f"{what} not found")
    if run["sealed"] and not p.is_admin:
        raise forbidden("Runs on sealed holdout datasets are admin-only", "sealed_dataset")
    if run["status"] != "succeeded":
        raise ApiError(409, "run_not_complete", f"{what} is {run['status']}, not succeeded")
    return run


@router.post(
    "/evaluate",
    response_model=schemas.GateOut,
    summary="Evaluate a gate policy for a candidate run (stored)",
    description="`non_regression` blocks only when the paired-difference 95% CI lies wholly below `-tolerance`. "
    "No weighted composite.",
)
def evaluate(
    body: schemas.GateRequest, p: auth.Principal = Depends(auth.OPERATOR), idem: Idem = IdemDep
):
    def go():
        from evalplane_engine import gating

        with db.tx() as conn:
            cand = _load_run(conn, p, body.candidate_run_id, "Candidate run")
            base_id = body.baseline_run_id or cand["baseline_run_id"]
            base = _load_run(conn, p, base_id, "Baseline run") if base_id else None
            cview = run_gate_view(conn, p.project_id, cand["id"])
            bview = run_gate_view(conn, p.project_id, base["id"]) if base else None
        try:
            decision = dict(gating.evaluate_gate(body.policy, cview, bview))
        except (KeyError, TypeError, ValueError) as exc:
            raise ApiError(422, "invalid_policy", f"Invalid gate policy: {exc}") from exc
        with db.tx() as conn:
            row = conn.execute(
                "INSERT INTO gate_decisions (project_id, candidate_run_id, baseline_run_id, policy, decision) "
                "VALUES (%s,%s,%s,%s,%s) RETURNING *",
                (
                    p.project_id,
                    cand["id"],
                    base["id"] if base else None,
                    db.J(body.policy),
                    db.J(decision),
                ),
            ).fetchone()
            audit.log(
                conn,
                p.project_id,
                p.actor,
                "gate.decide",
                "gate_decision",
                row["id"],
                None,
                {"passed": decision["passed"], "candidate_run_id": cand["id"]},
            )
            events.emit(
                conn,
                p.project_id,
                "gate.decided",
                {
                    "gate_id": str(row["id"]),
                    "passed": decision["passed"],
                    "candidate_run_id": str(cand["id"]),
                },
            )
        return row

    return idem.run(p, "gates", body.model_dump(mode="json"), go)


@router.get("", summary="List gate decisions, newest first")
def list_gates(
    limit: Limit = 50, cursor: Cursor = None, p: auth.Principal = Depends(auth.READER)
) -> schemas.Page:
    return db.list_page(
        "SELECT t.* FROM gate_decisions t", ["t.project_id=%s"], [p.project_id], limit, cursor
    )


@router.get("/{gate_id}", response_model=schemas.GateOut, summary="One stored gate decision")
def get_gate(gate_id: str, p: auth.Principal = Depends(auth.READER)):
    return get_or_404("gate_decisions", p.project_id, gate_id, "Gate decision")
