"""Error envelope: {"error": {"code", "message", "details"}}."""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("evalplane")

_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    422: "validation_error",
    429: "rate_limited",
}


class ApiError(Exception):
    def __init__(
        self, status: int, code: str, message: str, details=None, headers: dict | None = None
    ):
        self.status, self.code, self.message, self.details, self.headers = (
            status,
            code,
            message,
            details,
            headers,
        )
        super().__init__(message)


def not_found(what: str) -> ApiError:
    return ApiError(404, "not_found", f"{what} not found")


def forbidden(message: str, code: str = "forbidden", details=None) -> ApiError:
    return ApiError(403, code, message, details)


def envelope(
    status: int, code: str, message: str, details=None, headers=None, request_id: str | None = None
):
    headers = dict(headers or {})
    if request_id:
        headers["X-Request-ID"] = request_id
    return JSONResponse(
        {"error": {"code": code, "message": message, "details": details}},
        status_code=status,
        headers=headers,
    )


def install(app: FastAPI) -> None:
    def rid(request: Request):
        return getattr(request.state, "request_id", None)

    @app.exception_handler(ApiError)
    async def _api(request: Request, exc: ApiError):
        return envelope(exc.status, exc.code, exc.message, exc.details, exc.headers, rid(request))

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        return envelope(
            exc.status_code,
            _CODES.get(exc.status_code, "error"),
            str(exc.detail),
            None,
            getattr(exc, "headers", None),
            rid(request),
        )

    @app.exception_handler(RequestValidationError)
    async def _val(request: Request, exc: RequestValidationError):
        details = [
            {"loc": [str(x) for x in e.get("loc", [])], "msg": e.get("msg"), "type": e.get("type")}
            for e in exc.errors()
        ]
        return envelope(
            422, "validation_error", "Request validation failed", details, None, rid(request)
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("unhandled error request_id=%s", rid(request))
        return envelope(500, "internal_error", "Internal server error", None, None, rid(request))
