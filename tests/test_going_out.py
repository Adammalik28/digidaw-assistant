"""18 Nov: "coba perbaiki perintah aku pergi atau saya ingin pergi keluar ... tidak hanya mematikan lampu tapi juga layar".
"Saya ingin keluar" got the gold price, twice; "aku pergi" switched off only the lamp. Now going out is understood in many more words, the
screen goes dark with the lamp and comes back with the user (a key doesn't wake it in Hyprland), "tidak jadi" puts all of it back, and the
goodbye knows where to and whether it rains. Also what the same day's log showed: a woman's voice in the middle of the news, the welcome
that took the user's turn after the chime, "tutup hasil screenshot" closing the file manager, an answer to the Bluetooth question not
understood. Nothing real is touched: the screen, the lamp, the player and the voice are all stand-ins."""
import contextlib
import datetime
import os
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import assist
import brain
import config
import core
import home_auto
import local_router
import media
import metrics
import pc_control
import presence
import tts
import undo
from test_round_11nov import replaced

T = config.USER_TITLE


def _skills(done, playing=False):
    def media_control(**args):
        done.append(("media_control", args))
        return ("Media di-pause, Tuan." if playing else "Tidak ada media yang sedang diputar, Tuan.") if args.get("action") == "pause" else "ok"
    skills = {name: (lambda name=name: lambda **args: done.append((name, args)) or "ok")() for name in ("bluetooth", "lamp_power", "set_volume")}
    return {**skills, "media_control": media_control}


def test_going_out_is_understood_in_the_words_people_use():
    for said, where in (("aku pergi", ""), ("saya ingin keluar", ""), ("saya ingin pergi keluar", ""), ("saya mau pergi keluar", ""),
                        ("aku mau keluar dulu", ""), ("aku berangkat kuliah", "kuliah"), ("aku mau ke kampus", "kampus"),
                        ("aku pergi ke warung dulu", "warung"), ("aku otw kampus", "kampus"), ("saya pamit", ""), ("pergi dulu ya", ""),
                        ("aku keluar beli makan", "beli makan"), ("aku mau ke rumah teman dulu", "rumah teman"), ("mau keluar", ""),
                        ("keluar sebentar ya", ""), ("aku tinggal dulu ya", ""), ("saya ingin keluar dari kamar", ""), ("aku cabut dulu", "")):
        expected = ("leaving", {"where": where} if where else {})
        assert brain._route(said) == expected, (said, brain._route(said))
    # what only sounds like it
    for said in ("aku pergi ke workspace 2", "saya ingin keluar dari mode senyap", "aku mau jalankan program", "aku mau ke youtube",
                 "aku mau ke halaman berikutnya", "keluar", "jalan", "aku mau ke chat aldy", "saya mau ke lagu berikutnya",
                 "aku mau keluar dari grup", "aku kuliah dulu", "aku mau main game"):
        got = brain._route(said)
        assert not got or got[0] != "leaving", (said, got)
    assert brain._route("saya mau pergi tidur") == ("go_to_sleep", {})
    assert brain._route("keluar dari layar penuh") in (("media_control", {"action": "fullscreen"}), ("window_action", {"action": "maximize"})), \
        "full screen, not going out (which of the two: whether Digidaw's player is open)"
    assert brain._route("pergi ke workspace 3") == ("switch_workspace", {"workspace": "3"})


def test_the_local_brain_can_choose_going_out_but_not_a_price_nobody_asked_for():
    assert "leaving" in brain.LOCAL_TOOL_NAMES and "arriving" in brain.LOCAL_TOOL_NAMES
    assert not local_router.believable("gold_price", "saya ingin keluar"), "15.24 on 18 Nov: the gold price, twice"
    assert local_router.believable("gold_price", "harga emas hari ini berapa")
    assert local_router.believable("leaving", "saya mau jemput adik") and not local_router.believable("leaving", "buka terminal")
    assert not local_router.believable("exchange_rate", "aku mau pergi")


class _Screen:
    def __init__(self, on=True):
        self.on, self.set = on, []

    def is_on(self):
        return self.on

    def turn(self, on):
        self.set.append(on)
        self.on = on
        return True


@contextlib.contextmanager
def _leave(screen, done, lamp=True, playing=False, grace=90.0, last_input=None):
    """assist.leaving with everything real replaced: the player, the lamp, the screen, the voice, the presence watch."""
    def leave(grace_given=90):
        presence._away_since, presence._leaving_until = time.time(), time.time() + grace
    with contextlib.ExitStack() as stack:
        for change in (replaced(brain, TOOL_MAP=_skills(done, playing)), replaced(media, is_playing=lambda: playing),
                       replaced(home_auto, off_until_back=lambda: lamp), replaced(pc_control, screen_is_on=screen.is_on, set_screen=screen.turn),
                       replaced(tts, is_speaking=lambda: False),
                       replaced(assist, SCREEN_SAY_WAIT=0.2, SCREEN_SAY_LONGEST=1.0, GRACE_SLACK=0.0,
                                _left={"at": 0.0, "paused": False, "lamp": False, "screen": False}),
                       replaced(presence, _away_since=0.0, _leaving_until=0.0, _last_active=time.time(), _watching=True, leave=leave,
                                _last_input=time.time() if last_input is None else last_input),
                       replaced(undo, _done=[], _turn=50)):
            stack.enter_context(change)
        yield


def test_going_out_switches_off_the_lamp_and_the_screen_and_both_come_back():
    screen, done = _Screen(), []
    with _leave(screen, done):
        said = assist.leaving()
        assert "lampu dan layar" in said and "matikan" in said, said
        deadline = time.time() + 5
        while screen.on and time.time() < deadline:
            time.sleep(0.05)
        assert screen.set == [False], f"dark once the goodbye is said: {screen.set}"
        # in Hyprland a key doesn't wake a dark screen: whoever darkened it lights it again when the user is back
        assist._on_return(600, "input", False, time.time() - 600)
        assert screen.set == [False, True] and not assist._left["screen"], screen.set


def test_the_screen_lit_on_the_way_out_goes_dark_again():
    screen, done = _Screen(), []
    with _leave(screen, done, grace=0.6, last_input=time.time() - 60):
        assist.leaving()
        deadline = time.time() + 3
        while not screen.set and time.time() < deadline:
            time.sleep(0.05)
        screen.on = True                         # the touchpad brushed on the way to the door (mouse_move_enables_dpms)
        deadline = time.time() + 4
        while screen.set.count(False) < 2 and time.time() < deadline:
            time.sleep(0.05)
        assert screen.set == [False, False], f"dark again once the steps to the door are over: {screen.set}"


def test_still_using_it_after_saying_so_is_not_darkened_again():
    screen, done = _Screen(), []
    with _leave(screen, done, grace=0.6):
        assist.leaving()
        deadline = time.time() + 3
        while not screen.set and time.time() < deadline:
            time.sleep(0.05)
        screen.on = True

        def typing():                            # changed their mind: still at the laptop
            until = time.time() + 3.5
            while time.time() < until:
                presence._last_input = time.time()
                time.sleep(0.1)
        threading.Thread(target=typing, daemon=True).start()
        time.sleep(3.0)
        assert screen.set == [False], f"someone typing isn't darkened: {screen.set}"


def test_tidak_jadi_right_after_going_out_puts_it_all_back():
    screen, done, restored = _Screen(), [], []
    with _leave(screen, done, playing=True), \
            replaced(home_auto, on_return=lambda *a, **k: restored.append(a), lamp_was_restored=lambda within_seconds=60: False):
        undo.begin_turn()
        said = assist.leaving()
        assert "musik" in said and "lampu dan layar" in said, said
        undo.did("media_control", (lambda: done.append(("media_control", {"action": "play"})), "musiknya"))   # what brain._logged notes for the pause
        undo._done.insert(0, undo._done.pop())   # (the pause happened first)
        assert presence.is_away()
        undo.begin_turn()
        back = undo.never_mind()
        assert not presence.is_away(), "here after all: nobody is welcomed back"
        assert restored and screen.set[-1] is True and done[-1] == ("media_control", {"action": "play"}), (restored, screen.set, done)
        assert "lampu, layar dan musiknya" in back.lower(), back


def test_the_goodbye_knows_where_to_and_the_rain():
    with replaced(assist.time, localtime=lambda *a: time.struct_time((2026, 11, 18, 15, 0, 0, 2, 322, 0))):
        assert "kuliah" in assist._bye("kuliah").lower() and "kerja" in assist._bye("ngantor").lower()
        for _ in range(4):
            bye = assist._bye("warung").lower()
            assert "hati-hati" in bye or "sampai nanti" in bye, bye
    with replaced(assist.time, localtime=lambda *a: time.struct_time((2026, 11, 18, 23, 30, 0, 2, 322, 0))):
        assert "malam" in assist._bye("").lower()
    import weather
    utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, minute=0, second=0, microsecond=0)
    local = utc + datetime.timedelta(hours=7)
    hours = [local + datetime.timedelta(hours=h) for h in range(0, 6)]

    def forecast(rain_at):
        return {"utc_offset_seconds": 7 * 3600, "current": {"precipitation": 0, "weather_code": 1},
                "hourly": {"time": [h.isoformat(timespec="minutes") for h in hours],
                           "precipitation_probability": [90 if i == rain_at else 5 for i in range(len(hours))],
                           "precipitation": [2.0 if i == rain_at else 0 for i in range(len(hours))],
                           "weather_code": [63 if i == rain_at else 1 for i in range(len(hours))]}}
    with replaced(weather, _cache={"key": (0, 0), "at": time.time() - 60, "data": forecast(3)}):
        assert "payung" in assist._rain_note() and "jam" in assist._rain_note(), assist._rain_note()
    with replaced(weather, _cache={"key": (0, 0), "at": time.time() - 2 * 3600, "data": forecast(3)}):
        assert assist._rain_note() == "", "an old forecast says nothing (and nothing is fetched for a goodbye)"
    with replaced(weather, _cache={"key": (0, 0), "at": time.time() - 60, "data": forecast(5)}):
        assert assist._rain_note() == "", "rain only after the coming three hours"


def test_a_lamp_switched_off_for_going_out_comes_back_with_the_automations_off():
    import smarthome
    sent = []
    with replaced(smarthome, has_lamps=lambda: True, set_state=lambda name="", **change: sent.append(change) or "",
                  lamp_power=lambda on=True, name="": sent.append({"power": on}) or ""), replaced(config, LAMP_AUTO=False), \
            replaced(home_auto, _away={"dimmed_at": 0.0, "brightness": None, "looked_at": 0.0, "idle_turned_off": True,
                                       "saved_state": {"brightness": 70}, "asked": True}, _lamp_restored_info={"restored": False, "at": 0.0}):
        home_auto.on_return(600, "input", False, time.time() - 600)
    assert sent == [{"on": True, "brightness": 70}], sent


def test_a_bare_call_after_coming_back_is_not_answered_over_the_command():
    """15.26 on 18 Nov: "Digidaw" after "aku pergi", and "Ya, Tuan? Lampu sudah saya nyalakan kembali." filled the seconds for the command."""
    spoken = []
    c = core.DigidawCore(voice_enabled=False)
    with replaced(tts, speak=lambda text, *a, **k: spoken.append(text)), replaced(core, chime=lambda *a, **k: None), \
            replaced(config, DUCK_MEDIA=False), replaced(presence, touch=lambda how="command": None), \
            replaced(home_auto, lamp_was_restored=lambda within_seconds=60: True):
        now = time.time()
        c.on_heard("Digidaw", now, now + 0.5)
    assert spoken == [] and c.armed_until > time.time(), spoken


# ───────────────────────────── one voice for a whole answer ─────────────────────────────

engine = tts.tts_engine


def _voice_test(folder: Path, stream_ok, prefetch, played, edge_up=True):
    cut = folder / "cut.mp3"
    cut.write_bytes(b"cut")

    def cache_path(text, name):
        return cut if text in [tts.clean_for_speech(w) for w in tts.CUT_SHORT] else folder / f"none_{abs(hash(text))}.mp3"

    def synthesize(text, engines=None, *a, **k):
        return prefetch(text, engines)
    return replaced(engine, _stream_edge=lambda chunk, fallback=True: stream_ok(chunk), _synthesize=synthesize,
                    _play=lambda path: played.append(Path(path).name), _cache_path=cache_path, _speak_sapi=lambda text: played.append("sapi"),
                    _take_fallback=lambda text: None, edge_failed=lambda: None, _prune_cache=lambda: None,
                    edge_down_until=0.0 if edge_up else time.time() + 60), \
        replaced(tts, NEXT_SENTENCE_WAIT=0.2), replaced(config, TTS_ENGINE="edge")


def test_edge_gone_in_the_middle_of_an_answer_is_not_said_in_the_other_voice():
    """14.45 on 18 Nov: the third sentence of the news in a woman's voice, after 12 s of silence."""
    played, asked = [], []
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)

        def prefetch(text, engines):
            asked.append(engines)
            time.sleep(0.5)                          # late
            return None, False
        parts = _voice_test(folder, lambda chunk: chunk.startswith("Kabar") and not played.append(chunk), prefetch, played)
        with parts[0], parts[1], parts[2]:
            engine._stop.clear()
            engine._speak_chunks(["Kabar hari ini ada tiga.", "Xiaomi 18 Pro resmi diluncurkan global.", "Google umumkan aplikasi terbaik."])
    assert played == ["Kabar hari ini ada tiga.", "cut.mp3"], f"Ardi says the voice is gone, and the answer ends: {played}"
    assert all(e == ["edge"] for e in asked), f"what is fetched ahead stays Ardi's: {asked}"
    assert engine._answer_voice is None


def test_the_copy_fetched_ahead_is_still_taken_when_it_comes_meanwhile():
    played = []
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        made = folder / "speech_edge_abc.mp3"

        def prefetch(text, engines):
            time.sleep(0.4)                          # later than NEXT_SENTENCE_WAIT, but before the stream gives up
            made.write_bytes(b"x")
            return made, False

        def stream(chunk):
            if chunk.startswith("Kabar"):
                played.append(chunk)
                return True
            time.sleep(0.6)
            return False
        parts = _voice_test(folder, stream, prefetch, played)
        with parts[0], parts[1], parts[2]:
            engine._stop.clear()
            engine._speak_chunks(["Kabar hari ini ada dua.", "Xiaomi 18 Pro resmi diluncurkan global."])
    assert played == ["Kabar hari ini ada dua.", "speech_edge_abc.mp3"], played


def test_an_answer_begun_in_the_fallback_voice_stays_in_it():
    played, asked = [], []
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)

        def prefetch(text, engines):
            asked.append(engines)
            made = folder / f"speech_piper_{uuid.uuid4().hex[:8]}.wav"
            made.write_bytes(b"x")
            return made, False
        parts = _voice_test(folder, lambda chunk: played.append("EDGE " + chunk) or True, prefetch, played, edge_up=False)
        with parts[0], parts[1], parts[2]:
            engine._stop.clear()
            engine._speak_chunks(["Oke.", "Ada dua pesan baru dari grup kuliah."])
    assert played and all(name.startswith("speech_piper") for name in played), f"no Ardi in the middle of the fallback voice: {played}"
    assert all(e == ["piper", "gtts"] for e in asked), asked


def test_a_one_sentence_answer_while_edge_is_down_is_still_ardis_from_the_cache():
    played = []
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        cached = folder / "oke.mp3"
        cached.write_bytes(b"x")
        parts = _voice_test(folder, lambda chunk: False, lambda text, engines: (None, False), played, edge_up=False)
        with parts[0], parts[1], parts[2], replaced(engine, _cache_path=lambda text, name: cached):
            engine._stop.clear()
            engine._speak_chunks(["Oke."])
    assert played == ["oke.mp3"], played


def test_which_voice_a_recording_is():
    assert tts._voice_of(tts.CACHE_DIR / "abc.mp3") == "edge"
    assert tts._voice_of(tts.AUDIO_DIR / "speech_piper_abc.wav") == "fallback"
    assert tts._voice_of(tts.AUDIO_DIR / "speech_gtts_abc.mp3") == "fallback"
    assert tts._voice_of(tts.AUDIO_DIR / "speech_edge_abc.mp3") == "edge"
    import persona
    assert all(w in persona.warm_phrases() for w in tts.CUT_SHORT), "the apology exists only from the cache: it must be recorded in advance"


# ───────────────────────────── the rest of the day's log ─────────────────────────────

def test_the_answer_to_which_bluetooth_device():
    names = ["Keyboard K380", "realme Buds Air8", "soundcore R50i NC", "Wireless Controller"]
    with replaced(pc_control, _bt_asked={"action": "connect", "names": names, "at": time.time()}):
        assert pc_control.bluetooth_answer("realme Boots") == "realme Buds Air8", "22.30 on 17 Nov"
        assert pc_control.bluetooth_answer("yang kedua") == "realme Buds Air8"
        assert pc_control.bluetooth_answer("soundcore") == "soundcore R50i NC"
        for other in ("tidak", "ya", "buka youtube sekarang juga ya", "lanjutkan musik"):
            assert pc_control.bluetooth_answer(other) is None, other
        done = []
        with replaced(brain, TOOL_MAP=_skills(done)):
            brain.fast_route("realme Boots")
        assert done == [("bluetooth", {"action": "connect", "device": "realme Buds Air8"})], done
    with replaced(pc_control, _bt_asked={"action": "connect", "names": names, "at": time.time() - 120}):
        assert pc_control.bluetooth_answer("realme") is None, "only right after the question"


def test_closing_the_screenshot_closes_the_picture_not_the_file_manager():
    import system_control as sc
    import window_manager
    folder = tempfile.TemporaryDirectory()
    shot = Path(folder.name) / "Digidaw_2026-11-18_15-05-55.png"
    shot.write_bytes(b"png")
    wins = [{"hwnd": "0x1", "title": "Digidaw_2026-11-18_15-05-55.png", "pid": 11, "process": "loupe", "class": "org.gnome.Loupe"},
            {"hwnd": "0x2", "title": "Digidaw_2026-11-18_15-05-55.png", "pid": 12, "process": "loupe", "class": "org.gnome.Loupe"},
            {"hwnd": "0x3", "title": "Screenshots - Thunar", "pid": 13, "process": "thunar", "class": "thunar"}]
    closed, focused, opened = [], [], []
    with replaced(sc, _screenshots=lambda: [shot]), replaced(window_manager, _windows=lambda: list(wins),
                                                               close_window=lambda w: closed.append(w["hwnd"]),
                                                               _force_foreground=lambda hwnd: focused.append(hwnd)), \
            replaced(sc.oscompat, open_path=lambda p: opened.append(p)):
        assert brain._route("tutup hasil screenshot") == ("close_last_screenshot", {})
        assert brain._route("tutup screenshotnya") == ("close_last_screenshot", {})
        said = sc.close_last_screenshot()
        assert closed == ["0x1", "0x2"] and "2 jendela" in said, (closed, said)
        assert "screenshot terakhir" in sc.open_last_screenshot().lower() and focused == ["0x1"] and opened == [], \
            "already open: that window, not a second one"


def test_more_commands_of_the_day():
    assert brain._route("kurangkan 10% volume") == ("volume_down", {"amount": 10})
    assert brain._route("naikkan 20 persen volume") == ("volume_up", {"amount": 20})
    assert brain._route("kurangi pemutaran 1 menit") == ("media_control", {"action": "rewind", "seconds": 60})
    assert not local_router.believable("media_control", "atur resolusi musik 720"), "03.21 on 18 Nov: it played the music instead"
    assert local_router.believable("media_control", "lanjutkan musik")
    import morning_report
    asked = []
    with replaced(morning_report, _fetch=lambda topic: asked.append(topic) or []):
        said = morning_report.latest_news("indonesia munculkan")
    assert asked == ["indonesia"] and "munculkan" not in said, (asked, said)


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
