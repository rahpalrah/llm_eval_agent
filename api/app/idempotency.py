"""Idempotency-Key support for writes: replay the stored response for a repeated key."""

import hashlib
import json
from collections.abc import Callable
from typing import Any

from fastapi import Depends, Header
from fastapi.encoders import jsonable_encoder

from app import db
from app.auth import Principal
from app.errors import ApiError


class Idem:
    def __init__(self, key: str | None):
        self.key = key

    def run(self, principal: Principal, scope: str, payload: Any, fn: Callable[[], Any]) -> Any:
        if not self.key:
            return fn()
        if len(self.key) > 255:
            raise ApiError(400, "bad_request", "Idempotency-Key too long")
        req_hash = hashlib.sha256(
            (scope + json.dumps(jsonable_encoder(payload), sort_keys=True, default=str)).encode()
        ).hexdigest()
        inserted = db.fetchone(
            "INSERT INTO idempotency_keys (project_id, key, request_hash) VALUES (%s,%s,%s) "
            "ON CONFLICT DO NOTHING RETURNING key",
            (principal.project_id, self.key, req_hash),
        )
        if not inserted:
            row = db.fetchone(
                "SELECT request_hash, response FROM idempotency_keys WHERE project_id=%s AND key=%s",
                (principal.project_id, self.key),
            )
            if row["request_hash"] != req_hash:
                raise ApiError(
                    422,
                    "idempotency_conflict",
                    "Idempotency-Key was already used with a different request",
                )
            if row["response"] is None:
                raise ApiError(
                    409, "idempotency_in_progress", "A request with this key is in progress"
                )
            return row["response"]
        try:
            result = fn()
        except Exception:
            db.execute(
                "DELETE FROM idempotency_keys WHERE project_id=%s AND key=%s",
                (principal.project_id, self.key),
            )
            raise
        stored = jsonable_encoder(result)
        db.execute(
            "UPDATE idempotency_keys SET response=%s, status_code=200 WHERE project_id=%s AND key=%s",
            (db.J(stored), principal.project_id, self.key),
        )
        return stored


def idem_dep(
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description="Repeat-safe writes: the same key and body replays the first response.",
    ),
) -> Idem:
    return Idem(idempotency_key)


IdemDep = Depends(idem_dep)
