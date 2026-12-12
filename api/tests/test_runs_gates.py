import pytest
from app.services import jobs, target_client

from tests.conftest import make_dataset, make_evaluator

ITEMS = [
    {
        "external_id": f"q{i}",
        "input": f"{i}+{i}",
        "reference": str(2 * i),
        "metadata": {"cluster": f"c{i % 2}"},
    }
    for i in range(1, 5)
]


def obs(item, out, epoch=0, **extra):
    return {
        "item_id": item,
        "epoch": epoch,
        "observation": {"output": out, "usage": {"cost_usd": 0.01, "latency_ms": 100}, **extra},
    }


def correct(epoch=0, wrong=()):
    return [obs(f"q{i}", "WRONG" if f"q{i}" in wrong else str(2 * i), epoch) for i in range(1, 5)]


def finish(p, run_id):
    jobs.process_all()
    r = p.get(f"/v1/runs/{run_id}").json()
    return r


@pytest.fixture()
def setup(proj):
    ds, v = make_dataset(proj, ITEMS)
    em = make_evaluator(proj, "em", "l1.exact_match", {}, status="gating")
    pii = make_evaluator(proj, "pii", "l1.pii", {}, status="gating")
    return proj, ds, em, pii


def test_full_run_with_supplied_observations(setup):
    p, ds, em, pii = setup
    r = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [em["id"], pii["id"]],
            "epochs": 2,
            "observations": correct(0) + correct(1, wrong=("q4",)),
            "git_sha": "abc123",
            "label": "main",
        },
    )
    assert r.status_code == 202 and r.json()["status"] == "queued"
    run = finish(p, r.json()["id"])
    assert run["status"] == "succeeded", run
    s = run["summary"]
    assert s["pass_all_rate"] == pytest.approx(7 / 8)
    assert s["pass_hat_k"]["1"] == pytest.approx(0.875) and s["pass_hat_k"]["2"] == pytest.approx(
        0.75
    )
    assert s["cost_usd"]["system_under_test"] == pytest.approx(0.08)
    em_s = s["evaluators"]["em"]
    assert set(em_s) >= {"pass_rate", "n", "errors", "cost_usd", "layer"}
    assert em_s["n"] == 8 and em_s["pass_rate"] == pytest.approx(7 / 8) and em_s["layer"] == "L1"
    assert s["evaluators"]["pii"]["pass_rate"] == 1.0
    res = p.get(f"/v1/runs/{run['id']}/results?limit=200").json()
    assert len(res["data"]) == 16 and all(x["evaluator_name"] in ("em", "pii") for x in res["data"])
    assert len(p.get(f"/v1/runs/{run['id']}/results?evaluator=em&label=fail").json()["data"]) == 1
    # list filters
    assert [x["id"] for x in p.get("/v1/runs?label=main&status=succeeded").json()["data"]] == [
        run["id"]
    ]
    assert p.get("/v1/runs?label=other").json()["data"] == []
    # export
    jl = p.get(f"/v1/runs/{run['id']}/export?format=jsonl").text.strip().splitlines()
    assert len(jl) == 16
    otlp = p.get(f"/v1/runs/{run['id']}/export?format=otlp").json()
    rec = otlp["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    keys = {a["key"] for a in rec["attributes"]}
    assert {
        "gen_ai.evaluation.name",
        "gen_ai.evaluation.score.label",
        "gen_ai.evaluation.score.value",
    } <= keys


def test_run_requires_frozen_version_and_known_evaluators(setup):
    p, ds, em, pii = setup
    ds2, _ = make_dataset(p, ITEMS, freeze=False)
    r = p.post("/v1/runs", {"dataset_id": ds2["id"], "evaluator_ids": [em["id"]]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "dataset_version_not_frozen"
    r = p.post(
        "/v1/runs",
        {"dataset_id": ds["id"], "evaluator_ids": ["00000000-0000-0000-0000-000000000000"]},
    )
    assert r.status_code == 422
    r = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [em["id"]],
            "observations": correct(),
            "target": {"url": "https://example.com/x"},
        },
    )
    assert r.status_code == 422


def test_short_circuit_skips_later_layers(setup):
    p, ds, em, pii = setup
    outcome = make_evaluator(
        p, "state", "l4.outcome_state", {"expected": {"a": 1}}, status="report_only"
    )
    observations = [obs("q1", "contact me a@b.com", final_state={"a": 1})] + [
        obs(f"q{i}", str(2 * i), final_state={"a": 1}) for i in (2, 3, 4)
    ]
    r = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [pii["id"], outcome["id"]],
            "observations": observations,
        },
    )
    run = finish(p, r.json()["id"])
    res = {
        (x["item_external_id"], x["evaluator_name"]): x["label"]
        for x in p.get(f"/v1/runs/{run['id']}/results?limit=100").json()["data"]
    }
    assert res[("q1", "pii")] == "fail" and res[("q1", "state")] == "skip"
    assert res[("q2", "state")] != "skip"
    # without short_circuit nothing is skipped
    r = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [pii["id"], outcome["id"]],
            "observations": observations,
            "short_circuit": False,
        },
    )
    run2 = finish(p, r.json()["id"])
    assert all(
        x["label"] != "skip"
        for x in p.get(f"/v1/runs/{run2['id']}/results?limit=100").json()["data"]
    )


def test_client_driven_run(setup):
    p, ds, em, pii = setup
    r = p.post("/v1/runs", {"dataset_id": ds["id"], "evaluator_ids": [em["id"]]})
    run = r.json()
    assert run["status"] == "running" and run["config"]["client_driven"] is True
    assert p.post(f"/v1/runs/{run['id']}/complete").status_code == 422  # nothing pushed yet
    assert (
        p.post(f"/v1/runs/{run['id']}/observations", {"observations": correct()[:2]}).json()[
            "accepted"
        ]
        == 2
    )
    assert (
        p.post(
            f"/v1/runs/{run['id']}/observations", {"observations": [obs("nope", "x")]}
        ).status_code
        == 422
    )
    assert (
        p.post(f"/v1/runs/{run['id']}/observations", {"observations": correct()[2:]}).status_code
        == 200
    )
    assert p.post(f"/v1/runs/{run['id']}/complete").status_code == 202
    done = finish(p, run["id"])
    assert done["status"] == "succeeded" and done["summary"]["evaluators"]["em"]["pass_rate"] == 1.0
    assert (
        p.post(f"/v1/runs/{run['id']}/observations", {"observations": correct()[:1]}).status_code
        == 409
    )


def test_cancel_run(setup):
    p, ds, em, _ = setup
    run = p.post(
        "/v1/runs", {"dataset_id": ds["id"], "evaluator_ids": [em["id"]], "observations": correct()}
    ).json()
    assert p.post(f"/v1/runs/{run['id']}/cancel").json()["status"] == "cancelled"
    jobs.process_all()
    assert p.get(f"/v1/runs/{run['id']}").json()["status"] == "cancelled"
    assert p.post(f"/v1/runs/{run['id']}/cancel").status_code == 409


def test_target_endpoint_run_uses_callback_convention(setup, monkeypatch):
    p, ds, em, _ = setup
    assert (
        p.req(
            "PUT", "/v1/secrets/sut-auth", json={"headers": {"Authorization": "Bearer sut-secret"}}
        ).status_code
        == 200
    )
    assert "sut-secret" not in p.get("/v1/secrets").text
    calls = []

    def fake(url, headers, payload, timeout_s=30.0, **kw):
        calls.append((url, headers, payload, timeout_s))
        return {
            "output": str(2 * int(payload["case"]["input"].split("+")[0])),
            "usage": {"latency_ms": 5},
        }

    monkeypatch.setattr(target_client, "call_target", fake)
    r = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [em["id"]],
            "epochs": 2,
            "concurrency": 2,
            "target": {
                "url": "http://93.184.216.34/eval",
                "headers_secret_ref": "sut-auth",
                "timeout_s": 7,
            },
        },
    )
    assert r.status_code == 202, r.text
    run = finish(p, r.json()["id"])
    assert run["status"] == "succeeded" and run["summary"]["evaluators"]["em"]["pass_rate"] == 1.0
    assert len(calls) == 8
    url, headers, payload, timeout = calls[0]
    assert (
        headers["Authorization"] == "Bearer sut-secret"
        and headers["X-EvalPlane-Run-Id"] == run["id"]
        and timeout == 7
    )
    assert (
        set(payload) == {"run_id", "item_id", "epoch", "case", "mode"}
        and payload["mode"] == "single"
    )
    assert payload["case"]["id"].startswith("q")
    # unknown secret ref is rejected up front
    r = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [em["id"]],
            "target": {"url": "http://93.184.216.34/e", "headers_secret_ref": "nope"},
        },
    )
    assert r.status_code == 422


def test_target_failure_becomes_error_results(setup, monkeypatch):
    p, ds, em, _ = setup

    def boom(*a, **k):
        raise target_client.TargetError("target returned HTTP 500")

    monkeypatch.setattr(target_client, "call_target", boom)
    r = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [em["id"]],
            "target": {"url": "http://93.184.216.34/e"},
        },
    )
    run = finish(p, r.json()["id"])
    assert run["summary"]["target_errors"] == 4
    assert {x["label"] for x in p.get(f"/v1/runs/{run['id']}/results").json()["data"]} == {"error"}


def test_gate_evaluate_and_list(setup):
    p, ds, em, pii = setup
    base = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [em["id"], pii["id"]],
            "observations": correct(),
            "label": "main",
        },
    ).json()
    cand = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [em["id"], pii["id"]],
            "observations": correct(wrong=("q1", "q2", "q3")),
        },
    ).json()
    jobs.process_all()
    policy = {
        "checks": [
            {"evaluator": "pii", "kind": "absolute", "max_failures": 0},
            {"evaluator": "em", "kind": "floor", "min": 0.9},
        ]
    }
    good = p.post("/v1/gates/evaluate", {"candidate_run_id": base["id"], "policy": policy})
    assert good.status_code == 200 and good.json()["decision"]["passed"] is True
    bad = p.post(
        "/v1/gates/evaluate",
        {
            "candidate_run_id": cand["id"],
            "baseline_run_id": base["id"],
            "policy": {
                "checks": policy["checks"]
                + [{"evaluator": "em", "kind": "non_regression", "tolerance": 0.03}]
            },
        },
    ).json()
    assert bad["decision"]["passed"] is False
    by_kind = {(c["evaluator"], c["kind"]): c for c in bad["decision"]["checks"]}
    assert (
        by_kind[("em", "floor")]["passed"] is False
        and by_kind[("pii", "absolute")]["passed"] is True
    )
    assert "pass_all_rate" in bad["decision"]
    assert p.get(f"/v1/gates/{bad['id']}").json()["decision"] == bad["decision"]
    listed = p.get("/v1/gates").json()["data"]
    assert [g["id"] for g in listed] == [bad["id"], good.json()["id"]]
    assert (
        p.post(
            "/v1/gates/evaluate",
            {
                "candidate_run_id": cand["id"],
                "policy": {"checks": [{"evaluator": "em", "kind": "bogus"}]},
            },
        ).json()["decision"]["passed"]
        is False
    )
    # incomplete runs cannot be gated
    pending = p.post("/v1/runs", {"dataset_id": ds["id"], "evaluator_ids": [em["id"]]}).json()
    assert (
        p.post(
            "/v1/gates/evaluate", {"candidate_run_id": pending["id"], "policy": policy}
        ).status_code
        == 409
    )


def test_webhook_signature_and_delivery(setup, monkeypatch):
    import hashlib
    import hmac

    import httpx
    from app.services import webhooks

    p, ds, em, _ = setup
    seen = {}

    def handler(request: httpx.Request):
        seen["body"], seen["sig"], seen["event"] = (
            request.content,
            request.headers["X-EvalPlane-Signature"],
            request.headers["X-EvalPlane-Event"],
        )
        return httpx.Response(200)

    monkeypatch.setattr(webhooks, "TRANSPORT", httpx.MockTransport(handler))
    r = p.req(
        "PUT",
        "/v1/projects/me/webhook",
        json={
            "url": "http://93.184.216.34/hook",
            "secret": "whsec-12345678",
            "events": ["run.completed"],
        },
    )
    assert r.status_code == 200
    assert "whsec" not in p.get("/v1/projects/me").text
    p.post(
        "/v1/runs", {"dataset_id": ds["id"], "evaluator_ids": [em["id"]], "observations": correct()}
    )
    jobs.process_all()
    assert seen["event"] == "run.completed"
    assert seen["sig"] == hmac.new(b"whsec-12345678", seen["body"], hashlib.sha256).hexdigest()
    # SSRF guard on the webhook URL
    r = p.req(
        "PUT",
        "/v1/projects/me/webhook",
        json={"url": "http://169.254.169.254/x", "secret": "whsec-12345678"},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "ssrf_blocked"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:9/eval",
        "http://169.254.169.254/latest",
        "file:///etc/passwd",
        "http://localhost/x",
    ],
)
def test_api_rejects_ssrf_targets(setup, url):
    p, ds, em, _ = setup
    r = p.post(
        "/v1/runs", {"dataset_id": ds["id"], "evaluator_ids": [em["id"]], "target": {"url": url}}
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "ssrf_blocked"
    assert p.post("/v1/watch-items", {"name": "w", "url": url}).status_code == 422


def test_summary_per_evaluator_pass_k_from_epochs(setup):
    from math import comb

    p, ds, em, pii = setup
    # em passes in c of 4 epochs per item: q1=4, q2=3, q3=2, q4=0
    wrong_in = {0: ("q4", "q3", "q2"), 1: ("q4", "q3"), 2: ("q4",), 3: ("q4",)}
    # q2 wrong in epoch 0 (c=3); q3 wrong in epochs 0,1 (c=2); q4 wrong in all (c=0)
    observations = [o for e in range(4) for o in correct(e, wrong=wrong_in[e])]
    r = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [em["id"], pii["id"]],
            "epochs": 4,
            "observations": observations,
        },
    )
    assert r.status_code == 202, r.text
    run = finish(p, r.json()["id"])
    assert run["status"] == "succeeded", run
    s = run["summary"]
    counts = [4, 3, 2, 0]
    for k in range(1, 5):
        want_hat = sum(comb(c, k) / comb(4, k) for c in counts) / 4
        want_at = sum(1 - comb(4 - c, k) / comb(4, k) if 4 - c >= k else 1.0 for c in counts) / 4
        assert s["evaluators"]["em"]["pass_hat_k"][str(k)] == pytest.approx(want_hat)
        assert s["evaluators"]["em"]["pass_at_k"][str(k)] == pytest.approx(want_at)
        # pii never fails: all-pass items give 1.0 at every k
        assert s["evaluators"]["pii"]["pass_hat_k"][str(k)] == pytest.approx(1.0)
        assert s["evaluators"]["pii"]["pass_at_k"][str(k)] == pytest.approx(1.0)
    assert s["evaluators"]["em"]["pass_hat_k"]["1"] == pytest.approx(0.5625)
    assert s["evaluators"]["em"]["pass_hat_k"]["4"] == pytest.approx(0.25)
    # the combined (all gating evaluators) fields are still present
    assert set(s["pass_hat_k"]) == {"1", "2", "3", "4"}
    assert set(s["pass_at_k"]) == {"1", "2", "3", "4"}


def _result_keys(run_id):
    from app import db

    return [
        (r["item_id"], r["epoch"], r["evaluator_id"])
        for r in db.fetchall(
            "SELECT item_id, epoch, evaluator_id FROM eval_results WHERE run_id=%s", (run_id,)
        )
    ]


def test_reclaimed_run_job_does_not_duplicate_results(setup, monkeypatch):
    """A second replica re-running the same run (lock reclaim) stores one result per
    (item, epoch, evaluator), spends no new evaluator calls, and leaves the summary unchanged."""
    from app.services import engine_adapter as ea
    from app.services import runner

    p, ds, em, pii = setup
    r = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [em["id"], pii["id"]],
            "epochs": 2,
            "observations": correct(0) + correct(1, wrong=("q4",)),
        },
    ).json()
    first = finish(p, r["id"])
    assert first["status"] == "succeeded"
    assert len(_result_keys(r["id"])) == 16

    # simulate the reclaimed job: the handler runs again for the same (finished) run, and a
    # mid-flight duplicate: the run is back in 'running' with all results already stored
    from app import db

    db.execute("UPDATE runs SET status='queued' WHERE id=%s", (r["id"],))
    calls = []
    real = ea.run_cascade
    monkeypatch.setattr(ea, "run_cascade", lambda *a, **k: calls.append(1) or real(*a, **k))
    runner.execute_run(r["id"])
    db.execute("UPDATE runs SET status='queued' WHERE id=%s", (r["id"],))
    runner.execute_run(r["id"])

    keys = _result_keys(r["id"])
    assert len(keys) == 16 and len(set(keys)) == 16
    assert calls == [], "already-scored cells must not be re-evaluated"
    again = p.get(f"/v1/runs/{r['id']}").json()
    assert again["status"] == "succeeded"
    for k in ("n_results", "pass_all_rate", "pass_hat_k", "n_items", "epochs"):
        assert again["summary"][k] == first["summary"][k], k
    assert again["summary"]["evaluators"]["em"]["n"] == 8
    assert again["summary"]["cost_usd"] == first["summary"]["cost_usd"]
    assert len(p.get(f"/v1/runs/{r['id']}/results?limit=200").json()["data"]) == 16


def test_partially_scored_run_only_evaluates_missing_cells(setup, monkeypatch):
    from app import db
    from app.services import engine_adapter as ea
    from app.services import runner

    p, ds, em, pii = setup
    r = p.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [em["id"], pii["id"]],
            "observations": correct(0),
        },
    ).json()
    first = finish(p, r["id"])
    # lose the results of one item (as if the first worker died before committing that chunk)
    db.execute(
        "DELETE FROM eval_results WHERE run_id=%s AND item_id=(SELECT id FROM dataset_items "
        "WHERE external_id='q1' AND dataset_version_id=(SELECT dataset_version_id FROM runs WHERE id=%s))",
        (r["id"], r["id"]),
    )
    db.execute("UPDATE runs SET status='queued' WHERE id=%s", (r["id"],))
    calls = []
    real = ea.run_cascade
    monkeypatch.setattr(ea, "run_cascade", lambda *a, **k: calls.append(1) or real(*a, **k))
    runner.execute_run(r["id"])
    assert len(calls) == 1
    assert len(set(_result_keys(r["id"]))) == len(_result_keys(r["id"])) == 8
    again = p.get(f"/v1/runs/{r['id']}").json()
    assert again["summary"]["n_results"] == first["summary"]["n_results"] == 8
    assert again["summary"]["pass_all_rate"] == first["summary"]["pass_all_rate"]


def test_unique_index_rejects_duplicate_run_results(setup):
    import psycopg
    from app import db

    p, ds, em, pii = setup
    r = p.post(
        "/v1/runs",
        {"dataset_id": ds["id"], "evaluator_ids": [em["id"]], "observations": correct(0)},
    ).json()
    finish(p, r["id"])
    with pytest.raises(psycopg.errors.UniqueViolation), db.tx() as conn:
        conn.execute(
            "INSERT INTO eval_results (project_id, run_id, item_id, epoch, evaluator_id, label) "
            "SELECT project_id, run_id, item_id, epoch, evaluator_id, label FROM eval_results "
            "WHERE run_id=%s LIMIT 1",
            (r["id"],),
        )
    # trace/online results (run_id NULL) are not constrained by the run-result key
    with db.tx() as conn:
        row = conn.execute(
            "SELECT * FROM eval_results WHERE run_id=%s LIMIT 1", (r["id"],)
        ).fetchone()
        for _ in range(2):
            conn.execute(
                "INSERT INTO eval_results (project_id, evaluator_id, label) VALUES (%s,%s,'pass')",
                (row["project_id"], row["evaluator_id"]),
            )
