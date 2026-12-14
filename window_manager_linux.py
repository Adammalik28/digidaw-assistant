"""Window management skills on Arch Linux (Hyprland): switch to, minimize, maximize, snap and close windows.

"hwnd" holds the Hyprland window address.
"""
import os
import re
import time

import config
import linux_desktop as ld

T = config.USER_TITLE
DIGIDAW_MARKERS = ("DIGIDAW",)   # console + HUD windows are skipped for "active window" actions
IGNORED_TITLES = {"", "Desktop"}


def _windows() -> list[dict]:
    """App windows, most recently used first."""
    return [w for w in ld.windows() if w["title"] not in IGNORED_TITLES]


def _is_digidaw(w: dict) -> bool:
    if w.get("pid") == os.getpid() or any(m in (w.get("title") or "") for m in DIGIDAW_MARKERS):
        return True
    cls = (w.get("class") or "").lower()
    # Chrome --app=http://127.0.0.1:8765/<page> --profile-directory=Digidaw generates
    # class names like "chrome-127.0.0.1__gesture-digidaw" or "127.0.0.1__agenda-digidaw"
    return bool(("127.0.0.1__" in cls or "localhost__" in cls) and ("digidaw" in cls or "8765" in cls))


def _names(w: dict) -> tuple[str, str]:
    return w["process"].lower(), w.get("class", "").lower()


def _find(name: str) -> dict | None:
    import system_control
    needle = name.lower().strip()
    # Digidaw's own windows are skipped, unless the user names them ("pindahkan digidaw ke workspace 3")
    wins = [w for w in _windows() if not _is_digidaw(w) or re.search(r"digidaw|\bhud\b", needle)]
    if re.search(r"digidaw|\bhud\b", needle):
        own = [w for w in wins if _is_digidaw(w)]
        if own:
            return own[0]
    key = system_control._match_key(needle, system_control.PROCESS_ALIASES)
    target = system_control.PROCESS_ALIASES[key] if key else needle.replace(" ", "")
    for w in wins:
        if target in _names(w):
            return w
    window = find_app(name) or find_minimized_app(name)   # the program before any title: a browser tab called "Discord" isn't Discord
    if window:
        return window
    # by its title: a word in it that starts with what was said, three letters or more. ("tutup Ti", a name cut off, closed whichever
    # window had "ti" anywhere in its title on 12 Nov, and Digidaw said "Ti sudah tertutup")
    by_title = re.compile(rf"(?<!\w){re.escape(needle)}") if len(needle) >= 3 else None
    for w in wins:
        if by_title and by_title.search(w["title"].lower()):
            return w
    for w in wins:
        if len(target) >= 3 and any(target in n for n in _names(w)):
            return w
    return None


def is_app_window(w: dict, name: str) -> bool:
    """Is this a window of that app? By the program, not by the title: a browser tab called "Discord" isn't Discord."""
    import resolver
    import system_control
    needle = name.lower().strip()
    needle = resolver.SHORT.get(needle, needle)
    targets = {needle.replace(" ", "")}
    if len(needle.split()) > 2:          # a sentence, not a name: "word ps 2 dan buka firefox" isn't Firefox
        return any(len(t) >= 3 and t in n for t in targets for n in _names(w))
    key = system_control._match_key(needle, system_control.PROCESS_ALIASES)
    if key:
        targets.add(str(system_control.PROCESS_ALIASES[key]).lower().removesuffix(".exe"))
    key = system_control._match_key(needle, system_control.APPS)
    if key:                              # any program that can stand in for it: WhatsApp may be WhatSie, Discord may be Vesktop
        programs = system_control.APPS[key]
        targets.update(os.path.basename(p).lower() for p in ([programs] if isinstance(programs, str) else programs) if "://" not in p)
    return any(len(t) >= 3 and t in n for t in targets for n in _names(w))


def find_app(name: str) -> dict | None:
    return next((w for w in _windows() if not _is_digidaw(w) and not w["workspace"].startswith("special:") and w.get("class") != "DigidawPlayer"
                 and is_app_window(w, name)), None)


def _is_minimized_ws(ws: str) -> bool:
    min_ws = getattr(ld, "MINIMIZED_WS", "special:digidaw-minimized")
    return ws in (min_ws, f"special:{min_ws}", "special:minimized")


def find_minimized_app(name: str) -> dict | None:
    return next((w for w in _windows() if not _is_digidaw(w) and w.get("class") != "DigidawPlayer"
                 and _is_minimized_ws(str(w.get("workspace", ""))) and is_app_window(w, name)), None)


def _target(name: str) -> dict | None:
    if name and name.strip():
        return _window_by_word(name) or _find(name)
    return next((w for w in _windows() if not _is_digidaw(w)), None)


def _target_by_sound(name: str) -> dict | None:
    """"tindakan diskor ke workspace 1": the name as it was heard. The resolver knows "diskor" is Discord; finding a window doesn't."""
    if not (name or "").strip():
        return None
    try:
        import resolver
        verdict, matches = resolver.resolve(name, ("window", "app"), sure_only=True)
        return _find(matches[0].key) if verdict == "sure" and matches else None
    except Exception:
        return None


HUD_WORDS = re.compile(r"(?:jendela |tampilan |layar )?(?:sistem(?:nya)?|system(?:nya)?|sistim(?:nya)?|dashboard(?:nya)?|hud(?:nya)?|h u d|ud|u d|uud(?:nya)?|u u d|hut|had|hood|panel digidaw|sistem digidaw|jendela digidaw|tampilan digidaw)")
MUSIC_WORDS = re.compile(r"(?:jendela |pemutar )?(?:musik(?:nya)?|musick(?:nya)?|music(?:nya)?|lagu(?:nya)?|pemutar(?: musik| lagu)?|player|youtube musik|youtube music)")


def _window_by_word(name: str) -> dict | None:
    """"pindahkan sistem ke workspace 1": "buka sistem" opens the HUD, so that's what it is. "pindahkan musik": the window the music plays in."""
    said = (name or "").lower().strip()
    if HUD_WORDS.fullmatch(said):
        own = [w for w in _windows() if _is_digidaw(w)]
        return next((w for w in own if w["title"].startswith("DIGIDAW HUD")), own[0] if own else None)
    if MUSIC_WORDS.fullmatch(said):
        return _music_window()
    return None


def _music_window() -> dict | None:
    windows = _windows()
    player = next((w for w in windows if w.get("class") == "DigidawPlayer"), None)
    if player:
        return player
    try:
        import media
        title = (media._player_target() or {}).get("title", "")
        media_alive = media._alive()
    except Exception:
        title, media_alive = "", False
    if title:
        clean_title = re.sub(r"^\(\d+\+?\)\s*", "", title).strip()
        hit = next((w for w in windows if (title in w["title"] or (clean_title and clean_title in w["title"])) and not _is_digidaw(w)), None)
        if hit:
            return hit
    # Dedicated music/media players or browser windows playing YouTube / YouTube Music
    yt_hit = next((w for w in windows if not _is_digidaw(w) and "youtube" in (w.get("title") or "").lower()), None)
    if yt_hit:
        return yt_hit
    app_hit = next(
        (w for w in windows if not _is_digidaw(w)
         and any(p in f"{w.get('process', '')} {w.get('class', '')}".lower() for p in ("spotify", "mpv", "vlc", "rhythmbox", "amberol"))),
        None,
    )
    if app_hit:
        return app_hit
    if media_alive:
        return next((w for w in windows if not _is_digidaw(w) and "chrom" in f"{w.get('process', '')} {w.get('class', '')}".lower()), None)
    return None


def _force_foreground(hwnd):
    ld.focus(hwnd)


def foreground_id():
    return ld.active_address()


def minimize(hwnd):
    ld.minimize(hwnd)


def close_window(w: dict):
    """Only this window, like clicking its X; the app and its other windows stay."""
    ld.close(w["hwnd"])


def close_windows_of(pids: set[int]) -> list[str]:
    """Send a normal close request (like clicking X) to every window owned by these processes."""
    closed = []
    for w in _windows():
        if w["pid"] in pids and not _is_digidaw(w):
            ld.close(w["hwnd"])
            closed.append(w["title"])
    return closed


# ───────────────────────────── multi-window disambiguation ─────────────────────────────

_pending_window: dict = {}      # {"action": "close"|"focus"|"move", "label": str, "name": str, "windows": list, "workspace": str, "follow": bool, "at": float}
WINDOW_CHOICE_SECONDS = 35
_ORDINAL_WORDS = {
    "1": 0, "satu": 0, "pertama": 0, "kesatu": 0, "ke-1": 0, "ke 1": 0, "awal": 0, "paling atas": 0,
    "2": 1, "dua": 1, "kedua": 1, "ke-2": 1, "ke 2": 1,
    "3": 2, "tiga": 2, "ketiga": 2, "ke-3": 2, "ke 3": 2,
    "4": 3, "empat": 3, "keempat": 3, "ke-4": 3, "ke 4": 3,
    "5": 4, "lima": 4, "kelima": 4, "ke-5": 4, "ke 5": 4,
    "terakhir": -1, "paling bawah": -1, "ujung": -1,
}
_WS_NUM_WORDS = {"satu": "1", "dua": "2", "tiga": "3", "empat": "4", "lima": "5",
                 "enam": "6", "tujuh": "7", "delapan": "8", "sembilan": "9", "sepuluh": "10"}


def parse_choice_index(text: str, count: int) -> int | None:
    """Return 0-based index (or negative index resolved against count) if `text` names an ordinal/number choice."""
    low = re.sub(r"[.,!?]", "", (text or "").lower()).strip()
    m = re.fullmatch(
        r"(?:tutup |pindah(?:kan)?(?: ke)? |hapus |batalkan |pilih )?"
        r"(?:yang |pilihan |opsi |terminal |jendela |aplikasi |alarm |timer |pengingat |acara |agenda )*"
        r"(?:nomor |no |urutan )?"
        r"(1|2|3|4|5|satu|dua|tiga|empat|lima|pertama|kesatu|kedua|ketiga|keempat|kelima|ke-?[1-5]|awal|paling atas|terakhir|paling bawah|ujung)"
        r"(?: (?:saja|aja|dong|deh|ya|tuh|itu))?",
        low,
    )
    if not m:
        return None
    key = m.group(1).replace("ke ", "ke-")
    idx = _ORDINAL_WORDS.get(key)
    if idx is None:
        return None
    if idx < 0:
        idx = count + idx
    return idx if 0 <= idx < count else None


def parse_window_qualifier(name: str) -> tuple[str, dict]:
    """Extract qualifiers like 'semua', 'di workspace 2', 'ini/aktif', 'kedua/nomor 2' from an app/window name."""
    s = (name or "").strip()
    low = s.lower()
    qual: dict = {"all": False, "workspace": "", "active": False, "index": None}
    if re.match(r"^(?:semua|seluruh)\s+", low):
        qual["all"] = True
        s = re.sub(r"^(?:semua|seluruh)\s+", "", s, flags=re.I).strip()
        low = s.lower()
    elif re.search(r"\s+(?:semua|semuanya|seluruhnya)$", low):
        qual["all"] = True
        s = re.sub(r"\s+(?:semua|semuanya|seluruhnya)$", "", s, flags=re.I).strip()
        low = s.lower()

    m_ws = re.search(r"\s+(?:yang\s+)?(?:di\s+|pada\s+)?(?:workspace|work space|ruang kerja|ws)\s*(\d+|satu|dua|tiga|empat|lima|enam|tujuh|delapan|sembilan|sepuluh)$", low)
    if m_ws:
        raw_ws = m_ws.group(1)
        qual["workspace"] = _WS_NUM_WORDS.get(raw_ws, raw_ws)
        s = s[:m_ws.start()].strip()
        low = s.lower()

    m_act = re.search(r"\s+(?:yang\s+)?(?:ini|aktif|sekarang|di depan)$", low)
    if m_act:
        qual["active"] = True
        s = s[:m_act.start()].strip()
        low = s.lower()

    m_ord = re.search(r"\s+(?:yang\s+)?(?:nomor\s+|no\s+)?(pertama|kesatu|kedua|ketiga|keempat|kelima|terakhir|ke-?[1-5]|[1-5])$", low)
    if m_ord:
        key = m_ord.group(1).replace("ke ", "ke-")
        qual["index"] = _ORDINAL_WORDS.get(key)
        s = s[:m_ord.start()].strip()

    return s, qual


def app_windows(name: str, pids: set[int] | None = None) -> list[dict]:
    """All open closable windows belonging to `name` (or `pids`)."""
    clean, _ = parse_window_qualifier(name)
    if not clean:
        return []
    wins = closable_windows()
    if pids:
        by_pid = [w for w in wins if w.get("pid") in pids]
        if not by_pid:
            return []
        return [w for w in wins if w.get("pid") in pids or is_app_window(w, clean)]
    return [w for w in wins if is_app_window(w, clean)]


def is_terminal_window(w: dict, label: str = "") -> bool:
    proc = (w.get("process") or "").lower()
    cls = (w.get("class") or "").lower()
    lbl = (label or "").lower()
    terms = ("terminal", "kitty", "konsol", "console", "alacritty", "wezterm", "foot", "konsole", "xterm")
    return proc in terms or cls in terms or lbl in terms


def _clean_terminal_title(title: str) -> str:
    """Shorten terminal window title for TTS / human readability (e.g. 'adam@adam: ~/Project/digidaw' -> 'digidaw')."""
    if not title:
        return ""
    t = title.strip()
    t = re.sub(r"^[\w.-]+@[\w.-]+[\s:~]*", "", t).strip()
    if t in ("", "~", "~/", "/"):
        return "home"
    if "/" in t or t.startswith("~"):
        cleaned = t.rstrip("/")
        folder = os.path.basename(cleaned)
        if folder and folder != "~":
            return folder
        return "home"
    parts = t.split()
    if parts:
        cmd = os.path.basename(parts[0])
        if cmd in ("nvim", "vim", "nano", "code", "vi", "emacs", "less", "more", "man") and len(parts) > 1:
            target = os.path.basename(parts[1])
            return f"{cmd} {target}" if target else cmd
        if cmd in ("python", "python3", "node", "bash", "sh") and len(parts) > 1 and not parts[1].startswith("-"):
            target = os.path.basename(parts[1])
            return target if target else cmd
        if len(parts) > 1 and parts[1].startswith("-"):
            return cmd
        if cmd.lower() in ("kitty", "bash", "zsh", "fish", "sh", "terminal", "konsole", "alacritty", "wezterm", "foot", "xterm"):
            return ""
        if len(parts) == 1:
            return cmd
    if t.lower() in ("kitty", "bash", "zsh", "fish", "sh", "terminal", "konsole", "alacritty", "wezterm", "foot", "xterm"):
        return ""
    t = re.sub(r"['\"`()]", "", t).strip()
    return t[:25]


def _window_short_desc(w: dict, label: str) -> str:
    ws = str(w.get("workspace", ""))
    ws_str = f"workspace {ws}" if ws and not ws.startswith("special:") else ""

    if is_terminal_window(w, label):
        short = _clean_terminal_title(w.get("title", ""))
        if short and ws_str:
            return f"{short} ({ws_str})"
        if short:
            return short
        if ws_str:
            return f"di {ws_str}"
        return label

    title = re.sub(r"\s+[—–-]\s+(?:Mozilla Firefox|Google Chrome|Chromium|Brave|Visual Studio Code|Code|Discord|Thunar)$", "", w.get("title", "")).strip()
    ws_part = f" ({ws_str})" if ws_str else ""
    if title and title.lower() not in (label.lower(), (w.get("process") or "").lower(), (w.get("class") or "").lower()):
        clean_title = re.sub(r"['\"`]", "", title).strip()[:35]
        return f"{clean_title}{ws_part}"
    return f"{label}{ws_part}"


def ask_which_window(action: str, label: str, name: str, windows: list[dict], workspace: str = "", follow: bool = False) -> str:
    _pending_window.clear()
    _pending_window.update(action=action, label=label, name=name, windows=list(windows),
                           workspace=workspace, follow=follow, at=time.time())
    descs = ", ".join(f"{i}. {_window_short_desc(w, label)}" for i, w in enumerate(windows[:5], 1))
    if action == "close":
        return f"Ada {len(windows)} {label} yang terbuka, {T}: {descs}. Mau tutup yang mana, atau semuanya?"
    if action == "move":
        return f"Ada {len(windows)} {label} yang terbuka, {T}: {descs}. Mau pindahkan yang mana ke workspace {workspace}, atau semuanya?"
    return f"Ada {len(windows)} {label} yang terbuka, {T}: {descs}. Mau pindah ke yang mana?"


def answer_which_window(cmd: str) -> str | None:
    """Handle the user's reply to 'Ada N Terminal yang terbuka ... Mau tutup/pindah yang mana?'."""
    if not _pending_window:
        return None
    if time.time() - _pending_window.get("at", 0) > WINDOW_CHOICE_SECONDS:
        _pending_window.clear()
        return None
    low = re.sub(r"[.,!?]", "", (cmd or "").lower()).strip()
    low = re.sub(r"^(?:jam|nomer|no|yang no|nomor)\s+0*(?=\d)", "nomor ", low)          # "jam 01": how Google wrote "satu" after "Mau tutup yang mana?" (8 Nov: it told the time)
    if not low:
        return None
    if re.fullmatch(r"(?:batal|batalkan|tidak jadi|nggak jadi|gak jadi|jangan|tidak|nggak|enggak|ga)(?: (?:usah|jadi|dulu|deh|dong|tuan))*", low):
        _pending_window.clear()
        return f"Baik, {T}, tidak jadi."

    info = dict(_pending_window)
    windows = info["windows"]
    label = info["label"]
    action = info["action"]
    workspace = info.get("workspace", "")
    follow = info.get("follow", False)

    # 1. "semua" / "semuanya" / "keduanya"
    if action in ("close", "move") and re.fullmatch(
        r"(?:tutup |pindahkan )?(?:semua|semuanya|seluruhnya|keduanya|dua-duanya|ketiganya|semua saja|semua aja)(?: (?:saja|aja|dong|deh|ya|tuan))*",
        low,
    ):
        _pending_window.clear()
        if action == "close":
            for w in windows:
                close_window(w)
            return f"Semua {len(windows)} jendela {label} sudah ditutup, {T}."
        for w in windows:
            ld.move_to_workspace(w["hwnd"], workspace, False)
        if follow:
            ld.switch_workspace(workspace)
        return f"Semua {len(windows)} jendela {label} dipindah ke workspace {workspace}, {T}."

    chosen = None
    # 2. Active window ("yang ini", "yang aktif", "terminal ini")
    if re.fullmatch(r"(?:tutup |pindah(?:kan)? )?(?:yang |jendela |terminal |aplikasi )?(?:ini|aktif|sekarang|di depan)(?: (?:saja|aja|dong|deh))?", low):
        chosen = windows[0]

    # 3. By workspace ("yang di workspace 2", "workspace 2")
    if chosen is None:
        m_ws = re.search(r"(?:workspace|work space|ruang kerja|ws)\s*(\d+|satu|dua|tiga|empat|lima|enam|tujuh|delapan|sembilan|sepuluh)\b", low)
        if m_ws:
            ws = _WS_NUM_WORDS.get(m_ws.group(1), m_ws.group(1))
            chosen = next((w for w in windows if str(w.get("workspace")) == ws), None)
            if chosen is None:
                _pending_window.clear()
                return f"Tidak ada {label} di workspace {ws}, {T}."

    # 4. By ordinal / number ("yang pertama", "nomor 2", "kedua", "terakhir")
    if chosen is None:
        idx = parse_choice_index(low, len(windows))
        if idx is not None:
            chosen = windows[idx]

    # 5. By title keyword ("yang htop", "downloads", "digidaw")
    if chosen is None:
        cleaned = re.sub(r"\b(?:tutup|pindah|pindahkan|ke|yang|di|terminal|jendela|aplikasi|saja|aja|dong|deh|ya)\b", " ", low).strip()
        if len(cleaned) >= 2:
            alt1 = cleaned.replace(" ", "-")
            alt2 = cleaned.replace("-", " ")
            matches = [w for w in windows if (
                cleaned in w.get("title", "").lower()
                or cleaned in _window_short_desc(w, label).lower()
                or alt1 in w.get("title", "").lower()
                or alt2 in w.get("title", "").lower()
                or _clean_terminal_title(w.get("title", "")).lower() in (cleaned, alt1, alt2)
            )]
            if len(matches) == 1:
                chosen = matches[0]

    if chosen is None:
        _pending_window.clear()
        return None

    _pending_window.clear()
    desc = _window_short_desc(chosen, label)
    if action == "close":
        close_window(chosen)
        if desc.startswith("di "):
            return f"{label} {desc} sudah ditutup, {T}."
        prefix = f"{label} " if not desc.lower().startswith(label.lower()) else ""
        return f"{prefix}{desc} sudah ditutup, {T}."
    if action == "move":
        if workspace.isdigit() and str(chosen.get("workspace")) == workspace:
            return f"{label} {desc} sudah ada di workspace {workspace}, {T}."
        if not ld.move_to_workspace(chosen["hwnd"], workspace, follow):
            return f"Gagal memindahkan {label}, {T}."
        prefix = f"{label} " if not desc.lower().startswith(label.lower()) else ""
        return f"{prefix}{desc} dipindah ke workspace {workspace}, {T}."
    _force_foreground(chosen["hwnd"])
    if desc.startswith("di "):
        return f"Beralih ke {label} {desc}, {T}."
    return f"Beralih ke {desc}, {T}."


def focus_window(name: str = "") -> str:
    """Switch to / bring to front an open window, matched by app or title
    (e.g. 'chrome', 'firefox', 'code', 'discord', 'spotify', 'youtube')."""
    if not (name or "").strip():         # (the screen agent called it with nothing, 8 Nov: "missing 1 required positional argument")
        return f"Jendela yang mana, {T}?"
    clean_name, qual = parse_window_qualifier(name)
    special = _window_by_word(clean_name or name)
    if special:
        _force_foreground(special["hwnd"])
        return f"Beralih ke {_spoken_name(special, clean_name or name)}, {T}."
    wins = app_windows(clean_name or name)
    if len(wins) > 1:
        label = SPOKEN_APP.get(_app_label(wins[0]).lower(), _app_label(wins[0]))
        if qual.get("workspace"):
            w = next((x for x in wins if str(x.get("workspace")) == qual["workspace"]), None)
            if not w:
                return f"Tidak ada {label} di workspace {qual['workspace']}, {T}."
            _force_foreground(w["hwnd"])
            return f"Beralih ke {_window_short_desc(w, label)}, {T}."
        if qual.get("index") is not None and -len(wins) <= qual["index"] < len(wins):
            w = wins[qual["index"]]
            _force_foreground(w["hwnd"])
            return f"Beralih ke {_window_short_desc(w, label)}, {T}."
        if len(wins) == 2 and foreground_id() == wins[0]["hwnd"]:
            _force_foreground(wins[1]["hwnd"])
            return f"Beralih ke {_window_short_desc(wins[1], label)}, {T}."
        return ask_which_window("focus", label, clean_name or name, wins)

    w = _find(clean_name or name)
    if not w:
        import screen_context            # "pindah ke YouTube" is often a browser tab, not a window
        if screen_context._browser_windows():
            result = screen_context.switch_tab(name)
            if not result.startswith("Tidak ada"):
                return result
        return f"Tidak ada jendela '{name}' yang terbuka, {T}."
    _force_foreground(w["hwnd"])
    return f"Beralih ke {_spoken_name(w, clean_name or name)}, {T}."


SPOKEN_APP = {"kitty": "Terminal", "alacritty": "Terminal", "foot": "Terminal", "thunar": "File manager",
              "whatsie": "WhatsApp", "wasistlos": "WhatsApp Bisnis", "code": "VS Code", "org.gnome.nautilus": "Files", "google-chrome": "Chrome"}


def _spoken_name(w: dict, asked: str) -> str:
    """How to say the window: 'Discord', or 'YouTube di Firefox' for a page; never a raw address such as
    'discordapp.com/app?_=1793…' or a long title."""
    label = SPOKEN_APP.get(_app_label(w).lower(), _app_label(w))
    title = re.sub(r"\s+[—–-]\s+(?:Mozilla Firefox|Google Chrome|Chromium|Brave|Discord)$", "", w["title"]).strip()
    asked = (asked or "").strip().lower()
    if not title or re.search(r"\w+\.\w{2,}/|https?://|\?_=", title) or asked in label.lower() or len(title) > 40:
        return label
    if title.lower() == _app_label(w).lower():
        return label                     # the title is only the app's own name ("WasIstLos"): not "WasIstLos di WhatsApp Bisnis"
    if asked and asked in title.lower() and asked not in label.lower():
        return f"{title} di {label}" if label.lower() not in title.lower() else title
    return label


_last_minimized: dict = {"hwnd": "", "title": "", "at": 0.0}


def window_action(action: str, name: str = "") -> str:
    """Manage a window. action: 'minimize', 'maximize', 'restore', 'close', 'snap_left',
    'snap_right', 'minimize_all' (show desktop). name: app or window title; empty = active window."""
    action = action.lower().strip()
    if action in ("minimize_all", "show_desktop", "desktop"):
        ld.show_desktop()
        return f"Pindah ke workspace kosong, {T}."

    if action == "restore" and not (name or "").strip():
        cand = ld.window_exists(_last_minimized["hwnd"]) if _last_minimized.get("hwnd") else None
        if not cand or not str(cand.get("workspace", "")).startswith("special:"):
            cand = next((x for x in _windows() if not _is_digidaw(x) and _is_minimized_ws(str(x.get("workspace", "")))), None)
        if cand:
            ld.focus(cand["hwnd"])
            _last_minimized.update(hwnd="", title="", at=0.0)
            return f"{cand['title'][:60]} dimunculkan kembali, {T}."

    w = _target(name)
    if not w:
        return f"Jendela '{name or 'aktif'}' tidak ditemukan, {T}."
    hwnd, title = w["hwnd"], w["title"][:60]
    if action == "minimize":
        ld.minimize(hwnd)
        _last_minimized.update(hwnd=hwnd, title=title, at=time.time())
        return f"{title} disembunyikan, {T}. Panggil namanya untuk memunculkannya lagi."
    if action == "maximize":
        ld.maximize(hwnd)
        return f"{title} dimaksimalkan, {T}."
    if action in ("fullscreen", "full_screen", "layar_penuh"):
        if hasattr(ld, "fullscreen"):
            ld.fullscreen(hwnd)
        else:
            ld.maximize(hwnd)
        return f"{title} ditampilkan layar penuh, {T}."
    if action == "restore":
        if str(w.get("workspace", "")).startswith("special:"):
            ld.focus(hwnd)
            return f"{title} dimunculkan kembali, {T}."
        ld.restore(hwnd)
        return f"{title} dikembalikan, {T}."
    if action == "close":
        ld.close(hwnd)
        for _ in range(25):                      # gone within 2.5 s?
            time.sleep(0.1)
            if not ld.window_exists(hwnd):
                return f"{title} sudah ditutup, {T}."
        # still there: the app is asking something ("save changes?") -> close it without asking
        import psutil
        import system_control
        try:
            proc = psutil.Process(w["pid"])
        except psutil.Error:
            return f"{title} sudah ditutup, {T}."
        if system_control._protected(proc.name()):
            return f"{title} tidak mau tertutup, {T}."
        alive, _ = system_control._quit_processes([proc])
        return f"{title} {'tidak mau tertutup' if alive else 'sudah ditutup paksa tanpa konfirmasi'}, {T}."
    if action in ("snap_left", "snap_right"):
        ld.snap(hwnd, "left" if action == "snap_left" else "right")
        return f"{title} dipindah ke {'kiri' if action == 'snap_left' else 'kanan'} layar, {T}."
    return f"Aksi jendela '{action}' tidak dikenal, {T}."


def list_windows(workspace: str = "") -> str:
    """List the currently open windows, optionally filtered to a single workspace."""
    ws = _workspace_arg(workspace) if str(workspace or "").strip() else ""
    wins = [w for w in _windows() if not _is_digidaw(w)]
    if ws:
        wins = [w for w in wins if str(w.get("workspace") or "") == ws]
        if not wins:
            return f"Tidak ada aplikasi yang terbuka di workspace {ws}, {T}."
        labels = []
        seen = set()
        for w in wins:
            lbl = _app_label(w)
            lbl = {"Google-chrome": "Google Chrome", "Org.telegram.desktop": "Telegram",
                   "Com.ktechpit.whatsie": "WhatsApp", "Whatsie": "WhatsApp", "Wasistlos": "WhatsApp Bisnis",
                   "Kitty": "Terminal"}.get(lbl, lbl)
            if lbl not in seen:
                seen.add(lbl)
                labels.append(lbl)
        listed = labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " dan " + labels[-1]
        count_note = f" ({len(wins)} jendela)" if len(wins) > len(labels) else ""
        return f"Di workspace {ws} ada {listed}{count_note}, {T}."
    if not wins:
        return f"Tidak ada jendela aplikasi yang terbuka, {T}."
    return "Jendela terbuka: " + "; ".join(f"{w['title'][:50]} ({w['process'] or w['class']})" for w in wins[:12])


def _app_label(w: dict) -> str:
    """'Firefox' rather than the page title ('Restore Session — Mozilla Firefox')."""
    if _is_digidaw(w):
        return "Digidaw"
    name = (w.get("class") or w["process"] or w["title"]).split(".")[-1]
    return name[:1].upper() + name[1:]


def closable_windows(workspace: str = "") -> list[dict]:
    """App windows 'tutup semua aplikasi' closes: not Digidaw's HUD/console, not its music player."""
    ws = _workspace_arg(workspace) if str(workspace or "").strip() else ""
    return [w for w in _windows() if not _is_digidaw(w) and w.get("class") != "DigidawPlayer"
            and not w["workspace"].startswith("special:")
            and (not ws or str(w.get("workspace") or "") == ws)]


def close_all_windows(workspace: str = "") -> str:
    ws = _workspace_arg(workspace) if str(workspace or "").strip() else ""
    wins = closable_windows(workspace=ws) if ws else closable_windows()
    if not wins:
        return f"Tidak ada aplikasi yang terbuka di workspace {ws}, {T}." if ws else f"Tidak ada aplikasi yang terbuka, {T}."
    for w in wins:
        ld.close(w["hwnd"])
    time.sleep(2.5)
    left = [w for w in (closable_windows(workspace=ws) if ws else closable_windows()) if w["hwnd"] in {x["hwnd"] for x in wins}]
    place = f" di workspace {ws}" if ws else ""
    if left:
        return (f"{len(wins) - len(left)} jendela{place} ditutup, {T}. Masih terbuka: "
                f"{', '.join(sorted({_app_label(w) for w in left}))} (mungkin menunggu konfirmasi simpan).")
    return f"Semua aplikasi{place} sudah ditutup, {T}."


_WS_WORDS = {
    "satu": "1", "kesatu": "1", "pertama": "1", "ke-1": "1", "ke 1": "1",
    "dua": "2", "kedua": "2", "ke-2": "2", "ke 2": "2",
    "tiga": "3", "ketiga": "3", "ke-3": "3", "ke 3": "3",
    "empat": "4", "keempat": "4", "ke-4": "4", "ke 4": "4",
    "lima": "5", "kelima": "5", "ke-5": "5", "ke 5": "5",
    "enam": "6", "keenam": "6", "ke-6": "6", "ke 6": "6",
    "tujuh": "7", "ketujuh": "7", "ke-7": "7", "ke 7": "7",
    "delapan": "8", "kedelapan": "8", "ke-8": "8", "ke 8": "8",
    "sembilan": "9", "kesembilan": "9", "ke-9": "9", "ke 9": "9",
    "sepuluh": "10", "kesepuluh": "10", "ke-10": "10", "ke 10": "10",
}


def _workspace_arg(workspace) -> str | None:
    w = str(workspace or "").strip().lower()
    w = re.sub(r"^(?:ke\s+|workspace\s+|ws\s+|nomor\s+|no\s+)+", "", w).strip()
    if w in ("next", "berikutnya", "selanjutnya", "+1"):
        return "+1"
    if w in ("previous", "prev", "sebelumnya", "-1"):
        return "-1"
    if w in _WS_WORDS:
        return _WS_WORDS[w]
    return w if w.isdigit() and 1 <= int(w) <= 20 else None


def switch_workspace(workspace: str) -> str:
    """Switch to another workspace (virtual desktop). workspace: its number ('4'), or 'next' / 'previous'."""
    if not str(workspace or "").strip():
        return f"Workspace berapa, {T}?"
    target = _workspace_arg(workspace)
    if not target:
        return f"Ke workspace berapa, {T}?"
    if target.isdigit() and ld.active_workspace_id() == int(target):
        return f"Anda sudah di workspace {target}, {T}."
    if not ld.switch_workspace(target):
        return f"Gagal pindah workspace, {T}."
    return f"Pindah ke workspace {ld.active_workspace_id() or target}, {T}."


ASK_SECONDS = 30
_asked: dict = {}


def workspace_asked() -> dict | None:
    """{"name", "follow"} while "Ke workspace berapa?" waits for its number ("tiga" moves that window there)."""
    return dict(_asked) if _asked and time.time() - _asked["at"] < ASK_SECONDS else None


def move_to_workspace(workspace: str, name: str = "", follow: bool = False) -> str:
    """Move an app window to another workspace. workspace: its number ('3'), or 'next' / 'previous'.
    name: app or window title (empty = the active window). follow: also switch to that workspace."""
    target = _workspace_arg(workspace)
    if not target:
        # "pindahkan WhatsApp bisnis ke urbex" (10 Nov): ask, and the number alone finishes it
        _asked.clear()
        _asked.update(name=name or "", follow=follow, at=time.time())
        return f"Ke workspace berapa, {T}?"
    _asked.clear()
    names = [n for n in re.split(r"\s*(?:,|\bdan\b)\s*", name or "") if n.strip()]
    if len(names) > 1:                   # "pindahkan Firefox dan musik ke workspace 3": only Firefox went (6 Nov)
        results = [_move_one(n, target, follow and n == names[-1]) for n in names]
        moved = [label for label, ok, _ in results if ok]
        trouble = " ".join(said for _, ok, said in results if not ok)
        if not moved:
            return trouble
        return f"{' dan '.join(moved)} dipindah ke workspace {target}, {T}." + (f" {trouble}" if trouble else "")
    return _move_one(name, target, follow)[2]


def _move_one(name: str, target: str, follow: bool) -> tuple[str, bool, str]:
    """(how it's called, moved or already there, what to say)."""
    if name and name.strip() and not _window_by_word(name):
        clean_name, qual = parse_window_qualifier(name)
        wins = app_windows(clean_name or name)
        if len(wins) > 1:
            label = SPOKEN_APP.get(_app_label(wins[0]).lower(), _app_label(wins[0]))
            if qual.get("all"):
                for w in wins:
                    ld.move_to_workspace(w["hwnd"], target, False)
                if follow:
                    ld.switch_workspace(target)
                return label, True, f"Semua {len(wins)} jendela {label} dipindah ke workspace {target}, {T}."
            if qual.get("workspace"):
                w = next((x for x in wins if str(x.get("workspace")) == qual["workspace"]), None)
                if not w:
                    return "", False, f"Tidak ada {label} di workspace {qual['workspace']}, {T}."
                ld.move_to_workspace(w["hwnd"], target, follow)
                return label, True, f"{label} {_window_short_desc(w, label)} dipindah ke workspace {target}, {T}."
            if qual.get("active"):
                w = wins[0]
                ld.move_to_workspace(w["hwnd"], target, follow)
                return label, True, f"{label} {_window_short_desc(w, label)} dipindah ke workspace {target}, {T}."
            if qual.get("index") is not None and -len(wins) <= qual["index"] < len(wins):
                w = wins[qual["index"]]
                ld.move_to_workspace(w["hwnd"], target, follow)
                return label, True, f"{label} {_window_short_desc(w, label)} dipindah ke workspace {target}, {T}."
            return label, False, ask_which_window("move", label, clean_name or name, wins, workspace=target, follow=follow)

    w = _window_by_word(name) or _target(name) or _target_by_sound(name)
    if not w:
        return "", False, f"Jendela '{name or 'aktif'}' tidak ditemukan, {T}."
    label = SPOKEN_APP.get(_app_label(w).lower(), _app_label(w))     # "WhatsApp", not "Whatsie"
    if MUSIC_WORDS.fullmatch((name or "").lower().strip()):
        label = "Musik"                  # (the player runs in Chrome, which isn't what was asked for)
    if target.isdigit() and w["workspace"] == target:
        return label, True, f"{label} sudah ada di workspace {target}, {T}."
    if not ld.move_to_workspace(w["hwnd"], target, follow):
        return label, False, f"Gagal memindahkan {label}, {T}."
    return label, True, f"{label} dipindah ke workspace {target}, {T}."


AI_TOOLS = [focus_window, window_action, list_windows, switch_workspace, move_to_workspace]
