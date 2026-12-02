"""
Arch Linux / Wayland OS helpers for Digidaw (systemd scope isolation, CPU affinity restoration,
freedesktop launchers, process tree termination, screen capture, and desktop notifications).
"""
import os
import shutil
import subprocess
import threading
import webbrowser as _webbrowser
from pathlib import Path

_ORIG_WEBBROWSER_OPEN = _webbrowser.open

IS_LINUX = True

# environment variables meant for Digidaw itself (start_digidaw.sh; main.py adds the ones it set)
OWN_ENV = {"DIGIDAW_NO_CONSOLE"}


def user_env() -> dict:
    """The environment for a program Digidaw opens for the user (apps, terminals, coding agents): without Digidaw's
    own settings. OMP_NUM_THREADS=1 would make their number crunching (numpy, PyTorch, builds) use one core."""
    return {k: v for k, v in os.environ.items() if k not in OWN_ENV}


def detached() -> dict:
    """Popen keyword arguments for a program that must outlive Digidaw and never block it."""
    return {"start_new_session": True, "close_fds": True, "env": user_env(),
            "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}


def in_service_cgroup() -> bool:
    """True when Digidaw itself runs inside a systemd user/system .service unit (not an interactive shell or test)."""
    if not os.environ.get("INVOCATION_ID"):
        return False
    try:
        return ".service" in Path("/proc/self/cgroup").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def all_cpus_cmd(args: list[str]) -> list[str]:
    """Digidaw itself runs on the laptop's cooler cores (CPUAffinity in the digidaw.service drop-in: its second-long bursts took one fast core to
    90 degrees and the fan up, 11 Nov). What it opens for the user (Firefox, WhatsApp, a terminal) gets every core back."""
    if not args or args[0] == "taskset":
        return list(args)
    try:
        every = os.cpu_count() or 0
        if len(os.sched_getaffinity(0)) >= every or not shutil.which("taskset"):
            return list(args)
    except (AttributeError, OSError):
        return list(args)
    return ["taskset", "-c", f"0-{every - 1}", *args]


def scope_cmd(args: list[str], force: bool = False) -> list[str]:
    """Run a user GUI app in its own systemd .scope so restarting digidaw.service doesn't warn on or kill it."""
    if not args or args[0] == "systemd-run" or not shutil.which("systemd-run"):
        return list(args)
    if force or in_service_cgroup():
        return ["systemd-run", "--user", "--scope", "--collect", "--quiet", "--", *all_cpus_cmd(args)]
    return all_cpus_cmd(args)


def _reap_async(proc) -> None:
    """Reap a short-lived launcher (gio) so it exits cleanly without lingering as a child/zombie."""
    if proc is not None and hasattr(proc, "wait"):
        threading.Thread(target=proc.wait, daemon=True, name="oscompat-reap").start()


def open_path(path) -> None:
    """Open a file, folder or URL with its default application."""
    target = str(path)
    import linux_desktop
    if linux_desktop.is_image_path(target):
        linux_desktop.open_image(target)
        return
    if shutil.which("gio"):
        _reap_async(subprocess.Popen(scope_cmd(["gio", "open", target]), **detached()))
        return
    subprocess.Popen(scope_cmd(["xdg-open", target]), **detached())


def open_url(url: str) -> None:
    """Open a URL in the user's default browser, outside digidaw.service's cgroup."""
    if _webbrowser.open is not _ORIG_WEBBROWSER_OPEN:
        _webbrowser.open(str(url))
        return
    if shutil.which("gio"):
        # gio open double-forks the .desktop browser and exits immediately (unlike xdg-open, which hangs in do_wait)
        _reap_async(subprocess.Popen(scope_cmd(["gio", "open", str(url)]), **detached()))
        return
    if shutil.which("xdg-open"):
        subprocess.Popen(scope_cmd(["xdg-open", str(url)]), **detached())
        return
    _webbrowser.open(str(url))


def open_folder(path) -> None:
    """Show a folder in the file manager."""
    import linux_desktop
    linux_desktop.open_in_file_manager(str(path))


def reveal(path) -> None:
    """Show a file selected in its folder."""
    import linux_desktop
    linux_desktop.reveal_in_file_manager(str(path))


def open_text_file(path) -> None:
    """Open a text file in the default text editor."""
    import linux_desktop
    linux_desktop.open_text_editor(str(path))


TEXT_EDITOR_NAME = "editor teks"
FILE_MANAGER_NAME = "file manager"
TRASH_NAME = "Tempat Sampah"


def kill_tree(pid: int) -> None:
    """Stop a process and everything it started (a coding agent, a project's terminal)."""
    import psutil
    try:
        parent = psutil.Process(pid)
        procs = parent.children(recursive=True) + [parent]
    except psutil.Error:
        return
    for p in procs:
        try:
            p.kill()
        except psutil.Error:
            pass


def beep(tones: list[tuple[int, int]]) -> None:
    """Play short tones [(frequency Hz, duration ms), ...] (blocking)."""
    import linux_desktop
    linux_desktop.play_tones(tones)


def grab_screen():
    """Screenshot of all monitors as a PIL image."""
    import linux_desktop
    return linux_desktop.grab_screen()


def system_disk() -> str:
    """Root of the system drive (for free-space checks)."""
    return "/"


SYSTEM_DISK_NAME = "disk sistem"


def notify_error(title: str, text: str) -> None:
    """Show a desktop notification when Digidaw runs without a console."""
    try:
        subprocess.run(["notify-send", "-u", "critical", "-a", title, title, text], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        print(f"[{title}] {text}")


def app_data_dir() -> Path:
    """Where user data that shouldn't live in the repo goes (XDG data home)."""
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "digidaw"
