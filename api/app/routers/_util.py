from typing import Annotated
from uuid import UUID

from fastapi import Query

from app import db
from app.errors import ApiError, not_found

Limit = Annotated[int, Query(ge=1, le=200, description="Page size")]
Cursor = Annotated[str | None, Query(description="Opaque cursor from `next_cursor`")]

COMMON_RESPONSES = {
    400: {
        "description": "Bad request",
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}},
    },
    401: {
        "description": "Missing or invalid API key",
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}},
    },
    403: {
        "description": "Role or governance rule forbids this",
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}},
    },
    404: {
        "description": "Not found in this project",
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}},
    },
    429: {
        "description": "Rate limited (see Retry-After)",
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}},
    },
}


def as_uuid(value, what: str) -> str:
    try:
        return str(UUID(str(value)))
    except ValueError as exc:
        raise not_found(what) from exc


def get_or_404(table: str, project_id: str, row_id, what: str, conn=None, extra: str = "") -> dict:
    """Tenant-scoped fetch by primary key. `table` is a literal from our own code."""
    row = db.fetchone(
        f"SELECT * FROM {table} WHERE project_id=%s AND id=%s {extra}",
        (project_id, as_uuid(row_id, what)),
        conn,
    )
    if not row:
        raise not_found(what)
    return row


def require_reason(reason: str | None, why: str) -> str:
    if not reason or not reason.strip():
        raise ApiError(422, "reason_required", why)
    return reason.strip()
