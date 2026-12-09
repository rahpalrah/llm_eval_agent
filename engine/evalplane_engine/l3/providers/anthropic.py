"""Anthropic Messages API provider (no embeddings)."""

from __future__ import annotations

import os
from typing import Any

import httpx

from .base import Provider, ProviderError, estimate_cost, post_with_retry


class AnthropicProvider(Provider):
    name = "anthropic"
    family = "anthropic"

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "claude-sonnet-4-5",
        base_url: str = "https://api.anthropic.com",
        family: str | None = None,
        prices: tuple[float, float] | None = None,
        client: httpx.Client | None = None,
        timeout_s: float = 60.0,
        max_retries: int = 4,
    ) -> None:
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.family = family or self.family
        self.prices = prices
        self.max_retries = max_retries
        self.client = client or httpx.Client(timeout=timeout_s)

    def complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
        response_format: dict | None = None,
        **extra: Any,
    ) -> dict:
        if not self.api_key:
            raise ProviderError("ANTHROPIC_API_KEY not configured")
        model = extra.get("model") or self.model
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        if response_format and response_format.get("type") == "json_object":
            system += "\n\nRespond with a single valid JSON object and nothing else."
        chat = [m for m in messages if m["role"] != "system"]
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": chat,
        }
        if system:
            body["system"] = system
        data = post_with_retry(
            self.client,
            f"{self.base_url}/v1/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json=body,
            max_retries=self.max_retries,
        )
        try:
            text = "".join(b.get("text", "") for b in data["content"] if b.get("type") == "text")
        except (KeyError, TypeError) as exc:
            raise ProviderError(f"malformed response: {str(data)[:200]}") from exc
        u = data.get("usage") or {}
        usage = {
            "input_tokens": u.get("input_tokens", 0),
            "output_tokens": u.get("output_tokens", 0),
        }
        return {"text": text, "usage": usage, "cost_usd": estimate_cost(model, usage, self.prices)}

    def embed(self, texts: list[str], **extra: Any) -> list[list[float]]:
        raise ProviderError("anthropic provider does not support embeddings")
