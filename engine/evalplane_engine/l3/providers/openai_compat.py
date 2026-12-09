"""OpenAI-compatible chat/embeddings API (OpenAI, vLLM, Ollama, LiteLLM, ...)."""

from __future__ import annotations

import os
from typing import Any

import httpx

from .base import Provider, ProviderError, estimate_cost, post_with_retry


def parse_chat_response(data: dict, model: str, prices: tuple[float, float] | None) -> dict:
    try:
        choice = data["choices"][0]
        text = choice["message"].get("content") or ""
    except (KeyError, IndexError, TypeError) as exc:
        raise ProviderError(f"malformed completion response: {str(data)[:200]}") from exc
    u = data.get("usage") or {}
    usage = {
        "input_tokens": u.get("prompt_tokens", 0),
        "output_tokens": u.get("completion_tokens", 0),
    }
    out: dict[str, Any] = {
        "text": text,
        "usage": usage,
        "cost_usd": estimate_cost(model, usage, prices),
    }
    lp = (choice.get("logprobs") or {}).get("content")
    if lp:
        out["logprobs"] = [
            {
                "token": t.get("token", ""),
                "top_logprobs": [
                    {"token": x.get("token", ""), "logprob": x.get("logprob", 0.0)}
                    for x in t.get("top_logprobs", [])
                ],
            }
            for t in lp
        ]
    return out


class OpenAICompatProvider(Provider):
    name = "openai_compat"
    family = "openai"

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str = "gpt-4o-mini",
        embedding_model: str = "text-embedding-3-small",
        family: str | None = None,
        prices: tuple[float, float] | None = None,
        client: httpx.Client | None = None,
        timeout_s: float = 60.0,
        max_retries: int = 4,
    ) -> None:
        self.base_url = (base_url or os.environ.get("OPENAI_COMPAT_BASE_URL", "")).rstrip("/")
        self.api_key = api_key or os.environ.get("OPENAI_COMPAT_API_KEY", "")
        self.model = model
        self.embedding_model = embedding_model
        self.family = family or self.family
        self.prices = prices
        self.max_retries = max_retries
        self.client = client or httpx.Client(timeout=timeout_s)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
        response_format: dict | None = None,
        **extra: Any,
    ) -> dict:
        if not self.base_url:
            raise ProviderError("OPENAI_COMPAT_BASE_URL not configured")
        model = extra.get("model") or self.model
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format:
            body["response_format"] = response_format
        if extra.get("logprobs"):
            body.update({"logprobs": True, "top_logprobs": 10})
        data = post_with_retry(
            self.client,
            f"{self.base_url}/chat/completions",
            headers=self._headers(),
            json=body,
            max_retries=self.max_retries,
        )
        return parse_chat_response(data, model, self.prices)

    def embed(self, texts: list[str], **extra: Any) -> list[list[float]]:
        if not self.base_url:
            raise ProviderError("OPENAI_COMPAT_BASE_URL not configured")
        data = post_with_retry(
            self.client,
            f"{self.base_url}/embeddings",
            headers=self._headers(),
            json={"model": extra.get("model") or self.embedding_model, "input": texts},
            max_retries=self.max_retries,
        )
        return [d["embedding"] for d in sorted(data["data"], key=lambda d: d["index"])]
