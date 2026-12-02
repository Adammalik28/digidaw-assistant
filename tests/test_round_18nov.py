"""18 Nov: lebih banyak variasi respons manusiawi (persona.REWRITES/TOLD/_remark, small_talk,
penolakan tawaran manusiawi di personal_rapport/brain/core/safety, wake_up bersih,
LOCAL_TONE_EXAMPLES aktif, dan sinkronisasi TTS cache)."""
import datetime
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import agenda
import ai_skills
import alarms
import brain
import config
import core
import everyday
import health_tracker
import hud_server
import jadwal_kuliah
import morning_report
import persona
import personal_rapport
import safety
import sleep_assistant
import smarthome
import tts
from test_morning_report import fresh_voice
from test_round_11nov import replaced

T = config.USER_TITLE


def test_add_title_does_not_split_abbreviations():
    with replaced(config, ADDRESS_STYLE="kamu"):
        song = "Ariana Grande - Love Me Harder ft. The Weeknd, silakan dinikmati."
        out = persona._add_title(song)
        assert "ft, " not in out and out.endswith(f", {T}.") and T in out, out
        mr = persona._add_title("Memutar The Killers - Mr. Brightside.")
        assert "Mr," not in mr and mr.endswith(f", {T}."), mr


def test_new_daily_rewrites_and_told_have_diverse_wordings():
    with fresh_voice():
        samples = [
            (f"Realme Buds Air8 tersambung, {T}.", ["Realme Buds Air8"]),
            (f"Realme Buds Air8 terputus, {T}.", ["Realme Buds Air8"]),
            (f"Disambungkan ke yang mana, {T}? Yang dikenal: Keyboard K380, realme Buds Air8.", ["Keyboard K380", "realme Buds Air8", "?"]),
            (f"Baterai 45 persen, memakai baterai, cukup sekitar 2 jam 10 menit lagi, {T}.", ["45", "memakai baterai", "2 jam 10 menit lagi"]),
            (f"Internet cukup, {T}: unduh sekitar 16 megabit per detik, respons 25 milidetik.", ["cukup", "16", "25"]),
            (f"Semua normal, {T}. CPU 12 persen; RAM 41 persen.", ["12", "41"]),
            (f"Maju 1 menit, {T}.", ["1 menit"]),
            (f"Melompat ke 2 menit 30 detik, {T}.", ["2 menit 30 detik"]),
            (f"Layar saya nyalakan, {T}.", ["nyala"]),
            (f"Tidak ada media yang sedang diputar, {T}.", []),
            (f"Tidak ada jadwal dalam 30 hari ke depan, {T}.", ["30 hari ke depan"]),
            (f"Alarm dimatikan, {T}.", ["alarm"]),
            (f"Cari apa, {T}?", ["?"]),
            (f"Acaranya apa, {T}?", ["?"]),
        ]
        for raw, must in samples:
            varied = persona.variants(raw, tries=40)
            assert len(varied) >= 3, (raw, varied)
            for v in varied:
                for token in must:
                    assert token.lower() in v.lower(), (raw, v, token)

        for raw in (f"Pengisi daya terhubung, {T}.", f"Pengisi daya dicabut, {T}.",
                    f"Baterai sudah terisi penuh, {T}.", f"Waktu habis, {T}."):
            told_set = {persona.announcement(raw) for _ in range(25)}
            assert len(told_set) >= 3, (raw, told_set)


def test_contextual_marathon_and_weather_remarks():
    with fresh_voice(hour=14), replaced(hud_server, _latest={"weather": {"condition": "Hujan ringan di sekitar"}}):
        out = persona.speak(f"Lampu mode santai: hangat dan lembut, {T}.")
        assert "hujan" in out.lower(), out
        # Next reply respects REMARK_GAP
        out2 = persona.speak(f"Memutar Musik Santai, {T}.")
        assert "hujan" not in out2.lower(), out2

    with fresh_voice(hour=14):
        now = time.time()
        persona._state.update(session_at=now - persona.MARATHON_SECONDS - 10,
                              session_count=persona.MARATHON_MIN_REPLIES,
                              session_last_replies=0,
                              break_day="")
        out = persona.speak(f"Membuka terminal, {T}.")
        assert any(w in out.lower() for w in ("minum", "regangkan", "fokus")), out


def test_soft_offer_declines_sound_human():
    try:
        personal_rapport.handle_emotion("pusing nih")
        declined = safety.cancel()
        assert "dibatalkan" not in declined.lower() and "Aksi '" not in declined, declined

        personal_rapport.handle_emotion("aduh capek banget")
        declined2 = safety.cancel()
        assert "dibatalkan" not in declined2.lower() and "Aksi '" not in declined2, declined2

        with replaced(brain.memory, learnable=lambda text: "menyukai kopi pahit"), \
             replaced(brain.memory, about_you=lambda f: f"kamu {f}"):
            q = brain.memory_question("aku suka kopi pahit")
            assert q and safety.has_pending(), q
            declined3 = safety.cancel()
            assert "dibatalkan" not in declined3.lower() and "Aksi '" not in declined3, declined3
    finally:
        safety.cancel()


def test_small_talk_routes_and_varied_replies():
    import routes
    with replaced(everyday, _part_of_day=lambda: "pagi"):
        assert "Selamat pagi" in everyday.small_talk("part", "pagi")
    for kind, must in (("thanks", lambda s: "sama-sama" in s.lower()),
                       ("praise", lambda s: "terima kasih" in s.lower() or "makasih" in s.lower())):
        got = {everyday.small_talk(kind) for _ in range(25)}
        assert len(got) >= 3 and all(must(x) for x in got), (kind, got)
    for kind in ("hello", "how", "doing", "apology"):
        got = {everyday.small_talk(kind) for _ in range(25)}
        assert len(got) >= 3, (kind, got)
    assert brain._route("lagi ngapain digidaw") == ("small_talk", {"kind": "doing"})
    assert brain._route("maaf ya digidaw") == ("small_talk", {"kind": "apology"})
    assert brain._route("apa") is None, "'apa' alone must not match small_talk doing"


def test_wake_up_cleans_place_and_marks_morning_briefing_done():
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory() as folder, \
         replaced(core, BRIEFING_STATE=Path(folder) / "startup_state.json"), \
         replaced(sleep_assistant, ld=None), \
         replaced(smarthome, has_lamps=lambda: False), \
         replaced(alarms, is_ringing=lambda: False), \
         replaced(ai_skills, weather_data=lambda: {"place": "Kota Contoh desa", "condition": "Hujan ringan di sekitar", "temp": "30°C"}), \
         replaced(jadwal_kuliah, day_sentence=lambda d: ""), \
         replaced(agenda, upcoming=lambda days=1: []):
        fixed_dt = datetime.datetime(2026, 11, 18, 10, 59, 0)

        class _FakeDT(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_dt

        fake_dt_mod = SimpleNamespace(datetime=_FakeDT, date=datetime.date, timedelta=datetime.timedelta)
        with replaced(sleep_assistant, datetime=fake_dt_mod), \
             replaced(config, ADDRESS_STYLE="kamu"):
            import re
            reply = sleep_assistant.wake_up()
            assert "desa" not in reply.lower() and "Kota Contoh" in reply, reply
            assert not re.search(r"\b(?:saya|anda)\b", reply.lower()), reply
            assert not core._briefing_due(), "wake_up before noon marks morning briefing done to avoid repeating it 1 minute later"


def test_local_tone_examples_and_wait_words_sync():
    prompt = brain._local_system_prompt(False)
    assert "User:" in prompt and "Contoh nada" in prompt, prompt
    assert all(len(w.split()) <= 3 for w in core.FILLERS)
    assert all(w in tts.WAIT_WORDS for w in core.FILLERS)
    assert tts.CACHE_MAX_FILES >= 6000
    phrases = persona.warm_phrases()
    assert phrases[0] == persona._pronouns(f"Selamat pagi, {T}. Selamat datang kembali.")
    assert set(persona.WELCOME) <= set(phrases[:30])
    assert any("Bluetooth" in p or "tersambung" in p for p in phrases), "new daily replies included in warm_phrases"


def test_screenshot_and_images_never_fallback_to_browser():
    import linux_desktop as ld
    import oscompat
    import system_control as sc
    assert ld.is_image_path("/tmp/shot.png") and ld.is_image_path("file:///tmp/shot.JPG")
    assert not ld.is_image_path("https://example.com/a.png") and not ld.is_image_path("/tmp/notes.txt")
    launched = []
    with replaced(ld, spawn=lambda args, cwd=None: launched.append(list(args)) or True), \
         replaced(ld, out=lambda args, timeout=5: "brave-browser.desktop"), \
         replaced(ld, image_viewer=lambda: "/usr/bin/loupe"):
        assert ld.open_image("/tmp/Digidaw_shot.png")
        assert launched[-1] == ["/usr/bin/loupe", "/tmp/Digidaw_shot.png"], launched
    launched.clear()
    with replaced(ld, spawn=lambda args, cwd=None: launched.append(list(args)) or True), \
         replaced(ld, out=lambda args, timeout=5: "org.gnome.Loupe.desktop"), \
         replaced(ld, image_viewer=lambda: "/usr/bin/loupe"):
        if oscompat.IS_LINUX:
            oscompat.open_path("/tmp/Digidaw_shot.png")
            assert launched[-1] == ["xdg-open", "/tmp/Digidaw_shot.png"], launched
    with tempfile.TemporaryDirectory() as folder, \
         replaced(config, SCREENSHOT_DIR=folder), \
         replaced(oscompat, open_path=lambda p: launched.append(str(p))), \
         replaced(sc, bring_forward=lambda *a: None):
        shot = Path(folder) / "Digidaw_2026-11-18_14-46-14.png"
        shot.write_bytes(b"PNG")
        res = sc.open_last_screenshot()
        assert "screenshot terakhir" in res.lower() and str(shot) == launched[-1], (res, launched)
    for phrase in ("buka hasil screenshot", "hasil screenshot", "buka hasil screenshoot", "lihat screenshot terakhir", "buka screenshotnya"):
        assert brain._route(phrase) == ("open_last_screenshot", {}), (phrase, brain._route(phrase))
    assert brain._route("buka screenshot") == ("open_folder", {"name": "screenshots"})
    assert brain._route("buka folder screenshot") == ("open_folder", {"name": "screenshots"})
    with replaced(sc, _last_screenshot_at=time.time()):
        assert brain._route("buka gambar tadi") == ("open_last_screenshot", {})
        assert brain._route("hasilnya") == ("open_last_screenshot", {})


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
