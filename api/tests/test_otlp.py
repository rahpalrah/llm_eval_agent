import json

from app.services.otlp_map import trace_to_case_obs

TID = "4bf92f3577b34da6a3ce929d0e0e4736"


def sv(k, v):
    return {"key": k, "value": {"stringValue": v}}


def iv(k, v):
    return {"key": k, "value": {"intValue": str(v)}}


def semconv_request(tid=TID):
    msgs_in = json.dumps([{"role": "user", "content": "Where is order 42?"}])
    msgs_out = json.dumps([{"role": "assistant", "content": "Order 42 ships tomorrow."}])
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": [sv("service.name", "support-agent")]},
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": tid,
                                "spanId": "aaaaaaaaaaaaaaaa",
                                "name": "invoke_agent support",
                                "startTimeUnixNano": "1000000000",
                                "endTimeUnixNano": "3000000000",
                                "attributes": [sv("gen_ai.operation.name", "invoke_agent")],
                            },
                            {
                                "traceId": tid,
                                "spanId": "bbbbbbbbbbbbbbbb",
                                "parentSpanId": "aaaaaaaaaaaaaaaa",
                                "name": "chat gpt-4o",
                                "startTimeUnixNano": "1100000000",
                                "endTimeUnixNano": "2000000000",
                                "attributes": [
                                    sv("gen_ai.operation.name", "chat"),
                                    sv("gen_ai.request.model", "gpt-4o"),
                                    sv("gen_ai.input.messages", msgs_in),
                                    sv("gen_ai.output.messages", msgs_out),
                                    iv("gen_ai.usage.input_tokens", 120),
                                    iv("gen_ai.usage.output_tokens", 30),
                                ],
                            },
                            {
                                "traceId": tid,
                                "spanId": "cccccccccccccccc",
                                "parentSpanId": "aaaaaaaaaaaaaaaa",
                                "name": "execute_tool lookup_order",
                                "startTimeUnixNano": "1200000000",
                                "endTimeUnixNano": "1500000000",
                                "attributes": [
                                    sv("gen_ai.operation.name", "execute_tool"),
                                    sv("gen_ai.tool.name", "lookup_order"),
                                    sv("gen_ai.tool.call.arguments", json.dumps({"order_id": 42})),
                                    sv("gen_ai.tool.call.result", json.dumps({"eta": "tomorrow"})),
                                ],
                            },
                            {
                                "traceId": tid,
                                "spanId": "dddddddddddddddd",
                                "parentSpanId": "aaaaaaaaaaaaaaaa",
                                "name": "retrieval kb",
                                "startTimeUnixNano": "1050000000",
                                "endTimeUnixNano": "1090000000",
                                "attributes": [
                                    sv("gen_ai.operation.name", "retrieval"),
                                    sv(
                                        "gen_ai.retrieval.documents",
                                        json.dumps([{"content": "Shipping policy"}]),
                                    ),
                                ],
                            },
                        ]
                    }
                ],
            }
        ]
    }


def test_otlp_json_semconv_maps_to_trace(proj):
    ing = proj.new_key("ingest")
    r = proj.post("/v1/otlp/v1/traces", semconv_request(), key=ing)
    assert r.status_code == 200 and r.json() == {"partialSuccess": {}}
    t = proj.get(f"/v1/traces/{TID}").json()
    assert (
        t["source"] == "otlp"
        and t["input"] == "Where is order 42?"
        and t["output"] == "Order 42 ships tomorrow."
    )
    kinds = {s["span_id"]: s["kind"] for s in t["spans"]}
    assert set(kinds.values()) == {"invoke_agent", "chat", "execute_tool", "retrieval"}
    assert t["attributes"]["usage"] == {"input_tokens": 120, "output_tokens": 30}
    assert (
        t["attributes"]["models"] == ["gpt-4o"]
        and t["attributes"]["service.name"] == "support-agent"
    )
    assert t["root_span"]["span_id"] == "aaaaaaaaaaaaaaaa" and t["attributes"]["tool_calls"] == 1
    case, obs = trace_to_case_obs({**t, "source": "otlp"})
    assert obs["trajectory"] == [
        {"tool": "lookup_order", "args": {"order_id": 42}, "result": {"eta": "tomorrow"}}
    ]
    assert obs["retrieved"] == ["Shipping policy"] and obs["usage"]["input_tokens"] == 120
    # late spans for the same trace merge, they do not duplicate
    proj.post("/v1/otlp/v1/traces", semconv_request(), key=ing)
    assert len(proj.get(f"/v1/traces/{TID}").json()["spans"]) == 4


def test_otlp_protobuf(proj):
    from google.protobuf.json_format import ParseDict
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
        ExportTraceServiceResponse,
    )

    tid = "0af7651916cd43dd8448eb211c80319c"
    body = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": __import__("base64")
                                .b64encode(bytes.fromhex(tid))
                                .decode(),
                                "spanId": __import__("base64")
                                .b64encode(bytes.fromhex("1111111111111111"))
                                .decode(),
                                "name": "chat",
                                "startTimeUnixNano": "10",
                                "endTimeUnixNano": "2000010",
                                "attributes": [
                                    sv("gen_ai.operation.name", "chat"),
                                    sv(
                                        "gen_ai.input.messages",
                                        json.dumps([{"role": "user", "content": "ping"}]),
                                    ),
                                    sv(
                                        "gen_ai.output.messages",
                                        json.dumps([{"role": "assistant", "content": "pong"}]),
                                    ),
                                ],
                            }
                        ]
                    }
                ]
            }
        ]
    }
    msg = ParseDict(body, ExportTraceServiceRequest())
    r = proj.req(
        "POST",
        "/v1/otlp/v1/traces",
        content=msg.SerializeToString(),
        headers={"Content-Type": "application/x-protobuf"},
    )
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-protobuf")
    ExportTraceServiceResponse().ParseFromString(r.content)
    t = proj.get(f"/v1/traces/{tid}").json()
    assert t["input"] == "ping" and t["output"] == "pong" and t["spans"][0]["kind"] == "chat"


def test_otlp_openinference_attributes(proj):
    tid = "11111111111111111111111111111111"
    req = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": tid,
                                "spanId": "e1e1e1e1e1e1e1e1",
                                "name": "agent",
                                "startTimeUnixNano": "1",
                                "endTimeUnixNano": "9000000",
                                "attributes": [
                                    sv("openinference.span.kind", "AGENT"),
                                    sv("input.value", "book a flight"),
                                    sv("output.value", "booked"),
                                ],
                            },
                            {
                                "traceId": tid,
                                "spanId": "e2e2e2e2e2e2e2e2",
                                "parentSpanId": "e1e1e1e1e1e1e1e1",
                                "name": "llm",
                                "startTimeUnixNano": "2",
                                "endTimeUnixNano": "5000000",
                                "attributes": [
                                    sv("openinference.span.kind", "LLM"),
                                    sv("llm.model_name", "claude"),
                                    iv("llm.token_count.prompt", 10),
                                    iv("llm.token_count.completion", 5),
                                    sv("llm.input_messages.0.message.role", "user"),
                                    sv("llm.input_messages.0.message.content", "book a flight"),
                                ],
                            },
                            {
                                "traceId": tid,
                                "spanId": "e3e3e3e3e3e3e3e3",
                                "parentSpanId": "e1e1e1e1e1e1e1e1",
                                "name": "search",
                                "startTimeUnixNano": "3",
                                "endTimeUnixNano": "4000000",
                                "attributes": [
                                    sv("openinference.span.kind", "TOOL"),
                                    sv("tool.name", "search_flights"),
                                    sv("input.value", json.dumps({"to": "BLR"})),
                                ],
                            },
                        ]
                    }
                ]
            }
        ]
    }
    assert proj.post("/v1/otlp/v1/traces", req, key=proj.new_key("ingest")).status_code == 200
    t = proj.get(f"/v1/traces/{tid}").json()
    assert {s["kind"] for s in t["spans"]} == {"invoke_agent", "chat", "execute_tool"}
    assert (
        t["input"] == "book a flight"
        and t["output"] == "booked"
        and t["attributes"]["usage"]["input_tokens"] == 10
    )
    tool = next(s for s in t["spans"] if s["kind"] == "execute_tool")["tool"]
    assert tool == {"name": "search_flights", "args": {"to": "BLR"}, "result": None}


def test_otlp_errors(proj):
    r = proj.req(
        "POST",
        "/v1/otlp/v1/traces",
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_request"
    r = proj.req("POST", "/v1/otlp/v1/traces", content=b"x", headers={"Content-Type": "text/plain"})
    assert r.status_code == 415
    # annotators may not ingest
    assert (
        proj.post(
            "/v1/otlp/v1/traces", semconv_request(), key=proj.new_key("annotator")
        ).status_code
        == 403
    )
