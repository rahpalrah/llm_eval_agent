import time

from fastapi import APIRouter, Depends, Query

from app import auth, db, schemas
from app.errors import ApiError
from app.routers._util import COMMON_RESPONSES
from app.services import engine_adapter as ea
from app.services import spend

router = APIRouter(prefix="/v1", tags=["Evaluate"], responses=COMMON_RESPONSES)
GUARDRAIL_BUDGET_MS = 200.0


@router.post(
    "/evaluate",
    response_model=schemas.EvaluateResponse,
    summary="Synchronous evaluation of one case",
    description="`?mode=guardrail` runs deterministic L1 evaluators only under a 200 ms budget "
    "(over-budget evaluators return `error`). Results are not persisted. "
    "`l1.exec_python` is rejected here: it is not a security boundary and runs on the worker only.",
)
def evaluate(
    body: schemas.EvaluateRequest,
    mode: str = Query("full", pattern="^(full|guardrail)$"),
    p: auth.Principal = Depends(auth.OPERATOR),
):
    t0 = time.perf_counter()
    if mode == "full":  # guardrail mode is deterministic L1 only: never paid for, never blocked
        spend.check(p.project_id)
    entries = []
    for i, e in enumerate(body.evaluators):
        if isinstance(e, schemas.EvaluatorSpec):
            spec = {"type": e.type, "name": e.name or f"{e.type}#{i}", "params": e.params}
            try:
                built = ea.build(spec)
            except ea.BuildError as exc:
                raise ApiError(422, "invalid_evaluator", str(exc)) from exc
            row = {
                "id": None,
                "name": spec["name"],
                "type": e.type,
                "version": 1,
                "layer": getattr(built, "layer", e.type.split(".")[0].upper()),
                "status": "gating",
                "params": e.params,
            }
        else:
            row = db.fetchone(
                "SELECT * FROM evaluators WHERE project_id=%s AND id=%s", (p.project_id, str(e))
            )
            if not row:
                raise ApiError(404, "not_found", f"Evaluator {e} not found")
            try:
                built = ea.build(ea.spec_from_row(row))
            except ea.BuildError as exc:
                raise ApiError(422, "invalid_evaluator", str(exc)) from exc
        if row["type"] == "l1.exec_python":
            raise ApiError(
                422,
                "exec_python_not_allowed_sync",
                "l1.exec_python is not a security boundary and only runs on the worker "
                "(runs, online evaluation), never on the synchronous /v1/evaluate path",
            )
        if mode == "guardrail" and row["layer"] != "L1":
            raise ApiError(
                422,
                "guardrail_l1_only",
                f"Guardrail mode runs L1 evaluators only; '{row['name']}' is {row['layer']}",
            )
        entries.append((row, built))
    case = ea.make_case(body.case.model_dump(), body.sut_family)
    obs = ea.make_observation(body.observation.model_dump())
    ctx = ea.make_context(body.sut_family)
    out = ea.run_cascade(
        entries,
        case,
        obs,
        ctx,
        body.short_circuit,
        GUARDRAIL_BUDGET_MS if mode == "guardrail" else None,
    )
    results = [r for _, r in out]
    paid = sum(r.get("cost_usd") or 0 for r in results)
    if paid > 0:
        with db.tx() as conn:
            spend.record(conn, p.project_id, paid)
    passed = not any(r["gating"] and r["label"] in ("fail", "error") for r in results)
    return {
        "results": results,
        "passed": passed,
        "latency_ms": (time.perf_counter() - t0) * 1000,
        "mode": mode,
    }
