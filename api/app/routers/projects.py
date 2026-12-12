import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header

from app import audit, auth, crypto, db, schemas
from app.config import get_settings
from app.errors import ApiError, not_found
from app.idempotency import Idem, IdemDep
from app.routers._util import COMMON_RESPONSES, Cursor, Limit, as_uuid
from app.services import spend, target_client

router = APIRouter(prefix="/v1", tags=["Projects"], responses=COMMON_RESPONSES)


@router.post(
    "/projects",
    response_model=schemas.ProjectCreated,
    status_code=201,
    summary="Create a project and its first admin key (bootstrap token)",
    responses={401: {"description": "Bootstrap token missing or wrong"}},
)
def create_project(
    body: schemas.ProjectCreate,
    authorization: Annotated[str | None, Header()] = None,
    x_bootstrap_token: Annotated[str | None, Header()] = None,
):
    presented = x_bootstrap_token or (
        authorization[7:].strip()
        if authorization and authorization.lower().startswith("bearer ")
        else None
    )
    if not auth.bootstrap_ok(presented):
        raise ApiError(
            401,
            "unauthorized",
            "Valid EVALPLANE_BOOTSTRAP_TOKEN required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    settings = dict(body.settings)
    if spend.CAP_KEY in settings:
        cap = settings[spend.CAP_KEY]
        if cap is not None and spend.parse_cap(cap) is None:
            raise ApiError(
                422, "validation_error", f"settings.{spend.CAP_KEY} must be a number >= 0 or null"
            )
    elif (default := spend.default_cap()) is not None:
        settings[spend.CAP_KEY] = default
    key, prefix, key_hash = auth.generate_key()
    with db.tx() as conn:
        proj = conn.execute(
            "INSERT INTO projects (name, settings) VALUES (%s,%s) RETURNING *",
            (body.name, db.J(settings)),
        ).fetchone()
        k = conn.execute(
            "INSERT INTO api_keys (project_id, name, prefix, key_hash, role, expires_at) "
            "VALUES (%s,'bootstrap-admin',%s,%s,'admin', now() + make_interval(days => %s::int)) "
            "RETURNING id",
            (proj["id"], prefix, key_hash, get_settings().key_default_ttl_days),
        ).fetchone()
        audit.log(
            conn, proj["id"], "bootstrap", "project.create", "project", proj["id"], None, proj
        )
    return {"project": proj, "api_key": key, "key_id": k["id"]}


@router.get(
    "/projects/me", response_model=schemas.ProjectOut, summary="The project of the calling key"
)
def me(p: auth.Principal = Depends(auth.authenticate)):
    row = db.fetchone("SELECT * FROM projects WHERE id=%s", (p.project_id,))
    settings = dict(row["settings"] or {})
    hook = settings.get("webhook")
    if hook:
        settings["webhook"] = {
            "url": hook.get("url"),
            "events": hook.get("events"),
            "secret_set": bool(hook.get("secret_enc")),
        }
    return {**row, "settings": settings, "role": p.role, "spend": spend.status(p.project_id)}


@router.put(
    "/projects/me/spend-cap",
    response_model=schemas.SpendOut,
    summary="Set or clear the monthly spending cap (admin)",
    description="Judge spend is counted per UTC calendar month. At the cap, new runs, calibrations "
    "and synchronous evaluations are refused with `402 spend_cap_exceeded`, and a run in progress "
    "stops as `failed` (reason `spend_cap_exceeded`; resume it with `POST /v1/runs/{id}/resume`). "
    "`null` removes the cap.",
)
def put_spend_cap(body: schemas.SpendCapSet, p: auth.Principal = Depends(auth.ADMIN)):
    with db.tx() as conn:
        row = conn.execute(
            "SELECT settings FROM projects WHERE id=%s FOR UPDATE", (p.project_id,)
        ).fetchone()
        settings = dict(row["settings"] or {})
        old = settings.get(spend.CAP_KEY)
        settings[spend.CAP_KEY] = body.cap_usd
        conn.execute("UPDATE projects SET settings=%s WHERE id=%s", (db.J(settings), p.project_id))
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "spend_cap.set",
            "project",
            p.project_id,
            {"cap_usd": old},
            {"cap_usd": body.cap_usd},
        )
        return spend.status(p.project_id, conn=conn)


@router.put(
    "/projects/me/webhook", summary="Configure the project webhook (admin)", response_model=dict
)
def put_webhook(body: schemas.WebhookConfig, p: auth.Principal = Depends(auth.ADMIN)):
    try:
        target_client.check_url(body.url)
    except target_client.SSRFBlocked as exc:
        raise ApiError(422, "ssrf_blocked", str(exc)) from exc
    with db.tx() as conn:
        row = conn.execute(
            "SELECT settings FROM projects WHERE id=%s FOR UPDATE", (p.project_id,)
        ).fetchone()
        settings = dict(row["settings"] or {})
        old = settings.get("webhook") or {}
        secret_enc = crypto.encrypt(body.secret) if body.secret else old.get("secret_enc")
        if not secret_enc:
            raise ApiError(422, "secret_required", "A webhook secret is required the first time")
        settings["webhook"] = {"url": body.url, "events": body.events, "secret_enc": secret_enc}
        conn.execute("UPDATE projects SET settings=%s WHERE id=%s", (db.J(settings), p.project_id))
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "webhook.set",
            "project",
            p.project_id,
            {"url": old.get("url")},
            {"url": body.url, "events": body.events},
        )
    return {"url": body.url, "events": body.events, "secret_set": True}


@router.put(
    "/secrets/{name}",
    summary="Store target headers as an encrypted secret (admin)",
    response_model=dict,
)
def put_secret(name: str, body: schemas.SecretPut, p: auth.Principal = Depends(auth.ADMIN)):
    enc = crypto.encrypt(json.dumps(body.headers))
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO project_secrets (project_id, name, value_enc) VALUES (%s,%s,%s) "
            "ON CONFLICT (project_id, name) DO UPDATE SET value_enc=EXCLUDED.value_enc",
            (p.project_id, name, enc),
        )
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "secret.put",
            "secret",
            name,
            None,
            {"header_names": sorted(body.headers)},
        )
    return {"name": name, "header_names": sorted(body.headers)}


@router.get(
    "/secrets", summary="List secret names (values are never returned)", response_model=dict
)
def list_secrets(p: auth.Principal = Depends(auth.ADMIN)):
    rows = db.fetchall(
        "SELECT name, created_at FROM project_secrets WHERE project_id=%s ORDER BY name",
        (p.project_id,),
    )
    return {"data": rows, "next_cursor": None}


@router.delete("/secrets/{name}", status_code=204, summary="Delete a secret (admin)")
def delete_secret(name: str, p: auth.Principal = Depends(auth.ADMIN)):
    with db.tx() as conn:
        n = conn.execute(
            "DELETE FROM project_secrets WHERE project_id=%s AND name=%s", (p.project_id, name)
        ).rowcount
        if not n:
            raise not_found("Secret")
        audit.log(conn, p.project_id, p.actor, "secret.delete", "secret", name)


@router.post(
    "/api-keys",
    response_model=schemas.ApiKeyCreated,
    status_code=201,
    summary="Create an API key (admin)",
)
def create_key(
    body: schemas.ApiKeyCreate, p: auth.Principal = Depends(auth.ADMIN), idem: Idem = IdemDep
):
    ttl_days = body.expires_in_days or get_settings().key_default_ttl_days

    def go():
        key, prefix, key_hash = auth.generate_key()
        with db.tx() as conn:
            row = conn.execute(
                "INSERT INTO api_keys (project_id, name, prefix, key_hash, role, expires_at) "
                "VALUES (%s,%s,%s,%s,%s, now() + make_interval(days => %s::int)) RETURNING *",
                (p.project_id, body.name, prefix, key_hash, body.role, ttl_days),
            ).fetchone()
            audit.log(
                conn,
                p.project_id,
                p.actor,
                "api_key.create",
                "api_key",
                row["id"],
                None,
                {"name": body.name, "role": body.role},
            )
        # Never return the stored hash: Out models pass unknown columns through.
        return {**{k: v for k, v in row.items() if k != "key_hash"}, "key": key}

    return idem.run(p, "api-keys", body.model_dump(), go)


@router.get("/api-keys", summary="List API keys (admin)")
def list_keys(
    limit: Limit = 50, cursor: Cursor = None, p: auth.Principal = Depends(auth.ADMIN)
) -> schemas.Page:
    page = db.list_page(
        "SELECT t.id, t.project_id, t.name, t.prefix, t.role, t.revoked_at, t.last_used_at, "
        "t.created_at, t.expires_at, t.rotated_from FROM api_keys t",
        ["t.project_id=%s"],
        [p.project_id],
        limit,
        cursor,
    )
    return page


@router.delete("/api-keys/{key_id}", status_code=204, summary="Revoke an API key (admin)")
def revoke_key(key_id: str, p: auth.Principal = Depends(auth.ADMIN)):
    with db.tx() as conn:
        row = conn.execute(
            "UPDATE api_keys SET revoked_at=COALESCE(revoked_at, now()) "
            "WHERE project_id=%s AND id=%s RETURNING id, name",
            (p.project_id, as_uuid(key_id, "API key")),
        ).fetchone()
        if not row:
            raise not_found("API key")
        audit.log(
            conn,
            p.project_id,
            p.actor,
            "api_key.revoke",
            "api_key",
            row["id"],
            None,
            {"name": row["name"]},
        )


@router.post(
    "/api-keys/{key_id}/rotate",
    response_model=schemas.ApiKeyCreated,
    status_code=201,
    summary="Rotate an API key (admin)",
    description="Creates a replacement key with the same name and role. The old key keeps working "
    "for `grace_hours` (default 24; 0 revokes it now), never longer than it already had.",
    responses={409: {"description": "Key is revoked or already expired"}},
)
def rotate_key(
    key_id: str,
    body: schemas.ApiKeyRotate | None = None,
    p: auth.Principal = Depends(auth.ADMIN),
    idem: Idem = IdemDep,
):
    grace_hours = (body or schemas.ApiKeyRotate()).grace_hours
    old_id = as_uuid(key_id, "API key")
    ttl_days = get_settings().key_default_ttl_days

    def go():
        key, prefix, key_hash = auth.generate_key()
        with db.tx() as conn:
            old = conn.execute(
                "SELECT id, name, role, revoked_at, (expires_at IS NOT NULL AND expires_at <= now()) "
                "AS expired FROM api_keys WHERE project_id=%s AND id=%s FOR UPDATE",
                (p.project_id, old_id),
            ).fetchone()
            if not old:
                raise not_found("API key")
            if old["revoked_at"] is not None:
                raise ApiError(409, "conflict", "API key is revoked and cannot be rotated")
            if old["expired"]:
                raise ApiError(409, "conflict", "API key has expired and cannot be rotated")
            if grace_hours == 0:
                conn.execute("UPDATE api_keys SET revoked_at = now() WHERE id=%s", (old_id,))
            else:
                conn.execute(
                    "UPDATE api_keys SET expires_at = LEAST(COALESCE(expires_at, 'infinity'), "
                    "now() + make_interval(hours => %s::int)) WHERE id=%s",
                    (grace_hours, old_id),
                )
            row = conn.execute(
                "INSERT INTO api_keys (project_id, name, prefix, key_hash, role, expires_at, "
                "rotated_from) VALUES (%s,%s,%s,%s,%s, now() + make_interval(days => %s::int), %s) "
                "RETURNING *",
                (p.project_id, old["name"], prefix, key_hash, old["role"], ttl_days, old_id),
            ).fetchone()
            audit.log(
                conn,
                p.project_id,
                p.actor,
                "api_key.rotate",
                "api_key",
                old_id,
                None,
                {"new_key_id": str(row["id"]), "name": old["name"], "grace_hours": grace_hours},
            )
        return {**{k: v for k, v in row.items() if k != "key_hash"}, "key": key}

    return idem.run(p, f"api-keys/{old_id}/rotate", {"grace_hours": grace_hours}, go)
