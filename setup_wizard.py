#!/usr/bin/env python3
"""
Interactive first-time setup & configuration wizard for DIGIDAW.

Usage:
    ./setup_digidaw.sh --config
    ~/.local/share/digidaw/venv/bin/python setup_wizard.py             # full guided setup
    ~/.local/share/digidaw/venv/bin/python setup_wizard.py --first-run # streamlined first-time setup
    ~/.local/share/digidaw/venv/bin/python setup_wizard.py --status    # show readiness summary only
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

import config
import settings
import setup_manager

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    _console = Console()
except Exception:
    _console = None


def _print(msg: str = "", style: str = ""):
    if _console is not None:
        _console.print(msg, style=style or None)
    else:
        print(msg)


def _header(title: str, subtitle: str = ""):
    if _console is not None:
        body = f"[bold cyan]{title}[/bold cyan]" + (f"\n[dim]{subtitle}[/dim]" if subtitle else "")
        _console.print(Panel(body, border_style="cyan", expand=False))
    else:
        print(f"\n=== {title} ===")
        if subtitle:
            print(subtitle)


def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        ans = input(f"  {prompt}{suffix}: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return default
    return ans if ans else default


def _ask_yes_no(prompt: str, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    try:
        ans = input(f"  {prompt} [{hint}]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return default
    if not ans:
        return default
    return ans.startswith("y")


def show_status(st: dict | None = None):
    st = st or setup_manager.readiness_status(probe_ollama=True)
    if _console is not None:
        tbl = Table(title=f"Kesiapan Konfigurasi DIGIDAW ({st['ready_count']}/{st['total_checks']} siap)", border_style="cyan")
        tbl.add_column("Komponen", style="bold")
        tbl.add_column("Status")
        tbl.add_column("Detail")
        for c in st["checks"]:
            badge = "[green]✔ Siap[/green]" if c["ok"] else "[yellow]! Perlu atur[/yellow]"
            tbl.add_row(c["label"], badge, c["detail"])
        gc = st["gcal"]
        tbl.add_row("Google Calendar", "[green]✔ Tersambung[/green]" if gc["connected"] else ("[cyan]○ OAuth siap[/cyan]" if gc["configured"] else "[dim]– Opsional[/dim]"),
                    "Sinkron agenda ke HP" if gc["connected"] else "Belum dihubungkan")
        lamps = st["lamps"]
        tbl.add_row("Lampu Bardi/Tuya", f"[green]✔ {len(lamps)} lampu[/green]" if lamps else "[dim]– Opsional[/dim]",
                    ", ".join(l["name"] for l in lamps) if lamps else "Belum ditambahkan")
        p = st["profile"]
        tbl.add_row("HUD di HP", "[green]✔ Aktif[/green]" if p["MOBILE_HUD"] else "[dim]– Nonaktif[/dim]",
                    f"Port {p['MOBILE_HUD_PORT']} · PIN {'sudah diatur' if p['MOBILE_PIN_SET'] else 'belum diisi'}")
        _console.print(tbl)
    else:
        print(f"\nKesiapan DIGIDAW ({st['ready_count']}/{st['total_checks']} siap):")
        for c in st["checks"]:
            mark = "OK" if c["ok"] else "PERLU ATUR"
            print(f"  [{mark}] {c['label']}: {c['detail']}")
    if st.get("needs_attention"):
        _print("\nYang disarankan untuk dilengkapi:", "bold yellow")
        for note in st["needs_attention"]:
            _print(f"  • {note}", "yellow")


def step_gemini():
    _header("1. Gemini API Key (Otak Online)",
            f"Gratis di {setup_manager.SETUP_LINKS['gemini_apikey']} → 'Create API key'.\n"
            "Disimpan aman di file .env (izin 0600, tidak ikut ter-upload ke GitHub).")
    existing = setup_manager.parse_api_keys(config.GEMINI_API_KEY)
    if existing:
        masked = ", ".join(setup_manager.mask_secret(k) for k in existing)
        _print(f"  Saat ini tersimpan {len(existing)} key: {masked}", "green")
        if _ask_yes_no("Uji API key yang tersimpan sekarang?", default=False):
            res = setup_manager.test_gemini_key()
            _print(f"  → {res['message']}", "green" if res["ok"] else "red")
        action = _ask("Aksi: (Enter = biarkan, g = ganti, t = tambah cadangan, h = hapus)", "")
        action = action.lower()
        if not action:
            return
        if action.startswith("h"):
            setup_manager.save_gemini_keys("", mode="clear")
            _print("  API key dihapus dari .env.", "yellow")
            return
        mode = "append" if action.startswith("t") else "replace"
    else:
        _print("  Belum ada Gemini API key. Tanpa key, fitur pencarian web / layar / AI online tidak aktif.", "yellow")
        mode = "replace"

    while True:
        try:
            raw = getpass.getpass("  Tempel Gemini API key (boleh pisah koma untuk cadangan, Enter = lewati): ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not raw:
            _print("  Dilewati. Bisa diisi kapan saja lewat Control Panel → Setup Cepat.", "dim")
            return
        _print("  Menguji API key ke Google Gemini…", "dim")
        res = setup_manager.test_gemini_key(raw)
        if res["ok"]:
            saved = setup_manager.save_gemini_keys(raw, mode=mode)
            _print(f"  ✔ {res['message']}", "green")
            _print(f"  ✔ Tersimpan aman di {config.ENV_FILE} ({saved['count']} key aktif).", "green")
            return
        _print(f"  ✘ {res['message']}", "red")
        if res.get("kind") == "network":
            if _ask_yes_no("Sedang offline — tetap simpan key ini untuk dipakai saat online?", default=True):
                saved = setup_manager.save_gemini_keys(raw, mode=mode)
                _print(f"  ✔ Tersimpan di {config.ENV_FILE} ({saved['count']} key).", "green")
                return
        if not _ask_yes_no("Coba masukkan key lagi?", default=True):
            return


def step_brain() -> dict:
    _header("2. Otak AI & Model Lokal (Ollama)",
            "Mode gabungan memakai Ollama (lokal, gratis, cepat, offline) + Gemini untuk hal online.")
    ol = setup_manager.ollama_status(timeout=2.0)
    if ol["running"]:
        models = ol["models"]
        _print(f"  ✔ Ollama aktif! Model terpasang: {', '.join(models) if models else '(belum ada model)'}", "green")
    elif ol["installed"]:
        _print("  ! Ollama terpasang tetapi belum menyala (jalankan: sudo systemctl start ollama).", "yellow")
    else:
        _print(f"  – Ollama belum terpasang (opsional). Unduh di {setup_manager.SETUP_LINKS['ollama']}", "dim")

    _print("  Pilihan mode otak: hybrid (gabungan) | gemini (selalu online) | local (utamakan lokal)")
    mode = _ask("Mode otak utama", config.BRAIN_MODE).lower()
    if mode not in ("hybrid", "gemini", "local"):
        mode = config.BRAIN_MODE
    model = config.LOCAL_MODEL
    if mode != "gemini":
        if ol["models"]:
            _print("  Model tersedia: " + ", ".join(ol["models"]), "cyan")
        model = _ask("Nama model lokal Ollama", config.LOCAL_MODEL)
    return {"BRAIN_MODE": mode, "LOCAL_MODEL": model}


def step_profile_voice() -> dict:
    _header("3. Profil, Bahasa & Suara",
            "Atur cara Digidaw menyapa Anda, lokasi cuaca, dan mesin suara.")
    title = _ask("Sapaan untuk Anda (contoh: Tuan, Sir, Bos, Kak)", config.USER_TITLE)
    style = _ask("Gaya bicara (anda = saya/Anda, kamu = aku/kamu)", config.ADDRESS_STYLE).lower()
    if style not in ("anda", "kamu"):
        style = config.ADDRESS_STYLE
    city = _ask("Kota untuk cuaca & peringatan hujan (kosong = otomatis)", config.DEFAULT_CITY)
    _print("  Mesin suara: edge (online neural, natural) | piper (100% lokal/offline, instan)")
    engine = _ask("Mesin suara", config.TTS_ENGINE).lower()
    if engine not in ("edge", "piper", "gtts", "sapi"):
        engine = config.TTS_ENGINE
    voice_id = config.EDGE_VOICE_ID
    if engine == "edge":
        _print("  Pilihan suara Indonesia:")
        for i, (vid, lbl) in enumerate(settings.VOICES_ID, 1):
            mark = " ← sekarang" if vid == config.EDGE_VOICE_ID else ""
            _print(f"    {i}. {lbl}{mark}")
        pick = _ask("Pilih nomor suara (Enter = tetap)", "")
        if pick.isdigit() and 1 <= int(pick) <= len(settings.VOICES_ID):
            voice_id = settings.VOICES_ID[int(pick) - 1][0]
    return {
        "USER_TITLE": title,
        "ADDRESS_STYLE": style,
        "DEFAULT_CITY": city,
        "TTS_ENGINE": engine,
        "EDGE_VOICE_ID": voice_id,
    }


def step_folders_startup() -> dict:
    _header("4. Folder Kerja & Startup",
            "Folder project fokus dipakai untuk 'buka project' & 'cari file'.")
    proj = config.PROJECT_DIR
    while True:
        val = _ask("Folder project fokus (kosong = lewati, '-' = kosongkan)", proj)
        if val == "-":
            proj = ""
            break
        if not val:
            break
        expanded = os.path.expanduser(val)
        if os.path.isdir(expanded):
            proj = expanded
            break
        _print(f"  Folder tidak ditemukan: {expanded}", "yellow")
    autostart = _ask_yes_no("Jalankan Digidaw otomatis saat login?", default=bool(config.START_WITH_WINDOWS))
    standby = _ask_yes_no("Mode siaga senyap saat laptop baru menyala (tunggu 'Digidaw aktif')?", default=bool(config.BOOT_STANDBY))
    return {
        "PROJECT_DIR": proj,
        "START_WITH_WINDOWS": autostart,
        "BOOT_STANDBY": standby,
    }


def step_integrations() -> dict:
    _header("5. Integrasi Opsional (HUD HP, Google Calendar, Lampu Tuya)",
            "Semua bagian di sini opsional dan bisa diatur kapan saja lewat HUD → Control Panel → Setup Cepat.")
    out: dict = {}

    # Mobile HUD
    if _ask_yes_no("Aktifkan HUD di HP (Wi-Fi rumah)?", default=bool(config.MOBILE_HUD)):
        out["MOBILE_HUD"] = True
        if not config.MOBILE_PIN or _ask_yes_no("Ganti PIN masuk HP?", default=False):
            while True:
                pin = _ask("PIN masuk HP (4–12 angka, Enter = lewati)", "")
                if not pin:
                    break
                if pin.isdigit() and 4 <= len(pin) <= 12:
                    out["MOBILE_PIN"] = pin
                    break
                _print("  PIN harus 4–12 angka.", "yellow")
    else:
        out["MOBILE_HUD"] = False

    # Google Calendar
    gc = setup_manager.gcal_status()
    if gc["connected"]:
        _print("  ✔ Google Calendar sudah tersambung.", "green")
    elif _ask_yes_no("Atur Google Calendar sekarang (perlu file client_secret_*.json dari Google Cloud)?", default=False):
        path_str = _ask("Path file client_secret_*.json (Enter = lewati)", "")
        if path_str:
            p = Path(os.path.expanduser(path_str))
            if p.is_file():
                try:
                    res = setup_manager.save_gcal_client_json(p.read_bytes())
                    _print(f"  ✔ {res['message']}", "green")
                except ValueError as e:
                    _print(f"  ✘ {e}", "red")
            else:
                _print(f"  File tidak ditemukan: {p}", "yellow")

    # Tuya lamp
    lamps = setup_manager.list_lamps()
    if lamps:
        _print(f"  ✔ Lampu pintar terdaftar: {', '.join(l['name'] for l in lamps)}", "green")
    if _ask_yes_no("Tambahkan lampu pintar Bardi / Tuya sekarang?", default=False):
        name = _ask("Nama lampu", "lampu kamar")
        dev_id = _ask("Tuya Device ID", "")
        ip = _ask("IP Lokal lampu (kosong = Auto)", "")
        ver = _ask("Versi protokol (3.3 / 3.4 / 3.5)", "3.4")
        try:
            lkey = getpass.getpass("  Local Key Tuya (16 karakter): ").strip()
        except (EOFError, KeyboardInterrupt):
            lkey = ""
        if dev_id and lkey:
            try:
                res = setup_manager.save_lamp({"name": name, "id": dev_id, "ip": ip, "version": ver, "local_key": lkey})
                _print(f"  ✔ {res['message']}", "green")
            except ValueError as e:
                _print(f"  ✘ {e}", "red")
    return out


def run_wizard(first_run: bool = False) -> int:
    _header("Wizard Setup DIGIDAW",
            "Pengaturan cepat langkah demi langkah. Tekan Enter untuk mempertahankan nilai bawaan.")
    show_status()

    collected: dict = {}
    step_gemini()
    collected.update(step_brain())
    collected.update(step_profile_voice())
    collected.update(step_folders_startup())
    if not first_run or _ask_yes_no("\nIngin atur integrasi opsional sekarang (HUD HP / Google Calendar / Lampu)?", default=False):
        collected.update(step_integrations())

    res = setup_manager.apply_quick_setup({"values": collected, "mark_completed": True})
    _print()
    if res["changed"]:
        _print(f"✔ Pengaturan tersimpan: {', '.join(res['changed'])}", "bold green")
    else:
        _print("✔ Setup selesai (tidak ada perubahan nilai).", "green")
    if res["restart"]:
        _print(f"! Perlu restart Digidaw agar berlaku: {', '.join(res['restart'])}", "yellow")
    _print("Tip: kapan saja Anda bisa membuka HUD → Control Panel → Setup Cepat atau jalankan './setup_digidaw.sh --config'.", "dim")
    show_status(res["status"])
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DIGIDAW Setup & Configuration Wizard")
    parser.add_argument("--status", action="store_true", help="Tampilkan ringkasan kesiapan tanpa prompt interaktif")
    parser.add_argument("--first-run", action="store_true", help="Mode ringkas untuk pemasangan pertama kali")
    args = parser.parse_args(argv)
    if args.status:
        show_status()
        return 0
    if not sys.stdin.isatty():
        show_status()
        return 0
    return run_wizard(first_run=args.first_run)


if __name__ == "__main__":
    sys.exit(main())
