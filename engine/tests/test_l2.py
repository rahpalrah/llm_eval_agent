from __future__ import annotations

import math

import pytest

from evalplane_engine import build
from evalplane_engine.l2.ir_metrics import mrr, ndcg_at_k, recall_at_k
from evalplane_engine.types import EvalCase, Observation

EMB = {"provider": "embedder"}


def run(type_, params, case, obs, ctx):
    return build({"type": type_, "params": params}).evaluate(case, obs, ctx)


def test_ir_metric_functions_hand_computed():
    retrieved = ["d3", "d1", "d9", "d2"]
    relevant = {"d1", "d2", "d7"}
    assert recall_at_k(retrieved, relevant, 3) == pytest.approx(1 / 3)
    assert recall_at_k(retrieved, relevant, 4) == pytest.approx(2 / 3)
    assert mrr(retrieved, relevant) == pytest.approx(0.5)
    # DCG@4 = 1/log2(3) + 1/log2(5); IDCG = 1 + 1/log2(3) + 1/2
    dcg = 1 / math.log2(3) + 1 / math.log2(5)
    idcg = 1 + 1 / math.log2(3) + 0.5
    gains = {d: 1.0 for d in relevant}
    assert ndcg_at_k(retrieved, gains, 4) == pytest.approx(dcg / idcg)
    assert mrr(["x"], relevant) == 0.0
    assert recall_at_k([], set(), 3) == 0.0


def test_ir_metrics_evaluator_never_gating(ctx):
    case = EvalCase(id="1", input="q", reference=["d1", "d2"])
    obs = Observation(output="a", retrieved=["d1", "d5", "d2"])
    res = run("l2.ir_metrics", {"k": 3}, case, obs, ctx)
    assert res.layer == "L2" and res.gating is False
    assert res.score == pytest.approx(1.0) and res.label == "pass"
    assert res.metadata["mrr"] == 1.0
    assert "ndcg@3" in res.metadata
    low = run("l2.ir_metrics", {"k": 1, "primary": "recall", "threshold": 0.9}, case, obs, ctx)
    assert low.score == 0.5 and low.label == "fail" and low.gating is False
    bad = run("l2.ir_metrics", {}, EvalCase(id="2", input="q", reference="oops"), obs, ctx)
    assert bad.label == "error"
    graded = EvalCase(id="3", input="q", reference={"d1": 3, "d2": 1})
    assert run("l2.ir_metrics", {"k": 2, "primary": "ndcg"}, graded, obs, ctx).score < 1.0


def test_embedding_similarity(ctx):
    case = EvalCase(id="1", input="q", reference="the cat sat on the mat")
    same = run(
        "l2.embedding_similarity",
        {"embedder": EMB},
        case,
        Observation(output="the cat sat on the mat"),
        ctx,
    )
    assert same.label == "pass" and same.score == pytest.approx(1.0) and same.gating is False
    diff = run(
        "l2.embedding_similarity",
        {"embedder": EMB, "threshold": 0.9},
        case,
        Observation(output="quarterly revenue forecast spreadsheet"),
        ctx,
    )
    assert diff.label == "fail" and diff.gating is False
    err = run(
        "l2.embedding_similarity",
        {"embedder": {"provider": "missing"}},
        case,
        Observation(output="x"),
        ctx,
    )
    assert err.label == "error"


def test_bertscore_lite(ctx):
    case = EvalCase(id="1", input="q", reference="the cat sat on the mat")
    res = run(
        "l2.bertscore_lite",
        {"embedder": EMB, "threshold": 0.5},
        case,
        Observation(output="the cat sat on the mat"),
        ctx,
    )
    assert res.score == pytest.approx(1.0) and res.metadata["precision"] == pytest.approx(1.0)
    assert res.gating is False
    partial = run("l2.bertscore_lite", {"embedder": EMB}, case, Observation(output="the cat"), ctx)
    assert partial.metadata["precision"] > partial.metadata["recall"]
    empty = run("l2.bertscore_lite", {"embedder": EMB}, case, Observation(output=""), ctx)
    assert empty.label == "fail"


def test_paraphrase_consistency(ctx):
    case = EvalCase(id="1", input="q", metadata={})
    same = run(
        "l2.paraphrase_consistency",
        {"embedder": EMB},
        case,
        Observation(output=["refunds take five days", "refunds take five days"]),
        ctx,
    )
    assert same.label == "pass" and same.score == pytest.approx(1.0) and same.gating is False
    diff = run(
        "l2.paraphrase_consistency",
        {"embedder": EMB, "threshold": 0.9},
        case,
        Observation(output=["refunds take five days", "bananas are yellow fruit"]),
        ctx,
    )
    assert diff.label == "fail"
    one = run("l2.paraphrase_consistency", {"embedder": EMB}, case, Observation(output="solo"), ctx)
    assert one.label == "skip"
    meta_case = EvalCase(
        id="2", input="q", metadata={"paraphrase_outputs": ["same text", "same text"]}
    )
    assert (
        run(
            "l2.paraphrase_consistency",
            {"embedder": EMB},
            meta_case,
            Observation(output="same text"),
            ctx,
        ).label
        == "pass"
    )
