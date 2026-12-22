"""Real-time input meter and per-source calibration. Never stores audio."""
import hashlib
import threading
import time

import config
import storage

_lock = threading.Lock()
_file = config.STATE_DIR / "data" / "mic_profiles.json"
_profiles = {}
_device = ""
_system_source = False
_meter = {}
_last = 0.0
_echo = 0.0
_echo_at = 0.0


def select(device, *, system=False):
    global _device, _profiles, _meter, _system_source
    key = hashlib.sha256(str(device).encode()).hexdigest()[:16]
    with _lock:
        if not system and _system_source and str(device).casefold() in ("pipewire", "pulse", "default"):
            return
        _system_source = system
        if key == _device:
            return
        data = storage.load_json(_file, {})
        _profiles = data if isinstance(data, dict) else {}
        _device, _meter = key, {}


def profile():
    value = _profiles.get(_device)
    return value if value in ("sunyi", "ramai", "pelan") else "otomatis"


def save_profile(mode):
    if mode not in ("otomatis", "sunyi", "ramai", "pelan"):
        raise ValueError("Profil mikrofon tidak dikenal.")
    with _lock:
        if not _device:
            raise ValueError("Mikrofon belum aktif.")
        new = {**_profiles, _device: mode}
        storage.save_json(_file, new, mode=storage.PRIVATE)
        _profiles.update(new)


def threshold(floor, factor):
    mode = profile()
    minimum = config.STT_MIN_ENERGY
    if not config.ADAPTIVE_AUDIO:
        return max(minimum, floor * factor)
    if mode == "pelan":
        minimum, factor = minimum * .75, 2.1
    elif mode == "ramai":
        factor = 2.9
    elif mode == "sunyi":
        factor = 2.2
    elif floor > 350:
        factor = min(2.8, factor + (floor - 350) / 2000)
    return max(minimum, floor * factor)


def ending(base, normal, voiced, pause):
    if not config.ADAPTIVE_AUDIO:
        return base
    if voiced >= 60 or pause >= 7:
        return normal + min(8, max(3, pause))
    return base


def note_echo(predicted):
    global _echo, _echo_at
    _echo, _echo_at = round(predicted), time.monotonic()


def note(level, floor, gate, speech, peak):
    global _meter, _last
    now = time.monotonic()
    if now - _last < .09 and peak < 32600:
        return
    status = ("Puncak terlalu tinggi" if peak >= 32600 else "Ucapan" if speech
              else "Bising" if floor > 350 else "Hening" if level < 4 else "Siaga")
    _meter = dict(level=level, floor=floor, threshold=round(gate), speech=speech, quality=status)
    _last = now


def snapshot():
    now = time.monotonic()
    return dict(_meter if now - _last < 1 else {}, profile=profile(), device=_device[:6],
                echo=_echo if now - _echo_at < 1 else 0)
