"""
Is the user at the computer? A butler doesn't report to an empty room: while you are away the small news (a finished
image, a full battery, new messages) waits, and when you are back Digidaw tells you what happened in one breath.

Away = no keyboard, mouse or touchpad input and no command (voice, HUD, phone) for config.AWAY_MINUTES.
- Linux: the keyboards and pointers in /dev/input are watched (the user is in the "input" group, as for the phone
  HUD's mouse). Only *that* something was pressed is noted, never which key: the bytes are read and thrown away.
- Windows: GetLastInputInfo.
- Without access to either, the user counts as always present, so nothing is ever held back.
Input while the screen is locked (typing the password) doesn't count as being back until the lock screen is gone.
"""
import ctypes
import os
import re
import select
import struct
import threading
import time

import config
import oscompat

POLL_SECONDS = 2
RESCAN_SECONDS = 30            # keyboards and mice come and go (USB receiver, Bluetooth)
MAX_HELD = 6
EV_REP = 1 << 20               # keyboards repeat keys; power buttons, lid switches and headset keys don't
# Linux input_event: read only the event type, skipping timestamp, key code and value.
_EVENT_TYPE = struct.Struct(f"@{struct.calcsize('@ll')}xH6x")
_ACTIVITY_TYPES = (1, 2, 3)     # EV_KEY, EV_REL, EV_ABS
LOCKERS = {"hyprlock", "swaylock", "gtklock", "waylock", "i3lock", "xsecurelock", "kscreenlocker_greet"}

_last_active = time.time()
_last_input = 0.0              # the last real keyboard / mouse input
_away_since = 0.0              # when the user left (the time of their last activity); 0 = here
_media_while_away = False      # something played meanwhile: maybe they were watching, not gone
_held: list[str] = []
_listeners: list = []          # fn(seconds_away, how, media_played, left_at); how = "input" | "command"
_lock = threading.Lock()
_watching = False              # input can be seen at all (otherwise nobody is ever "away")
_leaving_until = 0.0           # until then keyboard / mouse input is the user on the way out (leave)
_started = False


def on_return(fn):
    """fn(seconds_away, how, media_played, left_at) runs (on its own thread) when the user is back."""
    _listeners.append(fn)


def is_away() -> bool:
    return bool(_away_since)


def away_since() -> float:
    """When the current absence began (0 while the user is here)."""
    return _away_since


def away_for() -> float:
    """Seconds since the user left (0 while they are here)."""
    return time.time() - _away_since if _away_since else 0.0


def idle_for() -> float:
    """Seconds since the last keyboard / mouse input or command."""
    return time.time() - _last_active


def hands_off_for() -> float:
    """Seconds since a person last touched the keyboard or mouse (spoken commands don't count). Infinite when input
    can't be seen. Digidaw's own virtual mouse is not watched (input_devices)."""
    return time.time() - _last_input if _watching else float("inf")


# ───────────────────────────── someone in the room, a bad moment to talk ─────────────────────────────

_voice_at = 0.0                # the microphone last heard someone talking (any phrase, for Digidaw or not)


def note_voice(at: float | None = None):
    """stt.py: the microphone picked up a phrase. Away from the laptop isn't out of the room: someone talking nearby
    (on the phone, with others, a TV the user watches) means the room isn't empty."""
    global _voice_at
    _voice_at = max(_voice_at, at or time.time())


def room_quiet_for() -> float:
    """Seconds since the microphone last heard anyone talk (since Digidaw started, when it never did)."""
    import events
    return time.time() - (_voice_at or events.state.get("started", time.time()))


CALL_CHECK_EVERY = 5
NOT_A_CALL = {"cava", "pavucontrol", "easyeffects", "pwvucontrol", "helvum", "qpwgraph", "wireplumber", "pipewire",
              "speech-dispatcher", "pulseaudio", "plasma-pa", "gnome-control-center", "waybar"}
_call = {"at": 0.0, "app": ""}


def in_call() -> str:
    """Another app is using the microphone right now (Discord, Meet or Zoom in the browser, a voice note): its name,
    or "". Digidaw's own microphone, the echo canceller and sound visualizers (which listen to the speakers) don't
    count."""
    if time.time() - _call["at"] < CALL_CHECK_EVERY:
        return _call["app"]
    app = ""
    import json
    import shutil
    import subprocess
    import aec
    if shutil.which("pactl"):
        def listing(kind):
            out = subprocess.run(["pactl", "-f", "json", "list", kind], capture_output=True, text=True, timeout=3)
            return json.loads(out.stdout or "[]")
        try:
            sources = {str(x.get("index")): x.get("name", "") for x in listing("sources")}
            owners = {str(c.get("index")): str((c.get("properties") or {}).get("application.process.id", ""))
                      for c in listing("clients")}
            me = str(os.getpid())
            for stream in listing("source-outputs"):
                props = stream.get("properties") or {}
                client = stream.get("client")
                if client is None or stream.get("corked") or owners.get(str(client)) == me:
                    continue
                if sources.get(str(stream.get("source")), "").endswith(".monitor"):
                    continue                        # it listens to the speakers, not to the user
                name = props.get("application.name") or props.get("application.process.binary") or ""
                if re.match(r"(?:pipewire alsa|alsa plug-in) \[python", name.lower()):
                    continue                        # Digidaw's own stream, the moment its client can't be matched (it blocked an announcement)
                if owners.get(str(client)) in aec.own_stream_pids():
                    continue                        # the stream Digidaw hears "cukup" on: read as a call, it silenced every announcement
                if name and name.lower() not in NOT_A_CALL:
                    app = name
                    break
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    _call.update(at=time.time(), app=app)
    return app


def _really_fullscreen(state) -> bool:
    """Hyprland: 1 = maximized (bars still there, the user just likes big windows), 2 = real fullscreen (a film, a
    game). Elsewhere a plain True."""
    if isinstance(state, bool):
        return state
    try:
        return int(state or 0) >= 2
    except (TypeError, ValueError):
        return False


def _is_digidaw(window: dict) -> bool:
    try:
        import window_manager
        return bool(window_manager._is_digidaw(window))
    except Exception:
        return "digidaw" in str(window.get("title", "")).lower()


def busy_reason(front: dict | None = None) -> str:
    """Why speaking up now would interrupt the user: "Do Not Disturb", "layar penuh" (a film or a game), "sedang
    panggilan" (another app has the microphone), or "" when it's fine to talk."""
    try:
        import notifications
        if notifications._do_not_disturb():
            return "Do Not Disturb"
    except Exception:
        pass
    if front is None:
        try:
            import screen_context
            front = screen_context.foreground()
        except Exception:
            front = None
    if front and _really_fullscreen(front.get("fullscreen")) and not _is_digidaw(front):
        return "layar penuh"            # (Digidaw's own HUD shown fullscreen is no film)
    app = in_call()
    return f"sedang panggilan di {app}" if app else ""


_last_absence = {"seconds": 0.0, "back_at": 0.0}


def last_absence() -> dict | None:
    """{"seconds", "back_at"} of the last time the user was away since Digidaw started ("sudah berapa lama saya pergi")."""
    return dict(_last_absence) if _last_absence["back_at"] else None


def touch(how: str = "command"):
    """The user did something Digidaw saw (a voice, HUD or phone command): they are here."""
    _notify(_activity(time.time(), how))


LEAVING_GRACE = 90             # after "aku pergi dulu": the mouse nudged or the lid touched on the way out isn't a return


def leave(grace: float = LEAVING_GRACE):
    """The user said they are going (assist.leaving): away from now on, without waiting config.AWAY_MINUTES of silence."""
    global _away_since, _media_while_away, _leaving_until
    with _lock:
        _away_since, _media_while_away = time.time(), False
        _leaving_until = time.time() + grace


def stay():
    """'Tidak jadi' right after "aku pergi" (undo): here after all. Nobody is welcomed back, and the news held meanwhile is told
    as usual, not as what happened while they were out."""
    global _away_since, _leaving_until, _last_active
    with _lock:
        _away_since, _leaving_until, _last_active = 0.0, 0.0, time.time()


def leaving_until() -> float:
    """Until when keyboard and mouse input still counts as the steps to the door (0 when the user didn't say they were going)."""
    return _leaving_until


def hold(text: str):
    """Keep a piece of news for when the user is back."""
    with _lock:
        _held.append(text)
        del _held[:-MAX_HELD]


def take_held() -> list[str]:
    with _lock:
        items = _held[:]
        _held.clear()
    return items


# ───────────────────────────── state ─────────────────────────────

def _activity(now: float, how: str, locked=None):
    """Note activity. Returns (seconds_away, how, media_played, left_at) when this is the user coming back."""
    global _last_active, _away_since
    with _lock:
        if how == "input" and now < _leaving_until:
            return None                      # on the way out
        _last_active = now
        if not _away_since:
            return None
    if how == "input" and (locked if locked is not None else _locked()):
        return None                          # typing the password on the lock screen: not back yet
    with _lock:
        left_at, _away_since = _away_since, 0.0
        if not left_at:
            return None                      # another thread saw the return first
        _last_absence.update(seconds=now - left_at, back_at=now)
        return now - left_at, how, _media_while_away, left_at


def _check(now: float, playing=None):
    """Called every poll: has the user been gone long enough to count as away?"""
    global _away_since, _media_while_away
    limit = config.AWAY_MINUTES * 60
    with _lock:
        if not _away_since and limit > 0 and _watching and now - _last_active >= limit:
            _away_since, _media_while_away = _last_active, False
        away = bool(_away_since)
    if away and not _media_while_away and (playing if playing is not None else _media_playing()):
        _media_while_away = True


def _step(now: float, touched: bool):
    """One turn of watching. Away is checked first: after the laptop slept, the key that wakes it is the first thing seen,
    and it would have counted as still being here, however long the sleep."""
    global _last_input
    _check(now)
    if touched:
        _last_input = now
        _notify(_activity(now, "input"))


def _notify(info):
    if not info:
        return
    for fn in list(_listeners):
        threading.Thread(target=fn, args=info, daemon=True, name="presence-return").start()


def _media_playing() -> bool:
    try:
        import media
        return media.is_playing()
    except Exception:
        return False


def _locked() -> bool:
    try:
        import psutil
        return any((getattr(p, "info", None) or {}).get("name") in LOCKERS for p in psutil.process_iter(["name"]))
    except Exception:
        return False


# ───────────────────────────── watching the input devices ─────────────────────────────

def input_devices(listing: str | None = None) -> list[str]:
    """/dev/input paths of the keyboards and pointers (from /proc/bus/input/devices): a "mouse" handler (mouse,
    touchpad), or a "kbd" handler on a device that repeats keys (a real keyboard, not a power button)."""
    if listing is None:
        try:
            with open("/proc/bus/input/devices", encoding="utf-8", errors="replace") as f:
                listing = f.read()
        except OSError:
            return []
    paths = []
    for block in listing.split("\n\n"):
        handlers = re.search(r"^H: Handlers=(.*)$", block, re.M)
        bits = re.search(r"^B: EV=([0-9a-f]+)\s*$", block, re.M)
        names = handlers[1].split() if handlers else []
        event = next((n for n in names if re.fullmatch(r"event\d+", n)), None)
        if not event or "digidaw-agent" in block:      # Digidaw's own clicks (screen_agent.py) aren't the user being back
            continue
        repeats = bool(int(bits[1], 16) & EV_REP) if bits else False
        if any(n.startswith("mouse") for n in names) or ("kbd" in names and repeats):
            paths.append(f"/dev/input/{event}")
    return paths


def _watch_linux():
    global _watching
    fds: dict[str, int] = {}
    rescan = 0.0
    while True:
        now = time.time()
        if now >= rescan:
            rescan = now + RESCAN_SECONDS
            wanted = set(input_devices())
            for path in [p for p in fds if p not in wanted]:
                os.close(fds.pop(path))
            for path in wanted - fds.keys():
                try:
                    fds[path] = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                except OSError:
                    pass                     # no permission (not in the "input" group): this device isn't watched
            _watching = bool(fds)
        try:
            # Block in kernel select() for up to POLL_SECONDS: instant wakeup on input, zero busy polling
            if fds:
                ready = select.select(list(fds.values()), [], [], POLL_SECONDS)[0]
            else:
                ready = []
                time.sleep(POLL_SECONDS)
        except (OSError, ValueError):
            ready, rescan = [], 0
            time.sleep(0.5)
        touched = False
        for path, fd in list(fds.items()):
            if fd not in ready:
                continue
            try:
                while data := os.read(fd, 4096):
                    # A readable descriptor can mean LED feedback or sync only.
                    if not touched:
                        touched = any(kind in _ACTIVITY_TYPES for kind, in _EVENT_TYPE.iter_unpack(data))
                    del data  # Don't retain the last batch while waiting for the next one.
            except BlockingIOError:
                continue  # Normal end of this batch on a non-blocking device.
            except (OSError, struct.error):
                pass
            # EOF or an invalid device: a rescan alone won't replace a dead fd
            # if a new device already has the same event path.
            os.close(fds.pop(path))
            rescan = 0
        _step(time.time(), touched)


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_watch_linux, daemon=True, name="presence").start()
