"""
What Digidaw is connected to, for the HUD's "Koneksi AI" panel: every AI service it uses (the brains, the coding agents, the ears,
the voices), whether it works right now, and how much of its quota is used. Also what Digidaw's own agents are doing, and what it
has learned ("Agen" and "Ingatan").

Nothing here asks a service only to show it. The states come from the requests Digidaw makes anyway (llm.health, the voice's
breaker, the speech recognition's online flag) and from checks that cost nothing (is the program there, is Ollama up). Keys are
never shown, only whether one is set. Google can't be asked how much of the free quota is left: llm counts Digidaw's own requests
and tokens per day, and a model's daily limit is known from config or learned from Google's "used up" answer.

state: "ok" (connected, ready) | "warn" (works, but limited or slow right now) | "down" (broken: this needs attention) |
"off" (not installed or switched off: nothing is wrong).
"""
import re
import shutil
import subprocess
import threading
import time

import config
import diag
import events

T = config.USER_TITLE
VERSION_EVERY = 30 * 60          # a coding agent's version is asked this rarely (and never while the HUD isn't asking)
OLLAMA_EVERY = 10                # what Ollama has loaded is looked at this often
MEMORY_EVERY = 5 * 60            # the habits found are worked out this rarely (24 hours of history are gone through)
_versions: dict[str, dict] = {}
_ollama = {"at": 0.0, "models": []}
_memory = {"at": 0.0, "habits": 0, "automatic": 0}
_lock = threading.Lock()


def _clock(at: float) -> str:
    return time.strftime("%H.%M", time.localtime(at)) if at else "—"


def _ago(at: float) -> str:
    if not at:
        return "belum pernah"
    seconds = max(0, time.time() - at)
    if seconds < 60:
        return "baru saja"
    if seconds < 3600:
        return f"{int(seconds // 60)} menit lalu"
    if seconds < 86400:
        return f"{int(seconds // 3600)} jam lalu"
    return time.strftime("%d-%m %H.%M", time.localtime(at))


def _seconds(value) -> str:
    return f"{value:.1f} dtk".replace(".", ",") if isinstance(value, (int, float)) else "—"


def _thousands(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} jt".replace(".", ",")
    if n >= 1000:
        return f"{n / 1000:.1f} rb".replace(".", ",")
    return str(n)


def _today() -> tuple[dict, dict]:
    """Today's counts and timings (metrics)."""
    try:
        import metrics
        return metrics._merged(1)
    except Exception:
        return {}, {}


def _median(values) -> float | None:
    values = sorted(v for v in values or [] if isinstance(v, (int, float)))
    return values[len(values) // 2] if values else None


def _version(name: str, exe: str | None) -> str:
    """The program's version, asked in the background now and then; "" until known."""
    if not exe:
        return ""
    with _lock:
        known = _versions.get(name)
        if known and time.time() - known["at"] < VERSION_EVERY:
            return known["text"]
        _versions[name] = {"at": time.time(), "text": known["text"] if known else ""}

    def ask():
        text = ""
        try:
            out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=6, stdin=subprocess.DEVNULL)
            said = re.sub(r"\x1b\[[0-9;]*m", "", out.stdout or out.stderr or "")
            number = re.search(r"\d+(?:\.\d+)+", said)
            text = number[0] if number else said.strip().splitlines()[0][:24] if said.strip() else ""
        except Exception:
            pass
        with _lock:
            _versions[name] = {"at": time.time(), "text": text}
    threading.Thread(target=ask, daemon=True, name=f"version-{name}").start()
    return known["text"] if known else ""


# ───────────────────────────── the services ─────────────────────────────

def _gemini() -> dict:
    import llm
    h = llm.health()
    usage = llm.usage_today()
    per_minute = llm.status()
    model = h.get("model") or config.FALLBACK_MODELS[0]
    state, status = {
        "ok": ("ok", "Tersambung"), "unknown": ("ok", "Siap"), "checking": ("ok", "Memeriksa…"),
        "busy": ("warn", "Server sibuk"), "quota": ("down" if h.get("per_day") else "warn", "Kuota harian habis" if h.get("per_day") else "Batas per menit"),
        "network": ("down", "Terputus"), "key": ("down", "Kunci ditolak"), "nokey": ("off", "Belum ada kunci"),
        "request": ("warn", "Permintaan ditolak"), "internal": ("warn", "Error internal"),
    }.get(h.get("state"), ("warn", "Tidak diketahui"))
    used_minute = per_minute.get(model, {}).get("used", 0)
    meter = {"label": "Menit ini", "used": used_minute, "limit": config.MODEL_RPM,
             "text": f"{used_minute}/{config.MODEL_RPM} per menit"}
    mine = usage["models"].get(model, {})
    if mine.get("limit"):
        meter = {"label": "Hari ini", "used": mine["requests"], "limit": mine["limit"],
                 "text": f"sisa {mine['left']} dari {mine['limit']} hari ini"}
    rows = []
    for name, m in usage["models"].items():
        if name not in config.FALLBACK_MODELS and not m["requests"]:
            continue
        rest = per_minute.get(name, {})
        if rest.get("retired"):
            note = "tidak tersedia lagi"
        elif m["used_up"]:
            note = "kuota harian habis"
        elif rest.get("resting"):
            note = f"istirahat {rest['resting']} dtk"
        else:
            note = "siap"
        rows.append({"model": name, "minute": f"{rest.get('used', 0)}/{config.MODEL_RPM}",
                     "today": f"{m['requests']}" + (f"/{m['limit']}" if m["limit"] else ""), "tokens": _thousands(m["tokens"]),
                     "note": note, "active": name == model})
    keys = llm.key_count()
    stats = [["Model dipakai", model], ["Permintaan hari ini", str(usage["requests"])], ["Token hari ini", _thousands(usage["tokens"])],
             ["Kuota harian pulih", f"pukul {_clock(usage['resets_at'])}"],
             ["Kunci API", f"{keys} terpasang" + (f", dipakai #{h.get('key', 1)}" if keys > 1 else "") if keys else "belum ada"],
             ["Terakhir berhasil", _ago(h.get("last_ok", 0))]]
    counts, times = _today()
    took = _median(times.get("proses_gemini"))
    if took is not None:
        stats.append(["Lama menjawab (median)", _seconds(took)])
    if h.get("detail"):
        stats.append(["Catatan", h["detail"][:120]])
    return {"id": "gemini", "name": "Gemini", "role": "Otak online", "icon": "spark", "tone": "#8ab4ff", "state": state, "status": status,
            "detail": f"{usage['requests']} permintaan · {_thousands(usage['tokens'])} token",
            "meter": meter, "stats": stats, "models": rows, "used_today": counts.get("rute_gemini", 0)}


def _qwen() -> dict:
    import local_llm
    if config.BRAIN_MODE == "gemini":
        return {"id": "qwen", "name": "Qwen", "role": "Otak lokal", "icon": "chip", "tone": "#7ee0b8", "state": "off", "status": "Dimatikan",
                "detail": "Mode otak: Gemini saja", "stats": [["Model", config.LOCAL_MODEL]]}
    ok = local_llm.available()
    loaded = _ollama_loaded() if ok else []
    mine = next((m for m in loaded if str(m.get("name", "")).split(":")[0] == config.LOCAL_MODEL.split(":")[0]), None)
    vram = (mine or {}).get("size_vram") or 0
    counts, times = _today()
    took = _median(times.get("proses_lokal"))
    stats = [["Model", config.LOCAL_MODEL], ["Mode otak", {"hybrid": "lokal dulu, Gemini untuk yang online", "local": "lokal saja"}.get(config.BRAIN_MODE, config.BRAIN_MODE)],
             ["Di memori GPU", f"{vram / 1024 ** 3:.1f} GB".replace(".", ",") if vram else ("belum dimuat" if ok else "—")],
             ["Dijawab lokal hari ini", str(counts.get("rute_lokal", 0))], ["Kuota", "tanpa batas (berjalan di laptop)"]]
    if took is not None:
        stats.append(["Lama menjawab (median)", _seconds(took)])
    if not ok:
        stats.append(["Masalah", local_llm.status_reason() or "Ollama tidak menjawab"])
    return {"id": "qwen", "name": "Qwen", "role": "Otak lokal", "icon": "chip", "tone": "#7ee0b8", "state": "ok" if ok else "down",
            "status": ("Siap di GPU" if vram else "Siap") if ok else "Terputus",
            "detail": (f"{vram / 1024 ** 3:.1f} GB VRAM".replace(".", ",") + " · tanpa kuota" if vram else "lokal · tanpa kuota") if ok
            else (local_llm.status_reason() or "Ollama tidak menjawab")[:60],
            "meter": None, "stats": stats, "used_today": counts.get("rute_lokal", 0)}


def _ollama_loaded() -> list[dict]:
    if time.time() - _ollama["at"] < OLLAMA_EVERY:
        return _ollama["models"]
    _ollama["at"] = time.time()
    try:
        import requests
        _ollama["models"] = requests.get(config.OLLAMA_URL.rstrip("/") + "/api/ps", timeout=1.5).json().get("models") or []
    except Exception:
        _ollama["models"] = []
    return _ollama["models"]


def _coding_agent(agent: str) -> dict:
    import project_builder
    name = project_builder.AGENT_LABELS.get(agent, agent)
    exe = project_builder.agent_exe(agent)
    chosen = config.CODING_AGENT == agent
    builds = [j for j in _working_builds() if j.get("agent", config.CODING_AGENT) == agent]
    term_sessions, term_working = [], []
    try:
        import agent_monitor
        term_sessions = [s for s in agent_monitor.snapshot() if s.get("slug") == agent]
        term_working = [s for s in term_sessions if s.get("state") == "working"]
    except Exception:
        pass
    role = "Agen koding" + (" (dipilih)" if chosen else "")
    base = {"id": agent, "name": name, "role": role, "icon": "rocket" if agent == "antigravity" else "code",
            "tone": "#b69cff" if agent == "antigravity" else "#f0a37c"}
    if not exe and not term_sessions:
        return {**base, "state": "off", "status": "Tidak terpasang", "detail": "programnya tidak ada di laptop",
                "stats": [["Dipakai untuk", "membuat project, file, gambar" if agent == "antigravity" else "membuat project"],
                          ["Status", "tidak ditemukan di PATH atau ~/.local/bin"]]}
    version = _version(agent, exe) if exe else ""
    quota = project_builder.quota_left() if agent == "antigravity" else ""
    busy = bool(builds or term_working)
    state, status = ("down", "Kuota habis") if quota else ("ok", "Bekerja" if busy else ("Terbuka" if term_sessions else "Siap"))
    active_labels = [str(j.get("name") or j.get("title") or "project") for j in builds]
    for s in term_sessions:
        loc = s.get("project") or "terminal"
        if s.get("workspace"):
            loc += f" (WS {s['workspace']})"
        active_labels.append(f"{loc} [{'bekerja' if s.get('state') == 'working' else 'siaga'}]")
    stats = [["Program", exe.replace(str(__import__('pathlib').Path.home()), "~") if exe else "aktif di terminal"],
             ["Versi", version or "memeriksa…"],
             ["Dipilih sebagai agen koding", "ya" if chosen else "tidak"],
             ["Sesi aktif", ", ".join(active_labels) or "tidak ada"]]
    if agent == "antigravity":
        stats.append(["Dipakai juga untuk", "gambar, file, analisis sistem"])
    if quota:
        stats.append(["Kuota", quota])
    else:
        stats.append(["Kuota", "tidak bisa dibaca dari luar; Digidaw memberi tahu bila habis"])
    short_quota = re.sub(r"^.*?(pulih)", r"\1", quota).replace(" lagi", "") if quota else ""
    term_detail = ""
    if term_working:
        top = term_working[0]
        term_detail = (top.get("project") or "terminal") + (f" · WS {top['workspace']}" if top.get("workspace") else "")
    elif term_sessions:
        top = term_sessions[0]
        term_detail = "siaga · " + (top.get("project") or "terminal") + (f" (WS {top['workspace']})" if top.get("workspace") else "")
    return {**base, "state": state, "status": status, "busy": busy,
            "detail": short_quota or term_detail or (f"membangun {len(builds)} project" if builds else (f"versi {version}" if version else "terpasang")),
            "stats": stats}


def _working_builds() -> list[dict]:
    import project_builder
    return [j for j in list(project_builder._jobs.values()) if j.get("status") in ("queued", "building", "starting")]


def _working_generations() -> list[dict]:
    import generator                     # (its snapshot() also looks up the output folders: not needed here)
    return [j for j in list(generator._jobs.values()) if j.get("status") == "working"]


def _google_speech() -> dict:
    import stt
    if events.state.get("text_mode"):
        return {"id": "google_stt", "name": "Google Speech", "role": "Pengenal suara", "icon": "mic", "tone": "#6fd3ff",
                "state": "off", "status": "Mode teks", "detail": "Mikrofon tidak digunakan", "stats": []}
    engine = getattr(stt, "stt_engine", None)
    online = bool(getattr(engine, "online", True))
    counts, times = _today()
    took = _median(times.get("dikenali"))
    if online:
        detail = f"dikenali ±{_seconds(took)}" if took is not None else "siap"
    else:
        detail = "offline: pakai Whisper di laptop" if stt.offline_available() else "offline: gunakan perintah ketik"
    stats = [["Dipakai untuk", "mengubah suara Tuan menjadi teks"], ["Kunci", "tidak perlu"],
             ["Kecepatan hari ini (median)", _seconds(took) + " setelah selesai bicara" if took is not None else "—"],
             ["Ditanya ulang karena macet", str(counts.get("google_ditanya_lagi", 0))],
             ["Tidak terbaca", str(counts.get("google_tak_terbaca", 0))]]
    return {"id": "google_stt", "name": "Google Speech", "role": "Pengenal suara", "icon": "mic", "tone": "#6fd3ff",
            "state": "ok" if online else "down", "status": "Tersambung" if online else "Terputus",
            "detail": detail,
            "stats": stats}


def _whisper() -> dict:
    import local_stt
    loaded = local_stt.loaded_devices()
    devices = list(dict.fromkeys(device for _, device in loaded))
    ready = bool(loaded) or local_stt.available(local_stt.GATE_MODEL) or local_stt.available(local_stt.OFFLINE_MODEL)
    stats = [["Dipakai untuk", "mendengar nama Digidaw lebih cepat, dan pengganti Google saat offline"],
             ["Model dimuat", ", ".join(size for size, _ in loaded) or "belum"],
             ["Berjalan di", " + ".join(devices) or "belum dimuat"], ["Kuota", "tanpa batas (lokal)"]]
    return {"id": "whisper", "name": "Whisper", "role": "Telinga lokal", "icon": "wave", "tone": "#9fe870",
            "state": "ok" if ready else "off", "status": ("Siap di GPU" if "GPU" in devices else "Siap") if ready else "Tidak terpasang",
            "detail": ", ".join(f"{size} · {device}" for size, device in loaded) or "lokal, tanpa kuota", "stats": stats}


def _ardi() -> dict:
    import tts
    engine = tts.tts_engine
    ok = engine.edge_ok()
    counts, times = _today()
    start = _median(times.get("suara_mulai"))
    spoken = len(times.get("suara_mulai") or [])
    stats = [["Suara", config.EDGE_VOICE_ID.replace("-", " ").replace("Neural", "")], ["Kunci", "tidak perlu"],
             ["Suara mulai (median hari ini)", _seconds(start)], ["Kalimat hari ini", str(spoken)],
             ["Memakai suara cadangan", str(counts.get("suara_cadangan", 0))], ["Jawaban terputus", str(counts.get("jawaban_terputus", 0))],
             ["Diminta ulang lewat sambungan baru", str(counts.get("edge_ditanya_lagi", 0))]]
    if events.state.get("online") is False:
        stats.append(["Kembali dicoba", "saat koneksi pulih"])
    elif not ok:
        stats.append(["Kembali dicoba", f"pukul {_clock(engine.edge_down_until)}"])
    return {"id": "edge", "name": "Suara Ardi", "role": "Suara Digidaw", "icon": "speaker", "tone": "#4ad4ff",
            "state": "ok" if ok else "down", "status": "Tersambung" if ok else "Terputus",
            "detail": (f"mulai ±{_seconds(start)}" if start is not None else "Microsoft Edge") if ok else "sementara pakai suara cadangan",
            "stats": stats}


def _piper() -> dict:
    import tts
    ready = tts.PIPER_MODEL.exists()
    counts, _ = _today()
    return {"id": "piper", "name": "Piper", "role": "Suara cadangan", "icon": "speaker2", "tone": "#c9a7ff",
            "state": "ok" if ready else "off", "status": "Siaga" if ready else "Tidak terpasang",
            "detail": f"dipakai {counts.get('suara_cadangan', 0)}× hari ini" if ready else "model tidak ada",
            "stats": [["Dipakai untuk", "bicara saat server suara Ardi tidak menjawab sama sekali"], ["Kuota", "tanpa batas (lokal)"],
                      ["Dipakai hari ini", str(counts.get("suara_cadangan", 0))]]}


def _voiceprint() -> dict:
    import voiceprint
    s = voiceprint.status()
    if s.get("state") == "mati":
        return {"id": "voiceprint", "name": "Sidik suara", "role": "Pengenal pemilik", "icon": "finger", "tone": "#ffb44f",
                "state": "off", "status": "Mati", "detail": "tidak dipakai", "stats": []}
    active = s.get("state") == "aktif"
    stats = [["Dipakai untuk", "mengabaikan suara orang lain saat panggilan meragukan"],
             ["Dipelajari dari", f"{s.get('mine_seen', 0)} perintah Tuan"], ["Suara lain dikenal", str(s.get("others_seen", 0))]]
    if active:
        stats.append(["Batas", f"{s.get('line', 0):.2f}".replace(".", ",")])
        if "others_turned_away" in s:
            stats.append(["Suara lain di bawah batas", f"{round(s['others_turned_away'] * 100)}%"])
    else:
        stats.append(["Mulai aktif setelah", f"{s.get('mine_needed', 40)} perintah dan {s.get('others_needed', 40)} suara lain"])
    return {"id": "voiceprint", "name": "Sidik suara", "role": "Pengenal pemilik", "icon": "finger", "tone": "#ffb44f",
            "state": "ok", "status": "Aktif" if active else "Mengamati",
            "detail": f"dari {s.get('mine_seen', 0)} perintah" + (f" · batas {s.get('line', 0):.2f}".replace(".", ",") if active else ""),
            "stats": stats}


def _images() -> dict:
    import generator
    import project_builder
    exe = project_builder.agent_exe("antigravity")
    failed_at = generator._image_agent_failed_at[0]
    recent_failure = failed_at and time.time() - failed_at < generator.AGENT_IMAGE_BROKEN
    jobs = _working_generations()
    state, status = ("warn", "Pakai cadangan") if recent_failure else ("ok", "Membuat" if jobs else "Siap") if exe else ("warn", "Cadangan saja")
    return {"id": "images", "name": "Pembuat gambar", "role": "Gambar & file", "icon": "image", "tone": "#ff8fb1", "state": state,
            "status": status, "busy": bool(jobs),
            "detail": ("cadangan Pollinations dipakai" if recent_failure else "Antigravity · cadangan siap") if exe else "Pollinations, tanpa kunci",
            "stats": [["Utama", "Antigravity (generate_image)" if exe else "tidak ada"], ["Cadangan", "Pollinations, tanpa kunci, 1 gambar per 45 dtk"],
                      ["Gagal terakhir", _ago(failed_at) if failed_at else "tidak ada"], ["Sedang dibuat", str(len(jobs))]]}


PROVIDERS = (_gemini, _qwen, lambda: _coding_agent("antigravity"), lambda: _coding_agent("claude"), _google_speech, _whisper, _ardi,
             _piper, _voiceprint, _images)


SHORT_NAMES = {"claude": "Claude", "google_stt": "Google", "edge": "Ardi", "images": "Gambar"}     # (a small HUD: one line per card)


def providers() -> list[dict]:
    found = []
    for look in PROVIDERS:
        try:
            found.append(look())
            found[-1].setdefault("short", SHORT_NAMES.get(found[-1]["id"], found[-1]["name"]))
        except Exception as e:
            name = getattr(look, "__name__", "ai").strip("_<>") or "ai"
            diag.warn_once(f"ai_status.{name}", "status AI tidak terbaca", e)
    return found


# ───────────────────────────── Digidaw's own agents ─────────────────────────────

def agents() -> list[dict]:
    import events
    out = []

    def add(id_, name, icon, active, status, detail="", focus=""):
        item = {"id": id_, "name": name, "icon": icon, "active": bool(active), "status": status, "detail": detail}
        if focus:
            item["focus"] = focus
        out.append(item)

    try:
        state = events.state.get("status", "idle")
        add("listen", "Pendengar", "mic", state in ("listening", "speaking", "thinking"),
            {"listening": "Mendengarkan", "speaking": "Berbicara", "thinking": "Berpikir"}.get(state, "Siaga"), "suara & HUD")
    except Exception:
        pass
    try:
        import web_agent
        busy = web_agent.running()
        add("web", "Agen riset web", "globe", busy, "Mencari" if busy else "Siaga", str(web_agent._job.get("what") or "")[:60] if busy else "browser sendiri")
    except Exception:
        pass
    try:
        import screen_agent
        busy = screen_agent.running()
        add("screen", "Agen layar", "cursor", busy, ("Menunggu Tuan" if screen_agent.waiting() else "Bekerja") if busy else "Siaga",
            str(screen_agent._job.get("task") or "")[:60] if busy else "klik & ketik di layar")
    except Exception:
        pass
    try:
        import project_builder
        builds = _working_builds()
        add("build", "Pembuat project", "code", builds, f"{len(builds)} berjalan" if builds else "Siaga",
            project_builder.AGENT_LABELS.get(config.CODING_AGENT, config.CODING_AGENT))
    except Exception:
        pass
    try:
        import agent_monitor
        terms = agent_monitor.snapshot()
        working_terms = [s for s in terms if s.get("state") == "working"]
        top_term = (working_terms or terms or [None])[0]
        term_detail = "Antigravity, Claude, Codex…"
        focus_slug = ""
        if top_term:
            focus_slug = str(top_term.get("slug") or "")
            term_detail = f"{top_term.get('brand', 'Agen')} · {top_term.get('project') or 'terminal'}" + (
                f" (WS {top_term['workspace']})" if top_term.get("workspace") else "")
        add("terminal_agent", "Agen terminal", "rocket", working_terms,
            f"{len(working_terms)} bekerja" if working_terms else (f"{len(terms)} terbuka" if terms else "Siaga"),
            term_detail, focus=focus_slug)
    except Exception:
        pass
    try:
        import automations
        rules = [r for r in automations.snapshot() if r.get("enabled", True)]
        add("automations", "Aturan otomatis", "spark", rules, f"{len(rules)} aktif" if rules else "Siaga",
            rules[0].get("text", "jika … maka …")[:48] if rules else "jika … maka …")
    except Exception:
        pass
    try:
        import workspace_sessions
        ws_items = [w for w in workspace_sessions.snapshot() if not w.get("auto")]
        add("workspace_sessions", "Ruang kerja", "layers", ws_items,
            f"{len(ws_items)} tersimpan" if ws_items else "Siaga",
            ", ".join(w["name"] for w in ws_items[:3]) if ws_items else "simpan ruang kerja …")
    except Exception:
        pass
    try:
        jobs = _working_generations()
        add("generate", "Pembuat gambar", "image", jobs, f"{len(jobs)} berjalan" if jobs else "Siaga", "gambar & dokumen")
    except Exception:
        pass
    try:
        import watchers
        watching = watchers.snapshot()
        add("watch", "Pemantau", "eye", watching, f"{len(watching)} pantauan" if watching else "Siaga", "kabari saya kalau …")
    except Exception:
        pass
    try:
        import system_control
        timers = system_control.timers_snapshot()
        soon = sorted(str(t.get("due") or "") for t in timers if t.get("due"))      # (ISO text: sorts by time)
        add("time", "Pengingat", "bell", timers, (f"{len(timers)} aktif" if timers else "Siaga"),
            f"berikutnya {soon[0][11:16].replace(':', '.')}" if soon else "alarm, timer, pengingat")
    except Exception:
        pass
    try:
        import presence
        away = presence.is_away()
        add("home", "Rumah", "home", config.LAMP_AUTO, "Tuan pergi" if away else ("Otomatis" if config.LAMP_AUTO else "Manual"),
            "lampu & kehadiran")
    except Exception:
        pass
    try:
        mem = _memory_counts()
        add("mind", "Kebiasaan", "spark", mem["automatic"], f"{mem['habits']} dikenal", f"{mem['automatic']} dilakukan sendiri")
    except Exception:
        pass
    return out


# ───────────────────────────── what it has learned ─────────────────────────────

def _memory_counts() -> dict:
    if time.time() - _memory["at"] < MEMORY_EVERY:
        return _memory
    _memory["at"] = time.time()
    try:
        import mind
        _memory["habits"] = len(mind.habits_noticed())
        _memory["automatic"] = sum(1 for kept in (mind._state.get("offers") or {}).values() if kept.get("auto"))
    except Exception as e:
        diag.warn_once("ai_status.mind", "kebiasaan tidak terbaca untuk HUD", e)
    return _memory


def memory() -> dict:
    out = {}
    try:
        import memory as long_term
        out["facts"] = len(long_term.all_facts())
    except Exception:
        out["facts"] = 0
    try:
        import experience
        out["corrections"] = experience.count()
    except Exception:
        out["corrections"] = 0
    try:
        import voiceprint
        out["voice"] = voiceprint.status().get("mine_seen", 0)
    except Exception:
        out["voice"] = 0
    mem = _memory_counts()
    out["habits"], out["automatic"] = mem["habits"], mem["automatic"]
    counts, _ = _today()
    out["commands"] = counts.get("perintah_suara", 0)
    routes = {"Langsung": counts.get("rute_cepat", 0), "Qwen": counts.get("rute_lokal", 0), "Gemini": counts.get("rute_gemini", 0)}
    total = sum(routes.values())
    out["routes"] = [{"name": k, "n": v, "share": round(v / total, 3) if total else 0} for k, v in routes.items()]
    return out


def snapshot() -> dict:
    found = providers()
    used = [p for p in found if p["state"] != "off"]
    return {"at": time.time(), "providers": found, "connected": sum(p["state"] == "ok" for p in used), "total": len(used),
            "down": sum(p["state"] == "down" for p in used), "agents": agents(), "memory": memory()}
