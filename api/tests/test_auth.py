import pytest
from app import auth

from tests.conftest import BOOTSTRAP


def test_missing_and_bad_key_use_error_envelope(client):
    r = client.get("/v1/projects/me")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"
    assert "x-request-id" in r.headers
    r = client.get("/v1/projects/me", headers={"Authorization": "Bearer ep_live_nope"})
    assert r.status_code == 401
    assert set(r.json()["error"]) == {"code", "message", "details"}


def test_bootstrap_requires_token(client):
    assert client.post("/v1/projects", json={"name": "x"}).status_code == 401
    r = client.post("/v1/projects", json={"name": "x"}, headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    r = client.post("/v1/projects", json={"name": "x"}, headers={"X-Bootstrap-Token": BOOTSTRAP})
    assert r.status_code == 201 and r.json()["api_key"].startswith("ep_live_")


def test_validation_error_envelope(proj):
    r = proj.post("/v1/datasets", {"kind": "golden"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_projects_me_shape(proj):
    r = proj.get("/v1/projects/me")
    body = r.json()
    assert body["id"] == proj.id and body["role"] == "admin" and body["name"]


def test_key_hashed_at_rest(proj):
    from app import db

    row = db.fetchone("SELECT key_hash, prefix FROM api_keys WHERE project_id=%s", (proj.id,))
    assert row["key_hash"] == auth.hash_key(proj.key) and proj.key not in row["key_hash"]
    assert proj.key.startswith(row["prefix"])


def test_roles(proj):
    op, ann, ing = proj.new_key("operator"), proj.new_key("annotator"), proj.new_key("ingest")
    # only admin manages keys
    assert proj.post("/v1/api-keys", {"name": "x", "role": "admin"}, key=op).status_code == 403
    # operator may create datasets, annotator and ingest may not
    assert proj.post("/v1/datasets", {"name": "a"}, key=op).status_code == 201
    assert proj.post("/v1/datasets", {"name": "b"}, key=ann).status_code == 403
    assert proj.post("/v1/datasets", {"name": "c"}, key=ing).status_code == 403
    # ingest can push traces but not read them; annotator can read
    t = {"traces": [{"trace_id": "t1", "input": "hi", "output": "yo"}]}
    assert proj.post("/v1/traces", t, key=ing).status_code == 201
    assert proj.get("/v1/traces", key=ing).status_code == 403
    assert proj.get("/v1/traces", key=ann).status_code == 200
    assert proj.get("/v1/annotations/queue", key=ann).status_code == 200
    assert proj.get("/v1/annotations/queue", key=ing).status_code == 403
    err = proj.post("/v1/datasets", {"name": "d"}, key=ann).json()["error"]
    assert err["code"] == "forbidden"


def test_created_key_response_omits_hash(proj):
    r = proj.post("/v1/api-keys", {"name": "no-hash", "role": "operator"})
    assert r.status_code == 201
    body = r.json()
    assert "key_hash" not in body
    assert body["key"].startswith(body["prefix"]) and len(body["key"]) > len(body["prefix"])


def test_revoked_key(proj):
    k = proj.new_key("operator")
    keys = proj.get("/v1/api-keys").json()["data"]
    assert all("key_hash" not in x for x in keys)
    kid = next(x["id"] for x in keys if x["name"] == "operator-key")
    assert proj.get("/v1/projects/me", key=k).status_code == 200
    assert proj.req("DELETE", f"/v1/api-keys/{kid}").status_code == 204
    assert proj.get("/v1/projects/me", key=k).status_code == 401


def test_rate_limit_returns_429_with_retry_after(proj, monkeypatch):
    monkeypatch.setenv("EVALPLANE_RATE_LIMIT_PER_MIN", "2")
    k = proj.new_key("operator")
    codes = [proj.get("/v1/projects/me", key=k) for _ in range(4)]
    assert [c.status_code for c in codes][:2] == [200, 200]
    limited = [c for c in codes if c.status_code == 429]
    assert limited and int(limited[0].headers["retry-after"]) >= 1
    assert limited[0].json()["error"]["code"] == "rate_limited"


@pytest.mark.no_db
def test_token_bucket_math():
    auth.reset_rate_limits()
    assert auth.take_token("k", 60, now=0.0) == 0.0
    for _ in range(59):
        assert auth.take_token("k", 60, now=0.0) == 0.0
    wait = auth.take_token("k", 60, now=0.0)
    assert 0.9 < wait <= 1.0
    assert auth.take_token("k", 60, now=1.0) == 0.0


def test_idempotency_key_replays_and_detects_reuse(proj):
    h = {"Idempotency-Key": "abc-123"}
    a = proj.post("/v1/datasets", {"name": "idem"}, headers=h)
    b = proj.post("/v1/datasets", {"name": "idem"}, headers=h)
    assert a.status_code == 201 and b.json() == a.json()
    assert len(proj.get("/v1/datasets").json()["data"]) == 1
    c = proj.post("/v1/datasets", {"name": "different"}, headers=h)
    assert c.status_code == 422 and c.json()["error"]["code"] == "idempotency_conflict"


def test_openapi_is_complete(client):
    spec = client.get("/openapi.json").json()
    assert len(spec["paths"]) >= 50
    assert "ErrorEnvelope" in spec["components"]["schemas"]
    ops = [op for path in spec["paths"].values() for op in path.values()]
    assert all(op.get("tags") for op in ops) and all(op.get("operationId") for op in ops)
    assert len({op["operationId"] for op in ops}) == len(ops)
    assert "ApiKey" in spec["components"]["securitySchemes"]
