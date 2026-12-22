"""
Tests for the 3 new major features:
1. Health Coach Proaktif (Sleep-aware morning coaching & Sedentary alert in daily.py)
2. Vision Assistant (debug_screen and fast routing)
3. Voice WhatsApp Reply (compose, compose_answer with spoken prefixes, two-turn flow after reading message)
"""
import datetime
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import ai_skills
import brain
import core
import daily
import health_tracker
import notifications
import routes
import whatsapp


def test_sleep_aware_coaching():
    # (dates relative to today: with fixed ones this test passed on 9 Nov and failed from 10 Nov on, "last night" being a moving thing)
    night = datetime.date.today() - datetime.timedelta(days=1)
    morning = datetime.date.today()
    with tempfile.TemporaryDirectory() as tmpdir:
        # 1. Short sleep case (< 5.5h = 4 hours)
        csv_short = Path(tmpdir) / f"Tidur {night:%Y.%m.%d} 23_00_00 Huawei Health.csv"
        csv_short.write_text(
            "Tanggal,Waktu,Durasi dalam detik,Tahap tidur\n"
            f"{night:%Y.%m.%d} 23:00:00,23:00:00,14400,light\n",
            encoding="utf-8"
        )
        old_dir = health_tracker.HEALTH_DIR
        health_tracker.HEALTH_DIR = Path(tmpdir)
        try:
            line = health_tracker.morning_briefing_line()
            assert "Semalam Anda tidur 4 jam" in line
            assert "tergolong kurang dari biasanya" in line or "jaga hidrasi" in line
        finally:
            health_tracker.HEALTH_DIR = old_dir

    with tempfile.TemporaryDirectory() as tmpdir:
        # 2. Optimal sleep case (7.5h total, 1.5h deep)
        csv_opt = Path(tmpdir) / f"Tidur {night:%Y.%m.%d} 23_00_00 Huawei Health.csv"
        csv_opt.write_text(
            "Tanggal,Waktu,Durasi dalam detik,Tahap tidur\n"
            f"{night:%Y.%m.%d} 23:00:00,23:00:00,21600,light\n"
            f"{morning:%Y.%m.%d} 05:00:00,05:00:00,5400,deep\n",
            encoding="utf-8"
        )
        old_dir = health_tracker.HEALTH_DIR
        health_tracker.HEALTH_DIR = Path(tmpdir)
        try:
            line = health_tracker.morning_briefing_line()
            assert "Semalam Anda tidur 7 jam 30 menit" in line
            assert "sangat prima" in line
        finally:
            health_tracker.HEALTH_DIR = old_dir


def test_sedentary_alert():
    announced = []
    old_announce = daily.ANNOUNCE
    daily.ANNOUNCE = lambda text, *a, **k: announced.append(text)
    try:
        # Set continuous desk time past SEDENTARY_LIMIT (e.g. 5500s = 1h 31m)
        daily._continuous_desk_seconds = 5500
        daily._last_sedentary_alert = 0.0

        with patch("presence.is_away", return_value=False), patch("presence.busy_reason", return_value=""):
            daily._maybe_sedentary_alert()
            assert len(announced) == 1
            assert "tanpa jeda" in announced[0]
            assert "regangkan badan" in announced[0]
    finally:
        daily.ANNOUNCE = old_announce
        daily._continuous_desk_seconds = 0
        daily._last_sedentary_alert = 0.0


def test_vision_debugger_routes():
    cases = [
        ("bantu debug error ini", "debug_screen"),
        ("kenapa kodenya error", "debug_screen"),
        ("debug di terminal", "debug_screen"),
        ("analisis error kodenya", "debug_screen"),
        ("apa yang ada di layarku", "analyze_screen"),
        ("layarku lagi tampilkan apa", "analyze_screen"),
    ]
    for phrase, expected_tool in cases:
        matched = None
        for pattern, handler in routes.FAST_ROUTES:
            m = pattern.fullmatch(phrase)
            if m:
                matched = handler(m)
                break
        assert matched is not None, f"Gagal mencocokkan route: {phrase}"
        assert matched[0] == expected_tool, f"Ekspektasi {expected_tool} untuk '{phrase}', dapat {matched[0]}"


def test_vision_debug_screen_prompt():
    with patch("ai_skills._capture_screen", return_value=b"fake_jpeg_bytes"), \
         patch("llm.generate", return_value="Error NameError pada baris 10: variabel x belum didefinisikan.") as mock_gen:
        result = ai_skills.debug_screen("kenapa error baris 10?")
        assert "NameError" in result
        mock_gen.assert_called_once()
        args, kwargs = mock_gen.call_args
        # Verify the prompt instructs developer debugging
        prompt_str = args[0][1]
        assert "Instruksi Khusus Debugging" in prompt_str
        assert "kenapa error baris 10?" in prompt_str


def test_whatsapp_compose_and_reply():
    whatsapp.stop_composing()

    # 1. Compose flow: specify person
    prompt = whatsapp.compose(to="Rina")
    assert whatsapp.composing() is True
    assert "Pesan untuk Rina" in prompt

    # 2. Compose answer with spoken prefix "bilang ..."
    with patch("whatsapp.reply_message", return_value="yakin kirim?") as mock_reply:
        res = whatsapp.compose_answer("bilang besok jam 8 pagi di kampus")
        assert res == "yakin kirim?"
        mock_reply.assert_called_once_with("besok jam 8 pagi di kampus", "Rina")
        assert whatsapp.composing() is False

    # 3. Compose cancellation
    whatsapp.compose(to="Budi")
    assert whatsapp.composing() is True
    cancel_res = whatsapp.compose_answer("tidak jadi deh")
    assert "tidak jadi dikirim" in cancel_res
    assert whatsapp.composing() is False


def test_whatsapp_fast_route():
    whatsapp.stop_composing()
    notifications._items.clear()
    msg = {
        "app": "whatsapp",
        "summary": "Rina",
        "body": "Besok jadi kumpul jam 8?",
        "read": False,
        "at": 1000.0,
    }
    notifications.note_chat(msg)
    try:
        # Bare "balas" should invoke compose with the last sender
        reply = brain.fast_route("balas")
        assert "Pesan untuk Rina" in reply
        assert whatsapp.composing() is True

        # Dictating reply with spoken prefix "bilang ..."
        with patch("whatsapp.reply_message", return_value="yakin kirim?") as mock_reply:
            res = brain.fast_route("bilang oke besok saya bawa laptop")
            assert res == "yakin kirim?"
            mock_reply.assert_called_once_with("oke besok saya bawa laptop", "Rina")
            assert whatsapp.composing() is False
    finally:
        whatsapp.stop_composing()
        notifications._items.clear()


def test_media_control_next_previous_routes():
    next_cases = [
        "lagu selanjutnya",
        "lagu selanjut nya",
        "lagu berikutnya",
        "lagu berikut nya",
        "putar lagu selanjutnya",
        "putar lagu selanjut nya",
        "mainkan lagu selanjutnya",
        "mainkan lagu selanjut nya",
        "setel lagu selanjutnya",
        "setel lagu selanjut nya",
        "putar lagu berikutnya",
        "mainkan lagu berikutnya",
        "setel lagu berikutnya",
        "ganti lagu",
        "ganti lagunya",
        "skip lagu",
        "skip lagunya",
        "next song",
        "next",
        "skip",
        "lewati",
        "lewati lagu ini",
        "lewati lagunya",
        "berikutnya",
        "selanjutnya",
        "lanjut ke lagu berikutnya",
        "lanjut ke lagu selanjutnya",
        "pindah lagu",
        "pindah ke lagu selanjutnya",
        "pindah ke lagu berikutnya",
    ]
    prev_cases = [
        "lagu sebelumnya",
        "lagu sebelum nya",
        "putar lagu sebelumnya",
        "putar lagu sebelum nya",
        "mainkan lagu sebelumnya",
        "mainkan lagu sebelum nya",
        "setel lagu sebelumnya",
        "setel lagu sebelum nya",
        "previous song",
        "kembali ke lagu sebelumnya",
        "balik ke lagu sebelumnya",
        "balik ke lagu tadi",
        "lagu tadi",
        "sebelumnya",
        "sebelum nya",
        "pindah ke lagu sebelumnya",
    ]

    for phrase in next_cases:
        route = brain._route(phrase)
        assert route == ("media_control", {"action": "next"}), f"Ekspektasi next untuk '{phrase}', dapat {route}"

    for phrase in prev_cases:
        route = brain._route(phrase)
        assert route == ("media_control", {"action": "previous"}), f"Ekspektasi previous untuk '{phrase}', dapat {route}"


def test_media_control_next_when_paused():
    import media
    calls = []
    real = media._yt_status, media._yt_js
    media._yt_status = lambda: {"paused": True, "ready": True, "url": "https://youtube.com/watch?v=123"}
    media._yt_js = lambda script, await_promise=False: calls.append(script) or True
    try:
        reply = media.media_control("next")
        assert "Lagu berikutnya" in reply
        # Must execute next button script AND ensure play script
        assert len(calls) == 2
        assert "ytp-next-button" in calls[0]
        assert media._PLAY_JS in calls[1]
    finally:
        media._yt_status, media._yt_js = real


def test_notes_manager_routes_and_api():
    with tempfile.TemporaryDirectory() as notes, patch("config.NOTES_DIR", notes):
        _check_notes_manager()


def _check_notes_manager():
    import everyday, hud_server

    phrases = [
        "buka catatan",
        "buka catatan saya",
        "buka catatanku",
        "kelola catatan",
        "kelola catatanku",
        "pengelola catatan",
        "buka pengelola catatan",
        "buka jendela catatan",
        "buka aplikasi catatan",
        "jendela catatan",
        "tampilkan catatan",
    ]
    for phrase in phrases:
        r = brain._route(phrase)
        assert r == ("open_last_note", {}), f"Failed for {phrase}: got {r}"

    # Verify open_last_note calls open_notes
    with patch("hud_server.open_notes", return_value=True), patch("hud_server._notes_window", return_value=None):
        res = everyday.open_last_note()
        assert "pengelola catatan" in res

    # Verify API functions
    data = hud_server._notes_data()
    assert "notes" in data and "folder" in data

    # Test create note
    created = hud_server._create_note({"title": "Test Note Unique 123", "content": "Sample content"})
    assert created["ok"] is True
    nid = created["note"]["id"]

    try:
        # Test update note
        updated = hud_server._save_note({"id": nid, "title": "Test Note Updated", "content": "Updated content"})
        assert updated["ok"] is True
        assert updated["note"]["title"] == "Test Note Updated"
        nid = updated["note"]["id"]
    finally:
        # Test delete note
        deleted = hud_server._delete_note({"id": nid})
        assert deleted["ok"] is True


def test_commands_cheat_sheet_feature():
    import brain
    import core
    import everyday
    import hud_server

    # Verify routes
    for phrase in ["daftar perintah", "buka daftar perintah", "tampilkan daftar perintah", "cheat sheet", "menu perintah", "semua perintah"]:
        route = brain._route(phrase)
        assert route is not None and route[0] == "show_commands", f"Failed route for {phrase}: {route}"

    # Verify what_i_can_do is preserved
    for phrase in ["kamu bisa apa", "bantuan"]:
        route = brain._route(phrase)
        assert route is not None and route[0] == "what_i_can_do", f"Failed route for {phrase}: {route}"

    # Verify mode diam & mode on
    assert core.PAUSE_RE.fullmatch("mode diam")
    assert core.RESUME_RE.fullmatch("mode on")
    assert core.RESUME_RE.fullmatch("mode aktif")

    # Verify files and methods
    assert hud_server.COMMANDS_FILE.is_file()
    assert hud_server.COMMANDS_TITLE == "Daftar Perintah Digidaw"
    assert callable(everyday.show_commands)
    assert everyday.open_commands is everyday.show_commands


def test_sleep_and_wake_smart_assistant():
    import brain
    import everyday
    import sleep_assistant

    # Test routing
    for phrase in ["saya mau tidur", "aku mau tidur", "mau tidur dulu", "waktunya tidur", "mode tidur"]:
        route = brain._route(phrase)
        assert route is not None and route[0] == "go_to_sleep", f"Failed sleep route: {phrase} -> {route}"

    for phrase in ["saya sudah bangun", "aku sudah bangun", "sudah bangun", "bangun pagi", "mode bangun"]:
        route = brain._route(phrase)
        assert route is not None and route[0] == "wake_up", f"Failed wake route: {phrase} -> {route}"

    # Test execution (nothing real: sleep_assistant._live() is False in the tests, and tomorrow and the alarms are made up here)
    import alarms
    from test_round_11nov import replaced
    with replaced(sleep_assistant, _find_tomorrow_events=lambda: (None, [])), replaced(alarms, next_ring=lambda **kw: None):
        sleep_reply = everyday.go_to_sleep()
    sleep_assistant._asleep.clear()
    assert isinstance(sleep_reply, str) and len(sleep_reply) > 20
    assert "istirahat" in sleep_reply.lower() or "tidur" in sleep_reply.lower()

    wake_reply = everyday.wake_up()
    assert isinstance(wake_reply, str) and len(wake_reply) > 20
    assert any(w in wake_reply.lower() for w in ("pagi", "bangun", "istirahat"))


def test_personal_rapport_and_deadlines():
    import brain
    import everyday
    import personal_rapport
    import config
    from pathlib import Path
    import datetime

    # 1. Routing for emotions
    for phrase in ["aduh capek banget", "capek banget nih", "pusing nih", "lagi stres banget", "aku sedih banget", "bosan banget"]:
        route = brain._route(phrase)
        assert route is not None and route[0] == "handle_emotion", f"Failed emotion route: {phrase} -> {route}"

    # 2. Routing for deadlines
    for phrase in ["ada deadline apa saja", "cek deadline", "deadline tugas saya apa aja", "ingatkan tugas dari catatan"]:
        route = brain._route(phrase)
        assert route is not None and route[0] == "check_deadlines", f"Failed deadline route: {phrase} -> {route}"

    # 3. Test handle_emotion responses
    fatigue_reply = everyday.handle_emotion("aduh capek banget")
    assert "capek" in fatigue_reply.lower() or "lelah" in fatigue_reply.lower() or "santai" in fatigue_reply.lower()

    headache_reply = everyday.handle_emotion("pusing nih")
    assert "pusing" in headache_reply.lower() or "istirahat" in headache_reply.lower()

    stress_reply = everyday.handle_emotion("lagi stres banget")
    assert "stres" in stress_reply.lower() or "napas" in stress_reply.lower()

    # 4. Test deadline extraction with mock note
    with tempfile.TemporaryDirectory() as notes, patch.object(config, "NOTES_DIR", notes):
        test_note = Path(notes) / "deadline.txt"
        target_date = datetime.date.today() + datetime.timedelta(days=2)
        test_note.write_text(f"Catatan Kuliah\nDeadline tugas kecerdasan buatan tanggal {target_date.day}\nJangan lupa dikumpul.\n", encoding="utf-8")

        deadlines = personal_rapport.extract_note_deadlines()
        assert len(deadlines) >= 1
        found = any("kecerdasan buatan" in d["task"].lower() for d in deadlines)
        assert found, f"Expected task 'kecerdasan buatan' in deadlines, got: {deadlines}"

        deadline_reply = everyday.check_deadlines()
        assert "kecerdasan buatan" in deadline_reply.lower()

        alert = personal_rapport.urgent_deadline_alert()
        assert alert is not None and "kecerdasan buatan" in alert.lower()


def test_offline_tfidf_semantic_memory():
    import memory
    folder = Path(tempfile.mkdtemp())
    orig_sem, orig_mem = memory.SEMANTIC_FILE, memory.MEMORY_FILE
    orig_embed = memory._get_embedding
    try:
        memory.SEMANTIC_FILE = folder / "memory_semantic.json"
        memory.MEMORY_FILE = folder / "memory.json"
        # Mock offline: _get_embedding returns empty list
        memory._get_embedding = lambda text: []

        items = [
            {"fact": "saya alergi makanan laut dan udang", "saved": "2026-11-10T12:00"},
            {"fact": "kopi kesukaan saya adalah americano panas tanpa gula", "saved": "2026-11-10T12:01"},
            {"fact": "saya bekerja sebagai software engineer", "saved": "2026-11-10T12:02"},
        ]
        memory._save(items)

        # Query that uses synonyms / context ("makanan yang membuat alergi")
        res = memory.retrieve_relevant("makanan yang membuat alergi")
        assert "alergi makanan laut dan udang" in res, f"Expected allergy fact, got: {res}"

        # Query about coffee
        res_coffee = memory.retrieve_relevant("kopi favorit atau kesukaan")
        assert "americano" in res_coffee, f"Expected coffee fact, got: {res_coffee}"
    finally:
        memory.SEMANTIC_FILE, memory.MEMORY_FILE = orig_sem, orig_mem
        memory._get_embedding = orig_embed


def test_notifications_prune_told():
    import time
    now = time.time()
    notifications._told["StaleSender"] = now - 30 * 3600  # 30 hours ago (> 24h)
    notifications._told["FreshSender"] = now - 100        # recent (< 24h)

    notifications._prune_told(now)
    assert "StaleSender" not in notifications._told
    assert "FreshSender" in notifications._told
    notifications._told.pop("FreshSender", None)


if __name__ == "__main__":
    ok = True
    for test in [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]:
        try:
            test()
            print(f"✓ {test.__name__}")
        except Exception as e:
            ok = False
            import traceback
            print(f"✗ {test.__name__}: {e!r}")
            traceback.print_exc()
    print("semua lulus" if ok else "ADA YANG GAGAL")
    sys.stdout.flush()
    os._exit(0 if ok else 1)
