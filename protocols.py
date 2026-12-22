"""
Protocols: named multi-step routines ("Digidaw, aktifkan protokol kerja", "House Party Protocol").

Each step calls one of DIGIDAW's skills by name. Protocols live in protocols.json (created
with defaults on first run) so they can be edited by hand or created by voice via create_protocol.
"""
import json
import re
import time
import difflib

import config
import storage
import smarthome

T = config.USER_TITLE
PROTOCOLS_FILE = config.STATE_DIR / "protocols.json"

SMART_SLEEP_DESCRIPTION = "Tidur cerdas: alarm & jadwal besok, lampu dan layar mati, musik berhenti sendiri setelah 1 jam"
DEFAULT_PROTOCOLS = {
    "kerja": {
        "aliases": ["work", "mode kerja", "work mode", "kantor"],
        "description": "Siapkan lingkungan kerja: VS Code, GitHub, volume pelan",
        "steps": [
            {"tool": "media_control", "args": {"action": "pause"}},
            {"tool": "open_application", "args": {"name": "vs code"}},
            {"tool": "open_website", "args": {"site": "github"}},
            {"tool": "set_volume", "args": {"level": 30}},
            {"tool": "lamp_scene", "args": {"scene": "kerja"}},
        ],
    },
    "santai": {
        "aliases": ["relax", "chill", "mode santai", "rileks"],
        "description": "Musik lofi santai dan layar lebih nyaman",
        "steps": [
            {"tool": "play_youtube", "args": {"query": "lofi hip hop chill beats", "mix": True}},
            {"tool": "set_volume", "args": {"level": 35}},
            {"tool": "set_brightness", "args": {"level": 60}},
            {"tool": "lamp_scene", "args": {"scene": "santai"}},
        ],
    },
    "fokus": {
        "aliases": ["focus", "pomodoro", "belajar", "mode fokus"],
        "description": "Sesi fokus Pomodoro 25 menit dengan musik konsentrasi",
        "steps": [
            {"tool": "window_action", "args": {"action": "minimize_all"}},
            {"tool": "play_youtube", "args": {"query": "deep focus music for studying", "mix": True}},
            {"tool": "set_volume", "args": {"level": 25}},
            {"tool": "lamp_scene", "args": {"scene": "fokus"}},
            {"tool": "set_timer", "args": {"minutes": 25, "message": "Sesi fokus 25 menit selesai. Saatnya istirahat 5 menit."}},
        ],
    },
    "tidur": {
        "aliases": ["sleep", "good night", "mode tidur", "selamat tidur"],
        "description": SMART_SLEEP_DESCRIPTION,
        "steps": [
            {"tool": "go_to_sleep", "args": {}},
        ],
        "smart_sleep": True,
        "lamp_added": True,            # (the smart sleep switches the lamp off itself)
    },
    "bersih": {
        "aliases": ["clean slate", "cleanup", "bersih-bersih", "pembersihan"],
        "description": "Clean Slate Protocol: hapus file temp dan kosongkan Recycle Bin",
        "steps": [
            {"tool": "system_cleanup", "args": {}},
        ],
    },
    "pesta": {
        "aliases": ["house party", "party", "house party protocol"],
        "description": "House Party Protocol: musik pesta, volume besar",
        "steps": [
            {"tool": "play_youtube", "args": {"query": "party hits mix", "mix": True}},
            {"tool": "set_volume", "args": {"level": 70}},
            {"tool": "lamp_scene", "args": {"scene": "pesta"}},
        ],
    },
}
# the lamp joined the built-in protocols later (1 Nov 2026): protocols.json files made before get the step once
# (where to put it: "end", or before the step with that tool)
LAMP_STEPS = {"kerja": ({"tool": "lamp_scene", "args": {"scene": "kerja"}}, "end"),
              "santai": ({"tool": "lamp_scene", "args": {"scene": "santai"}}, "end"),
              "fokus": ({"tool": "lamp_scene", "args": {"scene": "fokus"}}, "set_timer"),
              "tidur": ({"tool": "lamp_power", "args": {"on": False}}, "sleep_pc"),
              "pesta": ({"tool": "lamp_scene", "args": {"scene": "pesta"}}, "end")}
LAMP_TOOLS = ("lamp_power", "lamp_brightness", "lamp_color", "lamp_scene")


def load() -> dict:
    protocols = storage.load_json(PROTOCOLS_FILE)
    missing = not PROTOCOLS_FILE.exists()
    if not isinstance(protocols, dict):
        if missing:
            save(DEFAULT_PROTOCOLS)
        return json.loads(json.dumps(DEFAULT_PROTOCOLS))
    changed = _add_lamp_steps(protocols)
    changed = _to_smart_sleep(protocols) or changed
    if changed or missing:
        save(protocols)
    return protocols


# the built-in "tidur" before the smart sleep (sleep_assistant): its steps, with and without the lamp step added on 1 Nov
OLD_SLEEP_TOOLS = (["media_control", "set_brightness", "set_volume", "sleep_pc"],
                   ["media_control", "set_brightness", "set_volume", "lamp_power", "sleep_pc"])


_names_seen = {"at": 0.0, "names": frozenset()}


def names() -> frozenset:
    """The routines' names, read only (no migration, nothing saved): for a route, which has to stay quick and pure."""
    if time.time() - _names_seen["at"] > 5:
        try:
            data = storage.load_json(PROTOCOLS_FILE, DEFAULT_PROTOCOLS)
        except Exception:
            data = DEFAULT_PROTOCOLS
        _names_seen.update(at=time.time(), names=frozenset(str(k).lower() for k in data) if isinstance(data, dict) else frozenset())
    return _names_seen["names"]


def _to_smart_sleep(protocols: dict) -> bool:
    """"mode tidur" ran the built-in routine "tidur", whose last step put the laptop to sleep: and the morning alarm with it, which only
    rings while the laptop is on. The commands list (and "saya mau tidur") is the smart sleep: the untouched built-in becomes that, once.
    A "tidur" the user changed stays as it is (20 Nov)."""
    p = protocols.get("tidur")
    if not isinstance(p, dict) or p.get("smart_sleep"):
        return False
    tools = [step.get("tool") for step in p.get("steps", []) if isinstance(step, dict)]
    if tools not in OLD_SLEEP_TOOLS:
        return False
    p["steps"] = [{"tool": "go_to_sleep", "args": {}}]
    p["description"] = SMART_SLEEP_DESCRIPTION
    p["aliases"] = [a for a in p.get("aliases", []) if a.lower() != "malam"]   # ("mode malam" may well be the lamp)
    p["smart_sleep"] = True
    return True


def _add_lamp_steps(protocols: dict) -> bool:
    """Give the built-in protocols their lamp step, once (a step the user removes later stays removed)."""
    changed = False
    for key, (step, before) in LAMP_STEPS.items():
        p = protocols.get(key)
        if not isinstance(p, dict) or p.get("lamp_added"):
            continue
        steps = p.setdefault("steps", [])
        if not any(isinstance(s, dict) and s.get("tool") in LAMP_TOOLS for s in steps):
            at = next((i for i, s in enumerate(steps) if isinstance(s, dict) and s.get("tool") == before), len(steps))
            steps.insert(at, json.loads(json.dumps(step)))
        p["lamp_added"] = True
        changed = True
    return changed


def save(protocols: dict):
    storage.save_json(PROTOCOLS_FILE, protocols, backup=True, indent=2)
    _names_seen["at"] = 0.0


def _resolve(name: str, protocols: dict) -> str | None:
    n = name.lower().replace("protokol", "").replace("protocol", "").strip()
    for key, p in protocols.items():
        if n == key or n in [a.lower() for a in p.get("aliases", [])]:
            return key
    for key, p in protocols.items():
        if key in n or any(a.lower() in n for a in p.get("aliases", [])):
            return key
    names = {a.lower(): k for k, p in protocols.items() for a in [k, *p.get("aliases", [])]}
    close = difflib.get_close_matches(n, list(names), n=1, cutoff=0.7)
    return names[close[0]] if close else None


# a new window has to appear before the next step ("buka Firefox", then "pindah ke workspace 2")
PAUSE_AFTER = {"open_on_workspace": 0.3, "open_application": 1.5, "open_many": 2.0, "open_website": 1.0, "open_folder": 1.0, "switch_workspace": 0.4, "move_to_workspace": 0.4}
MAX_WAIT = 30
# Opening steps wait for their window: started almost at once (0.3 s apart), the apps' windows came up together and were moved to their
# workspaces one after another, and the screen flicked back and forth (20 Nov, "mode gabut"). Now one app at a time: its window up, settled
# where it belongs, then the next.
WINDOW_WAIT = {"open_on_workspace": 15.0, "open_application": 15.0, "open_many": 20.0, "open_folder": 6.0, "open_website": 4.0}
WINDOW_SETTLE = 1.5            # a window counts as settled when no other new one came this long (the app's splash, then its window)
BATCH_SETTLE = 0.5             # ...or this long once every app of the workspace has its window
STEP_GAP = 0.5                 # and a moment before the next workspace
SAME_PLACE_GAP = 0.3           # between two apps of the same workspace: started one after another, as quickly as before
ALREADY_OPEN_RE = re.compile(r"\b(?:ada di workspace|sudah (?:terbuka|kebuka|ada|jalan|berjalan)|dipindah)\b", re.IGNORECASE)


def _window_ids() -> set:
    try:
        import window_manager as wm
        return {w["hwnd"] for w in wm._windows()}
    except Exception:
        return set()


def _wait_for_window(before: set, tool: str, result: str | None, expected: int = 1):
    """After the opening steps of one workspace: until their windows are up (`expected` new ones, or nothing new for WINDOW_SETTLE s),
    capped by the step's longest wait, then a short gap. An app that was open already brings no window to wait for."""
    if result and ALREADY_OPEN_RE.search(result) and expected <= 1:
        return
    deadline = time.time() + WINDOW_WAIT.get(tool, 6.0)
    seen, last_new = set(before), 0.0
    while time.time() < deadline:
        now = _window_ids()
        if now - seen:
            seen |= now
            last_new = time.time()
        if len(seen - before) >= expected and last_new and time.time() - last_new >= BATCH_SETTLE:
            break
        if last_new and time.time() - last_new >= WINDOW_SETTLE:
            break
        time.sleep(0.25)
    time.sleep(STEP_GAP)


WORKSPACE_SAID_RE = re.compile(r"\b(?:workspace|work space|ws|ruang kerja)\s*(\d{1,2})\b", re.IGNORECASE)


def _opens(step: dict) -> bool:
    """The step opens something (an app, a site, a folder): it may join the openings before it."""
    if step.get("tool") in WINDOW_WAIT:
        return True
    said = step.get("say") or ""
    if not said or step.get("tool"):
        return False
    try:
        import brain
        route = brain._route(said)
    except Exception:
        route = None
    return bool(route and route[0] in WINDOW_WAIT) or bool(re.match(r"(?:buka|bukakan|open|jalankan)\b", said.strip(), re.IGNORECASE))


def _step_workspace(step: dict) -> str:
    """Where a step opens things: its workspace, or "" for where the user is."""
    args = step.get("args") or {}
    if args.get("workspace"):
        return str(args["workspace"])
    m = WORKSPACE_SAID_RE.search(step.get("say") or "")
    return m[1] if m else ""


def _quietly():
    """A routine opens its apps where they belong and leaves the screen where the user is."""
    import linux_desktop
    return linux_desktop.quiet_opening()


def _run_step(step: dict) -> str | None:
    """One step, done. Its result; None when there is nothing to do or say. Steps made by talking are the words that were said."""
    import brain
    said = step.get("say")
    if said and not step.get("tool"):
        wait = re.fullmatch(r"tunggu (\d{1,2})(?: detik)?", said.lower())
        if wait:
            time.sleep(min(int(wait[1]), MAX_WAIT))
            return None
        return brain.run_phrase(said)
    tool, args = step.get("tool"), step.get("args", {}) or {}
    if tool == "wait":
        time.sleep(min(float(args.get("seconds", 1)), MAX_WAIT))
        return None
    fn = brain.TOOL_MAP.get(tool)
    if not fn or tool in ("run_protocol", "create_protocol", "delete_protocol"):
        return f"langkah '{tool}' dilewati, tidak dikenal"
    if tool in LAMP_TOOLS and not smarthome.has_lamps():
        return None                          # no lamp connected: the step is simply not there
    return str(fn(**args))


_running: dict = {}             # {"key", "at"} while a routine runs (core gives it longer than an ordinary command)


def running() -> dict | None:
    return dict(_running) if _running else None


ROUTINE_SAID_FROM = 3


def run_protocol(name: str) -> str:
    """Run a saved multi-step routine, the user's own or a built-in one: 'kerja', 'santai', 'fokus' (Pomodoro),
    'tidur', 'bersih' (Clean Slate), 'pesta' (House Party). See list_protocols for all."""
    import brain
    import habits
    import safety
    protocols = load()
    key = _resolve(name, protocols)
    if not key:
        return f"Rutinitas '{name}' tidak ditemukan, {T}. Yang ada: {', '.join(protocols)}."
    failed = []
    if len(protocols[key].get("steps", [])) >= ROUTINE_SAID_FROM and brain.speaking_aloud():     # (9 s of silence while "mode gabut" opened its apps)
        import threading
        import tts
        threading.Thread(target=tts.speak_filler, args=(f"Menjalankan rutinitas {key}.",), daemon=True, name="routine-said").start()   # (speaking waits for the sentence: the apps don't)
    _running.update(key=key, at=time.time())
    try:
        return _run_steps(key, protocols, brain, habits, safety)
    finally:
        _running.clear()


def _browser_is_open() -> bool:
    try:
        import window_manager as wm
        for w in wm._windows():
            ident = f"{w.get('process', '')} {w.get('class', '')}".lower()
            if any(b in ident for b in ("firefox", "chrome", "chromium", "brave", "msedge")):
                return True
    except Exception:
        pass
    return False


def _expected_windows_for(step: dict, tool: str, result: str | None, browser_open: bool) -> int:
    """How many brand-new OS windows this step will spawn (0 when already open or opening tabs in an existing browser)."""
    if result and ALREADY_OPEN_RE.search(result):
        return 0
    if tool == "open_website":
        return 0 if browser_open else 1
    if tool == "open_many":
        args = step.get("args") or {}
        names = args.get("names") or []
        if not names and step.get("say"):
            try:
                import brain
                rt = brain._route(step["say"].lower())
                names = (rt[1].get("names") or []) if rt and rt[0] == "open_many" else []
            except Exception:
                names = []
        if names:
            import system_control as sc
            app_count = sum(1 for n in names if not sc._match_key(str(n), sc.WEBSITES))
            site_count = len(names) - app_count
            return app_count + (1 if site_count and not browser_open else 0)
    return 1


def _run_steps(key: str, protocols: dict, brain, habits, safety) -> str:
    failed = []
    with _quietly():
        steps = protocols[key].get("steps", [])
        batch = {"before": None, "tool": "", "result": "", "expected": 0}     # the opening steps of one workspace, waited for together
        browser_open = _browser_is_open()
        for index, step in enumerate(steps):
            calls = len(brain._calls_this_turn)
            if batch["before"] is None:
                batch["before"] = _window_ids()
            try:
                result = _run_step(step)
            except Exception as e:
                if type(e).__name__ == "Cancelled":
                    raise
                result = f"gagal: {e}"
            failed_step = bool(result and habits.FAILED_RESULT.search(result))
            if failed_step:
                failed.append(step_words(step))
            ran = brain._calls_this_turn[calls:]
            tool = ran[-1][0] if ran else step.get("tool", "")
            if tool in WINDOW_WAIT and not failed_step:
                added_expected = _expected_windows_for(step, tool, result, browser_open)
                if tool in ("open_website", "open_on_workspace", "open_application", "open_many"):
                    if "firefox" in str(step).lower() or "chrome" in str(step).lower() or tool == "open_website":
                        browser_open = True
                batch.update(tool=tool, result=result or "")
                batch["expected"] += added_expected
                following = steps[index + 1] if index + 1 < len(steps) else None
                if following is not None and _opens(following) and _step_workspace(following) == _step_workspace(step):
                    if added_expected > 0:
                        time.sleep(SAME_PLACE_GAP)
                    continue
                if batch["expected"]:
                    _wait_for_window(batch["before"], batch["tool"], "", batch["expected"])
                elif tool in ("open_website", "open_many"):
                    time.sleep(0.15)
                batch.update(before=None, tool="", result="", expected=0)
            else:
                if batch["expected"]:                # (a step of another kind after the openings: their windows first)
                    _wait_for_window(batch["before"], batch["tool"], "", batch["expected"])
                batch.update(before=None, tool="", result="", expected=0)
                if tool in PAUSE_AFTER:
                    time.sleep(0.15 if tool == "open_website" and browser_open else PAUSE_AFTER[tool])
    if safety.has_pending():                 # a step that needs "ya" is asked at the end, when the rest has run
        return safety.question()
    trouble = f" Yang tidak berhasil: {', '.join(failed)}." if failed else ""
    return f"Rutinitas {key} sudah jalan, {T}.{trouble}"


_STEP_WORDS = {"open_application": "buka {name}", "open_website": "buka {site}", "set_volume": "volume {level}", "set_brightness": "kecerahan {level}",
               "play_youtube": "putar {query}", "lamp_scene": "lampu {scene}", "set_timer": "timer {minutes} menit", "sleep_pc": "tidurkan laptop",
               "system_cleanup": "bersihkan file sementara", "wait": "tunggu {seconds} detik"}


def step_words(step: dict) -> str:
    """A step the way one would say it."""
    if step.get("say"):
        return step["say"]
    tool, args = step.get("tool", ""), step.get("args", {}) or {}
    if tool == "switch_workspace":
        return "pindah ke workspace " + str(args.get("workspace", ""))
    if tool == "lamp_brightness":
        return "kecerahan lampu " + str(args.get("percent", ""))
    if tool == "lamp_power":
        return "nyalakan lampu" if args.get("on") else "matikan lampu"
    if tool == "media_control":
        return {"pause": "jeda musik", "play": "lanjutkan musik", "next": "lagu berikutnya"}.get(args.get("action"), "kontrol musik")
    if tool == "window_action":
        return {"minimize_all": "sembunyikan semua jendela"}.get(args.get("action"), "atur jendela")
    try:
        return _STEP_WORDS[tool].format(**args)
    except (KeyError, IndexError):
        return tool.replace("_", " ")


def for_hud() -> list[dict]:
    """The routines for the screen: the user's own first."""
    rows = [{"key": key, "custom": bool(p.get("custom")), "steps": [step_words(s) for s in p.get("steps", [])]} for key, p in load().items()]
    return sorted(rows, key=lambda r: not r["custom"])


def for_hud_one(key: str) -> list[str]:
    return [step_words(s) for s in load().get(key, {}).get("steps", [])]


def list_protocols() -> str:
    """List all available protocols and what they do."""
    protocols = load()
    return "Protokol tersedia: " + "; ".join(f"{k} ({p.get('description', '')})" for k, p in protocols.items())


def create_protocol(name: str, steps_json: str, description: str = "") -> str:
    """Create or replace a custom protocol. steps_json = JSON array of steps, each
    {"tool": "<tool name>", "args": {...}} using the same tools you can call, plus
    {"tool": "wait", "args": {"seconds": 2}}. Example:
    [{"tool":"open_application","args":{"name":"spotify"}},{"tool":"set_volume","args":{"level":40}}]"""
    import brain
    try:
        steps = json.loads(steps_json)
        assert isinstance(steps, list) and steps
    except (ValueError, AssertionError):
        return "Format langkah protokol tidak valid (harus JSON array)."
    for step in steps:
        tool = step.get("tool") if isinstance(step, dict) else None
        if tool != "wait" and tool not in brain.TOOL_MAP:
            return f"Tool '{tool}' tidak dikenal, protokol tidak disimpan."
        if not isinstance(step.get("args", {}), dict):
            return f"Argumen untuk '{tool}' harus berupa objek."
    protocols = load()
    key = name.lower().replace("protokol", "").replace("protocol", "").strip()
    protocols[key] = {"aliases": protocols.get(key, {}).get("aliases", []),
                      "description": description, "steps": steps}
    save(protocols)
    return f"Protokol {key} disimpan dengan {len(steps)} langkah, {T}."


def delete_protocol(name: str) -> str:
    """Delete a custom protocol."""
    protocols = load()
    key = _resolve(name, protocols)
    if not key:
        return f"Protokol '{name}' tidak ditemukan, {T}."
    del protocols[key]
    save(protocols)
    return f"Protokol {key} dihapus, {T}."


AI_TOOLS = [run_protocol, list_protocols, create_protocol, delete_protocol]
