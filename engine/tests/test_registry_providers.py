from __future__ import annotations

import json

import httpx
import jsonschema
import pytest
from conftest import make_ctx

from evalplane_engine import build, list_types
from evalplane_engine.l3.providers import (
    AnthropicProvider,
    AzureOpenAIProvider,
    OpenAICompatProvider,
    ProviderError,
    StubProvider,
    create_provider,
)
from evalplane_engine.l3.providers.base import post_with_retry
from evalplane_engine.registry import InvalidParams, UnknownEvaluatorType
from evalplane_engine.types import EvalCase, EvalContext, Observation, ProviderRegistry

JUDGE = {"provider": "judge_a"}
EMB = {"provider": "embedder"}

# minimal valid params for every registered evaluator type
MINIMAL: dict[str, dict] = {
    "l1.exact_match": {"expected": "Paris"},
    "l1.regex": {"pattern": "Paris"},
    "l1.json_schema": {"schema": {"type": "string"}},
    "l1.contains": {"values": ["Paris"]},
    "l1.forbidden": {"values": ["Berlin"]},
    "l1.pii": {},
    "l1.tool_args": {"expected_calls": [{"tool": "t", "args": {"id": 1}}]},
    "l1.budgets": {"max_tokens": 100},
    "l1.exec_python": {"tests": "pass"},
    "l2.embedding_similarity": {"embedder": EMB},
    "l2.bertscore_lite": {"embedder": EMB},
    "l2.ir_metrics": {},
    "l2.paraphrase_consistency": {"embedder": EMB},
    "l3.binary_judge": {"judge": JUDGE, "rubric": "r"},
    "l3.pairwise_swap": {"judge": JUDGE, "criteria": "c"},
    "l3.geval": {"judge": JUDGE, "criteria": "c", "evaluation_steps": ["s"], "n_samples": 1},
    "l3.jury": {"judges": [{"provider": "judge_a"}, {"provider": "judge_b"}], "rubric": "r"},
    "l3.dag": {"judge": JUDGE, "nodes": [{"id": "b", "type": "binary", "prompt": "ok?"}]},
    "l3.rag_triad": {"judge": JUDGE},
    "l4.outcome_state": {"expected": {"a": 1}},
    "l4.trajectory": {"expected": [{"tool": "t"}]},
    "l4.passk": {"k": 1},
    "l4.multiturn": {"max_turns": 3},
    "l4.redteam": {"attack_patterns": ["zzz"]},
}


def test_every_type_is_registered_with_schema_and_description():
    types = list_types()
    names = {t["type"] for t in types}
    assert names == set(MINIMAL), names ^ set(MINIMAL)
    layers = {t["type"]: t["layer"] for t in types}
    assert {k[:2].upper() for k in names} == {"L1", "L2", "L3", "L4"}
    for t in types:
        jsonschema.Draft202012Validator.check_schema(t["params_schema"])
        assert t["description"].strip() and layers[t["type"]] == t["type"][:2].upper()
        assert set(t) == {"type", "layer", "params_schema", "description"}


def test_every_type_builds_and_never_raises():
    ctx = make_ctx(
        judge_a=StubProvider(family="anthropic"),
        judge_b=StubProvider(family="openai"),
        embedder=StubProvider(family="openai"),
    )
    case = EvalCase(
        id="c",
        input="q",
        reference=["d1"],
        context=["Paris is in France."],
        metadata={"baseline_output": "b"},
    )
    obs = Observation(
        output="Paris",
        trajectory=[{"tool": "t", "args": {"id": 1}}],
        retrieved=["d1"],
        final_state={"a": 1},
        usage={"input_tokens": 5},
    )
    for type_, params in MINIMAL.items():
        ev = build({"type": type_, "name": f"n-{type_}", "params": params})
        res = ev.evaluate(case, obs, ctx)
        assert res.label in {"pass", "fail", "error", "skip"}, type_
        assert res.evaluator == f"n-{type_}" and res.layer == type_[:2].upper()
        assert res.evaluator_version == "1"
        assert res.latency_ms >= 0
        if res.layer == "L2":
            assert res.gating is False


class Exploding:
    family = "x"

    def complete(self, *a, **k):
        raise RuntimeError("boom")

    embed = complete


def test_evaluators_never_raise_on_provider_or_input_failures(case):
    ctx = make_ctx(judge_a=Exploding(), embedder=Exploding())
    for type_ in ("l3.binary_judge", "l3.geval", "l3.rag_triad", "l2.embedding_similarity"):
        res = build({"type": type_, "params": MINIMAL[type_]}).evaluate(
            case, Observation(output="o"), ctx
        )
        assert res.label == "error" and "boom" in res.explanation
    weird = Observation(output=object(), trajectory="not a list")  # type: ignore[arg-type]
    for type_, params in MINIMAL.items():
        res = build({"type": type_, "params": params}).evaluate(case, weird, ctx)
        assert res.label in {"pass", "fail", "error", "skip"}


def test_l2_gating_cannot_be_forced_on():
    ev = build({"type": "l2.ir_metrics", "gating": True, "params": {}})
    assert ev.gating is False
    l1 = build({"type": "l1.pii", "gating": False, "params": {}})
    assert l1.gating is False
    assert build({"type": "l1.pii", "params": {}}).gating is True


def test_build_validation_errors():
    with pytest.raises(UnknownEvaluatorType):
        build({"type": "l9.nothing"})
    with pytest.raises(InvalidParams):
        build({"type": "l1.regex", "params": {}})  # missing pattern
    with pytest.raises(InvalidParams):
        build({"type": "l1.regex", "params": {"pattern": "x", "bogus": 1}})
    ev = build({"type": "l1.regex", "params": {"pattern": "x"}, "version": 4})
    assert ev.name == "l1.regex" and ev.version == "4"
    assert (
        ev.deterministic is True
        and build({"type": "l3.binary_judge", "params": MINIMAL["l3.binary_judge"]}).deterministic
        is False
    )


def test_provider_registry_lazy_factory():
    reg = ProviderRegistry()
    assert isinstance(reg.get("stub"), StubProvider)
    assert reg.get("stub") is reg.get("stub")
    with pytest.raises(ProviderError):
        reg.get("nope")
    assert isinstance(create_provider("azure_openai"), AzureOpenAIProvider)
    assert EvalContext(providers=reg).rng_seed == 0


# ---- stub provider --------------------------------------------------------------------------
def test_stub_is_deterministic_and_scripted():
    s = StubProvider(rules=[("needle", "rule hit")], responses=["queued"])
    msgs = [{"role": "user", "content": "find the needle"}]
    assert s.complete(msgs)["text"] == "rule hit"
    assert s.complete([{"role": "user", "content": "x"}])["text"] == "queued"
    assert s.embed(["a b c"]) == s.embed(["a b c"])
    out = s.complete([{"role": "user", "content": "x"}])
    assert set(out) == {"text", "usage", "cost_usd"} and out["usage"]["input_tokens"] >= 1


# ---- http providers (MockTransport, no network) ---------------------------------------------
def mock_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def chat_ok(text="hi"):
    return {
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


def test_azure_openai_api_key_request_shape(monkeypatch):
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["headers"], seen["body"] = (
            str(req.url),
            req.headers,
            json.loads(req.content),
        )
        return httpx.Response(200, json=chat_ok("verdict"))

    p = AzureOpenAIProvider(
        endpoint="https://x.openai.azure.com/",
        api_key="k",
        api_version="2024-10-21",
        deployment="gpt-4o",
        client=mock_client(handler),
        prices=(1.0, 2.0),
    )
    out = p.complete(
        [{"role": "user", "content": "q"}], max_tokens=50, response_format={"type": "json_object"}
    )
    assert seen["url"] == (
        "https://x.openai.azure.com/openai/deployments/gpt-4o/chat/completions"
        "?api-version=2024-10-21"
    )
    assert seen["headers"]["api-key"] == "k" and "authorization" not in seen["headers"]
    assert (
        seen["body"]["response_format"] == {"type": "json_object"}
        and seen["body"]["max_tokens"] == 50
    )
    assert out["text"] == "verdict" and out["usage"] == {"input_tokens": 10, "output_tokens": 5}
    assert out["cost_usd"] == pytest.approx((10 * 1.0 + 5 * 2.0) / 1e6)
    p.complete([{"role": "user", "content": "q"}], model="other-dep")
    assert "/deployments/other-dep/" in seen["url"]


def test_azure_env_and_managed_identity(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://env.openai.azure.com")
    monkeypatch.setenv("AZURE_OPENAI_API_VERSION", "2099-01-01")
    monkeypatch.setenv("AZURE_OPENAI_DEFAULT_DEPLOYMENT", "dep")
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    seen = {}

    class Tok:
        token, expires_on = "tok123", 4_102_444_800

    def handler(req):
        seen["h"], seen["url"] = req.headers, str(req.url)
        return httpx.Response(200, json=chat_ok())

    p = AzureOpenAIProvider(client=mock_client(handler), token_provider=lambda: Tok())
    p.complete([{"role": "user", "content": "q"}])
    assert seen["h"]["authorization"] == "Bearer tok123" and "api-key" not in seen["h"]
    assert seen["url"].startswith("https://env.openai.azure.com/openai/deployments/dep/")
    assert seen["url"].endswith("api-version=2099-01-01")


def test_azure_without_credentials_or_endpoint_errors(monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    with pytest.raises(ProviderError):
        AzureOpenAIProvider(deployment="d", api_key="k").complete(
            [{"role": "user", "content": "q"}]
        )


def test_retry_on_429_and_5xx_with_backoff(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("evalplane_engine.l3.providers.base.time.sleep", sleeps.append)
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "2"}, text="slow down")
        if calls["n"] == 2:
            return httpx.Response(503, text="down")
        return httpx.Response(200, json=chat_ok("fine"))

    p = OpenAICompatProvider(base_url="http://x/v1", api_key="k", client=mock_client(handler))
    assert p.complete([{"role": "user", "content": "q"}])["text"] == "fine"
    assert calls["n"] == 3 and sleeps == [2.0, 1.0]  # retry-after honoured, then 0.5 * 2**1


def test_no_retry_on_4xx_and_gives_up_after_max(monkeypatch):
    monkeypatch.setattr("evalplane_engine.l3.providers.base.time.sleep", lambda s: None)
    n = {"c": 0}

    def bad_request(req):
        n["c"] += 1
        return httpx.Response(400, text="bad")

    with pytest.raises(ProviderError, match="400"):
        post_with_retry(mock_client(bad_request), "http://x", headers={}, json={})
    assert n["c"] == 1
    n["c"] = 0

    def always_500(req):
        n["c"] += 1
        return httpx.Response(500, text="err")

    with pytest.raises(ProviderError, match="giving up"):
        post_with_retry(mock_client(always_500), "http://x", headers={}, json={}, max_retries=2)
    assert n["c"] == 3


def test_openai_compat_embeddings_and_logprobs():
    def handler(req):
        body = json.loads(req.content)
        if req.url.path.endswith("/embeddings"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": 1, "embedding": [0.0, 1.0]},
                        {"index": 0, "embedding": [1.0, 0.0]},
                    ]
                },
            )
        assert body["logprobs"] is True and body["top_logprobs"] == 10
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": '{"score": 4}'},
                        "logprobs": {
                            "content": [
                                {"token": "4", "top_logprobs": [{"token": "4", "logprob": -0.1}]}
                            ]
                        },
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    p = OpenAICompatProvider(base_url="http://x/v1", client=mock_client(handler))
    assert p.embed(["a", "b"]) == [[1.0, 0.0], [0.0, 1.0]]  # reordered by index
    out = p.complete([{"role": "user", "content": "q"}], logprobs=True)
    assert out["logprobs"][0]["top_logprobs"][0] == {"token": "4", "logprob": -0.1}
    with pytest.raises(ProviderError):
        OpenAICompatProvider(base_url="", client=mock_client(handler)).complete([])


def test_anthropic_request_shape():
    seen = {}

    def handler(req):
        seen["h"], seen["b"] = req.headers, json.loads(req.content)
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "ok"}],
                "usage": {"input_tokens": 7, "output_tokens": 3},
            },
        )

    p = AnthropicProvider(api_key="ak", model="claude-sonnet-4-5", client=mock_client(handler))
    out = p.complete(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "q"}],
        response_format={"type": "json_object"},
    )
    assert seen["h"]["x-api-key"] == "ak" and seen["h"]["anthropic-version"] == "2023-06-01"
    assert seen["b"]["system"].startswith("sys") and "JSON" in seen["b"]["system"]
    assert seen["b"]["messages"] == [{"role": "user", "content": "q"}]
    assert out["text"] == "ok" and out["usage"] == {"input_tokens": 7, "output_tokens": 3}
    assert out["cost_usd"] > 0 and p.family == "anthropic"
    with pytest.raises(ProviderError):
        p.embed(["x"])
