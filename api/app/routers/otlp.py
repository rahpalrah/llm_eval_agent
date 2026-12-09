import gzip
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from app import auth, db
from app.errors import ApiError
from app.routers._util import COMMON_RESPONSES
from app.routers.traces import upsert_traces
from app.services import otlp_map

router = APIRouter(prefix="/v1/otlp", tags=["OTLP"], responses=COMMON_RESPONSES)
MAX_OTLP_BYTES = 16 * 1024 * 1024


@router.post(
    "/v1/traces",
    summary="OTLP/HTTP trace ingest (application/json or application/x-protobuf)",
    description="Accepts ExportTraceServiceRequest. Maps OTel GenAI semconv (`gen_ai.operation.name` "
    "invoke_agent/chat/execute_tool/retrieval, input/output messages, tool name/args, token usage) "
    "and OpenInference attributes into traces. Role `ingest` suffices.",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"type": "object"},
                    "example": {
                        "resourceSpans": [
                            {
                                "resource": {
                                    "attributes": [
                                        {"key": "service.name", "value": {"stringValue": "agent"}}
                                    ]
                                },
                                "scopeSpans": [
                                    {
                                        "spans": [
                                            {
                                                "traceId": "4bf92f3577b34da6a3ce929d0e0e4736",
                                                "spanId": "00f067aa0ba902b7",
                                                "name": "chat gpt-4o",
                                                "startTimeUnixNano": "1",
                                                "endTimeUnixNano": "2000000",
                                                "attributes": [
                                                    {
                                                        "key": "gen_ai.operation.name",
                                                        "value": {"stringValue": "chat"},
                                                    }
                                                ],
                                            }
                                        ]
                                    }
                                ],
                            }
                        ]
                    },
                },
                "application/x-protobuf": {"schema": {"type": "string", "format": "binary"}},
            },
        }
    },
)
async def otlp_traces(request: Request, p: auth.Principal = Depends(auth.INGEST)):
    raw = await request.body()
    if request.headers.get("content-encoding", "").lower() == "gzip":
        try:
            raw = gzip.decompress(raw)
        except OSError as exc:
            raise ApiError(400, "bad_request", "Invalid gzip body") from exc
    if len(raw) > MAX_OTLP_BYTES:
        raise ApiError(413, "payload_too_large", "OTLP payload exceeds 16 MiB")
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    proto = ctype in ("application/x-protobuf", "application/protobuf")
    try:
        if proto:
            from google.protobuf.json_format import MessageToDict
            from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
                ExportTraceServiceRequest,
            )

            msg = ExportTraceServiceRequest()
            msg.ParseFromString(raw)
            body = MessageToDict(msg)
        elif ctype in ("application/json", ""):
            body = json.loads(raw or b"{}")
        else:
            raise ApiError(
                415, "unsupported_media_type", "Use application/json or application/x-protobuf"
            )
        mapped = otlp_map.parse_request(body, from_proto=proto)
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ApiError(400, "bad_request", f"Malformed OTLP payload: {type(exc).__name__}") from exc
    traces = [
        {**otlp_map.build_trace(tid, t["spans"], t["resource"]), "source": "otlp"}
        for tid, t in mapped.items()
    ]
    with db.tx() as conn:
        upsert_traces(conn, p.project_id, traces, merge_spans=True)
        # rebuild derived fields over the merged span set so late-arriving spans refine input/output
        for t in traces:
            row = conn.execute(
                "SELECT spans FROM traces WHERE project_id=%s AND trace_id=%s",
                (p.project_id, t["trace_id"]),
            ).fetchone()
            full = otlp_map.build_trace(
                t["trace_id"], row["spans"], {"service.name": t["attributes"].get("service.name")}
            )
            conn.execute(
                "UPDATE traces SET root_span=%s, input=%s, output=%s, attributes=%s "
                "WHERE project_id=%s AND trace_id=%s",
                (
                    db.J(full["root_span"]),
                    db.J(full["input"]) if full["input"] is not None else None,
                    db.J(full["output"]) if full["output"] is not None else None,
                    db.J(full["attributes"]),
                    p.project_id,
                    t["trace_id"],
                ),
            )
    if proto:
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceResponse,
        )

        return Response(
            ExportTraceServiceResponse().SerializeToString(), media_type="application/x-protobuf"
        )
    return JSONResponse({"partialSuccess": {}})
