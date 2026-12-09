from __future__ import annotations

from typing import Any


class EvalPlaneError(Exception):
    """Raised for non-2xx responses. Mirrors the {"error": {code, message, details}} envelope."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: Any = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(f"[{status} {code}] {message}")
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.request_id = request_id


class GateFailed(AssertionError):
    """Raised by assert_gate when a gate decision is not `passed`."""

    def __init__(self, message: str, decision: dict) -> None:
        super().__init__(message)
        self.decision = decision
