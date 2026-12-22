"""User-initiated planning, repeatable actions and local context. No model calls."""
from collections import Counter, deque
import re
import threading
import time

import config
import storage

_lock = threading.RLock()
_macro = {}
_retry = {}
_recent = deque(maxlen=80)
_corrections = {}
_focus_until = 0.
_BOOKMARKS = config.STATE_DIR / "data" / "conversation_pins.json"
_REPEATABLE = {
    "open_application": {"name"}, "switch_workspace": {"workspace"},
    "set_volume": {"level"}, "set_brightness": {"level"}, "set_timer": {"minutes"},
    "lamp_scene": {"scene"}, "lamp_power": {"on"}, "lamp_brightness": {"percent"},
}
_FAILURE = re.compile(r"gagal|error|tidak (?:bisa|ditemukan|dikenal|merespons|menemukan)|belum (?:terpasang|ada)|kurang jelas", re.I)


def capture_session():
    if not config.AUTO_SESSION:
        return
    import presence
    import workspace_sessions as ws
    if presence.is_away() or presence._locked():
        return
    # Never overwrite a user's named session, or the last session with an empty desktop.
    label = "Lanjut otomatis"
    slug = ws._slug(label)
    snap = ws.capture_current(label)
    if not snap["windows"]:
        return
    with ws._lock:
        sessions = ws._load_all()
        if not config.AUTO_SESSION or (slug in sessions and not sessions[slug].get("scheduled")):
            return
        if slug not in sessions and len(set(sessions) - {ws.PREVIOUS_SLUG}) >= ws.MAX_SESSIONS:
            return
        sessions[slug] = dict(snap, scheduled=True)
        ws._save_all(sessions)


def focused(front=None):
    if time.monotonic() < _focus_until:
        return True
    if not config.SMART_FOCUS or not front:
        return False
    return any(re.search(r"\b(code|code-oss|vscodium|cursor|zed|pycharm|idea|impress|powerpnt|libreoffice-impress)\b",
                         str(front.get(key, "")), re.I) for key in ("class", "process"))


def completed_result(result):
    import habits
    text = str(result or "").strip()
    return bool(text and not text.endswith("?") and not _FAILURE.search(text)
                and not habits.FAILED_RESULT.search(text) and not re.match(r"(?:maaf|batal|tidak dapat)\b", text, re.I))


def brief_voice(text, rapid=False):
    if re.search(r"\b(?:lengkap|jelaskan|detail|rinci|jelasin|bacakan|selengkapnya|panjang)\b", text, re.I):
        return False
    return config.SPEECH_STYLE == "brief" or (config.SPEECH_STYLE == "auto" and (rapid or focused()))


def spoken_result(reply, calls):
    """Only shorten recognised success templates. Preserve the actual result, never the requested value."""
    if not reply or len(calls) != 1 or re.search(r"[?\n]|[.!]\s+\S|\b(?:tapi|namun|belum|tidak|maaf|perhatian|jangan)\b", reply, re.I) or _FAILURE.search(reply):
        return reply
    name, _, result = calls[0]
    patterns = {
        "set_volume": (r"Volume diatur ke (\d{1,3}) persen", "Volume {} persen."),
        "set_brightness": (r"Kecerahan layar diatur ke (\d{1,3}) persen", "Kecerahan {} persen."),
        "switch_workspace": (r"Pindah ke workspace (\d+)", "Workspace {}."),
        "open_application": (r"Membuka ([\w +.-]{2,40})", "Membuka {}."),
        "open_folder": (r"Membuka folder ([\w -]{2,40})", "Folder {} dibuka."),
    }
    if name in patterns:
        pattern, template = patterns[name]
        match = re.fullmatch(pattern + rf"(?:, {re.escape(config.USER_TITLE)})?\.?", result)
        if match:
            short = template.format(match[1].rstrip("."))
            if len(short) < len(reply):
                return short
    return reply


def _focus(minutes):
    global _focus_until
    _focus_until = time.monotonic() + minutes * 60
    return f"Fokus pesan aktif selama {minutes} menit." if minutes else "Fokus pesan sementara selesai."


def _recording():
    if _macro and time.monotonic() >= _macro["expires"]:
        _macro.clear()
    return bool(_macro)


def note_action(tool, args, result):
    """Only retain well-defined successful actions. Never capture speech, keystrokes or URLs."""
    if tool not in _REPEATABLE or set(args) != _REPEATABLE[tool] or _FAILURE.search(result):
        return
    if result.startswith("MENUNGGU_KONFIRMASI"):
        return
    if not all(isinstance(v, (str, int, float)) and re.fullmatch(r"[\w .+-]{1,48}", str(v)) for v in args.values()):
        return
    with _lock:
        if _recording() and len(_macro["steps"]) < 10:
            _macro["steps"].append({"tool": tool, "args": dict(args)})


def note_result(original, fixed, calls, reply):
    import habits
    failed = any(_FAILURE.search(str(s)) for _, _, s in calls) or bool(_FAILURE.search(reply or ""))
    with _lock:
        for name, _, result in calls:
            _recent.append((time.time(), name, bool(_FAILURE.search(str(result)))))
        if fixed != original:
            aliases = habits.learned_aliases()
            for key, value in list(_corrections):
                if aliases.get(key) != value:
                    del _corrections[key, value]
            for key, value in aliases.items():
                if re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", original, re.I) and value.lower() in fixed.lower():
                    entry = _corrections.setdefault((key, value), Counter())
                    entry["failed" if failed else "ok"] += 1


def review():
    import experience
    import protocols
    candidates = experience.alias_suggestions()
    import habits
    now = time.time()
    with _lock:
        recent = [row for row in _recent if now - row[0] < 86400]
        failures = Counter(name for _, name, failed in recent if failed)
        pairs = Counter((a[1], b[1]) for a, b in zip(recent, recent[1:]) if not a[2] and not b[2]
                        and b[0] - a[0] < 120 and a[1] in _REPEATABLE and b[1] in _REPEATABLE and a[1] != b[1])
        aliases = habits.learned_aliases()
        corrections = [dict(heard=k, meant=v, ok=c["ok"], failed=c["failed"]) for (k, v), c in _corrections.items()
                       if aliases.get(k) == v]
        corrections.extend(dict(heard=k, meant=v, ok=0, failed=0) for k, v in aliases.items()
                           if (k, v) not in _corrections)
        return dict(recording=_macro.get("name") if _recording() else None,
                    steps=[protocols.step_words(s) for s in _macro.get("steps", [])],
                    failures=[(name, n) for name, n in failures.most_common(5) if n >= 2],
                    suggestions=[(a, b, n) for (a, b), n in pairs.most_common(3) if n >= 3],
                    candidates=candidates, corrections=corrections, focus=round(max(0, _focus_until - time.monotonic()) / 60, 1))


def _save_macro(name, steps):
    import protocols
    import routines
    if name in protocols.load():
        return "Nama rutinitas sudah dipakai. Rekam lagi dengan nama lain."
    key = routines.save(name, steps)
    return f"Tersimpan. Ucapkan jalankan rutinitas {key}."


def _confirm(description, callback, **kwargs):
    import safety
    safety.guard(description, callback, always=True, **kwargs)
    return safety.question()


def _finish_macro():
    import protocols
    with _lock:
        if not _recording():
            return "Tidak ada makro yang sedang direkam."
        name, steps = _macro["name"], _macro["steps"]
        _macro.clear()
    if not steps:
        return "Belum ada langkah yang bisa diulang. Rekam lagi dengan membuka aplikasi atau mengatur volume."
    labels = ", ".join(protocols.step_words(step) for step in steps)
    return _confirm(f"simpan makro {name} dengan langkah {labels}", _save_macro, name=name, steps=steps)


def _execute(steps):
    import brain
    import safety
    failed, done = [], []
    with _lock:
        _retry.clear()
    for label, tool, args in steps:
        brain._check_cancel()
        if tool == "focus":
            result = _focus(**args)
        else:
            fn = brain.TOOL_MAP.get(tool)
            try:
                result = str(fn(**args)) if fn else "tidak ditemukan"
            except brain.Cancelled:
                raise
            except Exception:
                result = "gagal"
        if safety.has_pending():
            return safety.question()
        (failed if _FAILURE.search(result) else done).append((label, tool, args))
    message = "Selesai. " + ", ".join(s[0] for s in done) + "." if done else ""
    if failed:
        with _lock:
            _retry.update(steps=failed, expires=time.monotonic() + 300)
        message += " Belum berhasil " + ", ".join(s[0] for s in failed) + ". Ucapkan ulangi langkah gagal."
    return message.strip()


def _offer_plan(steps):
    return _confirm("jalankan rencana " + ", lalu ".join(s[0] for s in steps), _execute, steps=steps)


def _plan(topic, minutes):
    import workspace_sessions as ws
    import agenda
    sessions = [s for s in ws.snapshot() if not s["auto"]]
    match = next((s for s in sessions if s["name"].casefold() == topic), None)
    if not match:
        matches = [s for s in sessions if topic in s["name"].casefold()]
        if len(matches) == 1:
            match = matches[0]
    steps = []
    if match:
        steps.append(("buka sesi " + match["name"], "restore_workspace_session", {"name": match["name"]}))
    elif topic in ("kuliah", "belajar", "kerja", "ngoding"):
        app = "vscode" if topic == "ngoding" else "firefox"
        steps.append(("buka " + app, "open_application", {"name": app}))
    else:
        return f"Simpan ruang kerja {topic} dahulu agar saya tahu aplikasi yang perlu dibuka."
    steps += [(f"fokus pesan {minutes} menit", "focus", {"minutes": minutes}),
              (f"timer {minutes} menit", "set_timer", {"minutes": minutes})]
    upcoming = agenda.upcoming(1, keyword=topic)
    intro = f"Agenda terdekat {upcoming[0][1]['title']}. " if upcoming else ""
    return intro + _offer_plan(steps)


def pins():
    data = storage.load_json(_BOOKMARKS, {})
    return data if isinstance(data, dict) else {}


def _save_pin(name, turn):
    with _lock:
        saved = pins()
        saved.pop(name, None)
        saved[name] = dict(user=turn["user"][:400], reply=turn["reply"][:1000], at=time.time())
        storage.save_json(_BOOKMARKS, dict(list(saved.items())[-30:]), mode=storage.PRIVATE)
    return f"Percakapan {name} tersimpan di laptop."


def remove_pin(name):
    with _lock:
        saved = pins()
        if name not in saved:
            raise ValueError("Percakapan tidak ditemukan.")
        del saved[name]
        storage.save_json(_BOOKMARKS, saved, mode=storage.PRIVATE)


def handle(text, dialog):
    """Explicit local commands only. The caller handles existing confirmations first."""
    import protocols
    import routines
    cmd = text.casefold().strip(" .!?")
    style = re.fullmatch(r"(?:atur |ubah )?(?:mode |gaya )?(?:jawaban|respons?) suara (?:jadi |ke )?(singkat|ringkas|lengkap|otomatis)", cmd)
    if style:
        import settings
        import events
        value = {"singkat": "brief", "ringkas": "brief", "lengkap": "full", "otomatis": "auto"}[style[1]]
        result = settings.save({"SPEECH_STYLE": value})
        events.emit("settings", changed=result["changed"])
        return f"Respons suara sekarang {style[1]}."
    if cmd in ("batal rekam makro", "batalkan makro"):
        with _lock:
            _macro.clear()
        return "Rekaman makro dibatalkan."
    if cmd in ("selesai rekam makro", "simpan makro", "stop rekam makro"):
        return _finish_macro()
    m = re.fullmatch(r"(?:mulai )?rekam makro ([\w -]{2,30})", cmd)
    if m:
        name = routines._clean_name(m[1])
        problem = routines._name_problem(name)
        if problem or name in protocols.load():
            return problem or "Nama rutinitas sudah dipakai. Pilih nama lain."
        with _lock:
            if _recording():
                return "Selesaikan atau batalkan rekaman makro sebelumnya."
            _macro.update(name=name, steps=[], expires=time.monotonic() + 300)
        return "Saya rekam sampai sepuluh langkah selama lima menit. Ucapkan selesai rekam makro untuk meninjau."
    if cmd == "ulangi langkah gagal":
        with _lock:
            steps = _retry.get("steps") if time.monotonic() < _retry.get("expires", 0) else None
        return _offer_plan(steps) if steps else "Tidak ada langkah gagal dalam lima menit terakhir."
    if re.fullmatch(r"(?:buka|lanjutkan) (?:project|proyek) (?:terakhir|(?:yang )?kemarin(?: saya kerjakan)?)", cmd):
        import datetime
        import project_builder
        projects = project_builder.all_projects()
        if "kemarin" in cmd:
            yesterday = datetime.date.today() - datetime.timedelta(days=1)
            projects = [p for p in projects if datetime.date.fromtimestamp(p.get("updated") or p.get("created") or 0) == yesterday]
        if not projects:
            return "Belum menemukan proyek Digidaw yang sesuai."
        name = projects[0].get("name")
        if not name:
            return "Proyek belum memiliki nama."
        return _offer_plan([("buka dan jalankan proyek " + name, "open_last_project", {"project": name})])
    if cmd in ("lanjutkan sesi terakhir", "lanjutkan pekerjaan terakhir"):
        import workspace_sessions as ws
        last = next((s for s in ws.snapshot() if not s["auto"] and s["window_count"]), None)
        if not last:
            return "Belum ada sesi tersimpan. Ucapkan simpan sesi kerja."
        return _offer_plan([("pulihkan sesi " + last["name"], "restore_workspace_session", {"name": last["name"]})])
    m = re.fullmatch(r"(?:siapkan (?:semuanya untuk saya mengerjakan )?(?:tugas |sesi )?|rencanakan sesi )([\w -]+?)(?: (\d{1,3}) menit)?", cmd)
    if m and (m[1] in ("kuliah", "belajar", "ngoding", "kerja") or " sesi " in cmd):
        duration = int(m[2] or 25)
        return _plan(m[1], duration) if 1 <= duration <= 180 else "Pilih waktu antara 1 dan 180 menit."
    if cmd == "akhiri fokus pesan":
        return _focus(0)
    m = re.fullmatch(r"fokus pesan (\d{1,3}) menit", cmd)
    if m:
        return _focus(int(m[1])) if 1 <= int(m[1]) <= 180 else "Pilih waktu antara 1 dan 180 menit."
    m = re.fullmatch(r"simpan percakapan (?:sebagai )?([\w -]{1,48})", cmd)
    if m:
        if not dialog:
            return "Belum ada percakapan sebelumnya."
        return _confirm(f"simpan pertanyaan dan jawaban terakhir sebagai {m[1]} di laptop", _save_pin,
                        name=m[1], turn=dict(dialog[-1]))
    m = re.fullmatch(r"(?:ingat|lanjutkan|baca) percakapan ([\w -]{1,48})", cmd)
    if m:
        turn = pins().get(m[1])
        if not turn:
            return "Percakapan itu belum disimpan."
        return f"Terakhir Anda bertanya, {turn['user']}. Jawaban saya, {turn['reply']}"
    m = re.fullmatch(r"(?:apa hubungan|konteks) ([\w-]+)", cmd)
    if m:
        from digidaw import studio
        link = next((x for x in studio.context()["links"] if x["topic"] == m[1]), None)
        if not link:
            return "Belum ada hubungan antardata lokal untuk topik tersebut."
        return ". ".join(f"{kind}, {label}" for kind, label in link["items"]) + "."
    if cmd == "saran kebiasaan hari ini":
        import mind
        reminders = mind.habits_noticed()[:2]
        for a, b, n in review()["suggestions"][:1]:
            reminders.append(f"{a} diikuti {b} sebanyak {n} kali. Coba rekam makro untuk keduanya.".replace("_", " "))
        return " ".join(reminders) or "Belum ada pola berulang yang cukup kuat."
    return None


def foreground_id():
    import os
    if not config.ADAPTIVE_LATENCY or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return ""
    import linux_desktop
    try:
        return linux_desktop.active_address()
    except (OSError, RuntimeError):
        return ""


def await_window(before, result, following, check_cancel):
    """Keep the full settle time for input actions that must reach the right window."""
    import protocols
    independent = following in {"set_volume", "set_brightness", "set_timer", "_alarm_handle",
                                "lamp_scene", "lamp_power", "lamp_brightness", "get_time"}
    if config.ADAPTIVE_LATENCY and independent:
        return
    if not before or following not in {"open_application", "open_website", "open_on_workspace", "open_many"}:
        time.sleep(1.)
        return
    if protocols.ALREADY_OPEN_RE.search(result):
        return
    deadline = time.monotonic() + 1.
    while time.monotonic() < deadline:
        check_cancel()
        time.sleep(.08)
        current = foreground_id()
        if current and current != before:
            return


def compound(steps, tools, calls, check_cancel, combine, resume):
    """The steps of a compound sentence, in order. One that waits for "ya" holds back the ones after it: a second question
    would replace the first one, and "matikan port 3000 dan matikan port 4000" stopped only the last."""
    import alarms
    import habits
    import safety
    results = []
    for i, (name, kwargs) in enumerate(steps):
        check_cancel()
        opening = i + 1 < len(steps) and name in ("open_application", "open_on_workspace", "open_website", "focus_window", "open_many")
        before = foreground_id() if opening else ""
        if name == "_alarm_handle":
            res = alarms.handle(kwargs["text"])
            res = res or f"Bagian '{kwargs['text']}' belum bisa saya pasang, {config.USER_TITLE}."
            calls.append(("alarms", kwargs, res))
            results.append(res)
        else:
            results.append(str(tools[name](**kwargs)))
        if results[-1].startswith(safety.CONFIRMATION_TOKEN):
            if steps[i + 1:]:
                safety.then(resume, steps=steps[i + 1:])
            break
        if opening and not habits.FAILED_RESULT.search(results[-1]):
            await_window(before, results[-1], steps[i + 1][0], check_cancel)
    return combine(results)
