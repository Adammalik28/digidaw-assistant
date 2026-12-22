"""
Internal nervous system for Digidaw:
- Structured incident registry (`record` / `warn_once` / `resolve` / `recent`) with deduplication, severity,
  subsystem attribution, listener callbacks, and private disk persistence (`logs/health_incidents.json`).
- Process lifecycle & unexpected-crash detection (`mark_boot` / `mark_clean_shutdown` / `last_crash`),
  scanning the tail of `logs/digidaw.log` when a previous run disappeared without clean shutdown (e.g. segfault, OOM,
  unhandled fatal error).
"""
from __future__ import annotations

import os
import re
import threading
import time
import uuid
from pathlib import Path

import config
import storage

INCIDENTS_FILE = Path(config.LOG_DIR) / "health_incidents.json"
LIFECYCLE_FILE = Path(config.LOG_DIR) / "lifecycle.json"
LOG_FILE = Path(config.LOG_DIR) / "digidaw.log"

MAX_INCIDENTS = 80
DEDUP_WINDOW_SEC = 300.0
VALID_SEVERITIES = ("info", "warning", "critical")

_told: set[str] = set()
_incidents: list[dict] = []
_listeners: list = []
_last_crash: dict | None = None
_loaded = False
_save_timer: threading.Timer | None = None
_lock = threading.Lock()


def _disk_allowed() -> bool:
    """Tests run with SDL_AUDIODRIVER=dummy; skip touching the real user logs/ unless redirected to a tmp path."""
    if os.environ.get("SDL_AUDIODRIVER") != "dummy":
        return True
    try:
        real_logs = Path(config.LOG_DIR).resolve()
        return INCIDENTS_FILE.resolve().parent != real_logs
    except Exception:
        return False


def _subsystem_from_key(key: str) -> str:
    head = (key or "").split(".", 1)[0].strip().lower()
    mapping = {
        "tts": "tts", "voice": "tts", "speech": "tts",
        "stt": "stt", "mic": "stt", "audio": "stt",
        "gemini": "gemini", "llm": "gemini", "ai": "gemini",
        "ollama": "ollama", "local_llm": "ollama", "local": "ollama",
        "notifications": "notifications", "notif": "notifications",
        "keyboard": "keyboard_light", "kb": "keyboard_light",
        "gesture": "gesture", "camera": "gesture",
        "hud": "hud", "web": "hud",
        "desktop": "desktop", "hypr": "desktop", "wm": "desktop",
        "process": "core", "crash": "core", "scheduler": "core",
        "tool": "tools", "ux": "ux", "report": "core", "daily": "core",
        "smarthome": "smarthome", "lamp": "smarthome",
    }
    return mapping.get(head, head or "core")


def _ensure_loaded_locked():
    global _loaded
    if _loaded:
        return
    _loaded = True
    if not _disk_allowed():
        return
    try:
        raw = storage.load_json(INCIDENTS_FILE, [])
        if isinstance(raw, list):
            cleaned = [i for i in raw if isinstance(i, dict) and i.get("key") and i.get("what")]
            _incidents.extend(cleaned[-MAX_INCIDENTS:])
    except Exception:
        pass


def _save_soon_locked():
    global _save_timer
    if not _disk_allowed():
        return
    if _save_timer is not None and _save_timer.is_alive():
        return
    _save_timer = threading.Timer(1.5, flush)
    _save_timer.daemon = True
    _save_timer.start()


def flush():
    """Persist incidents immediately (best-effort)."""
    if not _disk_allowed():
        return
    with _lock:
        data = [dict(i) for i in _incidents[-MAX_INCIDENTS:]]
    try:
        INCIDENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        storage.save_json(INCIDENTS_FILE, data, mode=storage.PRIVATE)
    except OSError:
        pass


def on_incident(callback):
    """Register callback(incident: dict, is_new: bool) invoked whenever an incident is recorded."""
    with _lock:
        if callback not in _listeners:
            _listeners.append(callback)


def record(
    key: str,
    what: str,
    *,
    error: BaseException | str | None = None,
    severity: str = "warning",
    subsystem: str = "",
    detail: str = "",
    recoverable: bool = False,
) -> dict:
    """Record a structured internal incident, deduplicating repeats of the same key within DEDUP_WINDOW_SEC."""
    sev = severity if severity in VALID_SEVERITIES else "warning"
    sub = subsystem or _subsystem_from_key(key)
    if isinstance(error, BaseException):
        err_txt = f"{type(error).__name__}: {str(error)[:220]}"
    elif error:
        err_txt = str(error)[:220]
    else:
        err_txt = ""
    now = time.time()
    is_new = True
    with _lock:
        _ensure_loaded_locked()
        existing = None
        for item in reversed(_incidents):
            if item.get("key") == key and not item.get("resolved") and (now - float(item.get("last_at", 0))) <= DEDUP_WINDOW_SEC:
                existing = item
                break
        if existing is not None:
            existing["count"] = int(existing.get("count", 1)) + 1
            existing["last_at"] = now
            if err_txt:
                existing["error"] = err_txt
            if detail:
                existing["detail"] = detail[:300]
            if sev == "critical":
                existing["severity"] = "critical"
            entry = dict(existing)
            is_new = False
        else:
            entry = {
                "id": uuid.uuid4().hex[:10],
                "key": key,
                "subsystem": sub,
                "severity": sev,
                "what": str(what)[:240],
                "error": err_txt,
                "detail": str(detail or "")[:300],
                "count": 1,
                "first_at": now,
                "last_at": now,
                "resolved": False,
                "resolved_at": 0.0,
                "healed": False,
                "recoverable": bool(recoverable),
            }
            _incidents.append(entry)
            if len(_incidents) > MAX_INCIDENTS:
                del _incidents[:-MAX_INCIDENTS]
            entry = dict(entry)
        _save_soon_locked()
        cbs = list(_listeners)
    for cb in cbs:
        try:
            cb(entry, is_new)
        except Exception:
            pass
    return entry


def warn_once(key: str, what: str, error: BaseException | None = None, *, severity: str = "warning", subsystem: str = ""):
    """[peringatan] <what>: <error> — printed once per run and recorded in the structured incident registry."""
    first = False
    with _lock:
        if key not in _told:
            _told.add(key)
            first = True
    record(key, what, error=error, severity=severity, subsystem=subsystem)
    if first:
        detail = f": {type(error).__name__}: {str(error)[:160]}" if error is not None else ""
        print(f"[peringatan] {what}{detail} (dicatat sekali)")


def resolve(key_or_subsystem: str, *, healed: bool = False, note: str = "") -> int:
    """Mark matching active incidents resolved (exact key or subsystem match). Returns count resolved."""
    now = time.time()
    changed = 0
    with _lock:
        _ensure_loaded_locked()
        for item in _incidents:
            if item.get("resolved"):
                continue
            if item.get("key") == key_or_subsystem or item.get("subsystem") == key_or_subsystem:
                item["resolved"] = True
                item["resolved_at"] = now
                if healed:
                    item["healed"] = True
                if note:
                    item["detail"] = note[:300]
                changed += 1
        if changed:
            _save_soon_locked()
    return changed


def resolve_by_id(incident_id: str, *, note: str = "Ditandai selesai oleh pengguna") -> bool:
    """Resolve one specific incident by its short id."""
    iid = (incident_id or "").strip()
    if not iid:
        return False
    now = time.time()
    with _lock:
        _ensure_loaded_locked()
        for item in _incidents:
            if item.get("id") == iid and not item.get("resolved"):
                item["resolved"] = True
                item["resolved_at"] = now
                if note:
                    item["detail"] = note[:300]
                _save_soon_locked()
                return True
    return False


def clear_resolved() -> int:
    """Remove resolved incidents from memory and disk."""
    with _lock:
        _ensure_loaded_locked()
        before = len(_incidents)
        _incidents[:] = [i for i in _incidents if not i.get("resolved")]
        removed = before - len(_incidents)
        if removed:
            _save_soon_locked()
    return removed


def recent(limit: int = 25, *, active_only: bool = False, max_age_sec: float = 0.0) -> list[dict]:
    """Newest-first list of recorded incidents."""
    cutoff = (time.time() - max_age_sec) if max_age_sec > 0 else 0.0
    with _lock:
        _ensure_loaded_locked()
        items = [dict(i) for i in _incidents]
    if active_only:
        items = [i for i in items if not i.get("resolved")]
    if cutoff:
        items = [i for i in items if float(i.get("last_at", 0)) >= cutoff]
    items.sort(key=lambda i: float(i.get("last_at", 0)), reverse=True)
    return items[:max(1, int(limit))]


def counts() -> dict:
    """Summary counts of active and total incidents."""
    with _lock:
        _ensure_loaded_locked()
        active = [i for i in _incidents if not i.get("resolved")]
        healed = sum(1 for i in _incidents if i.get("healed"))
    return {
        "total": len(_incidents),
        "active": len(active),
        "critical": sum(1 for i in active if i.get("severity") == "critical"),
        "warning": sum(1 for i in active if i.get("severity") == "warning"),
        "info": sum(1 for i in active if i.get("severity") == "info"),
        "healed": healed,
    }


# ───────────────────────────── process crash detection ─────────────────────────────

def _pid_alive(pid: int) -> bool:
    if not pid or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _scan_log_for_crash(log_path: Path | None = None) -> dict:
    """Extract the most informative crash hint (segfault / Python traceback / module) from the end of digidaw.log."""
    path = log_path or LOG_FILE
    candidates = [path, path.with_name(path.name + ".old")]
    # Look at only the run BEFORE the current "===== Digidaw start" banner if present;
    # if digidaw.log was just rotated at 2 MB, its pre-banner chunk is empty, so fall through to digidaw.log.old.
    marker = "===== Digidaw start "
    prev_chunk = ""
    for p in candidates:
        try:
            if not (p.exists() and p.stat().st_size > 0):
                continue
            size = p.stat().st_size
            with open(p, "rb") as f:
                f.seek(max(0, size - 24_000))
                raw_tail = f.read().decode("utf-8", errors="replace")
            if not raw_tail:
                continue
            parts = raw_tail.split(marker)
            cand_chunk = parts[-2] if len(parts) >= 2 else parts[-1]
            if cand_chunk.strip():
                prev_chunk = cand_chunk
                break
        except OSError:
            continue
    if not prev_chunk:
        return {"kind": "unexpected_exit", "summary": "Sesi sebelumnya berhenti mendadak tanpa shutdown bersih.", "module": "", "snippet": ""}
    lines = prev_chunk.splitlines()[-80:]
    joined = "\n".join(lines)

    # 1. Native crash (faulthandler: Fatal Python error: Segmentation fault / Aborted / Bus error)
    m_fatal = re.search(r"Fatal Python error:\s*(.+)", joined)
    if m_fatal:
        reason = m_fatal.group(1).strip()
        m_file = re.search(r'File\s+"([^"]+/([^/"]+\.py))",\s+line\s+(\d+)\s+in\s+(\w+)', joined)
        mod = f"{m_file.group(2)}:{m_file.group(4)}" if m_file else ""
        summary = f"Crash native ({reason})" + (f" di {mod}" if mod else "")
        return {"kind": "native_crash", "summary": summary, "module": mod, "snippet": "\n".join(lines[-15:])[:500]}

    # 2. Unhandled Python traceback
    if "Traceback (most recent call last):" in joined:
        tb_part = joined.split("Traceback (most recent call last):")[-1].strip().splitlines()
        err_line = tb_part[-1].strip() if tb_part else "Unhandled exception"
        m_file = re.findall(r'File\s+"([^"]+/([^/"]+\.py))",\s+line\s+(\d+),\s+in\s+(\w+)', "\n".join(tb_part))
        mod = f"{m_file[-1][1]}:{m_file[-1][3]}" if m_file else ""
        summary = f"Galat fatal ({err_line[:120]})" + (f" di {mod}" if mod else "")
        return {"kind": "python_exception", "summary": summary, "module": mod, "snippet": "\n".join(tb_part[-10:])[:500]}

    return {"kind": "unexpected_exit", "summary": "Sesi sebelumnya berhenti mendadak (kemungkinan OOM/kill/crash sistem).", "module": "", "snippet": "\n".join(lines[-8:])[:350]}


def mark_boot(lifecycle_file: Path | None = None, log_path: Path | None = None) -> dict | None:
    """Record process start and detect if the previous run crashed unexpectedly. Returns crash dict or None."""
    global _last_crash
    lf = lifecycle_file or LIFECYCLE_FILE
    crash_info: dict | None = None
    try:
        prev = storage.load_json(lf, {}) if lf.exists() else {}
    except Exception:
        prev = {}
    if isinstance(prev, dict) and prev.get("running") and not prev.get("clean_exit"):
        prev_pid = int(prev.get("pid") or 0)
        if not _pid_alive(prev_pid):
            hint = _scan_log_for_crash(log_path)
            crash_info = {
                "detected_at": time.time(),
                "prev_started_at": float(prev.get("started_at") or 0),
                "prev_pid": prev_pid,
                **hint,
            }
            with _lock:
                _last_crash = dict(crash_info)
            record(
                "process.crash",
                crash_info["summary"],
                severity="critical",
                subsystem="core",
                detail=crash_info.get("snippet", ""),
                recoverable=False,
            )
    else:
        # Clean previous shutdown: auto-resolve any stale crash incidents from older sessions
        resolve("process.crash", healed=True, note="Sesi sebelumnya berakhir bersih")
        resolve("process.fatal", healed=True, note="Sesi sebelumnya berakhir bersih")
    state = {
        "running": True,
        "clean_exit": False,
        "pid": os.getpid(),
        "started_at": time.time(),
    }
    try:
        lf.parent.mkdir(parents=True, exist_ok=True)
        storage.save_json(lf, state, mode=storage.PRIVATE)
    except OSError:
        pass
    return crash_info


def mark_clean_shutdown(lifecycle_file: Path | None = None):
    """Record graceful exit so the next boot knows there was no crash."""
    lf = lifecycle_file or LIFECYCLE_FILE
    flush()
    state = {
        "running": False,
        "clean_exit": True,
        "pid": os.getpid(),
        "stopped_at": time.time(),
    }
    try:
        lf.parent.mkdir(parents=True, exist_ok=True)
        storage.save_json(lf, state, mode=storage.PRIVATE)
    except OSError:
        pass


def last_crash() -> dict | None:
    with _lock:
        return dict(_last_crash) if _last_crash else None


def reset_for_tests():
    """Clear in-memory state cleanly for isolated unit tests."""
    global _loaded, _last_crash, _save_timer
    with _lock:
        _told.clear()
        _incidents.clear()
        _listeners.clear()
        _last_crash = None
        _loaded = False
        if _save_timer is not None:
            _save_timer.cancel()
            _save_timer = None
