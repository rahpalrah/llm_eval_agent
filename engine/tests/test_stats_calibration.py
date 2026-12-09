from __future__ import annotations

import math

import pytest

from evalplane_engine import calibration as cal
from evalplane_engine import stats


def pairs_40_10_35_15():
    # (human, judge): tp=40 fn=10 tn=35 fp=15  -> n=100
    return [(True, True)] * 40 + [(True, False)] * 10 + [(False, False)] * 35 + [(False, True)] * 15


def test_confusion_and_rates():
    c = cal.confusion(pairs_40_10_35_15())
    assert c == {"tp": 40, "tn": 35, "fp": 15, "fn": 10}
    assert cal.tpr(c) == pytest.approx(0.8) and cal.tnr(c) == pytest.approx(0.7)
    assert cal.tpr({"tp": 0, "fn": 0, "tn": 1, "fp": 0}) is None


def test_evaluate_judge_hand_computed():
    r = cal.evaluate_judge(pairs_40_10_35_15())
    assert (r["n"], r["tp"], r["tn"], r["fp"], r["fn"]) == (100, 40, 35, 15, 10)
    assert r["tpr"] == pytest.approx(0.8) and r["tnr"] == pytest.approx(0.7)
    assert r["agreement"] == pytest.approx(0.75)
    # human positive rate .5, judge positive rate .55 -> pe = .5*.55 + .5*.45 = .5 -> kappa = .5
    assert r["kappa"] == pytest.approx(0.5)
    # pooled positive rate .525 -> pe = .525^2 + .475^2 = .50125 -> pi = .24875/.49875
    assert r["scott_pi"] == pytest.approx(0.24875 / 0.49875)
    # Wilson 95% for 40/50 (hand: centre .838416/1.076832, half .11734/1.076832)
    assert r["tpr_ci"] == pytest.approx([0.6696, 0.8875], abs=5e-4)
    assert r["tnr_ci"][0] < 0.7 < r["tnr_ci"][1]
    assert set(r) == {
        "n",
        "tp",
        "tn",
        "fp",
        "fn",
        "tpr",
        "tnr",
        "tpr_ci",
        "tnr_ci",
        "kappa",
        "scott_pi",
        "agreement",
    }


def test_wilson_ci_properties_and_edges():
    lo, hi = cal.wilson_ci(0, 10)
    assert lo == 0.0 and hi == pytest.approx(0.2775, abs=1e-3)  # known Wilson upper for 0/10
    lo, hi = cal.wilson_ci(10, 10)
    assert hi == 1.0 and lo == pytest.approx(0.7225, abs=1e-3)
    assert cal.wilson_ci(0, 0) == (0.0, 1.0)
    assert cal.wilson_ci(50, 100)[0] < 0.5 < cal.wilson_ci(50, 100)[1]


def test_kappa_perfect_chance_and_degenerate():
    perfect = [(True, True)] * 5 + [(False, False)] * 5
    assert cal.cohen_kappa(perfect) == pytest.approx(1.0) and cal.scott_pi(
        perfect
    ) == pytest.approx(1.0)
    anti = [(True, False)] * 5 + [(False, True)] * 5
    assert cal.cohen_kappa(anti) == pytest.approx(-1.0)
    all_pass = [(True, True)] * 10
    assert cal.cohen_kappa(all_pass) == 1.0  # pe == 1, full agreement
    assert cal.cohen_kappa([]) is None and cal.evaluate_judge([])["agreement"] is None


def test_scott_pi_differs_from_kappa_with_unequal_marginals():
    pairs = [(True, True)] * 45 + [(True, False)] * 5 + [(False, True)] * 35 + [(False, False)] * 15
    # po = .6; h_pos=.5, j_pos=.8 -> pe_k=.5*.8+.5*.2=.5 -> kappa=.2 ; pooled .65 -> pe=.545 -> pi=.055/.455
    assert cal.cohen_kappa(pairs) == pytest.approx(0.2)
    assert cal.scott_pi(pairs) == pytest.approx((0.6 - 0.545) / 0.455)


def test_bias_corrected_rate():
    assert cal.bias_corrected_rate(0.6, 0.8, 0.7) == pytest.approx(0.6)  # (.6+.7-1)/.5
    assert cal.bias_corrected_rate(0.1, 0.8, 0.7) == 0.0  # clipped low
    assert cal.bias_corrected_rate(0.95, 0.9, 0.9) == pytest.approx(1.0)  # (0.85)/.8 -> clipped
    assert cal.bias_corrected_rate(0.5, 0.9, 0.9) == pytest.approx(0.5)
    assert cal.bias_corrected_rate(0.5, 0.5, 0.55) is None  # youden .05 -> undefined
    assert cal.bias_corrected_rate(0.5, 0.5, 0.52) is None
    assert cal.bias_corrected_rate(0.5, None, 0.9) is None


def test_split_labels_ratios_stratified_seeded():
    items = [{"id": i, "human_label": i % 2 == 0} for i in range(200)]
    s = cal.split_labels(items, seed=7)
    assert {k: len(v) for k, v in s.items()} == {"train": 30, "dev": 86, "test": 84}
    ids = [i["id"] for part in s.values() for i in part]
    assert sorted(ids) == list(range(200))  # disjoint and complete
    for part, n_pos in (("train", 15), ("dev", 43), ("test", 42)):  # per-stratum 15/43/42
        assert sum(i["human_label"] for i in s[part]) == n_pos
    again = cal.split_labels(items, seed=7)
    assert [i["id"] for i in again["dev"]] == [i["id"] for i in s["dev"]]
    other = cal.split_labels(items, seed=8)
    assert [i["id"] for i in other["dev"]] != [i["id"] for i in s["dev"]]


def test_split_labels_custom_key_and_small():
    s = cal.split_labels(list(range(20)), label=lambda x: x < 10, seed=1)
    assert sum(len(v) for v in s.values()) == 20
    assert len(s["train"]) == 4  # int(10*.15+.5)=2 per stratum
    assert cal.split_labels([], seed=1) == {"train": [], "dev": [], "test": []}


# ---- stats ----------------------------------------------------------------------------------
def test_paired_diff_hand_computed():
    cand = {"a": 0.8, "b": 0.6, "c": 0.9, "d": 0.7}
    base = {"a": 0.5, "b": 0.6, "c": 0.7, "d": 0.6}
    r = stats.paired_diff(cand, base, None, n_boot=500, seed=1)
    # diffs .3, 0, .2, .1: mean .15, sample sd sqrt(.05/3), se = sd/2
    assert r["mean_diff"] == pytest.approx(0.15)
    assert r["se_naive"] == pytest.approx(math.sqrt(0.05 / 3) / 2)
    assert r["se_clustered"] == pytest.approx(r["se_naive"])  # singleton clusters == naive
    assert (r["n_items"], r["n_clusters"]) == (4, 4)
    assert r["ci95"][0] <= 0.15 <= r["ci95"][1]


def test_clustered_se_hand_computed_two_clusters():
    cand = {"a": 0.8, "b": 0.6, "c": 0.9, "d": 0.7}
    base = {"a": 0.5, "b": 0.6, "c": 0.7, "d": 0.6}
    clusters = {"a": "X", "c": "X", "b": "Y", "d": "Y"}
    r = stats.paired_diff(cand, base, clusters, n_boot=500)
    # deviations .15,-.15,.05,-.05 ; cluster sums X=.2 Y=-.2 ; G=2 -> sqrt(2*(.04+.04))/4 = .1
    assert r["se_clustered"] == pytest.approx(0.1)
    assert r["se_clustered"] > r["se_naive"]
    assert r["n_clusters"] == 2


def test_paired_diff_averages_epochs_and_common_items_only():
    cand = {"a": [1.0, 0.0], "b": [1.0, 1.0], "only_c": 1.0}
    base = {"a": 0.5, "b": [0.0, 0.0], "only_b": 0.0}
    r = stats.paired_diff(cand, base, None, n_boot=100)
    assert r["n_items"] == 2 and r["mean_diff"] == pytest.approx((0.0 + 1.0) / 2)
    empty = stats.paired_diff({}, {"a": 1}, None)
    assert empty["n_items"] == 0 and empty["ci95"] is None and empty["mean_diff"] is None


def test_bootstrap_seeded_and_degenerate():
    vals = [0.1, 0.5, -0.2, 0.3, 0.0, 0.4, 0.25, -0.05, 0.6, 0.15]
    cl = list("aabbccddee")
    a = stats.cluster_bootstrap_ci(vals, cl, seed=3)
    assert a == stats.cluster_bootstrap_ci(vals, cl, seed=3)
    assert a != stats.cluster_bootstrap_ci(vals, cl, seed=4)
    assert min(vals) <= a[0] <= a[1] <= max(vals)
    const = stats.cluster_bootstrap_ci([0.1] * 10, list(range(10)), seed=0)
    assert const == pytest.approx((0.1, 0.1))
    assert stats.clustered_se([1.0, 1.0], ["a", "a"]) is None  # single cluster
    assert stats.naive_se([1.0]) is None
    with pytest.raises(ValueError):
        stats.cluster_bootstrap_ci([], [])


def test_power_n_hand_computed():
    # z(.975)+z(.8) = 1.959964 + 0.841621 = 2.801585 ; (2.801585*0.2/0.05)^2 = 125.58 -> 126
    assert stats.power_n(0.05, 0.2) == 126
    assert stats.power_n(0.1, 0.2) == 32  # 31.395 -> 32
    assert stats.power_n(-0.1, 0.2) == 32  # sign irrelevant
    assert stats.power_n(0.05, 0.2, alpha=0.01) > 126
    assert stats.power_n(0.05, 0.2, power=0.9) > 126
    with pytest.raises(ValueError):
        stats.power_n(0, 1)
