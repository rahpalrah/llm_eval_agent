"""Postgres job queue: FOR UPDATE SKIP LOCKED, retries with exponential backoff, idempotent cron."""

from __future__ import annotations

import logging
import os
import socket
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from app import db
from app.config import get_settings

log = logging.getLogger("evalplane.jobs")
MAX_ATTEMPTS = 5
LOCK_TIMEOUT_S = 15 * 60
HEARTBEAT_S = 60.0  # default lock refresh period; keep well under LOCK_TIMEOUT_S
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


def finish(job: dict, error: str | None = None, permanent: bool = False) -> None:
    with db.tx() as conn:
        if error is None:
            conn.execute(
                "UPDATE jobs SET status='succeeded', error=NULL, finished_at=now(), "
                "locked_by=NULL, locked_at=NULL WHERE id=%s",
                (job["id"],),
            )
        elif permanent or job["attempts"] >= MAX_ATTEMPTS:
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


def heartbeat_interval() -> float:
    """Seconds between lock refreshes (EVALPLANE_JOB_HEARTBEAT_S, default HEARTBEAT_S)."""
    try:
        value = float(os.environ.get("EVALPLANE_JOB_HEARTBEAT_S", HEARTBEAT_S))
    except ValueError:
        return HEARTBEAT_S
    return value if value > 0 else HEARTBEAT_S


def refresh_lock(job_id, worker: str, conn=None) -> bool:
    """Bump locked_at if this worker still owns the running job. False means the lock is lost."""
    sql = "UPDATE jobs SET locked_at=now() WHERE id=%s AND locked_by=%s AND status='running'"
    if conn is not None:
        return conn.execute(sql, (job_id, worker)).rowcount == 1
    with db.tx() as c:
        return c.execute(sql, (job_id, worker)).rowcount == 1


class Heartbeat:
    """Context manager: a daemon thread refreshes the job's lock while the handler runs.

    The thread uses its own connection (never the pool, so a busy pool cannot starve it) and dies
    with the process, so a crashed worker's job is still reclaimed after LOCK_TIMEOUT_S.
    """

    def __init__(self, job: dict, worker: str, interval_s: float | None = None, refresh=None):
        self.job_id, self.worker = job["id"], worker
        self.interval_s = interval_s if interval_s is not None else heartbeat_interval()
        self._refresh = refresh or self._refresh_own_conn
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name=f"job-heartbeat-{self.job_id}", daemon=True
        )
        self._conn: psycopg.Connection | None = None
        self.lost = False

    def _refresh_own_conn(self, job_id, worker) -> bool:
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(
                get_settings().database_url, autocommit=True, connect_timeout=10
            )
        return refresh_lock(job_id, worker, self._conn)

    def _run(self) -> None:
        try:
            while not self._stop.wait(self.interval_s):
                try:
                    ok = self._refresh(self.job_id, self.worker)
                except Exception:  # noqa: BLE001
                    log.warning(
                        "job %s: heartbeat refresh failed, will retry", self.job_id, exc_info=True
                    )
                    self._drop_conn()
                    continue
                if not ok:
                    self.lost = True
                    log.warning(
                        "job %s is no longer locked by %s (reclaimed by another worker?); "
                        "results are idempotent but the job may run twice",
                        self.job_id,
                        self.worker,
                    )
                    return
        finally:
            self._drop_conn()

    def _drop_conn(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def join_thread(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def __enter__(self) -> Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join(timeout=10)


def process_one(worker: str | None = None) -> bool:
    """Claim and run one job. Returns False when the queue is empty."""
    from app.services import handlers  # noqa: F401  (registers HANDLERS)

    job = claim(worker or worker_id())
    if not job:
        return False
    fn = HANDLERS.get(job["kind"])
    wid = worker or worker_id()
    try:
        if fn is None:
            raise RuntimeError(f"no handler for job kind '{job['kind']}'")
        with Heartbeat(job, wid):
            fn(job)
        finish(job)
    except Exception as exc:  # noqa: BLE001
        log.exception("job %s (%s) failed attempt %s", job["id"], job["kind"], job["attempts"])
        # an error flagged `permanent` (e.g. the spending cap) would only fail again: no retries
        finish(
            job, f"{type(exc).__name__}: {exc}", permanent=bool(getattr(exc, "permanent", False))
        )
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
