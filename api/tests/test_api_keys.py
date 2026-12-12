"""API key expiry and rotation. The jobs/projects tables are shared across tests, so every test
creates its own project and only asserts on its own keys."""

import pytest
from app import db
from app.config import get_settings

from tests.conftest import BOOTSTRAP


def _expire(key_id, delta_sql="interval '1 hour'", sign="-"):
    db.execute(f"UPDATE api_keys SET expires_at = now() {sign} {delta_sql} WHERE id=%s", (key_id,))


def _create(proj, **extra):
    r = proj.post("/v1/api-keys", {"name": "k", "role": "operator", **extra})
    assert r.status_code == 201, r.text
    return r.json()


def test_null_expiry_still_works(proj):
    k = _create(proj)
    assert k["expires_at"] is None
    r = proj.get("/v1/projects/me", key=k["key"])
    assert r.status_code == 200
    assert "x-evalplane-key-expires" not in r.headers


def test_expired_key_is_401_key_expired(proj):
    k = _create(proj)
    _expire(k["id"])
    r = proj.get("/v1/projects/me", key=k["key"])
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "key_expired"
    # distinct from an unknown key
    bad = proj.get("/v1/projects/me", key="ep_live_nope")
    assert bad.json()["error"]["code"] == "unauthorized"


def test_expires_in_days_sets_expiry_and_validates(proj):
    k = _create(proj, expires_in_days=30)
    assert k["expires_at"] is not None
    for bad in (0, 366, -1):
        r = proj.post("/v1/api-keys", {"name": "x", "role": "operator", "expires_in_days": bad})
        assert r.status_code == 422, bad


def test_header_when_expiring_within_14_days(proj):
    soon = _create(proj, expires_in_days=7)
    r = proj.get("/v1/projects/me", key=soon["key"])
    assert r.status_code == 200
    assert r.headers["x-evalplane-key-expires"]
    later = _create(proj, expires_in_days=60)
    r = proj.get("/v1/projects/me", key=later["key"])
    assert "x-evalplane-key-expires" not in r.headers


def test_list_shows_expiry_fields(proj):
    k = _create(proj, expires_in_days=5)
    row = next(x for x in proj.get("/v1/api-keys").json()["data"] if x["id"] == k["id"])
    assert row["expires_at"] is not None
    assert row["rotated_from"] is None


def test_default_ttl_env_applies(client, proj, monkeypatch):
    monkeypatch.setenv("EVALPLANE_KEY_DEFAULT_TTL_DAYS", "90")
    assert get_settings().key_default_ttl_days == 90
    assert _create(proj)["expires_at"] is not None
    # an explicit value wins over the default
    explicit = _create(proj, expires_in_days=1)
    assert explicit["expires_at"] is not None
    # bootstrap-created admin keys take the default too
    r = client.post(
        "/v1/projects",
        json={"name": "ttl-boot"},
        headers={"Authorization": f"Bearer {BOOTSTRAP}"},
    )
    row = db.fetchone("SELECT expires_at FROM api_keys WHERE id=%s", (r.json()["key_id"],))
    assert row["expires_at"] is not None


@pytest.mark.parametrize("value", ["", "0", "-3", "abc"])
def test_default_ttl_unset_or_invalid_means_no_expiry(proj, monkeypatch, value):
    monkeypatch.setenv("EVALPLANE_KEY_DEFAULT_TTL_DAYS", value)
    assert get_settings().key_default_ttl_days is None
    assert _create(proj)["expires_at"] is None


def test_default_ttl_not_set_by_default(proj, monkeypatch):
    monkeypatch.delenv("EVALPLANE_KEY_DEFAULT_TTL_DAYS", raising=False)
    assert get_settings().key_default_ttl_days is None
    assert _create(proj)["expires_at"] is None


def test_rotate_returns_new_key_old_works_during_grace_then_fails(proj):
    old = _create(proj, name="svc", role="ingest")
    r = proj.post(f"/v1/api-keys/{old['id']}/rotate", {})
    assert r.status_code == 201, r.text
    new = r.json()
    assert new["key"] != old["key"]
    assert new["name"] == "svc" and new["role"] == "ingest"
    assert new["rotated_from"] == old["id"]
    # default grace is 24h: old key still authenticates and advertises its expiry
    ok = proj.get("/v1/projects/me", key=old["key"])
    assert ok.status_code == 200
    assert ok.headers["x-evalplane-key-expires"]
    assert proj.get("/v1/projects/me", key=new["key"]).status_code == 200
    # grace elapses
    _expire(old["id"])
    gone = proj.get("/v1/projects/me", key=old["key"])
    assert gone.status_code == 401
    assert gone.json()["error"]["code"] == "key_expired"


def test_rotate_grace_zero_revokes_now(proj):
    old = _create(proj)
    r = proj.post(f"/v1/api-keys/{old['id']}/rotate", {"grace_hours": 0})
    assert r.status_code == 201, r.text
    gone = proj.get("/v1/projects/me", key=old["key"])
    assert gone.status_code == 401
    assert gone.json()["error"]["code"] == "unauthorized"
    assert proj.get("/v1/projects/me", key=r.json()["key"]).status_code == 200


def test_rotate_writes_exactly_one_audit_entry(proj):
    old = _create(proj)
    n = lambda: db.fetchone(  # noqa: E731
        "SELECT count(*) AS n FROM audit_log WHERE project_id=%s AND action='api_key.rotate'",
        (proj.id,),
    )["n"]
    assert n() == 0
    assert proj.post(f"/v1/api-keys/{old['id']}/rotate", {}).status_code == 201
    assert n() == 1


def test_rotate_never_extends_an_existing_shorter_expiry(proj):
    old = _create(proj, expires_in_days=1)
    r = proj.post(f"/v1/api-keys/{old['id']}/rotate", {"grace_hours": 720})
    assert r.status_code == 201, r.text
    row = db.fetchone(
        "SELECT expires_at < now() + interval '25 hours' AS short FROM api_keys WHERE id=%s",
        (old["id"],),
    )
    assert row["short"]


def test_rotate_revoked_key_is_409(proj):
    old = _create(proj)
    assert proj.req("DELETE", f"/v1/api-keys/{old['id']}").status_code == 204
    r = proj.post(f"/v1/api-keys/{old['id']}/rotate", {})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "conflict"


def test_rotate_expired_key_is_409(proj):
    old = _create(proj)
    _expire(old["id"])
    assert proj.post(f"/v1/api-keys/{old['id']}/rotate", {}).status_code == 409


def test_rotate_requires_admin(proj):
    victim = _create(proj)
    op = proj.new_key("operator")
    r = proj.post(f"/v1/api-keys/{victim['id']}/rotate", {}, key=op)
    assert r.status_code == 403


def test_rotate_other_projects_key_is_404(proj, other):
    victim = _create(proj)
    r = other.post(f"/v1/api-keys/{victim['id']}/rotate", {})
    assert r.status_code == 404
    # and the victim is untouched
    assert proj.get("/v1/projects/me", key=victim["key"]).status_code == 200
    assert "x-evalplane-key-expires" not in proj.get("/v1/projects/me", key=victim["key"]).headers


def test_rotate_validates_grace(proj):
    old = _create(proj)
    assert proj.post(f"/v1/api-keys/{old['id']}/rotate", {"grace_hours": -1}).status_code == 422
