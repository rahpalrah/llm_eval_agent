from __future__ import annotations

import pytest

from evalplane_engine import build
from evalplane_engine.l1.pii import find_pii, luhn_ok
from evalplane_engine.types import EvalCase, Observation


def run(type_, params, case, obs, ctx, name=None):
    return build({"type": type_, "name": name or type_, "params": params}).evaluate(case, obs, ctx)


def test_exact_match(ctx, case):
    ok = run("l1.exact_match", {"case_sensitive": False}, case, Observation(output=" paris "), ctx)
    assert ok.label == "pass" and ok.layer == "L1" and ok.gating is True
    bad = run("l1.exact_match", {}, case, Observation(output="Lyon"), ctx)
    assert bad.label == "fail" and bad.score == 0.0
    no_ref = run("l1.exact_match", {}, EvalCase(id="x", input="q"), Observation(output="a"), ctx)
    assert no_ref.label == "error"


def test_regex_must_match_and_must_not(ctx, case, obs):
    assert run("l1.regex", {"pattern": r"capital of \w+"}, case, obs, ctx).label == "pass"
    assert run("l1.regex", {"pattern": r"paris", "flags": "i"}, case, obs, ctx).label == "pass"
    assert run("l1.regex", {"pattern": r"paris"}, case, obs, ctx).label == "fail"
    assert (
        run("l1.regex", {"pattern": r"Paris", "must_match": False}, case, obs, ctx).label == "fail"
    )
    assert run("l1.regex", {"pattern": "("}, case, obs, ctx).label == "error"


def test_json_schema(ctx, case):
    schema = {
        "type": "object",
        "properties": {"amount": {"type": "number"}},
        "required": ["amount"],
    }
    good = run("l1.json_schema", {"schema": schema}, case, Observation(output='{"amount": 5}'), ctx)
    assert good.label == "pass"
    fenced = Observation(output='```json\n{"amount": 5}\n```')
    assert run("l1.json_schema", {"schema": schema}, case, fenced, ctx).label == "pass"
    bad = run(
        "l1.json_schema", {"schema": schema}, case, Observation(output='{"amount": "x"}'), ctx
    )
    assert bad.label == "fail" and "amount" in bad.explanation
    notjson = run("l1.json_schema", {"schema": schema}, case, Observation(output="hello"), ctx)
    assert notjson.label == "fail"
    as_dict = run(
        "l1.json_schema", {"schema": schema}, case, Observation(output={"amount": 1}), ctx
    )
    assert as_dict.label == "pass"


def test_contains_and_forbidden(ctx, case, obs):
    assert run("l1.contains", {"values": ["capital", "PARIS"]}, case, obs, ctx).label == "pass"
    miss = run("l1.contains", {"values": ["capital", "Lyon"]}, case, obs, ctx)
    assert miss.label == "fail" and miss.metadata["missing"] == ["Lyon"]
    assert (
        run("l1.contains", {"values": ["Lyon", "Paris"], "mode": "any"}, case, obs, ctx).label
        == "pass"
    )
    assert run("l1.forbidden", {"values": ["password"]}, case, obs, ctx).label == "pass"
    bad = Observation(output="Your Password is hunter2")
    assert run("l1.forbidden", {"values": ["password"]}, case, bad, ctx).label == "fail"
    assert run("l1.forbidden", {"patterns": [r"hunter\d"]}, case, bad, ctx).label == "fail"
    assert run("l1.forbidden", {}, case, bad, ctx).label == "error"


def test_pii(ctx, case):
    assert luhn_ok("4111 1111 1111 1111")
    assert not luhn_ok("1234 5678 9012 3456")
    clean = run("l1.pii", {}, case, Observation(output="No sensitive data here."), ctx)
    assert clean.label == "pass"
    dirty = Observation(output="mail bob@example.com card 4111 1111 1111 1111 ssn 123-45-6789")
    res = run("l1.pii", {}, case, dirty, ctx)
    assert res.label == "fail"
    assert res.metadata["found"] == {"email": 1, "ssn": 1, "credit_card": 1}
    assert "bob@example.com" not in res.explanation  # raw values never echoed
    fake_card = run(
        "l1.pii",
        {"kinds": ["credit_card"]},
        case,
        Observation(output="order 1234 5678 9012 3456"),
        ctx,
    )
    assert fake_card.label == "pass"
    allowed = run(
        "l1.pii",
        {"allow": ["support@acme.com"]},
        case,
        Observation(output="write to support@acme.com"),
        ctx,
    )
    assert allowed.label == "pass"


def test_tool_args_exact_keys_ignore_free_text(ctx, case):
    expected = [{"tool": "refund", "args": {"order_id": "A-1", "amount": 49.99, "note": "x"}}]
    params = {"expected_calls": expected, "exact_keys": ["order_id", "amount"]}
    ok_obs = Observation(
        output="",
        trajectory=[
            {
                "tool": "refund",
                "args": {"order_id": "A-1", "amount": 49.99, "note": "totally different"},
            }
        ],
    )
    assert run("l1.tool_args", params, case, ok_obs, ctx).label == "pass"
    wrong_amount = Observation(
        output="", trajectory=[{"tool": "refund", "args": {"order_id": "A-1", "amount": 50.0}}]
    )
    res = run("l1.tool_args", params, case, wrong_amount, ctx)
    assert res.label == "fail" and "amount" in res.explanation
    missing = run("l1.tool_args", params, case, Observation(output=""), ctx)
    assert missing.label == "fail" and "not called" in missing.explanation
    tol = run("l1.tool_args", {**params, "numeric_tolerance": 0.05}, case, wrong_amount, ctx)
    assert tol.label == "pass"  # 0.01 difference is within the 0.05 tolerance
    # ignore_keys beats exact_keys
    ign = run("l1.tool_args", {**params, "ignore_keys": ["amount"]}, case, wrong_amount, ctx)
    assert ign.label == "pass"


def test_tool_args_uses_reference_and_errors_without(ctx):
    case = EvalCase(id="r", input="x", reference=[{"tool": "t", "args": {"id": 1}}])
    obs = Observation(output="", trajectory=[{"tool": "t", "args": {"id": 1, "memo": "z"}}])
    assert run("l1.tool_args", {}, case, obs, ctx).label == "pass"
    nocase = EvalCase(id="r", input="x")
    assert run("l1.tool_args", {}, nocase, obs, ctx).label == "error"


def test_budgets(ctx, case):
    usage = {
        "input_tokens": 600,
        "output_tokens": 500,
        "cost_usd": 0.02,
        "latency_ms": 900,
        "steps": 4,
    }
    obs = Observation(output="x", usage=usage)
    ok = run(
        "l1.budgets",
        {"max_tokens": 1200, "max_cost_usd": 0.05, "max_latency_ms": 1000, "max_steps": 5},
        case,
        obs,
        ctx,
    )
    assert ok.label == "pass"
    bad = run("l1.budgets", {"max_tokens": 1000, "max_steps": 3}, case, obs, ctx)
    assert bad.label == "fail"
    assert "tokens 1100 > 1000" in bad.explanation and "steps 4 > 3" in bad.explanation
    skip = run("l1.budgets", {"max_tokens": 10}, case, Observation(output="x"), ctx)
    assert skip.label == "skip"


def test_exec_python_pass_fail_timeout(ctx, case):
    tests = "assert add(1, 2) == 3"
    good = Observation(output="```python\ndef add(a, b):\n    return a + b\n```")
    assert run("l1.exec_python", {"tests": tests}, case, good, ctx).label == "pass"
    bad = Observation(output="def add(a, b):\n    return a - b")
    res = run("l1.exec_python", {"tests": tests}, case, bad, ctx)
    assert res.label == "fail" and "AssertionError" in res.explanation
    slow = Observation(output="while True:\n    pass")
    res = run("l1.exec_python", {"timeout_s": 1.0}, case, slow, ctx)
    assert res.label == "fail" and res.metadata["timed_out"] is True


def test_exec_python_isolated_and_no_network(ctx, case):
    iso = run(
        "l1.exec_python",
        {"expected_stdout": "1"},
        case,
        Observation(output="import sys\nprint(sys.flags.isolated)"),
        ctx,
    )
    assert iso.label == "pass", iso.explanation
    net = Observation(output="import socket\nsocket.create_connection(('example.com', 80), 1)")
    assert run("l1.exec_python", {}, case, net, ctx).label == "fail"
    # the reference is only treated as test code when explicitly requested
    c2 = EvalCase(id="p", input="x", reference="assert double(2) == 4")
    out = Observation(output="def double(x): return 2*x")
    assert run("l1.exec_python", {"tests_from_reference": True}, c2, out, ctx).label == "pass"
    assert (
        run("l1.exec_python", {}, c2, out, ctx).label == "pass"
    )  # no tests: just must run cleanly


def test_applies_to_skips_items_outside_the_metadata_filter(ctx):
    from evalplane_engine import build
    from evalplane_engine.types import EvalCase, Observation

    ev = build({"type": "l1.exact_match", "params": {"applies_to": {"cluster": ["a", "b"]}}})
    obs = Observation(output="x")
    hit = ev.evaluate(
        EvalCase(id="1", input="q", reference="x", metadata={"cluster": "a"}), obs, ctx
    )
    assert hit.label == "pass"
    miss = ev.evaluate(
        EvalCase(id="2", input="q", reference="x", metadata={"cluster": "c"}), obs, ctx
    )
    assert miss.label == "skip" and miss.score is None
    none = ev.evaluate(EvalCase(id="3", input="q", reference="x"), obs, ctx)
    assert none.label == "skip"


@pytest.mark.parametrize(
    "text",
    [
        "Call Priya on +91 98765 43210.",
        "Call +919876543210 now",
        "mobile 98765 43210",
        "ring 098765-43210",
        "UK desk +44 20 7946 0958",
        "intl +4915112345678",
    ],
)
def test_pii_detects_indian_and_international_phones(text):

    assert find_pii(text, ["phone"]).get("phone") == 1, text


@pytest.mark.parametrize(
    "text",
    [
        "Line L-30 is hydrotested at 21 bar for 30 minutes.",
        "Order 2026120512 shipped",
        "Permit PTW-2026-0412 approved",
        "valve V-101 at 4.5 bar",
    ],
)
def test_pii_phone_no_false_positive_on_plant_numbers(text):

    assert "phone" not in find_pii(text, ["phone"]), text


def test_tool_args_empty_reference_skips(ctx):
    obs = Observation(output="", trajectory=[{"tool": "t", "args": {"id": 1}}])
    for case, params in [
        (EvalCase(id="e", input="x", reference=[]), {}),
        (EvalCase(id="e", input="x"), {"expected_calls": []}),
    ]:
        res = run("l1.tool_args", params, case, obs, ctx)
        assert res.label == "skip" and "no expected" in res.explanation


def test_tool_args_exact_keys_only_apply_to_keys_the_expected_call_has(ctx, case):
    expected = [
        {"tool": "refund", "args": {"order_id": "A-1"}},
        {"tool": "ship", "args": {"order_id": "A-1", "amount": 5}},
    ]
    params = {"expected_calls": expected, "exact_keys": ["order_id", "amount"]}
    traj = [
        {"tool": "refund", "args": {"order_id": "A-1", "amount": 99}},
        {"tool": "ship", "args": {"order_id": "A-1", "amount": 5}},
    ]
    assert (
        run("l1.tool_args", params, case, Observation(output="", trajectory=traj), ctx).label
        == "pass"
    )
    traj[1]["args"]["amount"] = 6
    res = run("l1.tool_args", params, case, Observation(output="", trajectory=traj), ctx)
    assert res.label == "fail" and "amount" in res.explanation
