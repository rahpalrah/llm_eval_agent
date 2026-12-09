import json
import random
from datetime import UTC

import httpx
from app import db
from app.services import jobs, l6, otel_export, sampler

from tests.conftest import make_dataset, make_evaluator


def new_rec(p, key, loosens=False, **kw):
    return db.fetchone(
        "INSERT INTO recommendations (project_id, rec_key, trigger, target, change, why, loosens, evidence) "
        "VALUES (%s,%s,'t','target',%s,'why',%s,%s) RETURNING *",
        (p.id, key, db.J("do the thing"), loosens, db.J(kw.get("evidence", {}))),
    )


def test_recommendation_approve_reject_rules(proj):
    op = proj.new_key("operator")
    normal, loosening = (
        new_rec(proj, "REC-2026-12-0001"),
        new_rec(proj, "REC-2026-12-0002", loosens=True),
    )
    # loosening needs admin
    r = proj.post(f"/v1/recommendations/{loosening['id']}/approve", {}, key=op)
    assert r.status_code == 403 and r.json()["error"]["code"] == "governance_violation"
    assert (
        proj.post(f"/v1/recommendations/{loosening['id']}/approve", {"reason": "reviewed"}).json()[
            "status"
        ]
        == "approved"
    )
    # reject requires a reason
    assert proj.post(f"/v1/recommendations/{normal['id']}/reject", {}, key=op).status_code == 422
    assert (
        proj.post(f"/v1/recommendations/{normal['id']}/reject", {"reason": ""}, key=op).status_code
        == 422
    )
    r = proj.post(f"/v1/recommendations/{normal['id']}/reject", {"reason": "not needed"}, key=op)
    assert r.json()["status"] == "rejected" and r.json()["review_reason"] == "not needed"
    assert proj.post(f"/v1/recommendations/{normal['id']}/approve", {}, key=op).status_code == 409
    # approve does not apply; apply is a separate step
    n2 = new_rec(proj, "REC-2026-12-0003")
    assert proj.post(f"/v1/recommendations/{n2['id']}/apply", key=op).status_code == 409
    assert (
        proj.post(f"/v1/recommendations/{n2['id']}/approve", key=op).json()["status"] == "approved"
    )
    assert proj.post(f"/v1/recommendations/{n2['id']}/apply", key=op).json()["status"] == "applied"
    # annotator cannot review
    n3 = new_rec(proj, "REC-2026-12-0004")
    assert (
        proj.post(
            f"/v1/recommendations/{n3['id']}/approve", {}, key=proj.new_key("annotator")
        ).status_code
        == 403
    )
    actions = [
        a["action"]
        for a in db.fetchall("SELECT action FROM audit_log WHERE project_id=%s", (proj.id,))
    ]
    assert {
        "recommendation.approve",
        "recommendation.reject",
        "recommendation.apply",
        "api_key.create",
    } <= set(actions)


def test_apply_evaluator_draft_creates_shadow_evaluator(proj):
    fm = proj.post("/v1/failure-modes", {"key": "leaks-email", "name": "Leaks email"}).json()
    rec = new_rec(
        proj,
        "REC-2026-12-0010",
        evidence={
            "failure_mode_id": fm["id"],
            "evaluator_draft": {
                "type": "l1.pii",
                "name": "leaks-email",
                "params": {},
                "status": "shadow",
            },
        },
    )
    proj.post(f"/v1/recommendations/{rec['id']}/approve", {})
    out = proj.post(f"/v1/recommendations/{rec['id']}/apply").json()
    ev = proj.get(f"/v1/evaluators/{out['effects']['evaluator_id']}").json()
    assert ev["status"] == "shadow" and ev["name"] == "leaks-email"


def test_failure_mode_lifecycle(proj):
    a = proj.post("/v1/failure-modes", {"key": "a", "name": "A"}).json()
    b = proj.post("/v1/failure-modes", {"key": "b", "name": "B"}).json()
    assert proj.post("/v1/failure-modes", {"key": "a", "name": "dup"}).status_code == 409
    assert (
        proj.post(f"/v1/failure-modes/{a['id']}/merge", {"into": b["id"]}).json()["status"]
        == "merged"
    )
    assert proj.post(f"/v1/failure-modes/{b['id']}/reject").json()["status"] == "rejected"
    assert len(proj.get("/v1/failure-modes?status=rejected").json()["data"]) == 1


def test_sealed_holdout_protection(proj):
    op = proj.new_key("operator")
    items = [{"external_id": "h1", "input": "secret question", "reference": "secret answer"}]
    # only admin may create a sealed dataset; holdout defaults to sealed
    assert proj.post("/v1/datasets", {"name": "hold", "kind": "holdout"}, key=op).status_code == 403
    assert (
        proj.post("/v1/datasets", {"name": "bad", "kind": "golden", "sealed": True}).status_code
        == 422
    )
    ds, v = make_dataset(proj, items, name="hold", kind="holdout")
    assert ds["sealed"] is True
    # nobody reads items through the normal endpoint, not even admin
    assert proj.get(f"/v1/datasets/{ds['id']}/items").status_code == 403
    assert (
        proj.get(f"/v1/datasets/{ds['id']}/items", key=op).json()["error"]["code"]
        == "sealed_dataset"
    )
    assert proj.get(f"/v1/datasets/{ds['id']}", key=op).status_code == 403
    assert proj.post(f"/v1/datasets/{ds['id']}/items", {"items": items}, key=op).status_code == 403
    assert ds["id"] not in [d["id"] for d in proj.get("/v1/datasets", key=op).json()["data"]]
    # runs on it are admin-only
    ev = make_evaluator(proj, "em", "l1.exact_match", {})
    body = {
        "dataset_id": ds["id"],
        "evaluator_ids": [ev["id"]],
        "observations": [{"item_id": "h1", "observation": {"output": "secret answer"}}],
    }
    assert proj.post("/v1/runs", body, key=op).status_code == 403
    run = proj.post("/v1/runs", body).json()
    jobs.process_all()
    assert proj.get(f"/v1/runs/{run['id']}", key=op).status_code == 403
    assert proj.get(f"/v1/runs/{run['id']}/results", key=op).status_code == 403
    assert run["id"] not in [r["id"] for r in proj.get("/v1/runs", key=op).json()["data"]]
    assert proj.get(f"/v1/runs/{run['id']}").json()["status"] == "succeeded"
    # L6 never sees runs on sealed datasets
    with db.tx() as conn:
        assert run["id"] not in [str(r["id"]) for r in l6.visible_runs(conn, proj.id)]
        assert l6.build_advisor_metrics(conn, proj.id).get("suite_saturated") is None
    # admin audit is the only door, and it is logged
    assert proj.get("/v1/l6/audit", key=op).status_code == 403
    audit = proj.get("/v1/l6/audit").json()
    assert audit["datasets"][0]["versions"][0]["items"][0]["reference"] == "secret answer"
    assert db.fetchone(
        "SELECT 1 FROM audit_log WHERE project_id=%s AND action='sealed.read'", (proj.id,)
    )


def test_l6_advisor_job_creates_recommendation_and_cron_is_idempotent(proj):
    ev = make_evaluator(
        proj,
        "judge",
        "l3.binary_judge",
        {"judge": {"provider": "stub", "family": "f"}, "rubric": "r"},
    )
    db.execute(
        "INSERT INTO calibrations (project_id, evaluator_id, evaluator_version, split, metrics, passed, targets) "
        "VALUES (%s,%s,1,'dev',%s,false,%s)",
        (
            proj.id,
            ev["id"],
            db.J({"n": 80, "tpr": 0.6, "tnr": 0.7, "kappa": 0.2}),
            db.J({"kappa": 0.6}),
        ),
    )
    r = proj.post("/v1/l6/run")
    assert r.status_code == 202 and len(r.json()["job_ids"]) == 2
    jobs.process_all()
    recs = proj.get("/v1/recommendations").json()["data"]
    assert [x["trigger"] for x in recs] == ["judge_calibration_drop"]
    assert (
        recs[0]["rec_key"].startswith("REC-")
        and recs[0]["status"] == "proposed"
        and recs[0]["loosens"] is False
    )
    # running again does not duplicate an open recommendation
    proj.post("/v1/l6/run")
    jobs.process_all()
    assert len(proj.get("/v1/recommendations").json()["data"]) == 1
    failed = db.fetchall(
        "SELECT kind, error FROM jobs WHERE project_id=%s AND status='failed'", (proj.id,)
    )
    assert failed == []

    from datetime import datetime

    now = datetime(2031, 3, 4, 12, tzinfo=UTC)
    first = jobs.schedule_cron(now)
    assert first >= 3
    assert jobs.schedule_cron(now) == 0
    assert (
        jobs.schedule_cron(datetime(2031, 3, 5, 12, tzinfo=UTC)) >= 2
    )  # next day: advisor + learner


def test_job_retry_backoff_and_max_attempts(proj):
    with db.tx() as conn:
        jid = jobs.enqueue(conn, "no.such.kind", {}, proj.id)
    assert jobs.process_one() or True
    row = db.fetchone("SELECT * FROM jobs WHERE id=%s", (jid,))
    # may belong to an earlier claim by process_one above; force deterministic checks
    assert row["status"] in ("queued", "running", "failed")
    db.execute("UPDATE jobs SET status='queued', attempts=4, run_after=now() WHERE id=%s", (jid,))
    for _ in range(20):
        if not jobs.process_one():
            break
    row = db.fetchone("SELECT * FROM jobs WHERE id=%s", (jid,))
    assert row["status"] == "failed" and row["attempts"] == 5 and "no handler" in row["error"]
    assert [jobs.backoff_seconds(n) for n in (1, 2, 3, 4)] == [5, 10, 20, 40]


def test_skip_locked_claims_each_job_once(proj):
    with db.tx() as conn:
        ids = {jobs.enqueue(conn, "noop.test", {}, proj.id, run_after=None) for _ in range(3)}
    claimed = []
    for _ in range(3):
        j = jobs.claim("w")
        if j and str(j["id"]) in ids:
            claimed.append(str(j["id"]))
    assert len(claimed) == len(set(claimed))


# ---- online sampling / annotation queue ----


def ingest(p, n, **extra):
    traces = [
        {
            "trace_id": f"{p.id[:8]}-{i}-{random.random()}",
            "input": f"question {i}",
            "output": "my email is a@b.com" if i == 0 else "fine",
            **extra,
        }
        for i in range(n)
    ]
    ids = p.post("/v1/traces", {"traces": traces}).json()["ids"]
    return [t["trace_id"] for t in traces], ids


class FixedRng:
    def __init__(self, v):
        self.v = v

    def random(self):
        return self.v


def test_online_sampling_evaluates_and_queues(proj):
    pii = make_evaluator(proj, "pii", "l1.pii", {})
    assert (
        proj.post(
            "/v1/online-rules", {"evaluator_ids": [pii["id"]], "sample_rate": 1.0}
        ).status_code
        == 201
    )
    names, _ = ingest(proj, 3)
    stats = sampler.process_new_traces(rng=FixedRng(0.0))
    assert stats["seen"] >= 3 and stats["evaluate"] >= 3
    jobs.process_all()
    t0 = proj.get(f"/v1/traces/{names[0]}").json()
    assert [r["evaluator_name"] for r in t0["results"]] == ["pii"] and t0["results"][0][
        "label"
    ] == "fail"
    assert t0["sampled_at"]
    # always keep a random share for humans (rng 0.0 < floor)
    q = proj.get("/v1/annotations/queue").json()["data"]
    assert len(q) == 3 and {x["reason"] for x in q} == {"random"}
    # nothing is re-sampled
    assert sampler.process_new_traces(rng=FixedRng(0.0))["seen"] == 0


def test_no_random_pick_when_rate_zero_and_rng_high(proj):
    pii = make_evaluator(proj, "pii", "l1.pii", {})
    rule = proj.post("/v1/online-rules", {"evaluator_ids": [pii["id"]], "sample_rate": 0.0}).json()
    ingest(proj, 2)
    sampler.process_new_traces(rng=FixedRng(0.99))
    jobs.process_all()
    assert proj.get("/v1/annotations/queue").json()["data"] == []
    assert (
        proj.patch(f"/v1/online-rules/{rule['id']}", {"enabled": False, "sample_rate": 0.5}).json()[
            "enabled"
        ]
        is False
    )


def test_feedback_forces_keep_and_annotation_roundtrip(proj):
    pii = make_evaluator(proj, "pii", "l1.pii", {})
    proj.post("/v1/online-rules", {"evaluator_ids": [pii["id"]], "sample_rate": 0.0})
    names, _ = ingest(proj, 2)
    sampler.process_new_traces(rng=FixedRng(0.99))
    ing = proj.new_key("ingest")
    assert (
        proj.post(
            f"/v1/traces/{names[1]}/feedback", {"rating": "down", "comment": "wrong"}, key=ing
        ).status_code
        == 200
    )
    assert (
        proj.post(f"/v1/traces/{names[0]}/feedback", {"flagged": True}, key=ing).status_code == 200
    )
    jobs.process_all()
    ann = proj.new_key("annotator")
    q = proj.get("/v1/annotations/queue", key=ann).json()["data"]
    assert [x["reason"] for x in q] == ["flagged", "negative_feedback"]  # priority order
    assert proj.get(f"/v1/traces/{names[1]}").json()["results"], (
        "negative feedback trace was evaluated"
    )
    fm = proj.post("/v1/failure-modes", {"key": "wrong-answer", "name": "Wrong"}).json()
    r = proj.post(
        f"/v1/annotations/{q[1]['id']}",
        {"label": "fail", "critique": "bad", "failure_mode_key": "wrong-answer"},
        key=ann,
    )
    assert r.status_code == 200 and r.json()["status"] == "done"
    assert proj.post(f"/v1/annotations/{q[1]['id']}", {"label": "pass"}, key=ann).status_code == 409
    labels = proj.get(f"/v1/calibration/labels?failure_mode_id={fm['id']}").json()["data"]
    assert (
        len(labels) == 1
        and labels[0]["human_label"] is False
        and labels[0]["labeled_by"].startswith("key:")
    )
    assert (
        proj.post(f"/v1/annotations/{q[0]['id']}", {"label": "skip"}, key=ann).json()["status"]
        == "skipped"
    )


def test_otel_export_emits_gen_ai_evaluation_result(monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    seen = []

    def handler(request: httpx.Request):
        seen.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={})

    res = {
        "evaluator": "faithfulness",
        "label": "fail",
        "score": 0.25,
        "explanation": "unsupported claim",
    }
    n = otel_export.export_results(
        [(res, "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"), (res, "not-hex", None)],
        transport=httpx.MockTransport(handler),
    )
    assert n == 2 and seen[0][0] == "http://collector:4318/v1/logs"
    recs = seen[0][1]["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
    attrs = {a["key"]: a["value"] for a in recs[0]["attributes"]}
    assert attrs["gen_ai.evaluation.name"] == {"stringValue": "faithfulness"}
    assert attrs["gen_ai.evaluation.score.value"] == {"doubleValue": 0.25}
    assert attrs["gen_ai.evaluation.score.label"] == {"stringValue": "fail"}
    assert attrs["gen_ai.evaluation.explanation"] == {"stringValue": "unsupported claim"}
    assert (
        recs[0]["traceId"] == "4bf92f3577b34da6a3ce929d0e0e4736"
        and recs[0]["spanId"] == "00f067aa0ba902b7"
    )
    assert "traceId" not in recs[1]
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    assert otel_export.export_results([(res, None, None)]) == 0
