"""Periodic diagnostics and recoverable preference versions, local to the active profile."""
from collections import deque
import hashlib
import json
import threading
import time

import psutil

import config
import storage

_lock = threading.RLock()
_resources = deque(maxlen=60)
_versions = config.STATE_DIR / "data" / "preferences"
_last_check = {}
_successful = None
# Deliberately exclude credentials, network access, permissions, startup and recording preferences.
_KEYS = frozenset("""
EDGE_VOICE_ID EDGE_VOICE_EN EDGE_RATE EDGE_PITCH TTS_ENGINE SPEECH_STYLE FOLLOWUP_SECONDS
STT_VAD_AGGRESSIVENESS STT_END_SILENCE_MS ADAPTIVE_AUDIO NATURAL_TURN ADAPTIVE_LATENCY
GESTURE_CURSOR_MODE GESTURE_SENSITIVITY GESTURE_SMOOTHING GESTURE_ACTIVE_MARGIN
ALARM_RISE_SECONDS GESTURE_IDLE_OFF_MINUTES
""".split())


def _preferences():
    import settings
    return {k: settings._validate(k, getattr(config, k)) for k in sorted(_KEYS & settings.FIELD_MAP.keys())}


def _digest(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:16]


def _files():
    return sorted(_versions.glob("*.json"), reverse=True)


def note_success():
    """Track the preference values in effect when a command finished."""
    global _successful
    _successful = {k: getattr(config, k, None) for k in _KEYS}


def checkpoint(*, automatic=False):
    """Keep the most recent seven distinct changes. Never back up credentials."""
    import settings
    with settings._save_lock, _lock:
        values = _preferences()
        digest = _digest(values)
        files = _files()
        if automatic and _successful and all(_successful.get(k) == v for k, v in values.items()):
            last = _versions / "last-good"
            if not last.is_file() or last.read_text(encoding="utf-8") != digest:
                storage.write_atomic(last, digest, mode=storage.PRIVATE)
        if files and storage.load_json(files[0]) == values:
            return
        name = f"{time.time_ns()}-{digest}.json"
        storage.save_json(_versions / name, values, mode=storage.PRIVATE)
        for old in files[6:]:
            old.unlink(missing_ok=True)


def versions():
    with _lock:
        last = _versions / "last-good"
        good = last.read_text(encoding="utf-8") if last.is_file() else ""
        files = [f for f in _files() if f.is_file()]
        verified = next((f for f in files if f.stem.endswith("-" + good)), None)
        return [dict(id=f.stem, at=f.stat().st_mtime, verified=f == verified) for f in files]


def restore(version):
    import settings
    with settings._save_lock, _lock:
        path = next((f for f in _files() if f.stem == version), None)
        values = storage.load_json(path) if path else None
        if (not isinstance(values, dict) or not values or set(values) - _KEYS
                or path.stem.split("-")[-1] != _digest(values)):
            raise ValueError("Versi tidak tersedia atau rusak.")
        checkpoint()
        result = settings.save(values)
        checkpoint()
        return result


def check_data():
    """Compare the actual primary, never its fallback. No automatic overwrite."""
    global _last_check
    issues = []
    for name in sorted(storage._KNOWN_SYNC_FILES):
        path = config.STATE_DIR / name
        with storage._lock_for(path):
            missing = object()
            mirror = storage.db_get(path.stem, missing) if storage.DB_PATH.is_file() else missing
            if not path.exists():
                if mirror is not missing or path.with_suffix(".json.bak").exists():
                    issues.append(f"{name} hilang")
                continue
            try:
                primary = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                issues.append(f"{name} tidak terbaca")
                continue
            expected = list if path.stem in ("alarms", "memory", "memory_semantic") else dict
            if not isinstance(primary, expected):
                issues.append(f"Format {name} keliru")
            elif mirror is missing:
                issues.append(f"{name} belum memiliki salinan SQLite")
            elif primary != mirror:
                issues.append(f"{name} berbeda dengan SQLite")
    with _lock:
        _last_check = dict(at=time.time(), issues=issues)
    return issues


def sample():
    proc = psutil.Process()
    row = dict(at=time.time(), mb=round(proc.memory_info().rss / 1048576, 1), threads=proc.num_threads())
    with _lock:
        _resources.append(row)


def snapshot():
    with _lock:
        rows = list(_resources)
        state = dict(_last_check)
    warnings = []
    if len(rows) >= 12:
        for field, limit, label in (("mb", 256, "Memori naik lebih dari 256 MB"),
                                    ("threads", 20, "Jumlah thread naik lebih dari 20")):
            if min(x[field] for x in rows[-3:]) > max(x[field] for x in rows[:3]) + limit:
                warnings.append(label)
    return dict(resources=rows, warnings=warnings, check=state)


def _scheduled_check():
    import events
    from digidaw import performance
    try:
        issues = check_data()
        if not any(i.startswith(("settings.json", "Format settings.json")) for i in issues):
            checkpoint(automatic=True)
        performance.outcome("Cadangan", True)
    except (OSError, ValueError):
        performance.outcome("Cadangan", False)
        events.emit("toast", text="Pemeriksaan cadangan gagal. Periksa penyimpanan.", level="warning")


def start():
    import scheduler
    from digidaw import workflow
    scheduler.every("studio-resources", 60, sample, initial_delay=5, async_io=True)
    scheduler.every("studio-data", 1800, _scheduled_check, initial_delay=45, async_io=True)
    scheduler.every("studio-session", 600, workflow.capture_session, initial_delay=600, async_io=True)
