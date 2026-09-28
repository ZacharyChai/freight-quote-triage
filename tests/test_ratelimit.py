"""Tests for the shared rate limiter."""

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ratelimit import RateLimiter  # noqa: E402


def test_allows_up_to_the_budget_without_waiting():
    limiter = RateLimiter(rpm=5, window_s=60)
    assert all(limiter.acquire() == 0.0 for _ in range(5))


def test_blocks_once_the_budget_is_spent():
    limiter = RateLimiter(rpm=2, window_s=0.5)
    limiter.acquire()
    limiter.acquire()
    started = time.monotonic()
    waited = limiter.acquire()
    assert waited > 0
    assert time.monotonic() - started >= 0.3


def test_window_slides_so_capacity_returns():
    limiter = RateLimiter(rpm=2, window_s=0.3)
    limiter.acquire()
    limiter.acquire()
    time.sleep(0.35)
    assert limiter.acquire() == 0.0


def test_is_safe_across_threads():
    limiter = RateLimiter(rpm=10, window_s=60)
    grants: list[float] = []
    lock = threading.Lock()

    def worker():
        w = limiter.acquire()
        with lock:
            grants.append(w)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(grants) == 10
    assert all(g == 0.0 for g in grants)


def test_penalise_closes_the_window_for_everyone():
    limiter = RateLimiter(rpm=3, window_s=0.4)
    limiter.penalise(0.4)
    started = time.monotonic()
    limiter.acquire()
    assert time.monotonic() - started > 0.2
