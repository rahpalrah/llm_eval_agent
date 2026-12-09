"""Postgres job queue: FOR UPDATE SKIP LOCKED, retries with exponential backoff, idempotent cron."""

from __future__ import annotations

import logging
import os
import socket
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from app import db

log = logging.getLogger("evalplane.jobs")
MAX_ATTEMPTS = 5
LOCK_TIMEOUT_S = 15 * 60
BASE_BACKOFF_S = 5

Handler = Callable[[dict], None]
HANDLERS: dict[str, Handler] = {}


def handler(kind: str):
    def deco(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return deco


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def enqueue(
    conn,
    kind: str,
    payload: dict | None = None,
    project_id: Any = None,
    run_after: datetime | None = None,
    dedupe_key: str | None = None,
) -> str | None:
    """Transactional enqueue (pass the caller's conn). Returns job id, or None if deduped."""
    row = conn.execute(
        "INSERT INTO jobs (project_id, kind, payload, run_after, dedupe_key) "
        "VALUES (%s,%s,%s,COALESCE(%s, now()),%s) ON CONFLICT (dedupe_key) WHERE dedupe_key IS NOT NULL "
        "DO NOTHING RETURNING id",
        (project_id, kind, db.J(payload or {}), run_after, dedupe_key),
    ).fetchone()
    return str(row["id"]) if row else None


def backoff_seconds(attempts: int) -> int:
    return min(BASE_BACKOFF_S * (2 ** max(0, attempts - 1)), 3600)


def claim(worker: str) -> dict | None:
    with db.tx() as conn:
        conn.execute(
            "UPDATE jobs SET status='queued', locked_by=NULL, locked_at=NULL "
            "WHERE status='running' AND locked_at < now() - make_interval(secs => %s)",
            (LOCK_TIMEOUT_S,),
        )
        return conn.execute(
            """UPDATE jobs SET status='running', locked_by=%s, locked_at=now(), attempts=attempts+1
               WHERE id = (SELECT id FROM jobs WHERE status='queued' AND run_after <= now()
                           ORDER BY run_after, created_at FOR UPDATE SKIP LOCKED LIMIT 1)
               RETURNING *""",
            (worker,),
        ).fetchone()


def finish(job: dict, error: str | None = None) -> None:
    with db.tx() as conn:
        if error is None:
            conn.execute(
                "UPDATE jobs SET status='succeeded', error=NULL, finished_at=now(), "
                "locked_by=NULL, locked_at=NULL WHERE id=%s",
                (job["id"],),
            )
        elif job["attempts"] >= MAX_ATTEMPTS:
            conn.execute(
                "UPDATE jobs SET status='failed', error=%s, finished_at=now(), "
                "locked_by=NULL, locked_at=NULL WHERE id=%s",
                (error[:2000], job["id"]),
            )
        else:
            conn.execute(
                "UPDATE jobs SET status='queued', error=%s, locked_by=NULL, locked_at=NULL, "
                "run_after=now() + make_interval(secs => %s) WHERE id=%s",
                (error[:2000], backoff_seconds(job["attempts"]), job["id"]),
            )


def process_one(worker: str | None = None) -> bool:
    """Claim and run one job. Returns False when the queue is empty."""
    from app.services import handlers  # noqa: F401  (registers HANDLERS)

    job = claim(worker or worker_id())
    if not job:
        return False
    fn = HANDLERS.get(job["kind"])
    try:
        if fn is None:
            raise RuntimeError(f"no handler for job kind '{job['kind']}'")
        fn(job)
        finish(job)
    except Exception as exc:  # noqa: BLE001
        log.exception("job %s (%s) failed attempt %s", job["id"], job["kind"], job["attempts"])
        finish(job, f"{type(exc).__name__}: {exc}")
    return True


def process_all(limit: int = 1000, worker: str | None = None) -> int:
    n = 0
    while n < limit and process_one(worker):
        n += 1
    return n


def utcnow() -> datetime:
    return datetime.now(UTC)


def schedule_cron(now: datetime | None = None) -> int:
    """Enqueue due periodic jobs for every project. Idempotent: dedupe_key = kind:project:period."""
    now = now or utcnow()
    day = now.strftime("%Y-%m-%d")
    iso = now.isocalendar()
    week = f"{iso[0]}-W{iso[1]:02d}"
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    plans = [
        ("l6.advisor", day, midnight + timedelta(hours=2)),  # nightly
        ("l6.learner", day, midnight + timedelta(hours=4)),  # daily
        ("l6.watch", week, midnight + timedelta(hours=5)),
    ]  # weekly
    created = 0
    with db.tx() as conn:
        for p in conn.execute("SELECT id FROM projects").fetchall():
            for kind, period, due in plans:
                if enqueue(
                    conn,
                    kind,
                    {"scheduled": True, "period": period},
                    p["id"],
                    run_after=due,
                    dedupe_key=f"{kind}:{p['id']}:{period}",
                ):
                    created += 1
    return created
