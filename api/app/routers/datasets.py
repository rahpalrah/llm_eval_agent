from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder

from app import audit, auth, db, schemas
from app.errors import ApiError, forbidden, not_found
from app.idempotency import Idem, IdemDep
from app.routers._util import COMMON_RESPONSES, Cursor, Limit, get_or_404
from app.routers.traces import find_trace

router = APIRouter(prefix="/v1/datasets", tags=["Datasets"], responses=COMMON_RESPONSES)


def _with_versions(conn, d: dict) -> dict:
    versions = conn.execute(
        "SELECT id, dataset_id, version, frozen, item_count, created_at FROM dataset_versions "
        "WHERE dataset_id=%s ORDER BY version DESC",
        (d["id"],),
    ).fetchall()
    frozen = [v["version"] for v in versions if v["frozen"]]
    return {
        **d,
        "versions": versions,
        "latest_version": versions[0]["version"] if versions else None,
        "latest_frozen_version": max(frozen) if frozen else None,
    }


def _sealed_guard(d: dict, p: auth.Principal, writing: bool = False) -> None:
    if d["sealed"] and not p.is_admin:
        raise forbidden("Sealed holdout datasets are admin-only", "sealed_dataset")


def _draft_version(conn, d: dict, version: int | None) -> dict:
    """Latest unfrozen version, or a new one (copying the previous version's items forward)."""
    if version is not None:
        v = conn.execute(
            "SELECT * FROM dataset_versions WHERE dataset_id=%s AND version=%s FOR UPDATE",
            (d["id"], version),
        ).fetchone()
        if not v:
            raise not_found("Dataset version")
        if v["frozen"]:
            raise ApiError(
                409,
                "dataset_frozen",
                f"Version {version} is frozen; omit `version` to create a new draft",
            )
        return v
    conn.execute("SELECT id FROM datasets WHERE id=%s FOR UPDATE", (d["id"],))
    latest = conn.execute(
        "SELECT * FROM dataset_versions WHERE dataset_id=%s ORDER BY version DESC LIMIT 1",
        (d["id"],),
    ).fetchone()
    if latest and not latest["frozen"]:
        return latest
    nv = conn.execute(
        "INSERT INTO dataset_versions (project_id, dataset_id, version) VALUES (%s,%s,%s) RETURNING *",
        (d["project_id"], d["id"], (latest["version"] + 1) if latest else 1),
    ).fetchone()
    if latest:
        conn.execute(
            "INSERT INTO dataset_items (project_id, dataset_version_id, external_id, input, reference, "
            "context, metadata, source_trace_id) SELECT project_id, %s, external_id, input, reference, "
            "context, metadata, source_trace_id FROM dataset_items WHERE dataset_version_id=%s",
            (nv["id"], latest["id"]),
        )
        nv = conn.execute(
            "UPDATE dataset_versions SET item_count=(SELECT count(*) FROM dataset_items "
            "WHERE dataset_version_id=%s) WHERE id=%s RETURNING *",
            (nv["id"], nv["id"]),
        ).fetchone()
    return nv


def _insert_items(conn, d: dict, version: dict, items: list[dict]) -> int:
    for it in items:
        conn.execute(
            "INSERT INTO dataset_items (project_id, dataset_version_id, external_id, input, reference, context, "
            "metadata, source_trace_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (dataset_version_id, external_id) DO UPDATE SET input=EXCLUDED.input, "
            "reference=EXCLUDED.reference, context=EXCLUDED.context, metadata=EXCLUDED.metadata",
            (
                d["project_id"],
                version["id"],
                it["external_id"],
                db.J(jsonable_encoder(it.get("input"))),
                db.J(jsonable_encoder(it.get("reference"))),
                db.J(it.get("context") or []),
                db.J(jsonable_encoder(it.get("metadata") or {})),
                it.get("source_trace_id"),
            ),
        )
    return conn.execute(
        "UPDATE dataset_versions SET item_count=(SELECT count(*) FROM dataset_items "
        "WHERE dataset_version_id=%s) WHERE id=%s RETURNING item_count",
        (version["id"], version["id"]),
    ).fetchone()["item_count"]


@router.post("", response_model=schemas.DatasetOut, status_code=201, summary="Create a dataset")
def create(
    body: schemas.DatasetCreate, p: auth.Principal = Depends(auth.OPERATOR), idem: Idem = IdemDep
):
    sealed = body.sealed if body.sealed is not None else body.kind == "holdout"
    if sealed and body.kind != "holdout":
        raise ApiError(422, "validation_error", "Only holdout datasets can be sealed")
    if sealed and not p.is_admin:
        raise forbidden("Creating a sealed holdout dataset requires admin", "sealed_dataset")

    def go():
        with db.tx() as conn:
            if conn.execute(
                "SELECT 1 FROM datasets WHERE project_id=%s AND name=%s", (p.project_id, body.name)
            ).fetchone():
                raise ApiError(409, "conflict", f"Dataset '{body.name}' already exists")
            d = conn.execute(
                "INSERT INTO datasets (project_id, name, kind, sealed) VALUES (%s,%s,%s,%s) RETURNING *",
                (p.project_id, body.name, body.kind, sealed),
            ).fetchone()
            audit.log(conn, p.project_id, p.actor, "dataset.create", "dataset", d["id"], None, d)
        return d

    return idem.run(p, "datasets", body.model_dump(), go)


@router.get("", summary="List datasets")
def list_datasets(
    limit: Limit = 50,
    cursor: Cursor = None,
    kind: str | None = None,
    p: auth.Principal = Depends(auth.READER),
) -> schemas.Page:
    where, params = ["t.project_id=%s"], [p.project_id]
    if kind:
        where.append("t.kind=%s")
        params.append(kind)
    if not p.is_admin:
        where.append("NOT t.sealed")
    return db.list_page(
        "SELECT t.*, (SELECT max(version) FROM dataset_versions v WHERE v.dataset_id=t.id) AS latest_version, "
        "(SELECT max(version) FROM dataset_versions v WHERE v.dataset_id=t.id AND v.frozen) AS latest_frozen_version "
        "FROM datasets t",
        where,
        params,
        limit,
        cursor,
    )


@router.get("/{dataset_id}", response_model=schemas.DatasetOut, summary="Dataset with its versions")
def get_dataset(dataset_id: str, p: auth.Principal = Depends(auth.READER)):
    d = get_or_404("datasets", p.project_id, dataset_id, "Dataset")
    _sealed_guard(d, p)
    with db.tx() as conn:
        return _with_versions(conn, d)


@router.post(
    "/{dataset_id}/items",
    response_model=schemas.ItemsAdded,
    status_code=201,
    summary="Add items (creates or extends a draft version)",
)
def add_items(
    dataset_id: str,
    body: schemas.ItemsAdd,
    version: int | None = None,
    p: auth.Principal = Depends(auth.OPERATOR),
    idem: Idem = IdemDep,
):
    d = get_or_404("datasets", p.project_id, dataset_id, "Dataset")
    _sealed_guard(d, p, writing=True)

    def go():
        with db.tx() as conn:
            v = _draft_version(conn, d, version)
            count = _insert_items(conn, d, v, [i.model_dump() for i in body.items])
            audit.log(
                conn,
                p.project_id,
                p.actor,
                "dataset.items_add",
                "dataset",
                d["id"],
                None,
                {"version": v["version"], "added": len(body.items)},
            )
        return {
            "dataset_id": d["id"],
            "version": v["version"],
            "frozen": False,
            "added": len(body.items),
            "item_count": count,
        }

    return idem.run(p, f"items:{dataset_id}:{version}", body.model_dump(), go)


@router.post(
    "/{dataset_id}/versions/{version}/freeze",
    response_model=schemas.VersionOut,
    summary="Freeze a version (immutable; runs require frozen versions)",
)
def freeze(dataset_id: str, version: int, p: auth.Principal = Depends(auth.OPERATOR)):
    d = get_or_404("datasets", p.project_id, dataset_id, "Dataset")
    _sealed_guard(d, p, writing=True)
    with db.tx() as conn:
        before = conn.execute(
            "SELECT * FROM dataset_versions WHERE dataset_id=%s AND version=%s FOR UPDATE",
            (d["id"], version),
        ).fetchone()
        if not before:
            raise not_found("Dataset version")
        if before["frozen"]:
            return before
        if before["item_count"] == 0:
            raise ApiError(422, "empty_version", "Cannot freeze an empty version")
        v = conn.execute(
            "UPDATE dataset_versions SET frozen=true WHERE id=%s RETURNING *", (before["id"],)
        ).fetchone()
        audit.log(
            conn, p.project_id, p.actor, "dataset.freeze", "dataset_version", v["id"], before, v
        )
    return v


@router.get(
    "/{dataset_id}/items",
    summary="List items of a version (sealed holdouts are never readable here)",
)
def list_items(
    dataset_id: str,
    version: int | None = None,
    limit: Limit = 50,
    cursor: Cursor = None,
    p: auth.Principal = Depends(auth.READER),
) -> schemas.Page:
    d = get_or_404("datasets", p.project_id, dataset_id, "Dataset")
    if d["sealed"]:
        raise forbidden(
            "Sealed holdout items are only readable by an admin via /v1/l6/audit", "sealed_dataset"
        )
    if version is None:
        v = db.fetchone(
            "SELECT * FROM dataset_versions WHERE dataset_id=%s ORDER BY version DESC LIMIT 1",
            (d["id"],),
        )
    else:
        v = db.fetchone(
            "SELECT * FROM dataset_versions WHERE dataset_id=%s AND version=%s", (d["id"], version)
        )
    if not v:
        raise not_found("Dataset version")
    return db.list_page(
        "SELECT t.id, t.external_id, t.input, t.reference, t.context, t.metadata, t.source_trace_id, "
        "t.created_at FROM dataset_items t",
        ["t.project_id=%s", "t.dataset_version_id=%s"],
        [p.project_id, v["id"]],
        limit,
        cursor,
        asc=True,
    )


@router.post(
    "/{dataset_id}/items/from-traces",
    response_model=schemas.ItemsAdded,
    status_code=201,
    summary="Turn production traces into dataset items",
)
def from_traces(
    dataset_id: str, body: schemas.FromTraces, p: auth.Principal = Depends(auth.OPERATOR)
):
    d = get_or_404("datasets", p.project_id, dataset_id, "Dataset")
    _sealed_guard(d, p, writing=True)
    with db.tx() as conn:
        items = []
        for ident in body.trace_ids:
            t = find_trace(conn, p.project_id, ident)
            items.append(
                {
                    "external_id": t["trace_id"],
                    "input": t["input"],
                    "reference": t["output"] if body.reference_from_output else None,
                    "context": [],
                    "metadata": {
                        "source": "trace",
                        **(
                            {"cluster": t["attributes"].get("cluster")}
                            if t["attributes"].get("cluster")
                            else {}
                        ),
                    },
                    "source_trace_id": t["id"],
                }
            )
        v = _draft_version(conn, d, None)
        count = _insert_items(conn, d, v, items)
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "dataset.items_from_traces",
            "dataset",
            d["id"],
            None,
            {"version": v["version"], "added": len(items)},
        )
    return {
        "dataset_id": d["id"],
        "version": v["version"],
        "frozen": False,
        "added": len(items),
        "item_count": count,
    }
