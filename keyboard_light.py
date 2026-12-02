"""The laptop keyboard's RGB light (Acer Nitro, Linuwu-Sense's acer-wmi): off at bedtime and when the user goes out, back as it was after.

The driver gives two files (root's, made writable for the "video" group by /etc/udev/rules.d/90-digidaw-keyboard-light.rules):
  four_zone_mode  "mode,speed,brightness,direction,red,green,blue"   an effect (mode 1-7: breathing, neon, wave, ...) or 0 = static
  per_zone_mode   "rrggbb,rrggbb,rrggbb,rrggbb,brightness"            the four zones' own colours
Without the files or the right to write them nothing happens (and nothing is claimed)."""
import json
import os
import threading
from pathlib import Path

import config

KB_DIR = Path("/sys/devices/platform/acer-wmi/four_zoned_kb")
STATE_FILE = Path(config.BASE_DIR) / "logs" / "keyboard_light.json"     # what to bring back, kept across a restart in the night
_lock = threading.Lock()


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
    """An effect is what shows when one is set and the zones' own colours are black or dimmed out."""
    try:
        e, z = effect.split(","), zones.split(",")
        return int(e[0]) != 0 and int(e[2]) > 0 and (int(z[4]) == 0 or all(c.strip().lower() == "000000" for c in z[:4]))
    except (ValueError, IndexError):
        return False


def _saved() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def off(why: str = "auto") -> bool:
    """The keyboard dark. True when it was lit and is now off (the way it was is kept for restore). why: "auto" (bedtime, going out: it
    comes back by itself) or "manual" ("matikan lampu keyboard": it stays off until asked)."""
    if not available():
        return False
    with _lock:
        try:
            if STATE_FILE.exists():              # (dark already, by Digidaw, and not back yet: the first saved state is the real one)
                if why == "manual":
                    saved = _saved()
                    saved["why"] = "manual"
                    STATE_FILE.write_text(json.dumps(saved))
                return False
            effect, zones = _read()
            if _is_off(effect, zones):
                return False
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps({"effect": effect, "zones": zones, "why": why,
                                              "active": "effect" if _effect_active(effect, zones) else "zones"}))
            colours = ",".join((zones.split(",") + ["000000"] * 4)[:4])
            _files()[1].write_text(f"{colours},0")       # static at brightness 0: dark
            return True
        except OSError as e:
            print(f"[keyboard] lampu keyboard tidak bisa dimatikan: {e}")
            return False


def waiting() -> bool:
    """Switched off by Digidaw for bedtime or going out, and not back yet (one the user switched off stays off)."""
    return STATE_FILE.exists() and _saved().get("why", "auto") != "manual"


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
        return persona._pronouns(f"Lampu keyboard saya matikan, {T}." if done or STATE_FILE.exists() else f"Lampu keyboard sudah mati, {T}.")
    if restore(force=True):
        return persona._pronouns(f"Lampu keyboard saya nyalakan lagi, {T}.")
    effect, zones = _read()
    if _is_off(effect, zones):                   # (dark, but not by Digidaw: its own colours at full brightness)
        colours = ",".join((zones.split(",") + ["ffffff"] * 4)[:4])
        _files()[1].write_text((colours if colours.replace(",", "").strip("0") else "ffffff,ffffff,ffffff,ffffff") + ",100")
        return persona._pronouns(f"Lampu keyboard saya nyalakan, {T}.")
    return persona._pronouns(f"Lampu keyboard sudah menyala, {T}.")


AI_TOOLS = [keyboard_backlight]
