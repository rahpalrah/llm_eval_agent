"""Deterministic stub provider for tests and offline development."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from typing import Any

from .base import Provider

_TOKEN = re.compile(r"[a-z0-9]+")


def hash_embed(text: str, dim: int = 96) -> list[float]:
    """Deterministic bag-of-words hashing embedding, L2-normalised."""
    vec = [0.0] * dim
    for tok in _TOKEN.findall(text.lower()):
        h = int(hashlib.md5(tok.encode(), usedforsecurity=False).hexdigest(), 16)  # noqa: S324
        vec[h % dim] += 1.0 if (h >> 20) % 2 == 0 else -1.0
        vec[(h >> 8) % dim] += 0.5
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _last_user(messages: list[dict]) -> str:
    return "".join(m["content"] for m in messages if m["role"] == "user")


def default_responder(messages: list[dict]) -> str:
    """Answer task-tagged judge prompts: pass unless the user text contains ``FAIL_ME``."""
    system = " ".join(m["content"] for m in messages if m["role"] == "system")
    user = _last_user(messages)
    bad = "FAIL_ME" in user
    m = re.search(r"\[task:(\w+)\]", system)
    task = m.group(1) if m else "binary"
    if task == "binary":
        return json.dumps(
            {"reasoning": "stub", "auto_fail": False, "verdict": "fail" if bad else "pass"}
        )
    if task == "pairwise":
        return json.dumps({"reasoning": "stub", "winner": "A"})
    if task == "geval":
        return json.dumps({"reasoning": "stub", "score": 2 if bad else 4})
    if task == "geval_steps":
        return json.dumps({"steps": ["Read the output", "Compare against criteria"]})
    if task == "claims":
        sents = [
            s.strip() for s in re.split(r"(?<=[.!?])\s+", user.split("ANSWER:")[-1]) if s.strip()
        ]
        return json.dumps({"claims": sents[:8]})
    if task == "claim_verify":
        n = len(re.findall(r"^\d+\.", user, re.MULTILINE))
        return json.dumps({"verdicts": [{"index": i + 1, "supported": not bad} for i in range(n)]})
    if task == "relevance":
        n = len(re.findall(r"^\d+\.", user, re.MULTILINE))
        return json.dumps({"relevant": [not bad] * n})
    if task == "extract":
        return json.dumps({"value": user[-40:].strip()})
    if task == "dag_binary":
        return json.dumps({"reasoning": "stub", "answer": not bad})
    if task == "dag_multi":
        return json.dumps({"reasoning": "stub", "choice": "high"})
    if task == "simulate":
        return "I need help with my request. ###DONE###"
    return "ok"


class StubProvider(Provider):
    """Scripted or heuristic provider.

    ``rules``: list of ``(substring, response)``; the first rule whose substring occurs in the
    concatenated prompt wins. ``responses``: a queue consumed in order (str or callable).
    Falls back to ``responder`` (default: task-tagged heuristic). Records every call in ``calls``.
    """

    name = "stub"

    def __init__(
        self,
        family: str = "stub",
        rules: list[tuple[str, str]] | None = None,
        responses: list[str] | None = None,
        responder: Callable[[list[dict]], str] | None = None,
        cost_per_call: float = 0.001,
        logprobs: list[dict] | None = None,
    ) -> None:
        self.family = family
        self.rules = rules or []
        self.responses = list(responses or [])
        self.responder = responder or default_responder
        self.cost_per_call = cost_per_call
        self.logprobs = logprobs
        self.calls: list[dict] = []

    def complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
        response_format: dict | None = None,
        **extra: Any,
    ) -> dict:
        self.calls.append({"messages": messages, "temperature": temperature, **extra})
        prompt = "\n".join(m["content"] for m in messages)
        text: str | None = None
        for needle, resp in self.rules:
            if needle in prompt:
                text = resp
                break
        if text is None and self.responses:
            text = self.responses.pop(0)
        if text is None:
            text = self.responder(messages)
        usage = {"input_tokens": max(1, len(prompt) // 4), "output_tokens": max(1, len(text) // 4)}
        out: dict[str, Any] = {"text": text, "usage": usage, "cost_usd": self.cost_per_call}
        if self.logprobs is not None and extra.get("logprobs"):
            out["logprobs"] = self.logprobs
        return out

    def embed(self, texts: list[str], **extra: Any) -> list[list[float]]:
        return [hash_embed(t) for t in texts]
