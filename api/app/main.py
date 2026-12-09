"""EvalPlane API (FastAPI + sync psycopg 3 pool). Handlers are sync and run in the threadpool."""

import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from app import db, errors, migrate
from app.config import get_settings
from app.routers import (
    annotations,
    calibration,
    datasets,
    evaluate,
    evaluators,
    gates,
    health,
    l6,
    online,
    otlp,
    projects,
    runs,
    traces,
)

DESCRIPTION = """Production evaluation platform for LLM applications and agents (L1-L6 cascade).

Auth: `Authorization: Bearer ep_live_...` (roles `admin`, `operator`, `annotator`, `ingest`). Errors use
`{"error": {"code", "message", "details"}}`. Lists are cursor paginated (`?limit=&cursor=` ->
`{"data": [...], "next_cursor": ...}`). Writes accept `Idempotency-Key`. Every response carries `X-Request-ID`."""

TAGS = [
    {"name": n, "description": d}
    for n, d in [
        ("Health", "Liveness and readiness probes (no auth)."),
        ("Projects", "Bootstrap, API keys, secrets, webhooks."),
        ("Traces", "Native trace ingest, listing, feedback."),
        ("OTLP", "OTLP/HTTP trace ingest (GenAI semconv and OpenInference)."),
        ("Datasets", "Versioned, freezable evaluation datasets (sealed holdouts)."),
        ("Evaluators", "Evaluator types, versions, governed promotion."),
        ("Evaluate", "Synchronous evaluation and L1 guardrail mode."),
        ("Runs", "Evaluation runs, observations, export."),
        ("Gates", "CI gate decisions."),
        ("Calibration", "Human labels, judge calibration, bias-corrected rates."),
        ("Annotations", "L5 human annotation queue."),
        ("Online", "Online sampling rules."),
        ("L6", "Recommendations, failure modes, watch items, sealed-holdout audit."),
    ]
]


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        request.state.request_id = rid[:128]
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response


def _op_id(route: APIRoute) -> str:
    return f"{route.tags[0] if route.tags else 'api'}_{route.name}".lower().replace(" ", "_")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if get_settings().auto_migrate:
        migrate.migrate()
    yield
    db.close_pool()


app = FastAPI(
    title="EvalPlane API",
    version="1.0.0",
    description=DESCRIPTION,
    openapi_tags=TAGS,
    lifespan=lifespan,
    generate_unique_id_function=_op_id,
)
app.add_middleware(RequestIdMiddleware)
errors.install(app)

for r in (
    health,
    projects,
    traces,
    otlp,
    datasets,
    evaluators,
    evaluate,
    runs,
    gates,
    calibration,
    annotations,
    online,
    l6,
):
    app.include_router(r.router)

WEB = Path(__file__).parent / "web"
if WEB.is_dir():
    app.mount("/console", StaticFiles(directory=WEB, html=True), name="console")

    @app.get("/", include_in_schema=False)
    def index():
        return RedirectResponse("/console/")


def _custom_openapi() -> dict:
    if app.openapi_schema:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi

    from app.schemas import ErrorEnvelope

    spec = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
        tags=TAGS,
    )
    defs = ErrorEnvelope.model_json_schema(ref_template="#/components/schemas/{model}")
    schemas_ = spec.setdefault("components", {}).setdefault("schemas", {})
    schemas_.update(defs.pop("$defs", {}))
    schemas_["ErrorEnvelope"] = defs
    app.openapi_schema = spec
    return spec


app.openapi = _custom_openapi
