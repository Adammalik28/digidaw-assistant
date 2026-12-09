"""The laptop keyboard's RGB light (Acer Nitro, Linuwu-Sense's acer-wmi): off at bedtime and when the user goes out, back as it was after.

The driver gives two files (root's, made writable for the "video" group by /etc/udev/rules.d/90-digidaw-keyboard-light.rules):
  four_zone_mode  "mode,speed,brightness,direction,red,green,blue"   an effect (mode 1-7: breathing, neon, wave, ...) or 0 = static
  per_zone_mode   "rrggbb,rrggbb,rrggbb,rrggbb,brightness"            the four zones' own colours
Without the files or the right to write them nothing happens (and nothing is claimed)."""
import json
import os
import re
import threading
from pathlib import Path

import config

KB_DIR = Path("/sys/devices/platform/acer-wmi/four_zoned_kb")
STATE_FILE = Path(config.BASE_DIR) / "logs" / "keyboard_light.json"     # what to bring back, kept across a restart in the night
LAST_LIT_FILE = Path(config.BASE_DIR) / "logs" / "keyboard_light_pref.json"  # remembers the user's last RGB effect/colour across reboots/Fn-off
_lock = threading.Lock()

COLORS: dict[str, tuple[str, str]] = {
    "merah": ("ff0000", "merah"), "red": ("ff0000", "merah"),
    "hijau": ("00ff00", "hijau"), "green": ("00ff00", "hijau"),
    "biru": ("0044ff", "biru"), "blue": ("0044ff", "biru"),
    "kuning": ("ffdd00", "kuning"), "yellow": ("ffdd00", "kuning"),
    "oranye": ("ff5500", "oranye"), "jingga": ("ff5500", "oranye"), "orange": ("ff5500", "oranye"),
    "ungu": ("8800ff", "ungu"), "purple": ("8800ff", "ungu"), "violet": ("8800ff", "ungu"),
    "pink": ("ff1493", "pink"), "merah muda": ("ff1493", "merah muda"),
    "magenta": ("ff00aa", "magenta"),
    "toska": ("00ffd0", "toska"), "cyan": ("00e5ff", "cyan"), "biru muda": ("00ccff", "biru muda"),
    "putih": ("ffffff", "putih"), "white": ("ffffff", "putih"),
    "putih hangat": ("ffcf86", "putih hangat"), "hangat": ("ffcf86", "putih hangat"), "warm": ("ffcf86", "putih hangat"),
    "kuning hangat": ("ffbe55", "kuning hangat"),
    "putih dingin": ("cce8ff", "putih dingin"), "dingin": ("cce8ff", "putih dingin"), "cool": ("cce8ff", "putih dingin"),
    "netral": ("fff4e6", "putih netral"), "neutral": ("fff4e6", "putih netral"),
    "emas": ("ffaa00", "emas"), "gold": ("ffaa00", "emas"),
}

# Acer Nitro acer-wmi four_zone_mode: "mode,speed,brightness,direction,red,green,blue"
# mode: 0=static, 1=breathing, 2=neon, 3=wave (dir 1|2), 4=shifting (dir 1|2), 5=zoom, 6=meteor, 7=twinkling
EFFECTS: dict[str, tuple[int, int, tuple[int, int, int], str]] = {
    "statis": (0, 0, (255, 255, 255), "statis"),
    "static": (0, 0, (255, 255, 255), "statis"),
    "diam": (0, 0, (255, 255, 255), "statis"),
    "bernapas": (1, 0, (0, 170, 255), "bernapas"),
    "napas": (1, 0, (0, 170, 255), "bernapas"),
    "breathing": (1, 0, (0, 170, 255), "bernapas"),
    "breathe": (1, 0, (0, 170, 255), "bernapas"),
    "santai": (1, 0, (255, 140, 40), "bernapas santai"),
    "rileks": (1, 0, (255, 140, 40), "bernapas santai"),
    "relax": (1, 0, (255, 140, 40), "bernapas santai"),
    "chill": (1, 0, (255, 140, 40), "bernapas santai"),
    "malam": (1, 0, (255, 110, 30), "bernapas malam"),
    "tidur": (1, 0, (255, 90, 20), "bernapas redup"),
    "neon": (2, 0, (0, 0, 0), "neon"),
    "pesta": (2, 0, (0, 0, 0), "neon"),
    "party": (2, 0, (0, 0, 0), "neon"),
    "disko": (2, 0, (0, 0, 0), "neon"),
    "gelombang": (3, 1, (0, 0, 0), "gelombang pelangi"),
    "wave": (3, 1, (0, 0, 0), "gelombang pelangi"),
    "pelangi": (3, 1, (0, 0, 0), "pelangi"),
    "rainbow": (3, 1, (0, 0, 0), "pelangi"),
    "rgb": (3, 1, (0, 0, 0), "RGB pelangi"),
    "warna warni": (3, 1, (0, 0, 0), "pelangi"),
    "warna-warni": (3, 1, (0, 0, 0), "pelangi"),
    "geser": (4, 1, (0, 170, 255), "geser"),
    "shifting": (4, 1, (0, 170, 255), "geser"),
    "shift": (4, 1, (0, 170, 255), "geser"),
    "mengalir": (4, 1, (0, 170, 255), "geser"),
    "zoom": (5, 0, (0, 170, 255), "zoom"),
    "fokus": (0, 0, (255, 255, 255), "fokus"),
    "kerja": (0, 0, (255, 255, 255), "kerja"),
    "baca": (0, 0, (255, 207, 134), "baca"),
    "meteor": (6, 0, (0, 170, 255), "meteor"),
    "film": (6, 0, (120, 60, 255), "meteor"),
    "nonton": (6, 0, (120, 60, 255), "meteor"),
    "berkedip": (7, 0, (0, 170, 255), "berkedip"),
    "kedip": (7, 0, (0, 170, 255), "berkedip"),
    "kelap kelip": (7, 0, (0, 170, 255), "berkedip"),
    "twinkling": (7, 0, (0, 170, 255), "berkedip"),
    "twinkle": (7, 0, (0, 170, 255), "berkedip"),
    "romantis": (7, 0, (255, 20, 120), "berkedip romantis"),
}

EFFECT_SPECS: list[dict] = [
    {"id": 0, "key": "static", "name": "Statis (4 Zona)", "desc": "Warna tetap per zona", "has_speed": False, "has_dir": False, "has_color": False},
    {"id": 1, "key": "breathing", "name": "Bernapas", "desc": "Redup-terang halus", "has_speed": True, "has_dir": False, "has_color": True},
    {"id": 2, "key": "neon", "name": "Neon", "desc": "Siklus warna spektrum", "has_speed": True, "has_dir": False, "has_color": False},
    {"id": 3, "key": "wave", "name": "Gelombang Pelangi", "desc": "Ombak RGB mengalir", "has_speed": True, "has_dir": True, "has_color": False},
    {"id": 4, "key": "shifting", "name": "Geser", "desc": "Cahaya bergeser antar zona", "has_speed": True, "has_dir": True, "has_color": True},
    {"id": 5, "key": "zoom", "name": "Zoom", "desc": "Denyut dari tengah", "has_speed": True, "has_dir": False, "has_color": True},
    {"id": 6, "key": "meteor", "name": "Meteor", "desc": "Kilatan cahaya cepat", "has_speed": True, "has_dir": False, "has_color": True},
    {"id": 7, "key": "twinkling", "name": "Berkedip", "desc": "Kelap-kelip bintang", "has_speed": True, "has_dir": False, "has_color": True},
]

PRESETS: list[dict] = [
    {"id": "rgb", "name": "RGB Pelangi", "mode": 3, "speed": 5, "brightness": 100, "direction": 1, "color": "#00e5ff", "preview": ["#ff0044", "#ffaa00", "#00ff88", "#0088ff"]},
    {"id": "cyberpunk", "name": "Cyberpunk", "mode": 0, "brightness": 100, "zones": ["#00e5ff", "#8800ff", "#ff1493", "#0044ff"], "preview": ["#00e5ff", "#8800ff", "#ff1493", "#0044ff"]},
    {"id": "sunset", "name": "Sunset", "mode": 0, "brightness": 100, "zones": ["#ff2200", "#ff6600", "#ffbb00", "#ff1493"], "preview": ["#ff2200", "#ff6600", "#ffbb00", "#ff1493"]},
    {"id": "gaming", "name": "Merah Gaming", "mode": 0, "brightness": 100, "zones": ["#ff0000", "#ff0000", "#ff0000", "#ff0000"], "preview": ["#ff0000", "#ff0000", "#ff0000", "#ff0000"]},
    {"id": "neon", "name": "Neon Spektrum", "mode": 2, "speed": 5, "brightness": 100, "direction": 0, "color": "#00e5ff", "preview": ["#ff00aa", "#7700ff", "#00e5ff", "#00ff88"]},
    {"id": "matrix", "name": "Matrix Hijau", "mode": 6, "speed": 6, "brightness": 100, "direction": 0, "color": "#00ff44", "preview": ["#004411", "#00aa33", "#00ff44", "#00aa33"]},
    {"id": "focus", "name": "Fokus Hangat", "mode": 0, "brightness": 75, "zones": ["#ffcf86", "#ffcf86", "#ffcf86", "#ffcf86"], "preview": ["#ffcf86", "#ffcf86", "#ffcf86", "#ffcf86"]},
    {"id": "sleep", "name": "Tidur Redup", "mode": 1, "speed": 2, "brightness": 25, "direction": 0, "color": "#ff5514", "preview": ["#551a05", "#aa350a", "#ff5514", "#aa350a"]},
]


def _emit_state():
    try:
        import events
        events.emit("keyboard_light", **status())
    except Exception:
        pass


def _live() -> bool:
    """Never the real keyboard while the tests run (they point KB_DIR somewhere else)."""
    return os.environ.get("SDL_AUDIODRIVER") != "dummy" or not str(KB_DIR).startswith("/sys/")


def _files() -> tuple[Path, Path]:
    return KB_DIR / "four_zone_mode", KB_DIR / "per_zone_mode"


def available() -> bool:
    effect, zones = _files()
    return _live() and effect.exists() and zones.exists() and os.access(effect, os.W_OK) and os.access(zones, os.W_OK)


def _read() -> tuple[str, str]:
    effect, zones = _files()
    return effect.read_text().strip(), zones.read_text().strip()


def _is_off(effect: str, zones: str) -> bool:
    try:
        e, z = effect.split(","), zones.split(",")
        effect_dark = int(e[0]) == 0 or int(e[2]) == 0
        zones_dark = int(z[4]) == 0 or all(c.strip().lower() == "000000" for c in z[:4])
    except (ValueError, IndexError):
        return False
    return effect_dark and zones_dark


def _effect_active(effect: str, zones: str) -> bool:
    """In acer-wmi, per_zone_mode ALWAYS shows the last EC zone colours + effect.brightness even when an animated
    four_zone_mode (1..7) is running, and writing per_zone_mode resets mode -> 0 (static). Therefore whenever
    four_zone_mode has mode != 0 and brightness > 0, the animated RGB effect is what is actually showing."""
    try:
        e = effect.split(",")
        return int(e[0]) != 0 and int(e[2]) > 0
    except (ValueError, IndexError):
        return False


def _save_last_lit(effect: str, zones: str, active: str) -> None:
    try:
        LAST_LIT_FILE.parent.mkdir(parents=True, exist_ok=True)
        LAST_LIT_FILE.write_text(json.dumps({"effect": effect, "zones": zones, "active": active}))
    except OSError:
        pass


def _load_last_lit() -> dict:
    try:
        return json.loads(LAST_LIT_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _saved() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def clear_saved() -> None:
    """Forget any saved off-state (used when another feature like workspace_sessions explicitly sets keyboard lighting)."""
    with _lock:
        STATE_FILE.unlink(missing_ok=True)


def off(why: str = "auto") -> bool:
    """The keyboard dark. True when it was lit and is now off (the way it was is kept for restore). why: "auto" (bedtime, going out: it
    comes back by itself) or "manual" ("matikan lampu keyboard": it stays off until asked)."""
    if not available():
        return False
    with _lock:
        try:
            effect, zones = _read()
            if _is_off(effect, zones):
                # Hardware is genuinely dark already: keep the original saved colours, only upgrade why -> manual if asked.
                if STATE_FILE.exists() and why == "manual":
                    saved = _saved()
                    if saved:
                        saved["why"] = "manual"
                        STATE_FILE.write_text(json.dumps(saved))
                return False
            # Hardware is physically LIT right now (even if a stale STATE_FILE was left over from a reboot, Fn key,
            # or workspace session restore): capture the live lit state and genuinely turn the hardware off.
            active_kind = "effect" if _effect_active(effect, zones) else "zones"
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps({"effect": effect, "zones": zones, "why": why, "active": active_kind}))
            _save_last_lit(effect, zones, active_kind)
            effect_file, zones_file = _files()
            colours = ",".join((zones.split(",") + ["000000"] * 4)[:4])
            zones_file.write_text(f"{colours},0")       # static at brightness 0: dark
            if not _is_off(*_read()):
                # Ensure animated four-zone effects are also zeroed if the driver/firmware didn't clear four_zone_mode
                effect_file.write_text("0,0,0,0,0,0,0")
            if _is_off(*_read()):
                _emit_state()
                return True
            print("[keyboard] lampu keyboard tetap menyala setelah diminta mati")
            return False
        except OSError as e:
            print(f"[keyboard] lampu keyboard tidak bisa dimatikan: {e}")
            return False


def waiting() -> bool:
    """Switched off by Digidaw for bedtime or going out, and still genuinely off (one the user switched off stays off)."""
    if not STATE_FILE.exists() or _saved().get("why", "auto") == "manual":
        return False
    if available():
        try:
            if not _is_off(*_read()):
                # Already turned back on externally (Fn key, reboot, workspace session): clear stale state
                clear_saved()
                return False
        except OSError:
            pass
    return True


def restore(force: bool = False) -> bool:
    """Back to how it was before off(). True when something was brought back. Not one the user switched off, unless force."""
    if not STATE_FILE.exists():
        return False
    with _lock:
        saved = _saved()
        if not saved:
            STATE_FILE.unlink(missing_ok=True)
            return False
        if saved.get("why") == "manual" and not force:
            return False
        if not available():
            return False                         # (kept: brought back once the light can be reached again)
        effect_file, zones_file = _files()
        try:
            zones_file.write_text(saved["zones"])
            if saved.get("active") == "effect":
                effect_file.write_text(saved["effect"])
        except (OSError, KeyError) as e:
            print(f"[keyboard] lampu keyboard tidak bisa dinyalakan lagi: {e}")
            return False
        STATE_FILE.unlink(missing_ok=True)
        _emit_state()
        return True


def keyboard_backlight(on: bool = True) -> str:
    """Switch the laptop keyboard's RGB light off or back on ("matikan lampu keyboard", "nyalakan rgb keyboard"). It comes back as it was
    (its colours or its effect). on: True = on, False = off."""
    import persona
    T = config.USER_TITLE
    if not available():
        return persona._pronouns(f"Lampu keyboard tidak bisa saya atur di laptop ini, {T}.")
    if not on:
        done = off("manual")
        if done:
            return persona._pronouns(f"Lampu keyboard saya matikan, {T}.")
        try:
            if _is_off(*_read()):
                return persona._pronouns(f"Lampu keyboard sudah mati, {T}.")
        except OSError:
            pass
        return persona._pronouns(f"Maaf {T}, lampu keyboard gagal saya matikan.")
    try:
        effect, zones = _read()
    except OSError:
        effect, zones = "", ""
    if effect and zones and not _is_off(effect, zones):
        clear_saved()
        return persona._pronouns(f"Lampu keyboard sudah menyala, {T}.")
    if restore(force=True):
        return persona._pronouns(f"Lampu keyboard saya nyalakan lagi, {T}.")
    if effect and zones and _is_off(effect, zones):    # dark, not by Digidaw: restore active effect or last RGB preference before white fallback
        with _lock:
            try:
                effect_file, zones_file = _files()
                e_parts = effect.split(",")
                if len(e_parts) >= 7 and e_parts[0].isdigit() and int(e_parts[0]) != 0:
                    e_parts[2] = "100"
                    effect_file.write_text(",".join(e_parts[:7]))
                else:
                    pref = _load_last_lit()
                    if pref.get("active") == "effect" and pref.get("effect"):
                        effect_file.write_text(pref["effect"])
                    elif pref.get("zones"):
                        zones_file.write_text(pref["zones"])
                    else:
                        colours = ",".join((zones.split(",") + ["ffffff"] * 4)[:4])
                        zones_file.write_text((colours if colours.replace(",", "").strip("0") else "ffffff,ffffff,ffffff,ffffff") + ",100")
            except OSError as e:
                print(f"[keyboard] lampu keyboard tidak bisa dinyalakan: {e}")
                return persona._pronouns(f"Maaf {T}, lampu keyboard gagal saya nyalakan.")
        _emit_state()
        return persona._pronouns(f"Lampu keyboard saya nyalakan, {T}.")
    return persona._pronouns(f"Lampu keyboard sudah menyala, {T}.")


def _current_brightness(effect: str, zones: str) -> int:
    try:
        if _effect_active(effect, zones):
            return max(0, min(100, int(effect.split(",")[2])))
        return max(0, min(100, int(zones.split(",")[4])))
    except (ValueError, IndexError):
        return 0


def keyboard_color(color: str) -> str:
    """Change the laptop keyboard's RGB colour ("ubah lampu keyboard ke warna merah", "lampu keyboard warna biru").
    color: merah, hijau, biru, kuning, oranye, ungu, pink, toska, cyan, putih, putih hangat, putih dingin, pelangi."""
    import persona
    T = config.USER_TITLE
    if not available():
        return persona._pronouns(f"Lampu keyboard tidak bisa saya atur di laptop ini, {T}.")
    raw = re.sub(r"\s+", " ", (color or "").lower()).strip()
    if raw in ("pelangi", "rainbow", "rgb", "warna warni", "warna-warni", "neon", "gelombang", "wave"):
        return keyboard_effect(raw)
    if raw in COLORS:
        hx, label = COLORS[raw]
    elif re.fullmatch(r"#?[0-9a-f]{6}", raw):
        hx = raw.lstrip("#")
        label = f"#{hx}"
    else:
        return persona._pronouns(f"Warna lampu keyboard '{color}' belum saya kenal, {T}. Coba merah, hijau, biru, kuning, ungu, pink, toska, putih, atau pelangi.")
    with _lock:
        try:
            effect, zones = _read()
            bright = _current_brightness(effect, zones) or 100
            _files()[1].write_text(f"{hx},{hx},{hx},{hx},{bright}")
            _save_last_lit("0,0,0,0,0,0,0", f"{hx},{hx},{hx},{hx},{bright}", "zones")
            STATE_FILE.unlink(missing_ok=True)
        except OSError as e:
            print(f"[keyboard] warna lampu keyboard gagal diubah: {e}")
            return persona._pronouns(f"Maaf {T}, warna lampu keyboard gagal saya ubah.")
    _emit_state()
    return persona._pronouns(f"Lampu keyboard sekarang warna {label}, {T}.")


def keyboard_brightness(percent: int = 100, relative: bool = False) -> str:
    """Set the laptop keyboard's RGB brightness in percent 0-100 ("kecerahan lampu keyboard 50", "redupkan lampu keyboard").
    relative=True adjusts from current brightness (+30 / -30)."""
    import persona
    T = config.USER_TITLE
    if not available():
        return persona._pronouns(f"Lampu keyboard tidak bisa saya atur di laptop ini, {T}.")
    with _lock:
        try:
            effect, zones = _read()
            cur = _current_brightness(effect, zones)
            if relative:
                delta = int(percent)
                target = max(0, min(100, (max(30, delta) if cur == 0 and delta > 0 else cur + delta)))
            else:
                target = max(0, min(100, int(percent)))
        except (OSError, ValueError) as e:
            print(f"[keyboard] gagal membaca kecerahan lampu keyboard: {e}")
            return persona._pronouns(f"Maaf {T}, kecerahan lampu keyboard gagal saya atur.")
    if target == 0:
        off("manual")
        return persona._pronouns(f"Lampu keyboard saya matikan, {T}.")
    with _lock:
        try:
            effect, zones = _read()
            effect_file, zones_file = _files()
            if _effect_active(effect, zones):
                parts = effect.split(",")
                if len(parts) >= 7:
                    parts[2] = str(target)
                    effect_file.write_text(",".join(parts[:7]))
                else:
                    zones_file.write_text(f"ffffff,ffffff,ffffff,ffffff,{target}")
            else:
                colours = ",".join((zones.split(",") + ["ffffff"] * 4)[:4])
                if not colours.replace(",", "").strip("0"):
                    colours = "ffffff,ffffff,ffffff,ffffff"
                zones_file.write_text(f"{colours},{target}")
            STATE_FILE.unlink(missing_ok=True)
        except OSError as e:
            print(f"[keyboard] gagal mengatur kecerahan lampu keyboard: {e}")
            return persona._pronouns(f"Maaf {T}, kecerahan lampu keyboard gagal saya atur.")
    _emit_state()
    return persona._pronouns(f"Kecerahan lampu keyboard {target} persen, {T}.")


def keyboard_effect(effect: str, color: str = "") -> str:
    """Set an animated lighting effect on the laptop keyboard ("lampu keyboard mode pelangi", "efek bernapas", "mode neon").
    effect: statis, bernapas, neon, gelombang/pelangi, geser, zoom, meteor, berkedip."""
    import persona
    T = config.USER_TITLE
    if not available():
        return persona._pronouns(f"Lampu keyboard tidak bisa saya atur di laptop ini, {T}.")
    raw = re.sub(r"\s+", " ", (effect or "").lower()).strip()
    if raw in COLORS and raw not in EFFECTS:
        return keyboard_color(raw)
    if raw not in EFFECTS:
        return persona._pronouns(f"Efek lampu keyboard '{effect}' belum saya kenal, {T}. Coba pelangi, neon, bernapas, gelombang, meteor, berkedip, atau statis.")
    mode, direction, rgb, label = EFFECTS[raw]
    color_raw = re.sub(r"\s+", " ", (color or "").lower()).strip()
    if color_raw in COLORS:
        hx = COLORS[color_raw][0]
        rgb = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
    with _lock:
        try:
            cur_eff, cur_zones = _read()
            bright = _current_brightness(cur_eff, cur_zones) or 100
            if raw == "tidur":
                bright = min(bright, 25)
            effect_file, zones_file = _files()
            if mode == 0:
                if raw in ("statis", "static", "diam"):
                    colours = ",".join((cur_zones.split(",") + ["ffffff"] * 4)[:4])
                    if not colours.replace(",", "").strip("0"):
                        colours = "ffffff,ffffff,ffffff,ffffff"
                else:
                    hx = f"{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
                    colours = f"{hx},{hx},{hx},{hx}"
                zones_val = f"{colours},{bright}"
                zones_file.write_text(zones_val)
                _save_last_lit("0,0,0,0,0,0,0", zones_val, "zones")
            else:
                speed = 5
                eff_val = f"{mode},{speed},{bright},{direction},{rgb[0]},{rgb[1]},{rgb[2]}"
                effect_file.write_text(eff_val)
                _save_last_lit(eff_val, cur_zones, "effect")
            STATE_FILE.unlink(missing_ok=True)
        except OSError as e:
            print(f"[keyboard] efek lampu keyboard gagal diatur: {e}")
            return persona._pronouns(f"Maaf {T}, efek lampu keyboard gagal saya atur.")
    _emit_state()
    return persona._pronouns(f"Lampu keyboard sekarang mode {label}, {T}.")


def _clean_hex(val: str, fallback: str = "ffffff") -> str:
    s = str(val or "").strip().lstrip("#").lower()
    if s in COLORS:
        return COLORS[s][0]
    return s if re.fullmatch(r"[0-9a-f]{6}", s) else fallback


def status() -> dict:
    """Structured live state of the Acer Nitro 4-zone RGB keyboard for the /keyboard settings menu."""
    avail = available()
    base = {
        "available": avail,
        "on": False,
        "active": "off",
        "mode": 0,
        "speed": 5,
        "brightness": 0,
        "direction": 1,
        "effect_color": "#00aaff",
        "zones": ["#ffffff", "#ffffff", "#ffffff", "#ffffff"],
        "effects": EFFECT_SPECS,
        "presets": PRESETS,
    }
    if not avail:
        return base
    try:
        effect, zones = _read()
    except OSError:
        return base
    e_parts = [p.strip() for p in effect.split(",")]
    z_parts = [p.strip() for p in zones.split(",")]
    mode = int(e_parts[0]) if len(e_parts) >= 1 and e_parts[0].isdigit() else 0
    speed = int(e_parts[1]) if len(e_parts) >= 2 and e_parts[1].isdigit() else 5
    e_bright = int(e_parts[2]) if len(e_parts) >= 3 and e_parts[2].isdigit() else 0
    direction = int(e_parts[3]) if len(e_parts) >= 4 and e_parts[3].isdigit() else 1
    r = int(e_parts[4]) if len(e_parts) >= 5 and e_parts[4].isdigit() else 0
    g = int(e_parts[5]) if len(e_parts) >= 6 and e_parts[5].isdigit() else 170
    b = int(e_parts[6]) if len(e_parts) >= 7 and e_parts[6].isdigit() else 255
    zone_hex = [f"#{_clean_hex(z_parts[i] if i < len(z_parts) else 'ffffff', 'ffffff')}" for i in range(4)]
    z_bright = int(z_parts[4]) if len(z_parts) >= 5 and z_parts[4].isdigit() else 0

    is_off = _is_off(effect, zones)
    eff_on = _effect_active(effect, zones)
    base.update({
        "on": not is_off,
        "active": "off" if is_off else ("effect" if eff_on else "zones"),
        "mode": mode if eff_on else 0,
        "speed": max(0, min(9, speed)),
        "brightness": 0 if is_off else (e_bright if eff_on else z_bright),
        "direction": direction if direction in (1, 2) else 1,
        "effect_color": f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}" if (r or g or b) else "#00aaff",
        "zones": zone_hex,
    })
    return base


def apply_config(cfg: dict) -> dict:
    """Apply full 4-zone / 8-effect / preset / power settings from the /keyboard UI directly to acer-wmi."""
    if not available():
        return {"ok": False, "error": "Lampu keyboard tidak tersedia atau tidak memiliki izin tulis.", "state": status()}
    if not isinstance(cfg, dict):
        return {"ok": False, "error": "Format pengaturan tidak valid.", "state": status()}

    if "preset" in cfg and cfg["preset"]:
        pid = str(cfg["preset"]).strip().lower()
        preset = next((p for p in PRESETS if p["id"] == pid), None)
        if not preset:
            return {"ok": False, "error": f"Preset '{pid}' tidak ditemukan.", "state": status()}
        cfg = {k: v for k, v in preset.items() if k not in ("id", "name", "preview")}
        cfg["_preset_name"] = preset["name"]

    if "power" in cfg and cfg["power"] is False:
        off("manual")
        st = status()
        if st["on"]:
            return {"ok": False, "error": "Lampu keyboard gagal dimatikan.", "state": st}
        return {"ok": True, "message": "Lampu keyboard dimatikan.", "state": st}
    if "power" in cfg and cfg["power"] is True and len(cfg) == 1:
        msg = keyboard_backlight(True)
        st = status()
        _emit_state()
        ok = st["on"] and "gagal" not in msg.lower()
        return {"ok": ok, "message": msg, "state": st}

    cur = status()
    try:
        mode = max(0, min(7, int(cfg.get("mode", cur["mode"]))))
        speed = max(0, min(9, int(cfg.get("speed", cur["speed"]))))
        brightness = max(0, min(100, int(cfg.get("brightness", cur["brightness"] or 100))))
        direction = int(cfg.get("direction", cur["direction"] or 1))
    except (ValueError, TypeError):
        return {"ok": False, "error": "Nilai angka pengaturan tidak valid.", "state": status()}

    if brightness == 0:
        off("manual")
        st = status()
        if st["on"]:
            return {"ok": False, "error": "Lampu keyboard gagal dimatikan.", "state": st}
        return {"ok": True, "message": "Lampu keyboard dimatikan (0%).", "state": st}

    with _lock:
        try:
            effect_file, zones_file = _files()
            cur_eff, cur_zones = _read()
            if mode == 0:
                raw_zones = cfg.get("zones")
                if isinstance(raw_zones, list) and len(raw_zones) == 4:
                    hex_list = [_clean_hex(z, "ffffff") for z in raw_zones]
                elif cfg.get("color"):
                    hx = _clean_hex(cfg["color"], "ffffff")
                    hex_list = [hx, hx, hx, hx]
                else:
                    hex_list = [_clean_hex(z, "ffffff") for z in cur["zones"]]
                    if all(h == "000000" for h in hex_list):
                        hex_list = ["ffffff", "ffffff", "ffffff", "ffffff"]
                zones_val = f"{','.join(hex_list)},{brightness}"
                zones_file.write_text(zones_val)
                _save_last_lit("0,0,0,0,0,0,0", zones_val, "zones")
            else:
                # acer-wmi.c requires direction 1|2 for wave (3) and shifting (4), and 0 for other modes
                eff_dir = (direction if direction in (1, 2) else 1) if mode in (3, 4) else 0
                hx = _clean_hex(cfg.get("color") or cur["effect_color"], "00aaff")
                r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
                if mode in (2, 3):  # neon & wave ignore RGB in acer-wmi.c
                    r = g = b = 0
                eff_val = f"{mode},{speed},{brightness},{eff_dir},{r},{g},{b}"
                effect_file.write_text(eff_val)
                _save_last_lit(eff_val, cur_zones, "effect")
            STATE_FILE.unlink(missing_ok=True)
        except OSError as e:
            return {"ok": False, "error": f"Gagal menulis ke perangkat: {e}", "state": status()}

    st = status()
    _emit_state()
    label = cfg.get("_preset_name") or next((e["name"] for e in EFFECT_SPECS if e["id"] == mode), "Statis")
    return {"ok": True, "message": f"Lampu keyboard diterapkan: {label} ({brightness}%).", "state": st}


AI_TOOLS = [keyboard_backlight, keyboard_color, keyboard_brightness, keyboard_effect]
