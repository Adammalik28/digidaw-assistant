"""
Security analysis for Arch Linux ("Digidaw, analisis sistem / analisis keamanan").

A read-only health check of the PC's security, run in the background (it takes ~20-60 s):
firewall and pacman update state, kernel reboot check, hosts file, autostart / systemd user units,
processes running from risky folders, open network ports, remote-access tools, dangerous files in Downloads,
and software checks (delegated to security_linux.py).
The analysis itself only reads; every finding comes with advice, and the full report opens as a page.

Follow-up actions (each asks for confirmation first): clean orphaned autostart entries / systemd user services
(a backup is written), close remote-access apps, run a ClamAV quick/full scan or scan one file.
In the background: an automatic scan every SECURITY_AUTO_SCAN_DAYS that only speaks up about findings
that are new since the previous scan, and a Downloads guard that warns about risky new downloads.
"""
import os
import re
import json
import time
import datetime
import threading
import webbrowser
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import psutil

import config
import storage
import events
import oscompat
import safety
import security_linux

T = config.USER_TITLE
ANNOUNCE = None   # set by main (core.announce)

HOME = Path.home()
REMOTE_TOOLS = {"teamviewer": "TeamViewer", "anydesk": "AnyDesk", "rustdesk": "RustDesk", "ultraviewer": "UltraViewer",
                "screenconnect": "ScreenConnect", "ngrok": "ngrok", "radmin": "Radmin", "vncserver": "VNC",
                "winvnc": "VNC", "tvnserver": "TightVNC", "remoteutilities": "Remote Utilities", "rutserv": "Remote Utilities"}
SEVERITY_ORDER = {"tinggi": 0, "sedang": 1, "rendah": 2, "info": 3}

_state = {"running": False, "last": None, "flagged_file": ""}
STATE_FILE = Path(config.LOG_DIR) / "security_state.json"
PARTIAL_EXT = {".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload", ".!ut", ".downloading"}


# ───────────────────────────── helpers ─────────────────────────────

def _add(findings, severity, category, title, detail="", advice=""):
    findings.append({"severity": severity, "category": category, "title": title, "detail": detail, "advice": advice})


# ───────────────────────────── report ─────────────────────────────

def _score(findings) -> int:
    penalty = {"tinggi": 25, "sedang": 8, "rendah": 3}
    return max(0, 100 - sum(penalty.get(f["severity"], 0) for f in findings))


COMMAND_RE = re.compile(r"((?:sudo|systemctl|pacman|yay|paru|ufw|flatpak|freshclam|clamscan)\s[^,;]+?)(?=,\s|;|\.$|\)|$)")
SEVERITY_LABEL = {"tinggi": "Tinggi", "sedang": "Sedang", "rendah": "Rendah", "info": "Info", "ok": "Aman"}


def _split_command(advice: str) -> tuple[str, str]:
    """'Jalankan: sudo pacman -Syu, lalu restart ...' -> ('Jalankan perintah di bawah, lalu restart ....',
    'sudo pacman -Syu'); the command gets its own copyable block."""
    m = COMMAND_RE.search(advice or "")
    if not m:
        return advice, ""
    command = m[1].strip().rstrip(".")
    prefix = advice[:m.start()].strip().rstrip(":( ").strip()
    suffix = advice[m.end():].strip(" .,;)")
    if not prefix or prefix.lower() in ("jalankan", "ketik"):
        lead = "Jalankan perintah di bawah"
    else:
        lead = f"{prefix}, jalankan perintah di bawah"
    return lead + (f", {suffix}" if suffix else "") + ".", command


def _finding_html(f: dict, group: str) -> str:
    import report_theme as rt
    advice, command = _split_command(f.get("advice", ""))
    detail = f.get("detail") or ""
    return (f'<article class="finding" data-sev="{f["severity"]}" data-group="{group}" '
            f'style="--c:{rt.COLORS[f["severity"]]}"><div class="meta"><span class="sev">'
            f'{SEVERITY_LABEL[f["severity"]]}</span>{rt.esc(f["category"])}</div>'
            f'<h3>{rt.esc(f["title"])}</h3>'
            + (f'<div class="detail">{rt.esc(detail)}</div>' if detail else "")
            + (f'<div class="advice">{rt.esc(advice)}</div>' if advice else "")
            + (rt.command_block(command) if command else "") + "</article>")


def _write_report(findings, score, started) -> Path:
    import report_theme as rt
    try:
        import system_control
        folder = system_control._known_folder("documents") / "Digidaw Reports"
    except Exception:
        folder = HOME / "Documents" / "Digidaw Reports"
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now()
    path = folder / f"Analisis_Keamanan_{now:%Y-%m-%d_%H%M}.html"
    ordered = sorted(findings, key=lambda x: SEVERITY_ORDER.get(x["severity"], 4))
    counts = {k: sum(1 for f in findings if f["severity"] == k) for k in SEVERITY_LABEL}
    act, tips = counts["tinggi"] + counts["sedang"], counts["rendah"] + counts["info"]
    verdict = ("Sangat baik" if score >= 90 else "Baik" if score >= 80 else "Cukup, ada yang perlu dibereskan"
               if score >= 55 else "Perlu perhatian segera")
    summary = (f"{act} hal sebaiknya segera dibereskan" if act else "Tidak ada yang perlu segera dibereskan") + \
              (f", {tips} saran untuk diperhatikan" if tips else "") + f", dan {counts['ok']} pemeriksaan sudah aman."
    groups = [("act", "Perlu tindakan", [f for f in ordered if f["severity"] in ("tinggi", "sedang")]),
              ("tips", "Saran & informasi", [f for f in ordered if f["severity"] in ("rendah", "info")])]
    sections = ""
    for key, title, items in groups:
        if items:
            sections += f'<div class="group" data-group="{key}">{title} · {len(items)}</div>'
            sections += "".join(_finding_html(f, key) for f in items)
    safe = [f for f in ordered if f["severity"] == "ok"]
    if safe:
        sections += (f'<div class="group" data-group="ok">Sudah aman · {len(safe)}</div>'
                     f'<details class="ok-list"><summary>Tampilkan {len(safe)} pemeriksaan yang aman</summary>'
                     + "".join(_finding_html(f, "ok") for f in safe) + "</details>")
    filters = [("all", f"Semua · {len(findings)}", "#5ccfff")] + [
        (k, f"{SEVERITY_LABEL[k]} · {counts[k]}", rt.COLORS[k]) for k in ("tinggi", "sedang", "rendah", "info", "ok")
        if counts[k]]
    note = ('Analisis ini hanya membaca kondisi sistem; tidak ada file yang dihapus atau diubah. Untuk pemeriksaan '
            'malware yang tuntas, ucapkan "jalankan full scan" (memakai ClamAV).')
    body = (f'<section class="hero">{rt.score_ring(score, "dari 100")}<div><h2>{verdict}</h2><p>{rt.esc(summary)}</p></div>'
            f'</section>{rt.chips(filters)}{sections}<footer>{rt.esc(note)}</footer>')
    import platform
    page = rt.page("Analisis Keamanan Sistem", "Digidaw · Keamanan",
                   f"{rt.tanggal(now)} · selesai dalam {int(time.time() - started)} detik",
                   body, badges=[platform.node() or "komputer ini", platform.system() + " " + platform.release()])
    path.write_text(page, encoding="utf-8")
    return path


def _spoken_summary(findings, score) -> str:
    high = [f for f in findings if f["severity"] == "tinggi"]
    medium = [f for f in findings if f["severity"] == "sedang"]
    verdict = "sistem Anda dalam kondisi aman" if score >= 80 else "ada beberapa hal yang perlu perhatian" \
        if score >= 55 else "ada risiko serius yang perlu segera ditangani"
    text = f"Analisis keamanan selesai, {T}. Skornya {score} dari 100, {verdict}."
    top = (high or medium)[:2]
    if top:
        text += " Yang terpenting: " + "; ".join(f["title"] for f in top) + "."
    if high or medium:
        text += f" Totalnya {len(high)} temuan tinggi dan {len(medium)} sedang. Laporan lengkap dan sarannya saya buka."
    else:
        text += " Laporan lengkapnya saya buka."
    return text


def _key(f: dict) -> str:
    return f["category"] + "|" + re.sub(r"\d+", "#", f["title"])


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict):
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        storage.save_json(STATE_FILE, state, mode=storage.PRIVATE, indent=1)
    except OSError:
        pass


def _run_scan(auto: bool = False):
    started = time.time()
    findings: list[dict] = []
    checks = security_linux.CHECKS
    events.emit("security", status="running", step="Memulai analisis…")
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = {pool.submit(fn, findings): label for label, fn in checks}
            for future in futures:
                label = futures[future]
                try:
                    future.result(timeout=180)
                except Exception as e:
                    _add(findings, "info", "Analisis", f"Pemeriksaan {label} tidak selesai", str(e)[:150])
                events.emit("security", status="running", step=f"Selesai: {label}")
        score = _score(findings)
        report = _write_report(findings, score, started)
        _state["last"] = {"score": score, "report": str(report), "findings": findings, "when": time.time()}
        previous = _load_state()
        known = set(previous.get("keys", []))
        new = [f for f in findings if f["severity"] in ("tinggi", "sedang", "rendah") and _key(f) not in known] \
            if previous.get("last_scan") else []
        _save_state({"last_scan": time.time(), "score": score, "report": str(report),
                     "keys": [_key(f) for f in findings if f["severity"] not in ("ok", "info")]})
        events.emit("security", status="done", score=score, report=str(report),
                    high=sum(f["severity"] == "tinggi" for f in findings),
                    medium=sum(f["severity"] == "sedang" for f in findings))
        if auto:
            if not new:
                events.emit("toast", text=f"Scan keamanan otomatis: skor {score}/100, tidak ada temuan baru.", level="info")
                return
            message = (f"Scan keamanan otomatis selesai, {T}. Ada {len(new)} temuan baru sejak scan sebelumnya: "
                       + "; ".join(f["title"] for f in sorted(new, key=lambda x: SEVERITY_ORDER[x["severity"]])[:3])
                       + ". Ucapkan 'buka laporan keamanan' untuk detail dan sarannya.")
        else:
            oscompat.open_url(report.as_uri())
            message = _spoken_summary(findings, score)
            if new:
                message += f" {len(new)} di antaranya baru sejak scan sebelumnya."
    except Exception as e:
        message = f"Maaf {T}, analisis keamanan gagal: {e}"
    finally:
        _state["running"] = False
    if ANNOUNCE:
        ANNOUNCE(message, "info")
    else:
        print(message)


# ───────────────────────────── skills ─────────────────────────────

def security_scan() -> str:
    """Full security analysis of the PC ('analisis sistem', 'analisis keamanan', 'cek virus', 'apakah laptop saya
    aman'): firewall and pacman update state, kernel reboot, hosts file, suspicious startup programs, processes,
    open ports, remote-access tools, dangerous files and unofficial software. Runs in the background (about a minute),
    then reports a score and opens a detailed report. Read-only: nothing is deleted."""
    if _state["running"]:
        return f"Analisis keamanan masih berjalan, {T}. Saya kabari begitu selesai."
    _state["running"] = True
    threading.Thread(target=_run_scan, daemon=True, name="security-scan").start()
    return (f"Baik, {T}. Saya mulai analisis keamanan: firewall, update sistem, program startup, proses, "
            f"jaringan, dan file berbahaya. Sekitar satu menit; saya kabari hasilnya.")


def last_security_report() -> str:
    """Reopen / summarise the most recent security analysis report."""
    last = _state.get("last")
    if not last:
        folder = HOME / "Documents" / "Digidaw Reports"
        reports = sorted(folder.glob("Analisis_Keamanan_*.html")) if folder.exists() else []
        if not reports:
            return f"Belum ada laporan keamanan, {T}. Ucapkan 'analisis keamanan' untuk membuatnya."
        oscompat.open_url(reports[-1].as_uri())
        return f"Membuka laporan keamanan terakhir, {T}."
    oscompat.open_url(Path(last["report"]).as_uri())
    return _spoken_summary(last["findings"], last["score"])


# ───────────────────────────── actions ─────────────────────────────

def _reports_dir() -> Path:
    try:
        import system_control
        folder = system_control._known_folder("documents") / "Digidaw Reports"
    except Exception:
        folder = HOME / "Documents" / "Digidaw Reports"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def clean_orphan_startup() -> str:
    """Remove autostart entries / systemd user services that point to programs which no
    longer exist ('bersihkan startup yatim'). A backup of what is removed is saved first. Asks confirmation."""
    return security_linux.clean_orphan_startup()


def close_remote_access_apps() -> str:
    """Close remote-access apps (TeamViewer, AnyDesk, RustDesk, ...) and stop their background services
    so nobody can connect to this PC ('tutup aplikasi remote', 'matikan teamviewer'). Asks confirmation."""
    return security_linux.close_remote_access_apps()


def defender_scan(kind: str = "quick") -> str:
    """Run a ClamAV virus scan in the background: kind='quick' (Downloads, Desktop, /tmp) or 'full'
    (the whole home folder, can take over an hour). 'jalankan quick scan', 'scan virus sekarang', 'jalankan full scan'."""
    return security_linux.defender_scan(kind)


def scan_file(path: str = "") -> str:
    """Scan one file with ClamAV ('scan file itu', 'cek file installer tadi'). Empty path = the last
    download Digidaw warned about."""
    path = path.strip().strip('"') or _state.get("flagged_file", "")
    if not path:
        return f"File mana yang ingin dipindai, {T}? Sebutkan nama atau lokasinya."
    if not os.path.exists(path):
        return f"File {Path(path).name} sudah tidak ada, {T}."
    return security_linux.scan_file(path)


# ───────────────────────────── background: auto scan + Downloads guard ─────────────────────────────

def _idle_enough() -> bool:
    return psutil.cpu_percent(interval=1) < 60


def _assess_download(path: Path) -> tuple[str, str] | None:
    """(severity, message) for a new file in Downloads, or None when it's harmless."""
    return security_linux.assess_download(path)


def start_background():
    import scheduler

    def _auto_scan_tick():
        if not _load_state().get("last_scan"):
            _save_state({"last_scan": time.time(), "keys": []})
            return
        days = config.SECURITY_AUTO_SCAN_DAYS
        last = _load_state().get("last_scan") or 0
        if days and time.time() - last > days * 86400 and not _state["running"] and _idle_enough():
            _state["running"] = True
            threading.Thread(target=_run_scan, kwargs={"auto": True}, daemon=True, name="security-auto-run").start()

    folder = HOME / "Downloads"
    if folder.exists():
        def _listing():
            found = {}
            for f in list(folder.glob("*")) + list(folder.glob("*/*")):
                try:
                    if f.is_file():
                        found[str(f)] = f.stat().st_size
                except OSError:
                    continue
            return found

        seen, pending = set(_listing()), {}

        def _downloads_tick():
            nonlocal seen
            if not config.DOWNLOAD_GUARD:
                return
            try:
                now = _listing()
            except OSError:
                return
            for path, size in now.items():
                if path in seen or Path(path).suffix.lower() in PARTIAL_EXT:
                    continue
                if pending.get(path) != size:
                    pending[path] = size
                    continue
                pending.pop(path, None)
                seen.add(path)
                try:
                    verdict = _assess_download(Path(path))
                except Exception:
                    verdict = None
                if not verdict:
                    continue
                severity, message = verdict
                events.emit("security", status="download", severity=severity, file=path, step=message)
                if severity == "info":
                    events.emit("toast", text=message, level="info")
                    continue
                _state["flagged_file"] = path
                if ANNOUNCE:
                    ANNOUNCE(message, "warning")
            seen &= set(now) | set(pending)

        scheduler.every("downloads-guard", 4.0, _downloads_tick, initial_delay=4.0)

    scheduler.every("security-auto", 600.0, _auto_scan_tick, initial_delay=300.0, async_io=True)


AI_TOOLS = [security_scan, last_security_report, clean_orphan_startup, close_remote_access_apps, defender_scan, scan_file]
