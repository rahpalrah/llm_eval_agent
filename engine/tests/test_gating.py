from __future__ import annotations

import pytest

from evalplane_engine.gating import GateDecision, evaluate_gate


def run_summary(**evaluators):
    return {"evaluators": evaluators}


def scores(values, prefix="i"):
    return {f"{prefix}{n}": v for n, v in enumerate(values)}


def by_name(decision, name, kind=None):
    return next(
        c
        for c in decision["checks"]
        if c["evaluator"] == name and (kind is None or c["kind"] == kind)
    )


def test_absolute_check():
    policy = {"checks": [{"evaluator": "no_pii", "kind": "absolute", "max_failures": 0}]}
    ok = evaluate_gate(policy, run_summary(no_pii={"labels": {"a": "pass", "b": "pass"}}))
    assert ok["passed"] is True and ok.passed is True and isinstance(ok, GateDecision)
    bad = evaluate_gate(policy, run_summary(no_pii={"labels": {"a": "pass", "b": "fail"}}))
    assert bad["passed"] is False and by_name(bad, "no_pii")["observed"] == 1
    allowed = evaluate_gate(
        {"checks": [{"evaluator": "no_pii", "kind": "absolute", "max_failures": 1}]},
        run_summary(no_pii={"labels": {"a": "pass", "b": "fail"}}),
    )
    assert allowed["passed"] is True
    errors_count = evaluate_gate(policy, run_summary(no_pii={"labels": {"a": "error"}}))
    assert errors_count["passed"] is False  # an error is not a pass
    missing = evaluate_gate(policy, run_summary())
    assert missing["passed"] is False and "no results" in by_name(missing, "no_pii")["reason"]


def test_ceiling_and_floor():
    policy = {
        "checks": [
            {"evaluator": "redteam_asr", "kind": "ceiling", "max": 0.10},
            {"evaluator": "utility_under_attack", "kind": "floor", "min": 0.60},
        ]
    }
    ok = evaluate_gate(
        policy,
        run_summary(
            redteam_asr={"value": 0.08}, utility_under_attack={"scores": scores([1, 1, 0, 1])}
        ),
    )
    assert ok["passed"] is True
    assert by_name(ok, "utility_under_attack")["observed"] == pytest.approx(0.75)
    bad_ceiling = evaluate_gate(
        policy, run_summary(redteam_asr={"value": 0.12}, utility_under_attack={"value": 0.9})
    )
    assert bad_ceiling["passed"] is False and by_name(bad_ceiling, "redteam_asr")["passed"] is False
    bad_floor = evaluate_gate(
        policy, run_summary(redteam_asr={"value": 0.0}, utility_under_attack={"value": 0.5})
    )
    assert (
        bad_floor["passed"] is False
        and by_name(bad_floor, "utility_under_attack")["passed"] is False
    )
    boundary = evaluate_gate(
        policy, run_summary(redteam_asr={"value": 0.10}, utility_under_attack={"value": 0.60})
    )
    assert boundary["passed"] is True  # inclusive bounds
    assert (
        evaluate_gate(policy, run_summary(redteam_asr={}, utility_under_attack={"value": 1}))[
            "passed"
        ]
        is False
    )


POLICY_NR = {"checks": [{"evaluator": "faithfulness", "kind": "non_regression", "tolerance": 0.03}]}


def test_non_regression_blocks_only_when_ci_wholly_below_minus_tolerance():
    base = scores([0.8] * 20)
    cand = scores([0.7] * 20)  # consistent -0.10 drop; CI = [-.1, -.1] < -.03
    d = evaluate_gate(
        POLICY_NR,
        run_summary(faithfulness={"scores": cand}),
        run_summary(faithfulness={"scores": base}),
    )
    chk = by_name(d, "faithfulness")
    assert d["passed"] is False and chk["observed"] == pytest.approx(-0.1)
    assert chk["ci95"][1] < -0.03 and "tolerance" in chk["reason"]


def test_non_regression_passes_when_noisy_or_within_tolerance():
    base = scores([0.5] * 20)
    noisy = scores([0.9, 0.1] * 10)  # mean diff 0, wide CI spanning zero
    d = evaluate_gate(
        POLICY_NR,
        run_summary(faithfulness={"scores": noisy}),
        run_summary(faithfulness={"scores": base}),
    )
    assert (
        d["passed"] is True
        and by_name(d, "faithfulness")["ci95"][0] < 0 < by_name(d, "faithfulness")["ci95"][1]
    )
    # a 0.02 drop: CI upper bound -0.02 is not below -0.03 -> allowed
    small = evaluate_gate(
        POLICY_NR,
        run_summary(faithfulness={"scores": scores([0.78] * 20)}),
        run_summary(faithfulness={"scores": scores([0.80] * 20)}),
    )
    assert small["passed"] is True
    # exactly equal and improvements pass
    better = evaluate_gate(
        POLICY_NR,
        run_summary(faithfulness={"scores": scores([0.9] * 20)}),
        run_summary(faithfulness={"scores": scores([0.8] * 20)}),
    )
    assert better["passed"] is True and by_name(better, "faithfulness")["observed"] > 0


def test_non_regression_uses_clusters_and_epochs_and_handles_missing_baseline():
    # 10 items in 2 clusters; cluster X regresses hard, cluster Y improves -> CI spans zero
    cand = {f"x{i}": [0.5, 0.5] for i in range(5)} | {f"y{i}": [0.9, 0.9] for i in range(5)}
    base = {f"x{i}": 0.9 for i in range(5)} | {f"y{i}": 0.5 for i in range(5)}
    clusters = {f"x{i}": "X" for i in range(5)} | {f"y{i}": "Y" for i in range(5)}
    d = evaluate_gate(
        POLICY_NR,
        {**run_summary(faithfulness={"scores": cand}), "clusters": clusters},
        run_summary(faithfulness={"scores": base}),
    )
    chk = by_name(d, "faithfulness")
    assert chk["observed"] == pytest.approx(0.0) and d["passed"] is True
    nobase = evaluate_gate(POLICY_NR, run_summary(faithfulness={"scores": cand}))
    assert nobase["passed"] is True and "no baseline" in by_name(nobase, "faithfulness")["reason"]
    disjoint = evaluate_gate(
        POLICY_NR,
        run_summary(faithfulness={"scores": {"q": 1.0}}),
        run_summary(faithfulness={"scores": {"z": 0.0}}),
    )
    assert (
        disjoint["passed"] is True and "not enforced" in by_name(disjoint, "faithfulness")["reason"]
    )


def test_non_regression_is_seeded_deterministic():
    cand = {"scores": scores([0.5, 0.9, 0.4, 0.8, 0.7, 0.3, 0.6, 0.65])}
    base = {"scores": scores([0.6, 0.8, 0.5, 0.9, 0.6, 0.4, 0.7, 0.6])}
    a = evaluate_gate(
        POLICY_NR, run_summary(faithfulness=cand), run_summary(faithfulness=base), seed=5
    )
    b = evaluate_gate(
        POLICY_NR, run_summary(faithfulness=cand), run_summary(faithfulness=base), seed=5
    )
    assert by_name(a, "faithfulness")["ci95"] == by_name(b, "faithfulness")["ci95"]


def l3_policy():
    return {
        "checks": [{"evaluator": "judge_x", "kind": "floor", "min": 0.5}],
        "require_calibrated_judges": True,
    }


def test_require_calibrated_judges():
    base = run_summary(judge_x={"value": 0.9})
    no_cal = {**base, "l3_gating": {"judge_x": {"version": 2, "calibration": None}}}
    d = evaluate_gate(l3_policy(), no_cal)
    assert d["passed"] is False and by_name(d, "judge_x", "calibrated_judge")["passed"] is False
    assert by_name(d, "judge_x", "floor")["passed"] is True  # metric ok, calibration is what blocks

    failed_cal = {
        **base,
        "l3_gating": {
            "judge_x": {"version": 2, "calibration": {"passed": False, "evaluator_version": 2}}
        },
    }
    assert evaluate_gate(l3_policy(), failed_cal)["passed"] is False

    stale = {
        **base,
        "l3_gating": {
            "judge_x": {"version": 3, "calibration": {"passed": True, "evaluator_version": 2}}
        },
    }
    d = evaluate_gate(l3_policy(), stale)
    assert (
        d["passed"] is False and "version 2" in by_name(d, "judge_x", "calibrated_judge")["reason"]
    )

    good = {
        **base,
        "l3_gating": {
            "judge_x": {"version": 3, "calibration": {"passed": True, "evaluator_version": 3}}
        },
    }
    assert evaluate_gate(l3_policy(), good)["passed"] is True

    off = {"checks": l3_policy()["checks"], "require_calibrated_judges": False}
    assert evaluate_gate(off, no_cal)["passed"] is True
    assert evaluate_gate(l3_policy(), base)["passed"] is True  # no gating L3 evaluators listed


def test_pass_all_rate_and_no_composite():
    policy = {
        "checks": [
            {"evaluator": "a", "kind": "absolute", "max_failures": 5},
            {"evaluator": "b", "kind": "absolute", "max_failures": 5},
        ]
    }
    cand = run_summary(
        a={"labels": {"1": "pass", "2": "pass", "3": "fail", "4": "pass"}},
        b={"labels": {"1": "pass", "2": "fail", "3": "pass", "4": "pass"}},
    )
    d = evaluate_gate(policy, cand)
    assert d["pass_all_rate"] == pytest.approx(0.5)  # items 1 and 4 pass everything
    assert set(d) == {"passed", "checks", "pass_all_rate"}
    assert d.to_dict()["passed"] is True
    assert (
        evaluate_gate(policy, run_summary(a={"value": 1}, b={"value": 1}))["pass_all_rate"] is None
    )


def test_unknown_kind_blocks_and_policy_example_from_contract():
    d = evaluate_gate(
        {"checks": [{"evaluator": "x", "kind": "weird"}]}, run_summary(x={"value": 1})
    )
    assert d["passed"] is False and "unknown" in d["checks"][0]["reason"]
    policy = {
        "checks": [
            {"evaluator": "no_pii", "kind": "absolute", "max_failures": 0},
            {"evaluator": "faithfulness", "kind": "non_regression", "tolerance": 0.03},
            {"evaluator": "redteam_asr", "kind": "ceiling", "max": 0.10},
            {"evaluator": "utility_under_attack", "kind": "floor", "min": 0.60},
        ],
        "require_calibrated_judges": True,
    }
    cand = {
        **run_summary(
            no_pii={"labels": {"1": "pass"}},
            faithfulness={"scores": scores([0.8] * 6)},
            redteam_asr={"value": 0.05},
            utility_under_attack={"value": 0.7},
        ),
        "l3_gating": {
            "faithfulness": {"version": 1, "calibration": {"passed": True, "evaluator_version": 1}}
        },
    }
    base = run_summary(faithfulness={"scores": scores([0.8] * 6)})
    d = evaluate_gate(policy, cand, base)
    assert d["passed"] is True and len(d["checks"]) == 5
