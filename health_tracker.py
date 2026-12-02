"""
Digidaw Health Tracker: parses health & vitals data synced from smartwatch (Huawei Watch GT 3 / Health Sync).
Supports:
- Sleep stages (Deep, Light, REM, Awake) & TruSleep duration
- Heart rate (resting, current, min/max)
- Steps, distance & calories
- Optional background rclone synchronization from Google Drive
"""
import csv
import datetime
import os
import re
import shutil
import threading
import time
from pathlib import Path

import config

HEALTH_DIR = Path(config.BASE_DIR) / "data" / "health"
DOWNLOADS_DIR = Path.home() / "Downloads"
T = config.USER_TITLE

ANNOUNCE = None                      # set by main (core.announce)
SMALL_HOURS = 6                      # before this hour the user may not have gone to bed yet: the sleep that ended yesterday is still the latest one
BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober", "November", "Desember"]
_lock = threading.Lock()
_last_sync_time = 0.0
_sync_status = {"last_sync": 0.0, "success": False, "error": ""}


def _parse_dt(s: str) -> datetime.datetime | None:
    if not s or not isinstance(s, str):
        return None
    s = s.strip()
    for fmt in (
        "%Y.%m.%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
        "%Y.%m.%d %H:%M",
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H:%M",
        "%d/%m/%Y %H:%M:%S",
        "%d-%m-%Y %H:%M:%S",
        "%Y-%m-%d",
        "%Y.%m.%d",
    ):
        try:
            return datetime.datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def _format_duration(seconds: int) -> str:
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    if hours > 0 and minutes > 0:
        return f"{hours} jam {minutes} menit"
    elif hours > 0:
        return f"{hours} jam"
    else:
        return f"{minutes} menit"


def _file_sort_key(p: Path):
    """Sort files by embedded date/time in filename first, then file modification time."""
    m = re.search(r"(\d{4})[.-](\d{2})[.-](\d{2})(?:[ _](\d{2})[._:](\d{2})[._:](\d{2}))?", p.name)
    if m:
        parts = [int(x) if x else 0 for x in m.groups()]
        return (parts[0], parts[1], parts[2], parts[3], parts[4], parts[5], p.stat().st_mtime if p.exists() else 0)
    return (0, 0, 0, 0, 0, 0, p.stat().st_mtime if p.exists() else 0)


def _find_files(category_keywords: list[str]) -> list[Path]:
    """Find CSV files matching category keywords in HEALTH_DIR (including subfolders) and DOWNLOADS_DIR."""
    candidates = []
    if HEALTH_DIR.exists():
        for root, dirs, files in os.walk(HEALTH_DIR):
            for f in files:
                candidates.append(Path(root) / f)

    # Fallback to Downloads if HEALTH_DIR is empty or missing files
    if DOWNLOADS_DIR.exists():
        for f in DOWNLOADS_DIR.glob("*.csv"):
            candidates.append(f)

    matched = []
    for p in candidates:
        if not p.suffix.lower() == ".csv":
            continue
        name_lower = p.name.lower()
        parent_lower = p.parent.name.lower()
        if any(k in name_lower or k in parent_lower for k in category_keywords):
            matched.append(p)

    return sorted(matched, key=_file_sort_key, reverse=True)


# ───────────────────────────── Sleep Tracker ─────────────────────────────

def get_sleep_summary(target_date: datetime.date | None = None) -> dict:
    """
    Parses sleep session CSV from Huawei Health / Health Sync.
    Columns: Tanggal, Waktu, Durasi dalam detik, Tahap tidur
    """
    files = _find_files(["tidur", "sleep"])
    if not files:
        return {
            "found": False,
            "spoken": f"Belum ada data tidur yang tersinkronisasi, {T}.",
        }

    best_file = files[0]
    rows = []
    try:
        with open(best_file, mode="r", encoding="utf-8-sig", errors="replace") as f:
            reader = csv.reader(f)
            header = [c.strip().lower() for c in next(reader, [])]
            
            # Map column indices
            date_idx = -1
            dur_idx = -1
            stage_idx = -1
            for i, col in enumerate(header):
                if "tanggal" in col or "date" in col or "waktu" in col and date_idx == -1:
                    date_idx = i
                if "durasi" in col or "duration" in col or "detik" in col or "second" in col:
                    dur_idx = i
                if "tahap" in col or "stage" in col:
                    stage_idx = i

            if dur_idx == -1 or stage_idx == -1:
                return {"found": False, "spoken": f"Format file data tidur tidak dikenali, {T}."}

            for r in reader:
                if len(r) > max(date_idx, dur_idx, stage_idx):
                    rows.append({
                        "dt": _parse_dt(r[date_idx]) if date_idx != -1 else None,
                        "dur": int(float(r[dur_idx])) if r[dur_idx].strip() else 0,
                        "stage": r[stage_idx].strip().lower(),
                    })
    except Exception as e:
        return {"found": False, "error": str(e), "spoken": f"Gagal membaca data tidur: {e}"}

    if not rows:
        return {"found": False, "spoken": f"Data tidur dalam file masih kosong, {T}."}

    start_dt = rows[0]["dt"]
    last_row = rows[-1]
    end_dt = (last_row["dt"] + datetime.timedelta(seconds=last_row["dur"])) if last_row["dt"] else None

    stages_sec = {"light": 0, "deep": 0, "rem": 0, "awake": 0}
    total_sec = 0

    for r in rows:
        st = r["stage"]
        dur = r["dur"]
        total_sec += dur
        if "deep" in st or "nyenyak" in st:
            stages_sec["deep"] += dur
        elif "rem" in st:
            stages_sec["rem"] += dur
        elif "awake" in st or "bangun" in st or "terbangun" in st:
            stages_sec["awake"] += dur
        else:
            stages_sec["light"] += dur

    sleep_sec = total_sec - stages_sec["awake"]
    if sleep_sec < 0:
        sleep_sec = total_sec

    # TruSleep score assessment
    hours_sleep = sleep_sec / 3600.0
    deep_pct = (stages_sec["deep"] / sleep_sec * 100) if sleep_sec > 0 else 0
    rem_pct = (stages_sec["rem"] / sleep_sec * 100) if sleep_sec > 0 else 0

    if hours_sleep >= 7.0 and deep_pct >= 18:
        quality = "Sangat Baik"
    elif hours_sleep >= 6.0:
        quality = "Baik"
    elif hours_sleep >= 5.0:
        quality = "Cukup"
    else:
        quality = "Kurang"

    start_str = start_dt.strftime("%H.%M") if start_dt else ""
    end_str = end_dt.strftime("%H.%M") if end_dt else ""
    date_str = start_dt.strftime("%d %B %Y") if start_dt else ""

    now = datetime.datetime.now()
    today = now.date()
    is_today = bool(end_dt and end_dt.date() == today)
    is_yesterday = bool(end_dt and end_dt.date() == today - datetime.timedelta(days=1))
    # Last night's sleep ends today. One that ended yesterday is the night before: on 10 Nov it was called "Semalam" four times while the user kept
    # syncing for the real one. Only in the small hours, before going to bed again, it is still the latest sleep there is.
    is_recent = is_today or (is_yesterday and now.hour < SMALL_HOURS)

    rem_str = f" dan fase REM {_format_duration(stages_sec['rem'])}" if stages_sec['rem'] > 0 else ""

    if is_recent:
        time_prefix = "Terakhir" if not is_today else "Semalam" if (start_dt and start_dt.hour >= 18) else "Tadi malam"
        spoken = (
            f"{time_prefix} Anda tidur selama {_format_duration(sleep_sec)}"
            f"{f' dari jam {start_str} sampai {end_str}' if start_str and end_str else ''}. "
            f"Kualitas tidur dinilai {quality.lower()}, dengan tidur nyenyak {_format_duration(stages_sec['deep'])}"
            f"{rem_str}."
        )
    else:
        days_ago = (today - end_dt.date()).days if end_dt else 0
        day_said = f"tanggal {end_dt.day} {BULAN[end_dt.month - 1]}" if end_dt else "sebelumnya"
        days_str = "kemarin" if days_ago == 1 else f"{days_ago} hari lalu, {day_said}" if days_ago > 1 else day_said
        spoken = (
            f"Data tidur semalam belum masuk dari jam, {T}. "
            f"Yang terakhir tercatat {days_str}: Anda tidur selama {_format_duration(sleep_sec)}"
            f"{f' dari jam {start_str} sampai {end_str}' if start_str and end_str else ''}. "
            f"Kualitas tidur dinilai {quality.lower()}, dengan tidur nyenyak {_format_duration(stages_sec['deep'])}"
            f"{rem_str}."
        )

    return {
        "found": True,
        "is_recent": is_recent,
        "is_today": is_today,
        "is_yesterday": is_yesterday,
        "date": date_str,
        "start": start_str,
        "end": end_str,
        "total_seconds": total_sec,
        "sleep_seconds": sleep_sec,
        "total_formatted": _format_duration(sleep_sec),
        "deep_seconds": stages_sec["deep"],
        "deep_formatted": _format_duration(stages_sec["deep"]),
        "light_seconds": stages_sec["light"],
        "light_formatted": _format_duration(stages_sec["light"]),
        "rem_seconds": stages_sec["rem"],
        "rem_formatted": _format_duration(stages_sec["rem"]),
        "awake_seconds": stages_sec["awake"],
        "quality": quality,
        "spoken": spoken,
    }


# ───────────────────────────── Heart Rate Tracker ─────────────────────────────

def get_heart_rate_summary(target_date: datetime.date | None = None) -> dict:
    """
    Parses heart rate CSV from Huawei Health / Health Sync.
    Columns: Tanggal, Waktu, Detak jantung, Sumber
    """
    files = _find_files(["detak jantung", "detak", "heart", "heart_rate", "pulse"])
    if not files:
        return {
            "found": False,
            "spoken": f"Belum ada data detak jantung yang tersinkronisasi, {T}.",
        }

    best_file = files[0]
    records = []
    try:
        with open(best_file, mode="r", encoding="utf-8-sig", errors="replace") as f:
            reader = csv.reader(f)
            header = [c.strip().lower() for c in next(reader, [])]

            date_idx = -1
            hr_idx = -1
            for i, col in enumerate(header):
                if "tanggal" in col or "date" in col or "waktu" in col and date_idx == -1:
                    date_idx = i
                if "detak" in col or "heart" in col or "bpm" in col:
                    hr_idx = i

            if hr_idx == -1:
                return {"found": False, "spoken": f"Format file detak jantung tidak sesuai, {T}."}

            for r in reader:
                if len(r) > max(date_idx, hr_idx):
                    bpm_str = r[hr_idx].strip()
                    if bpm_str and bpm_str.isdigit():
                        records.append({
                            "dt": _parse_dt(r[date_idx]) if date_idx != -1 else None,
                            "bpm": int(bpm_str),
                        })
    except Exception as e:
        return {"found": False, "error": str(e), "spoken": f"Gagal membaca data detak jantung: {e}"}

    if not records:
        return {"found": False, "spoken": f"Data detak jantung masih kosong, {T}."}

    # Sort chronologically
    valid_records = [r for r in records if r["bpm"] > 30 and r["bpm"] < 230]
    if not valid_records:
        return {"found": False, "spoken": f"Tidak ditemukan pembacaan detak jantung yang valid, {T}."}

    latest = valid_records[-1]
    bpms = [r["bpm"] for r in valid_records]
    min_hr = min(bpms)
    max_hr = max(bpms)
    avg_hr = int(round(sum(bpms) / len(bpms)))
    resting_hr = min_hr

    latest_time_str = latest["dt"].strftime("%H.%M") if latest["dt"] else ""
    
    # Assess status
    bpm = latest["bpm"]
    if bpm < 60:
        status_desc = "sangat rileks dan tenang"
    elif bpm <= 100:
        status_desc = "normal dan stabil"
    elif bpm <= 120:
        status_desc = "agak meningkat"
    else:
        status_desc = "cukup tinggi"

    latest_dt = latest.get("dt")
    today = datetime.date.today()
    is_today = bool(latest_dt and latest_dt.date() == today)
    is_yesterday = bool(latest_dt and latest_dt.date() == today - datetime.timedelta(days=1))

    if is_today:
        when_str = f"pada pukul {latest_time_str}"
        status_intro = f"kondisi saat ini {status_desc}"
        spoken = f"Detak jantung terakhir Anda adalah {bpm} bpm {when_str}, {status_intro}."
        if len(valid_records) > 1:
            spoken += f" Hari ini tercatat rata-rata {avg_hr} bpm dengan detak istirahat terendah {min_hr} bpm."
    elif is_yesterday:
        when_str = f"kemarin pukul {latest_time_str}"
        status_intro = f"kondisi saat itu {status_desc}"
        spoken = (
            f"Data detak jantung untuk hari ini belum masuk ke Google Drive, {T}. "
            f"Pencatatan terakhir adalah {bpm} bpm ({when_str}), {status_intro}."
        )
    else:
        date_hr_str = latest_dt.strftime("%d %B %Y") if latest_dt else "beberapa hari lalu"
        when_str = f"tanggal {date_hr_str} pukul {latest_time_str}"
        status_intro = f"kondisi saat itu {status_desc}"
        spoken = (
            f"Data detak jantung untuk hari ini belum masuk ke Google Drive, {T}. "
            f"Pencatatan terakhir adalah {bpm} bpm ({when_str}), {status_intro}."
        )

    return {
        "found": True,
        "is_today": is_today,
        "is_yesterday": is_yesterday,
        "latest_bpm": bpm,
        "latest_time": latest_time_str,
        "min_bpm": min_hr,
        "max_bpm": max_hr,
        "avg_bpm": avg_hr,
        "resting_bpm": resting_hr,
        "status": status_desc,
        "spoken": spoken,
    }


# ───────────────────────────── Steps / Activity Tracker ─────────────────────────────

def get_steps_summary(target_date: datetime.date | None = None) -> dict:
    """Parses step count CSV from Huawei Health / Health Sync."""
    files = _find_files(["langkah", "step", "aktivitas", "activity"])
    if not files:
        return {
            "found": False,
            "spoken": f"Belum ada data langkah kaki yang tersinkronisasi di Google Drive, {T}.",
        }

    best_file = files[0]
    total_steps = 0
    total_km = 0.0
    total_cal = 0
    try:
        with open(best_file, mode="r", encoding="utf-8-sig", errors="replace") as f:
            reader = csv.reader(f)
            header = [c.strip().lower() for c in next(reader, [])]
            step_idx = -1
            km_idx = -1
            cal_idx = -1
            for i, col in enumerate(header):
                if "langkah" in col or "step" in col:
                    step_idx = i
                if "jarak" in col or "dist" in col or "km" in col or "meter" in col:
                    km_idx = i
                if "kalori" in col or "cal" in col:
                    cal_idx = i

            if step_idx != -1:
                for r in reader:
                    if len(r) > step_idx and r[step_idx].strip().isdigit():
                        total_steps += int(r[step_idx].strip())
                        if km_idx != -1 and len(r) > km_idx and r[km_idx].strip():
                            try:
                                total_km += float(r[km_idx].strip())
                            except ValueError:
                                pass
                        if cal_idx != -1 and len(r) > cal_idx and r[cal_idx].strip():
                            try:
                                total_cal += int(float(r[cal_idx].strip()))
                            except ValueError:
                                pass
    except Exception as e:
        return {"found": False, "error": str(e), "spoken": f"Gagal membaca data langkah: {e}"}

    if total_steps == 0:
        return {"found": False, "spoken": f"Data langkah kaki hari ini masih kosong, {T}."}

    spoken = f"Hari ini Anda sudah berjalan sebanyak {total_steps:,} langkah".replace(",", ".")
    if total_km > 0:
        spoken += f", menempuh sekitar {total_km:.1f} kilometer."
    else:
        spoken += "."

    return {
        "found": True,
        "steps": total_steps,
        "distance_km": total_km,
        "calories": total_cal,
        "spoken": spoken,
    }


# ───────────────────────────── Integrated Briefings ─────────────────────────────

def morning_briefing_line() -> str:
    """Spoken one-liner for Digidaw morning report."""
    sleep = get_sleep_summary()
    hr = get_heart_rate_summary()
    parts = []

    if sleep.get("found") and sleep.get("is_recent"):
        sleep_dur = sleep.get("total_formatted", "")
        deep_dur = sleep.get("deep_formatted", "")
        start_str = sleep.get("start", "")
        line = f"Semalam Anda tidur {sleep_dur}"
        if start_str:
            line += f" sejak pukul {start_str}"
        if deep_dur:
            line += f", dengan tidur nyenyak {deep_dur}"
        parts.append(line + ".")

        # Health coaching advice
        sleep_sec = sleep.get("sleep_seconds", 0)
        deep_sec = sleep.get("deep_seconds", 0)
        if 0 < sleep_sec < 5.5 * 3600:
            parts.append("Tidur Anda tergolong kurang dari biasanya, jaga hidrasi dan sempatkan istirahat siang.")
        elif sleep_sec >= 7 * 3600 and deep_sec >= 60 * 60:
            parts.append("Kualitas tidur Anda sangat prima, tubuh siap beraktivitas produktif!")
        elif 0 < deep_sec < 45 * 60 and sleep_sec >= 6 * 3600:
            parts.append("Fase tidur nyenyak agak sedikit semalam, kurangi kafein sebelum tidur nanti malam ya.")

    if hr.get("found") and hr.get("is_today") and hr.get("resting_bpm"):
        parts.append(f"Detak jantung istirahat Anda berada di {hr['resting_bpm']} bpm.")

    return " ".join(parts)


def health_overview() -> str:
    """Full comprehensive status overview for Digidaw voice command."""
    sleep = get_sleep_summary()
    hr = get_heart_rate_summary()
    steps = get_steps_summary()

    lines = []
    if sleep.get("found"):
        lines.append(sleep["spoken"])
    if hr.get("found"):
        lines.append(hr["spoken"])
    if steps.get("found"):
        lines.append(steps["spoken"])

    if not lines:
        return f"Belum ada data kesehatan yang tersedia dari smartwatch Anda, {T}."

    return " ".join(lines)


def snapshot() -> dict:
    """JSON snapshot for HUD widgets and HTTP API."""
    return {
        "sleep": get_sleep_summary(),
        "heart_rate": get_heart_rate_summary(),
        "steps": get_steps_summary(),
        "last_sync": _sync_status,
    }


# ───────────────────────────── Rclone Auto-Sync ─────────────────────────────

_is_syncing = False


def _latest_sleep_file() -> str:
    files = _find_files(["tidur", "sleep"])
    return files[0].name if files else ""


def _tell_sync_result(result: dict, sleep_before: str):
    """What a sync the user asked for brought (it takes a while, and nothing said when it was done: on 10 Nov the user asked for their sleep four times
    and synced three times, each answer from before the sync had finished)."""
    if not ANNOUNCE:
        return
    if not result.get("success"):
        said = f"Sinkronisasi data kesehatan gagal, {T}. {result.get('message', '')}".strip()
    else:
        sleep = get_sleep_summary()
        if _latest_sleep_file() != sleep_before and sleep.get("found"):
            said = f"Data kesehatan sudah diperbarui, {T}. {sleep['spoken']}"
        elif sleep.get("found") and not sleep.get("is_recent"):
            said = (f"Sinkronisasi selesai, {T}, tapi data tidur semalam belum diunggah dari HP. "
                    f"Buka aplikasi Health Sync di HP sebentar, lalu minta saya sinkronkan lagi.")
        else:
            said = f"Sinkronisasi data kesehatan selesai, {T}. Tidak ada data tidur yang lebih baru."
    try:
        ANNOUNCE(said, "reminder")
    except Exception:
        pass


def sync_cloud(remote: str = "gdrive:Health Sync", background: bool = False, tell: bool = False, recent_only: bool = False) -> dict:
    """
    Syncs Health Sync folder from Google Drive to local HEALTH_DIR using rclone.
    If background=True, starts sync in a background thread and returns immediately.
    tell: say how it went when it is done (a sync the user asked for). recent_only: only what changed in the last days (1-2 s instead of 5).
    """
    import subprocess
    global _last_sync_time, _sync_status, _is_syncing

    if background:
        if _is_syncing:
            return {"success": True, "message": f"Sinkronisasi data kesehatan sedang berjalan di latar belakang, {T}."}
        now = time.time()
        if now - _last_sync_time < 180 and not tell:
            return {"success": True, "message": f"Data kesehatan baru saja diperbarui dari Google Drive, {T}."}

        def _worker():
            global _is_syncing
            sleep_before = _latest_sleep_file()
            result = {"success": False, "message": ""}
            try:
                _is_syncing = True
                result = sync_cloud(remote=remote, background=False, recent_only=recent_only)
            finally:
                _is_syncing = False
            if tell:
                _tell_sync_result(result, sleep_before)

        threading.Thread(target=_worker, daemon=True, name="health_cloud_sync").start()
        return {"success": True, "message": f"Sedang menyinkronkan data kesehatan dari Google Drive, {T}. Nanti saya kabari hasilnya." if tell else
                f"Sedang menyinkronkan data kesehatan dari Google Drive di latar belakang, {T}."}

    HEALTH_DIR.mkdir(parents=True, exist_ok=True)
    try:
        # Check if rclone exists
        if not shutil.which("rclone"):
            _sync_status = {"last_sync": time.time(), "success": False, "error": "rclone belum terpasang"}
            return {"success": False, "message": "rclone belum terpasang di sistem."}

        # Run rclone copy. --fast-list: one listing of the whole folder instead of one per subfolder (measured 11 Nov: 35 s -> 5 s; with --max-age 1-2 s)
        cmd = ["rclone", "copy", remote, str(HEALTH_DIR), "--update", "--fast-list"] + (["--max-age", "3d"] if recent_only else [])
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=25 if recent_only else 90)
        if p.returncode == 0:
            _last_sync_time = time.time()
            _sync_status = {"last_sync": _last_sync_time, "success": True, "error": ""}
            return {"success": True, "message": f"Data kesehatan berhasil disinkronkan dari {remote}."}
        else:
            error = "\n".join(line for line in p.stderr.strip().splitlines() if "client_id" not in line)      # (rclone's own notice about its shared client_id isn't the error)
            _sync_status = {"last_sync": time.time(), "success": False, "error": error}
            return {"success": False, "message": f"Gagal sinkronisasi: {error[:100]}"}
    except Exception as e:
        _sync_status = {"last_sync": time.time(), "success": False, "error": str(e)}
        return {"success": False, "message": f"Error sinkronisasi: {e}"}


def fresh_sleep_summary(patience: float = 12.0) -> dict:
    """The sleep summary, after looking for last night's data first when what is here is older (a quick sync of the last days)."""
    summary = get_sleep_summary()
    if summary.get("found") and summary.get("is_recent"):
        return summary
    if _is_syncing or time.time() - _last_sync_time < 60:
        return summary
    done = threading.Event()

    def look():
        try:
            sync_cloud(recent_only=True)
        finally:
            done.set()
    threading.Thread(target=look, daemon=True, name="health_quick_sync").start()
    done.wait(patience)
    return get_sleep_summary()


def start_background_sync(interval_minutes: int = 30):
    """Starts background sync job if rclone is configured."""
    import scheduler
    scheduler.every("health-sync", interval_minutes * 60, sync_cloud, initial_delay=2.0, async_io=True)


def start():
    """Start health tracker background synchronization."""
    start_background_sync(interval_minutes=30)
