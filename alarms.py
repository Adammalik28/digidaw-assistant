"""
Timers, alarms and reminders that behave like a phone's clock app.

- Survive restarts (alarms.json). Alarms/reminders missed while Digidaw was off are reported at start.
- Alarms ring (Windows alarm sound, looping) until "stop" / "matikan alarm" / Esc in the HUD / Ctrl+Alt+D,
  or "tunda 5 menit" (snooze). They stop by themselves after ALARM_RING_SECONDS.
- Repeating alarms: "setiap hari", "hari kerja", "akhir pekan", "setiap senin dan kamis".
- Indonesian time is understood locally (no AI round-trip): "timer 1 jam 30 menit", "alarm jam setengah 7 pagi",
  "bangunkan saya jam 5.45", "ingatkan saya 20 menit lagi untuk angkat jemuran", "ingatkan besok jam 8 rapat".
"""
import os
import shutil
import re
import json
import time
import uuid
import datetime
import threading
from pathlib import Path

import alarm_sounds
import config
import diag
import storage
import events
import oscompat
import linux_desktop as ld
from text_preprocessor import NUMBER_WORDS_PATTERN as _NUM_WORDS, parse_number as _number

T = config.USER_TITLE
ANNOUNCE = None          # set by main (core.announce)
STATE_FILE = Path(config.STATE_DIR) / "alarms.json"
LATE_RING_SECONDS = 15 * 60
LATE_RING_DELAY = 8                     # (Digidaw has only just started: let the voice and the HUD come up first)
TEST_SECONDS = 20
RISE_FROM = 15           # % the softest an alarm starts at
SOUNDS = {"alarm": "Alarm01.wav", "timer": "Alarm03.wav", "reminder": "Alarm02.wav"}
DAYS = ["senin", "selasa", "rabu", "kamis", "jumat", "sabtu", "minggu"]
DAY_ALIASES = {"jum'at": "jumat", "jumaat": "jumat", "ahad": "minggu"}

_items: list[dict] = []          # {id, kind, label, due (ts), repeat: [weekday ints] | None, time "HH:MM"}
_lock = threading.RLock()
_ring_lock = threading.Lock()
_ringing: dict | None = None
_stop_ring = threading.Event()


# ───────────────────────────── persistence ─────────────────────────────

def _save():
    keep = [{k: v for k, v in i.items() if k != "action"} for i in _items if not i.get("action")]
    try:
        storage.save_json(STATE_FILE, keep, backup=True, mode=storage.PRIVATE, indent=1)
    except OSError:
        pass


def _load() -> list[dict]:
    return storage.load_json(STATE_FILE, [])


def _changed():
    _save()
    events.emit("timers", timers=snapshot())


# ───────────────────────────── time helpers ─────────────────────────────

def _next_on(days: list[int], hour: int, minute: int, after: datetime.datetime) -> datetime.datetime:
    for offset in range(0, 8):
        day = after + datetime.timedelta(days=offset)
        when = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if when > after and when.weekday() in days:
            return when
    return after + datetime.timedelta(days=1)


def _repeat_text(days) -> str:
    if not days:
        return ""
    days = sorted(days)
    if days == list(range(7)):
        return "setiap hari"
    if days == list(range(5)):
        return "setiap hari kerja"
    if days == [5, 6]:
        return "setiap akhir pekan"
    return "setiap " + ", ".join(DAYS[d] for d in days)


def _fmt_left(seconds: float) -> str:
    seconds = int(max(0, seconds))
    h, m, s = seconds // 3600, seconds % 3600 // 60, seconds % 60
    parts = ([f"{h} jam"] if h else []) + ([f"{m} menit"] if m else []) + ([f"{s} detik"] if s and not h else [])
    return " ".join(parts) or "beberapa detik"


def _when_text(due: float) -> str:
    when = datetime.datetime.fromtimestamp(due)
    today = datetime.date.today()
    if when.date() == today:
        return f"pukul {when:%H.%M}"
    if when.date() == today + datetime.timedelta(days=1):
        return f"besok pukul {when:%H.%M}"
    return f"{DAYS[when.weekday()].capitalize()} {when:%d/%m} pukul {when:%H.%M}"


# ───────────────────────────── scheduling ─────────────────────────────

_loaded = {"file": None}


def _note(item: dict, what: str):
    """Why an alarm didn't ring must be answerable the next morning (6 Nov: 05.00 and 06.00 gone, and nothing said where)."""
    if item.get("action"):
        return
    when = datetime.datetime.fromtimestamp(item["due"]).strftime("%d-%m %H:%M") if item.get("due") else item.get("time", "")
    named = f" ({item['label']})" if item.get("label") else ""
    print(f"⏰ {item['kind']} {when}{named} {what}")


def add(kind: str, label: str, due: datetime.datetime, repeat=None, action=None) -> dict:
    item = {"id": uuid.uuid4().hex[:8], "kind": kind, "label": label.strip(), "due": due.timestamp(),
            "repeat": sorted(set(repeat)) if repeat else None, "time": f"{due:%H:%M}", "created": time.time()}
    if action:
        item["action"] = action
    with _lock:
        if _loaded["file"] != STATE_FILE:    # a process that never started the alarms must not write its one item over the saved ones
            _loaded["file"] = STATE_FILE
            _items.extend(i for i in _load() if i.get("id") not in {x.get("id") for x in _items} and i.get("due", 0) > time.time())
        _items.append(item)
        _items.sort(key=lambda i: i["due"])
    _changed()
    _note(item, "dipasang")
    return item


def schedule_action(seconds: float, label: str, action, says_itself: bool = False) -> dict:
    """A one-off background action (sleep timer etc.); not persisted. says_itself: what it returns is the whole sentence, without the label before it."""
    item = add("action", label, datetime.datetime.now() + datetime.timedelta(seconds=seconds), action=action)
    item["says_itself"] = says_itself
    return item


def pending_action(action) -> dict | None:
    """The first background action still to come that would run `action` (the "matikan musik N menit lagi" a bedtime keeps)."""
    with _lock:
        return next((i for i in _items if i.get("action") is action), None)


def drop_item(item_id: str) -> bool:
    """Take back one item by its id, quietly (the music's hour Digidaw set at bedtime, when the user isn't going to sleep after all)."""
    with _lock:
        gone = [i for i in _items if i.get("id") == item_id]
        for item in gone:
            _items.remove(item)
    if gone:
        _changed()
    return bool(gone)


def _loop():
    while True:
        time.sleep(0.5)
        now = time.time()
        due = []
        with _lock:
            for item in list(_items):
                if item["due"] <= now:
                    due.append(item)
                    if item.get("repeat"):
                        hh, mm = map(int, item["time"].split(":"))
                        item["due"] = _next_on(item["repeat"], hh, mm, datetime.datetime.now()).timestamp()
                    else:
                        _items.remove(item)
            if due:
                _items.sort(key=lambda i: i["due"])
        if due:
            _changed()
        for item in due:
            threading.Thread(target=_fire, args=(item,), daemon=True, name="alarm-fire").start()


def _fire(item: dict):
    if item.get("action"):
        try:
            result = item["action"]()
        except Exception as e:
            _say(f"{item['label']}. gagal: {e}")
            return
        if item.get("says_itself"):
            if isinstance(result, str) and result:
                _say(result)
            return                      # (nothing to say: the music's sleep timer, with the user asleep)
        _say(f"{item['label']}. {result}" if isinstance(result, str) and result else item["label"])
        return
    global _ringing
    kind, label = item["kind"], item["label"]
    if kind == "timer":
        text = f"Timer {label} selesai, {T}." if label else f"Waktu habis, {T}. Timer sudah selesai."
    elif kind == "alarm":
        text = f"Alarm {item['time'].replace(':', '.')}, {T}." + (f" {label}." if label else "")
    else:
        # (set without saying what for, its label is "pengingat": "Pengingat, Tuan: pengingat." four times on 13-14 Nov)
        text = f"Pengingat, {T}: {label}." if label and label.lower() != "pengingat" else f"Pengingat {item['time'].replace(':', '.')}, {T}."
    _note(item, "berbunyi")
    try:
        _ring(item, text)
    except Exception as e:                 # whatever broke, it isn't kept quiet
        _note(item, f"GAGAL berbunyi: {type(e).__name__}: {str(e)[:120]}")
        if _ringing is item:
            _ringing = None
            events.state["alarm"] = {"ringing": False}
            events.emit("alarm", ringing=False, id=item["id"])
        _say(text, "warning")


def _say(text: str, level: str = "reminder"):
    if ANNOUNCE:
        ANNOUNCE(text, level)
    else:
        print(f"⏰ {text}")


def _ring(item: dict, text: str):
    """Speak, then ring until stopped / snoozed / ALARM_RING_SECONDS."""
    global _ringing
    _stop_ring.set()                       # another alarm was ringing: it gives way and restores volume first
    acquired = _ring_lock.acquire(timeout=5.0)
    try:
        _stop_ring.clear()
        _ringing = item
        custom = alarm_sounds.custom_file(item["kind"])
        info = {"ringing": True, "id": item["id"], "kind": item["kind"], "label": item["label"], "text": text,
                "time": item.get("time"), "sound": alarm_sounds.sound_name(item["kind"]), "snooze": config.ALARM_SNOOZE_MINUTES,
                "test": bool(item.get("test"))}
        events.state["alarm"] = info
        events.emit("alarm", **info)
        try:
            import hud_server
            if config.ALARM_SHOW_HUD:
                hud_server.open_window()        # so the STOP / TUNDA buttons are right there
        except Exception as e:
            diag.warn_once("alarm.hud", "HUD tidak bisa dibuka saat alarm berbunyi", e)
        try:
            import home_auto
            if not item.get("test"):
                home_auto.on_alarm(item["kind"])    # the lamp: a sunrise for an alarm, a blink for a timer / reminder
        except Exception as e:
            diag.warn_once("alarm.lamp", "lampu tidak ikut menyala saat alarm", e)
        ld.dispatch("dpms", "on") if shutil.which("hyprctl") else None   # "mode tidur" turned it off
        restore = _loud_enough()
        if not item.get("test"):             # (a test is announced by whoever asked for it)
            _say(text)
        seconds = config.ALARM_RING_SECONDS if item["kind"] == "alarm" else min(config.ALARM_RING_SECONDS, 20)
        if item.get("test"):
            seconds = min(seconds, TEST_SECONDS)
        info = {**info, "until": time.time() + seconds}      # (counted from here: the voice took a moment)
        if _ringing is item:
            events.state["alarm"] = info
            events.emit("alarm", **info)
        try:
            import media
            media.duck()
        except Exception:
            media = None
        rising = _rise(item)
        if not rising and bool(getattr(config, "ALARM_FULL_VOLUME", True)):
            _set_volume_quietly(100)
        looping = ld.LoopingSound(custom or ld.sound_for(item["kind"]), fallback=ld.sound_for(item["kind"]))
        _stop_ring.wait(seconds)
        looping.stop()
        if rising:
            rising.join(timeout=2)
            _set_volume_quietly(rising.full)
        if media:
            media.unduck()
        if restore:
            try:
                ld.set_volume(restore[0])
                if restore[1]:
                    ld.set_mute(True)
            except Exception:
                pass
        if _ringing is item:
            _ringing = None
            events.state["alarm"] = {"ringing": False}
            events.emit("alarm", ringing=False, id=item["id"])
    finally:
        if acquired:
            _ring_lock.release()


def _set_volume_quietly(level: int):
    try:
        ld.set_volume(level)
    except Exception as e:
        diag.warn_once("alarm.volume", "volume alarm tidak bisa diubah", e)


def _rise(item: dict):
    """An alarm starts soft and reaches the volume it should have after ALARM_RISE_SECONDS. Timers and reminders are short
    and don't. Returns the thread (its .full is that volume), or None."""
    if item["kind"] != "alarm" or config.ALARM_RISE_SECONDS <= 0:
        return None
    try:
        volume = ld.get_volume()
    except Exception as e:
        diag.warn_once("alarm.volume", "volume alarm tidak terbaca", e)
        return None
    if not volume or volume[0] <= RISE_FROM:
        return None
    full, start = volume[0], max(RISE_FROM, volume[0] * 0.4)
    _set_volume_quietly(int(start))

    def climb():
        began = time.time()
        while not _stop_ring.wait(1):
            share = min(1.0, (time.time() - began) / config.ALARM_RISE_SECONDS)
            _set_volume_quietly(int(start + (full - start) * share))
            if share >= 1:
                return
    thread = threading.Thread(target=climb, daemon=True, name="alarm-rise")
    thread.full = full
    thread.start()
    return thread


def test_alarm() -> str:
    """Ring a short test so the user can see and hear the alarm ('tes alarm', 'coba bunyikan alarm')."""
    now = datetime.datetime.now()
    item = {"id": "test", "kind": "alarm", "label": "Uji alarm", "time": f"{now:%H:%M}", "test": True}
    threading.Thread(target=_ring, args=(item, ""), daemon=True, name="alarm-test").start()
    return f"Ini uji alarm, {T}."


def sound_settings() -> str:
    """Open the alarm settings, where the user adds and chooses the sound ('ganti suara alarm', 'pilih lagu alarm')."""
    import hud_server
    hud_server.open_settings("Alarm")
    return f"Pengaturan alarm saya buka, {T}. Di sana Anda bisa menambahkan audio sendiri."


def next_ring(within_hours: float = 24, kinds: tuple = ("alarm", "reminder", "timer")) -> dict | None:
    """The next alarm or reminder due within this many hours (timers too), or None. kinds: only these."""
    limit = time.time() + within_hours * 3600
    due = [i for i in _items if i.get("kind") in kinds and time.time() < i["due"] <= limit]
    return min(due, key=lambda i: i["due"]) if due else None


def set_alarm_full_volume(enabled: bool = True) -> str:
    """Toggle whether alarm sound always forces 100% full volume (enabled=True) or follows the active laptop volume (enabled=False)."""
    import settings
    flag = bool(enabled)
    settings.save({"ALARM_FULL_VOLUME": flag})
    events.emit("settings", changed=["ALARM_FULL_VOLUME"])
    if flag:
        return f"Volume alarm diatur selalu 100 persen penuh dan akan mengembalikan volume semula setelah selesai, {T}."
    return f"Volume alarm sekarang mengikuti volume laptop yang sedang digunakan, {T}."


def _loud_enough():
    """When ALARM_FULL_VOLUME is True: force speaker output to 100% (unmuted), independent of active volume.
    When ALARM_FULL_VOLUME is False: follow the active laptop volume as-is (only unmuting to ALARM_MIN_VOLUME if muted/0% and ALARM_MIN_VOLUME > 0).
    Returns the previous (volume, muted) tuple to restore afterwards (None = untouched)."""
    full_mode = bool(getattr(config, "ALARM_FULL_VOLUME", True))
    try:
        current = ld.get_volume()
        if full_mode:
            if current is None:
                ld.set_volume(100)
                return None
            if current[1] or current[0] != 100:
                ld.set_volume(100)
                return current
            return None
        floor = max(0, min(100, int(getattr(config, "ALARM_MIN_VOLUME", 60))))
        if current and floor > 0 and (current[1] or current[0] == 0):
            ld.set_volume(floor)
            return current
    except Exception as e:
        diag.warn_once("alarm.volume", "volume alarm tidak bisa dinaikkan", e)
    return None


def cancel_id(item_id: str, via: str = "HUD"):
    """A button took it away. Said in the log: an alarm that didn't ring must be explainable the next morning."""
    with _lock:
        gone = [i for i in _items if i["id"] == item_id]
        _items[:] = [i for i in _items if i["id"] != item_id]
    for item in gone:
        _note(item, f"dibatalkan lewat {via}")
    _changed()


def is_ringing() -> bool:
    return _ringing is not None


def start():
    """Restore saved alarms; report the ones missed while Digidaw was off."""
    now = datetime.datetime.now()
    missed = []
    _loaded["file"] = STATE_FILE
    with _lock:
        for item in _load():
            late = now.timestamp() - item["due"]
            if late < 0:
                _items.append(item)
            elif late <= LATE_RING_SECONDS:      # it fell during a restart or just before the PC came on: it still rings, a moment later
                item["due"] = now.timestamp() + LATE_RING_DELAY
                _items.append(item)
            elif item.get("repeat"):
                hh, mm = map(int, item["time"].split(":"))
                item["due"] = _next_on(item["repeat"], hh, mm, now).timestamp()
                _items.append(item)
                if late < 6 * 3600:
                    missed.append(item)
            else:
                missed.append(item)
        _items.sort(key=lambda i: i["due"])
    _changed()
    for item in _items:
        _note(item, "dimuat dari berkas")
    threading.Thread(target=_loop, daemon=True, name="alarms").start()
    recent = [m for m in missed if m["kind"] != "timer"]
    if recent:
        names = "; ".join(f"{m['label'] or 'alarm'} ({m['time'].replace(':', '.')})" for m in recent[:3])
        threading.Timer(8, _say, args=(f"Saat Digidaw mati ada pengingat yang terlewat, {T}: {names}.", "reminder")).start()


def snapshot() -> list[dict]:
    with _lock:
        return [{"id": i["id"], "kind": i["kind"], "label": i["label"] or ("Timer" if i["kind"] == "timer" else
                 "Alarm" if i["kind"] == "alarm" else "Pengingat"), "message": i["label"] or i["kind"],
                 "due": datetime.datetime.fromtimestamp(i["due"]).isoformat(timespec="seconds"),
                 "repeat": _repeat_text(i.get("repeat"))} for i in _items]


# ───────────────────────────── natural language (Indonesian) ─────────────────────────────

_NUM = rf"(?:\d+(?:[.,]\d+)?|{_NUM_WORDS})"


def parse_duration(text: str) -> float | None:
    """Seconds in '1 jam 30 menit', 'setengah jam', 'satu setengah jam', '90 detik', 'seperempat jam'."""
    t = text.lower()
    total, found = 0.0, False
    m = re.search(rf"({_NUM}) setengah jam", t)
    if m:
        total += (_number(m.group(1)) + 0.5) * 3600; found = True; t = t.replace(m.group(0), " ")
    if re.search(r"\bsetengah jam\b", t):
        total += 1800; found = True; t = re.sub(r"\bsetengah jam\b", " ", t)
    if re.search(r"\bseperempat jam\b", t):
        total += 900; found = True; t = re.sub(r"\bseperempat jam\b", " ", t)
    for pattern, factor in ((rf"({_NUM}) ?jam\b", 3600), (rf"({_NUM}) ?(?:menit|mnt)\b", 60),
                            (rf"({_NUM}) ?(?:detik|dtk)\b", 1)):
        m = re.search(pattern, t)
        if m:
            total += _number(m.group(1)) * factor; found = True
    return total if found and total > 0 else None


def parse_clock(text: str):
    """(hour, minute) from 'jam 6', 'jam 6 pagi', 'jam 06.30', 'pukul 19:15', 'jam setengah 7 malam',
    'jam 7 lewat 15', 'jam 8 kurang seperempat'. None if no time."""
    t = text.lower()
    m = None
    for cand in re.finditer(rf"(?:jam|pukul)\s+(setengah\s+)?(\d{{1,2}}|{_NUM_WORDS})(?:\s*[.:]\s*(\d{{2}}))?"
                            rf"(?:\s+(lewat|lebih|kurang)\s+(seperempat|{_NUM})(?:\s+menit)?)?"
                            r"(?:\s+(pagi|siang|sore|petang|malam|subuh|dini hari))?", t):
        before = t[:cand.start()].rstrip()
        if cand.group(0).startswith("jam") and re.search(rf"(?:{_NUM}|setengah|seperempat)$", before):
            continue            # "1 jam 5 menit" is a duration, not "at 5 o'clock"
        if re.match(r"\s*(?:menit|detik)\b", t[cand.end():]):
            continue
        m = cand
        break
    if not m:
        m2 = None
        for cand in re.finditer(r"\b(\d{1,2})[.:](\d{2})\b(?:\s+(pagi|siang|sore|petang|malam|subuh))?", t):
            if re.match(r"\s*(?:menit|detik|jam|mnt|dtk)\b", t[cand.end():]):
                continue           # "0.02 menit", "1.30 jam" are durations
            m2 = cand
            break
        if not m2:
            return None
        hour, minute, part = int(m2.group(1)), int(m2.group(2)), m2.group(3)
    else:
        hour = int(_number(m.group(2)))
        minute = int(m.group(3)) if m.group(3) else 0
        if m.group(1):                                   # "setengah 7" = 6:30
            hour, minute = hour - 1, 30
        if m.group(4):
            delta = 15 if m.group(5) == "seperempat" else int(_number(m.group(5)))
            if m.group(4) == "kurang":
                hour, minute = (hour - 1, 60 - delta) if minute == 0 else (hour, minute - delta)
            else:
                minute += delta
        part = m.group(6)
    if part in ("siang",) and hour < 11:
        hour += 12
    elif part in ("sore", "petang") and 1 <= hour < 12:
        hour += 12
    elif part == "malam":
        if hour == 12:
            hour = 0                        # "jam 12 malam" = 00:00 (midnight), not 12:00 noon
        elif 5 <= hour < 12:
            hour += 12                      # "setengah 6..12 malam" = 17:30..23:30; "setengah 1 / 1..4 malam" stay 00:30..04:xx
    elif part in ("pagi", "subuh", "dini hari") and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


def parse_repeat(text: str):
    t = text.lower()
    for alias, name in DAY_ALIASES.items():
        t = t.replace(alias, name)
    if re.search(r"(?:setiap|tiap) hari kerja|senin (?:sampai|hingga|-) jumat|weekday", t):
        return list(range(5))
    if re.search(r"(?:setiap|tiap) (?:akhir pekan|weekend|sabtu (?:dan|&) minggu)", t):
        return [5, 6]
    if re.search(r"(?:setiap|tiap) hari\b|tiap pagi|setiap pagi|setiap malam|tiap malam|daily", t):
        return list(range(7))
    m = re.search(r"(?:setiap|tiap) ((?:(?:hari )?(?:senin|selasa|rabu|kamis|jumat|sabtu|minggu)(?:,|\s+dan\s+|\s+)?)+)", t)
    if m:
        return sorted({DAYS.index(d) for d in re.findall(r"senin|selasa|rabu|kamis|jumat|sabtu|minggu", m.group(1))})
    return None


def _day_offset(text: str, hour: int, minute: int) -> datetime.datetime:
    now = datetime.datetime.now()
    t = text.lower()
    for alias, name in DAY_ALIASES.items():
        t = t.replace(alias, name)
    base = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    import agenda
    tomorrow = agenda.tomorrow_offset()               # (after midnight "besok" is the morning ahead)
    if re.search(r"\blusa\b", t):
        return base + datetime.timedelta(days=tomorrow + 1)
    if re.search(r"\bbesok\b", t):
        when = base + datetime.timedelta(days=tomorrow)
        return when if when > now else when + datetime.timedelta(days=1)
    m = re.search(r"(?:hari |pada )?(senin|selasa|rabu|kamis|jumat|sabtu|minggu)\b", t)
    if m and not re.search(r"setiap|tiap", t):
        return _next_on([DAYS.index(m.group(1))], hour, minute, now)
    return base if base > now else base + datetime.timedelta(days=1)


_FILLER = re.compile(r"\b(?:tolong|dong|ya|saya|aku|nanti|lagi|dalam|selama|setelah|sesudah|untuk|buat|agar|supaya|"
                     r"pada|di|jam|pukul|pagi|siang|sore|petang|malam|subuh|besok|lusa|hari ini|setiap|tiap|hari kerja|"
                     r"akhir pekan|ingatkan|ingetin|pengingat|alarm|timer|set|pasang|atur|bikin|buat|bangunkan|"
                     r"bangunin|kan|mengingatkan|setel|stel|tolong|setengah|seperempat|lewat|lebih|kurang|sekarang|hitung mundur)\b",
                     re.IGNORECASE)


def _label(text: str, *remove: str) -> str:
    t = text
    for r in remove:
        if r:
            t = t.replace(r, " ")
    m = re.search(r"\b(?:untuk|buat|agar|supaya|bahwa|kalau)\s+(.+)$", t, re.IGNORECASE)
    if m:
        body = m.group(1)
        body = re.sub(rf"\s+(?:dalam\s+|selama\s+|setelah\s+|sesudah\s+)?(?:{_NUM}\s+setengah\s+jam|{_NUM}\s*(?:jam|menit|detik)|(?:setengah|seperempat)\s+jam)(?:\s+lagi)?\s*$", " ", body, flags=re.IGNORECASE)
        body = re.sub(r"\s+(?:(?:besok|lusa|hari ini)\s+)?(?:jam|pukul)\s+(?:setengah\s+)?[\w.:]+(?:\s+(?:pagi|siang|sore|petang|malam|subuh))?\s*$", " ", body, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", " ", body).strip(" .,")
        if cleaned:
            return cleaned
    t = re.sub(rf"\b{_NUM}\s+setengah\s+jam\b", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(?:setiap|tiap)\s+(?:hari(?:\s+kerja)?|akhir pekan|pagi|malam)\b", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\bhari\s+(?=senin|selasa|rabu|kamis|jumat|sabtu|minggu)", " ", t, flags=re.IGNORECASE)
    t = re.sub(rf"\b{_NUM}\s*(?:jam|menit|detik)\b", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(?:setengah|seperempat)\s+jam\b", " ", t, flags=re.IGNORECASE)
    t = _FILLER.sub(" ", t)
    t = re.sub(r"\b(?:senin|selasa|rabu|kamis|jumat|sabtu|minggu|dan)\b", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\b\d{1,2}[.:]\d{2}\b|\b\d+\b", " ", t)
    return re.sub(r"\s+", " ", t).strip(" .,")


PART_OF_DAY_RE = re.compile(r"\b(?:pagi|siang|sore|petang|malam|subuh|dini hari|besok|lusa|senin|selasa|rabu|kamis|jumat|sabtu|minggu)\b")


def _nearest_hour(hour: int, minute: int, said: str, now: datetime.datetime | None = None) -> int:
    """"Setel pengingat jam 7" said at 17:15 is seven in the evening: the next time a clock shows 7. It became 07:00 the next morning, and
    the user said it again with "malam" (13 Nov, twice: "jam 07" then "jam 7 malam", "jam 10" then "jam 10 malam"). An alarm stays as
    said: that one is mostly for waking up."""
    if not 1 <= hour <= 11 or PART_OF_DAY_RE.search(said):
        return hour
    now = now or datetime.datetime.now()

    def ahead(h: int) -> float:
        when = now.replace(hour=h, minute=minute, second=0, microsecond=0)
        return ((when - now).total_seconds()) % 86400
    return hour + 12 if ahead(hour + 12) < ahead(hour) else hour


def handle(text: str) -> str | None:
    """Understand a timer / alarm / reminder sentence locally. None = not one of those."""
    t = text.lower().strip(" .!?")
    is_timer = re.search(r"\b(?:timer|hitung mundur|countdown)\b", t)
    is_alarm = re.search(r"\b(?:alarm|bangunkan|bangunin|weker)\b", t)
    is_reminder = re.search(r"\b(?:ingatkan|ingetin|pengingat|reminder)\b", t)
    if not (is_timer or is_alarm or is_reminder):
        return None
    if re.search(r"\b(?:batalkan|hapus|matikan semua|stop semua|cancel)\b", t) or \
            re.search(r"\b(?:apa saja|daftar|sisa waktu|berapa lama lagi|kapan)\b", t):
        return None                                   # handled by cancel / list routes
    repeat = parse_repeat(t)
    clock = parse_clock(t)
    duration = None if clock else parse_duration(t)
    if is_timer and duration:
        label = _label(text)
        return set_timer(duration / 60, label)
    if clock and is_alarm and not is_reminder and not is_timer:
        many = _many_clocks(t)
        if len(many) > 1:
            return _set_alarms(many, _label(text), repeat, t)
    if clock:
        hour, minute = clock
        if is_reminder and not is_alarm and not is_timer and not repeat:
            hour = _nearest_hour(hour, minute, t)
        if is_alarm or (is_timer and not is_reminder):
            return _set_alarm(f"{hour:02d}:{minute:02d}", _label(text), repeat_days=repeat, when_text=t)
        return _reminder_at(hour, minute, _label(text), t, repeat)
    if duration:
        label = _label(text)
        if is_alarm:
            return set_timer(duration / 60, label, kind="alarm")
        return set_timer(duration / 60, label, kind="reminder")
    return None


_PART_OF_DAY = r"pagi|siang|sore|petang|malam|subuh|dini hari"


def _many_clocks(t: str) -> list[tuple[int, int]]:
    """"alarm jam 6 pagi dan 7 pagi", "alarm jam 5, 6 dan jam 7": every clock time, in order (23.24 on 18 Nov only 06.00 was set). A part of
    the day said once counts for the times without one ("jam 6 dan 7 pagi"). [] unless every piece is a clock time: "alarm jam 6 dan matikan
    lampu" is one alarm and another command."""
    m = re.search(r"\b(?:jam|pukul)\s+(.+)$", t)
    if not m:
        return []
    pieces = [p for p in re.split(r"\s*(?:,|\bdan\b|\bsama\b|&)\s*(?:(?:jam|pukul)\s+)?", m[1]) if p]
    if len(pieces) < 2:
        return []
    said_part = next((p[0] for p in (re.search(rf"\b(?:{_PART_OF_DAY})\b", piece) for piece in pieces) if p), "")
    clocks = []
    for piece in pieces:
        piece = re.sub(r"\s+(?:ya|dong|saja|aja|besok)$", "", piece.strip())
        if len(piece.split()) > 5 or not re.match(rf"(?:setengah\s+)?(?:\d|{_NUM_WORDS})", piece):
            return []
        part = "" if re.search(rf"\b(?:{_PART_OF_DAY})\b", piece) else f" {said_part}" if said_part else ""
        clock = parse_clock(f"jam {piece}{part}")
        if not clock:
            return []
        clocks.append(clock)
    return list(dict.fromkeys(clocks))


def _set_alarms(clocks: list[tuple[int, int]], label: str, repeat, when_text: str) -> str:
    items = [add("alarm", label, _next_on(repeat, h, mm, datetime.datetime.now()) if repeat else _day_offset(when_text, h, mm), repeat=repeat)
             for h, mm in clocks]
    names = [f"{h:02d}.{mm:02d}" for h, mm in clocks]
    joined = ", ".join(names[:-1]) + " dan " + names[-1]
    first = min(items, key=lambda i: i["due"])
    rep = f" {_repeat_text(repeat)}" if repeat else ""
    return (f"Alarm {joined}{rep} diset, {T}. Yang pertama berbunyi {_when_text(first['due'])}, "
            f"{_fmt_left(first['due'] - time.time())} lagi.") + _awake_note(first)


# ───────────────────────────── skills ─────────────────────────────

def set_timer(minutes: float, label: str = "", kind: str = "timer", message: str = "") -> str:
    """Countdown timer: 'timer 10 menit', 'timer 1 jam 30 menit untuk masak'. minutes may be fractional
    (0.5 = 30 seconds). label = what it's for (optional)."""
    label = label or message
    minutes = float(minutes)
    if minutes <= 0:
        return f"Durasi timer harus lebih dari nol, {T}."
    due = datetime.datetime.now() + datetime.timedelta(minutes=minutes)
    item = add(kind if kind in ("timer", "alarm", "reminder") else "timer", label, due)
    what = {"timer": "Timer", "alarm": "Alarm", "reminder": "Pengingat"}[item["kind"]]
    extra = f" untuk {label}" if label else ""
    return f"{what} {_fmt_left(minutes * 60)}{extra} diset, berbunyi {_when_text(item['due'])}, {T}."


def set_alarm(time_hhmm: str, label: str = "", repeat: str = "") -> str:
    """Alarm at a clock time (24h 'HH:MM'): 'alarm jam 6 pagi', 'bangunkan saya jam 5.30'. repeat:
    '' (once), 'setiap hari', 'hari kerja', 'akhir pekan', or day names ('senin kamis'). label = optional note."""
    return _set_alarm(time_hhmm, label, repeat)


def _set_alarm(time_hhmm: str, label: str = "", repeat: str = "", repeat_days: list | None = None,
               when_text: str = "") -> str:
    m = re.match(r"^\s*(\d{1,2})[:.](\d{2})\s*$", time_hhmm or "")
    if not m:
        return f"Format jam alarm harus HH:MM, {T}."
    hour, minute = int(m.group(1)), int(m.group(2))
    days = repeat_days if repeat_days is not None else (parse_repeat("setiap " + repeat) if repeat else None)
    if days:
        due = _next_on(days, hour, minute, datetime.datetime.now())
    else:
        due = _day_offset(when_text, hour, minute)
    item = add("alarm", label, due, repeat=days)
    rep = f" {_repeat_text(days)}" if days else ""
    left = _fmt_left(item["due"] - time.time())
    return (f"Alarm {hour:02d}.{minute:02d}{rep}{' untuk ' + label if label else ''} diset, {T}. "
            f"Berbunyi {_when_text(item['due'])}, {left} lagi.") + _awake_note(item)


_awake_told = {"day": ""}


def _awake_note(item: dict) -> str:
    """A laptop asleep can't ring: said once a day when an alarm is an hour or more away."""
    import datetime as _dt
    today = _dt.date.today().isoformat()
    if item["due"] - time.time() < 3600 or _awake_told["day"] == today or not _on_battery_device():
        return ""
    _awake_told["day"] = today
    import persona
    if not persona.once("alarm_needs_laptop_awake", days=7):       # (once a week is enough: it was said with the first alarm of every day)
        return ""
    return " Biarkan laptop tetap menyala ya; kalau laptopnya tidur, alarm tidak bisa berbunyi."


def _on_battery_device() -> bool:
    try:
        import psutil
        return psutil.sensors_battery() is not None
    except Exception:
        return False


def _reminder_at(hour: int, minute: int, label: str, text: str, repeat=None) -> str:
    due = _next_on(repeat, hour, minute, datetime.datetime.now()) if repeat else _day_offset(text, hour, minute)
    item = add("reminder", label or "pengingat", due, repeat=repeat)
    rep = f" {_repeat_text(repeat)}" if repeat else ""
    return f"Saya ingatkan '{item['label']}' {_when_text(item['due'])}{rep}, {T}."      # ("Baik. Pukul 20.00 ...": the "Baik" said nothing)


def set_reminder_at(time_hhmm: str, message: str, date: str = "") -> str:
    """Reminder at a clock time (24h 'HH:MM') with a message; date: '' (next occurrence), 'besok',
    'lusa', a day name, or 'setiap hari'. Use for 'ingatkan saya jam 7 malam untuk telepon ibu'."""
    m = re.match(r"^\s*(\d{1,2})[:.](\d{2})\s*$", time_hhmm or "")
    if not m:
        return f"Format waktu harus HH:MM, {T}."
    if date and not parse_repeat(date):
        # a calendar date ("2026-10-30", "30 oktober") is an agenda event; this module only knows besok / lusa / day
        # names and used to put such a reminder on TOMORROW
        import agenda
        try:
            day = datetime.date.fromisoformat(date.strip())
        except ValueError:
            day, _ = agenda.parse_date(date.lower())
        if day and (day - datetime.date.today()).days > 2:
            return agenda.add_event(message, day.isoformat(), f"{int(m.group(1)):02d}:{m.group(2)}", remind_days_before=0)
    return _reminder_at(int(m.group(1)), int(m.group(2)), message, date, parse_repeat(date) if date else None)


def extend_timer(minutes: float) -> str:
    """Add time to the timer running now ('tambah 5 menit', 'tambah timernya 5 menit'); the one ending first if there are several."""
    seconds = float(minutes) * 60
    with _lock:
        running = [i for i in _items if i["kind"] == "timer"]
        if not running:
            return f"Tidak ada timer yang sedang jalan, {T}."
        item = min(running, key=lambda i: i["due"])
        item["due"] += seconds
        item["time"] = datetime.datetime.fromtimestamp(item["due"]).strftime("%H:%M")
        _items.sort(key=lambda i: i["due"])
        left = item["due"] - time.time()
    _changed()
    return f"Timer ditambah, sekarang sisa {_fmt_left(left + 1)}, {T}."      # (a second has gone by while saying it)


def list_timers() -> str:
    """List active timers, alarms and reminders with their remaining time ('timer apa saja', 'alarm saya')."""
    with _lock:
        items = [i for i in _items if i["kind"] != "action"] + [i for i in _items if i["kind"] == "action"]
    if not items:
        return f"Tidak ada timer atau alarm yang aktif, {T}."
    parts = []
    for i in items[:8]:
        name = {"timer": "Timer", "alarm": "Alarm", "reminder": "Pengingat", "action": ""}[i["kind"]]
        label = "" if (i.get("label") or "").strip().lower() in (name.lower(), "pengingat", "alarm", "timer") else i.get("label") or ""
        what = f"{name} {label}".strip() if i["kind"] != "action" else i["label"]     # (a reminder without words is labelled "pengingat": "Pengingat pengingat", 10 Nov)
        if i["kind"] == "timer":
            parts.append(f"{what}: sisa {_fmt_left(i['due'] - time.time())}")
        else:
            parts.append(f"{what} {_when_text(i['due'])}{' ' + _repeat_text(i['repeat']) if i.get('repeat') else ''}")
    return "; ".join(parts) + f", {T}."


_pending_cancel: dict = {}
CANCEL_CHOICE_SECONDS = 35


def _alarm_item_desc(i: dict) -> str:
    kind_label = {"timer": "Timer", "alarm": "Alarm", "reminder": "Pengingat", "action": "Jadwal"}.get(i["kind"], i["kind"])
    lbl = f" {i['label']}" if i.get("label") and i["label"].strip().lower() != kind_label.lower() else ""
    if i["kind"] == "timer":
        return f"{kind_label}{lbl} (sisa {_fmt_left(max(0, i['due'] - time.time()))})"
    return f"{kind_label}{lbl} ({i['time'].replace(':', '.')})"


def _cancel_selected(chosen: list[dict]) -> str:
    removed = []
    with _lock:
        for i in chosen:
            if i in _items:
                _items.remove(i)
                removed.append(i)
    if not removed:
        return f"Timer atau alarm tersebut sudah tidak aktif, {T}."
    _changed()
    for i in removed:
        _note(i, "dibatalkan lewat perintah")
    names = ", ".join((i["label"] or i["kind"]) + (f" ({i['time'].replace(':', '.')})" if i["kind"] == "alarm" else "")
                      for i in removed[:3])
    return f"{len(removed)} dibatalkan: {names}, {T}."


def cancel_timers(keyword: str = "") -> str:
    """Cancel timers / alarms / reminders: keyword matches the label, the time ('06.00') or the kind
    ('alarm', 'timer'); empty = all ('batalkan semua timer', 'hapus alarm jam 6')."""
    raw_key = keyword.lower().strip()
    has_all_word = bool(re.search(r"\b(?:semua|semuanya|seluruh|all)\b", raw_key))
    try:
        import system_control as sc
        if sc._command_has_all():
            has_all_word = True
    except Exception:
        pass
    explicit_all = raw_key in ("", "semua", "semuanya", "all") or has_all_word
    key = re.sub(r"\b(?:semua|semuanya|seluruh|all)\b", "", raw_key).strip()
    # "matikan timer hari ini" looked for one called "hari ini" (13 Nov): a day says which ones, it is no name
    day = None
    spoken_day = re.search(r"\b(?:(?:untuk |yang |di )?hari ini|(?:untuk |yang )?besok|malam ini|nanti malam)\b", key)
    if spoken_day:
        today = datetime.date.today()
        day = today + datetime.timedelta(days=1) if "besok" in spoken_day[0] else today
        key = re.sub(r"\s+", " ", key.replace(spoken_day[0], " ")).strip()
    clock = parse_clock(key) if key else None
    kind_words = {"timer": "timer", "alarm": "alarm", "pengingat": "reminder", "reminder": "reminder"}
    key_parts = [p for p in re.split(r"\s*(?:,|\bdan\b|\bserta\b|\bsama\b|\batau\b)\s*", key) if p]
    wanted_kinds = {kind_words[p] for p in key_parts} if key_parts and all(p in kind_words for p in key_parts) else set()
    with _lock:
        def matches(i):
            if day and datetime.date.fromtimestamp(i["due"]) != day:
                return False
            if not key or key in ("semua", "semuanya", "all"):
                return True
            if clock and i["time"] == f"{clock[0]:02d}:{clock[1]:02d}":
                return True
            if wanted_kinds:
                return i["kind"] in wanted_kinds
            return bool(i["label"]) and (key in i["label"].lower() or i["label"].lower() in key)
        targets = [i for i in _items if matches(i)]
    if len(targets) > 1 and not explicit_all:
        _pending_cancel.clear()
        _pending_cancel.update(items=list(targets), at=time.time())
        choices = ", ".join(f"{idx}. {_alarm_item_desc(i)}" for idx, i in enumerate(targets[:5], 1))
        return f"Ada {len(targets)} timer/alarm yang cocok, {T}: {choices}. Mau batalkan yang mana, atau semuanya?"
    if targets:
        _pending_cancel.clear()
        return _cancel_selected(targets)
    if _ringing and (raw_key in ("", "semua", "semuanya", "all") or wanted_kinds):
        return stop_alarm()
    if key in ("", "semua", "semuanya", "all") or wanted_kinds:
        if wanted_kinds:
            what = " dan ".join(lbl for k, lbl in (("reminder", "pengingat"), ("alarm", "alarm"), ("timer", "timer")) if k in wanted_kinds)
        else:
            what = "timer atau alarm"
        if wanted_kinds:
            with _lock:
                others = [i for i in _items if i.get("kind") in ("timer", "alarm", "reminder")]
            if others:
                _pending_cancel.clear()
                _pending_cancel.update(items=list(others), at=time.time())
                if len(others) == 1:
                    return f"Tidak ada {what} yang sedang berjalan, {T}, tetapi ada {_alarm_item_desc(others[0])}. Mau dibatalkan?"
                shown = ", ".join(f"{idx}. {_alarm_item_desc(i)}" for idx, i in enumerate(others[:5], 1))
                return f"Tidak ada {what} yang sedang berjalan, {T}, tetapi ada {shown}. Mau batalkan yang mana, atau semuanya?"
        return f"Tidak ada {what} yang sedang berjalan, {T}."
    return f"Tidak ada timer atau alarm yang cocok dengan '{keyword}', {T}."


def answer_which_alarm(cmd: str) -> str | None:
    """Handle user's reply to 'Ada N timer/alarm yang cocok... Mau batalkan yang mana, atau semuanya?'."""
    if not _pending_cancel:
        return None
    if time.time() - _pending_cancel.get("at", 0) > CANCEL_CHOICE_SECONDS:
        _pending_cancel.clear()
        return None
    t = cmd.lower().strip(" .,!?")
    items = _pending_cancel.get("items") or []
    if not items:
        _pending_cancel.clear()
        return None
    if re.fullmatch(r"(?:batal|gak jadi|nggak jadi|tidak jadi|jangan|biarkan(?: saja)?|tidak|nggak|enggak|gak)", t):
        _pending_cancel.clear()
        return f"Baik, {T}, tidak jadi dibatalkan."
    if len(items) == 1 and re.fullmatch(r"(?:ya|iya|iyah|yap|boleh|oke|ok|silakan|batalkan|matikan|hapus)(?: (?:saja|aja|itu|dong|ya))*", t):
        _pending_cancel.clear()
        return _cancel_selected(items)
    if re.fullmatch(r"(?:batalkan |hapus |matikan )?(?:semua|semuanya|keduanya|seluruhnya|semua saja|semuanya saja)", t):
        _pending_cancel.clear()
        return _cancel_selected(items)
    idx = None
    try:
        import window_manager
        if hasattr(window_manager, "parse_choice_index"):
            idx = window_manager.parse_choice_index(t, len(items))
    except Exception:
        pass
    if idx is not None:
        _pending_cancel.clear()
        return _cancel_selected([items[idx]])
    clock = parse_clock(t)
    if clock:
        by_clock = [i for i in items if i.get("time") == f"{clock[0]:02d}:{clock[1]:02d}"]
        if by_clock:
            _pending_cancel.clear()
            return _cancel_selected(by_clock)
    cleaned = re.sub(r"^(?:yang|tolong|coba|batalkan|hapus|matikan|alarm|timer|pengingat)\s+", "", t).strip()
    if cleaned:
        by_label = [i for i in items if (i.get("label") and (cleaned in i["label"].lower() or i["label"].lower() in cleaned))
                    or cleaned == i.get("kind")]
        if by_label:
            _pending_cancel.clear()
            return _cancel_selected(by_label)
    _pending_cancel.clear()
    return None


UNDO_SECONDS = 120


def just_added() -> bool:
    """Was a timer, alarm or reminder set a moment ago? ("batal" right after one means that one.)"""
    with _lock:
        return any(i["kind"] != "action" and time.time() - i.get("created", 0) < UNDO_SECONDS for i in _items)


def undo_last_alarm() -> str:
    """Cancel only the timer, alarm or reminder that was just set ('batal' right after setting one); the others stay."""
    with _lock:
        recent = [i for i in _items if i["kind"] != "action" and time.time() - i.get("created", 0) < UNDO_SECONDS]
        if not recent:
            return f"Tidak ada timer atau alarm yang baru dipasang, {T}."
        item = max(recent, key=lambda i: i["created"])
        _items.remove(item)
    _changed()
    _note(item, "dibatalkan lewat perintah (urungkan)")
    what = item["label"] or {"timer": "timer", "alarm": "alarm", "reminder": "pengingat"}.get(item["kind"], "timer")
    return f"Baik, {T}, {what} tadi dibatalkan."


def stop_alarm() -> str:
    """Stop the alarm / timer that is ringing ('stop', 'matikan alarm', 'oke sudah bangun')."""
    if not _ringing:
        return f"Tidak ada alarm yang sedang berbunyi, {T}."
    _stop_ring.set()
    return f"Alarm dimatikan, {T}."


def snooze_alarm(minutes: float = 5) -> str:
    """Snooze the ringing alarm ('tunda 5 menit', 'snooze', 'nanti dulu')."""
    item = _ringing
    if not item:
        return f"Tidak ada alarm yang sedang berbunyi, {T}."
    _stop_ring.set()
    if item.get("test"):
        return f"Uji alarm selesai, {T}."
    minutes = float(minutes or config.ALARM_SNOOZE_MINUTES)
    due = datetime.datetime.now() + datetime.timedelta(minutes=minutes)
    add(item["kind"] if item["kind"] != "timer" else "reminder", item["label"] or "alarm", due)
    return f"Alarm ditunda {minutes:g} menit, berbunyi lagi pukul {due:%H.%M}, {T}."


AI_TOOLS = [alarm_sounds.song_as_alarm, extend_timer, undo_last_alarm, set_timer, set_alarm, set_reminder_at, list_timers, cancel_timers, stop_alarm, snooze_alarm, test_alarm, sound_settings, set_alarm_full_volume]
