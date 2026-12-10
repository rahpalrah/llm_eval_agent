"""Rate limiting for provider calls: in-process sliding-window limiter + limiter protocol."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Protocol

from .base import ProviderError

_WINDOW_S = 60.0


class Limiter(Protocol):
    """Cross-process hook: anything with ``acquire(tokens_estimate)`` that blocks until allowed.

    Implementations should raise ``ProviderError`` if they cannot grant a slot in reasonable time.
    """

    def acquire(self, tokens_estimate: int) -> None: ...


class NullLimiter:
    def acquire(self, tokens_estimate: int) -> None:  # noqa: ARG002
        return None


class InProcessLimiter:
    """Thread-safe sliding 60 s window limiter on requests (rpm) and tokens (tpm).

    Slots are reserved FIFO under a lock and slept for outside it, so concurrent threads queue
    fairly. ``None`` disables a dimension. A single request larger than ``tpm`` is allowed once the
    window is empty (it could never fit otherwise). If the wait for a slot exceeds ``max_wait_s``
    a ``ProviderError`` is raised and nothing is reserved.
    """

    def __init__(
        self,
        rpm: int | None = None,
        tpm: int | None = None,
        *,
        max_wait_s: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.rpm = rpm
        self.tpm = tpm
        self.max_wait_s = max_wait_s
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._entries: list[tuple[float, int]] = []  # (reserved_time, tokens), non-decreasing

    def _slot(self, now: float, tokens: int) -> float:
        entries = self._entries
        t = max(now, entries[-1][0]) if entries else now
        # Advance by index: (x + 60) - 60 can round below x and pin the oldest entry forever.
        i = 0
        while True:
            while i < len(entries) and entries[i][0] <= t - _WINDOW_S:
                i += 1
            window = entries[i:]
            if not window:
                return t
            over_rpm = self.rpm is not None and len(window) >= self.rpm
            over_tpm = self.tpm is not None and sum(e[1] for e in window) + tokens > self.tpm
            if not (over_rpm or over_tpm):
                return t
            t = max(t, window[0][0] + _WINDOW_S)
            i += 1

    def acquire(self, tokens_estimate: int) -> None:
        if self.rpm is None and self.tpm is None:
            return
        with self._lock:
            now = self._clock()
            t = self._slot(now, tokens_estimate)
            wait = max(0.0, t - now)
            if self.max_wait_s is not None and wait > self.max_wait_s:
                raise ProviderError(
                    f"rate limiter: would wait {wait:.0f}s (> max wait {self.max_wait_s:.0f}s); "
                    "raise AZURE_OPENAI_MAX_WAIT_S or the RPM/TPM quota"
                )
            self._entries.append((t, tokens_estimate))
            self._entries = [e for e in self._entries if e[0] > t - _WINDOW_S]
        if wait > 0:
            self._sleep(wait)


_shared: dict[tuple, InProcessLimiter] = {}
_shared_lock = threading.Lock()


def shared_limiter(
    rpm: int | None, tpm: int | None, max_wait_s: float | None
) -> InProcessLimiter | NullLimiter:
    """Process-wide limiter for a given (rpm, tpm, max_wait) configuration."""
    if rpm is None and tpm is None:
        return NullLimiter()
    key = (rpm, tpm, max_wait_s)
    with _shared_lock:
        if key not in _shared:
            _shared[key] = InProcessLimiter(rpm, tpm, max_wait_s=max_wait_s)
        return _shared[key]
