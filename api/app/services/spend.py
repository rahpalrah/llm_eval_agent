"""Per-project monthly spending cap.

All judge spend lands in `eval_results.cost_usd` (runs, online sampling) or is returned from
calibration and `/v1/evaluate`. `record` adds it to `project_spend` in the same transaction that
stores the results; `check` raises `SpendCapExceeded` (HTTP 402) when a project is at its cap.

The cap lives in `projects.settings.spend_cap_usd_monthly` (absent or null = no cap). Months are
UTC calendar months. Nothing is reserved up front, so spend can overshoot the cap by the work that
was already in flight when the cap was reached (see the README "Spending cap" section).
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from decimal import Decimal

from app import db
from app.config import get_settings
from app.errors import ApiError
from app.services import events

log = logging.getLogger("evalplane.spend")
CAP_KEY = "spend_cap_usd_monthly"
THRESHOLD = Decimal("0.8")
THRESHOLD_EVENT = "spend.threshold"


class SpendCapExceeded(ApiError):
    permanent = True  # a queued job must not be retried: it would only hit the same cap

    def __init__(self, used: float, cap: float, month: date):
        self.used, self.cap, self.month = used, cap, month
        super().__init__(
            402,
            "spend_cap_exceeded",
            f"Monthly spending cap of ${cap:.2f} reached (${used:.2f} used in {month:%Y-%m})",
            {"used": used, "cap": cap, "month": month.isoformat()},
        )


def current_month(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).date().replace(day=1)


def parse_cap(value) -> float | None:
    """A usable cap (a number >= 0) or None. Booleans, strings and negatives are not caps."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    return float(value) if value >= 0 else None


def default_cap() -> float | None:
    """EVALPLANE_DEFAULT_SPEND_CAP_USD, applied to projects at creation (unset = no cap)."""
    return get_settings().default_spend_cap_usd


def status(project_id, month: date | None = None, conn=None) -> dict:
    month = month or current_month()
    row = db.fetchone(
        "SELECT p.settings, COALESCE(s.usd, 0) AS used FROM projects p "
        "LEFT JOIN project_spend s ON s.project_id=p.id AND s.month=%s WHERE p.id=%s",
        (month, project_id),
        conn,
    )
    if not row:
        return {"month": month, "used_usd": 0.0, "cap_usd": None}
    return {
        "month": month,
        "used_usd": float(row["used"]),
        "cap_usd": parse_cap((row["settings"] or {}).get(CAP_KEY)),
    }


def check(project_id, estimate: float = 0.0, conn=None, month: date | None = None) -> None:
    """Raise SpendCapExceeded if the project's month-to-date spend plus `estimate` reaches its cap."""
    s = status(project_id, month, conn)
    cap = s["cap_usd"]
    if cap is None or s["used_usd"] + estimate < cap:
        return
    log.warning(
        "spend_cap_exceeded project=%s used=%.4f cap=%.4f month=%s",
        project_id,
        s["used_usd"],
        cap,
        s["month"],
    )
    raise SpendCapExceeded(s["used_usd"], cap, s["month"])


def record(conn, project_id, usd: float, month: date | None = None) -> None:
    """Add `usd` to the project's spend for `month`, inside the caller's transaction.

    Emits `spend.threshold` once, when this addition takes the current month across 80% of the cap.
    """
    if not usd or usd <= 0:
        return
    month = month or current_month()
    added = Decimal(str(usd))
    row = conn.execute(
        "INSERT INTO project_spend (project_id, month, usd) VALUES (%s,%s,%s) "
        "ON CONFLICT (project_id, month) DO UPDATE "
        "SET usd = project_spend.usd + EXCLUDED.usd, updated_at = now() RETURNING usd",
        (project_id, month, added),
    ).fetchone()
    if month != current_month():
        return
    proj = conn.execute("SELECT settings FROM projects WHERE id=%s", (project_id,)).fetchone()
    cap = parse_cap(((proj or {}).get("settings") or {}).get(CAP_KEY))
    if not cap:
        return
    now_used = Decimal(row["usd"])
    limit = Decimal(str(cap)) * THRESHOLD
    if now_used - added < limit <= now_used:
        events.emit(
            conn,
            project_id,
            THRESHOLD_EVENT,
            {
                "month": month.isoformat(),
                "used_usd": float(now_used),
                "cap_usd": cap,
                "threshold": float(THRESHOLD),
            },
        )
