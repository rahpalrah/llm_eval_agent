"""OTLP traces -> EvalPlane traces. Maps OTel GenAI semconv and OpenInference attributes."""

from __future__ import annotations

import base64
import json
from typing import Any

OPENINFERENCE_KIND = {
    "LLM": "chat",
    "AGENT": "invoke_agent",
    "TOOL": "execute_tool",
    "RETRIEVER": "retrieval",
    "CHAIN": "chain",
    "EMBEDDING": "embeddings",
    "RERANKER": "retrieval",
}
KNOWN_OPS = {
    "invoke_agent",
    "chat",
    "execute_tool",
    "retrieval",
    "text_completion",
    "embeddings",
    "create_agent",
    "generate_content",
}


def any_value(v: dict) -> Any:
    if not isinstance(v, dict):
        return v
    if "stringValue" in v:
        return v["stringValue"]
    if "boolValue" in v:
        return bool(v["boolValue"])
    if "intValue" in v:
        return int(v["intValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "arrayValue" in v:
        return [any_value(x) for x in v["arrayValue"].get("values", [])]
    if "kvlistValue" in v:
        return {
            kv["key"]: any_value(kv.get("value", {})) for kv in v["kvlistValue"].get("values", [])
        }
    if "bytesValue" in v:
        return v["bytesValue"]
    return None


def attrs_to_dict(attrs: list[dict] | None) -> dict:
    return {a["key"]: any_value(a.get("value", {})) for a in (attrs or []) if "key" in a}


def _hex_id(value: str | None, from_proto: bool) -> str:
    if not value:
        return ""
    if from_proto:
        return base64.b64decode(value).hex()
    return value.lower()


def _maybe_json(v: Any) -> Any:
    if isinstance(v, str):
        s = v.strip()
        if s[:1] in "[{":
            try:
                return json.loads(s)
            except ValueError:
                return v
    return v


def _flatten_indexed(attrs: dict, prefix: str) -> list[dict]:
    """llm.input_messages.0.message.role -> [{role, ...}] (OpenInference flattening)."""
    buckets: dict[int, dict] = {}
    for k, v in attrs.items():
        if k.startswith(prefix + "."):
            idx_s, _, rest = k[len(prefix) + 1 :].partition(".")
            if idx_s.isdigit():
                buckets.setdefault(int(idx_s), {})[rest] = v
    return [buckets[i] for i in sorted(buckets)]


def _messages_from(attrs: dict, semconv_key: str, oi_prefix: str) -> list[dict] | None:
    raw = _maybe_json(attrs.get(semconv_key))
    if isinstance(raw, list):
        return [_norm_message(m) for m in raw]
    flat = _flatten_indexed(attrs, oi_prefix)
    if flat:
        return [
            {"role": m.get("message.role", "user"), "content": m.get("message.content", "")}
            for m in flat
        ]
    return None


def _norm_message(m: Any) -> dict:
    if not isinstance(m, dict):
        return {"role": "user", "content": str(m)}
    content = m.get("content")
    if content is None and isinstance(m.get("parts"), list):  # semconv v1.37+ parts form
        content = " ".join(
            str(p.get("content", p.get("text", ""))) for p in m["parts"] if isinstance(p, dict)
        )
    out = {"role": m.get("role", "user"), "content": content if content is not None else ""}
    if m.get("tool_calls"):
        out["tool_calls"] = m["tool_calls"]
    return out


def _last_content(msgs: list[dict] | None, role: str | None = None) -> str | None:
    for m in reversed(msgs or []):
        if role is None or m.get("role") == role:
            c = m.get("content")
            return c if isinstance(c, str) else json.dumps(c)
    return None


def map_span(raw: dict, from_proto: bool = False) -> dict:
    attrs = attrs_to_dict(raw.get("attributes"))
    start, end = int(raw.get("startTimeUnixNano") or 0), int(raw.get("endTimeUnixNano") or 0)
    op = attrs.get("gen_ai.operation.name")
    if op not in KNOWN_OPS:
        oi = attrs.get("openinference.span.kind")
        op = OPENINFERENCE_KIND.get(str(oi).upper()) if oi else (op or None)
    in_msgs = _messages_from(attrs, "gen_ai.input.messages", "llm.input_messages")
    out_msgs = _messages_from(attrs, "gen_ai.output.messages", "llm.output_messages")
    usage = {}
    it = attrs.get("gen_ai.usage.input_tokens", attrs.get("llm.token_count.prompt"))
    ot = attrs.get("gen_ai.usage.output_tokens", attrs.get("llm.token_count.completion"))
    if it is not None:
        usage["input_tokens"] = int(it)
    if ot is not None:
        usage["output_tokens"] = int(ot)
    span = {
        "span_id": _hex_id(raw.get("spanId"), from_proto),
        "parent_span_id": _hex_id(raw.get("parentSpanId"), from_proto) or None,
        "name": raw.get("name", ""),
        "kind": op or "span",
        "start_time_unix_nano": start,
        "end_time_unix_nano": end,
        "latency_ms": round((end - start) / 1e6, 3) if end >= start > 0 else None,
        "status": (raw.get("status") or {}).get("code", 0),
        "model": attrs.get("gen_ai.request.model")
        or attrs.get("gen_ai.response.model")
        or attrs.get("llm.model_name"),
        "usage": usage,
        "attributes": attrs,
    }
    if in_msgs is not None:
        span["input_messages"] = in_msgs
    if out_msgs is not None:
        span["output_messages"] = out_msgs
    if op == "execute_tool":
        name = attrs.get("gen_ai.tool.name") or attrs.get("tool.name") or raw.get("name", "")
        args = _maybe_json(
            attrs.get(
                "gen_ai.tool.call.arguments", attrs.get("tool.parameters", attrs.get("input.value"))
            )
        )
        result = _maybe_json(attrs.get("gen_ai.tool.call.result", attrs.get("output.value")))
        span["tool"] = {
            "name": name,
            "args": args if isinstance(args, dict) else ({} if args is None else {"value": args}),
            "result": result,
        }
    if op == "retrieval":
        docs = _flatten_indexed(attrs, "retrieval.documents")
        retrieved = [str(d.get("document.content", "")) for d in docs]
        raw_docs = _maybe_json(attrs.get("gen_ai.retrieval.documents"))
        if isinstance(raw_docs, list):
            retrieved += [str(d.get("content", d) if isinstance(d, dict) else d) for d in raw_docs]
        span["retrieved"] = retrieved
    if "input.value" in attrs:
        span["input_value"] = _maybe_json(attrs["input.value"])
    if "output.value" in attrs:
        span["output_value"] = _maybe_json(attrs["output.value"])
    return span


def parse_request(body: dict, from_proto: bool = False) -> dict[str, dict]:
    """Returns {trace_id: {"spans": [...], "resource": {...}}} from an ExportTraceServiceRequest dict."""
    traces: dict[str, dict] = {}
    for rs in body.get("resourceSpans", []):
        resource = attrs_to_dict((rs.get("resource") or {}).get("attributes"))
        for ss in rs.get("scopeSpans", rs.get("instrumentationLibrarySpans", [])):
            for raw in ss.get("spans", []):
                tid = _hex_id(raw.get("traceId"), from_proto)
                if not tid:
                    continue
                t = traces.setdefault(tid, {"spans": [], "resource": resource})
                span = map_span(raw, from_proto)
                span["service"] = resource.get("service.name")
                t["spans"].append(span)
    return traces


def build_trace(trace_id: str, spans: list[dict], resource: dict | None = None) -> dict:
    """Derive root span, input/output, attributes (model, usage, tools) from mapped spans."""
    ids = {s["span_id"] for s in spans}
    roots = [s for s in spans if not s.get("parent_span_id") or s["parent_span_id"] not in ids]
    roots.sort(key=lambda s: s.get("start_time_unix_nano") or 0)
    root = roots[0] if roots else (spans[0] if spans else None)
    first_in = next(
        (s for s in [root, *spans] if s and (s.get("input_messages") or "input_value" in s)), None
    )
    last_out = next(
        (
            s
            for s in [root, *reversed(spans)]
            if s and (s.get("output_messages") or "output_value" in s)
        ),
        None,
    )
    t_input = t_output = None
    if first_in:
        t_input = _last_content(first_in.get("input_messages"), "user") or first_in.get(
            "input_value"
        )
        if t_input is None and first_in.get("input_messages"):
            t_input = _last_content(first_in["input_messages"])
    if last_out:
        t_output = _last_content(last_out.get("output_messages")) or last_out.get("output_value")
    usage = {"input_tokens": 0, "output_tokens": 0}
    for s in spans:
        for k in usage:
            usage[k] += int(s.get("usage", {}).get(k, 0) or 0)
    models = sorted({s["model"] for s in spans if s.get("model")})
    tools = [s["tool"] for s in spans if s.get("tool")]
    start = min(
        (s["start_time_unix_nano"] for s in spans if s.get("start_time_unix_nano")), default=0
    )
    end = max((s["end_time_unix_nano"] for s in spans if s.get("end_time_unix_nano")), default=0)
    attrs = {
        "service.name": (resource or {}).get("service.name"),
        "operations": sorted({s["kind"] for s in spans}),
        "models": models,
        "usage": usage,
        "tool_calls": len(tools),
        "span_count": len(spans),
        "latency_ms": round((end - start) / 1e6, 3) if end > start else None,
        "has_error": any(s.get("status") == 2 for s in spans),
    }
    return {
        "trace_id": trace_id,
        "spans": spans,
        "root_span": root,
        "input": t_input,
        "output": t_output,
        "attributes": attrs,
    }


def trace_to_case_obs(trace: dict) -> tuple[dict, dict]:
    """Build (case dict, observation dict) from a stored trace row for online evaluation."""
    spans = trace.get("spans") or []
    ordered = sorted(spans, key=lambda s: s.get("start_time_unix_nano") or 0)
    trajectory = [
        {"tool": s["tool"]["name"], "args": s["tool"]["args"], "result": s["tool"].get("result")}
        for s in ordered
        if s.get("tool")
    ]
    retrieved = [d for s in ordered for d in s.get("retrieved", [])]
    usage = dict((trace.get("attributes") or {}).get("usage") or {})
    lat = (trace.get("attributes") or {}).get("latency_ms")
    if lat is not None:
        usage["latency_ms"] = lat
    usage["steps"] = len(trajectory)
    root = trace.get("root_span") or {}
    case = {
        "id": trace["trace_id"],
        "input": trace.get("input"),
        "reference": None,
        "context": retrieved,
        "metadata": {"source": trace.get("source")},
    }
    obs = {
        "output": trace.get("output"),
        "trajectory": trajectory,
        "retrieved": retrieved,
        "usage": usage,
        "trace_id": trace["trace_id"],
        "span_id": root.get("span_id") or None,
    }
    return case, obs
