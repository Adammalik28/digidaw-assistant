"""What the log of 6-7 Nov showed: slower answers from new wordings, holds at the start of an answer, commands Google couldn't read, and small things said or done wrong.
No sound, no network, nothing opened; files are temporary."""
import contextlib
import datetime
import json
import os
import queue
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import aec
import alarms
import config
import core
import events
import local_llm
import local_stt
import media
import morning_report as m
import notifications
import pc_control
import persona
import quick_facts
import safety
import stt
import system_control as sc
import tts
import web_agent
import window_manager
import window_manager_linux as wm

T = config.USER_TITLE
config.PERSONA_REMARKS = False


@contextlib.contextmanager
def replaced(owner, **values):
    old = {name: getattr(owner, name) for name in values}
    for name, value in values.items():
        setattr(owner, name, value)
    try:
        yield
    finally:
        for name, value in old.items():
            setattr(owner, name, value)


@contextlib.contextmanager
def fresh_voice():
    recent = list(persona._state["recent"])
    keep = {k: persona._state[k] for k in ("replies", "last_title", "last_at", "last", "raw", "raw_at", "remark_at", "late_day")}
    persona._state.update(replies=0, last_title=0, last_at=time.time(), last="", raw="", raw_at=0.0)
    persona._state["recent"].clear()
    persona.forget_said()
    try:
        yield
    finally:
        persona._state.update(keep)
        persona._state["recent"].clear()
        persona._state["recent"].extend(recent)


# ── a voice that is ready comes first ──

def test_a_ready_voice_beats_a_new_wording():
    raw = f"Membuka firefox, {T}."
    ready = "Firefox sudah terbuka."
    with fresh_voice(), replaced(persona, variants=lambda reply: [ready, "Firefox sudah siap.", "Ini Firefox-nya."]):
        with replaced(persona, is_cached=lambda text: text == ready):
            assert persona._plain(persona.speak(raw)) == ready, "on 6 Nov a new wording won: from 57% to 31% from the cache, 0 to 1.4 s to the voice"


def test_the_same_ready_voice_right_again_gives_way_to_a_new_wording():
    """21 Nov, the user: replies as varied as possible ("Sekarang merah" answered 9 of 31 "lampu merah"). A wording said a moment ago isn't
    said again because it is the one ready; the new one is said, and the one after it is recorded meanwhile."""
    raw = f"Membuka firefox, {T}."
    ready = "Firefox sudah terbuka."
    prepared = []
    with fresh_voice(), replaced(persona, variants=lambda reply: [ready, "Firefox sudah siap.", "Ini Firefox-nya."], prepare_voice=prepared.extend):
        persona._state["recent"].append(ready)            # said a moment ago, but not the very last thing
        persona._state["last"] = "something else"
        persona.mark_said(ready)
        with replaced(persona, is_cached=lambda text: text == ready):
            said = persona._plain(persona.speak(raw))
    assert said in ("Firefox sudah siap.", "Ini Firefox-nya."), said
    assert prepared and prepared[0] not in (ready, said), prepared


def test_a_new_ready_wording_beats_an_old_ready_one():
    raw = f"Membuka firefox, {T}."
    old, new = "Firefox sudah terbuka.", "Nih, Firefox-nya."
    with fresh_voice(), replaced(persona, variants=lambda reply: [old, new, "Ini Firefox-nya."]):
        persona._state["recent"].append(old)
        with replaced(persona, is_cached=lambda text: text in (old, new)):
            assert persona._plain(persona.speak(raw)) == new


def test_not_the_very_last_wording_while_another_is_ready():
    raw = f"Membuka firefox, {T}."
    one, two = "Firefox sudah terbuka.", "Nih, Firefox-nya."
    with fresh_voice(), replaced(persona, variants=lambda reply: [one, two, "Ini Firefox-nya."]):
        with replaced(persona, is_cached=lambda text: text in (one, two)):
            said = [persona._plain(persona.speak(raw)) for _ in range(8)]
        assert all(a != b for a, b in zip(said, said[1:])), said


def test_nothing_ready_is_still_fresh():
    raw = f"Membuka firefox, {T}."
    with fresh_voice(), replaced(persona, is_cached=lambda text: False):
        said = [persona._plain(persona.speak(raw)) for _ in range(4)]
    assert len(set(said)) == 4, said


def test_the_title_on_a_long_silence_still_comes():
    raw = f"Membuka firefox, {T}."
    with fresh_voice():
        persona._state["last_at"] = time.time() - persona.TITLE_AFTER_IDLE - 1
        with replaced(persona, is_cached=lambda text: T not in text):
            assert T in persona.speak(raw), "the first words after a while name the user, even if that voice has to be made"


def _warm_batches(folder, phrases, max_batches):
    """Run the real cache loop inline; advance only the waits between batches."""
    batches = [[]]

    class InlineThread(threading.Thread):
        start = threading.Thread.run

    class EndOfWindow(Exception):
        pass

    def sleep(seconds):
        if seconds == 0:  # pause between recordings
            return
        assert seconds == tts.WARM_EVERY_SECONDS, seconds
        if len(batches) == max_batches:
            raise EndOfWindow  # a full daily quota normally keeps scheduling batches until tomorrow
        batches.append([])

    def synth(chunk, path, **kwargs):
        path.write_bytes(b"x")
        batches[-1].append(chunk)

    with replaced(tts, CACHE_DIR=folder, WARM_STATE=folder / "state.json", _protected_cache=set(),
                  threading=SimpleNamespace(Thread=InlineThread), time=SimpleNamespace(sleep=sleep)), \
            replaced(tts.tts_engine, _synth_edge=synth, edge_ok=lambda: True, speaking=False, _stop=threading.Event()), \
            replaced(config, TTS_ENGINE="edge"), contextlib.suppress(EndOfWindow):
        tts.warm_cache(phrases, pause=0)
    return batches


def test_the_voice_cache_keeps_filling():
    phrases = [f"Kalimat nomor {i}." for i in range(5)]
    with tempfile.TemporaryDirectory() as folder, replaced(tts, WARM_PER_RUN=2, WARM_PER_DAY=100):
        folder = Path(folder)
        assert _warm_batches(folder, phrases, max_batches=4) == [phrases[:2], phrases[2:4], phrases[4:]]
        assert json.loads((folder / "state.json").read_text())["count"] == len(phrases)


def test_the_day_limit_is_kept():
    phrases = [f"Kalimat nomor {i}." for i in range(5)]
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        (folder / "state.json").write_text('{"day": "%s", "count": %d}' % (datetime.date.today().isoformat(), tts.WARM_PER_DAY - 1))
        assert _warm_batches(folder, phrases, max_batches=2) == [phrases[:1], []]
        assert json.loads((folder / "state.json").read_text())["count"] == tts.WARM_PER_DAY


# ── not held in the first seconds ──

def _may_listen_with(voice_seconds: float) -> list:
    seen = []
    real_feed = aec.Listener.feed

    def feed(self, frame, level, predicted, now, may_listen=True):
        seen.append(may_listen)
        return None

    class Recorder:
        def __init__(self, blocks):
            self.stdout, self.blocks = self, blocks

        def read(self, count):
            self.blocks -= 1
            if self.blocks < 0:
                aec._stopping.set()
                return b""
            return bytes(count)

        def poll(self):
            return 0

        def kill(self):
            pass

        def wait(self):
            pass
    streams = iter([Recorder(20), Recorder(20)])
    before = len(aec._listeners)
    aec._stopping.clear()
    with replaced(aec, _devices=lambda: ("mic", "speaker"), _open_stream=lambda device: next(streams), LEARNED_SECONDS=0), \
            replaced(aec.Listener, feed=feed), replaced(tts, is_speaking=lambda: True, voice_seconds=lambda: voice_seconds):
        try:
            aec._listen(queue.Queue())
        finally:
            aec._stopping.clear()
            del aec._listeners[before:]
    assert real_feed is aec.Listener.feed
    return seen


def test_nothing_held_at_the_start_of_an_answer():
    assert _may_listen_with(1.0) and not any(_may_listen_with(1.0)), "7-8 Nov: 104 of 159 holds came in the first 3 s, the unread stops there were mostly false"
    assert all(_may_listen_with(3.0)), "every \"cukup\" Google read came at 3 s or later: it must be heard there"
    assert all(_may_listen_with(aec.LISTEN_AFTER_SECONDS + 1))


def test_a_filter_that_runs_away_starts_over():
    made = []
    real = aec.EchoCanceller

    class Wild(real):
        def __init__(self):
            super().__init__()
            made.append(self)

        def process(self, speaker, mic, learn=True):
            return mic, np.full(speaker.shape, 3_000_000.0) if len(made) == 1 else np.zeros(speaker.shape)

    class Recorder:
        def __init__(self, blocks):
            self.stdout, self.blocks = self, blocks

        def read(self, count):
            self.blocks -= 1
            if self.blocks < 0:
                aec._stopping.set()
                return b""
            return bytes(count)

        def poll(self):
            return 0

        def kill(self):
            pass

        def wait(self):
            pass
    streams = iter([Recorder(12), Recorder(12)])
    fed = []
    before = len(aec._listeners)
    aec._stopping.clear()
    with replaced(aec, EchoCanceller=Wild, _devices=lambda: ("mic", "speaker"), _open_stream=lambda device: next(streams)), \
            replaced(aec.Listener, feed=lambda self, frame, level, predicted, now, may_listen=True: fed.append(predicted)), replaced(tts, is_speaking=lambda: True, voice_seconds=lambda: 9):
        try:
            aec._listen(queue.Queue())
        finally:
            aec._stopping.clear()
            del aec._listeners[before:]
    assert len(made) == 2, "learned again"
    assert fed and max(fed) < aec.LOUDEST_ECHO, "what it predicted then is never used"


def test_the_clock_starts_with_the_sound():
    engine = tts.tts_engine
    engine.speaking, engine.voice_since = True, 0.0
    assert tts.voice_seconds() == 0.0, "Edge may still be making it"
    engine.voice_since = time.time() - 2
    assert 1.9 < tts.voice_seconds() < 2.5
    engine.speaking = False
    assert tts.voice_seconds() == 0.0
    engine.voice_since = 0.0


# ── when Google reads nothing ──

def test_the_second_ear_takes_only_a_known_command():
    for heard, expected in (("matikan musik", "matikan musik"), ("Digidaw, turunkan volume", "Digidaw, turunkan volume"), ("la la la la", ""), ("terima", ""), ("", ""), (None, "")):
        with replaced(local_stt, speech_in=lambda audio: heard):
            assert stt.stt_engine._second_ear(object(), 3.0) == expected, heard


def test_the_second_ear_never_breaks_anything():
    def broken(audio):
        raise RuntimeError("model gone")
    with replaced(local_stt, speech_in=broken):
        assert stt.stt_engine._second_ear(object(), 3.0) == ""


def _recognize(google: str, expected: bool, duration: float = 3.0) -> tuple[str, list]:
    asked = []
    engine = stt.stt_engine
    with replaced(engine, _recognize=lambda audio: google, needs_full_text=lambda: expected, _second_ear=lambda audio, d: asked.append(d) or "matikan musik", online=True), \
            replaced(config, STT_PRIVACY_MODE=False):
        return engine._recognize_smart(object(), duration), asked


def test_asked_only_when_waiting_and_google_had_nothing():
    text, asked = _recognize("", True)
    assert asked and text == "matikan musik"
    assert _recognize("buka firefox", True)[1] == [], "Google heard it"
    assert _recognize("", False)[1] == [], "nobody is waiting for this"
    assert _recognize("", True, duration=0.4)[1] == [], "too short for a command"


# ── what is said ──

def test_an_address_is_not_read_out():
    with fresh_voice():
        for wording in persona.variants(f"Membuka https://www.idntimes.com/men/attitude/asal-usul-nama-00-qftx, {T}.", tries=40):
            assert "idntimes.com" in wording.lower() and "https" not in wording.lower() and "attitude" not in wording, wording
        assert any("Firefox" in w for w in persona.variants(f"Membuka firefox, {T}.", tries=10))


def test_closing_everything_names_apps_as_people_know_them():
    wins = [{"class": "com.ktechpit.whatsie", "process": "whatsie"}, {"class": "thunar", "process": "thunar"}, {"class": "wasistlos", "process": "wasistlos"}]
    asked = []
    with replaced(window_manager, closable_windows=lambda: wins), replaced(safety, guard=lambda what, fn, **k: asked.append(what) or what):
        sc.close_all_apps()
    assert "WhatsApp" in asked[0] and "File manager" in asked[0] and "WhatsApp Bisnis" in asked[0] and "ktechpit" not in asked[0], asked


def test_a_discord_channel_is_said_without_its_symbols():
    item = {"summary": "NotifyMe (#📢〢stream-info, IMPORTANT)", "body": "halo", "app": "discord"}
    assert notifications._name(item) == "NotifyMe di IMPORTANT"
    assert notifications._name({"summary": "Budi (#umum)", "body": "halo", "app": "discord"}) == "Budi"
    assert notifications._name({"summary": "Kelas TI", "body": "Sari: halo", "app": "whatsapp"}) == "grup Kelas TI"


def test_the_sleep_timer_says_what_really_happened():
    with replaced(media, media_control=lambda action: f"Media di-pause, {T}."):
        assert "Musik saya hentikan" in sc._stop_music_for_sleep()
    with replaced(media, media_control=lambda action: f"Tidak ada media yang sedang diputar, {T}."):
        said = sc._stop_music_for_sleep()
        assert "sudah berhenti" in said and "Tidak ada media" not in said
    told = []
    with replaced(alarms, _say=lambda text, level="reminder": told.append(text)):
        alarms._fire({"action": lambda: "Kalimat lengkap.", "label": "Sleep timer", "says_itself": True})
        alarms._fire({"action": lambda: "hasil", "label": "Label"})
    assert told == ["Kalimat lengkap.", "Label. hasil"]
    assert {persona.announcement(f"Musik saya hentikan karena waktunya habis, {T}.") for _ in range(20)} - {f"Musik saya hentikan karena waktunya habis, {T}."}


def test_a_fan_on_its_way_says_so():
    with replaced(pc_control.shutil, which=lambda name: "/usr/bin/nbfc"), replaced(pc_control.ld, out=lambda *a, **k: "Temperature : 45.00\nAuto Control Enabled : false\nCurrent Fan Speed : 48.00\nTarget Fan Speed : 5.00\n"):
        said = pc_control.fan_speed()
    assert "48" in said and "menuju 5" in said, said
    with replaced(pc_control.shutil, which=lambda name: "/usr/bin/nbfc"), replaced(pc_control.ld, out=lambda *a, **k: "Temperature : 45.00\nAuto Control Enabled : false\nCurrent Fan Speed : 50.00\nTarget Fan Speed : 50.00\n"):
        assert "mode manual" in pc_control.fan_speed()


def test_a_number_nobody_saved_is_not_read_out():
    for who in ("+62 859-2421-1694", "081257898910"):
        assert notifications._name({"summary": who, "body": "halo", "app": "wasistlos"}) == "nomor tak dikenal berakhiran 8 9 1 0" if who.endswith("8910") else True
    said = notifications._name({"summary": "+62 859-2421-1694", "body": "halo", "app": "wasistlos"})
    assert said == "nomor tak dikenal berakhiran 1 6 9 4" and "+62" not in said
    assert notifications._name({"summary": "Kelas 2026", "body": "halo", "app": "whatsapp"}) == "Kelas 2026"


def test_bluetooth_believes_what_it_sees():
    calls = []
    out = {"info": "Connected: yes"}

    def run(args, timeout=0):
        calls.append(args)
        return False                     # bluetoothctl answered too late
    def read(args, timeout=0):
        if args[1] == "devices":
            return "Device AA:BB realme Buds Air8"
        if args[1] == "info":
            info, out["info"] = out["info"], "Connected: no"        # connected at the check, gone a moment later
            return info
        return ""
    with replaced(pc_control.ld, run=run, out=read), replaced(pc_control.time, sleep=lambda s: None):
        said = pc_control.bluetooth("disconnect", "realme")
    assert "terputus" in said and "tidak bisa" not in said, said
    with replaced(pc_control.ld, run=lambda *a, **k: False, out=lambda args, timeout=0: "Device AA:BB realme Buds Air8" if args[1] == "devices" else "Connected: yes"), \
            replaced(pc_control.time, sleep=lambda s: None):
        assert "tidak bisa" in pc_control.bluetooth("disconnect", "realme"), "really still connected: it says so"


def test_loud_music_is_not_a_runaway_filter():
    assert aec.LOUDEST_ECHO > 63119 * 2, "loud music reached 63119 on 8 Nov; a real runaway was 2 million"


def test_listening_for_a_day_ends_by_itself():
    import logfile
    with tempfile.TemporaryDirectory() as folder, replaced(config, STATE_DIR=Path(folder), LOG_OVERHEARD=False):
        (Path(folder) / "logs").mkdir()
        assert not logfile.overhearing()
        (Path(folder) / config.OVERHEARD_UNTIL_FILE).write_text('{"until": %f}' % (time.time() + 60))
        assert logfile.overhearing()
        (Path(folder) / config.OVERHEARD_UNTIL_FILE).write_text('{"until": %f}' % (time.time() - 1))
        assert not logfile.overhearing()


def test_moving_with_no_place_asks():
    assert "berapa" in wm.move_to_workspace("", "musik")


def test_a_number_answers_which_window():
    wins = [{"hwnd": "1", "title": "digidaw", "workspace": "2", "class": "kitty", "process": "kitty"},
            {"hwnd": "2", "title": "lain", "workspace": "2", "class": "kitty", "process": "kitty"}]
    closed = []
    with replaced(wm, close_window=lambda w: closed.append(w["hwnd"]) or True, _force_foreground=lambda h: None):
        wm.ask_which_window("close", "Terminal", "terminal", wins)
        said = wm.answer_which_window("jam 01")
    assert closed == ["1"] and "digidaw" in said, (said, closed)        # (8 Nov: "jam 01" told the time)


def test_a_list_keeps_its_numbers():
    said = persona._add_title("Ada 2 Terminal yang terbuka: 1. digidaw (workspace 2), 2. lain (workspace 2). Mau tutup yang mana?")
    assert "1. digidaw" in said and "2), " in said and f", {T}." in said, said


def test_a_site_by_its_name():
    assert all("TikTok" in w and ".com" not in w for w in persona.variants(f"Membuka tiktok.com, {T}.", tries=20))
    assert persona.song_title("Chase Atlantic - Consume [ feat.Goon Des Garcons ]") == "Chase Atlantic - Consume feat. Goon Des Garcons"


def test_the_laptops_own_sound_is_recognised():
    now = time.time()
    with replaced(aec, _recent=__import__("collections").deque(maxlen=1000)):
        aec._ready.set()
        try:
            for i in range(30):        # a video: the filter takes out 90% of what the microphone hears
                aec._recent.append((now - 1 + i * 0.03, 100.0, 10.0, 95.0))
            assert 0.85 < aec.own_sound_share(now - 1, now) <= 0.9
            aec._recent.clear()
            for i in range(30):        # someone speaking over a quiet video: most of it stays
                aec._recent.append((now - 1 + i * 0.03, 100.0, 70.0, 40.0))
            assert aec.own_sound_share(now - 1, now) < stt.OWN_SOUND_SHARE
            aec._recent.clear()
            for i in range(30):        # nothing from the speakers: a person, it can't tell anything
                aec._recent.append((now - 1 + i * 0.03, 100.0, 100.0, 0.0))
            assert aec.own_sound_share(now - 1, now) is None
        finally:
            aec._ready.clear()
        assert aec.own_sound_share(now - 1, now) is None, "the filter not working yet: never a reason to ignore anyone"


def test_a_phrase_from_the_laptop_is_never_sent():
    sent = []

    class Pool:
        def __init__(self, *a, **k):
            pass

        def shutdown(self, *a, **k):
            pass

        def submit(self, fn, *a):
            if getattr(fn, "__name__", "") == "_recognize_smart":      # (the voice of a phrase is scored beside it: not what this counts)
                sent.append(a)
            from concurrent.futures import Future
            f = Future()
            f.set_result("")
            return f
    engine = stt.stt_engine
    phrases = queue.Queue()
    phrases.put((b"", time.time() - 2, time.time() - 0.5))
    phrases.put((b"", time.time() - 2, time.time() - 0.5))
    shares = iter([0.9, 0.3])

    def own(started, ended):
        try:
            return next(shares)
        except StopIteration:
            engine._running.clear()
            return None
    with replaced(engine, _phrases=phrases, _own_sound=own), replaced(stt, ThreadPoolExecutor=Pool):
        engine._running.set()
        threading.Thread(target=lambda: (time.sleep(1), engine._running.clear()), daemon=True).start()
        engine._recognize_loop(lambda *a: None)
    assert len(sent) == 1, "the video's phrase was dropped, the other one went on"


def test_seeking_in_any_player():
    moved = []
    with replaced(media, _yt_status=lambda: None), replaced(media.ld, media_seek=lambda delta: moved.append(delta) or True):
        assert media.media_control("forward", 60) == f"Maju 1 menit, {T}."
        assert media.media_control("rewind", 90) == f"Mundur 1 menit 30 detik, {T}."
        assert media.media_control("forward", 10) == f"Maju 10 detik, {T}."
    assert moved == [60, -90, 10], moved
    with replaced(media, _yt_status=lambda: None), replaced(media.ld, media_seek=lambda delta: False):
        assert "Tidak ada media" in media.media_control("forward", 10)


def test_the_seek_command_goes_to_playerctl():
    ran = []
    with replaced(media.ld, out=lambda args, timeout=5: "spotify\nchromium.instance7\nwasistlos", run=lambda args, timeout=5, input=None: ran.append(args) or type("R", (), {"returncode": 0})()):
        assert media.ld.media_seek(60) and media.ld.media_seek(-30)
    assert ran[0][-2:] == ["position", "60+"] and ran[1][-2:] == ["position", "30-"], ran


def test_a_yes_or_no_nobody_asked_for_is_not_answered():
    c = core.DigidawCore(voice_enabled=False)
    counted, answered = [], []
    c._process = lambda text, source: answered.append(text)
    real_count = core.metrics.count
    core.metrics.count = lambda name, *a: counted.append(name)
    try:
        with replaced(core.safety, has_pending=lambda: False), replaced(core.brain, _dialog=[]), replaced(core.notifications, offered=lambda: None):
            for word in ("tidak", "iya", "ya dong", "nggak"):
                c.armed_until = time.time() + 5
                now = time.time()
                c.on_heard(word, now - 1, now - 0.2)
    finally:
        core.metrics.count = real_count
    assert counted.count("oke_tanpa_jawaban") == 4 and not answered, (counted, answered)
    with replaced(core.safety, has_pending=lambda: False), replaced(core.brain, _dialog=[{"reply": "Mau saya bacakan?", "at": time.time()}]):
        assert c._question_open(), "a question was open: the answer is for it, and isn't dropped"


def test_an_announcement_starts_with_a_capital():
    said = persona.announcement(f"{T}, +62 859-2421-1694 kirim pesan WhatsApp. Mau saya bacakan?")
    assert said[0].isupper(), said


def test_closing_the_music_with_an_app():
    closed = []
    with replaced(sc, close_application=lambda name: closed.append(name) or f"{name} ditutup."), replaced(media, media_control=lambda action: closed.append(f"musik:{action}") or "Pemutar YouTube ditutup."):
        said = sc.close_many(["musik", "firefox"])
    assert closed == ["musik:close", "firefox"] and "Pemutar" in said, closed


def test_focus_without_a_name_asks():
    assert "mana" in wm.focus_window("") and "mana" in wm.focus_window()


def test_no_number_for_the_workspace_asks():
    assert "berapa" in wm.switch_workspace("")


def test_moving_several_windows():
    moved = []

    def one(name, target, follow):
        moved.append(name)
        return ({"firefox": ("Firefox", True, "x"), "musik": ("Musik", True, "x"), "hantu": ("", False, "Jendela 'hantu' tidak ditemukan.")}[name])
    with replaced(wm, _move_one=one, _workspace_arg=lambda w: "3"):
        said = wm.move_to_workspace("3", "firefox dan musik")
        assert moved == ["firefox", "musik"] and said.startswith("Firefox dan Musik dipindah ke workspace 3"), said
        assert "tidak ditemukan" in wm.move_to_workspace("3", "firefox dan hantu")
        assert "tidak ditemukan" in wm.move_to_workspace("3", "hantu")


def test_a_very_long_sentence_is_said_in_pieces():
    long = "Secara keseluruhan kondisi komputer ini sangat sehat, suhunya sejuk di kisaran lima puluh derajat, dan seluruh layanan sistem berjalan lancar tanpa satu pun kegagalan sepanjang hari ini."
    with replaced(config, TTS_ENGINE="edge"):
        pieces = tts.tts_engine._quick_start(["Selesai.", long, "Pendek saja."])
    assert pieces[0] == "Selesai." and pieces[-1] == "Pendek saja." and len(pieces) > 3
    assert " ".join(pieces[1:-1]).replace(",", "") == long.replace(",", ""), pieces


# ── the index and the news ──

class Answer:
    def __init__(self, level, before, at):
        self.data = {"chart": {"result": [{"meta": {"regularMarketPrice": level, "previousClose": before, "regularMarketTime": at}}]}}

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def test_the_index_open_and_shut():
    now = datetime.datetime.now()
    today_morning = int(now.replace(hour=10, minute=0).timestamp())
    last_week = int((now - datetime.timedelta(days=3)).timestamp())
    with replaced(quick_facts.requests, get=lambda *a, **k: Answer(7123.4, 7100.0, today_morning)):
        said = quick_facts.ihsg()
        assert "sekarang di 7.123" in said and "naik 0,33 persen" in said, said
    with replaced(quick_facts.requests, get=lambda *a, **k: Answer(7000.0, 7100.0, last_week)):
        said = quick_facts.ihsg()
        assert "ditutup di 7.000" in said and "turun 1,41 persen" in said and "hari" in said, said


def test_the_index_with_no_network():
    def down(*a, **k):
        raise quick_facts.requests.ConnectionError("no")
    with replaced(quick_facts.requests, get=down):
        assert "tidak bisa diambil" in quick_facts.ihsg()


@contextlib.contextmanager
def news_room():
    with tempfile.TemporaryDirectory() as folder:
        with replaced(m, NEWS_FILE=Path(folder) / "news.json", TOPICS_FILE=Path(folder) / "topics.json"), replaced(web_agent, LAST_FILE=Path(folder) / "web.json"), \
                replaced(events, emit=lambda *a, **k: None), replaced(local_llm, available=lambda *a: False, rewarm=lambda: None):
            yield


def item(title):
    return {"title": title, "link": "https://news.example/x", "date": None}


def test_news_asked_for_comes_from_what_is_ready():
    with news_room():
        m.storage.save_json(m.NEWS_FILE, {"day": datetime.date.today().isoformat(), "at": time.time(), "news": [{"title": "A", "said": "Harga beras naik.", "link": "https://a.example/", "topic": ""}]})
        asked = []
        with replaced(m, _fetch=lambda topic="": asked.append(topic) or []):
            assert "Harga beras naik." in m.latest_news()
        assert not asked and web_agent._last()["sources"][0]["url"] == "https://a.example/"


def test_news_about_something():
    with news_room(), replaced(m, _on_topic=lambda *a: True, _fetch=lambda topic="": [item("Harga Emas Naik Lagi Pekan Ini"), item("Harga Emas Bertahan di Pasar Dunia Hari Ini"), item("Investor Asia Menunggu Data Inflasi"), item("Saham Teknologi Global Melemah Tajam")]):
        said = m.latest_news("Harga Emas")
        assert said.startswith("Soal harga emas.") and "Harga Emas Naik Lagi Pekan Ini." in said
        assert len(m._saved_news()["news"]) == m.TOPIC_NEWS
        assert not m._fresh_news(), "the morning's own news isn't replaced by this one"


def test_news_with_nothing_or_no_network():
    def down(topic=""):
        raise OSError("no")
    with news_room():
        with replaced(m, _fetch=down):
            assert "belum bisa" in m.latest_news("emas")
        with replaced(m, _fetch=lambda topic="": []):
            assert "Belum ada berita" in m.latest_news("emas")


def test_agenda_delete_all_and_drafts():
    import agenda
    with tempfile.TemporaryDirectory() as folder:
        real_state, real_events, real_sync = agenda.STATE_FILE, list(agenda._events), agenda._sync_google
        real_clock = agenda._clock
        agenda.STATE_FILE = Path(folder) / "agenda.json"
        agenda._sync_google = lambda: None
        agenda._events[:] = []
        agenda._draft.clear()
        agenda._delete_draft.clear()
        try:
            today = agenda._today()
            tomorrow = today + datetime.timedelta(days=1)
            agenda.add_event("Olahraga", today.isoformat(), "14:00")
            agenda.add_event("Rapat", today.isoformat(), "16:00")
            agenda.add_event("Kuliah", tomorrow.isoformat(), "09:00")

            # "Hapus semua agenda di tanggal X" deletes that date's events instead of adding an event called "Hapus semua"
            said = agenda.handle(f"Hapus semua agenda di tanggal {today.day}")
            assert "dihapus dari agenda" in said and "Olahraga" in said and "Rapat" in said, said
            assert [e["title"] for e in agenda._events] == ["Kuliah"], agenda._events

            # Bare "hapus agenda" asks which one and completes on the next turn
            ask = agenda.handle("hapus agenda")
            assert "Acara mana yang mau dihapus" in ask and "Kuliah" in ask, ask
            done = agenda.handle("kuliah")
            assert "Kuliah dihapus dari agenda" in done and not agenda._events, done

            # "hapus semua agenda" asks for confirmation via safety.guard
            agenda.add_event("Seminar", tomorrow.isoformat())
            guarded = agenda.handle("hapus semua agenda")
            assert guarded.startswith(safety.CONFIRMATION_TOKEN), guarded
            safety._pending = None

            # "tambah agenda hari ini jam 02" at 11:53 -> 14:00 (not 02:00) and asks "Acaranya apa?"
            agenda._clock = lambda: "11:53"
            ask_title = agenda.handle("tambah agenda hari ini jam 02")
            assert "Acaranya apa" in ask_title, ask_title
            saved = agenda.handle("acara olahraga jam")
            assert "Olahraga" in saved and "jam 14.00" in saved, saved
            assert agenda._events[-1]["title"].lower() == "olahraga" and agenda._events[-1]["time"] == "14:00", agenda._events[-1]
        finally:
            agenda._clock = real_clock
            agenda.STATE_FILE = real_state
            agenda._events[:] = real_events
            agenda._sync_google = real_sync
            agenda._draft.clear()
            agenda._delete_draft.clear()


def test_bluetooth_preposition_and_copy_all():
    import brain
    import everyday
    import linux_desktop as ld
    assert brain._route("Sambungkan ke bluetooth realme") == ("bluetooth", {"action": "connect", "device": "realme"})
    assert brain._route("sambungkan bluetooth ke realme buds") == ("bluetooth", {"action": "connect", "device": "realme buds"})
    assert brain._route("hubungkan ke realme bluetooth") == ("bluetooth", {"action": "connect", "device": "realme"})
    assert brain._route("salin semua teks") == ("edit_action", {"action": "copy_all"})
    assert brain._route("salin semua teks di layar") == ("copy_screen_text", {})

    pressed = []
    with replaced(ld, active_window=lambda: {"class": "firefox"}), \
            replaced(sc, press_keys=lambda k: pressed.append(k) or "ok"), \
            replaced(everyday, _sync_clipboard=lambda: []):
        said = everyday.edit_action("copy_all")
    assert "Semua teks disalin" in said and pressed == ["ctrl+a", "ctrl+c"], (said, pressed)


def test_song_title_with_feat_dot_not_split():
    raw = f"Memutar The Weeknd - I Was Never There feat. Gesaffelstein (Official Audio), {T}."
    with fresh_voice(), replaced(persona, is_cached=lambda text: False):
        said = persona.speak(raw)
    assert "Gesaffelstein" in said and "(Official Audio)" not in said, said
    assert not said.endswith("Gesaffelstein.") or said.lower().startswith(("ini dia", "memutar", "oke,", "aku putarkan", "saya putarkan", "silakan,")), said
    assert "diputar sekarang. Gesaffelstein" not in said, said
    assert "feat." not in tts.speakable("I Was Never There feat. Gesaffelstein")


def test_compound_without_conjunction_and_agenda_step():
    import agenda
    import brain
    calls = []
    real_close = brain.TOOL_MAP["close_agenda_page"]
    real_open = brain.TOOL_MAP["open_agenda_page"]
    real_media = brain.TOOL_MAP["media_control"]
    brain.TOOL_MAP["close_agenda_page"] = lambda: (calls.append("close_agenda"), f"Agenda saya tutup, {T}.")[1]
    brain.TOOL_MAP["open_agenda_page"] = lambda: (calls.append("open_agenda"), f"Agenda saya buka, {T}.")[1]
    brain.TOOL_MAP["media_control"] = lambda action="": (calls.append(f"media:{action}"), f"Melanjutkan pemutaran, {T}.")[1]
    try:
        agenda._draft.clear()
        agenda._delete_draft.clear()
        said = brain.fast_route("tutup agenda lanjutkan musik")
        assert calls == ["close_agenda", "media:play"] and "Agenda saya tutup" in said and "Melanjutkan" in said, (calls, said)
        calls.clear()
        said2 = brain.fast_route("buka agenda dan jeda musik")
        assert calls == ["open_agenda", "media:pause"], (calls, said2)
    finally:
        brain.TOOL_MAP["close_agenda_page"] = real_close
        brain.TOOL_MAP["open_agenda_page"] = real_open
        brain.TOOL_MAP["media_control"] = real_media


def test_spotter_early_chime_and_command_verbs():
    import name_spotter as ns
    for cmd in ("hapus semua agenda", "tambah agenda", "sambungkan ke bluetooth", "ketik halo", "bersihkan cache"):
        assert core.COMMAND_START_RE.match(cmd), cmd

    engine = stt.stt_engine
    seen = []
    with replaced(local_stt, available=lambda size=None: True, transcribe=lambda audio, size=None: "Digidaw."), \
            replaced(ns.spotter, sure=lambda s: s >= 0.9), \
            replaced(engine, _recognize=lambda audio: "", online=True,
                     on_wake_hint=lambda text: seen.append(("hint", text)) or True,
                     on_wake_unconfirmed=lambda: seen.append(("undo",))), \
            replaced(config, STT_PRIVACY_MODE=True):
        heard = engine._recognize_smart(None, 0.9, spot=0.98)
    assert heard == config.WAKE_WORDS[0] and seen == [("hint", "Digidaw.")], (heard, seen)

    # Unasked follow-up that started with a command verb and already played the thinking filler is answered, not dropped silently
    spoken, chimes = [], []
    with replaced(core.tts, speak=lambda text: spoken.append(text), prewarm=lambda: None), \
            replaced(core, chime=lambda up=True: chimes.append(up), ack=lambda: None), \
            replaced(config, THINKING_FILLER_SECONDS=0.01, STREAM_REPLIES=False):
        c = core.DigidawCore(voice_enabled=False)
        c.open_conversation = lambda seconds: None
        c._say_filler = lambda: None
        c._run_with_deadline = lambda text: (time.sleep(0.02), (f"Maaf {T}, kurang jelas. Maksudnya apa?", False))[1]
        c._unasked = True
        c._handle("tambah sesuatu yang aneh", "voice")
        assert spoken and not chimes, (spoken, chimes)


def test_prefetch_uses_persistent_second_link_and_quota_hedge():
    import brain
    import llm
    import local_llm
    import local_router as lr
    assert brain.HEDGE_AFTER >= 7.0
    assert config.LOCAL_CONTEXT == 6144
    assert local_llm.RUNNER_MAX_MB >= 4000
    assert brain.DIALOG_TURNS >= 10
    assert not llm.can_hedge("gemini-3.5-flash")

    # Natural short laughter, reactions, and agreement stay CHAT instead of robotic "kurang jelas"
    for natural in ("Hahaha", "wkwkwk", "hehe", "setuju", "mantul", "syukurlah", "mager nih"):
        assert lr.settle(lr.CHAT, natural) == lr.CHAT, natural
    assert lr.settle(lr.CHAT, "rawr") == lr.ASK

    # Natural 2-word follow-up questions aren't rejected as cut-off fragments
    for q in ("terus gimana", "tapi kenapa", "lalu apa", "sama siapa"):
        assert not brain.FRAGMENT_RE.fullmatch(q), q
    assert brain.FRAGMENT_RE.fullmatch("dan tik")

    # Song titles ending with '?' don't turn song announcements into questions ("Do I Wanna Know, Tuan?")
    rendered = persona.speak("Memutar Arctic Monkeys - Do I Wanna Know?")
    assert not rendered.endswith("?"), rendered

    # Natural assistant conversation starters are accepted even after a loose/alias wake
    for phrase in ("menurutmu mending istirahat dulu", "enaknya ngapain ya", "saran film seru dong", "bantuin aku mikir"):
        assert core.ARMED_COMMAND_RE.match(phrase), phrase

    # 1-word answers to Digidaw's own question stay CHAT, while pure breath/sighs become ASK
    assert lr.settle(lr.CHAT, "kopi", asked=True) == lr.CHAT
    assert lr.settle(lr.CHAT, "kopi", asked=False) == lr.ASK
    assert lr.settle(lr.CHAT, "Puhh, puuhh, ne", asked=True) == lr.ASK
    assert brain.OPEN_ADVICE_RE.search("menurut kamu enak kopi atau susu")
    assert tts.MIXER_FREQ == 48000 and tts.MIXER_BUFFER >= 4096 and tts.FIRST_PIECE_CHARS == 85

    used_prefetch = []
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "p.mp3"
        with replaced(tts.tts_engine.prefetch_link,
                      stream=lambda text, voice, on_chunk, **kw: (used_prefetch.append(text), on_chunk(b"mp3data"))):
            tts.tts_engine._stop.clear()
            tts.tts_engine._synth_edge("Kalimat kedua.", out, use_link=False)
        assert used_prefetch == ["Kalimat kedua."] and out.read_bytes() == b"mp3data"


def test_five_deep_improvements():
    import brain
    import config
    import local_llm
    import memory
    import oscompat

    # 1. Non-blocking STT phrase recognition while previous phrase's on_text is still running
    cls = type(stt.stt_engine)
    listener = cls.__new__(cls)
    listener._running = threading.Event()
    listener._running.set()
    listener._phrases = queue.Queue()
    listener.max_phrase_seconds = 0.0
    listener._user_kept_talking = lambda ended, next_start=None, gap=None: False
    recognized_at = []
    delivered = []

    def fake_recognize(audio, dur, spot, own=None, started=None, ended=None):
        recognized_at.append((audio, time.time()))
        return audio.decode()

    def slow_on_text(text, started, ended):
        if text == "kalimat satu":
            time.sleep(0.35)
        delivered.append(text)

    listener._recognize_smart = fake_recognize
    now = time.time()
    t = threading.Thread(target=listener._recognize_loop, args=(slow_on_text,), daemon=True)
    t.start()
    try:
        listener._phrases.put((b"kalimat satu", now - 0.5, now - 0.1))
        time.sleep(0.08)
        sent_second = time.time()
        listener._phrases.put((b"kalimat dua", now, now + 0.1))
        deadline = time.time() + 1.5
        while len(delivered) < 2 and time.time() < deadline:
            time.sleep(0.03)
    finally:
        listener._running.clear()
        t.join(timeout=1.0)
    assert delivered == ["kalimat satu", "kalimat dua"], delivered
    second_rec_delay = dict(recognized_at)[b"kalimat dua"] - sent_second
    assert second_rec_delay < 0.2, f"phrase 2 waited {second_rec_delay:.2f}s behind slow on_text"

    # 2. Relevance-filtered memory injection (no unrelated allergy shoehorned into 'kopi atau susu')
    with replaced(memory, all_facts=lambda: ["Pengguna alergi makanan manis"], needs_lookup=lambda: False):
        assert "alergi makanan manis" not in brain._system_prompt()
        assert "alergi makanan manis" not in brain._local_system_prompt(False)
        assert "alergi makanan manis" not in brain._enrich_with_memory("pesan", "menurut kamu enak kopi atau susu")
        assert "alergi makanan manis" in brain._enrich_with_memory("pesan", "rekomendasi camilan manis dong")
        assert "alergi makanan manis" in brain._enrich_with_memory("pesan", "apa yang kamu ingat tentang aku")
        assert brain._facts_about("pengguna linux", ["Pengguna alergi makanan manis"]) == []

    # 3. Desktop app scope isolation helper
    if oscompat.IS_LINUX and oscompat.shutil.which("systemd-run"):
        scoped = oscompat.scope_cmd(["google-chrome-stable", "--new-window"], force=True)
        assert scoped[:2] == ["systemd-run", "--user"] and "--scope" in scoped and scoped[-2:] == ["google-chrome-stable", "--new-window"]
        assert oscompat.scope_cmd(scoped, force=True) == scoped

    # 4. Streaming local talk into LiveSpeech (voices clean sentence 1 early, blocks action hallucinations)
    tokens_good = ["Kopi hitam hangat ", "cocok banget buat sore ini, Tuan. ", "Kalau mau lebih rileks bisa pilih susu tawar."]
    live = tts.LiveSpeech()
    live._speaker = object()   # prevent real audio thread in offline test
    with replaced(local_llm, generate_stream=lambda sys_p, usr, **kw: ([kw["on_token"](tok) for tok in tokens_good], "".join(tokens_good))[1]):
        brain.set_live(live)
        try:
            ans = brain._local_talk("menurut kamu enak kopi atau susu", False)
        finally:
            brain.set_live(None)
    assert ans and "Kopi hitam hangat" in ans and live.covered and len(live._sentences) >= 2, (ans, live._sentences)

    live_bad = tts.LiveSpeech()
    live_bad._speaker = object()
    bad_tokens = ["Baik, saya sedang membuka ", "aplikasi Firefox sekarang."]
    with replaced(local_llm, generate_stream=lambda sys_p, usr, **kw: ([kw["on_token"](tok) for tok in bad_tokens], "".join(bad_tokens))[1]):
        brain.set_live(live_bad)
        try:
            ans_bad = brain._local_talk("buka firefox", False)
        finally:
            brain.set_live(None)
    assert ans_bad is None and not live_bad._sentences and not live_bad.covered

    # 5. Piper fallback speaking tempo matches config.EDGE_RATE
    with replaced(config, EDGE_RATE="+5%"):
        fast_scale = tts.NeuralVoice._piper_length_scale()
    with replaced(config, EDGE_RATE="0%"):
        norm_scale = tts.NeuralVoice._piper_length_scale()
    with replaced(config, EDGE_RATE="-10%"):
        slow_scale = tts.NeuralVoice._piper_length_scale()
    assert fast_scale < norm_scale == 1.0 < slow_scale, (fast_scale, norm_scale, slow_scale)


def test_seven_speed_upgrades():
    """Verify all 7 latency & responsiveness upgrades across Hyprland IPC, chimes, AEC, VAD/STT, router, TTS, and Brain."""
    import socket
    import wave
    from concurrent.futures import ThreadPoolExecutor
    import aec
    import brain
    import config
    import linux_desktop
    import local_llm
    import local_router as lr
    import name_spotter as ns
    import notifications
    import persona

    # 1. Direct Hyprland UNIX socket IPC in linux_desktop._hypr_json (zero subprocess fork)
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        # Keep the socket in TMPDIR, but don't pass the runner's long prefix to bind/connect.
        fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, fd)
        root = f"/proc/self/fd/{fd}"
        sig = "test_sig_7nov"
        hypr_dir = os.path.join(root, "hypr", sig)
        os.makedirs(hypr_dir, exist_ok=True)
        sock_path = os.path.join(hypr_dir, ".socket.sock")
        srv = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        srv.bind(sock_path)
        srv.listen(1)
        srv.settimeout(3)  # let cleanup finish even if the client never connects

        def _serve():
            conn, _ = srv.accept()
            with conn:
                conn.settimeout(3)
                cmd = conn.recv(64).decode()
                conn.sendall(b'{"class":"firefox","title":"Test"}')
                return cmd

        with ThreadPoolExecutor(max_workers=1) as pool, \
                patch.dict(os.environ, HYPRLAND_INSTANCE_SIGNATURE=sig, XDG_RUNTIME_DIR=root), \
                patch.object(linux_desktop, "run", side_effect=AssertionError("unexpected hyprctl fallback")):
            command = pool.submit(_serve)
            res = linux_desktop._hypr_json("activewindow")
            assert command.result() == "j/activewindow"
        assert res == {"class": "firefox", "title": "Test"}, res

    # Tone WAV generated at native 48 kHz
    tone_wav = linux_desktop._tone_file(((880, 0.05),))
    with wave.open(str(tone_wav), "rb") as wf:
        assert wf.getframerate() == 48000, wf.getframerate()

    # 2. Core arm() chimes before background media.duck(), and AEC HOLD_ECHO_MIN raised
    order = []
    with replaced(core, chime=lambda up=True: order.append("chime")), \
            replaced(core.media, duck=lambda: (time.sleep(0.05), order.append("duck"))), \
            replaced(core.tts, prewarm=lambda: order.append("prewarm")), \
            replaced(config, DUCK_MEDIA=True):
        c = core.DigidawCore(voice_enabled=False)
        c.arm("suara")
        assert order[:2] == ["prewarm", "chime"], order
        time.sleep(0.08)
        assert "duck" in order, order
    assert aec.HOLD_ECHO_MIN >= 4000.0

    # 3. Faster VAD end-silence when actively awaiting a short command + parallel Google & Whisper on spot_sure
    seg_idle = stt._VadSegmenter(16000, fast_end=lambda: False)
    seg_fast = stt._VadSegmenter(16000, fast_end=lambda: True)
    assert seg_fast.fast_end_frames < seg_idle.end_frames, (seg_fast.fast_end_frames, seg_idle.end_frames)

    engine = stt.stt_engine
    t_starts = {}

    def slow_whisper(audio, size=None):
        t_starts["whisper"] = time.time()
        time.sleep(0.12)
        return "Digidaw, jam berapa"

    def slow_google(audio):
        t_starts["google"] = time.time()
        engine._guesses.items = ["digidaw jam berapa"]
        time.sleep(0.12)
        return "Digidaw jam berapa"

    t0 = time.time()
    with replaced(local_stt, available=lambda size=None: True, transcribe=slow_whisper), \
            replaced(ns.spotter, sure=lambda s: s >= 0.9), \
            replaced(engine, _recognize=slow_google, online=True, needs_full_text=lambda: False), \
            replaced(config, STT_PRIVACY_MODE=True):
        heard = engine._recognize_smart(b"\x00" * 32000, 1.0, spot=0.97)
    elapsed = time.time() - t0
    assert "jam berapa" in heard.lower() and elapsed < 0.21, (heard, elapsed)
    assert abs(t_starts["google"] - t_starts["whisper"]) < 0.05, t_starts
    assert engine._guesses.items == ["digidaw jam berapa"], engine._guesses.items

    # 4. Persistent HTTP Session in local_llm + zero-LLM _fast_fill_args in local_router
    assert isinstance(local_llm._http, local_llm.requests.Session)
    assert lr._fast_fill_args(brain.TOOL_MAP["set_volume"], "atur volume ke 65 persen") == {"level": 65}
    assert lr._fast_fill_args(brain.TOOL_MAP["set_brightness"], "kecerahan layar 40") == {"level": 40}
    assert lr._fast_fill_args(brain.TOOL_MAP["fan_speed"], "kipas otomatis") == {"auto": True}
    assert lr._fast_fill_args(brain.TOOL_MAP["fan_speed"], "kipas 80 persen") == {"percent": 80}
    assert lr._fast_fill_args(brain.TOOL_MAP["switch_workspace"], "pindah ke workspace 3") == {"workspace": "3"}
    assert lr._fast_fill_args(brain.TOOL_MAP["port_process"], "cek siapa pakai port 8080") == {"port": 8080}
    assert lr._fast_fill_args(brain.TOOL_MAP["open_application"], "buka discord") == {"name": "discord"}
    assert lr._fast_fill_args(brain.TOOL_MAP["open_website"], "buka situs github.com") == {"site": "github.com"}
    assert lr._fast_fill_args(brain.TOOL_MAP["set_volume"], "naikkan volume 10") is None

    # 5. Notification prewarms TTS & warm_phrases covers HUD/YouTube/fan phrases
    prewarms = []
    with replaced(tts, prewarm=lambda: prewarms.append(True)), \
            replaced(notifications, ANNOUNCE=lambda msg, kind="info", listen=0: None,
                     _schedule=lambda sec: None, _keep_soon=lambda: None), \
            replaced(config, ANNOUNCE_MESSAGES="on"):
        notifications._add("WhatsApp", "Budi", "Halo bro apa kabar")
        notifications._waiting.clear()
        notifications._items.pop()
    assert prewarms, "Notification arrival must prewarm Edge TTS links immediately"
    warm_set = set(persona.warm_phrases())
    assert any("HUD" in p for p in warm_set) and any("YouTube" in p for p in warm_set), len(warm_set)

    # 6. TTS STREAM_START_SECONDS tuned to 0.30s
    assert tts.STREAM_START_SECONDS == 0.30

    # 7. Brain _know_answer & _routed_tool stream into LiveSpeech
    fact_tokens = ["Ibu kota Jepang adalah Tokyo, Tuan. ", "Tokyo menjadi pusat pemerintahan dan ekonomi Jepang."]
    live_know = tts.LiveSpeech()
    live_know._speaker = object()
    with replaced(local_llm, generate_stream=lambda sys_p, usr, **kw: ([kw["on_token"](tok) for tok in fact_tokens], "".join(fact_tokens))[1]):
        brain.set_live(live_know)
        try:
            fact_ans = brain._know_answer("jelaskan kenapa ibu kota Jepang terkenal", False)
        finally:
            brain.set_live(None)
    assert fact_ans and "Tokyo" in fact_ans and live_know.covered and len(live_know._sentences) >= 2, (fact_ans, live_know._sentences)


def test_six_maturity_improvements():
    """Verify charger detection, sleep_timer/agenda/news routing, phone normalization, barge_phrase, and follow-up expand."""
    import brain
    import core
    import local_router as lr
    import system_control as sc
    import tts

    # 1. Charger and AC detection accuracy
    with replaced(sc, _ac_plugged=lambda *a, **kw: True, temperatures=lambda **kw: {"cpu": 49}), \
            replaced(sc.psutil, sensors_battery=lambda: SimpleNamespace(percent=100.0, power_plugged=None, secsleft=-1),
                     cpu_percent=lambda interval: 15, virtual_memory=lambda: SimpleNamespace(percent=45),
                     disk_usage=lambda _: SimpleNamespace(free=64 * 1024**3)):
        batt_str = sc.get_battery()
        sys_str = sc.get_system_status()
        assert "sedang dicas" in batt_str and "100" in batt_str, batt_str
        assert "sedang dicas" in sys_str and "100" in sys_str, sys_str

    with replaced(sc, _ac_plugged=lambda *a, **kw: False), \
            replaced(sc.psutil, sensors_battery=lambda: type("Batt", (), {"percent": 45.0, "power_plugged": False, "secsleft": 3600})()):
        batt_unplugged = sc.get_battery()
        assert "memakai baterai" in batt_unplugged and "45" in batt_unplugged, batt_unplugged

    # 2. Daily command routing accuracy (sleep_timer, agenda, news_details, charger)
    assert brain._route("Apakah charger terpasang") == ("get_battery", {})
    assert brain._route("cek charger laptop") == ("get_battery", {})
    assert brain._route("apakah sedang dicas") == ("get_battery", {})

    st = brain._route("Matikan musik 10 detik lagi")
    assert st is not None and st[0] == "sleep_timer" and abs(st[1]["minutes"] - 10 / 60) < 1e-4, st

    ag = brain._route("tambah agenda hari ini jam 02")
    assert ag == ("add_event", {}), ag

    nd = brain._route("apa paket 1 itu")
    assert nd == ("news_details", {"number": 1}), nd

    nd2 = brain._route("poin 2")
    assert nd2 == ("news_details", {"number": 2}), nd2

    # 3. Phone number normalization for natural Indonesian speech
    raw_msg = "+62 896-7236-0211 kirim pesan WhatsApp, Tuan. Mau aku bacakan?"
    cleaned_msg = tts.clean_for_speech(raw_msg)
    assert "nomor 0896 7236 0211" in cleaned_msg and "+62" not in cleaned_msg and "-" not in cleaned_msg, cleaned_msg

    raw_biz = "nomor +62 858-9022-9441 kirim pesan WhatsApp Bisnis"
    cleaned_biz = tts.clean_for_speech(raw_biz)
    assert "nomor 0858 9022 9441" in cleaned_biz and "nomor nomor" not in cleaned_biz, cleaned_biz

    # 4. _barge_phrase fast-paths local Whisper check
    order_barge = []
    fake_c = core.DigidawCore(voice_enabled=False)
    fake_c._second_opinion = lambda audio: (order_barge.append("whisper"), "cukup")[1]
    stopped_fake = []
    def hush(text):
        stopped_fake.append(text)
        fake_c._hushed_at = time.time()

    fake_c._hush = hush
    with replaced(stt.stt_engine, guesses=lambda audio: order_barge.append("google") or []):
        res = fake_c._barge_phrase(b"\x00" * 3200, 10.0, 10.8, clear_voice=True)
    assert res is True and stopped_fake and order_barge == ["whisper"], (res, stopped_fake, order_barge)

    # 5. Multiturn expand incorporates assistant reply context
    with replaced(brain.local_llm, generate=lambda sys_p, usr, **kw: "siapa pemain film Gak Ada Matinya"):
        expanded = lr.expand(
            "yang komedi tadi siapa pemainnya",
            "apa saja film terbaru yang sudah keluar",
            "Ada film komedi Gak Ada Matinya dan Godzilla.",
        )
        assert expanded == "siapa pemain film Gak Ada Matinya", expanded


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
