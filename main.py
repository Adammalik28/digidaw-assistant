import os
# Settings for Digidaw itself, made before any library starts (programs Digidaw opens don't get them: oscompat.user_env):
# - OMP_NUM_THREADS: OpenMP's extra threads only spin while waiting (measured: Whisper used 1.1 s of CPU per heard
#   phrase on the GPU, 0.09 s with this; on the CPU 1.8 s -> 0.6 s at almost the same speed).
# - RES_OPTIONS: on a lossy network a lost DNS packet made the resolver wait 5 s before asking again (measured: half
#   of the lookups); now it gives up after 1 s and asks the next server. Lookups are cached as well (dnscache.py).
_OWN_ENV = {k: v for k, v in (("OMP_NUM_THREADS", "1"), ("RES_OPTIONS", "timeout:1 attempts:3 rotate"))
            if k not in os.environ}
os.environ.update(_OWN_ENV)
import dnscache
dnscache.install()
import sys
import json
import time
import argparse
import hashlib
import importlib.util
import threading
import subprocess

# ── output: a console when there is one, otherwise (pythonw / desktop shortcut) a log file ──
BASE = os.path.dirname(os.path.abspath(__file__))
# Windows: started with pythonw. Linux: start_digidaw.sh (desktop entry / autostart) sets DIGIDAW_NO_CONSOLE=1.
NO_CONSOLE = sys.stdout is None or sys.stderr is None or os.environ.get("DIGIDAW_NO_CONSOLE") == "1"
if NO_CONSOLE:
    log_dir = os.path.join(os.environ.get("DIGIDAW_RUNTIME_DIR", "").strip() or BASE, "logs")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, "digidaw.log")
    if os.path.exists(log_path) and os.path.getsize(log_path) > 2_000_000:
        os.replace(log_path, log_path + ".old")
    _OWN_ENV["COLUMNS"] = os.environ["COLUMNS"] = "160"     # rich: one line per message, not wrapped at 80
    _log = open(log_path, "a", encoding="utf-8", buffering=1)
    for _path, _mode in ((log_dir, 0o700), (log_path, 0o600)):
        try:
            os.chmod(_path, _mode)                          # what was said and heard: for this user only
        except OSError:
            pass
    import logfile
    sys.stdout = sys.stderr = logfile.TimestampedLog(_log)
else:
    # Configure UTF-8 encoding for standard Windows consoles
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

# a native crash (in a C library) should leave a trace in the log instead of Digidaw silently disappearing
import faulthandler
faulthandler.enable(file=sys.stderr, all_threads=True)

import config
import diag
import events
import storage
import hud_server
import oscompat
oscompat.OWN_ENV.update(_OWN_ENV)
# a coding agent once found GEMINI_API_KEY in its environment, printed it into its log and spent it on its own
# API calls: the keys from .env are Digidaw's alone
oscompat.OWN_ENV.update(config.ENV_FILE_KEYS)


def _parse_args():
    parser = argparse.ArgumentParser(description="DIGIDAW Personal AI Assistant")
    parser.add_argument("--text", action="store_true", help="Text mode only (microphone off)")
    parser.add_argument("--voice", action="store_true", help="Voice + text mode (default)")
    parser.add_argument("--no-hud", action="store_true", help="Do not start the holographic HUD")
    parser.add_argument("--background", action="store_true", help="Start quietly: no greeting, HUD stays closed")
    parser.add_argument("--restarted", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args()


def _single_instance(args) -> bool:
    """If Digidaw already runs, just bring its HUD forward. Returns False when this copy should exit."""
    if args.no_hud:
        return True
    deadline = time.time() + (15 if args.restarted else 0)   # after a restart, wait for the old copy to exit
    while hud_server.running_elsewhere():
        if time.time() > deadline:
            if not args.background:
                hud_server.open_window()
            return False
        time.sleep(0.5)
    return True


ARGS = _parse_args()
if not _single_instance(ARGS):
    sys.exit(0)                      # (the launcher icon, while Digidaw runs: the HUD comes forward, nothing else happens)
print(f"\n===== Digidaw start {time.strftime('%Y-%m-%d %H:%M:%S')} =====")
_prev_crash = diag.mark_boot()
if _prev_crash:
    print(f"[kesehatan] crash sesi sebelumnya terdeteksi: {_prev_crash.get('summary', '')}")

from rich.console import Console
from rich.panel import Panel
from rich.text import Text
from rich.table import Table

def _wait_for_audio(limit: float = 25.0):
    """Right after login PipeWire's PulseAudio service may not be up yet: pygame would then start without sound
    (or hang). Wait for it a little."""
    import shutil
    import subprocess
    if not shutil.which("pactl"):
        return
    deadline = time.time() + limit
    while time.time() < deadline:
        try:
            if subprocess.run(["pactl", "info"], capture_output=True, timeout=2).returncode == 0:
                return
        except (OSError, subprocess.TimeoutExpired):
            pass
        time.sleep(0.5)
    print("[audio] server suara belum siap; Digidaw tetap berjalan")


_wait_for_audio()
try:
    import settings as _settings
    _settings.ensure_keep_apps()        # restarting Digidaw must never close the apps it opened
    _settings.install_service()         # digidaw.service: systemd brings Digidaw back after a crash or a hang
except Exception:
    pass
import tts
# `import tts` started pygame/SDL, which swallows SIGTERM. Until main() installs the real handler,
# a stop request during start-up must still end the process, even while it is stuck inside C code
# (an audio device that doesn't answer): the kernel's default action does that, a Python handler can't.
import signal
signal.signal(signal.SIGTERM, signal.SIG_DFL)
signal.signal(signal.SIGHUP, signal.SIG_DFL)
import stt
import brain
import llm
import memory
import media
import monitor
import notifications
import hotkeys
import ai_skills
import system_control
import project_builder
import security_scan
import screen_context
import generator
import alarms
import sysadmin
import web_agent
import morning_report
import agenda
import antigravity_analysis
import presence
import smarthome
import home_auto
import watchers
import daily
import weather
from core import DigidawCore, FILLERS

console = Console()

# Clean ASCII banner that works safely in all Windows codepages
BANNER = r"""
  ____  ___ ____ ___ ____    _    __        __
 |  _ \|_ _/ ___|_ _|  _ \  / \   \ \      / /
 | | | || | |  _ | || | | |/ _ \   \ \ /\ / /
 | |_| || | |_| || || |_| / ___ \   \ V  V /
 |____/|___\____|___|____/_/   \_\   \_/\_/
        SYSTEM INITIALIZATION COMPLETE
"""

# module -> pip package, checked at startup so missing libraries show up immediately
DEPENDENCIES = {
    "PIL": "Pillow", "pyperclip": "pyperclip", "edge_tts": "edge-tts", "gtts": "gTTS", "websockets": "websockets",
    "google.genai": "google-genai", "webrtcvad": "webrtcvad-wheels",
}
SETUP_SCRIPT = "setup_digidaw.sh"
# Arch Linux desktop tools Digidaw drives (pacman package names)
LINUX_TOOLS = {"hyprctl": "hyprland", "wpctl": "wireplumber", "pactl": "libpulse", "playerctl": "playerctl",
               "wl-copy": "wl-clipboard", "grim": "grim", "xdg-open": "xdg-utils", "notify-send": "libnotify",
               "brightnessctl": "brightnessctl", "gio": "glib2"}


def missing_tools() -> list[str]:
    import shutil
    return sorted({package for tool, package in LINUX_TOOLS.items() if not shutil.which(tool)})


def missing_dependencies() -> list[str]:
    missing = []
    for module, package in DEPENDENCIES.items():
        try:
            if importlib.util.find_spec(module) is None:
                missing.append(package)
        except (ImportError, ValueError):
            missing.append(package)
    return missing


def print_dashboard(voice_enabled: bool, hud_ok: bool, hotkey_ok: bool, missing: list[str]):
    if not NO_CONSOLE:
        console.clear()
    console.print(Panel(Text(BANNER, style="bold cyan"),
                        subtitle="[bold yellow]DIGIDAW SYSTEMS[/bold yellow]", border_style="cyan"))

    table = Table(show_header=True, header_style="bold magenta", border_style="dim")
    table.add_column("Subsystem", style="cyan", width=26)
    table.add_column("Status", width=58)

    voice_desc = {"edge": f"Online — Edge Neural ({config.EDGE_VOICE_ID.split('-')[2].removesuffix('Neural')} / "
                          f"{config.EDGE_VOICE_EN.split('-')[2].removesuffix('Neural')})",
                  "piper": "Offline — Piper Neural (100% Lokal ID/EN)",
                  "gtts": "Online — Google TTS",
                  "sapi": "Offline — espeak-ng",
                  "espeak": "Offline — espeak-ng"}.get(config.TTS_ENGINE, config.TTS_ENGINE)
    table.add_row("Voice Synthesis (TTS)", f"[green]{voice_desc}[/green]")

    if voice_enabled:
        wake = "wake word \"Digidaw\"" if config.REQUIRE_WAKE_WORD else "selalu mendengar"
        detector = "WebRTC VAD" if stt.stt_engine.mode == "vad" else "energy"
        table.add_row("Speech Recognition (STT)",
                      f"[green]Online ({stt.stt_engine.device_name[:22]}) · {detector} · {wake}[/green]")
    elif events.state.get("text_mode"):
        table.add_row("Speech Recognition (STT)", "[yellow]Dimatikan (mode teks)[/yellow]")
    else:
        table.add_row("Speech Recognition (STT)", "[yellow]Unavailable (Using Text Fallback)[/yellow]")

    if hotkey_ok:
        table.add_row("Hotkeys", f"[green]{config.PUSH_TO_TALK_HOTKEY.upper()} bicara · "
                                 f"{config.SHOW_HUD_HOTKEY.upper()} HUD · "
                                 f"{config.GESTURE_HOTKEY.upper()} gestur[/green]")
    else:
        table.add_row("Hotkeys", "[yellow]Tidak aktif (butuh Hyprland)[/yellow]")
    table.add_row("System Automation", f"[green]Full Access ({len(brain.TOOLS)} skills)[/green]")
    exe = "firefox (BiDi)" if media._firefox() else media.browser_exe()
    table.add_row("Media Engine", f"[green]YouTube autoplay via {os.path.basename(exe)} + MPRIS (playerctl)[/green]"
                  if exe else "[yellow]Chrome/Edge/Brave tidak ditemukan (YouTube dibuka biasa)[/yellow]")
    gemini_status = ("[green]Connected (Agent Mode · vision · web search)[/green]" if config.GEMINI_API_KEY
                     else "[yellow]Awaiting Key (Local Mode Active)[/yellow]")
    table.add_row("Neural Core (Gemini AI)", gemini_status)
    import local_llm
    if config.BRAIN_MODE != "gemini":
        local_llm.warm_up(brain._local_system_prompt(offline=False), [lambda: brain._local_talk("halo", False),
                                                                     lambda: brain.local_router.pick("halo")])
        table.add_row("Local Brain (Ollama)", f"[green]{config.LOCAL_MODEL} · mode {config.BRAIN_MODE}[/green]"
                      if local_llm.available(refresh=True)
                      else f"[yellow]Tidak aktif: {local_llm.status_reason()} (semua lewat Gemini)[/yellow]")
    if config.HUD_ENABLED:
        table.add_row("Holographic HUD", f"[green]{hud_server.url()}[/green]" if hud_ok
                      else f"[yellow]Port {config.HUD_PORT} sedang dipakai[/yellow]")
    table.add_row("Conversation Mode", f"[green]Mendengar {config.FOLLOWUP_SECONDS} detik setelah menjawab[/green]"
                  if config.CONVERSATION_MODE else "[dim]Nonaktif[/dim]")
    table.add_row("Project Folder", f"[green]{config.PROJECT_DIR}[/green]" if config.PROJECT_DIR
                  else "[dim]Belum diatur (Control Panel)[/dim]")
    table.add_row("Long-term Memory", f"[green]{len(memory.all_facts())} fakta tersimpan[/green]")
    table.add_row("Dependencies", f"[red]Belum terinstall: {', '.join(missing)} — jalankan {SETUP_SCRIPT}[/red]"
                  if missing else "[green]Lengkap[/green]")
    tools = missing_tools()
    if tools:
        table.add_row("Linux tools", f"[yellow]Belum ada: sudo pacman -S {' '.join(tools)}[/yellow]")
    console.print(table)
    console.print()


AI_CHECK_HOURS = 6              # Digidaw restarted 14 times one evening, each check a request or more of a small daily quota
AI_CHECK_FILE = config.LOG_DIR / "ai_check.json"


def _key_id() -> str:
    return hashlib.sha256(config.GEMINI_API_KEY.encode()).hexdigest()[:12]


def _ai_checked_lately() -> str:
    """The model that answered the check a little while ago, with this key and these tools; "" = check now."""
    try:
        state = json.loads(AI_CHECK_FILE.read_text(encoding="utf-8"))
        fresh = time.time() - state["at"] < AI_CHECK_HOURS * 3600 and state["key"] == _key_id() and state["tools"] == len(brain.TOOL_MAP)
        return state["model"] if fresh and state["model"] in llm.candidates() and not brain.DROPPED_TOOLS else ""
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def _remember_ai_check(model: str):
    try:
        AI_CHECK_FILE.write_text(json.dumps({"at": time.time(), "model": model, "key": _key_id(), "tools": len(brain.TOOL_MAP)}), encoding="utf-8")
    except OSError:
        pass


def _startup_ai_check(core):
    """Right after start: does the AI really work with every tool? Wait for the network first (the PC may
    have just booted). Problems are announced once; a working AI only shows on the HUD indicator."""
    import local_stt
    for _ in range(24):
        if local_stt.internet_ok():
            break
        time.sleep(5)
    else:
        return                       # still offline: the connectivity notice covers it; checked again when online
    checked = _ai_checked_lately()
    if checked:
        llm.mark_ok(checked)         # (a real command finds out if it changed, and says why)
        console.print(f"[dim]   AI dianggap siap: {checked} (dicek belum lama ini)[/dim]")
        return
    result = brain.self_check()
    if result["ok"]:
        _remember_ai_check(result["model"])
    if result["dropped"]:
        core.announce(f"Perhatian, {config.USER_TITLE}: {len(result['dropped'])} fitur AI saya nonaktifkan karena error "
                      f"({', '.join(result['dropped'][:3])}). Detailnya di log.", "warning")
    if result["ok"]:
        console.print(f"[dim]   AI siap: {result['model']} ({result['ms']} ms)[/dim]")
    elif result["kind"] in ("busy", "quota"):
        # Google busy / a full minute: it passes by itself and the local brain still answers, so no spoken warning
        # at every start (the HUD's AI indicator shows it, and a real command explains it if it still fails)
        console.print(f"[dim]   AI sementara tidak tersedia: {result['reason']} (tidak diumumkan)[/dim]")
    else:
        core.announce(f"Peringatan, {config.USER_TITLE}: AI tidak bisa dipakai, {result['reason']}. "
                      f"Perintah dasar tetap jalan.", "warning")


def _first_start_today() -> bool:
    """True once per day (remembered in logs/startup_state.json)."""
    import datetime
    state_file = config.LOG_DIR / "startup_state.json"
    today = datetime.date.today().isoformat()
    try:
        last = json.loads(state_file.read_text(encoding="utf-8")).get("last_briefing")
    except (OSError, ValueError):
        last = None
    if last == today:
        return False
    try:
        config.LOG_DIR.mkdir(exist_ok=True)
        storage.save_json(state_file, {"last_briefing": today}, mode=storage.PRIVATE)
    except OSError:
        pass
    return True


def _speak_startup_briefing():
    """Right after Windows starts the network may not be up yet: wait for it (up to a minute) so the
    weather is there and the neural voice works."""
    import local_stt
    for _ in range(30):
        if local_stt.internet_ok():
            break
        time.sleep(2)
    text = ai_skills.startup_briefing()
    console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {text}")
    events.emit("digidaw", text=text)
    tts.speak(text)


_later_seq = 0


def _later(seconds: float, fn):
    """Run fn once after a while via the central monotonic scheduler."""
    global _later_seq
    _later_seq += 1
    import scheduler
    scheduler.once(f"later-{_later_seq}", seconds, fn, async_io=True)


def _systemd_unit(cgroup: str | None = None) -> str:
    """Digidaw's OWN systemd user unit (autostart via uwsm: app-digidaw@autostart.service), or "".
    Only a unit named after Digidaw counts: started from the app menu Digidaw runs inside the compositor's unit
    (wayland-wm@hyprland.desktop.service), and restarting THAT logged the user out of the whole desktop."""
    if cgroup is None:
        if not os.environ.get("INVOCATION_ID"):
            return ""
        try:
            with open("/proc/self/cgroup", encoding="utf-8") as f:
                cgroup = f.read()
        except OSError:
            return ""
    unit = next((p for p in reversed(cgroup.strip().split("/")) if p.endswith(".service")), "")
    return unit if "digidaw" in unit.lower() else ""


def _relaunch():
    """Start a fresh copy of Digidaw (used by "Restart" in the Control Panel)."""
    exe = sys.executable
    args = [a for a in sys.argv[1:] if a not in ("--restarted", "--background")] + ["--restarted"]
    # (the new copy sets its own OMP_NUM_THREADS / RES_OPTIONS again: inherited, it would take them for the user's
    # own and pass them on to every program it opens)
    unit = _systemd_unit()
    if unit:                # started by systemd (autostart): --no-block exits immediately so systemctl is never left in the cgroup
        subprocess.Popen(["systemctl", "--user", "--no-block", "restart", unit], **oscompat.detached())
        return
    import shlex
    import linux_desktop
    command = shlex.join([exe, os.path.join(BASE, "main.py"), *args])
    argv = None if NO_CONSOLE else linux_desktop.terminal_argv(BASE, command, "DIGIDAW Console")
    if argv:                                  # console mode: the new copy gets its own terminal window
        subprocess.Popen(argv, cwd=BASE, **oscompat.detached())
    else:
        subprocess.Popen([exe, os.path.join(BASE, "main.py"), *args], cwd=BASE,
                         **{**oscompat.detached(), "env": dict(oscompat.user_env(), DIGIDAW_NO_CONSOLE="1")})


def main(args=ARGS):
    dnscache.warm()         # the hosts every command needs (speech, voice, AI) looked up before the first one
    events.state["text_mode"] = bool(args.text)
    if not args.text and not stt.stt_engine.prepare_microphone():
        # Right after login, PipeWire / WirePlumber may still be exposing the sound card for a few seconds:
        # retry briefly so Digidaw never boots into microphone-off mode permanently.
        for _ in range(12):
            time.sleep(0.5)
            if stt.stt_engine.prepare_microphone():
                break
    voice_enabled = not args.text and stt.is_mic_working()
    media.start_monitor()   # keeps the "what's playing" snapshot fresh without ever blocking
    core = DigidawCore(voice_enabled)
    system_control.ANNOUNCE = core.announce
    project_builder.ANNOUNCE = core.announce
    project_builder.BRIEF_HOOK = core.start_brief
    security_scan.ANNOUNCE = core.announce
    generator.ANNOUNCE = core.announce
    _later(15, generator.recover)       # a job cut off by the restart: said, not waited for forever
    alarms.ANNOUNCE = core.announce
    web_agent.ANNOUNCE = core.announce
    morning_report.start()
    sysadmin.ANNOUNCE = core.announce
    agenda.ANNOUNCE = core.announce
    antigravity_analysis.ANNOUNCE = core.announce
    notifications.ANNOUNCE = core.announce
    weather.ANNOUNCE = core.announce
    presence.on_return(core.welcome_back)
    presence.on_return(__import__("local_llm").on_user_return)
    alarms.start()
    sysadmin.start()
    agenda.start()
    presence.start()            # away / back: news waits for the user, then a welcome back
    weather.start()             # a warning shortly before rain
    smarthome.start()           # lamps: a connection kept open, so commands are instant
    home_auto.ANNOUNCE = core.announce
    smarthome.ANNOUNCE = core.announce
    import screen_agent
    screen_agent.ANNOUNCE = core.announce
    import fast_click
    _later(8, fast_click.prewarm)       # warm local RapidOCR ONNX models in background so first button click is instant
    home_auto.start()           # the lamp follows the sun and the user
    watchers.ANNOUNCE = core.announce
    watchers.start()            # "kabari saya kalau …"
    daily.ANNOUNCE = core.announce
    media.restore_left_ducked()
    daily.start()               # screen time + the evening recap
    import metrics
    metrics.start()             # how well Digidaw hears and answers, per day ("laporan kinerja")
    security_scan.start_background()
    screen_context.start()
    if voice_enabled and (config.STT_PRIVACY_MODE or config.OFFLINE_STT):
        import local_stt
        threading.Thread(target=local_stt.ensure_models, daemon=True, name="whisper-models").start()
    threading.Thread(target=system_control._start_apps, daemon=True, name="start-apps").start()   # warm the app list
    if config.DUCK_MEDIA:
        tts.set_hooks(before=media.duck, after=media.unduck)
    # pygame/SDL replaces the SIGTERM handler with its own (it only queues a quit event nobody reads), so
    # Digidaw would ignore `kill`, log-out and `uwsm stop`. Stop the same way as Ctrl+C instead.
    import signal

    def _terminate(signum, frame):
        if core.shutdown.is_set():
            return              # already stopping: a second signal must not break off the clean-up half-way
        core.shutdown.set()
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _terminate)
    signal.signal(signal.SIGHUP, _terminate)
    core.start()
    import sleep_assistant
    sleep_assistant.restore()
    if not core.restore_pause() and args.background and getattr(config, "BOOT_STANDBY", True):
        core.enter_boot_standby_if_fresh_boot()
    import service
    threading.Thread(target=service.heartbeat, args=(core.alive,), daemon=True, name="systemd-heartbeat").start()

    hud_ok = False
    if config.HUD_ENABLED and not args.no_hud:
        hud_ok = hud_server.start(core.submit, core.handle_action)
        import mobile_server
        if mobile_server.start():
            console.print(f"[dim]   HUD HP: {mobile_server.url()} (masuk dengan PIN)[/dim]")
        if hud_ok and config.HUD_AUTO_OPEN and not args.background:
            hud_server.open_window()
    hotkey_ok = False
    if voice_enabled:
        hotkey_ok = hotkeys.start(core.push_to_talk, config.PUSH_TO_TALK_HOTKEY)
    if hud_ok:
        hotkeys.start(hud_server.open_window, config.SHOW_HUD_HOTKEY)
    import gesture_mouse
    gesture_mouse.set_announce(core.announce)
    if getattr(config, "GESTURE_HOTKEY", ""):
        def _toggle_gesture_hotkey():
            msg = gesture_mouse.toggle()
            core.announce(msg, "info", push=False)
        hotkeys.start(_toggle_gesture_hotkey, config.GESTURE_HOTKEY)
    # Esc-to-talk is handled by the HUD page itself (only while the HUD window is focused)
    monitor.start(core.announce)
    import self_health
    self_health.start(core.announce)
    from digidaw import resilience
    resilience.start()
    notifications.start()
    import agent_monitor
    import automations
    agent_monitor.start(core.announce)
    automations.start(core.announce)

    print_dashboard(voice_enabled, hud_ok, hotkey_ok, missing := missing_dependencies())
    if missing:
        events.emit("alert", level="warning",
                    text=f"Modul belum terinstall: {', '.join(missing)}. Jalankan {SETUP_SCRIPT}.")

    if not args.text and not voice_enabled:
        console.print("[bold yellow][!] Mikrofon tidak terdeteksi.[/bold yellow]")
        console.print("[dim]Periksa input default di pavucontrol / `wpctl status` (PipeWire), dan pastikan "
                      "mikrofon tidak di-mute.[/dim]")

    tts.preload(FILLERS + [f"Media di-pause, {config.USER_TITLE}.", f"Melanjutkan pemutaran, {config.USER_TITLE}.",
                           f"Lagu berikutnya, {config.USER_TITLE}.", f"Lagu sebelumnya, {config.USER_TITLE}.",
                           f"Sama-sama, {config.USER_TITLE}.", f"Mengunci komputer sekarang, {config.USER_TITLE}."])

    threading.Thread(target=_startup_ai_check, args=(core,), daemon=True, name="ai-startup-check").start()
    # frequent replies (favourite apps, workspaces, volume...) get their voice cached so they play instantly
    import persona
    persona.is_cached = tts.is_cached
    persona.prepare_voice = tts.prepare_wordings     # the next wording of a reply, recorded after it is said
    _later(20, lambda: tts.warm_cache(persona.warm_phrases()))
    tts.preload_fallback()          # the local fallback voice ready before it is ever needed
    # the day's summary now comes with the first "Digidaw" (core._morning_briefing), not at boot
    if not args.background and not args.restarted:
        greeting = f"{ai_skills.greeting()}, {config.USER_TITLE}. Digidaw online."
        if voice_enabled:
            greeting += " Panggil saya kapan saja." if config.REQUIRE_WAKE_WORD else " Saya mendengarkan."
        console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {greeting}")
        events.emit("digidaw", text=greeting)
        tts.speak(greeting)
    # (started as the service, which is how it comes on with the laptop: otherwise the greeting above was already said)
    _later(1, lambda: core.greet_after_boot(speak=bool(args.background), open_hud=bool(args.background and hud_ok)))

    try:
        if voice_enabled:
            if not NO_CONSOLE:
                console.print(f"\n[bold green]● Mendengarkan — ucapkan \"Digidaw\" lalu perintah Anda, tekan "
                              f"{config.PUSH_TO_TALK_HOTKEY.upper()}, atau ketik perintah lalu Enter.[/bold green]\n")
                threading.Thread(target=core.console_loop, kwargs={"prompt": False}, daemon=True).start()
            core.voice_loop()
        elif NO_CONSOLE:
            # the HUD is the keyboard now. Wait in short steps: a stop signal (SIGTERM) can land on any thread, and
            # Python runs its handler only when the main thread runs; an endless wait made stopping take ~45 s
            while not core.shutdown.wait(0.5):
                pass
        else:
            core.console_loop()
    except KeyboardInterrupt:
        console.print("\n[bold red]Deactivating DIGIDAW...[/bold red]")
    finally:
        core.shutdown.set()
        media.unduck(force=True)
        hotkeys.stop()
        try:
            import gesture_mouse
            gesture_mouse.stop()
        except Exception:
            pass
        daily.save()            # today's screen time so far
        import metrics
        metrics.save()
        try:
            import voiceprint
            voiceprint.flush()
            import llm
            llm.save_usage()
        except Exception:
            pass
        try:
            diag.mark_clean_shutdown()
        except Exception:
            pass
        storage.close_db()      # os._exit(0) below skips atexit: checkpoint & truncate digidaw.db-wal explicitly
        import aec
        aec.stop()              # the echo-cancel devices go away with Digidaw
        if core.restart_requested:
            _relaunch()
        time.sleep(0.3)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass            # stopped (Ctrl+C / SIGTERM): still leave right away below, never wait for helper threads
    except Exception as e:
        import traceback
        traceback.print_exc()
        try:
            diag.record("process.fatal", f"Digidaw berhenti karena galat fatal: {type(e).__name__}", error=e, severity="critical", subsystem="core")
            diag.flush()
        except Exception:
            pass
        if NO_CONSOLE:
            oscompat.notify_error("Digidaw", f"Digidaw berhenti karena error:\n\n{e}\n\nDetail ada di logs/digidaw.log")
        raise
    os._exit(0)   # don't wait for background threads (mic, HUD) — they are daemons anyway
