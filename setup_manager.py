"""
Unified setup & credential manager for Digidaw (used by both HUD Setup Cepat and CLI setup_wizard.py).

Keeps all sensitive keys in .env (chmod 0600, never echoed in full to the HUD) and all user preferences
in settings.json via settings.py. Provides live readiness checks, Gemini API key validation, Ollama model
discovery, Google Calendar OAuth upload, and Bardi/Tuya smart lamp configuration.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import urllib.request
from pathlib import Path

import config
import oscompat
import settings
import storage

SETUP_LINKS = {
    "gemini_apikey": "https://aistudio.google.com/apikey",
    "ollama": "https://ollama.com/download",
    "gcal_console": "https://console.cloud.google.com/apis/credentials",
    "gcal_api": "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com",
}

_ENV_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{1,96}$")
_TUYA_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_IP_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")


# ───────────────────────────── .env helpers ─────────────────────────────

def mask_secret(value: str) -> str:
    """Return a non-reversible masked preview (e.g. 'AIza••••wxyz') for UI display."""
    s = (value or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "•" * max(4, len(s))
    return f"{s[:4]}••••{s[-4:]}"


def parse_api_keys(raw: str) -> list[str]:
    """Split one or more API keys separated by comma, semicolon, whitespace, or newlines."""
    keys: list[str] = []
    for item in re.split(r"[\s,;]+", raw or ""):
        k = item.strip().strip('"').strip("'")
        if k and k not in keys:
            keys.append(k)
    return keys


def _write_env_lines(lines: list[str], env_path: Path | None = None):
    path = env_path or config.ENV_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(lines).rstrip("\n") + "\n"
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def set_env_var(name: str, value: str, *, also_remove: tuple[str, ...] = (), env_path: Path | None = None):
    """Atomically set (or delete if empty) an entry in .env with 0600 permissions and update os.environ."""
    key_name = (name or "").strip()
    if not _ENV_KEY_RE.fullmatch(key_name):
        raise ValueError(f"Nama variabel .env tidak valid: {key_name}")
    val = (value or "").replace("\r", " ").replace("\n", " ").strip()
    path = env_path or config.ENV_FILE
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    drop = {key_name, *also_remove}
    kept = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            existing = stripped.split("=", 1)[0].strip()
            if existing in drop:
                continue
        kept.append(line)
    if val:
        kept.append(f"{key_name}={val}")
        os.environ[key_name] = val
        oscompat.OWN_ENV.add(key_name)
    else:
        os.environ.pop(key_name, None)
        oscompat.OWN_ENV.discard(key_name)
    _write_env_lines(kept, env_path=path)


def save_gemini_keys(raw: str, *, mode: str = "replace") -> dict:
    """Save, append, or clear GEMINI_API_KEY in .env and reconnect llm clients live.
    mode: 'replace' | 'append' | 'clear'
    """
    existing = parse_api_keys(config.GEMINI_API_KEY)
    incoming = parse_api_keys(raw)
    if mode == "clear":
        final: list[str] = []
    elif mode == "append":
        if not incoming:
            raise ValueError("Masukkan minimal satu API key untuk ditambahkan.")
        final = list(existing)
        for k in incoming:
            if k not in final:
                final.append(k)
    else:
        final = incoming
    joined = ",".join(final)
    set_env_var("GEMINI_API_KEY", joined, also_remove=("GOOGLE_API_KEY",))
    config.GEMINI_API_KEY = joined
    import llm
    llm.reset_keys()
    return {
        "ok": True,
        "configured": bool(final),
        "count": len(final),
        "masked": [mask_secret(k) for k in final],
    }


# ───────────────────────────── Live probes ─────────────────────────────

def test_gemini_key(raw_key: str = "") -> dict:
    """Validate a Gemini API key (or the first configured key) with a tiny live call."""
    keys = parse_api_keys(raw_key) if (raw_key or "").strip() else parse_api_keys(config.GEMINI_API_KEY)
    if not keys:
        return {
            "ok": False,
            "kind": "missing",
            "message": "Belum ada Gemini API key. Buat gratis di Google AI Studio lalu tempel di sini.",
        }
    key = keys[0]
    model = config.FALLBACK_MODELS[0] if config.FALLBACK_MODELS else config.PRIMARY_MODEL
    started = time.perf_counter()
    try:
        import httpx
        from google import genai
        from google.genai import types
        import llm

        client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(timeout=12_000, client_args={"limits": httpx.Limits(max_connections=4)}),
        )
        cfg = types.GenerateContentConfig(max_output_tokens=8, temperature=0.0)
        client.models.generate_content(model=model, contents="Balas satu kata: ok", config=cfg)
        ms = int((time.perf_counter() - started) * 1000)
        extra = f" ({len(keys)} key siap rotasi)" if len(keys) > 1 else ""
        return {
            "ok": True,
            "kind": "ok",
            "model": model,
            "ms": ms,
            "count": len(keys),
            "message": f"API key valid! Terhubung ke {model} dalam {ms} ms{extra}.",
        }
    except Exception as e:
        import llm
        kind = llm.classify(e)
        ms = int((time.perf_counter() - started) * 1000)
        if kind == "quota":
            return {
                "ok": True,
                "kind": "quota",
                "model": model,
                "ms": ms,
                "count": len(keys),
                "message": "API key dikenali Google, tetapi kuota menit/hari model ini sedang penuh. Coba lagi sebentar lagi.",
            }
        if kind == "busy":
            return {
                "ok": True,
                "kind": "busy",
                "model": model,
                "ms": ms,
                "count": len(keys),
                "message": "API key diterima, namun server Google sedang sibuk sementara.",
            }
        hints = {
            "key": "API key ditolak Google. Pastikan salinan lengkap tanpa spasi ekstra dan masih aktif di AI Studio.",
            "network": "Tidak bisa menghubungi Google. Periksa koneksi internet Anda.",
        }
        return {
            "ok": False,
            "kind": kind,
            "ms": ms,
            "message": hints.get(kind, f"Gagal menguji key: {str(e)[:140]}"),
        }


def ollama_status(timeout: float = 1.5) -> dict:
    """Return Ollama installation state, running status, and installed model names."""
    installed = bool(shutil.which("ollama"))
    url = (config.OLLAMA_URL or "http://127.0.0.1:11434").rstrip("/")
    models: list[str] = []
    running = False
    error = ""
    try:
        req = urllib.request.Request(f"{url}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                running = True
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                for item in payload.get("models") or []:
                    name = str(item.get("name") or "").strip()
                    if name and name not in models:
                        models.append(name)
    except Exception as e:
        error = str(e)[:120]
    chosen = (config.LOCAL_MODEL or "").strip()
    model_ready = bool(running and chosen and any(m == chosen or m.startswith(chosen + ":") or chosen.split(":")[0] == m.split(":")[0] for m in models))
    return {
        "installed": installed,
        "running": running,
        "url": url,
        "model": chosen,
        "model_ready": model_ready,
        "models": models,
        "error": "" if running else error,
    }


def _whisper_ready() -> bool:
    try:
        import local_stt
        return all((local_stt.model_path(s) / "model.bin").exists() for s in (local_stt.GATE_MODEL, local_stt.OFFLINE_MODEL))
    except Exception:
        return False


def _piper_ready() -> bool:
    try:
        piper_dir = config.BASE_DIR / "models" / "piper"
        if any(piper_dir.glob("*.onnx")):
            return True
    except OSError:
        pass
    return False


def _mic_info() -> dict:
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return {"ok": True, "count": 1, "active": "dummy"}
    try:
        import stt
        eng = getattr(stt, "stt_engine", None)
        if eng and getattr(eng, "device_name", ""):
            return {"ok": True, "count": 1, "active": eng.device_name}
    except Exception:
        pass
    try:
        import pyaudio
        pa = pyaudio.PyAudio()
        try:
            names = [pa.get_device_info_by_index(i)["name"] for i in range(pa.get_device_count())
                     if pa.get_device_info_by_index(i).get("maxInputChannels", 0) > 0]
        finally:
            pa.terminate()
        return {"ok": bool(names), "count": len(names), "active": names[0] if names else ""}
    except Exception:
        return {"ok": False, "count": 0, "active": ""}


# ───────────────────────────── Google Calendar ─────────────────────────────

def gcal_status() -> dict:
    import gcal_sync
    return {
        "configured": gcal_sync.configured(),
        "connected": gcal_sync.connected(),
        "client_path": str(gcal_sync.CLIENT_FILE),
        "error": gcal_sync._status.get("error", ""),
        "last_sync": gcal_sync._status.get("last", 0.0),
    }


def save_gcal_client_json(raw: bytes) -> dict:
    """Validate and save Google Desktop OAuth client_secret JSON to ~/.config/digidaw/google_client.json."""
    if not raw or len(raw) > 65_536:
        raise ValueError("File OAuth tidak valid atau terlalu besar (maks 64 KB).")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("File bukan JSON yang valid.")
    installed = parsed.get("installed") if isinstance(parsed, dict) else None
    if not isinstance(installed, dict) or not installed.get("client_id") or not installed.get("client_secret"):
        raise ValueError("JSON bukan OAuth Client tipe 'Desktop app' dari Google Cloud (field 'installed.client_id' / 'client_secret' tidak ada).")
    import gcal_sync
    gcal_sync.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    target = gcal_sync.CLIENT_FILE
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(parsed, f, indent=2)
    os.chmod(target, 0o600)
    return {"ok": True, "message": "File OAuth Google Calendar tersimpan aman. Klik 'Hubungkan' untuk masuk akun Google.", "gcal": gcal_status()}


def gcal_action(op: str) -> dict:
    import gcal_sync
    if op == "connect":
        msg = gcal_sync.connect_google_calendar()
        return {"ok": not msg.startswith("Untuk menyambungkan"), "message": msg, "gcal": gcal_status()}
    if op == "sync":
        if not gcal_sync.connected():
            return {"ok": False, "message": "Google Calendar belum tersambung.", "gcal": gcal_status()}
        res = gcal_sync.sync_now()
        return {"ok": not res.startswith("gagal"), "message": f"Sinkron selesai: {res}.", "gcal": gcal_status()}
    if op == "disconnect":
        msg = gcal_sync.disconnect_google_calendar()
        return {"ok": True, "message": msg, "gcal": gcal_status()}
    return {"ok": False, "message": f"Aksi tidak dikenal: {op}", "gcal": gcal_status()}


# ───────────────────────────── Smart Home (Bardi / Tuya) ─────────────────────────────

def list_lamps() -> list[dict]:
    import smarthome
    items = []
    for d in smarthome._devices():
        dev_id = str(d.get("id") or "")
        key = os.environ.get(f"TUYA_KEY_{dev_id}", "")
        items.append({
            "id": dev_id,
            "name": str(d.get("name") or "lampu"),
            "aliases": list(d.get("aliases") or []),
            "ip": str(d.get("ip") or ""),
            "version": float(d.get("version") or 3.4),
            "bulb_type": str(d.get("bulb_type") or "B"),
            "has_key": bool(key),
            "masked_key": mask_secret(key),
        })
    return items


def save_lamp(data: dict) -> dict:
    """Add or update a Tuya/Bardi lamp in smarthome.json and store TUYA_KEY_<id> securely in .env."""
    import smarthome
    dev_id = str(data.get("id") or "").strip()
    name = " ".join(str(data.get("name") or "lampu kamar").split())[:40]
    ip = str(data.get("ip") or "").strip()
    local_key = str(data.get("local_key") or "").strip()
    aliases_raw = data.get("aliases") or ""
    if isinstance(aliases_raw, list):
        aliases = [str(a).strip().lower() for a in aliases_raw if str(a).strip()][:10]
    else:
        aliases = [a.strip().lower() for a in str(aliases_raw).split(",") if a.strip()][:10]
    try:
        version = float(data.get("version") or 3.4)
    except (ValueError, TypeError):
        version = 3.4
    if version not in (3.1, 3.2, 3.3, 3.4, 3.5):
        raise ValueError("Versi protokol Tuya harus 3.1, 3.3, 3.4, atau 3.5.")
    if not _TUYA_ID_RE.fullmatch(dev_id):
        raise ValueError("Device ID Tuya harus 6-64 huruf/angka.")
    if ip and not _IP_RE.fullmatch(ip):
        raise ValueError("Format alamat IP lampu tidak valid (contoh: 192.168.1.50).")

    devices = smarthome._devices()
    existing_idx = next((i for i, d in enumerate(devices) if str(d.get("id")) == dev_id), None)
    if existing_idx is None and not local_key and not os.environ.get(f"TUYA_KEY_{dev_id}"):
        raise ValueError("Local Key Tuya wajib diisi untuk lampu baru.")
    entry = {
        "name": name,
        "aliases": aliases,
        "id": dev_id,
        "ip": ip or "Auto",
        "version": version,
        "bulb_type": str(data.get("bulb_type") or "B")[:4],
    }
    if existing_idx is not None:
        devices[existing_idx] = entry
    else:
        devices.append(entry)
    smarthome._save(devices)
    if local_key:
        set_env_var(f"TUYA_KEY_{dev_id}", local_key)
    smarthome._drop(dev_id)
    smarthome._down_since.pop(dev_id, None)
    if os.environ.get("SDL_AUDIODRIVER") != "dummy":
        smarthome.start()
    return {"ok": True, "message": f"Lampu '{name}' tersimpan.", "lamps": list_lamps()}


def delete_lamp(dev_id: str) -> dict:
    import smarthome
    dev_id = str(dev_id or "").strip()
    devices = smarthome._devices()
    kept = [d for d in devices if str(d.get("id")) != dev_id]
    if len(kept) == len(devices):
        return {"ok": False, "message": "Lampu tidak ditemukan.", "lamps": list_lamps()}
    smarthome._save(kept)
    smarthome._drop(dev_id)
    if _TUYA_ID_RE.fullmatch(dev_id):
        try:
            set_env_var(f"TUYA_KEY_{dev_id}", "")
        except ValueError:
            pass
    return {"ok": True, "message": "Lampu dihapus.", "lamps": list_lamps()}


def test_lamp(dev_id: str = "") -> dict:
    import smarthome
    devices = smarthome._devices()
    target = next((d for d in devices if str(d.get("id")) == dev_id), None) if dev_id else (devices[0] if devices else None)
    if not target:
        return {"ok": False, "message": "Belum ada lampu yang tersimpan."}
    msg = smarthome.lamp_status(target["name"])
    ok = "tidak menjawab" not in msg.lower() and "belum diatur" not in msg.lower() and "local key" not in msg.lower()
    return {"ok": ok, "message": msg}


def scan_lamps(timeout: float = 5.0) -> dict:
    """Broadcast-scan local Wi-Fi for Tuya/Bardi devices (returns id, ip, version)."""
    try:
        import tinytuya
    except Exception:
        return {"ok": False, "found": [], "message": "Paket tinytuya belum terpasang di lingkungan Python."}
    try:
        found_raw = tinytuya.deviceScan(verbose=False, maxretry=2, poll=False) or {}
    except Exception as e:
        return {"ok": False, "found": [], "message": f"Gagal memindai Wi-Fi: {str(e)[:120]}"}
    found = []
    for ip, info in found_raw.items():
        if not isinstance(info, dict):
            continue
        dev_id = str(info.get("gwId") or info.get("id") or "").strip()
        if not dev_id:
            continue
        found.append({
            "id": dev_id,
            "ip": str(info.get("ip") or ip),
            "version": str(info.get("version") or "3.4"),
        })
    msg = f"Ditemukan {len(found)} perangkat Tuya di jaringan." if found else "Tidak ada perangkat Tuya terdeteksi (pastikan lampu menyala di Wi-Fi yang sama)."
    return {"ok": True, "found": found, "message": msg}


# ───────────────────────────── Readiness & Quick Apply ─────────────────────────────

def is_setup_needed() -> bool:
    """True only for brand-new/unconfigured installations where neither setup was completed nor an AI key exists."""
    if getattr(config, "SETUP_COMPLETED", False):
        return False
    if parse_api_keys(config.GEMINI_API_KEY):
        return False
    return True


def readiness_status(*, probe_ollama: bool = True) -> dict:
    """Complete live readiness summary for HUD Setup Cepat and CLI setup_wizard."""
    keys = parse_api_keys(config.GEMINI_API_KEY)
    import llm
    health = llm.health()
    ollama = ollama_status() if probe_ollama else {
        "installed": bool(shutil.which("ollama")),
        "running": False,
        "url": config.OLLAMA_URL,
        "model": config.LOCAL_MODEL,
        "model_ready": False,
        "models": [],
        "error": "",
    }
    whisper = _whisper_ready()
    piper = _piper_ready()
    mic = _mic_info()
    gcal = gcal_status()
    lamps = list_lamps()

    ai_ready = bool(keys) or bool(ollama["running"] and ollama["model_ready"])
    needs_attention: list[str] = []
    if not keys and not ollama["model_ready"]:
        needs_attention.append("Isi Gemini API key (gratis) dan/atau jalankan Ollama agar AI aktif.")
    elif not keys:
        needs_attention.append("Gemini API key belum diisi (hanya otak lokal / perintah dasar yang aktif).")
    if not mic["ok"]:
        needs_attention.append("Mikrofon belum terdeteksi.")
    if not whisper:
        needs_attention.append("Model pengenal suara lokal (Whisper) belum lengkap.")

    checks = [
        {"id": "gemini", "label": "Gemini API Key", "ok": bool(keys),
         "detail": f"{len(keys)} key tersimpan" if keys else "Belum diisi (gratis di Google AI Studio)"},
        {"id": "ollama", "label": "Otak Lokal (Ollama)", "ok": bool(ollama["running"] and ollama["model_ready"]),
         "detail": f"{ollama['model']} siap" if ollama["model_ready"] else ("Ollama aktif, model belum diunduh" if ollama["running"] else ("Terpasang tapi belum jalan" if ollama["installed"] else "Opsional (belum terpasang)"))},
        {"id": "voice", "label": "Suara & Mikrofon", "ok": bool(mic["ok"] and (whisper or piper)),
         "detail": f"Whisper {'siap' if whisper else 'belum'} · Piper {'siap' if piper else 'belum'}"},
        {"id": "profile", "label": "Profil & Folder", "ok": bool(config.USER_TITLE and (config.DEFAULT_CITY or config.PROJECT_DIR or config.SETUP_COMPLETED)),
         "detail": f"Sapaan: {config.USER_TITLE}" + (f" · Kota: {config.DEFAULT_CITY}" if config.DEFAULT_CITY else " · Kota otomatis")},
    ]
    ready_count = sum(1 for c in checks if c["ok"])

    return {
        "setup_completed": bool(getattr(config, "SETUP_COMPLETED", False)),
        "setup_needed": is_setup_needed(),
        "ai_ready": ai_ready,
        "ready_count": ready_count,
        "total_checks": len(checks),
        "checks": checks,
        "needs_attention": needs_attention,
        "gemini": {
            "configured": bool(keys),
            "count": len(keys),
            "masked": [mask_secret(k) for k in keys],
            "health": health,
            "links": SETUP_LINKS,
        },
        "ollama": ollama,
        "voice": {
            "tts_engine": config.TTS_ENGINE,
            "edge_voice_id": config.EDGE_VOICE_ID,
            "whisper_ready": whisper,
            "piper_ready": piper,
            "mic": mic,
            "voices_id": [{"value": v, "label": l} for v, l in settings.VOICES_ID],
        },
        "profile": {
            "USER_TITLE": config.USER_TITLE,
            "ADDRESS_STYLE": config.ADDRESS_STYLE,
            "DEFAULT_CITY": config.DEFAULT_CITY,
            "BRAIN_MODE": config.BRAIN_MODE,
            "LOCAL_MODEL": config.LOCAL_MODEL,
            "TTS_ENGINE": config.TTS_ENGINE,
            "EDGE_VOICE_ID": config.EDGE_VOICE_ID,
            "PROJECT_DIR": str(config.PROJECT_DIR or ""),
            "PROJECTS_ROOT": str(config.PROJECTS_ROOT or ""),
            "START_WITH_WINDOWS": bool(config.START_WITH_WINDOWS),
            "BOOT_STANDBY": bool(config.BOOT_STANDBY),
            "MOBILE_HUD": bool(config.MOBILE_HUD),
            "MOBILE_PIN_SET": bool(config.MOBILE_PIN),
            "MOBILE_HUD_PORT": int(config.MOBILE_HUD_PORT),
        },
        "gcal": gcal,
        "lamps": lamps,
        "env_file": str(config.ENV_FILE),
        "settings_file": str(config.SETTINGS_FILE),
    }


def apply_quick_setup(payload: dict) -> dict:
    """Save quick-setup settings + optional Gemini API key in one clean call and mark setup completed."""
    values = dict(payload.get("values") or {})
    api_key = str(payload.get("gemini_api_key") or "").strip()
    key_mode = str(payload.get("gemini_key_mode") or "replace").strip().lower()
    changed: list[str] = []

    if key_mode == "clear":
        save_gemini_keys("", mode="clear")
        changed.append("GEMINI_API_KEY")
    elif api_key:
        save_gemini_keys(api_key, mode="append" if key_mode == "append" else "replace")
        changed.append("GEMINI_API_KEY")

    # Don't overwrite MOBILE_PIN with empty string unless explicitly requested to clear
    if "MOBILE_PIN" in values and not str(values["MOBILE_PIN"]).strip() and not payload.get("clear_mobile_pin"):
        values.pop("MOBILE_PIN", None)

    result = settings.save(values) if values else {"changed": [], "restart": []}
    for k in result["changed"]:
        if k not in changed:
            changed.append(k)

    # Mark setup completed in settings.json so the first-run banner hides
    if payload.get("mark_completed", True):
        stored = settings._saved()
        if not stored.get("SETUP_COMPLETED"):
            stored["SETUP_COMPLETED"] = True
            config.SETUP_COMPLETED = True
            storage.save_json(config.SETTINGS_FILE, stored, backup=True, mode=storage.PRIVATE, indent=2)

    return {
        "ok": True,
        "changed": changed,
        "restart": result["restart"],
        "status": readiness_status(),
    }


def voice_readiness_summary() -> str:
    """Concise spoken Indonesian readiness check ('cek kesiapan setup')."""
    T = config.USER_TITLE
    st = readiness_status(probe_ollama=True)
    parts = []
    if st["gemini"]["configured"]:
        parts.append(f"Gemini siap dengan {st['gemini']['count']} API key")
    else:
        parts.append("Gemini API key belum diisi")
    ol = st["ollama"]
    if ol["model_ready"]:
        parts.append(f"otak lokal {ol['model']} aktif")
    elif ol["running"]:
        parts.append(f"Ollama aktif tapi model {ol['model']} belum diunduh")
    else:
        parts.append("Ollama tidak aktif")
    parts.append("pengenal suara lokal siap" if st["voice"]["whisper_ready"] else "model suara lokal belum lengkap")
    if st["gcal"]["connected"]:
        parts.append("Google Calendar tersambung")
    if st["lamps"]:
        parts.append(f"{len(st['lamps'])} lampu pintar terdaftar")
    return f"Status konfigurasi Digidaw, {T}: " + ", ".join(parts) + "."


_SECTION_ALIASES = {
    "setup": "Setup Cepat",
    "setup cepat": "Setup Cepat",
    "setup awal": "Setup Cepat",
    "panduan setup": "Setup Cepat",
    "pengaturan awal": "Setup Cepat",
    "api": "Setup Cepat",
    "api key": "Setup Cepat",
    "gemini": "Setup Cepat",
    "kunci": "Setup Cepat",
    "ai": "AI",
    "otak": "AI",
    "ollama": "AI",
    "umum": "Umum",
    "suara": "Suara",
    "tts": "Suara",
    "pendengaran": "Pendengaran",
    "mikrofon": "Pendengaran",
    "hotkey": "Pendengaran",
    "media": "Media",
    "youtube": "Media",
    "folder": "Folder & Project",
    "project": "Folder & Project",
    "alarm": "Alarm",
    "rutinitas": "Rutinitas",
    "ruang kerja": "Ruang Kerja",
    "hp": "HUD di HP",
    "hud hp": "HUD di HP",
    "mobile": "HUD di HP",
    "keamanan": "Keamanan & Sistem",
    "proaktif": "Asisten Proaktif",
    "lampu": "Rumah (Lampu)",
    "rumah": "Rumah (Lampu)",
    "daya": "Tentang & Daya",
}


def open_setup_settings(section: str = "Setup Cepat") -> str:
    """Open Digidaw's Control Panel or Quick Setup Wizard on the HUD ('buka setup', 'atur api key', 'buka pengaturan digidaw')."""
    import hud_server
    T = config.USER_TITLE
    raw = " ".join(str(section or "").lower().split())
    target = _SECTION_ALIASES.get(raw, section if section else "Setup Cepat")
    hud_server.open_settings(target)
    if target == "Setup Cepat":
        return f"Panduan Setup Cepat Digidaw sudah saya buka di HUD, {T}."
    return f"Pengaturan {target} di Control Panel sudah saya buka, {T}."


def check_setup_status() -> str:
    """Check readiness of Digidaw's API key, local Ollama AI, voice models, and optional integrations ('cek kesiapan setup')."""
    return voice_readiness_summary()


AI_TOOLS = [open_setup_settings, check_setup_status]
