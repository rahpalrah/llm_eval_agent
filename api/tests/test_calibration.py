import uuid

import pytest
from app.services import jobs

from tests.conftest import make_dataset, make_evaluator

JUDGE = {
    "judge": {"provider": "stub", "family": "judgefam"},
    "rubric": "PASS if the answer is helpful.",
}


def labels(ev_id, n_pass=8, n_fail=8, split="dev", flip=0):
    out = []
    for i in range(n_pass):
        out.append(
            {
                "evaluator_id": ev_id,
                "item_ref": {
                    "case": {"input": f"q{i}"},
                    "observation": {"output": f"fine answer {i}"},
                },
                "human_label": True,
                "split": split,
            }
        )
    for i in range(n_fail):
        out.append(
            {
                "evaluator_id": ev_id,
                "item_ref": {
                    "case": {"input": f"f{i}"},
                    "observation": {"output": f"FAIL_ME bad {i}"},
                },
                "human_label": False,
                "split": split,
            }
        )
    for i in range(flip):  # human disagrees with the judge
        out[i]["human_label"] = False
    return out


def test_calibration_flow_and_corrected_rates(proj):
    ev = make_evaluator(proj, "helpful", "l3.binary_judge", JUDGE)
    r = proj.post("/v1/calibration/labels", {"labels": labels(ev["id"])})
    assert r.status_code == 201 and r.json()["accepted"] == 16
    assert {x["split"] for x in r.json()["labels"]} == {"dev"}
    assert len(proj.get("/v1/calibration/labels?split=dev&limit=100").json()["data"]) == 16
    cal = proj.post(
        f"/v1/evaluators/{ev['id']}/calibrate?wait=true",
        {"split": "dev", "targets": {"kappa": 0.6, "tpr": 0.8, "tnr": 0.8}},
    )
    assert cal.status_code == 201, cal.text
    c = cal.json()
    assert c["passed"] is True and c["evaluator_version"] == 1 and c["split"] == "dev"
    m = c["metrics"]
    assert m["n"] == 16 and m["tpr"] == 1.0 and m["tnr"] == 1.0 and m["kappa"] == pytest.approx(1.0)
    assert len(m["tpr_ci"]) == 2 and len(m["tnr_ci"]) == 2
    assert c["targets"]["kappa"] == 0.6
    hist = proj.get(f"/v1/evaluators/{ev['id']}/calibrations").json()["data"]
    assert len(hist) == 1 and hist[0]["passed"] is True

    # a run through the judge, then bias-corrected rates
    ds, _ = make_dataset(proj, [{"external_id": f"i{i}", "input": f"q{i}"} for i in range(4)])
    obs = [
        {"item_id": f"i{i}", "observation": {"output": "FAIL_ME" if i == 0 else "good"}}
        for i in range(4)
    ]
    run = proj.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [ev["id"]],
            "observations": obs,
            "sut_family": "sutfam",
        },
    ).json()
    jobs.process_all()
    done = proj.get(f"/v1/runs/{run['id']}").json()
    assert (
        done["status"] == "succeeded"
        and done["summary"]["evaluators"]["helpful"]["pass_rate"] == 0.75
    )
    cr = proj.get(f"/v1/runs/{run['id']}/corrected-rates").json()["evaluators"]["helpful"]
    assert cr["observed"] == 0.75 and cr["corrected"] == pytest.approx(0.75) and cr["tpr"] == 1.0


def test_poor_judge_fails_calibration_and_blocks_gate(proj):
    ev = make_evaluator(proj, "sloppy", "l3.binary_judge", JUDGE)
    proj.post("/v1/calibration/labels", {"labels": labels(ev["id"], flip=6)})
    c = proj.post(f"/v1/evaluators/{ev['id']}/calibrate?wait=true", {"split": "dev"}).json()
    assert c["passed"] is False and min(c["metrics"]["tpr"], c["metrics"]["tnr"]) < 0.8
    # promote to gating (admin + reason), run, and require calibrated judges in the gate
    proj.post(f"/v1/evaluators/{ev['id']}/status", {"status": "gating", "reason": "test"})
    ds, _ = make_dataset(proj, [{"external_id": "i0", "input": "q"}])
    run = proj.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [ev["id"]],
            "sut_family": "sutfam",
            "observations": [{"item_id": "i0", "observation": {"output": "good"}}],
        },
    ).json()
    jobs.process_all()
    policy = {
        "checks": [{"evaluator": "sloppy", "kind": "floor", "min": 0.5}],
        "require_calibrated_judges": True,
    }
    d = proj.post("/v1/gates/evaluate", {"candidate_run_id": run["id"], "policy": policy}).json()[
        "decision"
    ]
    assert d["passed"] is False
    assert any(c["kind"] == "calibrated_judge" and not c["passed"] for c in d["checks"])


def test_judge_family_rule_enforced_in_runs(proj):
    ev = make_evaluator(proj, "same-family", "l3.binary_judge", JUDGE)
    ds, _ = make_dataset(proj, [{"external_id": "i0", "input": "q"}])
    run = proj.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [ev["id"]],
            "sut_family": "judgefam",
            "observations": [{"item_id": "i0", "observation": {"output": "good"}}],
        },
    ).json()
    jobs.process_all()
    res = proj.get(f"/v1/runs/{run['id']}/results").json()["data"]
    assert res[0]["label"] == "error" and "family" in res[0]["explanation"]


def test_calibrate_without_labels_422_and_async_job(proj):
    ev = make_evaluator(proj, "nolabels", "l3.binary_judge", JUDGE)
    r = proj.post(f"/v1/evaluators/{ev['id']}/calibrate?wait=true", {"split": "test"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "no_labels"
    proj.post("/v1/calibration/labels", {"labels": labels(ev["id"])})
    r = proj.post(f"/v1/evaluators/{ev['id']}/calibrate", {"split": "dev"})
    assert r.status_code == 202
    jobs.process_all()
    assert len(proj.get(f"/v1/evaluators/{ev['id']}/calibrations").json()["data"]) == 1


def test_labels_from_traces_and_auto_split(proj):
    proj.post("/v1/traces", {"traces": [{"trace_id": "lt1", "input": "q", "output": "fine"}]})
    ev = make_evaluator(proj, "lab", "l3.binary_judge", JUDGE)
    r = proj.post(
        "/v1/calibration/labels",
        {
            "labels": [
                {"evaluator_id": ev["id"], "item_ref": {"trace_id": "lt1"}, "human_label": True}
            ]
        },
    )
    assert r.status_code == 201 and r.json()["labels"][0]["split"] in ("train", "dev", "test")
    again = proj.post(
        "/v1/calibration/labels",
        {
            "labels": [
                {"evaluator_id": ev["id"], "item_ref": {"trace_id": "lt1"}, "human_label": True}
            ]
        },
    )
    assert again.json()["labels"][0]["split"] == r.json()["labels"][0]["split"]  # deterministic
    bad = proj.post(
        "/v1/calibration/labels",
        {"labels": [{"item_ref": {"trace_id": "missing"}, "human_label": True}]},
    )
    assert bad.status_code == 422


def test_calibration_ignores_applies_to_scope(proj):
    # Labels carry no matching metadata; a scoped judge must still evaluate them all.
    ev = make_evaluator(
        proj, "scoped", "l3.binary_judge", {**JUDGE, "applies_to": {"cluster": ["rag_qa"]}}
    )
    proj.post("/v1/calibration/labels", {"labels": labels(ev["id"])})
    cal = proj.post(f"/v1/evaluators/{ev['id']}/calibrate?wait=true", {"split": "dev"})
    assert cal.status_code == 201, cal.text
    assert cal.json()["metrics"]["n"] == 16 and cal.json()["passed"] is True


def test_reclaimed_calibration_job_records_one_calibration(proj):
    from app import db

    ev = make_evaluator(proj, "dupcal", "l3.binary_judge", JUDGE)
    proj.post("/v1/calibration/labels", {"labels": labels(ev["id"], flip=0)})
    job = {
        "id": str(uuid.uuid4()),
        "project_id": proj.id,
        "payload": {"evaluator_id": ev["id"], "split": "dev"},
    }
    from app.services import calibration

    with db.tx() as conn:
        conn.execute(
            "INSERT INTO jobs (id, project_id, kind) VALUES (%s,%s,'calibration.run')",
            (job["id"], proj.id),
        )
    calibration.handle(job)
    calibration.handle(job)  # the job is re-claimed and runs again
    n = db.fetchone("SELECT count(*) AS n FROM calibrations WHERE evaluator_id=%s", (ev["id"],))[
        "n"
    ]
    assert n == 1
