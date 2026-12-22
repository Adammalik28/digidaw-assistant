"""20 Nov: what the log of 19-20 Nov showed, and what testing every skill found.
- 13.11: "Tuan, sekitar jam 14.00 kemungkinan hujan ... Jemuran di luar sebaiknya diangkat dulu." said to the empty room, 14 minutes after
  "saya ingin pergi" (whose goodbye had already said "bawa payung").
- No goodbye ever said "musik saya jeda": leaving() asked the players' snapshot, which doesn't see Digidaw's own player.
- "suhu laptop berapa": "CPU 92 derajat ... panas sekali" at 5 percent CPU; 44 degrees a second later.
- "cuaca sekarang" (wttr.in) named the place by the shortened city setting and said 31°C; "nanti hujan?" (Open-Meteo) said another name and 30.
Nothing real here: no player, lamp, screen, phone or forecast service is touched."""
import contextlib
import datetime
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

import assist
import brain
import config
import events
import media
import presence
import sleep_assistant as sa
import system_control
import weather
from test_round_11nov import replaced


def _forecast(rain_in_hours: int = 1, hour: int = 13, code: int = 51) -> dict:
    """An Open-Meteo answer: `code` now (51: drizzle), rain `rain_in_hours` from `hour`."""
    start = datetime.datetime(2026, 11, 20, 0, 0)
    times = [(start + datetime.timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(48)]
    pct = [80 if h == hour + rain_in_hours else 5 for h in range(48)]
    mm = [1.5 if h == hour + rain_in_hours else 0.0 for h in range(48)]
    return {"utc_offset_seconds": 7 * 3600, "current": {"time": f"2026-11-20T{hour:02d}:00", "temperature_2m": 30.4, "precipitation": 0.0,
                                                        "weather_code": code, "relative_humidity_2m": 71, "wind_speed_10m": 6.2},
            "hourly": {"time": times, "precipitation_probability": pct, "precipitation": mm, "weather_code": [61 if p > 50 else 2 for p in pct],
                       "temperature_2m": [29.0] * 48},
            "daily": {"time": ["2026-11-20", "2026-11-21"], "weather_code": [61, 61], "temperature_2m_max": [31, 31],
                      "temperature_2m_min": [24, 24], "precipitation_probability_max": [80, 80]}}


@contextlib.contextmanager
def _weather_here(data):
    where = {"name": "Sukamaju", "lat": -5.4, "lon": 105.4}
    with replaced(config, DEFAULT_CITY=where["name"]), \
            replaced(weather, place=lambda city="": where, forecast=lambda w: data, _last_warning=0.0,
                  _local_now=lambda d: datetime.datetime(2026, 11, 20, 13, 11)):
        yield


def test_rain_while_out_goes_to_the_phone_only():
    said, sent = [], []
    with _weather_here(_forecast()), replaced(weather, ANNOUNCE=lambda text, level="info": said.append(text),
                                               rain_soon=lambda data, now: ("sekitar jam 14.00", 65)), \
            replaced(presence, away_for=lambda: 14 * 60), replaced(events, emit=lambda kind, **info: sent.append((kind, info))):
        with replaced(assist, gone_out=lambda: True):
            text = weather.check_rain()
        assert text and said == [], "13.11 on 20 Nov: said to the empty room"
        assert sent and sent[0][0] == "alert" and sent[0][1]["push"] and "hujan" in sent[0][1]["text"], sent
        assert "berteduh" in text and "Jemuran" not in text, text
        weather._last_warning = 0.0
        sent.clear()
        sa._asleep["at"] = time.time() - 600
        try:
            with replaced(assist, gone_out=lambda: False):
                weather.check_rain()
        finally:
            sa._asleep.clear()
        assert said == [] and sent, "asleep after 'saya ingin tidur': the phone, not the room"
        weather._last_warning = 0.0
        with replaced(assist, gone_out=lambda: False):
            weather.check_rain()
        assert said and "hujan" in said[0], "at home and awake: said as before"


def test_the_goodbye_rain_note_is_the_spells_warning():
    data = _forecast(rain_in_hours=1, hour=12, code=2)
    with replaced(weather, _cache={"key": (0, 0), "at": time.time() - 60, "data": data}, _last_warning=0.0,
                  _local_now=lambda d: datetime.datetime(2026, 11, 20, 12, 57)):
        note = assist._rain_note()
        assert note.startswith("Bawa payung"), note
        assert time.time() - weather._last_warning < 5, "check_rain doesn't say it again 14 minutes later"


def test_gone_out_is_this_absence_only():
    now = time.time()
    with replaced(assist, _left={"at": now - 600, "paused": False, "lamp": False, "screen": False}):
        with replaced(presence, _away_since=now - 600):
            assert assist.gone_out()
        with replaced(presence, _away_since=0.0):
            assert not assist.gone_out(), "back home"
        with replaced(presence, _away_since=now - 60):
            assert not assist.gone_out(), "an absence of its own later (no keyboard for a while), not the one 'aku pergi' began"
    with replaced(assist, _left={"at": 0.0, "paused": False, "lamp": False, "screen": False}), replaced(presence, _away_since=now - 60):
        assert not assist.gone_out()


def test_leaving_pauses_digidaws_own_player_too():
    """No goodbye ever said "musik saya jeda" (18-20 Nov): media.is_playing() reads a snapshot without Digidaw's own player."""
    import test_going_out as going
    screen, done = going._Screen(), []
    with going._leave(screen, done, playing=True), replaced(media, is_playing=lambda: False):
        said = assist.leaving()
    assert ("media_control", {"action": "pause"}) in done and "musik" in said and "jeda" in said, (done, said)
    screen, done = going._Screen(), []
    with going._leave(screen, done, playing=False):
        said = assist.leaving()
    assert "musik" not in said, "nothing claimed that wasn't done"


def test_a_second_of_boost_is_not_the_cpu_heat():
    readings = iter([92.0, 45.0, 92.0, 88.0, 47.0])
    with replaced(system_control, temperatures=lambda sensors=None, gpu=True: {"cpu": next(readings)}, _nvidia_asleep=lambda: True), \
            replaced(system_control.time, sleep=lambda s: None), \
            replaced(system_control.psutil, cpu_percent=lambda interval=None: 5.0):
        said = system_control.get_temperature("cpu")
        assert "45" in said and "92" not in said, said
        said = system_control.get_cpu()
        assert "47 derajat" in said and "92" not in said, said
    calm = iter([52.0])
    with replaced(system_control, temperatures=lambda sensors=None, gpu=True: {"cpu": next(calm)}), \
            replaced(system_control.psutil, cpu_percent=lambda interval=None: 5.0):
        assert "52 derajat" in system_control.get_cpu(), "a calm reading is read once (no extra wait)"


def test_one_place_and_one_source_for_the_weather():
    with _weather_here(_forecast()):
        said = system_control.get_weather()
        assert said.startswith("Cuaca Sukamaju sekarang gerimis") and "30°C" in said and "71%" in said and "6 km per jam" in said, said
        import ai_skills
        hud = ai_skills.weather_data()
        assert hud["place"] == "Sukamaju" and hud["temp"] == "30°C" and hud["condition"].startswith("gerimis"), hud
    with replaced(weather, place=lambda city="": None):
        assert weather.now_here() is None, "unknown place or no internet: wttr.in is asked as before"


def test_small_talk_kinds_in_indonesian():
    import everyday
    assert "ama-sama" in everyday.small_talk("terima_kasih"), "20 Nov: a thank-you got 'Halo, ada yang lagi mau dikerjakan?'"
    assert "ama-sama" in everyday.small_talk("", said="makasih ya")
    assert "ama-sama" in everyday.small_talk("thanks")
    said = everyday.small_talk("maaf")
    assert any(w in said for w in ("apa-apa", "masalah", "Aman")), said


def test_comfort_knows_the_words_people_use():
    done = []
    with replaced(assist, _lamp_state=lambda: None, _screen=lambda change: done.append(("layar", change)) or "Layar diredupkan",
                  _fan=lambda change: done.append(("kipas", change)) or "Kipas dikencangkan", _sound=lambda change: done.append(("suara", change)) or "Suara dikecilkan"):
        for feeling, target, expected in (("silau", "layar", ("layar", -25)), ("panas", "", ("kipas", 25)), ("gerah", "", ("kipas", 25)),
                                          ("berisik", "", ("suara", -15)), ("kurang kedengeran", "", ("suara", 15))):
            done.clear()
            said = assist.comfort(feeling, target)
            assert done == [expected] and "kurang jelas" not in said, (feeling, done, said)


def test_watching_the_battery_for_a_number():
    import psutil
    import watchers

    class Battery:
        percent, power_plugged, secsleft = 64, False, 3600
    saved = list(watchers._watches)
    try:
        with replaced(psutil, sensors_battery=lambda: Battery), replaced(watchers, _save=lambda: None):
            said = watchers.watch_for("baterai", value="20")
            assert "penuh" not in said and "20" in said, said
            assert watchers._watches[-1]["value"] == "<20"
            watchers.watch_for("baterai", value="80 persen")
            assert watchers._watches[-1]["value"] == ">80", "below it now: up to it (charging)"
            Battery.percent = 90
            watchers.watch_for("baterai", value="30")
            assert watchers._watches[-1]["value"] == "<30"
    finally:
        watchers._watches[:] = saved


def test_the_rain_line_of_the_briefing_is_not_in_the_past():
    data = _forecast(rain_in_hours=1, hour=13, code=2)          # (Open-Meteo's 14:00 is the rain of 13:00-14:00)
    with _weather_here(data), replaced(weather, _local_now=lambda d: datetime.datetime(2026, 11, 20, 13, 42)):
        line = weather.briefing_line()
        assert "13.00" not in line and "sebentar lagi" in line, line
    data = _forecast(rain_in_hours=0, hour=13, code=61)
    with _weather_here(data):
        assert weather.briefing_line().startswith("Sekarang sedang hujan")


def test_tomorrows_agenda_at_bedtime_with_its_time():
    import agenda
    import alarms
    set_ = []
    tomorrow = datetime.date.today() + datetime.timedelta(days=agenda.tomorrow_offset())
    for clock, alarm in (("08:30", "07:30"), ("19:00", None), ("", None)):
        set_.clear()
        event = {"title": "rapat", **({"time": clock} if clock else {})}
        with replaced(agenda, upcoming=lambda days=1: [(tomorrow, event)]), replaced(sa.jadwal_kuliah, on_date=lambda d, classes_only=True: []), \
                replaced(alarms, next_ring=lambda **kw: None, set_alarm=lambda hhmm, label="": set_.append(hhmm) or "ok"):
            said = sa.go_to_sleep()
        sa._asleep.clear()
        assert set_ == ([alarm] if alarm else []), (clock, set_)
        assert "agenda (rapat)" not in said and "rapat" in said, said
        if clock == "19:00":
            assert "Bangun" not in said and "19.00" in said, said


def test_short_questions_about_the_other_number():
    """follow_exam (20 Nov): after "baterai berapa", "kalau ram" became "berapa ram baterai" and "suhunya berapa" "berapa suhu baterai":
    both "kurang jelas"."""
    import test_router
    test_router.setup_module()
    for said, tool in (("suhunya berapa", "get_temperature"), ("baterainya berapa", "get_battery"), ("volumenya berapa", "get_volume"),
                       ("ramnya berapa", "get_ram")):
        assert brain._route(said) == (tool, {}), said
    assert brain._route("apanya berapa") is None and brain._route("harganya berapa") is None
    with replaced(brain, _dialog=[{"user": "baterai berapa", "reply": "Baterai 80 persen.", "at": time.time()}],
                  _last_fast={"tool": "get_battery", "kwargs": {}, "at": time.time()}), \
            replaced(brain.local_router, expand=lambda *a, **k: "berapa ram baterai"), replaced(brain.local_llm, available=lambda: True), \
            replaced(config, BRAIN_MODE="hybrid"):
        assert brain._expand_follow_up("kalau ram") == "ram berapa"
        assert brain._route("ram berapa") == ("get_ram", {})
        assert brain._expand_follow_up("kalau besok") == "berapa ram baterai", "not a number of this PC: the local brain as before"


def test_new_phrasings_route_without_the_ai():
    import test_router
    test_router.setup_module()
    for said, expected in (("matikan musik sekarang", ("media_control", {"action": "pause"})), ("matikan youtube", ("media_control", {"action": "pause"})),
                           ("rangkumkan halaman yang lagi kebuka", ("summarize_current_page", {})), ("lagu ini judulnya apa", ("now_playing", {})),
                           ("foto layarnya", ("take_screenshot", {})), ("lampunya redupin", ("lamp_brightness", {"percent": 30, "name": "lampu"})),
                           ("keluarkan suara lewat hdmi", ("audio_output", {"name": "hdmi"})), ("pelankan", ("volume_down", {"amount": 10})),
                           ("kecilkan dikit", ("volume_down", {"amount": 10}))):
        assert brain._route(said) == expected, (said, brain._route(said))
    assert brain._route("kecilkan") is None, "alone it may be a window (minimize)"


def test_a_new_music_timer_replaces_the_one_before():
    import alarms
    items = [{"id": "bedtime", "action": system_control._stop_music_for_sleep, "due": time.time() + 600}]

    def schedule(seconds, label, action, says_itself=False):
        items.append({"id": "new", "action": action, "due": time.time() + seconds})
        return items[-1]
    with replaced(alarms, pending_action=lambda action: next((i for i in items if i["action"] is action), None),
                  drop_item=lambda item_id: bool([items.remove(i) for i in list(items) if i["id"] == item_id]), schedule_action=schedule):
        said = system_control.sleep_timer(30)
    assert [i["id"] for i in items] == ["new"] and "30 menit" in said, items


def test_every_listed_command_has_a_way_in():
    """Running every phrase of the HUD's commands list (20 Nov): these went to Gemini or "kurang jelas", or did something else."""
    import test_router
    test_router.setup_module()
    for said, expected in (("next lagu", ("media_control", {"action": "next"})), ("previous lagu", ("media_control", {"action": "previous"})),
                           ("play lagi", ("media_control", {"action": "play"})), ("status baterai", ("get_battery", {})),
                           ("kondisi baterai", ("get_battery", {})), ("atur profil daya seimbang", ("power_mode", {"mode": "seimbang"})),
                           ("cek beban sistem", ("get_system_status", {})), ("sisa harddisk", ("disk_space", {})),
                           ("cek tempat sampah", ("recycle_bin_status", {})), ("lock screen", ("lock_workstation", {})),
                           ("apakah ada update", ("check_updates", {})), ("status wifi", ("get_network_info", {})),
                           ("waktu new york", ("world_time", {"place": "new york"})), ("jam london", ("world_time", {"place": "london"})),
                           ("tidak usah", ("never_mind", {})), ("jangan", ("never_mind", {}))):
        assert brain._route(said) == expected, (said, brain._route(said))
    assert brain._route("jam 6") is None and brain._route("nyalakan lagi") is None, "an alarm time and a follow-up stay as they were"
    for said, minutes in (("tambah 5 menit ke timer", 5), ("timernya tambah 5 menit", 5), ("perpanjang timer 10 menit", 10)):
        assert brain._alarm_route(brain._normalize(said)) == ("extend_timer", {"minutes": minutes}), said
    assert brain._alarm_route(brain._normalize("cek timer")) == ("list_timers", {})


def test_the_old_sleep_routine_becomes_the_smart_sleep():
    """'mode tidur' ran the built-in routine whose last step put the laptop to sleep, and the morning alarm with it."""
    import copy
    import protocols
    old = {"tidur": {"aliases": ["sleep", "malam", "good night", "mode tidur", "selamat tidur"], "description": "Hentikan musik ... lalu sleep",
                     "steps": [{"tool": "media_control", "args": {"action": "pause"}}, {"tool": "set_brightness", "args": {"level": 10}},
                               {"tool": "set_volume", "args": {"level": 10}}, {"tool": "lamp_power", "args": {"on": False}},
                               {"tool": "sleep_pc", "args": {}}], "lamp_added": True}}
    mine = copy.deepcopy(old)
    assert protocols._to_smart_sleep(mine)
    assert mine["tidur"]["steps"] == [{"tool": "go_to_sleep", "args": {}}] and "malam" not in mine["tidur"]["aliases"]
    assert not protocols._to_smart_sleep(mine), "once"
    changed = copy.deepcopy(old)
    changed["tidur"]["steps"].append({"tool": "set_volume", "args": {"level": 5}})
    assert not protocols._to_smart_sleep(changed), "the user's own steps stay"
    assert protocols.DEFAULT_PROTOCOLS["tidur"]["steps"] == [{"tool": "go_to_sleep", "args": {}}]


def test_closing_a_window_that_stays_does_not_crash():
    """'tutup itu' on a window still there after 2.5 s: "'Process' object has no attribute 'info'"."""
    import psutil
    gone = []

    class Proc:                              # a plain psutil.Process: no .info
        pid = 4242

        def ppid(self):
            return 1

        def name(self):
            return "mousepad"

        def terminate(self):
            gone.append("term")

        def kill(self):
            gone.append("kill")
    with replaced(psutil, wait_procs=lambda procs, timeout=None: (list(procs), [])):
        alive, denied = system_control._quit_processes([Proc()])
    assert alive == [] and denied == [] and gone == ["term"], (alive, denied, gone)


def test_bedtime_names_the_alarm_not_a_timer():
    import alarms
    now = time.time()
    items = [{"id": "t", "kind": "timer", "due": now + 300, "label": ""}, {"id": "a", "kind": "alarm", "due": now + 8 * 3600, "label": ""}]
    with replaced(alarms, _items=items):
        assert alarms.next_ring(24)["id"] == "t"
        assert alarms.next_ring(24, kinds=("alarm",))["id"] == "a"
        with replaced(sa, _find_tomorrow_events=lambda: (None, [])):
            said = sa.go_to_sleep()
        sa._asleep.clear()
    clock = datetime.datetime.fromtimestamp(now + 8 * 3600).strftime("%H.%M")
    assert clock in said, said


def test_said_with_the_name_the_voice_way():
    """Through on_heard, as said aloud: "mulai ulang Digidaw" was "a stray word before the call" and nothing happened; a bare "layarnya" switched
    the screen off (the local brain); "cukup itu saja" got a made-up scene ("Menatap layar dengan senyum kecil")."""
    import core
    import smarthome
    import test_router
    test_router.setup_module()
    c = core.DigidawCore(voice_enabled=False)
    got, said = [], []
    done = __import__("threading").Event()
    done.set()
    c.submit = lambda text, source="text": got.append(text) or done
    with replaced(c, _voice=lambda started, ended: (0.9, None)), replaced(core.tts, speak=lambda text, *a, **k: said.append(text)):
        for spoken, expected in (("Digidaw, mulai ulang digidaw", "restart digidaw"), ("Digidaw, muat ulang digidaw", "restart digidaw"),
                                 ("Digidaw, restart digidaw", "restart digidaw")):
            got.clear()
            now = time.time()
            c.on_heard(spoken, now - 1, now)
            assert got == [expected], (spoken, got)
        for closing in ("cukup itu saja", "sudah itu saja", "sudah dulu ya", "diam"):
            assert core.CLOSING_RE.fullmatch(closing), closing
    asked = []
    with replaced(c, _say_back=lambda text, source, reply, follow=True: asked.append(reply)), \
            replaced(core, _other_one_wanted=lambda: False):
        c._handle("layarnya", "voice")
        assert asked and "Layar" in asked[0] and "?" in asked[0], asked
        assert c._pending_screen
    for answer, joined in (("matikan", True), ("redup", True), ("lebih terang", True), ("50 persen", True), ("selamat malam", False),
                           ("wifi nyala gak", False)):
        assert bool(core.SCREEN_ANSWER_RE.fullmatch(answer)) == joined, answer
    assert brain._route("matikan layar") == ("screen_power", {"on": False}) and brain._route("layar redup") == ("brightness_step", {"change": -15})
    import protocols
    with replaced(smarthome, has_lamps=lambda: True), replaced(protocols, names=lambda: frozenset({"santai", "fokus", "tidur"})):
        assert brain._route("mode kerja") == ("lamp_scene", {"scene": "kerja"}), "no routine of that name: the lamp's mood"
        assert brain._route("mode santai") is None, "a routine of that name runs first (routines.handle)"
        assert brain._route("mode tidur") == ("go_to_sleep", {})
    assert brain._route("good night") == ("go_to_sleep", {}) and brain._route("selamat tidur") == ("go_to_sleep", {})
    assert brain._route("lampu putih hangat") == ("lamp_color", {"color": "putih hangat", "name": "lampu"})


def test_a_question_about_a_switch_does_not_flip_it():
    """"wifi nyala gak" became wifi_power(on=False): the internet off for a question."""
    import local_router
    import test_router
    test_router.setup_module()
    assert brain._route("wifi nyala gak") == ("get_network_info", {}) and brain._route("apakah wifi tersambung") == ("get_network_info", {})
    assert brain._route("matikan wifi") == ("wifi_power", {"on": False})
    assert not local_router.believable("wifi_power", "wifi nyala gak") and local_router.believable("wifi_power", "matikan wifi")
    assert not local_router.believable("screen_power", "layarnya") and local_router.believable("screen_power", "tolong layarnya dimatikan")
    assert brain._route("mode daya sekarang apa") == ("power_mode", {})


def test_deleting_a_routine_without_its_name_asks_which():
    import protocols
    import routines
    with replaced(protocols, load=lambda: {"santai": {}, "fokus": {}, "tidur": {}}):
        said = routines.handle("hapus rutinitas")
    assert "santai, fokus dan tidur" in said and "hapus rutinitas santai" in said, said


def test_no_early_chime_for_someone_elses_voice():
    """17.36-18.32 on 20 Nov: four chimes for voices nearby, each followed by "panggilan diragukan". With the voiceprint active, a phrase
    in someone else's voice waits for Google; the user's own (or one too short to tell) still chimes at once."""
    import concurrent.futures
    import local_stt
    import stt
    import voiceprint
    engine = stt.stt_engine
    seen = []

    def scored(value):
        f = concurrent.futures.Future()
        f.set_result((value, None))
        return f
    with replaced(engine, on_wake_hint=lambda text: seen.append(text) or True, on_wake_unconfirmed=lambda: None, _recognize=lambda audio: "",
                  online=True, _voices=__import__("collections").deque(maxlen=40)), \
            replaced(local_stt, available=lambda size=None: True, transcribe=lambda audio, size=None: "Digidaw."), \
            replaced(config, STT_PRIVACY_MODE=True), replaced(voiceprint, line=lambda: 0.34):
        now = time.time()
        engine._voices.append((now - 1.0, now, scored(0.12)))
        engine._recognize_smart(None, 0.9, 0.0, None, now - 1.0, now)
        assert seen == [], "someone else's voice: no early chime"
        engine._voices.append((now + 5, now + 6, scored(0.61)))
        engine._recognize_smart(None, 0.9, 0.0, None, now + 5, now + 6)
        assert seen == ["Digidaw."], "the user's voice chimes at once"
        seen.clear()
        engine._recognize_smart(None, 0.9, 0.0, None, now + 20, now + 21)
        assert seen == ["Digidaw."], "no score for it: as before"


def test_chat_replies_are_said_not_staged():
    assert brain._talk_trim("Menatap layar dengan senyum kecil  \n\nWah, Jumat siang, hari yang cocok untuk istirahat.") == \
        "Wah, Jumat siang, hari yang cocok untuk istirahat."
    assert brain._talk_trim("*tersenyum* Halo juga!") == "Halo juga!"
    assert brain._talk_trim("Satu. Dua. Tiga. Empat. Lima.") == "Satu. Dua. Tiga.", "three sentences at most (talk_exam: kepanjangan)"


def test_a_deed_needs_a_word_for_it():
    import local_router
    for tool, said, ok in (("play_youtube", "aku lagi sedih", False), ("play_youtube", "putar lagu sheila on 7", True),
                           ("media_control", "yang benar saja", False), ("test_alarm", "alarm jam 6", False),
                           ("click_on_screen", "oke itu", False), ("tidy_windows", "rapikan jendela", True),
                           ("wifi_power", "wifinya dimatiin aja", True), ("wifi_power", "wifi nyala gak", False)):
        assert local_router.believable(tool, said) == ok, (tool, said)


def test_a_routine_finishes_one_workspace_before_the_next():
    """"mode gabut" (20 Nov): apps started 0.3 s apart on different workspaces, their windows came up together and the screen flicked back
    and forth. The user's wish: everything of workspace 1 opened quickly as before, its windows up, then workspace 3, and so on."""
    import contextlib
    import protocols
    clock = {"t": 1000.0}
    windows = {"ids": {"a"}}
    started, events, pending = [], [], []

    def fake_sleep(seconds):
        clock["t"] += seconds
        for due, wid in list(pending):
            if clock["t"] >= due:
                windows["ids"].add(wid)
                pending.remove((due, wid))
                events.append((wid, round(clock["t"], 2)))

    def run_step(step):
        name = step["args"]["name"]
        started.append((name, round(clock["t"], 2)))
        brain._calls_this_turn.append(("open_on_workspace", step["args"], "ok"))
        if name == "whatsapp":                    # (open already: moved, no new window)
            return "WhatsApp ada di workspace 1, Tuan."
        pending.append((clock["t"] + 2.0, name))
        return f"Membuka {name}, Tuan."

    plan = (("whatsapp", "1"), ("discord", "1"), ("telegram", "1"), ("firefox", "3"), ("spotify", "4"))
    steps = [{"tool": "open_on_workspace", "args": {"name": n, "workspace": w}} for n, w in plan]
    with replaced(protocols, load=lambda: {"gabut": {"steps": steps}}, _run_step=run_step, _quietly=contextlib.nullcontext,
                  _window_ids=lambda: set(windows["ids"])), \
            replaced(protocols.time, time=lambda: clock["t"], sleep=fake_sleep), replaced(brain, speaking_aloud=lambda: False):
        assert "gabut" in protocols.run_protocol("gabut")
    at = dict(started)
    up = dict(events)
    assert at["telegram"] - at["whatsapp"] < 1.0, "the same workspace: one after another, quickly"
    assert at["firefox"] >= max(up["discord"], up["telegram"]), "workspace 3 only once workspace 1 is open"
    assert at["spotify"] >= up["firefox"], (started, events)
    assert at["spotify"] - at["whatsapp"] < 8, "not one long wait per app"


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
