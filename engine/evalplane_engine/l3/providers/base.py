"""Provider interface and shared HTTP retry logic."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

RETRY_STATUS = {408, 429, 500, 502, 503, 504}


class ProviderError(RuntimeError):
    pass


# USD per 1M tokens (input, output). Approximate list prices; override via constructor.
DEFAULT_PRICES: dict[str, tuple[float, float]] = {
    "gpt-4o": (2.5, 10.0),
    "gpt-4o-mini": (0.15, 0.6),
    "gpt-4.1": (2.0, 8.0),
    "gpt-4.1-mini": (0.4, 1.6),
    "claude-sonnet": (3.0, 15.0),
    "claude-haiku": (1.0, 5.0),
    "claude-opus": (15.0, 75.0),
}


def estimate_cost(model: str, usage: dict, prices: tuple[float, float] | None = None) -> float:
    if prices is None:
        key = max((k for k in DEFAULT_PRICES if model.lower().startswith(k)), key=len, default="")
        prices = DEFAULT_PRICES.get(key)
    if not prices:
        return 0.0
    return (
        usage.get("input_tokens", 0) * prices[0] + usage.get("output_tokens", 0) * prices[1]
    ) / 1_000_000


def post_with_retry(
    client: httpx.Client,
    url: str,
    *,
    headers: dict,
    json: dict,
    max_retries: int = 4,
    backoff_s: float = 0.5,
    sleep: Callable[[float], None] | None = None,
) -> dict:
    """POST with exponential backoff on 429/5xx and transport errors; honours Retry-After."""
    pause = sleep or time.sleep
    last: str = ""
    for attempt in range(max_retries + 1):
        try:
            resp = client.post(url, headers=headers, json=json)
        except httpx.TransportError as exc:
            last = f"transport error: {exc}"
        else:
            if resp.status_code < 400:
                return resp.json()
            last = f"HTTP {resp.status_code}: {resp.text[:300]}"
            if resp.status_code not in RETRY_STATUS:
                raise ProviderError(last)
            retry_after = resp.headers.get("retry-after")
            if retry_after and retry_after.replace(".", "", 1).isdigit():
                if attempt < max_retries:
                    pause(min(float(retry_after), 30.0))
                continue
        if attempt < max_retries:
            pause(backoff_s * (2**attempt))
    raise ProviderError(f"giving up after {max_retries + 1} attempts: {last}")


class Provider:
    """Interface: ``complete`` and ``embed``. ``family`` drives the judge-diversity rule."""

    name: str = "base"
    family: str = "unknown"

    def complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
        response_format: dict | None = None,
        **extra: Any,
    ) -> dict:
        """Return ``{text, usage:{input_tokens, output_tokens}, cost_usd}`` (+ optional logprobs).

        ``extra`` may carry ``model`` (deployment override) and ``logprobs`` (bool).
        """
        raise NotImplementedError

    def embed(self, texts: list[str], **extra: Any) -> list[list[float]]:
        raise NotImplementedError
