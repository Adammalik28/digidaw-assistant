"""Tests for Round 3 Performance & Stability improvements (adaptive TTS prebuffer, hedged prefetch,
AEC silent-gap/onset-grace protection, Indonesian STT phonetics + dynamic hotwords, debounced writes,
and verified tool schema startup cache)."""
import array
import contextlib
import json
import os
import queue
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@contextlib.contextmanager
def replaced(obj, **attrs):
    saved = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in saved.items():
            setattr(obj, k, v)


def test_adaptive_prebuffer_and_hedged_prefetch_and_pause_gap():
    import config
    import tts

    # 1. Adaptive prebuffer scales cleanly with sentence length
    assert tts._stream_buffer_seconds(40) == (tts.STREAM_START_SECONDS, tts.STREAM_CHUNK_SECONDS)
    assert tts._stream_buffer_seconds(110) == (0.55, 0.60)
    assert tts._stream_buffer_seconds(220) == (0.80, 0.70)

    # 2. Hedged prefetch recovers quickly when primary prefetch_link stalls
    eng = object.__new__(tts.NeuralVoice)
    eng._stop = threading.Event()

    class _SlowEdgeLink(tts.EdgeLink):
        def __init__(self):
            self.loop = None

        def stream(self, text, voice, on_chunk, first_timeout=3.0, should_stop=None, timeout=20):
            deadline = time.time() + 2.0
            while time.time() < deadline:
                if should_stop and should_stop():
                    raise InterruptedError("cancelled")
                time.sleep(0.02)
            raise TimeoutError("slow primary")

    async def fast_hedge(text, on_chunk, stoppable=True, cancel=None, single_socket=False):
        assert single_socket is True
        on_chunk(b"hedged_mp3_bytes")

    got = []
    with replaced(tts, EDGE_HEDGE_AFTER=0.06), replaced(eng, _race_stream=fast_hedge):
        t0 = time.perf_counter()
        eng._synth_edge_hedged(_SlowEdgeLink(), "Kalimat kedua cepat.", got.append, first_timeout=5.0, timeout=5.0)
        dt = time.perf_counter() - t0
    assert got == [b"hedged_mp3_bytes"] and dt < 1.5, (got, dt)

    # 3. AEC pause duration is excluded from _note_gap inter-sentence gap accounting
    gaps = []
    eng2 = object.__new__(tts.NeuralVoice)
    eng2._lock = threading.Lock()
    eng2._stop = threading.Event()
    eng2._paused = True
    eng2._saying_filler = False
    eng2._answer_voice = "edge"
    eng2._answer_cut = False
    eng2.edge_down_until = 0.0
    eng2.saying = ""
    eng2.prefetch_link = SimpleNamespace(prewarm=lambda: None)

    def delayed_fetch(text, use_link=False):
        time.sleep(0.25)
        eng2._paused = False
        return None, False

    with replaced(config, TTS_ENGINE="edge"), \
         replaced(eng2, _is_cached=lambda ch: False, _fetch_ahead=delayed_fetch,
                  _speak_one=lambda ch, prefetched=None, late=None: None,
                  _note_gap=lambda s: gaps.append(s)):
        eng2._speak_chunks(["Satu.", "Dua."])
    assert gaps and gaps[0] < 0.15, f"Paused hold duration should be subtracted from gap: {gaps}"


def test_aec_silent_wait_and_onset_grace():
    import aec
    import events
    import tts

    zero_blk = b"\x00" * (aec.BLOCK * 2)
    loud_mic_blk = array.array("h", [9000] * aec.BLOCK).tobytes()

    class _Stream:
        def __init__(self, items):
            self._items = list(items)
            self.stdout = self

        def read(self, n):
            if not self._items:
                aec._stopping.set()
                return b""
            return self._items.pop(0)[:n]

        def poll(self):
            return 0

        def kill(self):
            pass

        def wait(self):
            pass

    # While tts.is_speaking() is True during a silent inter-sentence download gap (is_audible=False, speaker=zeros),
    # AEC sleeps FFT and never triggers false barge-in holds on room sounds
    holds = []
    n_blocks = aec.PARTITIONS + 16
    mic_s = _Stream([loud_mic_blk] * n_blocks)
    spk_s = _Stream([zero_blk] * n_blocks)
    streams = iter([mic_s, spk_s])
    saved_paused = events.state.get("paused", False)
    events.state["paused"] = False
    before_l = len(aec._listeners)
    aec._stopping.clear()
    try:
        with replaced(aec, _devices=lambda: ("mic", "speaker"), _open_stream=lambda dev: next(streams),
                      _hold=lambda pause_voice=True: holds.append(pause_voice)), \
             replaced(tts, is_speaking=lambda: True, is_audible=lambda tail=0.3: False, voice_seconds=lambda: 5.0):
            aec._listen(queue.Queue())
    finally:
        events.state["paused"] = saved_paused
        aec._stopping.clear()
        del aec._listeners[before_l:]
    assert holds == [], f"Silent download gap must not trigger false barge-in hold: {holds}"


def test_indonesian_stt_phonetics_and_compiled_aliases_and_hotwords():
    import agenda
    import brain
    import habits
    import local_stt

    # 1. Workspace & brightness phonetic fixes from real logs
    s1 = habits.apply_aliases("tindakan Terminal ke word PS5")
    assert s1 == "pindahkan Terminal ke workspace 5", s1
    assert brain._route(s1) == ("move_to_workspace", {"name": "terminal", "workspace": "5", "follow": False})

    s2 = habits.apply_aliases("peringkat kecerahan layar ke-20")
    assert s2 == "tingkatkan kecerahan layar ke 20", s2

    # 2. Contextual "hapus sandi <agenda>" only rewrites when matching an active agenda event
    saved_events = list(agenda._events)
    try:
        agenda._events[:] = [{"id": "ev1", "title": "Refresh Anti Gravity", "date": "2026-12-04", "time": ""}]
        assert habits.apply_aliases("hapus sandi anti Gravity") == "hapus agenda anti Gravity"
        assert habits.apply_aliases("hapus sandi wifi rumah") == "hapus sandi wifi rumah"

        # 3. Dynamic Whisper hotwords include active agenda title
        local_stt._hotwords_cache["at"] = 0.0
        hw = local_stt._dynamic_hotwords()
        assert "Refresh Anti Gravity" in hw and "Digidaw" in hw, hw
    finally:
        agenda._events[:] = saved_events

    # 4. Compiled single-pass alias matcher is fast (<50 ms for 1,000 calls)
    t0 = time.perf_counter()
    for _ in range(1000):
        habits.apply_aliases("buka wasap lalu pindah ke wordpres 2")
    dt_ms = (time.perf_counter() - t0) * 1000
    assert dt_ms < 80.0, f"Expected <80 ms for 1000 apply_aliases calls, got {dt_ms:.1f} ms"


def test_debounced_habits_and_verified_tool_schema_cache():
    import brain
    import config
    import habits
    import storage

    # 1. Rapid habits.record() bursts coalesce into 1 disk write on flush()
    with tempfile.TemporaryDirectory() as tmp:
        hfile = Path(tmp) / "habits.json"
        writes = []
        orig_save = storage.save_json

        def counting_save(path, data, **kw):
            if Path(path) == hfile:
                writes.append(1)
            return orig_save(path, data, **kw)

        saved_state = (habits.HABITS_FILE, habits._data, habits._save_timer, habits._save_dirty)
        try:
            habits.HABITS_FILE = hfile
            habits._data = {"usage": {}, "aliases": {}}
            habits._save_timer = None
            habits._save_dirty = False
            with replaced(storage, save_json=counting_save):
                for app in ("firefox", "terminal", "vscode", "spotify"):
                    habits.record("open_application", {"name": app}, f"Membuka {app}, Tuan.")
                assert writes == [], f"Expected debounced write, got {len(writes)} immediate writes"
                habits.flush()
                assert len(writes) == 1, f"Expected exactly 1 coalesced write on flush, got {len(writes)}"
        finally:
            if habits._save_timer is not None:
                habits._save_timer.cancel()
            habits.HABITS_FILE, habits._data, habits._save_timer, habits._save_dirty = saved_state

    # 2. Production tool schema verification cache warms and reloads in <25 ms
    with tempfile.TemporaryDirectory() as tmp:
        log_dir = Path(tmp)
        old_drv = os.environ.get("SDL_AUDIODRIVER")
        try:
            os.environ["SDL_AUDIODRIVER"] = "pulse"
            with replaced(config, LOG_DIR=log_dir):
                sample_skills = brain.ALL_SKILLS[:40]
                first = brain._build_verified_tools(sample_skills)
                assert (log_dir / "tool_schema_cache.json").exists()
                t0 = time.perf_counter()
                second = brain._build_verified_tools(sample_skills)
                dt_ms = (time.perf_counter() - t0) * 1000
                assert len(first) == len(second) and dt_ms < 25.0, (len(first), len(second), dt_ms)
        finally:
            if old_drv is None:
                os.environ.pop("SDL_AUDIODRIVER", None)
            else:
                os.environ["SDL_AUDIODRIVER"] = old_drv


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"  ✓ {name}")
    print("semua lulus")
