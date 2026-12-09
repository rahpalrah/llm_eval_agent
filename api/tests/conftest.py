import os
import uuid

import pytest

os.environ.setdefault("EVALPLANE_BOOTSTRAP_TOKEN", "test-bootstrap-token")
os.environ.setdefault("EVALPLANE_SECRET_KEY", "test-secret-key-for-fernet-derivation")
os.environ["EVALPLANE_RATE_LIMIT_PER_MIN"] = "100000"
os.environ["EVALPLANE_ENV"] = "dev"
os.environ.pop("EVALPLANE_TARGET_ALLOWLIST", None)
os.environ.pop("OTEL_EXPORTER_OTLP_ENDPOINT", None)

DATABASE_URL = os.environ.get("DATABASE_URL")
BOOTSTRAP = os.environ["EVALPLANE_BOOTSTRAP_TOKEN"]


def pytest_collection_modifyitems(config, items):
    if DATABASE_URL:
        return
    skip = pytest.mark.skip(
        reason="DATABASE_URL is not set: API tests need a real Postgres "
        "(e.g. postgresql://postgres:test@localhost:55432/postgres)"
    )
    for item in items:
        if "no_db" not in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def _schema():
    if not DATABASE_URL:
        yield
        return
    from app import db, migrate

    migrate.migrate()
    migrate.migrate()  # idempotent second run
    yield
    db.close_pool()


@pytest.fixture(scope="session")
def client():
    from app.main import app
    from fastapi.testclient import TestClient

    return TestClient(app, raise_server_exceptions=False)


class Proj:
    def __init__(self, client, data):
        self.client = client
        self.id = data["project"]["id"]
        self.key = data["api_key"]
        self.h = {"Authorization": f"Bearer {self.key}"}

    def req(self, method, path, key=None, **kw):
        headers = {"Authorization": f"Bearer {key or self.key}", **kw.pop("headers", {})}
        return self.client.request(method, path, headers=headers, **kw)

    def get(self, path, **kw):
        return self.req("GET", path, **kw)

    def post(self, path, json=None, **kw):
        return self.req("POST", path, json=json, **kw)

    def patch(self, path, json=None, **kw):
        return self.req("PATCH", path, json=json, **kw)

    def new_key(self, role, name=None):
        r = self.post("/v1/api-keys", {"name": name or f"{role}-key", "role": role})
        assert r.status_code == 201, r.text
        return r.json()["key"]


@pytest.fixture()
def proj(client):
    r = client.post(
        "/v1/projects",
        json={"name": f"p-{uuid.uuid4().hex[:8]}"},
        headers={"Authorization": f"Bearer {BOOTSTRAP}"},
    )
    assert r.status_code == 201, r.text
    return Proj(client, r.json())


@pytest.fixture()
def other(client):
    r = client.post(
        "/v1/projects",
        json={"name": f"o-{uuid.uuid4().hex[:8]}"},
        headers={"Authorization": f"Bearer {BOOTSTRAP}"},
    )
    return Proj(client, r.json())


def make_dataset(p, items, name=None, kind="golden", freeze=True):
    r = p.post("/v1/datasets", {"name": name or f"ds-{uuid.uuid4().hex[:6]}", "kind": kind})
    assert r.status_code == 201, r.text
    ds = r.json()
    r = p.post(f"/v1/datasets/{ds['id']}/items", {"items": items})
    assert r.status_code == 201, r.text
    v = r.json()["version"]
    if freeze:
        assert p.post(f"/v1/datasets/{ds['id']}/versions/{v}/freeze").status_code == 200
    return ds, v


def make_evaluator(p, name, type_, params, status=None):
    r = p.post("/v1/evaluators", {"name": name, "type": type_, "params": params})
    assert r.status_code == 201, r.text
    ev = r.json()
    if status:
        r = p.post(f"/v1/evaluators/{ev['id']}/status", {"status": status, "reason": "test setup"})
        assert r.status_code == 200, r.text
        ev = r.json()
    return ev
