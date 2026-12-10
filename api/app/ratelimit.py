"""Cluster-wide provider rate limiter backed by Postgres (shared by all API and worker replicas).

Same slot algorithm as the engine's ``InProcessLimiter`` (sliding 60 s window on rpm/tpm, FIFO
reservation) but the window lives in ``provider_ratelimit_reservations`` and is measured with the
database clock, so replicas with skewed clocks agree. Each acquire runs one short transaction
serialised per bucket with ``pg_advisory_xact_lock``: compute the slot, enforce ``max_wait_s``
(raise, reserve nothing), insert the reservation, prune old rows, commit. The sleep happens after
the commit. The engine stays free of any DB dependency: this module only implements its
``Limiter`` protocol (``acquire(tokens_estimate)``).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

import psycopg

log = logging.getLogger("evalplane.ratelimit")

WINDOW_S = 60.0
TABLE = "provider_ratelimit_reservations"


def _provider_error(msg: str) -> Exception:
    from evalplane_engine.l3.providers.base import ProviderError

    return ProviderError(msg)


def compute_slot(
    entries: list[tuple[float, int]],
    tokens: int,
    rpm: int | None,
    tpm: int | None,
) -> float:
    """Slot offset in seconds from "now" (0.0). ``entries`` are (offset, tokens), ascending."""
    t = max(0.0, entries[-1][0]) if entries else 0.0
    # Advance by index, not by re-filtering on t - WINDOW_S: (x + 60) - 60 can round below x,
    # which would keep the oldest entry in the window forever (infinite loop).
    i = 0
    while True:
        while i < len(entries) and entries[i][0] <= t - WINDOW_S:
            i += 1
        window = entries[i:]
        if not window:
            return t
        over_rpm = rpm is not None and len(window) >= rpm
        over_tpm = tpm is not None and sum(e[1] for e in window) + tokens > tpm
        if not (over_rpm or over_tpm):
            return t
        t = max(t, window[0][0] + WINDOW_S)
        i += 1


class PostgresLimiter:
    def __init__(
        self,
        bucket: str,
        rpm: int | None = None,
        tpm: int | None = None,
        *,
        max_wait_s: float | None = None,
        pool: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.bucket = bucket
        self.rpm = rpm
        self.tpm = tpm
        self.max_wait_s = max_wait_s
        self._pool = pool
        self._sleep = sleep

    def _get_pool(self):
        if self._pool is not None:
            return self._pool
        from app import db

        return db.get_pool()

    def reserve(self, tokens_estimate: int) -> float:
        """Reserve a slot and return the seconds to wait before using it."""
        if self.rpm is None and self.tpm is None:
            return 0.0
        with self._get_pool().connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (self.bucket,))
            rows = conn.execute(
                f"SELECT extract(epoch FROM reserved_at - clock_timestamp()) AS off, tokens "
                f"FROM {TABLE} WHERE bucket = %s "
                "AND reserved_at > clock_timestamp() - make_interval(secs => %s) "
                "ORDER BY reserved_at, id",
                (self.bucket, WINDOW_S),
            ).fetchall()
            entries = [(float(_col(r, "off", 0)), int(_col(r, "tokens", 1))) for r in rows]
            t = compute_slot(entries, tokens_estimate, self.rpm, self.tpm)
            wait = max(0.0, t)
            if self.max_wait_s is not None and wait > self.max_wait_s:
                raise _provider_error(
                    f"rate limiter: would wait {wait:.0f}s (> max wait {self.max_wait_s:.0f}s); "
                    "raise AZURE_OPENAI_MAX_WAIT_S or the RPM/TPM quota"
                )
            conn.execute(
                f"INSERT INTO {TABLE} (bucket, reserved_at, tokens) "
                "VALUES (%s, clock_timestamp() + make_interval(secs => %s), %s)",
                (self.bucket, t, tokens_estimate),
            )
            conn.execute(
                f"DELETE FROM {TABLE} WHERE bucket = %s "
                "AND reserved_at <= clock_timestamp() - make_interval(secs => %s)",
                (self.bucket, WINDOW_S),
            )
        return wait

    def acquire(self, tokens_estimate: int) -> None:
        wait = self.reserve(tokens_estimate)
        if wait > 0:
            self._sleep(wait)


def _col(row: Any, name: str, idx: int) -> Any:
    return row[name] if isinstance(row, dict) else row[idx]


class FallbackLimiter:
    """Use the Postgres limiter; if the database is unusable, warn once and use the fallback."""

    def __init__(self, primary: PostgresLimiter, fallback: Any) -> None:
        self.primary = primary
        self.fallback = fallback
        self._warned = False
        self._lock = threading.Lock()

    def acquire(self, tokens_estimate: int) -> None:
        try:
            self.primary.acquire(tokens_estimate)
        except (psycopg.Error, RuntimeError, OSError) as exc:
            with self._lock:
                if not self._warned:
                    self._warned = True
                    log.warning(
                        "cluster rate limiter unavailable (%s); falling back to per-process limit",
                        exc,
                    )
            self.fallback.acquire(tokens_estimate)


def _env_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    try:
        v = int(raw) if raw else None
    except ValueError:
        return None
    return v if v and v > 0 else None


def ratelimit_scope() -> str:
    raw = os.environ.get("AZURE_OPENAI_RATELIMIT_SCOPE", "").strip().lower() or "cluster"
    if raw not in ("cluster", "process"):
        log.warning("unknown AZURE_OPENAI_RATELIMIT_SCOPE=%r; using 'cluster'", raw)
        return "cluster"
    return raw


def azure_bucket() -> str:
    endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT", "").rstrip("/").lower()
    deployment = os.environ.get("AZURE_OPENAI_DEFAULT_DEPLOYMENT", "")
    return f"{endpoint}|{deployment}"


def build_azure_limiter(max_wait_s: float | None) -> Any | None:
    """Limiter for the Azure OpenAI provider, or None to keep the provider's own default.

    ``None`` when scope is ``process``, no RPM/TPM is configured, or no database is configured.
    """
    if ratelimit_scope() == "process":
        return None
    rpm, tpm = _env_int("AZURE_OPENAI_RPM"), _env_int("AZURE_OPENAI_TPM")
    if rpm is None and tpm is None:
        return None
    if not os.environ.get("DATABASE_URL"):
        log.warning("AZURE_OPENAI_RATELIMIT_SCOPE=cluster but DATABASE_URL is unset; per-process")
        return None
    from evalplane_engine.l3.providers.ratelimit import shared_limiter

    return FallbackLimiter(
        PostgresLimiter(azure_bucket(), rpm, tpm, max_wait_s=max_wait_s),
        shared_limiter(rpm, tpm, max_wait_s),
    )
