"""webhook.deliver: HMAC-SHA256 hex of the raw body in X-EvalPlane-Signature."""

from __future__ import annotations

import hashlib
import hmac
import json

from app import crypto, db
from app.services import jobs, target_client


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def build_body(job_payload: dict) -> bytes:
    return json.dumps(
        {
            "id": job_payload["delivery_id"],
            "event": job_payload["event"],
            "data": job_payload["data"],
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode()


@jobs.handler("webhook.deliver")
def deliver(job: dict) -> None:
    p = job["payload"]
    row = db.fetchone("SELECT settings FROM projects WHERE id=%s", (job["project_id"],))
    hook = ((row or {}).get("settings") or {}).get("webhook")
    if not hook or p["event"] not in hook.get("events", []):
        return
    body = build_body(p)
    headers = {
        "Content-Type": "application/json",
        "X-EvalPlane-Event": p["event"],
        "X-EvalPlane-Delivery": p["delivery_id"],
        "X-EvalPlane-Signature": sign(crypto.decrypt(hook["secret_enc"]), body),
    }
    status, _, _ = _post(hook["url"], headers, body)
    if status >= 300:
        raise RuntimeError(f"webhook endpoint returned HTTP {status}")


def _post(url: str, headers: dict, body: bytes):
    """Raw-body POST through the SSRF-guarded client (signature covers exactly these bytes)."""
    import httpx

    t = target_client.check_url(url)
    pinned, host_hdr, ext = target_client._pinned(url, t)
    with httpx.Client(timeout=10, follow_redirects=False, transport=TRANSPORT) as c:
        r = c.post(pinned, content=body, headers={**headers, **host_hdr}, extensions=ext)
        return r.status_code, r.content, dict(r.headers)


TRANSPORT = None  # tests may inject an httpx.MockTransport
