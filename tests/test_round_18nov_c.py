"""18 Nov, night: "saya ingin tidur", then not after all.
- 22.20: "Digidaw, saya bangun" 46 minutes after "Saya ingin tidur" only made Digidaw listen again ("Iya, aku sudah aktif kok" the second
  time); the lamp and the screen stayed off, and the user had to ask for both.
- 13 Nov: "Matikan musik 1 jam lagi", then "Saya ingin tidur": the music didn't stop for the night, the 1-hour timer did it at 02.55, out loud.
- test_new_features ran go_to_sleep for real (the lamp, the screen 5 s later, the player).
Nothing real here: no lamp, screen, player or alarm is touched."""
import contextlib
import datetime
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(__file__))

import alarms
import brain
import core
import media
import pc_control
import presence
import sleep_assistant as sa
import smarthome
import system_control
import undo
from test_round_11nov import replaced


class _World:
    """The lamp, the screen, the player and the timers of a made-up room."""

    def __init__(self, playing=True, lamp_on=True, timer_due=None):
        self.playing, self.lamp_on, self.screen_on = playing, lamp_on, True
        self.timers = [{"id": "mine", "due": timer_due, "action": system_control._stop_music_for_sleep}] if timer_due else []
        self.log = []

    def media_control(self, action="pause", **kw):
        self.log.append(("media", action))
        if action == "pause":
            was, self.playing = self.playing, False
            return "Media di-pause, Tuan." if was else "Tidak ada media yang sedang diputar, Tuan."
        return "ok"

    def lamp_power(self, on=True, name=""):
        self.log.append(("lamp", on))
        self.lamp_on = on
        return "Lampu kamar dimatikan, Tuan." if not on else "Lampu kamar menyala, Tuan."

    def set_state(self, name="", on=None, **kw):
        self.log.append(("lamp_state", on))
        self.lamp_on = bool(on)
        return ""

    def set_screen(self, on):
        self.log.append(("screen", on))
        self.screen_on = on
        return True

    def schedule_action(self, seconds, label, action, says_itself=False):
        item = {"id": f"t{len(self.timers)}", "due": time.time() + seconds, "action": action, "says_itself": says_itself}
        self.timers.append(item)
        self.log.append(("timer", round(seconds / 60)))
        return item

    def pending_action(self, action):
        return next((i for i in self.timers if i["action"] is action), None)

    def drop_item(self, item_id):
        gone = [i for i in self.timers if i["id"] == item_id]
        self.timers = [i for i in self.timers if i["id"] != item_id]
        return bool(gone)


@contextlib.contextmanager
def _room(world):
    """go_to_sleep and woke in the made-up room (nothing real: no lamp, screen, player, timer or alarm file)."""
    with replaced(sa, _live=lambda: True, _music_playing=lambda fresh=False: world.playing, _find_tomorrow_events=lambda: (None, [])), \
            replaced(alarms, next_ring=lambda **kw: None, schedule_action=world.schedule_action, pending_action=world.pending_action,
                     drop_item=world.drop_item), \
            replaced(smarthome, has_lamps=lambda: True, state=lambda *a, **k: {"on": world.lamp_on}, lamp_power=world.lamp_power,
                     set_state=world.set_state), \
            replaced(pc_control, screen_is_on=lambda: world.screen_on, set_screen=world.set_screen), \
            replaced(media, media_control=world.media_control), \
            replaced(undo, did=lambda tool, way: world.log.append(("undo", way[1]))):
        yield


def _sleep(world, settle=None):
    """go_to_sleep in the made-up room; the steps after the goodnight are only noted."""
    settled = []
    with _room(world), replaced(sa, _settle=settle or (lambda at: settled.append(at))):
        reply = sa.go_to_sleep()
        time.sleep(0.05)
    return reply, settled


def test_music_playing_at_bedtime_goes_on_for_an_hour():
    """The user's words (18 Nov): "musik tersebut tidak mati dan akan mati 1 jam setelahnya"; and what they did on 13 and 19 Nov."""
    world = _World(playing=True)
    reply, settled = _sleep(world)
    assert world.playing and ("media", "pause") not in world.log, "the music goes on"
    assert ("timer", 60) in world.log, world.log
    assert "Musiknya tetap menemani sampai pukul" in reply and "lalu berhenti sendiri" in reply, reply
    assert "musik sudah dihentikan" not in reply and "lampu kamar sudah dimatikan" in reply, reply
    assert settled and sa.asleep() and sa._asleep["music_until"] > time.time() + 59 * 60
    assert ("undo", "lampu dan layarnya") in world.log
    sa._asleep.clear()


def test_the_users_own_music_timer_is_kept():
    """19 Nov 21.48: "matikan musik 1 jam lagi", then "saya ingin tidur": the music was paused and the timer dropped, and the user had to
    "wake up" to put it back on."""
    due = time.time() + 55 * 60
    world = _World(playing=True, timer_due=due)
    reply, _ = _sleep(world)
    assert world.playing and not [e for e in world.log if e[0] == "timer"], world.log
    assert world.timers and world.timers[0]["id"] == "mine"
    assert datetime.datetime.fromtimestamp(due).strftime("%H.%M") in reply, reply
    assert sa._asleep["own_timer"] == ""
    with _room(world):
        sa.woke(now=datetime.datetime(2026, 11, 19, 21, 50))
    assert world.timers and world.timers[0]["id"] == "mine", "the user's own timer stays when they don't sleep after all"


def test_not_sleeping_after_all_takes_back_digidaws_hour():
    world = _World(playing=True)
    _sleep(world)
    assert len(world.timers) == 1
    with _room(world):
        said = sa.woke(now=datetime.datetime(2026, 11, 19, 21, 50))
    assert world.timers == [], "the hour was for the night"
    assert "jeda" not in said and "lanjutkan musik" not in said, said


def test_no_music_no_word_about_it():
    world = _World(playing=False, lamp_on=False)
    reply, _ = _sleep(world)
    assert "usik" not in reply and "lampu" not in reply and not world.timers, "nothing claimed that wasn't done"
    sa._asleep.clear()


def test_the_timer_ends_quietly_for_someone_asleep():
    """01.19 on 19 Nov: "Waktunya sudah habis, Tuan. Musik aku hentikan dulu." out loud, to someone asleep."""
    faded, said = [], []
    with replaced(media, fade_out_and_pause=lambda seconds=20.0: faded.append(seconds) or "Media di-pause, Tuan."), \
            replaced(alarms, ANNOUNCE=lambda text, level="reminder": said.append(text)):
        with replaced(presence, hands_off_for=lambda: float("inf")), replaced(core, get_active=lambda: None):
            alarms._fire({"id": "w", "kind": "action", "label": "Sleep timer: musik dihentikan", "action": system_control._stop_music_for_sleep,
                          "says_itself": True})
        assert said and "waktunya habis" in said[0], "no telling where the user is (input not watched): said, as before"
        said.clear()
        faded.clear()
        sa._asleep["at"] = time.time() - 3600
        try:
            alarms._fire({"id": "x", "kind": "action", "label": "Sleep timer: musik dihentikan", "action": system_control._stop_music_for_sleep,
                          "says_itself": True})
        finally:
            sa._asleep.clear()
        assert said == [] and faded == [sa.MUSIC_FADE_SECONDS], (said, faded)
        with replaced(presence, hands_off_for=lambda: 20.0), replaced(core, get_active=lambda: None):
            alarms._fire({"id": "y", "kind": "action", "label": "Sleep timer: musik dihentikan", "action": system_control._stop_music_for_sleep,
                          "says_itself": True})
        assert said and "waktunya habis" in said[0], "at the laptop, it is said"
        said.clear()
        alarms._fire({"id": "z", "kind": "action", "label": "Waktunya mematikan komputer", "action": lambda: ""})
        assert said == ["Waktunya mematikan komputer"], "other actions still say their label"


def test_the_fade_puts_the_volume_back():
    calls = []
    volume = {"v": 0.8}

    def yt_js(expression, await_promise=False):
        calls.append(expression)
        if "v.volume = " in expression or "const to = " in expression:
            to = expression.split("const to = ")[1].split(";")[0]
            if to != "null":
                volume["v"] = float(to)
            return volume["v"]
        return None

    with replaced(media, _yt_status=lambda: {"ready": True, "paused": False, "ad": False}, _yt_js=yt_js, _keys_allowed=lambda: True,
                  media_control=lambda action: calls.append(("media", action)) or "Media di-pause, Tuan."), \
            replaced(time, sleep=lambda s: None):
        assert media.fade_out_and_pause(6.0) == "Media di-pause, Tuan."     # (the player is a fake here; in a test run the real one is never asked)
    levels = [float(c.split("const to = ")[1].split(";")[0]) for c in calls if isinstance(c, str) and "const to = " in c
              and "null" not in c.split("const to = ")[1].split(";")[0]]
    assert levels[-2] == 0.0 and levels[-1] == 0.8, levels
    assert ("media", "pause") in calls and calls.index(("media", "pause")) < len(calls) - 1, "paused, then the volume back"


def test_music_that_plays_again_while_asleep_is_paused_again():
    world = _World(playing=False)
    _sleep(world)
    at = sa._asleep["at"]
    turns = {"n": 0}

    def playing(fresh=False):
        turns["n"] += 1
        if turns["n"] >= 4:
            sa._asleep.clear()             # (woke up: the watch ends)
        return turns["n"] in (1, 2)

    with replaced(sa, _music_playing=playing, MUSIC_WATCH_EVERY=0.01), replaced(media, media_control=world.media_control), \
            replaced(presence, hands_off_for=lambda: 10_000.0):
        sa._keep_music_off(at)
    assert world.log.count(("media", "pause")) == 1, world.log

    world = _World(playing=False)
    _sleep(world)
    turns["n"] = 0
    with replaced(sa, _music_playing=lambda fresh=False: turns.__setitem__("n", turns["n"] + 1) or True, MUSIC_WATCH_EVERY=0.01), \
            replaced(media, media_control=world.media_control), replaced(presence, hands_off_for=lambda: 10_000.0):
        sa._asleep["music_until"] = time.time() + 0.2      # the music the user fell asleep to: not touched before its timer
        threading.Timer(0.1, sa._asleep.clear).start()
        sa._keep_music_off(sa._asleep["at"])
    assert ("media", "pause") not in world.log and turns["n"] == 0, world.log

    world = _World(playing=False)
    _sleep(world)
    sa.commanded()                         # "putar lagu tidur" from the phone: that music is wanted
    with replaced(sa, _music_playing=lambda fresh=False: True, MUSIC_WATCH_EVERY=0.01), replaced(media, media_control=world.media_control), \
            replaced(presence, hands_off_for=lambda: 10_000.0):
        sa._keep_music_off(sa._asleep["at"])
    assert ("media", "pause") not in world.log
    sa._asleep.clear()


def _woke(world, minutes, hour):
    with _room(world):
        sa._asleep["at"] = time.time() - minutes * 60
        return sa.woke(now=datetime.datetime(2026, 11, 18, hour, 20))


def test_up_again_soon_the_lamp_and_the_screen_come_back():
    world = _World(playing=True)
    _sleep(world)
    said = _woke(world, 46, 22)
    assert ("screen", True) in world.log and ("lamp_state", True) in world.log, world.log
    assert "Lampu dan layar sudah" in said and "nyalakan lagi" in said and "pagi" not in said.lower(), said
    assert not sa.asleep()
    assert sa.woke() == "", "once"


def test_a_real_night_gets_the_morning_report():
    world = _World()
    _sleep(world)
    assert _woke(world, 8 * 60, 7) == "", "wake_up says the morning report"
    assert ("screen", True) in world.log and not sa.asleep()
    world = _World()
    _sleep(world)
    said = _woke(world, 3 * 60, 1)
    assert said and "Lampu dan layar" in said, "up at 01.20 after 3 hours: back as it was, no report in the night"


def test_saying_im_up_while_digidaw_sleeps():
    c = core.DigidawCore(voice_enabled=False)
    ran = []
    done = threading.Event()
    done.set()
    c.submit = lambda text, source="text": ran.append(text) or done
    c.paused_until = time.time() + 3600
    sa._asleep.update(at=time.time() - 46 * 60, lamp=True, screen=True, music=False, commanded=False)
    try:
        for said in ("Digidaw, saya bangun", "Digidaw bangun", "Digidaw, tidak jadi tidur"):
            ran.clear()
            c.paused_until = time.time() + 3600
            with replaced(c, _voice=lambda started, ended: (0.9, None)):
                now = time.time()
                c.on_heard(said, now, now + 1.2)
            assert ran == ["saya bangun"] and not c.is_paused(), (said, ran)
    finally:
        sa._asleep.clear()
        c.paused_until = 0.0
    assert core._woke_from_sleep("bangun") is False, "not asleep: \"bangun\" is only \"aktif\""
    sa._asleep["at"] = time.time()
    try:
        assert core._woke_from_sleep("bangun") and core._woke_from_sleep("aku belum bisa tidur") and not core._woke_from_sleep("buka youtube")
    finally:
        sa._asleep.clear()
    assert brain._route("saya bangun") == ("wake_up", {})


def test_bedside_commands_while_digidaw_rests():
    """The music plays on after "saya ingin tidur" now: "Digidaw, matikan musik" from bed has to get through to a resting Digidaw."""
    import test_router
    test_router.setup_module()
    c = core.DigidawCore(voice_enabled=False)
    ran = []
    done = threading.Event()
    done.set()
    c.submit = lambda text, source="text": ran.append(text) or done
    sa._asleep.update(at=time.time() - 600, lamp=True, screen=True, music_until=time.time() + 3000, own_timer="", commanded=False)
    try:
        for said, expected in (("Digidaw, matikan musik", ["matikan musik"]), ("Digidaw, kecilkan volume", ["kecilkan volume"]),
                               ("Digidaw, pasang alarm jam 6 pagi", ["pasang alarm jam 6 pagi"]), ("Digidaw, nyalakan lampu", ["nyalakan lampu"]),
                               ("Digidaw, buka youtube", []), ("matikan musik", [])):
            ran.clear()
            c.paused_until = time.time() + 3600
            with replaced(c, _voice=lambda started, ended: (0.9, None)):
                now = time.time()
                c.on_heard(said, now, now + 1.2)
            assert ran == expected and c.is_paused(), (said, ran)
    finally:
        sa._asleep.clear()
        c.paused_until = 0.0
    ran.clear()
    c.paused_until = time.time() + 3600
    with replaced(c, _voice=lambda started, ended: (0.9, None)):
        c.on_heard("Digidaw, matikan musik", time.time(), time.time() + 1)
    # Ordinary "mode senyap" (not asleep) stays strictly silent until "Digidaw, aktif"
    assert ran == [] and c.is_paused(), ran
    c.paused_until = 0.0
    assert not sa.bedside("matikan musik"), "not asleep"


def test_music_asked_for_from_bed_stops_by_itself_too():
    import test_router
    test_router.setup_module()
    world = _World(playing=False)
    _sleep(world)
    with _room(world):
        sa.bedside_music("putar lagu tidur")
        assert ("timer", 60) in world.log and sa._asleep["music_until"] > time.time() + 59 * 60, world.log
        world.log.clear()
        sa.bedside_music("kecilkan volume")
        assert not [e for e in world.log if e[0] == "timer"], "no music started"
    sa._asleep.clear()


def test_no_real_device_in_test_mode():
    called = []
    with replaced(sa, _music_playing=lambda fresh=False: called.append("music") or True, _find_tomorrow_events=lambda: (None, [])), \
            replaced(alarms, next_ring=lambda **kw: None, schedule_action=lambda *a, **k: called.append("timer")), \
            replaced(smarthome, lamp_power=lambda **kw: called.append("lamp")):
        assert not sa._live()
        sa.go_to_sleep()
    assert called == [] and not [t for t in threading.enumerate() if t.name == "sleep-settle"]
    sa._asleep.clear()


def test_two_alarms_in_one_sentence():
    """23.24: "Setel alarm jam 6 pagi dan 7 pagi" set only 06.00."""
    got = []

    def add(kind, label, due, **kw):
        got.append(due.strftime("%H:%M"))
        return {"due": due.timestamp(), "kind": kind}

    with replaced(alarms, add=add, _awake_note=lambda item: ""):
        for said, expected in (("Setel alarm jam 6 pagi dan 7 pagi", ["06:00", "07:00"]), ("alarm jam 6 dan 7 pagi", ["06:00", "07:00"]),
                               ("alarm jam 5, 6 dan jam 7", ["05:00", "06:00", "07:00"]), ("pasang alarm jam 06.30", ["06:30"]),
                               ("alarm jam setengah 6 dan jam 6", ["05:30", "06:00"])):
            got.clear()
            reply = alarms.handle(said)
            assert got == expected, (said, got)
        assert "06.00 dan 07.00" in alarms.handle("alarm jam 6 dan 7 pagi")
    assert alarms._many_clocks("alarm jam 6 dan matikan lampu") == [], "one alarm and another command"


def test_full_screen_is_the_video_in_the_users_own_youtube_tab():
    """23.30: "full screen" and "YouTube full screen" only maximized the Firefox window (the video in it stayed small)."""
    import test_router
    test_router.setup_module()
    assert brain._route("full screen") == ("media_control", {"action": "fullscreen"})
    assert brain._route("YouTube full screen") == ("media_control", {"action": "fullscreen"})
    for said in ("apa saja penggunaan ram terbesar", "apa penggunaan ram terbesar", "pengguna RAM terbesar"):
        assert brain._route(said) == ("heavy_apps", {}), "23.51: the total RAM, and the user asked again"
    assert brain._route("cek penggunaan ram") == ("get_ram", {})
    window = {"hwnd": "0x1", "class": "firefox", "title": "(26) GTA VI SIAP TAMAT 100%... - YouTube — Mozilla Firefox"}
    maximized = []
    with replaced(media, _yt_js=lambda *a, **k: None, youtube_window=lambda: window):
        assert "Layar penuh YouTube" in media.media_control("fullscreen")
    with replaced(media, _yt_js=lambda *a, **k: None, youtube_window=lambda: None), \
            replaced(brain, TOOL_MAP={**brain.TOOL_MAP, "window_action": lambda **kw: maximized.append(kw) or "dimaksimalkan"}):
        media.media_control("fullscreen")
    assert maximized == [{"action": "maximize"}], "no video: the window in front, as before"
    assert not media._keys_allowed(), "no key reaches the user's browser in the tests"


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
