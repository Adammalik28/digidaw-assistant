"""
The HUD for a phone on the home Wi-Fi: music & volume, the agenda, timers, and a box to type to Digidaw.

Separate from the desktop HUD (which stays on 127.0.0.1) and deliberately small:
- only devices on the local network (private addresses) get an answer at all;
- a PIN opens a session (a cookie kept 30 days, also across Digidaw restarts); 5 wrong PINs lock that
  device out for 10 minutes;
- every change is a POST with a custom header, which a page on another site can't send (no CSRF), and the
  cookie is HttpOnly + SameSite=Strict.
"""
import hashlib
import math
import re
import ipaddress
import os
import ssl
import subprocess
import json
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import config
import storage
import events

PAGE = Path(config.BASE_DIR) / "hud" / "mobile.html"
SERVICE_WORKER = Path(config.BASE_DIR) / "hud" / "sw.js"
ICONS = Path(config.BASE_DIR) / "hud" / "icons"
MANIFEST = {
    "id": "/", "name": "Digidaw", "short_name": "Digidaw", "description": "Asisten suara Digidaw dari HP",
    "start_url": "/", "scope": "/", "display": "standalone", "orientation": "any",
    "background_color": "#070b12", "theme_color": "#070b12", "lang": "id",
    "icons": [{"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
              {"src": "/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
              {"src": "/icons/maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
    # Android's "Bagikan" menu: links, text and files go to Digidaw (the service worker takes the POST)
    "share_target": {"action": "/share-target", "method": "POST", "enctype": "multipart/form-data",
                     "params": {"title": "title", "text": "text", "url": "url",
                                "files": [{"name": "files", "accept": ["image/*", "video/*", "audio/*", "application/*", "text/*"]}]}},
    "shortcuts": [{"name": "Bicara", "url": "/?tab=talk", "icons": [{"src": "/icons/icon-192.png", "sizes": "192x192"}]},
                  {"name": "Kendali PC", "url": "/?tab=remote", "icons": [{"src": "/icons/icon-192.png", "sizes": "192x192"}]},
                  {"name": "Layar PC", "url": "/?tab=screen", "icons": [{"src": "/icons/icon-192.png", "sizes": "192x192"}]},
                  {"name": "Agenda", "url": "/?tab=agenda", "icons": [{"src": "/icons/icon-192.png", "sizes": "192x192"}]}],
}
TLS_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "digidaw" / "tls"
MAX_AUDIO = 4 * 1024 * 1024                # a spoken command from the phone (~15 s of opus is far less)
SESSIONS_FILE = Path(config.LOG_DIR) / "mobile_sessions.json"
_DEFAULT_LOCKOUT_FILE = Path(config.LOG_DIR) / "mobile_lockout.json"
LOCKOUT_FILE = _DEFAULT_LOCKOUT_FILE
SESSION_DAYS = 30
COOKIE = "ddw_hp"
UI_VERSION = "2026-12-02-v11"
MAX_TRIES, LOCK_SECONDS = 5, 600

_server = None
_sessions: dict[str, float] = {}       # sha256(token) -> expiry
_tries: dict[str, list[float]] = {}     # ip -> times of wrong PINs
_lock = threading.Lock()
_VIRTUAL_IFACE_PREFIXES = ("lo", "docker", "br-", "veth", "virbr", "tun", "tap", "wg", "tailscale", "zt", "vmnet", "vboxnet")


# ───────────────────────────── helpers ─────────────────────────────

def lan_ip() -> str:
    """This PC's RFC1918 LAN address on Wi-Fi/Ethernet (avoids VPN/bridge interfaces and non-192.168.1.x blind spots)."""
    try:
        import psutil
        stats = psutil.net_if_stats()
        best: list[tuple[int, str]] = []
        for iface, addrs in psutil.net_if_addrs().items():
            low = iface.lower()
            if low.startswith(_VIRTUAL_IFACE_PREFIXES):
                continue
            st = stats.get(iface)
            if st is not None and not st.isup:
                continue
            for addr in addrs:
                if addr.family != socket.AF_INET:
                    continue
                try:
                    ip_obj = ipaddress.ip_address(addr.address)
                except ValueError:
                    continue
                if not ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local:
                    continue
                # Prefer physical Wi-Fi / Ethernet names first
                prio = 0 if low.startswith(("wl", "en", "eth")) else 1
                best.append((prio, addr.address))
        if best:
            best.sort(key=lambda x: x[0])
            return best[0][1]
    except Exception:
        pass
    for probe in ("192.168.1.1", "10.0.0.1", "172.16.0.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((probe, 9))
                candidate = s.getsockname()[0]
                if candidate and not candidate.startswith("127."):
                    return candidate
        except OSError:
            continue
    return "127.0.0.1"


def url() -> str:
    return f"https://{lan_ip()}:{config.MOBILE_HUD_PORT}/"


# ───────────────────────────── HTTPS (phones only allow the microphone on https pages) ─────────────────────────────

def _certificate() -> tuple[Path, Path]:
    """A small local certificate authority (made once, 10 years) and a certificate for this PC's address on the
    home network (made again when the address changes). The phone accepts it once, or installs the CA (/ca.crt)."""
    import datetime as dt
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    TLS_DIR.mkdir(parents=True, exist_ok=True)
    ca_key_file, ca_file = TLS_DIR / "ca.key", TLS_DIR / "ca.crt"
    key_file, cert_file = TLS_DIR / "server.key", TLS_DIR / "server.crt"
    now = dt.datetime.now(dt.timezone.utc)

    def write_key(path, key):
        path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
        os.chmod(path, 0o600)

    if ca_key_file.exists() and ca_file.exists() and not _local_only(x509.load_pem_x509_certificate(ca_file.read_bytes())):
        ca_file.unlink()                   # an older CA without the "local network only" limit: replace it
    if not (ca_key_file.exists() and ca_file.exists()):
        ca_key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Digidaw Local CA")])
        ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(ca_key.public_key())
              .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
              .not_valid_after(now + dt.timedelta(days=3650))
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              # a phone that installs this CA trusts it only for home-network addresses, never for a real website
              # (so even a stolen ca.key couldn't impersonate a bank or Google to that phone)
              .add_extension(x509.NameConstraints(permitted_subtrees=LOCAL_SUBTREES(), excluded_subtrees=None), critical=True)
              .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                                           key_encipherment=False, data_encipherment=False, key_agreement=False,
                                           encipher_only=False, decipher_only=False), critical=True)
              .sign(ca_key, hashes.SHA256()))
        write_key(ca_key_file, ca_key)
        ca_file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        cert_file.unlink(missing_ok=True)
    ca_key = serialization.load_pem_private_key(ca_key_file.read_bytes(), None)
    ca = x509.load_pem_x509_certificate(ca_file.read_bytes())
    ip = lan_ip()
    if cert_file.exists() and key_file.exists():
        current = x509.load_pem_x509_certificate(cert_file.read_bytes())
        try:
            ips = [str(a) for a in current.extensions.get_extension_for_class(x509.SubjectAlternativeName)
                   .value.get_values_for_type(x509.IPAddress)]
        except x509.ExtensionNotFound:
            ips = []
        if ip in ips and current.not_valid_after_utc > now + dt.timedelta(days=30):
            return cert_file, key_file
    key = ec.generate_private_key(ec.SECP256R1())
    sans = [x509.IPAddress(ipaddress.ip_address(ip)), x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
            x509.DNSName("localhost")]
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Digidaw {ip}")]))
            .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=825))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    write_key(key_file, key)
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_file, key_file


def LOCAL_SUBTREES():
    from cryptography import x509
    nets = ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12", "127.0.0.0/8")
    return [x509.IPAddress(ipaddress.ip_network(n)) for n in nets] + [x509.DNSName("localhost")]


def _local_only(ca) -> bool:
    from cryptography import x509
    try:
        ca.extensions.get_extension_for_class(x509.NameConstraints)
        return True
    except x509.ExtensionNotFound:
        return False


def enabled() -> bool:
    return bool(config.MOBILE_HUD and str(config.MOBILE_PIN).strip())


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _load_sessions():
    try:
        data = json.loads(SESSIONS_FILE.read_text(encoding="utf-8"))
        now = time.time()
        _sessions.update({k: v for k, v in data.items() if v > now})
    except (OSError, ValueError):
        pass


def _save_sessions():
    try:
        storage.save_json(SESSIONS_FILE, _sessions, mode=storage.PRIVATE)
    except OSError:
        pass


def _load_lockouts():
    try:
        data = storage.load_json(LOCKOUT_FILE, {})
        if not isinstance(data, dict):
            return
        now = time.time()
        cleaned = {
            str(ip): [float(t) for t in times if isinstance(t, (int, float)) and now - float(t) < LOCK_SECONDS]
            for ip, times in data.items()
            if isinstance(times, list)
        }
        _tries.clear()
        _tries.update({ip: ts for ip, ts in cleaned.items() if ts})
    except (OSError, ValueError):
        pass


def _save_lockouts():
    if os.environ.get("SDL_AUDIODRIVER") == "dummy" and LOCKOUT_FILE == _DEFAULT_LOCKOUT_FILE:
        return
    try:
        now = time.time()
        active = {ip: [t for t in ts if now - t < LOCK_SECONDS] for ip, ts in _tries.items()}
        active = {ip: ts for ip, ts in active.items() if ts}
        storage.save_json(LOCKOUT_FILE, active, mode=storage.PRIVATE)
    except OSError:
        pass


def logout_all():
    """Forget every phone that logged in (after changing the PIN)."""
    import mobile_push
    with _lock:
        _sessions.clear()
        _save_sessions()
    mobile_push.unsubscribe()


def _state() -> dict:
    import agenda
    import hud_server
    import system_control
    stats = hud_server._latest.get("stats") or {}
    replies = [{"type": e.get("type"), "text": e.get("text", ""), "ts": e.get("ts")}
               for e in list(events.history) if e.get("type") in ("user", "digidaw", "alert")][-8:]
    try:
        volume = system_control.get_volume()
    except Exception:
        volume = None
    unread_msgs = 0
    missed_calls = 0
    try:
        import notifications
        for item in notifications._fresh():
            if item.get("read"):
                continue
            if notifications.is_call(item):
                missed_calls += 1
            elif notifications._is_chat(item.get("app", "")):
                unread_msgs += 1
    except Exception:
        pass
    media_snap = hud_server._latest.get("media") or {}
    if not media_snap:
        try:
            import media
            media_snap = media.snapshot() or {}
        except Exception:
            media_snap = {}
    return {
        "ui_version": UI_VERSION,
        "title": config.USER_TITLE, "status": events.state.get("status", "idle"),
        "boot_dormant": bool(events.state.get("boot_dormant")),
        "silent_mode": bool(getattr(config, "SILENT_EXECUTION_MODE", False)),
        "media": media_snap, "weather": hud_server._latest.get("weather") or {},
        "battery": stats.get("battery"), "plugged": stats.get("plugged"), "volume": volume,
        "pc_stats": {
            "cpu": stats.get("cpu"), "ram": stats.get("ram"),
            "ram_used": stats.get("ram_used"), "ram_total": stats.get("ram_total"),
            "cpu_temp": stats.get("cpu_temp"), "disk_free": stats.get("disk_free"),
            "uptime": stats.get("uptime"),
        },
        "inbox": {"unread_messages": unread_msgs, "missed_calls": missed_calls},
        "agenda": agenda.snapshot(), "timers": system_control.timers_snapshot(), "log": replies,
        "routines": __import__("protocols").for_hud(),
        # for notifications on the phone: recent alerts (reminders, agenda, battery...) and a ringing alarm, not the
        # ones only meant for the PC (a message announcement: the phone shows the message itself)
        "alerts": [{"text": e.get("text", ""), "ts": e.get("ts"), "level": e.get("level", "info")}
                   for e in list(events.history) if e.get("type") == "alert" and e.get("push", True)][-5:],
        "alarm": events.state.get("alarm") or {"ringing": False},
        "lamp": events.state.get("lamp") or None,
        "coding_agents": __import__("agent_monitor").snapshot(),
        "automations": __import__("automations").snapshot(),
        "workspace_sessions": __import__("workspace_sessions").snapshot(),
        "gesture": __import__("gesture_mouse").status(),
        "update": events.state.get("update") or None,
    }


# ───────────────────────────── HTTP ─────────────────────────────

class _Handler(BaseHTTPRequestHandler):
    server_version = "DIGIDAW-HP"

    def log_message(self, *args):
        pass

    def _client_ok(self) -> bool:
        try:
            ip = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return False
        return ip.is_private or ip.is_loopback

    def _session_hash(self) -> str:
        """The hashed session token of this request ('' without a cookie)."""
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE and value:
                return _hash(value)
        return ""

    def _session_ok(self) -> bool:
        session = self._session_hash()
        if not session:
            return False
        with _lock:
            return _sessions.get(session, 0) > time.time()

    def _send(self, code: int, body: bytes, content_type: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if "Cache-Control" not in (extra or {}):
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self' 'unsafe-inline' data: blob:; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' data: https://fonts.gstatic.com; "
            "connect-src 'self' ws: wss:; frame-ancestors 'none';",
        )
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _stream_voice(self, text: str) -> bool:
        """The phone hears the reply while it is still being made (like the PC), sentence by sentence, the first piece
        cut short so it starts sooner; pieces already in the cache go out at once. Before: the whole recording was
        made first (1.5 s for a short reply, 2.5-4 s for a long one before any sound).
        False = nothing sent (Edge unavailable / no audio in time): the caller sends a finished recording instead."""
        import queue
        import tts
        engine = tts.tts_engine
        clean = tts.clean_for_speech(text)
        if not clean or config.TTS_ENGINE != "edge" or not engine.edge_ok():
            return False
        pieces = _voice_pieces(clean, engine._chunks)
        if len(pieces) == 1 and engine._cache_path(clean, "edge").exists():
            return False                                   # one recording, already made: sent whole at once
        started = False
        first_timeout = tts.PREFETCH_FIRST_TIMEOUT if engine.link.is_warm() else tts.EDGE_FIRST_AUDIO_DEADLINE
        wait_first = first_timeout + 1.0
        for n, piece in enumerate(pieces):
            cache = engine._cache_path(piece, "edge")
            if cache.exists() and cache.stat().st_size > 0:
                data = [cache.read_bytes()]
            else:
                incoming: queue.Queue = queue.Queue()

                def run(piece=piece, incoming=incoming, ft=first_timeout):
                    try:
                        engine.link.stream(piece, engine._voice_for(piece), incoming.put,
                                           first_timeout=ft, timeout=max(20.0, ft + 12.0))
                        incoming.put(None)
                    except Exception as e:
                        incoming.put(e)
                threading.Thread(target=run, daemon=True, name="hp-tts").start()
                data = incoming
            try:
                if not started:
                    first = data[0] if isinstance(data, list) else data.get(timeout=wait_first)
                    if not isinstance(first, bytes):
                        return False                       # Edge failed before any audio: the fallback voice
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.close_connection = True           # the end of the audio = the end of the connection
                    started = True
                    chunks = [first]
                    self.wfile.write(first)
                    self.wfile.flush()
                else:
                    chunks = []
                if isinstance(data, list):
                    if chunks != data:
                        self.wfile.write(data[0])
                    continue
                while True:
                    item = data.get(timeout=15)
                    if not isinstance(item, bytes):
                        break
                    chunks.append(item)
                    self.wfile.write(item)
                    self.wfile.flush()
            except (queue.Empty, OSError):
                return started
            if item is None and len(piece) <= tts.CACHE_MAX_CHARS:
                try:
                    cache.write_bytes(b"".join(chunks))    # next time (on the PC too) it plays from the cache
                except OSError:
                    pass
        return started

    def _send_file(self, path: Path):
        """Stream a file to the phone as a download (never read whole into memory)."""
        import mimetypes
        import mobile_share
        from urllib.parse import quote
        size = path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(path.name)}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        with open(path, "rb") as f:
            while chunk := f.read(256 * 1024):
                self.wfile.write(chunk)
        mobile_share.downloaded(path)

    def _json(self, code: int, obj, extra: dict | None = None):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", extra)

    def _drain_small_body(self, limit: int = 65536) -> None:
        """Drain small unread POST payloads before early 403/413 responses to prevent TCP RST on clients."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if 0 < length <= limit:
            try:
                self.rfile.read(length)
            except OSError:
                pass

    def _raw_content_length(self) -> int | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        return length if length >= 0 else None

    def _content_length(self, max_bytes: int) -> int | None:
        length = self._raw_content_length()
        return length if length is not None and length <= max_bytes else None

    def _parse_body(self) -> dict | None:
        length = self._content_length(20000)
        if length is None:
            return None
        try:
            raw = self.rfile.read(length) if length else b""
        except OSError:
            return None
        if not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None

    def _body(self) -> dict:
        return self._parse_body() or {}

    def do_GET(self):
        if not self._client_ok():
            return self._send(403, b"", "text/plain")
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        if path == "/commands":
            if not self._session_ok():
                return self._send(303, b"", "text/plain", {"Location": "/"})
            commands_file = PAGE.parent / "commands.html"
            return self._send(200, commands_file.read_bytes(), "text/html; charset=utf-8")
        if path == "/api/state":
            if not self._session_ok():
                return self._json(401, {"login": True})
            return self._json(200, _state())
        if path == "/api/events":
            if not self._session_ok():
                return self._json(401, {"login": True})
            return self._stream_events()
        if path in ("/api/remote", "/api/tts", "/api/screen") and not self._session_ok():
            return self._json(401, {"login": True})
        if path == "/api/screen.mjpg":
            if not self._session_ok():
                return self._json(401, {"login": True})
            if not config.MOBILE_SCREEN:
                return self._json(403, {"error": "Lihat layar dimatikan di Control Panel (HUD di HP)."})
            from urllib.parse import parse_qs
            query = parse_qs(urlparse(self.path).query)
            return self._stream_screen(
                _query_int(query, "w", 720, 160, 1920),
                _query_float(query, "fps", 8.0, 0.5, 30.0),
                quality=_query_int(query, "q", 78, 35, 95),
                hd=(query.get("hd") or ["0"])[0] == "1",
            )
        if path == "/api/screen":
            if not config.MOBILE_SCREEN:
                return self._json(403, {"error": "Lihat layar dimatikan di Control Panel (HUD di HP)."})
            from urllib.parse import parse_qs
            query = parse_qs(urlparse(self.path).query)
            width = _query_int(query, "w", 720, 160, 1920)
            quality = _query_int(query, "q", 84, 35, 95)
            hd = (query.get("hd") or ["0"])[0] == "1"
            _screen_in_use(self.client_address[0], "melihat layar")
            if hd:
                png = _grim_png(width)
                if png:
                    return self._send(200, png, "image/png")
            jpeg = _screen_jpeg(width, quality=quality)
            return self._send(200, jpeg, "image/jpeg") if jpeg else self._send(503, b"", "text/plain")
        if path == "/api/remote":
            return self._json(200, _remote_state())
        if path == "/api/tts":
            from urllib.parse import parse_qs
            text = (parse_qs(urlparse(self.path).query).get("text") or [""])[0][:600]
            if self._stream_voice(text):
                return None
            audio, kind = _voice_audio(text)
            return self._send(200, audio, kind) if audio else self._send(503, b"", "text/plain")
        if path == "/ca.crt":                     # optional: install once on the phone to drop the warning
            return self._send(200, (TLS_DIR / "ca.crt").read_bytes(), "application/x-x509-ca-cert",
                              {"Content-Disposition": 'attachment; filename="digidaw-ca.crt"'})
        if path == "/manifest.json":
            return self._send(200, json.dumps(MANIFEST).encode(), "application/manifest+json")
        if path == "/sw.js":                      # the service worker: notifications while the page is closed
            return self._send(200, SERVICE_WORKER.read_bytes(), "text/javascript; charset=utf-8")
        if path == "/favicon.ico":
            icon = ICONS / "icon-192.png"
            return self._send(200, icon.read_bytes(), "image/png") if icon.is_file() else self._send(204, b"", "image/x-icon")
        if path.startswith("/icons/") and path.endswith(".png"):
            icon = ICONS / Path(path).name        # only a file name: nothing outside hud/icons
            return self._send(200, icon.read_bytes(), "image/png") if icon.is_file() else self._send(404, b"", "text/plain")
        if path in ("/api/share/clipboard", "/api/files", "/api/files/get"):
            if not self._session_ok():
                return self._json(401, {"login": True})
            import mobile_share
            if path == "/api/share/clipboard":
                return self._json(200, {"text": mobile_share.get_clipboard()})
            if path == "/api/files":
                return self._json(200, {"files": mobile_share.recent_files()})
            from urllib.parse import parse_qs
            query = parse_qs(urlparse(self.path).query)
            file = mobile_share.file_path((query.get("folder") or [""])[0], (query.get("name") or [""])[0])
            if not file:
                return self._send(404, b"", "text/plain")
            return self._send_file(file)
        if path == "/api/push":
            if not self._session_ok():
                return self._json(401, {"login": True})
            import mobile_push
            return self._json(200, {"key": mobile_push.public_key(),
                                    "subscribed": mobile_push.subscribed(self._session_hash())})
        self._send(404, b"", "text/plain")

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/share-target" and self._client_ok():
            # Android shared something but the service worker (which normally takes it) isn't running:
            # ignore the body (no custom header = could be any page) and just open the HUD
            return self._send(303, b"", "text/plain", {"Location": "/?share=nosw"})
        if not self._client_ok() or self.headers.get("X-Digidaw") != "1":
            self._drain_small_body(4096)
            self.close_connection = True
            return self._send(403, b"", "text/plain")
        if path == "/api/share/file":
            if not self._session_ok():
                self.close_connection = True     # the file body wasn't read
                return self._json(401, {"login": True})
            import mobile_share
            from urllib.parse import unquote
            try:
                length = int(self.headers.get("Content-Length", 0) or 0)
                if length < 0:
                    raise ValueError("ukuran file tidak valid")
                saved = mobile_share.save_upload(self.rfile, length,
                                                 unquote(self.headers.get("X-Filename", "file")))
            except (ValueError, OSError) as e:
                self.close_connection = True
                return self._json(400, {"error": str(e)})
            return self._json(200, {"saved": saved.name, "folder": saved.parent.name})
        if path in ("/api/voice", "/api/listen"):
            if not self._session_ok():
                self.close_connection = True
                return self._json(401, {"login": True})
            return self._voice() if path == "/api/voice" else self._listen()
        raw_len = self._raw_content_length()
        if raw_len is not None and raw_len > 20000:
            self._drain_small_body(65536)
            self.close_connection = True
            return self._json(413, {"error": "Permintaan terlalu besar"})
        data = self._parse_body()
        if path != "/api/login" and not self._session_ok():
            return self._json(401, {"login": True})
        if data is None:
            return self._json(400, {"error": "JSON tidak valid"})
        if path == "/api/login":
            return self._login(str(data.get("pin", "")))
        if path == "/api/logout":                # end this session on the server too, not only the cookie
            import mobile_push
            session = self._session_hash()
            with _lock:
                _sessions.pop(session, None)
                _save_sessions()
            mobile_push.unsubscribe(session=session)
            return self._json(200, {"ok": True}, {"Set-Cookie": f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Strict"})
        if path.startswith("/api/share/"):
            import mobile_share
            action = path.rsplit("/", 1)[1]
            if action == "link":
                return self._json(200, {"result": mobile_share.open_link(str(data.get("url", ""))[:2000])})
            if action == "text":
                text, mode = str(data.get("text", ""))[:20000], str(data.get("mode", "clipboard"))
                if mode == "type":
                    return self._json(200, {"result": mobile_share.type_text(text)})
                if mode == "ask":
                    return self._json(200, {"result": _command(text[:500], bool(data.get("pc_voice", True)))})
                return self._json(200, {"result": mobile_share.set_clipboard(text)})
            if action == "received":
                names = [str(n) for n in (data.get("names") or [])][:50]
                mobile_share.received([mobile_share.inbox() / mobile_share.safe_name(n) for n in names])
                return self._json(200, {"ok": True})
            if action == "open-file":
                return self._json(200, {"result": mobile_share.open_received(str(data.get("name", "")))})
            return self._json(404, {"error": "tidak dikenal"})
        if path.startswith("/api/push/"):
            import mobile_push
            action = path.rsplit("/", 1)[1]
            if action == "subscribe":
                return self._json(200, {"ok": mobile_push.subscribe(data.get("subscription") or {}, self._session_hash())})
            if action == "unsubscribe":
                mobile_push.unsubscribe(endpoint=str(data.get("endpoint", "")))
                return self._json(200, {"ok": True})
            if action == "test":
                sent = mobile_push.send({"kind": "alert", "title": "Digidaw", "tag": "test",
                                         "text": "Notifikasi Digidaw sudah aktif. Ini akan muncul walau HUD ditutup."},
                                        session=self._session_hash(), urgent=True)
                return self._json(200, {"sent": sent})
            return self._json(404, {"error": "tidak dikenal"})
        if path == "/api/media":
            return self._json(200, {"result": _media(str(data.get("action", "")), data.get("value"))})
        if path == "/api/command":
            return self._json(200, {"reply": _command(str(data.get("text", ""))[:500], bool(data.get("pc_voice", True))),
                                    "quiet": _answered_on_pc()})
        if path == "/api/window":
            return self._json(200, {"result": _window_action(str(data.get("action", "")), str(data.get("id", "")),
                                                             str(data.get("workspace", "")))})
        if path == "/api/workspace":
            import window_manager
            return self._json(200, {"result": window_manager.switch_workspace(str(data.get("n", "")))})
        if path == "/api/launch":
            import system_control
            return self._json(200, {"result": system_control.open_app_or_web(str(data.get("name", ""))[:80])})
        if path in ("/api/pointer", "/api/key"):
            if not config.MOBILE_SCREEN:
                return self._json(403, {"error": "Kendali layar dimatikan di Control Panel (HUD di HP)."})
            _screen_in_use(self.client_address[0], "mengendalikan mouse/keyboard")
            if path == "/api/pointer":
                return self._json(200, {"ok": _pointer(data)})
            return self._json(200, {"result": _key(data)})
        if path == "/api/lamp":
            import smarthome
            result = smarthome.handle_action(str(data.get("action", ""))[:20], data.get("value"))
            return self._json(200, {"result": result, "lamp": smarthome.state()})
        if path == "/api/alarm":
            import alarms
            if str(data.get("action", "")) == "snooze":
                return self._json(200, {"result": alarms.snooze_alarm(config.ALARM_SNOOZE_MINUTES)})
            return self._json(200, {"result": alarms.stop_alarm()})
        if path == "/api/agenda":
            import agenda
            if data.get("delete"):
                return self._json(200, {"result": agenda.delete_event(str(data["delete"]))})
            return self._json(200, {"result": agenda.add_event(str(data.get("title", ""))[:120], str(data.get("date", "")),
                                                               str(data.get("time", "")))})
        if path == "/api/timer":
            import alarms
            alarms.cancel_id(str(data.get("cancel", "")), "HUD HP")
            return self._json(200, {"ok": True})
        if path == "/api/automations":
            import automations
            act = str(data.get("action") or "")
            if act == "toggle":
                res = automations.toggle_automation(str(data.get("id", "")), bool(data.get("enabled")))
            elif act == "delete":
                res = automations.delete_automation(str(data.get("id", "")))
            elif act == "add":
                res = automations.add_automation(str(data.get("text", ""))[:300])
            else:
                res = ""
            return self._json(200, {"result": res, "items": automations.snapshot()})
        if path == "/api/workspace-sessions":
            import workspace_sessions
            act = str(data.get("action") or "")
            if act == "save":
                res = workspace_sessions.save_workspace_session(str(data.get("name", ""))[:50])
            elif act == "restore":
                slug = str(data.get("slug") or data.get("name") or "")[:50]
                res = workspace_sessions._execute_restore(slug, replace=bool(data.get("replace"))) if slug else "Nama ruang kerja kosong."
            elif act == "delete":
                res = workspace_sessions.delete_workspace_session_direct(str(data.get("slug", ""))[:50])
            else:
                res = ""
            return self._json(200, {"result": res, "items": workspace_sessions.snapshot()})
        if path == "/api/gesture":
            import gesture_mouse
            act = str(data.get("action") or "")
            if act == "toggle":
                res = gesture_mouse.toggle()
            elif act == "mode":
                res = gesture_mouse.switch_cursor_mode()
            elif act == "calibrate":
                res = gesture_mouse.calibrate(reset=bool(data.get("reset")))
            elif act == "profile":
                res = gesture_mouse.set_profile(str(data.get("profile") or ""))
            elif act == "sens":
                res = gesture_mouse.gesture_sensitivity(delta=int(data.get("delta") or 0))
            elif act == "menu":
                ok = hud_server.open_gesture_menu()
                res = "Menu perintah gestur dibuka di PC." if ok else "Menu gestur belum bisa dibuka."
            else:
                res = ""
            return self._json(200, {"ok": True, "result": res, "gesture": gesture_mouse.status()})
        if path == "/api/agent":
            import agent_monitor
            act = str(data.get("action") or "")
            slug = str(data.get("agent") or "")
            if act == "focus":
                return self._json(200, {"result": agent_monitor.focus_agent(slug)})
            if act == "send":
                return self._json(200, {"result": agent_monitor.send_to_agent(str(data.get("text", ""))[:500], slug, False)})
            return self._json(200, {"items": agent_monitor.snapshot()})
        self._send(404, b"", "text/plain")

    def _voice(self):
        """A spoken command recorded on the phone: recognised here (Google, then Whisper on this PC) and run."""
        length = self._content_length(MAX_AUDIO)
        if not length:
            self.close_connection = True
            return self._json(400, {"error": "rekaman kosong atau terlalu panjang"})
        audio = self.rfile.read(length)
        started = time.time()
        heard = _transcribe(audio)
        print(f"[HUD HP] suara dikenali dalam {time.time() - started:.1f} dtk: {heard!r}")
        if not heard:
            return self._json(200, {"heard": "", "reply": "Maaf, suaranya tidak terdengar jelas. Coba lagi."})
        pc_voice = self.headers.get("X-PC-Voice", "1") != "0"
        if not pc_voice:
            note_phone_voice()
        return self._json(200, {"heard": heard, "reply": _command(heard, pc_voice), "quiet": _answered_on_pc()})

    def _listen(self):
        """Hands-free mode: one phrase the phone heard by itself. Only phrases that call "Digidaw" are acted on
        (checked here with the same local Whisper gate as the PC's own microphone); everything else is dropped.
        X-Armed: 1 = the phone just heard "Digidaw" alone, so this phrase is the command ("loose": it heard an
        alias like "digital", so the phrase has to look like a command)."""
        length = self._content_length(MAX_AUDIO)
        if not length:
            self.close_connection = True
            return self._json(400, {"error": "rekaman kosong atau terlalu panjang"})
        data = _audio_data(self.rfile.read(length))
        if data is None:
            return self._json(200, {"ignored": True})
        import core
        pc_voice = self.headers.get("X-PC-Voice", "1") != "0"
        armed = {"1": "1", "loose": "loose", "followup": "followup"}.get(self.headers.get("X-Armed", ""), "")
        if not armed:
            try:
                import local_stt
                import tts
                gate = local_stt.transcribe(data, local_stt.GATE_MODEL)
                if tts.is_speaking() and core.is_barge_stop(gate):
                    return self._json(200, {"heard": gate, "reply": _command(gate, pc_voice), "quiet": True})
                if not local_stt.mentions_wake(gate):
                    return self._json(200, {"ignored": True})
            except Exception:
                pass                             # no local Whisper: let Google decide
        heard = _recognize(data, prefer_wake=True)
        if heard and armed and _echo(heard):
            print(f"[HUD HP] terdengar suara Digidaw sendiri ({heard!r}), diabaikan")
            return self._json(200, {"ignored": True, "echo": True})
        what, command = core.classify_call(heard or "", armed)
        if what == "ignore":
            if heard and not armed:
                print(f"[HUD HP] terdengar {heard!r}, bukan panggilan — diabaikan")
            return self._json(200, {"ignored": True})
        clean_heard = re.sub(r"^(?:digidaw[\s,]+){2,}", "Digidaw, ", (heard or "").strip(), flags=re.I).rstrip(" ,")
        print(f"[HUD HP] dari HP: {clean_heard!r}" + ("" if what == "command" else " → menunggu perintah"))
        if not pc_voice:
            note_phone_voice()
        if what == "arm":                        # just "Digidaw": the next phrase is the command
            note_mobile_armed()
            try:
                import tts
                tts.prewarm()
            except Exception:
                pass
            return self._json(200, {"armed": True, "loose": command == "loose", "heard": clean_heard})
        clear_mobile_armed()
        return self._json(200, {"heard": command, "reply": _command(command, pc_voice), "quiet": _answered_on_pc()})

    def _stream_events(self):
        """Server-Sent Events for the phone HUD: instant status, media, timer, and alarm updates + 15 s keepalive."""
        import queue
        q = events.subscribe()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    ev = q.get(timeout=15)
                    t = ev.get("type", "")
                    if t in ("status", "media", "timers", "agenda", "alarm", "user", "digidaw", "alert", "lamp"):
                        payload = json.dumps({"type": t, "status": ev.get("status")})
                        self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                        self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, TimeoutError, OSError):
            pass
        finally:
            events.unsubscribe(q)

    def _stream_screen(self, width: int, fps: float, quality: int = 78, hd: bool = False):
        """The screen as a live multipart stream. Uses crisp high-quality JPEG while moving and refines to
        a 100% lossless PNG frame in HD fullscreen mode as soon as the screen settles (~0.45 s)."""
        sess = self._session_hash() or self.client_address[0]
        with _lock:
            my_gen = _stream_gen.get(sess, 0) + 1
            _stream_gen[sess] = my_gen
            if _streams["count"] >= MAX_STREAMS:
                return self._json(429, {"error": "Terlalu banyak tampilan layar terbuka."})
            _streams["count"] += 1
        _screen_in_use(self.client_address[0], "melihat layar")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=ddwframe")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            interval = 1.0 / max(1.0, min(fps, 6.0))
            last, last_sent, until = b"", 0.0, time.time() + STREAM_MAX_SECONDS
            still_since = time.time()
            refined_still = False
            last_temp_check = 0.0
            hot = False
            import system_control
            while time.time() < until and config.MOBILE_SCREEN and _stream_gen.get(sess) == my_gen:
                started = time.time()
                if started - last_temp_check > 5.0:
                    last_temp_check = started
                    cpu_temp = system_control.temperatures(gpu=False).get("cpu") or 0.0
                    hot = cpu_temp >= 78.0
                curr_width = width if hd else (int(width * 0.85) if hot else width)
                curr_q = max(72, quality - 6) if (hot and not hd) else quality
                frame = _grim_jpeg(curr_width, quality=curr_q)
                if frame and frame != last:
                    still_since = started
                    refined_still = False
                if frame and (frame != last or started - last_sent > 2.5):   # unchanged frames aren't resent
                    self.wfile.write(b"--ddwframe\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                     + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                    self.wfile.flush()
                    last, last_sent = frame, started
                elif hd and frame and not refined_still and started - still_since >= 0.45:
                    # Send one crisp lossless 1080p PNG frame once the desktop pauses moving
                    png = _grim_png(curr_width)
                    if png:
                        self.wfile.write(b"--ddwframe\r\nContent-Type: image/png\r\nContent-Length: "
                                         + str(len(png)).encode() + b"\r\n\r\n" + png + b"\r\n")
                        self.wfile.flush()
                        last_sent = started
                    refined_still = True
                still = started - still_since > STILL_AFTER and time.time() - _streams["poke"] > STILL_AFTER
                curr_interval = STILL_INTERVAL if still else (max(interval, 0.35) if hot else interval)
                wait_end = started + curr_interval
                while time.time() < wait_end and _stream_gen.get(sess) == my_gen:
                    time.sleep(min(0.1, max(0.0, wait_end - time.time())))
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            pass                                 # the phone left the Layar tab
        finally:
            with _lock:
                _streams["count"] = max(0, _streams["count"] - 1)

    def _login(self, pin: str):
        ip = self.client_address[0]
        now = time.time()
        with _lock:
            recent = [t for t in _tries.get(ip, []) if now - t < LOCK_SECONDS]
            _tries[ip] = recent
            if len(recent) >= MAX_TRIES:
                wait = int(LOCK_SECONDS - (now - recent[0]))
                return self._json(429, {"error": f"Terlalu banyak PIN salah. Coba lagi dalam {wait // 60 + 1} menit."})
        if not enabled() or not secrets.compare_digest(pin.strip().encode(), str(config.MOBILE_PIN).strip().encode()):
            with _lock:
                _tries.setdefault(ip, []).append(now)
                left = MAX_TRIES - len(_tries[ip])
                _save_lockouts()
            time.sleep(0.6)                        # slows guessing down further
            return self._json(403, {"error": f"PIN salah. Sisa {left} percobaan."})
        token = secrets.token_urlsafe(32)
        with _lock:
            if _tries.pop(ip, None) is not None:
                _save_lockouts()
            _sessions[_hash(token)] = now + SESSION_DAYS * 86400
            _save_sessions()
        cookie = f"{COOKIE}={token}; Max-Age={SESSION_DAYS * 86400}; Path=/; HttpOnly; Secure; SameSite=Strict"
        events.emit("toast", text=f"HP {ip} masuk ke HUD Digidaw.", level="info")
        return self._json(200, {"ok": True}, {"Set-Cookie": cookie})


class _Server(ThreadingHTTPServer):
    """HTTPS; the TLS handshake happens in each request's own thread, so a slow phone never blocks the others."""
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, context: ssl.SSLContext):
        self.tls = context
        super().__init__(address, handler)

    def finish_request(self, request, client_address):
        request.settimeout(30)
        try:
            request = self.tls.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return                          # plain http, or the phone hasn't accepted the certificate yet
        try:
            self.RequestHandlerClass(request, client_address, self)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, TimeoutError):
            pass                            # the phone left mid-answer (switched apps, screen off): nothing to do


# ───────────────────────────── actions ─────────────────────────────

def _query_int(query: dict, key: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int((query.get(key) or [str(default)])[0] or default)
    except ValueError:
        return default
    return max(lo, min(hi, v))


def _query_float(query: dict, key: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float((query.get(key) or [str(default)])[0] or default)
    except ValueError:
        return default
    return max(lo, min(hi, v)) if math.isfinite(v) else default


def _finite_float(val) -> float | None:
    try:
        f = float(val)
    except (ValueError, TypeError):
        return None
    return f if math.isfinite(f) else None


def _media(action: str, value=None) -> str:
    import media
    import system_control as sc
    if action == "volume" and value is not None:
        try:
            level = int(value)
        except (ValueError, TypeError):
            return "volume tidak valid"
        return sc.set_volume(level)
    if action == "volume_up":
        return sc.volume_up(10)
    if action == "volume_down":
        return sc.volume_down(10)
    if action == "mute":
        return sc.volume_mute()
    if action == "seek" and value is not None:
        sec = _finite_float(value)
        return media.media_control("seek", int(max(0, sec))) if sec is not None else "posisi tidak valid"
    if action in ("play", "pause", "toggle", "next", "previous", "forward", "rewind"):
        if action == "toggle":
            action = "pause" if (media.snapshot() or {}).get("playing") else "play"
        return media.media_control(action)
    return "aksi tidak dikenal"


_phone_voice: list[float] = []         # when the phone (set to "HP saja") accepted a spoken command
_mobile_armed_until: float = 0.0       # when the phone just heard "Digidaw" and is waiting for the user's command


def note_mobile_armed(seconds: float | None = None):
    global _mobile_armed_until
    span = seconds if seconds is not None else float(getattr(config, "WAKE_LISTEN_SECONDS", 10.0) or 10.0)
    with _lock:
        _mobile_armed_until = time.time() + span


def clear_mobile_armed():
    global _mobile_armed_until
    with _lock:
        _mobile_armed_until = 0.0


def is_armed() -> bool:
    with _lock:
        return time.time() < _mobile_armed_until


def note_phone_voice():
    now = time.time()
    with _lock:
        _phone_voice[:] = [t for t in _phone_voice if now - t < 60] + [now]


def phone_covers(queued_at: float) -> bool:
    """Did the phone, set to answer by itself, take the same spoken command the PC's microphone queued at
    `queued_at`? (Its phrase arrives a moment before or after: it first has to be cut, sent and recognised.)"""
    with _lock:
        return any(-6 <= t - queued_at <= 10 for t in _phone_voice)


def _echo(heard: str) -> bool:
    """While the phone listens on after an answer, it may hear that answer itself (from its own speaker or the
    PC's): a phrase that matches the latest reply is Digidaw's voice, not the user."""
    import difflib
    import re
    words = lambda t: re.sub(r"[^\w\s]", " ", t.lower()).split()
    said = words(heard)
    if not said:
        return False
    now = time.time()
    for e in reversed(list(events.history)):
        if e.get("type") != "digidaw" or now - e.get("ts", 0) > 45:
            continue
        reply = words(e.get("text", ""))
        if difflib.SequenceMatcher(None, said, reply).ratio() >= 0.6:
            return True
        if len(said) >= 3 and " ".join(said) in " ".join(reply):
            return True
    return False


_reply_info = threading.local()


def _answered_on_pc() -> bool:
    """The last _command() on this thread was a sentence the PC's own microphone had already caught and answered out
    loud: the phone shows the answer but doesn't say it again (the PC would hear it and answer its own words)."""
    return bool(getattr(_reply_info, "quiet", False))


def _command(text: str, pc_voice: bool = True) -> str:
    """Run a typed command like the HUD's text box and wait (up to 40 s) for Digidaw's answer.
    pc_voice=False: the PC stays quiet (the phone reads the answer out itself). A sentence the PC's own
    microphone also heard runs only once (core skips the later one and hands back the earlier answer)."""
    import hud_server
    _reply_info.quiet = False
    text = text.strip()
    if not text or not hud_server._handlers.get("command"):
        return ""
    done = hud_server._handlers["command"](text, "hp" if pc_voice else "hp-silent")
    # (waiting in the queue behind a voice command counts too: Digidaw's limit only starts when it is processed)
    deadline = time.time() + config.COMMAND_TIMEOUT_SECONDS + 20
    # answer the phone as soon as the reply text exists; "done" only comes after the PC has finished speaking it.
    # Only replies to THIS command: a voice command, "Sama-sama" or a reminder said meanwhile is not the answer.
    while time.time() < deadline:
        replies = [e.get("text", "") for e in list(events.history)
                   if e.get("type") == "digidaw" and e.get("cmd") == getattr(done, "id", None)]
        if replies:
            return replies[-1]
        if hasattr(done, "is_set") and done.is_set():
            _reply_info.quiet = getattr(done, "duplicate", "") == "pc" or bool(getattr(done, "quiet", False))
            return getattr(done, "reply", "") or "Perintah dikirim."
        time.sleep(0.1)
    return "Perintah dikirim."


# ───────────────────────────── remote (the same actions Digidaw already does by voice) ─────────────────────────────

def _remote_state() -> dict:
    """Open windows, workspaces and the user's favourite apps / sites, for the Remote tab."""
    import habits
    import linux_desktop as ld
    import persona
    import window_manager
    active = ld.active_address()
    windows = [{"id": w["hwnd"], "app": window_manager._app_label(w), "title": w["title"][:80],
                "workspace": w["workspace"], "active": w["hwnd"] == active} for w in window_manager.closable_windows()]
    apps = habits.favourites("app", 8) or ["firefox", "terminal", "file manager"]
    webs = habits.favourites("web", 6) or ["youtube", "tiktok", "instagram"]
    return {"windows": windows, "workspaces": ld.workspace_ids(), "active_workspace": ld.active_workspace_id(),
            "screen": bool(config.MOBILE_SCREEN),
            "favourites": [{"name": n, "label": persona.brand(n), "kind": "app"} for n in apps]
                          + [{"name": n, "label": persona.brand(n), "kind": "web"} for n in webs]}


def _window_action(action: str, address: str, workspace: str = "") -> str:
    import linux_desktop as ld
    import window_manager
    if action == "close_all":
        return window_manager.close_all_windows()
    w = ld.window_exists(address)
    if not w:
        return "Jendela itu sudah tidak ada."
    label = window_manager._app_label(w)
    if action == "focus":
        ld.focus(address)
        return f"{label} di depan."
    if action == "close":
        ld.close(address)
        return f"{label} ditutup."
    if action == "move" and workspace:
        ld.move_to_workspace(address, workspace)
        return f"{label} dipindah ke workspace {workspace}."
    return "Aksi tidak dikenal."


# ───────────────────────────── screen & input (only with MOBILE_SCREEN on) ─────────────────────────────

_screen_notice: dict[str, float] = {}       # ip -> last time the PC showed "a phone is using the screen"
SCREEN_NOTICE_EVERY = 300


def _screen_in_use(ip: str, what: str):
    """Make it visible on the PC that a phone is watching / controlling it (once per 5 minutes per phone)."""
    now = time.time()
    _streams["poke"] = now                   # input from the phone: the live picture goes back to full speed
    with _lock:
        if now - _screen_notice.get(ip, 0) < SCREEN_NOTICE_EVERY:
            return
        _screen_notice[ip] = now
    text = f"HP {ip} sedang {what} PC ini lewat HUD Digidaw."
    events.emit("toast", text=text, level="warning")
    try:
        import linux_desktop as ld
        ld.notify("Digidaw: layar diakses dari HP", text, "normal")
    except Exception:
        pass
    print(f"[HUD HP] {text}")


_screen_cache = {"at": 0.0, "width": 0, "jpeg": b""}
_screen_lock = threading.Lock()


def _screen_jpeg(width: int, quality: int = 84) -> bytes:
    """The PC's screen, scaled down for the phone (cached 0.4 s: quick polls share one capture)."""
    import io
    import linux_desktop as ld
    width = max(320, min(width, 1920))
    quality = max(35, min(int(quality), 95))
    with _screen_lock:
        if time.time() - _screen_cache["at"] < 0.4 and _screen_cache["width"] == width and _screen_cache.get("q") == quality:
            return _screen_cache["jpeg"]
        try:
            img = ld.grab_screen()
        except Exception:
            return b""
        if img.width > width:
            img.thumbnail((width, width * 2))
        out = io.BytesIO()
        save_kw = {"quality": quality, "optimize": True}
        if quality >= 85:
            save_kw["subsampling"] = 0
        img.save(out, "JPEG", **save_kw)
        _screen_cache.update(at=time.time(), width=width, q=quality, jpeg=out.getvalue())
        return _screen_cache["jpeg"]


_mouse = {"dev": None}
_mouse_lock = threading.Lock()


def _virtual_mouse():
    """A virtual mouse (uinput): on Wayland no program may move the real pointer, but a new input device can."""
    with _mouse_lock:
        if _mouse["dev"] is None:
            from evdev import UInput, ecodes as e
            _mouse["dev"] = UInput({e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL],
                                    e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE]}, name="digidaw-remote-mouse")
            time.sleep(0.3)                     # let the compositor pick the new device up
        return _mouse["dev"]


def _pointer(data: dict) -> bool:
    dx = dy = scroll = None
    if "dx" in data or "dy" in data:
        dx = _finite_float(data.get("dx", 0))
        dy = _finite_float(data.get("dy", 0))
        if dx is None or dy is None:
            return False
    if "scroll" in data:
        scroll = _finite_float(data["scroll"])
        if scroll is None:
            return False
    from evdev import ecodes as e
    try:
        ui = _virtual_mouse()
    except Exception as err:
        print(f"[HUD HP] mouse virtual tidak tersedia: {err}")
        return False
    if dx is not None and dy is not None:
        ui.write(e.EV_REL, e.REL_X, int(max(-400, min(400, dx))))
        ui.write(e.EV_REL, e.REL_Y, int(max(-400, min(400, dy))))
    if scroll is not None:
        ui.write(e.EV_REL, e.REL_WHEEL, int(max(-10, min(10, scroll))))
    click = str(data.get("click", ""))
    buttons = {"left": e.BTN_LEFT, "right": e.BTN_RIGHT, "middle": e.BTN_MIDDLE}
    if click in buttons or click == "double":
        button = buttons.get(click, e.BTN_LEFT)
        for _ in range(2 if click == "double" else 1):
            ui.write(e.EV_KEY, button, 1)
            ui.syn()
            ui.write(e.EV_KEY, button, 0)
            ui.syn()
            time.sleep(0.05)
    ui.syn()
    return True


KEYS = {"enter": "enter", "backspace": "backspace", "esc": "esc", "tab": "tab", "up": "up", "down": "down",
        "left": "left", "right": "right", "space": "space", "delete": "delete", "home": "home", "end": "end",
        "pageup": "pageup", "pagedown": "pagedown", "copy": "ctrl+c", "paste": "ctrl+v", "undo": "ctrl+z",
        "close_tab": "ctrl+w", "new_tab": "ctrl+t", "refresh": "f5", "fullscreen": "f11", "alt_tab": "alt+tab"}


def _key(data: dict) -> str:
    """Typed text (pasted into the focused window) or one named key / shortcut."""
    import system_control
    if data.get("text"):
        return system_control._paste_text(str(data["text"])[:2000], bool(data.get("enter")))
    combo = KEYS.get(str(data.get("key", "")))
    return system_control.press_keys(combo) if combo else "tombol tidak dikenal"


def _voice_pieces(text: str, sentence_split) -> list[str]:
    """Sentences, and a long first one cut at its first comma: the first sound comes from the first piece."""
    pieces = sentence_split(text) if len(text) > 110 else [text]
    first = pieces[0]
    if len(first) > 70:
        cut = first.find(", ", 25)
        if 0 < cut < len(first) - 15:
            pieces[0:1] = [first[:cut + 1], first[cut + 2:]]
        else:                                    # no comma: before a joining word ("... bumi | dan warna biru ...")
            m = re.search(r"(?<=.{30}) (?=(?:sehingga|dan|karena|tetapi|tapi|lalu|kemudian|namun|yang) )", first)
            if m and m.start() < len(first) - 15:
                pieces[0:1] = [first[:m.start()], first[m.end():]]
    return pieces


def _voice_audio(text: str) -> tuple[bytes, str]:
    """Digidaw's own voice (Edge, or the local fallback) for the phone, so a reply sounds the same as on the PC."""
    import tts
    text = tts.clean_for_speech(text)
    if not text:
        return b"", ""
    path, cached = tts.tts_engine._synthesize(text)
    if not path:
        return b"", ""
    try:
        return path.read_bytes(), "audio/wav" if path.suffix == ".wav" else "audio/mpeg"
    finally:
        if not cached:
            path.unlink(missing_ok=True)


def _audio_data(audio: bytes):
    """Phone audio (webm/opus, mp4/aac, wav ...) -> speech_recognition.AudioData at 16 kHz mono (None if too short)."""
    import speech_recognition as sr
    try:
        raw = subprocess.run(["ffmpeg", "-loglevel", "quiet", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", "16000",
                              "pipe:1"], input=audio, capture_output=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    if len(raw) < 16000:                        # under half a second
        return None
    return sr.AudioData(raw, 16000, 2)


def _recognize(data, prefer_wake: bool = False) -> str:
    """Google (Indonesian) first, Whisper on this PC as fallback. prefer_wake: among Google's alternatives take one
    that contains "Digidaw" or best matches a Digidaw command via `hearing.best_guess`."""
    import hearing
    import speech_recognition as sr
    import stt
    try:
        # the PC's kept-alive connection with its 7 s limit (a fresh Recognizer has no time limit at all: the phone
        # once waited 15.7 s for "Digidaw, digidaw")
        result = stt.stt_engine._google(data)
        options = [a.get("transcript", "").strip() for a in result.get("alternative", []) if a.get("transcript")] if isinstance(result, dict) else []
        if options:
            return hearing.best_guess(options, prefer_wake=prefer_wake).strip()
    except sr.UnknownValueError:
        # Google was reached cleanly and heard no speech: reuse the already-loaded gate model instead of spawning a +670 MB CPU base model
        try:
            import local_stt
            return local_stt.transcribe(data, local_stt.GATE_MODEL).strip() if local_stt.available(local_stt.GATE_MODEL) else ""
        except Exception:
            return ""
    except sr.RequestError:
        pass
    try:
        import local_stt
        model_size = local_stt.GATE_MODEL if local_stt._gate_on_gpu.get("size") else local_stt.OFFLINE_MODEL
        return local_stt.transcribe(data, model_size).strip()
    except Exception:
        return ""


def _transcribe(audio: bytes) -> str:
    data = _audio_data(audio)
    return _recognize(data) if data is not None else ""


MAX_STREAMS = 4                 # live screen streams at once (allows seamless card <-> fullscreen handoff)
STREAM_MAX_SECONDS = 15 * 60    # a forgotten open tab doesn't stream forever
_streams = {"count": 0, "poke": 0.0}     # poke: last touchpad / keyboard input from a phone
_stream_gen: dict[str, int] = {}         # session_hash -> latest stream generation (supersedes prior stream immediately)
STILL_AFTER = 3.0           # the screen hasn't changed for this long (and no input): a still picture
STILL_INTERVAL = 1.0        # ...then 1 check a second instead of 8 (every check runs grim: ~80 ms of CPU)
_monitor = {"width": 0}


def _grim_scale(width: int) -> float:
    if not _monitor["width"]:
        try:
            import linux_desktop as ld
            _monitor["width"] = sum(m.get("width", 0) for m in (ld._hypr_json("monitors") or [])) or 1920
        except Exception:
            _monitor["width"] = 1920
    # Snap near-native requests (>= 92% of monitor width) to 1.000 so grim skips fractional blur
    ratio = width / max(1, _monitor["width"])
    return 1.0 if ratio >= 0.92 else max(0.2, min(1.0, ratio))


def _grim_jpeg(width: int, quality: int = 84) -> bytes:
    """One frame of the screen as a crisp JPEG, mouse pointer included."""
    import shutil
    if not shutil.which("grim"):
        return _screen_jpeg(width, quality=quality)
    scale = _grim_scale(width)
    args = ["grim", "-c", "-t", "jpeg", "-q", str(max(35, min(int(quality), 95)))]
    if scale < 0.999:
        args += ["-s", f"{scale:.3f}"]
    args.append("-")
    try:
        r = subprocess.run(args, capture_output=True, timeout=5)
        return r.stdout if r.returncode == 0 else b""
    except (OSError, subprocess.TimeoutExpired):
        return b""


def _grim_png(width: int) -> bytes:
    """One lossless PNG frame of the PC screen (~60 ms) for razor-sharp text in fullscreen HD mode."""
    import shutil
    if not shutil.which("grim"):
        return b""
    scale = _grim_scale(width)
    args = ["grim", "-c", "-t", "png", "-l", "1"]
    if scale < 0.999:
        args += ["-s", f"{scale:.3f}"]
    args.append("-")
    try:
        r = subprocess.run(args, capture_output=True, timeout=5)
        return r.stdout if r.returncode == 0 else b""
    except (OSError, subprocess.TimeoutExpired):
        return b""


def start() -> bool:
    """Start the phone HUD when it is switched on and a PIN is set. Returns True when it runs."""
    global _server
    if not enabled():
        return False
    _load_sessions()
    with _lock:
        _load_lockouts()
    import mobile_push
    mobile_push.start()
    mobile_push.forget_sessions(set(_sessions))
    try:
        cert, key = _certificate()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        _server = _Server(("0.0.0.0", config.MOBILE_HUD_PORT), _Handler, context)
    except OSError as e:
        print(f"[HUD HP] port {config.MOBILE_HUD_PORT} tidak bisa dipakai: {e}")
        return False
    threading.Thread(target=_server.serve_forever, daemon=True, name="hud-hp").start()
    return True


def mobile_hud_info() -> str:
    """How to open Digidaw's HUD on a phone ('alamat HUD HP', 'buka Digidaw di HP', 'QR HUD HP'): opens a page
    with the address and a QR code to scan."""
    T = config.USER_TITLE
    if not config.MOBILE_HUD:
        return f"HUD untuk HP belum aktif, {T}. Nyalakan di Control Panel bagian HUD HP dan isi PIN-nya."
    if not str(config.MOBILE_PIN).strip():
        return f"HUD untuk HP butuh PIN dulu, {T}. Isi PIN di Control Panel bagian HUD HP."
    address = url()
    try:
        _open_qr_page(address)
        shown = " QR-nya saya tampilkan di layar."
    except Exception:
        shown = ""
    return f"Buka {address.removeprefix('http://').rstrip('/')} di browser HP yang tersambung ke Wi-Fi yang sama, {T}.{shown}"


def _open_qr_page(address: str):
    import segno
    import report_theme as rt
    # dark on white: some phone cameras can't read an inverted (light-on-dark) code
    svg = segno.make(address, error="m").svg_inline(scale=8, dark="#030a12", light="#ffffff", border=3)
    body = (f'<section class="hero" style="grid-template-columns:auto 1fr"><div style="background:#ffffff;padding:6px;'
            f'border-radius:14px;line-height:0">{svg}</div><div><h2>Pindai dengan kamera HP</h2><p>Atau ketik alamat ini di browser HP '
            f'(harus di Wi-Fi yang sama):</p><p style="font:600 22px JetBrains Mono,monospace;color:#a6e9ff;margin-top:10px">'
            f'{rt.esc(address)}</p><p style="margin-top:12px">Pertama kali, browser memperingatkan sertifikatnya (wajar: '
            f'sertifikat buatan Digidaw sendiri untuk Wi-Fi rumah). Pilih <b>Lanjutan → Lanjutkan ke situs</b>. Lalu masuk '
            f'dengan PIN dari Control Panel, dan izinkan mikrofon saat tombol mic pertama kali ditekan. Pilih '
            f'"Tambahkan ke layar utama" agar Digidaw jadi seperti aplikasi.</p></div></section>')
    page = rt.page("HUD Digidaw di HP", "Digidaw · Remote", "Kendalikan musik, agenda, dan perintah dari kasur", body)
    path = Path(config.LOG_DIR) / "hud_hp_qr.html"
    storage.write_atomic(path, page, mode=storage.PRIVATE)
    import oscompat
    oscompat.open_url(path.as_uri())


AI_TOOLS = [mobile_hud_info]
