"""
Hyprland Workspace & Session Snapshots ("Ruang Kerja Instan") for Digidaw (Arch Linux).

Captures and restores full Hyprland desktop contexts:
- Open app windows per workspace (class, process, floating/fullscreen state, geometry, terminal cwd)
- Active Hyprland workspace
- Environment snapshot (screen brightness, audio volume/mute, power profile, keyboard RGB light, project dir)
- Automatic "sebelumnya" undo snapshot before every restore so the user can always revert.

Stored atomically in data/workspace_sessions.json (mode 0600).
"""
import concurrent.futures
import difflib
import os
import re
import shlex
import shutil
import threading
import time
from pathlib import Path

import psutil

import config
import diag
import events
import linux_desktop as ld
import safety
import storage

T = config.USER_TITLE
STATE_FILE = Path(config.STATE_DIR) / "data" / "workspace_sessions.json"
PREVIOUS_SLUG = "sebelumnya"
MAX_SESSIONS = 30
_lock = threading.RLock()

TERMINAL_CLASSES = {
    "kitty", "alacritty", "foot", "wezterm", "org.wezfurlong.wezterm",
    "ghostty", "com.mitchellh.ghostty", "konsole", "gnome-terminal",
    "xfce4-terminal", "xterm", "terminator", "tilix",
}
CODE_CLASSES = {"code", "code-oss", "codium", "vscodium", "cursor"}
BROWSER_MAP = {
    "firefox": ["firefox"],
    "google-chrome": ["google-chrome-stable", "google-chrome"],
    "chromium": ["chromium"],
    "brave-browser": ["brave", "brave-browser"],
    "microsoft-edge": ["microsoft-edge-stable", "microsoft-edge"],
    "zen": ["zen-browser", "zen"],
}
IGNORED_CLASSES = {"digidawplayer", "digidaw"}
IGNORED_TITLES = {"", "Desktop", "DIGIDAW HUD", "DIGIDAW"}
SHELL_NAMES = {"bash", "zsh", "fish", "sh", "dash", "nu", "elvish", "tcsh", "ksh"}


def _slug(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return cleaned[:48]


def _clean_name(name: str) -> str:
    n = re.sub(r"^(?:sesi|ruang kerja|workspace|layout|profil|profile|setup|mode)\s+", "", (name or "").strip(), flags=re.I)
    n = re.sub(r"\s+(?:ini|itu|saya|ku|sekarang|dong|ya)$", "", n, flags=re.I)
    return n.strip(" '\".,!?")[:50]


def _load_all() -> dict[str, dict]:
    data = storage.load_json(STATE_FILE, {})
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def _save_all(sessions: dict[str, dict]):
    try:
        storage.save_json(STATE_FILE, sessions, backup=True, mode=storage.PRIVATE)
    except OSError as e:
        diag.warn_once("workspace_sessions.save", "snapshot ruang kerja tidak bisa disimpan", e)
        raise
    _publish(sessions)


def _publish(sessions: dict[str, dict] | None = None):
    snap = snapshot(sessions)
    events.state["workspace_sessions"] = snap
    events.emit("workspace_sessions", items=snap)


def snapshot(sessions: dict[str, dict] | None = None) -> list[dict]:
    """Compact summary list for Desktop HUD, Mobile HUD, and ai_status."""
    data = _load_all() if sessions is None else sessions
    items = []
    for slug, s in sorted(data.items(), key=lambda kv: (kv[0] == PREVIOUS_SLUG, -float(kv[1].get("updated_at", 0)))):
        wins = s.get("windows") or []
        ws_ids = sorted({str(w.get("workspace", "")) for w in wins if w.get("workspace")},
                        key=lambda x: (not x.isdigit(), int(x) if x.isdigit() else 999, x))
        apps = []
        for w in wins:
            lbl = w.get("app_label") or w.get("class") or w.get("process") or ""
            if lbl and lbl not in apps:
                apps.append(lbl)
        items.append({
            "slug": slug,
            "name": s.get("name") or slug,
            "saved_at": s.get("saved_at", ""),
            "updated_at": float(s.get("updated_at", 0)),
            "window_count": len(wins),
            "workspaces": ws_ids,
            "active_workspace": str(s.get("active_workspace") or (ws_ids[0] if ws_ids else "1")),
            "apps": apps[:6],
            "auto": slug == PREVIOUS_SLUG,
            "has_env": bool(s.get("environment")),
        })
    return items


# ─────────────────────────── Capture helpers ───────────────────────────

def _is_digidaw_client(c: dict) -> bool:
    cls = str(c.get("class") or "").lower()
    title = str(c.get("title") or "")
    if cls in IGNORED_CLASSES or title in IGNORED_TITLES:
        return True
    if "digidaw" in title.lower() and ("hud" in title.lower() or "127.0.0.1" in cls):
        return True
    if "127.0.0.1" in cls and ("8765" in cls or "digidaw" in cls or "digidaw" in title.lower()):
        return True
    return False


def _terminal_cwd(pid: int) -> str:
    """Find the active working directory of a terminal by checking its child shell first."""
    if not pid or pid <= 0:
        return ""
    try:
        proc = psutil.Process(pid)
        for child in proc.children(recursive=True):
            try:
                if child.name().lower() in SHELL_NAMES:
                    cwd = child.cwd()
                    if cwd and os.path.isdir(cwd):
                        return cwd
            except (psutil.Error, OSError):
                continue
        for child in proc.children(recursive=False):
            try:
                cwd = child.cwd()
                if cwd and os.path.isdir(cwd):
                    return cwd
            except (psutil.Error, OSError):
                continue
        cwd = proc.cwd()
        return cwd if cwd and os.path.isdir(cwd) else ""
    except (psutil.Error, OSError):
        return ""


def _editor_folder(pid: int, title: str) -> str:
    """Best-effort open folder for VS Code / Codium without exposing secret CLI flags."""
    try:
        cmdline = psutil.Process(pid).cmdline()
        for arg in cmdline[1:]:
            if not arg or arg.startswith("-"):
                continue
            p = Path(arg).expanduser()
            if p.is_dir():
                return str(p)
    except (psutil.Error, OSError):
        pass
    # Fallback: match project folder name in title ("file.py - digidaw - Visual Studio Code")
    parts = [p.strip() for p in re.split(r"\s+[—–-]\s+", title) if p.strip()]
    if config.PROJECT_DIR and os.path.isdir(config.PROJECT_DIR):
        proj_name = Path(config.PROJECT_DIR).name.lower()
        if any(p.lower() == proj_name for p in parts):
            return str(config.PROJECT_DIR)
    return ""


def _desktop_exec_for(cls: str, initial_cls: str, proc: str) -> list[str]:
    """Resolve a clean launch command from XDG .desktop entries."""
    needles = [n.lower() for n in (cls, initial_cls, proc) if n]
    if not needles:
        return []
    try:
        apps = ld.desktop_apps()
    except Exception:
        apps = []
    for app in apps:
        app_id = str(app.get("AppID") or "").lower()
        app_name = str(app.get("Name") or "").lower()
        raw_exec = str(app.get("Exec") or "")
        exec_bin = Path(shlex.split(raw_exec)[0]).name.lower() if raw_exec else ""
        if any(n == app_id or n == exec_bin or n == app_name or app_id.endswith("." + n) or n.endswith("." + app_id)
               for n in needles if len(n) >= 3):
            # Strip XDG field codes (%u, %U, %f, %F, %i, %c, %k)
            try:
                parts = [tok for tok in shlex.split(raw_exec) if not re.fullmatch(r"%[a-zA-Z]", tok)]
            except ValueError:
                parts = []
            if parts and (os.path.isabs(parts[0]) or shutil.which(parts[0])):
                return parts
    return []


def _infer_launch_cmd(client: dict, proc: str, cwd: str) -> list[str]:
    cls = str(client.get("class") or "").strip()
    init_cls = str(client.get("initialClass") or "").strip()
    low_cls = cls.lower()
    low_init = init_cls.lower()
    low_proc = proc.lower()
    title = str(client.get("title") or "")

    # 1. Terminals: reopen right in their working directory
    term_hit = next((t for t in (low_proc, low_cls, low_init) if t in TERMINAL_CLASSES), "")
    if term_hit:
        base = low_proc if shutil.which(low_proc) else (low_cls if shutil.which(low_cls) else (ld.terminal() or "kitty"))
        exe = os.path.basename(base)
        if cwd and os.path.isdir(cwd):
            if exe == "kitty":
                return ["kitty", "--directory", cwd]
            if exe == "alacritty":
                return ["alacritty", "--working-directory", cwd]
            if exe == "foot":
                return ["foot", "-D", cwd]
            if exe == "wezterm":
                return ["wezterm", "start", "--cwd", cwd]
            if exe == "ghostty":
                return ["ghostty", f"--working-directory={cwd}"]
            if exe == "konsole":
                return ["konsole", "--workdir", cwd]
            return [base, "--working-directory", cwd]
        return [base]

    # 2. VS Code / Codium
    if low_cls in CODE_CLASSES or low_init in CODE_CLASSES or low_proc in CODE_CLASSES:
        bin_name = next((b for b in (low_proc, low_cls, "code", "code-oss", "codium") if b and shutil.which(b)), "code")
        folder = _editor_folder(int(client.get("pid") or 0), title)
        return [bin_name, folder] if folder else [bin_name]

    # 3. Browsers
    for key, candidates in BROWSER_MAP.items():
        if key in low_cls or key in low_init or key in low_proc:
            exe = next((b for b in candidates if shutil.which(b)), "")
            if exe:
                return [exe]

    # 4. LibreOffice
    if "libreoffice" in low_cls or low_proc == "soffice.bin":
        if "writer" in low_cls:
            return ["libreoffice", "--writer"]
        if "calc" in low_cls:
            return ["libreoffice", "--calc"]
        if "impress" in low_cls:
            return ["libreoffice", "--impress"]
        return ["libreoffice"]

    # 5. XDG .desktop lookup (handles reverse-DNS classes like com.ktechpit.whatsie)
    desktop_cmd = _desktop_exec_for(cls, init_cls, proc)
    if desktop_cmd:
        return desktop_cmd

    # 6. Direct binary on PATH
    for candidate in (proc, cls, low_cls, low_cls.split(".")[-1] if "." in low_cls else ""):
        if candidate and shutil.which(candidate):
            return [candidate]
    return []


def _friendly_label(cls: str, proc: str) -> str:
    raw = (cls or proc or "").strip()
    if "." in raw and not raw.endswith(".bin"):
        raw = raw.split(".")[-1]
    raw = raw.removesuffix(".bin")
    pretty = {
        "google-chrome": "Chrome", "chromium": "Chromium", "firefox": "Firefox",
        "whatsie": "WhatsApp", "wasistlos": "WhatsApp Bisnis", "code": "VS Code",
        "code-oss": "VS Code", "kitty": "Kitty", "alacritty": "Alacritty",
        "thunar": "Thunar", "spotify": "Spotify", "discord": "Discord",
        "soffice": "LibreOffice", "telegram-desktop": "Telegram",
    }
    return pretty.get(raw.lower(), raw.capitalize() if raw else "Aplikasi")


def _get_brightness() -> int | None:
    if not shutil.which("brightnessctl"):
        return None
    out = ld.out(["brightnessctl", "-m"], timeout=3)
    # e.g. "intel_backlight,backlight,48000,50%,96000"
    m = re.search(r"(\d{1,3})%", out or "")
    return int(m.group(1)) if m else None


def _get_power_profile() -> str:
    if not shutil.which("powerprofilesctl"):
        return ""
    val = (ld.out(["powerprofilesctl", "get"], timeout=3) or "").strip().lower()
    return val if val in ("power-saver", "balanced", "performance") else ""


def _capture_environment() -> dict:
    env: dict = {}
    bright = _get_brightness()
    if bright is not None:
        env["brightness"] = bright
    vol = ld.get_volume()
    if vol is not None:
        env["volume"], env["muted"] = int(vol[0]), bool(vol[1])
    prof = _get_power_profile()
    if prof:
        env["power_profile"] = prof
    try:
        import keyboard_light
        if keyboard_light.available():
            effect, zones = keyboard_light._read()
            env["keyboard_light"] = {
                "effect": effect,
                "zones": zones,
                "active": "effect" if keyboard_light._effect_active(effect, zones) else "zones",
            }
    except Exception:
        pass
    if config.PROJECT_DIR and os.path.isdir(config.PROJECT_DIR):
        env["project_dir"] = str(config.PROJECT_DIR)
    return env


def capture_current(name: str = "") -> dict:
    """Capture a complete snapshot dict of the current Hyprland desktop and system environment."""
    clients = ld._hypr_json("clients") or []
    active_ws = ld._active_workspace()
    captured_windows: list[dict] = []

    for c in clients:
        if not isinstance(c, dict) or not c.get("mapped", True) or not c.get("address"):
            continue
        if _is_digidaw_client(c):
            continue
        ws_obj = c.get("workspace") or {}
        ws_id = ws_obj.get("id", 0)
        ws_name = str(ws_obj.get("name") or ws_id or "")
        if not ws_name or ws_name.startswith("special:") or (isinstance(ws_id, int) and ws_id <= 0):
            continue

        pid = int(c.get("pid") or 0)
        proc = ld._process_name(pid) if pid else ""
        cls = str(c.get("class") or "")
        init_cls = str(c.get("initialClass") or cls)
        cwd = _terminal_cwd(pid) if (proc.lower() in TERMINAL_CLASSES or cls.lower() in TERMINAL_CLASSES) else ""
        launch_cmd = _infer_launch_cmd(c, proc, cwd)
        at = c.get("at") if isinstance(c.get("at"), list) and len(c.get("at")) == 2 else None
        size = c.get("size") if isinstance(c.get("size"), list) and len(c.get("size")) == 2 else None

        captured_windows.append({
            "class": cls,
            "initialClass": init_cls,
            "process": proc,
            "title": str(c.get("title") or "")[:140],
            "workspace": ws_name,
            "floating": bool(c.get("floating", False)),
            "fullscreen": int(c.get("fullscreen") or 0),
            "at": [int(at[0]), int(at[1])] if at else None,
            "size": [int(size[0]), int(size[1])] if size else None,
            "cwd": cwd,
            "launch_cmd": launch_cmd,
            "app_label": _friendly_label(cls, proc),
        })

    # Stable order: workspace ascending, then left-to-right
    captured_windows.sort(key=lambda w: (
        not w["workspace"].isdigit(),
        int(w["workspace"]) if w["workspace"].isdigit() else 999,
        (w["at"] or [0, 0])[0],
        (w["at"] or [0, 0])[1],
    ))

    now = time.time()
    return {
        "slug": _slug(name) or "sesi",
        "name": name or "Sesi",
        "saved_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(now)),
        "updated_at": now,
        "active_workspace": active_ws,
        "windows": captured_windows,
        "environment": _capture_environment(),
    }


# ─────────────────────────── Restore helpers ───────────────────────────

def _window_key(cls: str, proc: str) -> str:
    raw = (cls or proc or "").strip().lower()
    if "." in raw and not raw.endswith(".bin"):
        raw = raw.split(".")[-1]
    return raw.removesuffix(".bin")


_POWER_LABELS = {"power-saver": "hemat", "balanced": "seimbang", "performance": "performa"}


def _same_app(saved_win: dict, live_client: dict, live_proc: str | None = None) -> bool:
    s_cls = (saved_win.get("class") or "").lower()
    s_init = (saved_win.get("initialClass") or "").lower()
    s_proc = (saved_win.get("process") or "").lower()
    l_cls = str(live_client.get("class") or "").lower()
    l_init = str(live_client.get("initialClass") or "").lower()
    if live_proc is None:
        l_proc = ld._process_name(int(live_client.get("pid") or 0)).lower() if live_client.get("pid") else ""
    else:
        l_proc = live_proc

    if s_cls and l_cls and s_cls == l_cls:
        return True
    if s_init and l_init and s_init == l_init:
        return True
    if s_proc and l_proc and s_proc == l_proc:
        return True
    return bool(_window_key(s_cls, s_proc) and _window_key(s_cls, s_proc) == _window_key(l_cls, l_proc))


def _match_score(saved_win: dict, live_client: dict, live_proc: str, live_cwd: str = "") -> int:
    """Rank how closely a live Hyprland client matches a saved window slot (higher = better match)."""
    if not _same_app(saved_win, live_client, live_proc=live_proc):
        return -1
    score = 1
    s_cls = (saved_win.get("class") or "").lower()
    l_cls = str(live_client.get("class") or "").lower()
    if s_cls and l_cls and s_cls == l_cls:
        score += 20
    elif (saved_win.get("process") or "").lower() == live_proc and live_proc:
        score += 10
    target_ws = str(saved_win.get("workspace") or "")
    live_ws = str((live_client.get("workspace") or {}).get("name") or (live_client.get("workspace") or {}).get("id") or "")
    if target_ws and live_ws and target_ws == live_ws:
        score += 40
    saved_cwd = str(saved_win.get("cwd") or "").rstrip("/")
    if saved_cwd and live_cwd and saved_cwd == live_cwd.rstrip("/"):
        score += 35
    s_title = (saved_win.get("title") or "").strip().lower()
    l_title = str(live_client.get("title") or "").strip().lower()
    if s_title and l_title:
        if s_title == l_title:
            score += 25
        elif s_title in l_title or l_title in s_title:
            score += 15
    return score


def _place_existing_window(live: dict, saved: dict) -> bool:
    """Place a live window into its saved workspace/floating/geometry/fullscreen state. Returns True if anything changed."""
    addr = live.get("address", "")
    if not addr:
        return False
    changed = False
    target_ws = str(saved.get("workspace") or "1")
    ws_obj = live.get("workspace") or {}
    current_ws = str(ws_obj.get("name") or ws_obj.get("id") or "")
    if current_ws != target_ws:
        ld.dispatch("movetoworkspacesilent", f"{target_ws},address:{addr}")
        changed = True

    want_float = bool(saved.get("floating", False))
    is_float = bool(live.get("floating", False))
    if want_float != is_float:
        ld.dispatch("togglefloating", f"address:{addr}")
        changed = True
    if want_float:
        size = saved.get("size")
        at = saved.get("at")
        live_size = live.get("size")
        live_at = live.get("at")
        if isinstance(size, list) and len(size) == 2 and size[0] > 80 and size[1] > 80:
            if not (isinstance(live_size, list) and len(live_size) == 2
                    and abs(int(live_size[0]) - int(size[0])) <= 4 and abs(int(live_size[1]) - int(size[1])) <= 4):
                ld.dispatch("resizewindowpixel", f"exact {int(size[0])} {int(size[1])},address:{addr}")
                changed = True
        if isinstance(at, list) and len(at) == 2:
            if not (isinstance(live_at, list) and len(live_at) == 2
                    and abs(int(live_at[0]) - int(at[0])) <= 4 and abs(int(live_at[1]) - int(at[1])) <= 4):
                ld.dispatch("movewindowpixel", f"exact {int(at[0])} {int(at[1])},address:{addr}")
                changed = True

    want_fs = int(saved.get("fullscreen") or 0)
    is_fs = int(live.get("fullscreen") or 0)
    if want_fs in (1, 2) and want_fs != is_fs:
        ld.dispatch("focuswindow", f"address:{addr}")
        ld.dispatch("fullscreenstate", f"{want_fs} {want_fs}")
        changed = True
    return changed


def _settle_spawned_windows(specs: list[dict], before_addrs: set[str], active_ws: str = "", timeout: float = 3.5) -> int:
    """Watch newly launched windows for a short window and move any that static Hyprland rules pulled to another
    workspace back into their saved workspace and floating layout (runs asynchronously after restore)."""
    remaining = list(specs)
    seen = set(before_addrs)
    settled = 0
    deadline = time.time() + max(0.0, float(timeout))
    while remaining and time.time() < deadline:
        time.sleep(0.35)
        clients = ld._hypr_json("clients") or []
        new_clients = [
            c for c in clients
            if isinstance(c, dict) and c.get("mapped", True) and c.get("address")
            and str(c["address"]) not in seen and not _is_digidaw_client(c)
        ]
        for client in new_clients:
            addr = str(client["address"])
            pid = int(client.get("pid") or 0)
            proc = ld._process_name(pid).lower() if pid else ""
            best_idx = next((i for i, spec in enumerate(remaining) if _same_app(spec, client, live_proc=proc)), None)
            if best_idx is None:
                continue
            seen.add(addr)
            spec = remaining.pop(best_idx)
            _place_existing_window(client, spec)
            settled += 1
    if active_ws and not active_ws.startswith("special:") and settled:
        try:
            if ld._active_workspace() != active_ws:
                ld.dispatch("workspace", active_ws)
        except Exception:
            pass
    return settled


def _spawn_window(saved: dict) -> bool:
    cmd = saved.get("launch_cmd") or []
    if not cmd:
        return False
    ws = str(saved.get("workspace") or "1")
    rules = [f"workspace {ws} silent"]
    if saved.get("floating"):
        rules.append("float")
        size = saved.get("size")
        at = saved.get("at")
        if isinstance(size, list) and len(size) == 2 and size[0] > 80 and size[1] > 80:
            rules.append(f"size {int(size[0])} {int(size[1])}")
        if isinstance(at, list) and len(at) == 2:
            rules.append(f"move {int(at[0])} {int(at[1])}")

    cmd_str = " ".join(shlex.quote(str(tok)) for tok in cmd)
    if shutil.which("hyprctl"):
        if ld.dispatch("exec", f"[{';'.join(rules)}] {cmd_str}"):
            return True
    return ld.spawn([str(tok) for tok in cmd], cwd=saved.get("cwd") or None)


def _restore_environment(env: dict) -> list[str]:
    if not isinstance(env, dict):
        return []

    def _do_brightness() -> str:
        if isinstance(env.get("brightness"), (int, float)):
            if ld.set_brightness(int(env["brightness"])):
                return f"kecerahan {int(env['brightness'])}%"
        return ""

    def _do_power() -> str:
        prof = str(env.get("power_profile") or "")
        if prof in _POWER_LABELS and shutil.which("powerprofilesctl"):
            r = ld.run(["powerprofilesctl", "set", prof], timeout=5)
            if r and r.returncode == 0:
                return f"daya {_POWER_LABELS[prof]}"
        return ""

    def _do_kb() -> str:
        kb = env.get("keyboard_light")
        if isinstance(kb, dict):
            try:
                import keyboard_light
                if keyboard_light.available():
                    effect_file, zones_file = keyboard_light._files()
                    if kb.get("active") == "effect" and kb.get("effect"):
                        effect_file.write_text(str(kb["effect"]))
                        keyboard_light.clear_saved()
                        return "lampu keyboard"
                    if kb.get("zones"):
                        zones_file.write_text(str(kb["zones"]))
                        keyboard_light.clear_saved()
                        return "lampu keyboard"
            except Exception:
                pass
        return ""

    tasks = (_do_brightness, _do_power, _do_kb)
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        results = [fut.result() for fut in [pool.submit(fn) for fn in tasks]]
    return [r for r in results if r]


def _find_session(name: str, sessions: dict[str, dict]) -> tuple[str, dict] | tuple[None, None]:
    clean = _clean_name(name)
    slug = _slug(clean)
    if not slug:
        return None, None
    if slug in sessions:
        return slug, sessions[slug]
    # Exact case-insensitive name match
    for k, v in sessions.items():
        if str(v.get("name", "")).strip().lower() == clean.lower():
            return k, v
    # Substring match
    partial = [(k, v) for k, v in sessions.items() if slug in k or clean.lower() in str(v.get("name", "")).lower()]
    if len(partial) == 1:
        return partial[0]
    # Fuzzy match
    close = difflib.get_close_matches(slug, list(sessions.keys()), n=1, cutoff=0.65)
    if close:
        return close[0], sessions[close[0]]
    return None, None


def _execute_restore(slug: str, replace: bool = False) -> str:
    with _lock:
        sessions = _load_all()
        session = sessions.get(slug)
        if not session:
            return f"Ruang kerja '{slug}' tidak ditemukan, {T}."

        # Save an automatic undo snapshot before changing anything (unless restoring 'sebelumnya' itself)
        if slug != PREVIOUS_SLUG:
            try:
                prev = capture_current("Sebelumnya")
                prev["slug"] = PREVIOUS_SLUG
                prev["name"] = "Sebelumnya"
                if prev["windows"]:
                    sessions[PREVIOUS_SLUG] = prev
                    _save_all(sessions)
            except Exception as e:
                diag.warn_once("workspace_sessions.auto_prev", "gagal menyimpan snapshot sebelumnya", e)

    live_clients = [
        c for c in (ld._hypr_json("clients") or [])
        if isinstance(c, dict) and c.get("mapped", True) and c.get("address") and not _is_digidaw_client(c)
    ]
    before_addrs = {str(c["address"]) for c in live_clients}
    live_procs: dict[str, str] = {}
    live_cwds: dict[str, str] = {}
    for c in live_clients:
        addr = str(c["address"])
        pid = int(c.get("pid") or 0)
        proc = ld._process_name(pid).lower() if pid else ""
        live_procs[addr] = proc
        cls_low = str(c.get("class") or "").lower()
        if pid and (proc in TERMINAL_CLASSES or cls_low in TERMINAL_CLASSES):
            live_cwds[addr] = _terminal_cwd(pid)

    # Smart scored matching: keep windows that already match workspace/cwd/title before reassigning
    saved_windows = list(session.get("windows") or [])
    candidate_pairs: list[tuple[int, int, int]] = []
    for s_idx, saved in enumerate(saved_windows):
        for l_idx, client in enumerate(live_clients):
            addr = str(client["address"])
            sc = _match_score(saved, client, live_procs.get(addr, ""), live_cwds.get(addr, ""))
            if sc > 0:
                candidate_pairs.append((sc, s_idx, l_idx))
    candidate_pairs.sort(key=lambda item: (-item[0], item[1], item[2]))

    matched_saved: dict[int, dict] = {}
    used_addresses: set[str] = set()
    for _sc, s_idx, l_idx in candidate_pairs:
        if s_idx in matched_saved:
            continue
        addr = str(live_clients[l_idx]["address"])
        if addr in used_addresses:
            continue
        matched_saved[s_idx] = live_clients[l_idx]
        used_addresses.add(addr)

    moved_count = 0
    already_ok = 0
    launched_count = 0
    skipped_count = 0
    closed_count = 0
    spawned_specs: list[dict] = []

    for s_idx, saved in enumerate(saved_windows):
        match = matched_saved.get(s_idx)
        if match:
            if _place_existing_window(match, saved):
                moved_count += 1
            else:
                already_ok += 1
        else:
            if _spawn_window(saved):
                launched_count += 1
                spawned_specs.append(saved)
            else:
                skipped_count += 1

    if replace:
        for c in live_clients:
            addr = str(c.get("address") or "")
            if addr and addr not in used_addresses:
                if ld.close(addr):
                    closed_count += 1

    env_applied = _restore_environment(session.get("environment") or {})

    active_ws = str(session.get("active_workspace") or "")
    if active_ws and not active_ws.startswith("special:"):
        ld.dispatch("workspace", active_ws)

    if spawned_specs and shutil.which("hyprctl") and os.environ.get("SDL_AUDIODRIVER") != "dummy":
        threading.Thread(
            target=_settle_spawned_windows,
            args=(spawned_specs, before_addrs, active_ws),
            daemon=True,
            name="workspace-settle",
        ).start()

    label = session.get("name") or slug
    parts = []
    if launched_count:
        parts.append(f"{launched_count} aplikasi dibuka")
    if moved_count:
        parts.append(f"{moved_count} jendela ditata ulang")
    if closed_count:
        parts.append(f"{closed_count} jendela lain ditutup")
    if env_applied:
        parts.append(", ".join(env_applied))
    if not parts:
        parts.append("semua jendela sudah di posisinya" if already_ok else "tidak ada aplikasi yang perlu diubah")
    note = f" ({skipped_count} aplikasi tidak ditemukan perintah bukanya)" if skipped_count else ""
    return f"Ruang kerja {label} dipulihkan, {T}: {'; '.join(parts)}{note}."


# ─────────────────────────── Interactive follow-up ───────────────────────────

_pending_session: dict = {}
PENDING_TTL = 35.0
_YES_RE = re.compile(r"^(?:ya|iya|yap|yup|oke|ok|boleh|lanjut|gas|betul|benar|itu|yang itu|silakan|jalankan|buka|pulihkan)$", re.I)
_NO_RE = re.compile(r"^(?:tidak|nggak|gak|ga|batal|batalkan|jangan|cancel|enggak|tidak jadi|gak jadi)$", re.I)


def is_saved_session(name: str) -> bool:
    """True when `name` matches an existing saved workspace session (excluding auto 'sebelumnya')."""
    clean = _clean_name(name)
    slug = _slug(clean)
    if not slug or slug == PREVIOUS_SLUG:
        return False
    sessions = _load_all()
    if slug in sessions:
        return True
    return any(str(v.get("name", "")).strip().lower() == clean.lower() for k, v in sessions.items() if k != PREVIOUS_SLUG)


def answer_about_session(said: str) -> str | None:
    """Handle short follow-up answers after Digidaw asked which workspace session to save/restore."""
    if not _pending_session:
        return None
    if time.time() - float(_pending_session.get("at", 0.0)) > PENDING_TTL:
        _pending_session.clear()
        return None
    raw = (said or "").strip(" .,!?")
    if not raw:
        return None
    action = _pending_session.get("action")
    only = _pending_session.get("only", "")
    replace = bool(_pending_session.get("replace", False))

    if _NO_RE.fullmatch(raw):
        _pending_session.clear()
        return f"Oke, dibatalkan, {T}."

    if action == "restore":
        if only and _YES_RE.fullmatch(raw):
            _pending_session.clear()
            return _execute_restore(only, replace=replace) if not replace else restore_workspace_session(only, replace=True)
        with _lock:
            sessions = _load_all()
        slug, _session = _find_session(raw, sessions)
        if slug:
            _pending_session.clear()
            return _execute_restore(slug, replace=replace) if not replace else restore_workspace_session(slug, replace=True)
        return None

    if action == "save":
        words = raw.split()
        if 1 <= len(words) <= 4:
            _pending_session.clear()
            return save_workspace_session(raw)
        return None

    if action == "delete":
        if re.fullmatch(r"(?:hapus )?(?:semua|semuanya|seluruhnya)", raw, re.I):
            _pending_session.clear()
            return delete_workspace_session("semua")
        if only and _YES_RE.fullmatch(raw):
            _pending_session.clear()
            return delete_workspace_session(only)
        with _lock:
            sessions = _load_all()
        slug, _session = _find_session(raw, sessions)
        if slug:
            _pending_session.clear()
            return delete_workspace_session(slug)
        return None
    return None


# ─────────────────────────── Public AI Skills ───────────────────────────

def save_workspace_session(name: str = "") -> str:
    """Save the current Hyprland desktop (all open windows, their workspaces, terminal directories,
    brightness, power mode and keyboard RGB light) as a named workspace session ('simpan ruang kerja
    ini sebagai Skripsi', 'simpan sesi ngoding')."""
    clean = _clean_name(name)
    slug = _slug(clean)
    if not slug:
        _pending_session.clear()
        _pending_session.update(action="save", at=time.time())
        return f"Nama ruang kerjanya mau disebut apa, {T}? Misalnya 'Skripsi' atau 'Ngoding'."
    if slug == PREVIOUS_SLUG:
        return f"Nama '{PREVIOUS_SLUG}' dipakai otomatis oleh sistem untuk undo, {T}. Pakai nama lain ya."
    _pending_session.clear()

    snap = capture_current(clean)
    if not snap["windows"]:
        return f"Belum ada jendela aplikasi yang terbuka untuk disimpan ke ruang kerja {clean}, {T}."

    with _lock:
        sessions = _load_all()
        existed = slug in sessions
        if not existed and len([k for k in sessions if k != PREVIOUS_SLUG]) >= MAX_SESSIONS:
            return f"Sudah ada {MAX_SESSIONS} ruang kerja tersimpan, {T}. Hapus salah satu dulu ya."
        snap["slug"] = slug
        snap["name"] = clean
        sessions[slug] = snap
        _save_all(sessions)

    ws_ids = sorted({w["workspace"] for w in snap["windows"]},
                    key=lambda x: (not x.isdigit(), int(x) if x.isdigit() else 999, x))
    verb = "diperbarui" if existed else "disimpan"
    apps = ", ".join(dict.fromkeys(w["app_label"] for w in snap["windows"][:5]))
    return (f"Ruang kerja {clean} sudah {verb}, {T}: {len(snap['windows'])} jendela di workspace "
            f"{', '.join(ws_ids)} ({apps}).")


def restore_workspace_session(name: str = "", replace: bool = False) -> str:
    """Restore a previously saved Hyprland workspace session ('buka ruang kerja Skripsi', 'jalankan sesi
    tes', 'pulihkan sesi ngoding', 'kembalikan ruang kerja sebelumnya'). Moves already-open apps to their
    saved workspaces, launches missing ones, and restores brightness/power/keyboard light. replace=True
    also closes other unrelated windows (asks confirmation first)."""
    with _lock:
        sessions = _load_all()
    if not sessions:
        return f"Belum ada ruang kerja yang tersimpan, {T}. Ucapkan 'simpan ruang kerja ini sebagai ...' dulu."
    user_sessions = [(k, v) for k, v in sessions.items() if k != PREVIOUS_SLUG]
    if not (name or "").strip():
        if len(user_sessions) == 1:
            only_slug, only_s = user_sessions[0]
            label = only_s.get("name") or only_slug
            _pending_session.clear()
            _pending_session.update(action="restore", only=only_slug, replace=replace, at=time.time())
            return f"Ruang kerja yang tersimpan ada {label}. Mau pulihkan {label}, {T}?"
        names = ", ".join(v.get("name", k) for k, v in user_sessions[:6])
        _pending_session.clear()
        _pending_session.update(action="restore", only="", replace=replace, at=time.time())
        return f"Ruang kerja yang mana, {T}? Yang tersimpan: {names}."
    slug, session = _find_session(name, sessions)
    if not slug or not session:
        avail = ", ".join(v.get("name", k) for k, v in user_sessions[:6])
        _pending_session.clear()
        _pending_session.update(action="restore", only=user_sessions[0][0] if len(user_sessions) == 1 else "", replace=replace, at=time.time())
        hint = f" Yang tersimpan: {avail}." if avail else ""
        return f"Ruang kerja '{name}' belum ada, {T}.{hint}"
    _pending_session.clear()

    if replace:
        label = session.get("name") or slug
        return safety.guard(
            f"ganti seluruh ruang kerja ke {label} dan tutup jendela lain yang tidak termasuk",
            _execute_restore,
            slug=slug,
            replace=True,
        )
    return _execute_restore(slug, replace=False)


def list_workspace_sessions() -> str:
    """List all saved Hyprland workspace sessions ('daftar ruang kerja', 'sesi kerja apa saja yang tersimpan')."""
    items = snapshot()
    user_items = [i for i in items if not i["auto"]]
    if not user_items:
        return f"Belum ada ruang kerja tersimpan, {T}. Ucapkan 'simpan ruang kerja ini sebagai Skripsi' untuk membuat."
    desc = "; ".join(
        f"{i['name']} ({i['window_count']} jendela di WS {', '.join(i['workspaces']) or '?'})"
        for i in user_items[:8]
    )
    has_prev = any(i["auto"] for i in items)
    extra = " Tersedia juga cadangan 'sebelumnya' untuk kembali." if has_prev else ""
    return f"Ada {len(user_items)} ruang kerja tersimpan, {T}: {desc}.{extra}"


def describe_workspace_session(name: str) -> str:
    """Describe what apps, workspaces, and settings are inside a saved workspace session
    ('isi ruang kerja Skripsi apa saja')."""
    with _lock:
        sessions = _load_all()
    slug, session = _find_session(name, sessions)
    if not slug or not session:
        return f"Ruang kerja '{name}' tidak ditemukan, {T}."
    wins = session.get("windows") or []
    by_ws: dict[str, list[str]] = {}
    for w in wins:
        by_ws.setdefault(str(w.get("workspace") or "?"), []).append(w.get("app_label") or w.get("class") or "app")
    ws_summary = "; ".join(f"workspace {ws}: {', '.join(apps)}" for ws, apps in by_ws.items())
    env = session.get("environment") or {}
    env_bits = []
    if env.get("brightness") is not None:
        env_bits.append(f"kecerahan {env['brightness']}%")
    if env.get("power_profile"):
        env_bits.append(f"daya {env['power_profile']}")
    env_text = f" Pengaturan: {', '.join(env_bits)}." if env_bits else ""
    return f"Ruang kerja {session.get('name', slug)} (disimpan {session.get('saved_at', '-')}): {ws_summary}.{env_text}"


def _do_delete_session(slug: str, label: str) -> str:
    with _lock:
        sessions = _load_all()
        if slug not in sessions:
            return f"Ruang kerja {label} sudah tidak ada, {T}."
        del sessions[slug]
        _save_all(sessions)
    return f"Ruang kerja {label} sudah dihapus, {T}."


def _do_delete_all_sessions() -> str:
    with _lock:
        sessions = _load_all()
        count = len([k for k in sessions if k != PREVIOUS_SLUG])
        if not count:
            return f"Belum ada ruang kerja tersimpan, {T}."
        sessions.clear()
        _save_all(sessions)
    return f"Semua {count} ruang kerja tersimpan sudah dihapus, {T}."


def delete_workspace_session(name: str = "") -> str:
    """Delete a saved workspace session by name ('hapus ruang kerja Skripsi'), delete all ('hapus semua ruang kerja'),
    or ask which one when no name is given ('hapus ruang kerja'). Asks confirmation."""
    with _lock:
        sessions = _load_all()
    user_sessions = [(k, v) for k, v in sessions.items() if k != PREVIOUS_SLUG]
    raw = (name or "").strip()
    if not raw:
        if not user_sessions:
            return f"Belum ada ruang kerja tersimpan, {T}."
        if len(user_sessions) == 1:
            only_slug, only_s = user_sessions[0]
            label = only_s.get("name") or only_slug
            _pending_session.clear()
            _pending_session.update(action="delete", only=only_slug, at=time.time())
            return f"Ruang kerja yang tersimpan cuma {label}. Mau hapus {label}, {T}?"
        names = ", ".join(v.get("name", k) for k, v in user_sessions[:6])
        _pending_session.clear()
        _pending_session.update(action="delete", only="", at=time.time())
        return f"Ruang kerja mana yang mau dihapus, {T}? Ada {names}, atau bilang semua."
    if re.fullmatch(r"(?:semua|seluruh|semuanya)(?: (?:ruang kerja|sesi|sesi kerja|workspace))?", raw, re.I):
        if not user_sessions:
            return f"Belum ada ruang kerja tersimpan, {T}."
        return safety.guard(f"hapus semua {len(user_sessions)} ruang kerja tersimpan", _do_delete_all_sessions)
    slug, session = _find_session(raw, sessions)
    if not slug or not session:
        avail = ", ".join(v.get("name", k) for k, v in user_sessions[:6])
        hint = f" Yang tersimpan: {avail}." if avail else ""
        return f"Ruang kerja '{raw}' tidak ditemukan, {T}.{hint}"
    _pending_session.clear()
    label = session.get("name") or slug
    return safety.guard(f"hapus ruang kerja tersimpan '{label}'", _do_delete_session, slug=slug, label=label)


def delete_workspace_session_direct(slug: str) -> str:
    """UI-confirmed deletion used by Desktop/Mobile HUD buttons."""
    with _lock:
        sessions = _load_all()
        if slug not in sessions:
            return f"Ruang kerja '{slug}' tidak ditemukan."
        label = sessions[slug].get("name") or slug
        del sessions[slug]
        _save_all(sessions)
    return f"Ruang kerja {label} dihapus."


AI_TOOLS = [
    save_workspace_session,
    restore_workspace_session,
    list_workspace_sessions,
    describe_workspace_session,
    delete_workspace_session,
]
