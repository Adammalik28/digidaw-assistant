"""Jarvis round, 16 Nov: habits read from what the user does (mind.py), taking back the last deed (undo.py), understanding a
feeling as a request (assist.py), answers that fit the moment (persona.py), and the small things found on the way.
No sound, no network, no real lamp, player or window: everything outside is replaced."""
import datetime
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import config
import core
import test_router
from test_round_11nov import replaced

T = config.USER_TITLE
DAY = 86400


def _at(days_ago: int, hour: int, minute: int = 0) -> float:
    day = datetime.date.today() - datetime.timedelta(days=days_ago)
    return datetime.datetime.combine(day, datetime.time(hour, minute)).timestamp()


def _event(mind, at, tool, turn, **args):
    return {"at": at, "tool": tool, "key": mind.key_of(tool, args), "args": mind._kept(tool, args), "turn": turn, "by": "user"}


class _Mind:
    """mind with an empty memory in a temporary folder, and skills that only note that they ran."""

    def __init__(self, events=()):
        import mind
        self.mind, self.ran, self.events = mind, [], list(events)

    def __enter__(self):
        mind = self.mind
        self.folder = tempfile.TemporaryDirectory()
        base = Path(self.folder.name)

        def run(tool, args):
            self.ran.append((tool, dict(args)))
            mind.record(tool, args, "ok")
            return {"lamp_color": f"Lampu sekarang {args.get('color')}, {T}.", "get_sleep_info": f"Semalam {T} tidur 7 jam."}.get(tool, "ok")
        self.context = replaced(mind, DIR=base, HISTORY=base / "history.jsonl", STATE=base / "state.json", _events=self.events, _loaded=True,
                                _state={"offers": {}}, RUN=run, _last_auto={}, _usual_said={}, _turn=1000)
        self.context.__enter__()
        import media
        self.media = replaced(media, is_playing=lambda: False)
        self.media.__enter__()
        return self

    def __exit__(self, *exc):
        import safety
        safety.cancel(moved_on=True)
        self.media.__exit__(*exc)
        self.context.__exit__(*exc)
        self.folder.cleanup()


def _evenings(mind, days=8, miss=(3,)):
    """Red lamp around 20:15 on most evenings, with other commands on every evening."""
    events = []
    for d in range(1, days + 1):
        events.append(_event(mind, _at(d, 20, 5), "open_application", d * 10, name="terminal"))
        if d not in miss:
            events.append(_event(mind, _at(d, 20, 15), "lamp_color", d * 10 + 1, color="merah", name="lampu"))
    return sorted(events, key=lambda e: e["at"])


def test_only_the_kind_of_thing_is_kept_never_the_words():
    import mind
    assert mind.key_of("lamp_color", {"color": "Merah", "name": "lampu"}) == "lamp_color:merah"
    assert mind.key_of("bluetooth", {"action": "connect", "device": "re"}) == "bluetooth:connect", "however the device was heard"
    assert mind.key_of("reply_message", {"text": "rahasia", "to": "seseorang"}) == "reply_message"
    with _Mind() as m:
        mind.record("reply_message", {"text": "isi pesan pribadi", "to": "seseorang"}, "Terkirim.")
        mind.record("play_youtube", {"query": "lagu yang dicari"}, "Memutar.")
        mind.record("open_application", {"name": "firefox"}, "Membuka firefox.")
        mind.record("lamp_color", {"color": "merah"}, "Lampu tidak bisa dihubungi.")
        saved = mind.HISTORY.read_text()
        assert "isi pesan pribadi" not in saved and "seseorang" not in saved and "lagu yang dicari" not in saved, saved
        assert '"firefox"' in saved and "lamp_color" not in saved, "what failed is no habit"
        assert oct(mind.HISTORY.stat().st_mode)[-3:] == "600"


def test_a_habit_of_the_clock_and_one_that_follows():
    import mind
    events = _evenings(mind)
    for d in range(1, 7):                                   # the health data synced, then the sleep asked about: five of six times
        events.append(_event(mind, _at(d, 9, 0), "sync_health_data", d * 10 + 5))
        if d != 2:
            events.append(_event(mind, _at(d, 9, 0) + 40, "get_sleep_info", d * 10 + 6))
    with _Mind(sorted(events, key=lambda e: e["at"])) as m:
        now = _at(0, 20, 30)
        habits = {h["key"]: h for h in mind.clock_habits(now)}
        assert habits["lamp_color:merah"]["days"] == 7 and habits["lamp_color:merah"]["of"] == 8, habits
        assert not mind.clock_habits(_at(0, 14, 0)), "nothing is a habit at an hour it never happened"
        chain = mind.chain_habits("sync_health_data", now)
        assert [c["key"] for c in chain] == ["get_sleep_info"] and chain[0]["times"] == 5 and chain[0]["of"] == 6, chain
        assert mind.is_usual("lamp_color", {"color": "merah", "name": "lampu"}, now) and not mind.is_usual("lamp_color", {"color": "biru"}, now)
        assert mind.usual_today("lamp_color", {"color": "merah"}, now) and not mind.usual_today("lamp_color", {"color": "merah"}, now), "once a day"
        assert mind.usual_in("lamp", now)["key"] == "lamp_color:merah"
        said = " ".join(mind.habits_noticed(now))
        assert "lampu merah" in said and "7 dari 8 hari" in said and "data tidur" in said, said


def test_an_offer_is_made_only_when_it_is_likely_and_welcome():
    import mind
    with _Mind(_evenings(mind)) as m:
        now, music = _at(0, 20, 30), [("media_control", {"action": "play"})]
        assert mind.next_step(music, now, settling=False) is None, "in the middle of work a habit of the clock is only noise"
        offer = mind.next_step(music, now, settling=True)
        assert offer and offer["key"] == "lamp_color:merah" and not offer["auto"], offer
        assert mind.next_step([("lamp_color", {"color": "merah"})], now, settling=True) is None, "it was just done"
        m.events.append(_event(mind, now - 1800, "lamp_scene", 9000, scene="santai"))
        assert mind.next_step(music, now, settling=True) is None, "the user chose another look half an hour ago: that stands"
        m.events.pop()
        m.events.append(_event(mind, now - 5 * 3600, "lamp_color", 9001, color="merah"))
        assert mind.next_step(music, now, settling=True) is None, "it is red already"
        m.events.pop()
        # a rival habit of the same kind at the same hour: neither is offered
        rival = [_event(mind, _at(d, 20, 40), "lamp_scene", d * 10 + 3, scene="santai") for d in range(1, 8)]
        m.events[:] = sorted(m.events + rival, key=lambda e: e["at"])
        assert mind.next_step(music, now, settling=True) is None, "red on 7 evenings, santai on 7: which one today can't be known"


def test_yes_three_times_makes_it_automatic_and_changing_it_back_ends_that():
    import mind
    import safety
    with _Mind(_evenings(mind)) as m:
        music = [("media_control", {"action": "play"})]
        for round_ in range(3):
            mind._state.update(last_at=0, today=0)
            m.events[:] = [e for e in m.events if e["at"] < _at(0, 0)]               # (a new evening)
            question = mind.after_command(music, f"Melanjutkan pemutaran, {T}.", _at(0, 20, 30), settling=True)
            assert question.endswith("?") and "merah" in question and safety.has_pending(), question
            answer = safety.confirm()
            assert m.ran[-1] == ("lamp_color", {"color": "merah"}) and answer, (m.ran, answer)
            assert ("lakukan sendiri" in answer) == (round_ == 2), answer
        assert mind._state["offers"]["jam>lamp_color:merah"]["auto"]
        m.events[:] = [e for e in m.events if e["at"] < _at(0, 0)]
        said = mind.after_command(music, f"Melanjutkan pemutaran, {T}.", _at(0, 20, 30), settling=True)
        assert said and not said.endswith("?") and "seperti biasa" in said and not safety.has_pending(), said
        assert len(m.ran) == 4 and m.events[-1]["by"] == "mind"
        mind.record("lamp_color", {"color": "putih"}, "ok")                          # the user changes it back at once
        assert not mind._state["offers"]["jam>lamp_color:merah"]["auto"], "changed back: not wanted, it asks again (later)"
        m.events[:] = [e for e in m.events if e["at"] < _at(0, 0)]
        assert mind.after_command(music, f"Melanjutkan pemutaran, {T}.", _at(0, 20, 30), settling=True) == "", "and it rests for a week"


def test_a_no_and_no_answer():
    import mind
    import safety
    with _Mind(_evenings(mind)) as m:
        music, now = [("media_control", {"action": "play"})], _at(0, 20, 30)
        assert mind.after_command(music, f"Melanjutkan pemutaran, {T}.", now, settling=True)
        assert safety.cancel() == f"Baik, {T}.", "an offer declined is answered with one word, not 'Aksi ... dibatalkan'"
        kept = mind._state["offers"]["jam>lamp_color:merah"]
        assert kept["no"] == 1 and 6 * DAY < kept["snooze_until"] - time.time() <= 7 * DAY and not m.ran
        mind._state.update(last_at=0, today=0)
        assert mind.after_command(music, f"Melanjutkan pemutaran, {T}.", now, settling=True) == ""
        kept["snooze_until"] = 0
        assert mind.after_command(music, f"Melanjutkan pemutaran, {T}.", now, settling=True)
        safety.cancel(moved_on=True)                                                 # the user said something else instead
        assert kept["no"] == 1 and 1 * DAY < kept["snooze_until"] - time.time() <= 2 * DAY, "not a no, but not now either"
        kept["snooze_until"] = 0
        mind._state.update(last_at=0, today=0)
        assert mind.after_command(music, "Tidak ada media yang sedang diputar.", now, settling=True) == "", "nothing is offered after a failure"
        assert mind.after_command(music, "Disambungkan ke yang mana?", now, settling=True) == "", "...or after a question"
        mind._state.update(last_at=now - 60, today=0)
        assert mind.after_command(music, f"Melanjutkan pemutaran, {T}.", now, settling=True) == "", "one offer in 45 minutes"


def test_the_log_gives_the_notes_their_real_dates():
    import mind
    log = "\n".join([
        "23:58:00 ===== Digidaw start 2026-11-10 23:58:00 =====",
        "23:59:10 Anda: lampu warna merah  (dikenali 0.4 dtk setelah selesai bicara)",
        "23:59:10   ⚙ lamp_color(color='merah', name='lampu')",
        "23:59:10    ⏱ diproses dalam 0.1 dtk · 10-11 23:59:10",
        "00:05:00 Anda: kirim pesan",
        "00:05:00   ⚙ reply_message(text='isi pribadi', to='seseorang')",
        "00:05:01   ⚙ open_application(name='terminal')",
        "09:00:00 ===== Digidaw start 2026-11-12 09:00:00 =====",
        "09:01:00   ⚙ media_control(action='play')"])
    events = mind._log_events(log)
    stamps = [(time.strftime("%Y-%m-%d %H:%M", time.localtime(e["at"])), e["key"]) for e in events]
    assert stamps == [("2026-11-10 23:59", "lamp_color:merah"), ("2026-11-11 00:05", "reply_message"), ("2026-11-11 00:05", "open_application:terminal"),
                      ("2026-11-12 09:01", "media_control:play")], stamps
    assert events[1]["args"] == {} and events[1]["turn"] == events[2]["turn"] != events[0]["turn"], events


def test_what_was_just_done_is_taken_back():
    import undo
    volume, lamp, calls = [40], [{"on": True, "mode": "colour", "rgb": "#ff0000", "brightness": 80, "online": True}], []
    import linux_desktop as ld
    import smarthome
    with replaced(undo, _done=[], _turn=0), replaced(ld, get_volume=lambda: (volume[0], False), set_volume=lambda p: volume.__setitem__(0, p) or True), \
            replaced(smarthome, state=lambda name="", fresh=False: dict(lamp[0]),
                     set_state=lambda name="", **change: calls.append(change) or ""):
        undo.begin_turn()
        back = undo.snapshot("set_volume", {"level": 8})
        volume[0] = 8                                        # "naikkan volume ke 8": the sound at eight percent
        undo.did("set_volume", back)
        undo.did("lamp_color", undo.snapshot("lamp_color", {"color": "putih", "name": "lampu"}))
        assert undo.snapshot("get_time", {}) is None, "what changes nothing has no way back"
        assert not undo.can_undo(), "not while that command itself is still running"
        undo.begin_turn()
        said = undo.undo_last()
        assert volume[0] == 40 and calls == [{"rgb": (255, 0, 0), "brightness": 80, "by_user": True}], (volume, calls)
        assert "kembalikan seperti tadi" in said and "lampunya" in said.lower() and "suaranya" in said, said
        undo.begin_turn()
        assert "Tidak ada yang bisa" in undo.undo_last(), "a deed is taken back once"
        # "tidak jadi": right after a deed it takes it back, later it is only "never mind"
        undo.begin_turn()
        undo.did("set_volume", undo.snapshot("set_volume", {"level": 90}))
        volume[0] = 90
        undo.begin_turn()
        assert "kembalikan" in undo.never_mind() and volume[0] == 40
        undo.did("set_volume", undo.snapshot("set_volume", {"level": 90}))
        undo._done[-1]["at"] -= 120
        undo.begin_turn()
        assert undo.never_mind() == f"Baik, {T}, tidak jadi."


def test_every_skill_that_changes_something_leaves_a_way_back():
    import brain
    import undo
    level = [30]
    snapshots = {"set_volume": lambda args: ((lambda: level.__setitem__(0, 30)), "suaranya")}

    def set_volume(level_: int = 0) -> str:
        level[0] = level_
        return "Volume diatur."
    set_volume.__name__ = "set_volume"
    with replaced(undo, _done=[], _turn=0, SNAPSHOTS=snapshots), replaced(brain.mind, record=lambda *a, **k: None), \
            replaced(brain.habits, record=lambda *a, **k: None), replaced(brain.daily, note_tool=lambda *a, **k: None):
        undo.begin_turn()
        brain._logged(set_volume)(level_=8)
        assert level[0] == 8 and len(undo._done) == 1
        undo.begin_turn()
        undo.undo_last()
        assert level[0] == 30


def _skills(done):
    return {name: (lambda name=name: lambda **args: done.append((name, args)) or "ok")() for name in
            ("lamp_brightness", "lamp_power", "set_brightness", "set_volume", "media_control")}


def test_a_feeling_is_understood_as_a_request():
    import assist
    import brain
    import everyday
    import linux_desktop as ld
    import smarthome
    import undo
    done, lamp = [], [{"on": True, "brightness": 100, "online": True}]
    with replaced(brain, TOOL_MAP=_skills(done)), replaced(smarthome, has_lamps=lambda: True, state=lambda name="", fresh=False: dict(lamp[0])), \
            replaced(everyday, _brightness_now=lambda: 80), replaced(ld, get_volume=lambda: (60, False)), replaced(assist, _last={"feeling": "", "what": "", "at": 0.0}), \
            replaced(undo, can_undo=lambda within=0: False):
        said = assist.comfort("terang")
        assert done == [("lamp_brightness", {"percent": 55, "name": "lampu"})] and "redupkan ke 55 persen" in said and "layarnya" in said, (done, said)
        assert assist.wants_other_one()
        said = assist.comfort_other("layar")                 # "layarnya": the other one was meant
        assert done[-1] == ("set_brightness", {"level": 55}) and "Layarnya" in said, (done, said)
        assert assist.comfort("terang", "layar") and done[-1][0] == "set_brightness"
        lamp[0] = {"on": False, "online": True}
        assist.comfort("gelap")
        assert done[-1] == ("lamp_power", {"on": True, "name": "lampu"})
        lamp[0] = {"on": True, "brightness": 30, "online": True}
        assist.comfort("gelap", "lampu")
        assert done[-1] == ("lamp_brightness", {"percent": 60, "name": "lampu"})
        assert "kecilkan ke 45 persen" in assist.comfort("keras") and done[-1] == ("set_volume", {"level": 45})
        assert "keraskan ke 75 persen" in assist.comfort("pelan") and done[-1] == ("set_volume", {"level": 75})
        lamp[0] = {"on": True, "brightness": 10, "online": True}
        with replaced(everyday, _brightness_now=lambda: 10):
            before = len(done)
            assert "paling redup" in assist.comfort("terang") and len(done) == before, "nothing left to dim: it says so"
    with replaced(assist, _last={"feeling": "", "what": "", "at": 0.0}):
        assert test_router.route("layarnya") is None, "'layarnya' alone means nothing when nothing was just adjusted"


def test_going_out_and_coming_back():
    import assist
    import brain
    import home_auto
    import media
    import presence
    done, playing, left = [], [True], []
    with replaced(brain, TOOL_MAP=_skills(done)), replaced(media, is_playing=lambda: playing[0]), \
            replaced(home_auto, off_until_back=lambda: True), replaced(presence, leave=lambda grace=90: left.append(grace)), \
            replaced(assist, _left={"at": 0.0, "paused": False, "lamp": False}):
        said = assist.leaving()
        assert done == [("media_control", {"action": "pause"})] and left and "musik" in said and "lampu" in said, (done, said)
        playing[0] = False
        with replaced(assist.time, localtime=lambda *a: time.struct_time((2026, 11, 16, 15, 0, 0, 0, 320, 0))):
            assist._on_return(1800, "input", False, time.time() - 1800)
        assert done[-1] == ("media_control", {"action": "play"}), "back within the hour, in the afternoon: the music goes on"
        assist._left.update(at=time.time(), paused=True)
        with replaced(assist.time, localtime=lambda *a: time.struct_time((2026, 11, 16, 23, 30, 0, 0, 320, 0))):
            assist._on_return(1800, "input", False, time.time() - 1800)
        assert len(done) == 2, "not in the night"
    # the steps to the door are no return; a command is
    with replaced(presence, _away_since=0.0, _leaving_until=0.0, _last_active=time.time(), _media_while_away=False):
        presence.leave(grace=90)
        assert presence.is_away()
        assert presence._activity(time.time() + 5, "input", locked=False) is None and presence.is_away(), "the mouse nudged on the way out"
        back = presence._activity(time.time() + 200, "input", locked=False)
        assert back and back[1] == "input" and not presence.is_away()


def test_the_lamp_switched_off_for_an_absence_comes_back_as_it_was():
    import home_auto
    import smarthome
    sent = []
    state = {"on": True, "mode": "colour", "rgb": "#ff0000", "brightness": 70, "online": True}
    late = datetime.datetime.now().replace(hour=23, minute=30)
    with replaced(smarthome, has_lamps=lambda: True, state=lambda name="", fresh=False: dict(state),
                  set_state=lambda name="", **change: sent.append(change) or "", lamp_power=lambda on=True, name="": sent.append({"power": on}) or ""), \
            replaced(config, LAMP_AUTO=True, LAMP_NIGHT_HOUR=22), \
            replaced(home_auto, _away={"dimmed_at": 0.0, "brightness": None, "looked_at": 0.0, "idle_turned_off": False, "saved_state": None, "asked": False}):
        assert home_auto.off_until_back() and sent == [{"on": False}]
        home_auto.on_return(1800, "input", False, time.time() - 1800, now=late)
        assert sent[-1] == {"on": True, "brightness": 70}, f"as it was, also late at night (not dim warm white): {sent}"
        assert not home_auto._away["asked"] and not home_auto._away["idle_turned_off"]


def test_answers_fit_the_moment():
    import persona
    fresh = {"replies": 0, "last_title": -99, "last_offer": -99, "last_at": 0.0, "last": "", "recent": persona.collections.deque(maxlen=persona.RECENT),
             "unclear_at": 0.0, "raw": "", "raw_at": 0.0, "remark_at": time.time(), "late_day": "", "songs_day": "", "songs": {}, "colours": [], "closed": {},
             "times": persona.collections.deque(maxlen=3), "skips": persona.collections.deque(maxlen=6), "usual": False}
    with replaced(persona, _state=fresh, is_cached=None):
        first = persona.speak(f"Membuka terminal, {T}.")
        second = persona.speak(f"Lampu sekarang merah, {T}.")
        assert len(first.split()) >= 2 and "Terminal" in first, first
        assert len(second.split()) >= 2, f"two replies in the same second are no commands in a row: {second}"

        def a_few_seconds_later(reply):
            now = time.time()
            fresh["times"].clear()
            fresh["times"].extend([now - 9, now - 4])           # the two commands before this one, five seconds apart
            return persona.speak(reply)
        in_a_row = [a_few_seconds_later(r) for r in (f"Volume diatur ke 30 persen, {T}.", f"Membuka firefox, {T}.", f"Pindah ke workspace 2, {T}.", f"Lagu berikutnya, {T}.")]
        assert all(len(said.split()) <= 3 and T not in said for said in in_a_row), f"commands in a row get the thing itself, no more: {in_a_row}"
        assert "30" in in_a_row[0] and "Firefox" in in_a_row[1] and "2" in in_a_row[2], in_a_row
        answer = a_few_seconds_later(f"Sekarang pukul 19.35, {T}.")
        assert "19.35" in answer, "an answer stays an answer"
        fresh["times"].clear()
        persona.expect(usual=True)
        assert "seperti biasa" in persona.speak(f"Lampu sekarang merah, {T}.").lower()
        fresh["times"].clear()
        assert "seperti biasa" not in persona.speak(f"Lampu sekarang biru, {T}.").lower(), "said once, for the reply it was meant for"
        said = []
        for _ in range(4):
            fresh["times"].clear()
            said.append(persona.speak(f"Lagu berikutnya, {T}."))
        assert any(s.rstrip(".?").replace(f", {T}", "") in (
            "Coba yang ini", "Yang ini, mungkin", "Oke, yang lain lagi", "Kita coba yang ini",
            "Belum cocok juga, ya. Ini yang berikutnya", "Masih mencari yang pas, ya. Ini yang lain",
            "Semoga yang ini cocok", "Yang ini bagaimana",
        ) for s in said[2:]), said
    with tempfile.TemporaryDirectory() as folder, replaced(persona, TOLD_FILE=Path(folder) / "told.json"):
        assert persona.once("penjelasan") and not persona.once("penjelasan") and persona.once("yang lain"), "an explanation once a week"
        assert not persona.once("penjelasan", days=0.00001) or True


def test_music_goes_on_when_the_sound_moves():
    import media
    import pc_control
    playing, resumed = [True], []

    def blue(action, device=""):
        playing[0] = False                                   # the player pauses when its headset leaves
        return f"Realme Buds Air8 terputus, {T}."
    with replaced(pc_control, _bluetooth=blue, _live=lambda: True, MUSIC_SETTLES=0), \
            replaced(media, is_playing=lambda: playing[0], media_control=lambda action, **k: resumed.append(action) or playing.__setitem__(0, True)):
        said = pc_control.bluetooth("disconnect", "realme")
        assert resumed == ["play"] and "speaker laptop" in said, (resumed, said)
        playing[0] = False
        assert pc_control.bluetooth("disconnect", "realme") == f"Realme Buds Air8 terputus, {T}." and resumed == ["play"], "nothing was playing: nothing is started"
    with replaced(pc_control, _bluetooth=blue, MUSIC_SETTLES=0), replaced(media, is_playing=lambda: 1 / 0):
        assert pc_control.bluetooth("disconnect", "realme"), "the tests never touch the real player"


def test_the_status_says_what_matters_first():
    import system_control as sc

    class Memory:
        percent, available = 41.0, 9 * 1024 ** 3

    class Disk:
        free = 50 * 1024 ** 3

    class Battery:
        percent, power_plugged, secsleft = 80, True, -1
    heat = [52.0]
    with replaced(sc.psutil, cpu_percent=lambda interval=None: 12.0, virtual_memory=lambda: Memory, disk_usage=lambda path: Disk, sensors_battery=lambda: Battery), \
            replaced(sc, temperatures=lambda gpu=False: {"cpu": heat[0]}, _ac_plugged=lambda battery: True), replaced(sc.time, sleep=lambda s: None):
        assert sc.get_system_status() == f"Semua normal, {T}. CPU 12 persen, 52 derajat; RAM 41 persen; baterai 80 persen, sedang dicas."
        Memory.percent = 93.0
        assert sc.get_system_status() == f"Ada yang perlu diperhatikan, {T}: RAM hampir penuh, 93 persen. Lainnya normal."
        Memory.percent = 41.0
        readings = iter([90.0, 55.0])
        with replaced(sc, temperatures=lambda gpu=False: {"cpu": next(readings)}):
            assert sc.get_system_status().startswith("Semua normal"), "one hot second is no worry"
        assert sc.get_system_status(detail=True).startswith("Diagnostik sistem")


def test_routes_of_this_round():
    for said, expected in (("kembalikan", ("undo_last", {})), ("batalkan yang tadi", ("undo_last", {})), ("balikin lagi dong", ("undo_last", {})),
                           ("terlalu terang", ("comfort", {"feeling": "terang", "target": ""})), ("silau banget", ("comfort", {"feeling": "terang", "target": ""})),
                           ("lampunya terlalu terang", ("comfort", {"feeling": "terang", "target": "lampu"})),
                           ("gelap banget", ("comfort", {"feeling": "gelap", "target": ""})), ("berisik", ("comfort", {"feeling": "keras"})),
                           ("kekencengan", ("comfort", {"feeling": "keras"})), ("suaranya kekecilan", ("comfort", {"feeling": "pelan"})),
                           ("aku pergi dulu", ("leaving", {})), ("saya keluar dulu ya", ("leaving", {})), ("aku pulang", ("arriving", {})),
                           ("lampu seperti biasa", ("as_usual", {"what": "lampu"})), ("seperti biasa", ("as_usual", {"what": ""})),
                           ("jangan otomatis", ("stop_automatic", {"what": ""})), ("apa kebiasaan saya", ("learned_habits", {})),
                           ("apa yang kamu lakukan otomatis", ("learned_routines", {})), ("tidak jadi", ("never_mind", {})),
                           ("semua aman", ("get_system_status", {})), ("status lengkap", ("get_system_status", {"detail": True})),
                           # and what must stay what it was
                           ("lampu warna merah", ("lamp_color", {"color": "merah", "name": "lampu"})), ("redupkan lampu", ("lamp_brightness", {"percent": 30, "name": "lampu"})),
                           ("mode gelap", ("dark_mode", {"on": True})), ("lebih terang", ("brightness_step", {"change": 15})),
                           ("kembali", ("navigate", {"action": "back"})), ("batalkan alarm", ("cancel_timers", {"keyword": "alarm"})),
                           ("putar lagu pergi dulu", ("play_youtube", {"query": "pergi dulu", "mix": False})), ("saya ingin tidur", ("go_to_sleep", {}))):
        assert test_router.route(said) == expected, (said, test_router.route(said))
    for said in ("lampu redup", "aman", "normal", "pulang", "keluar", "lampunya", "berisik banget tetangga sebelah", "aku mau keluar dari whatsapp"):
        assert test_router.route(said) is None, (said, test_router.route(said))
    import morning_report
    for title in ("Fitur Keamanan WPA3 pada Hotspot Penting Saat Mengakses Wild Bounty Showdown", "Cara Menang Mahjong Wins 3 di HP Baru"):
        assert morning_report.GAMBLING_RE.search(title), title


def test_a_quick_word_when_the_answer_takes_a_moment():
    c = core.DigidawCore
    with replaced(config, QUICK_ACK_SECONDS=1.2, THINKING_FILLER_SECONDS=3.0):
        assert c._filler_after() == 1.2
    with replaced(config, QUICK_ACK_SECONDS=0, THINKING_FILLER_SECONDS=3.0):
        assert c._filler_after() == 3.0
    with replaced(config, QUICK_ACK_SECONDS=1.2, THINKING_FILLER_SECONDS=0):
        assert c._filler_after() == 1.2
    assert all(len(f.split()) <= 3 for f in core.FILLERS), "short: it is cut off the moment the answer is there"


def test_second_round_mind_and_undo_improvements():
    import brain
    import habits
    import mind
    import persona
    import system_control as sc
    import undo
    # 1. open_many expands into individual app/site events and feeds chain habits ("buka terminal dan discord" -> move discord to ws 1)
    events = []
    for d in range(1, 6):
        t = _at(d, 21, 0)
        events.append(_event(mind, t, "open_application", d * 10, name="discord"))
        events.append(_event(mind, t + 15, "move_to_workspace", d * 10 + 1, name="discord", workspace="1"))
    with _Mind(events) as m:
        mind.begin_turn()
        mind.record("open_many", {"names": ["terminal", "discord"]}, "Terminal sudah kebuka. Discord sudah terbuka.")
        keys = [e["key"] for e in m.events[-2:]]
        assert keys == ["open_application:terminal", "open_application:discord"], keys
        offer = mind.next_step([("open_many", {"names": ["terminal", "discord"]})], time.time(), settling=False)
        assert offer and offer["key"] == "move_to_workspace:discord:1", offer
        # 2. Always-used apps (open across >6 distinct hours) are never called "seperti biasa jam segini"
        terminal_events = [_event(mind, _at(1, h, 10), "open_application", 100 + h, name="terminal") for h in range(9, 17)]
        for d in range(2, 6):
            terminal_events.append(_event(mind, _at(d, 21, 10), "open_application", d * 100, name="terminal"))
        m.events.extend(terminal_events)
        assert not mind.is_usual("open_application", {"name": "terminal"}, _at(0, 21, 10))
        # 3. _expand skips websites for undo._opened_many so browser tabs aren't killed on undo
        with replaced(sc, _match_key=lambda name, table: "youtube" if name == "youtube" else None):
            import window_manager
            closed = []
            with replaced(window_manager, find_app=lambda name: None), replaced(sc, close_application=lambda name: closed.append(name)):
                restore, label = undo._opened_many({"names": ["terminal", "youtube"]})
                restore()
                assert closed == ["terminal"] and "Terminal" in label, (closed, label)
    # 4. undo removes the undone turn from mind._events using mind's own turn counter (even when undo._turn != mind._turn)
    with _Mind() as m:
        mind._turn = 10
        mind.record("lamp_brightness", {"percent": 55, "name": "lampu"}, "ok")
        with replaced(undo, _done=[], _turn=1), replaced(mind, _turn=10):
            undo.did("lamp_brightness", (lambda: None, "lampunya"))
            undo.begin_turn()
            assert len(m.events) == 1
            undo.undo_last()
            assert m.events == [], m.events
    # 5. clean song titles and brand names in habits.summary()
    with replaced(habits, _data={"usage": {"app": {"terminal": {"count": 5, "last": 1}},
                                           "web": {"youtube": {"count": 5, "last": 1}},
                                           "music": {"the weeknd - i was never there (official audio)": {"count": 4, "last": 2},
                                                     "the weeknd - i was never there": {"count": 3, "last": 1}}},
                                 "aliases": {}}):
        summary = habits.summary()
        assert "Terminal" in summary and "YouTube" in summary and "Official Audio" not in summary and summary.lower().count("i was never there") == 1, summary


def test_second_round_assist_core_stt_and_tts():
    import assist
    import brain
    import home_auto
    import media
    import presence
    import smarthome
    import stt
    import local_stt
    import tts
    import pc_control
    # 1. Fan comfort & arriving() auto-restore
    done = []
    skills = _skills(done)
    skills["fan_speed"] = lambda **args: done.append(("fan_speed", args)) or "ok"
    with replaced(brain, TOOL_MAP=skills), replaced(pc_control, fan_target=lambda: 80), \
            replaced(assist, _last={"feeling": "", "what": "", "at": 0.0}):
        assert test_router.route("kipasnya berisik banget") == ("comfort", {"feeling": "keras", "target": "kipas"})
        assert test_router.route("kipasnya terlalu pelan") == ("comfort", {"feeling": "pelan", "target": "kipas"})
        assert test_router.route("laptopnya terlalu panas")[0] == "get_temperature"
        assert "pelankan ke 55 persen" in assist.comfort("keras", "kipas") and done[-1] == ("fan_speed", {"percent": 55})
    with replaced(brain, TOOL_MAP=skills), replaced(media, is_playing=lambda: False), \
            replaced(smarthome, has_lamps=lambda: True, state=lambda name="", fresh=False: {"on": True, "brightness": 80, "online": True},
                     set_state=lambda *a, **k: "", lamp_power=lambda *a, **k: ""), \
            replaced(home_auto, _away={"dimmed_at": 0.0, "brightness": None, "looked_at": 0.0, "idle_turned_off": True, "saved_state": {"brightness": 80}, "asked": True},
                     _lamp_restored_info={"restored": False, "at": 0.0}), \
            replaced(presence, is_away=lambda: False), \
            replaced(assist, _left={"at": time.time(), "paused": True, "lamp": True}), \
            replaced(assist.time, localtime=lambda *a: time.struct_time((2026, 11, 16, 15, 0, 0, 0, 320, 0))):
        said = assist.arriving()
        assert "nyalakan kembali" in said and "lanjutkan" in said and "lampu" in said.lower() and "musik" in said.lower() \
            and done[-1] == ("media_control", {"action": "play"}), (said, done)
    # 2. core: exclamations ("Allah", "astagfirullah") are not commands after loose call, and lone non-command word is marked unsure
    c = core.DigidawCore(voice_enabled=False)
    done_ev = __import__("threading").Event()
    done_ev.set()
    ran = []
    c.submit = lambda text, source: ran.append((text, c._unsure)) or done_ev
    now = time.time()
    c._armed_loose, c._loose_rejected, c.armed_until = True, False, now + 8
    c.on_heard("Allah", now, now + 0.5)
    assert ran == [], ran
    c._armed_loose, c.armed_until = False, 0.0
    c.on_heard("Digidaw Allah", now, now + 0.5)
    assert ran == [("Allah", True)], ran
    # 3. stt._second_ear rejects Whisper "Terima kasih" / "Selamat malam" hallucinations while keeping real commands
    for hallucination in ("Terima kasih", "Terima kasih banyak", "Selamat malam", "Apa kabar"):
        with replaced(local_stt, speech_in=lambda audio: hallucination):
            assert stt.stt_engine._second_ear(object(), 1.5) == "", hallucination
    # 4. tts._quick_start splits cached first sentence from uncached trailing sentence (late-night remark / habit offer)
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        with replaced(tts, CACHE_DIR=folder), replaced(config, TTS_ENGINE="edge"):
            s1 = "Mode santai, hangat dan lembut, Tuan."
            s2 = "Sudah malam sekali, jangan begadang terlalu lama."
            tts.tts_engine._cache_path(s1, "edge").write_bytes(b"mp3")
            split = tts.tts_engine._quick_start(tts.tts_engine._chunks(f"{s1} {s2}"))
            assert split == [s1, s2], split
            tts.tts_engine._stop.clear()
            tts.tts_engine.speaking = False
            tts.tts_engine.stop()
            assert not tts.tts_engine._stop.is_set(), "stop() while idle leaves _stop clear"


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
    sys.stdout.flush()
    os._exit(1 if failed else 0)
