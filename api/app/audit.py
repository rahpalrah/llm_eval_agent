"""audit_log writer. Every state change goes through here, in the same transaction."""

from typing import Any

from fastapi.encoders import jsonable_encoder

from app.db import J


def log(
    conn,
    project_id,
    actor: str,
    action: str,
    entity: str,
    entity_id: Any = None,
    before: Any = None,
    after: Any = None,
) -> None:
    conn.execute(
        "INSERT INTO audit_log (project_id, actor, action, entity, entity_id, before, after) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (
            project_id,
            actor,
            action,
            entity,
            str(entity_id) if entity_id is not None else None,
            J(jsonable_encoder(before)) if before is not None else None,
            J(jsonable_encoder(after)) if after is not None else None,
        ),
    )
