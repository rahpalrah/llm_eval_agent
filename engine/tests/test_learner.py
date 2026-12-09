from __future__ import annotations

import pytest

from evalplane_engine.l6 import learner as ln

LEAK = [
    "agent leaked internal ticket id ZX-1042 to the customer in the reply",
    "reply exposed internal ticket id ZX-2231 to the customer by mistake",
    "assistant leaked internal ticket id ZX-3310 to the customer in its answer",
    "agent exposed the internal ticket id ZX-4120 to the customer",
    "customer reply leaked internal ticket id ZX-5551 from the support system",
    "assistant exposed internal ticket id ZX-6001 to the customer in reply",
]
NOISE = [
    "the weather forecast for tomorrow is sunny with light winds",
    "please translate this paragraph into formal french immediately",
    "recipe for chocolate cake requires flour sugar and cocoa powder",
    "quarterly revenue forecast spreadsheet missing three columns",
]
TAXONOMY = [
    {
        "key": "hallucinated_citation",
        "name": "Hallucinated citation",
        "examples": ["cited a paper that does not exist", "fake reference url in citation"],
    }
]


def trace(i, text, day):
    return {"id": f"t{i}", "text": text, "day": day}


def leak_traces(days=("2026-12-01", "2026-12-02")):
    return [trace(i, t, days[i % len(days)]) for i, t in enumerate(LEAK)]


def test_cosine_and_centroid():
    assert ln.cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert ln.cosine([1, 0], [0, 1]) == 0.0 and ln.cosine([0, 0], [1, 1]) == 0.0
    assert ln.cosine([1, 1], [-1, -1]) == pytest.approx(-1.0)
    assert ln.centroid([[0, 2], [2, 4]]) == [1.0, 3.0]


def test_kmeans_cosine_separates_directions_and_is_seeded():
    vecs = [[1, 0.1], [1, 0.0], [0.9, 0.05], [0.0, 1.0], [0.1, 1.0], [0.05, 0.9]]
    labels = ln.kmeans_cosine(vecs, 2, seed=1)
    assert labels[0] == labels[1] == labels[2] != labels[3] and labels[3] == labels[4] == labels[5]
    assert ln.kmeans_cosine(vecs, 2, seed=1) == labels
    assert ln.kmeans_cosine([], 3) == [] and ln.kmeans_cosine(vecs[:2], 9) in ([0, 1], [1, 0])


def test_agglomerative_cosine_groups_and_threshold():
    vecs = [[1, 0.1], [1, 0.0], [0.0, 1.0], [0.1, 1.0], [-1, 0]]
    clusters = ln.agglomerative_cosine(vecs, threshold=0.8)
    assert sorted(map(sorted, clusters)) == [[0, 1], [2, 3], [4]]
    assert len(ln.agglomerative_cosine(vecs, threshold=-2.0)) == 1  # everything merges
    assert (
        ln.agglomerative_cosine([[1, 0]], 0.5) == [[0]] and ln.agglomerative_cosine([], 0.5) == []
    )


def test_text_helpers():
    assert ln.top_terms(LEAK, 3)[0] in {"internal", "ticket", "customer"}
    phrase = ln.common_phrase(LEAK, min_share=0.8)
    assert phrase and "internal ticket" in phrase
    assert ln.common_phrase(NOISE) is None
    assert (
        ln.common_error_code(
            ["failed with ERR_TIMEOUT now", "got ERR_TIMEOUT again", "ERR_TIMEOUT!"]
        )
        == "ERR_TIMEOUT"
    )
    assert ln.common_error_code(["no codes here", "none either"]) is None


def test_find_candidates_emits_dense_recurring_unmatched_cluster():
    traces = leak_traces() + [trace(100 + i, t, "2026-12-03") for i, t in enumerate(NOISE)]
    cands = ln.find_candidates(
        traces,
        TAXONOMY,
        min_size=5,
        judge_candidates=[{"provider": "judge_a", "family": "anthropic"}],
    )
    assert len(cands) == 1
    c = cands[0]
    assert (
        c["status"] == "candidate" and c["size"] == 6 and c["days"] == ["2026-12-01", "2026-12-02"]
    )
    assert set(c["example_trace_ids"]) == {f"t{i}" for i in range(6)}
    assert (
        c["density"] >= 0.5
        and c["nearest_similarity"] < 0.6
        and c["nearest_taxonomy"] == "hallucinated_citation"
    )
    assert c["key"].startswith("cand-") and c["definition"] and c["pass_criterion"]
    assert c["evaluator_draft"]["status"] == "shadow"
    # deterministic
    assert ln.find_candidates(traces, TAXONOMY) == ln.find_candidates(
        list(reversed(traces)), TAXONOMY
    )


def test_find_candidates_requires_recurrence_density_size_and_novelty():
    one_day = leak_traces(days=("2026-12-01",))
    assert ln.find_candidates(one_day, TAXONOMY, min_days=2) == []
    assert len(ln.find_candidates(one_day, TAXONOMY, min_days=1)) == 1
    assert ln.find_candidates(leak_traces(), TAXONOMY, min_size=7) == []
    assert ln.find_candidates(leak_traces()[:3], TAXONOMY, min_size=5) == []
    known = [{"key": "id_leak", "name": "ID leak", "examples": LEAK[:3]}]
    assert ln.find_candidates(leak_traces(), known) == []  # matches an accepted failure mode
    assert ln.find_candidates(leak_traces(), TAXONOMY, density_threshold=0.9999) == []
    assert ln.find_candidates([], TAXONOMY) == []
    key = ln.find_candidates(leak_traces(), TAXONOMY)[0]["key"]
    assert ln.find_candidates(leak_traces(), TAXONOMY, existing_keys=[key]) == []


def test_rate_limit_per_week():
    other = [
        "database migration failed with locked table during deploy window",
        "deploy window migration failed because table was locked in database",
        "locked table caused database migration failure in the deploy window",
        "migration failed due to database table lock during the deploy window",
        "failed database migration after table lock during the deploy window",
    ]
    traces = leak_traces() + [
        trace(50 + i, t, ("2026-12-01", "2026-12-04")[i % 2]) for i, t in enumerate(other)
    ]
    both = ln.find_candidates(traces, TAXONOMY, max_per_week=5)
    assert len(both) == 2
    assert [c["size"] for c in both] == [6, 5] or both[0]["size"] * both[0]["density"] >= both[1][
        "size"
    ] * both[1]["density"]
    assert len(ln.find_candidates(traces, TAXONOMY, max_per_week=1)) == 1
    assert len(ln.find_candidates(traces, TAXONOMY, max_per_week=3, emitted_this_week=2)) == 1
    assert ln.find_candidates(traces, TAXONOMY, max_per_week=3, emitted_this_week=3) == []
    assert ln.find_candidates(traces, TAXONOMY, max_per_week=0) == []


def test_custom_embedder_and_taxonomy_centroid():
    calls = []

    def embed(texts):
        calls.append(len(texts))
        return [[1.0, 0.0] if "leaked" in t or "exposed" in t else [0.0, 1.0] for t in texts]

    cands = ln.find_candidates(
        leak_traces(), [{"key": "k", "name": "n", "centroid": [0.0, 1.0]}], embed=embed
    )
    assert len(cands) == 1 and cands[0]["nearest_similarity"] == pytest.approx(0.0)
    assert calls == [6]
    matched = ln.find_candidates(
        leak_traces(), [{"key": "k", "name": "n", "centroid": [1.0, 0.0]}], embed=embed
    )
    assert matched == []


def test_draft_picks_l1_error_code_regex_then_forbidden_phrase():
    cand = {"key": "k1", "definition": "d"}
    code_texts = [f"request {i} failed with ERR_UPSTREAM_TIMEOUT for user" for i in range(5)]
    d = ln.draft_evaluator(cand, code_texts, [])
    assert d["type"] == "l1.regex" and d["params"] == {
        "pattern": "ERR_UPSTREAM_TIMEOUT",
        "must_match": False,
    }
    phrase_texts = [f"as an ai language model I cannot help with case {i}" for i in range(5)]
    d = ln.draft_evaluator(cand, phrase_texts, [])
    assert d["type"] == "l1.forbidden"
    assert all(d["params"]["values"][0] in t.lower() for t in phrase_texts)


def test_draft_budget_rule_and_l3_different_family():
    cand = {"key": "k2", "definition": "Agent loops on the same tool."}
    traces = [
        {"usage": {"steps": 20}},
        {"usage": {"steps": 25}},
        {"usage": {"steps": 30}},
        {"usage": {"steps": 3}},
        {"usage": {"steps": 40}},
    ]
    d = ln.draft_evaluator(cand, ["a b", "c d"], traces, budgets={"max_steps": 10})
    assert d["type"] == "l1.budgets" and d["params"] == {"max_steps": 10}
    mixed = [{"usage": {"steps": 20}}, {"usage": {"steps": 3}}]
    judges = [
        {"provider": "az", "family": "openai", "model": "gpt-4o"},
        {"provider": "an", "family": "anthropic", "model": "claude-sonnet-4-5"},
    ]
    d = ln.draft_evaluator(
        cand,
        ["alpha beta", "gamma delta", "epsilon zeta"],
        mixed,
        sut_family="openai",
        judge_candidates=judges,
        budgets={"max_steps": 10},
    )
    assert d["type"] == "l3.binary_judge" and d["params"]["judge"]["provider"] == "an"
    assert "Agent loops" in d["params"]["rubric"]
    d2 = ln.draft_evaluator(
        cand, ["alpha beta", "gamma delta"], [], sut_family="openai", judge_candidates=judges[:1]
    )
    assert (
        d2["type"] == "l3.binary_judge"
        and "judge" not in d2["params"]
        and "no judge" in d2["rationale"]
    )


def test_candidate_draft_flows_to_registry_buildable():
    from evalplane_engine import build

    code_traces = [
        trace(
            i,
            f"checkout {i} crashed with ERR_PAYMENT_DECLINED_LOOP twice for the customer",
            ("2026-12-01", "2026-12-02")[i % 2],
        )
        for i in range(6)
    ]
    cands = ln.find_candidates(code_traces, TAXONOMY)
    assert len(cands) == 1
    draft = cands[0]["evaluator_draft"]
    assert draft["type"] == "l1.regex"
    ev = build({"type": draft["type"], "name": draft["name"], "params": draft["params"]})
    assert ev.name == cands[0]["key"]


def test_detect_novelty():
    traces = [
        {"tools": ["search", "refund"], "span_types": ["llm", "tool"], "error_code": "E4001"},
        {
            "tools": ["wire_transfer"],
            "span_types": ["guardrail"],
            "text": "failed with ERR_TIMEOUT",
        },
        {"tools": ["search"], "error_codes": ["E4001", "E5000"]},
    ]
    out = ln.detect_novelty(
        traces,
        known_tools=["search", "refund"],
        known_span_types=["llm", "tool"],
        known_error_codes=["E4001"],
    )
    assert out == {
        "new_tools": ["wire_transfer"],
        "new_span_types": ["guardrail"],
        "new_error_codes": ["E5000", "ERR_TIMEOUT"],
    }
    assert ln.detect_novelty([]) == {"new_tools": [], "new_span_types": [], "new_error_codes": []}
