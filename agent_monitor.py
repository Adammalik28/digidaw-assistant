"""
Terminal AI Coding Agent & Long-Running Build Companion for Digidaw.

Observes CLI coding agents (Antigravity / agy, Claude Code, Gemini CLI, Codex, Aider, OpenCode, Goose)
and long-running developer builds running inside terminal windows (kitty, alacritty, foot, wezterm, tmux).

Key behaviors:
- Zero-config process-tree + CPU/child-tool activity detection mapped to Hyprland workspaces & project CWDs.
- Smart focus awareness: stays quiet when the user is actively looking at that exact terminal window; speaks up
  (and offers 1-word "ya" workspace jump, or sends Web Push to the phone when away) when an agent finishes on
  another workspace or while the user is away from the desk.
- Strictly obeys boot_dormant, silent mode (is_paused), and sleep_assistant.quiet_now().
- Developer companion skills: agent_status, focus_agent, agent_changes (spoken git diff summary),
  send_to_agent (safe voice/mobile bridge to an agent terminal), and open_last_coding_project.
"""
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import psutil

import config
import diag
import events
import oscompat
import storage

T = config.USER_TITLE
ANNOUNCE = None

PROJECTS_HISTORY_FILE = config.STATE_DIR / "data" / "last_projects.json"
_REAL_PROJECTS_FILE = PROJECTS_HISTORY_FILE

CHECK_INTERVAL = 2.5
MIN_WORK_ANNOUNCE_SECONDS = 12.0   # short <12s quick Q&A turns don't trigger proactive chatter
QUIET_SETTLE_SECONDS = 5.0         # 5s of 0 tool-children & <1.5% CPU confirms the turn truly finished
WORK_CONFIRM_POLLS = 2             # require 2 consecutive active polls before heuristic idle -> working transition
IDLE_REANNOUNCE_COOLDOWN = 300.0   # suppress repeat heuristic 'done' chatter on untouched terminals with 0 new file edits
LONG_BUILD_MIN_SECONDS = 35.0      # non-agent builds (cargo, npm build, pytest, yay...) announced after >=35s
ANNOUNCE_COOLDOWN = 20.0

TERMINAL_CLASSES = frozenset({
    "kitty", "alacritty", "foot", "wezterm", "org.wezfurlong.wezterm", "konsole",
    "org.gnome.terminal", "gnome-terminal-server", "xfce4-terminal", "tilix", "ghostty", " Rio",
})
TERMINAL_PROCS = frozenset({
    "kitty", "alacritty", "foot", "wezterm-gui", "konsole", "gnome-terminal-server",
    "xfce4-terminal", "tilix", "ghostty", "tmux", "tmux: server",
})

# Ordered matchers: (slug, spoken_brand, binary/cmdline regex)
AGENT_SPECS = [
    ("antigravity", "Antigravity", re.compile(r"(?:^|/)(?:agy|antigravity)(?:\s|$)", re.I)),
    ("claude", "Claude Code", re.compile(r"(?:^|/)(?:claude|claude-code)(?:\s|$)", re.I)),
    ("gemini", "Gemini CLI", re.compile(r"(?:^|/)gemini(?:\s|$)", re.I)),
    ("codex", "Codex", re.compile(r"(?:^|/)codex(?:\s|$)", re.I)),
    ("aider", "Aider", re.compile(r"(?:^|/)aider(?:\s|$)", re.I)),
    ("opencode", "OpenCode", re.compile(r"(?:^|/)opencode(?:\s|$)", re.I)),
    ("goose", "Goose", re.compile(r"(?:^|/)goose(?:\s|$)", re.I)),
]

AGENT_BINARIES = {
    "agy": ("antigravity", "Antigravity"),
    "antigravity": ("antigravity", "Antigravity"),
    "claude": ("claude", "Claude Code"),
    "claude-code": ("claude", "Claude Code"),
    "gemini": ("gemini", "Gemini CLI"),
    "codex": ("codex", "Codex"),
    "aider": ("aider", "Aider"),
    "opencode": ("opencode", "OpenCode"),
    "goose": ("goose", "Goose"),
}

SCRIPT_LAUNCHERS = frozenset({
    "node", "nodejs", "bun", "deno", "python", "python3", "npx", "uvx",
})

SCRIPT_PACKAGE_SPECS = [
    ("antigravity", "Antigravity", re.compile(r"(?:^|/|@)(?:agy|antigravity)(?:[/.@-]|$)", re.I)),
    ("claude", "Claude Code", re.compile(r"(?:^|/|@)(?:claude-code|anthropic-ai/claude)", re.I)),
    ("gemini", "Gemini CLI", re.compile(r"(?:^|/|@)(?:gemini-cli|google/gemini-cli)", re.I)),
    ("codex", "Codex", re.compile(r"(?:^|/|@)(?:openai/codex|codex-cli)", re.I)),
    ("aider", "Aider", re.compile(r"(?:^|/)(?:aider|aider-chat)(?:[/.@-]|$)", re.I)),
    ("opencode", "OpenCode", re.compile(r"(?:^|/|@)opencode(?:[/.@-]|$)", re.I)),
    ("goose", "Goose", re.compile(r"(?:^|/)goose(?:[/.@-]|$)", re.I)),
]

AGENT_ALIASES = {
    "antigravity": "antigravity", "anti gravity": "antigravity", "antifravity": "antigravity", "agy": "antigravity",
    "claude": "claude", "claude code": "claude", "cloud code": "claude", "klod": "claude",
    "gemini": "gemini", "gemini cli": "gemini",
    "codex": "codex", "kodeks": "codex",
    "aider": "aider", "opencode": "opencode", "open code": "opencode", "goose": "goose",
}

# Background daemons spawned by agents that stay alive while idle (not counted as active per-step tool calls)
IDLE_DAEMON_NAMES = frozenset({
    "language_server", "antigravity-ls", "node", "esbuild", "tsserver", "pyright", "ruff", "rust-analyzer", "gopls",
    "mcp-server", "npx", "uvx",
})
ACTIVE_TOOL_NAMES = frozenset({
    "bash", "sh", "zsh", "fish", "python", "python3", "pytest", "npm", "pnpm", "yarn", "bun", "cargo", "rustc",
    "go", "make", "cmake", "ninja", "gcc", "clang", "git", "rg", "grep", "find", "curl", "docker", "kubectl",
})
BUILD_TOOL_NAMES = frozenset({
    "pytest", "npm", "pnpm", "yarn", "bun", "cargo", "rustc", "go", "make", "cmake", "ninja",
    "gcc", "clang", "docker", "kubectl",
})
LONG_BUILD_CMDS = {
    "cargo": "Cargo build", "pytest": "Pytest", "npm": "NPM", "pnpm": "PNPM", "yarn": "Yarn", "bun": "Bun",
    "gradle": "Gradle", "mvn": "Maven", "docker": "Docker", "yay": "Update AUR", "paru": "Update AUR",
    "pacman": "Pacman", "ffmpeg": "FFmpeg", "make": "Build Make", "ninja": "Build Ninja",
}

_lock = threading.RLock()
_sessions: dict[str, dict] = {}      # key (str pid or ext:slug:proj) -> session dict
_builds: dict[int, dict] = {}        # pid -> long-running build dict
_build_last_announced: dict[tuple[str, str], float] = {}   # (label, project.lower()) -> last announce ts
LONG_BUILD_COOLDOWN_SECONDS = 90.0   # suppress repetitive child-build announcements for the same (label, project)
_cpu_prev: dict[int, tuple[float, float]] = {}        # pid -> (cpu_time_sum, wall_ts)
_child_cpu_prev: dict[int, tuple[float, float]] = {}  # child pid -> (cpu_time, wall_ts)
_done_hooks: list = []               # fn(session_dict) called whenever an agent finishes a task
_started = False
_last_announce_at = 0.0
_pending_approval: dict = {}         # latest agent session awaiting confirmation/reply


def _under_test() -> bool:
    return PROJECTS_HISTORY_FILE == _REAL_PROJECTS_FILE and os.environ.get("SDL_AUDIODRIVER") == "dummy"


def on_done(fn):
    """Register callback fn(session_dict) invoked when an agent finishes a work turn."""
    if fn not in _done_hooks:
        _done_hooks.append(fn)


def _quiet_voice_blocked() -> bool:
    """True when Digidaw must NOT speak out loud (fresh boot dormant, silent mode, or user sleeping)."""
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


def _match_agent_spec(name: str, cmdline: list[str]) -> tuple[str, str] | None:
    # Most processes aren't agents. Avoid constructing Paths and scanning long command
    # lines (e.g. browser subprocesses) until the executable or argv[0] can match.
    exe_base = os.path.basename((name or "").strip().rstrip("/")).lower()
    if any(b in exe_base for b in ("chrome", "firefox", "brave", "chromium")):
        return None
    direct = AGENT_BINARIES.get(exe_base)
    if not direct and not cmdline:
        return None
    argv0 = cmdline[0] if cmdline and cmdline[0] else next(filter(None, cmdline or ()), "")
    arg0_base = os.path.basename(argv0.rstrip("/")).lower()
    direct = direct or AGENT_BINARIES.get(arg0_base)
    if not direct and arg0_base not in SCRIPT_LAUNCHERS and not re.fullmatch(r"python3\.\d+", arg0_base):
        return None
    args = [a for a in (cmdline or []) if a]
    if re.search(r"(?:^|\s)(?:--version|-v|--help|-h)\b|digidaw_agent_event\.py", " ".join(args)):
        return None
    if direct:
        return direct
    # Interpreter / package-runner wrapper (node, python3, npx, etc.).
    if "-c" in args[1:3] or "-m" in args[1:2] and len(args) > 2 and args[2] in ("pytest", "unittest", "pip", "uv"):
        return None
    script_tok = next((t for t in args[1:5] if not t.startswith("-")), "")
    if not script_tok:
        return None
    stem = re.sub(r"\.(?:js|mjs|cjs|py|sh)$", "", Path(script_tok).name.lower())
    if stem in AGENT_BINARIES:
        return AGENT_BINARIES[stem]
    for slug, brand, pat in SCRIPT_PACKAGE_SPECS:
        if pat.search(script_tok):
            return slug, brand
    return None


def _terminal_windows() -> list[dict]:
    try:
        import window_manager as wm
        wins = wm._windows()
    except Exception:
        return []
    out = []
    for w in wins:
        cls = (w.get("class") or "").lower()
        proc = (w.get("process") or "").lower()
        if cls in TERMINAL_CLASSES or proc in TERMINAL_PROCS or "terminal" in cls:
            out.append(w)
    return out


def _find_terminal_for_proc(proc: psutil.Process, term_by_pid: dict[int, dict]) -> dict | None:
    """Walk parent chain up to root to find which Hyprland terminal window owns `proc`."""
    try:
        cur = proc
        for _ in range(10):
            if cur.pid in term_by_pid:
                return term_by_pid[cur.pid]
            parent = cur.parent()
            if parent is None or parent.pid <= 1 or parent.pid == cur.pid:
                break
            cur = parent
    except psutil.Error:
        pass
    return None


def _is_generic_cwd(cwd: str) -> bool:
    if not cwd:
        return True
    try:
        p = Path(cwd).resolve()
    except OSError:
        p = Path(cwd)
    home = Path.home()
    if p in (Path("/"), home, Path("/tmp")):
        return True
    # Ignore hidden runtime/config directories like ~/.gemini, ~/.cache, ~/.local, ~/.config
    try:
        rel = p.relative_to(home)
        if rel.parts and rel.parts[0].startswith("."):
            return True
    except ValueError:
        if str(p).startswith(("/tmp/", "/proc/", "/run/", "/var/tmp/")):
            return True
    return False


def _resolve_agent_cwd(proc: psutil.Process) -> str:
    """Resolve the active project directory for `proc`, looking into workspace flags and child tool CWDs if started in `~`."""
    try:
        cwd = proc.cwd()
    except psutil.Error:
        cwd = ""
    if cwd and not _is_generic_cwd(cwd):
        return cwd
    # Check cmdline for explicit workspace/project path flags or directory arguments
    try:
        args = proc.cmdline()
    except psutil.Error:
        args = []
    for idx, tok in enumerate(args[1:], start=1):
        val = ""
        if tok.startswith(("--workspace=", "--cwd=", "--project=", "--dir=")):
            val = tok.split("=", 1)[1]
        elif tok in ("--workspace", "--cwd", "--project", "-C") and idx + 1 < len(args):
            val = args[idx + 1]
        elif not tok.startswith("-") and ("/" in tok or tok.startswith("~")):
            val = os.path.expanduser(tok)
        if val and os.path.isdir(val) and not _is_generic_cwd(val):
            return val
    # Inspect child processes (tool shells, git, language servers) for a real project directory
    try:
        for ch in proc.children(recursive=True):
            try:
                ccwd = ch.cwd()
            except psutil.Error:
                continue
            if ccwd and not _is_generic_cwd(ccwd):
                return ccwd
    except psutil.Error:
        pass
    return cwd


def _project_info(cwd: str) -> tuple[str, str]:
    """Return (project_name, repo_or_dir_path) from CWD."""
    if not cwd:
        return "terminal", ""
    p = Path(cwd)
    if p == Path.home():
        return "home", str(p)
    cur = p
    for _ in range(5):
        if (cur / ".git").exists():
            return cur.name, str(cur)
        if cur.parent == cur or str(cur.parent) in ("/", str(Path.home())):
            break
        cur = cur.parent
    return p.name or "terminal", str(p)


def _real_project(proj: str) -> str:
    """Return `proj` only when it names an actual project folder (not `~` / `home` / generic `terminal`)."""
    low = (proj or "").strip().lower()
    if not low or low in ("home", "terminal", "proyek", Path.home().name.lower()):
        return ""
    return proj.strip()


def _where_phrase(proj: str, ws: str = "") -> str:
    """Natural Indonesian location phrase: ' di proyek digidaw di workspace 3', or ' di workspace 5' when running in `~`."""
    rp = _real_project(proj)
    ws_part = f" di workspace {ws}" if ws and str(ws).isdigit() else ""
    if rp:
        return f" di proyek {rp}{ws_part}"
    if ws_part:
        return ws_part
    return " di terminal"


def _git_dirty_snapshot(folder: str) -> dict[str, tuple[str, int, int]]:
    """Snapshot dirty files in `folder` mapped to `(porcelain_xy, mtime_ns, size)` so per-turn announcements
    only count files actually touched during that turn instead of stale pre-existing uncommitted files."""
    if not folder or not os.path.isdir(folder) or not shutil.which("git"):
        return {}
    try:
        st = subprocess.run(
            ["git", "-C", folder, "status", "--porcelain", "-uno"],
            capture_output=True, text=True, timeout=1.5,
        )
        if st.returncode != 0:
            return {}
        root = Path(folder)
        snap: dict[str, tuple[str, int, int]] = {}
        for line in st.stdout.splitlines():
            if len(line) > 3:
                xy = line[:2]
                fname = line[3:].strip().strip('"')
                if " -> " in fname:
                    fname = fname.split(" -> ", 1)[1]
                try:
                    fst = (root / fname).stat()
                    sig = (xy, int(fst.st_mtime_ns), int(fst.st_size))
                except OSError:
                    sig = (xy, 0, 0)
                snap[fname] = sig
        return snap
    except (OSError, subprocess.SubprocessError):
        return {}


def turn_git_summary(folder: str, baseline: dict[str, tuple[str, int, int]] | None) -> dict:
    """Return only the files modified/added/reverted relative to `baseline` captured when the turn began."""
    if not folder or not os.path.isdir(folder) or not shutil.which("git"):
        return {"changed": 0, "files": [], "stat": "", "snapshot": {}}
    cur = _git_dirty_snapshot(folder)
    if baseline is None:
        files = list(cur.keys())
    else:
        files = [f for f, sig in cur.items() if baseline.get(f) != sig]
        files.extend(f for f in baseline if f not in cur)
    return {"changed": len(files), "files": files[:10], "stat": "", "snapshot": cur}


def git_summary(folder: str) -> dict:
    """Read-only git status & diff summary for `folder`. Fast (<150 ms) and safe."""
    if not folder or not os.path.isdir(folder) or not shutil.which("git"):
        return {"changed": 0, "files": [], "stat": ""}
    try:
        st = subprocess.run(
            ["git", "-C", folder, "status", "--porcelain", "-uno"],
            capture_output=True, text=True, timeout=1.5,
        )
        if st.returncode != 0:
            return {"changed": 0, "files": [], "stat": ""}
        files = []
        for line in st.stdout.splitlines():
            if len(line) > 3:
                fname = line[3:].strip().strip('"')
                if " -> " in fname:
                    fname = fname.split(" -> ", 1)[1]
                files.append(fname)
        diff = subprocess.run(
            ["git", "-C", folder, "diff", "--shortstat"],
            capture_output=True, text=True, timeout=1.5,
        )
        return {"changed": len(files), "files": files[:10], "stat": (diff.stdout or "").strip()}
    except (OSError, subprocess.SubprocessError):
        return {"changed": 0, "files": [], "stat": ""}


_TEMP_PROJECT_MARKERS = ("/tmp/", "/var/tmp/", "/.work/", "digidaw-diag", "digidaw-analisis")


def _is_temp_project(path: str) -> bool:
    raw = str(path or "").replace("\\", "/").lower()
    if not raw:
        return True
    if raw.startswith(("/tmp/", "/var/tmp/")):
        return True
    if any(mark in raw for mark in _TEMP_PROJECT_MARKERS):
        return True
    return False


def _clean_project_history(items: list) -> list[dict]:
    if not isinstance(items, list):
        return []
    out = []
    seen = set()
    for x in items:
        if not isinstance(x, dict):
            continue
        p = str(x.get("path") or "").strip()
        if not p or p in seen or _is_temp_project(p):
            continue
        seen.add(p)
        out.append(x)
    return out


def remember_project(folder: str, agent_brand: str = ""):
    """Persist recently worked coding project directories so 'lanjutkan proyek terakhir' works across days.
    Ignores temporary diagnostic/work directories (`/tmp/*`, `.work/*`)."""
    if not folder or _under_test() or folder == str(Path.home()) or _is_temp_project(folder):
        return
    try:
        name, root = _project_info(folder)
        target = root or folder
        if _is_temp_project(target) or name.lower() in ("project", "home", "terminal"):
            return
        items = _clean_project_history(storage.load_json(PROJECTS_HISTORY_FILE, []))
        items = [x for x in items if x.get("path") != target]
        items.insert(0, {"name": name, "path": target, "agent": agent_brand, "at": round(time.time(), 1)})
        del items[15:]
        PROJECTS_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        storage.save_json(PROJECTS_HISTORY_FILE, items, mode=storage.PRIVATE)
    except OSError:
        pass


def _tree_activity(proc: psutil.Process, now: float) -> tuple[bool, int]:
    """Return (is_actively_working, active_tool_child_count) for an agent process tree.
    Ignores persistent 0%-CPU subshells/MCP wrappers (>25s old with no CPU burn) so idle open terminals
    never falsely oscillate between working and done."""
    total_cpu = 0.0
    tool_children = 0
    try:
        ct = proc.cpu_times()
        total_cpu += ct.user + ct.system
        children = proc.children(recursive=True)
    except psutil.Error:
        return False, 0

    if len(_child_cpu_prev) > 512:
        _child_cpu_prev.clear()

    for ch in children:
        try:
            cname = (ch.name() or "").lower()
            cct = ch.cpu_times()
            ch_cpu = cct.user + cct.system
            total_cpu += ch_cpu
            prev_c, prev_t = _child_cpu_prev.get(ch.pid, (ch_cpu, now))
            _child_cpu_prev[ch.pid] = (ch_cpu, now)
            ch_dt = max(0.2, now - prev_t)
            ch_pct = ((ch_cpu - prev_c) / ch_dt) * 100.0 if now > prev_t else 0.0
            age = max(0.0, now - ch.create_time())
            if cname in BUILD_TOOL_NAMES and age < 600:
                tool_children += 1
            elif cname in ACTIVE_TOOL_NAMES and (age < 25 or (age < 600 and ch_pct >= 0.4)):
                tool_children += 1
            elif cname not in IDLE_DAEMON_NAMES and cname not in ACTIVE_TOOL_NAMES and age < 25:
                tool_children += 1
        except psutil.Error:
            continue

    prev_cpu, prev_ts = _cpu_prev.get(proc.pid, (total_cpu, now))
    _cpu_prev[proc.pid] = (total_cpu, now)
    dt = max(0.2, now - prev_ts)
    cpu_pct = ((total_cpu - prev_cpu) / dt) * 100.0 if now > prev_ts else 0.0
    return (tool_children > 0 or cpu_pct >= 1.5), tool_children


def _user_looking_at_terminal(hwnd: str) -> bool:
    """True when the user is actively at the keyboard/mouse AND that exact terminal window is focused in front."""
    if not hwnd:
        return False
    try:
        import presence
        if presence.is_away() or presence.idle_for() >= 20:
            return False
    except Exception:
        pass
    try:
        import linux_desktop as ld
        return bool(hwnd and ld.active_address() == hwnd)
    except Exception:
        return False


def _publish():
    snap = snapshot()
    events.state["coding_agents"] = snap
    events.emit("coding_agents", items=snap)


def _wait_until_turn_quiet(timeout: float = 18.0) -> bool:
    """If the user is mid-command (armed on PC or Mobile HUD, speaking, or in follow-up), wait briefly before speaking."""
    if _under_test():
        return True
    deadline = time.time() + timeout
    while time.time() < deadline:
        busy = False
        try:
            import core
            active = core.get_active()
            if active is not None and not active._quiet():
                busy = True
        except Exception:
            pass
        try:
            import mobile_server
            if mobile_server.is_armed():
                busy = True
        except Exception:
            pass
        if not busy:
            return True
        time.sleep(0.4)
    return False


def _focus_session(sess: dict) -> str:
    """Switch directly to `sess`'s exact workspace and terminal window."""
    if not sess or not sess.get("hwnd"):
        return f"Tidak ada jendela terminal agen yang ditemukan, {T}."
    import linux_desktop as ld
    ws = str(sess.get("workspace") or "")
    if ws.isdigit():
        ld.switch_workspace(ws)
    ld.focus(sess["hwnd"])
    rp = _real_project(sess.get("project", ""))
    proj_part = f" ({rp})" if rp else ""
    ws_part = f" di workspace {ws}" if ws.isdigit() else ""
    return f"Menampilkan terminal {sess['brand']}{proj_part}{ws_part}, {T}."


def _mark_session_announced(key: str, ts: float):
    if not key:
        return
    with _lock:
        live = _sessions.get(key)
        if live is not None:
            live["last_announced_at"] = ts


def _fire_done(sess: dict):
    global _last_announce_at
    info = dict(sess)
    key = str(info.get("key") or "")
    cwd = info.get("cwd", "")
    real_cwd = cwd if not _is_generic_cwd(cwd) else ""
    if info.get("changed_files_override") is not None:
        g = {
            "changed": max(0, int(info["changed_files_override"])),
            "files": list(info.get("files") or []),
            "stat": str(info.get("git_stat") or ""),
            "snapshot": _git_dirty_snapshot(real_cwd) if real_cwd else {},
        }
    else:
        g = turn_git_summary(real_cwd, info.get("git_baseline"))
    info["changed_files"] = g["changed"]
    info["files"] = g["files"]
    info["git_stat"] = g["stat"]
    sess["changed_files"] = g["changed"]
    with _lock:
        live = _sessions.get(key)
        if live is not None:
            live["changed_files"] = g["changed"]
            live["git_baseline"] = g["snapshot"]
    _publish()

    for fn in list(_done_hooks):
        try:
            fn(info)
        except Exception as e:
            diag.warn_once("agent.hook", "hook agen selesai gagal", e)

    worked = float(info.get("last_duration") or 0.0)
    if worked < MIN_WORK_ANNOUNCE_SECONDS and not info.get("external"):
        return
    now = time.time()
    last_ann = float(info.get("last_announced_at") or 0.0)
    user_ts = float(info.get("user_interacted_at") or 0.0)
    if (not info.get("external") and g["changed"] == 0 and last_ann > 0.0
            and (now - last_ann) < IDLE_REANNOUNCE_COOLDOWN and user_ts <= last_ann):
        return
    if now - _last_announce_at < ANNOUNCE_COOLDOWN:
        return

    brand = info["brand"]
    proj = info["project"]
    ws = info.get("workspace") or ""
    where = _where_phrase(proj, ws)
    chg = f", {g['changed']} file berubah" if g["changed"] else ""
    summary_tail = f" ({info['summary']})" if info.get("summary") else ""

    # Away from laptop -> push notification to phone + subtle lamp blink if lamp is on
    try:
        import presence
        away = presence.is_away()
    except Exception:
        away = False

    if away:
        if not _quiet_voice_blocked():
            _last_announce_at = now
            _mark_session_announced(key, now)
            events.emit(
                "alert",
                text=f"{brand}{where} sudah selesai mengerjakan tugasnya{chg}{summary_tail}.",
                level="info",
                push=True,
            )
            try:
                import home_auto
                if worked >= 45:
                    home_auto.on_alarm("reminder")
            except Exception:
                pass
        return

    # User is staring directly at that terminal right now -> don't interrupt with chatter
    if _user_looking_at_terminal(info.get("hwnd", "")):
        print(f"[agen] {brand} ({_real_project(proj) or f'ws {ws}'}) selesai — pengguna sedang melihat jendelanya langsung")
        return

    if _quiet_voice_blocked() or ANNOUNCE is None:
        return

    try:
        import tts
        tts.prewarm()
    except Exception:
        pass

    # Defer if Digidaw is currently armed / listening to a user command (e.g., Mobile HUD or Desktop wake window)
    if not _wait_until_turn_quiet(timeout=18.0):
        return
    if _quiet_voice_blocked() or _user_looking_at_terminal(info.get("hwnd", "")):
        return
    now = time.time()
    if now - _last_announce_at < ANNOUNCE_COOLDOWN:
        return

    _last_announce_at = now
    _mark_session_announced(key, now)
    if info.get("hwnd"):
        import persona
        import safety
        rp = _real_project(proj)
        target_desc = f"pindah ke terminal {brand}" + (f" ({rp})" if rp else (f" di workspace {ws}" if str(ws).isdigit() else ""))
        asking = persona._pronouns(
            f"{T}, {brand}{where} sudah selesai mengerjakan tugasnya{chg}. Mau langsung pindah ke sana?"
        )
        decline = lambda: persona._pick([f"Baik, {T}.", f"Oke, lanjut dulu, {T}."])
        safety.guard(
            target_desc,
            lambda target=dict(info): _focus_session(target),
            always=True,
            proactive_offer=True,
            asking=asking,
            on_cancel=decline,
        )
        ANNOUNCE(asking, "info", listen=config.FOLLOWUP_SECONDS, push=False)
    else:
        ANNOUNCE(f"{T}, {brand}{where} sudah selesai mengerjakan tugasnya{chg}.", "info", push=False)


def _has_agent_ancestor(proc: psutil.Process, candidate_pids: set[int]) -> bool:
    """True when `proc` is a child/descendant of another matched coding agent process (wrapper or subagent)."""
    try:
        cur = proc.parent()
        for _ in range(10):
            if cur is None or cur.pid <= 1:
                break
            if cur.pid in candidate_pids:
                return True
            cur = cur.parent()
    except psutil.Error:
        pass
    return False


def scan_once(now: float | None = None):
    """Single poll iteration across OS processes and terminal windows."""
    now = now or time.time()
    own_pid = os.getpid()
    terms = _terminal_windows()
    term_by_pid = {int(w["pid"]): w for w in terms if w.get("pid")}
    seen_keys: set[str] = set()
    changed_ui = False

    raw_candidates: list[tuple[int, psutil.Process, str, str]] = []
    builds = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        info = proc.info or {}
        pid = int(info.get("pid") or 0)
        if pid <= 1 or pid == own_pid:
            continue
        name = info.get("name") or ""
        if term_by_pid and name.lower() in LONG_BUILD_CMDS:
            # Keep this snapshot: psutil can replace proc.info in another thread.
            builds.append((proc, info))
        spec = _match_agent_spec(name, info.get("cmdline") or [])
        if spec:
            raw_candidates.append((pid, proc, spec[0], spec[1]))

    candidate_pids = {pid for pid, _, _, _ in raw_candidates}
    seen_hwnd_slug: set[tuple[str, str]] = set()

    for pid, proc, slug, brand in raw_candidates:
        if _has_agent_ancestor(proc, candidate_pids):
            continue
        term = _find_terminal_for_proc(proc, term_by_pid)
        hwnd = (term or {}).get("hwnd", "")
        if hwnd:
            sig = (hwnd, slug)
            if sig in seen_hwnd_slug:
                continue
            seen_hwnd_slug.add(sig)
        cwd = _resolve_agent_cwd(proc)
        proj_name, proj_root = _project_info(cwd)
        working, tool_kids = _tree_activity(proc, now)
        key = str(pid)
        seen_keys.add(key)

        with _lock:
            sess = _sessions.get(key)
            if sess is None:
                eff_cwd = proj_root or cwd
                real_cwd = eff_cwd if not _is_generic_cwd(eff_cwd) else ""
                start_working = bool(working and tool_kids > 0)
                sess = {
                    "key": key, "pid": pid, "slug": slug, "brand": brand,
                    "project": proj_name, "cwd": eff_cwd,
                    "hwnd": hwnd, "workspace": str((term or {}).get("workspace", "")),
                    "state": "working" if start_working else "idle",
                    "started_at": now, "work_started": now if start_working else 0.0,
                    "active_streak": 1 if working else 0,
                    "first_active_at": now if working else 0.0,
                    "idle_since": 0.0, "last_done_at": 0.0, "last_duration": 0.0,
                    "last_announced_at": 0.0,
                    "user_interacted_at": now if _user_looking_at_terminal(hwnd) else 0.0,
                    "git_baseline": _git_dirty_snapshot(real_cwd),
                    "changed_files": 0, "tool_children": tool_kids, "summary": "",
                }
                _sessions[key] = sess
                if real_cwd:
                    remember_project(eff_cwd, brand)
                changed_ui = True
                continue

            sess["hwnd"] = hwnd or sess.get("hwnd", "")
            sess["workspace"] = str((term or {}).get("workspace", sess.get("workspace", "")))
            sess["tool_children"] = tool_kids
            # Keep a previously discovered real project directory if `proc.cwd()` falls back to `~` when child tools exit
            if cwd and (not _is_generic_cwd(cwd) or _is_generic_cwd(sess.get("cwd", ""))):
                sess["project"], sess["cwd"] = proj_name, proj_root or cwd
            if _user_looking_at_terminal(sess.get("hwnd", "")):
                sess["user_interacted_at"] = now

            if working:
                sess["idle_since"] = 0.0
                if sess["state"] != "working":
                    streak = int(sess.get("active_streak") or 0) + 1
                    sess["active_streak"] = streak
                    if streak == 1:
                        sess["first_active_at"] = now
                    if streak >= WORK_CONFIRM_POLLS or tool_kids >= 2:
                        sess["state"] = "working"
                        sess["work_started"] = float(sess.get("first_active_at") or now)
                        real_cwd = sess["cwd"] if not _is_generic_cwd(sess.get("cwd", "")) else ""
                        sess["git_baseline"] = _git_dirty_snapshot(real_cwd)
                        remember_project(sess["cwd"], brand)
                        changed_ui = True
            else:
                sess["active_streak"] = 0
                sess["first_active_at"] = 0.0
                if sess["state"] == "working":
                    if not sess["idle_since"]:
                        sess["idle_since"] = now
                    elif now - sess["idle_since"] >= QUIET_SETTLE_SECONDS:
                        sess["state"] = "done"
                        sess["last_done_at"] = now
                        sess["last_duration"] = max(0.0, sess["idle_since"] - (sess["work_started"] or sess["started_at"]))
                        sess["idle_since"] = 0.0
                        changed_ui = True
                        threading.Thread(target=_fire_done, args=(dict(sess),), daemon=True, name="agent-done").start()

    # Clean up exited processes (if one exited right after working >= MIN_WORK_ANNOUNCE_SECONDS, report done!)
    with _lock:
        stale_keys = [k for k, s in _sessions.items() if not k.startswith("ext:") and k not in seen_keys]
        for k in stale_keys:
            old = _sessions.pop(k, None)
            _cpu_prev.pop(int(k), None) if k.isdigit() else None
            changed_ui = True
            if old and old.get("state") == "working":
                worked = now - (old.get("work_started") or old.get("started_at") or now)
                if worked >= MIN_WORK_ANNOUNCE_SECONDS:
                    old["state"] = "done"
                    old["last_done_at"] = now
                    old["last_duration"] = worked
                    threading.Thread(target=_fire_done, args=(old,), daemon=True, name="agent-exit-done").start()
        # Expire external webhook entries older than 30 min
        for k in [k for k, s in _sessions.items() if k.startswith("ext:") and now - s.get("updated_at", now) > 1800]:
            _sessions.pop(k, None)
            changed_ui = True

    _scan_long_builds(now, term_by_pid, builds)
    if changed_ui:
        _publish()


def _scan_long_builds(now: float, term_by_pid: dict[int, dict], builds=None):
    """Detect long-running (>35s) non-agent terminal commands (cargo/npm/pytest/yay/docker) finishing on background workspaces."""
    if not term_by_pid:
        return
    with _lock:
        agent_pids = {int(s.get("pid") or 0) for s in _sessions.values() if s.get("pid")}
    # First pass: gather candidate build processes and their ancestors so recursive child builds
    # (e.g. make/ninja spawned under yay/paru/make) are never tracked or announced separately.
    candidates: dict[int, tuple[object, str, dict, set[int], str, float]] = {}
    if builds is None:
        builds = ((p, p.info or {}) for p in psutil.process_iter(["pid", "name", "create_time"]))
    for proc, info in builds:
        pid = int(info.get("pid") or 0)
        pname = (info.get("name") or "").lower()
        if pname not in LONG_BUILD_CMDS or pid in agent_pids:
            continue
        term = _find_terminal_for_proc(proc, term_by_pid)
        if not term:
            continue
        try:
            anc_pids = {a.pid for a in proc.parents()}
            if anc_pids & agent_pids:
                continue
            cwd = proc.cwd()
        except psutil.Error:
            anc_pids = set()
            cwd = ""
        try:
            started = info.get("create_time") or proc.create_time()
        except psutil.Error:
            continue
        candidates[pid] = (proc, pname, term, anc_pids, cwd, float(started or now))

    all_build_pids = set(candidates) | set(_builds)
    seen_builds: set[int] = set()
    nested_pids: set[int] = set()
    for pid, (_proc, pname, term, anc_pids, cwd, started) in candidates.items():
        if anc_pids & (all_build_pids - {pid}):
            nested_pids.add(pid)
            continue
        seen_builds.add(pid)
        if pid not in _builds:
            proj, _ = _project_info(cwd)
            _builds[pid] = {
                "pid": pid, "label": LONG_BUILD_CMDS[pname], "project": proj,
                "started": started,
                "hwnd": term.get("hwnd", ""), "workspace": str(term.get("workspace", "")),
            }

    # Drop any previously tracked child build once we know a parent build owns it (never announce it)
    for pid in nested_pids:
        _builds.pop(pid, None)

    finished = [pid for pid in list(_builds) if pid not in seen_builds]
    for pid in finished:
        b = _builds.pop(pid, None)
        if not b:
            continue
        dur = now - b["started"]
        key = (b["label"], (b.get("project") or "").lower())
        if (dur >= LONG_BUILD_MIN_SECONDS
                and (now - _build_last_announced.get(key, 0.0) >= LONG_BUILD_COOLDOWN_SECONDS)
                and not _quiet_voice_blocked()
                and not _user_looking_at_terminal(b.get("hwnd", ""))):
            _build_last_announced[key] = now
            ws = f" di workspace {b['workspace']}" if b.get("workspace", "").isdigit() else ""
            msg = f"{T}, proses {b['label']} pada {b['project']}{ws} sudah selesai ({int(dur)} detik)."
            if ANNOUNCE:
                ANNOUNCE(msg, "info", push=False)


def _detect_test_command(cwd: str) -> str:
    """Pick the most appropriate test command for a project directory."""
    if not cwd or not os.path.isdir(cwd):
        return "pytest"
    p = Path(cwd)
    if (p / "tests" / "run_all.sh").is_file():
        return "SDL_AUDIODRIVER=dummy bash tests/run_all.sh"
    if (p / "pytest.ini").is_file() or (p / "pyproject.toml").is_file() or (p / "tests").is_dir():
        return "pytest -q"
    if (p / "Cargo.toml").is_file():
        return "cargo test"
    if (p / "go.mod").is_file():
        return "go test ./..."
    if (p / "package.json").is_file():
        return "npm test"
    return "pytest"


def _deliver_to_terminal(sess: dict, text: str = "", *, press_enter: bool = True, keys: list[str] | None = None) -> bool:
    """Paste text (if any) and/or press keys inside an agent's terminal without permanently clobbering the clipboard."""
    import linux_desktop as ld
    hwnd = sess.get("hwnd") or ""
    if not hwnd:
        return False
    ws = str(sess.get("workspace") or "")
    if ws.isdigit():
        ld.switch_workspace(ws)
    ld.focus(hwnd)
    time.sleep(0.15)
    old_clip = ld.clipboard_get() if text else ""
    if text:
        ld.clipboard_set(text)
        ld.send_keys(["ctrl", "shift", "v"], address=hwnd)
    if keys:
        if text:
            time.sleep(0.08)
        ld.send_keys(keys, address=hwnd)
    if press_enter:
        time.sleep(0.10)
        ld.send_keys(["enter"], address=hwnd)
    if text and old_clip:
        threading.Timer(1.0, lambda: ld.clipboard_set(old_clip)).start()
    if sess.get("key"):
        with _lock:
            live = _sessions.get(str(sess["key"]))
            if live is not None:
                live["user_interacted_at"] = time.time()
    return True


def _fire_waiting(sess: dict):
    """Announce an agent waiting for approval/input and arm one-word confirmation or voice reply."""
    global _last_announce_at
    info = dict(sess)
    brand = info["brand"]
    proj = info["project"]
    ws = info.get("workspace") or ""
    where = _where_phrase(proj, ws)
    prompt = (info.get("pending_prompt") or info.get("summary") or "").strip()
    snippet = f": {prompt[:110]}" if prompt else ""
    approve_payload = str(info.get("approve_text") if info.get("approve_text") is not None else "y")

    with _lock:
        _pending_approval.clear()
        _pending_approval.update({
            "key": info.get("key", ""),
            "slug": info.get("slug", ""),
            "brand": brand,
            "project": proj,
            "cwd": info.get("cwd", ""),
            "workspace": ws,
            "hwnd": info.get("hwnd", ""),
            "prompt": prompt,
            "approve_text": approve_payload,
            "at": time.time(),
        })

    try:
        import presence
        away = presence.is_away()
    except Exception:
        away = False

    if away:
        if not _quiet_voice_blocked():
            events.emit(
                "alert",
                text=f"{brand}{where} menunggu persetujuan{snippet}. Balas lewat HUD HP: setujui atau tolak.",
                level="warning",
                push=True,
            )
        return

    if _quiet_voice_blocked() or ANNOUNCE is None:
        return
    if not _wait_until_turn_quiet(timeout=18.0):
        return
    if _quiet_voice_blocked():
        return

    now = time.time()
    if now - _last_announce_at < 5.0:
        return
    _last_announce_at = now

    if info.get("hwnd"):
        import persona
        import safety
        rp = _real_project(proj)
        target_desc = f"menyetujui langkah {brand}" + (f" ({rp})" if rp else "")
        asking = persona._pronouns(
            f"{T}, {brand}{where} menunggu konfirmasi{snippet}. Bilang setujui atau tolak."
        )
        safety.guard(
            target_desc,
            lambda s=dict(info), ap=approve_payload: _apply_agent_decision("approve", s, message=ap),
            always=True,
            proactive_offer=True,
            asking=asking,
            on_cancel=lambda s=dict(info): _apply_agent_decision("reject", s),
        )
        ANNOUNCE(asking, "info", listen=config.FOLLOWUP_SECONDS, push=False)
    else:
        ANNOUNCE(f"{T}, {brand}{where} menunggu konfirmasi{snippet}.", "info", push=False)


def _apply_agent_decision(decision: str, sess: dict, *, message: str = "") -> str:
    """Execute approve / reject / test / custom reply against a coding agent terminal."""
    dec = (decision or "approve").strip().lower()
    brand = sess.get("brand") or "Agen"
    rp = _real_project(sess.get("project", ""))
    proj_part = f" ({rp})" if rp else ""

    if not sess.get("hwnd"):
        return f"Jendela terminal {brand} tidak terdeteksi untuk menerima jawaban, {T}."

    with _lock:
        if sess.get("key") in _sessions:
            _sessions[sess["key"]]["state"] = "working" if dec != "reject" else "idle"
            _sessions[sess["key"]]["pending_prompt"] = ""
        if _pending_approval.get("key") == sess.get("key"):
            _pending_approval.clear()

    if dec == "approve":
        payload = message if message else str(sess.get("approve_text") if sess.get("approve_text") is not None else "y")
        ok = _deliver_to_terminal(sess, payload, press_enter=True)
        _publish()
        return f"Persetujuan dikirim ke {brand}{proj_part}, {T}." if ok else f"Gagal mengirim ke {brand}, {T}."

    if dec == "reject":
        ok = _deliver_to_terminal(sess, message or "n", press_enter=True)
        _publish()
        return f"Penolakan dikirim ke {brand}{proj_part}, {T}." if ok else f"Gagal mengirim ke {brand}, {T}."

    if dec == "test":
        cmd = message.strip() or _detect_test_command(sess.get("cwd", ""))
        ok = _deliver_to_terminal(sess, cmd, press_enter=True)
        _publish()
        return f"Menjalankan tes '{cmd}' di terminal {brand}{proj_part}, {T}." if ok else f"Gagal mengirim tes ke {brand}, {T}."

    # Custom spoken reply
    if not message.strip():
        return f"Pesan balasan untuk {brand} belum disebutkan, {T}."
    ok = _deliver_to_terminal(sess, message.strip(), press_enter=True)
    _publish()
    return f"Balasan dikirim ke {brand}{proj_part}, {T}."


def respond_to_agent(decision: str = "approve", agent: str = "", message: str = "") -> str:
    """Approve, reject, run project tests, or reply directly to a terminal coding agent by voice
    ('setujui Antigravity', 'tolak Claude', 'setujui langkah agen', 'jalankan test di Antigravity', 'balas ke agen lanjutkan')."""
    dec = (decision or "approve").strip().lower()
    if dec in ("setujui", "setuju", "izinkan", "ok", "ya", "lanjut", "lanjutkan", "acc", "approve"):
        dec = "approve"
    elif dec in ("tolak", "batalkan", "batal", "tidak", "jangan", "reject", "deny"):
        dec = "reject"
    elif dec in ("test", "tes", "uji", "pytest", "jalankan test", "jalankan tes"):
        dec = "test"
    else:
        dec = "reply"

    # Drop any queued safety prompt for agent decision quietly without firing on_cancel ('n')
    try:
        import safety
        if safety.has_pending() and safety.pending_description().lower().startswith("menyetujui langkah"):
            safety._pending = None
    except Exception:
        pass

    if not _sessions:
        try:
            scan_once()
        except Exception:
            pass

    sess = None
    if not agent and _pending_approval.get("key"):
        with _lock:
            sess = _sessions.get(_pending_approval["key"]) or dict(_pending_approval)
    if sess is None:
        sess = _pick_session(agent)
    if not sess:
        return f"Belum ada sesi agen koding yang terdeteksi untuk dibalas, {T}."
    if sess.get("hwnd") and dec == "approve" and not message and _pending_approval.get("key") == sess.get("key"):
        message = str(_pending_approval.get("approve_text") or "y")
    return _apply_agent_decision(dec, dict(sess), message=message)


def on_external_event(data: dict) -> dict:
    """Receive instant lifecycle event from POST /api/agent-event or scripts/digidaw_agent_event.py."""
    now = time.time()
    raw_agent = str(data.get("agent") or "antigravity").strip()
    slug = AGENT_ALIASES.get(raw_agent.lower(), raw_agent.lower())
    brand = next((b for s, b, _ in AGENT_SPECS if s == slug), raw_agent[:1].upper() + raw_agent[1:])
    cwd = str(data.get("cwd") or "").strip()
    proj = str(data.get("project") or "").strip() or _project_info(cwd)[0]
    status = str(data.get("status") or data.get("event") or "done").lower()
    summary = str(data.get("summary") or data.get("prompt") or data.get("question") or "").strip()[:160]
    key = f"ext:{slug}:{proj}"

    with _lock:
        sess = _sessions.get(key) or {
            "key": key, "pid": 0, "slug": slug, "brand": brand,
            "project": proj, "cwd": cwd, "hwnd": "", "workspace": str(data.get("workspace") or ""),
            "started_at": now, "work_started": now, "idle_since": 0.0,
            "last_done_at": 0.0, "last_duration": float(data.get("duration") or 15.0),
            "changed_files": 0, "tool_children": 0, "pending_prompt": "",
        }
        sess.update(summary=summary, updated_at=now, external=True)
        if data.get("hwnd"):
            sess["hwnd"] = str(data["hwnd"])
        if data.get("approve_text") is not None:
            sess["approve_text"] = str(data["approve_text"])
        if cwd:
            sess["cwd"] = cwd
            remember_project(cwd, brand)
        real_cwd = sess.get("cwd", "") if not _is_generic_cwd(sess.get("cwd", "")) else ""
        if data.get("changed_files") is not None:
            sess["changed_files_override"] = int(data["changed_files"])
        if status in ("working", "start", "running"):
            sess["state"] = "working"
            sess["pending_prompt"] = ""
            sess["work_started"] = now
            sess["user_interacted_at"] = now
            sess.pop("changed_files_override", None)
            sess["git_baseline"] = _git_dirty_snapshot(real_cwd)
            _sessions[key] = sess
            _publish()
            return {"ok": True, "state": "working"}
        if status in ("waiting", "approval", "question", "confirm", "needs_input", "blocked", "prompt"):
            sess["state"] = "waiting"
            sess["pending_prompt"] = summary
            _sessions[key] = sess
            _publish()
            threading.Thread(target=_fire_waiting, args=(dict(sess),), daemon=True, name="agent-webhook-wait").start()
            return {"ok": True, "state": "waiting", "agent": brand, "project": proj}
        sess["state"] = "done"
        sess["pending_prompt"] = ""
        sess["last_done_at"] = now
        sess["last_duration"] = float(data.get("duration") or max(15.0, now - sess.get("work_started", now - 15.0)))
        _sessions[key] = sess

    _publish()
    threading.Thread(target=_fire_done, args=(dict(sess),), daemon=True, name="agent-webhook-done").start()
    return {"ok": True, "state": "done", "agent": brand, "project": proj}


def snapshot() -> list[dict]:
    now = time.time()
    with _lock:
        rows = []
        for s in _sessions.values():
            dur = int(now - s["work_started"]) if s["state"] == "working" and s.get("work_started") else int(s.get("last_duration") or 0)
            rows.append({
                "key": s["key"], "slug": s["slug"], "brand": s["brand"],
                "project": _real_project(s["project"]) or "terminal", "cwd": s.get("cwd", ""),
                "workspace": s.get("workspace", ""), "hwnd": s.get("hwnd", ""),
                "state": s["state"], "duration": dur, "last_done_at": float(s.get("last_done_at") or 0.0),
                "changed_files": s.get("changed_files", 0), "summary": s.get("summary", ""),
                "pending_prompt": s.get("pending_prompt", ""),
            })
        return sorted(rows, key=lambda r: (r["state"] not in ("waiting", "working"), -r["last_done_at"], r["brand"]))


_WS_EXTRACT_RE = re.compile(r"\b(?:di\s+)?(?:workspace|work space|ws)\s*(\d+)\b", re.I)


def _pick_session(agent: str = "", workspace: str = "") -> dict | None:
    raw = (agent or "").strip().lower()
    ws = str(workspace or "").strip()
    m_ws = _WS_EXTRACT_RE.search(raw)
    if m_ws:
        ws = ws or m_ws.group(1)
        raw = _WS_EXTRACT_RE.sub(" ", raw).strip()
    raw = re.sub(r"\b(?:proyek|project|di)\b", " ", raw).strip()
    raw = re.sub(r"\s+", " ", raw)
    wanted = AGENT_ALIASES.get(raw, raw)
    items = snapshot()
    if not items:
        return None
    if ws:
        ws_items = [it for it in items if str(it.get("workspace", "")) == ws]
        if ws_items and (not wanted or wanted in ("agen", "agent", "coding", "terminal", "semua")):
            return ws_items[0]
        if ws_items:
            items = ws_items
    if not wanted or wanted in ("agen", "agent", "coding", "terminal", "semua"):
        return items[0]
    for it in items:
        if wanted in (it["slug"], it["brand"].lower(), it["project"].lower()) or wanted in it["brand"].lower():
            return it
    # Support combined "<agent> <project>" like "antigravity digidaw"
    tokens = wanted.split()
    if len(tokens) >= 2:
        for it in items:
            hay = f"{it['slug']} {it['brand'].lower()} {it['project'].lower()}"
            if all(tok in hay for tok in tokens):
                return it
    return items[0] if ws else None


# ───────────────────────────── Spoken & HUD Skills ─────────────────────────────

def agent_status(agent: str = "") -> str:
    """Report running or recently finished terminal coding agents ('status agen', 'apakah Antigravity sudah selesai', 'Claude lagi ngapain')."""
    if not _sessions:
        try:
            scan_once()
        except Exception:
            pass
    items = snapshot()
    if not items:
        return f"Saat ini tidak ada agen koding yang terdeteksi berjalan di terminal, {T}."
    wanted = AGENT_ALIASES.get((agent or "").strip().lower(), (agent or "").strip().lower())
    if wanted and wanted not in ("agen", "agent", "semua"):
        items = [i for i in items if wanted in (i["slug"], i["brand"].lower(), i["project"].lower())]
        if not items:
            return f"Saya tidak melihat {agent} berjalan di terminal saat ini, {T}."
    parts = []
    for i in items[:4]:
        where = _where_phrase(i["project"], i.get("workspace", ""))
        if i["state"] == "waiting":
            pr = f": {i['pending_prompt'][:70]}" if i.get("pending_prompt") else ""
            parts.append(f"{i['brand']} menunggu konfirmasi{where}{pr}")
        elif i["state"] == "working":
            mins, secs = divmod(max(1, i["duration"]), 60)
            span = f"{mins} menit {secs} detik" if mins else f"{secs} detik"
            parts.append(f"{i['brand']} sedang bekerja{where} ({span})")
        else:
            chg = f", {i['changed_files']} file berubah" if i.get("changed_files") else ""
            parts.append(f"{i['brand']}{where} sudah selesai dan menunggu instruksi{chg}")
    return "; ".join(parts) + f", {T}."


def focus_agent(agent: str = "", workspace: str = "") -> str:
    """Switch to the workspace and terminal window where a coding agent is running ('pindah ke Antigravity', 'buka terminal Claude')."""
    if not _sessions:
        try:
            scan_once()
        except Exception:
            pass
    sess = _pick_session(agent, workspace=workspace)
    if not sess:
        return f"Tidak ada jendela terminal agen yang ditemukan, {T}."
    if not sess.get("hwnd"):
        where = _where_phrase(sess["project"], sess.get("workspace", ""))
        return f"{sess['brand']} berjalan{where}, namun jendela terminalnya tidak terdeteksi, {T}."
    return _focus_session(sess)


def agent_changes(project: str = "") -> str:
    """Summarize git file changes in the active coding agent's project ('apa saja yang diubah agen', 'ringkas perubahan proyek')."""
    if not _sessions:
        try:
            scan_once()
        except Exception:
            pass
    cwd = ""
    label = ""
    sess = _pick_session(project)
    if sess and sess.get("cwd") and not _is_generic_cwd(sess.get("cwd", "")):
        rp = _real_project(sess["project"])
        cwd, label = sess["cwd"], f"{sess['brand']}" + (f" di proyek {rp}" if rp else "")
    else:
        items = storage.load_json(PROJECTS_HISTORY_FILE, [])
        if isinstance(items, list) and items:
            hit = next((x for x in items if not project or project.lower() in x.get("name", "").lower()), items[0])
            cwd, label = hit.get("path", ""), f"proyek {hit.get('name', '')}"
    if not cwd:
        return f"Belum ada folder proyek agen yang tercatat, {T}."
    g = git_summary(cwd)
    if not g["changed"]:
        return f"Belum ada perubahan file yang belum di-commit pada {label}, {T}."
    names = ", ".join(Path(f).name for f in g["files"][:4])
    more = f", dan {g['changed'] - 4} file lainnya" if g["changed"] > 4 else ""
    return f"Pada {label} ada {g['changed']} file yang berubah: {names}{more}, {T}."


def send_to_agent(instruction: str, agent: str = "", press_enter: bool = False) -> str:
    """Type an instruction into a coding agent's terminal window ('ketik ke Antigravity: jalankan tes'). Confirms before pressing Enter."""
    text = (instruction or "").strip()
    if not text:
        return f"Instruksi apa yang ingin dikirim ke agen, {T}?"
    if not _sessions:
        try:
            scan_once()
        except Exception:
            pass
    sess = _pick_session(agent)
    if not sess or not sess.get("hwnd"):
        return f"Jendela terminal agen {agent or ''} belum ditemukan, {T}.".replace("  ", " ")

    def _deliver(send_ret: bool) -> str:
        import linux_desktop as ld
        if sess.get("workspace") and str(sess["workspace"]).isdigit():
            ld.switch_workspace(str(sess["workspace"]))
        ld.focus(sess["hwnd"])
        time.sleep(0.15)
        old_clip = ld.clipboard_get()
        ld.clipboard_set(text)
        ld.send_keys(["ctrl", "shift", "v"], address=sess["hwnd"])
        if send_ret:
            time.sleep(0.1)
            ld.send_keys(["enter"], address=sess["hwnd"])
        if old_clip:
            threading.Timer(1.0, lambda: ld.clipboard_set(old_clip)).start()
        rp = _real_project(sess.get("project", ""))
        proj_part = f" ({rp})" if rp else ""
        return f"Instruksi sudah dikirim ke terminal {sess['brand']}{proj_part}, {T}."

    if press_enter:
        import safety
        return safety.guard(
            f"mengirim dan menjalankan instruksi '{text[:50]}' di {sess['brand']}",
            lambda: _deliver(True),
            always=True,
        )
    return _deliver(False) + " Silakan cek lalu tekan Enter, atau bilang kirim dan tekan enter."


def _discover_projects() -> list[dict]:
    """Return clean recent coding projects from history merged with git repos inside ~/Project (excluding /tmp & .work)."""
    hist = _clean_project_history(storage.load_json(PROJECTS_HISTORY_FILE, []))
    seen_paths = {str(Path(x["path"]).resolve()) for x in hist if x.get("path") and os.path.isdir(x["path"])}
    merged = [x for x in hist if x.get("path") and os.path.isdir(x["path"])]
    proj_root = Path.home() / "Project"
    if proj_root.is_dir():
        try:
            for child in sorted(proj_root.iterdir()):
                if not child.is_dir() or child.name.startswith(".") or _is_temp_project(str(child)):
                    continue
                resolved = str(child.resolve())
                if resolved in seen_paths:
                    continue
                if (child / ".git").exists() or (child / "main.py").exists() or (child / "package.json").exists():
                    seen_paths.add(resolved)
                    merged.append({"name": child.name, "path": str(child), "agent": "", "at": 0.0})
        except OSError:
            pass
    return merged


def list_coding_projects() -> str:
    """List known coding projects with live git change counts ('daftar proyek', 'proyek apa saja')."""
    items = _discover_projects()
    if not items:
        return f"Belum ada proyek koding yang tercatat, {T}."
    parts = []
    for p in items[:6]:
        g = git_summary(p["path"])
        tag = f" ({g['changed']} ubah)" if g["changed"] else ""
        parts.append(f"{p['name']}{tag}")
    more = f", dan {len(items) - 6} lainnya" if len(items) > 6 else ""
    return f"Proyek Anda: {', '.join(parts)}{more}, {T}."


def project_status(name: str = "") -> str:
    """Summarize git status for a named coding project ('status proyek digidaw', 'cek proyek hyprland')."""
    items = _discover_projects()
    if not items:
        return f"Belum ada proyek koding yang tercatat, {T}."
    wanted = (name or "").strip().lower()
    chosen = next((x for x in items if wanted and wanted in x.get("name", "").lower()), None) if wanted else items[0]
    if not chosen:
        return f"Proyek '{name}' tidak ditemukan, {T}. Yang tersedia: {', '.join(x['name'] for x in items[:5])}."
    g = git_summary(chosen["path"])
    if not g["changed"]:
        return f"Proyek {chosen['name']} bersih tanpa perubahan belum di-commit, {T}."
    names = ", ".join(Path(f).name for f in g["files"][:4])
    more = f", dan {g['changed'] - 4} lainnya" if g["changed"] > 4 else ""
    return f"Di proyek {chosen['name']} ada {g['changed']} file berubah: {names}{more}, {T}."


def open_last_coding_project(name: str = "") -> str:
    """Open a terminal in the requested or most recently worked coding project ('lanjutkan proyek terakhir', 'buka proyek digidaw')."""
    items = _discover_projects()
    if not items:
        return f"Belum ada riwayat proyek koding yang tercatat, {T}."
    wanted = (name or "").strip().lower()
    if wanted:
        chosen = next((x for x in items if wanted == x.get("name", "").lower()), None) \
            or next((x for x in items if wanted in x.get("name", "").lower()), None)
        if not chosen:
            return f"Proyek '{name}' tidak ditemukan, {T}. Yang ada: {', '.join(x['name'] for x in items[:5])}."
    else:
        chosen = items[0]
    path = chosen.get("path", "")
    if not path or not os.path.isdir(path):
        return f"Folder proyek {chosen.get('name', '')} sudah tidak ditemukan, {T}."
    import pc_control
    pc_control.open_terminal_in(path)
    g = git_summary(path)
    chg = f" ({g['changed']} file belum di-commit)" if g["changed"] else ""
    return f"Membuka terminal di proyek {chosen['name']}{chg}, {T}."


def _loop():
    while True:
        time.sleep(CHECK_INTERVAL)
        try:
            scan_once()
        except Exception as e:
            diag.warn_once("agent_monitor.loop", "pemantau agen koding gagal", e)


def start(announce=None):
    global _started, ANNOUNCE
    if announce is not None:
        ANNOUNCE = announce
    if _started or _under_test():
        return
    _started = True
    import scheduler
    scheduler.every("agent-monitor", CHECK_INTERVAL, scan_once, initial_delay=CHECK_INTERVAL)


AI_TOOLS = [agent_status, focus_agent, agent_changes, send_to_agent, respond_to_agent, open_last_coding_project, list_coding_projects, project_status]
