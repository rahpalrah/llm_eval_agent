from fastapi import APIRouter

from app import db
from app.errors import ApiError

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("/live", summary="Liveness probe (no auth)")
def live() -> dict:
    return {"status": "ok"}


@router.get("/ready", summary="Readiness probe: database reachable (no auth)")
def ready() -> dict:
    try:
        db.ping()
    except Exception as exc:  # noqa: BLE001
        raise ApiError(503, "not_ready", "Database unavailable") from exc
    return {"status": "ready"}
