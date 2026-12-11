from __future__ import annotations

import json
import math

import pytest
from conftest import JUDGE_A, JUDGE_B, make_ctx

from evalplane_engine import build
from evalplane_engine.l3.common import parse_json_object
from evalplane_engine.l3.geval import weighted_score_from_logprobs
from evalplane_engine.l3.providers.stub import StubProvider
from evalplane_engine.types import EvalCase, Observation

RUBRIC = "The answer must state the correct capital city."


def run(type_, params, case, obs, ctx):
    return build({"type": type_, "name": "j", "params": params}).evaluate(case, obs, ctx)


# ---- parsing -------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text,key,value",
    [
        ('{"verdict": "pass"}', "verdict", "pass"),
        (
            'Sure! Here is my answer:\n```json\n{"verdict": "fail", "reasoning": "x"}\n```\nthanks',
            "verdict",
            "fail",
        ),
        ('junk {not json} then {"verdict": "pass"} trailing', "verdict", "pass"),
        ("My verdict: FAIL because wrong", "verdict", "fail"),
        ('{"score": 4}', "score", 4),
    ],
)
def test_parse_json_object_robust(text, key, value):
    assert parse_json_object(text)[key] == value


def test_parse_json_object_unparseable():
    assert parse_json_object("no structure at all") is None
    assert parse_json_object("") is None


# ---- binary judge ---------------------------------------------------------------------------
def test_binary_judge_pass_fail_cost_latency(ctx, case, obs):
    res = run("l3.binary_judge", {"judge": JUDGE_A, "rubric": RUBRIC}, case, obs, ctx)
    assert res.label == "pass" and res.layer == "L3" and res.score == 1.0
    assert res.cost_usd == pytest.approx(0.001) and res.latency_ms >= 0
    assert res.metadata["judge_family"] == "anthropic" and res.metadata["judge_calls"] == 1
    bad = run(
        "l3.binary_judge",
        {"judge": JUDGE_A, "rubric": RUBRIC},
        case,
        Observation(output="FAIL_ME wrong"),
        ctx,
    )
    assert bad.label == "fail" and bad.score == 0.0


def test_binary_judge_votes_majority(ctx, case, obs, monkeypatch):
    from evalplane_engine.base import EvaluatorError
    from evalplane_engine.l3 import binary

    seq = iter([(True, "a", {}), (False, "b", {}), (True, "c", {})])
    monkeypatch.setattr(binary, "judge_binary", lambda *a: next(seq))
    res = run("l3.binary_judge", {"judge": JUDGE_A, "rubric": RUBRIC, "votes": 3}, case, obs, ctx)
    assert res.label == "pass" and res.score == pytest.approx(2 / 3)
    assert [v["vote"] for v in res.metadata["votes"]] == ["pass", "fail", "pass"]

    def flaky(*a):
        raise EvaluatorError("junk")

    seq2 = iter([(True, "a", {}), None, (False, "b", {"auto_fail_triggered": True})])

    def mixed(*a):
        r = next(seq2)
        if r is None:
            raise EvaluatorError("junk")
        return r

    monkeypatch.setattr(binary, "judge_binary", mixed)
    tie = run("l3.binary_judge", {"judge": JUDGE_A, "rubric": RUBRIC, "votes": 3}, case, obs, ctx)
    assert tie.label == "fail"  # 1 pass, 1 fail, 1 error: tie fails
    monkeypatch.setattr(binary, "judge_binary", flaky)
    assert (
        run(
            "l3.binary_judge", {"judge": JUDGE_A, "rubric": RUBRIC, "votes": 3}, case, obs, ctx
        ).label
        == "error"
    )


def test_binary_judge_votes_param_validated():
    from evalplane_engine.registry import InvalidParams

    with pytest.raises(InvalidParams):
        build(
            {
                "type": "l3.binary_judge",
                "name": "j",
                "params": {"judge": JUDGE_A, "rubric": RUBRIC, "votes": 2},
            }
        )


def test_binary_judge_prompt_reasoning_before_verdict_and_options(ctx, case, obs):
    examples = [
        {"input": "2+2?", "output": "5", "verdict": "fail", "reasoning": "wrong arithmetic"}
    ]
    run(
        "l3.binary_judge",
        {
            "judge": JUDGE_A,
            "rubric": RUBRIC,
            "use_reference": True,
            "examples": examples,
            "auto_fail": ["mentions a competitor"],
        },
        case,
        obs,
        ctx,
    )
    call = ctx.providers.get("judge_a").calls[0]
    system, user = call["messages"][0]["content"], call["messages"][1]["content"]
    assert system.index('"reasoning"') < system.index('"verdict"')
    assert "AUTO-FAIL" in system and "mentions a competitor" in system and RUBRIC in system
    assert "<REFERENCE_ANSWER>\nParis" in user and "wrong arithmetic" in user


def test_binary_judge_reference_omitted_by_default(ctx, case, obs):
    run("l3.binary_judge", {"judge": JUDGE_A, "rubric": RUBRIC}, case, obs, ctx)
    assert "REFERENCE_ANSWER" not in ctx.providers.get("judge_a").calls[0]["messages"][1]["content"]


def test_binary_judge_auto_fail_from_judge_and_patterns(case, obs):
    ctx = make_ctx(
        judge_a=StubProvider(
            family="anthropic",
            responses=['{"reasoning": "mentions Acme", "auto_fail": true, "verdict": "pass"}'],
        )
    )
    res = run(
        "l3.binary_judge",
        {"judge": JUDGE_A, "rubric": RUBRIC, "auto_fail": ["mentions Acme"]},
        case,
        obs,
        ctx,
    )
    assert res.label == "fail" and res.metadata["auto_fail_triggered"] is True
    pat = run(
        "l3.binary_judge",
        {"judge": JUDGE_A, "rubric": RUBRIC, "auto_fail_patterns": ["paris"]},
        case,
        obs,
        ctx,
    )
    assert pat.label == "fail" and pat.metadata["judge_calls"] == 0 and pat.cost_usd == 0.0


def test_binary_judge_junk_then_recovers_or_errors(case, obs):
    ctx = make_ctx(
        judge_a=StubProvider(
            family="anthropic",
            responses=["I think it is fine", 'Final: ```{"reasoning": "ok", "verdict": "pass"}```'],
        )
    )
    assert (
        run("l3.binary_judge", {"judge": JUDGE_A, "rubric": RUBRIC}, case, obs, ctx).label == "pass"
    )
    ctx2 = make_ctx(judge_a=StubProvider(family="anthropic", responder=lambda m: "total nonsense"))
    res = run("l3.binary_judge", {"judge": JUDGE_A, "rubric": RUBRIC}, case, obs, ctx2)
    assert res.label == "error" and "unparseable" in res.explanation
    ctx3 = make_ctx(
        judge_a=StubProvider(family="anthropic", responder=lambda m: '{"verdict": "maybe"}')
    )
    assert (
        run("l3.binary_judge", {"judge": JUDGE_A, "rubric": RUBRIC}, case, obs, ctx3).label
        == "error"
    )


def test_judge_family_must_differ_from_sut(ctx, obs):
    case = EvalCase(id="c", input="q", metadata={"sut_family": "anthropic"})
    res = run("l3.binary_judge", {"judge": JUDGE_A, "rubric": RUBRIC}, case, obs, ctx)
    assert res.label == "error" and "family" in res.explanation
    assert ctx.providers.get("judge_a").calls == []  # refused before any call
    ok = run("l3.binary_judge", {"judge": JUDGE_B, "rubric": RUBRIC}, case, obs, ctx)
    assert ok.label == "pass"
    # run-level sut_family via context
    ctx.sut_family = "openai"
    plain = EvalCase(id="c2", input="q")
    assert (
        run("l3.binary_judge", {"judge": JUDGE_B, "rubric": RUBRIC}, plain, obs, ctx).label
        == "error"
    )
    # explicit judge.family override wins over provider default
    over = {"provider": "judge_b", "family": "mistral"}
    assert (
        run("l3.binary_judge", {"judge": over, "rubric": RUBRIC}, plain, obs, ctx).label == "pass"
    )


def test_judge_missing_config_errors(ctx, case, obs):
    assert (
        build({"type": "l3.binary_judge", "params": {"judge": {"provider": "nope"}, "rubric": "r"}})
        .evaluate(case, obs, ctx)
        .label
        == "error"
    )


# ---- pairwise swap --------------------------------------------------------------------------
def pairwise_case():
    return EvalCase(id="p", input="Explain TCP", metadata={"baseline_output": "baseline answer"})


@pytest.mark.parametrize(
    "answers,outcome,label,consistent",
    [
        (["A", "B"], "win", "pass", True),  # candidate wins in both positions
        (["B", "A"], "loss", "fail", True),  # baseline wins in both
        (["A", "A"], "tie", "pass", False),  # position bias -> tie
        (["tie", "tie"], "tie", "pass", True),
    ],
)
def test_pairwise_swap(answers, outcome, label, consistent, obs):
    ctx = make_ctx(
        judge_a=StubProvider(
            family="anthropic", responses=[json.dumps({"winner": a}) for a in answers]
        )
    )
    res = run(
        "l3.pairwise_swap", {"judge": JUDGE_A, "criteria": "clarity"}, pairwise_case(), obs, ctx
    )
    assert res.metadata["outcome"] == outcome and res.label == label
    assert res.metadata["swap_consistent"] is consistent
    calls = ctx.providers.get("judge_a").calls
    assert len(calls) == 2
    u1, u2 = calls[0]["messages"][1]["content"], calls[1]["messages"][1]["content"]
    assert u1.index("The capital") < u1.index("baseline answer")  # order 1: candidate is A
    assert u2.index("baseline answer") < u2.index("The capital")  # order 2: swapped


def test_pairwise_tie_is_fail_and_missing_baseline(ctx, obs):
    c = make_ctx(
        judge_a=StubProvider(family="anthropic", responses=['{"winner":"A"}', '{"winner":"A"}'])
    )
    res = run(
        "l3.pairwise_swap",
        {"judge": JUDGE_A, "criteria": "x", "tie_is_fail": True},
        pairwise_case(),
        obs,
        c,
    )
    assert res.label == "fail" and res.score == 0.5
    assert (
        run(
            "l3.pairwise_swap",
            {"judge": JUDGE_A, "criteria": "x"},
            EvalCase(id="z", input="q"),
            obs,
            ctx,
        ).label
        == "error"
    )


# ---- geval ----------------------------------------------------------------------------------
def test_geval_logprob_weighted_score(case, obs):
    lp = [
        {"token": '{"reasoning": "fine", ', "top_logprobs": []},
        {"token": '"score"', "top_logprobs": []},
        {"token": ":", "top_logprobs": []},
        {"token": " ", "top_logprobs": []},
        {
            "token": "4",
            "top_logprobs": [
                {"token": "4", "logprob": math.log(0.6)},
                {"token": "5", "logprob": math.log(0.4)},
                {"token": "x", "logprob": math.log(0.01)},
            ],
        },
        {"token": "}", "top_logprobs": []},
    ]
    assert weighted_score_from_logprobs(lp, 1, 5) == pytest.approx(4.4)
    ctx = make_ctx(
        judge_a=StubProvider(
            family="anthropic", responses=['{"reasoning":"fine","score":4}'], logprobs=lp
        )
    )
    res = run(
        "l3.geval",
        {"judge": JUDGE_A, "criteria": "coherence", "evaluation_steps": ["read"]},
        case,
        obs,
        ctx,
    )
    assert res.metadata["method"] == "logprobs"
    assert res.metadata["raw_score"] == pytest.approx(4.4)
    assert res.score == pytest.approx((4.4 - 1) / 4) and res.label == "pass"
    assert ctx.providers.get("judge_a").calls[0].get("logprobs") is True
    assert res.metadata["judge_calls"] == 1


def test_geval_mean_of_samples_when_no_logprobs(case, obs):
    ctx = make_ctx(
        judge_a=StubProvider(
            family="anthropic", responses=['{"score":5}', '{"score":3}', '{"score":4}']
        )
    )
    res = run(
        "l3.geval",
        {"judge": JUDGE_A, "criteria": "c", "evaluation_steps": ["s"], "n_samples": 3},
        case,
        obs,
        ctx,
    )
    assert res.metadata["method"] == "mean_samples" and res.metadata["samples"] == [5.0, 3.0, 4.0]
    assert res.metadata["raw_score"] == pytest.approx(4.0)
    assert res.score == pytest.approx(0.75) and res.label == "pass"
    assert res.cost_usd == pytest.approx(0.003)


def test_geval_generates_steps_and_scales(ctx, case):
    res = run(
        "l3.geval",
        {
            "judge": JUDGE_A,
            "criteria": "tone",
            "scale": [0, 10],
            "n_samples": 2,
            "pass_threshold": 0.5,
        },
        case,
        Observation(output="FAIL_ME"),
        ctx,
    )
    assert res.metadata["steps"] == ["Read the output", "Compare against criteria"]
    assert (
        res.metadata["raw_score"] == 2.0 and res.score == pytest.approx(0.2) and res.label == "fail"
    )


# ---- jury -----------------------------------------------------------------------------------
def jury_ctx(votes):
    return make_ctx(
        **{
            name: StubProvider(family=fam, responses=[json.dumps({"reasoning": "r", "verdict": v})])
            for (name, fam), v in zip(
                [("ja", "anthropic"), ("jb", "openai"), ("jc", "openai")], votes, strict=False
            )
        }
    )


def test_jury_majority(case, obs):
    judges = [{"provider": "ja"}, {"provider": "jb"}, {"provider": "jc"}]
    res = run(
        "l3.jury",
        {"judges": judges, "rubric": RUBRIC},
        case,
        obs,
        jury_ctx(["pass", "fail", "pass"]),
    )
    assert res.label == "pass" and res.score == pytest.approx(2 / 3)
    assert res.metadata["families"] == ["anthropic", "openai"]
    assert res.cost_usd == pytest.approx(0.003)
    res = run(
        "l3.jury",
        {"judges": judges, "rubric": RUBRIC},
        case,
        obs,
        jury_ctx(["fail", "fail", "pass"]),
    )
    assert res.label == "fail"
    tie = run(
        "l3.jury", {"judges": judges[:2], "rubric": RUBRIC}, case, obs, jury_ctx(["pass", "fail"])
    )
    assert tie.label == "fail"  # ties fail


def test_jury_requires_two_families_and_respects_sut(case, obs):
    same = [{"provider": "jb"}, {"provider": "jc"}]
    res = run(
        "l3.jury",
        {"judges": same, "rubric": RUBRIC},
        case,
        obs,
        jury_ctx(["pass", "pass", "pass"][:3]),
    )
    assert res.label == "error" and "distinct" in res.explanation
    sut_case = EvalCase(id="s", input="q", metadata={"sut_family": "openai"})
    judges = [{"provider": "ja"}, {"provider": "jb"}]
    res = run(
        "l3.jury", {"judges": judges, "rubric": RUBRIC}, sut_case, obs, jury_ctx(["pass", "pass"])
    )
    assert res.label == "error" and "SUT" in res.explanation


def test_jury_error_juror_ignored_if_majority_valid(case, obs):
    ctx = make_ctx(
        ja=StubProvider(family="anthropic", responder=lambda m: "garbage"),
        jb=StubProvider(family="openai", responses=['{"verdict":"pass"}']),
        jc=StubProvider(family="mistral", responses=['{"verdict":"pass"}']),
    )
    judges = [{"provider": "ja"}, {"provider": "jb"}, {"provider": "jc"}]
    res = run("l3.jury", {"judges": judges, "rubric": RUBRIC}, case, obs, ctx)
    assert res.label == "pass" and [v["vote"] for v in res.metadata["votes"]] == [
        "error",
        "pass",
        "pass",
    ]


# ---- dag ------------------------------------------------------------------------------------
def dag_nodes():
    return [
        {"id": "city", "type": "extract", "prompt": "Extract the city named in the output."},
        {
            "id": "is_paris",
            "type": "binary",
            "prompt": "Is {{city}} the capital of France?",
            "depends_on": ["city"],
            "true_score": 1.0,
            "false_score": 0.0,
        },
        {
            "id": "quality",
            "type": "multi",
            "prompt": "Rate the tone.",
            "depends_on": ["is_paris"],
            "options": {"high": 1.0, "mid": 0.5, "low": 0.0},
        },
        {
            "id": "extra",
            "type": "binary",
            "prompt": "Only when wrong.",
            "when": {"node": "is_paris", "equals": False},
        },
    ]


def test_dag_extract_binary_multi_mapped_scores(case, obs):
    ctx = make_ctx(
        judge_a=StubProvider(
            family="anthropic",
            responses=[
                '{"value": "Paris"}',
                '{"reasoning":"yes","answer": true}',
                '{"reasoning":"ok","choice":"mid"}',
            ],
        )
    )
    res = run("l3.dag", {"judge": JUDGE_A, "nodes": dag_nodes()}, case, obs, ctx)
    assert res.score == pytest.approx(0.75) and res.label == "pass"  # mean(1.0, 0.5)
    assert res.metadata["values"] == {"city": "Paris", "is_paris": True, "quality": "mid"}
    assert {"node": "extra", "skipped": True} in res.metadata["nodes"]
    assert "Is Paris the capital" in ctx.providers.get("judge_a").calls[1]["messages"][1]["content"]
    assert len(ctx.providers.get("judge_a").calls) == 3  # skipped node costs nothing


def test_dag_aggregate_min_and_branch_taken(case, obs):
    ctx = make_ctx(
        judge_a=StubProvider(
            family="anthropic",
            responses=[
                '{"value": "Lyon"}',
                '{"answer": false}',
                '{"choice":"high"}',
                '{"answer": true}',
            ],
        )
    )
    res = run(
        "l3.dag", {"judge": JUDGE_A, "nodes": dag_nodes(), "aggregate": "min"}, case, obs, ctx
    )
    assert res.score == 0.0 and res.label == "fail"
    assert "extra" in res.metadata["values"]


def test_dag_bad_graphs_error(ctx, case, obs):
    cyc = [
        {"id": "a", "type": "extract", "prompt": "p", "depends_on": ["b"]},
        {"id": "b", "type": "extract", "prompt": "p", "depends_on": ["a"]},
    ]
    assert run("l3.dag", {"judge": JUDGE_A, "nodes": cyc}, case, obs, ctx).label == "error"
    unscored = [{"id": "a", "type": "extract", "prompt": "p"}]
    assert run("l3.dag", {"judge": JUDGE_A, "nodes": unscored}, case, obs, ctx).label == "error"
    bad_choice = [{"id": "m", "type": "multi", "prompt": "p", "options": {"x": 1.0}}]
    c2 = make_ctx(judge_a=StubProvider(family="anthropic", responses=['{"choice": "zzz"}']))
    assert run("l3.dag", {"judge": JUDGE_A, "nodes": bad_choice}, case, obs, c2).label == "error"


# ---- rag triad ------------------------------------------------------------------------------
def rag_case():
    return EvalCase(
        id="r",
        input="What colour is the sky?",
        context=["The sky is blue on clear days.", "Grass is green."],
    )


def test_rag_faithfulness_is_supported_over_total_claims():
    ctx = make_ctx(
        judge_a=StubProvider(
            family="anthropic",
            responses=[
                '{"claims": ["The sky is blue.", "The sky has three moons.", "It is daytime."]}',
                '{"verdicts": [{"index":1,"supported":true},{"index":2,"supported":false},'
                '{"index":3,"supported":true}]}',
            ],
        )
    )
    res = run(
        "l3.rag_triad",
        {"judge": JUDGE_A, "metrics": ["faithfulness"]},
        rag_case(),
        Observation(output="The sky is blue. The sky has three moons. It is daytime."),
        ctx,
    )
    assert res.score == pytest.approx(2 / 3) and res.label == "fail"  # below default 0.7
    assert res.metadata["component_scores"] == {"faithfulness": pytest.approx(2 / 3)}
    assert [d["supported"] for d in res.metadata["claim_verdicts"]] == [True, False, True]
    ok = run(
        "l3.rag_triad",
        {"judge": JUDGE_A, "metrics": ["faithfulness"], "thresholds": {"faithfulness": 0.6}},
        rag_case(),
        Observation(output="x"),
        make_ctx(
            judge_a=StubProvider(
                family="anthropic",
                responses=[
                    '{"claims": ["a", "b", "c"]}',
                    '{"verdicts": [{"index":1,"supported":true},{"index":2,"supported":false},'
                    '{"index":3,"supported":true}]}',
                ],
            )
        ),
    )
    assert ok.label == "pass"


def test_rag_full_triad_pass_and_component_failures(ctx):
    obs = Observation(output="The sky is blue. It looks that way due to scattering.")
    res = run("l3.rag_triad", {"judge": JUDGE_A}, rag_case(), obs, ctx)
    assert res.label == "pass"
    assert set(res.metadata["component_scores"]) == {
        "faithfulness",
        "answer_relevance",
        "context_relevance",
    }
    ctx2 = make_ctx(
        judge_a=StubProvider(family="anthropic", responses=['{"relevant": [true, false]}'])
    )
    ctxr = run(
        "l3.rag_triad",
        {
            "judge": JUDGE_A,
            "metrics": ["context_relevance"],
            "thresholds": {"context_relevance": 0.6},
        },
        rag_case(),
        obs,
        ctx2,
    )
    assert ctxr.score == 0.5 and ctxr.label == "fail"


def test_rag_needs_context_and_uses_retrieved(ctx):
    nocase = EvalCase(id="n", input="q")
    err = run(
        "l3.rag_triad",
        {"judge": JUDGE_A, "metrics": ["faithfulness"]},
        nocase,
        Observation(output="a claim."),
        ctx,
    )
    assert err.label == "error"
    ok = run(
        "l3.rag_triad",
        {"judge": JUDGE_A, "metrics": ["faithfulness"]},
        nocase,
        Observation(output="a claim.", retrieved=["some doc"]),
        ctx,
    )
    assert ok.label == "pass"
