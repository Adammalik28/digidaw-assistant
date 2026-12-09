"""
Sleep and Wake Assistant for Digidaw ("Paket Tidur & Bangun Cerdas").
Provides thoughtful, proactive assistance when going to bed and waking up.
"""
import datetime
import os
import re
import threading
import time

import agenda
import alarms
import config
import difflib
import jadwal_kuliah
import media
import oscompat
import persona
import smarthome
import storage

import linux_desktop as ld

T = config.USER_TITLE
STATE_FILE = config.LOG_DIR / "sleep_state.json"
_DEFAULT_STATE_FILE = STATE_FILE
MAX_SLEEP_HISTORY = 30


def _find_tomorrow_events() -> tuple[datetime.date, list[str]]:
    """Get tomorrow's date and summary of events/classes."""
    tomorrow_offset = agenda.tomorrow_offset()
    date = datetime.date.today() + datetime.timedelta(days=tomorrow_offset)

    events = []
    # 1. Classes
    try:
        classes = jadwal_kuliah.on_date(date, classes_only=True)
        for c in classes:
            t = c.get("time", "")
            name = c.get("course", "") or c.get("name", "")
            events.append(f"kuliah {name}" + (f" jam {t}" if t else ""))
    except Exception:
        pass

    # 2. Agenda events
    try:
        upcoming = agenda.upcoming(days=tomorrow_offset + 1)
        for d, ev in upcoming:
            if d == date:
                clock = (ev.get("time") or "").replace(":", ".")
                events.append(ev.get("title", "acara") + (f" jam {clock}" if re.fullmatch(r"\d{1,2}\.\d{2}", clock) else ""))
    except Exception:
        pass

    return date, events


MORNING_EVENT_BEFORE = 11       # tomorrow's first event before this hour gets a wake-up alarm an hour ahead (not "Bangun pagi" at 18.00 for 19.00)
SLEEP_PAUSE_MINUTES = 16 * 60   # Digidaw rests for the whole sleep window (up to 16 h, matching asleep()) until "Digidaw, saya bangun"
CHANGED_MIND_WITHIN = 2 * 3600  # up again this soon: not going to sleep after all, no morning report (22.20 on 18 Nov, after 46 min)
NIGHT_HOURS = (21, 4)           # up in these hours after a longer sleep: lamp and screen back, quietly, no report either
SETTLE_SECONDS = 30             # the mouse brushed while lying down is no one getting up
SLEEP_MUSIC_MINUTES = 60        # music playing at bedtime goes on this long, then stops by itself, without a word: the user's own words (18 Nov),
                                # "musik tersebut tidak mati dan akan mati 1 jam setelahnya", and what they did three nights running (13 Nov
                                # 01.55, 19 Nov 00.19 and 21.48: "matikan musik 1 jam lagi" and "saya ingin tidur"; on 19 Nov the music paused at
                                # bedtime was put back on by hand twice, once by "waking up" again)
MUSIC_FADE_SECONDS = 20.0       # how long the music takes to fade out at the end of the timer
MUSIC_WATCH_EVERY = 15.0        # music that starts again by itself while the user sleeps (a headset back in the ear, a player going on) is paused
_SUBJ_WAKE = r"(?:saya|aku|gue|gw|kita|daya|kaya|cahaya|sayang|saja|saia|sy)"
WOKE_RE = re.compile(
    rf"(?:{_SUBJ_WAKE}\s+)?(?:(?:sudah|udah|baru|telah)\s+)?(?:bangun|kebangun|terbangun|bangunan|bangunin|mangun|pangun)"
    r"(?:\s+(?:tidur|pagi|siang|sore|nih|lagi|kok|ya|dong|deh|sekarang|tuan))*|"
    r"(?:ayo\s+)?bangun(?:\s+(?:tidur|pagi|dong|ya|sekarang))?|mode\s+bangun|"
    rf"(?:{_SUBJ_WAKE}\s+)?(?:tidak|gak|nggak|enggak|ga|batal)\s+jadi(?:\s+tidur)?|batal\s+tidur|"
    rf"{_SUBJ_WAKE}\s+(?:belum|nggak|gak|tidak)\s+(?:jadi\s+|bisa\s+)?tidur|"
    r"selamat\s+pagi(?:\s+digidaw)?|pagi(?:\s+digidaw)?",
    re.IGNORECASE,
)
_SLEEPY_WAKE_MISHEARD = frozenset({
    "sepanil", "sepanel", "sabangun", "sayabangun", "sebangun", "sibangun", "cabangun", "pangun", "mangun", "kebangun",
})


def _wake_skeleton(text: str) -> str:
    s = re.sub(r"[^a-z\s]", "", text.lower()).strip()
    s = re.sub(r"ng", "n", s)
    s = re.sub(r"[bpv]", "p", s)
    s = re.sub(r"[dtk]", "t", s)
    s = re.sub(r"[jy]", "i", s)
    return re.sub(r"\s+", "", s)


def sounds_like_woke(said: str) -> bool:
    """Only while `asleep()` is True: recognize groggy/offline-Whisper mishearings of 'saya bangun' (e.g. 'sepanil', 28 Nov 10:44)."""
    if not asleep():
        return False
    clean = re.sub(r"\s+(?:ya|dong|deh|nih|tuan|digidaw)+$", "", (said or "").strip(" .,!?").lower()).strip()
    if not clean or len(clean.split()) > 4:
        return False
    if WOKE_RE.fullmatch(clean) or clean in _SLEEPY_WAKE_MISHEARD:
        return True
    if bedside(clean):
        return False
    skel = _wake_skeleton(clean)
    if len(skel) < 5:
        return False
    return any(
        difflib.SequenceMatcher(None, skel, _wake_skeleton(ref)).ratio() >= 0.68
        for ref in ("saya bangun", "aku bangun", "sudah bangun", "udah bangun", "saya sudah bangun")
    )
# What can be asked from bed while Digidaw rests for the night, without waking it up: the music, the volume, the lamp, the time, an alarm
BEDSIDE_TOOLS = frozenset({"media_control", "play_youtube", "volume_down", "volume_up", "set_volume", "volume_mute", "sleep_timer",
                           "lamp_power", "lamp_color", "lamp_brightness", "keyboard_backlight", "keyboard_color",
                           "keyboard_brightness", "keyboard_effect", "get_time", "list_timers", "cancel_timers", "extend_timer"})

_asleep: dict = {}              # while the user sleeps: {"at", "lamp" (it was on, and switched off), "screen", "music_until" (the music
                                # plays till then), "own_timer" (the id of the timer Digidaw set for it), "commanded"}
_last_woke_sleep: dict = {}     # {"bed_at", "wake_at", "seconds", "at"} set by woke() so wake_up() speaks the exact sleep duration
_overnight_notes: list[str] = []


def _live() -> bool:
    """Not while the tests run: they would switch off the real lamp and screen and pause the real player (test_new_features did)."""
    return os.environ.get("SDL_AUDIODRIVER") != "dummy"


def _persist_enabled() -> bool:
    """Persist real sleep sessions to disk, or test sessions when a test points STATE_FILE at a temp file."""
    return os.environ.get("SDL_AUDIODRIVER") != "dummy" or STATE_FILE != _DEFAULT_STATE_FILE


def _load_disk() -> dict:
    if not _persist_enabled():
        return {"active": {}, "history": [], "overnight_notes": []}
    data = storage.load_json(STATE_FILE, {})
    if not isinstance(data, dict):
        return {"active": {}, "history": [], "overnight_notes": []}
    return {
        "active": data.get("active") if isinstance(data.get("active"), dict) else {},
        "history": data.get("history") if isinstance(data.get("history"), list) else [],
        "overnight_notes": data.get("overnight_notes") if isinstance(data.get("overnight_notes"), list) else [],
    }


def _save_disk(active: dict | None = None, new_record: dict | None = None, notes: list[str] | None = None):
    if not _persist_enabled():
        return
    cur = _load_disk()
    if active is not None:
        cur["active"] = dict(active)
    if new_record is not None:
        hist = [h for h in cur["history"] if isinstance(h, dict)]
        hist.append(new_record)
        cur["history"] = hist[-MAX_SLEEP_HISTORY:]
    if notes is not None:
        cur["overnight_notes"] = list(notes)[-10:]
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        storage.save_json(STATE_FILE, cur, mode=storage.PRIVATE, indent=1)
    except OSError:
        pass


def restore() -> bool:
    """Restore an active sleep session across a service restart without waking the screen or speaking."""
    data = _load_disk()
    active = data.get("active") or {}
    at = float(active.get("at") or 0.0)
    notes = [str(x).strip() for x in (data.get("overnight_notes") or []) if str(x).strip()]
    if notes:
        _overnight_notes[:] = notes[-10:]
    if not at or not (0 <= time.time() - at < 16 * 3600):
        if active:
            _save_disk(active={})
        return False
    _asleep.clear()
    _asleep.update(active)
    if _live():
        threading.Thread(target=_keep_music_off, args=(at,), daemon=True, name="sleep-music-restore").start()
    return True


def hold_note(text: str):
    """Keep a reminder/watcher result that finished while the user was asleep so wake_up() includes it in the morning."""
    clean = re.sub(rf"^\s*{re.escape(T)}[,!\s]+", "", str(text or "").strip(), flags=re.IGNORECASE).strip()
    if not clean or clean in _overnight_notes:
        return
    _overnight_notes.append(clean)
    del _overnight_notes[:-10]
    _save_disk(notes=_overnight_notes)


def format_sleep_duration(seconds: float) -> str:
    """Human-friendly Indonesian duration ('7 jam 45 menit', '8 jam', '42 menit')."""
    secs = max(0, int(round(seconds)))
    if secs < 60:
        return f"{max(1, secs)} detik"
    total_min = max(1, round(secs / 60))
    hours, mins = divmod(total_min, 60)
    if hours and mins:
        return f"{hours} jam {mins} menit"
    if hours:
        return f"{hours} jam"
    return f"{mins} menit"


def _clock_str(ts: float) -> str:
    return time.strftime("%H.%M", time.localtime(ts))


def _sleep_duration_sentence(bed_at: float, wake_at: float, rest_word: bool = False) -> str:
    dur = format_sleep_duration(wake_at - bed_at)
    bed_clock = _clock_str(bed_at)
    wake_clock = _clock_str(wake_at)
    if rest_word:
        return persona._pick([
            f"Anda beristirahat selama {dur}, mulai pukul {bed_clock} hingga {wake_clock}.",
            f"Waktu istirahat Anda {dur}, dari pukul {bed_clock} sampai {wake_clock}.",
        ])
    return persona._pick([
        f"Anda tidur selama {dur}, mulai pukul {bed_clock} hingga {wake_clock}.",
        f"Total waktu tidur Anda {dur}, dari pukul {bed_clock} sampai {wake_clock}.",
        f"Sejak pukul {bed_clock} hingga {wake_clock}, Anda tidur selama {dur}.",
    ])


def asleep() -> bool:
    """The user said "saya ingin tidur" and isn't up yet (forgotten after 16 hours)."""
    return bool(_asleep.get("at")) and time.time() - _asleep["at"] < 16 * 3600


def commanded():
    """core.process: a command came (from the phone, or after "Digidaw, aktif"). Music then playing was asked for: it isn't paused again."""
    if _asleep.get("at"):
        _asleep["commanded"] = True
        _save_disk(active=_asleep)


def bedside(said: str) -> bool:
    """Something to do from bed while Digidaw rests for the night: "Digidaw, matikan musik", "kecilkan volume", "nyalakan lampu", "jam
    berapa", "alarm jam 6". The music now plays on after "saya ingin tidur", and only "Digidaw, saya bangun" got through to a resting
    Digidaw: the rest had to wait for the morning."""
    if not asleep() or not said.strip():
        return False
    try:
        import brain
        route = brain._route(said)
        if route and route[0] in BEDSIDE_TOOLS:
            return True
        cmd = brain._normalize(said)
        return bool(brain.ALARM_WORDS.search(cmd)) and not brain._alarm_in_compound(cmd)
    except Exception as e:
        print(f"[tidur] perintah dari tempat tidur gagal dicek: {e}")
        return False


def bedside_music(said: str):
    """Music asked for from bed ("Digidaw, putar lagu tidur", "lanjutkan musik") stops by itself like the bedtime music does: after
    SLEEP_MUSIC_MINUTES (or the user's own timer), quietly."""
    try:
        import brain
        route = brain._route(said)
    except Exception:
        return
    if not route or not (route[0] in ("play_youtube", "play_spotify", "play_favourite") or route == ("media_control", {"action": "play"})):
        return
    if _live() and asleep():
        due, own = _music_for_the_night()
        _asleep.update(music_until=due, own_timer=own or _asleep.get("own_timer", ""))


def quiet_now() -> bool:
    """Nothing to be said out loud: the user sleeps, Digidaw rests, or no one has touched the laptop for a while (lying down with music on).
    The end of "matikan musik 1 jam lagi" was said to someone asleep at 01.19 on 19 Nov (and 02.55 on 13 Nov)."""
    if asleep():
        return True
    try:
        import core
        active = core.get_active()
        if active and active.is_paused():
            return True
    except Exception:
        pass
    try:
        import presence
        untouched = presence.hands_off_for()
        return untouched != float("inf") and untouched >= 5 * 60      # (input not watched at all: no telling, said as before)
    except Exception:
        return False


def _music_playing(fresh: bool = False) -> bool:
    """Something plays now, as far as can be seen without pressing a key (no answer from the players is no "yes"). fresh: the players are
    asked now, not the snapshot (which can still say "playing" just after a pause)."""
    sessions = media.smtc_sessions(timeout=2.0) if fresh else None
    if sessions is None:
        sessions = media.cached_sessions(max_age=10)
    if sessions and any(s.get("status") == media.PLAYING for s in sessions):
        return True
    yt = media._yt_status()
    return bool(yt and not yt.get("paused"))


def _music_for_the_night() -> tuple[float, str]:
    """The music playing at bedtime goes on: until the user's own "matikan musik N menit lagi" if one is set, else for SLEEP_MUSIC_MINUTES.
    Then it fades out and stops, without a word to someone asleep (system_control._stop_music_for_sleep). Returns when it stops, and the
    id of the timer when Digidaw set it (dropped again if the user doesn't go to sleep after all)."""
    import system_control
    mine = alarms.pending_action(system_control._stop_music_for_sleep)
    if mine:
        return mine["due"], ""
    item = alarms.schedule_action(SLEEP_MUSIC_MINUTES * 60, "Sleep timer: musik dihentikan", system_control._stop_music_for_sleep,
                                  says_itself=True)
    return item["due"], item["id"]


def _lamp_off() -> bool:
    """The lamp off for the night. True when it was on (it comes back on when the user is up again soon)."""
    if not smarthome.has_lamps():
        return False
    state = smarthome.state(fresh=True) or {}
    if state and not state.get("on"):
        return False
    said = smarthome.lamp_power(on=False)
    return "dimatikan" in str(said)


def _settle(at: float):
    """After the goodnight has been said: the screen dark, Digidaw quiet for the night, and the music kept off once it has stopped."""
    import assist
    import pc_control
    assist.wait_till_said(longest=25.0)
    if _asleep.get("at") != at:
        return                                      # "tidak jadi" already
    if _asleep.get("screen"):
        pc_control.set_screen(False)
    try:
        import core
        active = core.get_active()
        if active and not active.is_paused():
            active.pause(minutes=SLEEP_PAUSE_MINUTES)
    except Exception as e:
        print(f"[tidur] Digidaw tidak bisa diistirahatkan: {e}")
    print("[tidur] pengguna tidur: layar gelap, Digidaw diam sampai \"Digidaw, saya bangun\"" +
          (f"; musik berhenti sendiri pukul {time.strftime('%H.%M', time.localtime(_asleep['music_until']))}"
           if _asleep.get("music_until") else ""))
    _keep_music_off(at)


def _keep_music_off(at: float):
    """Once the music has stopped for the night (none was playing at bedtime, or its timer has run out), music that plays again while the
    user sleeps is paused: a headset back in the ear, a player going on by itself. It has to be seen playing twice in a row (just after a
    pause, the players' snapshot can still say "playing": 21.48 on 19 Nov). Not once someone touched the laptop or gave a command: then
    it is wanted."""
    import presence
    seen = 0
    try:
        while _asleep.get("at") == at and time.time() - at < SLEEP_PAUSE_MINUTES * 60:
            up = presence.hands_off_for() < time.time() - at - SETTLE_SECONDS
            if up or _asleep.get("commanded"):
                return
            if time.time() < (_asleep.get("music_until") or 0) + MUSIC_FADE_SECONDS + 30:
                seen = 0                            # (still the music the user fell asleep to)
            elif _music_playing(fresh=True):
                seen += 1
                if seen >= 2:
                    media.media_control("pause")
                    print("[tidur] musik berputar lagi saat pengguna tidur: dijeda")
                    seen = 0
            else:
                seen = 0
            time.sleep(MUSIC_WATCH_EVERY)
    except Exception as e:
        print(f"[tidur] penjaga musik berhenti: {e}")


def _and(parts: list[str]) -> str:
    """"lampu", "lampu, layar dan lampu keyboard"."""
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " dan " + parts[-1] if parts else ""


def _undo_label(lamp: bool, screen: bool) -> str:
    parts = [part for part, done in (("lampu", lamp), ("layar", screen)) if done]
    return " dan ".join(parts) + "nya" if parts else ""


def go_to_sleep() -> str:
    """Triggered when the user says "saya mau tidur", "mau tidur dulu", "waktunya tidur"."""
    lamp = screen = kbd = False
    music_until, own_timer = 0.0, ""
    if _live():
        try:
            if _music_playing(fresh=True):
                music_until, own_timer = _music_for_the_night()
        except Exception as e:
            print(f"[tidur] musik tidak bisa diatur: {e}")
        try:
            lamp = _lamp_off()
        except Exception as e:
            print(f"[tidur] lampu tidak bisa dimatikan: {e}")
        try:
            import pc_control
            screen = pc_control.screen_is_on() is not False
        except Exception:
            screen = True
        try:
            import keyboard_light
            kbd = keyboard_light.off()               # the keyboard's RGB dark for the night too (back in woke)
        except Exception as e:
            print(f"[tidur] lampu keyboard tidak bisa dimatikan: {e}")
    at = time.time()
    _asleep.clear()
    _asleep.update(at=at, lamp=lamp, screen=screen, kbd=kbd, music_until=music_until, own_timer=own_timer, commanded=False)
    _overnight_notes.clear()
    _save_disk(active=_asleep, notes=[])
    if _live():
        threading.Thread(target=_settle, args=(at,), daemon=True, name="sleep-settle").start()
    label = _undo_label(lamp or kbd, screen)
    if label:
        try:
            import undo
            undo.did("go_to_sleep", (lambda: woke(), label))        # "tidak jadi" right after: lamp and screen back
        except Exception as e:
            print(f"[tidur] tidak bisa dibatalkan: {e}")

    # Alarms & tomorrow's schedule
    date, events = _find_tomorrow_events()
    next_alarm = alarms.next_ring(within_hours=24, kinds=("alarm",))      # (a 5-minute timer is no "alarm for 14.06" at bedtime)

    alarm_note = ""
    if next_alarm:
        due_dt = datetime.datetime.fromtimestamp(next_alarm["due"])
        alarm_note = f"Alarm Anda sudah aktif untuk pukul {due_dt.strftime('%H.%M')}."
    elif events:
        # User has an event tomorrow but no alarm!
        first_event = events[0]
        m = re.search(r"jam\s*(\d{1,2})[.:](\d{2})", first_event)
        if m and int(m.group(1)) >= MORNING_EVENT_BEFORE:
            alarm_note = f"Besok ada {first_event}. Belum ada alarm yang terpasang."
        elif m:
            event_h, event_m = int(m.group(1)), int(m.group(2))
            alarm_h = (event_h - 1) % 24            # an alarm 1 hour before
            alarm_time_str = f"{alarm_h:02d}.{event_m:02d}"
            alarms.set_alarm(f"{alarm_h:02d}:{event_m:02d}", label="Bangun pagi")
            alarm_note = (f"Besok ada {first_event}, dan belum ada alarm. Saya sudah pasangkan alarm bangun jam "
                          f"{alarm_time_str} agar {T} tidak terburu-buru.")
        else:
            alarm_note = f"Besok ada {first_event}, tapi belum ada alarm yang terpasang."
    else:
        alarm_note = "Belum ada alarm yang terpasang untuk besok."

    greeting = persona._pick([f"Selamat istirahat, {T}.", f"Waktunya istirahat, {T}.", f"Selamat malam, selamat beristirahat, {T}.", f"Baik, {T}, waktunya tidur.",
                              f"Istirahat yang cukup, {T}.", f"Selamat beristirahat, {T}."])
    details = []
    lights = " dan ".join(part for part, done in (("lampu kamar", lamp), ("lampu keyboard", kbd)) if done)
    if lights:
        details.append(f"{lights} sudah dimatikan")
    if screen:
        details.append("layar laptop akan mati")
    action_text = f"Semua sudah saya siapkan: {' dan '.join(details)}." if details else ""
    if music_until:
        until = datetime.datetime.fromtimestamp(music_until).strftime("%H.%M")
        action_text += f" Musiknya tetap menemani sampai pukul {until}, lalu berhenti sendiri."
    closing = persona._pick([
        f"Semoga tidur nyenyak dan mimpi indah, {T}.",
        f"Semoga tidurnya nyenyak, {T}.",
        f"Tidur yang nyenyak ya, {T}, besok kita lanjut lagi.",
        f"Semoga besok bangun dengan segar, {T}.",
        f"Selamat tidur, {T}. Sampai besok.",
        f"Istirahatkan pikirannya, {T}. Sampai besok pagi.",
        f"Mimpi indah, {T}.",
    ])
    return persona.speak(" ".join(part.strip() for part in (greeting, alarm_note, action_text, closing) if part.strip()))


def woke(now: datetime.datetime | None = None) -> str:
    """The user is up again after "saya ingin tidur": the screen lit and Digidaw listening. Soon after (changed their mind) or in the night,
    the lamp comes back as it was, and this short answer is all: "" after a real night or a nap in the day, which wake_up answers in full
    (with the lamp's morning light). 22.20 on 18 Nov: "Digidaw, saya bangun" 46 min later only made it listen again, lamp and screen
    stayed off, and the user had to ask for both."""
    state = dict(_asleep)
    if not state.get("at"):
        return ""
    _asleep.clear()
    real_now = time.time()
    slept = max(0.0, real_now - state["at"])
    now = now or datetime.datetime.now()
    wake_ts = now.timestamp() if hasattr(now, "timestamp") and isinstance(now.timestamp(), (int, float)) else real_now
    bed_ts = wake_ts - slept
    day_str = now.strftime("%Y-%m-%d") if hasattr(now, "strftime") and isinstance(now.strftime("%Y-%m-%d"), str) else time.strftime("%Y-%m-%d", time.localtime(wake_ts))
    rec = {"bed_at": round(bed_ts, 1), "wake_at": round(wake_ts, 1), "seconds": int(round(slept)),
           "date": day_str}
    _last_woke_sleep.clear()
    _last_woke_sleep.update(rec, recorded_at=real_now)
    _save_disk(active={}, new_record=rec if slept >= 180 else None)
    if state.get("own_timer") and alarms.drop_item(state["own_timer"]):
        print("[tidur] tidak jadi tidur: musik tidak lagi dihentikan otomatis")   # (the hour Digidaw gave the music was for the night)
    try:
        import core
        active = core.get_active()
        if active and active.is_paused():
            active.resume(speak=False)
    except Exception:
        pass
    screen = False
    if _live() and state.get("screen"):
        import pc_control
        screen = pc_control.set_screen(True) is not False
    kbd = False
    if _live():
        try:
            import keyboard_light
            kbd = keyboard_light.restore()           # (in the morning too: before the full report)
        except Exception as e:
            print(f"[tidur] lampu keyboard tidak bisa dinyalakan lagi: {e}")
    late, early = NIGHT_HOURS
    night = now.hour >= late or now.hour < early
    if slept >= CHANGED_MIND_WITHIN and not night:
        return ""
    lamp = failed = False
    if state.get("lamp") and _live():
        failed = bool(smarthome.set_state(on=True))           # (as it was: the bulb keeps its colour while switched off)
        lamp = not failed
    lit = _and([part for part, done in (("lampu", lamp), ("layar", screen), ("lampu keyboard", kbd)) if done])
    if slept < CHANGED_MIND_WITHIN:
        opener = persona._pick([f"Tidak jadi tidur, {T}?", f"Belum mengantuk, ya, {T}?", f"Oke, {T}, tidak jadi tidur.", f"Masih ada yang mau dikerjakan, {T}?",
                                f"Ternyata belum mengantuk, {T}?"])
    else:
        opener = persona._pick([f"Sudah bangun, {T}?", f"Terbangun ya, {T}?", f"Terbangun, {T}? Masih malam.", f"Halo, {T}. Terbangun, ya?"])
    parts = [opener]
    if slept >= 180:
        parts.append(_sleep_duration_sentence(bed_ts, wake_ts, rest_word=slept < CHANGED_MIND_WITHIN))
    if lit:
        parts.append(f"{lit.capitalize()} sudah saya nyalakan lagi.")
    if failed:
        parts.append("Lampunya belum bisa saya nyalakan, coba sekali lagi nanti.")
    if _overnight_notes:
        notes_line = " ".join(n if n.endswith((".", "!", "?")) else n + "." for n in _overnight_notes)
        _overnight_notes.clear()
        _save_disk(notes=[])
        parts.append(f"Catatan selama Anda istirahat: {notes_line}")
    return persona._pronouns(" ".join(parts))


def _clean_place(place: str) -> str:
    words = (place or "").split()
    return " ".join(words[:2]) or "sekitar"


def _weather_line() -> str:
    """The weather in the morning greeting, said the way every other weather answer is."""
    import ai_skills
    w = ai_skills.weather_data()
    if not w:
        return ""
    place = _clean_place(w.get("place", ""))
    cond = re.sub(r"\s+di sekitar$", "", (w.get("condition") or "").lower())       # ("hujan ringan di sekitar dengan suhu sekitar 24°C", 21 Nov)
    temp = re.sub(r"\s*°\s*C\b", " derajat", str(w.get("temp", "")))           # ("24 derajat", like the other temperatures)
    return persona._pick([
        f"Cuaca di {place} hari ini {cond}, suhu {temp}.",
        f"Di {place} sekarang {cond}, suhunya sekitar {temp}.",
        f"Cuaca di {place} sedang {cond}, sekitar {temp}.",
        f"Pagi ini di {place} {cond}, suhunya {temp}.",
    ])


def wake_up() -> str:
    """Triggered when the user says "selamat pagi", "saya sudah bangun", "aku sudah bangun"."""
    # 1. Stop any ringing alarms
    try:
        if alarms.is_ringing():
            alarms.stop_alarm()
    except Exception:
        pass

    # 2. Up after "saya ingin tidur": soon after or in the night, the lamp and the screen as they were, and no morning report
    quick = woke()
    if quick:
        return quick
    if _live():
        try:
            import pc_control
            pc_control.set_screen(True)
        except Exception:
            pass

    # 3. Resume Digidaw listening
    try:
        import core
        active = core.get_active()
        if active and active.is_paused():
            active.resume(speak=False)
    except Exception:
        pass

    # 4. Smart Home Lamp: Turn on warm white morning light
    try:
        if _live() and smarthome.has_lamps():
            smarthome.handle_action("power", "on")
            smarthome.handle_action("color", "putih hangat")
            smarthome.handle_action("brightness", "80")
    except Exception:
        pass

    # 5. Build Comprehensive Morning Briefing
    hour = datetime.datetime.now().hour
    part = "pagi" if 4 <= hour < 11 else "siang" if hour < 15 else "sore" if hour < 18 else "malam"
    if 4 <= hour < 12:
        opener = persona._pick([
            f"Selamat pagi, {T}! Semoga tidurnya cukup.",
            f"Pagi, {T}! Sudah bangun ya, semoga tidurnya nyenyak.",
            f"Selamat pagi, {T}. Bangun dengan segar hari ini?",
            f"Selamat pagi, {T}. Semoga harinya menyenangkan.",
            f"Pagi, {T}. Bagaimana tidurnya semalam?",
            f"Selamat pagi, {T}. Hari baru sudah dimulai.",
        ])
    else:
        opener = persona._pick([
            f"Selamat {part}, {T}. Sudah bangun, ya.",
            f"Halo, {T}, selamat {part}! Sudah bangun sekarang ya.",
            f"Selamat {part}, {T}. Semoga istirahatnya cukup.",
            f"Sudah bangun, {T}? Selamat {part}.",
        ])
    lines = [opener]

    # Sleep duration tracked from "saya ingin/akan tidur" -> "saya bangun"
    if _last_woke_sleep.get("seconds", 0) >= 60 and time.time() - _last_woke_sleep.get("recorded_at", 0.0) < 15.0:
        lines.append(_sleep_duration_sentence(_last_woke_sleep["bed_at"], _last_woke_sleep["wake_at"]))
        _last_woke_sleep.clear()

    # Overnight watcher / reminder notes held silently while sleeping
    if _overnight_notes:
        notes_line = " ".join(n if n.endswith((".", "!", "?")) else n + "." for n in _overnight_notes)
        _overnight_notes.clear()
        _save_disk(notes=[])
        lines.append(f"Semalam: {notes_line}")

    # A. Today's Weather
    try:
        line = _weather_line()
        if line:
            lines.append(line)
    except Exception:
        pass

    # C. Today's Classes & Agenda
    try:
        today = datetime.date.today()
        # Classes
        c_sentence = jadwal_kuliah.day_sentence(today)
        if c_sentence and "tidak ada kuliah" not in c_sentence.lower():
            lines.append(c_sentence)

        # Agenda events
        upcoming_today = agenda.upcoming(days=1)
        ev_today = [ev.get("title", "") for d, ev in upcoming_today if d == today and ev.get("title")]
        if ev_today:
            lines.append(f"Agenda hari ini: {', '.join(ev_today)}.")
        elif not c_sentence or "tidak ada kuliah" in c_sentence.lower():
            lines.append(persona._pick([
                "Hari ini tidak ada agenda khusus.",
                "Untuk hari ini jadwalnya masih kosong.",
                "Agenda hari ini kosong, jadi bisa diatur sendiri.",
                "Tidak ada acara yang tercatat hari ini.",
            ]))
    except Exception:
        pass

    # D. Battery Status
    try:
        import psutil
        bat = psutil.sensors_battery()
        if bat and not bat.power_plugged and bat.percent < 50:
            lines.append(f"Catatan, baterai laptop tersisa {bat.percent:.0f} persen dan belum tersambung charger.")
    except Exception:
        pass

    lines.append(persona._pick([
        "Semua sistem sudah siap. Ada yang bisa saya bantu untuk memulai hari ini?",
        "Semua sudah beres dan siap. Mau mulai dari apa hari ini?",
        "Lampu dan sistem sudah siap. Kabari saja kalau butuh sesuatu.",
        "Semuanya sudah siap. Mau mulai dari mana?",
        "Sistem siap. Tinggal bilang kalau butuh sesuatu.",
    ]))

    # Prevent duplicate automatic morning briefing seconds/minutes later in the same morning window
    if 4 <= hour < 12:
        try:
            import core
            core._briefing_done()
        except Exception:
            pass

    return persona._pronouns(" ".join(lines))


def sleep_summary() -> str:
    """Answer 'berapa lama saya tidur semalam / tadi' from Digidaw's bedtime-to-wakeup timer."""
    if asleep():
        bed_at = _asleep["at"]
        dur = format_sleep_duration(time.time() - bed_at)
        bed_clock = _clock_str(bed_at)
        return persona._pronouns(f"Anda tercatat mulai tidur pukul {bed_clock}, sudah berjalan {dur}, {T}.")
    hist = _load_disk().get("history") or []
    if not hist and _last_woke_sleep.get("seconds", 0) >= 180:
        hist = [_last_woke_sleep]
    if not hist:
        return persona._pronouns(
            f"Belum ada catatan durasi tidur, {T}. Ucapkan 'saya ingin tidur' atau 'saya akan tidur' saat hendak tidur, "
            f"lalu 'saya bangun' saat bangun, nanti saya hitungkan otomatis."
        )
    last = hist[-1]
    dur = format_sleep_duration(last.get("seconds", 0))
    bed_clock = _clock_str(last["bed_at"])
    wake_clock = _clock_str(last["wake_at"])
    recent = [h for h in hist[-7:] if h.get("seconds", 0) >= 1800]
    avg_part = ""
    if len(recent) >= 2:
        avg_s = sum(h["seconds"] for h in recent) / len(recent)
        avg_part = f" Rata-rata {len(recent)} sesi tidur terakhir sekitar {format_sleep_duration(avg_s)}."
    return persona._pronouns(
        f"Terakhir Anda tidur selama {dur}, mulai pukul {bed_clock} hingga {wake_clock}, {T}.{avg_part}"
    )
