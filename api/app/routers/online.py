from fastapi import APIRouter, Depends

from app import audit, auth, db, schemas
from app.errors import ApiError
from app.routers._util import COMMON_RESPONSES, Cursor, Limit, get_or_404

router = APIRouter(prefix="/v1/online-rules", tags=["Online"], responses=COMMON_RESPONSES)


def _check_evaluators(conn, project_id, ids) -> None:
    ids = [str(i) for i in ids]
    if not ids:
        return
    n = conn.execute(
        "SELECT count(*) AS n FROM evaluators WHERE project_id=%s AND id = ANY(%s::uuid[]) "
        "AND status <> 'retired'",
        (project_id, ids),
    ).fetchone()["n"]
    if n != len(set(ids)):
        raise ApiError(
            422,
            "unknown_evaluator",
            "Some evaluator_ids do not exist (or are retired) in this project",
        )


@router.post(
    "",
    status_code=201,
    summary="Create an online sampling rule",
    description="The worker samples newly ingested traces (random at `sample_rate`, plus every flagged or "
    "negative-feedback trace), runs the rule's reference-free evaluators and emits "
    "`gen_ai.evaluation.result` events. A random share always goes to the annotation queue.",
)
def create(body: schemas.OnlineRuleIn, p: auth.Principal = Depends(auth.OPERATOR)) -> dict:
    with db.tx() as conn:
        _check_evaluators(conn, p.project_id, body.evaluator_ids)
        row = conn.execute(
            "INSERT INTO online_rules (project_id, evaluator_ids, sample_rate, filters, enabled) "
            "VALUES (%s,%s,%s,%s,%s) RETURNING *",
            (
                p.project_id,
                db.J([str(e) for e in body.evaluator_ids]),
                body.sample_rate,
                db.J(body.filters),
                body.enabled,
            ),
        ).fetchone()
        audit.log(
            conn, p.project_id, p.actor, "online_rule.create", "online_rule", row["id"], None, row
        )
    return row


@router.get("", summary="List online rules")
def list_rules(
    limit: Limit = 50, cursor: Cursor = None, p: auth.Principal = Depends(auth.READER)
) -> schemas.Page:
    return db.list_page(
        "SELECT t.* FROM online_rules t", ["t.project_id=%s"], [p.project_id], limit, cursor
    )


@router.patch("/{rule_id}", summary="Update an online rule")
def patch(
    rule_id: str, body: schemas.OnlineRulePatch, p: auth.Principal = Depends(auth.OPERATOR)
) -> dict:
    with db.tx() as conn:
        old = get_or_404("online_rules", p.project_id, rule_id, "Online rule", conn, "FOR UPDATE")
        data = body.model_dump(exclude_unset=True)
        if "evaluator_ids" in data:
            _check_evaluators(conn, p.project_id, data["evaluator_ids"])
        new = {**old}
        for k in ("evaluator_ids", "sample_rate", "filters", "enabled"):
            if k in data and data[k] is not None:
                new[k] = [str(e) for e in data[k]] if k == "evaluator_ids" else data[k]
        row = conn.execute(
            "UPDATE online_rules SET evaluator_ids=%s, sample_rate=%s, filters=%s, enabled=%s "
            "WHERE id=%s RETURNING *",
            (
                db.J(new["evaluator_ids"]),
                new["sample_rate"],
                db.J(new["filters"]),
                new["enabled"],
                old["id"],
            ),
        ).fetchone()
        audit.log(
            conn, p.project_id, p.actor, "online_rule.update", "online_rule", old["id"], old, row
        )
    return row
