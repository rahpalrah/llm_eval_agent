"""Azure OpenAI provider: v1/legacy URLs, reasoning params, rate limiting, 429 handling."""

from __future__ import annotations

import json
import threading

import httpx
import pytest

from evalplane_engine.l3.providers import AzureOpenAIProvider, ProviderError
from evalplane_engine.l3.providers.ratelimit import InProcessLimiter

V1 = "https://lavelle-openai-b8fe7c1a.openai.azure.com/openai/v1/"


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def chat_ok(text="hi", finish="stop"):
    return {
        "choices": [{"message": {"content": text}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in (
        "AZURE_OPENAI_ENDPOINT",
        "AZURE_OPENAI_API_KEY",
        "AZURE_OPENAI_DEFAULT_DEPLOYMENT",
        "AZURE_OPENAI_REASONING_MODEL",
        "AZURE_OPENAI_MODEL",
        "AZURE_OPENAI_RPM",
        "AZURE_OPENAI_TPM",
        "AZURE_OPENAI_MAX_WAIT_S",
        "AZURE_OPENAI_MAX_COMPLETION_TOKENS",
        "AZURE_OPENAI_PRICE_PER_1M",
    ):
        monkeypatch.delenv(k, raising=False)


def make(handler, clock=None, **kw):
    clock = clock or FakeClock()
    kw.setdefault("endpoint", V1)
    kw.setdefault("api_key", "k")
    kw.setdefault("deployment", "LLM_agent")
    return AzureOpenAIProvider(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock=clock.now,
        sleep=clock.sleep,
        **kw,
    ), clock


MSG = [{"role": "user", "content": "q"}]


def test_v1_url_shape_no_api_version_model_in_body():
    seen = []

    def handler(req):
        seen.append((str(req.url), req.headers, json.loads(req.content)))
        if req.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})
        return httpx.Response(200, json=chat_ok())

    p, _ = make(handler, embedding_deployment="emb")
    p.complete(MSG)
    p.embed(["x"])
    url, headers, body = seen[0]
    assert url == V1 + "chat/completions" and "api-version" not in url
    assert body["model"] == "LLM_agent" and headers["api-key"] == "k"
    url, _, body = seen[1]
    assert url == V1 + "embeddings" and body["model"] == "emb" and "api-version" not in url


def test_v1_endpoint_without_trailing_slash():
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        return httpx.Response(200, json=chat_ok())

    p, _ = make(handler, endpoint=V1.rstrip("/"))
    p.complete(MSG)
    assert seen["url"] == V1 + "chat/completions"


def test_legacy_url_shape():
    seen = {}

    def handler(req):
        seen["url"], seen["body"] = str(req.url), json.loads(req.content)
        return httpx.Response(200, json=chat_ok())

    p, _ = make(
        handler,
        endpoint="https://x.openai.azure.com",
        deployment="gpt-4o",
        api_version="2024-10-21",
    )
    p.complete(MSG, max_tokens=50)
    assert seen["url"] == (
        "https://x.openai.azure.com/openai/deployments/gpt-4o/chat/completions"
        "?api-version=2024-10-21"
    )
    assert "model" not in seen["body"] and seen["body"]["max_tokens"] == 50


def test_entra_token_bearer_on_v1():
    seen = {}

    class Tok:
        token, expires_on = "tok", 4_102_444_800

    def handler(req):
        seen["h"] = req.headers
        return httpx.Response(200, json=chat_ok())

    p, _ = make(handler, api_key="", token_provider=lambda: Tok())
    p.complete(MSG)
    assert seen["h"]["authorization"] == "Bearer tok" and "api-key" not in seen["h"]


def _capture(**kw):
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json=chat_ok())

    p, _ = make(handler, **kw)
    return p, seen


def test_reasoning_params_auto_by_deployment_name():
    p, seen = _capture(deployment="gpt-5.6-terra")
    out = p.complete(MSG, temperature=0.7, max_tokens=300, logprobs=True)
    b = seen["body"]
    assert b["max_completion_tokens"] == 300
    assert "max_tokens" not in b and "temperature" not in b and "logprobs" not in b
    assert out["temperature_unsupported"] is True


def test_reasoning_auto_by_model_env(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_MODEL", "GPT-5.6-terra")
    p, seen = _capture()  # deployment LLM_agent does not match
    p.complete(MSG)
    assert "max_completion_tokens" in seen["body"] and "temperature" not in seen["body"]


@pytest.mark.parametrize("dep", ["o3-mini", "O1"])
def test_reasoning_o_series(dep):
    p, seen = _capture(deployment=dep)
    p.complete(MSG)
    assert "max_completion_tokens" in seen["body"]


def test_non_reasoning_sends_temperature(monkeypatch):
    p, seen = _capture(deployment="gpt-4o")
    out = p.complete(MSG, temperature=0.3, logprobs=True)
    b = seen["body"]
    assert b["temperature"] == 0.3 and b["max_tokens"] == 800 and b["logprobs"] is True
    assert "temperature_unsupported" not in out


def test_reasoning_env_override(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_REASONING_MODEL", "true")
    p, seen = _capture()
    p.complete(MSG)
    assert "max_completion_tokens" in seen["body"]
    monkeypatch.setenv("AZURE_OPENAI_REASONING_MODEL", "false")
    p, seen = _capture(deployment="gpt-5-x")
    p.complete(MSG)
    assert "max_tokens" in seen["body"] and "temperature" in seen["body"]


def test_max_completion_tokens_env(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_MAX_COMPLETION_TOKENS", "1500")
    p, seen = _capture(deployment="gpt-5")
    p.complete(MSG, max_tokens=800)
    assert seen["body"]["max_completion_tokens"] == 1500


def test_429_retry_after_honoured():
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "42"}, text="slow down")
        if len(calls) == 2:
            return httpx.Response(429, headers={"retry-after-ms": "1500"}, text="slow down")
        return httpx.Response(200, json=chat_ok("done"))

    p, clock = make(handler)
    assert p.complete(MSG)["text"] == "done"
    assert clock.sleeps == [42.0, 1.5]


def test_429_max_wait_exceeded_raises():
    def handler(req):
        return httpx.Response(429, headers={"retry-after": "60"}, text="slow")

    p, clock = make(handler, max_wait_s=100)
    with pytest.raises(ProviderError, match="max wait"):
        p.complete(MSG)
    assert clock.sleeps == [60.0]  # second 60s would pass the 100s budget


def test_max_wait_env(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_MAX_WAIT_S", "5")
    p, _ = make(lambda r: httpx.Response(429, headers={"retry-after": "10"}))
    with pytest.raises(ProviderError):
        p.complete(MSG)


def test_5xx_backoff_bounded():
    p, clock = make(lambda r: httpx.Response(503, text="x"), max_retries=2)
    with pytest.raises(ProviderError, match="giving up"):
        p.complete(MSG)
    assert clock.sleeps == [0.5, 1.0]


def test_empty_content_finish_length_error():
    p, _ = make(lambda r: httpx.Response(200, json=chat_ok("", finish="length")))
    with pytest.raises(ProviderError, match="AZURE_OPENAI_MAX_COMPLETION_TOKENS"):
        p.complete(MSG)


def test_length_with_content_is_ok():
    p, _ = make(lambda r: httpx.Response(200, json=chat_ok("partial", finish="length")))
    assert p.complete(MSG)["text"] == "partial"


def test_limiter_spacing_1_rpm():
    clock = FakeClock()
    lim = InProcessLimiter(rpm=1, clock=clock.now, sleep=clock.sleep)
    start = clock.t
    for _ in range(3):
        lim.acquire(10)
    assert clock.sleeps == [60.0, 60.0]
    assert clock.t - start == 120.0


def test_limiter_tpm_window():
    clock = FakeClock()
    lim = InProcessLimiter(tpm=1000, clock=clock.now, sleep=clock.sleep)
    lim.acquire(600)
    lim.acquire(300)  # fits, no wait
    assert clock.sleeps == []
    lim.acquire(500)  # needs the 600 entry to expire
    assert clock.sleeps == [60.0]
    lim.acquire(5000)  # oversized: allowed once the window is empty, never deadlocks
    assert clock.sleeps[-1] == 60.0


def test_limiter_max_wait_error():
    clock = FakeClock()
    lim = InProcessLimiter(rpm=1, max_wait_s=30, clock=clock.now, sleep=clock.sleep)
    lim.acquire(1)
    with pytest.raises(ProviderError, match="max wait"):
        lim.acquire(1)


def test_limiter_thread_safe_spacing():
    clock = FakeClock()
    lock = threading.Lock()

    def sleep(s):
        with lock:
            clock.sleeps.append(s)

    lim = InProcessLimiter(rpm=1, clock=clock.now, sleep=sleep)
    ts = [threading.Thread(target=lim.acquire, args=(1,)) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(clock.sleeps) == [60.0, 120.0, 180.0]


def test_provider_uses_env_limiter_and_token_estimate(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_RPM", "1")
    monkeypatch.setenv("AZURE_OPENAI_TPM", "1000")
    p, _ = make(lambda r: httpx.Response(200, json=chat_ok()))
    assert isinstance(p.limiter, InProcessLimiter)
    assert (p.limiter.rpm, p.limiter.tpm) == (1, 1000)
    # shared process-wide across instances
    p2, _ = make(lambda r: httpx.Response(200, json=chat_ok()))
    assert p2.limiter is p.limiter


def test_custom_limiter_hook_receives_estimate():
    got = []

    class L:
        def acquire(self, n):
            got.append(n)

    p, _ = make(
        lambda r: httpx.Response(200, json=chat_ok()),
        limiter=L(),
    )
    p.complete([{"role": "user", "content": "x" * 400}], max_tokens=800)
    assert got == [400 // 4 + 800]


def test_geval_on_reasoning_model_uses_samples_and_flags_metadata():
    from conftest import make_ctx

    from evalplane_engine import build
    from evalplane_engine.types import EvalCase, Observation

    scores = iter([5, 3, 4])

    def handler(req):
        body = json.loads(req.content)
        assert "logprobs" not in body and "temperature" not in body
        return httpx.Response(200, json=chat_ok(json.dumps({"score": next(scores)})))

    p, _ = make(handler, deployment="gpt-5.6-terra")
    ev = build(
        {
            "type": "l3.geval",
            "name": "j",
            "params": {
                "judge": {"provider": "az"},
                "criteria": "c",
                "evaluation_steps": ["s"],
                "n_samples": 3,
            },
        }
    )
    res = ev.evaluate(
        EvalCase(id="c", input="q", reference="r"), Observation(output="a"), make_ctx(az=p)
    )
    assert res.label != "error", res.explanation
    assert res.metadata["method"] == "mean_samples"
    assert res.metadata["temperature_unsupported"] is True


def test_deployment_name_has_no_builtin_price():
    p, _ = make(lambda req: httpx.Response(200, json=chat_ok()))
    assert p.complete(MSG)["cost_usd"] == 0.0


def test_price_from_env(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_PRICE_PER_1M", "2.0, 8.0")
    p, _ = make(lambda req: httpx.Response(200, json=chat_ok()))
    # 10 input tokens * $2/1M + 5 output tokens * $8/1M
    assert p.complete(MSG)["cost_usd"] == pytest.approx((10 * 2.0 + 5 * 8.0) / 1_000_000)


@pytest.mark.parametrize("raw", ["", "abc", "1", "1,2,3", "-1,2"])
def test_price_env_invalid_ignored(monkeypatch, raw):
    monkeypatch.setenv("AZURE_OPENAI_PRICE_PER_1M", raw)
    p, _ = make(lambda req: httpx.Response(200, json=chat_ok()))
    assert p.prices is None


def test_limiter_terminates_when_window_shift_rounds_down():
    # (1000.004 + 60) - 60 < 1000.004 in floats; the old loop never let that entry expire.
    clock = FakeClock()
    clock.t = 1000.004
    lim = InProcessLimiter(rpm=1, clock=clock.now, sleep=clock.sleep)
    lim.acquire(1)
    lim.acquire(1)
    lim.acquire(1)
    assert clock.sleeps == [pytest.approx(60.0), pytest.approx(60.0)]
