"""Webhook events: enqueue webhook.deliver when the project subscribes."""

from __future__ import annotations

import uuid

from fastapi.encoders import jsonable_encoder

from app.services import jobs


def emit(conn, project_id, event: str, data: dict) -> None:
    row = conn.execute("SELECT settings FROM projects WHERE id=%s", (project_id,)).fetchone()
    hook = ((row or {}).get("settings") or {}).get("webhook")
    if not hook or event not in hook.get("events", []):
        return
    jobs.enqueue(
        conn,
        "webhook.deliver",
        {"event": event, "delivery_id": str(uuid.uuid4()), "data": jsonable_encoder(data)},
        project_id,
    )
