"""Tests for performance & stability optimizations across STT, AEC, HUD, TTS, Scheduler, Monitor, and LLM failover."""
import array
import math
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace


@contextmanager
def replaced(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


def test_stt_highpass_vectorized_equivalence_and_speed():
    import stt

    hp_vec = stt._HighPass(120, 16000)
    hp_py = stt._HighPass(120, 16000)
    hp_py._sos = None  # force scalar reference path

    # Stream 10 mixed-frequency frames (50 Hz rumble + 600 Hz voice) and confirm exact <= 1 LSB equivalence
    frames = []
    for idx in range(10):
        samples = array.array(
            "h",
            [
                int(9000 * math.sin(2 * math.pi * 50 * (idx * 480 + i) / 16000)
                    + 7000 * math.sin(2 * math.pi * 600 * (idx * 480 + i) / 16000))
                for i in range(480)
            ],
        )
        frames.append(samples.tobytes())

    for frame in frames:
        out_vec = array.array("h", hp_vec(frame))
        out_py = array.array("h", hp_py(frame))
        assert len(out_vec) == len(out_py) == 480
        max_diff = max(abs(a - b) for a, b in zip(out_vec, out_py))
        assert max_diff <= 1, f"Vectorized HighPass diverged by {max_diff} LSB"

    # Benchmark 100 frames (3 s of 16 kHz audio)
    hp_bench = stt._HighPass(120, 16000)
    t0 = time.perf_counter()
    for i in range(100):
        hp_bench(frames[i % len(frames)])
    dt = time.perf_counter() - t0
    assert dt < 0.05, f"Vectorized HighPass too slow for 100 frames: {dt * 1000:.1f} ms"


def test_aec_wpctl_gain_and_cached_room_level():
    import aec

    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "wpctl":
            return SimpleNamespace(returncode=0, stdout="Volume: 0.50\n")
        raise AssertionError("pactl fallback should not be needed when wpctl succeeds")

    with replaced(aec.shutil, which=lambda x: f"/usr/bin/{x}" if x == "wpctl" else None), \
         replaced(aec.subprocess, run=fake_run):
        gain = aec._speaker_gain()
    assert abs(gain - 0.125) < 1e-6 and len(calls) == 1, (gain, calls)

    def fake_muted(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout="Volume: 0.80 [MUTED]\n")

    with replaced(aec.shutil, which=lambda x: f"/usr/bin/{x}" if x == "wpctl" else None), \
         replaced(aec.subprocess, run=fake_muted):
        assert aec._speaker_gain() == 0.0

    # Cached room_level still equals sorted[n // 3]
    listener = aec.Listener(lambda: None)
    for v in range(100, 400, 10):
        listener.note_room(float(v))
    expected = sorted(listener.room)[len(listener.room) // 3]
    assert listener.room_level() == expected, (listener.room_level(), expected)

    # float32/complex64 EchoCanceller converges cleanly with low latency
    import numpy as np
    rng = np.random.default_rng(7)
    spk = (rng.standard_normal(aec.BLOCK * 400) * 6000.0).astype(np.float32)
    mic = np.zeros_like(spk)
    mic[960:] = spk[:-960] * 0.5
    c = aec.EchoCanceller()
    assert c.filter.dtype == np.complex64 and c.spectra.dtype == np.complex64
    out = np.zeros_like(mic)
    for i in range(0, len(mic) - aec.BLOCK, aec.BLOCK):
        out[i:i + aec.BLOCK], _ = c.process(spk[i:i + aec.BLOCK], mic[i:i + aec.BLOCK])
    tail = slice(int(len(mic) * 0.65), None)
    erle_db = 10 * np.log10(float(np.mean(mic[tail] ** 2)) / max(float(np.mean(out[tail] ** 2)), 1e-6))
    assert erle_db >= 10.0, f"Expected >=10 dB cancellation, got {erle_db:.1f} dB"

    # Mode diam/senyap (events.state['paused']=True) skips EchoCanceller.process even when loud audio plays
    import events
    import queue
    import tts

    processed = []

    class _CountingCanceller(aec.EchoCanceller):
        def process(self, speaker, mic, learn=True):
            processed.append(1)
            return super().process(speaker, mic, learn=learn)

    loud_blk = array.array("h", [8000] * aec.BLOCK).tobytes()

    class _FakeStream:
        def __init__(self, blocks):
            self._left = blocks
            self.stdout = self

        def read(self, n):
            if self._left <= 0:
                aec._stopping.set()
                return b""
            self._left -= 1
            return loud_blk[:n]

        def poll(self):
            return 0

        def kill(self):
            pass

        def wait(self):
            pass

    streams = iter([_FakeStream(8), _FakeStream(8)])
    saved_paused = events.state.get("paused", False)
    before_l = len(aec._listeners)
    aec._stopping.clear()
    events.state["paused"] = True
    try:
        with replaced(aec, EchoCanceller=_CountingCanceller, _devices=lambda: ("mic", "speaker"),
                      _open_stream=lambda dev: next(streams)), \
             replaced(tts, is_speaking=lambda: False):
            aec._listen(queue.Queue())
    finally:
        events.state["paused"] = saved_paused
        aec._stopping.clear()
        del aec._listeners[before_l:]
    assert processed == [], f"AEC FFT must stay asleep during mode diam/senyap, got {len(processed)} blocks"


def test_events_subscriber_wake_and_hud_cache_flags():
    import events
    import hud_server

    woke = threading.Event()
    sub_box = []

    def waiter():
        if events.wait_for_subscriber(2.0):
            woke.set()

    # Make sure no pre-existing subscriber
    with events._lock:
        saved_subs = list(events._subscribers)
        events._subscribers.clear()
    try:
        t = threading.Thread(target=waiter, daemon=True)
        t.start()
        time.sleep(0.05)
        assert not woke.is_set()
        q = events.subscribe()
        sub_box.append(q)
        assert woke.wait(1.0), "wait_for_subscriber did not wake immediately on subscribe()"
    finally:
        for q in sub_box:
            events.unsubscribe(q)
        with events._lock:
            events._subscribers[:] = saved_subs

    cmd = hud_server._panel_cmd("/usr/bin/google-chrome-stable", "http://127.0.0.1:8765/", 1280, 880)
    assert "--disk-cache-size=20971520" in cmd and "--media-cache-size=10485760" in cmd, cmd


def test_tts_parallel_prefetch_and_force_prune():
    import config
    import tts

    assert 6.0 <= tts.EDGE_FIRST_AUDIO_DEADLINE <= 10.5
    assert 3.0 <= tts.EDGE_HEDGE_AFTER < tts.EDGE_FIRST_AUDIO_DEADLINE / 2
    assert tts.IPV6_PROBE_TIMEOUT >= 6.0 and tts.PREFETCH_FIRST_TIMEOUT >= 6.0
    assert tts.PREFETCH_FIRST_TIMEOUT < tts.NEXT_SENTENCE_WAIT
    assert tts.CACHE_MAX_MB <= 200

    # Parallel 2-sentence lookahead runs chunks 1 & 2 concurrently when chunk 0 plays from cache (total <=2 WebSockets, no tar-pit),
    # and stays sequential (chunk 1 only alongside live chunk 0) when chunk 0 is uncached (still <=2 WebSockets total)
    def run_prefetch_case(first_cached: bool):
        active = {"now": 0, "peak": 0}
        lock = threading.Lock()
        eng = object.__new__(tts.NeuralVoice)
        eng._lock = threading.Lock()
        eng._stop = threading.Event()
        eng._speak_count = 0
        eng.speaking = False
        eng._paused = False
        eng._saying_filler = False
        eng._answer_voice = None
        eng._answer_cut = False
        eng.edge_down_until = 0.0
        eng.saying = ""
        eng.last_activity = 0.0
        eng.voice_since = 0.0
        eng.first_audio_delay = None
        eng._spoken_at = 0.0
        eng.before_speak = None
        eng.after_speak = None
        eng.prefetch_link = SimpleNamespace(prewarm=lambda: None)

        def fake_fetch_ahead(text, use_link=False):
            with lock:
                active["now"] += 1
                active["peak"] = max(active["peak"], active["now"])
            time.sleep(0.12)
            with lock:
                active["now"] -= 1
            return None, False

        played = []
        with replaced(config, TTS_ENGINE="edge"), \
             replaced(eng,
                      _is_cached=lambda ch: first_cached and ch.startswith("Kalimat pertama"),
                      _coalesce_stream_chunks=lambda chs: chs,
                      _fetch_ahead=fake_fetch_ahead,
                      _speak_one=lambda ch, prefetched=None, late=None: played.append(ch)):
            eng._speak_chunks(["Kalimat pertama yang panjang.", "Kalimat kedua yang panjang.", "Kalimat ketiga yang panjang."])
        assert played and len(played) == 3, played
        return active["peak"]

    assert run_prefetch_case(True) >= 2, "Cached chunk 0 should prefetch chunks 1 & 2 concurrently (2 sockets)"
    assert run_prefetch_case(False) == 1, "Uncached chunk 0 must keep prefetch to 1 socket (<=2 total, no Edge tar-pit)"

    # Cancelling _stream_edge when _play_stream times out immediately signals cancel to stop zombie sockets
    cancel_seen = []
    eng2 = object.__new__(tts.NeuralVoice)
    eng2._stop = threading.Event()
    eng2._saying_filler = False
    eng2.link = SimpleNamespace(loop=None)

    def fake_stream_edge_link(text, on_chunk, chunks, incoming=None, cancel=None):
        assert cancel is not None
        assert cancel.wait(2.0), "cancel event must be set when _play_stream returns False"
        cancel_seen.append(True)
        raise InterruptedError("cancelled")

    with replaced(eng2, _stream_edge_link=fake_stream_edge_link, _play_stream=lambda inc: False,
                  _prepare_fallback=lambda t, ev: None, _drop_fallback=lambda: None):
        assert eng2._stream_edge("Tes batal zombie.") is False
    time.sleep(0.05)
    assert cancel_seen == [True], "Timed-out _stream_edge must cancel background Edge sockets immediately"

    # force=True prunes stale temp speech files immediately even when _speak_count % 25 != 0
    with tempfile.TemporaryDirectory() as tmp:
        audio_dir = Path(tmp)
        cache_dir = audio_dir / "cache"
        cache_dir.mkdir()
        stale = audio_dir / "speech_edge_deadbeef.mp3"
        stale.write_bytes(b"old")
        old_t = time.time() - 1200
        os.utime(stale, (old_t, old_t))
        eng2._speak_count = 1
        with replaced(tts, AUDIO_DIR=audio_dir, CACHE_DIR=cache_dir):
            eng2._prune_cache(force=True)
        assert not stale.exists(), "force=True should remove stale temp speech files immediately"


def test_scheduler_circuit_breaker_and_monitor_registration():
    import config
    import monitor
    import scheduler

    fails = {"n": 0, "should_fail": True}

    def flaky():
        fails["n"] += 1
        if fails["should_fail"]:
            raise RuntimeError("boom")

    name = "test-circuit-breaker-job"
    scheduler.cancel(name)
    try:
        scheduler.every(name, 1.0, flaky, initial_delay=0.0)
        # 3 consecutive failures -> circuit breaker backs off beyond normal 1.0 s interval
        for step in range(3):
            scheduler.tick(now=time.monotonic() + 500 * (step + 1), sync=True)
        info = next(j for j in scheduler.jobs() if j["name"] == name)
        assert info["consecutive_errors"] == 3, info
        assert info["in_sec"] > 1.5, f"Expected exponential backoff >1.5s, got {info}"

        # Recovery resets consecutive_errors back to 0
        fails["should_fail"] = False
        scheduler.tick(now=time.monotonic() + 2000, sync=True)
        info_ok = next(j for j in scheduler.jobs() if j["name"] == name)
        assert info_ok["consecutive_errors"] == 0 and info_ok["last_error"] == "", info_ok
    finally:
        scheduler.cancel(name)

    # monitor.start registers on scheduler instead of spawning a standalone thread
    scheduler.cancel("system-monitor")
    try:
        with replaced(config, PROACTIVE_ALERTS=True):
            monitor.start(lambda *a, **kw: None)
        names = [j["name"] for j in scheduler.jobs()]
        assert "system-monitor" in names, names
    finally:
        scheduler.cancel("system-monitor")


def test_llm_progressive_busy_backoff_and_local_stt_evict_window():
    import brain
    import llm
    import local_stt

    assert local_stt.SECONDARY_IDLE_SECONDS <= 90.0
    assert brain.HEDGE_AFTER >= 7.0 and brain.FIRST_CALL_BUDGET <= 10.0

    model = "gemini-test-busy"
    with replaced(llm, _resting_until={}, _rest_reason={}, _busy_streak={}, _last_error={}):
        err = RuntimeError("503 UNAVAILABLE: This model is currently experiencing high demand")
        r1 = llm.report_error(model, err)
        t1 = llm._resting_until[model] - time.time()
        r2 = llm.report_error(model, err)
        t2 = llm._resting_until[model] - time.time()
        r3 = llm.report_error(model, err)
        t3 = llm._resting_until[model] - time.time()
        assert 15 < t1 <= 21 and 40 < t2 <= 46 and 85 < t3 <= 91, (t1, t2, t3, r1, r2, r3)
        llm.mark_ok(model)
        assert model not in llm._busy_streak
        llm.report_error(model, err)
        t_reset = llm._resting_until[model] - time.time()
        assert 15 < t_reset <= 21, t_reset


if __name__ == "__main__":
    for fn in (
        test_stt_highpass_vectorized_equivalence_and_speed,
        test_aec_wpctl_gain_and_cached_room_level,
        test_events_subscriber_wake_and_hud_cache_flags,
        test_tts_parallel_prefetch_and_force_prune,
        test_scheduler_circuit_breaker_and_monitor_registration,
        test_llm_progressive_busy_backoff_and_local_stt_evict_window,
    ):
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
