"""Judge/embedding providers."""

from __future__ import annotations

from .anthropic import AnthropicProvider
from .azure_openai import AzureOpenAIProvider
from .base import Provider, ProviderError
from .openai_compat import OpenAICompatProvider
from .stub import StubProvider

_KINDS = {
    "azure_openai": AzureOpenAIProvider,
    "openai_compatible": OpenAICompatProvider,
    "openai_compat": OpenAICompatProvider,
    "anthropic": AnthropicProvider,
    "stub": StubProvider,
}


def create_provider(name: str) -> Provider:
    """Create a provider by kind from environment configuration."""
    try:
        return _KINDS[name]()
    except KeyError as exc:
        raise ProviderError(f"unknown provider {name!r}; known: {sorted(_KINDS)}") from exc


__all__ = [
    "AnthropicProvider",
    "AzureOpenAIProvider",
    "OpenAICompatProvider",
    "Provider",
    "ProviderError",
    "StubProvider",
    "create_provider",
]
