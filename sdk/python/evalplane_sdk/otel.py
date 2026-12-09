"""OpenTelemetry helper: ship spans to EvalPlane's OTLP/HTTP endpoint (/v1/otlp/v1/traces).

Install the extra:  pip install "evalplane-sdk[otel]"
"""

from __future__ import annotations

import os
from typing import Any


def otlp_settings(api_url: str | None = None, api_key: str | None = None) -> dict[str, Any]:
    """Pure helper (no OTel import): endpoint, headers and OTEL_EXPORTER_OTLP_* env equivalents."""
    root = (api_url or os.environ.get("EVALPLANE_API_URL") or "http://localhost:8000").rstrip("/")
    key = api_key or os.environ.get("EVALPLANE_API_KEY") or ""
    return {
        "endpoint": f"{root}/v1/otlp/v1/traces",
        "headers": {"Authorization": f"Bearer {key}"},
        "env": {
            "OTEL_EXPORTER_OTLP_ENDPOINT": f"{root}/v1/otlp",
            "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization=Bearer {key}",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
        },
    }


def make_exporter(api_url: str | None = None, api_key: str | None = None, timeout: int = 10):
    """Return an OTLPSpanExporter (HTTP/protobuf) pointed at EvalPlane."""
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    except ImportError as exc:  # pragma: no cover - depends on env
        raise ImportError(
            'OpenTelemetry exporter missing: pip install "evalplane-sdk[otel]"'
        ) from exc
    s = otlp_settings(api_url, api_key)
    return OTLPSpanExporter(endpoint=s["endpoint"], headers=s["headers"], timeout=timeout)


def configure_otel(
    service_name: str,
    api_url: str | None = None,
    api_key: str | None = None,
    *,
    resource_attributes: dict[str, Any] | None = None,
    set_global: bool = True,
):
    """Create a TracerProvider with a BatchSpanProcessor exporting to EvalPlane; returns the provider.

    Instrument your GenAI library separately (e.g. opentelemetry-instrumentation-openai-v2, OpenInference).
    """
    try:
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError as exc:  # pragma: no cover
        raise ImportError('OpenTelemetry SDK missing: pip install "evalplane-sdk[otel]"') from exc
    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name, **(resource_attributes or {})})
    )
    provider.add_span_processor(BatchSpanProcessor(make_exporter(api_url, api_key)))
    if set_global:
        trace.set_tracer_provider(provider)
    return provider
