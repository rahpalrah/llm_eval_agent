from fastapi import APIRouter, Depends, Query

from app import audit, auth, db, schemas
from app.errors import ApiError
from app.routers._util import COMMON_RESPONSES, Cursor, Limit, as_uuid, get_or_404
from app.routers.runs import _guard, _run_with_sealed
from app.services import calibration as cal
from app.services import engine_adapter as ea
from app.services import jobs, spend

router = APIRouter(prefix="/v1", tags=["Calibration"], responses=COMMON_RESPONSES)


@router.post(
    "/calibration/labels", status_code=201, summary="Add human labels (batch)", response_model=dict
)
def add_labels(body: schemas.LabelsBatch, p: auth.Principal = Depends(auth.ANNOTATOR)):
    with db.tx() as conn:
        out = []
        for lab in body.labels:
            if lab.failure_mode_id:
                get_or_404("failure_modes", p.project_id, lab.failure_mode_id, "Failure mode", conn)
            if lab.evaluator_id:
                get_or_404("evaluators", p.project_id, lab.evaluator_id, "Evaluator", conn)
            try:
                cal.resolve_item_ref(conn, p.project_id, lab.item_ref)
            except LookupError as exc:
                raise ApiError(422, "unresolvable_item_ref", str(exc)) from exc
            except ValueError as exc:
                raise ApiError(422, "validation_error", str(exc)) from exc
            split = lab.split or cal.assign_split(lab.item_ref)
            row = conn.execute(
                "INSERT INTO calibration_labels (project_id, failure_mode_id, evaluator_id, item_ref, human_label, "
                "critique, split, rubric_version, labeled_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id, split",
                (
                    p.project_id,
                    lab.failure_mode_id,
                    lab.evaluator_id,
                    db.J(lab.item_ref),
                    lab.human_label,
                    lab.critique,
                    split,
                    lab.rubric_version,
                    p.actor,
                ),
            ).fetchone()
            out.append(row)
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "calibration.labels_add",
            "calibration_label",
            None,
            None,
            {"count": len(out)},
        )
    return {"accepted": len(out), "labels": out}


@router.get("/calibration/labels", summary="List human labels")
def list_labels(
    limit: Limit = 50,
    cursor: Cursor = None,
    split: str | None = None,
    failure_mode_id: str | None = None,
    evaluator_id: str | None = None,
    p: auth.Principal = Depends(auth.READER),
) -> schemas.Page:
    where, params = ["t.project_id=%s"], [p.project_id]
    if split:
        where.append("t.split=%s")
        params.append(split)
    if failure_mode_id:
        where.append("t.failure_mode_id=%s")
        params.append(as_uuid(failure_mode_id, "Failure mode"))
    if evaluator_id:
        where.append("t.evaluator_id=%s")
        params.append(as_uuid(evaluator_id, "Evaluator"))
    return db.list_page("SELECT t.* FROM calibration_labels t", where, params, limit, cursor)


@router.post(
    "/evaluators/{evaluator_id}/calibrate",
    summary="Run the judge on labelled items and store metrics",
    description="Default queues a `calibration.run` job (202). With `?wait=true` runs inline and returns the "
    "stored calibration (201).",
)
def calibrate(
    evaluator_id: str,
    body: schemas.CalibrateRequest,
    wait: bool = Query(False),
    p: auth.Principal = Depends(auth.OPERATOR),
):
    ev = get_or_404("evaluators", p.project_id, evaluator_id, "Evaluator")
    if wait:
        try:
            row = cal.calibrate(p.project_id, ev["id"], body.split, body.targets)
        except ea.BuildError as exc:
            raise ApiError(422, "invalid_evaluator", str(exc)) from exc
        with db.tx() as conn:
            audit.log(
                conn,
                p.project_id,
                p.actor,
                "calibration.run",
                "evaluator",
                ev["id"],
                None,
                {"split": body.split, "passed": row["passed"]},
            )
        from fastapi.encoders import jsonable_encoder
        from fastapi.responses import JSONResponse

        return JSONResponse(jsonable_encoder(row), status_code=201)
    with db.tx() as conn:
        spend.check(p.project_id, conn=conn)
        job_id = jobs.enqueue(
            conn,
            "calibration.run",
            {"evaluator_id": str(ev["id"]), "split": body.split, "targets": body.targets},
            p.project_id,
        )
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "calibration.queue",
            "evaluator",
            ev["id"],
            None,
            {"split": body.split},
        )
    from fastapi.responses import JSONResponse

    return JSONResponse({"job_id": job_id, "status": "queued"}, status_code=202)


@router.get(
    "/evaluators/{evaluator_id}/calibrations",
    summary="Calibration history of an evaluator (all versions)",
)
def calibrations(
    evaluator_id: str,
    limit: Limit = 50,
    cursor: Cursor = None,
    p: auth.Principal = Depends(auth.READER),
) -> schemas.Page:
    ev = get_or_404("evaluators", p.project_id, evaluator_id, "Evaluator")
    return db.list_page(
        "SELECT t.* FROM calibrations t",
        [
            "t.project_id=%s",
            "t.evaluator_id IN (SELECT id FROM evaluators WHERE project_id=%s AND name=%s)",
        ],
        [p.project_id, p.project_id, ev["name"]],
        limit,
        cursor,
    )


@router.get(
    "/runs/{run_id}/corrected-rates",
    summary="Judge-bias-corrected pass rates for a run",
    description="observed pass rate corrected with the latest calibration TPR/TNR of each evaluator version; "
    "`corrected` is null when TPR + TNR - 1 <= 0.05.",
)
def corrected_rates(run_id: str, p: auth.Principal = Depends(auth.READER)) -> dict:
    run = _run_with_sealed(p.project_id, run_id)
    _guard(run, p)
    out = {}
    with db.tx() as conn:
        for name, s in (run["summary"].get("evaluators") or {}).items():
            c = conn.execute(
                "SELECT * FROM calibrations WHERE project_id=%s AND evaluator_id=%s "
                "ORDER BY (split='test') DESC, created_at DESC LIMIT 1",
                (p.project_id, s["evaluator_id"]),
            ).fetchone()
            if not c or s.get("pass_rate") is None:
                continue
            m = c["metrics"]
            out[name] = {
                "observed": s["pass_rate"],
                "tpr": m.get("tpr"),
                "tnr": m.get("tnr"),
                "corrected": ea.bias_corrected_rate(s["pass_rate"], m.get("tpr"), m.get("tnr")),
                "calibration_id": str(c["id"]),
                "calibration_split": c["split"],
                "calibration_passed": c["passed"],
            }
    return {"run_id": str(run["id"]), "evaluators": out}
