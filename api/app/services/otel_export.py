"""Emit gen_ai.evaluation.result events as OTLP/HTTP JSON log records. Best effort: never raises."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable

import httpx

from app.config import get_settings

log = logging.getLogger("evalplane.otel")
EVENT_NAME = "gen_ai.evaluation.result"


def _attr(key: str, value) -> dict:
    if isinstance(value, bool):
        v = {"boolValue": value}
    elif isinstance(value, int):
        v = {"intValue": str(value)}
    elif isinstance(value, float):
        v = {"doubleValue": value}
    else:
        v = {"stringValue": str(value)}
    return {"key": key, "value": v}


def build_record(
    result: dict, trace_id: str | None, span_id: str | None, ts_ns: int | None = None
) -> dict:
    attrs = [
        _attr("event.name", EVENT_NAME),
        _attr("gen_ai.evaluation.name", result["evaluator"]),
        _attr("gen_ai.evaluation.score.label", result["label"]),
    ]
    if result.get("score") is not None:
        attrs.append(_attr("gen_ai.evaluation.score.value", float(result["score"])))
    if result.get("explanation"):
        attrs.append(_attr("gen_ai.evaluation.explanation", result["explanation"][:2000]))
    rec = {
        "timeUnixNano": str(ts_ns or time.time_ns()),
        "severityNumber": 9,
        "severityText": "INFO",
        "body": {"stringValue": EVENT_NAME},
        "attributes": attrs,
    }
    if trace_id:
        rec["traceId"] = trace_id
    if span_id:
        rec["spanId"] = span_id
    return rec


def build_payload(records: Iterable[dict]) -> dict:
    return {
        "resourceLogs": [
            {
                "resource": {"attributes": [_attr("service.name", "evalplane")]},
                "scopeLogs": [
                    {
                        "scope": {"name": "evalplane.evaluation", "version": "1"},
                        "logRecords": list(records),
                    }
                ],
            }
        ]
    }


def _ids(trace_id: str | None, span_id: str | None) -> tuple[str | None, str | None]:
    ok_t = trace_id if trace_id and len(trace_id) == 32 and _hex(trace_id) else None
    ok_s = span_id if span_id and len(span_id) == 16 and _hex(span_id) else None
    return ok_t, (ok_s if ok_t else None)


def _hex(v: str) -> bool:
    try:
        int(v, 16)
        return True
    except ValueError:
        return False


def export_results(
    items: list[tuple[dict, str | None, str | None]], transport: httpx.BaseTransport | None = None
) -> int:
    """items: [(result_dict, trace_id_hex, span_id_hex)]. Returns records sent (0 if disabled/failed)."""
    endpoint = get_settings().otel_endpoint
    if not endpoint or not items:
        return 0
    url = endpoint if endpoint.endswith("/v1/logs") else endpoint + "/v1/logs"
    sent = 0
    try:
        with httpx.Client(timeout=5.0, transport=transport) as client:
            for i in range(0, len(items), 200):
                recs = [build_record(r, *_ids(t, s)) for r, t, s in items[i : i + 200]]
                resp = client.post(url, json=build_payload(recs))
                if resp.status_code < 300:
                    sent += len(recs)
                else:
                    log.warning("otel export rejected: HTTP %s", resp.status_code)
    except Exception as exc:  # noqa: BLE001
        log.warning("otel export failed: %s", exc)
    return sent
