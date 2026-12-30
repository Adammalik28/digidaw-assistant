"""
Holographic HUD server.

Serves hud/index.html on http://127.0.0.1:<HUD_PORT> and streams live events to it with
Server-Sent Events; the page can send typed commands and button actions back.

Security: bound to localhost only, the Host header is checked (blocks DNS-rebinding), and every
API call needs a random per-session token that is only embedded in the page itself, so other
websites open in your browser cannot send commands to DIGIDAW
"""
import json
import shlex
import time
import queue
import secrets
import threading
import os
import re
import datetime
import subprocess
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

import psutil

import config
import events
import oscompat

TOKEN = secrets.token_urlsafe(24)
_DEFAULT_TOKEN_FILE = config.LOG_DIR / "hud_token"
TOKEN_FILE = _DEFAULT_TOKEN_FILE
HUD_FILE = config.BASE_DIR / "hud" / "index.html"
AGENDA_FILE = HUD_FILE.parent / "agenda.html"
AGENDA_TITLE = "Agenda Digidaw"
NOTES_FILE = HUD_FILE.parent / "notes.html"
NOTES_TITLE = "Catatan Digidaw"
COMMANDS_FILE = HUD_FILE.parent / "commands.html"
COMMANDS_TITLE = "Daftar Perintah Digidaw"
KEYBOARD_FILE = HUD_FILE.parent / "keyboard.html"
KEYBOARD_TITLE = "Pengaturan Keyboard Digidaw"
GESTURE_MENU_FILE = HUD_FILE.parent / "gesture.html"
GESTURE_MENU_TITLE = "Menu Perintah Gestur Digidaw"
GESTURE_PIP_FILE = HUD_FILE.parent / "gesture_pip.html"
GESTURE_PIP_TITLE = "DIGIDAW Gestur"
GRAPH_FILE = HUD_FILE.parent / "graph.html"
GRAPH_TITLE = "Jaringan Otak Digidaw"
HUD_PROFILE_DIR = Path(config.STATE_DIR) / "data" / "hud_browser"
HUD_PROFILE_NAME = "Digidaw"
ALLOWED_HOSTS = {f"127.0.0.1:{config.HUD_PORT}", f"localhost:{config.HUD_PORT}"}

_handlers = {"command": None, "action": None}
_latest = {"stats": {}, "stats_at": 0.0, "media": {}, "weather": {}}
_server = None
_pending_section = {"name": ""}    # the Control Panel part to show once a HUD just being opened has loaded


def url() -> str:
    return f"http://127.0.0.1:{config.HUD_PORT}/"


# ───────────────────────────── live data ─────────────────────────────

_net_prev = None


def _stats() -> dict:
    global _net_prev
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(oscompat.system_disk())
    battery = psutil.sensors_battery()
    net = psutil.net_io_counters()
    now = time.time()
    down = up = 0.0
    if _net_prev:
        dt = max(now - _net_prev[0], 0.1)
        down = (net.bytes_recv - _net_prev[1]) / dt / 1024
        up = (net.bytes_sent - _net_prev[2]) / dt / 1024
    _net_prev = (now, net.bytes_recv, net.bytes_sent)
    import system_control
    return {
        "cpu": psutil.cpu_percent(None), "ram": mem.percent,
        "ram_used": round((mem.total - mem.available) / 1024 ** 3, 1), "ram_total": round(mem.total / 1024 ** 3, 1),   # (what the percentage counts, and what Digidaw says)
        "gpu": system_control.gpu_info(), "cpu_temp": system_control.temperatures(gpu=False).get("cpu"),
        "disk": disk.percent, "disk_free": round(disk.free / 1024 ** 3),
        "battery": battery.percent if battery else None,
        "plugged": battery.power_plugged if battery else None,
        "down": round(down, 1), "up": round(up, 1),
        "uptime": int(now - psutil.boot_time()), "processes": len(psutil.pids()),
        "local_ai": _local_ai(),
    }


def _local_ai() -> dict:
    """The local brain (Ollama) for the HUD's top bar: off when Digidaw runs on Gemini only."""
    if config.BRAIN_MODE == "gemini":
        return {"state": "off", "model": ""}
    import local_llm
    ok = local_llm.available()          # cached for 30 s: cheap to call every stats tick
    return {"state": "ok" if ok else "down", "model": config.LOCAL_MODEL, "mode": config.BRAIN_MODE,
            "reason": "" if ok else local_llm.status_reason()}


def _broadcast_loop():
    """Push live system/media telemetry to connected HUD/mobile clients every 2 s; when no client is open,
    stay asleep and skip expensive psutil/GPU/media polling altogether (only refreshing weather every 30 min)."""
    import media
    import ai_skills
    tick = 0
    last_weather = 0.0
    psutil.cpu_percent(None)
    while True:
        if events.has_subscribers():
            time.sleep(2)
        else:
            # Sleep up to 15 s when nobody has the HUD open; wakes immediately on subscribe()
            events.wait_for_subscriber(15.0)
        tick += 1
        now = time.time()
        try:
            if events.has_subscribers():
                _latest["stats"] = _stats()
                _latest["stats_at"] = now
                events.emit("stats", **_latest["stats"])
                if tick % 2 == 0:
                    snap = media.snapshot()
                    if snap != _latest["media"]:
                        _latest["media"] = snap
                        events.emit("media", **snap)
                if tick % AI_STATUS_TICKS == 0:
                    _emit_ai_status()
                    _emit_self_health()
            if now - last_weather > 1800 or (not _latest["weather"] and now - last_weather > 120):
                last_weather = now
                data = ai_skills.weather_data()
                if data:
                    _latest["weather"] = data
                    if events.has_subscribers():
                        events.emit("weather", **data)
        except Exception:
            continue


AI_STATUS_TICKS = 5                    # the "Koneksi AI" panel is refreshed every 10 s while a HUD is open (2 s per tick)


def _emit_ai_status():
    try:
        import ai_status
        events.emit("ai_status", **ai_status.snapshot())
    except Exception as e:
        import diag
        diag.warn_once("hud.ai_status", "status AI untuk HUD tidak terbaca", e)


def _emit_self_health():
    try:
        import self_health
        events.emit("self_health", **self_health.snapshot(force=False))
    except Exception:
        pass


LOCATIONS = ("projects", "generate", "images", "files", "notes", "screenshots", "focus")


def _location(key: str):
    import project_builder
    import system_control
    import generator
    if key == "projects":
        return project_builder._projects_root()
    if key == "generate":
        return generator.output_root()
    if key in ("images", "files"):
        folder = generator.output_root() / generator.KIND_FOLDER["image" if key == "images" else "file"]
        folder.mkdir(parents=True, exist_ok=True)
        return folder
    if key == "notes":
        return system_control._notes_dir()
    if key == "screenshots":
        from pathlib import Path
        return Path(config.SCREENSHOT_DIR) if config.SCREENSHOT_DIR else system_control._known_folder("pictures") / "Screenshots"
    if key == "focus":
        return system_control._focus_project_dir()
    return None


def workspace() -> dict:
    """Everything the HUD's Lokasi / Project / Generate / Keamanan panels show."""
    import time as _time
    import project_builder
    import generator
    import security_scan
    import project_versions
    out = {}
    try:
        projects = project_builder.all_projects()
        running = {f for f, p in project_builder._servers.items() if p.poll() is None}
        out["projects"] = [{"name": p.get("name") or os.path.basename(p["folder"]), "folder": p["folder"],
                            "url": p.get("url") or "", "status": p.get("status") or "", "updated": p.get("updated") or 0,
                            "running": p["folder"] in running, "versions": len(project_versions.load(p["folder"]))}
                           for p in projects[:6]]
        out["project_count"] = len(projects)
    except Exception:
        out["projects"], out["project_count"] = [], 0
    locations = {}
    for key in ("projects", "generate", "notes", "screenshots", "focus"):
        try:
            path = _location(key)
            locations[key] = str(path) if path else ""
        except Exception:
            locations[key] = ""
    out["locations"] = locations
    try:
        out["generate"] = generator.snapshot() | {"counts": generator.counts()}
    except Exception:
        out["generate"] = {"jobs": [], "results": [], "counts": {}}
    state = security_scan._load_state()
    days = config.SECURITY_AUTO_SCAN_DAYS
    out["security"] = {"score": state.get("score"), "last_scan": state.get("last_scan") or 0,
                       "issues": len(state.get("keys") or []), "running": security_scan._state["running"],
                       "auto_days": days, "download_guard": config.DOWNLOAD_GUARD,
                       "next_scan": (state.get("last_scan") or _time.time()) + days * 86400 if days else 0,
                       "has_report": bool(state.get("report"))}
    return out


def snapshot() -> dict:
    import system_control
    now = time.time()
    if not _latest["stats"] or now - float(_latest.get("stats_at", 0.0)) > 5.0:
        try:
            _latest["stats"] = _stats()
            _latest["stats_at"] = now
        except Exception:
            pass
    return {
        "state": events.state, "history": list(events.history), "stats": _latest["stats"],
        "media": _latest["media"], "weather": _latest["weather"],
        "timers": system_control.timers_snapshot(), "user_title": config.USER_TITLE,
        "agenda": __import__("agenda").snapshot(),
        "build": __import__("project_builder").snapshot(),
        "workspace": workspace(),
        "hotkey": config.PUSH_TO_TALK_HOTKEY.upper(),
        "ai": __import__("llm").health(),
        "esc_to_talk": config.ESC_TO_TALK,
        "shortcuts": __import__("habits").shortcuts(),
        "routines": __import__("protocols").for_hud(),
        "ai_status": _ai_status(),
        "self_health": _self_health(),
        "setup_needed": __import__("setup_manager").is_setup_needed(),
        "gesture": __import__("gesture_mouse").status(),
    }


def _ai_status() -> dict:
    try:
        return __import__("ai_status").snapshot()
    except Exception:
        return {}


def _self_health(force: bool = False) -> dict:
    try:
        return __import__("self_health").snapshot(force=force)
    except Exception:
        return {}


WAYBAR_STATES = {
    "idle": ("#4ad4ff", "Siaga Aktif", ""),
    "listening": ("#52e5a6", "Mendengarkan", "Mendengar"),
    "thinking": ("#ffb44f", "Berpikir", "Berpikir"),
    "speaking": ("#4ad4ff", "Berbicara", "Bicara"),
    "paused": ("#98989d", "Mode Senyap", ""),
}


def _write_token_file():
    """Write per-session HUD token to a 0600 user-only file so local Waybar scripts can authenticate safely."""
    if os.environ.get("SDL_AUDIODRIVER") == "dummy" and TOKEN_FILE == _DEFAULT_TOKEN_FILE:
        return
    try:
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(TOKEN_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(TOKEN)
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass


def waybar_snapshot() -> dict:
    """Compact status JSON for Hyprland Waybar (`custom/digidaw`)."""
    import html as _html
    status = str(events.state.get("status") or "idle")
    accent, state_label, short_text = WAYBAR_STATES.get(status, WAYBAR_STATES["idle"])
    if status == "paused" and events.state.get("boot_dormant"):
        state_label = 'Siaga Awal · ucapkan "Digidaw aktif"'
    head = (f"<span color='{accent}'><b>◉ DIGIDAW</b></span>  "
            f"<span color='#8e8e93'>·</span>  <span color='#f5f5f7'><b>{_html.escape(state_label)}</b></span>")
    details: list[str] = []

    # Active timers / reminders / alarms
    try:
        import alarms
        active_items = [i for i in alarms.snapshot() if i.get("kind") != "action"]
        for item in active_items[:3]:
            lbl = _html.escape(str(item.get("label") or item.get("kind", "pengingat")))
            raw_when = str(item.get("time") or "")
            if not raw_when and item.get("due"):
                raw_when = str(item["due"])[11:16]
            when = _html.escape(raw_when)
            line = f"{when} — {lbl}" if when and lbl and lbl != when else (when or lbl)
            details.append(f"<span color='#ffb44f'>⏰</span>  {line}")
    except Exception:
        pass

    # Unread chat notifications & missed calls
    unread_count = 0
    missed_calls = 0
    unread_msgs = 0
    try:
        import notifications
        for i in notifications._fresh():
            if i.get("read"):
                continue
            if notifications.is_call(i):
                missed_calls += 1
            elif notifications._is_chat(i.get("app", "")):
                unread_msgs += 1
        unread_count = missed_calls + unread_msgs
    except Exception:
        pass

    # Active media
    media_snap = _latest.get("media") or {}
    if media_snap.get("playing") and media_snap.get("title"):
        details.append(f"<span color='#4ad4ff'>♪</span>  {_html.escape(str(media_snap['title'])[:48])}")
    if missed_calls:
        details.append(f"<span color='#ff9f43'>📞</span>  {missed_calls} panggilan tak terjawab")
    if unread_msgs:
        details.append(f"<span color='#64d2ff'>●</span>  {unread_msgs} pesan belum dibaca")
    local_info = (_latest.get("stats") or {}).get("local_ai") or {}
    if local_info.get("state") == "ok":
        details.append(f"<span color='#52e5a6'>◆</span>  Otak Lokal: {_html.escape(str(local_info.get('model', '')))}")

    # Live Gesture Mode badge & tooltip status
    gesture_on = False
    try:
        import gesture_mouse as gm
        if gm.is_active():
            g = gm.status()
            gesture_on = True
            pose_key = str(g.get("pose") or "ready")
            pose_lbl = g.get("yield_label") or gm.POSE_LABELS_ID.get(pose_key, pose_key.upper())
            pose_col = (
                "#34d399" if pose_key in ("pinch", "click", "double_click", "drag", "right_click", "middle_click")
                else "#fbbf24" if pose_key in ("scroll", "volume")
                else "#a78bfa" if pose_key in ("zoom", "swipe", "peace", "voice")
                else "#8e8e93" if pose_key in ("pause", "yield", "idle")
                else "#4ad4ff"
            )
            mode_lbl = "Trackpad" if g.get("mode") == "relative" else "Absolut"
            prof_lbl = gm.PROFILE_LABELS_ID.get(str(g.get("profile") or "desktop"), "DESKTOP").title()
            sens_val = int(g.get("sensitivity") or getattr(config, "GESTURE_SENSITIVITY", 22) or 22)
            hand_lbl = {"Right": " · Kanan", "Left": " · Kiri"}.get(str(g.get("hand") or ""), "")
            details.append(
                f"<span color='{pose_col}'>✋</span>  Gestur: <span color='{pose_col}'><b>{_html.escape(pose_lbl)}</b></span>"
                f" · {mode_lbl} · {prof_lbl} (S:{sens_val}){hand_lbl}"
            )
            gesture_icon = "✋⏸" if pose_key in ("pause", "yield") else "✋"
    except Exception:
        gesture_icon = "✋"

    footer = "<span color='#8e8e93'><small>Klik Kiri: Bicara  ·  Tengah: HUD  ·  Kanan: Mode Senyap</small></span>"
    lines = [head]
    if details:
        lines.append("\n".join(details))
    lines.append(footer)

    text = short_text if short_text else "\u00a0"
    if gesture_on:
        text = f"{gesture_icon} {short_text}" if short_text else gesture_icon
    return {"text": text, "tooltip": "\n\n".join(lines), "class": status, "alt": status}


# ───────────────────────────── HTTP handler ─────────────────────────────

class _Handler(BaseHTTPRequestHandler):
    server_version = "DIGIDAW-HUD"

    def log_message(self, *args):
        pass

    def _host_ok(self) -> bool:
        return (self.headers.get("Host") or "").lower() in ALLOWED_HOSTS

    def _origin_ok(self) -> bool:
        """Reject cross-site requests originating from external websites, cross-port local apps, or null/file origins."""
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if fetch_site and fetch_site not in ("same-origin", "none"):
            return False
        origin = self.headers.get("Origin") or ""
        if origin:
            if origin.strip().lower() == "null":
                return False
            try:
                host = urlparse(origin).netloc.lower()
                if not host or host not in ALLOWED_HOSTS:
                    return False
            except Exception:
                return False
        referer = self.headers.get("Referer") or ""
        if referer:
            try:
                host = urlparse(referer).netloc.lower()
                if not host or host not in ALLOWED_HOSTS:
                    return False
            except Exception:
                return False
        return True

    def _cookie_token(self) -> str:
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "digidaw_hud_token" and value:
                return value
        return ""

    def _token_ok(self, query: dict | None = None, *, allow_cookie: bool = False) -> bool:
        token = self.headers.get("X-Digidaw-Token") or (query or {}).get("token", [""])[0]
        if not token and allow_cookie:
            token = self._cookie_token()
        return bool(token) and secrets.compare_digest(token, TOKEN)

    def _send(self, code: int, body: bytes, content_type: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline' data: blob:; connect-src 'self' ws: wss:; frame-ancestors 'none';")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code: int, obj, extra: dict | None = None):
        self._send(code, json.dumps(obj, default=str).encode("utf-8"), "application/json", extra=extra)

    def do_GET(self):
        if not self._host_ok() or not self._origin_ok():
            return self._json(403, {"error": "forbidden"})
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        # Never set a host-scoped cookie on 127.0.0.1 (RFC 6265 shares cookies across ports!); pages embed TOKEN directly
        if parsed.path in ("/", "/index.html"):
            page = HUD_FILE.read_text(encoding="utf-8").replace("__DIGIDAW_TOKEN__", TOKEN)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if parsed.path == "/studio":
            page = (HUD_FILE.parent / "studio.html").read_text(encoding="utf-8").replace("__DIGIDAW_TOKEN__", TOKEN)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if parsed.path == "/agenda":
            page = AGENDA_FILE.read_text(encoding="utf-8").replace("__DIGIDAW_TOKEN__", TOKEN)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if parsed.path == "/notes":
            page = NOTES_FILE.read_text(encoding="utf-8").replace("__DIGIDAW_TOKEN__", TOKEN)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if parsed.path == "/commands":
            page = COMMANDS_FILE.read_text(encoding="utf-8").replace("__DIGIDAW_TOKEN__", TOKEN)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if parsed.path == "/keyboard":
            page = KEYBOARD_FILE.read_text(encoding="utf-8").replace("__DIGIDAW_TOKEN__", TOKEN)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if parsed.path == "/gesture":
            page = GESTURE_MENU_FILE.read_text(encoding="utf-8").replace("__DIGIDAW_TOKEN__", TOKEN)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if parsed.path == "/gesture-pip":
            page = GESTURE_PIP_FILE.read_text(encoding="utf-8").replace("__DIGIDAW_TOKEN__", TOKEN)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if parsed.path == "/graph":
            page = GRAPH_FILE.read_text(encoding="utf-8").replace("__DIGIDAW_TOKEN__", TOKEN)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if parsed.path == "/obsidian-tasks":
            page = (HUD_FILE.parent / "obsidian_tasks.html").read_text(encoding="utf-8").replace("__DIGIDAW_TOKEN__", TOKEN)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if not self._token_ok(query):
            return self._json(401, {"error": "unauthorized"})
        if parsed.path == "/api/events":
            return self._stream()
        if parsed.path == "/api/state":
            return self._json(200, snapshot())
        if parsed.path == "/api/waybar":
            return self._json(200, waybar_snapshot())
        if parsed.path == "/api/notes":
            return self._json(200, _notes_data())
        if parsed.path == "/api/ai":
            return self._json(200, _ai_status())
        if parsed.path == "/api/self-health":
            return self._json(200, _self_health(force=True))
        if parsed.path == "/api/keyboard-light":
            import keyboard_light
            return self._json(200, keyboard_light.status())
        if parsed.path == "/api/studio":
            from digidaw import studio
            section = query.get("view", ["overview"])[0]
            views = {"overview": studio.overview, "memory": studio.context,
                     "meter": studio.listening.snapshot, "versions": studio.resilience.versions}
            if section not in views:
                return self._json(400, {"error": "Bagian tidak dikenal."})
            try:
                return self._json(200, {"data": views[section]()})
            except (ValueError, TypeError, KeyError, OSError):
                return self._json(500, {"error": "Data belum bisa dibaca. Jalankan pemeriksaan."})
        if parsed.path == "/api/settings":
            import settings
            return self._json(200, {"fields": settings.schema(), "base_dir": str(config.BASE_DIR)})
        if parsed.path == "/api/setup/status":
            import setup_manager
            return self._json(200, setup_manager.readiness_status(probe_ollama=True))
        if parsed.path == "/api/agenda":
            import agenda
            return self._json(200, agenda.page_data())
        if parsed.path == "/api/routines":
            import routines
            return self._json(200, routines.page_data())
        if parsed.path == "/api/workspace-sessions":
            import workspace_sessions
            return self._json(200, {"items": workspace_sessions.snapshot()})
        if parsed.path == "/api/memory":
            import agent_monitor
            import memory
            import obsidian_notes
            facts = memory.all_facts()
            projects = agent_monitor._discover_projects()[:12]
            return self._json(200, {
                "facts": facts,
                "projects": projects,
                "project_dir": str(config.PROJECT_DIR or ""),
                "projects_root": str(config.PROJECTS_ROOT or ""),
                "priority_contacts": list(getattr(config, "PRIORITY_CONTACTS", []) or []),
                "obsidian": obsidian_notes.obsidian_status(),
            })
        if parsed.path == "/api/obsidian/tasks":
            import obsidian_notes
            return self._json(200, obsidian_notes.task_board())
        if parsed.path == "/api/obsidian/graph":
            import obsidian_notes
            inc_tags = query.get("tags", ["1"])[0] != "0"
            inc_mem = query.get("memories", ["0"])[0] == "1"
            return self._json(200, obsidian_notes.build_graph(include_tags=inc_tags, include_memories=inc_mem))
        if parsed.path == "/api/alarm-sounds":
            import alarm_sounds
            return self._json(200, {"sounds": alarm_sounds.listing(), "current": config.ALARM_SOUND,
                                    "max_mb": alarm_sounds.MAX_BYTES // 1024 // 1024, "preview_seconds": alarm_sounds.PREVIEW_SECONDS,
                                    "formats": sorted(alarm_sounds.EXTENSIONS)})
        if parsed.path == "/api/workspace":
            return self._json(200, workspace())
        if parsed.path == "/api/generated-file":
            import generator
            item = generator.find_result(query.get("id", [""])[0])
            if not item or not item.get("is_image") or not os.path.isfile(item["path"]):
                return self._json(404, {"error": "not found"})
            ext = os.path.splitext(item["path"])[1].lower().lstrip(".")
            mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp",
                    "gif": "image/gif", "bmp": "image/bmp"}.get(ext, "application/octet-stream")
            with open(item["path"], "rb") as f:
                return self._send(200, f.read(), mime)
        if parsed.path == "/api/project-preview":
            import project_builder
            job = project_builder._jobs.get(query.get("id", [""])[0])
            image = project_builder.preview_path(job["folder"]) if job else None
            if not image or not image.is_file():
                return self._json(404, {"error": "no preview"})
            return self._send(200, image.read_bytes(), "image/png")
        if parsed.path == "/api/gesture/preview":
            import gesture_mouse
            if not gesture_mouse.is_active():
                return self._json(404, {"error": "inactive"})
            jpg = gesture_mouse.get_preview_jpeg()
            if not jpg:
                return self._send(204, b"", "image/jpeg")
            return self._send(200, jpg, "image/jpeg")
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok() or not self._origin_ok() or not self._token_ok():
            return self._json(403, {"error": "forbidden"})
        path = urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._json(400, {"error": "bad content-length"})
        if length < 0:
            return self._json(400, {"error": "bad content-length"})
        if path == "/api/alarm-sounds/upload":
            return self._upload_alarm_sound(length)
        if path == "/api/setup/gcal-upload":
            return self._upload_gcal_client(length)
        max_len = 220_000 if path == "/api/obsidian" else 20_000
        if length > max_len:
            return self._json(413, {"error": "too large"})
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json(400, {"error": "bad json"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "bad json"})
        if path == "/api/studio":
            from digidaw import studio
            try:
                return self._json(200, {"ok": True, **studio.change(data)})
            except ValueError as error:
                return self._json(400, {"error": str(error)})
            except OSError:
                return self._json(500, {"error": "Penyimpanan gagal. Periksa ruang dan izin folder."})
        if path == "/api/notes/create":
            return self._json(200, _create_note(data))
        if path == "/api/notes/save":
            return self._json(200, _save_note(data))
        if path == "/api/notes/delete":
            return self._json(200, _delete_note(data))
        if path == "/api/notes/open_external":
            return self._json(200, _open_note_external(data))
        if path == "/api/command":
            text = data.get("text")
            if not isinstance(text, str) or not text.strip() or len(text.strip()) > 2000:
                return self._json(400, {"ok": False, "error": "Isi perintah sepanjang 1–2000 karakter."})
            handler = _handlers["command"]
            if not handler:
                return self._json(503, {"ok": False, "error": "Digidaw belum siap menerima perintah."})
            handler(text.strip(), "hud")
            return self._json(200, {"ok": True})
        if path == "/api/action":
            action = str(data.get("action", ""))[:80]
            if action.startswith("open_location:"):
                path = _location(action.split(":", 1)[1]) if action.split(":", 1)[1] in LOCATIONS else None
                if path:
                    os.makedirs(path, exist_ok=True)
                    oscompat.open_folder(path)
                return self._json(200, {"ok": bool(path)})
            if action.startswith(("open_result:", "reveal_result:")):
                import generator
                item = generator.find_result(action.split(":", 1)[1])
                if item and os.path.exists(item["path"]):
                    if action.startswith("open_result:"):
                        oscompat.open_path(item["path"])
                    else:
                        oscompat.reveal(item["path"])
                return self._json(200, {"ok": bool(item)})
            if action in ("open_logs", "open_folder"):
                folder = config.LOG_DIR if action == "open_logs" else config.BASE_DIR
                folder.mkdir(exist_ok=True)
                oscompat.open_folder(folder)
            elif action == "open_hud":
                open_window()
            elif action == "open_keyboard":
                return self._json(200, {"ok": open_keyboard_menu()})
            elif action in ("open_gesture_menu", "gesture:menu"):
                return self._json(200, {"ok": open_gesture_menu()})
            elif action.startswith("open_setup_link:"):
                import setup_manager
                url_target = setup_manager.SETUP_LINKS.get(action.split(":", 1)[1])
                if url_target:
                    oscompat.open_url(url_target)
                return self._json(200, {"ok": bool(url_target)})
            elif action.startswith("focus_agent:"):
                import agent_monitor
                return self._json(200, {"ok": True, "message": agent_monitor.focus_agent(action.split(":", 1)[1])})
            elif action == "toggle_gesture":
                import gesture_mouse
                msg = gesture_mouse.toggle()
                return self._json(200, {"ok": True, "message": msg, "gesture": gesture_mouse.status()})
            elif action == "gesture:stop":
                import gesture_mouse
                msg = gesture_mouse.stop()
                return self._json(200, {"ok": True, "message": msg, "gesture": gesture_mouse.status()})
            elif action == "gesture:calibrate":
                import gesture_mouse
                msg = gesture_mouse.calibrate(reset=False)
                return self._json(200, {"ok": True, "message": msg, "gesture": gesture_mouse.status()})
            elif action == "gesture:reset_cal":
                import gesture_mouse
                msg = gesture_mouse.calibrate(reset=True)
                return self._json(200, {"ok": True, "message": msg, "gesture": gesture_mouse.status()})
            elif action in ("gesture:cal_tl", "gesture:cal_br"):
                import gesture_mouse
                res = gesture_mouse.calibrate_corner("tl" if action.endswith("_tl") else "br")
                return self._json(200, {**res, "gesture": gesture_mouse.status()})
            elif action == "gesture:mode":
                import gesture_mouse
                msg = gesture_mouse.switch_cursor_mode()
                return self._json(200, {"ok": True, "message": msg, "gesture": gesture_mouse.status()})
            elif action == "gesture:profile" or action.startswith("gesture:profile:"):
                import gesture_mouse
                prof = action.split(":", 2)[2] if action.count(":") >= 2 else ""
                msg = gesture_mouse.set_profile(prof)
                return self._json(200, {"ok": True, "message": msg, "gesture": gesture_mouse.status()})
            elif action == "gesture:sens_up":
                import gesture_mouse
                msg = gesture_mouse.gesture_sensitivity(delta=2)
                return self._json(200, {"ok": True, "message": msg, "gesture": gesture_mouse.status()})
            elif action == "gesture:sens_down":
                import gesture_mouse
                msg = gesture_mouse.gesture_sensitivity(delta=-2)
                return self._json(200, {"ok": True, "message": msg, "gesture": gesture_mouse.status()})
            elif action == "gesture:pip":
                import gesture_mouse
                ok = open_gesture_pip()
                return self._json(200, {"ok": ok, "gesture": gesture_mouse.status()})
            elif action == "self_health:refresh":
                import self_health
                snap = self_health.snapshot(force=True)
                self_health.emit_hud(force=False)
                return self._json(200, {"ok": True, "self_health": snap})
            elif action == "self_health:heal" or action.startswith("self_health:heal:"):
                import self_health
                target = action.split(":", 2)[2] if action.count(":") >= 2 and action.split(":", 2)[2] else "all"
                res = self_health.attempt_heal(target)
                return self._json(200, {"ok": res["ok"], "message": res["message"], "self_health": res.get("health")})
            elif action == "self_health:clear":
                import diag
                import self_health
                removed = diag.clear_resolved()
                snap = self_health.snapshot(force=True)
                self_health.emit_hud(force=False)
                return self._json(200, {"ok": True, "removed": removed, "self_health": snap})
            elif action.startswith("self_health:dismiss:"):
                import diag
                import self_health
                ok = diag.resolve_by_id(action.split(":", 2)[2])
                snap = self_health.snapshot(force=True)
                self_health.emit_hud(force=False)
                return self._json(200, {"ok": ok, "self_health": snap})
            elif action.startswith("open_project_path:"):
                import agent_monitor
                import pc_control
                target = action.split(":", 1)[1].strip()
                allowed = {str(p["path"]) for p in agent_monitor._discover_projects()}
                if target in allowed and os.path.isdir(target):
                    pc_control.open_terminal_in(target)
                    return self._json(200, {"ok": True})
                return self._json(400, {"ok": False, "error": "folder tidak diizinkan"})
            elif action == "open_obsidian_tasks":
                return self._json(200, {"ok": _show_task_board()})
            elif action == "open_knowledge_graph":
                ok = open_graph_window()
                return self._json(200, {"ok": ok})
            elif action == "self_health:antigravity":
                import self_health
                msg = self_health.diagnose_digidaw_with_antigravity()
                return self._json(200, {"ok": True, "message": msg})
            elif _handlers["action"]:
                threading.Thread(target=_handlers["action"], args=(action,), daemon=True).start()
            return self._json(200, {"ok": True})
        if path == "/api/settings":
            import settings
            try:
                result = settings.save(data.get("values", data), clear_mobile_pin=data.get("clear_mobile_pin", False))
            except (ValueError, TypeError) as e:
                return self._json(400, {"error": str(e)})
            except OSError:
                return self._json(500, {"error": "Pengaturan gagal disimpan. Periksa izin folder dan ruang disk."})
            events.emit("settings", changed=result["changed"])
            return self._json(200, {"ok": True, **result, "fields": settings.schema()})
        if path == "/api/agenda":
            return self._json(200, self._agenda_change(data))
        if path == "/api/memory":
            import memory
            import settings
            op = str(data.get("op") or "")
            if op == "add":
                fact = str(data.get("fact") or "").strip()[:300]
                if not fact:
                    return self._json(400, {"ok": False, "error": "Isi fakta tidak boleh kosong."})
                msg = memory.add(fact)
                return self._json(200, {"ok": True, "message": msg, "facts": memory.all_facts()})
            if op == "delete":
                fact = str(data.get("fact") or "").strip()
                ok = bool(memory.change_exact(fact, deleting=True)) if fact else False
                return self._json(200, {"ok": ok, "facts": memory.all_facts()})
            if op == "set_project_dir":
                pdir = str(data.get("path") or "").strip()
                if pdir and not os.path.isdir(os.path.expanduser(pdir)):
                    return self._json(400, {"ok": False, "error": "Folder proyek tidak ditemukan."})
                settings.save({"PROJECT_DIR": pdir})
                return self._json(200, {"ok": True, "project_dir": pdir})
            return self._json(400, {"ok": False, "error": "Operasi memori tidak dikenal."})
        if path == "/api/obsidian":
            import obsidian_notes
            op = str(data.get("op") or "").strip()
            rel = str(data.get("rel") or "")
            revision = str(data.get("revision") or "")
            if (op in {"toggle_task", "set_due", "save_body"} or (op == "add_task" and rel)) and not revision:
                return self._json(400, {"ok": False, "error": "Versi catatan belum tersedia. Muat ulang halaman."})
            if op == "set_due" and "due" not in data:
                return self._json(400, {"ok": False, "error": "Pilih tanggal atau hapus tenggat."})
            if op in ("add_task", "set_due") and not isinstance(data.get("due", ""), str):
                return self._json(400, {"ok": False, "error": "Tenggat tidak valid."})
            if op == "read_body":
                return self._json(200, obsidian_notes.note_for_edit(rel))
            if op == "add":
                cat = str(data.get("category") or "skill").strip()[:24]
                topic = str(data.get("topic") or "").strip()[:80]
                content = str(data.get("content") or "").strip()[:1500]
                if not content:
                    return self._json(400, {"ok": False, "error": "Isi catatan Obsidian tidak boleh kosong."})
                msg = obsidian_notes.obsidian_add_note(topic=topic, content=content, category=cat)
                return self._json(200, {"ok": True, "message": msg, "obsidian": obsidian_notes.obsidian_status()})
            if op == "daily":
                content = str(data.get("content") or "").strip()[:1500]
                if not content:
                    return self._json(400, {"ok": False, "error": "Isi log harian tidak boleh kosong."})
                msg = obsidian_notes.obsidian_daily_log(content)
                return self._json(200, {"ok": True, "message": msg, "obsidian": obsidian_notes.obsidian_status()})
            if op == "open":
                q = str(data.get("query") or "").strip()
                msg = obsidian_notes.obsidian_open_note(q)
                return self._json(200, {"ok": msg.startswith("Membuka"), "message": msg})
            if op == "open_all":
                msg = obsidian_notes.obsidian_open_all_notes()
                return self._json(200, {"ok": "gagal" not in msg.lower() and "belum ditemukan" not in msg.lower(), "message": msg, "obsidian": obsidian_notes.obsidian_status()})
            if op == "sync_brain":
                msg = obsidian_notes.obsidian_sync_brain()
                return self._json(200, {"ok": "gagal" not in msg.lower() and "belum ditemukan" not in msg.lower(), "message": msg, "obsidian": obsidian_notes.obsidian_status()})
            if op == "open_brain":
                msg = obsidian_notes.obsidian_open_brain()
                return self._json(200, {"ok": msg.startswith("Membuka"), "message": msg, "obsidian": obsidian_notes.obsidian_status()})
            if op == "open_canvas":
                msg = obsidian_notes.obsidian_open_canvas()
                return self._json(200, {"ok": msg.startswith("Membuka"), "message": msg})
            if op == "open_instructions":
                msg = obsidian_notes.obsidian_open_instructions()
                return self._json(200, {"ok": msg.startswith("Membuka"), "message": msg})
            if op == "reload_instructions":
                msg = obsidian_notes.obsidian_reload_instructions()
                return self._json(200, {"ok": "dimuat ulang" in msg.lower(), "message": msg})
            if op == "run_playbook":
                name = str(data.get("name") or "").strip()[:80]
                msg = obsidian_notes.obsidian_run_playbook(name)
                return self._json(200, {"ok": "tidak ditemukan" not in msg.lower() and "tidak diizinkan" not in msg.lower(), "message": msg})
            if op == "weekly_review":
                msg = obsidian_notes.obsidian_weekly_review()
                return self._json(200, {"ok": "sudah dibuat" in msg.lower(), "message": msg})
            if op == "link":
                src = str(data.get("source") or "").strip()[:100]
                dst = str(data.get("target") or "").strip()[:100]
                msg = obsidian_notes.obsidian_link_notes(src, dst)
                ok = "tidak ditemukan" not in msg.lower() and "sebutkan" not in msg.lower() and "sama" not in msg.lower()
                return self._json(200, {"ok": ok, "message": msg})
            if op == "update_skill":
                sk = str(data.get("skill") or "").strip()[:80]
                lv = str(data.get("level") or "").strip()[:24]
                st_v = str(data.get("status") or "").strip()[:24]
                msg = obsidian_notes.obsidian_update_skill(sk, level=lv, status=st_v)
                return self._json(200, {"ok": "tidak ditemukan" not in msg.lower(), "message": msg})
            if op == "add_task":
                task = str(data.get("task") or "").strip()
                topic = str(data.get("topic") or "").strip()[:80]
                cat = str(data.get("category") or "skill").strip()[:24]
                result = obsidian_notes.add_task(task, topic, cat, data.get("due", ""), rel=rel, revision=revision or None)
                return self._json(200, result)
            if op in ("toggle_task", "set_due"):
                line_idx = data.get("line")
                if type(line_idx) is not int or line_idx < 0:
                    return self._json(400, {"ok": False, "error": "Nomor baris tidak valid."})
                due = data["due"] if op == "set_due" else None
                return self._json(200, obsidian_notes.toggle_task_in_note(rel, line_idx, revision=revision, due=due))
            if op == "save_body":
                if not isinstance(data.get("body"), str):
                    return self._json(400, {"ok": False, "error": "Isi catatan tidak valid."})
                res = obsidian_notes.edit_note_body(rel, data["body"], revision=revision)
                return self._json(200 if res.get("ok") else 400, res)
            if op == "quiz":
                topic = str(data.get("topic") or "").strip()[:80]
                msg = obsidian_notes.obsidian_quiz(topic)
                return self._json(200, {"ok": True, "message": msg})
            if op == "insights":
                msg = obsidian_notes.obsidian_vault_insights()
                return self._json(200, {"ok": True, "message": msg})
            if op == "save_analysis":
                topic = str(data.get("topic") or "").strip()[:80]
                cat = str(data.get("category") or "inbox").strip()[:24]
                msg = obsidian_notes.obsidian_save_last_analysis(topic=topic, category=cat)
                return self._json(200, {"ok": "belum ada" not in msg.lower(), "message": msg})
            if op == "save_dev_log":
                proj = str(data.get("project") or "").strip()[:80]
                msg = obsidian_notes.obsidian_save_dev_log(project=proj)
                return self._json(200, {"ok": "tidak ditemukan" not in msg.lower(), "message": msg})
            if op == "daily_recap":
                msg = obsidian_notes.obsidian_daily_recap()
                return self._json(200, {"ok": True, "message": msg})
            if op == "sync":
                import local_rag
                res = local_rag.sync_memories_and_notes(use_embed=False)
                st = local_rag.index_stats()
                return self._json(200, {
                    "ok": True,
                    "message": f"Indeks Obsidian tersinkron ({st.get('obsidian', 0)} catatan, {res.get('sources_updated', 0)} diperbarui).",
                    "obsidian": obsidian_notes.obsidian_status(),
                })
            if op == "init":
                res = obsidian_notes.ensure_vault_structure()
                return self._json(200, {**res, "obsidian": obsidian_notes.obsidian_status()})
            return self._json(400, {"ok": False, "error": "Operasi Obsidian tidak dikenal."})
        if path == "/api/keyboard-light":
            import keyboard_light
            return self._json(200, keyboard_light.apply_config(data))
        if path == "/api/agent-event":
            import agent_monitor
            return self._json(200, agent_monitor.on_external_event(data))
        if path == "/api/automations":
            import automations
            act = str(data.get("action") or "")
            if act == "toggle":
                return self._json(200, {"result": automations.toggle_automation(str(data.get("id", "")), bool(data.get("enabled"))),
                                        "items": automations.snapshot()})
            if act == "delete":
                return self._json(200, {"result": automations.delete_automation(str(data.get("id", ""))),
                                        "items": automations.snapshot()})
            if act == "add":
                return self._json(200, {"result": automations.add_automation(str(data.get("text", ""))),
                                        "items": automations.snapshot()})
            return self._json(200, {"items": automations.snapshot()})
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
        if path == "/api/alarms":
            import alarms
            if data.get("cancel"):
                alarms.cancel_id(str(data["cancel"]))
                return self._json(200, {"ok": True})
            days = [int(d) for d in data.get("days") or [] if str(d).isdigit() and 0 <= int(d) <= 6]
            message = alarms._set_alarm(str(data.get("time", "")), str(data.get("label", ""))[:80], repeat_days=days or None)
            return self._json(200, {"ok": "diset" in message, "message": message})
        if path == "/api/alarm-sounds":
            return self._json(200, self._alarm_sound_change(data))
        if path == "/api/routines":
            return self._json(200, self._routine_change(data))
        if path == "/api/wake-alias":
            import settings
            alias = str(data.get("alias", "")).strip()[:30]
            if not alias:
                return self._json(400, {"error": "alias kosong"})
            try:
                aliases = settings.add_wake_alias(alias)
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            events.emit("settings", changed=["WAKE_ALIASES"])
            return self._json(200, {"ok": True, "aliases": aliases})
        if path == "/api/pick-folder":
            import settings
            return self._json(200, {"path": settings.pick_folder(str(data.get("initial") or ""))})
        if path == "/api/setup/apply":
            import setup_manager
            try:
                result = setup_manager.apply_quick_setup(data)
            except (ValueError, TypeError) as e:
                return self._json(400, {"ok": False, "error": str(e)})
            except OSError:
                return self._json(500, {"ok": False, "error": "Setup gagal disimpan. Periksa izin folder dan ruang disk."})
            events.emit("settings", changed=result["changed"])
            return self._json(200, result)
        if self.path == "/api/setup/test-gemini":
            import setup_manager
            return self._json(200, setup_manager.test_gemini_key(str(data.get("key") or "")))
        if self.path == "/api/setup/gemini-key":
            import setup_manager
            try:
                res = setup_manager.save_gemini_keys(str(data.get("key") or ""), mode=str(data.get("mode") or "replace"))
            except (ValueError, TypeError) as e:
                return self._json(400, {"ok": False, "error": str(e)})
            except OSError:
                return self._json(500, {"ok": False, "error": "API key gagal disimpan. Periksa izin folder dan ruang disk."})
            events.emit("settings", changed=["GEMINI_API_KEY"])
            return self._json(200, res)
        if self.path == "/api/setup/test-ollama":
            import setup_manager
            return self._json(200, setup_manager.ollama_status(timeout=2.5))
        if self.path == "/api/setup/gcal":
            import setup_manager
            return self._json(200, setup_manager.gcal_action(str(data.get("op") or "")))
        if self.path == "/api/setup/lamp":
            import setup_manager
            op = str(data.get("op") or "")
            try:
                if op == "save":
                    return self._json(200, setup_manager.save_lamp(data))
                if op == "delete":
                    return self._json(200, setup_manager.delete_lamp(str(data.get("id") or "")))
                if op == "test":
                    return self._json(200, setup_manager.test_lamp(str(data.get("id") or "")))
                if op == "scan":
                    return self._json(200, setup_manager.scan_lamps())
                return self._json(400, {"ok": False, "error": f"Aksi lampu tidak dikenal: {op}"})
            except (ValueError, TypeError) as e:
                return self._json(400, {"ok": False, "error": str(e)})
        self._json(404, {"error": "not found"})

    def _upload_gcal_client(self, length: int):
        import setup_manager
        if length > 65_536:
            self.close_connection = True
            return self._json(413, {"ok": False, "error": "File terlalu besar (maks 64 KB)."})
        try:
            res = setup_manager.save_gcal_client_json(self.rfile.read(length))
        except (ValueError, OSError) as e:
            return self._json(400, {"ok": False, "error": str(e)})
        return self._json(200, res)

    def _upload_alarm_sound(self, length: int):
        import alarm_sounds
        if length > alarm_sounds.MAX_BYTES:
            self.close_connection = True          # (the body stays unread: the connection can't be used again)
            return self._json(413, {"ok": False, "error": f"File terlalu besar. Batasnya {alarm_sounds.MAX_BYTES // 1024 // 1024} MB."})
        try:
            added = alarm_sounds.add(unquote(self.headers.get("X-Filename") or ""), self.rfile.read(length))
        except ValueError as e:
            return self._json(400, {"ok": False, "error": str(e)})
        except OSError as e:
            return self._json(500, {"ok": False, "error": f"File tidak bisa disimpan: {e}"})
        return self._json(200, {"ok": True, "sound": added})

    @staticmethod
    def _routine_change(data: dict) -> dict:
        import habits
        import routines
        op = str(data.get("op", ""))
        if op == "save":
            return routines.save_typed(str(data.get("name", ""))[:40], [str(s)[:120] for s in (data.get("steps") or [])][:40])
        if op == "delete":
            return {"ok": True, "message": routines.delete(str(data.get("key", "")))}
        if op == "teach":
            message = routines.teach_word(str(data.get("heard", ""))[:60], str(data.get("meant", ""))[:100])
            return {"ok": message.startswith("Siap"), "message": message}
        if op == "forget":
            return {"ok": habits.forget_alias(str(data.get("heard", "")))}
        return {"ok": False, "error": "tidak dikenal"}

    @staticmethod
    def _alarm_sound_change(data: dict) -> dict:
        import alarm_sounds
        import settings
        op, sound = str(data.get("op", "")), str(data.get("id", ""))
        if op == "preview":
            return {"ok": alarm_sounds.preview(sound)}
        if op == "stop":
            alarm_sounds.stop_preview()
            return {"ok": True}
        if op == "delete":
            return {"ok": alarm_sounds.remove(sound), "current": config.ALARM_SOUND}
        if op == "choose":
            try:
                settings.save({"ALARM_SOUND": sound})
            except ValueError as e:
                return {"ok": False, "error": str(e)}
            events.emit("settings", changed=["ALARM_SOUND"])
            return {"ok": True, "current": config.ALARM_SOUND}
        return {"ok": False, "error": "tidak dikenal"}

    @staticmethod
    def _agenda_change(data: dict) -> dict:
        import agenda
        op = str(data.get("op", ""))
        title, date, at = str(data.get("title", ""))[:120], str(data.get("date", "")), str(data.get("time", ""))
        yearly = bool(data.get("yearly"))
        try:
            remind = int(data.get("remind_days", 1))
        except (TypeError, ValueError):
            remind = 1
        if op == "edit_weekly":
            import jadwal_kuliah
            return {"ok": True, "message": jadwal_kuliah.open_editor()}
        if op == "delete":
            event_id = str(data.get("id", ""))
            if not any(e["id"] == event_id for e in agenda.all_events()):
                return {"ok": False, "message": "Acara itu sudah tidak ada."}
            return {"ok": True, "message": agenda.delete_event(event_id)}
        if op == "update":
            done, message = agenda.update_event(str(data.get("id", "")), title, date, at, yearly, remind)
            return {"ok": done, "message": message}
        if op == "add":
            before = {e["id"] for e in agenda.all_events()}
            message = agenda.add_event(title, date, at, yearly, remind)
            return {"ok": bool({e["id"] for e in agenda.all_events()} - before), "message": message}
        return {"ok": False, "message": "Perintah tidak dikenal."}

    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        q = events.subscribe()
        try:
            section, _pending_section["name"] = _pending_section["name"], ""
            self._event({"type": "hello", **snapshot(), "open_settings": section})
            while True:
                try:
                    self._event(q.get(timeout=15))
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (OSError, ValueError):
            pass   # browser closed / reconnecting
        finally:
            events.unsubscribe(q)

    def _event(self, event: dict):
        self.wfile.write(f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n".encode("utf-8"))
        self.wfile.flush()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # Lets Digidaw rebind right after a restart while old sockets linger in TIME_WAIT.
    allow_reuse_address = True


def start(on_command, on_action) -> bool:
    """Start the HUD server in the background. Returns False if the port is taken."""
    global _server
    _handlers["command"], _handlers["action"] = on_command, on_action
    try:
        _server = _Server(("127.0.0.1", config.HUD_PORT), _Handler)
    except OSError:
        return False
    _write_token_file()
    threading.Thread(target=_server.serve_forever, daemon=True, name="hud-server").start()
    threading.Thread(target=_broadcast_loop, daemon=True, name="hud-broadcast").start()
    return True


def running_elsewhere() -> bool:
    """Is another Digidaw already serving the HUD on this port?"""
    import urllib.request
    try:
        with urllib.request.urlopen(url(), timeout=1.5) as r:
            return b"DIGIDAW HUD" in r.read(4000)
    except Exception:
        return False


def _has_app_class(w: dict, slug: str) -> bool:
    cls = str(w.get("class") or "").lower()
    if "127.0.0.1" not in cls:
        return False
    return f"__{slug}" in cls if slug else "__-" in cls


def _current_workspace() -> str:
    """The active Hyprland workspace id where the user currently is ('' outside Hyprland)."""
    try:
        import linux_desktop as ld
        ws = ld._hypr_json("activeworkspace")
        if isinstance(ws, dict) and ws.get("id"):
            return str(ws["id"])
    except Exception:
        pass
    return ""


def _panel_cmd(exe: str, page: str, width: int, height: int, extra: list[str] | None = None) -> list[str]:
    """Build Chromium --app command with an isolated Digidaw profile so Hyprland browser workspace rules
    (e.g. chrome-.+-Default -> workspace 2) never yank Digidaw panels away from the current workspace."""
    try:
        HUD_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        (HUD_PROFILE_DIR / "First Run").touch(exist_ok=True)
    except OSError:
        pass
    cmd = [
        exe,
        f"--user-data-dir={HUD_PROFILE_DIR}",
        f"--profile-directory={HUD_PROFILE_NAME}",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-crash-restore-bubble",
        "--disable-features=Translate",
        "--password-store=basic",
        "--disk-cache-size=20971520",
        "--media-cache-size=10485760",
        "--disable-gpu-shader-disk-cache",
        f"--app={page}",
        f"--window-size={width},{height}",
    ]
    if extra:
        cmd.extend(extra)
    return cmd


def _launch_panel(exe: str, page: str, width: int, height: int, target_ws: str = "",
                  floating: bool = True, extra: list[str] | None = None) -> None:
    """Launch a Digidaw panel on `target_ws` via Hyprland exec rules, falling back to detached spawn."""
    import linux_desktop as ld
    cmd = _panel_cmd(exe, page, width, height, extra=extra)
    if ld.hyprland():
        rules = []
        if target_ws:
            rules.append(f"workspace {target_ws}")
        if floating:
            rules.extend(["float", f"size {width} {height}", "center"])
        prefix = f"[{';'.join(rules)}] " if rules else ""
        if ld.dispatch("exec", f"{prefix}{' '.join(shlex.quote(a) for a in cmd)}"):
            return
    subprocess.Popen(oscompat.scope_cmd(cmd), **oscompat.detached())


def _move_to_workspace_if_needed(hwnd: str, current_ws: str, target_ws: str) -> None:
    """Ensure `hwnd` sits on `target_ws`, moving it silently and keeping the user on `target_ws`."""
    if not target_ws:
        return
    import linux_desktop as ld
    if current_ws != target_ws:
        ld.dispatch("movetoworkspacesilent", f"{target_ws},address:{hwnd}")
    active_now = _current_workspace()
    if active_now and active_now != target_ws:
        ld.dispatch("workspace", target_ws)


def _place_panel(finder, max_w: int = 1280, max_h: int = 880, ratio: float = 0.92,
                 target_ws: str = "", floating: bool = True):
    """Wait for a Digidaw panel window, keep it on `target_ws`, and (when floating) size, focus, and center it."""
    import linux_desktop as ld
    for _ in range(45):
        window = finder()
        if window:
            break
        time.sleep(0.15)
    else:
        return
    address = f"address:{window['hwnd']}"
    clients = ld._hypr_json("clients") or []
    client = next((c for c in clients if isinstance(c, dict) and c.get("address") == window["hwnd"]), {})
    ws_obj = client.get("workspace") if isinstance(client.get("workspace"), dict) else {}
    client_ws = str(ws_obj.get("id") or ws_obj.get("name") or window.get("workspace") or "")
    _move_to_workspace_if_needed(window["hwnd"], client_ws, target_ws)
    if floating:
        width, height = ld.floating_size(max_w, max_h, ratio)
        if not client.get("floating"):
            ld.dispatch("togglefloating", address)
        ld.dispatch("resizewindowpixel", f"exact {width} {height},{address}")
        ld.dispatch("focuswindow", address)
        ld.dispatch("centerwindow")
    else:
        ld.dispatch("focuswindow", address)


def _bring_existing_panel(existing: dict, target_ws: str, finder, max_w: int = 1280, max_h: int = 880,
                          ratio: float = 0.92, floating: bool = True, thread_name: str = "panel-window") -> None:
    """Bring an already-open Digidaw panel onto the user's current workspace instead of jumping away to its old one."""
    import window_manager
    _move_to_workspace_if_needed(existing["hwnd"], str(existing.get("workspace") or ""), target_ws)
    window_manager._force_foreground(existing["hwnd"])
    if floating:
        threading.Thread(
            target=_float_panel,
            args=(finder, max_w, max_h, ratio, target_ws),
            daemon=True,
            name=thread_name,
        ).start()


def _hud_window():
    import window_manager
    return next(
        (w for w in window_manager._windows()
         if w["title"].startswith("DIGIDAW HUD") or _has_app_class(w, "")),
        None,
    )


def open_window(workspace: str = ""):
    """Show the HUD on `workspace` (or the active workspace): move & focus if already open, or launch in its own app window."""
    import media
    target_ws = str(workspace).strip() or _current_workspace()
    existing = _hud_window()
    if existing:
        _bring_existing_panel(existing, target_ws, _hud_window, floating=False, thread_name="hud-window")
        return
    exe = media.browser_exe()
    if exe:
        _launch_panel(exe, url(), 1440, 900, target_ws=target_ws, floating=False, extra=["--start-maximized"])
        threading.Thread(
            target=_place_panel,
            args=(_hud_window,),
            kwargs={"target_ws": target_ws, "floating": False},
            daemon=True,
            name="hud-window",
        ).start()
    else:
        oscompat.open_url(url())


def open_settings(section: str):
    """Show the HUD with this part of the Control Panel open."""
    if _hud_window():
        open_window()
        events.emit("open_settings", section=section)
        return
    _pending_section["name"] = section
    open_window()


def _agenda_window():
    import window_manager
    return next(
        (w for w in window_manager._windows()
         if w["title"].startswith(AGENDA_TITLE) or _has_app_class(w, "agenda")),
        None,
    )


def _float_agenda(target_ws: str = ""):
    """The agenda floats in the middle of the screen on the current workspace, sized to it."""
    _float_panel(_agenda_window, max_w=1280, max_h=880, ratio=0.92, target_ws=target_ws)


def open_agenda() -> bool:
    """The agenda's own page, floating on the current workspace: brought here if already open."""
    import linux_desktop as ld
    import media
    target_ws = _current_workspace()
    existing = _agenda_window()
    if existing:
        _bring_existing_panel(existing, target_ws, _agenda_window, max_w=1280, max_h=880, ratio=0.92,
                              floating=True, thread_name="agenda-window")
        return True
    if not _server and not running_elsewhere():
        return False
    page = f"{url()}agenda"
    exe = media.browser_exe()
    if exe:
        w, h = ld.floating_size(1280, 880, 0.92)
        _launch_panel(exe, page, w, h, target_ws=target_ws, floating=True)
        threading.Thread(target=_float_agenda, args=(target_ws,), daemon=True, name="agenda-window").start()
    else:
        oscompat.open_url(page)
    return True


def close_agenda() -> bool:
    import linux_desktop as ld
    window = _agenda_window()
    if window:
        ld.dispatch("closewindow", f"address:{window['hwnd']}")
    return bool(window)


def _notes_data() -> dict:
    import system_control as sc
    folder = sc._notes_dir()
    notes = []
    for p in sorted(folder.glob("*.txt"), key=lambda f: f.stat().st_mtime, reverse=True):
        try:
            content = p.read_text(encoding="utf-8")
        except Exception:
            content = ""
        lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
        title = p.stem
        clean_title = re.sub(r"_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$", "", title)
        snippet = lines[0] if lines else ""
        mtime = p.stat().st_mtime
        created = datetime.datetime.fromtimestamp(mtime).strftime("%d %b %Y, %H:%M")
        notes.append({
            "id": p.name,
            "filename": p.name,
            "title": clean_title,
            "raw_title": title,
            "content": content,
            "snippet": snippet[:100],
            "mtime": mtime,
            "date": created,
            "chars": len(content),
            "words": len(content.split()),
        })
    return {"notes": notes, "folder": str(folder)}


def _create_note(data: dict) -> dict:
    import system_control as sc
    folder = sc._notes_dir()
    title = str(data.get("title", "")).strip() or "Catatan Baru"
    content = str(data.get("content", ""))
    safe_title = re.sub(r'[\\/:*?"<>|]+', "", title).strip()[:60] or "Catatan"
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    path = folder / f"{safe_title}_{stamp}.txt"
    path.write_text(content.strip() + "\n", encoding="utf-8")
    events.emit("notes")
    mtime = path.stat().st_mtime
    created = datetime.datetime.fromtimestamp(mtime).strftime("%d %b %Y, %H:%M")
    return {
        "ok": True,
        "note": {
            "id": path.name,
            "filename": path.name,
            "title": safe_title,
            "raw_title": path.stem,
            "content": content,
            "snippet": (content.strip().splitlines() or [""])[0][:100],
            "mtime": mtime,
            "date": created,
            "chars": len(content),
            "words": len(content.split()),
        }
    }


def _note_path(folder: Path, raw_id) -> Path | None:
    """Resolve a note id safely inside `folder`: plain `.txt` filename only, no dotfiles or traversal."""
    raw = str(raw_id or "").strip()
    note_id = os.path.basename(raw)
    if not note_id or note_id != raw or note_id.startswith(".") or not note_id.lower().endswith(".txt"):
        return None
    path = folder / note_id
    try:
        if path.resolve().parent != folder.resolve():
            return None
    except OSError:
        return None
    return path


def _save_note(data: dict) -> dict:
    import system_control as sc
    folder = sc._notes_dir()
    path = _note_path(folder, data.get("id", ""))
    if not path or not path.is_file():
        return {"ok": False, "error": "file not found"}
    content = str(data.get("content", ""))
    path.write_text(content.strip() + "\n", encoding="utf-8")

    new_title = str(data.get("title", "")).strip()
    clean_stem = re.sub(r"_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$", "", path.stem)
    if new_title and new_title != clean_stem:
        safe_title = re.sub(r'[\\/:*?"<>|]+', "", new_title).strip()[:60]
        m = re.search(r"(_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.txt$", path.name)
        new_name = f"{safe_title}{m.group(1)}.txt" if m else f"{safe_title}.txt"
        new_path = folder / new_name
        if new_path != path and not new_path.exists():
            try:
                path.rename(new_path)
                path = new_path
            except OSError:
                pass

    events.emit("notes")
    mtime = path.stat().st_mtime
    created = datetime.datetime.fromtimestamp(mtime).strftime("%d %b %Y, %H:%M")
    clean_title = re.sub(r"_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$", "", path.stem)
    return {
        "ok": True,
        "note": {
            "id": path.name,
            "filename": path.name,
            "title": clean_title,
            "raw_title": path.stem,
            "content": content,
            "snippet": (content.strip().splitlines() or [""])[0][:100],
            "mtime": mtime,
            "date": created,
            "chars": len(content),
            "words": len(content.split()),
        }
    }


def _delete_note(data: dict) -> dict:
    import system_control as sc
    folder = sc._notes_dir()
    path = _note_path(folder, data.get("id", ""))
    if path and path.is_file():
        try:
            path.unlink()
            events.emit("notes")
            return {"ok": True}
        except OSError as e:
            return {"ok": False, "error": str(e)}
    return {"ok": False, "error": "file not found"}


def _open_note_external(data: dict) -> dict:
    import system_control as sc
    folder = sc._notes_dir()
    path = _note_path(folder, data.get("id", ""))
    if path and path.is_file():
        sc._open_note(path)
        return {"ok": True}
    return {"ok": False, "error": "file not found"}


def _notes_window():
    import window_manager
    return next(
        (w for w in window_manager._windows()
         if w["title"].startswith(NOTES_TITLE) or _has_app_class(w, "notes")),
        None,
    )


def _float_notes(target_ws: str = ""):
    """The notes manager window floats in the middle of the screen on the current workspace."""
    _float_panel(_notes_window, max_w=1280, max_h=880, ratio=0.92, target_ws=target_ws)


def open_notes() -> bool:
    """The notes manager's own page, floating on the current workspace: brought here if already open."""
    import linux_desktop as ld
    import media
    target_ws = _current_workspace()
    existing = _notes_window()
    if existing:
        _bring_existing_panel(existing, target_ws, _notes_window, max_w=1280, max_h=880, ratio=0.92,
                              floating=True, thread_name="notes-window")
        return True
    if not _server and not running_elsewhere():
        return False
    page = f"{url()}notes"
    exe = media.browser_exe()
    if exe:
        w, h = ld.floating_size(1280, 880, 0.92)
        _launch_panel(exe, page, w, h, target_ws=target_ws, floating=True)
        threading.Thread(target=_float_notes, args=(target_ws,), daemon=True, name="notes-window").start()
    else:
        oscompat.open_url(page)
    return True


def close_notes() -> bool:
    import linux_desktop as ld
    window = _notes_window()
    if window:
        ld.dispatch("closewindow", f"address:{window['hwnd']}")
    return bool(window)


def _float_panel(finder, max_w: int = 1280, max_h: int = 880, ratio: float = 0.92, target_ws: str = ""):
    """Float, keep on `target_ws`, size proportionally to the focused monitor, focus, and center a Digidaw panel."""
    _place_panel(finder, max_w=max_w, max_h=max_h, ratio=ratio, target_ws=target_ws, floating=True)


def _commands_window():
    import window_manager
    return next(
        (w for w in window_manager._windows()
         if w["title"].startswith(COMMANDS_TITLE)
         or "daftar perintah" in w["title"].lower()
         or _has_app_class(w, "commands")),
        None,
    )


def _float_commands(target_ws: str = ""):
    _float_panel(_commands_window, max_w=1280, max_h=860, ratio=0.90, target_ws=target_ws)


def open_commands() -> bool:
    """The commands cheat sheet / list floating on the current workspace: brought here if already open."""
    import linux_desktop as ld
    import media
    target_ws = _current_workspace()
    existing = _commands_window()
    if existing:
        _bring_existing_panel(existing, target_ws, _commands_window, max_w=1280, max_h=860, ratio=0.90,
                              floating=True, thread_name="commands-window")
        return True
    if not _server and not running_elsewhere():
        return False
    page = f"{url()}commands"
    exe = media.browser_exe()
    if exe:
        w, h = ld.floating_size(1280, 860, 0.90)
        _launch_panel(exe, page, w, h, target_ws=target_ws, floating=True)
        threading.Thread(target=_float_commands, args=(target_ws,), daemon=True, name="commands-window").start()
    else:
        oscompat.open_url(page)
    return True


def close_commands() -> bool:
    import linux_desktop as ld
    window = _commands_window()
    if window:
        ld.dispatch("closewindow", f"address:{window['hwnd']}")
    return bool(window)


def _keyboard_window():
    import window_manager
    return next(
        (w for w in window_manager._windows()
         if w["title"].startswith(KEYBOARD_TITLE)
         or "pengaturan keyboard" in w["title"].lower()
         or _has_app_class(w, "keyboard")),
        None,
    )


def _float_keyboard(target_ws: str = ""):
    _float_panel(_keyboard_window, max_w=1080, max_h=780, ratio=0.88, target_ws=target_ws)


def open_keyboard_menu() -> bool:
    """Open the floating 4-zone Keyboard RGB settings menu on the current workspace (or bring it forward)."""
    import linux_desktop as ld
    import media
    target_ws = _current_workspace()
    existing = _keyboard_window()
    if existing:
        _bring_existing_panel(existing, target_ws, _keyboard_window, max_w=1080, max_h=780, ratio=0.88,
                              floating=True, thread_name="keyboard-window")
        return True
    if not _server and not running_elsewhere():
        return False
    page = f"{url()}keyboard"
    exe = media.browser_exe()
    if exe:
        w, h = ld.floating_size(1080, 780, 0.88)
        _launch_panel(exe, page, w, h, target_ws=target_ws, floating=True)
        threading.Thread(target=_float_keyboard, args=(target_ws,), daemon=True, name="keyboard-window").start()
    else:
        oscompat.open_url(page)
    return True


def close_keyboard_menu() -> bool:
    import linux_desktop as ld
    window = _keyboard_window()
    if window:
        ld.dispatch("closewindow", f"address:{window['hwnd']}")
    return bool(window)


def open_keyboard_settings() -> str:
    """Open the full floating 4-zone RGB keyboard settings menu ('buka menu keyboard', 'pengaturan lampu keyboard')."""
    import persona
    T = config.USER_TITLE
    if not _server and not running_elsewhere():
        return persona._pronouns(f"HUD sedang nonaktif, {T}, jadi menu keyboard belum bisa dibuka.")
    existed = _keyboard_window() is not None
    open_keyboard_menu()
    return persona._pronouns(f"{'Menampilkan' if existed else 'Membuka'} pengaturan lampu keyboard, {T}.")


def close_keyboard_settings() -> str:
    """Close the floating keyboard RGB settings window ('tutup menu keyboard', 'tutup pengaturan keyboard')."""
    import persona
    T = config.USER_TITLE
    closed = close_keyboard_menu()
    if closed:
        return persona._pronouns(f"Menu pengaturan keyboard saya tutup, {T}.")
    return persona._pronouns(f"Menu pengaturan keyboard sedang tidak terbuka, {T}.")


def _gesture_menu_window():
    import window_manager
    return next(
        (w for w in window_manager._windows()
         if not _has_app_class(w, "gesture-pip")
         and (w["title"].startswith(GESTURE_MENU_TITLE)
              or "menu perintah gestur" in w["title"].lower()
              or _has_app_class(w, "gesture"))),
        None,
    )


def _float_gesture_menu(target_ws: str = ""):
    _float_panel(_gesture_menu_window, max_w=1180, max_h=840, ratio=0.90, target_ws=target_ws)


def open_gesture_menu() -> bool:
    """Open the floating Gesture Commands & Studio window on the current workspace (or bring it forward)."""
    import linux_desktop as ld
    import media
    target_ws = _current_workspace()
    existing = _gesture_menu_window()
    if existing:
        _bring_existing_panel(existing, target_ws, _gesture_menu_window, max_w=1180, max_h=840, ratio=0.90,
                              floating=True, thread_name="gesture-menu-window")
        return True
    if not _server and not running_elsewhere():
        return False
    page = f"{url()}gesture"
    exe = media.browser_exe()
    if exe:
        w, h = ld.floating_size(1180, 840, 0.90)
        _launch_panel(exe, page, w, h, target_ws=target_ws, floating=True)
        threading.Thread(target=_float_gesture_menu, args=(target_ws,), daemon=True, name="gesture-menu-window").start()
    else:
        oscompat.open_url(page)
    return True


def close_gesture_menu() -> bool:
    import linux_desktop as ld
    window = _gesture_menu_window()
    if window:
        ld.dispatch("closewindow", f"address:{window['hwnd']}")
    return bool(window)


def open_gesture_settings() -> str:
    """Open the floating Gesture Commands & Live Settings studio ('buka menu gestur', 'menu perintah gestur', 'panduan gestur')."""
    import persona
    T = config.USER_TITLE
    if not _server and not running_elsewhere():
        return persona._pronouns(f"HUD sedang nonaktif, {T}, jadi menu perintah gestur belum bisa dibuka.")
    existed = _gesture_menu_window() is not None
    open_gesture_menu()
    return persona._pronouns(f"{'Menampilkan' if existed else 'Membuka'} menu perintah gestur, {T}.")


def close_gesture_settings() -> str:
    """Close the floating Gesture Commands & Live Settings window ('tutup menu gestur', 'tutup menu perintah gestur')."""
    import persona
    T = config.USER_TITLE
    closed = close_gesture_menu()
    if closed:
        return persona._pronouns(f"Menu perintah gestur saya tutup, {T}.")
    return persona._pronouns(f"Menu perintah gestur sedang tidak terbuka, {T}.")


def _gesture_pip_window():
    import window_manager
    return next(
        (w for w in window_manager._windows()
         if w["title"].startswith(GESTURE_PIP_TITLE)
         or _has_app_class(w, "gesture-pip")),
        None,
    )


def _pin_gesture_pip(prev_active: str = ""):
    """Pin the compact 368x268 gesture PiP window to bottom-right across all workspaces without stealing focus."""
    import linux_desktop as ld
    for _ in range(40):
        window = _gesture_pip_window()
        if window:
            break
        time.sleep(0.12)
    else:
        return
    addr = f"address:{window['hwnd']}"
    clients = ld._hypr_json("clients") or []
    client = next((c for c in clients if isinstance(c, dict) and c.get("address") == window["hwnd"]), {})
    if not client.get("floating"):
        ld.dispatch("togglefloating", addr)
    ld.dispatch("resizewindowpixel", f"exact 404 274,{addr}")
    mon = next((m for m in (ld._hypr_json("monitors") or []) if isinstance(m, dict) and m.get("focused")), None)
    if mon:
        scale = float(mon.get("scale") or 1.0) or 1.0
        mx = int(mon.get("x", 0))
        my = int(mon.get("y", 0))
        mw = int(round(float(mon.get("width", 1920)) / scale))
        mh = int(round(float(mon.get("height", 1080)) / scale))
        ld.dispatch("movewindowpixel", f"exact {mx + max(0, mw - 420)} {my + max(0, mh - 290)},{addr}")
    else:
        ld.dispatch("movewindowpixel", f"exact 100%-420 100%-290,{addr}")
    if not client.get("pinned"):
        ld.dispatch("pin", addr)
    if prev_active and prev_active != window["hwnd"]:
        ld.dispatch("focuswindow", f"address:{prev_active}")


def open_gesture_pip() -> bool:
    """Open the compact floating Always-On-Top Picture-in-Picture gesture camera preview in the screen corner."""
    import linux_desktop as ld
    import media
    existing = _gesture_pip_window()
    if existing:
        threading.Thread(target=_pin_gesture_pip, daemon=True, name="gesture-pip").start()
        return True
    if not _server and not running_elsewhere():
        return False
    page = f"{url()}gesture-pip"
    exe = media.browser_exe()
    if exe:
        prev_active = ""
        try:
            aw = ld._hypr_json("activewindow")
            if isinstance(aw, dict):
                prev_active = str(aw.get("address") or "")
        except Exception:
            prev_active = ""
        cmd = _panel_cmd(exe, page, 404, 274)
        if ld.hyprland():
            rules = "float;pin;noinitialfocus;size 404 274;move 100%-420 100%-290"
            if ld.dispatch("exec", f"[{rules}] {' '.join(shlex.quote(a) for a in cmd)}"):
                threading.Thread(target=_pin_gesture_pip, args=(prev_active,), daemon=True, name="gesture-pip").start()
                return True
        subprocess.Popen(oscompat.scope_cmd(cmd), **oscompat.detached())
        threading.Thread(target=_pin_gesture_pip, args=(prev_active,), daemon=True, name="gesture-pip").start()
    else:
        oscompat.open_url(page)
    return True


def close_gesture_pip() -> bool:
    import linux_desktop as ld
    window = _gesture_pip_window()
    if window:
        ld.dispatch("closewindow", f"address:{window['hwnd']}")
    return bool(window)


def _task_board_window():
    import window_manager
    return next((w for w in window_manager._windows() if w["title"].startswith("Papan Tugas Obsidian · Digidaw")
                 or _has_app_class(w, "obsidian-tasks")), None)


def _show_task_board() -> bool:
    import linux_desktop as ld
    import media
    workspace = _current_workspace()
    if existing := _task_board_window():
        _bring_existing_panel(existing, workspace, _task_board_window, max_w=1160, max_h=830, ratio=.92,
                              floating=True, thread_name="obsidian-tasks")
        return True
    if not _server and not running_elsewhere():
        return False
    page = url() + "obsidian-tasks"
    if exe := media.browser_exe():
        _launch_panel(exe, page, *ld.floating_size(1160, 830, .92), target_ws=workspace)
        threading.Thread(target=_float_panel, args=(_task_board_window,), daemon=True, name="obsidian-tasks",
                         kwargs=dict(max_w=1160, max_h=830, ratio=.92, target_ws=workspace)).start()
    else:
        oscompat.open_url(page)
    return True


def open_obsidian_tasks() -> str:
    """Open the local Obsidian task board ('buka papan tugas obsidian')."""
    return "Membuka papan tugas Obsidian." if _show_task_board() else "Aktifkan HUD untuk membuka papan tugas Obsidian."


def close_obsidian_tasks() -> str:
    """Close the Obsidian task board."""
    import linux_desktop as ld
    if window := _task_board_window():
        ld.dispatch("closewindow", f"address:{window['hwnd']}")
        return "Papan tugas Obsidian ditutup."
    return "Papan tugas Obsidian tidak sedang terbuka."


def _graph_window():
    import window_manager
    return next(
        (w for w in window_manager._windows()
         if w["title"].startswith(GRAPH_TITLE)
         or "jaringan otak digidaw" in w["title"].lower()
         or _has_app_class(w, "graph")),
        None,
    )


def _float_graph(target_ws: str = ""):
    _float_panel(_graph_window, max_w=1380, max_h=880, ratio=0.92, target_ws=target_ws)


def open_graph_window() -> bool:
    """Open the interactive Neural Knowledge Graph floating window on the current workspace."""
    import linux_desktop as ld
    import media
    target_ws = _current_workspace()
    existing = _graph_window()
    if existing:
        _bring_existing_panel(existing, target_ws, _graph_window, max_w=1380, max_h=880, ratio=0.92,
                              floating=True, thread_name="graph-window")
        return True
    if not _server and not running_elsewhere():
        return False
    page = f"{url()}graph"
    exe = media.browser_exe()
    if exe:
        w, h = ld.floating_size(1380, 880, 0.92)
        _launch_panel(exe, page, w, h, target_ws=target_ws, floating=True)
        threading.Thread(target=_float_graph, args=(target_ws,), daemon=True, name="graph-window").start()
    else:
        oscompat.open_url(page)
    return True


def close_graph_window() -> bool:
    import linux_desktop as ld
    window = _graph_window()
    if window:
        ld.dispatch("closewindow", f"address:{window['hwnd']}")
    return bool(window)


def open_knowledge_graph() -> str:
    """Open the interactive neural network / Obsidian-style node graph of notes, skills, projects, and memories
    ('buka jaringan otak', 'buka graph catatan', 'buka graph obsidian', 'tampilkan node catatan')."""
    import persona
    T = config.USER_TITLE
    if not _server and not running_elsewhere():
        return persona._pronouns(f"HUD sedang nonaktif, {T}, jadi jaringan otak catatan belum bisa dibuka.")
    existed = _graph_window() is not None
    open_graph_window()
    return persona._pronouns(f"{'Menampilkan' if existed else 'Membuka'} jaringan otak catatan, {T}.")


def close_knowledge_graph() -> str:
    """Close the floating Neural Knowledge Graph window ('tutup jaringan otak', 'tutup graph catatan')."""
    import persona
    T = config.USER_TITLE
    closed = close_graph_window()
    return persona._pronouns(
        f"Jaringan otak catatan ditutup, {T}." if closed else f"Jaringan otak catatan sedang tidak terbuka, {T}."
    )


def show_hud() -> str:
    """Open / show the DIGIDAW holographic HUD dashboard window ('buka HUD', 'tampilkan Digidaw')."""
    if not _server:
        return f"HUD sedang nonaktif, {config.USER_TITLE}."
    existed = _hud_window() is not None
    open_window()
    return f"{'Menampilkan' if existed else 'Membuka'} HUD, {config.USER_TITLE}."


def hide_hud() -> str:
    """Minimize the DIGIDAW HUD window ('sembunyikan HUD', 'tutup HUD'). Digidaw keeps listening."""
    import window_manager
    window = _hud_window()
    if not window:
        return f"HUD sedang tidak terbuka, {config.USER_TITLE}."
    window_manager.minimize(window["hwnd"])
    return f"HUD saya sembunyikan, {config.USER_TITLE}. Saya tetap mendengarkan."


def open_window_blocking(wait_server: float = 15.0) -> bool:
    """Wait briefly for a running Digidaw HUD server, then open or bring the HUD to the active workspace synchronously.
    Used when the user clicks Digidaw in the app menu / runs start_digidaw.sh."""
    import media
    deadline = time.time() + max(0.0, float(wait_server))
    while not _server and not running_elsewhere():
        if time.time() >= deadline:
            return False
        time.sleep(0.25)
    target_ws = _current_workspace()
    existing = _hud_window()
    if existing:
        _bring_existing_panel(existing, target_ws, _hud_window, floating=False, thread_name="hud-window")
        return True
    exe = media.browser_exe()
    if exe:
        _launch_panel(exe, url(), 1440, 900, target_ws=target_ws, floating=False, extra=["--start-maximized"])
        _place_panel(_hud_window, target_ws=target_ws, floating=False)
    else:
        oscompat.open_url(url())
    return True


AI_TOOLS = [
    show_hud, hide_hud, open_notes, open_commands,
    open_keyboard_settings, close_keyboard_settings,
    open_gesture_settings, close_gesture_settings,
    open_knowledge_graph, close_knowledge_graph,
    open_obsidian_tasks, close_obsidian_tasks,
]


if __name__ == "__main__":
    import sys
    if "--open" in sys.argv[1:]:
        sys.exit(0 if open_window_blocking() else 1)
