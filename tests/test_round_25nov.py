"""25 Nov: regression tests for real-usage analysis & boot / 'Digidaw aktif' activation requests.
1. 'Digidaw aktif' wakes Digidaw reliably from mode senyap, sleep mode, and idle standby — including Google alias transcriptions
   ('digital aktif', 'digi aktif', 'didi aktif'), Whisper+Google confirm_alias ('tidak aktif', 'di aktif'), name-spotter rescue,
   and two-breath 'Digidaw' ... 'aktif' — and immediately opens active listening (followup window), while rejecting bystander voices.
2. Fresh laptop boot (greet_after_boot) opens HUD (when open_hud=True & HUD_AUTO_OPEN=True), greets, chimes, and immediately enters
   active listening mode so the user can speak right after turning on the laptop; service restarts on the same boot do not re-trigger.
3. settings.service_unit() orders After=wireplumber.service so PipeWire audio nodes are ready at boot.
4. tts._quick_start() splits long uncached chunks[1] after a short cached opener ('Halo lagi, Tuan.') to eliminate 3-5s gaps.
5. core._barge_phrase() ignores unread short sounds when voiceprint identifies someone else's voice.
6. 'Buka YouTube dan cari GTA 6 full gameplay' merges into search_youtube instead of opening YouTube + Google search.
7. storage.get_db() automatically checkpoints & truncates an oversized WAL file on startup.
Strictly offline: no real audio, network, GPU, windows, lamps, or user state writes."""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import brain
import config
import core
import events
import hud_server
import name_spotter
import persona
import presence
import safety
import settings
import sleep_assistant
import storage
import stt
import tts
import voiceprint
from test_round_11nov import replaced

T = config.USER_TITLE


def test_digidaw_aktif_all_variants_and_two_breath_and_voiceprint():
    # 1. stt._with_spot promotes alias + activation phrase ('digital aktif', 'digi mode on', bare 'digital') when spotter is sure
    with replaced(name_spotter.spotter, sure=lambda score: score >= 0.9), replaced(stt.metrics, count=lambda *a, **k: None):
        assert stt.stt_engine._with_spot("digital aktif", 0.99, 1.5) == "Digidaw aktif"
        assert stt.stt_engine._with_spot("digi mode on", 0.98, 1.6) == "Digidaw mode on"
        assert stt.stt_engine._with_spot("didi aktif lagi", 0.96, 1.7) == "Digidaw aktif lagi"
        assert stt.stt_engine._with_spot("digital", 0.99, 0.9) == "Digidaw"
        # Normal non-activation alias phrases keep existing loose behavior
        assert stt.stt_engine._with_spot("digital buka firefox", 0.99, 2.0) == "digital buka firefox"

    # 2. stt.confirm_alias upgrades 'tidak aktif' / 'di aktif' when local Whisper heard wake word
    assert stt.confirm_alias("Digidaw, aktif.", "tidak aktif") == "Digidaw aktif"
    assert stt.confirm_alias("Didi daw aktif", "di aktif") == "Digidaw aktif"

    # 3. core.on_heard wakes from mode senyap on 'digital aktif' / 'digi aktif' AND opens active listening
    spoken = []
    chimes = []
    c = core.DigidawCore(voice_enabled=True)
    c._voice = lambda s, e: (0.62, None)
    with replaced(tts, speak=lambda text, *a, **k: spoken.append(text), prewarm=lambda: None), \
         replaced(core, chime=lambda up=True: chimes.append(up), _keep_pause=lambda u: None), \
         replaced(config, DUCK_MEDIA=False), \
         replaced(sleep_assistant, asleep=lambda: False), \
         replaced(voiceprint, not_mine=lambda sc: sc is not None and sc < 0.33):
        # 3. core.on_heard in Mode Senyap ignores bare "Digidaw", "Digidaw" + Discord chatter ("TNI Amerika"), and "Digidaw buka firefox"
        c.paused_until = float("inf")
        now = time.time()
        submitted_senyap = []
        c.submit = lambda text, source="voice": (submitted_senyap.append(text) or threading.Event())
        c.on_heard("Digidaw", now - 2.0, now - 1.2)
        c.on_heard("TNI Amerika", now - 0.9, now - 0.1)
        c.on_heard("Digidaw buka firefox", now - 0.8, now - 0.1)
        assert c.is_paused() and not spoken and not chimes and not submitted_senyap, (spoken, chimes, submitted_senyap)

        # Bystander saying 'digital aktif' (score 0.18) MUST NOT wake Digidaw
        c._voice = lambda s, e: (0.18, None)
        c.on_heard("digital aktif", now - 1.2, now - 0.1)
        assert c.is_paused() and not spoken

        # Real user saying 'digital aktif' (score 0.62) wakes Digidaw AND opens active conversation window
        c._voice = lambda s, e: (0.62, None)
        c.on_heard("digital aktif", now - 1.2, now - 0.1)
        assert not c.is_paused()
        assert c.in_followup(), "Digidaw should immediately be actively listening after 'Digidaw aktif'"
        assert spoken and chimes == [True], (spoken, chimes)

        # Two-breath 'Digidaw' ... 'aktif' while in sleep mode wakes up cleanly
        submitted = []
        c.submit = lambda text, source="voice": submitted.append((text, source))
        with replaced(sleep_assistant, asleep=lambda: True):
            c.paused_until = time.time() + 3600
            t1 = time.time()
            c.on_heard("Digidaw", t1 - 0.8, t1 - 0.1)
            assert c.is_paused(), "bare call during sleep waits quietly for follow-up phrase"
            t2 = time.time()
            c.on_heard("aktif", t2 - 0.6, t2 - 0.05)
            assert not c.is_paused()
            assert submitted == [("saya bangun", "voice")], submitted

    # 4. Saying 'Digidaw aktif' when ALREADY awake responds warmly, chimes, and opens active listening
    spoken.clear()
    chimes.clear()
    c2 = core.DigidawCore(voice_enabled=True)
    with replaced(tts, speak=lambda text, *a, **k: spoken.append(text), prewarm=lambda: None), \
         replaced(core, chime=lambda up=True: chimes.append(up)), \
         replaced(config, DUCK_MEDIA=False):
        c2._handle("aktif", "voice")
        assert spoken and chimes == [True] and c2.in_followup(), (spoken, chimes, c2.followup_until)


def test_boot_standby_waits_strictly_for_digidaw_aktif():
    assert "wireplumber.service" in settings.service_unit()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        boot_file = tmp / "boot_id"
        state_file = tmp / "startup_state.json"
        pause_file = tmp / "pause_state.json"
        boot_file.write_text("boot-25nov-dormant\n", encoding="utf-8")
        state_file.write_text('{"last_morning": "2026-11-25"}', encoding="utf-8")

        hud_opened = []
        spoken = []
        chimes = []
        submitted = []
        def _fake_submit(text, source="voice"):
            submitted.append((text, source))
            ev = threading.Event()
            ev.set()
            return ev

        c = core.DigidawCore(voice_enabled=True)
        c._voice = lambda s, e: (0.62, None)
        c.submit = _fake_submit

        with replaced(core, BOOT_ID_FILE=str(boot_file), BRIEFING_STATE=state_file, PAUSE_STATE=pause_file,
                      chime=lambda up=True: chimes.append(up)), \
             replaced(tts, speak=lambda text, *a, **k: spoken.append(text), prewarm=lambda: None), \
             replaced(presence, _locked=lambda: False, is_away=lambda: False), \
             replaced(hud_server, open_window=lambda: hud_opened.append(True)), \
             replaced(config, BOOT_STANDBY=True, HUD_AUTO_OPEN=True, WELCOME_BACK=True, DUCK_MEDIA=False), \
             replaced(voiceprint, not_mine=lambda sc: sc is not None and sc < 0.33), \
             replaced(stt.stt_engine._running, is_set=lambda: True):
            # 1. Fresh laptop boot with BOOT_STANDBY=True enters quiet standby: NO HUD, NO boot greeting, NO chime
            assert c.enter_boot_standby_if_fresh_boot() is True
            assert c.is_paused() and c._boot_dormant is True
            c.greet_after_boot(speak=True, open_hud=True)
            assert not hud_opened and not spoken and not chimes and not c.in_followup()

            # Proactive announcements (CPU/battery/messages) stay completely silent during boot standby
            assert c.announce("CPU hangat", "warning") is False
            assert c.announce("Baterai penuh", "info") is False
            assert not spoken

            # 2. Service restart on the SAME boot before "Digidaw aktif" preserves _boot_dormant
            c_restart = core.DigidawCore(voice_enabled=True)
            c_restart._voice = lambda s, e: (0.62, None)
            c_restart.submit = _fake_submit
            assert c_restart.restore_pause() is True
            assert c_restart.is_paused() and c_restart._boot_dormant is True

            now = time.time()
            # 3. Ordinary commands & even "Digidaw buka terminal" are IGNORED until "Digidaw aktif"
            c_restart.on_heard("Buka terminal", now - 1.0, now - 0.1)
            c_restart.on_heard("Digidaw buka terminal", now - 1.0, now - 0.1)
            c_restart.on_heard("Digidaw", now - 0.8, now - 0.1)
            c_restart.on_heard("buka terminal", now - 0.5, now - 0.05)
            assert c_restart.is_paused() and c_restart._boot_dormant is True and not submitted and not spoken

            # Bystander saying "Digidaw aktif" (score 0.18) is rejected
            c_restart._voice = lambda s, e: (0.18, None)
            c_restart.on_heard("Digidaw aktif", now - 1.0, now - 0.1)
            assert c_restart.is_paused() and c_restart._boot_dormant is True and not spoken

            # 4. Owner saying "Digidaw aktif" activates Digidaw, speaks, chimes, and opens listening window!
            c_restart._voice = lambda s, e: (0.62, None)
            c_restart.on_heard("Digidaw aktif", now - 1.0, now - 0.1)
            assert not c_restart.is_paused() and c_restart._boot_dormant is False
            assert spoken and chimes == [True] and c_restart.in_followup(), (spoken, chimes)

            # Subsequent commands now work, and a later service restart on this same boot stays active!
            c_restart.on_heard("Buka terminal", time.time() - 0.8, time.time() - 0.1)
            assert submitted == [("Buka terminal", "voice")], submitted
            c_later = core.DigidawCore(voice_enabled=True)
            assert c_later.restore_pause() is False
            assert c_later.enter_boot_standby_if_fresh_boot() is False
            assert not c_later.is_paused()


def test_boot_immediately_active_hud_and_listening():
    assert "wireplumber.service" in settings.service_unit()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        boot_file = tmp / "boot_id"
        state_file = tmp / "startup_state.json"
        boot_file.write_text("boot-25nov-1\n", encoding="utf-8")
        state_file.write_text('{"last_morning": "2026-11-25"}', encoding="utf-8")

        hud_opened = []
        announced = []
        chimes = []
        c = core.DigidawCore(voice_enabled=True)
        c.announce = lambda text, level="info", **kw: (announced.append((text, level)) or True)

        with replaced(core, BOOT_ID_FILE=str(boot_file), BRIEFING_STATE=state_file, _briefing_due=lambda: False,
                      chime=lambda up=True: chimes.append(up)), \
             replaced(presence, _locked=lambda: False, is_away=lambda: False), \
             replaced(hud_server, open_window=lambda: hud_opened.append(True)), \
             replaced(config, HUD_AUTO_OPEN=True, WELCOME_BACK=True, DUCK_MEDIA=False), \
             replaced(stt.stt_engine._running, is_set=lambda: True):
            # 1. Fresh laptop boot: opens HUD, speaks boot greeting, chimes, and enters active listening window!
            c.greet_after_boot(speak=True, open_hud=True)
            assert len(hud_opened) == 1 and len(announced) == 1
            assert chimes == [True] and c.in_followup()

            # 2. Service restart on the SAME boot: does NOT re-open HUD or re-greet
            c.close_conversation()
            c.greet_after_boot(speak=True, open_hud=True)
            assert len(hud_opened) == 1 and len(announced) == 1 and not c.in_followup()


def test_tts_quick_start_splits_uncached_sentence_after_cached_greeting():
    eng = tts.NeuralVoice.__new__(tts.NeuralVoice)
    greeting = f"Halo lagi, {T}."
    dynamic = (f"Selama {T} pergi 53 menit tadi, ada 4 pesan baru, dari Abang Yopi, "
               f"nomor tak dikenal berakhiran 8 9 7 3, dan grup Keluarga Bahagia.")
    closing = "Mau aku bacakan?"
    eng._is_cached = lambda c: c in (greeting, closing)
    with replaced(config, TTS_ENGINE="edge"):
        pieces = eng._quick_start([greeting, dynamic, closing])
    assert pieces[0] == greeting and pieces[-1] == closing
    assert len(pieces) >= 4, f"dynamic chunk after short cached greeting must split into smaller pieces: {pieces}"
    assert len(pieces[1]) <= tts.FIRST_PIECE_CHARS, pieces[1]


def test_barge_in_ignores_unread_sound_from_other_person():
    stopped = []
    c = core.DigidawCore(voice_enabled=False)
    c._second_opinion = lambda heard: "satu dua"
    audio = b"\x10\x00" * 8000
    with replaced(tts, stop=lambda: stopped.append(1)), \
         replaced(core, chime=lambda **kw: None), \
         replaced(stt.stt_engine, guesses=lambda a: []), \
         replaced(core.aec, voice_share=lambda a: 0.9), \
         replaced(voiceprint, not_mine=lambda sc: sc is not None and sc < 0.33):
        # Other person's voice (0.19): does NOT interrupt Digidaw
        c._voice = lambda s, e: (0.19, None)
        assert c._barge_phrase(audio, 10.0, 10.8, clear_voice=True) is False and not stopped
        # User's own voice (0.61): DOES interrupt Digidaw
        c._voice = lambda s, e: (0.61, None)
        assert c._barge_phrase(audio, 10.0, 10.8, clear_voice=True) is True and len(stopped) == 1


def test_compound_open_youtube_and_search_merges_to_search_youtube():
    for active in ("Terminal", "YouTube - Mozilla Firefox"):
        called = []
        with replaced(brain, _active_title=lambda a=active: a.lower(), TOOL_MAP={
            **brain.TOOL_MAP,
            "search_youtube": lambda query="", browser="": (called.append(("search_youtube", query, browser)) or f"Mencari {query} di YouTube."),
            "open_website": lambda site="", browser="": (called.append(("open_website", site, browser)) or f"Membuka {site}."),
            "google_search": lambda query="", browser="": (called.append(("google_search", query, browser)) or f"Mencari {query} di Google."),
        }):
            out = brain.fast_route("Buka YouTube dan cari GTA 6 full gameplay")
        assert called == [("search_youtube", "gta 6 full gameplay", "")], (active, called, out)


def test_storage_startup_truncates_oversized_wal():
    with tempfile.TemporaryDirectory() as tmp:
        db_file = Path(tmp) / "wal_test.db"
        conn = sqlite3.connect(str(db_file))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE kv_store (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL NOT NULL)")
        big = "x" * 20000
        for i in range(25):
            conn.execute("INSERT OR REPLACE INTO kv_store VALUES (?, ?, ?)", (f"k{i}", json.dumps(big), float(i)))
            conn.commit()
        wal_file = Path(f"{db_file}-wal")
        assert wal_file.exists() and wal_file.stat().st_size > 262144
        conn.close()
        # Simulate stale oversized WAL reopened by storage.get_db()
        with replaced(storage, DB_PATH=db_file, _db_conn=None, _db_writes=0):
            storage.get_db()
            assert not wal_file.exists() or wal_file.stat().st_size == 0
            storage.close_db()


if __name__ == "__main__":
    for fn in (
        test_digidaw_aktif_all_variants_and_two_breath_and_voiceprint,
        test_boot_standby_waits_strictly_for_digidaw_aktif,
        test_boot_immediately_active_hud_and_listening,
        test_tts_quick_start_splits_uncached_sentence_after_cached_greeting,
        test_barge_in_ignores_unread_sound_from_other_person,
        test_compound_open_youtube_and_search_merges_to_search_youtube,
        test_storage_startup_truncates_oversized_wal,
    ):
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
