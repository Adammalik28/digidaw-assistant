"""What the log of 9-11 Nov showed: stale sleep called "semalam", Do Not Disturb left on, "mode senyap" misheard and no way back by voice, the lamp's colour lost.
No sound, no network; files are temporary."""
import contextlib
import datetime
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import config
import core
import health_tracker as h
import name_spotter
import notifications
import pc_control
import stt
import test_router

T = config.USER_TITLE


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
def sleep_file(ended_days_ago: int):
    end = datetime.datetime.combine(datetime.date.today() - datetime.timedelta(days=ended_days_ago), datetime.time(7, 0))
    start = end - datetime.timedelta(hours=7)
    with tempfile.TemporaryDirectory() as folder, replaced(h, HEALTH_DIR=Path(folder), DOWNLOADS_DIR=Path(folder) / "none"):
        (Path(folder) / f"Tidur {start:%Y.%m.%d} 00_00_00 Huawei Health.csv").write_text(
            f"Tanggal,Waktu,Durasi dalam detik,Tahap tidur\n{start:%Y.%m.%d %H:%M:%S},x,25200,light\n", encoding="utf-8")
        yield


class Clock(datetime.datetime):
    hour_now = 10

    @classmethod
    def now(cls, tz=None):
        return cls.combine(datetime.date.today(), datetime.time(cls.hour_now, 0))


def test_only_last_nights_sleep_is_called_last_night():
    with replaced(h.datetime, datetime=Clock):
        Clock.hour_now = 10
        with sleep_file(0):
            s = h.get_sleep_summary()
            assert s["is_recent"] and s["spoken"].startswith(("Semalam", "Tadi malam")), s["spoken"]
        with sleep_file(1):
            s = h.get_sleep_summary()
            assert not s["is_recent"] and "belum masuk" in s["spoken"] and "kemarin" in s["spoken"] and "Semalam Anda" not in s["spoken"], s["spoken"]
            assert h.morning_briefing_line() == "" or "Semalam" not in h.morning_briefing_line()
        with sleep_file(3):
            assert "3 hari lalu" in h.get_sleep_summary()["spoken"]
        Clock.hour_now = 1               # not gone to bed yet: yesterday's is still the latest
        with sleep_file(1):
            s = h.get_sleep_summary()
            assert s["is_recent"] and s["spoken"].startswith("Terakhir"), s["spoken"]


def test_a_sync_asked_for_says_how_it_went():
    told = []
    with replaced(h, ANNOUNCE=lambda text, level: told.append(text)):
        with sleep_file(1), replaced(h.datetime, datetime=Clock):
            Clock.hour_now = 10
            h._tell_sync_result({"success": True}, h._latest_sleep_file())
            assert "belum diunggah" in told[-1]
            h._tell_sync_result({"success": True}, "an older file.csv")
            assert "sudah diperbarui" in told[-1]
        h._tell_sync_result({"success": False, "message": "Gagal sinkronisasi: x"}, "")
        assert "gagal" in told[-1]


def test_the_sync_lists_the_folder_in_one_go():
    ran = []

    def run(cmd, **k):
        ran.append(cmd)
        return type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})()
    import subprocess
    with tempfile.TemporaryDirectory() as folder, replaced(h, HEALTH_DIR=Path(folder)), replaced(subprocess, run=run):
        assert h.sync_cloud()["success"] and h.sync_cloud(recent_only=True)["success"]
    copies = [c for c in ran if c[:2] == ["rclone", "copy"]]
    assert "--fast-list" in copies[0] and "--max-age" not in copies[0] and "--max-age" in copies[1], copies


@contextlib.contextmanager
def dnd(on: bool):
    with tempfile.TemporaryDirectory() as folder, replaced(pc_control, DND_FILE=Path(folder) / "dnd.json"), replaced(notifications, _do_not_disturb=lambda: on):
        yield


def test_do_not_disturb_is_asked_about_after_hours_and_once():
    now = time.time()
    with dnd(True):
        assert pc_control.dnd_overdue(now) == 0.0, "first seen now: counted from here"
        assert pc_control.dnd_overdue(now + 3600) == 0.0
        assert pc_control.dnd_overdue(now + 7 * 3600) == now
        pc_control.dnd_reminded()
        assert pc_control.dnd_overdue(now + 9 * 3600) == 0.0, "asked once"
    with dnd(False):
        pc_control._dnd_save({"since": now - 9 * 3600, "reminded": False})
        assert pc_control.dnd_overdue(now) == 0.0 and not pc_control.DND_FILE.exists(), "switched off elsewhere"


def test_switching_it_off_tells_what_was_held_back():
    offered = []
    with dnd(True), replaced(pc_control.shutil, which=lambda tool: "/usr/bin/x" if tool == "dunstctl" else None), replaced(pc_control.ld, run=lambda *a, **k: type("R", (), {"returncode": 0})()), \
            replaced(pc_control, _ok=lambda r: True), replaced(notifications, unread_summary=lambda since=0: "ada 3 pesan baru, dari Rina dan Budi.", mark_told=lambda since=0: None,
                                                                 offer_reading=lambda *a, **k: offered.append(True)):
        assert pc_control.do_not_disturb(True) == f"Mode jangan ganggu aktif, {T}." and pc_control.DND_FILE.exists()
        said = pc_control.do_not_disturb(False)
        assert "dimatikan" in said and "Selama itu ada 3 pesan baru" in said and said.endswith("Mau saya bacakan?") and offered, said
        assert not pc_control.DND_FILE.exists()
        assert pc_control.do_not_disturb(False) == f"Mode jangan ganggu dimatikan, {T}.", "nothing known about when: nothing claimed"


def test_since_as_a_person_says_it():
    now = datetime.datetime.now()
    assert core._since_said((now - datetime.timedelta(hours=3)).timestamp()) in ("3 jam lalu", "semalam", "kemarin")
    last_night = datetime.datetime.combine(now.date() - datetime.timedelta(days=1), datetime.time(21, 8))
    assert core._since_said(last_night.timestamp()) == "semalam"
    assert core._since_said((now - datetime.timedelta(days=3)).timestamp()) == "3 hari lalu"


def test_mode_senyap_as_google_writes_it():
    for said in ("mode senyap", "mode diam", "mode se", "mode se-nya", "mode senya", "mode dia"):
        assert core.PAUSE_RE.fullmatch(said), said
    assert not core.PAUSE_RE.fullmatch("mode santai") and not core.PAUSE_RE.fullmatch("mode tidur siang")


def test_the_way_back_from_mode_senyap_when_the_name_is_misheard():
    with replaced(name_spotter.spotter, sure=lambda score: score > 0.9), replaced(stt.metrics, count=lambda *a, **k: None):
        for heard, expected in (("tidak aktif", "Digidaw aktif"), ("aktif", "Digidaw aktif"), ("itu mode on", "Digidaw mode on"), ("di gitar aktif", "Digidaw aktif")):
            assert stt.stt_engine._with_spot(heard, 0.97, 1.9) == expected, heard
            assert core.detect_wake(expected) == (True, expected.split(" ", 1)[1], False)
        assert stt.stt_engine._with_spot("tidak aktif", 0.2, 1.9) == "tidak aktif", "the name wasn't in the sound: someone else's words"
        assert not stt.stt_engine._with_spot("laptopnya tidak mau aktif lagi sih", 0.97, 3.0).startswith("Digidaw")


def test_the_long_explanation_once_a_day():
    import persona
    persona.forget_said()
    c = core.DigidawCore(voice_enabled=False)
    try:
        replies = [c.pause() for _ in range(4)]
        # Mode diam/senyap stays short, crisp, and varied (no repetitive long instruction lecture)
        assert all("tombol di HUD" not in r and len(r.split()) <= 8 for r in replies), replies
        assert len(set(replies)) == 4, f"Expected varied pause replies, got {replies}"
        timed = c.pause(minutes=10)
        assert "10 menit" in timed and "tombol di HUD" not in timed, timed
    finally:
        c.resume(speak=False)


def test_a_reply_with_the_name_first():
    import whatsapp
    asked = []
    with replaced(notifications, known_chats=lambda: ["Ari PS", "Rina"], app_of_chat=lambda name: "", last_chat=lambda max_age=900: None), \
            replaced(whatsapp.shutil, which=lambda p: "/usr/bin/" + p), replaced(whatsapp.safety if hasattr(whatsapp, "safety") else __import__("safety"), guard=lambda what, fn, **k: asked.append(what) or what):
        whatsapp.reply_message("Ari PS oke")
        whatsapp.reply_message("rina, nanti saya telepon")
        said = whatsapp.reply_message("oke siap")
    assert asked[:2] == ['mengirim WhatsApp ke Ari PS: "oke"', 'mengirim WhatsApp ke Rina: "nanti saya telepon"'], asked
    assert "ke siapa" in said, "no name known at the start: it still asks"


def test_the_confirmation_of_a_composed_message_is_a_question():
    import safety
    import whatsapp
    c = core.DigidawCore(voice_enabled=False)
    said = []
    c._say_back = lambda text, source, reply, follow=True: said.append(reply)
    whatsapp._compose.update(stage="text", to="Ari PS", at=time.time(), account="")
    try:
        with replaced(whatsapp.shutil, which=lambda p: "/usr/bin/" + p), replaced(notifications, app_of_chat=lambda name: ""):
            c._handle("Diary", "voice")
        assert said and not said[0].startswith(safety.CONFIRMATION_TOKEN) and "Ari PS" in said[0] and said[0].endswith("?"), said
    finally:
        safety.cancel()
        whatsapp.stop_composing()


def test_a_call_only_the_laptop_heard_needs_quiet_speakers():
    """11 Nov: 30 chimes led to nothing, the name detector (0.9-1.0) and Whisper "hearing" Digidaw in a video's voices."""
    import local_stt
    engine = stt.stt_engine

    def run(own, whisper="Digidaw.", spot=0.98):
        seen = []
        with replaced(local_stt, available=lambda size=None: True, transcribe=lambda audio, size=None: whisper), \
                replaced(name_spotter.spotter, sure=lambda s: s >= 0.9), \
                replaced(engine, _recognize=lambda audio: "", online=True, needs_full_text=lambda: False,
                         on_wake_hint=lambda text: seen.append(("hint", text)) or True, on_wake_unconfirmed=lambda: seen.append(("undo",))), \
                replaced(config, STT_PRIVACY_MODE=True):
            return engine._recognize_smart(None, 0.9, spot=spot, own=own), seen

    assert run(None) == (config.WAKE_WORDS[0], [("hint", "Digidaw.")]), "no speaker sound measured: as before"
    assert run(0.2) == (config.WAKE_WORDS[0], [("hint", "Digidaw.")]), "the user over a quiet video: still a call"
    heard, seen = run(0.6)
    assert heard == "" and seen == [], (heard, seen)
    heard, seen = run(0.6, spot=0.2)
    assert heard == "" and seen == [], "Whisper alone over loud speakers: no early chime"
    heard, seen = run(0.6, whisper="lagi apa kamu")
    assert heard == "lagi apa kamu" and seen == [], "the detector alone: the phrase stays on this PC, not a call"
    assert stt.WEAK_CALL_SHARE < stt.OWN_SOUND_SHARE


def test_a_video_sentence_after_an_answer_is_not_a_question():
    import aec
    c = core.DigidawCore(voice_enabled=False)
    c.followup_until, c.armed_until = time.time() + 10, 0.0
    now = time.time()
    for share, said, dropped in ((0.8, "jadi menurut saya itu bukan masalahnya", True), (0.6, "dan itulah kenapa", True),
                                 (0.8, "buka firefox", False), (0.3, "jadi menurut saya itu bukan masalahnya", False), (None, "dan itulah kenapa", False)):
        with replaced(aec, own_sound_share=lambda started, ended, share=share: share):
            assert c._video_after_answer(said, now - 2, now) is dropped, (share, said)
    c.followup_until = 0.0
    with replaced(aec, own_sound_share=lambda started, ended: 0.9):
        assert not c._video_after_answer("dan itulah kenapa", now - 2, now), "outside the open conversation another rule decides"


def test_balas_pesan_alone_asks_what_to_send():
    """11 Nov 15:56: "balas pesan" sent the word "pesan" to Bisnis."""
    import brain
    with replaced(notifications, last_chat=lambda max_age=None: {"name": "Bisnis", "label": "WhatsApp", "at": time.time()}):
        for said in ("balas pesan", "balas pesannya", "balas chat", "balas dia", "bales wa"):
            assert brain._reply_route(said) is None, said
        assert brain._reply_route("balas oke siap") == ("", "oke siap")
        assert brain._reply_route("balas pesan oke siap") == ("", "oke siap")


def test_kirim_lagi_sends_what_was_sent_not_what_came_in():
    """11 Nov 15:57: "kirim lagi" went to Gemini (4 s), which offered to send the incoming "p" back."""
    import brain
    import whatsapp
    calls = []
    whatsapp.stop_composing()
    real = brain.TOOL_MAP["reply_message"]
    brain.TOOL_MAP["reply_message"] = lambda **k: calls.append(k) or "Yakin?"
    try:
        with replaced(whatsapp, last_sent=lambda: {"name": "Bisnis", "text": "rapat jam 3", "account": "", "at": time.time()}):
            brain._message_route("kirim lagi")
            brain._message_route("kirim ulang pesannya")
        assert calls == [{"text": "rapat jam 3", "to": "Bisnis"}] * 2, calls
        with replaced(whatsapp, last_sent=lambda: None):
            said = brain._message_route("kirim lagi")
        assert "Belum ada pesan" in said and len(calls) == 2, said
    finally:
        brain.TOOL_MAP["reply_message"] = real
    whatsapp._last_sent.update(name="Rina", text="oke", account="", at=time.time() - whatsapp.LAST_SENT_SECONDS - 1)
    assert whatsapp.last_sent() is None, "an old message isn't sent again"


def test_a_misheard_workspace_is_asked_and_the_number_finishes_it():
    """10 Nov: "pindahkan WhatsApp bisnis ke urbex" went to Gemini and ended in "Workspace 'urbex' tidak dikenal"."""
    import brain
    import window_manager
    test_router.setup_module()
    assert test_router.route("pindahkan firefox ke urbex") == ("move_to_workspace", {"workspace": "", "name": "firefox"})
    assert test_router.route("pindahkan firefox ke kiri")[0] != "move_to_workspace"
    assert test_router.route("pindahkan firefox ke workspace 3") == ("move_to_workspace", {"workspace": "3", "follow": False, "name": "firefox"})
    assert window_manager.move_to_workspace("urbex", "firefox").startswith("Ke workspace berapa")
    assert window_manager.workspace_asked()["name"] == "firefox"
    moved = []
    real = brain.TOOL_MAP["move_to_workspace"]
    brain.TOOL_MAP["move_to_workspace"] = lambda **k: moved.append(k) or "Firefox dipindah ke workspace 3."
    try:
        brain.fast_route("tiga")
    finally:
        brain.TOOL_MAP["move_to_workspace"] = real
    assert moved == [{"workspace": "3", "name": "firefox", "follow": False}], moved
    assert window_manager.workspace_asked() is None, "answered once"


def test_the_name_heard_as_tidak_tahu_before_a_command():
    assert core.after_misheard_name("tidak tahu Buka terminal") == "Buka terminal"
    assert core.after_misheard_name("gak tahu buka firefox") == "buka firefox"
    assert core.after_misheard_name("tidak tahu") == "tidak tahu" and not core.sounds_like_call("tidak tahu"), "alone it's an answer"


def test_a_reminder_without_words_is_said_once():
    import alarms
    item = {"kind": "reminder", "label": "pengingat", "due": time.time() + 3600, "time": "20:00", "repeat": None}
    with replaced(alarms, _items=[item]):
        said = alarms.list_timers()
    assert said.startswith("Pengingat ") and "engingat pengingat" not in said.lower(), said


def test_closing_the_commands_list():
    test_router.setup_module()
    for said in ("tutup daftar perintah", "tutup daftar printer", "sembunyikan daftar perintah"):
        assert test_router.route(said) == ("hide_commands", {}), said
    assert test_router.route("daftar perintah") == ("show_commands", {})


def test_warna_alone_asks_which_colour():
    c = core.DigidawCore(voice_enabled=False)
    said = []
    c._say_back = lambda text, source, reply, follow=True: said.append(reply)
    with replaced(core.DigidawCore, _has_lamps=staticmethod(lambda: True)):
        c._handle("warna", "voice")
    assert said == [f"Warna apa, {T}?"] and c._pending_lamp, said
    c._pending_lamp = 0.0


def test_asking_about_the_update_keeps_the_question():
    """7 Nov: "Apa nama paketnya" dropped the waiting update, and the local brain said "Pembaruan pasang" though nothing ran."""
    import brain
    import safety
    import sysadmin
    ran = []
    safety.guard("memasang 2 pembaruan paket", lambda **k: ran.append(k) or "Update dimulai.", always=True,
                 asking=f"Ada 2 pembaruan paket. Pasang sekarang, {T}?", details=sysadmin._package_list(["linux-zen", "firefox"]), total=2)
    try:
        for asked in ("Apa nama paketnya", "paket apa saja"):
            said, _ = brain._process_command(asked)
            assert said.startswith("Paketnya: linux-zen, firefox.") and said.endswith("?") and safety.has_pending(), said
        said, _ = brain._process_command("lanjut gitu")
        assert ran == [{"total": 2}] and said == "Update dimulai.", (ran, said)
    finally:
        safety.cancel()
    assert sysadmin._package_list([f"p{i}" for i in range(11)]).endswith("dan 3 lainnya.")


def test_a_fan_set_low_is_raised_a_step_at_a_time():
    """By 11 Nov the guard had put a fan set to 5 percent straight to automatic 14 times, with the CPU at 83-94: full speed at once."""
    import monitor
    assert monitor.fan_step(80, None) is None, "following the temperature already"
    assert monitor.fan_step(80, 5) == ("up", 35) and monitor.fan_step(94, 5) == ("up", 35), "never straight to full"
    assert monitor.fan_step(80, 35) == ("up", 55) and monitor.fan_step(80, 50) == ("up", 55)
    assert monitor.fan_step(80, 55) is None and monitor.fan_step(91, 55) == ("auto", None)
    assert monitor.fan_step(80, 80) is None and monitor.fan_step(92, 80) == ("auto", None), "set high by hand: left alone unless really hot"


def test_a_second_of_boost_is_not_the_cpu_staying_warm():
    import monitor
    import system_control
    reads = iter([92.0, 51.0, 50.0, 78.0, 77.0, 79.0])
    with replaced(system_control, temperatures=lambda gpu=True: {"cpu": next(reads)}):
        assert monitor.steady_cpu_temperature(gap=0) == 50.0
        assert monitor.steady_cpu_temperature(gap=0) == 77.0


def test_apps_digidaw_opens_get_every_core():
    import oscompat
    every = os.cpu_count()
    with replaced(oscompat.os, sched_getaffinity=lambda pid: set(range(every // 2, every))):
        scoped = oscompat.scope_cmd(["firefox", "--new-window"], force=True)
        assert scoped[-5:] == ["taskset", "-c", f"0-{every - 1}", "firefox", "--new-window"], scoped
        assert oscompat.all_cpus_cmd(scoped[-5:]) == scoped[-5:], "not twice"
    with replaced(oscompat.os, sched_getaffinity=lambda pid: set(range(every))):
        assert oscompat.all_cpus_cmd(["firefox"]) == ["firefox"], "Digidaw on every core already: nothing added"


def test_away_two_hours_the_lamp_goes_off_and_comes_back_as_it_was():
    """Asked 11 Nov: it does go off; coming back it lit at the 10 percent it was dimmed to at 30 minutes, not what it had."""
    import home_auto
    import presence
    import smarthome
    lamp = {"on": True, "brightness": 80, "mode": "colour", "online": True}

    def set_state(**k):
        lamp.update({a: b for a, b in k.items() if a in ("on", "brightness")})
        return ""

    def power(on=True, name=""):
        lamp["on"] = on
        return ""
    noon = datetime.datetime.now().replace(hour=13)
    old_away = dict(home_auto._away)
    with replaced(smarthome, has_lamps=lambda: True, reachable=lambda *a, **k: True, state=lambda *a, **k: dict(lamp), set_state=set_state, lamp_power=power,
                  changed_by_user_since=lambda t: False, turned_off_by_user_since=lambda t: False), \
            replaced(home_auto, _today=lambda: {"sunset": True, "night": True}), replaced(config, LAMP_AUTO=True, LAMP_AWAY_MINUTES=30, LAMP_IDLE_OFF_MINUTES=120):
        try:
            home_auto._away.update(dimmed_at=0.0, brightness=None, looked_at=0.0, idle_turned_off=False, saved_state=None)
            for minutes, expected in ((20, (True, 80)), (35, (True, 10)), (125, (False, 10))):
                home_auto._away["looked_at"] = 0.0
                with replaced(presence, away_for=lambda m=minutes: m * 60, room_quiet_for=lambda m=minutes: m * 60, _media_playing=lambda: False):
                    home_auto.check(noon)
                assert (lamp["on"], lamp["brightness"]) == expected, (minutes, lamp)
            home_auto.on_return(125 * 60, "keyboard/mouse", False, time.time() - 125 * 60, noon)
            assert (lamp["on"], lamp["brightness"]) == (True, 80), lamp
            lamp.update(on=True, brightness=80)
            with replaced(presence, away_for=lambda: 130 * 60, room_quiet_for=lambda: 130 * 60, _media_playing=lambda: True):
                home_auto._away["looked_at"] = time.time()
                home_auto.check(noon)
            assert lamp["on"], "a film playing: someone may be watching"
        finally:
            home_auto._away.clear()
            home_auto._away.update(old_away)
            home_auto._lamp_restored_info.update(restored=False)


def test_a_long_sound_without_words_is_not_a_call():
    """11 Nov evening: 4-6 s of a TV's voices, nothing read by Google, the name detector at 0.97: a chime and "Selamat datang kembali" to an empty room."""
    with replaced(name_spotter.spotter, sure=lambda s: s >= 0.9), replaced(config, WAKE_ALIASES=config.WAKE_ALIASES or ["digital"]):
        alias = config.WAKE_ALIASES[0]
        assert stt.SpeechToText._with_spot("", 0.97, 5.3) == ""
        assert stt.SpeechToText._with_spot("", 0.97, 2.5) == alias, "a call under music, 2-3 s: still heard"
        assert stt.SpeechToText._with_spot("", 0.97, 1.0) == alias
    for said, repeated in (("Terima kasih. Terima kasih. Terima kasih. Terima kasih", True), ("terima kasih", False), ("buka firefox buka firefox", False)):
        assert bool(stt.REPEATED_RE.match(said)) is repeated, said


def test_a_call_that_was_not_sure_is_not_the_user_coming_back():
    import presence
    touched = []
    c = core.DigidawCore(voice_enabled=False)
    c.arm = lambda how="suara": None
    alias = (config.WAKE_ALIASES or ["digital"])[0]
    with replaced(presence, touch=lambda how="command": touched.append(how)), replaced(config, WAKE_ALIASES=config.WAKE_ALIASES or ["digital"]):
        now = time.time()
        c.on_heard(alias, now - 1, now)
        assert touched == [], "only an alias heard"
        c.on_heard(config.WAKE_WORDS[0], now - 1, now)
        assert touched == ["command"]


def test_how_long_was_i_away():
    import everyday
    import presence
    test_router.setup_module()
    for said in ("sudah berapa lama saya pergi", "berapa lama saya pergi tadi", "tadi saya pergi berapa lama"):
        assert test_router.route(said) == ("how_long_away", {}), said
    assert test_router.route("berapa lama saya di depan laptop") == ("screen_time", {})
    with replaced(presence, is_away=lambda: False, last_absence=lambda: {"seconds": 3050, "back_at": time.time()}):
        assert everyday.how_long_away().startswith(f"Terakhir {T} pergi 51 menit")
    with replaced(presence, is_away=lambda: False, last_absence=lambda: None):
        assert "belum pergi" in everyday.how_long_away()
    assert everyday._span_said(7500) == "2 jam 5 menit"


def test_a_sentence_said_again_teaches_what_the_first_meant():
    """11 Nov 17:46: "putuskan blue" got "Maaf, tadi kurang jelas", then "putuskan bluetooth" worked. Learned from the user's own retry."""
    import brain
    import experience
    with tempfile.TemporaryDirectory() as folder, replaced(experience, FILE=Path(folder) / "experience.json", _items=[]):
        assert experience.note_correction("putuskan blue", "putuskan bluetooth", "bluetooth", {"action": "disconnect", "device": ""})
        assert experience.meant("Putuskan blue.") == "putuskan bluetooth"
        assert [i["tool"] for i in experience.similar("putuskan blue")] == ["bluetooth"], "and an example for the local brain"
        assert not experience.note_correction("atur volume", "atur volume 50", "set_volume", {"level": 50}), "the number wasn't in the first sentence"
        assert not experience.note_correction("buka itu", "matikan lampu kamar", "lamp_power", {"on": False}), "another command, not a retry"
        assert not experience.note_correction("balas dia", "balas dia oke", "reply_message", {"text": "oke"}), "messages are never kept"
        # a looser pair is an example first, and the meaning itself once it was corrected twice
        assert experience.note_correction("ada berapa lama", "sudah berapa lama saya pergi", "how_long_away", {})
        alike = experience._similarity("ada berapa lama", "sudah berapa lama saya pergi")
        assert (experience.meant("ada berapa lama") != "") is (alike >= experience.SURE_SIMILARITY)
        experience.note_correction("ada berapa lama", "sudah berapa lama saya pergi", "how_long_away", {})
        assert experience.meant("ada berapa lama") == "sudah berapa lama saya pergi"
        experience.forget("sudah berapa lama saya pergi")
        assert experience.meant("ada berapa lama") == "", "the user said it was wrong: unlearned"

        # the whole way through the brain
        brain._puzzle.clear()
        brain._calls_this_turn.clear()
        brain._learn_from_retry("nyalakan blue", "Maaf, tadi kurang jelas. Bisa diulang?")
        assert brain._puzzle["text"] == "nyalakan blue"
        brain._calls_this_turn.append(("bluetooth", {"action": "on"}, "Bluetooth menyala."))
        brain._learn_from_retry("nyalakan bluetooth", "Bluetooth menyala.")
        brain._calls_this_turn.clear()
        assert experience.meant("nyalakan blue") == "nyalakan bluetooth" and not brain._puzzle
        brain._learn_from_retry("apa itu", "Maaf, kurang paham. Maksudnya gimana?")
        brain._puzzle["at"] -= brain.PUZZLE_SECONDS + 1
        brain._calls_this_turn.append(("lamp_power", {"on": True}, "Lampu menyala."))
        brain._learn_from_retry("apa itu lampu", "Lampu menyala.")
        brain._calls_this_turn.clear()
        assert experience.meant("apa itu") == "", "too long after: a new command"


def test_next_song_when_the_music_is_a_youtube_tab_in_the_users_browser():
    """11 Nov 21:02: "ganti musik" five times, "Lagu berikutnya" each time, and the same song went on: Firefox's tab has no next track."""
    import media
    session = {"aumid": "firefox.instance_1_1", "app": "Firefox", "title": "lagu satu", "status": media.PLAYING}
    done, played = [], []
    with replaced(media, _yt_status=lambda: None, smtc_sessions=lambda *a, **k: [dict(session)], _mix_after=lambda vid: {"id": "bbbbbbbbbbb", "title": "Lagu Dua"},
                  _play_in_background=lambda url, vid, title: played.append(url), _smtc=lambda *a, **k: done.append(a) or ["x"]), \
            replaced(media.ld, media_can_go=lambda inst, action="next": False, media_url=lambda inst: "https://www.youtube.com/watch?v=aaaaaaaaaaa",
                     media_action=lambda inst, action: done.append((inst, action)) or True):
        with replaced(media.shutil, which=lambda name: None):          # no Firefox program: Digidaw's own player
            said = media.media_control("next")
        time.sleep(0.2)
        assert "Lagu Dua" in said and "pemutar Digidaw" in said, said
        assert done == [("firefox.instance_1_1", "pause")] and played == ["https://www.youtube.com/watch?v=bbbbbbbbbbb&list=RDaaaaaaaaaaa"], (done, played)
        with replaced(media, _mix_after=lambda vid: None):
            assert "tidak punya lagu berikutnya" in media.media_control("next"), "said as it is, not 'Lagu berikutnya'"
        with replaced(media, _played=[]):
            assert "tidak punya lagu sebelumnya" in media.media_control("previous")
    done.clear()
    with replaced(media, _yt_status=lambda: None, smtc_sessions=lambda *a, **k: [dict(session, aumid="spotify", app="Spotify")], _smtc=lambda *a, **k: done.append(a) or ["spotify"]), \
            replaced(media.ld, media_can_go=lambda inst, action="next": True):
        assert media.media_control("next").startswith("Lagu berikutnya") and done, "a player with a next track: as before"


def test_next_song_stays_in_the_users_firefox():
    """Asked 11 Nov: music in Firefox, "ganti musik" goes on in Firefox, no Chrome player opened."""
    import media
    session = {"aumid": "firefox.instance_1_1", "app": "Firefox", "title": "lagu satu", "status": media.PLAYING}
    opened, own = [], []
    now_playing = [dict(session, status=0)]
    with replaced(media, _yt_status=lambda: None, smtc_sessions=lambda *a, **k: [dict(session)], _mix_after=lambda vid: {"id": "bbbbbbbbbbb", "title": "Lagu Dua"},
                  _play_in_background=lambda *a: own.append(a), FIREFOX_STARTS_WITHIN=1.2), \
            replaced(media.shutil, which=lambda name: "/usr/bin/" + name), \
            replaced(media.subprocess, Popen=lambda args, **k: opened.append(args) or now_playing.append({"aumid": "firefox.instance_1_1", "title": "Lagu Dua", "status": media.PLAYING})), \
            replaced(media.ld, media_can_go=lambda inst, action="next": False, media_url=lambda inst: "https://www.youtube.com/watch?v=aaaaaaaaaaa",
                     media_action=lambda inst, action: True, media_sessions=lambda *a, **k: list(now_playing)):
        with replaced(config, MEDIA_NEXT_MAY_OPEN_TAB=True):
            said = media.media_control("next")
        assert said.startswith("Lagu berikutnya di Firefox, Lagu Dua") and not own, (said, own)
        assert opened[0][-2:] == ["firefox", "https://www.youtube.com/watch?v=bbbbbbbbbbb&list=RDaaaaaaaaaaa"], opened
        with replaced(media.subprocess, Popen=lambda args, **k: None), replaced(config, MEDIA_NEXT_MAY_OPEN_TAB=True):
            del now_playing[1:]
            said = media.media_control("next")
        assert "belum mulai berbunyi" in said and "Putar Otomatis" in said, "it says so instead of 'Lagu berikutnya'"


def test_the_song_changes_in_the_tab_that_is_open():
    """Asked 11 Nov, after a new tab was opened: YouTube's Shift+N in the user's own Firefox tab, the focus lent for a moment. Tried for real in
    a spare Firefox: the same tab went from one song to the next, twice."""
    import media
    session = {"aumid": "firefox.instance_1_1", "app": "Firefox", "title": "lagu satu", "status": media.PLAYING}
    did, titles = [], ["lagu satu"]
    windows = [{"hwnd": "0xff", "class": "firefox", "title": "lagu satu - YouTube — Mozilla Firefox"}, {"hwnd": "0xaa", "class": "kitty", "title": "terminal"}]

    def keys(pressed, address=""):
        did.append(("keys", tuple(pressed), address))
        titles[0] = "lagu dua"
        return True
    with replaced(media, _keys_allowed=lambda: True, TAB_CHANGES_WITHIN=1.5, _yt_status=lambda: None, smtc_sessions=lambda *a, **k: [dict(session)],
                  _mix_after=lambda vid: did.append("mix") or None), \
            replaced(media.ld, windows=lambda: list(windows), active_address=lambda: "0xaa", focus=lambda a: did.append(("focus", a)) or True, send_keys=keys,
                     media_can_go=lambda inst, action="next": False, media_sessions=lambda *a, **k: [dict(session, title=titles[0])]):
        assert media.media_control("next").startswith("Lagu berikutnya")
        assert did == [("focus", "0xff"), ("keys", ("shift", "n"), "0xff"), ("focus", "0xaa")], did
        # another tab is in front in Firefox: nothing is pressed, nothing new is opened, and it says so
        did.clear()
        windows[0]["title"] = "Kotak Masuk — Mozilla Firefox"
        with replaced(media.ld, media_url=lambda inst: "https://www.youtube.com/watch?v=aaaaaaaaaaa", media_action=lambda inst, action: True), \
                replaced(media, _mix_after=lambda vid: {"id": "bbbbbbbbbbb", "title": "Lagu Dua"}), replaced(media.shutil, which=lambda name: "/usr/bin/" + name), \
                replaced(media.subprocess, Popen=lambda *a, **k: did.append("tab baru")), replaced(config, MEDIA_NEXT_MAY_OPEN_TAB=False):
            said = media.media_control("next")
        assert "tidak tampil" in said and did == [], (said, did)


def test_next_in_digidaws_own_player_asks_the_player_itself():
    """11 Nov: the click on YouTube's next button did nothing any more; the player's nextVideo() does."""
    import media
    calls = []
    with replaced(media, _yt_status=lambda: {"paused": False}, _yt_js=lambda script, await_promise=False: calls.append(script) or "api"):
        assert media.media_control("next").startswith("Lagu berikutnya")
    assert calls == [media._NEXT_JS] and calls[0].index("nextVideo") < calls[0].index("ytp-next-button")


def test_no_second_reading_of_a_song():
    """11 Nov 21:08: Google read nothing in 0.8 s of music, Whisper wrote "Oke, kembali", and the page went back."""
    import local_stt
    engine = stt.stt_engine
    asked = []
    for own, expected in ((0.7, 0), (0.2, 1), (None, 1)):
        asked.clear()
        with replaced(local_stt, available=lambda size=None: False), replaced(config, STT_PRIVACY_MODE=False), \
                replaced(engine, _recognize=lambda audio: "", online=True, needs_full_text=lambda: True, on_phrase_for_us=None,
                         _second_ear=lambda audio, duration: asked.append(duration) or ""):
            engine._recognize_smart(None, 1.2, spot=0.0, own=own)
        assert len(asked) == expected, (own, asked)


def test_a_call_heard_by_the_name_detector_alone_stays_unsure():
    """Evening of 11 Nov: the user talked with others, the detector scored that 0.9-1.0, and "gimana sih", "ya Allah", "paling semalam" were each
    answered "Maaf, kurang jelas", until Digidaw was switched off. Of 298 such calls in the log 39% led to a command (Google writing the name: 67%)."""
    import local_stt
    engine = stt.stt_engine
    for whisper, by_sound in (("Digidaw.", False), ("lagi apa", True)):
        with replaced(local_stt, available=lambda size=None: True, transcribe=lambda audio, size=None: whisper), replaced(name_spotter.spotter, sure=lambda s: s >= 0.9), \
                replaced(engine, _recognize=lambda audio: "", online=True, needs_full_text=lambda: False, on_wake_hint=lambda text: True, on_wake_unconfirmed=lambda: None,
                         _second_ear=lambda audio, duration: ""), replaced(config, STT_PRIVACY_MODE=True):
            engine._recognize_smart(None, 0.9, spot=0.98)
            assert engine.hint_by_sound is by_sound, whisper
    alias = (config.WAKE_ALIASES or ["digital"])[0]
    with replaced(config, WAKE_ALIASES=config.WAKE_ALIASES or ["digital"]), replaced(core.presence, touch=lambda how="command": None):
        for by_sound in (True, False):
            c = core.DigidawCore(voice_enabled=False)
            now = time.time()
            c._early_armed_at, c._awaiting_command, c._early_by_sound, c.armed_until = now, True, by_sound, now + 8
            c.on_heard(alias, now - 1, now + 0.1)
            assert c._armed_loose is by_sound, by_sound
        ran = []
        c = core.DigidawCore(voice_enabled=False)
        done = __import__("threading").Event()
        done.set()
        c.submit = lambda text, source: ran.append(text) or done
        for said in ("gimana sih", "ya Allah", "nggak boleh", "paling semalam", "Ya Allah kepencet anjir"):
            now = time.time()
            c._armed_loose, c._loose_rejected, c.armed_until = True, False, now + 8
            c.on_heard(said, now, now + 1)
            assert ran == [], f"talk after an unsure call: not a command, no answer ({said})"
        for said in ("buka firefox", "jam berapa sekarang", "siapa presiden indonesia"):
            now = time.time()
            c._armed_loose, c._loose_rejected, c.armed_until = True, False, now + 8
            c._last_command = ("", 0.0)
            c.on_heard(said, now, now + 1)
        assert ran == ["buka firefox", "jam berapa sekarang", "siapa presiden indonesia"], ran


def test_not_understood_twice_in_a_row_it_says_nothing_more():
    """11 Nov 21:43: "Maaf, tadi kurang jelas" … "Hmm, masih kurang jelas" … "Maaf, kurang jelas lagi": five in a row to people talking."""
    spoken, chimes, closed = [], [], []
    with replaced(core.tts, speak=lambda text: spoken.append(text), prewarm=lambda: None), \
            replaced(core, chime=lambda up=True: chimes.append(up), ack=lambda: None), replaced(config, STREAM_REPLIES=False):
        c = core.DigidawCore(voice_enabled=False)
        c.open_conversation = lambda seconds: None
        c.close_conversation = lambda: closed.append(True)
        c._say_filler = lambda: None
        c._run_with_deadline = lambda text: (f"Maaf {T}, kurang jelas. Maksudnya apa?", False)
        c._handle("paling semalam", "voice")
        assert len(spoken) == 1 and not closed, "the first time it asks"
        c._handle("orang main", "voice")
        assert len(spoken) == 1 and closed and chimes == [False], (spoken, closed, chimes)
        c._run_with_deadline = lambda text: ("Lampunya sudah nyala.", False)
        c._handle("nyalakan lampu", "voice")
        c._run_with_deadline = lambda text: (f"Maaf {T}, kurang jelas. Maksudnya apa?", False)
        c._handle("apa itu tadi", "voice")
        assert len(spoken) == 3, "after something understood it asks again"


def test_a_hanging_google_request_is_asked_again():
    """12 Nov: a request hung on a stalling Wi-Fi until the 7 s timeout (commands recognised after 6-14 s). It is asked again over a new
    connection after 1.5 s; a dead kept connection is asked again at once; only when neither answers is it an error."""
    import threading
    import requests
    import stt

    class Session:
        def __init__(self, wait=0.0, error=None):
            self.wait, self.error, self.release = wait, error, threading.Event()

        def post(self, url, data=None, headers=None, timeout=None):
            self.release.wait(self.wait)
            if self.error:
                raise self.error
            return self

    hanging, fresh = Session(wait=5), Session()
    with replaced(stt, _google_session=hanging, _new_google_session=lambda: fresh, GOOGLE_ASK_AGAIN_AFTER=0.1):
        began = time.time()
        assert stt._post_to_google("u", b"", {}, 3) is fresh
        assert time.time() - began < 1, "the second request's answer must not wait for the first"
        assert stt._google_session is fresh, "the connection that works is kept"
        hanging.release.set()
    quick = Session()
    with replaced(stt, _google_session=quick, _new_google_session=lambda: 1 / 0, GOOGLE_ASK_AGAIN_AFTER=0.3):
        assert stt._post_to_google("u", b"", {}, 3) is quick, "an answer in time asks nobody else"
    dead = Session(error=requests.ConnectionError("Remote end closed connection"))
    with replaced(stt, _google_session=dead, _new_google_session=lambda: fresh, GOOGLE_ASK_AGAIN_AFTER=2):
        began = time.time()
        assert stt._post_to_google("u", b"", {}, 3) is fresh and time.time() - began < 1
    with replaced(stt, _google_session=dead, _new_google_session=lambda: Session(error=requests.ConnectionError("no route")), GOOGLE_ASK_AGAIN_AFTER=2):
        try:
            stt._post_to_google("u", b"", {}, 3)
            raise AssertionError("no internet must still be an error")
        except requests.ConnectionError:
            pass


def test_a_lone_tutup_closes_what_was_just_opened():
    """13 Nov 01:54: "Firefox" … "tutup" was asked "Tutup apa, Tuan?" four times in a row."""
    import brain
    c = core.DigidawCore(voice_enabled=False)
    ran, said = [], []
    c._run_with_deadline = lambda text: ran.append(text) or ("", False)
    c._say_back = lambda text, source, reply, follow=True: said.append(reply)
    with replaced(brain, _last_action={"text": "firefox", "calls": [("open_application", {"name": "firefox"}, "Ke Firefox.")], "at": time.time()}):
        c._handle("tutup", "text")
        assert ran == ["tutup firefox"] and not c._pending_verb, (ran, said)
    with replaced(brain, _last_action={"text": "firefox", "calls": [("open_application", {"name": "firefox"}, "")], "at": time.time() - 300}):
        assert core.DigidawCore._just_opened() == "", "minutes later a lone tutup is a question again"
    with replaced(brain, _last_action={"text": "jam", "calls": [("get_time", {}, "")], "at": time.time()}):
        assert core.DigidawCore._just_opened() == ""


def test_mode_senyap_with_other_words_after_it_still_pauses():
    """13 Nov 01:46: "mode senyap karena tidak ada" went to the local brain, which turned the notifications on and read them out."""
    c = core.DigidawCore(voice_enabled=False)
    ran, paused = [], []
    c._run_with_deadline = lambda text: ran.append(text) or ("", False)
    c.pause = lambda minutes=0: paused.append(minutes) or "Baik."
    c._handle("mode senyap karena tidak ada", "voice")
    assert paused == [0] and not ran, (paused, ran)
    assert not core.SILENT_MODE_HEAD_RE.match("mode santai") and not core.SILENT_MODE_HEAD_RE.match("mode tidur")


def test_two_letters_are_no_window_title():
    """12 Nov 20:24: "tutup Ti" (a name cut off) closed a window with "ti" somewhere in its title."""
    import window_manager_linux as wm
    windows = [{"title": "Notifications - Mozilla Firefox", "class": "firefox", "process": "firefox", "pid": 1, "hwnd": "a"},
               {"title": "Agenda kuliah", "class": "foot", "process": "foot", "pid": 2, "hwnd": "b"}]
    with replaced(wm, _windows=lambda: windows, find_app=lambda name: None, _is_digidaw=lambda w: False):
        assert wm._find("Ti") is None
        assert wm._find("cations") is None, "the middle of a word is not a name"
        assert wm._find("agenda") is windows[1] and wm._find("kuliah") is windows[1]


def test_volume_of_an_app_with_two_words_and_of_the_music():
    """13 Nov: "atur volume Google Chrome ke-70" took 2 s through the local brain; "atur volume musik 50" found no app called Musik."""
    for said, expected in (("atur volume google chrome ke-70", ("app_volume", {"app": "google chrome", "level": 70})),
                           ("atur volume google chrome 100%", ("app_volume", {"app": "google chrome", "level": 100})),
                           ("naikkan volume chrome ke 70", ("app_volume", {"app": "chrome", "level": 70}))):
        assert test_router.route(said) == expected, (said, test_router.route(said))
    for said in ("naikkan volume lagi 20", "turunkan volume sedikit lagi 10", "atur volume ke 50"):
        assert (test_router.route(said) or ("",))[0] != "app_volume", (said, test_router.route(said))
    import linux_desktop as ld
    stream = {"index": 7, "app": "Google Chrome"}
    ran = []
    with replaced(ld, _sink_inputs=lambda: [stream], _own_stream=lambda i: False, _app_of=lambda i: i["app"], _input_percent=lambda i: 100,
                  run=lambda args, **k: ran.append(args)), \
            replaced(pc_control, _stream_Matches=lambda i, wanted: wanted.lower() in i["app"].lower()):
        reply = pc_control.app_volume("musik", 50)
    assert "Tidak ada aliran" not in reply and ["pactl", "set-sink-input-volume", "7", "50%"] in ran, (reply, ran)


def test_the_fallback_voice_starts_before_edge_is_given_up():
    """12-13 Nov: 4.7-6.8 s of silence when Edge stalled, because the local voice only began after the 3 s deadline."""
    import threading
    import tts
    engine = tts.tts_engine
    made = []

    def piper(text, path):
        made.append(text)
        path.write_bytes(b"RIFFdata")
    with replaced(engine, _synth_piper=piper), replaced(tts, EDGE_FALLBACK_HEAD_START=0.05):
        if not tts.PIPER_MODEL.exists():
            return
        engine._stop.clear()
        engine._prepare_fallback("Suhu CPU 47 derajat.", threading.Event())          # Edge stays silent
        path = engine._take_fallback("Suhu CPU 47 derajat.")
        assert path and path.exists() and made == ["Suhu CPU 47 derajat."], (path, made)
        path.unlink()
        heard = threading.Event()
        engine._prepare_fallback("Sudah merah.", heard)
        heard.set()                                                                    # Edge spoke in time: nothing is made
        engine._drop_fallback()
        time.sleep(0.2)
        assert made == ["Suhu CPU 47 derajat."] and engine._take_fallback("Sudah merah.") is None, made


def test_raising_the_volume_to_a_lower_number_means_its_tenfold():
    """13 Nov: "naikkan volume ke 8" twice, 8 percent twice (eighty, its zero not heard)."""
    import system_control as sc
    with replaced(sc, _last_command={"text": "naikkan volume ke 8", "at": time.time()}):
        assert sc.raised_level(8, 35) == 80 and sc.raised_level(8, 5) == 8 and sc.raised_level(8, None) == 8
        assert sc.raised_level(40, 60) == 40, "only a number that small is a cut-off one"
    with replaced(sc, _last_command={"text": "turunkan volume ke 8", "at": time.time()}):
        assert sc.raised_level(8, 35) == 8
    with replaced(sc, _last_command={"text": "naikkan volume ke 8", "at": time.time() - 60}):
        assert sc.raised_level(8, 35) == 8
    assert test_router.route("lampu mode merah") == ("lamp_color", {"color": "merah", "name": "lampu"})


def test_the_next_sentence_is_not_waited_for_half_a_minute():
    """13 Nov 13:22: "Nah, sudah balik, Tuan." and then 30 s of silence, while Edge hung on the second sentence."""
    import threading
    import tts
    engine = tts.tts_engine
    spoken, hang = [], threading.Event()

    def synthesize(text, *a, **k):
        hang.wait(5)                      # Edge never answers
        return None, False
    gave_up = []
    with replaced(engine, _synthesize=synthesize, _speak_one=lambda chunk, prefetched=None, late=None: spoken.append((chunk, prefetched)),
                  edge_failed=lambda: gave_up.append(1)), replaced(tts, NEXT_SENTENCE_WAIT=0.2):
        engine._stop.clear()
        began = time.time()
        engine._speak_chunks(["Nah, sudah balik.", "Ada satu pesan."])
        took = time.time() - began
    hang.set()
    assert spoken == [("Nah, sudah balik.", None), ("Ada satu pesan.", None)] and took < 2, (spoken, took)
    assert gave_up == [], "a late sentence is asked for again in the same voice, not the rest of the answer sent to the other voice (17 Nov)"


def test_a_slow_edge_is_waited_for_not_handed_to_the_other_voice():
    """17 Nov: both local voices are a woman's. Handing slow sentences over at once (13 Nov) put 19-26% of the answers in her voice."""
    import tts
    assert tts.EDGE_FIRST_AUDIO_DEADLINE >= 6 and tts.EDGE_HEDGE_AFTER < tts.EDGE_FIRST_AUDIO_DEADLINE / 2
    assert tts.EDGE_FALLBACK_HEAD_START < tts.EDGE_FIRST_AUDIO_DEADLINE
    assert not hasattr(tts.tts_engine, "_edge_slow"), "no early hand-over while Edge is only slow"

def test_routes():
    test_router.setup_module()
    for said, expected in (("nyalakan lampu merah", ("lamp_color", {"color": "merah", "name": "lampu"})), ("nyalakan lampu", ("lamp_power", {"on": True, "name": "lampu"})),
                           ("pengingat apa", ("list_timers", {})), ("ada pengingat apa saja", ("list_timers", {}))):
        assert test_router.route(said) == expected, (said, test_router.route(said))


if __name__ == "__main__":
    ok = True
    for test in [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v) and k != "test_router"]:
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
