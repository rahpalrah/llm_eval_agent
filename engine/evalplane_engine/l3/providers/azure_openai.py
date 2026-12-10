"""Azure OpenAI (default judge provider). API key or managed identity (azure-identity)."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from .base import RETRY_STATUS, Provider, ProviderError
from .openai_compat import parse_chat_response
from .ratelimit import Limiter, shared_limiter

_SCOPE = "https://cognitiveservices.azure.com/.default"
_REASONING_RE = re.compile(r"^(gpt-5|o\d)", re.IGNORECASE)
_DEFAULT_MAX_COMPLETION = 800
_DEFAULT_MAX_WAIT_S = 180.0


def _env_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        val = int(raw)
    except ValueError as exc:
        raise ProviderError(f"{name} must be an integer, got {raw!r}") from exc
    return val if val > 0 else None


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ProviderError(f"{name} must be a number, got {raw!r}") from exc


def _retry_delay(resp: httpx.Response) -> float | None:
    """Server-requested wait in seconds from retry-after-ms / Retry-After (numeric form)."""
    ms = resp.headers.get("retry-after-ms")
    if ms:
        try:
            return max(0.0, float(ms) / 1000.0)
        except ValueError:
            pass
    ra = resp.headers.get("retry-after")
    if ra:
        try:
            return max(0.0, float(ra))
        except ValueError:
            return None
    return None


def _env_prices(raw: str) -> tuple[float, float] | None:
    """AZURE_OPENAI_PRICE_PER_1M="input,output" USD per 1M tokens. Deployment names (e.g.
    LLM_agent) do not match the built-in model price table, so judge cost would read $0."""
    parts = [x.strip() for x in raw.split(",")]
    if len(parts) != 2:
        return None
    try:
        inp, out = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    return (inp, out) if inp >= 0 and out >= 0 else None


class AzureOpenAIProvider(Provider):
    name = "azure_openai"
    family = "openai"

    def __init__(
        self,
        endpoint: str | None = None,
        api_key: str | None = None,
        api_version: str | None = None,
        deployment: str | None = None,
        embedding_deployment: str | None = None,
        family: str | None = None,
        prices: tuple[float, float] | None = None,
        client: httpx.Client | None = None,
        token_provider: Any = None,
        timeout_s: float = 60.0,
        max_retries: int = 4,
        limiter: Limiter | None = None,
        reasoning_model: bool | None = None,
        max_wait_s: float | None = None,
        max_completion_tokens: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        env = os.environ
        self.endpoint = (endpoint or env.get("AZURE_OPENAI_ENDPOINT", "")).rstrip("/")
        self.api_key = api_key or env.get("AZURE_OPENAI_API_KEY", "")
        self.api_version = api_version or env.get("AZURE_OPENAI_API_VERSION", "2024-10-21")
        self.deployment = deployment or env.get("AZURE_OPENAI_DEFAULT_DEPLOYMENT", "")
        self.embedding_deployment = embedding_deployment or env.get(
            "AZURE_OPENAI_EMBEDDING_DEPLOYMENT", "text-embedding-3-small"
        )
        self.family = family or self.family
        self.prices = prices or _env_prices(env.get("AZURE_OPENAI_PRICE_PER_1M", ""))
        self.max_retries = max_retries
        self.client = client or httpx.Client(timeout=timeout_s)
        self._token_provider = token_provider
        self.max_wait_s = (
            max_wait_s
            if max_wait_s is not None
            else _env_float("AZURE_OPENAI_MAX_WAIT_S", _DEFAULT_MAX_WAIT_S)
        )
        # An explicit setting (arg or env) overrides the per-call max_tokens; else caller/800.
        self.max_completion_tokens = max_completion_tokens or _env_int(
            "AZURE_OPENAI_MAX_COMPLETION_TOKENS"
        )
        self._clock = clock
        self._sleep = sleep
        self.limiter: Limiter = limiter or shared_limiter(
            _env_int("AZURE_OPENAI_RPM"), _env_int("AZURE_OPENAI_TPM"), self.max_wait_s
        )
        mode = env.get("AZURE_OPENAI_REASONING_MODEL", "auto").strip().lower() or "auto"
        if reasoning_model is not None:
            self._reasoning_setting: str | bool = reasoning_model
        elif mode in ("true", "1", "yes"):
            self._reasoning_setting = True
        elif mode in ("false", "0", "no"):
            self._reasoning_setting = False
        else:
            self._reasoning_setting = "auto"
        self.model_name = env.get("AZURE_OPENAI_MODEL", "")
        self._token: tuple[str, float] | None = None

    def _auth_headers(self) -> dict:
        if self.api_key:
            return {"api-key": self.api_key, "Content-Type": "application/json"}
        if self._token_provider is None:
            try:
                from azure.identity import DefaultAzureCredential
            except ImportError as exc:
                raise ProviderError(
                    "no AZURE_OPENAI_API_KEY and azure-identity not installed "
                    "(pip install evalplane-engine[azure])"
                ) from exc
            cred = DefaultAzureCredential()
            self._token_provider = lambda: cred.get_token(_SCOPE)
        if self._token is None or self._token[1] - time.time() < 120:
            tok = self._token_provider()
            self._token = (tok.token, tok.expires_on)
        return {"Authorization": f"Bearer {self._token[0]}", "Content-Type": "application/json"}

    @property
    def _v1(self) -> bool:
        return self.endpoint.lower().endswith("/openai/v1")

    def _is_reasoning(self, deployment: str) -> bool:
        if self._reasoning_setting != "auto":
            return bool(self._reasoning_setting)
        return any(_REASONING_RE.match(n) for n in (deployment, self.model_name) if n)

    def _url(self, deployment: str, op: str) -> str:
        if not self.endpoint:
            raise ProviderError("AZURE_OPENAI_ENDPOINT not configured")
        if not deployment:
            raise ProviderError("no Azure OpenAI deployment given")
        if self._v1:
            return f"{self.endpoint}/{op}"
        return (
            f"{self.endpoint}/openai/deployments/{deployment}/{op}?api-version={self.api_version}"
        )

    def _post(self, url: str, body: dict, tokens_estimate: int) -> dict:
        """POST honouring the limiter, 429 Retry-After headers and the max-wait budget."""
        start = self._clock()
        failures = 0
        last = ""
        while True:
            self.limiter.acquire(tokens_estimate)
            if self._clock() - start > self.max_wait_s:
                raise ProviderError(f"exceeded max wait {self.max_wait_s:.0f}s; last: {last}")
            delay: float | None = None
            try:
                resp = self.client.post(url, headers=self._auth_headers(), json=body)
            except httpx.TransportError as exc:
                last = f"transport error: {exc}"
            else:
                if resp.status_code < 400:
                    return resp.json()
                last = f"HTTP {resp.status_code}: {resp.text[:300]}"
                if resp.status_code not in RETRY_STATUS:
                    raise ProviderError(last)
                delay = _retry_delay(resp)
            if delay is None or resp.status_code != 429:
                # non-429 (or no server hint): bounded attempts with exponential backoff
                failures += 1
                if failures > self.max_retries:
                    raise ProviderError(f"giving up after {failures} attempts: {last}")
                if delay is None:
                    delay = 0.5 * (2 ** (failures - 1))
            elapsed = self._clock() - start
            if elapsed + delay > self.max_wait_s:
                raise ProviderError(
                    f"max wait {self.max_wait_s:.0f}s exceeded (next retry in {delay:.0f}s "
                    f"after {elapsed:.0f}s); last: {last}"
                )
            self._sleep(delay)

    @staticmethod
    def _prompt_chars(messages: list[dict]) -> int:
        return sum(len(str(m.get("content", ""))) for m in messages)

    def complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        response_format: dict | None = None,
        **extra: Any,
    ) -> dict:
        deployment = extra.get("model") or self.deployment
        reasoning = self._is_reasoning(deployment)
        limit = self.max_completion_tokens or max_tokens or _DEFAULT_MAX_COMPLETION
        body: dict[str, Any] = {"messages": messages}
        if self._v1:
            body["model"] = deployment
        if reasoning:
            body["max_completion_tokens"] = limit
        else:
            body["temperature"] = temperature
            body["max_tokens"] = limit
        if response_format:
            body["response_format"] = response_format
        if extra.get("logprobs") and not reasoning:
            body.update({"logprobs": True, "top_logprobs": 10})
        data = self._post(
            self._url(deployment, "chat/completions"),
            body,
            self._prompt_chars(messages) // 4 + limit,
        )
        try:
            choice = data["choices"][0]
            if not (choice["message"].get("content") or "") and (
                choice.get("finish_reason") == "length"
            ):
                raise ProviderError(
                    f"empty completion with finish_reason=length: the {limit}-token completion "
                    "budget was exhausted (reasoning models spend it on hidden reasoning); "
                    "raise AZURE_OPENAI_MAX_COMPLETION_TOKENS"
                )
        except (KeyError, IndexError, TypeError):
            pass  # parse_chat_response reports malformed payloads
        out = parse_chat_response(data, deployment, self.prices)
        if reasoning:
            out["temperature_unsupported"] = True
        return out

    def embed(self, texts: list[str], **extra: Any) -> list[list[float]]:
        deployment = extra.get("model") or self.embedding_deployment
        body: dict[str, Any] = {"input": texts}
        if self._v1:
            body["model"] = deployment
        data = self._post(
            self._url(deployment, "embeddings"),
            body,
            sum(len(t) for t in texts) // 4,
        )
        return [d["embedding"] for d in sorted(data["data"], key=lambda d: d["index"])]
