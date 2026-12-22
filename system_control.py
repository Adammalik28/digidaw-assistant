"""
DIGIDAW system skills.

Every public function here is a "skill". Functions listed in AI_TOOLS (bottom of file)
are exposed to Gemini through function calling, so their docstrings and type hints
act as the tool description — keep them accurate.
"""
import os
import re
import json
import time
import shlex
import shutil
import socket
import difflib
import datetime
import threading
import subprocess
import webbrowser
import urllib.parse
from pathlib import Path

import psutil
import requests

import config
import memory
import oscompat
import safety
import linux_desktop as ld

T = config.USER_TITLE

# Virtual key codes for multimedia
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3

HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
         "Agustus", "September", "Oktober", "November", "Desember"]


# ───────────────────────────── helpers ─────────────────────────────

def _press_key(hex_key_code):
    """Trigger a multimedia action through PipeWire / MPRIS."""
    linux = {VK_VOLUME_UP: ["wpctl", "set-volume", "-l", "1.0", ld.SINK, "2%+"],
             VK_VOLUME_DOWN: ["wpctl", "set-volume", ld.SINK, "2%-"],
             VK_VOLUME_MUTE: ["wpctl", "set-mute", ld.SINK, "toggle"],
             VK_MEDIA_NEXT_TRACK: ["playerctl", "next"], VK_MEDIA_PREV_TRACK: ["playerctl", "previous"],
             VK_MEDIA_PLAY_PAUSE: ["playerctl", "play-pause"]}.get(hex_key_code)
    if linux:
        ld.run(linux)


def _shell(command: str, timeout: int = 30) -> subprocess.CompletedProcess:
    """Run a command in bash."""
    return subprocess.run(["bash", "-c", command], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, env=oscompat.user_env())


SHELL_NAME = "bash"
ADMIN_PROMPT = "muncul jendela password administrator"
ACCESS_DENIED_RE = re.compile(r"access is denied|akses ditolak|permissiondenied|unauthorizedaccess|"
                              r"requires elevation|run as administrator|administrator privileges|"
                              r"permission denied|operation not permitted|must be (?:run as )?root|are you root|"
                              r"requires root|izin ditolak|a terminal is required|a password is required", re.IGNORECASE)


def run_elevated(script: str, timeout: int = 180) -> tuple[bool, str]:
    """Run a script as root via polkit (pkexec); returns (ok, output). ok is False when the user declines."""
    if not shutil.which("pkexec"):
        return False, "pkexec tidak tersedia"
    try:
        r = subprocess.run(["pkexec", "bash", "-c", script], capture_output=True, text=True, errors="replace",
                           timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, "melebihi batas waktu"
    if r.returncode in (126, 127):          # dismissed / not authorized
        return False, "izin administrator tidak diberikan"
    return True, (r.stdout + r.stderr).strip()


def _known_folder(name: str) -> Path:
    """Resolve an XDG user directory."""
    return ld.known_folder(name)


def _fmt_size(num_bytes: float) -> str:
    for unit in ["byte", "KB", "MB", "GB"]:
        if num_bytes < 1024:
            return f"{num_bytes:.0f} {unit}" if unit == "byte" else f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024
    return f"{num_bytes:.1f} TB"


# ── bring what we launch to the front ──
# After launching an app from the background, wait for its new window to appear and focus it.

def _hwnds() -> set[int]:
    import window_manager
    return {w["hwnd"] for w in window_manager._windows()}


def _default_browser_process() -> str:
    return {"edge": "msedge"}.get(ld.default_browser(), ld.default_browser())


def bring_forward(before: set[int], hint: str = "", timeout: float = 8.0, allow_existing: bool = True):
    """In the background: wait for a new window (preferring one whose process / title matches hint) and
    bring it to the front. With allow_existing, an already open window of that app is used when no new
    window appears (single-window apps, a new browser tab)."""
    hint = (hint or "").lower().strip(":/ ")
    if ld.opening_quietly():
        return                           # a routine: apps open where they belong, the screen stays where the user is

    def worker():
        import window_manager
        start = time.time()
        while time.time() - start < timeout:
            wins = [w for w in window_manager._windows() if not window_manager._is_digidaw(w)]
            new = [w for w in wins if w["hwnd"] not in before]
            matching = [w for w in new if hint and (hint in w["process"].lower() or hint in w["title"].lower()
                                                    or hint in w.get("class", "").lower())]
            target = matching[0] if matching else (new[0] if new and not hint else None)
            if not target and new and time.time() - start > 2.5:
                target = new[0]                 # nothing matched the hint, but something new did open
            if not target and allow_existing and hint and time.time() - start > 1.2:
                target = next((w for w in wins if hint in w["process"].lower()
                               or hint in w.get("class", "").lower()), None)
            if target:
                time.sleep(0.15)                # let the window finish appearing
                for _ in range(3):
                    window_manager._force_foreground(target["hwnd"])
                    time.sleep(0.2)
                    if window_manager.foreground_id() == target["hwnd"]:
                        return
                return
            time.sleep(0.15)

    threading.Thread(target=worker, daemon=True, name="bring-forward").start()


def launch_on_default_desktop(cmd_or_url: str):
    """Launch a URL, file, program or URI on the interactive desktop."""
    if cmd_or_url.startswith(("http://", "https://")):
        oscompat.open_url(cmd_or_url)
        return True
    return _linux_launch(cmd_or_url)


# ───────────────────────── apps & websites ─────────────────────────

WEBSITES = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "github": "https://www.github.com",
    "gmail": "https://mail.google.com",
    "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com",
    "google drive": "https://drive.google.com",
    "drive": "https://drive.google.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "tiktok": "https://www.tiktok.com",
    "netflix": "https://www.netflix.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "gemini": "https://gemini.google.com",
    "whatsapp web": "https://web.whatsapp.com",
    "shopee": "https://shopee.co.id",
    "tokopedia": "https://www.tokopedia.com",
    "wikipedia": "https://id.wikipedia.org",
    "translate": "https://translate.google.com",
    "google translate": "https://translate.google.com",
}

# Arch Linux: each app is a list of candidates, the first one installed is used.
# "TERM:cmd" runs a console program in a terminal window; URIs / URLs are opened with xdg-open.
_EDITORS = list(ld.TEXT_EDITORS)
_FILE_MANAGERS = ["thunar", "nautilus", "dolphin", "nemo", "pcmanfm-qt", "pcmanfm", "caja"]
_TERMINAL = ld.terminal() or "xterm"
HYPRCONTROL_DIR = Path.home() / "Project" / "hyprland"
HYPRCONTROL_MAIN = HYPRCONTROL_DIR / "main.py"
HYPRCONTROL_CLASS = "com.adam.hyprcontrol"
_FALLBACK_SETTINGS = ["gnome-control-center", "systemsettings", "xfce4-settings-manager", "nwg-look"]
_SYSTEM_SETTINGS = ["HYPRCONTROL", *_FALLBACK_SETTINGS]
APPS = {
    "spotify": ["spotify", "spotify-launcher"],
    "chrome": ["google-chrome-stable", "google-chrome", "chromium"],
    "google chrome": ["google-chrome-stable", "google-chrome", "chromium"],
    "chromium": ["chromium"],
    "firefox": ["firefox"],
    "edge": ["microsoft-edge-stable", "microsoft-edge"],
    "microsoft edge": ["microsoft-edge-stable", "microsoft-edge"],
    "brave": ["brave", "brave-browser"],
    "notepad": _EDITORS, "catatan": _EDITORS, "text editor": _EDITORS, "editor teks": _EDITORS,
    "kalkulator": ["qalculate-gtk", "gnome-calculator", "kcalc", "galculator", "mate-calc"],
    "calculator": ["qalculate-gtk", "gnome-calculator", "kcalc", "galculator", "mate-calc"],
    "vs code": ["code", "code-oss", "codium"], "vscode": ["code", "code-oss", "codium"],
    "visual studio code": ["code", "code-oss", "codium"],
    "explorer": _FILE_MANAGERS, "file explorer": _FILE_MANAGERS, "file manager": _FILE_MANAGERS,
    "task manager": ["missioncenter", "gnome-system-monitor", "plasma-systemmonitor", "TERM:btop", "TERM:htop"],
    "system monitor": ["missioncenter", "gnome-system-monitor", "plasma-systemmonitor", "TERM:btop", "TERM:htop"],
    "terminal": [_TERMINAL], "cmd": [_TERMINAL], "command prompt": [_TERMINAL], "powershell": [_TERMINAL],
    "settings": _SYSTEM_SETTINGS,
    "pengaturan": _SYSTEM_SETTINGS,
    "setelan": _SYSTEM_SETTINGS,
    "pengaturan sistem": _SYSTEM_SETTINGS,
    "setelan sistem": _SYSTEM_SETTINGS,
    "pengaturan laptop": _SYSTEM_SETTINGS,
    "setelan laptop": _SYSTEM_SETTINGS,
    "hyprcontrol": ["HYPRCONTROL"],
    "hypr control": ["HYPRCONTROL"],
    # All 15 HyprControl v3.0 (--page <id>) tabs mapped to natural Indonesian voice aliases:
    # 1. overview (Monitor Sistem)
    "hyprcontrol overview": ["HYPRCONTROL:overview"],
    "hyprcontrol monitor": ["HYPRCONTROL:overview"],
    "pengaturan monitor sistem": ["HYPRCONTROL:overview", *_FALLBACK_SETTINGS],
    "setelan monitor sistem": ["HYPRCONTROL:overview", *_FALLBACK_SETTINGS],
    # 2. power (Baterai & Kipas)
    "pengaturan daya": ["HYPRCONTROL:power", *_FALLBACK_SETTINGS],
    "setelan daya": ["HYPRCONTROL:power", *_FALLBACK_SETTINGS],
    "pengaturan baterai": ["HYPRCONTROL:power", *_FALLBACK_SETTINGS],
    "setelan baterai": ["HYPRCONTROL:power", *_FALLBACK_SETTINGS],
    "pengaturan kipas": ["HYPRCONTROL:power", *_FALLBACK_SETTINGS],
    "setelan kipas": ["HYPRCONTROL:power", *_FALLBACK_SETTINGS],
    "hyprcontrol power": ["HYPRCONTROL:power"],
    # 3. nitrosense (NitroSense & RGB)
    "pengaturan nitrosense": ["HYPRCONTROL:nitrosense", *_FALLBACK_SETTINGS],
    "setelan nitrosense": ["HYPRCONTROL:nitrosense", *_FALLBACK_SETTINGS],
    "nitrosense": ["HYPRCONTROL:nitrosense"],
    "hyprcontrol nitrosense": ["HYPRCONTROL:nitrosense"],
    # 4. kernel (Kernel, ZRAM & Log)
    "pengaturan kernel": ["HYPRCONTROL:kernel", *_FALLBACK_SETTINGS],
    "setelan kernel": ["HYPRCONTROL:kernel", *_FALLBACK_SETTINGS],
    "pengaturan zram": ["HYPRCONTROL:kernel", *_FALLBACK_SETTINGS],
    "setelan zram": ["HYPRCONTROL:kernel", *_FALLBACK_SETTINGS],
    "pengaturan log": ["HYPRCONTROL:kernel", *_FALLBACK_SETTINGS],
    "pengaturan log sistem": ["HYPRCONTROL:kernel", *_FALLBACK_SETTINGS],
    "setelan log sistem": ["HYPRCONTROL:kernel", *_FALLBACK_SETTINGS],
    "hyprcontrol kernel": ["HYPRCONTROL:kernel"],
    # 5. display (Layar & Refresh Rate)
    "pengaturan layar": ["HYPRCONTROL:display", *_FALLBACK_SETTINGS],
    "setelan layar": ["HYPRCONTROL:display", *_FALLBACK_SETTINGS],
    "pengaturan display": ["HYPRCONTROL:display", *_FALLBACK_SETTINGS],
    "pengaturan monitor": ["HYPRCONTROL:display", *_FALLBACK_SETTINGS],
    "pengaturan refresh rate": ["HYPRCONTROL:display", *_FALLBACK_SETTINGS],
    "setelan refresh rate": ["HYPRCONTROL:display", *_FALLBACK_SETTINGS],
    "hyprcontrol display": ["HYPRCONTROL:display"],
    # 6. hyprland (Hyprland & Mode)
    "pengaturan hyprland": ["HYPRCONTROL:hyprland", *_FALLBACK_SETTINGS],
    "setelan hyprland": ["HYPRCONTROL:hyprland", *_FALLBACK_SETTINGS],
    "pengaturan animasi": ["HYPRCONTROL:hyprland", *_FALLBACK_SETTINGS],
    "setelan animasi": ["HYPRCONTROL:hyprland", *_FALLBACK_SETTINGS],
    "hyprcontrol hyprland": ["HYPRCONTROL:hyprland"],
    # 7. theming (Tema & Wallpaper)
    "pengaturan tema": ["HYPRCONTROL:theming", *_FALLBACK_SETTINGS],
    "setelan tema": ["HYPRCONTROL:theming", *_FALLBACK_SETTINGS],
    "pengaturan wallpaper": ["HYPRCONTROL:theming", *_FALLBACK_SETTINGS],
    "setelan wallpaper": ["HYPRCONTROL:theming", *_FALLBACK_SETTINGS],
    "pengaturan tampilan": ["HYPRCONTROL:theming", *_FALLBACK_SETTINGS],
    "setelan tampilan": ["HYPRCONTROL:theming", *_FALLBACK_SETTINGS],
    "hyprcontrol theming": ["HYPRCONTROL:theming"],
    # 8. keyboard (Keyboard & Input — note: "pengaturan keyboard" stays on Digidaw's 4-zone RGB window)
    "hyprcontrol keyboard": ["HYPRCONTROL:keyboard"],
    "hypr control keyboard": ["HYPRCONTROL:keyboard"],
    "pengaturan touchpad": ["HYPRCONTROL:keyboard", *_FALLBACK_SETTINGS],
    "setelan touchpad": ["HYPRCONTROL:keyboard", *_FALLBACK_SETTINGS],
    "pengaturan keybind": ["HYPRCONTROL:keyboard", *_FALLBACK_SETTINGS],
    "setelan keybind": ["HYPRCONTROL:keyboard", *_FALLBACK_SETTINGS],
    "pengaturan input": ["HYPRCONTROL:keyboard", *_FALLBACK_SETTINGS],
    "setelan input": ["HYPRCONTROL:keyboard", *_FALLBACK_SETTINGS],
    # 9. ports (Port & Konektivitas)
    "pengaturan wifi": ["HYPRCONTROL:ports", "nm-connection-editor", *_FALLBACK_SETTINGS],
    "setelan wifi": ["HYPRCONTROL:ports", "nm-connection-editor", *_FALLBACK_SETTINGS],
    "pengaturan jaringan": ["HYPRCONTROL:ports", "nm-connection-editor", *_FALLBACK_SETTINGS],
    "setelan jaringan": ["HYPRCONTROL:ports", "nm-connection-editor", *_FALLBACK_SETTINGS],
    "pengaturan port": ["HYPRCONTROL:ports", *_FALLBACK_SETTINGS],
    "setelan port": ["HYPRCONTROL:ports", *_FALLBACK_SETTINGS],
    "pengaturan konektivitas": ["HYPRCONTROL:ports", *_FALLBACK_SETTINGS],
    "hyprcontrol ports": ["HYPRCONTROL:ports"],
    # 10. security (Keamanan & Privasi)
    "pengaturan keamanan": ["HYPRCONTROL:security", *_FALLBACK_SETTINGS],
    "setelan keamanan": ["HYPRCONTROL:security", *_FALLBACK_SETTINGS],
    "pengaturan privasi": ["HYPRCONTROL:security", *_FALLBACK_SETTINGS],
    "setelan privasi": ["HYPRCONTROL:security", *_FALLBACK_SETTINGS],
    "pengaturan firewall": ["HYPRCONTROL:security", *_FALLBACK_SETTINGS],
    "setelan firewall": ["HYPRCONTROL:security", *_FALLBACK_SETTINGS],
    "hyprcontrol security": ["HYPRCONTROL:security"],
    # 11. storage (Penyimpanan & Sampah)
    "pengaturan penyimpanan": ["HYPRCONTROL:storage", *_FALLBACK_SETTINGS],
    "setelan penyimpanan": ["HYPRCONTROL:storage", *_FALLBACK_SETTINGS],
    "pengaturan disk": ["HYPRCONTROL:storage", *_FALLBACK_SETTINGS],
    "setelan disk": ["HYPRCONTROL:storage", *_FALLBACK_SETTINGS],
    "pembersih sampah sistem": ["HYPRCONTROL:storage", *_FALLBACK_SETTINGS],
    "hyprcontrol storage": ["HYPRCONTROL:storage"],
    # 12. maintenance (Maintenance & Disk)
    "pengaturan pemeliharaan": ["HYPRCONTROL:maintenance", *_FALLBACK_SETTINGS],
    "setelan pemeliharaan": ["HYPRCONTROL:maintenance", *_FALLBACK_SETTINGS],
    "pengaturan maintenance": ["HYPRCONTROL:maintenance", *_FALLBACK_SETTINGS],
    "setelan maintenance": ["HYPRCONTROL:maintenance", *_FALLBACK_SETTINGS],
    "pengaturan update": ["HYPRCONTROL:maintenance", *_FALLBACK_SETTINGS],
    "setelan update": ["HYPRCONTROL:maintenance", *_FALLBACK_SETTINGS],
    "pengaturan systemd": ["HYPRCONTROL:maintenance", *_FALLBACK_SETTINGS],
    "hyprcontrol maintenance": ["HYPRCONTROL:maintenance"],
    # 13. ai_android (AI Lokal & Android)
    "pengaturan android": ["HYPRCONTROL:ai_android", *_FALLBACK_SETTINGS],
    "setelan android": ["HYPRCONTROL:ai_android", *_FALLBACK_SETTINGS],
    "pengaturan scrcpy": ["HYPRCONTROL:ai_android", *_FALLBACK_SETTINGS],
    "pengaturan adb": ["HYPRCONTROL:ai_android", *_FALLBACK_SETTINGS],
    "pengaturan ai lokal": ["HYPRCONTROL:ai_android", *_FALLBACK_SETTINGS],
    "setelan ai lokal": ["HYPRCONTROL:ai_android", *_FALLBACK_SETTINGS],
    "hyprcontrol android": ["HYPRCONTROL:ai_android"],
    "hyprcontrol ai": ["HYPRCONTROL:ai_android"],
    # 14. productivity (Jadwal, SSH & Backup)
    "pengaturan produktivitas": ["HYPRCONTROL:productivity", *_FALLBACK_SETTINGS],
    "setelan produktivitas": ["HYPRCONTROL:productivity", *_FALLBACK_SETTINGS],
    "pengaturan backup": ["HYPRCONTROL:productivity", *_FALLBACK_SETTINGS],
    "setelan backup": ["HYPRCONTROL:productivity", *_FALLBACK_SETTINGS],
    "pengaturan ssh": ["HYPRCONTROL:productivity", *_FALLBACK_SETTINGS],
    "setelan ssh": ["HYPRCONTROL:productivity", *_FALLBACK_SETTINGS],
    "pengaturan dotfiles": ["HYPRCONTROL:productivity", *_FALLBACK_SETTINGS],
    "hyprcontrol productivity": ["HYPRCONTROL:productivity"],
    # 15. containers (Docker & VM)
    "pengaturan docker": ["HYPRCONTROL:containers", *_FALLBACK_SETTINGS],
    "setelan docker": ["HYPRCONTROL:containers", *_FALLBACK_SETTINGS],
    "pengaturan kontainer": ["HYPRCONTROL:containers", *_FALLBACK_SETTINGS],
    "setelan kontainer": ["HYPRCONTROL:containers", *_FALLBACK_SETTINGS],
    "pengaturan container": ["HYPRCONTROL:containers", *_FALLBACK_SETTINGS],
    "pengaturan vm": ["HYPRCONTROL:containers", *_FALLBACK_SETTINGS],
    "setelan vm": ["HYPRCONTROL:containers", *_FALLBACK_SETTINGS],
    "pengaturan virtual machine": ["HYPRCONTROL:containers", *_FALLBACK_SETTINGS],
    "hyprcontrol docker": ["HYPRCONTROL:containers"],
    "hyprcontrol containers": ["HYPRCONTROL:containers"],
    "control panel": _SYSTEM_SETTINGS,
    "panel kontrol": _SYSTEM_SETTINGS,
    "pengaturan suara": ["pavucontrol", "pwvucontrol"], "sound settings": ["pavucontrol", "pwvucontrol"],
    "bluetooth": ["blueman-manager", "overskride", "blueberry", "gnome-control-center bluetooth"],
    "pengaturan bluetooth": ["blueman-manager", "overskride", "blueberry", "gnome-control-center bluetooth"],
    "bluetooth manager": ["blueman-manager", "overskride", "blueberry"],
    "bluetooth settings": ["blueman-manager", "overskride", "blueberry", "gnome-control-center bluetooth"],
    "paint": ["pinta", "kolourpaint", "drawing", "gimp"],
    "word": ["libreoffice --writer", "onlyoffice-desktopeditors", "wps"],
    "microsoft word": ["libreoffice --writer", "onlyoffice-desktopeditors", "wps"],
    "excel": ["libreoffice --calc", "onlyoffice-desktopeditors", "et"],
    "microsoft excel": ["libreoffice --calc", "onlyoffice-desktopeditors", "et"],
    "powerpoint": ["libreoffice --impress", "onlyoffice-desktopeditors", "wpp"],
    "kamera": ["snapshot", "cheese", "kamoso", "guvcview"], "camera": ["snapshot", "cheese", "kamoso", "guvcview"],
    "jam": ["gnome-clocks"], "clock": ["gnome-clocks"],
    "microsoft store": ["gnome-software", "plasma-discover", "pamac-manager", "octopi"],
    "store": ["gnome-software", "plasma-discover", "pamac-manager", "octopi"],
    "snipping tool": ["flameshot gui", "spectacle", "satty", "swappy"],
    "whatsapp": ["zapzap", "whatsapp-for-linux", "whatsie", "https://web.whatsapp.com"],
    "whatsapp bisnis": ["wasistlos"], "whatsapp business": ["wasistlos"], "wa bisnis": ["wasistlos"], "wa business": ["wasistlos"],
    "discord": ["discord", "vesktop", "webcord"], "telegram": ["telegram-desktop", "Telegram"],
    "steam": ["steam"], "obs": ["obs"], "vlc": ["vlc"], "zoom": ["zoom"], "gimp": ["gimp"],
    "recycle bin": ["trash:///"], "tempat sampah": ["trash:///"], "trash": ["trash:///"],
}
_editor_proc = os.path.basename(ld.text_editor() or "mousepad")
_fm_proc = ld.file_manager() or "thunar"
PROCESS_ALIASES = {
    "chrome": "chrome", "google chrome": "chrome", "chromium": "chromium", "edge": "msedge",
    "microsoft edge": "msedge", "firefox": "firefox", "brave": "brave", "notepad": _editor_proc,
    "catatan": _editor_proc, "text editor": _editor_proc, "editor teks": _editor_proc,
    "kalkulator": "qalculate-gtk", "calculator": "qalculate-gtk",
    "vs code": "code", "vscode": "code", "visual studio code": "code",
    "word": "soffice.bin", "excel": "soffice.bin", "powerpoint": "soffice.bin", "libreoffice": "soffice.bin",
    "spotify": "spotify", "paint": "pinta", "discord": "discord", "telegram": "telegram-desktop",
    "whatsapp": "zapzap", "whatsapp bisnis": "wasistlos", "whatsapp business": "wasistlos", "wa bisnis": "wasistlos",
    "wa business": "wasistlos", "task manager": "missioncenter", "terminal": os.path.basename(_TERMINAL),
    "steam": "steam", "zoom": "zoom", "obs": "obs", "vlc": "vlc", "gimp": "gimp",
    "file manager": _fm_proc, "explorer": _fm_proc, "file explorer": _fm_proc,
    "bluetooth": "blueman-manager", "pengaturan bluetooth": "blueman-manager",
    "bluetooth manager": "blueman-manager", "bluetooth settings": "blueman-manager",
    "pengaturan": HYPRCONTROL_CLASS, "setelan": HYPRCONTROL_CLASS, "settings": HYPRCONTROL_CLASS,
    "pengaturan sistem": HYPRCONTROL_CLASS, "setelan sistem": HYPRCONTROL_CLASS,
    "pengaturan laptop": HYPRCONTROL_CLASS, "setelan laptop": HYPRCONTROL_CLASS,
    "pengaturan hyprland": HYPRCONTROL_CLASS, "setelan hyprland": HYPRCONTROL_CLASS,
    "hyprcontrol": HYPRCONTROL_CLASS, "hypr control": HYPRCONTROL_CLASS,
    "nitrosense": HYPRCONTROL_CLASS, "pengaturan nitrosense": HYPRCONTROL_CLASS,
    "pengaturan kernel": HYPRCONTROL_CLASS, "pengaturan pemeliharaan": HYPRCONTROL_CLASS,
    "pengaturan maintenance": HYPRCONTROL_CLASS, "pengaturan docker": HYPRCONTROL_CLASS,
    "pengaturan kontainer": HYPRCONTROL_CLASS, "pengaturan android": HYPRCONTROL_CLASS,
    "pengaturan produktivitas": HYPRCONTROL_CLASS, "pengaturan layar": HYPRCONTROL_CLASS,
    "pengaturan daya": HYPRCONTROL_CLASS, "pengaturan baterai": HYPRCONTROL_CLASS,
    "pengaturan tema": HYPRCONTROL_CLASS, "pengaturan penyimpanan": HYPRCONTROL_CLASS,
    "pengaturan keamanan": HYPRCONTROL_CLASS, "pengaturan jaringan": HYPRCONTROL_CLASS,
}
PROTECTED_PROCESSES = {
    "systemd", "init", "kthreadd", "hyprland", "xwayland", "pipewire", "pipewire-pulse", "wireplumber",
    "dbus-daemon", "dbus-broker", "dbus-broker-launch", "sddm", "gdm", "login", "agetty", "uwsm",
    "polkitd", "networkmanager", "systemd-logind", "xdg-desktop-portal", "xdg-desktop-portal-hyprland",
    "python", "python3", "python3.12", "sshd",
}


def _protected(process_name: str) -> bool:
    return process_name.lower() in PROTECTED_PROCESSES


def _launch_hyprcontrol(page: str = "") -> str | None:
    """Launch ~/Project/hyprland (HyprControl GTK4/Libadwaita app) with system Python outside Digidaw's venv."""
    if not HYPRCONTROL_MAIN.is_file():
        return None
    py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else (shutil.which("python3") or "python3")
    argv = [py, str(HYPRCONTROL_MAIN), *(["--page", page] if page else [])]
    workspace = getattr(ld._opening, "workspace", "")
    if workspace and ld.hyprland():
        cmd = " ".join(["env", "-u", "VIRTUAL_ENV", "-u", "PYTHONHOME", "-u", "PYTHONPATH", *map(shlex.quote, argv)])
        if ld.dispatch("exec", f"[workspace {workspace} silent] {cmd}"):
            return HYPRCONTROL_CLASS
    opts = oscompat.detached()
    env = dict(opts["env"])
    for key in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH"):
        env.pop(key, None)
    opts["env"] = env
    try:
        subprocess.Popen(oscompat.scope_cmd(argv), cwd=str(HYPRCONTROL_DIR), **opts)
        return HYPRCONTROL_CLASS
    except OSError:
        return None


def _linux_launch(target: str, cwd: str | None = None) -> str | None:
    """Start one Linux app candidate; returns the program that was started (None if not installed)."""
    if target == "HYPRCONTROL" or target.startswith("HYPRCONTROL:"):
        page = target.partition(":")[2].strip()
        return _launch_hyprcontrol(page)
    if target.startswith(("http://", "https://")):
        oscompat.open_url(target)
        return "browser"
    if re.match(r"^[a-z][\w+.-]*:", target) and " " not in target:      # trash:///, spotify:search:..., mailto:
        return target if (ld.open_in_file_manager(target) if target.startswith("trash:") else
                          ld.spawn(["xdg-open", target])) else None
    if target.startswith("TERM:"):
        program = target[5:]
        if not shutil.which(program):
            return None
        return program if ld.open_terminal(cwd or str(Path.home()), command=program, title=program, floating=True) else None
    if os.path.exists(target):
        return target if ld.spawn(["xdg-open", target]) else None
    argv = shlex.split(target)
    if not argv or not shutil.which(argv[0]):
        return None
    base = os.path.basename(argv[0])
    if len(argv) == 1 and base in ld.TERMINALS:
        return base if ld.open_terminal(cwd or str(Path.home()), title="terminal", program=argv[0], floating=True) else None
    return base if ld.spawn(argv, cwd=cwd) else None


_start_apps_cache: list[dict] | None = None


def _match_key(text: str, mapping: dict) -> str | None:
    """Find the longest mapping key that appears as a whole word/phrase in text."""
    text = text.lower().strip()
    for key in sorted(mapping, key=len, reverse=True):
        if re.search(rf"(?<!\w){re.escape(key)}(?!\w)", text):
            return key
    return None


def _start_apps() -> list[dict]:
    """All apps visible in the Linux application menu (.desktop entries), cached."""
    global _start_apps_cache
    if _start_apps_cache is None:
        try:
            _start_apps_cache = ld.desktop_apps()
        except Exception:
            _start_apps_cache = []
    return _start_apps_cache


GENERIC_APP_WORDS = {"aplikasi", "aplikasinya", "app", "apps", "program", "software", "aplikasi itu", "itu", "ini"}


_SECONDARY_APP_WORDS = re.compile(r"\b(?:adapters?|daemon|server|agent|helper|applet|preferences)\b", re.IGNORECASE)


def _prefer_used(matches: list[dict], asked: str = "") -> dict:
    """Several apps fit: prefer primary manager/app entries over secondary helper/adapter dialogs, then most used."""
    import habits
    asked_secondary = bool(_SECONDARY_APP_WORDS.search(asked or ""))
    return max(
        matches,
        key=lambda a: (
            0 if (not asked_secondary and _SECONDARY_APP_WORDS.search(a.get("Name", ""))) else 1,
            habits.usage_count("app", a["Name"]),
        ),
    )


def _find_start_app(name: str) -> dict | None:
    """Exact name > name starting with it > a word starting with it > a close spelling. Short or generic names
    ('ho', 'aplikasi') only match exactly, so a misheard fragment never opens some random app."""
    name = name.lower().strip()
    if not name or name in GENERIC_APP_WORDS:
        return None
    apps = _start_apps()
    lowered = [(a["Name"].lower(), a) for a in apps
               if "uninstall" not in a["Name"].lower() or "uninstall" in name]
    lowered += [(a["NameID"].lower(), a) for a in apps if a.get("NameID")]      # Linux: Indonesian app names
    exact = [a for n, a in lowered if n == name]
    if exact:
        return exact[0]
    if len(name) < 3:
        return None
    for tier in ([a for n, a in lowered if n.startswith(name)],
                 [a for n, a in lowered if re.search(rf"\b{re.escape(name)}", n)]):
        if tier:
            return _prefer_used(tier, name)
    if len(name) >= 4:
        close = difflib.get_close_matches(name, [n for n, _ in lowered], n=1, cutoff=0.75)
        if close:
            return next(a for n, a in lowered if n == close[0])
    return None


def _suggestions(name: str) -> str:
    """' Maksud Anda X atau Y?' for a name that wasn't found (empty when nothing is similar)."""
    names = sorted({a["Name"] for a in _start_apps()})
    close = difflib.get_close_matches(name.lower().strip(), [n.lower() for n in names], n=2, cutoff=0.55)
    if not close:
        return ""
    pretty = [next(n for n in names if n.lower() == c) for c in close]
    return f" Maksud Anda {' atau '.join(pretty)}?"


JUST_OPENED_SECONDS = 90
_opening = {"name": "", "at": 0.0, "had": frozenset()}      # the app Digidaw opened last, and the windows it had before that


def _note_opening(name: str):
    try:
        import window_manager
        had = frozenset(w["hwnd"] for w in window_manager.app_windows(name))
    except Exception:
        had = frozenset()
    _opening.update(name=name.lower().strip(), at=time.time(), had=had)


def _window_just_opened(app_wins: list[dict]) -> dict | None:
    """The one window of these that Digidaw opened a moment ago. "Buka terminal" … "tutup terminal" (7 s later, 13 Nov) was answered
    with the list of all four terminals and "Mau tutup yang mana?", twice, and "cukup" both times."""
    if time.time() - _opening["at"] > JUST_OPENED_SECONDS:
        return None
    new = [w for w in app_wins if w["hwnd"] not in _opening["had"]]
    return new[0] if len(new) == 1 and len(app_wins) > 1 else None


def open_application(name: str, new_window: bool = False) -> str:
    """Open any installed application on the PC by name (e.g. 'notepad', 'chrome', 'spotify',
    'word', 'steam', 'kalkulator', a game name). Searches the desktop app menu if not a common app.
    An app already open is shown instead; new_window=True opens another one ('buka firefox baru')."""
    _note_opening(name)
    return _open_application_linux(name, new_window)


# these open another window on purpose: "buka terminal" twice is two terminals
SEVERAL_WINDOWS = {"terminal", "kitty", "alacritty", "foot", "konsole", "konsol", "console", "file manager", "file explorer", "explorer", "thunar",
                   "nautilus", "dolphin", "notepad", "mousepad", "text editor", "kalkulator", "calculator"}


def _open_application_linux(name: str, new_window: bool = False) -> str:
    import resolver
    import window_manager
    name = resolver.SHORT.get(name.lower().strip(), name)      # "wasis lord", as Google wrote it, from the local brain or the AI
    if name.lower().strip() in ("kamera", "camera"):
        try:
            import gesture_mouse
            if gesture_mouse.is_active():
                return gesture_mouse.gesture_preview(show=True)
        except Exception:
            pass
    leaving = _closing.pop(name.lower().strip(), None)
    if leaving:                        # "tutup firefox, buka firefox": it first has to be gone
        leaving.join(CLOSE_GRACE_SECONDS * 2 + 2)
    key = _match_key(name, APPS)
    hypr_page = next((c.partition(":")[2].strip() for c in APPS.get(key or "", ()) if str(c).startswith("HYPRCONTROL:")), "")
    open_window = (window_manager.find_app(name) or getattr(window_manager, "find_minimized_app", lambda _: None)(name)) if not new_window else None
    if open_window:
        if hypr_page and HYPRCONTROL_MAIN.is_file():
            _launch_hyprcontrol(hypr_page)       # single-instance Adw.Application switches directly to the requested tab
        if ld.opening_quietly():         # a routine run twice doesn't open everything twice
            return f"{name} sudah terbuka, {T}."
        if name.lower().strip() not in SEVERAL_WINDOWS and (key or "") not in SEVERAL_WINDOWS:
            return window_manager.focus_window(name)      # "buka Firefox" three times is one Firefox, in front
    if key:
        before = _hwnds()
        for candidate in APPS[key]:
            started = _linux_launch(candidate)
            if started:
                proc_key = _match_key(key, PROCESS_ALIASES)
                bring_forward(before, PROCESS_ALIASES[proc_key] if proc_key else started)
                return f"Membuka {key}, {T}."
        if not _find_start_app(name):
            return f"Aplikasi {key} belum terpasang di komputer ini, {T}."

    app = _find_start_app(name)
    if app:
        before = _hwnds()
        if not ld.launch_app(app):
            return f"Gagal membuka {app['Name']}, {T}."
        program = os.path.basename((ld._exec_argv(app["Exec"]) or [""])[0])
        bring_forward(before, program if program not in ("env", "flatpak", "gtk-launch") else app["Name"].split()[0])
        return f"Membuka {app['Name']}, {T}."

    exe = name.strip()
    if shutil.which(exe):
        before = _hwnds()
        _linux_launch(exe)
        bring_forward(before, exe)
        return f"Menjalankan {exe}, {T}."
    if _match_key(name, WEBSITES):
        return open_website(name)      # "buka tiktok" with no desktop app -> the website
    import site_finder
    visited = site_finder.visited(name)
    if visited:
        return open_website(site_finder.host_of(visited))      # "buka komiku": no app, but a site the user goes to
    return f"Aplikasi '{name}' tidak ditemukan di komputer ini, {T}.{_suggestions(name)}"


BROWSER_EXES = {"chrome": "chrome", "google chrome": "chrome", "firefox": "firefox", "mozilla": "firefox",
                "edge": "msedge", "microsoft edge": "msedge", "brave": "brave", "opera": "opera"}
_LINUX_BROWSER_FAMILY = {"chrome": "chrome", "firefox": "firefox", "msedge": "edge", "brave": "brave", "opera": "opera"}


def _open_url(url: str, browser: str = ""):
    exe = BROWSER_EXES.get(browser.lower().strip()) if browser else None
    bring_forward(_hwnds(), exe or _default_browser_process())
    if exe:
        command = ld.browser_command(_LINUX_BROWSER_FAMILY[exe])
        if command and ld.spawn([command, url]):
            return
    oscompat.open_url(url)


def open_website(site: str, browser: str = "") -> str:
    """Open a website in the browser. Accepts a known name (youtube, gmail, instagram...),
    a domain/URL (e.g. 'detik.com'), or otherwise performs a Google search. browser = 'chrome',
    'firefox', 'edge'... when the user names one (empty = default browser)."""
    s = site.strip()
    where = f" di {browser.title()}" if browser else ""
    key = _match_key(s, WEBSITES)
    if key:
        _open_url(WEBSITES[key], browser)
        return f"Membuka {key}{where}, {T}."
    if re.match(r"^(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?$", s):
        url = s if s.startswith("http") else "https://" + s
        _open_url(url, browser)
        return f"Membuka {s}{where}, {T}."
    import site_finder
    found = site_finder.find(s, online=True)      # "medanpedia": the site itself, not a page of search results about it
    if found:
        _open_url(found, browser)
        return f"Membuka {site_finder.host_of(found)}{where}, {T}."
    return google_search(s, browser)


def open_app_or_web(target: str) -> str:
    """Local-router helper: try app, then website, then web search."""
    if _match_key(target, WEBSITES):
        return open_website(target)
    result = open_application(target)
    if "tidak ditemukan" in result:
        return open_website(target)
    return result


BROWSER_PROCESSES = ("firefox", "chrome", "chromium", "brave", "msedge", "opera", "vivaldi")


def close_many(names: list[str]) -> str:
    """Close several running apps at once, e.g. ['firefox', 'mousepad'] ('tutup firefox dan mousepad').
    'browser' closes whichever web browser is running."""
    results = []
    for name in (n.strip() for n in names if n.strip()):
        if re.fullmatch(r"(?:web )?browser|peramban", name.lower()):
            running = [b for b in BROWSER_PROCESSES if _matching_processes(b)]
            if not running:
                results.append(f"Tidak ada browser yang sedang berjalan, {T}.")
            for b in running:
                results.append(close_application(b))
            continue
        import window_manager_linux
        if window_manager_linux.MUSIC_WORDS.fullmatch(name.lower()):     # "tutup musik dan Firefox": the music is Digidaw's own player, not an app called "musik" (3 times, 7 Nov)
            import media
            results.append(media.media_control("close"))
            continue
        results.append(close_application(name))
    return " ".join(results) or f"Tidak ada yang ditutup, {T}."


def close_all_apps(immediate: bool = False, workspace: str = "") -> str:
    """Close every open app window ('tutup semua aplikasi' or 'tutup semua aplikasi di workspace 1'); Digidaw itself and its music player stay.
    immediate: True when the user says 'langsung tutup semua aplikasi' / 'tanpa konfirmasi' (closes right away);
    False asks for confirmation first. workspace: optional workspace number to close only apps on that workspace."""
    import window_manager
    ws = ""
    if str(workspace or "").strip():
        ws = (window_manager._workspace_arg(workspace) if hasattr(window_manager, "_workspace_arg") else None) or str(workspace).strip()
    wins = window_manager.closable_windows(workspace=ws) if ws else window_manager.closable_windows()
    place = f" di workspace {ws}" if ws else ""
    if not wins:
        return f"Tidak ada aplikasi yang terbuka{place}, {T}."
    if immediate:
        return window_manager.close_all_windows(workspace=ws) if ws else window_manager.close_all_windows()
    import persona
    apps = sorted({persona.brand((w.get("class") or w["process"]).split(".")[-1]) for w in wins})     # ("com.ktechpit.whatsie" was read out)
    apps = [a for a in apps if a.lower() != "desktop"] or apps                                          # (a desktop layer is no app to name)
    apps = [{"Google-chrome": "Google Chrome", "Org.telegram.desktop": "Telegram",
             "Whatsie": "WhatsApp", "Wasistlos": "WhatsApp Bisnis", "Kitty": "Terminal"}.get(a, a) for a in apps]
    named = apps[:5]
    listed = named[0] if len(named) == 1 else ", ".join(named[:-1]) + " dan " + named[-1]
    more = f" dan {len(apps) - 5} lainnya" if len(apps) > 5 else ""
    # ("Yakin menutup semua aplikasi (5 jendela: Desktop, Discord, Google-chrome, ...), Tuan?" read like a log line, 21 Nov)
    do_close = (lambda: window_manager.close_all_windows(workspace=ws)) if ws else window_manager.close_all_windows
    return safety.guard(f"menutup semua aplikasi{place} ({len(wins)} jendela: {', '.join(apps[:5])})", do_close,
                        asking=f"Yakin semua aplikasi{place} ditutup, {T}? Yang terbuka: {listed}{more}.")


def open_many(names: list[str]) -> str:
    """Open several apps and/or websites at once, e.g. ['terminal', 'mousepad'] or ['firefox', 'youtube']."""
    results = []
    for i, name in enumerate(n.strip() for n in names if n.strip()):
        if i:
            time.sleep(0.7)      # let the previous window map first so focus lands on the right one
        results.append(open_app_or_web(name))
    return " ".join(results) or f"Tidak ada yang dibuka, {T}."


# Digidaw's own media players (separate browser profiles): "tutup firefox" means the user's browser, not these
PLAYER_MARKERS = ("browser_profile_firefox", "browser_profile_linux", "browser_profile")


def _closable(p: psutil.Process) -> bool:
    """Only the user's own programs: never kernel threads (no command line), other users' or system processes,
    and never Digidaw's media player."""
    try:
        cmdline = p.cmdline()
        if not cmdline:
            return False
        if p.uids().real != os.getuid():
            return False
        for proc in [p] + p.parents():           # the player's tab processes don't carry the profile path
            args = " ".join(proc.cmdline())
            if any(marker in args for marker in PLAYER_MARKERS):
                return False
        return True
    except psutil.Error:
        return False


# background helpers that outlive their app (Chrome's crash reporter keeps running after Chrome is closed):
# never "the app" — "tutup Chrome" with only these left means Chrome isn't open
# (Firefox names its tab processes "Web Content", "file:// Content", "Isolated Web Co"...: closing one crashes tabs)
HELPER_PROCESS_RE = re.compile(r"crashpad|crash_?handler|crash_?reporter|web ?content|file:// content|isolated web|"
                               r"privileged cont|webextensions|rdd process|socket process|utility process|"
                               r"forkserver|gpu-process|zygote", re.IGNORECASE)


def _program_of(name: str) -> str:
    """The program behind an app menu name ("Kamera" -> "guvcview"), "" when there is no such app."""
    try:
        import resolver
        apps, _ = resolver._static_candidates()
    except Exception:
        return ""
    want = name.lower().strip()
    for entry in apps:
        key, label, target = entry[0], entry[2], entry[3] if len(entry) > 3 else ""
        if target and want in (str(key).lower(), str(label).lower()):
            return str(target).lower()
    return ""


def _matching_processes(name: str) -> list[psutil.Process]:
    key = _match_key(name, PROCESS_ALIASES)
    target = PROCESS_ALIASES[key] if key else name.lower().replace(" ", "")
    stem = target
    procs = []
    for p in psutil.process_iter(["name", "pid"]):
        pname = (p.info["name"] or "").lower()
        if _protected(pname) or p.info["pid"] == os.getpid() or HELPER_PROCESS_RE.search(pname):
            continue
        base = pname
        # exact name, or the name starts with it ("fire" -> firefox); a fragment inside a word ("gra" in
        # "migration") never matches
        if pname == target or (len(stem) >= 3 and base.startswith(stem)) or \
                (len(stem) >= 5 and re.search(rf"(?:^|[-_.]){re.escape(stem)}", base)):
            if _closable(p):
                procs.append(p)
    return procs


CLOSE_GRACE_SECONDS = 3.0
WINDOW_CLOSE_FIRST = {"firefox", "firefox-bin", "librewolf", "thunderbird", "zen", "floorp"}      # how long an app may take to quit before it is stopped forcibly


CLOSE_ANSWER_SECONDS = 0.5     # "tutup Firefox" took 3.1 s to answer, waiting for it to be gone; what's asked to close is closed anyway
_closing: dict[str, threading.Thread] = {}      # what is still on its way out, by the name it was called


def _quit_soon(procs: list[psutil.Process], names: str, said: str = "") -> tuple[list[psutil.Process], list[psutil.Process]]:
    """_quit_processes, for someone waiting for an answer: an app that takes its time goes on quitting behind the answer. Whatever still doesn't stop is said."""
    done: dict = {}

    def run():
        done["result"] = _quit_processes(procs)
        alive, denied = done["result"]
        if not late.is_set() or not (alive or denied):
            return
        print(f"[tutup] {names} tidak mau berhenti")
        if ANNOUNCE:
            ANNOUNCE(f"{names} tidak mau berhenti, {T}.", "warning")

    late = threading.Event()
    thread = threading.Thread(target=run, daemon=True, name="close-app")
    thread.start()
    thread.join(CLOSE_ANSWER_SECONDS)
    if "result" in done:
        return done["result"]
    late.set()
    if "result" in done:               # (finished in that very moment)
        return done["result"]
    _closing[said.lower().strip() or names.lower()] = thread
    return [], []


def _quit_processes(procs: list[psutil.Process]) -> tuple[list[psutil.Process], list[psutil.Process]]:
    """Close apps cleanly via SIGTERM (or window close first for Firefox so it saves its session),
    then SIGKILL whatever stays hung after CLOSE_GRACE_SECONDS. Returns (still_alive, access_denied)."""
    pids = {p.pid for p in procs}
    denied = []

    def parent(p):
        try:
            return p.ppid()
        except psutil.Error:
            return None

    def name_of(p):
        info = getattr(p, "info", None) or {}
        try:
            return (info.get("name") or p.name() or "").lower()
        except psutil.Error:
            return ""

    mains = [p for p in procs if parent(p) not in pids]         # main processes; children follow them
    gentle = [p for p in mains if name_of(p) in WINDOW_CLOSE_FIRST]
    if gentle:
        # Firefox treats SIGTERM as a crash ("Restore Session" next start): close its windows like clicking X
        import window_manager
        window_manager.close_windows_of({p.pid for p in gentle})
        psutil.wait_procs(gentle, timeout=CLOSE_GRACE_SECONDS)
    for p in mains:
        try:
            p.terminate()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            denied.append(p)
    _, alive = psutil.wait_procs(procs, timeout=CLOSE_GRACE_SECONDS)
    for p in alive:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            if p not in denied:
                denied.append(p)
    _, alive = psutil.wait_procs(alive, timeout=2)
    return alive, denied


PROCESS_SAID = {"soffice": "LibreOffice", "oosplash": "LibreOffice", "thunar": "File Manager", "wasistlos": "WhatsApp Bisnis",
                "whatsie": "WhatsApp", "com.adam.hyprcontrol": "HyprControl", "hyprcontrol": "HyprControl"}


def _process_said(process: str) -> str:
    """"LibreOffice", not "Soffice.bin"."""
    base = process.removesuffix(".exe").removesuffix(".bin")
    return PROCESS_SAID.get(base.lower(), base)


def _nothing_to_close(name: str) -> str:
    """Probably a misheard name ("tutup Revo"): what is open helps more than only "it isn't"."""
    message = f"Tidak ada aplikasi '{name}' yang sedang berjalan, {T}."
    try:
        import window_manager
        labels = sorted({SPOKEN_LABEL(w) for w in window_manager.closable_windows()})
    except Exception:
        return message
    return f"{message} Yang terbuka: {', '.join(labels[:5])}." if labels else message


def SPOKEN_LABEL(w: dict) -> str:
    return _process_said(w.get("class") or w["process"]).split(".")[-1].capitalize()


def _service_that_comes_back(procs: list) -> str:
    """The user service these processes run in, if systemd brings it back whatever ends it (Restart=always). Ending only the
    process means nothing there: "tutup Hermes" answered "sudah ditutup", and it was back 5 s later (6 Nov)."""
    for p in procs:
        try:
            with open(f"/proc/{p.pid}/cgroup") as f:
                found = re.search(r"/user@\d+\.service/(?:[^/\n]+/)*([^/\n]+\.service)\s*$", f.read(), re.MULTILINE)
        except OSError:
            continue
        if found and ld.out(["systemctl", "--user", "show", found[1], "-p", "Restart", "--value"]) == "always":
            return found[1]
    return ""


_last_command = {"text": "", "at": 0.0}


def _command_has_all() -> bool:
    return (time.time() - _last_command.get("at", 0.0) < 3.0
            and bool(re.search(r"\b(?:semua|semuanya|seluruh|seluruhnya)\b", _last_command.get("text", "").lower())))


def close_application(name: str, force: bool = False) -> str:
    """Close a running application by name (e.g. 'chrome', 'notepad', 'spotify') completely and without
    questions: the app gets no chance to ask "save changes?" or "close all tabs?"; if it doesn't quit within
    a few seconds it is stopped forcibly. force=True kills it immediately (frozen apps, 'paksa tutup')."""
    import window_manager
    low_name = (name or "").lower().strip()
    m_all_ws = re.fullmatch(r"semua(?:nya)?(?: (?:aplikasi|jendela|program|app|window))? (?:di|pada) workspace (\d{1,2})", low_name)
    if m_all_ws:
        return close_all_apps(immediate=force, workspace=m_all_ws[1])
    if low_name in ("catatan", "pengelola catatan", "daftar catatan", "jendela catatan"):
        import hud_server
        if hud_server.close_notes():
            return f"Pengelola catatan sudah ditutup, {T}."
    if (name or "").lower().strip() in ("kamera", "camera"):
        try:
            import hud_server
            if hud_server.close_gesture_pip():
                return f"Pratinjau kamera gestur sudah ditutup, {T}."
        except Exception:
            pass
    clean_name, qual = (window_manager.parse_window_qualifier(name)
                        if hasattr(window_manager, "parse_window_qualifier") else (name, {}))
    all_windows = bool(qual.get("all")) or _command_has_all()
    if clean_name and (qual.get("all") or qual.get("workspace") or qual.get("active") or qual.get("index") is not None):
        name = clean_name
    procs = _matching_processes(name)
    if not procs:
        program = _program_of(name)      # "kamera" is the app menu's "Kamera", which runs guvcview
        if program and program != name.lower().replace(" ", ""):
            procs = _matching_processes(program)
    if not procs:
        w = window_manager._find(name)   # e.g. Store apps whose window has another process
        if not w:
            return _nothing_to_close(name)
        # named by its title ("tutup agenda"), or it's one window of many: that window is meant, not the whole browser
        # (quitting it once took the HUD along)
        said = name.lower().strip()
        by_title = said in w["title"].lower() and said.replace(" ", "") not in window_manager._names(w)
        if by_title or any(o["pid"] == w["pid"] and o["hwnd"] != w["hwnd"] for o in window_manager._windows()):
            window_manager.close_window(w)
            return f"{name.strip().capitalize()} sudah ditutup, {T}."
        try:
            procs = [psutil.Process(w["pid"])]
            procs[0].info = {"name": procs[0].name(), "pid": w["pid"]}
        except psutil.Error:
            return f"Tidak ada aplikasi '{name}' yang sedang berjalan, {T}."
        if _protected(procs[0].info["name"]):
            if not window_manager._is_digidaw(w) and w.get("hwnd"):
                window_manager.close_window(w)
                cls_label = PROCESS_SAID.get((w.get("class") or "").lower(), "")
                label = name.strip().capitalize() if len(name.strip()) >= 3 else (cls_label or w.get("title") or "Jendela")
                return f"{label} sudah ditutup, {T}."
            return f"{procs[0].info['name']} adalah proses sistem; tidak saya tutup, {T}."
    names = ", ".join(sorted({_process_said(p.info["name"]) for p in procs}))
    if "," not in names and len(name.strip()) >= 4 and name.lower().replace(" ", "") not in names.lower().replace(" ", ""):
        names = name.strip().capitalize()    # "tutup notepad" closes Mousepad: answer with the word the user said

    unit = _service_that_comes_back(procs)
    if unit:
        stopped = ld.run(["systemctl", "--user", "stop", unit], timeout=20)
        if stopped and stopped.returncode == 0:
            procs = [p for p in procs if p.is_running()]
            if not procs:
                again = "; ia menyala lagi saat login berikutnya" if ld.out(["systemctl", "--user", "show", unit, "-p", "UnitFileState", "--value"]) == "enabled" else ""
                return f"{names} sudah ditutup, {T}. Ini berjalan sebagai layanan, jadi layanannya saya hentikan{again}."

    if not force:
        pids = {p.pid for p in procs}
        if any(window_manager._is_digidaw(w) and w["pid"] in pids and w["pid"] != os.getpid() for w in window_manager._windows()):
            # the HUD is a window of this browser: quitting the browser would take the HUD along ("paksa tutup" still does)
            closed = window_manager.close_windows_of(pids)
            return f"{names} sudah ditutup, {T}. HUD tetap terbuka." if closed else f"Hanya HUD yang terbuka di {names}, {T}."
        app_wins = window_manager.app_windows(name, pids) if hasattr(window_manager, "app_windows") else []
        if len(app_wins) > 1 or qual.get("workspace") or qual.get("active") or qual.get("index") is not None:
            spoken = getattr(window_manager, "SPOKEN_APP", {})
            raw_lbl = window_manager._app_label(app_wins[0]) if app_wins else names
            label = spoken.get(raw_lbl.lower(), raw_lbl)
            if qual.get("workspace"):
                ws_wins = [w for w in app_wins if str(w.get("workspace")) == qual["workspace"]]
                if not ws_wins:
                    return f"Tidak ada {label} di workspace {qual['workspace']}, {T}."
                for w in ws_wins:
                    window_manager.close_window(w)
                return f"{label} di workspace {qual['workspace']} sudah ditutup, {T}."
            if qual.get("active") and app_wins:
                w = app_wins[0]
                window_manager.close_window(w)
                return f"{label} {window_manager._window_short_desc(w, label)} sudah ditutup, {T}."
            if qual.get("index") is not None and app_wins and -len(app_wins) <= qual["index"] < len(app_wins):
                w = app_wins[qual["index"]]
                window_manager.close_window(w)
                return f"{label} {window_manager._window_short_desc(w, label)} sudah ditutup, {T}."
            if len(app_wins) > 1 and not all_windows:
                SINGLE_SESSION_APPS = {"guvcview", "kamera", "camera", "cheese", "kamoso", "snapshot", "pavucontrol", "alsamixer"}
                is_single_session = (
                    name.lower().strip() in SINGLE_SESSION_APPS
                    or label.lower().strip() in SINGLE_SESSION_APPS
                    or any(p.info.get("name", "").lower() in SINGLE_SESSION_APPS for p in procs)
                )
                newest = None if is_single_session else _window_just_opened(app_wins)
                if newest:
                    _opening["at"] = 0.0
                    window_manager.close_window(newest)
                    return f"{label} yang baru dibuka sudah ditutup, {T}."
                if not is_single_session:
                    return window_manager.ask_which_window("close", label, name, app_wins)
                all_windows = True
        alive, denied = _quit_soon(procs, names, name)
        if denied:
            pids = sorted({p.pid for p in denied})
            label = ", ".join(sorted({p.info["name"].removesuffix(".exe") for p in denied}))
            return safety.guard(f"menghentikan {label} sebagai administrator ({ADMIN_PROMPT})",
                                _kill_elevated, pids=pids, label=label)
        if alive:
            return f"{names} tidak mau berhenti, {T}. Kemungkinan prosesnya sedang macet di sistem."
        return f"{names} sudah ditutup, {T}."

    denied = []
    for p in procs:
        try:
            p.terminate()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            denied.append(p)
    if denied:
        pids = sorted({p.pid for p in denied})
        label = ", ".join(sorted({p.info["name"].removesuffix(".exe") for p in denied}))
        return safety.guard(f"menghentikan {label} sebagai administrator ({ADMIN_PROMPT})",
                            _kill_elevated, pids=pids, label=label)
    return f"{names} dihentikan paksa, {T}."


def _kill_elevated(pids: list[int], label: str) -> str:
    ok, out = run_elevated("kill -9 " + " ".join(str(p) for p in pids))
    if not ok:
        return f"{label} tidak dihentikan karena {out}, {T}."
    alive = [p for p in pids if psutil.pid_exists(p)]
    if alive:
        return f"{label} tetap berjalan walau sebagai administrator; kemungkinan ini proses sistem yang dilindungi, {T}."
    return f"{label} sudah dihentikan sebagai administrator, {T}."


def list_running_apps() -> str:
    """The applications that are open, and which of them use the most ('aplikasi apa saja yang berjalan')."""
    import everyday
    import window_manager
    spoken = getattr(window_manager, "SPOKEN_APP", {})
    names = sorted({spoken.get(window_manager._app_label(w).lower(), window_manager._app_label(w)) for w in window_manager.closable_windows()})
    return (f"Yang terbuka: {', '.join(names)}. " if names else "") + everyday.heavy_apps()


# ─────────────────────────── web & media ───────────────────────────

def google_search(query: str, browser: str = "") -> str:
    """Search Google in the browser (browser = 'chrome', 'firefox', 'edge'... or empty for the default)."""
    _last_search.update(query=query, at=time.time())
    _open_url("https://www.google.com/search?q=" + urllib.parse.quote(query), browser)
    return f"Mencari '{query}' di Google{' lewat ' + browser.title() if browser else ''}, {T}."


_last_search = {"query": "", "at": 0.0}
SEARCH_REMEMBERED_SECONDS = 15 * 60


def searched_lately() -> bool:
    return bool(_last_search["query"]) and time.time() - _last_search["at"] < SEARCH_REMEMBERED_SECONDS


def open_first_result() -> str:
    """Open the first result of the Google search just made ("cari LMS kampus" … "buka yang pertama")."""
    if not searched_lately():
        return f"Belum ada pencarian tadi, {T}. Mau cari apa?"
    import site_finder
    url = site_finder.first_result(_last_search["query"])
    if not url:
        return f"Hasil pertamanya tidak bisa saya ambil, {T}. Silakan klik di halaman pencariannya."
    _open_url(url)
    return f"Membuka {site_finder.host_of(url)}, {T}."


def search_youtube(query: str) -> str:
    """Show YouTube search results for a query (does not auto-play)."""
    oscompat.open_url("https://www.youtube.com/results?search_query=" + urllib.parse.quote(query))
    return f"Menampilkan hasil pencarian YouTube untuk {query}, {T}."


SITE_SEARCH_URLS = {
    "tiktok": ("TikTok", "https://www.tiktok.com/search?q={q}"),
    "tokopedia": ("Tokopedia", "https://www.tokopedia.com/search?st=product&q={q}"),
    "shopee": ("Shopee", "https://shopee.co.id/search?keyword={q}"),
    "github": ("GitHub", "https://github.com/search?q={q}"),
    "reddit": ("Reddit", "https://www.reddit.com/search/?q={q}"),
    "wikipedia": ("Wikipedia", "https://id.wikipedia.org/w/index.php?search={q}"),
    "pinterest": ("Pinterest", "https://www.pinterest.com/search/pins/?q={q}"),
}


def search_site(site: str, query: str) -> str:
    """Search directly inside a website ('cari doraemon di tiktok', 'cari headset di shopee')."""
    key = re.sub(r"[\s-]+", "", (site or "").lower())
    label, tpl = SITE_SEARCH_URLS.get(
        key,
        (site.title(), "https://www.google.com/search?q=" + urllib.parse.quote(f"site:{site} ") + "{q}"),
    )
    oscompat.open_url(tpl.format(q=urllib.parse.quote(query)))
    return f"Menampilkan hasil pencarian {label} untuk {query}, {T}."


def play_youtube(query: str, mix: bool = False) -> str:
    """Backwards-compatible alias; the real player lives in media.py."""
    import media
    return media.play_youtube(query, mix)


def play_spotify(query: str) -> str:
    """Search a song/artist/playlist in the Spotify desktop app."""
    launch_on_default_desktop("spotify:search:" + urllib.parse.quote(query))
    return f"Mencari {query} di Spotify, {T}."


def media_play_pause() -> str:
    import media
    return media.media_control("toggle")


def media_next() -> str:
    import media
    return media.media_control("next")


def media_prev() -> str:
    import media
    return media.media_control("previous")


# ────────────────────────── volume & display ──────────────────────────

RAISE_SAID_RE = re.compile(r"\b(?:naikkan|naikin|besarkan|besarin|gedein|gedekan|keraskan|kerasin|kencangkan|kencengin|tambah(?:kan)?)\b")


def raised_level(level: int, current: int | None) -> int:
    """"naikkan volume ke 8" with the volume above 8: eighty, its zero not heard. (13 Nov: "naikkan volume ke 8" twice, 8 percent twice; the day
    before "naikkan volume Chrome ke 7", then "ke-70".) Nobody raises a volume to something lower."""
    said = _last_command.get("text", "").lower() if time.time() - _last_command.get("at", 0.0) < 3.0 else ""
    # Only a bare single digit can be a clipped "eighty". An explicit percentage is exact.
    if (1 <= level < 10 and current is not None and current > level and RAISE_SAID_RE.search(said)
            and not re.search(r"%|\bpersen\b|\d[.,]\d", said)):
        return level * 10
    return level


def set_volume(level: int) -> str:
    """Set the master volume to an exact percentage 0-100."""
    level = max(0, min(100, raised_level(int(level), get_volume())))
    if not ld.set_volume(level):
        return f"Gagal mengatur volume (wpctl/pactl tidak merespons), {T}."
    return f"Volume diatur ke {level} persen, {T}."


def get_volume() -> int:
    state = ld.get_volume()
    return state[0] if state else -1


def volume_up(amount: int = 10) -> str:
    """Increase the volume by some percent (default 10)."""
    current = get_volume()
    if current < 0:
        for _ in range(max(1, amount // 2)):
            _press_key(VK_VOLUME_UP)
        return f"Volume dinaikkan, {T}."
    return set_volume(current + amount)


def volume_down(amount: int = 10) -> str:
    """Decrease the volume by some percent (default 10)."""
    current = get_volume()
    if current < 0:
        for _ in range(max(1, amount // 2)):
            _press_key(VK_VOLUME_DOWN)
        return f"Volume diturunkan, {T}."
    return set_volume(current - amount)


def volume_mute() -> str:
    """Toggle mute / unmute of the speakers."""
    state = ld.get_volume()
    if state is None:
        _press_key(VK_VOLUME_MUTE)
        return f"Mute diubah, {T}."
    muted = not state[1]
    ld.set_mute(muted)
    return f"Suara {'dimatikan' if muted else 'dinyalakan kembali'}, {T}."


def set_brightness(level: int) -> str:
    """Set the laptop screen brightness to a percentage 0-100."""
    level = max(0, min(100, int(level)))
    if not ld.set_brightness(level):
        return f"Layar ini tidak mendukung pengaturan kecerahan lewat software (butuh brightnessctl), {T}."
    return f"Kecerahan layar diatur ke {level} persen, {T}."


def _copy_image_to_clipboard(image):
    import io
    buf = io.BytesIO()
    image.save(buf, "PNG")
    if not ld.clipboard_set_image(buf.getvalue()):
        raise OSError("wl-copy gagal")


_last_screenshot_at = 0.0


def screenshot_lately(seconds: float = 120) -> bool:
    return bool(_last_screenshot_at and time.time() - _last_screenshot_at < seconds)


def _screenshots_dir() -> Path:
    return Path(config.SCREENSHOT_DIR) if config.SCREENSHOT_DIR else _known_folder("pictures") / "Screenshots"


def take_screenshot(open_after: bool = False) -> str:
    """Take a screenshot of all monitors, save it to the screenshot folder and copy it to the
    clipboard (ready to paste). open_after=True also opens the image."""
    global _last_screenshot_at
    folder = _screenshots_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"Digidaw_{datetime.datetime.now():%Y-%m-%d_%H-%M-%S}.png"
    image = oscompat.grab_screen()
    image.save(path)
    _last_screenshot_at = time.time()
    copied = ""
    try:
        _copy_image_to_clipboard(image)
        copied = " dan sudah disalin ke clipboard"
    except Exception:
        pass
    if open_after:
        oscompat.open_path(path)
    return f"Screenshot tersimpan di folder {folder.name}{copied}, {T}."


SCREENSHOT_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def _screenshots() -> list[Path]:
    folder = _screenshots_dir()
    return [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in SCREENSHOT_EXTS] if folder.is_dir() else []


def _screenshot_windows(shots: list[Path] | None = None) -> list[dict]:
    """The windows showing a picture from the screenshots folder (an image viewer's title is the file's name)."""
    import window_manager
    names = set()
    for p in _screenshots() if shots is None else shots:
        names.add(p.name)
        if len(p.stem) >= 6:                 # ("a" would be in every title)
            names.add(p.stem)
    if not names:
        return []
    return [w for w in window_manager._windows() if w.get("pid") != os.getpid() and any(n in w["title"] for n in names)]


def open_last_screenshot() -> str:
    """Open the most recent screenshot image in the screenshot viewer ('buka hasil screenshot', 'hasil screenshot', 'lihat screenshot terakhir')."""
    shots = _screenshots()
    if not shots:
        return f"Belum ada screenshot di folder {_screenshots_dir().name}, {T}."
    latest = max(shots, key=lambda p: p.stat().st_mtime)
    shown = _screenshot_windows([latest])
    if shown:                                # already open: that window, not a second one (two of the same picture on 18 Nov)
        import window_manager
        window_manager._force_foreground(shown[0]["hwnd"])
        return f"Ini screenshot terakhirnya, {T}."
    before = _hwnds()
    oscompat.open_path(latest)
    bring_forward(before, os.path.splitext(latest.name)[0])
    return f"Membuka screenshot terakhir, {T}."


IMAGE_VIEWER_CLASSES = (
    "org.gnome.loupe", "loupe", "eog", "imv", "feh", "gwenview", "ristretto",
    "viewnior", "nomacs", "qimgv", "sxiv", "nsxiv", "oculante", "swayimg",
)


def _image_viewer_windows() -> list[dict]:
    """Open dedicated image-viewer windows (e.g. GNOME Loupe showing a generated image or photo)."""
    import window_manager
    out = []
    for w in window_manager._windows():
        if w.get("pid") == os.getpid() or window_manager._is_digidaw(w):
            continue
        ident = f"{w.get('process', '')} {w.get('class', '')}".lower()
        if any(v in ident.split() or ident.endswith(v) or f".{v}" in ident for v in IMAGE_VIEWER_CLASSES):
            out.append(w)
    return out


def close_last_screenshot() -> str:
    """Close the screenshots or image viewer opened to look at a picture ('tutup hasil screenshot', 'tutup gambar', 'tutup foto'):
    every viewer window showing a screenshot or open image, without asking which."""
    import window_manager
    shown = _screenshot_windows()
    if shown:
        for w in shown:
            window_manager.close_window(w)
        return f"{'Screenshotnya' if len(shown) == 1 else f'{len(shown)} jendela screenshot'} sudah ditutup, {T}."
    viewers = _image_viewer_windows()
    if viewers:
        for w in viewers:
            window_manager.close_window(w)
        return f"{'Gambarnya' if len(viewers) == 1 else f'{len(viewers)} jendela gambar'} sudah ditutup, {T}."
    return f"Tidak ada screenshot atau gambar yang sedang terbuka, {T}."


# ───────────────────────── keyboard & clipboard ─────────────────────────

TERMINAL_CLASSES = ("kitty", "alacritty", "foot", "wezterm", "ghostty", "konsole", "gnome-terminal", "xfce4-terminal",
                    "xterm", "terminator", "tilix")


def _paste_keys() -> list[str]:
    """Ctrl+V, or Ctrl+Shift+V when the active window is a terminal."""
    w = ld.active_window()
    terminal = w and any(t in (w["class"] + " " + w["process"]).lower() for t in TERMINAL_CLASSES)
    return ["ctrl", "shift", "v"] if terminal else ["ctrl", "v"]


def _paste_text(text: str, press_enter: bool = False) -> str:
    """Paste exact text into the currently focused window while preserving the user's existing clipboard."""
    text = text.rstrip("\n")
    previous = ld.clipboard_get()
    picture = b"" if previous else ld.clipboard_image()
    ld.clipboard_set(text)
    time.sleep(0.2)
    ld.send_keys(_paste_keys())
    time.sleep(0.3)
    if press_enter:
        ld.send_keys(["enter"])
    if previous:
        ld.clipboard_set(previous)
    elif picture:
        ld.clipboard_set_image(picture)       # the clipboard was only borrowed: a copied picture is still there afterwards
    return f"Teks sudah saya ketik{' dan Enter ditekan' if press_enter else ''}, {T}."


def type_text(text: str, press_enter: bool = False) -> str:
    """Type text in lowercase into the currently focused window (like dictation into any app).
    press_enter=True also presses Enter afterwards ('ketik ls lalu enter')."""
    return _paste_text(text.lower(), press_enter=press_enter)


def press_keys(keys: str, times: int = 1) -> str:
    """Press a keyboard shortcut, keys joined with '+'. Examples: 'ctrl+c', 'alt+tab',
    'win+d' (show desktop), 'ctrl+w' (close tab), 'alt+f4' (close window), 'enter', 'f5'.
    times: how many times to press (1-9)."""
    parts = [k.strip().lower() for k in keys.replace(" ", "").split("+") if k.strip()]
    aliases = {"windows": "win", "control": "ctrl", "return": "enter", "escape": "esc"}
    parts = [aliases.get(k, k) for k in parts]
    # Hyprland owns these shortcuts, so do what they mean instead of sending them to a window
    combo = "+".join(parts)
    if combo == "win+d":
        return show_desktop()
    if combo == "alt+f4":
        import window_manager
        return window_manager.window_action("close")
    if combo in ("alt+tab", "alt+shift+tab"):
        ld.dispatch("cyclenext", *(["prev"] if "shift" in parts else []))
        ld.dispatch("bringactivetotop")
        return f"Pindah jendela, {T}."
    count = max(1, min(9, int(times or 1)))
    for i in range(count):
        if not ld.send_keys(parts):
            return f"Tombol {combo} tidak bisa ditekan, {T}."
        if i + 1 < count:
            time.sleep(0.05)
    return f"Menekan {combo}{f' {count} kali' if count > 1 else ''}, {T}."


def show_desktop() -> str:
    """Minimize all windows and show the desktop."""
    import window_manager
    return window_manager.window_action("minimize_all")


def get_clipboard() -> str:
    """Read the text currently in the clipboard (e.g. to summarize/translate what the user copied)."""
    import pyperclip
    text = pyperclip.paste()
    return f"Isi clipboard: {text[:4000]}" if text else f"Clipboard kosong, {T}."


def set_clipboard(text: str) -> str:
    """Put text into the clipboard so the user can paste it (e.g. a translation or summary)."""
    import pyperclip
    pyperclip.copy(text)
    return f"Sudah saya salin ke clipboard, {T}."


def start_dictation() -> str:
    """Start voice dictation: everything the user says next is typed into the active window
    (Word, WhatsApp, browser...) until they say 'selesai dikte'. Voice mode only."""
    import events
    if not events.state.get("voice_enabled"):
        return f"Mode dikte hanya tersedia di mode suara, {T}."
    events.set_dictation(True)
    return (f"Mode dikte aktif, {T}. Klik dulu tempat mengetik, lalu bicaralah. "
            f"Ucapkan 'selesai dikte' untuk berhenti.")


# ─────────────────────────── notes & files ───────────────────────────

def _notes_dir() -> Path:
    folder = Path(config.NOTES_DIR).expanduser() if config.NOTES_DIR else _known_folder("documents") / "Digidaw Notes"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _project_dir() -> Path | None:
    """The focus project folder from the Control Panel, else the folder Digidaw builds projects in."""
    folder = _focus_project_dir()
    if folder:
        return folder
    builder = Path(config.PROJECTS_ROOT) if config.PROJECTS_ROOT else Path.home() / "Projects"
    return builder if builder.is_dir() else None


def _focus_project_dir() -> Path | None:
    return Path(config.PROJECT_DIR) if config.PROJECT_DIR and os.path.isdir(config.PROJECT_DIR) else None


def _latest_note() -> Path | None:
    notes = sorted(_notes_dir().glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    return notes[0] if notes else None


def _open_note(path: Path):
    before = _hwnds()
    oscompat.open_text_file(path)
    bring_forward(before, os.path.basename(ld.text_editor() or path.name))


def write_note(content: str, title: str = "", show: bool = True) -> str:
    """Write a note: saves the text to a .txt file and opens it in the text editor.
    Use for 'buka notepad dan catat ...', 'tulis catatan ...', 'catat ini ...'. show=False: saved without opening a window."""
    safe_title = re.sub(r'[\\/:*?"<>|]+', "", title).strip()[:60]
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    path = _notes_dir() / f"{safe_title or 'Catatan'}_{stamp}.txt"
    path.write_text(content.strip() + "\n", encoding="utf-8")
    try:
        import events
        events.emit("notes")
    except Exception:
        pass
    if not show:
        return f"Sudah saya catat, {T}."
    _open_note(path)
    return f"Catatan sudah saya tulis dan buka di {oscompat.TEXT_EDITOR_NAME}, {T}."


def append_to_last_note(content: str, show: bool = True) -> str:
    """Add more text to the most recent note and reopen it in Notepad. show=False: without opening a window."""
    note = _latest_note()
    if not note:
        return write_note(content, show=show)
    with open(note, "a", encoding="utf-8") as f:
        f.write(content.strip() + "\n")
    try:
        import events
        events.emit("notes")
    except Exception:
        pass
    if not show:
        return f"Sudah saya tambahkan ke catatan terakhir, {T}."
    _open_note(note)
    return f"Sudah saya tambahkan ke catatan {note.stem}, {T}."


def read_last_note() -> str:
    """Read out the content of the most recent note."""
    note = _latest_note()
    if not note:
        return f"Belum ada catatan, {T}."
    return f"Catatan terakhir ({note.stem}): {note.read_text(encoding='utf-8')[:800]}"


FOLDER_ALIASES = {
    "downloads": "downloads", "download": "downloads", "unduhan": "downloads",
    "documents": "documents", "dokumen": "documents", "desktop": "desktop",
    "pictures": "pictures", "gambar": "pictures", "foto": "pictures",
    "music": "music", "musik": "music", "videos": "videos", "video": "videos",
}


def _resolve_folder(name: str) -> str:
    n = name.lower().strip()
    key = _match_key(n, FOLDER_ALIASES)
    if key:
        return str(_known_folder(FOLDER_ALIASES[key]))
    if n in ("screenshot", "screenshots", "tangkapan layar"):
        return str(Path(config.SCREENSHOT_DIR) if config.SCREENSHOT_DIR else _known_folder("pictures") / "Screenshots")
    if n in ("sc", "skrip", "script", "scrip", "sekrip"):        # (Google hears "skrip" as "SC")
        return str(config.SCRIPTS_DIR.expanduser())
    if n in ("recycle bin", "sampah", "tempat sampah", "trash"):
        return "trash:///"
    if n in ("this pc", "komputer", "my computer", "pc"):
        return "/"
    if n in ("catatan", "notes", "digidaw notes"):
        return str(_notes_dir())
    if n in ("project", "proyek", "project saya", "proyek saya", "folder project", "folder proyek"):
        project = _project_dir()
        return str(project) if project else str(Path.home())
    if n in ("home", "rumah", "folder home", "folder pengguna"):
        return str(Path.home())
    return os.path.expandvars(os.path.expanduser(name))


SPECIAL_FOLDERS = ("trash:",)
FOLDER_SEARCH_SECONDS = 1.5
FOLDER_SEARCH_DEPTH = 4
NOT_SEARCHED = {"node_modules", "__pycache__", "venv", "site-packages", "dist-packages"}


def _find_folder(name: str) -> str | None:
    """A folder by name under the home folder (its links to other drives too), the nearest first: the same name, else one
    that contains it. Gives up after a moment rather than make the user wait."""
    wanted = re.sub(r"[^a-z0-9]", "", name.lower())
    if len(wanted) < 3:
        return None
    started, level, containing = time.time(), [str(Path.home())], None
    for _ in range(FOLDER_SEARCH_DEPTH):
        below = []
        for folder in level:
            try:
                entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
            except OSError:
                continue
            for entry in entries:
                if time.time() - started > FOLDER_SEARCH_SECONDS:
                    return containing
                try:
                    if entry.name.startswith(".") or entry.name in NOT_SEARCHED or not entry.is_dir():
                        continue
                except OSError:
                    continue
                key = re.sub(r"[^a-z0-9]", "", entry.name.lower())
                if key == wanted:
                    return entry.path
                if wanted in key and not containing:
                    containing = entry.path
                below.append(entry.path)
        level = below
    return containing


def open_folder(name: str) -> str:
    """Open a folder in the file manager. Accepts 'downloads', 'documents', 'desktop', 'pictures',
    'music', 'videos', 'trash'/'tempat sampah', 'home', 'catatan', 'project', or a path."""
    target = _resolve_folder(name)
    if not target.startswith(SPECIAL_FOLDERS) and not os.path.isdir(target):
        target = _find_folder(name)      # "folder skripsi": wherever it is under the home folder
        if not target:
            return f"Folder '{name}' tidak ditemukan, {T}."
    before = _hwnds()
    ld.open_in_file_manager(target)
    bring_forward(before, ld.file_manager(), allow_existing=False)
    return f"Membuka folder {name}, {T}."


def create_folder(name: str, location: str = "") -> str:
    """Create a new folder. Default location: the user's focus project folder (or the desktop
    if none is set). location may be 'desktop', 'documents', 'project', a drive or a path."""
    location = location or ("project" if _focus_project_dir() else "desktop")
    path = Path(_resolve_folder(location)) / re.sub(r'[\\/:*?"<>|]+', "", name)
    path.mkdir(parents=True, exist_ok=True)
    return f"Folder {path.name} dibuat di {path.parent}, {T}."


def find_files(name: str, location: str = "") -> str:
    """Search for files/folders whose name contains the given text. Without a location it searches
    the user's focus project folder first, then the whole home folder. location may be 'project',
    'downloads', 'documents', a drive letter, or a path."""
    if not location and _project_dir():
        in_project = find_files(name, str(_project_dir()))
        if in_project.startswith("Ditemukan"):
            return in_project
    root = Path(_resolve_folder(location)) if location else Path.home()
    needle = name.lower()
    found: list[str] = []
    deadline = time.time() + 10
    skip = {"node_modules", ".git", ".venv", "venv", "__pycache__"}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in skip and not d.startswith(".")]
        for f in filenames + dirnames:
            if needle in f.lower():
                found.append(os.path.join(dirpath, f))
        if len(found) >= 8 or time.time() > deadline:
            break
    if not found:
        return f"Tidak ada file bernama '{name}' di {root}, {T}."
    return "Ditemukan: " + "; ".join(found[:8])


def open_project(app: str = "") -> str:
    """Open the user's focus project folder (set in the Control Panel) in VS Code, file manager
    or a terminal. app: 'vscode', 'explorer', 'terminal' or empty for the user's preferred app."""
    project = _project_dir()
    if not project:
        return f"Belum ada folder project, {T}. Pilih di Control Panel, bagian Folder & Project, atau buat project dulu."
    app = (app or config.PROJECT_EDITOR).lower()
    if "code" in app and not shutil.which("code"):
        app = "explorer"
    before = _hwnds()
    if "code" in app:
        ld.spawn(["code", str(project)])
    elif "terminal" in app or app in ("cmd", "powershell"):
        ld.open_terminal(str(project))
    else:
        ld.open_in_file_manager(str(project))
    bring_forward(before, "code" if "code" in app else
                  (os.path.basename(ld.terminal() or "") if "terminal" in app else ld.file_manager()))
    return _project_opened(project, app)


def _project_opened(project: Path, app: str) -> str:
    # (not "Membuka project Project": the general "Membuka X" wording took "project Project" for an app's name, "Project Projects." on 18 Nov)
    where = "VS Code" if "code" in app else "terminal" if ("terminal" in app or app in ("cmd", "powershell")) else "pengelola file"
    return f"Folder {project.name} saya buka di {where}, {T}."


def project_location() -> str:
    """Where the user's projects are ('di mana lokasi project saya', 'project saya disimpan di mana')."""
    import project_builder
    focus = _focus_project_dir()
    root = project_builder._projects_root()
    built = project_builder.all_projects()
    text = f"Project yang saya buat disimpan di {root}"
    if built:
        text += f" ({len(built)} project, terbaru {built[0].get('name', Path(built[0]['folder']).name)})"
    text += "."
    if focus and focus != root:
        text += f" Folder project fokus Anda: {focus}."
    return text + f" Ucapkan 'buka folder project' untuk membukanya, {T}."


def open_file(path: str) -> str:
    """Open a file with its default application (full path, e.g. from find_files)."""
    p = os.path.expandvars(os.path.expanduser(path))
    if not os.path.exists(p):
        return f"File {path} tidak ditemukan, {T}."
    before = _hwnds()
    oscompat.open_path(p)
    bring_forward(before, os.path.splitext(os.path.basename(p))[0])     # window titles show the file name
    return f"Membuka {os.path.basename(p)}, {T}."


LINUX_SYSTEM_DIRS = ("/", "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/opt", "/proc", "/root", "/run",
                     "/sbin", "/srv", "/sys", "/usr", "/var", "/home", "/mnt", "/media")


def _do_delete_file(p: str) -> str:
    ok, error = ld.move_to_trash(p)
    if not ok:
        return f"Gagal memindahkan {os.path.basename(p)} ke Tempat Sampah ({error or 'tidak diketahui'}), {T}."
    return f"{os.path.basename(p)} sudah dipindahkan ke Tempat Sampah, {T}."


def delete_file(path: str) -> str:
    """Move a file or folder to the Trash / Tempat Sampah (recoverable). Needs a path;
    use find_files first if the user only gives a name."""
    p = os.path.abspath(os.path.expandvars(os.path.expanduser(path)))
    if not os.path.isabs(os.path.expanduser(path)):
        import file_tools
        p = str(file_tools._path(path))     # "downloads/x.txt": the user's folders, never where Digidaw happens to run
    if not os.path.exists(p):
        return f"File {path} tidak ditemukan, {T}."
    real = os.path.realpath(p)
    base = os.path.realpath(config.BASE_DIR)
    protected = {os.path.realpath(Path.home()), base, *LINUX_SYSTEM_DIRS}
    if real in protected or p in protected or real.startswith(base + "/") or \
            any(real.startswith(d + "/") for d in LINUX_SYSTEM_DIRS if d not in ("/", "/home", "/mnt", "/media")):
        return f"Demi keamanan, saya tidak akan menghapus {p}, {T}."
    return safety.guard(f"menghapus {os.path.basename(p)} ke {oscompat.TRASH_NAME}", _do_delete_file, p=p)


# ───────────────────────── cleanup & trash ─────────────────────────

BIN = oscompat.TRASH_NAME


def _recycle_bin_info() -> tuple[int, int]:
    return ld.trash_info()


def _do_empty_recycle_bin() -> str:
    items, size = _recycle_bin_info()
    if not ld.empty_trash():
        return f"Sebagian isi {BIN} tidak bisa dihapus, {T}."
    return f"{BIN} sudah dikosongkan. {items} item, {_fmt_size(size)} dibersihkan, {T}."


def empty_recycle_bin() -> str:
    """Permanently empty the Trash / Tempat Sampah (asks the user for confirmation)."""
    items, size = _recycle_bin_info()
    if items == 0:
        return f"Tidak ada yang dihapus: {BIN} memang sudah kosong (0 item), {T}."
    return safety.guard(f"kosongkan {BIN} ({items} item, {_fmt_size(size)})", _do_empty_recycle_bin)


def recycle_bin_status() -> str:
    """Report how many items and how much space is in the Trash / Tempat Sampah."""
    items, size = _recycle_bin_info()
    return f"{BIN} berisi {items} item dengan total {_fmt_size(size)}, {T}."


# Linux /tmp entries that belong to running sessions (sockets, tmux, ssh agents, systemd) are never touched
_KEEP_TEMP = re.compile(r"^(?:\.|tmux-|ssh-|systemd-|pulse-|claude|hypr|xdg-|krb5|dbus-|digidaw)", re.IGNORECASE)

# Strictly allow-listed regenerable subdirectories under ~/.cache (NEVER touches digidaw, huggingface,
# cliphist, hyprland, wasistlos/ktechpit WhatsApp sessions, antigravity, claude, or user logins)
SAFE_CACHE_DIRS = (
    "mozilla", "chromium", "google-chrome", "BraveSoftware", "vivaldi",
    "mesa_shader_cache", "mesa_shader_cache_db", "nvidia", "fontconfig",
    "pip", "uv", "npm", "yarn", "pnpm", "go-build", "typescript", "electron",
    "spotify", "discord", "vesktop", "Code", "JetBrains",
    "gstreamer-1.0", "winetricks", "debuginfod_client", "mpv", "jedi", "matplotlib",
)
AUR_CACHE_DIRS = ("yay", "paru")
_CLEANUP_HOME: Path | None = None              # None -> Path.home() (overridable in tests)
_CLEANUP_TEMP_DIR: Path | None = None          # None -> Path(tempfile.gettempdir()) (overridable in tests)
_CLEANUP_PACMAN_DIR = Path("/var/cache/pacman/pkg")
_CLEANUP_JOURNAL_DIR = Path("/var/log/journal")
_PACMAN_AUTO_MIN_BYTES = 20 * 1024 * 1024      # include pacman cache in 'all' when >= 20 MB
_JOURNAL_AUTO_MIN_BYTES = 120 * 1024 * 1024    # include journal vacuum in 'all' when >= 120 MB
_DIR_NOFOLLOW_FLAGS = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
_storage_sys_lock = threading.Lock()
_storage_sys_running = False


def _cleanup_home() -> Path:
    return _CLEANUP_HOME if _CLEANUP_HOME is not None else Path.home()


def _cleanup_temp_dir() -> Path:
    if _CLEANUP_TEMP_DIR is not None:
        return _CLEANUP_TEMP_DIR
    import tempfile
    return Path(tempfile.gettempdir())


def _dir_size_nofollow(path: str | Path, max_depth: int = 8, *, dir_fd: int | None = None) -> int:
    """Measure directory byte size without following symlinks."""
    if max_depth < 0:
        return 0
    total = 0
    try:
        fd = os.open(str(path), _DIR_NOFOLLOW_FLAGS, dir_fd=dir_fd)
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    try:
                        if entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                        elif entry.is_dir(follow_symlinks=False):
                            total += _dir_size_nofollow(entry.name, max_depth - 1, dir_fd=fd)
                    except OSError:
                        continue
        finally:
            os.close(fd)
    except OSError:
        pass
    return total


def _open_subpath_nofollow(root: Path, parts: tuple[str, ...]) -> int:
    """Open a descendant directory of `root` component-by-component without following symlinks."""
    fd = os.open(str(root), os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts:
            if part in ("", ".", ".."):
                raise ValueError("Lokasi pembersihan tidak valid")
            child = os.open(part, _DIR_NOFOLLOW_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except Exception:
        os.close(fd)
        raise


def _subpath_size_nofollow(root: Path, parts: tuple[str, ...]) -> int:
    try:
        fd = _open_subpath_nofollow(root, parts)
    except OSError:
        return 0
    try:
        return _dir_size_nofollow(".", dir_fd=fd)
    finally:
        os.close(fd)


def _clear_subpath_nofollow(root: Path, parts: tuple[str, ...]) -> tuple[int, int, int]:
    """Safely delete contents inside `root / parts` without following symlinks. Returns (freed_bytes, deleted_count, err_count)."""
    freed = count = errs = 0
    try:
        fd = _open_subpath_nofollow(root, parts)
    except FileNotFoundError:
        return 0, 0, 0
    except OSError:
        return 0, 0, 1
    try:
        with os.scandir(fd) as entries:
            for entry in list(entries):
                try:
                    if entry.is_dir(follow_symlinks=False):
                        size = _dir_size_nofollow(entry.name, dir_fd=fd)
                        shutil.rmtree(entry.name, dir_fd=fd)
                        freed += size
                        count += 1
                    elif entry.is_symlink() or entry.is_file(follow_symlinks=False):
                        size = 0 if entry.is_symlink() else entry.stat(follow_symlinks=False).st_size
                        os.unlink(entry.name, dir_fd=fd)
                        freed += size
                        count += 1
                except OSError:
                    errs += 1
    finally:
        os.close(fd)
    return freed, count, errs


def _newest_mtime(item: Path) -> float:
    newest = item.lstat().st_mtime
    if item.is_dir() and not item.is_symlink():
        for f in item.rglob("*"):
            try:
                newest = max(newest, f.lstat().st_mtime)
            except OSError:
                continue
    return newest


def _scan_old_temp_files() -> tuple[int, int]:
    """Return (item_count, total_bytes) of user-owned old (>24h) deletable entries in temp dir."""
    temp = _cleanup_temp_dir()
    if not temp.is_dir():
        return 0, 0
    cutoff = time.time() - 24 * 3600
    uid = os.getuid()
    count = total = 0
    try:
        entries = list(temp.iterdir())
    except OSError:
        return 0, 0
    for item in entries:
        try:
            st = item.lstat()
            if st.st_uid != uid or _KEEP_TEMP.match(item.name) or \
                    not (item.is_file() or item.is_dir()) or item.is_symlink() or _newest_mtime(item) > cutoff:
                continue
            if st.st_mtime > cutoff:
                continue
            size = _dir_size_nofollow(item) if item.is_dir() else st.st_size
            total += size
            count += 1
        except OSError:
            continue
    return count, total


def _clean_temp_raw() -> tuple[int, int]:
    """Delete user-owned old (>24h) temp entries. Returns (deleted_count, freed_bytes)."""
    temp = _cleanup_temp_dir()
    if not temp.is_dir():
        return 0, 0
    cutoff = time.time() - 24 * 3600  # keep anything touched in the last day
    freed, count = 0, 0
    uid = os.getuid()
    for item in temp.iterdir():
        try:
            st = item.lstat()
            if st.st_uid != uid or _KEEP_TEMP.match(item.name) or \
                    not (item.is_file() or item.is_dir()) or item.is_symlink() or _newest_mtime(item) > cutoff:
                continue
            if item.stat().st_mtime > cutoff:
                continue
            if item.is_dir():
                size = _dir_size_nofollow(item)
                shutil.rmtree(item)
            else:
                size = item.stat().st_size
                item.unlink()
            freed += size
            count += 1
        except Exception:
            continue  # file in use or access denied
    return count, freed


def _do_clean_temp_files() -> str:
    count, freed = _clean_temp_raw()
    return f"Pembersihan selesai: {count} item sementara dihapus, {_fmt_size(freed)} ruang dibebaskan, {T}."


def clean_temp_files() -> str:
    """Delete your own old temporary files in /tmp to free disk space (asks for confirmation)."""
    return safety.guard("hapus file sementara (temp) yang berumur lebih dari 1 hari", _do_clean_temp_files)


_PACCACHE_SAVED_RE = re.compile(
    r"finished:\s*(\d+)\s+packages?\s+removed\s*\(disk space saved:\s*([\d.]+)\s*([KMG]?i?B)\)",
    re.IGNORECASE,
)


def _parse_size_to_bytes(val: float, unit: str) -> int:
    mul = {
        "b": 1, "kb": 1000, "kib": 1024, "mb": 1000 ** 2, "mib": 1024 ** 2,
        "gb": 1000 ** 3, "gib": 1024 ** 3,
    }.get((unit or "b").lower(), 1)
    return int(round(val * mul))


def _pacman_prunable_bytes() -> tuple[int, int]:
    """Return `(prunable_bytes, candidate_packages)` using non-root `paccache -dk2` + `paccache -duk0` dry-run
    so Digidaw never prompts for a root password when Pacman cache only holds the 2 kept rollback versions."""
    if not _CLEANUP_PACMAN_DIR.is_dir():
        return 0, 0
    # In isolated temp-dir unit tests (non-default path), measure the fake directory directly
    if _CLEANUP_PACMAN_DIR != Path("/var/cache/pacman/pkg"):
        sz = _dir_size_nofollow(_CLEANUP_PACMAN_DIR, max_depth=2)
        return sz, (1 if sz > 0 else 0)
    if shutil.which("paccache"):
        total_b = total_n = 0
        ok_any = False
        for flag in ("-dk2", "-duk0"):
            try:
                r = subprocess.run(
                    ["paccache", flag], capture_output=True, text=True, timeout=4.0, stdin=subprocess.DEVNULL
                )
            except (OSError, subprocess.SubprocessError):
                continue
            out = (r.stdout or "") + "\n" + (r.stderr or "")
            if r.returncode == 0 or "no candidate packages" in out.lower():
                ok_any = True
                m = _PACCACHE_SAVED_RE.search(out)
                if m:
                    total_n += int(m.group(1))
                    total_b += _parse_size_to_bytes(float(m.group(2)), m.group(3))
        if ok_any:
            return total_b, total_n
    sz = _dir_size_nofollow(_CLEANUP_PACMAN_DIR, max_depth=2)
    return sz, (1 if sz > 0 else 0)


def _scan_storage_targets() -> dict[str, dict]:
    """Read-only size scan across all safe user-space and Arch Linux system cleanup categories."""
    home = _cleanup_home()
    temp_count, temp_bytes = _scan_old_temp_files()
    trash_items, trash_bytes = _recycle_bin_info()
    thumb_bytes = _subpath_size_nofollow(home, (".cache", "thumbnails"))
    aur_bytes = sum(_subpath_size_nofollow(home, (".cache", d)) for d in AUR_CACHE_DIRS)
    app_cache_bytes = sum(_subpath_size_nofollow(home, (".cache", d)) for d in SAFE_CACHE_DIRS)
    pacman_bytes, pacman_candidates = _pacman_prunable_bytes()
    journal_bytes = _dir_size_nofollow(_CLEANUP_JOURNAL_DIR, max_depth=3) if _CLEANUP_JOURNAL_DIR.is_dir() else 0
    return {
        "temp": {"label": "file temp", "bytes": temp_bytes, "items": temp_count, "root": False},
        "trash": {"label": BIN, "bytes": trash_bytes, "items": trash_items, "root": False},
        "thumbnails": {"label": "cache thumbnail", "bytes": thumb_bytes, "root": False},
        "aur": {"label": "bekas update AUR", "bytes": aur_bytes, "root": False},
        "app_cache": {"label": "cache aplikasi & browser", "bytes": app_cache_bytes, "root": False},
        "pacman": {"label": "cache paket Pacman", "bytes": pacman_bytes, "items": pacman_candidates, "root": True},
        "journal": {"label": "log sistem journal", "bytes": journal_bytes, "root": True},
    }


def _normalize_cleanup_scope(scope: str) -> str:
    low = (scope or "all").strip().lower()
    if low in ("aur", "yay", "paru", "bekas aur", "cache aur"):
        return "aur"
    if low in ("cache", "caches", "browser", "aplikasi", "thumbnail"):
        return "cache"
    if low in ("pacman", "pkg", "paket"):
        return "pacman"
    if low in ("journal", "log", "logs", "systemd"):
        return "journal"
    if low in ("system", "sistem", "root"):
        return "system"
    if low in ("user", "pengguna", "cepat", "tanpa password", "no_root"):
        return "user"
    return "all"


def _selected_cleanup_keys(scope: str, scan: dict[str, dict]) -> tuple[list[str], list[str]]:
    """Return `(user_keys, system_keys)` to clean for `scope`."""
    sc_norm = _normalize_cleanup_scope(scope)
    if sc_norm == "aur":
        return ["aur"], []
    if sc_norm == "cache":
        return ["app_cache", "thumbnails", "aur"], []
    if sc_norm == "user":
        return ["temp", "trash", "thumbnails", "aur", "app_cache"], []
    if sc_norm == "pacman":
        return [], ["pacman"]
    if sc_norm == "journal":
        return [], ["journal"]
    if sc_norm == "system":
        return [], ["pacman", "journal"]
    # scope == "all": all user targets + system targets when pkexec exists & size is meaningful
    user_keys = ["temp", "trash", "thumbnails", "aur", "app_cache"]
    sys_keys: list[str] = []
    if shutil.which("pkexec"):
        if (shutil.which("paccache") or shutil.which("pacman")) and scan["pacman"]["bytes"] >= _PACMAN_AUTO_MIN_BYTES:
            sys_keys.append("pacman")
        if shutil.which("journalctl") and scan["journal"]["bytes"] >= _JOURNAL_AUTO_MIN_BYTES:
            sys_keys.append("journal")
    return user_keys, sys_keys


def _cleanup_details_text(scan: dict[str, dict], keys: list[str]) -> str:
    ranked = sorted(keys, key=lambda k: scan[k]["bytes"], reverse=True)
    parts = [f"{scan[k]['label']} {_fmt_size(scan[k]['bytes'])}" for k in ranked if scan[k]["bytes"] > 0]
    if not parts:
        return "Semua kategori saat ini sudah hampir kosong."
    return "Rinciannya: " + ", ".join(parts) + "."


def _announce_storage(text: str, level: str = "info"):
    print(f"[penyimpanan] {text}")
    try:
        import core
        active = core.get_active()
        if active is not None:
            active.announce(text, level, wait=35)
    except Exception:
        pass


def _free_disk_text() -> str:
    try:
        free_gb = psutil.disk_usage("/").free / (1024 ** 3)
        return f"Sisa penyimpanan sekarang {_gb(free_gb)} GB"
    except OSError:
        return ""


def _run_system_storage_cleanup_job(sys_keys: list[str]):
    """Run root Arch cleanup (paccache -rk2 / -ruk0 and/or journalctl vacuum) in a single pkexec prompt."""
    global _storage_sys_running
    cmds: list[str] = []
    labels: list[str] = []
    before_pac = _dir_size_nofollow(_CLEANUP_PACMAN_DIR, max_depth=2) if "pacman" in sys_keys else 0
    before_jrn = _dir_size_nofollow(_CLEANUP_JOURNAL_DIR, max_depth=3) if "journal" in sys_keys else 0
    if "pacman" in sys_keys:
        if shutil.which("paccache"):
            cmds.append("paccache -rk2 >/dev/null 2>&1; paccache -ruk0 >/dev/null 2>&1 || true")
        elif shutil.which("pacman"):
            cmds.append("pacman -Sc --noconfirm >/dev/null 2>&1")
        labels.append("cache Pacman")
    if "journal" in sys_keys and shutil.which("journalctl"):
        cmds.append("journalctl --vacuum-size=100M --vacuum-time=7d >/dev/null 2>&1")
        labels.append("log sistem")
    if not cmds:
        with _storage_sys_lock:
            _storage_sys_running = False
        return
    try:
        ok, out = run_elevated(" && ".join(cmds), timeout=120)
        if not ok:
            if "tidak diberikan" in (out or "").lower():
                _announce_storage(f"Pembersihan {' dan '.join(labels)} dilewati karena kata sandi tidak diisi, {T}.", "info")
            else:
                _announce_storage(f"Pembersihan {' dan '.join(labels)} belum berhasil ({out}), {T}.", "warning")
            return
        after_pac = _dir_size_nofollow(_CLEANUP_PACMAN_DIR, max_depth=2) if "pacman" in sys_keys else 0
        after_jrn = _dir_size_nofollow(_CLEANUP_JOURNAL_DIR, max_depth=3) if "journal" in sys_keys else 0
        freed_sys = max(0, before_pac - after_pac) + max(0, before_jrn - after_jrn)
        free_note = _free_disk_text()
        tail = f" {free_note}." if free_note else ""
        if freed_sys > 0:
            _announce_storage(
                f"Pembersihan sistem selesai, {T}: {_fmt_size(freed_sys)} tambahan dibebaskan ({' dan '.join(labels)}).{tail}",
                "info",
            )
        else:
            _announce_storage(
                f"Pembersihan {' dan '.join(labels)} selesai, {T}. Versi cadangan aman tetap dipertahankan.{tail}",
                "info",
            )
    finally:
        with _storage_sys_lock:
            _storage_sys_running = False


def _do_system_cleanup(scope: str = "all") -> str:
    global _storage_sys_running
    home = _cleanup_home()
    scan = _scan_storage_targets()
    user_keys, sys_keys = _selected_cleanup_keys(scope, scan)
    freed_total = 0
    cleaned_labels: list[str] = []

    if "temp" in user_keys:
        cnt, freed = _clean_temp_raw()
        if cnt or freed:
            freed_total += freed
            cleaned_labels.append("file temp")
    if "trash" in user_keys:
        items, size = _recycle_bin_info()
        if items > 0 and ld.empty_trash():
            freed_total += size
            cleaned_labels.append(BIN)
    if "thumbnails" in user_keys:
        freed, cnt, _ = _clear_subpath_nofollow(home, (".cache", "thumbnails"))
        if cnt or freed:
            freed_total += freed
            cleaned_labels.append("thumbnail")
    if "aur" in user_keys:
        aur_freed = aur_cnt = 0
        for helper in AUR_CACHE_DIRS:
            f_b, c_n, _ = _clear_subpath_nofollow(home, (".cache", helper))
            aur_freed += f_b
            aur_cnt += c_n
        if aur_cnt or aur_freed:
            freed_total += aur_freed
            cleaned_labels.append("bekas update AUR")
    if "app_cache" in user_keys:
        app_freed = app_cnt = 0
        for sub in SAFE_CACHE_DIRS:
            f_b, c_n, _ = _clear_subpath_nofollow(home, (".cache", sub))
            app_freed += f_b
            app_cnt += c_n
        if app_cnt or app_freed:
            freed_total += app_freed
            cleaned_labels.append("cache aplikasi & browser")
    # Also prune unused Flatpak runtimes silently in user-space when cleaning "all" or "user"
    if _normalize_cleanup_scope(scope) in ("all", "user") and shutil.which("flatpak") and _CLEANUP_HOME is None:
        try:
            fp = subprocess.run(["flatpak", "uninstall", "--unused", "-y"], capture_output=True, text=True,
                                timeout=25, stdin=subprocess.DEVNULL)
            if fp.returncode == 0 and fp.stdout and "nothing unused" not in fp.stdout.lower():
                cleaned_labels.append("runtime Flatpak tak terpakai")
        except (OSError, subprocess.SubprocessError):
            pass

    # System-level cleanup (Pacman cache & Systemd journal) runs asynchronously via one pkexec prompt
    sys_started = False
    if sys_keys and shutil.which("pkexec"):
        with _storage_sys_lock:
            if not _storage_sys_running:
                _storage_sys_running = True
                sys_started = True
        if sys_started:
            threading.Thread(
                target=_run_system_storage_cleanup_job,
                args=(list(sys_keys),),
                daemon=True,
                name="storage-system-cleanup",
            ).start()
    elif sys_keys and not user_keys:
        return f"pkexec tidak tersedia untuk membersihkan cache sistem, {T}."

    if sys_started:
        sys_names = " dan ".join(scan[k]["label"] for k in sys_keys)
        if user_keys:
            user_part = (
                f"Ruang pengguna sudah dibersihkan ({_fmt_size(freed_total)} dibebaskan: {', '.join(cleaned_labels)}). "
                if cleaned_labels
                else "Ruang pengguna sudah bersih. "
            )
            return (f"{user_part}Silakan isi kata sandi di jendela laptop untuk membersihkan {sys_names}, "
                    f"hasilnya saya kabari, {T}.")
        return f"Silakan isi kata sandi di jendela laptop untuk membersihkan {sys_names}, hasilnya saya kabari, {T}."

    free_note = _free_disk_text()
    tail = f" {free_note}," if free_note else ""
    if cleaned_labels:
        return (f"Pembersihan penyimpanan selesai: {_fmt_size(freed_total)} dibebaskan "
                f"({', '.join(cleaned_labels)}).{tail} {T}.").replace(", .", ".")
    return f"Penyimpanan sudah bersih, tidak ada file sampah baru yang terhapus.{tail} {T}."


def storage_cleanup_status() -> str:
    """Read-only scan of cleanable disk space (temp files, Trash, thumbnails, app/browser/dev caches, AUR build leftovers, Pacman cache, and systemd journal logs)."""
    scan = _scan_storage_targets()
    user_keys = ["app_cache", "aur", "thumbnails", "trash", "temp"]
    sys_keys = ["pacman", "journal"]
    user_total = sum(scan[k]["bytes"] for k in user_keys)
    sys_total = sum(scan[k]["bytes"] for k in sys_keys)
    grand = user_total + sys_total
    if grand < 1024 * 1024:
        return f"Penyimpanan masih sangat bersih, total cache dan sampah di bawah 1 MB, {T}."
    details = _cleanup_details_text(scan, user_keys + sys_keys)
    return (f"Total sekitar {_fmt_size(grand)} bisa dibersihkan ({_fmt_size(user_total)} ruang pengguna, "
            f"{_fmt_size(sys_total)} cache & log sistem). {details} "
            f"Bilang 'bersihkan penyimpanan' kalau mau saya bersihkan sekarang, {T}.")


def system_cleanup(scope: str = "all") -> str:
    """Clean storage safely: old /tmp files, Trash, thumbnails, safe app/browser/dev caches, AUR build leftovers (yay/paru),
    and optionally Arch Pacman cache (paccache -rk2) + systemd journal logs (asks for confirmation first).
    scope: 'all' (default), 'user' (no root), 'aur', 'cache', 'pacman', 'journal', or 'system'."""
    sc_norm = _normalize_cleanup_scope(scope)
    scan = _scan_storage_targets()
    user_keys, sys_keys = _selected_cleanup_keys(sc_norm, scan)
    all_keys = user_keys + sys_keys
    total_bytes = sum(scan[k]["bytes"] for k in all_keys)
    if sc_norm in ("aur", "cache", "user") and total_bytes == 0:
        what = {"aur": "bekas update AUR", "cache": "cache aplikasi dan AUR", "user": "file temp dan cache pengguna"}[sc_norm]
        return f"Tidak ada yang perlu dibersihkan: {what} sudah kosong, {T}."
    if sc_norm == "all" and total_bytes == 0 and not sys_keys:
        return f"Penyimpanan sudah bersih, tidak ada file temp, cache, atau bekas update AUR yang perlu dihapus, {T}."

    non_empty = [scan[k]["label"] for k in all_keys if scan[k]["bytes"] > 0]
    scope_desc = ", ".join(non_empty[:5]) if non_empty else ", ".join(scan[k]["label"] for k in all_keys)
    size_part = f" sekitar {_fmt_size(total_bytes)}" if total_bytes > 0 else ""
    pwd_note = "; butuh kata sandi admin" if sys_keys else ""
    asking = f"Siap membersihkan{size_part} ({scope_desc}{pwd_note}). Lanjut sekarang, {T}?"
    return safety.guard(
        f"bersihkan penyimpanan ({scope_desc})",
        _do_system_cleanup,
        asking=asking,
        details=_cleanup_details_text(scan, all_keys),
        on_cancel=lambda: f"Baik, pembersihan penyimpanan dibatalkan, {T}.",
        scope=sc_norm,
    )


# ─────────────────────────── system & power ───────────────────────────

def _gb(value: float) -> str:
    """6.2 -> "6,2", 16.0 -> "16": how a number is said."""
    return f"{value:.1f}".removesuffix(".0").replace(".", ",")


def get_ram() -> str:
    """How much RAM is in use right now, and nothing else ('berapa penggunaan ram', 'ram berapa', 'sisa ram', 'ram terpakai berapa')."""
    mem = psutil.virtual_memory()
    return f"RAM terpakai {_gb((mem.total - mem.available) / 1024 ** 3)} dari {_gb(mem.total / 1024 ** 3)} GB, {mem.percent:.0f} persen, {T}."


def _steady_cpu_heat(heat: float | None) -> float | None:
    """One reading catches a second of boost (92 degrees at 5 percent CPU, 44 a second later, 20 Nov: "panas sekali; pastikan lubang
    ventilasinya tidak tertutup"): a hot one is read twice more, and the lowest is the CPU's level (monitor.steady_cpu_temperature)."""
    if heat and heat >= STEADY_CHECK_FROM:
        for _ in range(2):
            time.sleep(0.4)
            again = temperatures(gpu=False).get("cpu")
            if again:
                heat = min(heat, again)
            if heat < STEADY_CHECK_FROM:
                break
    return heat


STEADY_CHECK_FROM = 75


def get_cpu() -> str:
    """How busy the processor is right now, and nothing else ('berapa penggunaan cpu', 'cpu berapa persen')."""
    busy = psutil.cpu_percent(interval=0.5)
    heat = _steady_cpu_heat(temperatures(gpu=False).get("cpu"))
    return f"CPU {busy:.0f} persen{f', {heat:.0f} derajat' if heat else ''}, {T}."


def _nvidia_asleep() -> bool:
    """The NVIDIA card is switched off to save power: asking it anything would wake it up."""
    for dev in Path("/sys/bus/pci/devices").glob("*"):
        try:
            if (dev / "vendor").read_text().strip() == "0x10de" and (dev / "class").read_text().startswith("0x03") \
                    and (dev / "power" / "runtime_status").read_text().strip() == "suspended":
                return True
        except OSError:
            continue
    return False


def gpu_info() -> dict:
    """The NVIDIA card right now: {'name': 'RTX 3050', 'load': 12, 'vram_used': 3.3, 'vram_total': 4.0, 'temp': 44}; {'asleep': True} while it is off, {} without one."""
    if not shutil.which("nvidia-smi"):
        return {}
    if _nvidia_asleep():
        return {"asleep": True}
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=2).stdout
        name, load, used, total, temp = [part.strip() for part in out.splitlines()[0].split(",")]
        name = re.sub(r"\s+(?:Laptop|Max-Q|Mobile)\b.*$|\s+GPU$", "", re.sub(r"^(?:NVIDIA\s+)?(?:GeForce\s+)?", "", name))
        return {"name": name, "load": int(float(load)), "vram_used": round(float(used) / 1024, 1), "vram_total": round(float(total) / 1024, 1), "temp": int(float(temp))}
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return {}


def get_gpu() -> str:
    """The graphics card (RTX) right now: how busy, its memory (VRAM) and temperature ('berapa penggunaan gpu', 'gpu berapa', 'vram berapa', 'cek rtx')."""
    gpu = gpu_info()
    if not gpu:
        return f"GPU NVIDIA tidak terbaca di komputer ini, {T}."
    if gpu.get("asleep"):
        return f"GPU sedang tidur, jadi tidak dipakai apa-apa, {T}."
    return f"GPU {gpu['name']} dipakai {gpu['load']} persen, VRAM {_gb(gpu['vram_used'])} dari {_gb(gpu['vram_total'])} GB, {gpu['temp']} derajat, {T}."


def _ac_plugged(battery=None) -> bool | None:
    """Accurately check whether AC charger/mains is plugged in via Linux sysfs (/sys/class/power_supply) or psutil."""
    if battery is not None and getattr(battery, "power_plugged", None) is not None:
        return battery.power_plugged
    try:
        from pathlib import Path
        found_any = False
        for p in Path("/sys/class/power_supply").glob("*"):
            tf, of = p / "type", p / "online"
            if tf.exists() and of.exists():
                t = tf.read_text().strip().lower()
                if t in ("mains", "ac", "usb"):
                    found_any = True
                    if of.read_text().strip() == "1":
                        return True
        if found_any:
            return False
    except Exception:
        pass
    batt = battery if battery is not None else psutil.sensors_battery()
    return getattr(batt, "power_plugged", None) if batt is not None else None


STATUS_WORRIES = {"cpu": 90, "heat": 85, "ram": 90, "disk_gb": 10, "battery": 20}


def get_system_status(detail: bool = False) -> str:
    """The whole picture at once: CPU, RAM, disk and battery. Only when the user asks for all of it ('status sistem', 'diagnostik'); for one thing use get_ram, get_cpu, get_gpu, get_battery or get_temperature. Says what matters first: everything normal, or what isn't. detail=True: every number ('status lengkap', 'diagnostik lengkap', 'detail sistem')."""
    cpu = psutil.cpu_percent(interval=0.5)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(oscompat.system_disk())
    battery = psutil.sensors_battery()
    ac = _ac_plugged(battery)
    heat = _steady_cpu_heat(temperatures(gpu=False).get("cpu"))      # (one reading catches a second of boost: 90 degrees, 52 the next second, 16 Nov)
    if not detail:
        # What matters first, and nothing more: ten of 23 times the full list ("Diagnostik sistem: CPU 11 persen (54 derajat), RAM
        # terpakai 72 persen dengan 4.3 GB tersedia, disk sistem tersisa ...") was cut off with "cukup" (log of 5-16 Nov).
        plugged = (ac if ac is not None else (battery.power_plugged if battery else False)) if (battery or ac is not None) else None
        pct = (round(battery.percent) if battery else 100) if plugged is not None else None
        free = disk.free / 1024 ** 3
        worries = []
        if heat and heat >= STATUS_WORRIES["heat"]:
            worries.append(f"CPU panas, {heat:.0f} derajat")
        elif cpu >= STATUS_WORRIES["cpu"]:
            worries.append(f"CPU sibuk, {cpu:.0f} persen")
        if mem.percent >= STATUS_WORRIES["ram"]:
            worries.append(f"RAM hampir penuh, {mem.percent:.0f} persen")
        if free < STATUS_WORRIES["disk_gb"]:
            worries.append(f"{oscompat.SYSTEM_DISK_NAME} tinggal {free:.0f} GB")
        if pct is not None and not plugged and pct <= STATUS_WORRIES["battery"]:
            worries.append(f"baterai tinggal {pct} persen")
        if worries:
            return f"Ada yang perlu diperhatikan, {T}: {'; '.join(worries)}. Lainnya normal."
        facts = [f"CPU {cpu:.0f} persen" + (f", {heat:.0f} derajat" if heat else ""), f"RAM {mem.percent:.0f} persen"]
        if pct is not None:
            facts.append(f"baterai {pct} persen" + (", sedang dicas" if plugged else ""))
        return f"Semua normal, {T}. {'; '.join(facts)}."
    status = (f"Diagnostik sistem: CPU {cpu:.0f} persen{f' ({heat:.0f} derajat)' if heat else ''}, RAM terpakai "
              f"{mem.percent:.0f} persen dengan {_gb(mem.available / 1024 ** 3)} GB tersedia, {oscompat.SYSTEM_DISK_NAME} "
              f"tersisa {disk.free / 1024**3:.0f} GB.")
    if battery or ac is not None:
        plugged = ac if ac is not None else (battery.power_plugged if battery else False)
        pct = round(battery.percent) if battery else 100
        if plugged:
            plug = "sedang dicas (baterai penuh)" if pct >= 98 else "sedang dicas"
        else:
            plug = "memakai baterai"
        status += f" Baterai {pct:.0f} persen, {plug}."
    return status


def get_battery() -> str:
    """How full the battery is and whether the charger is connected ('berapa baterai', 'cek baterai', 'sisa batre', 'apakah charger terpasang', 'status casan')."""
    battery = psutil.sensors_battery()
    if not battery:
        return f"Laptop ini tidak memberi tahu baterainya, {T}."
    ac = _ac_plugged(battery)
    plugged = ac if ac is not None else battery.power_plugged
    pct = round(battery.percent)
    if plugged is True:
        state = "sedang dicas (baterai penuh)" if pct >= 98 else "sedang dicas"
    elif plugged is False:
        state = "memakai baterai"
    else:
        state = "memakai baterai"
    left = ""
    if not plugged and battery.secsleft and battery.secsleft > 0:
        hours, minutes = battery.secsleft // 3600, battery.secsleft % 3600 // 60
        left_h = f"{hours} jam " if hours else ""
        left = f", cukup sekitar {left_h}{minutes} menit lagi"
    return f"Baterai {pct} persen, {state}{left}, {T}."


CPU_SENSORS = ("coretemp", "k10temp", "zenpower", "cpu_thermal", "acpitz")   # Intel, AMD, AMD, ARM, the board's


def _nvidia_temperature() -> float | None:
    """The NVIDIA card's temperature, unless it is asleep (asking would wake it up and cost battery)."""
    if not shutil.which("nvidia-smi") or _nvidia_asleep():
        return None
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=3).stdout
        return float(out.split()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def temperatures(sensors: dict | None = None, gpu: bool = True) -> dict:
    """{'cpu': 52.0, 'gpu': 47.0, 'ssd': 41.9} in °C, whatever this computer's sensors report."""
    if sensors is None:
        try:
            sensors = psutil.sensors_temperatures()
        except (AttributeError, OSError):
            sensors = {}
    found = {}
    for name in CPU_SENSORS:
        readings = [s for s in sensors.get(name) or [] if s.current]
        if readings:
            package = [s.current for s in readings if s.label.startswith(("Package", "Tctl", "Tdie"))]
            found["cpu"] = package[0] if package else max(s.current for s in readings)
            break
    amd = [s.current for s in sensors.get("amdgpu") or [] if s.current]
    if amd:
        found["gpu"] = max(amd)
    elif gpu:
        nvidia = _nvidia_temperature()
        if nvidia:
            found["gpu"] = nvidia
    disks = [s.current for s in sensors.get("nvme") or [] if s.current and s.label in ("Composite", "")]
    if disks:
        found["ssd"] = max(disks)
    return found


def _heat_verdict(hottest: float) -> str:
    return ("masih sejuk" if hottest < 60 else "normal" if hottest < 80 else
            "cukup panas, wajar saat bekerja berat" if hottest < 90 else
            "panas sekali; pastikan lubang ventilasinya tidak tertutup")


def get_temperature(part: str = "") -> str:
    """How hot the computer is. part: 'cpu', 'gpu' or 'ssd' when the user asks about only that one ("suhu gpu berapa"); empty for all of them and the fan.
    Use for "suhu laptop berapa", "berapa suhu", "laptop panas nggak", "kipasnya kencang kenapa"."""
    part = (part or "").lower().strip()
    names = {"cpu": "CPU", "gpu": "GPU", "ssd": "SSD"}
    if part not in names:
        part = ""
    heat = temperatures(gpu=part in ("", "gpu"))
    if heat.get("cpu"):
        heat["cpu"] = _steady_cpu_heat(heat["cpu"])
    if part:
        if part not in heat:
            asleep = part == "gpu" and _nvidia_asleep()
            return f"GPU sedang tidur, {T}, suhunya tidak saya baca supaya tidak terbangun." if asleep else f"Maaf {T}, suhu {names[part]} tidak bisa dibaca di komputer ini."
        return f"Suhu {names[part]} {heat[part]:.0f} derajat, {_heat_verdict(heat[part])}, {T}."
    if not heat:
        return f"Maaf {T}, sensor suhu tidak bisa dibaca di komputer ini."
    parts = [f"{names[k]} {v:.0f} derajat" for k, v in heat.items()]
    try:
        fans = [f.current for group in (psutil.sensors_fans() or {}).values() for f in group if f.current]
    except (AttributeError, OSError):
        fans = []
    fan = f", kipas {max(fans)} rpm" if fans else ""
    verdict = _heat_verdict(max(heat.get("cpu", 0), heat.get("gpu", 0)))
    return f"Suhu {', '.join(parts)}{fan}. {verdict[0].upper() + verdict[1:]}, {T}."


def get_network_info() -> str:
    """Report WiFi network name, local IP and public IP."""
    parts = []
    try:
        ssid = ld.wifi_name()
        if ssid is not None:
            parts.append(f"terhubung ke WiFi {ssid}" if ssid else "tidak terhubung ke WiFi")
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        parts.append(f"IP lokal {s.getsockname()[0]}")
        s.close()
        parts.append(f"IP publik {requests.get('https://api.ipify.org', timeout=5).text}")
    except Exception:
        parts.append("tidak ada koneksi internet")
    return "Jaringan: " + ", ".join(parts) + "."


def get_time() -> str:
    """Current time."""
    now = datetime.datetime.now()
    return f"Sekarang pukul {now:%H.%M}, {T}."


def get_date(when: str = "") -> str:
    """Current day and date, or the weekday of a specific date ('tanggal 20 hari apa', '25 desember 2026').
    when: 'besok', 'lusa', 'kemarin' for that day; 'bulan' or 'tahun' for only that; or a calendar date string."""
    now = datetime.datetime.now()
    when = (when or "").lower().strip()
    if when == "bulan":
        return f"Sekarang bulan {BULAN[now.month - 1]} {now.year}, {T}."
    if when == "tahun":
        return f"Sekarang tahun {now.year}, {T}."
    import agenda
    if when and when not in ("hari ini", "sekarang", "besok", "lusa", "kemarin"):
        probe = f"tanggal {when}" if re.fullmatch(r"\d{1,2}", when) else when
        target, _ = agenda.parse_date(probe)
        if target is not None:
            today = now.date()
            delta = (target - today).days
            day_name = HARI[target.weekday()]
            date_label = f"{target.day} {BULAN[target.month - 1]} {target.year}"
            if delta == 0:
                return f"Tanggal {date_label} itu hari ini, {day_name}, {T}."
            if delta == 1:
                return f"Tanggal {date_label} jatuh pada hari {day_name}, besok, {T}."
            if delta == 2:
                return f"Tanggal {date_label} jatuh pada hari {day_name}, lusa, {T}."
            if delta == -1:
                return f"Tanggal {date_label} kemarin, hari {day_name}, {T}."
            if 2 < delta <= 365:
                return f"Tanggal {date_label} jatuh pada hari {day_name}, {delta} hari lagi, {T}."
            return f"Tanggal {date_label} jatuh pada hari {day_name}, {T}."
    tomorrow = agenda.tomorrow_offset()              # (after midnight "besok" is the day that has just begun)
    offset = {"besok": tomorrow, "lusa": tomorrow + 1, "kemarin": -1}.get(when, 0)
    day = now + datetime.timedelta(days=offset)
    verb = {"kemarin": "adalah"}.get(when, "")
    return f"{when.capitalize() or 'Hari ini'} {verb + ' ' if verb else ''}{HARI[day.weekday()]}, {day.day} {BULAN[day.month - 1]} {day.year}, {T}."


def lock_workstation() -> str:
    """Lock the PC (Hyprland lock screen)."""
    if not ld.lock_screen():
        return f"Layar tidak bisa dikunci (hyprlock / loginctl tidak merespons), {T}."
    return f"Mengunci komputer sekarang, {T}."


def unlock_screen() -> str:
    """Asked to UNLOCK the screen ("buka kunci layar"): Digidaw can't, and never locks it instead."""
    return f"Kunci layar hanya bisa dibuka dengan kata sandi {T}, dan saya sengaja tidak memegangnya."


def calculate(sum_said: str) -> str:
    """A sum: "20 * 30", "15 ditambah 8", "25 persen dari 80", "akar 144", "2 pangkat 10"."""
    import calculator
    result = calculator.solve(sum_said)
    return f"Hasilnya {result}, {T}." if result else f"Hitungan itu tidak bisa saya selesaikan, {T}."


POWER_UNIT = "digidaw-power"      # delayed shutdown/restart is a cancellable systemd user timer


def _do_power(action: str) -> str:
    import sysadmin
    if sysadmin.updating():                # pacman cut off halfway can leave the system unable to boot
        return f"Update sistem masih berjalan, {T}. Tunggu sampai selesai dulu."
    if action in ("shutdown", "restart"):
        ld.run(["systemctl", "--user", "stop", f"{POWER_UNIT}.timer"])
        ld.run(["systemctl", "--user", "reset-failed", f"{POWER_UNIT}.timer", f"{POWER_UNIT}.service"])
        r = ld.run(["systemd-run", "--user", f"--unit={POWER_UNIT}", "--on-active=15", "--timer-property=AccuracySec=1s",
                    "systemctl", "poweroff" if action == "shutdown" else "reboot"])
        if not r or r.returncode != 0:
            return f"Gagal menjadwalkan {action}: {(r.stderr if r else '').strip()[:120]}, {T}."
        what = "dimatikan" if action == "shutdown" else "restart"
        return f"Komputer akan {what} dalam 15 detik. Katakan 'batalkan shutdown' untuk membatalkan, {T}."
    if action == "logoff":
        threading.Timer(2, ld.log_out).start()
        return f"Sign out sekarang, {T}."
    if action == "sleep":
        import alarms
        upcoming = alarms.next_ring(config.ALARM_KEEP_AWAKE_HOURS)
        if upcoming:                     # asleep, the laptop couldn't ring it: only the screen goes off
            when = datetime.datetime.fromtimestamp(upcoming["due"]).strftime("%H.%M")
            what = {"alarm": "alarm", "reminder": "pengingat", "timer": "timer"}.get(upcoming["kind"], "alarm")
            threading.Timer(4, lambda: ld.dispatch("dpms", "off") if shutil.which("hyprctl")
                            else ld.run(["xset", "dpms", "force", "off"])).start()
            return (f"Ada {what} pukul {when}, {T}, jadi laptop tidak saya tidurkan: layarnya saja saya matikan supaya "
                    f"{what} tetap berbunyi. Selamat tidur.")
        threading.Timer(2, lambda: ld.run(["systemctl", "suspend"])).start()
        return f"Masuk mode sleep, {T}. Sampai jumpa."
    return "Aksi tidak dikenal."


def shutdown_pc() -> str:
    """Shut down the computer (asks confirmation, 15s delay, can be cancelled)."""
    return safety.guard("matikan komputer", _do_power, action="shutdown")


def restart_pc() -> str:
    """Restart the computer (asks confirmation, 15s delay, can be cancelled)."""
    return safety.guard("restart komputer", _do_power, action="restart")


def sleep_pc() -> str:
    """Put the computer to sleep (asks confirmation)."""
    return safety.guard("sleep komputer", _do_power, action="sleep")


def log_off() -> str:
    """Sign out of the desktop session (asks confirmation)."""
    return safety.guard("keluar (log out) dari sesi desktop", _do_power, action="logoff")


def cancel_shutdown() -> str:
    """Cancel a scheduled shutdown or restart."""
    active = ld.out(["systemctl", "--user", "is-active", f"{POWER_UNIT}.timer"]) == "active"
    ld.run(["systemctl", "--user", "stop", f"{POWER_UNIT}.timer"])
    legacy = ld.run(["shutdown", "-c"])           # a `shutdown +N` scheduled outside Digidaw
    if active or (legacy and legacy.returncode == 0 and not legacy.stderr):
        return f"Shutdown dibatalkan, {T}."
    return f"Tidak ada jadwal shutdown yang aktif, {T}."


def _do_run_command(command: str) -> str:
    try:
        r = _shell(command, timeout=60)
    except subprocess.TimeoutExpired:
        return "Perintah melebihi batas waktu 60 detik."
    out = (r.stdout or "").strip() or (r.stderr or "").strip() or "(tanpa output)"
    if (r.returncode != 0 or r.stderr) and ACCESS_DENIED_RE.search((r.stderr or "") + out):
        return safety.guard(f"menjalankan ulang perintah itu sebagai administrator ({ADMIN_PROMPT})",
                            _run_command_elevated, command=command) + \
            " Catatan untuk asisten: perintahnya ditolak karena butuh hak administrator."
    status = "berhasil" if r.returncode == 0 else f"gagal (kode {r.returncode})"
    return f"Perintah {status}. Output: {out[:1500]}"


def _run_command_elevated(command: str) -> str:
    ok, out = run_elevated(command, timeout=120)
    if not ok:
        return f"Perintah tidak dijalankan karena {out}, {T}."
    if ACCESS_DENIED_RE.search(out):
        return f"Walau sebagai administrator, sistem tetap menolaknya (kemungkinan proses sistem yang dilindungi), {T}."
    return f"Perintah sudah dijalankan sebagai administrator, {T}." + (f" Output: {out[:600]}" if out else "")


def run_command(command: str) -> str:
    """Run a bash shell command on this Arch Linux PC and return its output. A command that only
    looks (df -h, ls, pacman -Qi ...) runs right away; anything else asks confirmation. Use only
    when no other specific tool can do the job. A command that needs sudo: run_as_root."""
    if re.match(r"\s*sudo\s", command):
        import sysadmin
        return sysadmin.run_as_root(command)
    if _read_only_command(command):
        return _do_run_command(command)
    return safety.guard(f"jalankan perintah {SHELL_NAME}: {command}", _do_run_command, command=command)


# commands that only look: no "yakin?" for these. One plain command only: anything that chains, redirects or
# substitutes (; | & > < ` $) asks, and so do files that hold secrets.
READ_ONLY_COMMANDS = {"ls", "df", "du", "free", "uptime", "ps", "ip", "lsblk", "lscpu", "lsusb", "lspci", "whoami", "date",
                      "hostname", "uname", "nvidia-smi", "sensors", "which", "pwd", "wc", "head", "tail", "cat", "stat",
                      "file", "ping", "iwgetid", "pactl", "wpctl", "hyprctl", "ss"}
READ_ONLY_SUBCOMMANDS = {"pacman": r"-Q\w*", "systemctl": r"(?:--user )?(?:status|is-active|is-enabled|list-units)",
                         "journalctl": r"(?:-\S+ ?\S* ?)+", "nmcli": r"(?:-\S+ \S+ )*(?:dev|device|con|connection|radio|general)(?: (?:show|status|wifi))?(?: list)?",
                         "git": r"(?:status|log|diff|branch)", "bluetoothctl": r"(?:devices|show|info)", "pactl": r"(?:list|info|get-)\S*",
                         "wpctl": r"(?:status|get-volume|inspect)", "hyprctl": r"(?:monitors|clients|workspaces|activewindow|version)"}


def _read_only_command(command: str) -> bool:
    if re.search(r"[;|&><`$\n]", command):
        return False
    import shlex
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if not words:
        return False
    tool = words[0]
    args = words[1:]
    rest = " ".join(args)
    if tool in ("cat", "head", "tail", "ls", "stat", "file", "wc"):
        import file_tools
        for tok in args:
            # Check both standalone file tokens and --flag=value paths (e.g. "head -n 20 .env", "cat settings.json")
            candidate = tok.split("=", 1)[1] if tok.startswith("--") and "=" in tok else tok
            if candidate.startswith("-") or not candidate:
                continue
            expanded = Path(os.path.expandvars(os.path.expanduser(candidate)))
            if file_tools.SECRET_RE.search(candidate) or file_tools._secret(expanded):
                return False
            if tool != "ls" and file_tools._refused(expanded):
                return False
            if tool == "ls" and expanded.exists() and file_tools._refused(expanded):
                return False
    if tool == "git":
        if any(a.startswith(("--exec", "--upload-pack", "--ext-diff", "--textconv")) or a == "-c" for a in args):
            return False
    if tool in READ_ONLY_SUBCOMMANDS:
        return bool(re.match(READ_ONLY_SUBCOMMANDS[tool], rest))
    return tool in READ_ONLY_COMMANDS


# ─────────────────────────── info & timers ───────────────────────────

# wttr.in leaves some conditions in English even with lang=id
WEATHER_ID = {"smoky haze": "berkabut asap", "haze": "berkabut", "mist": "berkabut tipis", "fog": "berkabut",
              "patchy rain nearby": "hujan ringan di sekitar", "patchy rain possible": "kemungkinan hujan ringan",
              "light rain": "hujan ringan", "light rain shower": "hujan ringan sesaat", "moderate rain": "hujan sedang",
              "heavy rain": "hujan lebat", "thundery outbreaks possible": "kemungkinan badai petir",
              "thunderstorm": "badai petir", "partly cloudy": "berawan sebagian", "cloudy": "berawan",
              "overcast": "mendung", "sunny": "cerah", "clear": "cerah", "light drizzle": "gerimis"}


def _weather_words(text: str) -> str:
    """'…: Smoky haze, suhu +33°C, …, angin ↙8km/h' -> '…: berkabut asap, suhu 33°C, …, angin 8 km per jam'."""
    m = re.match(r"([^:]+):\s*([^,]+),(.*)", text)
    if m and m[2].strip().lower() in WEATHER_ID:
        text = f"{m[1]}: {WEATHER_ID[m[2].strip().lower()]},{m[3]}"
    text = re.sub(r"[←↑→↓↖↗↘↙]", "", text)
    text = re.sub(r"(\d+)\s*km/h", r"\1 km per jam", text)
    return re.sub(r"\+(\d)", r"\1", text)


def get_weather(city: str = "") -> str:
    """Current weather for a city (empty = current location based on IP)."""
    city = (city or config.DEFAULT_CITY or "").strip()
    try:
        import weather
        now = weather.now_here(city) if city else None
    except Exception:
        now = None
    if now:
        extra = "".join(part for part in (f", kelembapan {now['humidity']}" if now["humidity"] else "",
                                          f", angin {now['wind'].replace('km/j', 'km per jam')}" if now["wind"] else ""))
        return f"Cuaca {now['place']} sekarang {now['condition']}, suhu {now['temp']}{extra}, {T}."
    words = city.split()
    # "Kota Bekasi bantar gebang" isn't known: try "Kota Bekasi bantar", then "Kota Bekasi", ... and
    # finally the location of the internet connection
    attempts = [" ".join(words[:n]) for n in range(len(words), 0, -1)] + [""]
    reached = False
    for place in dict.fromkeys(attempts):
        try:
            url = f"https://wttr.in/{urllib.parse.quote(place)}?format=%l:+%C,+suhu+%t,+kelembapan+%h,+angin+%w&lang=id"
            text = requests.get(url, timeout=8).text.strip()
            reached = True
        except Exception:
            continue
        if text and not re.search(r"unknown location|not found|sorry", text, re.IGNORECASE) and len(text) < 200:
            return f"Cuaca {_weather_words(text)}."
    if reached:
        return f"Maaf {T}, kota '{city}' tidak ditemukan di layanan cuaca."
    return f"Maaf {T}, data cuaca sedang tidak bisa diakses."


ANNOUNCE = None   # set by main: speaks + shows alerts on the HUD (core.announce)


def timers_snapshot() -> list[dict]:
    import alarms
    return alarms.snapshot()


def sleep_timer(minutes: float, target: str = "music") -> str:
    """Do something after a while: target='music' pauses the music ('matikan musik dalam 30 menit',
    'sleep timer 20 menit'), target='laptop' shuts the PC down ('matikan laptop dalam 15 menit',
    asks confirmation)."""
    minutes = max(0.1, float(minutes))
    label = f"{int(minutes)} menit" if minutes >= 1 else f"{int(minutes * 60)} detik"
    if target.lower() in ("laptop", "komputer", "pc", "shutdown", "computer"):
        return safety.guard(f"mematikan komputer dalam {label}", _schedule_shutdown, minutes=minutes, label=label)
    import alarms
    while (earlier := alarms.pending_action(_stop_music_for_sleep)):
        alarms.drop_item(earlier["id"])      # the new one counts: "30 menit lagi" from bed, with the bedtime hour ending sooner, isn't cut short by it
    alarms.schedule_action(minutes * 60, "Sleep timer: musik dihentikan", _stop_music_for_sleep, says_itself=True)
    return f"Musik akan saya hentikan dalam {label}, {T}."


def _stop_music_for_sleep() -> str:
    """The end of "matikan musik N menit lagi". Said to no one asleep or away from the laptop: the music fades out and stops, and that is all
    (19 Nov 01.19 and 13 Nov 02.55: "Waktunya sudah habis, Tuan. Musik aku hentikan dulu." out loud, to someone asleep).
    ("Sleep timer: musik dihentikan. Tidak ada media yang sedang diputar" was said on 6 Nov: it had already ended.)"""
    import media
    import sleep_assistant
    quiet = sleep_assistant.quiet_now()
    said = media.fade_out_and_pause(sleep_assistant.MUSIC_FADE_SECONDS if quiet else 4.0)
    ended_before = "Tidak ada media" in str(said)
    if quiet:
        print(f"[tidur] sleep timer musik selesai tanpa suara: {'musiknya sudah berhenti lebih dulu' if ended_before else 'musik dihentikan pelan-pelan'}")
        return ""
    if ended_before:
        return f"Waktu sleep timer habis, {T}. Musiknya sudah berhenti lebih dulu."
    return f"Musik saya hentikan karena waktunya habis, {T}."


def _schedule_shutdown(minutes: float, label: str) -> str:
    import alarms
    alarms.schedule_action(minutes * 60, "Waktunya mematikan komputer", lambda: _do_power("shutdown"))
    return f"Komputer akan dimatikan dalam {label}, {T}. Ucapkan 'batalkan timer' kalau berubah pikiran."


def set_timer(minutes: float, message: str = "") -> str:
    """Kept for protocols: a countdown timer (see alarms.set_timer)."""
    import alarms
    return alarms.set_timer(minutes, message)


def list_timers() -> str:
    import alarms
    return alarms.list_timers()


# ─────────────────────────── memory skills ───────────────────────────

def remember(fact: str) -> str:
    """Save a fact about the user to long-term memory (e.g. 'nama saya Budi', 'saya suka kopi')."""
    return memory.add(fact)


def forget(keyword: str) -> str:
    """Delete memories containing the keyword ("lupakan kopi")."""
    return memory.remove(keyword)


def forget_latest() -> str:
    """Delete the memory saved last ("lupakan yang tadi")."""
    return memory.forget_latest()


def recall_memories() -> str:
    """Everything Digidaw knows about the user: facts it was told and what it learned from what they do."""
    import habits
    learned = habits.summary()
    return memory.as_text() + ("" if learned.startswith("Saya belum") else " " + learned)


def set_silent_mode(enabled: bool | None = None) -> str:
    """Toggle Mode Tanpa Suara (SILENT_EXECUTION_MODE): Digidaw stays listening and executes commands directly
    without speaking (TTS muted) and without asking 'ya/tidak' confirmation for user commands.
    Pass enabled=None to query current status."""
    cur = bool(getattr(config, "SILENT_EXECUTION_MODE", False))
    if enabled is None:
        if cur:
            return f"Mode tanpa suara sedang aktif, {T}."
        return f"Mode suara sedang aktif, {T}."
    flag = bool(enabled)
    import events
    import settings
    settings.save({"SILENT_EXECUTION_MODE": flag})
    events.emit("settings", changed=["SILENT_EXECUTION_MODE"])
    if os.environ.get("SDL_AUDIODRIVER") != "dummy" and ld.hyprland():
        try:
            msg = ("fontsize:14  Digidaw · Mode Tanpa Suara AKTIF (Eksekusi Langsung)" if flag
                   else "fontsize:14  Digidaw · Mode Suara Aktif")
            color = "rgb(a78bfa)" if flag else "rgb(50ebff)"
            ld.run(["hyprctl", "notify", "-1", "1200", color, msg])
        except Exception:
            pass
    if flag:
        return f"Mode tanpa suara aktif, {T}."
    return f"Mode suara aktif, {T}."


# Skills exposed to Gemini function calling (media/window/AI skills live in their own modules)
AI_TOOLS = [
    get_battery, open_first_result, open_application, open_many, close_application, close_many, close_all_apps, list_running_apps, open_website, google_search, project_location,
    search_youtube, search_site, play_spotify,
    set_volume, volume_up, volume_down, volume_mute, set_brightness, take_screenshot, open_last_screenshot, close_last_screenshot,
    type_text, press_keys, get_clipboard, set_clipboard, start_dictation,
    write_note, append_to_last_note, read_last_note,
    open_folder, create_folder, find_files, open_file, delete_file, open_project,
    empty_recycle_bin, recycle_bin_status, clean_temp_files, system_cleanup, storage_cleanup_status, set_silent_mode,
    get_ram, get_cpu, get_gpu, get_system_status, get_temperature, get_network_info, get_time, get_date, lock_workstation, unlock_screen, calculate,
    shutdown_pc, restart_pc, sleep_pc, log_off, cancel_shutdown, run_command,
    get_weather, sleep_timer,
    remember, forget, forget_latest, recall_memories,
]
