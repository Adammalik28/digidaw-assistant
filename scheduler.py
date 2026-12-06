"""Central monotonic scheduler & shared TTL snapshot cache for Digidaw background loops.

Replaces ~12 scattered ``while True: time.sleep(...)`` daemon threads with:
  1. ``digidaw-scheduler`` — a single monotonic min-heap timer loop for fast local ticks.
  2. ``digidaw-io`` — a single deduplicated background worker for network/DBus/subprocess jobs
     so a slow HTTP or CLI call never delays sub-second local ticks (e.g. ``screen_context``).

Under unit tests (``SDL_AUDIODRIVER=dummy``), jobs register cleanly without spawning background
threads unless ``start(force=True)`` is called, and ``tick()`` drives due jobs deterministically.
"""

from __future__ import annotations

import heapq
import os
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(order=True)
class _Job:
    due: float
    seq: int
    name: str = field(compare=False)
    interval: float | None = field(compare=False)   # None = one-shot
    fn: Callable[[], Any] = field(compare=False)
    async_io: bool = field(compare=False, default=False)
    lane: str = field(compare=False, default="io")
    cancelled: bool = field(compare=False, default=False)
    runs: int = field(compare=False, default=0)
    last_run: float = field(compare=False, default=0.0)
    last_error: str = field(compare=False, default="")
    consecutive_errors: int = field(compare=False, default=0)
    backoff_until: float = field(compare=False, default=0.0)


_lock = threading.RLock()
_wake = threading.Condition(_lock)
_heap: list[_Job] = []
_by_name: dict[str, _Job] = {}
_seq = 0
_started = False
_IO_WORKERS = 3
_io_started = False
_fast_started = False
_io_queue: queue.SimpleQueue[_Job] = queue.SimpleQueue()
_fast_queue: queue.SimpleQueue[_Job] = queue.SimpleQueue()
_in_flight: set[str] = set()

_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, Any]] = {}


def _under_test() -> bool:
    return os.environ.get("SDL_AUDIODRIVER") == "dummy"


def _next_seq() -> int:
    global _seq
    _seq += 1
    return _seq


def every(
    name: str,
    interval: float,
    fn: Callable[[], Any],
    *,
    initial_delay: float | None = None,
    async_io: bool = False,
    lane: str = "io",
) -> None:
    """Register (or replace) a recurring job every ``interval`` seconds.
    lane: 'fast' for latency-sensitive local system probes (thermal/fan, MPRIS); 'io' for network/heavy jobs."""
    interval = max(0.05, float(interval))
    delay = interval if initial_delay is None else max(0.0, float(initial_delay))
    now = time.monotonic()
    with _lock:
        old = _by_name.get(name)
        if old is not None:
            old.cancelled = True
        job = _Job(
            due=now + delay,
            seq=_next_seq(),
            name=name,
            interval=interval,
            fn=fn,
            async_io=async_io,
            lane="fast" if lane == "fast" else "io",
        )
        _by_name[name] = job
        heapq.heappush(_heap, job)
        _wake.notify_all()
    if not _under_test():
        start()


def once(
    name: str,
    delay: float,
    fn: Callable[[], Any],
    *,
    async_io: bool = False,
    lane: str = "io",
) -> None:
    """Register (or replace) a one-shot job firing after ``delay`` seconds."""
    delay = max(0.0, float(delay))
    now = time.monotonic()
    with _lock:
        old = _by_name.get(name)
        if old is not None:
            old.cancelled = True
        job = _Job(
            due=now + delay,
            seq=_next_seq(),
            name=name,
            interval=None,
            fn=fn,
            async_io=async_io,
            lane="fast" if lane == "fast" else "io",
        )
        _by_name[name] = job
        heapq.heappush(_heap, job)
        _wake.notify_all()
    if not _under_test():
        start()


def cancel(name: str) -> bool:
    """Cancel a scheduled job by name."""
    with _lock:
        job = _by_name.pop(name, None)
        if job is None:
            return False
        job.cancelled = True
        _wake.notify_all()
        return True


def _run_job(job: _Job) -> None:
    try:
        job.fn()
        job.last_error = ""
        job.consecutive_errors = 0
        job.backoff_until = 0.0
    except Exception as e:
        job.last_error = f"{type(e).__name__}: {e}"
        job.consecutive_errors += 1
        if job.consecutive_errors <= 3 or job.consecutive_errors % 10 == 0:
            print(f"[scheduler:{job.name}] {e}")
        # Circuit-breaker exponential backoff for repeatedly failing recurring jobs (prevents log floods & CPU spin)
        if job.interval is not None and job.consecutive_errors >= 3:
            extra = min(300.0, job.interval * (2 ** min(job.consecutive_errors - 2, 5)))
            with _lock:
                target = time.monotonic() + extra
                job.backoff_until = target
                if not job.cancelled and job.due < target:
                    job.due = target
                    heapq.heapify(_heap)
                    _wake.notify_all()
    finally:
        job.runs += 1
        job.last_run = time.monotonic()


def _worker_loop(q: queue.SimpleQueue[_Job]) -> None:
    while True:
        job = q.get()
        try:
            if not job.cancelled:
                _run_job(job)
        finally:
            with _lock:
                _in_flight.discard(job.name)


def _ensure_io_worker(lane: str = "io") -> None:
    global _io_started, _fast_started
    if lane == "fast":
        with _lock:
            if _fast_started:
                return
            _fast_started = True
        threading.Thread(target=_worker_loop, args=(_fast_queue,), daemon=True, name="digidaw-io-fast").start()
        return
    with _lock:
        if _io_started:
            return
        _io_started = True
    for idx in range(1, _IO_WORKERS + 1):
        threading.Thread(target=_worker_loop, args=(_io_queue,), daemon=True, name=f"digidaw-io-{idx}").start()


def tick(now: float | None = None, *, sync: bool = False) -> int:
    """Execute all jobs whose ``due <= now``. Returns the number of dispatched jobs."""
    now = time.monotonic() if now is None else float(now)
    due_jobs: list[_Job] = []
    with _lock:
        while _heap and _heap[0].due <= now:
            job = heapq.heappop(_heap)
            if job.cancelled:
                continue
            if job.interval is not None:
                # Advance from ``now`` so suspended/sleeping laptops never burst-fire catch-up ticks.
                job.due = now + job.interval
                job.seq = _next_seq()
                heapq.heappush(_heap, job)
            else:
                if _by_name.get(job.name) is job:
                    _by_name.pop(job.name, None)
            due_jobs.append(job)

    ran = 0
    for job in due_jobs:
        if job.cancelled:
            continue
        if job.async_io and not sync:
            with _lock:
                if job.name in _in_flight:
                    continue
                _in_flight.add(job.name)
            _ensure_io_worker(job.lane)
            (_fast_queue if job.lane == "fast" else _io_queue).put(job)
        else:
            _run_job(job)
        ran += 1
    return ran


def _loop() -> None:
    while True:
        with _lock:
            while _heap and _heap[0].cancelled:
                heapq.heappop(_heap)
            if not _heap:
                _wake.wait(timeout=30.0)
                continue
            wait = _heap[0].due - time.monotonic()
            if wait > 0:
                _wake.wait(timeout=min(wait, 30.0))
                continue
        tick()


def start(*, force: bool = False) -> None:
    """Start the central ``digidaw-scheduler`` daemon thread once."""
    global _started
    if _under_test() and not force:
        return
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, daemon=True, name="digidaw-scheduler").start()


def jobs() -> list[dict[str, Any]]:
    """Return a snapshot of active scheduled jobs for diagnostics/tests."""
    now = time.monotonic()
    with _lock:
        return [
            {
                "name": j.name,
                "interval": j.interval,
                "in_sec": round(max(0.0, j.due - now), 2),
                "async_io": j.async_io,
                "runs": j.runs,
                "last_error": j.last_error,
                "consecutive_errors": j.consecutive_errors,
            }
            for j in sorted(_by_name.values(), key=lambda x: x.name)
            if not j.cancelled
        ]


def cached(key: str, ttl: float, fn: Callable[[], Any]) -> Any:
    """Shared short-lived TTL snapshot cache so concurrent checks don't re-query OS state."""
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None and now - hit[0] <= ttl:
            return hit[1]
    val = fn()
    with _cache_lock:
        _cache[key] = (time.monotonic(), val)
    return val


def invalidate_cache(key: str | None = None) -> None:
    with _cache_lock:
        if key is None:
            _cache.clear()
        else:
            _cache.pop(key, None)
