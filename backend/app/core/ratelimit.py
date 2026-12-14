"""In-process sliding-window rate limiter.

Per-process: with several workers/replicas, either use sticky sessions or swap in a Redis-backed
implementation of the same interface. Daily quotas are enforced separately from the audit log,
which IS shared across processes.

Two ways to use it:
  * hit(key, ...): count every request and refuse once the window is full (per-IP / per-user request rates).
  * blocked(key, ...) before the work, record(key) only when it failed, clear(key) on success: count
    failures only (sign-in attempts per username).
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

MAX_KEYS = 50_000


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        self._max_window_s = 0.0  # longest window seen: a key idle for longer than this holds nothing useful

    def hit(self, key: str, limit: int, window_s: float) -> int | None:
        """Record a hit. Returns None if allowed, else seconds until a slot frees up."""
        now = time.monotonic()
        with self._lock:
            retry = self._retry_after(key, limit, window_s, now)
            if retry is not None:
                return retry
            self._append(key, window_s, now)
            return None

    def blocked(self, key: str, limit: int, window_s: float) -> int | None:
        """Like hit(), but records nothing: None if `key` has fewer than `limit` entries in the window, else
        seconds until the oldest one expires."""
        now = time.monotonic()
        with self._lock:
            return self._retry_after(key, limit, window_s, now)

    def record(self, key: str, window_s: float) -> None:
        """Add one entry for `key` (e.g. a failed sign-in), without any limit check."""
        now = time.monotonic()
        with self._lock:
            self._append(key, window_s, now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    # ------------------------------------------------------------ internals --
    def _retry_after(self, key: str, limit: int, window_s: float, now: float) -> int | None:
        q = self._hits.get(key)
        if not q:
            return None
        while q and q[0] <= now - window_s:
            q.popleft()
        if len(q) >= limit:
            return max(1, int(q[0] + window_s - now) + 1)
        return None

    def _append(self, key: str, window_s: float, now: float) -> None:
        self._max_window_s = max(self._max_window_s, window_s)
        self._hits[key].append(now)
        if len(self._hits) > MAX_KEYS:  # bound memory (e.g. sign-in attempts for many made-up usernames)
            stale = now - self._max_window_s
            for k in [k for k, v in self._hits.items() if not v or v[-1] <= stale]:
                del self._hits[k]
