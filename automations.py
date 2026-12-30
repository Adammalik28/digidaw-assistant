"""
Persistent Smart Automation Rules ("Kalau X maka Y" & Scheduled Routines) for Digidaw.

Supports natural Indonesian trigger-action rules stored in data/automations.json (mode 0600):
- schedule   : "Setiap hari kerja jam 8 pagi jalankan mode kerja", "Setiap jam 10 malam lampu merah dan kipas 5 persen"
- battery    : "Kalau baterai di bawah 25 persen aktifkan mode hemat daya", "Kalau charger dipasang matikan mode hemat daya"
- cpu_temp   : "Kalau suhu CPU di atas 80 derajat atur kipas 80 persen"
- app_open   : "Setiap kali buka Discord pindahkan ke workspace 1"
- bluetooth  : "Kalau bluetooth tersambung lanjutkan musik"
- agent_done : "Kalau Antigravity selesai lampu warna hijau"
- arriving   : "Kalau saya pulang malam hari lampu mode santai"

Safety & Quiet Guarantees:
- Destructive / shell / messaging tools are permanently blocked from automated execution.
- Obeys boot_dormant, silent mode (is_paused), and sleep_assistant.quiet_now() — never speaks out loud when quiet.
"""
import datetime
import os
import re
import threading
import time
import uuid
from pathlib import Path

import psutil

import config
import diag
import events
import storage

T = config.USER_TITLE
ANNOUNCE = None

STATE_FILE = Path(config.STATE_DIR) / "data" / "automations.json"
_REAL_STATE_FILE = STATE_FILE
CHECK_EVERY = 5.0
MAX_RULES = 50

FORBIDDEN_AUTO_TOOLS = frozenset({
    "shutdown_pc", "restart_pc", "sleep_pc", "log_off", "delete_file", "empty_recycle_bin",
    "system_cleanup", "clean_temp_files", "run_command", "run_as_root", "reply_message",
    "compose", "send_to_agent", "type_text", "press_keys", "click_on_screen", "do_on_screen", "point_and_speak",
    "close_all_apps", "delete_event", "delete_protocol", "delete_automation", "forget", "forget_latest",
})

DAY_MAP = {
    "senin": 0, "selasa": 1, "rabu": 2, "kamis": 3, "jumat": 4, "jum'at": 4, "sabtu": 5, "minggu": 6, "ahad": 6,
}
DAY_NAMES = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]

_lock = threading.RLock()
_rules: list[dict] = []
_loaded = False
_started = False
_last_fired_id = ""
_seen_window_apps: set[str] = set()
_windows_primed = False
_prev_bt_connected: bool | None = None
_prev_plugged: bool | None = None


def _under_test() -> bool:
    return STATE_FILE == _REAL_STATE_FILE and os.environ.get("SDL_AUDIODRIVER") == "dummy"


def _quiet_blocked() -> bool:
    try:
        import core
        active = core.get_active()
        if active and (getattr(active, "_boot_dormant", False) or active.is_paused()):
            return True
    except Exception:
        pass
    try:
        import sleep_assistant
        if sleep_assistant.quiet_now():
            return True
    except Exception:
        pass
    return False


def _load():
    global _loaded
    if _loaded:
        return
    with _lock:
        if _loaded:
            return
        _loaded = True
        if _under_test():
            _rules[:] = []
            return
        data = storage.load_json(STATE_FILE, [])
        if isinstance(data, list):
            _rules[:] = [r for r in data if isinstance(r, dict) and r.get("id") and r.get("trigger") and r.get("actions")]


def _save():
    if _under_test():
        return
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            payload = list(_rules)
        storage.save_json(STATE_FILE, payload, mode=storage.PRIVATE, indent=2)
    except OSError as e:
        diag.warn_once("automations.save", "aturan otomatis tidak bisa disimpan", e)


def _publish():
    _save()
    snap = snapshot()
    events.state["automations"] = snap
    events.emit("automations", items=snap)


def describe_trigger(trig: dict) -> str:
    kind = trig.get("type", "")
    if kind == "schedule":
        days = trig.get("days") or list(range(7))
        hhmm = str(trig.get("time") or "08:00").replace(":", ".")
        if set(days) == set(range(7)):
            d_txt = "Setiap hari"
        elif set(days) == {0, 1, 2, 3, 4}:
            d_txt = "Hari kerja"
        elif set(days) == {5, 6}:
            d_txt = "Akhir pekan"
        else:
            d_txt = "Setiap " + ", ".join(DAY_NAMES[d] for d in days if 0 <= d <= 6)
        return f"{d_txt} jam {hhmm}"
    if kind == "battery":
        op = trig.get("op", "<")
        if op == "plugged":
            return "Saat charger dipasang"
        if op == "unplugged":
            return "Saat charger dicabut"
        return f"Baterai {'di bawah' if op == '<' else 'di atas'} {trig.get('value', 25)}%"
    if kind == "cpu_temp":
        return f"Suhu CPU {'di atas' if trig.get('op', '>') == '>' else 'di bawah'} {trig.get('value', 80)}°C"
    if kind == "app_open":
        return f"Saat buka {trig.get('app', 'aplikasi')}"
    if kind == "bluetooth":
        return "Saat Bluetooth tersambung" if trig.get("state", "connected") == "connected" else "Saat Bluetooth terputus"
    if kind == "agent_done":
        ag = trig.get("agent") or "agen koding"
        return f"Saat {ag.capitalize()} selesai"
    if kind == "arriving":
        part = f" ({trig['part_of_day']})" if trig.get("part_of_day") else ""
        return f"Saat kembali ke rumah{part}"
    return kind


def snapshot() -> list[dict]:
    _load()
    with _lock:
        return [
            {
                "id": r["id"],
                "name": r.get("name") or f"{describe_trigger(r['trigger'])} → {', '.join(a['say'] for a in r['actions'])}",
                "trigger_text": describe_trigger(r["trigger"]),
                "actions_text": ", ".join(a.get("say", "") for a in r.get("actions", [])),
                "enabled": bool(r.get("enabled", True)),
                "trigger_type": r["trigger"].get("type", ""),
            }
            for r in _rules
        ]


# ───────────────────────────── Parsing Indonesian Trigger + Actions ─────────────────────────────

def _parse_clock_part(text: str) -> str | None:
    import alarms
    clk = alarms.parse_clock(text)
    if clk:
        return f"{clk[0]:02d}:{clk[1]:02d}"
    m = re.search(r"\b(?:jam|pukul)\s*(\d{1,2})(?:[.:](\d{2}))?(?:\s*(pagi|siang|sore|petang|malam))?\b", text, re.I)
    if not m:
        return None
    hh, mm, mer = int(m[1]), int(m[2] or 0), (m[3] or "").lower()
    if mer in ("sore", "petang", "malam") and 1 <= hh <= 11:
        hh += 12
    elif mer == "siang" and 1 <= hh <= 10:
        hh += 12
    elif mer == "pagi" and hh == 12:
        hh = 0
    return f"{hh:02d}:{mm:02d}" if 0 <= hh <= 23 and 0 <= mm <= 59 else None


def _parse_days(text: str) -> list[int]:
    low = text.lower()
    if re.search(r"\bhari kerja\b|\bsenin\s*(?:sampai|hingga|-|s/d)\s*jum'?at\b", low):
        return [0, 1, 2, 3, 4]
    if re.search(r"\bakhir pekan\b|\bweekend\b|\bsabtu\s*(?:dan|sampai)\s*minggu\b", low):
        return [5, 6]
    found = sorted({idx for word, idx in DAY_MAP.items() if re.search(rf"\b{re.escape(word)}\b", low)})
    return found if found else [0, 1, 2, 3, 4, 5, 6]


def _parse_actions(action_phrase: str) -> tuple[list[dict] | None, str]:
    """Validate and convert action clauses into safe executable step dicts. Returns (steps, error_msg)."""
    import brain
    import habits
    import routines

    cleaned = re.sub(r"^(?:otomatis|langsung|tolong|coba|maka)\s+", "", action_phrase.strip(" .,!?"), flags=re.I)
    if not cleaned:
        return None, f"Aksi apa yang ingin dijalankan, {T}?"
    clauses = [c.strip(" .,") for c in re.split(r"\s*(?:,|;|\blalu\b|\bkemudian\b|\bterus\b|\bdan\b)\s*", cleaned) if c.strip(" .,")]
    steps = []
    for clause in clauses:
        clause = re.sub(r"^(?:otomatis|langsung|tolong|coba)\s+", "", clause, flags=re.I).strip()
        # Routine invocation: "jalankan mode kerja" / "aktifkan protokol santai" / "mode jam terbang"
        rm = routines.RUN_RE.fullmatch(clause.lower())
        if rm:
            rname = (rm.group("name") or rm.group("name2") or "").strip()
            import protocols
            resolved = protocols._resolve(rname, protocols.load())
            if resolved:
                if resolved == "tidur":
                    return None, f"Mode tidur tidak diizinkan berjalan otomatis tanpa perintah langsung, {T}."
                steps.append({"say": f"jalankan rutinitas {resolved}", "tool": "run_protocol", "args": {"name": resolved}})
                continue
        act = brain._route(habits.apply_aliases(clause))
        if not act:
            return None, f"Bagian aksi '{clause}' belum saya pahami secara pasti untuk aturan otomatis, {T}."
        tool, args = act
        if tool == "_ask" or tool in FORBIDDEN_AUTO_TOOLS:
            return None, f"Aksi '{clause}' ({tool}) tidak diizinkan untuk aturan otomatis demi keamanan, {T}."
        # "pindahkan ke workspace 1" inside an app_open rule: fill name later from trigger if empty
        steps.append({"say": clause, "tool": tool, "args": dict(args)})
    return (steps, "") if steps else (None, f"Aksi belum jelas, {T}.")


def parse_rule(text: str) -> tuple[dict | None, list[dict] | None, str]:
    """Parse a natural Indonesian automation sentence into (trigger_dict, actions_list, error_message).
    Returns (None, None, '') when `text` is not an automation creation request."""
    t = re.sub(r"\s+", " ", (text or "").strip(" .!?"))
    low = t.lower()

    # Do NOT steal one-shot watchers ("kabari saya kalau ...") or reminders ("ingatkan saya ...")
    if re.match(r"^(?:tolong |coba )?(?:kabari|kabarin|beritahu|beri tahu|kasih tahu|ingatkan|ingetin|bangunkan)\b", low):
        return None, None, ""
    # Do NOT steal repeating alarms ("setel alarm setiap hari jam 6")
    if re.search(r"\b(?:setel|pasang|buat|atur)\s+(?:alarm|timer|pengingat)\b", low):
        return None, None, ""

    # 1. Scheduled rule: "setiap [hari/malam/senin...] jam HH:MM <aksi>" or "jadwalkan <rutinitas/aksi> setiap ... jam ..."
    sched_a = re.match(
        r"^(?:tolong |coba |buat aturan )?(?:setiap|tiap)\s+(.+?)\s+"
        r"((?:jam|pukul)\s*\d{1,2}(?:[.:]\d{2})?(?:\s*(?:pagi|siang|sore|petang|malam))?)\s*(?:,\s*|\s+maka\s+|\s+otomatis\s+|\s+)(.+)$",
        t, re.I,
    )
    if sched_a:
        day_part, clk_part, act_part = sched_a[1], sched_a[2], sched_a[3]
        hhmm = _parse_clock_part(f"{day_part} {clk_part}")
        if hhmm:
            steps, err = _parse_actions(act_part)
            return ({"type": "schedule", "time": hhmm, "days": _parse_days(day_part)}, steps, err)

    sched_b = re.match(
        r"^(?:tolong |coba )?jadwalkan\s+(.+?)\s+(?:setiap|tiap)\s+(.+?)\s+"
        r"((?:jam|pukul)\s*\d{1,2}(?:[.:]\d{2})?(?:\s*(?:pagi|siang|sore|petang|malam))?)$",
        t, re.I,
    )
    if sched_b:
        act_part, day_part, clk_part = sched_b[1], sched_b[2], sched_b[3]
        hhmm = _parse_clock_part(f"{day_part} {clk_part}")
        if hhmm:
            steps, err = _parse_actions(act_part)
            return ({"type": "schedule", "time": hhmm, "days": _parse_days(day_part)}, steps, err)

    # "setiap jam 10 malam <aksi>" (without a separate day word between setiap and jam)
    sched_c = re.match(
        r"^(?:tolong |coba |buat aturan )?(?:setiap|tiap)\s+"
        r"((?:jam|pukul)\s*\d{1,2}(?:[.:]\d{2})?(?:\s*(?:pagi|siang|sore|petang|malam))?)\s*(?:,\s*|\s+maka\s+|\s+otomatis\s+|\s+)(.+)$",
        t, re.I,
    )
    if sched_c:
        hhmm = _parse_clock_part(sched_c[1])
        if hhmm:
            steps, err = _parse_actions(sched_c[2])
            return ({"type": "schedule", "time": hhmm, "days": [0, 1, 2, 3, 4, 5, 6]}, steps, err)

    # 2. Conditional "Kalau / Jika / Setiap kali <kondisi>, [otomatis / maka] <aksi>"
    cond_m = re.match(
        r"^(?:tolong |coba |buat aturan )?(?:kalau|kalo|jika|bila|setiap kali|tiap kali)\s+(.+?)(?:,\s*|\s+maka\s+|\s+otomatis\s+|\s+langsung\s+)(.+)$",
        t, re.I,
    )
    if not cond_m:
        # Without comma/maka/otomatis, match tight known condition heads so casual chat ("kalau besok hujan gimana") is untouched
        cond_m = re.match(
            r"^(?:tolong |coba |buat aturan )?(?:kalau|kalo|jika|bila|setiap kali|tiap kali)\s+"
            r"((?:baterai|batre|daya)\s+(?:di\s+(?:bawah|atas)|kurang dari|lebih dari)\s+\d{1,3}\s*(?:persen|%)?(?:\s+tanpa charger)?|"
            r"charger\s+(?:dipasang|dicolok|terhubung|dicabut|dilepas)|"
            r"suhu(?:\s+cpu)?\s+(?:di\s+(?:atas|bawah)|lebih dari)\s+\d{2,3}(?:\s*derajat)?|"
            r"(?:saya\s+|aku\s+)?buka\s+[\w .+-]{2,25}?(?=\s+(?:pindah|pindahkan|atur|aktifkan|nyalakan|matikan|volume|kecerahan|lampu|kipas|mode)\b)|"
            r"bluetooth\s+(?:tersambung|terhubung|konek|terputus|mati)|"
            r"(?:agen\s+)?(?:antigravity|agy|claude(?:\s+code)?|gemini|codex|aider|agen(?:\s+koding)?)\s+(?:sudah\s+)?(?:selesai|beres|kelar)|"
            r"(?:saya|aku)\s+(?:pulang|kembali)(?:\s+(?:malam|sore|pagi)(?:\s+hari)?)?)"
            r"\s+(.+)$",
            t, re.I,
        )
    if not cond_m:
        return None, None, ""

    cond_raw, act_raw = cond_m[1].strip(), cond_m[2].strip()
    clow = cond_raw.lower()
    if "?" in t or re.match(r"^(?:apa|apakah|gimana|bagaimana|kenapa|boleh|bisa)\b", act_raw.lower()):
        return None, None, ""

    trigger = None
    # Battery %
    bm = re.search(r"\b(?:baterai|batre|daya)(?:\s+laptop)?\s+(di\s+bawah|kurang dari|tinggal|di\s+atas|lebih dari|mencapai)\s+(\d{1,3})", clow)
    if bm:
        op = "<" if any(w in bm[1] for w in ("bawah", "kurang", "tinggal")) else ">"
        trigger = {"type": "battery", "op": op, "value": int(bm[2])}
    elif re.search(r"\b(?:charger|casan|pengisi daya)\s+(?:dipasang|dicolok|terhubung|masuk)\b", clow):
        trigger = {"type": "battery", "op": "plugged", "value": 0}
    elif re.search(r"\b(?:charger|casan|pengisi daya)\s+(?:dicabut|dilepas|putus)\b", clow):
        trigger = {"type": "battery", "op": "unplugged", "value": 0}
    # CPU temp
    elif tm := re.search(r"\bsuhu(?:\s+cpu|\s+laptop)?\s+(di\s+atas|lebih dari|mencapai|di\s+bawah|kurang dari)\s+(\d{2,3})", clow):
        op = ">" if any(w in tm[1] for w in ("atas", "lebih", "mencapai")) else "<"
        trigger = {"type": "cpu_temp", "op": op, "value": int(tm[2])}
    # Bluetooth
    elif btm := re.search(r"\bbluetooth\s+(tersambung|terhubung|konek|nyambung|terputus|putus|mati)\b", clow):
        state = "connected" if btm[1] in ("tersambung", "terhubung", "konek", "nyambung") else "disconnected"
        trigger = {"type": "bluetooth", "state": state}
    # Agent done
    elif agm := re.search(r"\b(antigravity|agy|claude(?:\s+code)?|gemini|codex|aider|agen(?:\s+koding)?)\s+(?:sudah\s+)?(?:selesai|beres|kelar)\b", clow):
        import agent_monitor
        raw_ag = agm[1]
        slug = "" if "agen" in raw_ag else agent_monitor.AGENT_ALIASES.get(raw_ag, raw_ag)
        trigger = {"type": "agent_done", "agent": slug}
    # Arriving home
    elif arm := re.search(r"\b(?:saya|aku)?\s*(?:pulang|kembali|sampai rumah)(?:\s+(pagi|siang|sore|malam)(?:\s+hari)?)?\b", clow):
        trigger = {"type": "arriving", "part_of_day": arm[1] or ""}
    # App opened
    elif apm := re.match(r"^(?:saya\s+|aku\s+)?(?:membuka|buka|jalankan)\s+(?:aplikasi\s+)?([\w .+-]{2,30})$", clow):
        trigger = {"type": "app_open", "app": apm[1].strip()}

    if not trigger:
        return None, None, ""

    steps, err = _parse_actions(act_raw)
    if steps and trigger["type"] == "app_open":
        for s in steps:
            if s["tool"] == "move_to_workspace" and not s["args"].get("name"):
                s["args"]["name"] = trigger["app"]
                s["say"] = f"pindahkan {trigger['app']} ke workspace {s['args']['workspace']}"
    return trigger, steps, err


# ───────────────────────────── Execution & Skills ─────────────────────────────

def _execute_rule(rule: dict):
    global _last_fired_id
    import brain
    _last_fired_id = rule["id"]
    rule["last_fired"] = time.time()
    rule["last_day"] = datetime.date.today().isoformat()
    results = []
    for step in rule.get("actions", []):
        tool, args = step.get("tool"), dict(step.get("args") or {})
        if tool in FORBIDDEN_AUTO_TOOLS:
            continue
        fn = brain.TOOL_MAP.get(tool)
        if not fn:
            continue
        try:
            res = str(fn(**args) or "")
            if res:
                results.append(res)
        except Exception as e:
            diag.warn_once("automations.exec", f"langkah aturan {tool} gagal", e)
    _save()
    desc = rule.get("name") or describe_trigger(rule["trigger"])
    print(f"[otomasi] dijalankan: {desc}")
    if results and not _quiet_blocked() and ANNOUNCE is not None:
        # Short, non-intrusive notice for scheduled/sensor rules; app_open workspace moves are self-evident on screen
        if rule["trigger"].get("type") != "app_open":
            spoken = f"Aturan otomatis ({describe_trigger(rule['trigger'])}): {results[0]}"
            ANNOUNCE(spoken, "info", push=False)


def notify_arriving():
    """Called when the user returns home so `arriving` rules can run."""
    _load()
    now = time.time()
    hour = time.localtime(now).tm_hour
    part = "pagi" if 5 <= hour < 11 else "siang" if 11 <= hour < 15 else "sore" if 15 <= hour < 18 else "malam"
    with _lock:
        matching = [
            r for r in _rules
            if r.get("enabled", True)
            and r["trigger"].get("type") == "arriving"
            and (not r["trigger"].get("part_of_day") or r["trigger"]["part_of_day"] == part)
            and now - r.get("last_fired", 0.0) >= r.get("cooldown", 600)
        ]
    for r in matching:
        threading.Thread(target=_execute_rule, args=(r,), daemon=True, name="auto-arrive").start()


def on_agent_done(agent_info: dict):
    """Hooked into agent_monitor.on_done so `agent_done` rules fire immediately."""
    _load()
    now = time.time()
    slug = (agent_info.get("slug") or "").lower()
    with _lock:
        matching = [
            r for r in _rules
            if r.get("enabled", True)
            and r["trigger"].get("type") == "agent_done"
            and (not r["trigger"].get("agent") or r["trigger"]["agent"] == slug)
            and now - r.get("last_fired", 0.0) >= r.get("cooldown", 30)
        ]
    for r in matching:
        threading.Thread(target=_execute_rule, args=(r,), daemon=True, name="auto-agent").start()


def check_once(now: float | None = None):
    """Evaluate schedule, battery, CPU temp, Bluetooth, and app_open triggers once."""
    global _windows_primed, _prev_bt_connected, _prev_plugged
    _load()
    now = now or time.time()
    dt = datetime.datetime.fromtimestamp(now)
    today_iso = dt.date().isoformat()
    hhmm_now = dt.strftime("%H:%M")
    weekday_now = dt.weekday()

    with _lock:
        active = [r for r in _rules if r.get("enabled", True)]
    if not active:
        return

    types_needed = {r["trigger"].get("type") for r in active}
    to_fire: list[dict] = []

    # 1. Schedule
    if "schedule" in types_needed:
        for r in active:
            trig = r["trigger"]
            if trig.get("type") != "schedule":
                continue
            if r.get("last_day") == today_iso:
                continue
            days = trig.get("days") or list(range(7))
            if weekday_now in days and trig.get("time") == hhmm_now:
                to_fire.append(r)

    # 2. Battery
    if "battery" in types_needed:
        bat = psutil.sensors_battery()
        if bat:
            plugged = bool(bat.power_plugged)
            pct = float(bat.percent)
            edge_plug = _prev_plugged is not None and plugged != _prev_plugged
            _prev_plugged = plugged
            for r in active:
                trig = r["trigger"]
                if trig.get("type") != "battery" or now - r.get("last_fired", 0.0) < r.get("cooldown", 900):
                    continue
                op = trig.get("op", "<")
                val = float(trig.get("value") or 25)
                if op == "plugged" and edge_plug and plugged:
                    to_fire.append(r)
                elif op == "unplugged" and edge_plug and not plugged:
                    to_fire.append(r)
                elif op == "<" and not plugged and pct <= val:
                    to_fire.append(r)
                elif op == ">" and pct >= val:
                    to_fire.append(r)

    # 3. CPU temperature
    if "cpu_temp" in types_needed:
        try:
            import system_control as sc
            cpu_t = sc.temperatures(gpu=False).get("cpu")
        except Exception:
            cpu_t = None
        if cpu_t:
            for r in active:
                trig = r["trigger"]
                if trig.get("type") != "cpu_temp" or now - r.get("last_fired", 0.0) < r.get("cooldown", 300):
                    continue
                op, val = trig.get("op", ">"), float(trig.get("value") or 80)
                if (op == ">" and cpu_t >= val) or (op == "<" and cpu_t <= val):
                    to_fire.append(r)

    # 4. Bluetooth audio sink
    if "bluetooth" in types_needed:
        try:
            import monitor
            bt_now = monitor._connected_bt_audio() is not None
        except Exception:
            bt_now = False
        if _prev_bt_connected is None:
            _prev_bt_connected = bt_now
        elif bt_now != _prev_bt_connected:
            _prev_bt_connected = bt_now
            wanted = "connected" if bt_now else "disconnected"
            for r in active:
                trig = r["trigger"]
                if trig.get("type") == "bluetooth" and trig.get("state") == wanted and now - r.get("last_fired", 0.0) >= r.get("cooldown", 60):
                    to_fire.append(r)

    # 5. App opened
    if "app_open" in types_needed:
        try:
            import window_manager as wm
            wins = wm._windows()
            current_ids = {w["hwnd"] for w in wins}
            if not _windows_primed:
                _seen_window_apps.update(current_ids)
                _windows_primed = True
            else:
                new_wins = [w for w in wins if w["hwnd"] not in _seen_window_apps]
                _seen_window_apps.clear()
                _seen_window_apps.update(current_ids)
                for nw in new_wins:
                    for r in active:
                        trig = r["trigger"]
                        if trig.get("type") != "app_open" or now - r.get("last_fired", 0.0) < r.get("cooldown", 15):
                            continue
                        if wm.is_app_window(nw, trig.get("app", "")):
                            to_fire.append(r)
        except Exception:
            pass

    for r in to_fire:
        _execute_rule(r)


def add_automation(sentence: str) -> str:
    """Create a persistent smart automation rule from an Indonesian sentence ('kalau baterai di bawah 25 persen aktifkan mode hemat daya',
    'setiap hari kerja jam 8 pagi jalankan mode kerja', 'setiap kali buka Discord pindahkan ke workspace 1')."""
    _load()
    trig, steps, err = parse_rule(sentence)
    if err:
        return err
    if not trig or not steps:
        return (f"Format aturan belum dikenali, {T}. Contoh: 'kalau baterai di bawah 25 persen aktifkan mode hemat daya' "
                f"atau 'setiap jam 10 malam lampu merah'.")
    trig_desc = describe_trigger(trig)
    act_desc = ", ".join(s["say"] for s in steps)
    cooldown = {"schedule": 3600, "battery": 1800, "cpu_temp": 300, "app_open": 15, "bluetooth": 60, "agent_done": 30, "arriving": 600}.get(trig["type"], 300)
    rule = {
        "id": uuid.uuid4().hex[:8],
        "name": f"{trig_desc} → {act_desc}",
        "enabled": True,
        "trigger": trig,
        "actions": steps,
        "cooldown": cooldown,
        "last_fired": 0.0,
        "last_day": "",
        "created": round(time.time(), 1),
    }
    with _lock:
        # Deduplicate identical trigger + action
        for old in _rules:
            if old["trigger"] == trig and [a["say"] for a in old["actions"]] == [a["say"] for a in steps]:
                old["enabled"] = True
                _publish()
                return f"Aturan itu sudah ada dan saya pastikan aktif, {T}: {old['name']}."
        if len(_rules) >= MAX_RULES:
            return f"Jumlah aturan otomatis sudah mencapai batas {MAX_RULES}, {T}. Hapus aturan lama terlebih dahulu."
        _rules.append(rule)
    _publish()
    return f"Aturan otomatis tersimpan, {T}: {trig_desc}, otomatis {act_desc}."


def list_automations() -> str:
    """List saved smart automation rules ('daftar aturan otomatis', 'otomasi apa saja yang aktif')."""
    items = snapshot()
    if not items:
        return f"Belum ada aturan otomatis yang disimpan, {T}."
    parts = [f"{i['name']}{'' if i['enabled'] else ' (nonaktif)'}" for i in items[:8]]
    return f"Ada {len(items)} aturan otomatis, {T}: " + "; ".join(parts) + "."


def toggle_automation(keyword: str = "", enabled: bool = False) -> str:
    """Enable or disable an automation rule by keyword or ID ('matikan aturan baterai', 'aktifkan aturan discord')."""
    _load()
    key = (keyword or "").strip().lower()
    with _lock:
        if not key or key in ("tadi", "terakhir", "itu"):
            targets = [r for r in _rules if r["id"] == _last_fired_id] or (_rules[-1:] if _rules else [])
        elif key in ("semua", "semuanya", "seluruh"):
            targets = list(_rules)
        else:
            targets = [r for r in _rules if r["id"] == key or key in r.get("name", "").lower() or key in describe_trigger(r["trigger"]).lower()]
        for r in targets:
            r["enabled"] = bool(enabled)
    if not targets:
        return f"Tidak ada aturan otomatis yang cocok dengan '{keyword}', {T}."
    _publish()
    state_word = "diaktifkan" if enabled else "dinonaktifkan"
    return f"{len(targets)} aturan otomatis {state_word}: {targets[0]['name']}, {T}."


def delete_automation(keyword: str) -> str:
    """Delete an automation rule ('hapus aturan discord', 'hapus semua aturan otomatis')."""
    _load()
    key = (keyword or "").strip().lower()
    if not key:
        return f"Aturan mana yang ingin dihapus, {T}?"
    with _lock:
        if key in ("semua", "semuanya", "seluruh"):
            removed = list(_rules)
            _rules.clear()
        else:
            removed = [r for r in _rules if r["id"] == key or key in r.get("name", "").lower() or key in describe_trigger(r["trigger"]).lower()]
            for r in removed:
                _rules.remove(r)
    if not removed:
        return f"Tidak ada aturan otomatis yang cocok dengan '{keyword}', {T}."
    _publish()
    return f"{len(removed)} aturan otomatis dihapus, {T}."


def handle(text: str) -> str | None:
    """Fast local handler for natural Indonesian 'Kalau X maka Y' / 'Setiap jam ...' automation sentences."""
    trig, steps, err = parse_rule(text)
    if trig is None and not err:
        return None
    if err:
        return err
    return add_automation(text)


def _loop():
    while True:
        time.sleep(CHECK_EVERY)
        try:
            check_once()
        except Exception as e:
            diag.warn_once("automations.loop", "loop aturan otomatis gagal", e)


def start(announce=None):
    global _started, ANNOUNCE
    if announce is not None:
        ANNOUNCE = announce
    _load()
    if _started or _under_test():
        return
    _started = True
    try:
        import agent_monitor
        agent_monitor.on_done(on_agent_done)
    except Exception:
        pass
    import scheduler
    scheduler.every("automations", CHECK_EVERY, check_once, initial_delay=CHECK_EVERY)


AI_TOOLS = [add_automation, list_automations, toggle_automation, delete_automation]
