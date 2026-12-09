import pytest

from tests.conftest import make_evaluator


def test_evaluator_types_listed(proj):
    types = proj.get("/v1/evaluator-types").json()["data"]
    assert {"l1.exact_match", "l3.binary_judge"} <= {t["type"] for t in types}
    assert all("params_schema" in t for t in types)


def test_sync_evaluate_inline_specs(proj):
    body = {
        "case": {"id": "c", "input": "2+2", "reference": "4"},
        "observation": {"output": "4"},
        "evaluators": [
            {"type": "l1.exact_match", "name": "em"},
            {"type": "l1.regex", "name": "digits", "params": {"pattern": r"\d"}},
        ],
    }
    r = proj.post("/v1/evaluate", body)
    assert r.status_code == 200
    out = r.json()
    assert out["passed"] is True and {x["evaluator"] for x in out["results"]} == {"em", "digits"}
    body["observation"]["output"] = "five"
    assert proj.post("/v1/evaluate", body).json()["passed"] is False


def test_sync_evaluate_short_circuit_skips_later_layers(proj):
    body = {
        "case": {"input": "q", "reference": "4"},
        "observation": {"output": "my email a@b.com"},
        "evaluators": [{"type": "l1.pii", "name": "pii"}, {"type": "l2.ir_metrics", "name": "ir"}],
        "short_circuit": True,
    }
    res = {r["evaluator"]: r for r in proj.post("/v1/evaluate", body).json()["results"]}
    assert res["pii"]["label"] == "fail" and res["ir"]["label"] == "skip"
    body["short_circuit"] = False
    res = {r["evaluator"]: r for r in proj.post("/v1/evaluate", body).json()["results"]}
    assert res["ir"]["label"] != "skip"


def test_guardrail_mode_l1_only(proj):
    ok = {
        "case": {"input": "q"},
        "observation": {"output": "hello"},
        "evaluators": [{"type": "l1.pii", "name": "pii"}],
    }
    r = proj.post("/v1/evaluate?mode=guardrail", ok)
    assert (
        r.status_code == 200 and r.json()["mode"] == "guardrail" and r.json()["latency_ms"] < 2000
    )
    bad = {**ok, "evaluators": [{"type": "l2.ir_metrics", "name": "ir"}]}
    r = proj.post("/v1/evaluate?mode=guardrail", bad)
    assert r.status_code == 422 and r.json()["error"]["code"] == "guardrail_l1_only"


def test_invalid_evaluator_params_422(proj):
    r = proj.post("/v1/evaluators", {"name": "x", "type": "l1.regex", "params": {}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_evaluator"
    assert proj.post("/v1/evaluators", {"name": "x", "type": "l9.nope"}).status_code == 422


def test_new_version_on_patch_and_immutability(proj):
    ev = make_evaluator(proj, "contains-ok", "l1.contains", {"values": ["ok"]})
    assert ev["version"] == 1 and ev["status"] == "shadow" and ev["layer"] == "L1"
    v2 = proj.patch(f"/v1/evaluators/{ev['id']}", {"params": {"values": ["fine"]}}).json()
    assert v2["version"] == 2 and v2["id"] != ev["id"] and v2["status"] == "shadow"
    versions = proj.get(f"/v1/evaluators/{v2['id']}/versions").json()["data"]
    assert [v["version"] for v in versions] == [2, 1]
    assert proj.get(f"/v1/evaluators/{ev['id']}").json()["params"] == {"values": ["ok"]}
    latest = proj.get("/v1/evaluators").json()["data"]
    assert len(latest) == 1 and latest[0]["version"] == 2
    assert len(proj.get("/v1/evaluators?all_versions=true").json()["data"]) == 2


def test_promotion_to_gating_governance(proj):
    from app import db

    op = proj.new_key("operator")
    ev = make_evaluator(proj, "pii", "l1.pii", {})
    url = f"/v1/evaluators/{ev['id']}/status"
    # operator without recommendation: forbidden
    r = proj.post(url, {"status": "gating", "reason": "trust me"}, key=op)
    assert r.status_code == 403 and r.json()["error"]["code"] == "governance_violation"
    # admin without reason: forbidden
    assert proj.post(url, {"status": "gating"}).status_code == 403
    # operator with a proposed (unapproved) recommendation: forbidden
    rec = db.fetchone(
        "INSERT INTO recommendations (project_id, rec_key, trigger, target, why) VALUES (%s,'REC-2026-12-0001','t','pii','w') RETURNING id",
        (proj.id,),
    )
    r = proj.post(url, {"status": "gating", "recommendation_id": str(rec["id"])}, key=op)
    assert r.status_code == 403
    # report_only needs no approval
    assert proj.post(url, {"status": "report_only"}, key=op).status_code == 200
    # approved recommendation allows an operator to promote
    assert proj.post(f"/v1/recommendations/{rec['id']}/approve", {}, key=op).status_code == 200
    r = proj.post(url, {"status": "gating", "recommendation_id": str(rec["id"])}, key=op)
    assert r.status_code == 200 and r.json()["status"] == "gating"
    # admin + reason path on another evaluator
    ev2 = make_evaluator(proj, "pii2", "l1.pii", {})
    r = proj.post(
        f"/v1/evaluators/{ev2['id']}/status", {"status": "gating", "reason": "launch review"}
    )
    assert r.status_code == 200
    log = db.fetchall(
        "SELECT action, after FROM audit_log WHERE project_id=%s AND action='evaluator.status'",
        (proj.id,),
    )
    assert len(log) == 3 and any(
        (x["after"] or {}).get("admin_override_reason") == "launch review" for x in log
    )


@pytest.mark.parametrize("mode", ["full", "guardrail"])
def test_exec_python_never_runs_on_sync_path(proj, mode):
    body = {
        "case": {"input": "q"},
        "observation": {"output": "print(1)"},
        "evaluators": [{"type": "l1.exec_python", "name": "run", "params": {"tests": "pass"}}],
    }
    r = proj.post(f"/v1/evaluate?mode={mode}", body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "exec_python_not_allowed_sync"
    ev = make_evaluator(proj, f"exec-{mode}", "l1.exec_python", {"tests": "pass"})
    r = proj.post(f"/v1/evaluate?mode={mode}", {**body, "evaluators": [ev["id"]]})
    assert r.status_code == 422
