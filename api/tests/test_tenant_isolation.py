"""Cross-project isolation sweep: every route that takes a resource id must refuse
another project's key. Enumerates the app's routes, so a new route is covered
automatically once its id parameter is known below."""

import re

from tests.conftest import make_dataset, make_evaluator

ITEMS = [{"external_id": "a", "input": "1+1", "reference": "2"}]
EXACT = {"name": "ex", "type": "l1.exact_match", "params": {}}
# params whose owner we can't cheaply create here; covered by their own tests
UNSEEDED = {"fm_id", "rec_id", "name", "version"}


def _seed(proj) -> dict[str, str]:
    ds, _ = make_dataset(proj, ITEMS)
    ev = make_evaluator(proj, "iso-ex", EXACT["type"], EXACT["params"])
    run = proj.post("/v1/runs", {"dataset_id": ds["id"], "evaluator_ids": [ev["id"]]}).json()
    proj.post("/v1/traces", {"traces": [{"trace_id": "iso-t", "input": "q", "output": "a"}]})
    trace = proj.get("/v1/traces?limit=1").json()["data"][0]
    item = proj.get(f"/v1/datasets/{ds['id']}/items?limit=1").json()["data"][0]
    key = proj.post("/v1/api-keys", {"name": "iso", "role": "annotator"}).json()
    ids = {
        "dataset_id": ds["id"],
        "evaluator_id": ev["id"],
        "run_id": run["id"],
        "trace_id": trace["id"],
        "item_id": item["id"],
        "key_id": key.get("id") or key.get("api_key", {}).get("id"),
    }
    gate = proj.post(
        "/v1/gates/evaluate",
        {"candidate_run_id": run["id"], "policy": {"checks": []}},
    )
    if gate.status_code < 300 and "id" in gate.json():
        ids["gate_id"] = gate.json()["id"]
    rule = proj.post("/v1/online-rules", {"evaluator_ids": [ev["id"]], "sample_rate": 0.5})
    if rule.status_code < 300:
        ids["rule_id"] = rule.json()["id"]
    return {k: str(v) for k, v in ids.items() if v}


def test_no_route_serves_another_projects_resource(client, proj, other):
    from app.main import app

    ids = _seed(proj)
    checked, leaks = 0, []
    for route in app.routes:
        params = re.findall(r"\{(\w+)\}", getattr(route, "path", ""))
        if not params or not route.path.startswith("/v1/"):
            continue
        if any(p in UNSEEDED or p not in ids for p in params):
            continue
        path = route.path
        for p in params:
            path = path.replace("{" + p + "}", ids[p])
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            body = {} if method in ("POST", "PATCH", "PUT") else None
            r = other.req(method, path, json=body)
            checked += 1
            if r.status_code < 400 or any(v in r.text for v in ids.values()):
                leaks.append(f"{method} {route.path} -> {r.status_code}")
    assert not leaks, "cross-project access: " + "; ".join(leaks)
    seen = sorted({getattr(r, "path", type(r).__name__) for r in app.routes})[:40]
    assert checked >= 25, f"only {checked} pairs exercised; ids={sorted(ids)} routes={seen}"
