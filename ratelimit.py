"""A shared token bucket, because the free tier meters requests per minute.

The eval runs cases concurrently, so pacing has to be global rather than
per-thread: without it every worker discovers the limit at the same moment and
they all back off together, which wastes the window and produces the ragged
failure pattern of a first run.

Set the budget with TRIAGE_RPM. It should match the provider's published
per-minute quota for the model in use.
"""

from __future__ import annotations

import os
import threading
import time


class RateLimiter:
    """Allow at most ``rpm`` acquisitions in any rolling 60-second window."""

    def __init__(self, rpm: int, window_s: float = 60.0):
        self.rpm = max(1, int(rpm))
        self.window_s = window_s
        self._lock = threading.Lock()
        self._hits: list[float] = []

    def acquire(self) -> float:
        """Block until a request may be sent. Returns seconds spent waiting."""
        waited = 0.0
        while True:
            with self._lock:
                now = time.monotonic()
                cutoff = now - self.window_s
                self._hits = [t for t in self._hits if t > cutoff]
                if len(self._hits) < self.rpm:
                    self._hits.append(now)
                    return waited
                sleep_for = self._hits[0] + self.window_s - now
            sleep_for = max(0.05, min(sleep_for, self.window_s))
            time.sleep(sleep_for)
            waited += sleep_for

    def penalise(self, seconds: float) -> None:
        """Absorb a server-side retry delay into the bucket.

        A 429 means our estimate of the budget was wrong, so charge the whole
        window rather than letting other threads walk straight into the wall.
        """
        with self._lock:
            now = time.monotonic()
            self._hits = [now + max(0.0, seconds - self.window_s)] * self.rpm


_limiter: RateLimiter | None = None
_limiter_lock = threading.Lock()


def limiter() -> RateLimiter:
    global _limiter
    with _limiter_lock:
        if _limiter is None:
            _limiter = RateLimiter(int(os.getenv("TRIAGE_RPM", "5")))
        return _limiter
