"""
Digidaw Self-Health, Safe Self-Healing & Proactive Internal Diagnostics.

Gives Digidaw awareness of its own internal organs (Gemini, Ollama, Edge TTS, STT/Mic, D-Bus Notifications,
Acer Keyboard RGB, Hyprland Desktop, Gesture Engine, HUD, and structured `diag` incidents including
previous-session crash detection and repeated tool failures):

- Tier 1 (Silent Self-Healing): Safely auto-recovers transient faults (restarting a dead busctl listener,
  resetting TTS Edge circuit breaker, clearing stale keyboard_light state, re-probing Ollama) before
  bothering the user.
- Tier 2 (Context-Aware Proactive Alerts): Politely notifies the user in plain Indonesian only when an issue
  persists or matters (never while away, asleep, busy/fullscreen, DND, or mid-confirmation), with cooldowns
  and one-word ("ya") offers to heal or hand off to Antigravity.
- Tier 3 (Voice Diagnostics & Antigravity Repair): "cek kesehatan digidaw", "pulihkan digidaw", and
  "analisis masalah digidaw" (sends live diagnostics + recent logs to Antigravity CLI).
"""
from __future__ import annotations

import collections
import difflib
import os
import re
import shutil
import subprocess
import threading
import time

import config
import diag
import events

T = config.USER_TITLE

CHECK_INTERVAL_SEC = 60.0
CACHE_TTL_SEC = 18.0
WARN_COOLDOWN_SEC = 1800.0        # repeat the same non-critical alert at most every 30 min
CRIT_COOLDOWN_SEC = 900.0         # repeat a critical alert at most every 15 min
TOOL_FAIL_WINDOW_SEC = 300.0      # 2+ failures of the same tool in 5 min -> incident
REPEAT_STRUGGLE_WINDOW_SEC = 45.0 # 3+ near-identical failed commands in 45 s -> UX struggle incident

_lock = threading.Lock()
_cache: dict = {"at": 0.0, "data": None}
_announce_fn = None
_started = False
_crash_announced = False
_alerted_at: dict[str, float] = {}
_incident_alert_count: dict[str, int] = {}
_fail_streak: dict[str, int] = {}
MAX_TOOL_ALERTS_PER_SESSION = 2
_auto_healed_total = 0

_tool_failures: dict[str, collections.deque] = collections.defaultdict(lambda: collections.deque(maxlen=10))
_recent_struggles: collections.deque = collections.deque(maxlen=12)

_FAIL_REPLY_RE = re.compile(
    r"\b(?:gagal|tidak bisa|tak bisa|belum bisa|error|galat|kurang jelas|tidak ditemukan|"
    r"tidak terjangkau|tidak merespons|terputus|maaf)\b",
    re.IGNORECASE,
)


# ───────────────────────────── 1. ORGAN PROBES ─────────────────────────────

def _probe_gemini() -> dict:
    if getattr(config, "BRAIN_MODE", "hybrid") == "local":
        return {"id": "gemini", "name": "Gemini AI", "state": "off", "status": "Mode lokal",
                "detail": "BRAIN_MODE diatur ke lokal saja", "healable": False}
    if not getattr(config, "GEMINI_API_KEY", ""):
        return {"id": "gemini", "name": "Gemini AI", "state": "warn", "status": "API Key kosong",
                "detail": "Belum ada GEMINI_API_KEY; hanya mengandalkan otak lokal", "healable": False}
    try:
        import llm
        h = llm.health()
        st = str(h.get("state") or "ok")
        detail = str(h.get("detail") or "")
        model = str(h.get("model") or getattr(config, "PRIMARY_MODEL", "") or "Gemini")
        if st in ("error", "down", "offline", "quota", "network", "key", "request", "internal"):
            return {"id": "gemini", "name": "Gemini AI", "state": "down", "status": "Terganggu",
                    "detail": detail or f"Gangguan Gemini ({st})", "healable": False}
        if st in ("limited", "busy", "warn", "nokey"):
            return {"id": "gemini", "name": "Gemini AI", "state": "warn", "status": "Terbatas",
                    "detail": detail or "Gemini sedang sibuk atau mendekati batas kuota", "healable": False}
        return {"id": "gemini", "name": "Gemini AI", "state": "ok", "status": "Sehat",
                "detail": detail or model, "healable": False}
    except Exception as e:
        return {"id": "gemini", "name": "Gemini AI", "state": "warn", "status": "Tidak terbaca",
                "detail": str(e)[:120], "healable": False}


def _probe_ollama() -> dict:
    if config.BRAIN_MODE == "gemini":
        return {"id": "ollama", "name": "Otak Lokal (Ollama)", "state": "off", "status": "Tidak dipakai",
                "detail": "BRAIN_MODE diatur ke Gemini saja", "healable": False}
    try:
        import local_llm
        if getattr(local_llm, "vram_released", lambda: False)():
            return {"id": "ollama", "name": "Otak Lokal (Ollama)", "state": "ok", "status": "Istirahat (VRAM)",
                    "detail": "Sengaja diistirahatkan untuk menghemat VRAM", "healable": False}
        ok = bool(local_llm.available())
        if ok:
            return {"id": "ollama", "name": "Otak Lokal (Ollama)", "state": "ok", "status": "Aktif",
                    "detail": f"{config.LOCAL_MODEL} · mode {config.BRAIN_MODE}", "healable": False}
        reason = local_llm.status_reason() if hasattr(local_llm, "status_reason") else "Ollama tidak berjalan"
        return {"id": "ollama", "name": "Otak Lokal (Ollama)", "state": "warn", "status": "Tidak aktif",
                "detail": f"{reason} (sementara semua lewat Gemini)", "healable": True}
    except Exception as e:
        return {"id": "ollama", "name": "Otak Lokal (Ollama)", "state": "warn", "status": "Galat",
                "detail": str(e)[:120], "healable": True}


def _probe_tts() -> dict:
    try:
        import tts
        eng = getattr(tts, "tts_engine", None)
        if events.state.get("online") is False and config.TTS_ENGINE in ("edge", "gtts"):
            return {"id": "tts", "name": "Suara (TTS)", "state": "ok", "status": "Suara lokal",
                    "detail": "Piper" if tts.PIPER_MODEL.exists() else "Suara sistem", "healable": False}
        down_until = float(getattr(eng, "edge_down_until", 0.0) or 0.0) if eng else 0.0
        now = time.time()
        if config.TTS_ENGINE == "edge" and down_until > now:
            rem = int(down_until - now)
            return {"id": "tts", "name": "Suara (TTS)", "state": "warn", "status": "Cadangan (Piper)",
                    "detail": f"Edge TTS sedang jeda pemulihan ({rem} dtk)", "healable": True}
        # Only warn on active unrecovered fallback/stall spikes in the last 15 min (never nag all day over resolved morning blips)
        if eng is not None and hasattr(eng, "recent_tts_issues"):
            fb_recent, stall_recent = eng.recent_tts_issues(900.0)
            if config.TTS_ENGINE == "edge" and fb_recent >= 4:
                return {"id": "tts", "name": "Suara (TTS)", "state": "warn", "status": "Sering cadangan",
                        "detail": f"Edge jatuh ke suara cadangan {fb_recent}x dalam 15 menit terakhir", "healable": True}
            if stall_recent >= 5:
                return {"id": "tts", "name": "Suara (TTS)", "state": "warn", "status": "Tersendat",
                        "detail": f"Suara tersendat {stall_recent}x dalam 15 menit terakhir", "healable": True}
        label = "Edge Neural" if config.TTS_ENGINE == "edge" else str(config.TTS_ENGINE).upper()
        return {"id": "tts", "name": "Suara (TTS)", "state": "ok", "status": "Sehat",
                "detail": label, "healable": True}
    except Exception as e:
        return {"id": "tts", "name": "Suara (TTS)", "state": "down", "status": "Galat",
                "detail": str(e)[:120], "healable": True}


def _probe_stt() -> dict:
    def report(state, status, detail, *, healable=False):
        return {"id": "stt", "name": "Pendengaran (STT)", "state": state,
                "status": status, "detail": detail, "healable": healable}

    try:
        import stt
        if not events.state.get("voice_enabled"):
            if events.state.get("text_mode") or stt.is_mic_working():
                return report("off", "Mode teks", "Pengenalan suara dinonaktifkan")
            return report("down", "Mikrofon tidak aktif", "Mikrofon tidak terdeteksi oleh PipeWire/audio")
        if os.environ.get("SDL_AUDIODRIVER") != "dummy":
            import pc_control
            pct, muted = pc_control.get_mic_status()
            if muted:
                return report("off", "Mikrofon dibisukan",
                              f"Tekan {config.PUSH_TO_TALK_HOTKEY.upper()} atau tombol mikrofon di HUD untuk bicara.")
            if pct == 0:
                return report("off", "Volume mikrofon 0%", "Naikkan volume mikrofon jika ingin bicara.")
            if pc_control.mic_needs_restore(pct, muted):
                return report("warn", f"Mikrofon pelan ({pct}%)", f"Volume mikrofon hanya {pct}%", healable=True)
        if not stt.stt_engine.online:
            if stt.offline_available():
                events.set_voice_input(recognition="local")
                return report("ok", "Pengenalan lokal", "Whisper mengenali perintah tanpa internet")
            events.set_voice_input(recognition="unavailable")
            return report("warn", "Pengenalan suara offline tidak tersedia", "Perintah ketik tetap bisa digunakan")
        if config.STT_PRIVACY_MODE:
            import local_stt
            if stt.stt_engine.gate_failed or not local_stt.available(local_stt.GATE_MODEL):
                events.set_voice_input(recognition="manual")
                return report("warn", "Pemeriksaan panggilan belum siap",
                              "Gunakan tombol mikrofon atau ketik perintah sampai Whisper tersedia.")
        events.set_voice_input(recognition="online")
        detector = "WebRTC VAD" if stt.stt_engine.mode == "vad" else "Ambang energi"
        return report("ok", "Mendengarkan", detector)
    except Exception as e:
        return report("warn", "Tidak terbaca", str(e)[:120])


def _probe_notifications() -> dict:
    try:
        import notifications
        if not shutil.which("busctl"):
            return {"id": "notifications", "name": "Notifikasi D-Bus", "state": "off", "status": "Tidak tersedia",
                    "detail": "busctl tidak terpasang", "healable": False}
        started = bool(getattr(notifications, "_started", False))
        proc = getattr(notifications, "_proc", None)
        if started and (proc is None or proc.poll() is not None):
            return {"id": "notifications", "name": "Notifikasi D-Bus", "state": "warn", "status": "Listener berhenti",
                    "detail": "Proses monitor busctl berhenti; bisa dipulihkan otomatis", "healable": True}
        if not started:
            return {"id": "notifications", "name": "Notifikasi D-Bus", "state": "ok", "status": "Siaga",
                    "detail": "Belum dimulai di sesi ini", "healable": True}
        return {"id": "notifications", "name": "Notifikasi D-Bus", "state": "ok", "status": "Aktif",
                "detail": "Memantau pesan masuk real-time", "healable": True}
    except Exception as e:
        return {"id": "notifications", "name": "Notifikasi D-Bus", "state": "warn", "status": "Galat",
                "detail": str(e)[:120], "healable": True}


def _probe_keyboard_light() -> dict:
    try:
        import keyboard_light
        kb_dir = keyboard_light.KB_DIR
        if not kb_dir.exists():
            return {"id": "keyboard_light", "name": "Lampu Keyboard", "state": "off", "status": "Tidak ada perangkat",
                    "detail": "Driver acer-wmi four_zoned_kb tidak ditemukan", "healable": False}
        if keyboard_light.available():
            return {"id": "keyboard_light", "name": "Lampu Keyboard", "state": "ok", "status": "Siap (RGB)",
                    "detail": "Akses tulis acer-wmi normal", "healable": True}
        if os.environ.get("SDL_AUDIODRIVER") == "dummy":
            return {"id": "keyboard_light", "name": "Lampu Keyboard", "state": "ok", "status": "Mode uji",
                    "detail": "Hardware asli dilewati saat pengujian", "healable": False}
        return {"id": "keyboard_light", "name": "Lampu Keyboard", "state": "warn", "status": "Izin terkunci",
                "detail": "File sysfs acer-wmi tidak bisa ditulis (cek aturan udev 90-digidaw-keyboard-light.rules)",
                "healable": False}
    except Exception as e:
        return {"id": "keyboard_light", "name": "Lampu Keyboard", "state": "warn", "status": "Galat",
                "detail": str(e)[:120], "healable": False}


def _probe_desktop() -> dict:
    try:
        import linux_desktop as ld
        if not ld.hyprland():
            return {"id": "desktop", "name": "Desktop (Hyprland)", "state": "off", "status": "Non-Hyprland",
                    "detail": "Tidak berjalan di sesi Hyprland", "healable": False}
        ok = ld._hypr_json("activeworkspace") is not None
        if ok:
            return {"id": "desktop", "name": "Desktop (Hyprland)", "state": "ok", "status": "Terhubung",
                    "detail": "hyprctl merespons normal", "healable": False}
        return {"id": "desktop", "name": "Desktop (Hyprland)", "state": "down", "status": "Tidak merespons",
                "detail": "hyprctl gagal membaca workspace aktif", "healable": False}
    except Exception as e:
        return {"id": "desktop", "name": "Desktop (Hyprland)", "state": "warn", "status": "Galat",
                "detail": str(e)[:120], "healable": False}


def _probe_gesture() -> dict:
    try:
        import gesture_mouse
        st = gesture_mouse.status()
        err = str(st.get("error") or "").strip()
        if err:
            return {"id": "gesture", "name": "Mode Gestur", "state": "warn", "status": "Bermasalah",
                    "detail": err[:140], "healable": False}
        if st.get("active"):
            return {"id": "gesture", "name": "Mode Gestur", "state": "ok", "status": "Aktif",
                    "detail": f"{st.get('fps', 0)} FPS · mode {st.get('mode', 'absolute')}", "healable": False}
        return {"id": "gesture", "name": "Mode Gestur", "state": "ok", "status": "Siaga",
                "detail": "Kamera mati saat tidak dipakai", "healable": False}
    except Exception as e:
        return {"id": "gesture", "name": "Mode Gestur", "state": "warn", "status": "Galat",
                "detail": str(e)[:120], "healable": False}


def _probe_hud() -> dict:
    if not config.HUD_ENABLED:
        return {"id": "hud", "name": "Holographic HUD", "state": "off", "status": "Nonaktif",
                "detail": "HUD_ENABLED=False", "healable": False}
    try:
        import hud_server
        if getattr(hud_server, "_server", None) is not None:
            return {"id": "hud", "name": "Holographic HUD", "state": "ok", "status": "Aktif",
                    "detail": hud_server.url(), "healable": False}
        return {"id": "hud", "name": "Holographic HUD", "state": "warn", "status": "Belum berjalan",
                "detail": f"Server port {config.HUD_PORT} belum aktif", "healable": False}
    except Exception as e:
        return {"id": "hud", "name": "Holographic HUD", "state": "warn", "status": "Galat",
                "detail": str(e)[:120], "healable": False}


_PROBES = (
    _probe_gemini,
    _probe_ollama,
    _probe_tts,
    _probe_stt,
    _probe_notifications,
    _probe_keyboard_light,
    _probe_desktop,
    _probe_gesture,
    _probe_hud,
)


def probe_all(force: bool = False) -> dict:
    """Return full structured health snapshot (cached briefly unless force=True)."""
    now = time.time()
    with _lock:
        if not force and _cache["data"] is not None and (now - _cache["at"]) < CACHE_TTL_SEC:
            return dict(_cache["data"])

    subsystems = []
    for fn in _PROBES:
        try:
            subsystems.append(fn())
        except Exception as e:
            subsystems.append({"id": fn.__name__.removeprefix("_probe_"), "name": fn.__name__,
                               "state": "warn", "status": "Galat probe", "detail": str(e)[:100], "healable": False})

    incidents = diag.recent(limit=20, active_only=False)
    active_incidents = [i for i in incidents if not i.get("resolved")]
    ic = diag.counts()
    crash = diag.last_crash()

    down_subs = [s for s in subsystems if s["state"] == "down"]
    warn_subs = [s for s in subsystems if s["state"] == "warn"]

    score = 100
    score -= len(down_subs) * 25
    score -= len(warn_subs) * 10
    score -= ic["critical"] * 20
    score -= min(ic["warning"], 5) * 4
    score = max(0, min(100, score))

    if down_subs or ic["critical"] > 0:
        overall = "critical"
    elif warn_subs or ic["warning"] > 0:
        overall = "degraded"
    else:
        overall = "healthy"

    issues_short = []
    if crash and any(i.get("key") == "process.crash" and not i.get("resolved") for i in active_incidents):
        issues_short.append(crash.get("summary") or "Crash pada sesi sebelumnya")
    for s in down_subs + warn_subs:
        issues_short.append(f"{s['name']}: {s['status']}")
    for inc in active_incidents:
        if inc.get("key") == "process.crash":
            continue
        if inc.get("subsystem") in ("tools", "ux", "core") or inc.get("severity") == "critical":
            issues_short.append(inc.get("what", ""))

    if overall == "healthy":
        summary = "Semua organ internal Digidaw berjalan sehat tanpa gangguan."
    else:
        uniq = list(dict.fromkeys(x for x in issues_short if x))[:3]
        summary = "; ".join(uniq) if uniq else "Ada gangguan ringan pada modul internal Digidaw."

    data = {
        "overall": overall,
        "score": score,
        "summary": summary,
        "subsystems": subsystems,
        "incidents": incidents[:12],
        "active_count": len(active_incidents),
        "issue_count": len(down_subs) + len(warn_subs) + len(active_incidents),
        "counts": ic,
        "last_crash": crash,
        "auto_healed": _auto_healed_total,
        "updated_at": now,
    }
    with _lock:
        _cache["at"] = now
        _cache["data"] = data
    return dict(data)


def snapshot(force: bool = False) -> dict:
    return probe_all(force=force)


def emit_hud(force: bool = False):
    try:
        events.emit("self_health", **probe_all(force=force))
    except Exception:
        pass


# ───────────────────────────── 2. COMMAND FAILURE & STRUGGLE TRACKING ─────────────────────────────

def _norm_cmd(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", (text or "").lower())).strip()


_USER_MISS_RE = re.compile(
    r"\b(?:tidak ditemukan|tidak ada|belum ada|tidak dikenal|bukan nama|sudah kosong|masih kosong|"
    r"tidak valid|melebihi|belum terpasang|belum diatur|tidak tersedia|tidak cocok|sudah terbaru|sudah aktif|sudah mati)\b",
    re.IGNORECASE,
)


def note_command_outcome(text: str, calls: list[tuple], reply: str):
    """Inspect each completed user turn for repeated tool failures or repeated failed user commands."""
    now = time.time()
    norm = _norm_cmd(text)
    reply_txt = str(reply or "")
    failed_turn = bool(_FAIL_REPLY_RE.search(reply_txt))

    # 1. Track repeated INTERNAL failures of the same tool (skip normal user-input misses like "'selfie' tidak ditemukan")
    for entry in (calls or []):
        try:
            tool_name = str(entry[0] or "")
            tool_out = str(entry[2] if len(entry) >= 3 else "")
        except Exception:
            continue
        if not tool_name or tool_name in ("check_digidaw_health", "heal_digidaw", "diagnose_digidaw_with_antigravity"):
            continue
        if _FAIL_REPLY_RE.search(tool_out) and not _USER_MISS_RE.search(tool_out):
            q = _tool_failures[tool_name]
            q.append(now)
            recent_fails = [t for t in q if now - t <= TOOL_FAIL_WINDOW_SEC]
            if len(recent_fails) >= 2:
                diag.record(
                    f"tool.{tool_name}",
                    f"Fitur {tool_name} gagal {len(recent_fails)} kali beruntun",
                    severity="warning",
                    subsystem="tools",
                    detail=tool_out[:180],
                    recoverable=False,
                )
        elif not _USER_MISS_RE.search(tool_out):
            # Tool succeeded cleanly -> clear its failure streak & resolve any active warning
            _tool_failures.pop(tool_name, None)
            diag.resolve(f"tool.{tool_name}", healed=True, note="Berhasil dijalankan kembali")

    # 2. Track user repeating the same failed / misunderstood phrase >= 3 times within 45 s
    if norm and len(norm) >= 3:
        with _lock:
            _recent_struggles.append((now, norm, failed_turn, reply_txt[:120]))
            recent_items = [(t, c, f, r) for (t, c, f, r) in _recent_struggles if now - t <= REPEAT_STRUGGLE_WINDOW_SEC]
        if failed_turn:
            matches = [
                (t, c, r) for (t, c, f, r) in recent_items
                if f and (c == norm or difflib.SequenceMatcher(None, c, norm).ratio() >= 0.82)
            ]
            if len(matches) >= 3:
                diag.record(
                    "ux.repeat_struggle",
                    f"Perintah '{text.strip()[:55]}' diulang {len(matches)}x namun belum berhasil",
                    severity="warning",
                    subsystem="ux",
                    detail=reply_txt[:180],
                    recoverable=False,
                )
        else:
            # A successful command resolves any earlier repeat-struggle alert cleanly
            diag.resolve("ux.repeat_struggle", healed=True, note="Perintah berikutnya berhasil dijalankan")


# ───────────────────────────── 3. TIER 1 — SAFE SELF-HEALING ─────────────────────────────

def _heal_notifications() -> tuple[bool, str]:
    try:
        import notifications
        if not shutil.which("busctl"):
            return False, "busctl tidak terpasang"
        proc = getattr(notifications, "_proc", None)
        if getattr(notifications, "_started", False) and proc is not None and proc.poll() is None:
            return False, "sudah aktif"
        ok = notifications.restart() if hasattr(notifications, "restart") else False
        if ok:
            diag.resolve("notifications", healed=True, note="Listener notifikasi D-Bus dimulai ulang")
            return True, "listener notifikasi D-Bus dimulai ulang"
        return False, "busctl gagal menyala kembali"
    except Exception as e:
        return False, str(e)[:100]


def _heal_tts() -> tuple[bool, str]:
    try:
        import tts
        if config.TTS_ENGINE != "edge":
            return False, f"mode {config.TTS_ENGINE} tidak perlu reset Edge"
        if events.state.get("online") is False:
            return False, "suara lokal tetap digunakan selama offline"
        eng = getattr(tts, "tts_engine", None)
        if eng is None:
            return False, "mesin TTS belum aktif"
        did = False
        has_recent = hasattr(eng, "recent_tts_issues") and eng.recent_tts_issues(900.0) != (0, 0)
        if float(getattr(eng, "edge_down_until", 0.0) or 0.0) > time.time() or has_recent:
            eng.edge_down_until = 0.0
            if hasattr(eng, "reset_health_window"):
                eng.reset_health_window()
            elif hasattr(eng, "link") and hasattr(eng.link, "prewarm"):
                eng.link.prewarm()
            did = True
        elif hasattr(eng, "link") and hasattr(eng.link, "is_warm") and not eng.link.is_warm():
            eng.link.prewarm()
            did = True
        if did:
            diag.resolve("tts", healed=True, note="Koneksi Edge TTS di-reset dan dipanaskan ulang")
            return True, "koneksi Edge TTS disegarkan"
        return False, "TTS sudah normal"
    except Exception as e:
        return False, str(e)[:100]


def _heal_ollama() -> tuple[bool, str]:
    if config.BRAIN_MODE == "gemini":
        return False, "mode Gemini saja"
    try:
        import local_llm
        if local_llm.available(refresh=True):
            diag.resolve("ollama", healed=True, note="Ollama terhubung kembali")
            return True, "Ollama terhubung kembali"
        # Try non-root user systemd service if installed (never invokes sudo)
        if shutil.which("systemctl"):
            chk = subprocess.run(["systemctl", "--user", "cat", "ollama.service"],
                                 capture_output=True, text=True, timeout=2)
            if chk.returncode == 0:
                subprocess.run(["systemctl", "--user", "start", "ollama.service"],
                               capture_output=True, text=True, timeout=6)
                time.sleep(0.6)
                if local_llm.available(refresh=True):
                    diag.resolve("ollama", healed=True, note="Layanan user ollama.service dinyalakan")
                    return True, "layanan Ollama berhasil dinyalakan"
        return False, "Ollama masih mati (jalankan `sudo systemctl start ollama` atau `ollama serve`)"
    except Exception as e:
        return False, str(e)[:100]


def _heal_keyboard_light() -> tuple[bool, str]:
    try:
        import keyboard_light
        if not keyboard_light.available():
            return False, "izin tulis perangkat belum tersedia"
        if keyboard_light.STATE_FILE.exists() and not keyboard_light._is_off(*keyboard_light._read()):
            keyboard_light.clear_saved()
            diag.resolve("keyboard_light", healed=True, note="State lampu keyboard stale dibersihkan")
            return True, "state lampu keyboard yang nyangkut dibersihkan"
        return False, "lampu keyboard sudah normal"
    except Exception as e:
        return False, str(e)[:100]


def _heal_stt() -> tuple[bool, str]:
    try:
        import pc_control
        if not events.state.get("voice_enabled"):
            return False, "pengenalan suara tidak aktif"
        # The mic may have been muted since the last probe. Only re-check gain here.
        restored, old_pct = pc_control.ensure_mic_level()
        if restored:
            note = f"volume mikrofon dinaikkan dari {old_pct}% ke {pc_control.MIC_RESTORE_PCT}%"
            diag.resolve("stt", healed=True, note=note)
            return True, note
        return False, "pengaturan mikrofon tidak diubah"
    except Exception as e:
        return False, str(e)[:100]


def attempt_heal(target: str = "all") -> dict:
    """Run safe, non-destructive self-healing steps on one subsystem or all degraded healable organs."""
    global _auto_healed_total
    key = (target or "all").strip().lower()
    healers = {
        "notifications": _heal_notifications,
        "tts": _heal_tts,
        "stt": _heal_stt,
        "ollama": _heal_ollama,
        "keyboard_light": _heal_keyboard_light,
    }
    snap = probe_all(force=True)
    if key == "all":
        targets = [s["id"] for s in snap["subsystems"]
                   if s["state"] in ("warn", "down") and s.get("healable") and s["id"] in healers]
        # Always include keyboard_light stale check silently if available
        if "keyboard_light" not in targets:
            targets.append("keyboard_light")
    elif key in healers:
        targets = [key]
    else:
        return {"ok": False, "healed": [], "remaining": [], "message": f"Target pemulihan '{target}' tidak dikenal.", "health": snap}

    healed: list[str] = []
    remaining: list[str] = []
    for t in targets:
        ok, desc = healers[t]()
        if ok:
            healed.append(desc)
        elif key != "all" or any(s["id"] == t and s["state"] in ("warn", "down") for s in snap["subsystems"]):
            remaining.append(f"{t}: {desc}")

    if healed:
        with _lock:
            _auto_healed_total += len(healed)
    fresh = probe_all(force=True)
    # Auto-resolve incidents for subsystems that are now healthy
    for s in fresh["subsystems"]:
        if s["state"] == "ok":
            diag.resolve(s["id"], healed=bool(healed))
        elif key == "all" and s["state"] in ("warn", "down") and s["id"] not in targets:
            # A missing key or model still needs attention even without an automatic repair.
            remaining.append(f"{s['name']}: {s['status']}")
    emit_hud(force=True)

    if healed and not remaining:
        msg = f"Sudah saya pulihkan, {T}: " + ", ".join(healed) + "."
    elif healed and remaining:
        msg = f"Sebagian berhasil saya pulihkan ({', '.join(healed)}), tapi masih ada yang perlu perhatian: {'; '.join(remaining)}."
    elif remaining:
        msg = f"Belum bisa saya pulihkan otomatis, {T}: {'; '.join(remaining)}."
    else:
        msg = f"Semua organ Digidaw sudah dalam kondisi sehat, {T}, tidak ada yang perlu dipulihkan."
    return {"ok": bool(healed) or not remaining, "healed": healed, "remaining": remaining, "message": msg, "health": fresh}


# ───────────────────────────── 4. TIER 2 — POLITE PROACTIVE ALERTS ─────────────────────────────

def _can_speak_proactively() -> bool:
    try:
        import safety
        if safety.has_pending():
            return False
    except Exception:
        return False
    try:
        import core
        import notifications
        import presence
        import sleep_assistant
        active = core.get_active()
        if active and (getattr(active, "_boot_dormant", False) or active.is_paused()):
            return False
        if presence.is_away() or presence.busy_reason() or sleep_assistant.asleep() or notifications._do_not_disturb():
            return False
    except Exception:
        pass
    return True


def _cooldown_ok(key: str, severity: str) -> bool:
    cd = CRIT_COOLDOWN_SEC if severity == "critical" else WARN_COOLDOWN_SEC
    return (time.time() - _alerted_at.get(key, 0.0)) >= cd


def check_and_notify(announce=None, *, allow_heal: bool = True) -> list[str]:
    """Periodic self-health tick: auto-heals silently first, then politely speaks only if an issue persists."""
    global _crash_announced
    ann = announce or _announce_fn
    snap = probe_all(force=True)
    spoken: list[str] = []

    # 1. Try silent Tier-1 healing for transient recoverable subsystems before considering alerting
    if allow_heal:
        for s in snap["subsystems"]:
            if s["id"] in ("notifications", "tts", "stt") and s["state"] in ("warn", "down") and s.get("healable"):
                res = attempt_heal(s["id"])
                if res["healed"]:
                    snap = res["health"]

    emit_hud(force=False)
    if ann is None or not config.PROACTIVE_ALERTS or not _can_speak_proactively():
        return spoken

    import persona
    import safety

    # 2. Previous-session crash notification (once per boot, with 1-word Antigravity handoff!)
    crash = snap.get("last_crash")
    if crash and not _crash_announced:
        reason = crash.get("summary") or "berhenti mendadak"
        msg = persona._pronouns(
            f"{T}, sebelumnya saya sempat mati mendadak ({reason}). "
            f"Catatannya sudah saya simpan. Mau saya kirim ke Antigravity untuk dianalisis?"
        )
        safety.guard(
            "mengirim catatan crash Digidaw ke Antigravity",
            diagnose_digidaw_with_antigravity,
            always=True,
            proactive_offer=True,
            asking=msg,
            on_cancel=lambda: persona._pronouns(f"Baik, {T}. Bilang 'cek kesehatan Digidaw' kapan saja kalau mau lihat rinciannya."),
        )
        if ann(msg, "warning", listen=config.FOLLOWUP_SECONDS, push=True):
            _crash_announced = True
            _alerted_at["process.crash"] = time.time()
            spoken.append(msg)
            return spoken
        safety.cancel()

    # 3. Persistent subsystem degradation (must fail >= 2 consecutive checks so brief blips never spam)
    active_ids = set()
    for s in snap["subsystems"]:
        sid, st = s["id"], s["state"]
        if st in ("down", "warn"):
            active_ids.add(sid)
            _fail_streak[sid] = _fail_streak.get(sid, 0) + 1
        else:
            _fail_streak.pop(sid, None)

    for s in snap["subsystems"]:
        sid, st = s["id"], s["state"]
        if st not in ("down", "warn"):
            continue
        need_streak = 1 if st == "down" else 2
        if _fail_streak.get(sid, 0) < need_streak:
            continue
        sev = "critical" if st == "down" else "warning"
        alert_key = f"sub.{sid}"
        if not _cooldown_ok(alert_key, sev):
            continue

        if sid == "ollama":
            msg = persona._pronouns(
                f"{T}, otak lokal Ollama sedang tidak aktif, jadi sementara semua saya proses lewat Gemini. "
                f"Mau saya coba nyalakan lagi?"
            )
            safety.guard(
                "menyalakan ulang Ollama",
                lambda: heal_digidaw("ollama"),
                always=True,
                proactive_offer=True,
                asking=msg,
                on_cancel=lambda: persona._pronouns(f"Baik, {T}, sementara saya lanjut lewat Gemini dulu."),
            )
            if ann(msg, "warning", listen=config.FOLLOWUP_SECONDS, push=False):
                _alerted_at[alert_key] = time.time()
                spoken.append(msg)
                return spoken
            safety.cancel()
        else:
            msg = persona._pronouns(
                f"{T}, ada gangguan pada {s['name']}: {s['detail'] or s['status']}. "
                f"Bilang 'cek kesehatan Digidaw' atau 'pulihkan Digidaw' kalau mau saya periksa."
            )
            if ann(msg, "warning" if st == "warn" else "error", push=st == "down"):
                _alerted_at[alert_key] = time.time()
                spoken.append(msg)
                return spoken

    # 4. Repeated tool failure / UX struggle incidents from diag
    for inc in snap.get("incidents", []):
        if inc.get("resolved") or inc.get("key") == "process.crash":
            continue
        key = str(inc.get("key") or "")
        sev = str(inc.get("severity") or "warning")
        if key.startswith(("tool.", "ux.")) and _cooldown_ok(key, sev) and _incident_alert_count.get(key, 0) < MAX_TOOL_ALERTS_PER_SESSION:
            msg = persona._pronouns(
                f"{T}, saya mendeteksi masalah internal: {inc['what']}. "
                f"Mau saya serahkan ke Antigravity untuk dianalisis?"
            )
            safety.guard(
                "mengirim catatan error Digidaw ke Antigravity",
                diagnose_digidaw_with_antigravity,
                always=True,
                proactive_offer=True,
                asking=msg,
                on_cancel=lambda: persona._pronouns(f"Baik, {T}, catatannya tetap saya simpan."),
            )
            if ann(msg, "warning", listen=config.FOLLOWUP_SECONDS, push=False):
                _alerted_at[key] = time.time()
                _incident_alert_count[key] = _incident_alert_count.get(key, 0) + 1
                spoken.append(msg)
                return spoken
            safety.cancel()

    return spoken


def _on_diag_incident(incident: dict, is_new: bool):
    """Invalidate cache and push fresh status to the HUD whenever diag records a new incident."""
    with _lock:
        _cache["at"] = 0.0
    if is_new and events.has_subscribers():
        threading.Thread(target=emit_hud, kwargs={"force": True}, daemon=True, name="health-hud-push").start()


def start(announce):
    """Register diag listener and start periodic self-health monitoring via scheduler."""
    global _announce_fn, _started
    _announce_fn = announce
    if _started:
        return
    _started = True
    diag.on_incident(_on_diag_incident)
    try:
        import scheduler
        # Check for a previous-session crash once boot has settled (18 s)
        scheduler.once("digidaw-crash-report", 18.0, lambda: check_and_notify(announce), async_io=True)
        scheduler.every("digidaw-self-health", CHECK_INTERVAL_SEC, lambda: check_and_notify(announce), async_io=True, lane="fast")
    except Exception as e:
        diag.warn_once("self_health.start", "pemantau kesehatan internal tidak bisa dijadwalkan", e)


# ───────────────────────────── 5. TIER 3 — VOICE SKILLS (AI_TOOLS) ─────────────────────────────

def check_digidaw_health() -> str:
    """Check Digidaw's own internal health (Gemini, Ollama, TTS, STT, D-Bus notifications, keyboard RGB,
    Hyprland desktop, gesture engine, HUD, and recent errors/crashes). Use for 'cek kesehatan digidaw',
    'kamu baik-baik aja', 'kamu ada masalah apa', 'kenapa tadi error'."""
    import persona
    snap = probe_all(force=True)
    emit_hud(force=False)
    subs = snap["subsystems"]
    bad = [s for s in subs if s["state"] in ("down", "warn")]
    active_inc = [i for i in snap["incidents"] if not i.get("resolved")]

    if not bad and not active_inc:
        return persona._pronouns(
            f"Saya dalam kondisi sehat, {T} (skor {snap['score']}/100). "
            f"Suara, pendengaran, AI, notifikasi, dan kontrol desktop semuanya normal."
        )

    parts = [f"Kesehatan internal saya saat ini {snap['score']}/100, {T}."]
    if bad:
        desc = ", ".join(f"{s['name']} ({s['status']})" for s in bad[:4])
        parts.append(f"Yang sedang terganggu: {desc}.")
    if active_inc:
        top = active_inc[0]
        extra = f" dan {len(active_inc) - 1} catatan lainnya" if len(active_inc) > 1 else ""
        parts.append(f"Catatan error terakhir: {top['what']}{extra}.")
    healable = any(s.get("healable") for s in bad)
    if healable:
        parts.append("Ucapkan 'pulihkan Digidaw' kalau mau saya coba perbaiki otomatis, atau 'analisis masalah Digidaw' untuk minta bantuan Antigravity.")
    else:
        parts.append("Ucapkan 'analisis masalah Digidaw' kalau mau saya kirim log error ini ke Antigravity.")
    return persona._pronouns(" ".join(parts))


def heal_digidaw(target: str = "all") -> str:
    """Attempt safe automatic self-healing of Digidaw's internal modules (notifications, TTS, Ollama,
    keyboard light state). Use for 'pulihkan digidaw', 'perbaiki masalah digidaw', 'sembuhkan digidaw'."""
    import persona
    res = attempt_heal(target)
    return persona._pronouns(res["message"])


def diagnose_digidaw_with_antigravity() -> str:
    """Send Digidaw's own internal health snapshot, recent diag incidents, crash trace, and log tail to
    Antigravity CLI (agy) for deep root-cause diagnosis. Use for 'analisis masalah digidaw',
    'kirim error digidaw ke antigravity', 'minta antigravity perbaiki digidaw'."""
    import antigravity_analysis
    snap = snapshot(force=True)
    reply = antigravity_analysis.analisis_digidaw(snap)
    if "saya kirim" in reply.lower():
        diag.resolve("process.crash", note="Dikirim ke Antigravity untuk dianalisis")
        diag.resolve("ux.repeat_struggle", note="Dikirim ke Antigravity untuk dianalisis")
        # Pause proactive re-nagging for active tool.* incidents already handed to Antigravity
        now = time.time()
        for inc in snap.get("incidents", []):
            k = str(inc.get("key") or "")
            if k.startswith("tool.") and not inc.get("resolved"):
                _alerted_at[k] = now + 6 * 3600
        emit_hud(force=True)
    return reply


def reset_for_tests():
    """Clear in-memory caches/streaks cleanly for isolated unit tests."""
    global _announce_fn, _started, _crash_announced, _auto_healed_total
    with _lock:
        _cache.update(at=0.0, data=None)
        _announce_fn = None
        _started = False
        _crash_announced = False
        _alerted_at.clear()
        _incident_alert_count.clear()
        _fail_streak.clear()
        _auto_healed_total = 0
        _tool_failures.clear()
        _recent_struggles.clear()


AI_TOOLS = [check_digidaw_health, heal_digidaw, diagnose_digidaw_with_antigravity]
