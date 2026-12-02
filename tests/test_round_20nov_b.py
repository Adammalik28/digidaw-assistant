"""20 Nov (round 2): fixes from auditing the 18-20 Nov live logs and systemd journal.
- Voiceprint had shut itself off (line=0.0, 'mengamati') because 6 low-score outliers on sure calls dragged the 3rd percentile
  below LOWEST_LINE, letting bystander phrases ('Buka terminal Antapani' 0.23, 'Oh my God' 0.30) through the follow-up window.
- Repeated / merged wake aliases ('digital digital', 'digital lagi dong') left 'digital' or 'lagi dong' as the command
  ('Maaf, kurang paham. Maksudnya gimana?').
- sounds_like_call matched ordinary Indonesian words ('dingin', 'dikit', 'ingat', 'diganti', 'dibawa') at 0.50-0.62 ratio.
- Unaddressed spontaneous exclamations ('Oh my God', 'astaga', 'ya ampun') during follow-up triggered chat replies.
- persona.live_sentence did not filter closing offers ('Ada yang perlu aku bantu?') like speak()/_modest() does.
- Habit offers appended in brain.process_command and weather lines in daily_recap repeated USER_TITLE twice back-to-back.
- wl-copy was spawned inside digidaw.service's cgroup, causing 'Found left-over process (wl-copy)' warnings on every restart.
- Misheard 'untuk hasil screenshot' while a screenshot viewer was open fell through to open_last_screenshot instead of asking to close.
Strictly offline: no real audio, clipboard, network, lamp, or state file writes."""
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import brain
import config
import core
import daily
import linux_desktop as ld
import local_router
import mind
import oscompat
import persona
import system_control as sc
import voiceprint as vp
import weather
from test_round_11nov import replaced

T = config.USER_TITLE


def _fresh_voice():
    import numpy as np
    return {"mine": np.zeros((0, 192), np.float32), "others": np.zeros((0, 192), np.float32),
            "mine_scores": [], "other_scores": [], "line": 0.0, "loaded": True, "unsaved": 0}


def test_voiceprint_recovers_from_isolated_outliers_and_guards_centroid():
    import numpy as np
    rng = np.random.default_rng(7)
    unit = lambda: (lambda v: v / np.linalg.norm(v))(rng.normal(size=192).astype(np.float32))
    with tempfile.TemporaryDirectory() as folder:
        state_file = Path(folder) / "voice.npz"
        with replaced(vp, _state=_fresh_voice(), STATE=state_file, available=lambda: True):
            for i in range(100):
                vp.learn(unit(), mine=True, scored=0.45 + 0.002 * i)
                vp.learn(unit(), mine=False, scored=0.12 + 0.002 * i)
            before_vecs = len(vp._state["mine"])
            for outlier in (0.135, 0.147, 0.16, 0.178, 0.178, 0.228):
                vp.learn(unit(), mine=True, scored=outlier)
            # Only the 0.228 (>= LOWEST_LINE) was added to the centroid; the five < 0.20 samples did not pollute it
            assert len(vp._state["mine"]) == before_vecs + 1, (len(vp._state["mine"]), before_vecs)
            vp._draw_line()
            assert 0.35 <= vp.line() <= 0.45, vp.line()
            assert vp.not_mine(0.23) and vp.not_mine(0.30) and not vp.not_mine(0.55)
            # Simulate an old voice.npz saved with line=0.0; loading it must recompute the active line immediately
            vp._state["line"] = 0.0
            vp._save()
        with replaced(vp, _state={**_fresh_voice(), "loaded": False}, STATE=state_file, available=lambda: True):
            assert 0.35 <= vp.line() <= 0.45, "recomputed on load from saved voice.npz"
        # A genuine >15% downward shift (e.g., a new mic) must NOT be trimmed as outliers
        with replaced(vp, _state=_fresh_voice(), STATE=Path(folder) / "shifted.npz", available=lambda: True):
            for i in range(40):
                vp.learn(unit(), mine=True, scored=0.55 if i < 30 else 0.18)
                vp.learn(unit(), mine=False, scored=0.20 + 0.003 * i)
            vp._draw_line()
            assert vp.line() == 0.0, f"broad shift should disable line rather than trim: {vp.line()}"


def test_repeated_wake_aliases_arm_instead_of_command():
    with replaced(config, WAKE_ALIASES=["digital", "digi", "lagi dong"]):
        core._alias_cache.clear()
        for call in ("digital", "digital digital", "digital, digital", "digital lagi dong", "Digidaw, digital"):
            addressed, cmd, _ = core.detect_wake(call)
            assert addressed and cmd == "", (call, (addressed, cmd))
        assert core.detect_wake("digital digital buka terminal") == (True, "buka terminal", True)

        c = core.DigidawCore(voice_enabled=False)
        ran, armed = [], []
        done = threading.Event()
        done.set()
        c.submit = lambda text, source="text": ran.append(text) or done
        c.arm = lambda how="suara": armed.append(how) or setattr(c, "armed_until", time.time() + 8)
        now = time.time()
        c.armed_until = now + 8
        with replaced(c, _voice=lambda started, ended: (0.52, None)), replaced(vp, not_mine=lambda s: False), \
                replaced(core.presence, touch=lambda *a, **k: None):
            c.on_heard("digital digital", now - 1.0, now)
        assert ran == [] and len(armed) == 1, (ran, armed)


def test_ordinary_words_are_not_misheard_as_wake_calls():
    for ordinary in ("dingin", "dikit", "ingat", "didalam", "di dalam", "diganti", "dilihat", "dibilang", "dibawa"):
        assert not core.sounds_like_call(ordinary), ordinary
    for misheard in ("digidau", "digidow", "digido", "bikidaw", "didaw", "digital", "dido", "gigi daun", "hijau daun"):
        assert core.sounds_like_call(misheard), misheard


def test_unaddressed_exclamations_in_followup_are_ignored():
    c = core.DigidawCore(voice_enabled=False)
    ran = []
    done = threading.Event()
    done.set()
    c.submit = lambda text, source="text": ran.append(text) or done
    now = time.time()
    with replaced(c, _voice=lambda started, ended: (0.60, None)), replaced(vp, not_mine=lambda s: False):
        for phrase in ("Oh my God", "astaga", "ya ampun", "anjir banget"):
            ran.clear()
            c.followup_until = now + 8
            c.armed_until = 0.0
            c.on_heard(phrase, now - 0.8, now)
            assert ran == [], (phrase, ran)
        # Explicitly calling Digidaw still goes through
        ran.clear()
        c.followup_until = 0.0
        c.on_heard("Digidaw, astaga", now - 0.8, now)
        assert ran == ["astaga"], ran
        # Emotional statements with real content in follow-up still go through
        ran.clear()
        c.followup_until = now + 8
        c.armed_until = 0.0
        c.on_heard("aduh capek banget", now - 0.8, now)
        assert ran == ["aduh capek banget"], ran


def test_live_sentence_strips_closing_offers_and_no_double_title():
    assert persona.live_sentence(f"Apa yang terjadi, {T}? Ada yang perlu aku bantu?", first=True) == f"Apa yang terjadi, {T}?"
    assert persona.live_sentence("Ada yang perlu aku bantu?", first=False) == ""
    assert persona.live_sentence("Ada yang bisa saya bantu?", first=True) != ""

    # brain.process_command appending a habit offer must never repeat USER_TITLE twice
    old_state = dict(persona._state)
    try:
        persona._state["last_at"] = 0.0     # force persona.speak to add USER_TITLE

        def fake_process(text):
            brain._calls_this_turn.append(("fan_speed", {"percent": 5}, "ok"))
            return f"Kipas saya atur ke 5 persen, {T}.", False

        with replaced(brain, _process_command=fake_process), \
                replaced(mind, after_command=lambda ran, reply: f"Lampunya mau aku ganti merah seperti biasa, {T}?"):
            spoken, _ = brain.process_command("kipas 5 persen")
        assert spoken.count(T) == 1, spoken
        assert spoken.endswith(f"seperti biasa, {T}?"), spoken
    finally:
        persona._state.update(old_state)

    # daily._tomorrow() strips trailing USER_TITLE from tomorrow's weather so daily_recap doesn't double-address at bedtime
    with replaced(config, DEFAULT_CITY="Bandar Lampung"), \
            replaced(weather, get_forecast=lambda when="besok": f"Besok, Jumat, di Sukamaju: hujan, sekitar jam 13.00, {T}."), \
            replaced(daily, _messages_today=lambda: ""):
        tomorrow = daily._tomorrow()
    assert tomorrow and T not in tomorrow[-1] and tomorrow[-1].endswith("jam 13.00."), tomorrow


def test_clipboard_set_uses_scope_cmd_for_wl_copy():
    seen = []

    def fake_run(cmd, **kw):
        seen.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0)

    with replaced(oscompat, scope_cmd=lambda args, force=False: ["systemd-run", "--user", "--scope", "--", *args]), \
            replaced(ld.subprocess, run=fake_run):
        assert ld.clipboard_set("halo")
        assert ld.clipboard_set_image(b"\x89PNG")
    assert seen[0][0] == ["systemd-run", "--user", "--scope", "--", "wl-copy"]
    assert seen[0][1]["stdout"] is subprocess.DEVNULL and seen[0][1]["stderr"] is subprocess.DEVNULL
    assert seen[1][0] == ["systemd-run", "--user", "--scope", "--", "wl-copy", "--type", "image/png"]


def test_misheard_untuk_hasil_screenshot_asks_to_close_not_open():
    import test_router
    test_router.setup_module()
    assert not local_router.believable("open_last_screenshot", "untuk hasil screenshot")
    assert not local_router.believable("open_last_screenshot", "tutup hasil screenshot")
    assert local_router.believable("open_last_screenshot", "buka hasil screenshot")
    with replaced(sc, _screenshot_windows=lambda shots=None: [{"hwnd": "0x1", "title": "Digidaw_2026.png"}]):
        routed = brain._route("untuk hasil screenshot")
    assert routed and routed[0] == "_ask" and routed[1]["purpose"] == "close", routed
    assert routed[1]["options"][0][2] == ("close_last_screenshot", {}), routed
    with replaced(sc, _screenshot_windows=lambda shots=None: []):
        assert brain._route("untuk hasil screenshot") is None


if __name__ == "__main__":
    failed = 0
    for name, test in list(globals().items()):
        if name.startswith("test_") and callable(test):
            try:
                test()
                print(f"✓ {name}")
            except Exception as e:
                failed += 1
                import traceback
                print(f"✗ {name}: {e!r}")
                traceback.print_exc()
    print("semua lulus" if not failed else "ADA YANG GAGAL")
    sys.exit(1 if failed else 0)
