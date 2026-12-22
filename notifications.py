"""
Reads out the notifications that arrive on this PC ("cek pesan masuk", "ada notifikasi apa"), and says when a
message comes in, like a butler at the door: "Tuan, ada pesan WhatsApp dari Rina. Mau saya bacakan?" ("ya" reads it).

Every desktop notification (WhatsApp, Telegram, mail...) is a D-Bus call to org.freedesktop.Notifications. A
listener (busctl in monitor mode) sees those calls, so this works with any notification daemon (swaync, mako,
dunst) without changing it; what the user sees on screen is untouched.

Saying it out loud (config.ANNOUNCE_MESSAGES): only who sent it, never the text unless asked; personal chats only by
default (groups are chatty). Not while the user is away (they hear a summary when back), has Do Not Disturb on,
plays something fullscreen, already looks at that chat app, or is talking with Digidaw (it waits for a pause).

Privacy: messages are kept in memory only (never written to disk), at most 200, and forgotten after 12 hours or
when Digidaw restarts. Only what the app put in the notification is known: if WhatsApp is set to hide message
previews, only "pesan baru" can be read.
"""
import atexit
import collections
import ctypes
import json
import re
import shutil
import signal
import subprocess
import threading
import time

import config
import diag
import storage

T = config.USER_TITLE
UNREAD_RE = re.compile(r"\((\d{1,4})\)")
KEEP_SECONDS = 12 * 3600
MAX_KEPT = 200
MAX_READ = 8                    # messages read out in one go (the rest are counted)
ASK_FIRST_FROM = 4              # "apakah ada pesan masuk" with this many or more: who and how many, then "Mau saya bacakan?"
MAX_CHARS = 280                 # per message

MATCH = "type='method_call',interface='org.freedesktop.Notifications',member='Notify'"
# apps that are chat / mail: "cek pesan masuk" reads these; "cek notifikasi" reads everything
CHAT_APPS = ("whatsapp", "whatsie", "wasistlos", "telegram", "signal", "discord", "slack", "messenger", "element", "teams",
             "thunderbird", "geary", "evolution", "mail", "gmail", "skype", "line", "wechat", "instagram", "kdeconnect")
IGNORED_APPS = ("digidaw", "volume", "brightness", "wp-notify", "spotify", "cliphist", "hyprland", "swaync", "blueman")
# (the first match counts: "whatsapp bisnis" before "whatsapp")
LABEL = {"wasistlos": "WhatsApp Bisnis", "bisnis": "WhatsApp Bisnis", "business": "WhatsApp Bisnis",
         "whatsie": "WhatsApp", "whatsapp": "WhatsApp", "telegram": "Telegram", "signal": "Signal",
         "discord": "Discord", "slack": "Slack", "thunderbird": "Thunderbird email", "geary": "email", "mail": "email",
         "gmail": "Gmail", "instagram": "Instagram", "messenger": "Messenger", "kdeconnect": "HP"}

_CALL_DECOR_RE = re.compile(
    r"^(?:[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F•·|\-–—\s]+|\b\d{1,2}[:.]\d{2}\b\s*)+|"
    r"(?:[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F•·|\-–—\s]+)$"
)
_GENERIC_CALL_TITLES = frozenset({
    "whatsapp", "whatsapp bisnis", "whatsapp business", "whatsie", "wasistlos", "telegram", "signal",
    "discord", "instagram", "messenger", "kdeconnect", "kde connect", "hp", "telepon", "panggilan",
    "panggilan masuk", "panggilan tak terjawab", "panggilan tidak terjawab", "panggilan suara",
    "panggilan video", "missed call", "missed voice call", "missed video call", "incoming call",
    "incoming voice call", "incoming video call",
})
_MISSED_CALL_RE = re.compile(
    r"^(?:(?P<n1>\d+)\s+|\((?P<n2>\d+)\)\s*)?"
    r"(?:"
    r"(?:panggilan|telepon|telpon|telfon)(?:\s+grup)?(?:\s+(?P<kind1>suara|video|audio))?(?:\s+masuk)?\s+(?:tak|tidak)\s+terjawab"
    r"|(?:tak|tidak)\s+terjawab\s+(?:panggilan|telepon|telpon)(?:\s+(?P<kind2>suara|video|audio))?"
    r"|missed(?:\s+group)?(?:\s+(?P<kind3>voice|video|audio))?\s+calls?"
    r")"
    r"(?:\s+(?:dari|from)\s+(?P<who>.{1,50}))?[.!]*$",
    re.IGNORECASE,
)
_INCOMING_CALL_RE = re.compile(
    r"^(?:"
    r"(?:panggilan|telepon|telpon|telfon)(?:\s+grup)?(?:\s+(?P<kind1>suara|video|audio))?\s+masuk"
    r"|panggilan(?:\s+grup)?\s+(?P<kind2>suara|video|audio)(?:\.{0,3})"
    r"|(?:sedang\s+)?(?:menelepon|menelpon|memanggil|berdering)(?:\s+anda|\s+tuan)?(?:\.{0,3})"
    r"|incoming(?:\s+group)?(?:\s+(?P<kind3>voice|video|audio))?\s+call(?:\.{0,3})"
    r"|(?P<kind4>voice|video|audio)\s+call(?:\.{0,3})"
    r"|(?:ringing|calling)(?:\.{0,3})"
    r")"
    r"(?:\s+(?:dari|from)\s+(?P<who>.{1,50}))?[.!]*$",
    re.IGNORECASE,
)


def _strip_call_decor(text: str) -> str:
    return _CALL_DECOR_RE.sub("", (text or "").strip()).strip()


def _format_caller_name(who: str) -> str:
    who = _strip_call_decor(who)
    digits = re.sub(r"\D", "", who)
    if len(digits) >= 8 and re.fullmatch(r"[+\d\s().-]+", who.strip()):
        return f"nomor tak dikenal berakhiran {' '.join(digits[-4:])}"
    return who


def _parse_call_fields(summary: str, body: str) -> dict | None:
    """Detect structured voice/video call notifications (missed or incoming) without matching long chat sentences."""
    s_clean, b_clean = _strip_call_decor(summary), _strip_call_decor(body)
    if len(b_clean) > 90:
        return None
    candidates: list[tuple[str, str]] = []
    if b_clean:
        candidates.append((b_clean, s_clean))
        if ":" in b_clean:
            left, _, right = b_clean.partition(":")
            left, right = _strip_call_decor(left), _strip_call_decor(right)
            if left and right:
                candidates.append((right, left if s_clean.lower() in _GENERIC_CALL_TITLES or not s_clean else f"{left} di {s_clean}"))
    if s_clean:
        candidates.append((s_clean, b_clean))
    for phrase, fallback_who in candidates:
        m = _MISSED_CALL_RE.fullmatch(phrase)
        if m:
            count = int(m.group("n1") or m.group("n2") or 1)
            k = (m.group("kind1") or m.group("kind2") or m.group("kind3") or "").lower()
            who_raw = (m.group("who") or "").strip() or fallback_who
            if who_raw.lower() in _GENERIC_CALL_TITLES:
                who_raw = ""
            return {"kind": "missed", "video": k == "video", "count": max(1, count), "caller_raw": who_raw}
        m = _INCOMING_CALL_RE.fullmatch(phrase)
        if m:
            k = (m.group("kind1") or m.group("kind2") or m.group("kind3") or m.group("kind4") or "").lower()
            who_raw = (m.group("who") or "").strip() or fallback_who
            if who_raw.lower() in _GENERIC_CALL_TITLES:
                who_raw = ""
            return {"kind": "incoming", "video": k == "video", "count": 1, "caller_raw": who_raw}
    return None


def call_info(item: dict) -> dict | None:
    """Return structured call metadata {'kind': 'missed'|'incoming', 'video': bool, 'count': int, 'caller': str, 'label': str}
    if `item` is a voice/video call notification (WhatsApp, Telegram, Discord, KDE Connect, etc.), else None."""
    app = item.get("app", "")
    if not _is_chat(app) and "telepon" not in app.lower() and "phone" not in app.lower():
        return None
    parsed = _parse_call_fields(item.get("summary", ""), item.get("body", ""))
    if not parsed:
        return None
    label = _label(app)
    caller = _format_caller_name(parsed["caller_raw"]) if parsed["caller_raw"] else "seseorang"
    return {
        "kind": parsed["kind"],
        "video": parsed["video"],
        "count": parsed["count"],
        "caller": caller,
        "label": label,
    }


def is_call(item: dict) -> bool:
    return call_info(item) is not None

ANNOUNCE = None                 # set by main (core.announce): new messages are said out loud
GATHER_SECONDS = 8              # burst messages arriving within 8 s are grouped into one announcement
PERSON_GAP = 5 * 60             # the same chat is announced again only after this long...
GROUP_GAP = 15 * 60             # ...a group even less often
PRIORITY_GAP = 90               # priority contacts (config.PRIORITY_CONTACTS) have a shorter repeat cooldown
WAIT_FOR_PAUSE = 60             # the user is talking with Digidaw: wait this long for a pause, then stay quiet
OFFER_SECONDS = 45              # "Mau saya bacakan?" can be answered with a plain "ya" for this long

_items: collections.deque = collections.deque(maxlen=MAX_KEPT)    # newest last
_kept_file = None               # set by start: what came in stays known after a restart, for KEEP_SECONDS. (Tests and other processes never write it.)
_keep_timer = None
_lock = threading.Lock()
_proc: subprocess.Popen | None = None
_started = False
_waiting: list[dict] = []       # new messages not announced yet
_timer: threading.Timer | None = None
_announcing = threading.Lock()  # one announcement at a time
_told: dict[str, float] = {}    # chat -> when it was last announced
_offer = {"until": 0.0, "senders": "", "again": False, "app": "", "at": 0.0}
_last_chat = {"name": "", "app": "", "at": 0.0}   # the chat the user last heard about ("balas: …" goes there)


def _label(app: str) -> str:
    key = app.lower().strip()
    for name, label in LABEL.items():
        if name in key:
            return label
    return app.strip() or "aplikasi"


def _is_chat(app: str) -> bool:
    key = app.lower()
    return any(c in key for c in CHAT_APPS)


def note_chat(item: dict):
    """The user just heard about this chat (announced or read out): a "balas …" now answers it."""
    if _is_chat(item.get("app", "")):
        _last_chat.update(name=_chat(item)[0], app=item["app"], at=time.time())


def known_chats() -> list[str]:
    """The chats messages came from lately, newest first ("Toko Buku", "Budi"): where a spoken name ends in
    "kirim pesan ke bisnis oke saya datang"."""
    names: list[str] = []
    if _last_chat["name"]:
        names.append(_last_chat["name"])
    for item in reversed(list(_items)):
        if _is_chat(item["app"]):
            who = _chat(item)[0]
            if who and who not in names:
                names.append(who)
    return names


def app_of_chat(name: str) -> str:
    """The app this chat's latest message came in on ("" when none did lately): "balas ke Rina" goes back the same way."""
    wanted = name.strip().lower()
    for item in reversed(list(_items)):
        if wanted and _is_chat(item["app"]) and wanted in _chat(item)[0].lower():
            return item["app"]
    return ""


def last_chat(max_age: float = 15 * 60) -> dict | None:
    """{"name", "app", "label"} of the chat the user last heard about, if that was recently."""
    if _last_chat["name"] and time.time() - _last_chat["at"] <= max_age:
        return {"name": _last_chat["name"], "app": _last_chat["app"], "label": _label(_last_chat["app"])}
    return None


# direction marks and zero-width characters chat apps put around names ("sari\u200e"): invisible, but they break
# matching a name and show up as odd boxes in the log
INVISIBLE_RE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")


def _clean(text: str) -> str:
    """The text of a notification, as speech: no markup, one line."""
    text = re.sub(r"<[^>]+>", "", text or "")                               # notification markup (<b>, <a href>)
    text = text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
    text = INVISIBLE_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


_hooks: list = []               # fn(item) -> True when it announced the message itself (watchers.py)
# texts of messages read out loud: the log file leaves them out (main._LogFile); the HUD still shows them
PRIVATE_TEXTS: collections.deque = collections.deque(maxlen=60)
_chat_burst: collections.deque = collections.deque(maxlen=15)
_last_focus_dnd_offer = 0.0
FOCUS_DND_COOLDOWN = 3 * 3600


def _maybe_offer_focus_dnd(now: float):
    """When >=5 chat messages arrive within 2 minutes while the user is actively coding (VS Code / active coding agent)
    and Do Not Disturb is off, politely offer once to enable DND."""
    global _last_focus_dnd_offer
    if now - _last_focus_dnd_offer < FOCUS_DND_COOLDOWN or ANNOUNCE is None:
        return
    recent = [t for t in _chat_burst if now - t <= 120]
    if len(recent) < 5:
        return
    try:
        import agent_monitor
        import core
        import pc_control
        import presence
        import safety
        import screen_context
        active_core = core.get_active()
        if active_core and (getattr(active_core, "_boot_dormant", False) or active_core.is_paused()):
            return
        if presence.is_away() or safety.has_pending() or _do_not_disturb():
            return
        fg = screen_context.foreground() or {}
        fg_ident = f"{fg.get('class', '')} {fg.get('process', '')}".lower()
        coding_now = any(k in fg_ident for k in ("code", "vscodium", "antigravity", "cursor", "zed")) or \
            any(a.get("state") == "working" for a in agent_monitor.snapshot())
        if not coding_now:
            return
        _last_focus_dnd_offer = now
        import persona
        asking = persona._pronouns(f"{T}, notifikasi cukup ramai sementara Anda sedang fokus koding. Mau saya aktifkan Jangan Ganggu dulu?")
        safety.guard(
            "mengaktifkan mode Jangan Ganggu",
            lambda: pc_control.do_not_disturb(on=True),
            always=True,
            proactive_offer=True,
            asking=asking,
            on_cancel=lambda: f"Baik, {T}.",
        )
        ANNOUNCE(asking, "info", listen=config.FOLLOWUP_SECONDS, push=False)
    except Exception:
        pass


def on_new(fn):
    """fn(item) runs for every new notification; when it returns True the usual "ada pesan dari …" is skipped."""
    if fn not in _hooks:
        _hooks.append(fn)


def _keep_soon():
    """Saved a moment later: messages come in bunches."""
    global _keep_timer
    if _kept_file is None or (_keep_timer is not None and _keep_timer.is_alive()):
        return
    _keep_timer = threading.Timer(2.0, _keep_now)
    _keep_timer.daemon = True
    _keep_timer.start()


def _keep_now():
    if _kept_file is None:
        return
    try:
        with _lock:
            items = [dict(i) for i in _items]
        storage.save_json(_kept_file, items, mode=storage.PRIVATE)
    except OSError as e:
        diag.warn_once("notifications.keep", "pesan masuk tidak bisa disimpan", e)


def _load_kept(path):
    """What came in before the restart (the private logs folder, gone after KEEP_SECONDS)."""
    global _kept_file
    _kept_file = path
    cutoff = time.time() - KEEP_SECONDS
    with _lock:
        for item in storage.load_json(path, []):
            if isinstance(item, dict) and item.get("at", 0) >= cutoff and {"app", "summary", "body", "read"} <= set(item) \
                    and not _own_status(item["app"], item["summary"], item.get("body", "")):
                _items.append(item)


def _unread_in_titles(wanted: str = "") -> list[tuple[str, int]]:
    """(chat app, its own unread count): WhatsApp's window says "(26)" while its notifications may never have reached Digidaw."""
    import window_manager
    found: dict[str, int] = {}
    try:
        windows = window_manager._windows()
    except Exception:
        return []
    for w in windows:
        app = f"{w.get('class', '')} {w.get('process', '')}"
        count = UNREAD_RE.search(w.get("title", ""))
        if count and _is_chat(app):
            label = _label(app)
            if not wanted or wanted in label.lower():
                found[label] = max(found.get(label, 0), int(count[1]))
    return list(found.items())


_CHAT_STATUS_NOISE_RE = re.compile(
    r"^(?:download(?:ing| complete|s|ed)?|unduhan selesai|mengunduh|file (?:saved|downloaded)|"
    r"berkas disimpan|disimpan ke|upload(?:ing| complete)?|mengunggah|backup|cadangan|"
    r"checking for (?:new )?messages?|memeriksa pesan baru|syncing|menyinkronkan|"
    r"connecting|menghubungkan|logged in|masuk sebagai|web whatsapp|whatsapp web)\b",
    re.IGNORECASE,
)


def _own_status(app: str, summary: str, body: str = "") -> bool:
    """A chat app talking about itself or file-transfer toasts ('WhatSie: Restore...', 'Download complete') isn't a message."""
    if _parse_call_fields(summary, body) is not None:
        return False
    if not _is_chat(app):
        return False
    s = summary.strip()
    return s.lower() == app.strip().lower() or bool(_CHAT_STATUS_NOISE_RE.match(s))


def _is_osd_spam(app: str, summary: str, body: str) -> bool:
    """Filter out desktop OSD feedback (e.g. notify-send 'Volume Level:: 75%', 'Brightness', 'Now Playing')."""
    combined = f"{summary} {body}".lower().strip()
    if any(k in combined for k in ("volume level", "audio level", "brightness level", "backlight level")):
        return True
    if re.search(r"^(?:volume(?:\s*level)?|brightness|kecerahan|backlight|audio)\s*[:=]*\s*\d+%?", combined, re.IGNORECASE):
        return True
    if app.lower() in ("notify-send", "osd", "avizo", "swayosd", "wob", "playerctl"):
        if re.match(r"^(?:volume|brightness|kecerahan|backlight|audio|selamat datang|now playing|sedang diputar)\b", summary.strip(), re.IGNORECASE):
            return True
    return False


def _add(app: str, summary: str, body: str, replaces: int = 0):
    app, summary, body = (app or "").strip(), _clean(summary), _clean(body)
    if not (summary or body) or any(i in app.lower() for i in IGNORED_APPS) or _own_status(app, summary, body) or _is_osd_spam(app, summary, body):
        return
    now = time.time()
    cinfo_new = call_info({"app": app, "summary": summary, "body": body})
    with _lock:
        for item in list(_items)[-12:]:           # the same notification shown twice (an update, a retry)
            if item["app"] == app and item["summary"] == summary and item["body"] == body and now - item["at"] < 4:
                return
        if cinfo_new and cinfo_new["kind"] == "missed":
            # Supersede earlier unread ringing ("Panggilan suara masuk") or older cumulative missed-call badge from the same caller
            for old in _items:
                if old.get("read"):
                    continue
                old_c = call_info(old)
                if old_c and old_c["caller"].lower() == cinfo_new["caller"].lower() and old_c["label"] == cinfo_new["label"]:
                    if old_c["kind"] == "incoming" or (old_c["kind"] == "missed" and cinfo_new["count"] > 1):
                        old["read"] = True
                        if old in _waiting:
                            _waiting.remove(old)
        item = {"app": app, "summary": summary, "body": body, "at": now, "read": False}
        _items.append(item)
    _keep_soon()
    taken = False
    for fn in list(_hooks):
        try:
            taken = bool(fn(item)) or taken
        except Exception as e:
            diag.warn_once("notifications.hook", "pemantau pesan (kabari saya kalau …) gagal", e)
    cinfo = call_info(item)
    if _is_chat(app) and cinfo is None:
        _chat_burst.append(now)
        _maybe_offer_focus_dnd(now)
    announce = not taken and (_is_chat(app) or cinfo is not None) and ANNOUNCE is not None and config.ANNOUNCE_MESSAGES != "off"
    if announce:
        try:
            import tts
            tts.prewarm()                    # warm Edge WebSockets while GATHER_SECONDS counts down (3.2 s -> ~0.6 s)
        except Exception:
            pass
        with _lock:
            _waiting.append(item)
        urgent = cinfo is not None and cinfo["kind"] == "incoming"
        _schedule(0.8 if urgent else GATHER_SECONDS)


# ───────────────────────────── listener ─────────────────────────────

def _die_with_parent():
    """The listener must not outlive Digidaw (the service keeps child apps alive across restarts)."""
    try:
        ctypes.CDLL("libc.so.6").prctl(1, signal.SIGTERM)           # PR_SET_PDEATHSIG
    except Exception:
        pass


def _handle(line: str):
    try:
        msg = json.loads(line)
    except ValueError:
        return
    if msg.get("member") != "Notify" or msg.get("type") != "method_call":
        return
    data = (msg.get("payload") or {}).get("data") or []
    if len(data) >= 5:
        _add(str(data[0]), str(data[3]), str(data[4]), int(data[1] or 0))


_listen_gen = 0
_listen_wake = threading.Event()


def _listen(gen: int = 0):
    global _proc
    delay = 2
    while gen == _listen_gen:
        try:
            proc = subprocess.Popen(["busctl", "--user", "monitor", "--json=short", "--match", MATCH],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                    text=True, preexec_fn=_die_with_parent)
            if gen != _listen_gen:
                proc.terminate()
                return
            _proc = proc
            started = time.time()
            for line in proc.stdout:
                if gen != _listen_gen:
                    break
                _handle(line)
            proc.wait()
            delay = 2 if time.time() - started > 60 else min(delay * 2, 120)
        except OSError:
            delay = min(delay * 2, 120)
        if gen != _listen_gen:
            return
        _listen_wake.wait(delay)
        _listen_wake.clear()


def restart() -> bool:
    """Safely replace a dead/stalled busctl monitor without leaking duplicate listener threads."""
    global _started, _listen_gen, _proc
    if not shutil.which("busctl"):
        return False
    if not _started:
        start()
        time.sleep(0.15)
        return bool(_proc is not None and _proc.poll() is None)
    with _lock:
        _listen_gen += 1
        my_gen = _listen_gen
        old = _proc
        _proc = None
    _listen_wake.set()
    if old is not None and old.poll() is None:
        try:
            old.terminate()
        except OSError:
            pass
    threading.Thread(target=_listen, args=(my_gen,), daemon=True, name=f"notifications-{my_gen}").start()
    time.sleep(0.2)
    return bool(_proc is not None and _proc.poll() is None)


def start():
    """Start listening in the background (Linux with busctl; elsewhere nothing happens)."""
    from pathlib import Path
    _load_kept(Path(config.LOG_DIR) / "notifications.json")
    global _started, _listen_gen
    if _started or not shutil.which("busctl"):
        return
    _started = True
    _listen_gen += 1
    my_gen = _listen_gen
    threading.Thread(target=_listen, args=(my_gen,), daemon=True, name="notifications").start()
    atexit.register(lambda: _proc and _proc.poll() is None and _proc.terminate())


# ───────────────────────────── reading them out ─────────────────────────────

def _fresh() -> list[dict]:
    cutoff = time.time() - KEEP_SECONDS
    with _lock:
        return [i for i in _items if i["at"] >= cutoff]


def _call_sentence(item: dict, with_time: bool = False) -> str:
    info = call_info(item)
    if not info:
        return ""
    vid = "video " if info["video"] else ""
    cnt = f"{info['count']} " if info["count"] > 1 else ""
    when = f" pukul {time.strftime('%H.%M', time.localtime(item.get('at', time.time())))}" if with_time else ""
    if info["kind"] == "incoming":
        return f"Panggilan {vid}masuk dari {info['caller']} di {info['label']}{when}"
    return f"{cnt}Panggilan {vid}masuk tidak terjawab dari {info['caller']} di {info['label']}{when}".replace("  ", " ")


def _sentence(item: dict) -> str:
    """'Budi Santoso: Besok jadi ketemu?' — and for a group message 'Sari di Grup Kuliah: …'."""
    c_sent = _call_sentence(item)
    if c_sent:
        return c_sent
    who, text = item["summary"], item["body"]
    if _is_chat(item["app"]):
        m = re.match(r"^([^:]{1,40}):\s+(.+)$", text)                 # a group: the title is the group's name
        if m and who and m.group(1) != who:
            return f"Dari {m.group(1)} di {who}: {_trim(m.group(2))}"
        if who and text:
            return f"Dari {who}: {_trim(text)}"
    if who and text:
        return f"{who}: {_trim(text)}"
    return _trim(who or text)


def _trim(text: str) -> str:
    text = text if len(text) <= MAX_CHARS else text[:MAX_CHARS].rsplit(" ", 1)[0] + " dan seterusnya"
    if len(text) >= 4 and text not in PRIVATE_TEXTS:
        PRIVATE_TEXTS.append(text)          # someone's message: kept out of the log
    return text


def _from(item: dict, names: list[str]) -> bool:
    """Is the notification from one of these people or groups (the chat, or the sender inside a group)?"""
    if not names:
        return True
    info = call_info(item)
    caller = info["caller"] if info else ""
    m = re.match(r"^([^:]{1,40}):\s", item["body"])
    who = f"{item['summary']} | {m.group(1) if m else ''} | {caller}".lower()
    return any(n in who for n in names)


def is_priority(item: dict) -> bool:
    """Is this notification from one of config.PRIORITY_CONTACTS?"""
    contacts = [str(c).strip().lower() for c in (getattr(config, "PRIORITY_CONTACTS", None) or []) if str(c).strip()]
    return bool(contacts) and _from(item, contacts)


def read_notifications(app: str = "", messages_only: bool = False, include_read: bool = False, sender: str = "",
                       ask_first: bool = False, calls_only: bool = False) -> str:
    """Read out the notifications that came in on this PC: who sent it and what it says (WhatsApp, Telegram,
    email, any app). Use for "cek pesan masuk", "ada notifikasi apa", "bacakan pesan WhatsApp", "cek telepon masuk".
    app: only this app ("whatsapp", "telegram"...); empty = all apps.
    messages_only: only chat and email apps (for "pesan masuk"). include_read: also the ones already read out
    ("baca ulang", "bacakan lagi"). sender: only from this person or group ("Rina", "Kelas TI"; several:
    "Rina, Budi"), for "bacakan pesan dari Rina". ask_first: the user only asked WHETHER there are messages
    ("apakah ada pesan masuk"): with many, how many and from whom, and an offer to read them.
    calls_only: only voice/video calls (incoming or missed calls, e.g. "apakah ada telepon masuk", "cek panggilan tak terjawab")."""
    said = _reading(app, messages_only, include_read, sender, ask_first=ask_first, calls_only=calls_only)
    _keep_soon()
    return said


def _reading_calls(wanted: str, names: list[str], include_read: bool, mark: bool) -> str:
    all_calls = [i for i in _fresh()
                 if is_call(i)
                 and (not wanted or wanted in _label(i["app"]).lower() or wanted in i["app"].lower())
                 and _from(i, names)]
    unread_calls = [i for i in all_calls if not i["read"]]
    target = all_calls if include_read else unread_calls
    if target:
        chosen = target[-MAX_READ:]
        if mark:
            with _lock:
                for item in chosen:
                    item["read"] = True
            note_chat(chosen[-1])
        clause = _call_clause(chosen)
        return f"Ada {clause}, {T}."
    if all_calls:
        last_item = all_calls[-1]
        desc = _call_sentence(last_item, with_time=True)
        desc_low = desc[:1].lower() + desc[1:] if desc else ""
        return f"Belum ada panggilan baru lagi, {T}. Yang terakhir tadi ada {desc_low}."
    app_part = f" di {_label(wanted)}" if wanted else ""
    return f"Belum ada panggilan masuk atau panggilan tidak terjawab{app_part}, {T}."


def _reading(app: str = "", messages_only: bool = False, include_read: bool = False, sender: str = "",
             mark: bool = True, ask_first: bool = False, calls_only: bool = False, exclude_calls: bool = False) -> str:
    """read_notifications' answer; mark=False only words it (the voice gets ready before "ya" is said)."""
    wanted = _label(app).lower() if app.strip() else ""
    names = [n.strip().lower() for n in sender.split(",") if n.strip()]
    if calls_only:
        return _reading_calls(wanted, names, include_read, mark)
    items = [i for i in _fresh()
             if (include_read or not i["read"])
             and (not exclude_calls or not is_call(i))
             and (not wanted or wanted in _label(i["app"]).lower() or wanted in i["app"].lower())
             and (not messages_only or _is_chat(i["app"]) or is_call(i)) and _from(i, names)]
    kind = _label(app) if wanted else ("pesan" if messages_only else "notifikasi")
    if names and not items:
        return f"Tidak ada {kind} baru dari {sender.strip()}, {T}."
    if not items:
        earlier = [i for i in _fresh() if i["read"] and (not exclude_calls or not is_call(i))
                   and (not wanted or wanted in _label(i["app"]).lower())
                   and (not messages_only or _is_chat(i["app"]))]
        if earlier and not include_read:
            if mark:                     # ("iya" got "kurang jelas" twice: nothing connected the answer to this question)
                offer_reading(sender, again=True, app=app)
            return f"Tidak ada {kind} baru, {T}. Mau saya bacakan ulang {len(earlier)} yang tadi?"
        marked = _unread_in_titles(wanted) if messages_only or wanted else []
        if marked:
            counts = ", ".join(f"{label} menandai {count} belum dibaca" for label, count in marked)
            return f"Belum ada {kind} baru yang sampai ke saya, {T}, tetapi {counts}. Ucapkan buka {marked[0][0]} untuk melihatnya."
        return f"Belum ada {kind} yang masuk, {T}."

    calls = [i for i in items if is_call(i)]
    msgs = [i for i in items if not is_call(i)]
    if calls and not msgs:
        chosen_calls = calls[-MAX_READ:]
        if mark:
            with _lock:
                for item in chosen_calls:
                    item["read"] = True
            note_chat(chosen_calls[-1])
        return f"Ada {_call_clause(chosen_calls)}, {T}."

    if ask_first and not names and not include_read and len(msgs) >= ASK_FIRST_FROM:
        # "Apakah ada pesan masuk" was answered with eight messages read out and "Ada 12 yang lebih lama", until the user cut it off
        # (16.32 on 21 Nov). Asked whether there are any: how many, from whom, and "Mau saya bacakan?" ("ya" reads them)
        counts = collections.Counter(_name(i) for i in msgs)
        labels = {_label(i["app"]) for i in msgs}
        label = f" {next(iter(labels))}" if len(labels) == 1 else ""
        who = f"semuanya dari {next(iter(counts))}" if len(counts) == 1 else _join([f"{n} dari {name}" for name, n in counts.most_common()])
        call_prefix = f"Ada {_call_clause(calls)}, serta " if calls else "Ada, "
        if mark:
            if calls:
                with _lock:
                    for c in calls:
                        c["read"] = True
            offer_reading(sender, app=app, exclude_calls=True)
        if calls:
            return f"{call_prefix}{len(msgs)} pesan{label} belum dibaca, {who}, {T}. Mau saya bacakan pesannya?"
        return f"Ada, {T}: {len(msgs)} pesan{label} belum dibaca, {who}. Mau saya bacakan?"
    chosen = msgs[-MAX_READ:] if calls else items[-MAX_READ:]
    call_head = ""
    if calls:
        call_head = f"Ada {_call_clause(calls)}, {T}. "
        if mark:
            with _lock:
                for c in calls:
                    c["read"] = True
    if names:                  # "bacakan pesan dari Rina": just what she wrote ("Dari Rina: …? Lalu, …")
        said, last = [], ""
        for item in chosen:
            head, _, text = _sentence(item).partition(": ")
            line = f"Lalu, {text}" if head == last and text else f"{head}: {text}" if text else head
            said.append(line if line.endswith((".", "?", "!")) else line + ".")
            last = head
        if mark:
            with _lock:
                for item in chosen:
                    item["read"] = True
            note_chat(chosen[-1])
        older = len(msgs if calls else items) - len(chosen)
        return call_head + " ".join(said) + (f" Ada {older} yang lebih lama, belum saya bacakan." if older > 0 else "")
    by_app: dict[str, list[dict]] = {}
    for item in chosen:
        by_app.setdefault(_label(item["app"]), []).append(item)
    import persona
    parts = []
    for label, group in by_app.items():
        count = len(group)
        what = "pesan" if _is_chat(group[0]["app"]) else "notifikasi"
        who, lines = _read_group(group)
        many = f"{count} " if count > 1 else ""
        if len(by_app) == 1:
            # "Ada 8 pesan WhatsApp baru dari Abang Yopi, Tuan: ... Lalu, ..." (21 Nov it was "Ada 8 pesan baru, Tuan. WhatsApp, 8: Dari Abang
            # Yopi: ... Dari Abang Yopi: ...", the name eight times). The colon stays: what follows it is theirs (persona._pronouns)
            title_part = "" if call_head else f", {T}"
            parts.append(f"Ada {many}{what} {label} baru {who}{title_part}: {lines}" if who else f"Ada {many}{what} {label} baru{title_part}. {lines}")
        else:
            parts.append(f"Di {label} ada {count}, {who}: {lines}" if who else f"Di {label} ada {count}. {lines}")
    if mark:
        with _lock:
            for item in chosen:
                item["read"] = True
        note_chat(chosen[-1])
    reply = " ".join(parts)
    older = len(msgs if calls else items) - len(chosen)
    if older > 0:
        reply += persona._pronouns(f" Ada {older} yang lebih lama, belum saya bacakan.")
    if len(by_app) > 1:
        title_part = "" if call_head else f", {T}"
        reply = f"Ada {len(chosen)} {kind} baru{title_part}. " + reply
    return call_head + reply


def _read_group(group: list[dict]) -> tuple[str, str]:
    """Who wrote them all ("dari Abang Yopi", or "" when several did) and what was written, each sender named once in a row:
    "A. Lalu, B. Kemudian, C." / "Dari Rina: A. Lalu, B. Dari Budi: C." """
    said = [_sentence(i).partition(": ") for i in group]
    senders = {head for head, _, text in said if text}
    # (only chats say who: "Dari Rina"; another app's title is no sender)
    one = len(senders) == 1 and all(text and head.startswith("Dari ") for head, _, text in said)
    lines, last, more = [], None, 0
    for n, (head, _, text) in enumerate(said):
        if not text:
            line = head
        elif one and n == 0:
            line = text
        elif head == last:
            line = f"{('Lalu', 'Kemudian')[more % 2]}, {text}"
            more += 1
        else:
            line = f"{head}: {text}"
            more = 0
        lines.append(line if line.endswith((".", "?", "!")) else line + ".")
        last = head
    who = next(iter(senders)) if one else ""
    return (who[:1].lower() + who[1:]), " ".join(lines)


def clear_notifications() -> str:
    """Forget the notifications Digidaw has collected (not those on screen)."""
    with _lock:
        n = len(_items)
        _items.clear()
    _keep_soon()
    return f"{n} notifikasi saya lupakan, {T}."


# ───────────────────────────── saying it when it comes in ─────────────────────────────

def _chat(item: dict) -> tuple[str, bool]:
    """(chat, is_group). A group's notification has the group as its title and "Sari: halo" as its text (WhatsApp,
    Telegram); Discord puts the channel in the title: "Budi (#umum, Server)"."""
    info = call_info(item)
    if info:
        return info["caller"], False
    who, text = item["summary"], item["body"]
    m = re.match(r"^([^:]{1,40}):\s+(.+)$", text)
    if m and who and m.group(1) != who:
        return who, True
    if re.search(r"\(#[^)]*\)$", who):
        return who, True
    return who or _label(item["app"]), False


def _name(item: dict) -> str:
    info = call_info(item)
    if info:
        return info["caller"]
    who, group = _chat(item)
    digits = re.sub(r"\D", "", who)
    if len(digits) >= 8 and re.fullmatch(r"[+\d\s().-]+", who.strip()):       # ("+62 859-2421-1694 kirim pesan" was read out in full, 8 Nov)
        return f"nomor tak dikenal berakhiran {' '.join(digits[-4:])}"
    discord = re.match(r"^(.*?)\s*\(#[^,)]*(?:,\s*([^)]*))?\)$", who)        # "NotifyMe (#📢〢stream-info, IMPORTANT)": the channel's symbols were read out
    if discord:
        who_part = discord[1].strip()
        server = (discord[2] or "").strip()
        if server and re.fullmatch(r"(?:notifications?|notifikasi|discord|bot|system|alerts?|announce(?:ments)?|webhook)", who_part, re.IGNORECASE):
            return f"server {server}"
        return f"{who_part} di {server}" if server else who_part
    return f"grup {who}" if group and not re.match(r"(?:grup|group|gc)\b", who, re.IGNORECASE) else who


def _join(names: list[str], most: int = 3) -> str:
    """'Rina', 'Rina dan Budi', 'Rina, Budi, dan grup Kelas TI', 'Rina, Budi, dan 3 obrolan lain'."""
    if len(names) > most:
        names = names[:most - 1] + [f"{len(names) - most + 1} obrolan lain"]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + (", dan " if len(names) > 2 else " dan ") + names[-1]


def _call_clause(calls: list[dict]) -> str:
    """Natural spoken clause (without leading 'ada ' or trailing '.') describing 1+ call notifications:
    e.g. 'panggilan masuk tidak terjawab dari Budi di WhatsApp' or 'panggilan video masuk dari Rina di WhatsApp'."""
    now = time.time()
    paired = [(c, call_info(c)) for c in calls]
    paired = [(c, i) for c, i in paired if i is not None]
    if not paired:
        return ""
    raw_missed = [(c, i) for c, i in paired if i["kind"] != "incoming"]
    incoming: list[dict] = []
    missed: list[dict] = [i for _, i in raw_missed]
    missed_keys = {(i["caller"].lower(), i["label"]) for i in missed}
    for c, i in paired:
        if i["kind"] != "incoming":
            continue
        c_at = c.get("at", now)
        key = (i["caller"].lower(), i["label"])
        if now - c_at > 60:
            # No longer ringing: drop if a missed-call notification already covers this caller, else report as missed
            if key not in missed_keys:
                missed.append({**i, "kind": "missed"})
                missed_keys.add(key)
        elif key not in missed_keys:
            incoming.append(i)
    parts = []
    if incoming:
        callers = list(dict.fromkeys(i["caller"] for i in incoming))
        labels = list(dict.fromkeys(i["label"] for i in incoming))
        vid = "video " if all(i["video"] for i in incoming) else ""
        app_part = f" di {labels[0]}" if len(labels) == 1 else ""
        if len(callers) == 1:
            parts.append(f"panggilan {vid}masuk dari {callers[0]}{app_part}")
        else:
            parts.append(f"panggilan {vid}masuk dari {_join(callers)}{app_part}")
    if missed:
        callers = list(dict.fromkeys(i["caller"] for i in missed))
        labels = list(dict.fromkeys(i["label"] for i in missed))
        # When an app replaces/updates its missed-call counter ("2 panggilan tak terjawab"), take max per caller if single caller
        if len(callers) == 1:
            total = max(sum(1 for i in missed if i["count"] == 1), max((i["count"] for i in missed), default=1))
        else:
            total = sum(i["count"] for i in missed)
        vid = "video " if all(i["video"] for i in missed) else ""
        cnt = f"{total} " if total > 1 else ""
        app_part = f" di {labels[0]}" if len(labels) == 1 else ""
        if len(callers) == 1:
            parts.append(f"{cnt}panggilan {vid}masuk tidak terjawab dari {callers[0]}{app_part}")
        else:
            parts.append(f"{cnt}panggilan {vid}masuk tidak terjawab, dari {_join(callers)}{app_part}")
    return " serta ".join(parts)


def _msg_clause(items: list[dict]) -> str:
    """Natural spoken clause for chat text messages (without leading '{T}, ')."""
    names = [_name(i) for i in items]
    chats = list(dict.fromkeys(names))
    if len(chats) > 1:
        return f"ada {len(items)} pesan baru, dari {_join(chats)}"
    label, group = _label(items[0]["app"]), _chat(items[0])[1]
    if group:
        return f"ada {len(items)} pesan baru di {chats[0]}" if len(items) > 1 else f"ada pesan baru di {chats[0]}"
    return f"{chats[0]} mengirim {len(items)} pesan di {label}" if len(items) > 1 else f"ada pesan {label} dari {chats[0]}"


def announcement(items: list[dict]) -> str:
    """'Tuan, ada pesan WhatsApp dari Rina.' / 'Tuan, ada panggilan masuk tidak terjawab dari Budi di WhatsApp.' /
    'Tuan, ada 4 pesan baru, dari Rina, Budi, dan grup Kelas TI.' — who, never message text unless asked."""
    calls = [i for i in items if is_call(i)]
    msgs = [i for i in items if not is_call(i)]
    if calls and not msgs:
        return f"{T}, ada {_call_clause(calls)}."
    if calls and msgs:
        return f"{T}, ada {_call_clause(calls)}, serta {_msg_clause(msgs)}."
    return f"{T}, {_msg_clause(items)}."


def has_unread_messages(since: float = 0) -> bool:
    """True when there is at least one unread non-call chat message since `since` (worth asking 'Mau saya bacakan?')."""
    return any(not i["read"] and _is_chat(i["app"]) and not is_call(i) and i["at"] >= since for i in _fresh())


def mark_calls_read(since: float = 0):
    """Once missed calls were reported out loud (e.g. in welcome_back), mark them read so they don't repeat as unread."""
    changed = False
    with _lock:
        for item in _items:
            if not item["read"] and item["at"] >= since and is_call(item):
                item["read"] = True
                changed = True
    if changed:
        _keep_soon()


def unread_summary(since: float = 0) -> str:
    """'ada 3 pesan baru, dari Rina dan grup Kelas TI.' / 'ada panggilan masuk tidak terjawab dari Budi di WhatsApp.' —
    unread chat messages and missed calls that came in after `since` (for welcome_back); '' when there are none."""
    items = [i for i in _fresh() if not i["read"] and (_is_chat(i["app"]) or is_call(i)) and i["at"] >= since]
    if not items:
        return ""
    items.sort(key=lambda i: not is_priority(i))
    calls = [i for i in items if is_call(i)]
    msgs = [i for i in items if not is_call(i)]
    if calls and not msgs:
        return f"ada {_call_clause(calls)}."
    if calls and msgs:
        msg_part = (
            f"pesan {_label(msgs[0]['app'])} dari {_name(msgs[0])}"
            if len(msgs) == 1
            else f"{len(msgs)} pesan baru, dari {_join(list(dict.fromkeys(_name(i) for i in msgs)))}"
        )
        return f"ada {_call_clause(calls)}, serta {msg_part}."
    if len(msgs) == 1:
        return f"ada pesan {_label(msgs[0]['app'])} dari {_name(msgs[0])}."
    return f"ada {len(msgs)} pesan baru, dari {_join(list(dict.fromkeys(_name(i) for i in msgs)))}."


def _prune_told(now: float):
    cutoff = now - 24 * 3600
    for k in [k for k, t in list(_told.items()) if t < cutoff]:
        _told.pop(k, None)


def mark_told(since: float = 0):
    """The chats just named in a summary (the welcome back) count as announced: the next message from them isn't
    announced again right after it (the same name twice in a row)."""
    now = time.time()
    _prune_told(now)
    for item in _fresh():
        if not item["read"] and (_is_chat(item["app"]) or is_call(item)) and item["at"] >= since:
            _told[_chat(item)[0]] = now


def prepare_reading(senders: str = ""):
    """Digidaw just asked "Mau saya bacakan?": get the voice for the answer ready now, so "ya" is answered at once."""
    try:
        import tts
        text = _reading(messages_only=True, sender=senders, mark=False, exclude_calls=True)
        if text and not text.startswith(("Tidak ada", "Belum ada")):
            tts.prepare(text)
    except Exception:
        pass


def offer_reading(senders: str = "", again: bool = False, app: str = "", exclude_calls: bool = False):
    """Digidaw just asked "Mau saya bacakan?" about these chats ("Rina, Budi"; "" = all new messages): a plain
    "ya" now reads them. again: "bacakan ulang" (those already read). app: only this app's."""
    now = time.time()
    _offer.update(until=now + OFFER_SECONDS, senders=senders, again=again, app=app, exclude_calls=exclude_calls, at=now)


def offered_reading() -> dict:
    """What "ya" reads: the arguments of read_notifications."""
    what = {"messages_only": True}
    if _offer["senders"]:
        what["sender"] = _offer["senders"]
    if _offer["app"]:
        what["app"] = _offer["app"]
    if _offer["again"]:
        what["include_read"] = True
    return what


def offered() -> str | None:
    """A "ya" right now would answer "Mau saya bacakan?": the chats it was about ("" = all new messages); None = nothing
    was offered. Only looks. Whether a phrase is a command gets asked several times before it runs (hearing.level, core),
    and when this used the offer up, the first of those took it: "iya" was then ignored, and so was "bacakan" (6 Nov 16:19)."""
    return _offer["senders"] if time.time() < _offer["until"] else None


_declined = {"at": 0.0}


def decline_offer():
    """"Mau saya bacakan?" "Tidak.": no offer, and no other one about messages for a while (11.59 on 21 Nov: 18 s after "enggak" the welcome
    back asked again about the same sender's 3 messages)."""
    _declined["at"] = time.time()
    clear_offer()


def declined_lately(within: float = 180.0) -> bool:
    return time.time() - _declined["at"] < within


def clear_offer(older_than: float | None = None):
    """older_than: only an offer made before this moment (the answer to a command may itself offer something)."""
    if older_than is None or _offer["at"] < older_than:
        _offer["until"] = 0.0


def _schedule(delay: float):
    global _timer
    with _lock:
        if _timer is not None and delay < 1.5:
            _timer.cancel()
            _timer = None
        if _timer is None:
            _timer = threading.Timer(delay, _announce_waiting)
            _timer.daemon = True
            _timer.start()


def _do_not_disturb() -> bool:
    """The notification daemon is set to Do Not Disturb (swaync, mako, dunst)."""
    for argv, on in ((["swaync-client", "-D"], lambda o: o.strip() == "true"),
                     (["makoctl", "mode"], lambda o: "do-not-disturb" in o),
                     (["dunstctl", "is-paused"], lambda o: o.strip() == "true")):
        if shutil.which(argv[0]):
            try:
                if on(subprocess.run(argv, capture_output=True, text=True, timeout=2).stdout):
                    return True
            except (OSError, subprocess.SubprocessError):
                continue
    return False


def worth_telling(items: list[dict], front: dict | None = None, now: float | None = None) -> list[dict]:
    """The messages/calls to announce now: not read yet, not from a chat just announced (except incoming/missed calls,
    which use a short cooldown so a call right after a message is never suppressed), not from groups unless wanted
    (or from a priority contact or a call), and not from the chat app the user is looking at (front = the window in front)."""
    now = time.time() if now is None else now
    shown = " ".join(str((front or {}).get(k, "")) for k in ("class", "process", "title")).lower()
    from digidaw import workflow
    focus = workflow.focused(front)
    chosen = []
    for item in items:
        cinfo = call_info(item)
        who, group = _chat(item)
        prio = is_priority(item)
        if focus and not prio and cinfo is None:
            continue
        if item["read"] or (group and cinfo is None and config.ANNOUNCE_MESSAGES != "all" and not prio):
            continue
        if cinfo is not None:
            call_key = f"call:{cinfo['kind']}:{who}"
            gap = 12 if cinfo["kind"] == "incoming" else 45
            if now - _told.get(call_key, 0) < gap:
                continue
        else:
            gap = PRIORITY_GAP if prio else (GROUP_GAP if group else PERSON_GAP)
            if now - _told.get(who, 0) < gap:
                continue                     # just announced; still unread, so "cek pesan" reads it
        if shown and (_label(item["app"]).lower() in shown or item["app"].lower() in shown):
            continue                     # the user is looking at that app already
        chosen.append(item)
    chosen.sort(key=lambda i: (call_info(i) is None, not is_priority(i)))
    return chosen


def _announce_waiting():
    global _timer
    with _lock:
        _timer = None
    if not _announcing.acquire(blocking=False):
        return _schedule(10)             # still busy with the previous announcement
    try:
        with _lock:
            items, _waiting[:] = _waiting[:], []
        import presence
        if not items or ANNOUNCE is None or config.ANNOUNCE_MESSAGES == "off":
            return
        try:
            import screen_context
            front = screen_context.foreground()
        except Exception:
            front = None
        # (the log says why, never who: messages are not written to disk)
        quiet = "Anda sedang pergi, nanti diringkas" if presence.is_away() else presence.busy_reason(front)
        chosen = [] if quiet else worth_telling(items, front)
        if quiet:
            print(f"· {len(items)} pesan/panggilan baru tidak diumumkan ({quiet})")
        if not chosen:
            return
        said = {}
        has_msgs = any(not is_call(i) for i in chosen)

        def words() -> str:
            # worded when it is said, after the wait: a chat the welcome back just named (or is about to summarize) isn't announced again
            try:
                import core
                active_core = core.get_active()
                if active_core and getattr(active_core, "_welcome_pending", False):
                    said["chosen"] = []
                    return ""
            except Exception:
                pass
            cur = worth_telling(items, front)
            said["chosen"] = cur
            if not cur:
                return ""
            cur_msgs = [i for i in cur if not is_call(i)]
            cur_calls = [i for i in cur if is_call(i)]
            base = announcement(cur)
            if not cur_msgs:
                return base                  # pure voice/video call: never ask "Mau saya bacakan?"
            return base + (" Mau saya bacakan pesannya?" if cur_calls else " Mau saya bacakan?")

        listen_sec = config.FOLLOWUP_SECONDS if has_msgs else 0
        if ANNOUNCE(words, "message", listen=listen_sec, wait=WAIT_FOR_PAUSE, push=False):
            chosen = said["chosen"]
            cur_msgs = [i for i in chosen if not is_call(i)]
            cur_calls = [i for i in chosen if is_call(i)]
            now = time.time()
            _prune_told(now)
            for item in chosen:
                cinfo = call_info(item)
                if cinfo is not None:
                    _told[f"call:{cinfo['kind']}:{_chat(item)[0]}"] = now
                else:
                    _told[_chat(item)[0]] = now
            if cur_calls:
                with _lock:
                    for c in cur_calls:
                        c["read"] = True
                _keep_soon()
            note_chat(chosen[-1])
            if cur_msgs:
                senders = ", ".join(dict.fromkeys(_chat(i)[0] for i in cur_msgs))
                offer_reading(senders, exclude_calls=True)
                prepare_reading(senders)
        elif said and not said.get("chosen"):
            pass                         # announced meanwhile (the welcome back): nothing left to say
        else:
            why = "Anda sedang bicara dengan Digidaw"
            try:
                import core
                import sleep_assistant
                ac = core.get_active()
                if sleep_assistant.asleep():
                    why = "sedang mode tidur"
                elif ac and getattr(ac, "paused_until", 0):
                    why = "sedang mode senyap"
            except Exception:
                pass
            print(f"· {len(chosen)} pesan/panggilan baru tidak diumumkan ({why})")
    except Exception as e:
        print(f"[notifikasi] {e}")
    finally:
        _announcing.release()


def _fallback_chat_summary(items: list[dict]) -> str:
    """Offline / no-Ollama extractive summary grouped by chat so long group bursts stay brief."""
    by_chat: dict[str, list[str]] = {}
    for item in items:
        chat_label = _name(item)
        body = (item.get("body") or item.get("summary") or "").strip()
        if body:
            by_chat.setdefault(chat_label, []).append(_trim(body))
    parts = []
    for chat_label, msgs in list(by_chat.items())[:3]:
        latest = msgs[-1][:110]
        is_grp = chat_label.lower().startswith(("grup ", "group "))
        if len(msgs) > 1:
            parts.append(f"di {chat_label} ({len(msgs)} pesan, terakhir: {latest})" if is_grp
                         else f"dari {chat_label} ({len(msgs)} pesan, terakhir: {latest})")
        else:
            parts.append(f"di {chat_label}: {latest}" if is_grp else f"dari {chat_label}: {latest}")
    more = f", serta {len(by_chat) - 3} obrolan lain" if len(by_chat) > 3 else ""
    return f"Inti dari {len(items)} pesan masuk, {T}: " + "; ".join(parts) + more + "."


def summarize_notifications(app: str = "", sender: str = "", include_read: bool = False) -> str:
    """Summarize unread chat messages privately on this laptop (using ONLY the local Ollama model — private chat text
    is NEVER sent to cloud AI). Ideal for noisy group chats ('rangkum pesan masuk', 'ringkas chat grup')."""
    wanted = _label(app).lower() if app.strip() else ""
    names = [n.strip().lower() for n in sender.split(",") if n.strip()]
    items = [i for i in _fresh()
             if (include_read or not i["read"])
             and (not wanted or wanted in _label(i["app"]).lower() or wanted in i["app"].lower())
             and _is_chat(i["app"]) and _from(i, names)]
    if not items and not include_read:
        # If all recent messages were just read moments ago and user asks "rangkum pesan tadi", allow summarizing recent ones only when include_read is requested
        if names:
            return f"Tidak ada pesan baru dari {sender.strip()} untuk dirangkum, {T}."
        return f"Belum ada pesan baru yang perlu dirangkum, {T}."
    if not items:
        return f"Belum ada pesan yang masuk untuk dirangkum, {T}."

    chosen = items[-25:]
    calls_only_items = [i for i in chosen if is_call(i)]
    msg_items = [i for i in chosen if not is_call(i)]
    if calls_only_items and not msg_items:
        with _lock:
            for item in items:
                item["read"] = True
        note_chat(items[-1])
        _keep_soon()
        return f"Ada {_call_clause(calls_only_items)}, {T}."
    chosen = msg_items[-25:] if msg_items else chosen
    lines = []
    for item in chosen:
        text = (item.get("body") or "").strip()
        if len(text) >= 4 and text not in PRIVATE_TEXTS:
            PRIVATE_TEXTS.append(text)
        lines.append(f"[{_label(item['app'])}] {_sentence(item)}")

    with _lock:
        for item in items:
            item["read"] = True
    note_chat(items[-1])
    _keep_soon()

    summary = ""
    try:
        import local_llm
        if local_llm.available():
            sys_prompt = (
                "Kamu asisten pribadi yang merangkum pesan chat pengguna secara privat di perangkat lokal. "
                "Rangkum inti semua pesan berikut dalam 1 sampai 3 kalimat lisan Bahasa Indonesia yang alami, padat, dan jelas: "
                "sebutkan siapa atau grup apa yang membahas apa, serta pertanyaan atau keputusan penting bila ada. "
                "JANGAN memakai bullet, nomor, atau markdown, dan JANGAN mengarang isi di luar pesan."
            )
            user_prompt = f"Sapa pengguna paling banyak sekali dengan '{T}'. Daftar {len(chosen)} pesan:\n" + "\n".join(lines)
            summary = (local_llm.generate(sys_prompt, user_prompt, max_tokens=180, temperature=0.2) or "").strip()
            if summary and len(summary) >= 8 and summary not in PRIVATE_TEXTS:
                PRIVATE_TEXTS.append(summary)
    except Exception as e:
        diag.warn_once("notifications.summarize", "ringkasan lokal gagal, memakai ringkasan cepat", e)
        summary = ""

    return summary or _fallback_chat_summary(chosen)


AI_TOOLS = [read_notifications, summarize_notifications, clear_notifications]
