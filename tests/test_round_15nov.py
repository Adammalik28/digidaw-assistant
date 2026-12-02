"""What the log of 13-15 Nov showed: last words cut off by Google ("buka Fire", "ke 8"), talk after an unsure call answered or sent to
Gemini, a question kept open for 38 minutes, typing from the phone failing on a copied picture, and smaller things.
No sound, no network, no real windows or clipboard."""
import datetime
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(__file__))

import config
import core
import stt
import test_router
from test_round_11nov import replaced

T = config.USER_TITLE


def test_google_gets_silence_after_the_phrase():
    """15 Nov, measured: with 400 ms of silence after the same audio, "buka Fire" was "buka Firefox", "volume 7" "volume 70", "ganti" "ganti musik"."""
    import speech_recognition as sr
    audio = sr.AudioData(b"\x01\x00" * 16000, 16000, 2)
    padded = stt.with_quiet_end(audio)
    assert len(padded.frame_data) == len(audio.frame_data) + 16000 * 2 * 400 // 1000 and padded.frame_data.startswith(audio.frame_data)
    assert padded.frame_data[-2:] == b"\0\0" and padded.sample_rate == 16000
    assert stt.with_quiet_end(None) is None, "whatever a test passes in stays what it was"
    sent = []

    class Answer:
        status_code, text = 200, '{"result":[]}\n'

    def post(url, data, headers, timeout):
        sent.append(len(data))
        return Answer()
    with replaced(stt, _post_to_google=post):
        try:
            stt.stt_engine._google(audio)
        except Exception:
            pass
        with replaced(stt, with_quiet_end=lambda a: a):
            try:
                stt.stt_engine._google(audio)
            except Exception:
                pass
    assert len(sent) == 2 and sent[0] > sent[1], f"the request carries the longer audio: {sent}"


def _core():
    c = core.DigidawCore(voice_enabled=False)
    done = threading.Event()
    done.set()
    c.ran = []
    c.submit = lambda text, source: c.ran.append((text, c._unsure)) or done
    return c


def test_a_call_that_was_not_sure_is_marked():
    """14 Nov: "Siapa yang dapat", "ya Allah", "hari Ju" after a call only the name detector heard or a doubted chime: each got "Maaf, kurang paham"."""
    alias = (config.WAKE_ALIASES or ["digital"])[0]
    with replaced(config, WAKE_ALIASES=config.WAKE_ALIASES or ["digital"]), replaced(core.presence, touch=lambda how="command": None):
        c = _core()
        now = time.time()
        c.on_heard(f"{alias} Siapa yang dapat", now - 1, now)            # what stt._with_spot makes of a phrase the detector scored high
        assert c.ran == [("Siapa yang dapat", True)], c.ran
        c = _core()
        now = time.time()
        c._armed_loose, c.armed_until = True, now + 8                    # after a doubted chime
        c.on_heard("hari Ju", now, now + 1)
        assert c.ran == [("hari Ju", True)], c.ran
        c = _core()
        now = time.time()
        c.on_heard("Digidaw siapa yang dapat", now - 1, now)             # Google wrote the name: a sure call
        assert c.ran == [("siapa yang dapat", False)], c.ran
        c = _core()
        now = time.time()
        c.armed_until = now + 8                                          # after a sure chime
        c.on_heard("jam berapa sekarang", now, now + 1)
        assert c.ran == [("jam berapa sekarang", False)], c.ran


def test_what_is_not_understood_after_an_unsure_call_gets_no_answer():
    import brain
    spoken, chimes, unsure_seen = [], [], []
    with replaced(core.tts, speak=lambda text: spoken.append(text), prewarm=lambda: None), \
            replaced(core, chime=lambda up=True: chimes.append(up), ack=lambda: None), replaced(config, STREAM_REPLIES=False):
        c = core.DigidawCore(voice_enabled=False)
        c.open_conversation = lambda seconds: None
        c._say_filler = lambda: None
        c._run_with_deadline = lambda text: unsure_seen.append(brain._unsure_call) or (f"Maaf {T}, kurang jelas. Maksudnya apa?", False)
        c._unsure = True
        c._handle("siapa yang dapat", "voice")
        assert spoken == [] and chimes == [False] and unsure_seen == [True], (spoken, chimes, unsure_seen)
        assert brain._unsure_call is False and c._unsure is False, "only that one phrase"
        c._run_with_deadline = lambda text: ("Terminal sudah terbuka.", False)
        c._unsure = True
        c._handle("buka terminal", "voice")
        assert len(spoken) == 1, "a command after an unsure call still runs and is answered"


def test_the_local_brain_keeps_talk_after_an_unsure_call_from_gemini():
    """13 Nov: "mati lagi dong Dino" went to Gemini, which switched the lamp off; 14 Nov: two sentences of talk, 12.7 s each at Gemini."""
    import brain
    import local_router
    for choice, settled, tools_only in ((local_router.ASK, local_router.ASK, False), ("cancel_timers", local_router.AI, False),
                                        (local_router.CHAT, local_router.CHAT, True)):
        with replaced(local_router, pick=lambda *a, **k: choice, settle=lambda *a, **k: settled), \
                replaced(brain.experience, similar=lambda text: []), replaced(brain.teaching, similar=lambda text: []):
            brain.set_unsure_call(True)
            try:
                reply = brain._ask_routed("ini yang tepat dicuekin istri sama sini", offline=False, tools_only=tools_only)
            finally:
                brain.set_unsure_call(False)
            assert reply and core.UNCLEAR_REPLY_RE.search(reply), (choice, reply)
            if choice == local_router.ASK:
                assert brain._ask_routed("ini yang tepat dicuekin istri sama sini", offline=False) is None, "after a sure call a long sentence still goes to Gemini"


def test_a_question_is_not_open_for_ever():
    """14 Nov 11:11 "Matikan apa, Tuan?" was never answered, and for 38 minutes every phrase counted as a possible answer."""
    c = core.DigidawCore(voice_enabled=False)
    with replaced(core.notifications, offered=lambda: None), replaced(core.brain, _dialog=[]):
        c._pending_verb = ("matikan", time.time())
        assert c._question_open()
        c._pending_verb = ("matikan", time.time() - 120)
        assert not c._question_open()
        c._pending_verb, c._pending_lamp = None, time.time() - 120
        assert not c._question_open()
        c._pending_lamp = time.time()
        assert c._question_open()
        c._pending_lamp = 0.0


def test_a_picture_on_the_clipboard_is_no_text():
    """13 Nov 20:15: typing from the phone failed three times with UnicodeDecodeError, a screenshot being on the clipboard."""
    import linux_desktop as ld

    def run(args, **kwargs):
        if "--list-types" in args:
            return subprocess.CompletedProcess(args, 0, b"image/png\n", b"")
        return subprocess.CompletedProcess(args, 0, b"\x89PNG\r\n\x1a\n", b"")
    with replaced(subprocess, run=run):
        assert ld.clipboard_get() == ""
        assert ld.clipboard_image().startswith(b"\x89PNG")
    with replaced(subprocess, run=lambda args, **kwargs: subprocess.CompletedProcess(args, 0, "halo é".encode(), b"")):
        assert ld.clipboard_get() == "halo é" and ld.clipboard_image() == b""
    import system_control as sc
    did = []
    with replaced(ld, clipboard_get=lambda primary=False: "", clipboard_image=lambda: b"PNG", clipboard_set=lambda text: did.append(("text", text)) or True,
                  clipboard_set_image=lambda png: did.append(("image", png)) or True, send_keys=lambda keys, **k: did.append(("keys", tuple(keys))) or True,
                  active_window=lambda: None), replaced(sc.time, sleep=lambda s: None):
        sc.type_text("halo")
    assert did[0] == ("text", "halo") and did[-1] == ("image", b"PNG"), did


def test_tutup_right_after_buka_closes_that_window():
    """13 Nov 18:55: "Buka terminal" … "tutup terminal" read out all four terminals and asked which, twice."""
    import system_control as sc
    old = [{"hwnd": "a"}, {"hwnd": "b"}]
    with replaced(sc, _opening={"name": "terminal", "at": time.time(), "had": frozenset({"a", "b"})}):
        assert sc._window_just_opened(old + [{"hwnd": "c"}]) == {"hwnd": "c"}
        assert sc._window_just_opened(old) is None, "nothing new: it asks"
        assert sc._window_just_opened(old + [{"hwnd": "c"}, {"hwnd": "d"}]) is None
    with replaced(sc, _opening={"name": "terminal", "at": time.time() - 600, "had": frozenset({"a", "b"})}):
        assert sc._window_just_opened(old + [{"hwnd": "c"}]) is None, "long ago: it asks"


def test_a_reminder_at_a_bare_hour_is_the_next_time_the_clock_shows_it():
    """13 Nov: "Setel pengingat jam 07" at 17:15 became 07:00 the next day; the user said it again with "malam". The same with "jam 10" at 19:50."""
    import alarms
    at = lambda h, m: datetime.datetime(2026, 11, 13, h, m)
    assert alarms._nearest_hour(7, 0, "setel pengingat jam 07", at(17, 15)) == 19
    assert alarms._nearest_hour(10, 0, "setel pengingat jam 10", at(19, 50)) == 22
    assert alarms._nearest_hour(10, 0, "setel pengingat jam 10", at(8, 0)) == 10
    assert alarms._nearest_hour(7, 0, "setel pengingat jam 7", at(23, 0)) == 7
    assert alarms._nearest_hour(7, 0, "setel pengingat jam 7 pagi", at(17, 15)) == 7
    assert alarms._nearest_hour(7, 0, "ingatkan besok jam 7", at(17, 15)) == 7
    assert alarms._nearest_hour(19, 0, "setel pengingat jam 19", at(17, 15)) == 19
    made = []
    with replaced(alarms, _reminder_at=lambda hour, minute, label, text, repeat=None: made.append(("reminder", hour)) or "ok",
                  _set_alarm=lambda hhmm, label, **k: made.append(("alarm", hhmm)) or "ok", _nearest_hour=lambda hour, minute, said, now=None: hour + 12):
        alarms.handle("setel pengingat jam 7")
        alarms.handle("setel alarm jam 7")
    assert made == [("reminder", 19), ("alarm", "07:00")], f"an alarm stays as said: {made}"


def test_cancelling_by_day_and_a_reminder_without_words():
    import alarms
    today = datetime.datetime.now().replace(hour=23, minute=58, second=0, microsecond=0)
    if today <= datetime.datetime.now():
        return                                      # (two minutes before midnight nothing is left of today)
    tomorrow = today + datetime.timedelta(hours=10)
    items = [{"id": "a", "kind": "reminder", "label": "pengingat", "due": today.timestamp(), "time": "23:58", "repeat": None},
             {"id": "b", "kind": "reminder", "label": "pengingat", "due": tomorrow.timestamp(), "time": "09:58", "repeat": None}]
    removed = []
    with replaced(alarms, _items=list(items), _changed=lambda: None, _note=lambda item, what: removed.append(item["id"])):
        reply = alarms.cancel_timers("hari ini")
        assert removed == ["a"] and [i["id"] for i in alarms._items] == ["b"], (reply, removed)
    said = []
    with replaced(alarms, _ring=lambda item, text: said.append(text), _note=lambda item, what: None):
        alarms._fire(items[0])                      # "Pengingat, Tuan: pengingat." four times on 13-14 Nov
        alarms._fire({**items[0], "label": "minum obat"})
    assert said == [f"Pengingat 23.58, {T}.", f"Pengingat, {T}: minum obat."], said


def _fresh_voice():
    import numpy as np
    return {"mine": np.zeros((0, 192), np.float32), "others": np.zeros((0, 192), np.float32), "mine_scores": [], "other_scores": [],
            "line": 0.0, "loaded": True, "unsaved": 0}


def test_the_voiceprint_draws_its_line_under_the_users_own_scores():
    """It only watches until it has scored 40 of the user's commands and 40 other voices; then the line lies where 3 in 100 of the user's
    own would have been turned away, and only if it turns away at least half of the others."""
    import tempfile
    from pathlib import Path
    import numpy as np
    import voiceprint as vp
    rng = np.random.default_rng(3)
    unit = lambda: (lambda v: v / np.linalg.norm(v))(rng.normal(size=192).astype(np.float32))
    with tempfile.TemporaryDirectory() as folder:
        with replaced(vp, _state=_fresh_voice(), STATE=Path(folder) / "voice.npz", available=lambda: True):
            for i in range(39):
                vp.learn(unit(), mine=True, scored=0.50 + 0.005 * i)
                vp.learn(unit(), mine=False, scored=0.10 + 0.005 * i)
            vp._draw_line()
            assert vp.line() == 0.0 and not vp.not_mine(0.05), "too little seen: nobody is turned away"
            vp.learn(unit(), mine=True, scored=0.70)
            vp.learn(unit(), mine=False, scored=0.30)
            vp._draw_line()
            assert 0.44 <= vp.line() <= 0.50, vp.line()
            assert vp.not_mine(0.25) and not vp.not_mine(0.55) and not vp.not_mine(None)
            told = vp.status()
            assert told["state"] == "aktif" and told["others_turned_away"] == 1.0 and told["mine_seen"] == 40, told
            vp.flush()
            assert (Path(folder) / "voice.npz").exists() and oct((Path(folder) / "voice.npz").stat().st_mode)[-3:] == "600"
        with replaced(vp, _state=_fresh_voice(), STATE=Path(folder) / "other.npz", available=lambda: True):
            for i in range(40):
                vp.learn(unit(), mine=True, scored=0.50 + 0.005 * i)
                vp.learn(unit(), mine=False, scored=0.45 + 0.005 * i)        # other voices score like the user's
            vp._draw_line()
            assert vp.line() == 0.0 and vp.status()["state"] == "mengamati", "a line that helps nobody isn't drawn"
        with replaced(vp, _state=_fresh_voice(), STATE=Path(folder) / "none.npz", available=lambda: True):
            assert vp.score(unit()) is None, "no voice learned: no score"
            assert vp.embed(b"\0\0" * 4000) is None, "a quarter of a second says nothing about who spoke"


def test_another_voice_is_ignored_only_where_digidaw_doubts():
    import numpy as np
    import voiceprint
    alias = (config.WAKE_ALIASES or ["digital"])[0]
    vector = np.ones(192, np.float32)
    learned = []
    with replaced(config, WAKE_ALIASES=config.WAKE_ALIASES or ["digital"]), replaced(core.presence, touch=lambda how="command": None), \
            replaced(voiceprint, not_mine=lambda scored: scored is not None and scored < 0.4,
                     learn=lambda vector, mine, scored=None: learned.append((mine, scored))):
        def heard(said, voice, **state):
            c = _core()
            c._voice = lambda started, ended: (voice, vector if voice is not None else None)
            now = time.time()
            for name, value in state.items():
                setattr(c, name, now + value if name.endswith("_until") else value)
            c.on_heard(said, now - 1, now)
            return [text for text, _ in c.ran]
        assert heard("Digidaw buka terminal", 0.1) == ["buka terminal"], "called by name: obeyed whoever it is"
        assert learned == [(True, 0.1)], f"...and that is how the voice is learned: {learned}"
        assert heard(f"{alias} buka terminal", 0.1) == [], "an alias and another voice: not for Digidaw"
        assert heard(f"{alias} buka terminal", 0.6) == ["buka terminal"]
        assert heard(f"{alias} buka terminal", None) == ["buka terminal"], "unknown turns nobody away"
        assert heard("buka terminal", 0.1, followup_until=8) == [], "another voice while the conversation is open"
        assert heard("buka terminal", 0.6, followup_until=8) == ["buka terminal"]
        assert heard("buka terminal", 0.1, armed_until=8) == ["buka terminal"], "after a sure call the command runs"
        assert heard("buka terminal", 0.1, armed_until=8, _armed_loose=True) == [], "after a call that wasn't sure it doesn't"
        learned.clear()
        assert heard(f"{alias} siapa yang dapat", 0.6) == ["siapa yang dapat"] and learned == [], "an unsure call teaches nothing"


def test_the_voice_of_a_sentence_is_that_of_its_longest_phrase():
    from concurrent.futures import Future
    engine = stt.stt_engine

    def done(value):
        future = Future()
        future.set_result(value)
        return future
    now = time.time()
    voices = [(now - 9, now - 8, done((0.9, "old"))), (now - 3, now - 2.5, done((0.2, "short"))), (now - 2.2, now - 0.5, done((0.6, "long")))]
    with replaced(engine, _voices=voices):
        assert engine.voice_of(now - 3, now - 0.5) == (0.6, "long")
        assert engine.voice_of(now - 3, now - 2.5) == (0.2, "short")
        assert engine.voice_of(now - 20, now - 15) == (None, None)


def test_quality_is_this_week_against_the_week_before():
    """What was looked up by hand after each complaint: now said by itself when it gets worse, once a week."""
    import tempfile
    from pathlib import Path
    import metrics
    day = lambda counts, heard: {"day": "x", "counts": counts, "times": {"dikenali": heard}}
    good = day({"ting_berhasil": 9, "ting_tanpa_perintah": 1, "perintah_suara": 20, "suara_cadangan": 1}, [0.4] * 18 + [0.9, 1.0])
    bad = day({"ting_berhasil": 6, "ting_tanpa_perintah": 4, "perintah_suara": 20, "suara_cadangan": 6, "tidak_dipahami": 3}, [0.4] * 15 + [2.5] * 5)
    with tempfile.TemporaryDirectory() as folder, replaced(metrics, QUALITY_FILE=Path(folder) / "mutu.json", _keeps_notes=lambda: True):
        with replaced(metrics, _days=lambda n: ([bad] * 7 + [good] * 7)[:n]):
            rows = {r["key"]: r for r in metrics.quality(7)}
            assert rows["panggilan"]["now"] == 60 and rows["panggilan"]["before"] == 90 and rows["panggilan"]["worse"], rows["panggilan"]
            assert rows["dikenali"]["worse"] and rows["suara_cadangan"]["worse"], rows
            assert rows["tidak_dipahami"]["now"] == 15.0 and rows["tidak_dipahami"]["before"] is None and not rows["tidak_dipahami"]["worse"], \
                "a week in which it wasn't counted yet is unknown, not nought"
            assert "terpotong" not in rows, "never counted: not in the report"
            report = metrics.quality_report(7)
            assert "Yang memburuk" in report and "60 persen, sebelumnya 90" in report, report
            note = metrics.quality_note()
            assert note.startswith("Catatan mutu minggu ini") and "60 persen" in note, note
            assert metrics.quality_note() == "", "once a week"
            assert metrics.summary(1)["worse"], "the HUD shows that something got worse"
        with replaced(metrics, _days=lambda n: ([good] * 7 + [bad] * 7)[:n]), replaced(metrics, QUALITY_FILE=Path(folder) / "lain.json"):
            rows = {r["key"]: r for r in metrics.quality(7)}
            assert rows["panggilan"]["better"] and not any(r["worse"] for r in rows.values()), rows
            assert metrics.quality_note() == "" and "Yang membaik" in metrics.quality_report(7)
        with replaced(metrics, _days=lambda n: [day({}, [])] * n):
            assert "Belum cukup pemakaian" in metrics.quality_report(7)
    assert test_router.route("laporan mutu") == ("quality_report", {"days": 7})
    assert test_router.route("laporan kinerja minggu ini")[0] == "performance_report"


def test_smaller_things():
    assert core.after_misheard_name("buka Firefox buka Fire") == "buka Firefox"
    assert core.after_misheard_name("buka Fire buka Firefox") == "buka Firefox"
    assert core.after_misheard_name("tutup terminal tutup firefox") == "tutup terminal tutup firefox"
    import persona
    with replaced(persona, T="Tuan"):
        assert persona._add_title("Sudah jam 23.36.") == "Sudah jam 23.36, Tuan."
        assert persona._add_title("Lampunya sudah merah.") == "Lampunya sudah merah, Tuan."
    import pc_control
    assert pc_control._stream_Matches({"properties": {"application.name": "Google Chrome"}}, "krom")
    import morning_report
    for title in ("Spin Turbo Mahjong Ways 2 Terasa Lebih Cepat di HP Baru", "HP dengan Mode Perlindungan Baterai Saat Membuka Gates of Olympus",
                  "Prosesor Dimensity Diuji untuk Akses Starlight Princess"):
        assert morning_report.GAMBLING_RE.search(title), title
    for title in ("Galaxy Z Fold8 Jadi Gadget of The Year 2026", "WhatsApp Uji Coba Fitur Pesan Teks yang Hilang Setelah Dibaca", "HP dengan Dua Slot Kartu SIM Makin Jarang"):
        assert not morning_report.GAMBLING_RE.search(title), title
    opened = []
    import linux_desktop as ld
    with replaced(pc_control, open_on_workspace=pc_control.open_on_workspace):
        inner = pc_control.open_on_workspace

        def one(name, workspace):
            if " dan " in name:
                return inner(name, workspace)
            opened.append((name, workspace))
            return f"{name} ok."
        pc_control.open_on_workspace = one
        reply = inner("whatsapp dan whatsapp bisnis", "1")
    assert opened == [("whatsapp", "1"), ("whatsapp bisnis", "1")], (opened, reply)
    c = core.DigidawCore(voice_enabled=False)
    ran = []
    c._run_with_deadline = lambda text: ran.append(text) or ("", False)
    c._pending_lamp = time.time()
    c._handle("Hidupkan lampu", "text")
    assert ran == ["Hidupkan lampu"], ran


if __name__ == "__main__":
    failed = 0
    for test in [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v) and k != "test_router"]:
        try:
            test()
            print(f"✓ {test.__name__}")
        except Exception as e:
            failed += 1
            print(f"✗ {test.__name__}: {e!r}")
            import traceback
            traceback.print_exc()
    print("semua lulus" if not failed else "ADA YANG GAGAL")
    sys.exit(1 if failed else 0)
