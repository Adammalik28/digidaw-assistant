"""Habits Digidaw learns by itself: what the user opens and plays, and words speech recognition keeps mishearing.

- usage ...... every app / website / song the user opens or plays is counted, so the AI knows the favourites
               ("sering membuka firefox") and an ambiguous name picks the app the user really uses.
- aliases .... "bukan itu, maksud saya hotspot" after "buka ho" teaches ho -> hotspot; from then on the misheard
               word is replaced before the command is understood. A few known mishearings are built in.
"""
import atexit
import json
import re
import threading
import time

import config
import storage

HABITS_FILE = config.STATE_DIR / "habits.json"
TOP_IN_PROMPT = 6
SHORTCUT_MIN_USES = 3
FAILED_RESULT = re.compile(r"tidak ditemukan|tidak ada|gagal|belum terpasang|tidak dikenal|error", re.IGNORECASE)
# misheard often enough to fix from the start; learned aliases are added to these
BUILTIN_ALIASES = {
    "white droid": "waydroid", "way droid": "waydroid", "wey droid": "waydroid", "weidroid": "waydroid",
    "white dro": "waydroid", "why droid": "waydroid", "wai droid": "waydroid", "waidroid": "waydroid",
    "buka get up": "buka github", "buka git hub": "buka github", "buka get hub": "buka github",
    "pindah ke wordpress": "pindah ke workspace", "ke work press": "ke workspace", "wordpres": "workspace",
    "wasap": "whatsapp", "watsap": "whatsapp", "whatsap": "whatsapp", "wapsi": "whatsapp",
    "work space": "workspace", "workspes": "workspace", "wokspace": "workspace",
    "aplikasi digital": "aplikasi digidaw", "jendela digital": "jendela digidaw",
    "buka file mana": "buka file manager", "tutup file mana": "tutup file manager", "file menejer": "file manager",
    "tutup tuner": "tutup thunar", "buka tuner": "buka thunar", "tutup semua tuner": "tutup thunar",
    "lampu kamera": "lampu ke merah",
    "word press": "workspace", "worps": "workspace", "warspace": "workspace",
}
SAVE_DEBOUNCE_SECONDS = 8.0

# Pre-compiled phonetic normalizers for recurring Indonesian STT mishearings (Google + local Whisper)
_WORKSPACE_NUM_RE = re.compile(
    r"\b(?:word|work|wor|war)\s*(?:ps|pes|space|spes|press|pres|eks|teks)\s*(\d{1,2})\b",
    re.IGNORECASE,
)
_TINDAKAN_WS_RE = re.compile(r"\btindakan\s+(.{1,40}?)\s+ke\s+workspace\b", re.IGNORECASE)
_PERINGKAT_CTRL_RE = re.compile(r"\bperingkat(?=\s+(?:kecerahan|volume|suara|layar|kipas)\b)", re.IGNORECASE)
_KE_ORDINAL_CTRL_RE = re.compile(
    r"(\b(?:kecerahan|layar|volume|suara|kipas)\b[^.!?]{0,25}?)\bke-(\d{1,3})\b",
    re.IGNORECASE,
)
_HAPUS_SANDI_RE = re.compile(r"^((?:digidaw[\s,]+)?(?:tolong\s+|coba\s+)?hapus\s+)sandi\s+(.{3,60})$", re.IGNORECASE)
TRACKED = {"open_application": ("app", "name"), "open_website": ("web", "site"), "play_youtube": ("music", "query"),
           "open_many": ("app", "names")}

# the name in a skill's result sentence: "Membuka Mousepad, KING." / "Memutar The Ronettes - Be My Baby, KING."
RESULT_NAME = {"open_application": re.compile(r"^(?:Membuka|Menjalankan) (.+?),"),
               "play_youtube": re.compile(r"^Memutar (.+?)(?: dalam mode mix)?,")}

_lock = threading.Lock()
_data: dict | None = None
_save_timer: threading.Timer | None = None
_save_dirty = False
_alias_cache: tuple = (None, None, None, None)   # (learned_id, learned_snapshot, compiled_re, lower_map)


def _load() -> dict:
    global _data
    if _data is None:
        _data = storage.load_json(HABITS_FILE, {})
        if not isinstance(_data, dict):
            _data = {}
        _data.setdefault("usage", {})
        _data.setdefault("aliases", {})
    return _data


def _save(immediate: bool = True):
    global _save_timer, _save_dirty
    if not immediate:
        _save_dirty = True
        if _save_timer is None:
            target_file = HABITS_FILE

            def _delayed():
                global _save_timer, _save_dirty
                with _lock:
                    _save_timer = None
                    if not _save_dirty or HABITS_FILE != target_file or _data is None:
                        return
                    _save_dirty = False
                    try:
                        storage.save_json(target_file, _data, backup=True, mode=storage.PRIVATE, indent=2)
                    except OSError:
                        pass

            t = threading.Timer(SAVE_DEBOUNCE_SECONDS, _delayed)
            t.daemon = True
            _save_timer = t
            t.start()
        return
    if _save_timer is not None:
        _save_timer.cancel()
        _save_timer = None
    _save_dirty = False
    try:
        storage.save_json(HABITS_FILE, _data, backup=True, mode=storage.PRIVATE, indent=2)
    except OSError:
        pass


def flush():
    with _lock:
        if _save_dirty and _data is not None:
            _save(immediate=True)


atexit.register(flush)


# ───────────────────────────── usage ─────────────────────────────

def record(tool: str, kwargs: dict, result: str):
    """Count a successful open / play (called for every tool call)."""
    if tool not in TRACKED or FAILED_RESULT.search(str(result)):
        return
    kind, arg = TRACKED[tool]
    values = kwargs.get(arg) or []
    resolved = RESULT_NAME.get(tool) and RESULT_NAME[tool].match(str(result))
    if resolved and not isinstance(values, list):
        values = resolved[1]            # what really opened / played, not the misheard words ("mouse" -> Mousepad)
    for value in (values if isinstance(values, list) else [values]):
        name = re.sub(r"^(?:https?://)?(?:www\.)?|\.(?:com|co\.id|id|org|net)(?:/.*)?$", "", str(value).lower().strip())
        if not name:
            continue
        if tool == "open_many":                 # each part was an app or a website
            import system_control
            kind = "web" if system_control._match_key(name, system_control.WEBSITES) else "app"
        with _lock:
            entry = _load()["usage"].setdefault(kind, {}).setdefault(name, {"count": 0, "last": 0})
            entry["count"] += 1
            entry["last"] = int(time.time())
    with _lock:
        _save(immediate=False)


def like(kind: str, name: str):
    """The user said this one is a favourite: counts as played often."""
    with _lock:
        entry = _load()["usage"].setdefault(kind, {}).setdefault(name.lower().strip(), {"count": 0, "last": 0})
        entry["count"] += 5
        entry["last"] = int(time.time())
        _save()


def usage_count(kind: str, name: str) -> int:
    with _lock:
        return _load()["usage"].get(kind, {}).get(name.lower().strip(), {}).get("count", 0)


def favourites(kind: str, n: int = TOP_IN_PROMPT) -> list[str]:
    with _lock:
        items = _load()["usage"].get(kind, {})
        ranked = sorted(items.items(), key=lambda kv: (kv[1]["count"], kv[1]["last"]), reverse=True)
    return [name for name, v in ranked[:n] if v["count"] >= 2]


def shortcuts(n: int = 6) -> list[dict]:
    """The apps and sites used most, for the HUD's buttons. Only what was opened a few times and is a name Digidaw knows:
    a misheard word that once opened something ("www") isn't a habit."""
    import resolver
    with _lock:
        usage = _load()["usage"]
        ranked = [(v["count"], v["last"], name) for kind in ("app", "web") for name, v in usage.get(kind, {}).items() if v["count"] >= SHORTCUT_MIN_USES]
    found = []
    for _, _, name in sorted(ranked, reverse=True):
        verdict, matches = resolver.resolve(name, ("app", "site"), sure_only=True)
        if verdict == "sure" and matches[0].key not in {f["key"] for f in found}:
            found.append({"key": matches[0].key, "label": matches[0].label, "command": f"buka {name}"})
        if len(found) >= n:
            break
    return found


# ───────────────────────────── aliases ─────────────────────────────

def aliases() -> dict[str, str]:
    with _lock:
        return {**BUILTIN_ALIASES, **_load()["aliases"]}


def learned_aliases() -> dict[str, str]:
    with _lock:
        return dict(_load()["aliases"])


def learn_alias(heard: str, meant: str, max_words: int = 3) -> bool:
    heard, meant = heard.lower().strip(), meant.lower().strip()
    if not heard or not meant or heard == meant or len(heard.split()) > max_words:
        return False
    with _lock:
        _load()["aliases"][heard] = meant
        _save()
    return True


def forget_alias(heard: str) -> bool:
    with _lock:
        found = _load()["aliases"].pop(heard.lower().strip(), None) is not None
        if found:
            _save()
    return found


def _compiled_alias_matcher():
    """Return (compiled_regex, lower_lookup) for all built-in + learned aliases, recompiling only when aliases change."""
    global _alias_cache
    with _lock:
        learned = _load()["aliases"]
        snap = tuple(learned.items())
        if _alias_cache[0] == id(learned) and _alias_cache[1] == snap and _alias_cache[2] is not None:
            return _alias_cache[2], _alias_cache[3]
        table = {k.lower(): v for k, v in BUILTIN_ALIASES.items()}
        for k, v in snap:
            table[str(k).lower()] = v
        ordered = sorted(table, key=len, reverse=True)
        pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(k) for k in ordered) + r")(?!\w)", re.IGNORECASE) if ordered else None
        _alias_cache = (id(learned), snap, pattern, table)
        return pattern, table


def _agenda_matches_tail(tail: str) -> bool:
    """True when `tail` shares a >=4-char word with an active agenda event title (disambiguates 'hapus sandi <event>' -> 'hapus agenda <event>')."""
    import sys as _sys
    ag = _sys.modules.get("agenda")
    events = getattr(ag, "_events", None) if ag is not None else None
    if not events:
        return False
    words = {w for w in re.findall(r"[a-z0-9]{4,}", tail.lower()) if w not in {"hari", "minggu", "bulan", "besok", "nanti", "saya", "tuan"}}
    if not words:
        return False
    for ev in list(events):
        title_words = set(re.findall(r"[a-z0-9]{4,}", str(ev.get("title") or "").lower()))
        if words & title_words:
            return True
    return False


def apply_aliases(text: str) -> str:
    """Replace misheard words/phrases (single compiled pass, whole words, longest first) + Indonesian desktop phonetic fixes."""
    if not text:
        return text
    pattern, table = _compiled_alias_matcher()
    if pattern is not None:
        text = pattern.sub(lambda m: table[m.group(0).lower()], text)
    text = _WORKSPACE_NUM_RE.sub(r"workspace \1", text)
    text = _TINDAKAN_WS_RE.sub(r"pindahkan \1 ke workspace", text)
    text = _PERINGKAT_CTRL_RE.sub("tingkatkan", text)
    text = _KE_ORDINAL_CTRL_RE.sub(r"\1ke \2", text)
    m = _HAPUS_SANDI_RE.match(text.strip())
    if m and _agenda_matches_tail(m.group(2)):
        text = f"{m.group(1)}agenda {m.group(2)}"
    return text


# ───────────────────────────── for the AI ─────────────────────────────

def prompt_hint() -> str:
    lines = []
    for kind, label in (("app", "aplikasi yang sering dibuka"), ("web", "situs yang sering dibuka"),
                        ("music", "lagu/musik yang sering diputar")):
        fav = favourites(kind)
        if fav:
            lines.append(f"- {label}: {', '.join(fav)}")
    learned = _load()["aliases"]
    if learned:
        lines.append("- kata yang sering salah dengar (sudah dikoreksi otomatis): "
                     + ", ".join(f"'{k}' = {v}" for k, v in list(learned.items())[-10:]))
    if not lines:
        return ""
    return ("\nKebiasaan user (dipelajari otomatis; pakai untuk menebak maksud yang ambigu, misalnya 'putar lagu "
            "favorit saya' atau nama aplikasi yang tidak jelas):\n" + "\n".join(lines))


def summary() -> str:
    """What Digidaw has learned, in words (for 'apa yang kamu pelajari tentang saya')."""
    import persona
    parts = []
    for kind, label in (("app", "Aplikasi favorit"), ("web", "Situs favorit"), ("music", "Musik favorit")):
        raw = favourites(kind, 8 if kind == "music" else 5)
        cleaned = []
        for item in raw:
            name = persona.song_title(item) if kind == "music" else persona.brand(item)
            if name and name.lower() not in {c.lower() for c in cleaned}:
                cleaned.append(name)
            if len(cleaned) >= 5:
                break
        if cleaned:
            parts.append(f"{label}: {', '.join(cleaned)}.")
    learned = _load()["aliases"]
    if learned:
        parts.append("Koreksi yang saya ingat: " + ", ".join(f"{k} berarti {v}" for k, v in learned.items()) + ".")
    return " ".join(parts) or "Saya belum mempelajari kebiasaan apa pun."
