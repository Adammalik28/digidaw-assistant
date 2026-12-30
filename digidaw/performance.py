"""Bounded, text-free telemetry for the current process. All durations in seconds."""
from collections import Counter, deque
from contextlib import contextmanager
from contextvars import ContextVar
import math
import statistics
import threading
import time

import config
import metrics

_lock = threading.Lock()
_samples = {}
_sample_times = {}
_usage = Counter()
_commands = deque(maxlen=50)
_failures = {}
_hits = Counter()
_turn = ContextVar("voice_turn", default=None)
_endings = deque(maxlen=128)


def vad_ending(ended, silence):
    # Match the last frame of a possibly joined phrase without changing STT timestamps.
    with _lock:
        _endings.append((ended, silence))


class VoiceTurn:
    def __init__(self, ended):
        with _lock:
            silence = next((s for t, s in reversed(_endings) if t == ended), 0)
        self.start = time.monotonic() - max(0, time.time() - ended) - silence
        self.times = {}
        self.row = None

    def mark(self, stage):
        with _lock:
            if stage in self.times:
                return
            elapsed = time.monotonic() - self.start
            keys = [stage] if self.times else [stage, "e2e_first"]
            for key in keys:
                self.times[key] = round(elapsed, 3)
            if self.row is not None:
                self.row.update(self.times)
        for key in keys:
            observe(key, elapsed)


def current_turn():
    return _turn.get()


@contextmanager
def bind_turn(turn):
    token = _turn.set(turn)
    try:
        yield
    finally:
        _turn.reset(token)



def observe(stage, elapsed):
    if elapsed < 0 or not math.isfinite(elapsed):
        return
    with _lock:
        _samples.setdefault(stage, deque(maxlen=120)).append(elapsed)
        _sample_times.setdefault(stage, deque(maxlen=5)).append(time.monotonic())
    metrics.timing(stage, elapsed)


def used(provider):
    with _lock:
        _usage[provider] += 1


def percentile(values, fraction):
    return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)]


def retry_delay(stage, default):
    """Race the second socket earlier on a normally fast link, respecting existing caps."""
    with _lock:
        recent = list(_samples.get(stage, ()))[-20:]
    if not config.ADAPTIVE_LATENCY or len(recent) < 6:
        return default
    return min(default, max(default * .45, percentile(recent, .8) * 1.25))


def local_timeout(tokens):
    limit = config.LOCAL_TIMEOUT_SECONDS
    if not config.ADAPTIVE_LATENCY or tokens > 100 or tokens <= 1:
        return limit
    with _lock:
        recent = list(_samples.get("qwen_short", ()))[-20:]
    if len(recent) < 6:
        return limit
    return min(limit, max(6, percentile(recent, .9) * 2 + 1))


def outcome(provider, success):
    """Consecutive failures open a short cooldown. One healthy response closes it."""
    with _lock:
        if success:
            _failures.pop(provider, None)
            return
        count = min(_failures.get(provider, (0, 0))[0] + 1, 6)
        until = time.monotonic() + min(120, 15 * 2 ** (count - 3)) if count >= 3 else 0
        _failures[provider] = count, until


def cooling(provider):
    with _lock:
        return config.ADAPTIVE_LATENCY and _failures.get(provider, (0, 0))[1] > time.monotonic()


def cache_hit(path):
    with _lock:
        _hits[path] = min(8, _hits[path] + 1)
        if len(_hits) > 2048:
            # Age out old popularity so a new favourite can take its place.
            for key in list(_hits):
                _hits[key] //= 2
                if not _hits[key]:
                    del _hits[key]


def cache_priorities():
    with _lock:
        return {path: min(7, n - 1) * 86400 for path, n in _hits.items()}


def command(route, elapsed, calls, reply, source):
    import habits
    import safety
    tools = [name for name, _, _ in calls]
    failed = [name for name, _, result in calls if habits.FAILED_RESULT.search(str(result))]
    status = ("Konfirmasi" if safety.has_pending() else
              "Periksa" if failed or not reply or habits.FAILED_RESULT.search(reply) else "Selesai")
    if status == "Selesai" and tools:
        from digidaw import resilience
        resilience.note_success()
    with _lock:
        row = dict(at=time.time(), route=route, seconds=round(elapsed, 2),
                   tools=tools[:15], failed=failed[:15], source=source, status=status)
        turn = current_turn()
        if turn is not None:
            row.update(turn.times)
            turn.row = row
        _commands.appendleft(row)


def snapshot():
    with _lock:
        times = {k: list(v) for k, v in _samples.items() if v}
        state = dict(commands=[dict(row) for row in _commands], usage=dict(_usage),
                     cooldowns={k: max(0, math.ceil(v[1] - time.monotonic())) for k, v in _failures.items() if config.ADAPTIVE_LATENCY})
    state["timings"] = {k: dict(n=len(v), median=round(statistics.median(v), 3),
                                p95=round(percentile(v, .95), 3), last=round(v[-1], 3))
                        for k, v in times.items()}
    return state


def slow_link(stage, limit):
    """Use five recent samples. A bypassed provider gets another chance after a minute."""
    with _lock:
        recent = list(_samples.get(stage, ()))[-5:]
        times = _sample_times.get(stage)
        now = time.monotonic()
        fresh = times and now - times[0] < 300 and now - times[-1] < 60
    return bool(config.ADAPTIVE_LATENCY and fresh and len(recent) == 5 and sum(t > limit for t in recent) >= 4)
