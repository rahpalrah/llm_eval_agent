import json

import httpx
import pytest
from evalplane_sdk import (
    AsyncEvalPlane,
    EvalPlane,
    EvalPlaneError,
    GateFailed,
    assert_gate,
    gate_markdown,
    otlp_settings,
    parse_retry_after,
    run_and_gate,
)


def make(handler, **kw):
    return EvalPlane(
        api_key="ep_live_x",
        base_url="http://api.test",
        transport=httpx.MockTransport(handler),
        sleep=lambda s: kw.get("sleeps", []).append(s),
        **{k: v for k, v in kw.items() if k != "sleeps"},
    )


def err(status, code="x", message="m", headers=None):
    return httpx.Response(
        status, json={"error": {"code": code, "message": message}}, headers=headers
    )


def test_auth_query_and_json():
    seen = {}

    def h(req):
        seen["req"] = req
        return httpx.Response(200, json={"id": "p"})

    assert make(h)._get("/v1/projects/me", {"a": 1, "b": None}) == {"id": "p"}
    r = seen["req"]
    assert r.headers["authorization"] == "Bearer ep_live_x"
    assert str(r.url) == "http://api.test/v1/projects/me?a=1"
    assert "idempotency-key" not in r.headers


def test_post_idempotency_key_stable_across_retries():
    keys = []

    def h(req):
        keys.append(req.headers["idempotency-key"])
        return err(503) if len(keys) == 1 else httpx.Response(201, json={"id": "d"})

    assert make(h).create_dataset("n")["id"] == "d"
    assert len(keys) == 2 and keys[0] == keys[1]


def test_retry_after_honored_and_exhaustion():
    sleeps = []
    calls = []

    def h(req):
        calls.append(1)
        return err(429, "rate_limited", headers={"Retry-After": "2"})

    c = make(h, sleeps=sleeps, max_retries=2)
    with pytest.raises(EvalPlaneError) as ei:
        c.me()
    assert ei.value.code == "rate_limited" and ei.value.status == 429
    assert sleeps == [2.0, 2.0] and len(calls) == 3


def test_4xx_not_retried_and_envelope():
    calls = []

    def h(req):
        calls.append(1)
        return httpx.Response(
            404,
            json={"error": {"code": "not_found", "message": "no", "details": {"k": 1}}},
            headers={"X-Request-ID": "rid"},
        )

    with pytest.raises(EvalPlaneError) as ei:
        make(h).get_run("r")
    assert len(calls) == 1 and ei.value.details == {"k": 1} and ei.value.request_id == "rid"


def test_transport_error_retried():
    n = []

    def h(req):
        n.append(1)
        if len(n) == 1:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json={"ok": True})

    assert make(h).me() == {"ok": True}


def test_pagination_iterator():
    def h(req):
        if req.url.params.get("cursor") == "c2":
            return httpx.Response(200, json={"data": [3], "next_cursor": None})
        return httpx.Response(200, json={"data": [1, 2], "next_cursor": "c2"})

    assert list(make(h).list_runs()) == [1, 2, 3]


def test_reject_requires_reason():
    with pytest.raises(ValueError):
        make(lambda r: err(500)).reject_recommendation("r", "")


def test_parse_retry_after():
    assert parse_retry_after("3") == 3.0
    assert parse_retry_after(None) is None
    assert parse_retry_after("Thu, 01 Jan 2026 00:00:10 GMT", now=1767225600.0) == 10.0


async def test_async_client_retry_and_pagination():
    state = {"n": 0}

    async def h(req):
        state["n"] += 1
        if state["n"] == 1:
            return err(500)
        if req.url.params.get("cursor") == "c2":
            return httpx.Response(200, json={"data": ["c"], "next_cursor": None})
        return httpx.Response(200, json={"data": ["a", "b"], "next_cursor": "c2"})

    sleeps = []

    async def sl(s):
        sleeps.append(s)

    async with AsyncEvalPlane(
        api_key="k", base_url="http://api.test", transport=httpx.MockTransport(h), sleep=sl
    ) as c:
        got = [x async for x in c.list_traces()]
    assert got == ["a", "b", "c"] and len(sleeps) == 1


DECISION_OK = {
    "passed": True,
    "pass_all_rate": 0.9,
    "checks": [{"evaluator": "no_pii", "kind": "absolute", "passed": True, "observed": 0}],
}
DECISION_BAD = {
    "passed": False,
    "checks": [
        {
            "evaluator": "faith",
            "kind": "non_regression",
            "passed": False,
            "observed": -0.08,
            "ci95": [-0.12, -0.04],
            "reason": "CI below -0.03",
        }
    ],
}


def test_markdown_and_assert_gate():
    md = gate_markdown(DECISION_BAD, {"id": "r1", "status": "succeeded"})
    assert "FAILED" in md and "| faith | non_regression | -0.080 | [-0.120, -0.040] |" in md
    assert assert_gate(DECISION_OK) is DECISION_OK
    with pytest.raises(GateFailed) as ei:
        assert_gate(DECISION_BAD)
    assert "faith" in str(ei.value) and ei.value.decision is DECISION_BAD


def test_run_and_gate_client_driven():
    log = []

    def h(req):
        path = req.url.path
        body = json.loads(req.content) if req.content else None
        log.append((req.method, path, body))
        if path == "/v1/runs" and req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "base-run"}], "next_cursor": None})
        if path == "/v1/runs":
            return httpx.Response(202, json={"id": "run-1", "status": "queued"})
        if path == "/v1/datasets/ds1/items":
            return httpx.Response(
                200, json={"data": [{"id": "i1"}, {"id": "i2"}], "next_cursor": None}
            )
        if path.endswith("/observations") or path.endswith("/complete"):
            return httpx.Response(200, json={})
        if path == "/v1/runs/run-1":
            return httpx.Response(200, json={"id": "run-1", "status": "succeeded"})
        if path == "/v1/gates/evaluate":
            # the real API wraps the decision in the stored gate record
            return httpx.Response(200, json={"id": "g1", "decision": DECISION_OK})
        return err(404)

    c = make(h)
    decision, run = run_and_gate(
        "ds1",
        lambda item: {"output": item["id"]},
        {"checks": []},
        client=c,
        evaluator_ids=["e1"],
        epochs=2,
        baseline="main",
        poll_interval=0,
    )
    assert decision["passed"] and run["id"] == "run-1"
    pushed = [b for m, p, b in log if p.endswith("/observations")][0]["observations"]
    assert len(pushed) == 4 and pushed[0]["observation"] == {"output": "i1"}
    gate_body = [b for m, p, b in log if p == "/v1/gates/evaluate"][0]
    assert gate_body["baseline_run_id"] == "base-run"
    create = [b for m, p, b in log if p == "/v1/runs" and m == "POST"][0]
    assert create["baseline_run_id"] == "base-run" and create["epochs"] == 2


def test_run_and_gate_failed_run_raises():
    def h(req):
        if req.url.path == "/v1/runs":
            return httpx.Response(202, json={"id": "r", "status": "queued"})
        return httpx.Response(200, json={"id": "r", "status": "failed"})

    with pytest.raises(RuntimeError):
        run_and_gate(
            "ds",
            None,
            {"checks": []},
            client=make(h),
            evaluator_ids=["e"],
            observations=[],
            poll_interval=0,
        )


def test_otlp_settings():
    s = otlp_settings("https://x.io/", "k")
    assert s["endpoint"] == "https://x.io/v1/otlp/v1/traces"
    assert s["headers"] == {"Authorization": "Bearer k"}


DS_ID = "11111111-1111-1111-1111-111111111111"
E1_ID = "22222222-2222-2222-2222-222222222221"
E2_ID = "22222222-2222-2222-2222-222222222222"


def test_ci_main_exit_codes(tmp_path, monkeypatch):
    from evalplane_sdk import ci

    pol = tmp_path / "p.json"
    pol.write_text('{"checks": []}')
    obs = tmp_path / "o.jsonl"
    obs.write_text('{"item_id": "i1", "observation": {"output": "x"}}\n')
    summary = tmp_path / "s.md"
    decision = {"passed": False, "checks": DECISION_BAD["checks"]}

    def h(req):
        p = req.url.path
        if p == "/v1/runs" and req.method == "POST":
            return httpx.Response(202, json={"id": "r1", "status": "queued"})
        if p == "/v1/runs/r1":
            return httpx.Response(200, json={"id": "r1", "status": "succeeded"})
        if p == "/v1/gates/evaluate":
            return httpx.Response(200, json=decision)
        return err(404)

    real = ci.EvalPlane
    monkeypatch.setattr(
        ci,
        "EvalPlane",
        lambda **kw: real(transport=httpx.MockTransport(h), sleep=lambda s: None, **kw),
    )
    argv = [
        "--api-url",
        "http://api.test",
        "--api-key",
        "k",
        "--dataset",
        DS_ID,
        "--evaluators",
        f"{E1_ID},{E2_ID}",
        "--policy-file",
        str(pol),
        "--observations-file",
        str(obs),
        "--baseline",
        "",
        "--summary-file",
        str(summary),
    ]
    assert ci.main(argv) == 1
    assert "FAILED" in summary.read_text()
    decision["passed"] = True
    assert ci.main(argv) == 0
    assert ci.main(argv[:2]) == 2


def test_ci_main_resolves_dataset_and_evaluator_names(tmp_path, monkeypatch):
    from evalplane_sdk import ci

    pol = tmp_path / "p.json"
    pol.write_text('{"checks": []}')
    obs = tmp_path / "o.jsonl"
    obs.write_text('{"item_id": "i1", "observation": {"output": "x"}}' + chr(10))
    created = []

    def h(req):
        p = req.url.path
        if p == "/v1/datasets":
            data = [{"id": "other", "name": "x"}, {"id": DS_ID, "name": "golden-t2"}]
            return httpx.Response(200, json={"data": data, "next_cursor": None})
        if p == "/v1/evaluators":
            data = [
                {"id": E1_ID, "name": "no_pii", "status": "shadow"},
                {"id": E2_ID, "name": "faithfulness", "status": "gating"},
                {"id": "retired-id", "name": "old", "status": "retired"},
            ]
            return httpx.Response(200, json={"data": data, "next_cursor": None})
        if p == "/v1/runs" and req.method == "GET":
            return httpx.Response(200, json={"data": [], "next_cursor": None})
        if p == "/v1/runs":
            created.append(json.loads(req.content))
            return httpx.Response(202, json={"id": "r1", "status": "queued"})
        if p == "/v1/runs/r1":
            return httpx.Response(200, json={"id": "r1", "status": "succeeded"})
        if p == "/v1/gates/evaluate":
            return httpx.Response(200, json={"passed": True, "checks": []})
        return err(404)

    real = ci.EvalPlane
    monkeypatch.setattr(
        ci,
        "EvalPlane",
        lambda **kw: real(transport=httpx.MockTransport(h), sleep=lambda s: None, **kw),
    )
    argv = [
        "--api-url", "http://api.test", "--api-key", "k",
        "--dataset", "golden-t2",
        "--evaluators", "no_pii,faithfulness",
        "--policy-file", str(pol),
        "--observations-file", str(obs),
        "--baseline", "nightly-t2",
        "--summary-file", "",
    ]  # fmt: skip
    assert ci.main(argv) == 0
    assert created[0]["dataset_id"] == DS_ID
    assert created[0]["evaluator_ids"] == [E1_ID, E2_ID]
    # unknown names are an infrastructure error (exit 2), not a silent pass-through
    assert ci.main([*argv[:-6], "--evaluators", "nope", *argv[-6:]]) == 2
    assert ci.main([*argv[:4], "--dataset", "missing", *argv[6:]]) == 2


def test_unwrap_decision_handles_record_and_bare():
    from evalplane_sdk.gate import unwrap_decision

    rec = {"id": "g1", "candidate_run_id": "r", "decision": DECISION_OK}
    assert unwrap_decision(rec)["passed"] is True
    assert unwrap_decision(rec)["checks"] == DECISION_OK["checks"]
    assert unwrap_decision(rec)["gate_id"] == "g1"
    assert unwrap_decision(DECISION_BAD) is DECISION_BAD
