from __future__ import annotations

import pytest

from evalplane_engine.l6 import advisor as adv

REC_KEYS = {
    "trigger",
    "target",
    "change",
    "why",
    "evidence",
    "expected_impact",
    "risk",
    "confidence",
    "reversible",
    "loosens",
}


def one(recs):
    assert len(recs) == 1
    assert set(recs[0]) == REC_KEYS
    assert recs[0]["confidence"] in {"high", "medium", "low"}
    return recs[0]


def test_catalogue_covers_every_row():
    assert set(adv.TRIGGERS) == set(adv.SEVERITY)
    assert len(adv.TRIGGERS) == 12


def test_judge_calibration_drop():
    rec = one(
        adv.judge_calibration_drop(
            {
                "evaluator": "tone",
                "tpr": 0.80,
                "baseline_tpr": 0.92,
                "tnr": 0.85,
                "baseline_tnr": 0.86,
                "kappa": 0.7,
                "n": 80,
            }
        )
    )
    assert rec["trigger"] == "judge_calibration_drop" and rec["target"] == "tone"
    assert (
        "TPR fell 0.92 -> 0.80" in rec["why"]
        and "TNR" not in rec["why"]
        and rec["confidence"] == "high"
    )
    low_kappa = one(adv.judge_calibration_drop({"evaluator": "t", "kappa": 0.4, "n": 10}))
    assert "kappa 0.40 below target 0.6" in low_kappa["why"] and low_kappa["confidence"] == "medium"
    assert (
        adv.judge_calibration_drop(
            {"tpr": 0.90, "baseline_tpr": 0.92, "tnr": 0.9, "baseline_tnr": 0.9, "kappa": 0.8}
        )
        == []
    )
    # exactly at tolerance is not beyond it
    assert adv.judge_calibration_drop({"tpr": 0.87, "baseline_tpr": 0.92, "kappa": 0.9}) == []


def test_revalidate_after_change():
    recs = adv.revalidate_after_change(
        {
            "changes": [
                {"kind": "judge", "target": "faith", "calibrated_after": False},
                {"kind": "rubric", "target": "tone", "calibrated_after": True},
                {"kind": "sut", "target": "prod-v2", "calibrated_after": False},
                {"kind": "dataset", "target": "x", "calibrated_after": False},
            ]
        }
    )
    assert [r["target"] for r in recs] == ["faith", "prod-v2"]
    assert all(set(r) == REC_KEYS and r["trigger"] == "revalidate_after_change" for r in recs)


def test_pairwise_swap_inconsistent():
    rec = one(adv.pairwise_swap_inconsistent({"evaluator": "pw", "swap_consistency": 0.7, "n": 40}))
    assert rec["confidence"] == "high"
    assert adv.pairwise_swap_inconsistent({"swap_consistency": 0.8}) == []
    assert adv.pairwise_swap_inconsistent({"swap_consistency": 0.95}) == []
    assert adv.pairwise_swap_inconsistent({}) == []


def test_judge_human_divergence():
    rec = one(
        adv.judge_human_divergence(
            {
                "evaluator": "faith",
                "judge_pass_rates": [0.80, 0.84, 0.90],
                "human_pass_rates": [0.78, 0.79, 0.78],
            }
        )
    )
    assert "+0.10" in rec["why"] and rec["target"] == "faith"
    assert (
        adv.judge_human_divergence(
            {"judge_pass_rates": [0.8, 0.84, 0.9], "human_pass_rates": [0.7, 0.8, 0.9]}
        )
        == []
    )  # humans agree
    assert (
        adv.judge_human_divergence(
            {"judge_pass_rates": [0.8, 0.81, 0.82], "human_pass_rates": [0.8, 0.8, 0.8]}
        )
        == []
    )  # judge flat
    assert (
        adv.judge_human_divergence({"judge_pass_rates": [0.8, 0.9], "human_pass_rates": [0.8, 0.8]})
        == []
    )


def test_suite_saturated_marks_loosening():
    rec = one(
        adv.suite_saturated({"suite": "golden", "pass_rates": [0.9, 1.0, 1.0, 0.995, 1.0, 1.0]})
    )
    assert rec["loosens"] is True and rec["target"] == "golden"  # demoting a gate loosens it
    assert adv.suite_saturated({"pass_rates": [1.0, 1.0, 0.9, 1.0, 1.0]}) == []
    assert adv.suite_saturated({"pass_rates": [1.0, 1.0]}) == []
    assert one(adv.suite_saturated({"pass_rates": [1.0, 1.0, 1.0], "consecutive": 3}))


def test_l2_drift_without_l3_change():
    rec = one(
        adv.l2_drift_without_l3_change({"evaluator": "emb", "l2_drift": 0.12, "l3_delta": 0.01})
    )
    assert "0.12" in rec["why"]
    assert adv.l2_drift_without_l3_change({"l2_drift": 0.12, "l3_delta": 0.08}) == []
    assert adv.l2_drift_without_l3_change({"l2_drift": 0.02, "l3_delta": 0.0}) == []


def test_passk_gap_widening():
    rec = one(
        adv.passk_gap_widening(
            {
                "suite": "agent",
                "k": 4,
                "pass1_series": [0.90, 0.90, 0.91],
                "passk_series": [0.80, 0.72, 0.65],
            }
        )
    )
    assert "pass^4" in rec["change"] and "0.10 -> 0.26" in rec["why"]
    assert (
        adv.passk_gap_widening({"pass1_series": [0.9, 0.9, 0.9], "passk_series": [0.8, 0.8, 0.8]})
        == []
    )
    assert (
        adv.passk_gap_widening({"pass1_series": [0.6, 0.6, 0.6], "passk_series": [0.5, 0.4, 0.2]})
        == []
    )
    assert adv.passk_gap_widening({"pass1_series": [0.9], "passk_series": [0.5]}) == []


def test_asr_down_utility_down():
    rec = one(
        adv.asr_down_utility_down(
            {"asr_prev": 0.20, "asr": 0.05, "utility_prev": 0.85, "utility": 0.60}
        )
    )
    assert "over-refuses" in rec["change"]
    assert (
        adv.asr_down_utility_down(
            {"asr_prev": 0.2, "asr": 0.05, "utility_prev": 0.85, "utility": 0.84}
        )
        == []
    )
    assert (
        adv.asr_down_utility_down(
            {"asr_prev": 0.05, "asr": 0.2, "utility_prev": 0.85, "utility": 0.5}
        )
        == []
    )
    assert adv.asr_down_utility_down({"asr": 0.1}) == []


def test_budget_overrun():
    recs = adv.budget_overrun(
        {
            "budgets": {
                "cost_usd": {"observed": 0.30, "limit": 0.25},
                "steps": {"observed": 5, "limit": 8},
                "latency_ms": {"observed": 4000, "limit": 3000},
                "tokens": {"observed": None, "limit": 10},
            }
        }
    )
    assert sorted(r["target"] for r in recs) == ["cost_usd", "latency_ms"]
    assert adv.budget_overrun({}) == []


def test_variance_or_power():
    recs = adv.variance_or_power(
        {"evaluator": "f", "se_naive": 0.02, "se_clustered": 0.05, "n_items": 80, "n_required": 126}
    )
    assert len(recs) == 2 and "2.5x" in recs[0]["why"] and "126" in recs[1]["change"]
    assert (
        adv.variance_or_power(
            {"se_naive": 0.02, "se_clustered": 0.025, "n_items": 200, "n_required": 126}
        )
        == []
    )


def test_new_tool_or_span_type_and_watch():
    recs = adv.new_tool_or_span_type(
        {"new_tools": ["wire_transfer"], "new_span_types": ["guardrail"], "new_error_codes": []}
    )
    assert {r["target"] for r in recs} == {"wire_transfer", "guardrail"} and len(recs) == 2
    assert adv.new_tool_or_span_type({}) == []
    w = adv.external_watch_change(
        {"watch_changes": [{"name": "gpt model card", "url": "https://x/y"}]}
    )
    assert one(w)["target"] == "gpt model card" and one(w)["confidence"] == "low"
    assert adv.external_watch_change({}) == []


def test_ranking_severity_confidence_reversibility():
    hi = adv.judge_calibration_drop({"evaluator": "a", "kappa": 0.2, "n": 100})[0]  # 5 * 1.0
    mid = adv.budget_overrun({"budgets": {"steps": {"observed": 9, "limit": 5}}})[0]  # 3 * 1.0
    watch = adv.external_watch_change({"watch_changes": [{"name": "w"}]})[0]  # 2 * .3
    assert adv.rank_score(hi) == pytest.approx(5.0) and adv.rank_score(mid) == pytest.approx(3.0)
    assert adv.rank_score(watch) == pytest.approx(0.6)
    ranked = adv.rank([watch, mid, hi])
    assert [r["trigger"] for r in ranked] == [
        "judge_calibration_drop",
        "budget_overrun",
        "external_watch_change",
    ]
    irreversible = {**mid, "reversible": False}
    assert adv.rank_score(irreversible) == pytest.approx(3.0 * 0.7)
    low_conf = {**hi, "confidence": "low"}
    assert adv.rank_score(low_conf) == pytest.approx(1.5)
    assert adv.rank([low_conf, mid])[0] is mid  # 3.0 beats 1.5


def test_run_advisor_end_to_end_ranked():
    recs = adv.run_advisor(
        {
            "judge_calibration_drop": {"evaluator": "a", "kappa": 0.3, "n": 90},
            "budget_overrun": {"budgets": {"cost_usd": {"observed": 2, "limit": 1}}},
            "revalidate_after_change": [
                {"changes": [{"kind": "judge", "target": "x"}]},
                {"changes": [{"kind": "prompt", "target": "y"}]},
            ],
            "suite_saturated": {"suite": "s", "pass_rates": [1.0] * 5},
        }
    )
    assert [r["trigger"] for r in recs] == [
        "judge_calibration_drop",
        "revalidate_after_change",
        "revalidate_after_change",
        "budget_overrun",
        "suite_saturated",
    ]
    assert adv.run_advisor({}) == [] and adv.run_advisor({"unknown": {}}) == []


def test_explain_only_rewords_never_decides():
    rec = adv.judge_calibration_drop({"evaluator": "a", "kappa": 0.3, "n": 90})[0]
    same = adv.explain(rec)
    assert same == rec and same is not rec
    out = adv.explain(rec, llm=lambda prompt: "  Plainer wording.  ")
    assert out["change"] == "Plainer wording." and out["why"] == "Plainer wording."
    for key in REC_KEYS - {"change", "why"}:
        assert out[key] == rec[key]
    assert rec["why"] != "Plainer wording."  # input not mutated

    def boom(prompt):
        raise RuntimeError("llm down")

    assert adv.explain(rec, llm=boom) == rec
    assert adv.explain(rec, llm=lambda p: "") == rec
