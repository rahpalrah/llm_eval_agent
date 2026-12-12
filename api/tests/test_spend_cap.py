"""Per-project monthly spending cap: counter, checks at queue time / mid-run, 402, threshold webhook.

The judge is faked by wrapping the engine call so every evaluator result costs FIXED usd; the
projects are fresh per test, so spend is exact even though the jobs table is shared.
"""

import dataclasses
import json
import uuid
from datetime import date

import httpx
import pytest
from app import db
from app.config import get_settings
from app.services import engine_adapter as ea
from app.services import jobs, runner, sampler, spend, webhooks

from tests.conftest import BOOTSTRAP, make_dataset, make_evaluator
from tests.test_calibration import JUDGE, labels
from tests.test_governance_l6 import FixedRng, ingest

FIXED = 1.0


def items(tag):
    return [
        {"external_id": f"q{i}", "input": f"{tag} {i}+{i}", "reference": str(2 * i)}
        for i in range(1, 5)
    ]


def observations():
    return [
        {"item_id": f"q{i}", "observation": {"output": str(2 * i), "usage": {"cost_usd": 5.0}}}
        for i in range(1, 5)
    ]


def set_cap(p, cap):
    return p.req("PUT", "/v1/projects/me/spend-cap", json={"cap_usd": cap})


def me_spend(p):
    return p.get("/v1/projects/me").json()["spend"]


def add_spend(p, usd, month=None):
    with db.tx() as conn:
        spend.record(conn, p.id, usd, month)


@pytest.fixture()
def judge(monkeypatch):
    """Every cascade result costs FIXED usd. `calls` records the input of each evaluated case.

    The job queue is shared with other tests, so a test counts only calls for its own tag."""
    calls = []
    real = ea.run_cascade

    def fake(entries, *a, **k):
        out = real(entries, *a, **k)
        calls.append(str(a[0].input))
        for _, res in out:
            res["cost_usd"] = FIXED
        return out

    monkeypatch.setattr(ea, "run_cascade", fake)
    return calls


@pytest.fixture()
def setup(proj):
    proj.tag = f"t{uuid.uuid4().hex[:8]}"
    ds, _ = make_dataset(proj, items(proj.tag))
    em = make_evaluator(proj, "em", "l1.exact_match", {}, status="gating")
    return proj, ds, em


def evaluated(judge, p):
    return [c for c in judge if p.tag in c]


def create_run(p, ds, em, **kw):
    return p.post(
        "/v1/runs",
        {"dataset_id": ds["id"], "evaluator_ids": [em["id"]], "observations": observations(), **kw},
    )


# ---- counter -----------------------------------------------------------------------------


def test_record_accumulates_per_month(proj):
    this, last = spend.current_month(), date(2020, 1, 1)
    add_spend(proj, 1.25)
    add_spend(proj, 0.5)
    add_spend(proj, 7, month=last)
    add_spend(proj, 0)  # no-ops
    add_spend(proj, -3)
    assert spend.status(proj.id)["used_usd"] == pytest.approx(1.75)
    assert spend.status(proj.id, last)["used_usd"] == 7
    assert spend.status(proj.id, date(2020, 2, 1))["used_usd"] == 0
    assert spend.status(proj.id)["month"] == this


def test_only_the_current_month_counts_toward_the_cap(proj):
    assert set_cap(proj, 5).status_code == 200
    add_spend(proj, 100, month=date(2020, 1, 1))
    spend.check(proj.id)  # last year's spend is history
    add_spend(proj, 5)
    with pytest.raises(spend.SpendCapExceeded) as e:
        spend.check(proj.id)
    assert (e.value.used, e.value.cap) == (5, 5)
    spend.check(proj.id, estimate=-1)  # estimate is added to used before comparing


def test_migration_005_backfills_current_month(setup, judge):
    from app import migrate

    p, ds, em = setup
    assert create_run(p, ds, em).status_code == 202
    jobs.process_all()
    assert spend.status(p.id)["used_usd"] == 4 * FIXED
    db.execute("DELETE FROM project_spend WHERE project_id=%s", (p.id,))
    sql = (migrate.migrations_dir() / "005_project_spend.sql").read_text(encoding="utf-8")
    db.execute(sql)
    db.execute(sql)  # re-applying never double counts
    assert spend.status(p.id)["used_usd"] == 4 * FIXED


# ---- project API -------------------------------------------------------------------------


def test_no_cap_configured_changes_nothing(setup, judge):
    p, ds, em = setup
    s = me_spend(p)
    assert s["cap_usd"] is None and s["used_usd"] == 0 and s["month"] == str(spend.current_month())
    r = create_run(p, ds, em)
    assert r.status_code == 202, r.text
    jobs.process_all()
    assert p.get(f"/v1/runs/{r.json()['id']}").json()["status"] == "succeeded"
    ev = p.post(
        "/v1/evaluate",
        {
            "case": {"input": "q", "reference": "4"},
            "observation": {"output": "4"},
            "evaluators": [{"type": "l1.exact_match", "name": "em"}],
        },
    )
    assert ev.status_code == 200
    assert me_spend(p)["used_usd"] == 5 * FIXED and me_spend(p)["cap_usd"] is None


def test_admin_sets_and_clears_the_cap(proj):
    r = set_cap(proj, 12.5)
    assert r.status_code == 200 and r.json()["cap_usd"] == 12.5
    assert me_spend(proj)["cap_usd"] == 12.5
    assert proj.get("/v1/projects/me").json()["settings"]["spend_cap_usd_monthly"] == 12.5
    assert set_cap(proj, -1).status_code == 422
    assert set_cap(proj, "ten").status_code == 422
    assert me_spend(proj)["cap_usd"] == 12.5
    op = proj.new_key("operator")
    assert (
        proj.req("PUT", "/v1/projects/me/spend-cap", key=op, json={"cap_usd": 1}).status_code == 403
    )
    assert set_cap(proj, None).json()["cap_usd"] is None
    assert me_spend(proj)["cap_usd"] is None


def test_default_cap_from_env_applies_at_creation(client, monkeypatch):
    def create(**body):
        r = client.post(
            "/v1/projects",
            json={"name": f"d-{uuid.uuid4().hex[:6]}", **body},
            headers={"Authorization": f"Bearer {BOOTSTRAP}"},
        )
        assert r.status_code == 201, r.text
        key = r.json()["api_key"]
        return client.get("/v1/projects/me", headers={"Authorization": f"Bearer {key}"}).json()

    monkeypatch.delenv("EVALPLANE_DEFAULT_SPEND_CAP_USD", raising=False)
    assert create()["spend"]["cap_usd"] is None
    monkeypatch.setenv("EVALPLANE_DEFAULT_SPEND_CAP_USD", "25")
    assert create()["spend"]["cap_usd"] == 25
    assert create(settings={"spend_cap_usd_monthly": 3})["spend"]["cap_usd"] == 3
    assert create(settings={"spend_cap_usd_monthly": None})["spend"]["cap_usd"] is None
    r = client.post(
        "/v1/projects",
        json={"name": "bad", "settings": {"spend_cap_usd_monthly": "lots"}},
        headers={"Authorization": f"Bearer {BOOTSTRAP}"},
    )
    assert r.status_code == 422


@pytest.mark.no_db
def test_default_cap_env_parsing(monkeypatch):
    monkeypatch.delenv("EVALPLANE_DEFAULT_SPEND_CAP_USD", raising=False)
    assert get_settings().default_spend_cap_usd is None
    for raw, want in [
        ("", None),
        ("  ", None),
        ("abc", None),
        ("-5", None),
        ("10", 10.0),
        ("0", 0.0),
    ]:
        monkeypatch.setenv("EVALPLANE_DEFAULT_SPEND_CAP_USD", raw)
        assert get_settings().default_spend_cap_usd == want, raw


# ---- runs --------------------------------------------------------------------------------


def test_run_is_blocked_at_queue_time_when_over_cap(setup, judge):
    p, ds, em = setup
    set_cap(p, 2)
    add_spend(p, 2)
    r = create_run(p, ds, em)
    assert r.status_code == 402, r.text
    err = r.json()["error"]
    assert err["code"] == "spend_cap_exceeded"
    assert err["details"]["used"] == 2 and err["details"]["cap"] == 2
    assert p.get("/v1/runs").json()["data"] == []
    assert evaluated(judge, p) == []
    # a client-driven run may be opened, but cannot be completed while over the cap
    set_cap(p, 100)
    run = p.post("/v1/runs", {"dataset_id": ds["id"], "evaluator_ids": [em["id"]]}).json()
    p.post(f"/v1/runs/{run['id']}/observations", {"observations": observations()})
    set_cap(p, 2)
    assert p.post(f"/v1/runs/{run['id']}/complete").status_code == 402
    set_cap(p, 100)
    assert p.post(f"/v1/runs/{run['id']}/complete").status_code == 202


def test_run_stops_mid_way_and_resumes_without_respending(setup, judge, monkeypatch):
    monkeypatch.setattr(runner, "CHUNK", 1)  # one (item, epoch) per chunk: 4 chunks
    p, ds, em = setup
    set_cap(p, 3)
    run = create_run(p, ds, em).json()
    jobs.process_all()
    stopped = p.get(f"/v1/runs/{run['id']}").json()
    assert stopped["status"] == "failed"
    assert stopped["summary"]["reason"] == "spend_cap_exceeded"
    assert "spending cap" in stopped["summary"]["error"]
    kept = p.get(f"/v1/runs/{run['id']}/results?limit=100").json()["data"]
    assert len(kept) == 3 and len(evaluated(judge, p)) == 3, (
        "results scored before the cap stay stored"
    )
    assert me_spend(p)["used_usd"] == 3 * FIXED

    # still capped: cannot resume
    assert p.post(f"/v1/runs/{run['id']}/resume").status_code == 402
    set_cap(p, 100)
    r = p.post(f"/v1/runs/{run['id']}/resume")
    assert r.status_code == 202 and r.json()["status"] == "queued"
    jobs.process_all()
    done = p.get(f"/v1/runs/{run['id']}").json()
    assert done["status"] == "succeeded" and done["summary"]["n_results"] == 4
    assert "reason" not in done["summary"] and "error" not in done["summary"]
    keys = [
        (r["item_id"], r["evaluator_id"])
        for r in p.get(f"/v1/runs/{run['id']}/results?limit=100").json()["data"]
    ]
    assert len(keys) == len(set(keys)) == 4
    assert len(evaluated(judge, p)) == 4, (
        "the three scored cells were not evaluated (or paid for) again"
    )
    assert me_spend(p)["used_usd"] == 4 * FIXED


def test_resume_only_for_runs_stopped_by_the_cap(setup, judge):
    p, ds, em = setup
    run = create_run(p, ds, em).json()
    jobs.process_all()
    assert p.get(f"/v1/runs/{run['id']}").json()["status"] == "succeeded"
    assert p.post(f"/v1/runs/{run['id']}/resume").status_code == 409
    assert p.post(f"/v1/runs/{uuid.uuid4()}/resume").status_code == 404


def test_concurrent_replay_does_not_double_count(setup, judge):
    """Spend is recorded only for rows this transaction really inserted (ON CONFLICT DO NOTHING)."""
    p, ds, em = setup
    run = create_run(p, ds, em).json()
    jobs.process_all()
    assert me_spend(p)["used_usd"] == 4 * FIXED
    db.execute("UPDATE runs SET status='queued' WHERE id=%s", (run["id"],))
    runner.execute_run(run["id"])
    assert me_spend(p)["used_usd"] == 4 * FIXED


# ---- synchronous evaluate ----------------------------------------------------------------


EVAL_BODY = {
    "case": {"input": "q", "reference": "4"},
    "observation": {"output": "4"},
    "evaluators": [
        {"type": "l1.exact_match", "name": "em"},
        {"type": "l1.regex", "name": "digits", "params": {"pattern": r"\d"}},
    ],
}


def test_sync_evaluate_records_and_is_blocked_over_cap(proj, judge):
    set_cap(proj, 3)
    assert proj.post("/v1/evaluate", EVAL_BODY).status_code == 200
    assert me_spend(proj)["used_usd"] == 2 * FIXED
    assert proj.post("/v1/evaluate", EVAL_BODY).status_code == 200  # 2 < 3: in flight work finishes
    r = proj.post("/v1/evaluate", EVAL_BODY)
    assert r.status_code == 402, r.text
    err = r.json()["error"]
    assert err["code"] == "spend_cap_exceeded"
    assert err["details"]["used"] == 4 and err["details"]["cap"] == 3
    # guardrail mode is deterministic L1 only and never paid for, so never blocked
    assert proj.post("/v1/evaluate?mode=guardrail", EVAL_BODY).status_code == 200


# ---- calibration -------------------------------------------------------------------------


@pytest.fixture()
def paid_calibration(monkeypatch):
    real = ea.safe_evaluate
    monkeypatch.setattr(
        ea, "safe_evaluate", lambda *a, **k: dataclasses.replace(real(*a, **k), cost_usd=FIXED)
    )


def calibration_setup(p):
    ev = make_evaluator(p, "helpful", "l3.binary_judge", JUDGE)
    assert p.post("/v1/calibration/labels", {"labels": labels(ev["id"])}).status_code == 201
    return ev


def test_calibration_records_spend_and_is_blocked_over_cap(proj, paid_calibration):
    ev = calibration_setup(proj)
    url = f"/v1/evaluators/{ev['id']}/calibrate"
    assert proj.post(url + "?wait=true", {"split": "dev"}).status_code == 201
    assert me_spend(proj)["used_usd"] == 16 * FIXED
    set_cap(proj, 10)
    for suffix in ("?wait=true", ""):
        r = proj.post(url + suffix, {"split": "dev"})
        assert r.status_code == 402 and r.json()["error"]["code"] == "spend_cap_exceeded"
    assert len(proj.get(f"/v1/evaluators/{ev['id']}/calibrations").json()["data"]) == 1


def test_queued_calibration_hitting_the_cap_fails_without_retries(proj, paid_calibration):
    ev = calibration_setup(proj)
    queued = proj.post(f"/v1/evaluators/{ev['id']}/calibrate", {"split": "dev"})
    assert queued.status_code == 202
    job_id = queued.json()["job_id"]
    set_cap(proj, 1)
    add_spend(proj, 1)  # the cap was reached while the job waited
    jobs.process_all()
    job = db.fetchone("SELECT status, attempts, error FROM jobs WHERE id=%s", (job_id,))
    assert job["status"] == "failed" and job["attempts"] == 1
    assert "Monthly spending cap" in job["error"]
    assert proj.get(f"/v1/evaluators/{ev['id']}/calibrations").json()["data"] == []


# ---- online sampling ---------------------------------------------------------------------


def test_online_evaluation_records_spend_and_stops_over_cap(proj, judge):
    pii = make_evaluator(proj, "pii", "l1.pii", {})
    proj.post("/v1/online-rules", {"evaluator_ids": [pii["id"]], "sample_rate": 1.0})
    ingest(proj, 2)
    sampler.process_new_traces(rng=FixedRng(0.0))
    jobs.process_all()
    assert me_spend(proj)["used_usd"] == 2 * FIXED

    set_cap(proj, 2)  # reached
    _, ids = ingest(proj, 2)
    sampler.process_new_traces(rng=FixedRng(0.0))
    queued = db.fetchone(
        "SELECT count(*) AS n FROM jobs WHERE project_id=%s AND kind='online.evaluate'", (proj.id,)
    )["n"]
    assert queued == 2, "traces sampled before the cap are the only ones queued"
    # a job that was queued before the cap was reached is skipped, not retried and not paid for
    assert sampler.evaluate_trace({"trace_id": ids[0], "evaluator_ids": [pii["id"]]}) == 0
    assert me_spend(proj)["used_usd"] == 2 * FIXED


# ---- webhook -----------------------------------------------------------------------------


def test_threshold_webhook_fires_once_at_80_percent(proj, monkeypatch):
    seen = []

    def handler(request: httpx.Request):
        seen.append((request.headers["X-EvalPlane-Event"], json.loads(request.content)))
        return httpx.Response(200)

    monkeypatch.setattr(webhooks, "TRANSPORT", httpx.MockTransport(handler))
    r = proj.req(
        "PUT",
        "/v1/projects/me/webhook",
        json={
            "url": "http://93.184.216.34/hook",
            "secret": "whsec-12345678",
            "events": ["spend.threshold"],
        },
    )
    assert r.status_code == 200, r.text
    set_cap(proj, 10)
    add_spend(proj, 7.9)
    jobs.process_all()
    assert seen == []
    add_spend(proj, 0.1)  # exactly 80%
    add_spend(proj, 1.0)
    add_spend(proj, 5.0)  # past the cap: still only the one notification
    jobs.process_all()
    assert [e for e, _ in seen] == ["spend.threshold"]
    data = seen[0][1]["data"]
    assert data["used_usd"] == pytest.approx(8.0) and data["cap_usd"] == 10
    assert data["threshold"] == 0.8 and data["month"] == str(spend.current_month())


def test_no_threshold_event_without_a_cap(proj, monkeypatch):
    seen = []
    monkeypatch.setattr(
        webhooks, "TRANSPORT", httpx.MockTransport(lambda r: seen.append(1) or httpx.Response(200))
    )
    proj.req(
        "PUT",
        "/v1/projects/me/webhook",
        json={"url": "http://93.184.216.34/hook", "secret": "whsec-12345678"},
    )
    add_spend(proj, 1000)
    jobs.process_all()
    assert seen == []
