"""
How well Digidaw hears and answers, measured every day: so a change can be judged by numbers instead of guesses
("Digidaw, laporan kinerja hari ini" / "minggu ini"; a summary also shows on the HUD).

Counted (no words, no names — only how often and how fast):
- calls: a chime ("ting") and what came of it: a command, nothing (back to standby), or taken back (the laptop heard
  the name, Google didn't); a call with the command in one breath ("Digidaw, buka Firefox")
- phrases dropped: after a doubtful call ("digital"), Digidaw's own voice coming back, not addressed at all
- speed: speech -> text, processing per route (fast / local AI / Gemini), the first sound of the answer
- trouble: Gemini busy, the backup voice, the lamp not answering, the local AI handing over to Gemini

Kept per day in logs/metrics/<date>.json (readable for this user only), KEEP_DAYS days.
"""
import datetime
import threading
import time

import config
import storage

DIR = config.LOG_DIR / "metrics"
KEEP_DAYS = 30
MAX_SAMPLES = 400                 # timing values kept per kind per day (the oldest go first)
SAVE_AFTER = 60                   # seconds: changes are written at most this often

_lock = threading.Lock()
_day: dict = {}
_dirty = {"since": 0.0}
_timer: threading.Timer | None = None


def _today() -> dict:
    """Today's record (loaded once; a new one after midnight). Call with _lock held."""
    day = datetime.date.today().isoformat()
    if _day.get("day") != day:
        if _day.get("day"):
            _write_locked()
        _day.clear()
        loaded = storage.load_json(DIR / f"{day}.json")
        _day.update(loaded if isinstance(loaded, dict) and loaded.get("day") == day
                    else {"day": day, "counts": {}, "times": {}})
    return _day


def count(name: str, n: int = 1):
    with _lock:
        counts = _today()["counts"]
        counts[name] = counts.get(name, 0) + n
    _changed()


def timing(name: str, seconds: float):
    if seconds is None or seconds < 0:
        return
    with _lock:
        values = _today()["times"].setdefault(name, [])
        values.append(round(float(seconds), 2))
        del values[:-MAX_SAMPLES]
    _changed()


def _changed():
    global _timer
    with _lock:
        if _timer is None:
            _timer = threading.Timer(SAVE_AFTER, save)
            _timer.daemon = True
            _timer.start()


def _write_locked():
    try:
        DIR.mkdir(parents=True, exist_ok=True)
        storage.save_json(DIR / f"{_day['day']}.json", _day, mode=storage.PRIVATE)
    except OSError:
        pass


def save():
    global _timer
    with _lock:
        _timer = None
        if _day.get("day"):
            _write_locked()
    _publish()


def prune():
    cutoff = datetime.date.today() - datetime.timedelta(days=KEEP_DAYS)
    for f in DIR.glob("*.json"):
        try:
            if datetime.date.fromisoformat(f.stem) < cutoff:
                f.unlink()
        except (ValueError, OSError):
            continue


# ───────────────────────────── reading it back ─────────────────────────────

def _days(n: int) -> list[dict]:
    """The records of the last n days (today included; a day without a record is an empty one, so that the n-th is n days back)."""
    with _lock:
        today = dict(_today())
        today = {"day": today["day"], "counts": dict(today["counts"]),
                 "times": {k: list(v) for k, v in today["times"].items()}}
    records = [today]
    for back in range(1, n):
        day = (datetime.date.today() - datetime.timedelta(days=back)).isoformat()
        loaded = storage.load_json(DIR / f"{day}.json")
        records.append(loaded if isinstance(loaded, dict) else {"day": day, "counts": {}, "times": {}})
    return records


def _merged(n: int) -> tuple[dict, dict]:
    counts, times = {}, {}
    for record in _days(n):
        for k, v in record.get("counts", {}).items():
            counts[k] = counts.get(k, 0) + v
        for k, v in record.get("times", {}).items():
            times.setdefault(k, []).extend(v)
    return counts, times


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    values = sorted(values)
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def _sec(value: float | None) -> str:
    return f"{value:.1f}".replace(".", ",") + " detik" if value is not None else "-"


def summary(days: int = 1) -> dict:
    """Numbers for the HUD: {"calls", "call_rate", "commands", "heard", "voice", "gemini"} (rate in %)."""
    counts, times = _merged(days)
    rings = counts.get("ting", 0)
    good = counts.get("ting_berhasil", 0)
    finished = good + counts.get("ting_tanpa_perintah", 0) + counts.get("ting_dibatalkan", 0)
    commands = sum(counts.get(k, 0) for k in ("perintah_suara", "perintah_hud", "perintah_hp"))
    try:
        worse = [r["text"] for r in quality(7) if r["worse"]] if days == 1 else []
    except Exception:
        worse = []
    return {"calls": rings, "call_rate": round(100 * good / finished) if finished else None, "commands": commands,
            "heard": _median(times.get("dikenali", [])), "voice": _median(times.get("suara_mulai", [])),
            "gemini": _median(times.get("proses_gemini", [])), "worse": worse}


def performance_report(days: int = 1) -> str:
    """How well Digidaw heard and answered today (days=1) or over the last days (days=7): calls that worked,
    speed and trouble. Use for "laporan kinerja", "performa kamu hari ini", "seberapa bagus kamu minggu ini"."""
    days = max(1, min(int(days or 1), KEEP_DAYS))
    counts, times = _merged(days)
    span = "Hari ini" if days == 1 else f"Selama {days} hari terakhir"
    T = config.USER_TITLE
    rings, good = counts.get("ting", 0), counts.get("ting_berhasil", 0)
    nothing, undone = counts.get("ting_tanpa_perintah", 0), counts.get("ting_dibatalkan", 0)
    direct = counts.get("panggilan_langsung", 0)
    commands = sum(counts.get(k, 0) for k in ("perintah_suara", "perintah_hud", "perintah_hp"))
    if not rings and not commands and not direct:
        return f"{span} belum ada percakapan yang bisa saya ukur, {T}."
    parts = []
    finished = good + nothing + undone
    if finished:
        parts.append(f"{span} saya dipanggil {rings} kali; {good} langsung berlanjut ke perintah "
                     f"({round(100 * good / finished)} persen), {nothing} tanpa perintah"
                     + (f", dan {undone} saya batalkan karena namanya ternyata tidak terdengar jelas" if undone else "")
                     + ".")
    if direct:
        parts.append(f"{direct} kali Tuan memanggil sekaligus memberi perintah.")
    routes = [(counts.get("rute_cepat", 0), "jalur cepat"), (counts.get("rute_lokal", 0), "otak lokal"),
              (counts.get("rute_gemini", 0), "Gemini")]
    done = [f"{n} lewat {label}" for n, label in routes if n]
    if commands:
        parts.append(f"Ada {commands} perintah" + (f": {', '.join(done)}." if done else "."))
    speed = []
    if times.get("dikenali"):
        speed.append(f"suara Tuan dikenali dalam {_sec(_median(times['dikenali']))}")
    if times.get("jawaban"):
        speed.append(f"jawaban utama mulai diputar dalam {_sec(_median(times['jawaban']))}")
    elif times.get("suara_mulai"):
        speed.append(f"suara saya mulai {_sec(_median(times['suara_mulai']))} kemudian")
    if times.get("proses_gemini"):
        speed.append(f"jawaban Gemini {_sec(_median(times['proses_gemini']))}")
    if speed:
        parts.append("Median waktu, " + ", ".join(speed) + ".")
    trouble = [(counts.get("gemini_sibuk", 0), "Gemini sibuk"), (counts.get("suara_cadangan", 0), "suara cadangan dipakai"),
               (counts.get("lampu_gagal", 0), "lampu tidak menjawab"), (counts.get("mikrofon_macet", 0), "mikrofon macet")]
    trouble = [f"{label} {n} kali" for n, label in trouble if n]
    if trouble:
        parts.append("Gangguan: " + ", ".join(trouble) + ".")
    return " ".join(parts).replace("Tuan", T)


# ───────────────────────────── quality, week against week ─────────────────────────────
# What was looked up by hand in the log after every complaint ("respon menurun", "kenapa harus diulang"), kept as numbers: this week
# against the one before, and what got worse is said without being asked (once a week, with the evening's summary).

QUALITY_FILE = DIR / "mutu.json"
WARN_EVERY_DAYS = 7


def _period(back: int, days: int) -> tuple[dict, dict]:
    """Counts and times of `days` days ending `back` days ago (back=0: up to today)."""
    counts, times = {}, {}
    for record in _days(back + days)[back:]:
        for k, v in record.get("counts", {}).items():
            counts[k] = counts.get(k, 0) + v
        for k, v in record.get("times", {}).items():
            times.setdefault(k, []).extend(v)
    return counts, times


def _high(values: list[float]) -> float | None:
    """What nine in ten stay under: the waits that are felt."""
    if len(values) < 10:
        return None
    return sorted(values)[int(len(values) * 0.9)]


def _voice_commands(counts: dict) -> int:
    return counts.get("perintah_suara", 0)


def _per_hundred(counts: dict, *names: str) -> float | None:
    """How often per 100 voice commands; None when there were too few commands, or when none of these was being counted yet (a counter
    is in the record from the day it exists, see start: before that its nought would read as "never happened")."""
    commands = _voice_commands(counts)
    if commands < 20 or not any(n in counts for n in names):
        return None
    return round(100 * sum(counts.get(n, 0) for n in names) / commands, 1)


def _call_rate(counts: dict, times: dict) -> float | None:
    good = counts.get("ting_berhasil", 0)
    finished = good + counts.get("ting_tanpa_perintah", 0) + counts.get("ting_dibatalkan", 0)
    return round(100 * good / finished) if finished >= 20 else None


# (key, how it is said, value from (counts, times), which way is better, worse when it moved at least this much AND this share)
INDICATORS = [
    ("panggilan", "panggilan yang berujung perintah {now} persen", _call_rate, "higher", 8, 0.0),
    ("tidak_dipahami", "{now} dari 100 perintah tidak dipahami", lambda c, t: _per_hundred(c, "tidak_dipahami"), "lower", 3, 0.3),
    ("terpotong", "{now} dari 100 perintah terpotong jadi satu kata", lambda c, t: _per_hundred(c, "perintah_terpotong"), "lower", 3, 0.3),
    ("dikenali", "suara dikenali paling lambat sekitar {now} detik", lambda c, t: _high(t.get("dikenali", [])), "lower", 0.4, 0.25),
    ("suara_mulai", "jawaban mulai terdengar paling lambat sekitar {now} detik", lambda c, t: _high(t.get("suara_mulai", [])), "lower", 0.5, 0.25),
    ("suara_cadangan", "suara cadangan {now} kali per 100 perintah", lambda c, t: _per_hundred(c, "suara_cadangan"), "lower", 5, 0.5),
    ("otak_lokal", "otak lokal menjawab paling lambat sekitar {now} detik", lambda c, t: _high(t.get("proses_lokal", [])), "lower", 1.0, 0.3),
    ("tersendat", "suara tersendat atau terjeda {now} kali per 100 perintah", lambda c, t: _per_hundred(c, "suara_tersendat", "suara_jeda"), "lower", 3, 0.5),
]


MAIN_INDICATORS = ("panggilan", "tidak_dipahami", "dikenali", "suara_mulai")
COUNTED_SINCE_START = ("tidak_dipahami", "perintah_terpotong", "suara_tersendat", "suara_jeda", "suara_cadangan")


def _said(value: float) -> str:
    return (f"{value:.0f}" if float(value).is_integer() else f"{value:.1f}").replace(".", ",")


def quality(days: int = 7) -> list[dict]:
    """Each indicator now and in the period before: {"key", "now", "before", "worse", "better", "text"}; only those that can be measured."""
    now_counts, now_times = _period(0, days)
    old_counts, old_times = _period(days, days)
    rows = []
    for key, wording, value, better, least, share in INDICATORS:
        now, before = value(now_counts, now_times), value(old_counts, old_times)
        if now is None:
            continue
        moved = None if before is None else (now - before if better == "lower" else before - now)       # > 0: worse
        big = moved is not None and abs(moved) >= least and abs(moved) >= share * max(abs(before), 1e-9)
        rows.append({"key": key, "now": now, "before": before, "worse": bool(big and moved > 0), "better": bool(big and moved < 0),
                     "text": wording.format(now=_said(now)) + (f", sebelumnya {_said(before)}" if before is not None else "")})
    return rows


def _voice_sentence() -> str:
    try:
        import voiceprint
        told = voiceprint.status()
    except Exception:
        return ""
    if told.get("state") == "aktif":
        away = told.get("others_turned_away")
        return (f"Sidik suara aktif: batasnya {_said(round(told['line'], 2))}"
                + (f", dan {round(100 * away)} persen suara lain yang dinilai ada di bawahnya." if away is not None else "."))
    if told.get("state") == "mengamati":
        return (f"Sidik suara masih mengamati: {min(told['mine_seen'], told['mine_needed'])} dari {told['mine_needed']} perintah Tuan dan "
                f"{min(told['others_seen'], told['others_needed'])} dari {told['others_needed']} suara lain sudah dinilai.")
    return ""


def quality_report(days: int = 7) -> str:
    """How Digidaw's quality moved: the last days against the same number of days before them, and what got worse or better. Use for
    "laporan mutu", "mutu minggu ini", "apa yang memburuk", "apakah kamu membaik"."""
    days = max(2, min(int(days or 7), KEEP_DAYS // 2))
    T = config.USER_TITLE
    rows = quality(days)
    if not rows:
        return f"Belum cukup pemakaian dalam {days} hari terakhir untuk menilai mutu, {T}."
    worse, better = [r for r in rows if r["worse"]], [r for r in rows if r["better"]]
    steady = [r for r in rows if not r["worse"] and not r["better"]]
    parts = [f"Mutu {days} hari terakhir dibanding {days} hari sebelumnya, {T}."]
    if worse:
        parts.append("Yang memburuk: " + "; ".join(r["text"] for r in worse) + ".")
    if better:
        parts.append("Yang membaik: " + "; ".join(r["text"] for r in better) + ".")
    main = [r for r in steady if r["key"] in MAIN_INDICATORS]         # (all eight read out is a minute of numbers)
    if main:
        parts.append(("Lainnya tetap: " if worse or better else "Tidak ada yang berubah banyak: ") + "; ".join(r["text"] for r in main) + ".")
    counts, _ = _period(0, days)
    ignored = sum(counts.get(k, 0) for k in ("lanjutan_tak_dijawab", "dibuang_nama_mirip", "bukan_suara_tuan"))
    if ignored:
        parts.append(f"{ignored} kali obrolan di sekitar tidak saya jawab.")
    voice = _voice_sentence()
    if voice:
        parts.append(voice)
    return " ".join(parts).replace("Tuan", T)


def _keeps_notes() -> bool:
    """Not while the tests run: one of them goes through the evening's summary with this machine's real numbers, and wrote "warned
    today" into the real file (15 Nov), which would have kept the week's note from ever being said."""
    import os
    return os.environ.get("SDL_AUDIODRIVER") != "dummy"


def quality_note() -> str:
    """One sentence for the evening's summary when something got worse this week; "" otherwise, and at most once in WARN_EVERY_DAYS."""
    if not _keeps_notes():
        return ""
    try:
        seen = storage.load_json(QUALITY_FILE, {}) or {}
        last = seen.get("warned", "")
        today = datetime.date.today()
        if last and (today - datetime.date.fromisoformat(last)).days < WARN_EVERY_DAYS:
            return ""
        worse = [r for r in quality(7) if r["worse"]]
        if not worse:
            return ""
        storage.save_json(QUALITY_FILE, {"warned": today.isoformat(), "what": [r["key"] for r in worse]})
        return ("Catatan mutu minggu ini: " + "; ".join(r["text"] for r in worse)
                + ". Sebut 'laporan mutu' untuk lengkapnya.").replace("Tuan", config.USER_TITLE)
    except Exception:
        return ""


def _publish():
    try:
        import events
        events.state["metrics"] = summary(1)
        events.emit("metrics", **events.state["metrics"])
    except Exception:
        pass


def start():
    prune()
    for name in COUNTED_SINCE_START:
        count(name, 0)                 # in today's record from now on, also on a day it never happens
    _publish()


AI_TOOLS = [performance_report, quality_report]
