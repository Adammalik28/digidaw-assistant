"""17 Nov: "kenapa suaranya sering ke suara wanita". Both local voices are a woman's (Piper 262 Hz, gTTS 268 Hz; Ardi 110 Hz), and since
13 Nov a fifth of the answers went to them. One voice: Edge asked twice, "Sebentar." in Ardi's voice while it comes, the local voice
only when Edge gives no sound at all, and never in the middle of an answer. No sound is played: the player is fed made-up bytes."""
import os
import queue
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import metrics
import tts
from test_round_11nov import replaced

engine = tts.tts_engine


class _Link:
    """A kept connection that hangs (no sound until it is stopped), or speaks at once."""

    def __init__(self, speaks=False, fails=False):
        self.speaks, self.fails, self.asked, self.loop = speaks, fails, 0, None
        self.closed = threading.Event()

    def stream(self, text, voice, on_chunk, first_timeout=3.0, should_stop=None, timeout=20):
        self.asked += 1
        if self.fails:
            raise ConnectionError("reset")
        if self.speaks:
            for _ in range(3):
                on_chunk(b"L")
            return
        # like a real stuck socket: it only notices anything when it is closed (should_stop is looked at after a message, and none comes)
        if self.closed.wait(3):
            raise ConnectionError("closed")
        raise TimeoutError("no sound")


def test_a_stuck_connection_is_asked_again_over_a_fresh_one():
    got, closed = [], []

    async def fresh(text, on_chunk, stoppable=True):
        for _ in range(2):
            on_chunk(b"F")

    link = _Link()

    async def close():
        closed.append(True)
        link.closed.set()
    import asyncio
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    link.loop, link._close = loop, close
    with replaced(engine, link=link, _race_stream=fresh), replaced(tts, EDGE_HEDGE_AFTER=0.05):
        engine._stop.clear()
        began = time.time()
        engine._stream_edge_link("Lampunya sudah merah.", got.append, [], queue.Queue())
        assert got == [b"F", b"F"] and time.time() - began < 1, got
    time.sleep(0.1)
    assert closed, "the stuck kept connection is closed, so that the next sentence doesn't wait behind it"
    got = []
    with replaced(engine, link=_Link(speaks=True), _race_stream=fresh), replaced(tts, EDGE_HEDGE_AFTER=0.5):
        engine._stream_edge_link("Lampunya sudah merah.", got.append, [], queue.Queue())
    assert got == [b"L"] * 3, "a connection that answers isn't asked twice"
    got = []
    with replaced(engine, link=_Link(fails=True), _race_stream=fresh), replaced(tts, EDGE_HEDGE_AFTER=5):
        began = time.time()
        engine._stream_edge_link("Lampunya sudah merah.", got.append, [], queue.Queue())
        assert got == [b"F", b"F"] and time.time() - began < 1, "a connection that breaks at once is replaced at once"

    async def silent(text, on_chunk, stoppable=True):
        raise ConnectionError("no route")
    with replaced(engine, link=_Link(fails=True), _race_stream=silent), replaced(tts, EDGE_HEDGE_AFTER=0.01):
        try:
            engine._stream_edge_link("Lampunya sudah merah.", got.append, [], queue.Queue())
            raise AssertionError("no sound from either: an error, so that the caller can decide")
        except ConnectionError:
            pass


def test_sebentar_in_the_same_voice_while_the_answer_comes():
    counted = []
    freq, _, channels = tts.pygame.mixer.get_init()
    per_second = freq * channels * 2
    with tempfile.TemporaryDirectory() as folder:
        word = Path(folder) / "sebentar.mp3"
        word.write_bytes(bytes(int(0.3 * per_second) // 4 * 4))
        with replaced(tts, _decoded=lambda mp3: bytes(mp3), WAIT_WORD_AFTER=0.05), replaced(metrics, count=lambda name, *a: counted.append(name)), \
                replaced(engine, _cache_path=lambda text, name: word):
            tts._filler_at["at"] = 0.0
            engine._stop.clear()
            engine._spoken_at = time.time()
            incoming = queue.Queue()
            result = []
            worker = threading.Thread(target=lambda: result.append(engine._play_stream(incoming)), daemon=True)
            worker.start()
            time.sleep(0.3)                                             # Edge is slow: nothing yet
            incoming.put(bytes(int(0.6 * per_second) // 4 * 4))         # the answer
            incoming.put(None)
            worker.join(5)
            engine._channel = None
    assert result == [True] and counted.count("suara_sebentar") == 1 and "suara_tersendat" not in counted, (result, counted)
    assert engine._spoken_at == 0.0, "the 'Sebentar.' was the first sound of the answer"


def test_sebentar_only_when_it_is_ready_and_not_twice():
    with replaced(engine, _cache_path=lambda text, name: Path("/tidak/ada.mp3"), _spoken_at=time.time()):
        tts._filler_at["at"] = 0.0
        assert engine._say_wait_word(time.time()) is False, "not in the cache: nothing (it is never made in the other voice)"
    with replaced(engine, _spoken_at=0.0):
        assert engine._say_wait_word(time.time()) is False, "only before the first sound of an answer"
    tts._filler_at["at"] = time.time()
    with replaced(engine, _spoken_at=time.time()):
        assert engine._say_wait_word(time.time()) is False, "core just said one"
    tts._filler_at["at"] = 0.0
    assert all(w in tts.WAIT_WORDS for w in __import__("core").FILLERS), "core's fillers are the ones kept in the cache"


def test_a_filler_is_never_said_in_the_other_voice():
    made, tripped = [], []
    with replaced(tts.config, TTS_ENGINE="edge"):
        with replaced(engine, _stream_edge=lambda chunk, fallback=True: False, _synthesize=lambda *a, **k: made.append(a) or (None, False),
                      edge_failed=lambda: tripped.append(1), edge_ok=lambda: True, _saying_filler=True, _speak_sapi=lambda text: made.append(text),
                      _cache_path=lambda text, name: Path("/tidak/ada.mp3")):
            engine._stop.clear()
            engine._speak_one("Sebentar.")
        assert made == [] and tripped == [], (made, tripped)
        with replaced(engine, _stream_edge=lambda chunk, fallback=True: False, _synthesize=lambda *a, **k: made.append(a) or (None, False),
                      edge_failed=lambda: tripped.append(1), edge_ok=lambda: True, _saying_filler=False, _speak_sapi=lambda text: None,
                      _cache_path=lambda text, name: Path("/tidak/ada.mp3"), _take_fallback=lambda text: None):
            engine._speak_one("Lampunya sudah merah.")
        assert tripped == [1] and made, "an answer Edge gave no sound for at all still gets said (in the fallback voice)"


def test_sentences_fetched_ahead_stay_in_one_voice():
    with replaced(tts.config, TTS_ENGINE="edge"):
        with replaced(engine, edge_down_until=0.0):
            assert engine._ahead_engines() == ["edge"], "while Edge works, a later sentence is never made in the other voice"
        with replaced(engine, edge_down_until=time.time() + 30):
            assert engine._ahead_engines() == ["piper", "gtts"], "while Edge is down the whole answer is the fallback's"
        tripped = []

        def broken(text, path, timeout=20, use_link=True, stoppable=True):
            raise ConnectionError("slow")
        with replaced(engine, _synth_edge=broken, edge_failed=lambda: tripped.append(1), edge_down_until=0.0), \
                replaced(tts, note_edge_failure=lambda e: None):
            assert engine._synthesize("Ada satu pesan baru dari grup.", ["edge"], trip=False) == (None, False)
            assert tripped == [], "a sentence fetched ahead that failed doesn't send the next answers to the other voice"
            engine._synthesize("Ada satu pesan baru dari grup.", ["edge"])
            assert tripped == [1]


def test_the_voices_are_who_they_should_be():
    import config
    assert config.EDGE_VOICE_ID == "id-ID-ArdiNeural" and config.EDGE_VOICE_EN == "en-GB-RyanNeural", "both men"
    assert tts.EDGE_PROBE_EVERY <= 5, "back to Ardi soon after an outage"


def test_silent_mode_survives_a_restart_on_the_same_boot():
    """17 Nov 21:37: "mode senyap", and a restart of the service would have started listening again by itself."""
    import core
    with tempfile.TemporaryDirectory() as folder:
        state = Path(folder) / "pause.json"
        with replaced(core, PAUSE_STATE=state):
            c = core.DigidawCore(voice_enabled=False)
            c.pause()
            assert state.exists() and c.is_paused()
            d = core.DigidawCore(voice_enabled=False)                 # the restart
            assert d.restore_pause() and d.is_paused() and d.paused_until == float("inf")
            d.resume(speak=False)
            assert not state.exists() and not core.DigidawCore(voice_enabled=False).restore_pause()
            c.pause(minutes=0.001)
            time.sleep(0.1)
            assert not core.DigidawCore(voice_enabled=False).restore_pause(), "the time ran out meanwhile"
            c.pause()
            with replaced(core, _this_boot=lambda: "another-boot"):
                assert not core.DigidawCore(voice_enabled=False).restore_pause(), "switching the laptop off and on ends the pause"
            d.resume(speak=False)
    before = core._REAL_PAUSE_STATE.exists()
    core.DigidawCore(voice_enabled=False).pause()
    assert core._REAL_PAUSE_STATE.exists() == before, "the tests never write the real file"


if __name__ == "__main__":
    failed = 0
    for test in [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]:
        try:
            test()
            print(f"✓ {test.__name__}")
        except Exception as e:
            failed += 1
            print(f"✗ {test.__name__}: {e!r}")
            import traceback
            traceback.print_exc()
    print("semua lulus" if not failed else "ADA YANG GAGAL")
    sys.stdout.flush()
    os._exit(1 if failed else 0)
