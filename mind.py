"""
What Digidaw has noticed about how its user lives with it, and what it does with that: the thing an assistant who knows you does
and a machine doesn't.

Every skill that runs is noted with its time (only what kind of thing it was: which app, which colour, never the words of a message
or a search). From those notes two kinds of habit are read:

- by the clock: "around eight in the evening the lamp is red" (on at least HABIT_MIN_DAYS of the last two weeks, and on half of the
  days Digidaw was in use at that hour);
- by what came before: "after the bluetooth is connected the music is resumed" (at least CHAIN_MIN times, half of the times).

Nothing is ever said out of the blue. When the user has just given a command, and a habit says what probably comes next, Digidaw
offers it in one short question after its answer ("Lampunya mau merah seperti biasa, Tuan?"). "Ya" does it. A "tidak" puts that offer
to sleep for a week, a second one for a month. Accepted ACCEPTS_TO_AUTO times in a row, it is done without asking from then on
(said in a few words, and "jangan otomatis" or undoing it ends that). At most one offer in SUGGEST_GAP, SUGGEST_PER_DAY a day.

Measured on the log of 5-16 Nov before this was written: the lamp set red on 9 of 12 evenings between 20 and 22, "santai" on 8 of 12
afternoons; 79% of health syncs followed by the question about sleep; Discord moved to workspace 1 after every time it was opened.
The notes (data/mind/, private like the health data) are seeded once from the log that already exists.
"""
import ast
import collections
import datetime
import json
import random
import re
import threading
import time
from pathlib import Path

import config
import diag
import storage

T = config.USER_TITLE
DIR = config.STATE_DIR / "data" / "mind"
HISTORY = DIR / "history.jsonl"
STATE = DIR / "state.json"
KEEP_DAYS = 60
LOOK_BACK_DAYS = 14
HABIT_WINDOW = 75 * 60            # either side of now
HABIT_MIN_DAYS = 4
HABIT_SHARE = 0.5
OFFER_MIN_DAYS = 5                # a habit of the clock is offered only when it is this strong...
OFFER_SHARE = 0.7
SETTLING_IN = 10 * 60             # ...and only while the user is settling in: this long after coming back or switching on
CHAIN_SECONDS = 120
CHAIN_MIN = 4
CHAIN_MIN_DAYS = 3
CHAIN_SHARE = 0.5
DONE_LATELY = 3 * 3600            # a thing of the same kind was done this recently: nothing is offered about it
SUGGEST_GAP = 45 * 60
SUGGEST_PER_DAY = 4
SNOOZE_DAYS = (7, 30)             # after the first "tidak", after any further one
RIVAL_SHARE = 0.75                # another habit of the same kind this close to the best one: neither is offered
IGNORED_DAYS = 2                  # an offer nobody answered rests this long
ACCEPTS_TO_AUTO = 3
UNDONE_WITHIN = 180               # an automatic action changed back this soon was unwanted
UNDO_SECONDS = 600                # ...or taken back with "kembalikan" within this long

# The only arguments ever kept: what kind of thing it was. Words the user wrote or said (messages, notes, searches, songs) are not.
KEPT_ARGS = {"lamp_color": ("color",), "lamp_scene": ("scene",), "lamp_power": ("on",), "lamp_brightness": ("percent",),
             "open_application": ("name",), "close_application": ("name",), "focus_window": ("name",), "open_website": ("site",),
             "media_control": ("action",), "bluetooth": ("action", "device"), "fan_speed": ("percent", "auto"),
             "run_protocol": ("name",), "set_volume": ("level",), "set_brightness": ("level",), "switch_workspace": ("workspace",),
             "move_to_workspace": ("name", "workspace"), "open_on_workspace": ("name", "workspace"), "do_not_disturb": ("on",),
             "screen_power": ("on",), "power_mode": ("mode",)}
FAMILY = {"lamp_color": "lamp", "lamp_scene": "lamp", "lamp_power": "lamp", "lamp_brightness": "lamp", "media_control": "media",
          "play_youtube": "media", "play_favourite": "media", "bluetooth": "bluetooth", "fan_speed": "fan", "run_protocol": "protocol",
          "get_sleep_info": "sleep", "move_to_workspace": "place", "open_on_workspace": "place"}

LAMP_LOOKS = ("lamp_color", "lamp_scene", "lamp_power")     # what changes how the lamp looks (its brightness alone doesn't)
RUN = None                         # set by brain: (tool, args) -> the skill's answer
_lock = threading.RLock()
_events: list[dict] = []           # {"at", "tool", "args", "key", "turn", "by"}; oldest first
_loaded = False
_turn = 0
_by = "user"                       # who runs the skills right now: "user", or "mind" while an offer is carried out
_state: dict = {}
_last_auto: dict = {}              # the automatic action done last: {"id", "key", "family", "at"}


# ───────────────────────────── what is kept ─────────────────────────────

def key_of(tool: str, args: dict) -> str:
    """What kind of thing was done, as one word: "lamp_color:merah", "open_application:terminal", "media_control:play"."""
    kept = KEPT_ARGS.get(tool)
    if not kept:
        return tool
    parts = [tool]
    for name in kept:
        value = args.get(name)
        if value is None or value == "" or value is False and name == "auto":
            continue
        if isinstance(value, bool):
            value = "on" if value else "off"
        value = re.sub(r"\s+", " ", str(value).lower().strip())
        if tool == "bluetooth" and name == "device":
            continue                                   # (how the device was heard changes every time: "re", "real", "realme")
        parts.append(value)
    return ":".join(parts)


def _kept(tool: str, args: dict) -> dict:
    return {name: args[name] for name in KEPT_ARGS.get(tool, ()) if args.get(name) not in (None, "")}


FAILED = re.compile(r"tidak ditemukan|tidak ada|gagal|belum terpasang|tidak dikenal|error|tidak bisa|tidak merespons|MENUNGGU_KONFIRMASI", re.IGNORECASE)


_REAL_DIR = DIR


def _under_test() -> bool:
    """The tests run skills through the same door as the user: without this, a test run read the real notes and wrote its own
    made-up commands into them (32 lines on 16 Nov, taken out again). In a test the notes live in a folder of its own, or nowhere."""
    import os
    return DIR == _REAL_DIR and os.environ.get("SDL_AUDIODRIVER") == "dummy"


def _load():
    global _loaded, _state
    if _loaded:
        return
    with _lock:
        if _loaded:
            return
        _loaded = True
        if _under_test():
            _state = {"offers": {}}
            return
        _state = storage.load_json(STATE, {}) or {}
        _state.setdefault("offers", {})
        if not HISTORY.exists():
            try:
                seeded = seed_from_logs()
                if seeded:
                    print(f"[kebiasaan] {seeded} catatan awal dibaca dari log yang sudah ada")
            except Exception as e:
                diag.warn_once("mind.seed", "catatan kebiasaan tidak bisa diawali dari log", e)
        try:
            cutoff = time.time() - KEEP_DAYS * 86400
            for line in HISTORY.read_text(encoding="utf-8").splitlines() if HISTORY.exists() else []:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("at", 0) >= cutoff:
                    _events.append(event)
            _events.sort(key=lambda e: e["at"])
        except OSError as e:
            diag.warn_once("mind.load", "catatan kebiasaan tidak terbaca", e)


def _append(events: list[dict]):
    try:
        DIR.mkdir(parents=True, exist_ok=True)
        with open(HISTORY, "a", encoding="utf-8") as f:
            for event in events:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        HISTORY.chmod(0o600)
    except OSError as e:
        diag.warn_once("mind.append", "catatan kebiasaan tidak bisa ditulis", e)


def _save_state():
    if _under_test():
        return
    try:
        DIR.mkdir(parents=True, exist_ok=True)
        storage.save_json(STATE, _state, mode=0o600)
    except OSError as e:
        diag.warn_once("mind.state", "keadaan kebiasaan tidak bisa disimpan", e)


def begin_turn():
    """A new command starts (brain): skills run by one command belong together and are no habit of each other."""
    global _turn
    _turn += 1


def _expand(tool: str, args: dict) -> list[tuple[str, dict]]:
    """'open_many(names=[\"terminal\", \"discord\"])' is the user opening each of those: keep each one so habits of
    opening an app ('buka discord' -> move to workspace 1) work the same when two are opened together."""
    if tool == "open_many":
        names = (args or {}).get("names") or []
        if isinstance(names, list) and names:
            try:
                import system_control as sc
                return [("open_website", {"site": str(n)}) if sc._match_key(str(n), sc.WEBSITES)
                        else ("open_application", {"name": str(n)}) for n in names if str(n).strip()]
            except Exception:
                return [("open_application", {"name": str(n)}) for n in names if str(n).strip()]
    return [(tool, args or {})]


def record(tool: str, args: dict, result: str, at: float | None = None):
    """Called for every skill that ran. What failed, or only asked for a "ya", is no habit."""
    if not getattr(config, "MIND", True) or FAILED.search(str(result)[:200]) or _under_test():
        return
    _load()
    at = at or time.time()
    # (what Digidaw does on an accepted offer, or by itself, counts as following the command before it, and keeps the habit alive:
    # otherwise a habit it took over would fade from the notes, and with it the offer)
    added = []
    with _lock:
        for sub_tool, sub_args in _expand(tool, args or {}):
            event = {"at": round(at, 1), "tool": sub_tool, "key": key_of(sub_tool, sub_args), "args": _kept(sub_tool, sub_args),
                     "turn": _turn if _by == "user" else f"{_turn}m", "by": _by}
            _events.append(event)
            added.append(event)
            family = FAMILY.get(sub_tool)
            # an automatic action changed back at once (another colour, the lamp off again) wasn't wanted
            if _by == "user" and _last_auto and family and family == _last_auto.get("family") and event["key"] != _last_auto.get("key") \
                    and at - _last_auto.get("at", 0) <= UNDONE_WITHIN:
                _unwanted(_last_auto["id"])
            # implicit confirmation: user manually ran the exact action that was offered & ignored within the last 2 minutes
            if _by == "user":
                for oid, kept in list((_state.get("offers") or {}).items()):
                    target_key = oid.split(">", 1)[1] if ">" in oid else ""
                    if target_key == event["key"] and 0 <= at - kept.get("ignored_at", 0.0) <= 120:
                        kept.update(yes=kept.get("yes", 0) + 1, streak=kept.get("streak", 0) + 1, snooze_until=0.0, ignored_at=0.0)
                        if not kept.get("auto") and kept["streak"] >= ACCEPTS_TO_AUTO and OFFERS.get(sub_tool, (None, None, None, False))[3]:
                            kept["auto"] = True
                        _save_state()
    _append(added)


def pop_last_turn(turn):
    """Remove the events of `turn` when that command was a wrong guess immediately undone ('layarnya' after 'terlalu terang')."""
    if not turn:
        return False
    with _lock:
        before = len(_events)
        _events[:] = [e for e in _events if e.get("turn") != turn]
        return len(_events) < before


# ───────────────────────────── seeding from the log ─────────────────────────────

def _parse_kw_args(raw: str) -> dict:
    """Safely parse logged keyword arguments (e.g. \"name='Discord', workspace='1'\") without eval()."""
    if not raw or not raw.strip():
        return {}
    try:
        tree = ast.parse(f"_f({raw})", mode="eval")
        if isinstance(tree.body, ast.Call):
            if not tree.body.keywords and len(tree.body.args) == 1:
                val = ast.literal_eval(tree.body.args[0])
                return val if isinstance(val, dict) else {}
            out = {}
            for kw in tree.body.keywords:
                if kw.arg is not None:
                    out[kw.arg] = ast.literal_eval(kw.value)
            return out
    except Exception:
        pass
    return {}


def _log_events(text: str) -> list[dict]:
    """The skills in Digidaw's own log with their real dates (the lines carry only the time: the day comes from the start lines, the
    date stamps of "diproses dalam", and midnight passing)."""
    day, last_secs, turn, found = None, None, 0, []
    for line in text.split("\n"):
        started = re.search(r"Digidaw start (\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)", line)
        if started:
            day = datetime.date(int(started[1]), int(started[2]), int(started[3]))
            last_secs = int(started[4]) * 3600 + int(started[5]) * 60 + int(started[6])
            continue
        clock = re.match(r"^(\d\d):(\d\d):(\d\d) ", line)
        if not clock or day is None:
            continue
        secs = int(clock[1]) * 3600 + int(clock[2]) * 60 + int(clock[3])
        stamp = re.search(r"· (\d\d)-(\d\d) \d\d:\d\d:\d\d", line)
        if stamp:
            try:
                day = datetime.date(day.year, int(stamp[2]), int(stamp[1]))
            except ValueError:
                pass
        elif last_secs is not None and secs < last_secs - 3600:
            day += datetime.timedelta(days=1)
        last_secs = secs
        body = line[9:]
        if body.startswith(("Anda:", "You (")):
            turn += 1
            continue
        call = re.match(r"^  ⚙ (\w+)\((.*)\)\s*$", body)
        if not call:
            continue
        args = _parse_kw_args(call[2]) if call[2] else {}
        at = datetime.datetime.combine(day, datetime.time(int(clock[1]), int(clock[2]), int(clock[3]))).timestamp()
        for sub_tool, sub_args in _expand(call[1], args):
            found.append({"at": at, "tool": sub_tool, "key": key_of(sub_tool, sub_args), "args": _kept(sub_tool, sub_args), "turn": -turn, "by": "user"})
    return found


def seed_from_logs() -> int:
    """Start the notes from what the log already holds; returns how many."""
    events: list[dict] = []
    for name in ("digidaw.log.old", "digidaw.log"):
        path = Path(config.LOG_DIR) / name
        try:
            events += _log_events(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    events.sort(key=lambda e: e["at"])
    cutoff = time.time() - KEEP_DAYS * 86400
    events = [e for e in events if e["at"] >= cutoff]
    if events:
        _append(events)
    return len(events)


# ───────────────────────────── reading habits ─────────────────────────────

def _seconds_of_day(at: float) -> int:
    t = time.localtime(at)
    return t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec


def _near(at: float, now: float, window: float = HABIT_WINDOW) -> bool:
    """Is the time of day of `at` within `window` of the time of day of `now`?"""
    apart = abs(_seconds_of_day(at) - _seconds_of_day(now))
    return min(apart, 86400 - apart) <= window


def _day(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(at))


def _past(now: float) -> list[dict]:
    """The user's own skills of the days before today, as far back as habits are read from."""
    today, since = _day(now), now - LOOK_BACK_DAYS * 86400
    with _lock:
        return [e for e in _events if since <= e["at"] < now and _day(e["at"]) != today]


def clock_habits(now: float | None = None) -> list[dict]:
    """What is usually done around this time of day: [{"key", "tool", "args", "days", "of", "share"}], strongest first."""
    _load()
    now = now or time.time()
    past = [e for e in _past(now) if _near(e["at"], now)]
    active = {_day(e["at"]) for e in past}
    by_key: dict[str, dict] = {}
    for event in past:
        entry = by_key.setdefault(event["key"], {"key": event["key"], "tool": event["tool"], "args": event["args"], "on": set()})
        entry["on"].add(_day(event["at"]))
        entry["args"] = event["args"]                # (the latest way it was asked)
    habits = []
    for entry in by_key.values():
        days = len(entry["on"])
        if days >= HABIT_MIN_DAYS and days >= HABIT_SHARE * len(active):
            habits.append({"key": entry["key"], "tool": entry["tool"], "args": entry["args"], "days": days, "of": len(active),
                           "share": days / max(1, len(active))})
    return sorted(habits, key=lambda h: (-h["share"], -h["days"]))


def chain_habits(after_key: str, now: float | None = None) -> list[dict]:
    """What usually follows this within CHAIN_SECONDS (in another command): [{"key", "tool", "args", "times", "of", "share"}]."""
    _load()
    now = now or time.time()
    since = now - LOOK_BACK_DAYS * 86400
    with _lock:
        events = [e for e in _events if since <= e["at"] < now]
    firsts = [i for i, e in enumerate(events) if e["key"] == after_key and e.get("by", "user") == "user"
              and not (i + 1 < len(events) and events[i + 1]["key"] == after_key and events[i + 1]["at"] - e["at"] <= CHAIN_SECONDS)]
    if len(firsts) < CHAIN_MIN:
        return []
    followed: dict[str, dict] = {}
    for i in firsts:
        seen, turns = set(), set()
        for later in events[i + 1:i + 8]:
            if later["at"] - events[i]["at"] > CHAIN_SECONDS or later["key"] == after_key:
                break
            if later["turn"] == events[i]["turn"]:
                continue
            turns.add(later["turn"])
            if len(turns) > 2:
                break
            if later["key"] in seen:
                continue
            seen.add(later["key"])
            entry = followed.setdefault(later["key"], {"key": later["key"], "tool": later["tool"], "args": later["args"], "times": 0, "on": set()})
            entry["times"] += 1
            entry["on"].add(_day(later["at"]))
            entry["args"] = later["args"]
    chains = [{"key": e["key"], "tool": e["tool"], "args": e["args"], "times": e["times"], "of": len(firsts), "share": e["times"] / len(firsts)}
              for e in followed.values() if e["times"] >= CHAIN_MIN and len(e["on"]) >= CHAIN_MIN_DAYS and e["times"] >= CHAIN_SHARE * len(firsts)]
    return sorted(chains, key=lambda c: (-c["share"], -c["times"]))


def is_usual(tool: str, args: dict, now: float | None = None) -> bool:
    """Is this what the user usually does around this time ("seperti biasa")? An app opened at every hour of the day
    (like Terminal or the browser) is a favourite app, not a habit of this hour."""
    if not getattr(config, "MIND", True):
        return False
    now = now or time.time()
    key = key_of(tool, args or {})
    if not any(h["key"] == key for h in clock_habits(now)):
        return False
    if tool == "open_application":
        hours = {time.localtime(e["at"]).tm_hour for e in _past(now) if e["key"] == key}
        if len(hours) > 6:
            return False
    return True


def usual_in(family: str, now: float | None = None) -> dict | None:
    """The usual thing of this kind around now ("lampu seperti biasa"); when the hour has no habit, the one done on most days."""
    for habit in clock_habits(now):
        if FAMILY.get(habit["tool"]) == family and _offerable(habit["tool"], habit["args"]):
            return habit
    now = now or time.time()
    days: dict[str, dict] = {}
    for event in _past(now):
        if FAMILY.get(event["tool"]) == family and _offerable(event["tool"], event["args"]):
            entry = days.setdefault(event["key"], {"key": event["key"], "tool": event["tool"], "args": event["args"], "on": set()})
            entry["on"].add(_day(event["at"]))
            entry["args"] = event["args"]
    best = max(days.values(), key=lambda e: len(e["on"]), default=None)
    return {"key": best["key"], "tool": best["tool"], "args": best["args"], "days": len(best["on"]), "of": 0, "share": 0.0} \
        if best and len(best["on"]) >= HABIT_MIN_DAYS else None


# ───────────────────────────── what may be offered, and how it is said ─────────────────────────────

def _device(args: dict) -> str:
    return "bluetooth-nya"


OFFERS = {
    # tool: (may it be offered with these arguments, questions, what is said when it is done without asking, may it become automatic)
    "lamp_color": (lambda a: bool(a.get("color")),
                   ["Lampunya mau saya ganti {color} seperti biasa, {T}?", "Lampunya {color} seperti biasa, {T}?", "Jam segini biasanya lampunya {color}. Mau saya ganti, {T}?"],
                   ["Lampunya saya ganti {color} seperti biasa.", "Lampunya {color}, seperti biasa jam segini."], True),
    "lamp_scene": (lambda a: bool(a.get("scene")),
                   ["Lampunya mau mode {scene} seperti biasa, {T}?", "Jam segini biasanya lampunya mode {scene}. Mau saya atur, {T}?"],
                   ["Lampunya saya atur ke mode {scene} seperti biasa.", "Lampunya mode {scene}, seperti biasa jam segini."], True),
    "lamp_power": (lambda a: bool(a.get("on")),
                   ["Lampunya mau saya {onoff}, {T}?", "Biasanya jam segini lampunya di{onoff_short}. Mau saya {onoff}, {T}?"],
                   ["Lampunya saya {onoff} seperti biasa."], True),
    "run_protocol": (lambda a: bool(a.get("name")) and a.get("name") not in ("tidur",),
                     ["Mau saya jalankan rutinitas {name} seperti biasa, {T}?"], ["Rutinitas {name} saya jalankan seperti biasa."], False),
    "media_control": (lambda a: a.get("action") == "play",
                      ["Musiknya mau saya lanjutkan, {T}?", "Sekalian musiknya dilanjutkan, {T}?"], ["Musiknya saya lanjutkan."], False),
    "bluetooth": (lambda a: a.get("action") == "connect",
                  ["Mau sekalian saya sambungkan bluetooth-nya, {T}?"], ["Bluetooth-nya saya sambungkan."], False),
    "fan_speed": (lambda a: a.get("percent") is not None and not a.get("auto"),
                  ["Kipasnya mau saya atur ke {percent} persen seperti biasa, {T}?"], ["Kipasnya saya atur ke {percent} persen seperti biasa."], True),
    "get_sleep_info": (lambda a: True, ["Mau sekalian saya bacakan data tidurnya, {T}?", "Sekalian data tidurnya, {T}?"], [""], True),
    "move_to_workspace": (lambda a: bool(a.get("name")) and str(a.get("workspace", "")).isdigit(),
                          ["{Name} mau saya pindahkan ke workspace {workspace} seperti biasa, {T}?"],
                          ["{Name} saya pindahkan ke workspace {workspace} seperti biasa."], True),
}
CLOCK_FAMILIES = {"lamp", "fan", "protocol"}


def _offerable(tool: str, args: dict) -> bool:
    entry = OFFERS.get(tool)
    try:
        return bool(entry and entry[0](args or {}))
    except Exception:
        return False


def _fill(template: str, args: dict) -> str:
    import persona
    values = {k: v for k, v in (args or {}).items()}
    on = bool(values.get("on"))
    values.update(T=T, onoff="nyalakan" if on else "matikan", onoff_short="nyalakan" if on else "matikan",
                  Name=persona.brand(str(values.get("name", ""))))
    try:
        return persona._pronouns(template.format(**values))
    except (KeyError, IndexError):
        return ""


def _pick_cached(templates: list[str], args: dict) -> str:
    """Choose a filled template, preferring one whose voice recording is already in the cache."""
    import persona
    options = [s for s in (_fill(t, args) for t in templates) if s]
    if not options:
        return ""
    ready = [s for s in options if persona.is_cached and persona.is_cached(s)]
    return random.choice(ready or options)


def _satisfied(habit: dict, now: float, just_ran: set[str]) -> bool:
    """Nothing to offer: it was just done, or the same kind of thing was set lately (the user chose otherwise), or it is so already."""
    family = FAMILY.get(habit["tool"])
    with _lock:
        recent = [e for e in _events if now - e["at"] <= DONE_LATELY]
        today = [e for e in _events if now - e["at"] <= 12 * 3600]
    if habit["key"] in just_ran:
        return True
    if family in ("lamp", "fan", "protocol"):
        looks = [e for e in recent if FAMILY.get(e["tool"]) == family and (family != "lamp" or e["tool"] in LAMP_LOOKS)]
        if looks:
            return True                 # set within the last hours, to this or to something else: the user's choice stands
        last = next((e for e in reversed(today) if FAMILY.get(e["tool"]) == family and (family != "lamp" or e["tool"] in LAMP_LOOKS)), None)
        if last and last["key"] == habit["key"]:
            return True                 # it is like that already (nothing of its kind was asked since)
    if family == "place":
        if any(e["tool"] in ("move_to_workspace", "open_on_workspace") and e["args"].get("name") == habit["args"].get("name")
               and now - e["at"] <= 60 for e in recent):
            return True                 # just put there
    if habit["tool"] == "media_control":
        try:
            import media
            if media.is_playing():
                return True
        except Exception:
            return True
        return not any(e["tool"] in ("media_control", "play_youtube", "play_favourite") for e in recent)     # nothing to resume
    if habit["tool"] == "bluetooth":
        last = next((e for e in reversed(recent) if e["tool"] == "bluetooth"), None)
        return bool(last and last["args"].get("action") == "connect")
    if habit["tool"] == "get_sleep_info":
        return any(e["tool"] == "get_sleep_info" and now - e["at"] <= 600 for e in recent)
    if habit["tool"] == "lamp_power" and not habit["args"].get("on"):
        return True                     # (switching the light off is never offered: the room may be in use)
    return False


def _offer_state(offer_id: str) -> dict:
    return _state["offers"].setdefault(offer_id, {"asked": 0, "yes": 0, "no": 0, "streak": 0, "snooze_until": 0.0, "auto": False})


def _may_speak_up(now: float) -> bool:
    day = _day(now)
    if _state.get("day") != day:
        _state.update(day=day, today=0)
    return now - _state.get("last_at", 0.0) >= SUGGEST_GAP and _state.get("today", 0) < SUGGEST_PER_DAY


_started_at = time.time()


def _settling_in(now: float) -> bool:
    """The user has just come back or just switched Digidaw on: the moment things get set up the usual way. Replayed on six days of
    the log, a habit of the clock offered after any command was right once in six times; in the middle of work it is only noise."""
    if now - _started_at <= SETTLING_IN:
        return True
    try:
        import presence
        absence = presence.last_absence()
        return bool(absence and now - absence["back_at"] <= SETTLING_IN)
    except Exception:
        return False


def next_step(ran: list[tuple[str, dict]], now: float | None = None, settling: bool | None = None) -> dict | None:
    """After a command that ran these skills: the one thing worth offering now, or None. {"id", "tool", "args", "auto", "why"}."""
    if not getattr(config, "MIND", True) or not ran:
        return None
    _load()
    now = now or time.time()
    settling = _settling_in(now) if settling is None else settling
    expanded = [item for tool, args in ran for item in _expand(tool, args)]
    just_ran = {key_of(tool, args) for tool, args in expanded}
    candidates = []
    for tool, args in expanded:
        first = key_of(tool, args)
        for chain in chain_habits(first, now):
            candidates.append((1.0 + chain["share"], f"{first}>{chain['key']}", chain, "sesudah"))
    by_clock = [h for h in clock_habits(now) if _offerable(h["tool"], h["args"]) and FAMILY.get(h["tool"]) in CLOCK_FAMILIES] if settling else []
    for habit in by_clock:
        if habit["days"] < OFFER_MIN_DAYS or habit["share"] < OFFER_SHARE:
            continue
        # Two habits of one kind at the same hour (red on 8 afternoons, "santai" on 7): which one it is today can't be known, and
        # an offer that is wrong half of the time is worse than none. Only a habit clearly ahead of its rivals is offered.
        rivals = [h for h in by_clock if h is not habit and FAMILY.get(h["tool"]) == FAMILY.get(habit["tool"])]
        if any(r["share"] >= RIVAL_SHARE * habit["share"] for r in rivals):
            continue
        candidates.append((habit["share"], f"jam>{habit['key']}", habit, "jam"))
    for _, offer_id, habit, why in sorted(candidates, key=lambda c: -c[0]):
        if not _offerable(habit["tool"], habit["args"]) or _satisfied(habit, now, just_ran):
            continue
        kept = _offer_state(offer_id)
        if now < kept.get("snooze_until", 0.0):
            continue
        auto = bool(kept.get("auto")) and OFFERS[habit["tool"]][3]
        if not auto and not _may_speak_up(now):
            continue
        return {"id": offer_id, "tool": habit["tool"], "args": dict(habit["args"]), "auto": auto, "why": why, "key": habit["key"]}
    return None


def _run(tool: str, args: dict) -> str:
    global _by
    if RUN is None:
        return ""
    _by = "mind"
    try:
        import undo
        undo.begin_turn()           # what Digidaw does by itself is taken back on its own, not together with the user's command
    except Exception:
        pass
    try:
        return str(RUN(tool, args) or "")
    finally:
        _by = "user"


def _accepted(offer: dict) -> str:
    kept = _offer_state(offer["id"])
    kept.update(yes=kept.get("yes", 0) + 1, streak=kept.get("streak", 0) + 1, snooze_until=0.0)
    result = _run(offer["tool"], offer["args"])
    promoted = not kept.get("auto") and kept["streak"] >= ACCEPTS_TO_AUTO and OFFERS[offer["tool"]][3]
    if promoted:
        kept["auto"] = True
        print(f"[kebiasaan] {offer['id']} diterima {kept['streak']} kali berturut-turut: mulai sekarang dilakukan tanpa bertanya")
    _save_state()
    import persona
    said = persona.speak(result) if result else ""
    if promoted:
        said = f"{said} " + persona._pronouns(f"Mulai sekarang saya lakukan sendiri ya, {T}. Bilang 'jangan otomatis' kalau tidak mau.")
    return said.strip()


def _declined(offer_id: str) -> str:
    """ "Tidak": the offer sleeps for a week, after a second "tidak" for a month. The answer is only "Baik"."""
    kept = _offer_state(offer_id)
    kept.update(snooze_until=time.time() + SNOOZE_DAYS[0 if kept.get("no", 0) == 0 else 1] * 86400, no=kept.get("no", 0) + 1,
                streak=0, auto=False)
    _save_state()
    return f"Baik, {T}."


def _ignored(offer_id: str):
    """No answer, or the user went on to something else: decay streak gently by at most 1 instead of wiping progress to 0."""
    kept = _offer_state(offer_id)
    kept.update(streak=max(0, kept.get("streak", 0) - 1), ignored_at=time.time(), snooze_until=time.time() + IGNORED_DAYS * 86400)
    _save_state()


def _unwanted(offer_id: str):
    """An automatic action was changed back: it goes back to being asked, later."""
    kept = _offer_state(offer_id)
    if kept.get("auto"):
        print(f"[kebiasaan] {offer_id} diubah lagi oleh pengguna: tidak otomatis lagi")
    kept.update(auto=False, streak=0, snooze_until=time.time() + SNOOZE_DAYS[0] * 86400)
    _last_auto.clear()
    _save_state()


def undone(tools: set[str]):
    """ "Kembalikan" took these skills back: if one of them was what Digidaw had just done by itself, that wasn't wanted."""
    if _last_auto and time.time() - _last_auto.get("at", 0) <= UNDO_SECONDS and any(FAMILY.get(t) == _last_auto.get("family") for t in tools):
        _unwanted(_last_auto["id"])


def after_command(ran: list[tuple[str, dict]], reply: str, now: float | None = None, settling: bool | None = None) -> str:
    """What Digidaw adds after its answer to a command: a question ("ya" does it), the few words of something it did by itself, or ""."""
    try:
        import safety
        if safety.has_pending() or not reply or reply.rstrip().endswith("?") or FAILED.search(reply[:200]):
            return ""
        now = now or time.time()
        offer = next_step(ran, now, settling)
        if not offer:
            return ""
        asks, does = OFFERS[offer["tool"]][1], OFFERS[offer["tool"]][2]
        kept = _offer_state(offer["id"])
        if offer["auto"]:
            result = _run(offer["tool"], offer["args"])
            if not result or FAILED.search(result[:200]):
                return ""
            _last_auto.update(id=offer["id"], key=offer["key"], family=FAMILY.get(offer["tool"]), at=time.time())
            said = _pick_cached(does, offer["args"])
            if not said:                         # (an answer that is the point itself: the sleep data)
                import persona
                said = persona.speak(result)
            print(f"[kebiasaan] dilakukan sendiri: {offer['key']} ({offer['why']})")
            return said
        question = _pick_cached(asks, offer["args"])
        if not question:
            return ""
        kept.update(asked=kept.get("asked", 0) + 1, asked_at=now)
        _state.update(last_at=now, today=_state.get("today", 0) + 1)
        _save_state()
        safety.guard(f"kebiasaan {offer['key']}", _accepted, always=True, proactive_offer=True, asking=question, on_cancel=lambda: _declined(offer["id"]),
                     on_ignore=lambda: _ignored(offer["id"]), offer=offer)
        print(f"[kebiasaan] ditawarkan: {offer['key']} ({offer['why']}, ke-{kept['asked']})")
        return question
    except Exception as e:
        diag.warn_once("mind.after", "tawaran kebiasaan gagal", e)
        return ""


# ───────────────────────────── skills ─────────────────────────────

USUAL_GAP = 10 * 60
_usual_said: dict = {}


def usual_today(tool: str, args: dict, now: float | None = None) -> bool:
    """Is this the user's habit at this hour, and has "seperti biasa" not been said about it yet today (or about anything
    else in the last minutes)?"""
    now = now or time.time()
    key, day = key_of(tool, args or {}), _day(now)
    last_at = float(_usual_said.get("_last_at", 0.0) or 0.0)
    if _usual_said.get(key) == day or (last_at and 0 <= now - last_at < USUAL_GAP) or not is_usual(tool, args, now):
        return False
    _usual_said[key] = day
    _usual_said["_last_at"] = now
    return True


def as_usual(what: str = "") -> str:
    """Do what the user usually does around this hour ('lampu seperti biasa', 'seperti biasa', 'yang biasa', 'musik seperti biasa').
    what: 'lampu', 'musik', or '' for whatever the habit of the hour is."""
    global _by
    _load()
    import persona
    what = (what or "").lower()
    if "musik" in what or "lagu" in what:
        return str(RUN("play_favourite", {}) or "") if RUN else ""
    now = time.time()
    habit = usual_in("lamp", now) if "lampu" in what else next((h for h in clock_habits(now) if _offerable(h["tool"], h["args"])), None)
    if not habit or RUN is None:
        return persona._pronouns(f"Belum ada kebiasaan {'lampu ' if 'lampu' in what else ''}yang saya kenal untuk jam segini, {T}.")
    result = str(RUN(habit["tool"], habit["args"]) or "")        # (asked for by the user: it counts as theirs)
    _usual_said[habit["key"]] = _day(now)
    _usual_said["_last_at"] = now
    persona.expect(usual=True)
    return result


def stop_automatic(what: str = "") -> str:
    """Stop doing things by itself that Digidaw learned from habits ('jangan otomatis', 'berhenti otomatis', 'jangan lakukan sendiri',
    'jangan tawarkan itu lagi'). what: empty = the one done or offered last, 'semua' = all of them."""
    _load()
    import persona
    everything = bool(re.search(r"\bsemua|semuanya|seluruh\b", (what or "").lower()))
    with _lock:
        ids = [i for i, kept in _state["offers"].items() if kept.get("auto")] if everything else \
            ([_last_auto["id"]] if _last_auto.get("id") else [])
        if not ids and not everything:
            asked = sorted(_state["offers"].items(), key=lambda kv: -kv[1].get("asked_at", 0))
            ids = [asked[0][0]] if asked and asked[0][1].get("asked") else []
        for offer_id in ids:
            kept = _offer_state(offer_id)
            kept.update(auto=False, streak=0, snooze_until=time.time() + SNOOZE_DAYS[1] * 86400)
        _last_auto.clear()
        _save_state()
    if not ids:
        return persona._pronouns(f"Belum ada yang saya lakukan sendiri, {T}.")
    return persona._pronouns(f"Baik, {T}. {'Semua itu' if everything else 'Itu'} tidak saya lakukan sendiri lagi, dan tidak saya tawarkan dulu.")


PART_OF_DAY = ((1, "dini hari"), (4, "pagi"), (11, "siang"), (15, "sore"), (18, "malam"))


def _when(seconds_of_day: float) -> str:
    hour = int(seconds_of_day // 3600) % 24
    part = "malam"
    for start, name in PART_OF_DAY:
        if hour >= start:
            part = name
    return f"sekitar jam {hour if hour <= 12 else hour - 12 or 12} {part}"


def _usual_time(key: str, around: float, now: float) -> float | None:
    """The time of day (seconds) this is usually done, among the times it was done near `around`: the middle of them on the clock's
    circle (23:50 and 00:10 meet at midnight, not at noon)."""
    import math
    times = [_seconds_of_day(e["at"]) for e in _past(now) if e["key"] == key and _near(e["at"], around, 2 * HABIT_WINDOW)]
    if not times:
        return None
    angles = [t / 86400 * 2 * math.pi for t in times]
    x, y = sum(math.cos(a) for a in angles), sum(math.sin(a) for a in angles)
    if abs(x) < 1e-9 and abs(y) < 1e-9:
        return None
    return (math.atan2(y, x) % (2 * math.pi)) / (2 * math.pi) * 86400


def _named(tool: str, args: dict) -> str:
    import persona
    a = args or {}
    return {"lamp_color": f"lampu {a.get('color')}", "lamp_scene": f"lampu mode {a.get('scene')}",
            "lamp_power": f"lampu {'dinyalakan' if a.get('on') else 'dimatikan'}", "media_control": "musik dilanjutkan",
            "bluetooth": "bluetooth disambungkan", "fan_speed": f"kipas {a.get('percent')} persen",
            "run_protocol": f"rutinitas {a.get('name')}", "get_sleep_info": "data tidur ditanyakan",
            "move_to_workspace": f"{persona.brand(str(a.get('name', '')))} dipindah ke workspace {a.get('workspace')}",
            "open_application": f"{persona.brand(str(a.get('name', '')))} dibuka", "sync_health_data": "sinkron data kesehatan",
            "open_web_source": "sumber web dibuka", "play_youtube": "lagu diputar", "read_notifications": "pesan dibacakan"}.get(tool, "")


def habits_noticed(now: float | None = None) -> list[str]:
    """The habits found, in words: for "apa yang kamu pelajari tentang kebiasaanku"."""
    _load()
    now = now or time.time()
    found, seen = [], set()
    midnight = now - _seconds_of_day(now)
    best: dict[str, tuple] = {}                        # each habit at the hour it is strongest (preferring hours without a close rival)...
    for hour in range(24):
        at = midnight + hour * 3600 + 1800
        by_clock = [h for h in clock_habits(at) if _offerable(h["tool"], h["args"]) and FAMILY.get(h["tool"]) in CLOCK_FAMILIES]
        for habit in by_clock:
            name = _named(habit["tool"], habit["args"])
            if not name:
                continue
            rivals = [h for h in by_clock if h is not habit and FAMILY.get(h["tool"]) == FAMILY.get(habit["tool"])]
            clear = not any(r["share"] >= RIVAL_SHARE * habit["share"] for r in rivals)
            score = (clear, habit["days"], habit["share"])
            if habit["key"] not in best or score > best[habit["key"]][3]:
                best[habit["key"]] = (habit, at, name, score)
    for key, (habit, at, name, score) in list(best.items()):  # ...or better, at the time of day it usually happens
        usually = _usual_time(key, at, now)
        if usually is not None:
            there = next((h for h in clock_habits(midnight + usually) if h["key"] == key), None)
            if there:
                best[key] = (there, midnight + usually, name, score)
    for habit, at, name, _ in sorted(best.values(), key=lambda b: (-b[0]["days"], -b[0]["share"])):
        found.append(f"{_when(_seconds_of_day(at))} biasanya {name} ({habit['days']} dari {habit['of']} hari)")
    with _lock:
        firsts = collections.Counter(e["key"] for e in _events if e.get("by", "user") == "user")
    for first in [k for k, n in firsts.items() if n >= CHAIN_MIN]:
        for chain in chain_habits(first, now)[:1]:
            before, after = next((e for e in reversed(_events) if e["key"] == first), None), _named(chain["tool"], chain["args"])
            before_name = _named(before["tool"], before["args"]) if before else ""
            if after and _offerable(chain["tool"], chain["args"]) and (first, chain["key"]) not in seen:
                seen.add((first, chain["key"]))
                found.append(f"sesudah {before_name or first.replace('_', ' ')} biasanya {after} ({chain['times']} dari {chain['of']} kali)")
    return found


def warm_phrases() -> list[str]:
    """Offer questions and auto-sentences for the user's noticed habits, so they are ready in the voice cache."""
    phrases = []
    common = [("lamp_color", {"color": "merah"}), ("lamp_scene", {"scene": "santai"}),
              ("move_to_workspace", {"name": "discord", "workspace": "1"}), ("get_sleep_info", {}), ("media_control", {"action": "play"})]
    for tool, args in common:
        entry = OFFERS.get(tool)
        if entry:
            for template in entry[1][:2] + entry[2][:2]:
                filled = _fill(template, args)
                if filled and filled not in phrases:
                    phrases.append(filled)
    return phrases


def learned_routines() -> str:
    """What Digidaw has noticed about the user's daily habits and what it now does by itself ('apa kebiasaanku', 'apa yang kamu pelajari
    tentang aku', 'kebiasaan apa yang kamu tahu', 'apa saja yang kamu lakukan otomatis')."""
    import persona
    found = habits_noticed()
    autos = [i.split(">", 1)[1] for i, kept in (_state.get("offers") or {}).items() if kept.get("auto")]
    if not found:
        return persona._pronouns(f"Belum ada kebiasaan yang cukup jelas untuk saya simpulkan, {T}. Saya masih memperhatikan.")
    said = "Yang saya perhatikan: " + "; ".join(found[:6]) + "."
    if autos:
        said += f" {len(autos)} di antaranya sudah saya lakukan sendiri."
    return persona._pronouns(said)


def _step_say(tool: str, args: dict) -> str:
    """Turn a recorded skill call into a deterministic spoken step that protocols/routines can replay."""
    a = args or {}
    if tool == "open_application" and a.get("name"):
        return f"buka {a['name']}"
    if tool == "open_website" and a.get("site"):
        return f"buka {a['site']}"
    if tool == "open_on_workspace" and a.get("name") and a.get("workspace"):
        return f"buka {a['name']} di workspace {a['workspace']}"
    if tool == "move_to_workspace" and a.get("workspace"):
        return f"pindahkan {a['name']} ke workspace {a['workspace']}" if a.get("name") else f"pindah ke workspace {a['workspace']}"
    if tool == "switch_workspace" and a.get("workspace"):
        return f"pindah ke workspace {a['workspace']}"
    if tool == "lamp_color" and a.get("color"):
        return f"lampu {a['color']}"
    if tool == "lamp_scene" and a.get("scene"):
        return f"lampu mode {a['scene']}"
    if tool == "lamp_power" and a.get("on") is not None:
        return "nyalakan lampu" if a.get("on") else "matikan lampu"
    if tool == "lamp_brightness" and a.get("percent") is not None and not a.get("relative"):
        return f"lampu {a['percent']} persen"
    if tool == "fan_speed":
        return "kipas otomatis" if a.get("auto") else (f"kipas {a['percent']} persen" if a.get("percent") is not None else "")
    if tool == "set_volume" and a.get("level") is not None:
        return f"volume {a['level']}"
    if tool == "set_brightness" and a.get("level") is not None:
        return f"kecerahan {a['level']}"
    if tool == "media_control" and a.get("action") in ("play", "pause", "next"):
        return {"play": "lanjutkan musik", "pause": "jeda musik", "next": "lagu berikutnya"}[a["action"]]
    if tool == "do_not_disturb" and a.get("on") is not None:
        return "aktifkan mode jangan ganggu" if a.get("on") else "matikan mode jangan ganggu"
    return ""


def _pick_routine_name(hours: list[int], existing: set[str]) -> str:
    avg_hour = round(sum(hours) / len(hours)) if hours else 19
    base = ("pagi" if 5 <= avg_hour < 11 else "fokus" if 11 <= avg_hour < 16
            else "sore" if 16 <= avg_hour < 19 else "santai" if 19 <= avg_hour < 22 else "malam")
    candidates = [base, f"{base} ku", "siap", "nyaman", "rutin"]
    for cand in candidates:
        if cand not in existing:
            return cand
    for idx in range(2, 10):
        cand = f"{base} {idx}"
        if cand not in existing:
            return cand
    return "kebiasaan"


def routine_candidates(now: float | None = None, min_days: int = 3, window: float = 240.0) -> list[dict]:
    """Find recurring 3-step (or strong 2-step) command sequences across distinct days that aren't saved routines yet."""
    _load()
    now = now or time.time()
    since = now - LOOK_BACK_DAYS * 86400
    with _lock:
        raw = [e for e in _events if since <= e["at"] <= now and e.get("by", "user") == "user"]
    usable = []
    for e in raw:
        say = _step_say(e["tool"], e.get("args") or {})
        if say:
            usable.append({**e, "say": say})
    if len(usable) < 3:
        return []

    import protocols
    existing_routines = protocols.load()
    existing_names = set(existing_routines.keys())
    existing_sets = {
        frozenset(
            str((s.get("say") or _step_say(s.get("tool", ""), s.get("args") or "") or "") if isinstance(s, dict) else s).lower().strip()
            for s in (r.get("steps") or [])
        ) - {""}
        for r in existing_routines.values()
    }

    for length, req_days in ((3, min_days), (2, max(min_days, 4))):
        found: dict[tuple[str, ...], dict] = {}
        for i, first in enumerate(usable):
            seq_keys = [first["key"]]
            seq_says = [first["say"]]
            for later in usable[i + 1:i + 10]:
                if later["at"] - first["at"] > window:
                    break
                if later["key"] in seq_keys:
                    continue
                seq_keys.append(later["key"])
                seq_says.append(later["say"])
                if len(seq_keys) == length:
                    sig = tuple(seq_keys)
                    if frozenset(s.lower() for s in seq_says) not in existing_sets:
                        entry = found.setdefault(sig, {"keys": sig, "steps": list(seq_says), "days": set(), "hours": []})
                        entry["days"].add(_day(first["at"]))
                        entry["hours"].append(time.localtime(first["at"]).tm_hour)
                        entry["steps"] = list(seq_says)
                    break
        ranked = [
            {
                "name": _pick_routine_name(v["hours"], existing_names),
                "keys": v["keys"],
                "steps": v["steps"],
                "days": len(v["days"]),
            }
            for v in found.values() if len(v["days"]) >= req_days
        ]
        if ranked:
            ranked.sort(key=lambda c: (-len(c["steps"]), -c["days"]))
            return ranked
    return []


def suggest_routine() -> str:
    """Suggest a multi-step routine discovered from the user's own recurring command patterns ('saran rutinitas',
    'buat rutinitas dari kebiasaanku', 'rutinitas apa yang cocok dibuat') and offer to save it on confirmation."""
    import persona
    import routines
    import safety
    cands = routine_candidates()
    if not cands:
        noticed = habits_noticed()
        hint = f" Sejauh ini yang paling sering terlihat: {noticed[0]}." if noticed else ""
        return persona._pronouns(
            f"Belum ada rangkaian tiga perintah berurutan yang cukup sering berulang untuk dijadikan rutinitas baru, {T}.{hint}"
        )
    top = cands[0]
    name, steps, days = top["name"], top["steps"], top["days"]
    steps_text = ", lalu ".join(steps)
    asking = persona._pronouns(
        f"Saya perhatikan dalam {days} hari berbeda Anda sering melakukan urutan ini: {steps_text}. "
        f"Mau saya simpan sebagai rutinitas {name} supaya cukup bilang mode {name}, {T}?"
    )

    def _save_it():
        key = routines.save(name, steps)
        return persona._pronouns(f"Rutinitas {key} sudah tersimpan dengan {len(steps)} langkah, {T}. Ucapkan mode {key} kapan saja.")

    decline = lambda: persona._pronouns(f"Baik, belum saya simpan sebagai rutinitas, {T}.")
    safety.guard(f"menyimpan rutinitas {name}", _save_it, always=True, proactive_offer=True, asking=asking, on_cancel=decline)
    return asking


def start():
    """Read the notes in the background (and seed them the first time), so that the first command doesn't wait for it."""
    if getattr(config, "MIND", True):
        threading.Thread(target=_load, daemon=True, name="mind-load").start()


AI_TOOLS = [stop_automatic, learned_routines, suggest_routine, as_usual]
