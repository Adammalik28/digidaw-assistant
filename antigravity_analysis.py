"""
Antigravity System Analysis integration for Digidaw ("Digidaw, analisis sistem").

Menghubungkan Digidaw ke Antigravity AI Agent (via CLI `agy`) untuk memeriksa
dan menganalisis seluruh sistem komputer secara mendalam:
- Spesifikasi OS, versi Kernel, arsitektur, dan uptime
- Penggunaan beban CPU dan load average
- Utilisasi RAM dan pemakaian Swap
- Kapasitas partisi disk dan ruang kosong (khususnya partisi root `/`)
- Proses-proses terberat (CPU dan RAM)
- Status unit/layanan sistem (systemd failed units) dan log error kritis (journalctl)
- Konektivitas jaringan dan port terbuka
- Keamanan dasar dan pembaruan sistem

Hasil analisis dirangkum oleh Antigravity:
1. Ringkasan suara padat untuk dibacakan oleh Digidaw (TTS).
2. Laporan komprehensif berformat Markdown & HTML yang otomatis disimpan
   di Documents/Digidaw Reports/ dan dibuka di peramban.
"""
import os
import re
import json
import time
import shutil
import datetime
import threading
import subprocess
import tempfile
import webbrowser
from pathlib import Path

import psutil

import config
import events
import oscompat
import project_builder

def _render_markdown(text: str) -> str:
    """Render markdown ke HTML dengan markdown_it, markdown, atau fallback."""
    try:
        from markdown_it import MarkdownIt
        return MarkdownIt().render(text)
    except Exception:
        pass
    try:
        import markdown
        return markdown.markdown(text, extensions=['tables', 'fenced_code', 'nl2br'])
    except Exception:
        pass
    import html
    return f"<pre>{html.escape(text)}</pre>"

T = config.USER_TITLE
ANNOUNCE = None   # set by main (core.announce)

HOME = Path.home()
_state = {
    "running": False,
    "step": "",
    "last": None
}
_state_lock = threading.Lock()
AGENT_TIMEOUT_SEC = 180.0


def agent_exe() -> str | None:
    """Temukan executable Antigravity CLI (agy)."""
    local_bin = HOME / ".local" / "bin"
    candidates = [
        shutil.which("agy"),
        str(local_bin / "agy"),
    ]
    return next((c for c in candidates if c and os.path.isfile(c) and os.access(c, os.X_OK)), None)


def _reports_dir() -> Path:
    try:
        import system_control
        folder = system_control._known_folder("documents") / "Digidaw Reports"
    except Exception:
        folder = HOME / "Documents" / "Digidaw Reports"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _clean_tts(text: str) -> str:
    """Bersihkan karakter markdown/formatting agar suara TTS membaca dengan halus."""
    t = re.sub(r"[*_`#~>|]", " ", text)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _gather_baseline() -> dict:
    """Kumpulkan metrik dasar sistem dengan cepat secara lokal sebagai referensi awal."""
    data = {}
    try:
        import platform
        data["os"] = platform.platform()
        data["cpu_count"] = psutil.cpu_count(logical=True)
        data["cpu_percent"] = psutil.cpu_percent(interval=0.3)
        vm = psutil.virtual_memory()
        data["ram_total_gb"] = round(vm.total / (1024**3), 1)
        data["ram_used_gb"] = round(vm.used / (1024**3), 1)
        data["ram_percent"] = vm.percent
        data["ram_avail_gb"] = round(vm.available / (1024**3), 1)
        
        sw = psutil.swap_memory()
        data["swap_total_gb"] = round(sw.total / (1024**3), 1)
        data["swap_used_gb"] = round(sw.used / (1024**3), 1)
        data["swap_percent"] = sw.percent
        
        du = psutil.disk_usage("/")
        data["disk_total_gb"] = round(du.total / (1024**3), 1)
        data["disk_used_gb"] = round(du.used / (1024**3), 1)
        data["disk_free_gb"] = round(du.free / (1024**3), 1)
        data["disk_percent"] = du.percent
        
        boot = psutil.boot_time()
        uptime_sec = int(time.time() - boot)
        hours, rem = divmod(uptime_sec, 3600)
        minutes, _ = divmod(rem, 60)
        data["uptime"] = f"{hours} jam {minutes} menit"
    except Exception as e:
        data["error"] = str(e)
    return data


def _generate_html_report(full_md: str, spoken: str, baseline: dict, started: float,
                          *, filename_prefix: str = "Analisis_Sistem_Antigravity",
                          page_title: str = "Analisis Kesehatan Sistem") -> Path:
    """The report page, in the same look as every Digidaw report (report_theme)."""
    import report_theme as rt
    folder = _reports_dir()
    now = datetime.datetime.now()
    path = folder / f"{filename_prefix}_{now:%Y-%m-%d_%H%M}.html"
    elapsed = max(1, int(time.time() - started))
    b = baseline.get
    # the agent's own heading duplicates the page title
    md = re.sub(r"^#\s+LAPORAN (?:ANALISIS SISTEM|DIAGNOSTIK INTERNAL).*\n", "", full_md.strip(), count=1, flags=re.IGNORECASE)
    body_html = rt.add_anchors(rt.render_markdown(md))
    # the overall verdict is the first status mark (the agent starts with "Ringkasan Kondisi: 🟢 SEHAT"), not the
    # worst mark anywhere (one drive at 66% must not turn a healthy system yellow)
    first = re.search(r"🔴|🟠|🟡|🟢|\b(?:KRITIS|BERMASALAH|PERLU PERHATIAN|SEHAT)\b", md)
    mark = first[0] if first else ""
    health = ("tinggi" if mark in ("🔴", "KRITIS", "BERMASALAH") else "sedang" if mark in ("🟠", "🟡", "PERLU PERHATIAN")
              else "ok")
    verdict = {"ok": "Sistem sehat", "sedang": "Ada yang perlu dipantau", "tinggi": "Ada masalah yang perlu ditangani"}[health]
    stats = "".join([
        rt.stat_card("Beban CPU", f"{b('cpu_percent', 0)}%", b("cpu_percent", 0), f"{b('cpu_count', 0)} thread"),
        rt.stat_card("Memori RAM", f"{b('ram_percent', 0)}%", b("ram_percent", 0),
                     f"{b('ram_used_gb', 0)} / {b('ram_total_gb', 0)} GB · sisa {b('ram_avail_gb', 0)} GB"),
        rt.stat_card("Penyimpanan", f"{b('disk_percent', 0)}%", b("disk_percent", 0),
                     f"{b('disk_used_gb', 0)} / {b('disk_total_gb', 0)} GB · bebas {b('disk_free_gb', 0)} GB"),
        rt.stat_card("Swap", f"{b('swap_percent', 0)}%", b("swap_percent", 0),
                     f"{b('swap_used_gb', 0)} / {b('swap_total_gb', 0)} GB"),
    ])
    hero = (f'<section class="hero" style="grid-template-columns:1fr"><div><h2><span class="pill {health}"></span> '
            f'{verdict}</h2><div class="voice" style="margin-top:12px"><span class="label">Ringkasan dari Digidaw</span>'
            f'{rt.esc(spoken)}</div></div></section>')
    nav = rt.toc(body_html)
    content = f'<div class="layout">{nav}<article class="doc">{body_html}</article></div>' if nav else \
        f'<article class="doc">{body_html}</article>'
    page = rt.page(page_title, "Digidaw × Antigravity",
                   f"{rt.tanggal(now)} · dianalisis dalam {elapsed} detik · menyala {b('uptime', '-')}",
                   hero + f'<div class="stats">{stats}</div>' + content
                   + '<footer>Dianalisis oleh agen Antigravity; Digidaw hanya membaca kondisi sistem, tidak ada yang '
                     'diubah.</footer>',
                   badges=[str(b("os", "Linux")).split("-with-")[0], f"{b('cpu_count', 0)} thread CPU",
                           f"RAM {b('ram_total_gb', 0)} GB", f"Disk {b('disk_total_gb', 0)} GB"])
    path.write_text(page, encoding="utf-8")
    return path


def _parse_agent_output(raw_text: str) -> tuple[str, str]:
    """Ekstrak ringkasan suara dan laporan lengkap dari output Antigravity."""
    spoken = ""
    full_report = raw_text.strip()
    
    # Format terstruktur: ===RINGKASAN_SUARA=== dan ===LAPORAN_LENGKAP===
    m_spoken = re.search(r"===RINGKASAN_SUARA===\s*(.*?)(?====LAPORAN_LENGKAP===|\Z)", raw_text, re.DOTALL | re.IGNORECASE)
    m_full = re.search(r"===LAPORAN_LENGKAP===\s*(.*)", raw_text, re.DOTALL | re.IGNORECASE)
    
    if m_spoken and m_spoken.group(1).strip():
        spoken = m_spoken.group(1).strip()
    if m_full and m_full.group(1).strip():
        full_report = m_full.group(1).strip()
    
    if not spoken:
        # Jika model tidak menggunakan delimiter yang diminta, ambil 2-3 kalimat pertama
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", full_report) if s.strip()]
        spoken = " ".join(sentences[:3]) if sentences else full_report[:250]
        
    return _clean_tts(spoken), full_report


def _local_summary(baseline: dict) -> str:
    return (f"beban CPU {baseline.get('cpu_percent')} persen, RAM terpakai {baseline.get('ram_used_gb')} dari {baseline.get('ram_total_gb')} giga, "
            f"dan disk utama terpakai {baseline.get('disk_percent')} persen")


def _tell_without_agent(baseline: dict, why: str):
    """It used to say "analisis dari Antigravity telah selesai, sistem berjalan normal" here, with Antigravity out of quota."""
    message = f"{why}, {T}, jadi analisis lengkapnya belum bisa. Yang bisa saya lihat sendiri: {_local_summary(baseline)}."
    events.emit("security", status="done", summary=message)
    events.emit("analysis", status="failed", summary=message)
    if ANNOUNCE:
        ANNOUNCE(message, "warning")
    else:
        print(f"\n[DIGIDAW] {message}\n")


def _run_analysis():
    """Worker background untuk menjalankan Antigravity, membaca stream-json, dan melaporkan hasilnya."""
    started = time.time()
    events.emit("security", status="running", step="Menghubungkan ke Antigravity…")
    events.emit("analysis", status="running", step="Menghubungkan ke Antigravity…")
    
    exe = agent_exe()
    if not exe:
        msg = f"Maaf {T}, Antigravity CLI (agy) tidak ditemukan di komputer ini."
        _state["running"] = False
        if ANNOUNCE:
            ANNOUNCE(msg, "warning")
        else:
            print(f"[DIGIDAW] {msg}")
        return

    baseline = _gather_baseline()
    
    prompt = f"""Anda adalah Antigravity AI Agent yang bertugas menganalisis kondisi dan kesehatan SELURUH sistem komputer milik {T} secara mendalam dan menyeluruh.

Data dasar sistem saat ini yang telah dihimpun oleh Digidaw:
- OS & Kernel: {baseline.get('os')}
- Uptime Sistem: {baseline.get('uptime')}
- CPU ({baseline.get('cpu_count')} Cores): beban rata-rata {baseline.get('cpu_percent')}%
- Memori RAM: {baseline.get('ram_used_gb')} GB / {baseline.get('ram_total_gb')} GB ({baseline.get('ram_percent')}%), tersedia {baseline.get('ram_avail_gb')} GB
- Swap: {baseline.get('swap_used_gb')} GB / {baseline.get('swap_total_gb')} GB ({baseline.get('swap_percent')}%)
- Partisi Utama (/): {baseline.get('disk_used_gb')} GB / {baseline.get('disk_total_gb')} GB ({baseline.get('disk_percent')}%), sisa {baseline.get('disk_free_gb')} GB

Tugas Anda:
Gunakan tool terminal/shell (run_command) Anda untuk mengecek hal-hal spesifik berikut di sistem:
1. Jalankan pengecekan proses terberat yang mengonsumsi CPU dan RAM saat ini (misal ps aux --sort=-%cpu atau sejenisnya).
2. Periksa apakah ada layanan sistem yang gagal (misal systemctl --failed).
3. Periksa apakah ada error sistem kritis terbaru di log (misal journalctl -p 3 -xb -n 15).
4. Periksa sekilas status koneksi jaringan dan port mendengarkan (misal ss -tuln atau ip route).
5. Analisis seluruh temuan dengan kritis, jelaskan kondisi kesehatan komputer, temukan potensi bottleneck, dan berikan saran terbaik.

FORMAT OUTPUT WAJIB:
Tulis respons Anda dengan tepat memuat 2 bagian berikut:

===RINGKASAN_SUARA===
(Tulis 2 sampai 4 kalimat padat dalam bahasa Indonesia yang ramah dan enak didengar saat dibacakan langsung oleh suara Digidaw kepada {T}. Sebutkan status kesehatan sistem secara umum, konsumsi resource utama CPU/RAM/Disk, serta temuan penting atau rekomendasi singkat. Jangan gunakan markdown, bintang, bullet, atau karakter aneh di bagian ini.)

===LAPORAN_LENGKAP===
(Tulis laporan komprehensif berformat Markdown yang rapi dan terstruktur untuk disimpan dan dibaca:
# LAPORAN ANALISIS SISTEM — ANTIGRAVITY
- **Ringkasan Kondisi**: ...
- **Spesifikasi & Uptime**: ...
- **Analisis Sumber Daya (CPU, RAM, Swap, Disk)**: ...
- **Proses & Aplikasi Paling Dominan**: ...
- **Layanan Sistem & Error Log**: ...
- **Jaringan & Keamanan**: ...
- **Rekomendasi Tindakan**: ...)
"""

    cmd = [exe, "-p", prompt, "--output-format", "stream-json"]
    if config.AGENT_SKIP_PERMISSIONS:            # the Control Panel setting, as for Project Builder
        cmd.append("--dangerously-skip-permissions")
    # an empty folder of its own: Digidaw's folder holds .env (API key) and settings.json (the phone PIN)
    work = Path(tempfile.gettempdir()) / "digidaw-analisis"
    work.mkdir(exist_ok=True)
    response_text = agent_error = ""

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(work),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        
        last_step = ""
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                kind = data.get("event")
                if kind == "step_update":
                    su = data.get("step_update") or {}
                    if su.get("step_type") == "tool" and su.get("state") == "ACTIVE":
                        tool_info = su.get("tool_info") or {}
                        tname = su.get("tool_name") or tool_info.get("name") or "tool"
                        params = tool_info.get("parameters") or {}
                        c = str(params.get("CommandLine") or params.get("command") or "")
                        step_desc = f"Antigravity menjalankan: {c[:50]}" if c else f"Antigravity memeriksa sistem ({tname})…"
                        last_step = step_desc
                        _state["step"] = step_desc
                        events.emit("security", status="running", step=step_desc)
                        events.emit("analysis", status="running", step=step_desc)
                elif kind == "result":
                    res = data.get("result") or {}
                    response_text = res.get("response") or ""
                    if res.get("error"):
                        agent_error = project_builder.agent_trouble(res["error"])
            except ValueError:
                pass
                
        proc.wait(timeout=30)
    except Exception as e:
        msg = f"Maaf {T}, analisis sistem oleh Antigravity terganggu: {e}"
        _state["running"] = False
        if ANNOUNCE:
            ANNOUNCE(msg, "warning")
        else:
            print(f"[DIGIDAW] {msg}")
        return
    finally:
        _state["running"] = False

    if not response_text.strip():            # it never really looked: this is no analysis, and no report or browser window comes of it
        _tell_without_agent(baseline, agent_error or "Antigravity tidak memberi hasil")
        return
    spoken, full_md = _parse_agent_output(response_text)

    # Simpan laporan markdown dan HTML
    timestamp_str = datetime.datetime.now().strftime("%Y-%m-%d_%H%M")
    md_path = _reports_dir() / f"Analisis_Sistem_Antigravity_{timestamp_str}.md"
    try:
        md_path.write_text(full_md, encoding="utf-8")
    except Exception:
        pass
        
    html_path = _generate_html_report(full_md, spoken, baseline, started)
    
    _state["last"] = {
        "summary": spoken,
        "report": str(html_path),
        "report_md": str(md_path),
        "time": time.time()
    }
    
    events.emit("security", status="done", report=str(html_path))
    events.emit("analysis", status="done", report=str(html_path), summary=spoken)
    events.emit("toast", text="Analisis sistem oleh Antigravity selesai!", level="info")
    
    # Buka laporan di browser
    try:
        oscompat.open_url(html_path.as_uri())
    except Exception:
        pass
        
    # Berikan hasil ke Digidaw untuk disampaikan ke pengguna
    final_message = f"Analisis sistem dari Antigravity telah selesai, {T}. {spoken}"
    if ANNOUNCE:
        ANNOUNCE(final_message, "info")
    else:
        print(f"\n[DIGIDAW] {final_message}\n")
        try:
            import tts
            tts.speak(final_message)
        except Exception:
            pass


# ───────────────────────────── Public Skills ─────────────────────────────

def analisis_sistem() -> str:
    """Hubungkan ke Antigravity AI Agent untuk menganalisis seluruh kondisi dan kesehatan sistem
    komputer (OS, kernel, CPU, RAM, disk, proses besar, layanan gagal, error log, dan jaringan).
    Gunakan untuk perintah: 'analisis sistem', 'cek seluruh sistem', 'analisis laptop',
    'analisis komputer', 'analisis sistem dengan antigravity', 'periksa kondisi sistem'.
    Pemeriksaan berjalan di latar belakang dan hasilnya langsung dilaporkan melalui suara dan laporan visual."""
    with _state_lock:
        if _state["running"]:
            return f"Analisis sistem dengan Antigravity masih berjalan, {T}. Saya akan kabari begitu selesai."
        out_of_quota = project_builder.quota_left()
        if out_of_quota:
            return f"{out_of_quota}, {T}, jadi analisis lengkapnya belum bisa. Yang bisa saya lihat sendiri: {_local_summary(_gather_baseline())}."
        exe = agent_exe()
        if not exe:
            return (f"Maaf {T}, Antigravity CLI (agy) tidak ditemukan di komputer ini. "
                    f"Pastikan agy terpasang di folder ~/.local/bin/agy.")
        _state["running"] = True
        _state["step"] = "Menghubungkan ke Antigravity…"

    threading.Thread(target=_run_analysis, daemon=True, name="antigravity-system-analysis").start()
    
    return (f"Baik, {T}. Saya menghubungkan ke Antigravity untuk menganalisis seluruh sistem Anda. "
            f"Mohon tunggu sebentar, hasilnya akan langsung saya sampaikan begitu selesai.")


def last_system_analysis() -> str:
    """Buka kembali laporan analisis sistem terakhir dari Antigravity atau bacakan ringkasannya."""
    last = _state.get("last")
    if not last:
        folder = _reports_dir()
        reports = sorted(folder.glob("Analisis_Sistem_Antigravity_*.html")) if folder.exists() else []
        if not reports:
            return f"Belum ada laporan analisis sistem, {T}. Ucapkan 'analisis sistem' untuk memulainya."
        latest = reports[-1]
        oscompat.open_url(latest.as_uri())
        return f"Membuka laporan analisis sistem terakhir di peramban, {T}."
        
    report_path = Path(last["report"])
    if report_path.exists():
        oscompat.open_url(report_path.as_uri())
    return f"Membuka laporan analisis sistem terakhir, {T}. Ringkasannya: {last['summary']}"


def _redact_secrets(text: str) -> str:
    """Strip API keys, Bearer/JWT tokens, quoted secrets, or PIN-like values before sending snippets to Antigravity."""
    out = re.sub(r"(AIza[0-9A-Za-z_\-]{20,}|sk-[0-9A-Za-z_\-]{16,}|ghp_[0-9A-Za-z]{20,}|Bearer\s+[A-Za-z0-9._\-+/=]+)", "[REDACTED_KEY]", text)
    out = re.sub(r'(?i)(["\']?(?:[a-z0-9_]*?(?:token|api[_-]?key|password|passwd|secret|pin))["\']?\s*[:=]\s*["\']?)[^\s,;"\']+', r"\1[REDACTED]", out)
    return out


def _read_digidaw_log_tail(max_lines: int = 90) -> str:
    log_path = Path(config.LOG_DIR) / "digidaw.log"
    if not log_path.exists():
        return "(digidaw.log tidak ditemukan)"
    try:
        with open(log_path, "rb") as f:
            size = log_path.stat().st_size
            f.seek(max(0, size - 24_000))
            raw = f.read().decode("utf-8", errors="replace")
        lines = raw.splitlines()[-max_lines:]
        return _redact_secrets("\n".join(lines))
    except OSError as e:
        return f"(gagal membaca log: {e})"


def _run_digidaw_diagnosis(health_snap: dict):
    proc = None
    watchdog = None
    response_text = agent_error = ""
    started = time.time()
    try:
        exe = agent_exe()
        events.emit("analysis", status="running", step="Mengirim diagnostik internal Digidaw ke Antigravity…")

        subs_text = _redact_secrets("\n".join(
            f"- {s.get('name')}: [{s.get('state')}] {s.get('status')} — {s.get('detail', '')}"
            for s in (health_snap.get("subsystems") or [])
        ))
        inc_text = _redact_secrets("\n".join(
            f"- [{i.get('severity')}] {i.get('key')} (x{i.get('count', 1)}, resolved={i.get('resolved')}): {i.get('what')} | {i.get('error', '')} | {i.get('detail', '')}"
            for i in (health_snap.get("incidents") or [])[:12]
        )) or "(tidak ada insiden aktif)"
        crash = health_snap.get("last_crash") or {}
        crash_text = _redact_secrets(f"{crash.get('summary', '')}\n{crash.get('snippet', '')}") if crash else "(tidak ada crash terdeteksi)"
        log_tail = _read_digidaw_log_tail(80)

        prompt = f"""Anda adalah Antigravity AI Engineer yang diminta mendiagnosis kesehatan internal asisten suara DIGIDAW di Arch Linux (Hyprland).
PENTING: Jangan membaca file .env atau settings.json. Analisis data diagnostik yang sudah disiapkan di bawah ini.

Skor Kesehatan Digidaw: {health_snap.get('score')}/100 ({health_snap.get('overall')})
Ringkasan: {_redact_secrets(str(health_snap.get('summary', '')))}

Status Organ Internal:
{subs_text}

Insiden Terakhir (diag):
{inc_text}

Catatan Crash Sesi Sebelumnya:
{crash_text}

Potongan Log Terbaru (logs/digidaw.log):
```
{log_tail}
```

FORMAT OUTPUT WAJIB:
===RINGKASAN_SUARA===
(Tulis 2 sampai 4 kalimat singkat berbahasa Indonesia yang ramah untuk dibacakan Digidaw kepada {T}. Jelaskan akar masalah utama yang ditemukan dan langkah perbaikan paling disarankan. Tanpa markdown/bintang/bullet.)

===LAPORAN_LENGKAP===
# LAPORAN DIAGNOSTIK INTERNAL DIGIDAW — ANTIGRAVITY
- **Ringkasan Kesehatan**: ...
- **Akar Masalah Utama**: ...
- **Rincian Insiden & Crash**: ...
- **Rekomendasi Perbaikan Konkret**: ...
"""
        cmd = [exe, "-p", prompt, "--output-format", "stream-json"]
        if config.AGENT_SKIP_PERMISSIONS:
            cmd.append("--dangerously-skip-permissions")
        work = Path(tempfile.gettempdir()) / "digidaw-diag"
        work.mkdir(exist_ok=True)
        proc = subprocess.Popen(
            cmd,
            cwd=str(work),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        timed_out = {"yes": False}

        def _kill_on_timeout():
            if proc and proc.poll() is None:
                timed_out["yes"] = True
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

        watchdog = threading.Timer(AGENT_TIMEOUT_SEC, _kill_on_timeout)
        watchdog.daemon = True
        watchdog.start()

        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                kind = data.get("event")
                if kind == "result":
                    res = data.get("result") or {}
                    response_text = res.get("response") or ""
                    if res.get("error"):
                        agent_error = project_builder.agent_trouble(res["error"])
            except ValueError:
                pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
        if timed_out["yes"] and not response_text.strip():
            agent_error = "batas waktu analisis Antigravity terlampaui"
    except Exception as e:
        msg = f"Maaf {T}, analisis masalah Digidaw oleh Antigravity terganggu: {e}"
        if ANNOUNCE:
            ANNOUNCE(msg, "warning")
        return
    finally:
        if watchdog is not None:
            watchdog.cancel()
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        with _state_lock:
            _state["running"] = False

    if not response_text.strip():
        msg = f"Maaf {T}, Antigravity belum bisa membalas ({agent_error or 'tanpa hasil'}). Ringkasan lokal saya: {health_snap.get('summary', '')}"
        events.emit("analysis", status="done", summary=msg)
        if ANNOUNCE:
            ANNOUNCE(msg, "warning")
        return

    spoken, full_md = _parse_agent_output(response_text)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M")
    md_path = _reports_dir() / f"Diagnostik_Digidaw_{stamp}.md"
    try:
        md_path.write_text(full_md, encoding="utf-8")
    except OSError:
        pass
    html_path = _generate_html_report(
        full_md, spoken, _gather_baseline(), started,
        filename_prefix="Diagnostik_Digidaw",
        page_title="Diagnostik Internal Digidaw",
    )
    _state["last_diag"] = {"summary": spoken, "report": str(html_path), "report_md": str(md_path), "time": time.time()}
    events.emit("analysis", status="done", report=str(html_path), summary=spoken)
    events.emit("toast", text="Diagnostik internal Digidaw oleh Antigravity selesai!", level="info")
    try:
        oscompat.open_url(html_path.as_uri())
    except Exception:
        pass
    final_msg = f"Diagnostik Digidaw dari Antigravity selesai, {T}. {spoken}"
    if ANNOUNCE:
        ANNOUNCE(final_msg, "info")


def analisis_digidaw(health_snap: dict | None = None) -> str:
    """Kirim catatan kesehatan internal, insiden diag, crash trace, dan potongan log Digidaw ke Antigravity CLI."""
    with _state_lock:
        if _state["running"]:
            return f"Analisis Antigravity masih berjalan, {T}. Saya kabari begitu selesai."
        out_of_quota = project_builder.quota_left()
        if out_of_quota:
            snap_q = health_snap or __import__("self_health").snapshot(force=False)
            return f"{out_of_quota}, {T}. Ringkasan lokal saya: {snap_q.get('summary', 'tidak ada masalah')}."
        exe = agent_exe()
        if not exe:
            snap_e = health_snap or __import__("self_health").snapshot(force=False)
            return f"Antigravity CLI (agy) belum terpasang, {T}. Ringkasan lokal saya: {snap_e.get('summary', '')}"
        _state["running"] = True
        _state["step"] = "Menghubungkan ke Antigravity untuk diagnostik Digidaw…"
    snap = health_snap if health_snap is not None else __import__("self_health").snapshot(force=True)
    threading.Thread(target=_run_digidaw_diagnosis, args=(snap,), daemon=True, name="antigravity-digidaw-diag").start()
    return f"Baik, {T}. Saya kirim catatan kesehatan dan error Digidaw ke Antigravity untuk dianalisis. Saya kabari begitu selesai."


AI_TOOLS = [analisis_sistem, last_system_analysis]
