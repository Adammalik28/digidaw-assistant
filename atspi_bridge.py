"""
AT-SPI2 Accessibility Tree bridge for Digidaw Instant Click (`fast_click.py`).

Uses Arch Linux's system `/usr/bin/python3` (`gi.repository.Atspi`) inside a tiny
persistent stdio JSON-lines worker so Digidaw's isolated Python venv gains fast
(~8–25 ms) access to native UI button/link/tab/icon names, ARIA labels, roles,
and screen extents across GTK, Qt, Firefox, Chromium/Electron, and Waybar — with
zero venv dependencies and strict timeouts so a misbehaving app can never stall
voice interaction.

Falls back cleanly to `None` whenever AT-SPI2 is unavailable or no confident
control matches, letting `fast_click.py` proceed to Patch Cache / RapidOCR / Vision.
"""
from __future__ import annotations

import atexit
import difflib
import json
import os
import re
import select
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

# Clickable / interactive AT-SPI role names (lowercase)
INTERACTIVE_ROLES = frozenset({
    "push button", "toggle button", "menu item", "check menu item", "radio menu item",
    "link", "page tab", "check box", "radio button", "combo box", "spin button",
    "entry", "text", "search", "icon", "list item", "tree item", "menu button",
    "split button", "switch", "slider", "tab", "button",
})
CLICK_ACTIONS = frozenset({"click", "press", "activate", "jump", "toggle", "open", "select"})

ROLE_BONUS = {
    "push button": 0.18,
    "toggle button": 0.17,
    "menu button": 0.16,
    "split button": 0.16,
    "button": 0.18,
    "link": 0.15,
    "page tab": 0.15,
    "tab": 0.15,
    "menu item": 0.14,
    "switch": 0.14,
    "check box": 0.12,
    "radio button": 0.12,
    "icon": 0.14,
    "entry": 0.10,
    "search": 0.12,
    "combo box": 0.10,
}

MIN_ATSPI_SCORE = 0.78
QUERY_TIMEOUT = 0.35
MAX_NODES = 650
WALK_BUDGET_SEC = 0.18
WORKER_IDLE_EXIT_SEC = 600.0   # exit worker cleanly after 10 min unused; respawns automatically in ~40 ms on next call

_NORM_RE = re.compile(r"[^\w\s]", re.UNICODE)
_CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

_worker_lock = threading.Lock()
_worker_proc: subprocess.Popen | None = None
_worker_disabled = False
_a11y_checked = False


def _norm(text: str) -> str:
    s = _CAMEL_RE.sub(" ", text or "")
    s = _NORM_RE.sub(" ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def _system_python() -> str | None:
    for p in ("/usr/bin/python3", shutil.which("python3")):
        if p and os.path.isfile(p):
            return p
    return None


def ensure_accessibility_bus() -> bool:
    """Ensure freedesktop `org.a11y.Status.IsEnabled` is true so GTK/Qt/Firefox/Electron expose AT-SPI2 trees."""
    global _a11y_checked
    if _a11y_checked:
        return True
    _a11y_checked = True
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return False
    gdbus = shutil.which("gdbus")
    if not gdbus:
        return False
    try:
        out = subprocess.check_output(
            [
                gdbus, "call", "--session",
                "--dest", "org.a11y.Bus",
                "--object-path", "/org/a11y/bus",
                "--method", "org.freedesktop.DBus.Properties.Get",
                "org.a11y.Status", "IsEnabled",
            ],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        )
        if "true" in out.lower():
            return True
        subprocess.run(
            [
                gdbus, "call", "--session",
                "--dest", "org.a11y.Bus",
                "--object-path", "/org/a11y/bus",
                "--method", "org.freedesktop.DBus.Properties.Set",
                "org.a11y.Status", "IsEnabled", "<true>",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        )
        return True
    except Exception:
        return False


def _kill_worker_locked() -> None:
    global _worker_proc
    if _worker_proc is not None:
        try:
            _worker_proc.kill()
            _worker_proc.wait(timeout=0.5)
        except Exception:
            pass
        _worker_proc = None


def _ensure_worker_locked() -> subprocess.Popen | None:
    global _worker_proc, _worker_disabled
    if _worker_disabled or os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return None
    if _worker_proc is not None and _worker_proc.poll() is None:
        return _worker_proc
    py = _system_python()
    if not py:
        _worker_disabled = True
        return None
    ensure_accessibility_bus()
    try:
        proc = subprocess.Popen(
            [py, "-u", str(Path(__file__).resolve()), "--worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        # Wait briefly for readiness banner
        ready, _, _ = select.select([proc.stdout], [], [], 1.2)
        if not ready:
            proc.kill()
            _worker_disabled = True
            return None
        banner = (proc.stdout.readline() or "").strip()
        if banner != "ATSPI_READY":
            proc.kill()
            _worker_disabled = True
            return None
        _worker_proc = proc
        return proc
    except Exception:
        _worker_disabled = True
        return None


def shutdown() -> None:
    with _worker_lock:
        _kill_worker_locked()


atexit.register(shutdown)


def _rpc(payload: dict, timeout: float = QUERY_TIMEOUT) -> dict | None:
    with _worker_lock:
        proc = _ensure_worker_locked()
        if proc is None or proc.stdin is None or proc.stdout is None:
            return None
        try:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            ready, _, _ = select.select([proc.stdout], [], [], timeout)
            if not ready:
                _kill_worker_locked()
                return None
            line = proc.stdout.readline()
            if not line:
                _kill_worker_locked()
                return None
            data = json.loads(line)
            return data if isinstance(data, dict) else None
        except Exception:
            _kill_worker_locked()
            return None


def fetch_nodes(
    *,
    win_pid: int = 0,
    win_class: str = "",
    win_title: str = "",
    include_shell: bool = False,
) -> list[dict]:
    """Query the AT-SPI2 worker for visible interactive UI nodes of the active window."""
    resp = _rpc(
        {
            "cmd": "nodes",
            "pid": int(win_pid or 0),
            "win_class": str(win_class or ""),
            "win_title": str(win_title or ""),
            "include_shell": bool(include_shell),
        }
    )
    if not resp or not resp.get("ok"):
        return []
    nodes = resp.get("nodes")
    return nodes if isinstance(nodes, list) else []


_REAL_FETCH_NODES = fetch_nodes


def invoke_node_action(action_ref: dict) -> bool:
    """Invoke a native AT-SPI2 action (e.g. click/press/activate) for nodes without screen geometry."""
    if not isinstance(action_ref, dict) or not action_ref.get("path"):
        return False
    resp = _rpc({"cmd": "invoke", **action_ref}, timeout=0.5)
    return bool(resp and resp.get("ok"))


def _resolve_layout_point(
    node: dict,
    win_rect: tuple[float, float, float, float] | None = None,
    monitor: dict | None = None,
) -> tuple[int, int] | None:
    """Convert AT-SPI node extents into global Hyprland layout (x, y) coordinates.
    Handles both global screen coordinates and window-relative Wayland coordinates."""
    x = float(node.get("x", 0))
    y = float(node.get("y", 0))
    w = float(node.get("w", 0))
    h = float(node.get("h", 0))
    if w <= 2 or h <= 2 or x < -500 or y < -500:
        return None
    cx = x + w * 0.5
    cy = y + h * 0.5

    if win_rect is not None:
        wx, wy, ww, wh = win_rect
        inside_global = (wx - 8 <= cx <= wx + ww + 8) and (wy - 8 <= cy <= wy + wh + 8)
        inside_local = (0 <= cx <= ww + 8) and (0 <= cy <= wh + 8)
        if not inside_global and inside_local and (wx > 20 or wy > 20):
            cx += wx
            cy += wy
        elif not inside_global and monitor is not None:
            mx, my = float(monitor.get("x", 0)), float(monitor.get("y", 0))
            mw, mh = float(monitor.get("width", 0)), float(monitor.get("height", 0))
            scale = float(monitor.get("scale", 1.0) or 1.0)
            lw, lh = mw / scale, mh / scale
            if not (mx - 8 <= cx <= mx + lw + 8 and my - 8 <= cy <= my + lh + 8):
                return None

    return int(round(cx)), int(round(cy))


def score_node(node: dict, candidates: list[str], *, want_tab: bool = False) -> tuple[float, str]:
    """Score an AT-SPI2 UI node against normalized target candidates. Returns (score, display_label)."""
    if not candidates:
        return 0.0, ""
    role = str(node.get("role") or "").lower().strip()
    actions = {str(a).lower() for a in (node.get("actions") or [])}
    is_interactive = role in INTERACTIVE_ROLES or bool(actions & CLICK_ACTIONS)
    if not is_interactive:
        return 0.0, ""

    raw_name = str(node.get("name") or "").strip()
    raw_desc = str(node.get("desc") or "").strip()
    if not raw_name and not raw_desc:
        return 0.0, ""

    best = 0.0
    best_label = raw_name or raw_desc

    for field_idx, raw_field in enumerate((raw_name, raw_desc)):
        if not raw_field:
            continue
        norm = _norm(raw_field)
        if not norm:
            continue
        compact = norm.replace(" ", "")
        words = norm.split()
        n_words = len(words)
        field_penalty = 0.0 if field_idx == 0 else 0.05

        for idx, cand in enumerate(candidates):
            if not cand:
                continue
            cand_compact = cand.replace(" ", "")
            lit_bonus = 0.04 if idx == 0 else 0.0
            s = 0.0
            if norm == cand or compact == cand_compact:
                s = 1.0 + lit_bonus
            elif re.search(rf"\b{re.escape(cand)}\b", norm):
                cand_words = len(cand.split())
                extra = max(0, n_words - cand_words)
                cov = len(cand_compact) / max(1, len(compact))
                if extra == 0 and cov >= 0.85:
                    s = 0.96 + lit_bonus
                elif extra <= 1 and n_words <= 4 and cov >= 0.30:
                    s = 0.86 + lit_bonus
                elif extra <= 2 and n_words <= 5 and cov >= 0.25:
                    s = 0.74 + lit_bonus
                else:
                    s = max(0.35, 0.56 * cov)
            elif n_words <= 3 and len(cand_compact) >= 4:
                ratio = difflib.SequenceMatcher(None, compact, cand_compact).ratio()
                if ratio >= 0.84:
                    s = 0.78 * ratio + lit_bonus
            s = max(0.0, s - field_penalty)
            if s > best:
                best = s
                best_label = raw_name or raw_desc

    if best <= 0.0:
        return 0.0, ""

    score = best + ROLE_BONUS.get(role, 0.08 if (actions & CLICK_ACTIONS) else 0.0)
    if want_tab and role in ("page tab", "tab"):
        score += 0.10
    if len((best_label or "").split()) >= 6:
        score -= 0.16
    return round(score, 3), best_label[:80]


def find_node(
    candidates: list[str],
    *,
    win_pid: int = 0,
    win_class: str = "",
    win_title: str = "",
    win_rect: tuple[float, float, float, float] | None = None,
    monitor: dict | None = None,
    want_tab: bool = False,
    nodes: list[dict] | None = None,
) -> dict | None:
    """Locate the highest-scoring AT-SPI2 UI control matching `candidates`.
    Returns `{x, y, text, role, score, source, action_ref}` or `None`."""
    if not candidates:
        return None
    if nodes is None:
        nodes = fetch_nodes(win_pid=win_pid, win_class=win_class, win_title=win_title)
    if not nodes:
        return None

    best_hit = None
    best_score = 0.0
    for node in nodes:
        sc, label = score_node(node, candidates, want_tab=want_tab)
        if sc < MIN_ATSPI_SCORE or sc <= best_score:
            continue
        pt = _resolve_layout_point(node, win_rect=win_rect, monitor=monitor)
        action_ref = node.get("action_ref")
        if pt is None and not action_ref:
            continue
        best_score = sc
        best_hit = {
            "x": pt[0] if pt is not None else None,
            "y": pt[1] if pt is not None else None,
            "text": label,
            "role": str(node.get("role") or ""),
            "score": sc,
            "source": "atspi",
            "action_ref": action_ref if isinstance(action_ref, dict) else None,
        }
    return best_hit


# ─────────────────────── System-Python AT-SPI2 Worker ───────────────────────

def _run_worker() -> int:
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except Exception:
        print("ATSPI_UNAVAILABLE", flush=True)
        return 1

    print("ATSPI_READY", flush=True)

    def _app_matches(app, pid: int, win_class: str, win_title: str, include_shell: bool) -> bool:
        try:
            aname = (app.get_name() or "").lower()
        except Exception:
            aname = ""
        if pid:
            try:
                if int(app.get_process_id()) == pid:
                    return True
            except Exception:
                pass
        wc = (win_class or "").lower()
        wt = (win_title or "").lower()
        if wc and aname and (wc in aname or aname in wc or wc.split(".")[0] in aname):
            return True
        if wt and aname and len(aname) >= 3 and aname in wt:
            return True
        if include_shell and aname in ("waybar", "swaync", "wofi", "rofi"):
            return True
        return False

    def _collect_nodes(req: dict) -> list[dict]:
        desktop = Atspi.get_desktop(0)
        if desktop is None:
            return []
        pid = int(req.get("pid") or 0)
        win_class = str(req.get("win_class") or "")
        win_title = str(req.get("win_title") or "")
        include_shell = bool(req.get("include_shell", False))

        n_apps = desktop.get_child_count()
        apps: list[tuple[int, object]] = []
        fallback_apps: list[tuple[int, object]] = []
        for idx in range(n_apps):
            try:
                app = desktop.get_child_at_index(idx)
                if app is None:
                    continue
                if _app_matches(app, pid, win_class, win_title, include_shell):
                    apps.append((idx, app))
                elif not pid and not win_class:
                    fallback_apps.append((idx, app))
            except Exception:
                continue

        chosen = apps or fallback_apps[:3]
        deadline = time.monotonic() + WALK_BUDGET_SEC
        visited = 0
        out: list[dict] = []

        for app_idx, app in chosen:
            queue = [(app, [])]
            while queue and visited < MAX_NODES and time.monotonic() < deadline:
                acc, path = queue.pop(0)
                visited += 1
                try:
                    states = acc.get_state_set()
                    if states is not None:
                        if path and not (states.contains(Atspi.StateType.SHOWING) or states.contains(Atspi.StateType.VISIBLE)):
                            continue
                except Exception:
                    pass

                try:
                    role = (acc.get_role_name() or "").lower()
                except Exception:
                    role = ""
                try:
                    name = (acc.get_name() or "").strip()
                except Exception:
                    name = ""
                try:
                    desc = (acc.get_description() or "").strip()
                except Exception:
                    desc = ""

                actions: list[str] = []
                action_idx = -1
                try:
                    act_iface = acc.get_action_iface()
                    if act_iface is not None:
                        n_act = min(6, act_iface.get_n_actions())
                        for ai in range(n_act):
                            an = (act_iface.get_action_name(ai) or "").lower().strip()
                            if an:
                                actions.append(an)
                                if action_idx < 0 and an in CLICK_ACTIONS:
                                    action_idx = ai
                except Exception:
                    pass

                if (name or desc) and (role in INTERACTIVE_ROLES or bool(set(actions) & CLICK_ACTIONS)):
                    x = y = w = h = 0
                    try:
                        comp = acc.get_component_iface()
                        if comp is not None:
                            ext = comp.get_extents(Atspi.CoordType.SCREEN)
                            x, y, w, h = int(ext.x), int(ext.y), int(ext.width), int(ext.height)
                    except Exception:
                        pass
                    out.append({
                        "name": name[:120],
                        "desc": desc[:120],
                        "role": role,
                        "actions": actions,
                        "x": x, "y": y, "w": w, "h": h,
                        "action_ref": {"app_idx": app_idx, "path": path, "action_idx": action_idx} if action_idx >= 0 else None,
                    })

                try:
                    n_ch = min(60, acc.get_child_count())
                    for ci in range(n_ch):
                        ch = acc.get_child_at_index(ci)
                        if ch is not None:
                            queue.append((ch, path + [ci]))
                except Exception:
                    pass
        return out

    def _invoke(req: dict) -> bool:
        desktop = Atspi.get_desktop(0)
        if desktop is None:
            return False
        app_idx = int(req.get("app_idx", -1))
        path = req.get("path") or []
        action_idx = int(req.get("action_idx", -1))
        if app_idx < 0 or action_idx < 0:
            return False
        try:
            acc = desktop.get_child_at_index(app_idx)
            for ci in path:
                if acc is None:
                    return False
                acc = acc.get_child_at_index(int(ci))
            if acc is None:
                return False
            act = acc.get_action_iface()
            return bool(act is not None and act.do_action(action_idx))
        except Exception:
            return False

    while True:
        ready, _, _ = select.select([sys.stdin], [], [], WORKER_IDLE_EXIT_SEC)
        if not ready:
            return 0
        line = sys.stdin.readline()
        if not line:
            return 0
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            cmd = req.get("cmd")
            if cmd == "nodes":
                print(json.dumps({"ok": True, "nodes": _collect_nodes(req)}, ensure_ascii=False), flush=True)
            elif cmd == "invoke":
                print(json.dumps({"ok": _invoke(req)}), flush=True)
            else:
                print(json.dumps({"ok": False, "error": "unknown cmd"}), flush=True)
        except Exception as e:
            print(json.dumps({"ok": False, "error": str(e)[:120]}), flush=True)
    return 0


if __name__ == "__main__":
    if "--worker" in sys.argv:
        raise SystemExit(_run_worker())
