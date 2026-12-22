"""
Media engine for DIGIDAW

1. YouTube player: a dedicated Chrome/Edge window ("DIGIDAW Media") driven through the
   Chrome DevTools Protocol. It is launched with an autoplay policy that needs no click, so
   songs start immediately and can be paused, resumed, skipped, seeked and looped exactly.
2. Media sessions: explicit play / pause / next + "now playing" for ANY app (Spotify, Firefox,
   Chrome, Media Player, ...), not just a toggle key. Windows: SMTC; Linux: MPRIS via playerctl.
3. Ducking: temporarily lowers other apps while DIGIDAW speaks or listens (PipeWire / pactl).
"""
import os
import re
import json
import time
import socket
import shutil
import asyncio
import itertools
import threading
import subprocess
import webbrowser
import urllib.parse

import requests

import config
import diag
import storage
import oscompat
import firefox_player
import linux_desktop as ld

T = config.USER_TITLE
CDP_URL = f"http://127.0.0.1:{config.MEDIA_DEBUG_PORT}"
PROFILE_DIR = config.BASE_DIR / "browser_profile_linux"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/140.0 Safari/537.36",
    "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
}

# Playback status values (shared with linux_desktop.media_sessions)
PLAYING, PAUSED = 4, 5


# ───────────────────────────── browser discovery ─────────────────────────────

_BROWSERS = {family: [] for family in ("chrome", "edge", "brave", "chromium")}


def _default_browser_family() -> str | None:
    family = ld.default_browser()
    return family if family in _BROWSERS else None


def browser_exe() -> str | None:
    """Chromium browser used for the media player and the HUD (config, then default, then any)."""
    order = [config.MEDIA_BROWSER] if config.MEDIA_BROWSER in _BROWSERS else []
    default = _default_browser_family()
    if default and default not in order:
        order.append(default)
    order += [f for f in ("chrome", "edge", "brave", "chromium") if f not in order and f in _BROWSERS]
    for family in order:
        command = ld.browser_command(family)
        if command:
            return shutil.which(command)
    return None


# ───────────────────────── Chrome DevTools Protocol ─────────────────────────

class _Tab:
    """Minimal synchronous DevTools client for one browser tab."""

    def __init__(self, ws_url: str):
        from websockets.sync.client import connect
        try:
            self._ws = connect(ws_url, max_size=None, open_timeout=5, proxy=None)
        except TypeError:  # older websockets without proxy support
            self._ws = connect(ws_url, max_size=None, open_timeout=5)
        self._ids = itertools.count(1)

    def call(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
        msg_id = next(self._ids)
        self._ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError(method)
            msg = json.loads(self._ws.recv(timeout=remaining))
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise RuntimeError(msg["error"].get("message", "CDP error"))
                return msg.get("result", {})

    def js(self, expression: str, await_promise: bool = False):
        """Evaluate JS as if triggered by a real user gesture (so play()/fullscreen are allowed)."""
        result = self.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True,
            "userGesture": True, "awaitPromise": await_promise,
        })
        if "exceptionDetails" in result:
            return None
        return result.get("result", {}).get("value")

    def close(self):
        try:
            self._ws.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


_alive_cache = [0.0, False]


def _firefox() -> bool:
    """Play YouTube in the Firefox player? Only when chosen explicitly: remote-controlled Firefox reports
    navigator.webdriver = true, and YouTube then restarts every song after ~45 s. 'auto' uses a Chromium browser."""
    if not firefox_player.available():
        return False
    return config.MEDIA_BROWSER == "firefox"


def _tab(target: dict):
    return firefox_player.Tab(target) if _firefox() else _Tab(_ws_url(target))


def _alive() -> bool:
    """Is the DIGIDAW media browser running? (A refused connection on Windows can take ~2 s,
    so probe with a short socket timeout and cache the answer briefly.)"""
    if _firefox():
        return firefox_player.alive()
    if time.time() - _alive_cache[0] < 1.5:
        return _alive_cache[1]
    port = int(CDP_URL.rsplit(":", 1)[1])
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            alive = True
    except OSError:
        alive = False
    _alive_cache[:] = [time.time(), alive]
    return alive


def _pages() -> list[dict]:
    try:
        return [t for t in requests.get(CDP_URL + "/json/list", timeout=2).json() if t.get("type") == "page"]
    except (requests.RequestException, ValueError):
        return []


def _ws_url(target: dict) -> str:
    return target.get("webSocketDebuggerUrl") or \
        f"ws://127.0.0.1:{config.MEDIA_DEBUG_PORT}/devtools/page/{target['id']}"


def _player_target() -> dict | None:
    if _firefox():
        return firefox_player.player_target()
    pages = _pages()
    for marker in ("youtube.com/watch", "youtube.com"):
        for t in pages:
            if marker in t.get("url", ""):
                return t
    return None


def _launch(url: str) -> dict:
    if _firefox():
        return firefox_player.launch(url)
    exe = browser_exe()
    if not exe:
        raise RuntimeError("Chrome/Edge tidak ditemukan")
    PROFILE_DIR.mkdir(exist_ok=True)
    subprocess.Popen(
        oscompat.scope_cmd([
            exe, f"--remote-debugging-port={config.MEDIA_DEBUG_PORT}", f"--user-data-dir={PROFILE_DIR}",
            "--autoplay-policy=no-user-gesture-required", "--no-first-run", "--no-default-browser-check",
            "--hide-crash-restore-bubble", "--disable-features=Translate", *config.MEDIA_BROWSER_ARGS,
            "--password-store=basic",
            "--new-window", url]),
        **oscompat.detached(),
    )
    for _ in range(80):  # up to ~20 s for a cold browser start
        time.sleep(0.25)
        _alive_cache[0] = 0.0   # force a fresh probe
        if _alive():
            target = _player_target()
            if target:
                return target
    raise RuntimeError("browser media tidak merespons")


def _new_tab(url: str) -> dict:
    if _firefox():
        return firefox_player.new_tab(url)
    r = requests.put(CDP_URL + "/json/new?" + urllib.parse.quote(url, safe=""), timeout=5)
    r.raise_for_status()
    return r.json()


_STATUS_JS = r"""(() => {
  const v = document.querySelector('video.html5-main-video') || document.querySelector('video');
  if (!v) return {url: location.href, ready: false};
  const p = document.getElementById('movie_player');
  const d = (p && p.getVideoData) ? p.getVideoData() : {};
  return {url: location.href, ready: true, paused: v.paused, ended: v.ended,
          time: v.currentTime || 0, duration: isFinite(v.duration) ? v.duration : 0,
          title: d.title || document.title.replace(/ - YouTube$/, ''), author: d.author || '',
          ad: !!document.querySelector('#movie_player.ad-showing'), loop: v.loop};
})()"""

_SETUP_JS = r"""(() => {
  if (window.__digidawTimer) return true;
  window.__digidawTimer = setInterval(() => {
    if (!%s) return;
    const skip = document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern');
    if (skip) skip.click();
  }, 700);
  return true;
})()""" % ("true" if config.YOUTUBE_AUTO_SKIP_ADS else "false")

# the Skip button when there is one; otherwise jump to the end of the ad (also works for unskippable ads)
_SKIP_AD_JS = r"""(() => {
  const skip = document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern');
  if (skip) { skip.click(); return 'button'; }
  const v = document.querySelector('video');
  if (v && isFinite(v.duration)) { v.currentTime = v.duration; return 'seek'; }
  return false;
})()"""
# apps that report "playing" over MPRIS / SMTC without being music (a voice note, a call ringing)
# not music: chat apps and social video feeds (a TikTok tab "plays" all the time) are never "the music" to resume
CHAT_APPS = re.compile(r"whats\s?app|whatsie|telegram|discord|signal|messenger|slack|tiktok|instagram|facebook|"
                       r"reels|shorts", re.IGNORECASE)

_PLAY_JS = "(() => { const v = document.querySelector('video'); if (!v) return false; " \
           "return v.play().then(() => true).catch(() => false); })()"


def _ensure_playing(tab: _Tab, video_id: str, timeout: float = 15) -> dict | None:
    """Wait until the new video is loaded, then make sure it is actually playing."""
    deadline = time.time() + timeout
    info = None
    while time.time() < deadline:
        info = tab.js(_STATUS_JS)
        if info and info.get("ready") and video_id in info.get("url", ""):
            tab.js(_SETUP_JS)
            if info["paused"] and not info["ended"]:
                tab.js(_PLAY_JS, await_promise=True)
            elif info["time"] > 0.3 or info["ad"]:
                return info
        time.sleep(0.4)
    return info


def _open_in_player(url: str, video_id: str, wait: bool = True) -> dict | None:
    if not _firefox() and firefox_player._pids():
        # a Firefox player from before (MEDIA_BROWSER was firefox) still holds the debug port: Chrome can't use it
        firefox_player.restart_player()
        _alive_cache[0] = 0.0
    target = _player_target() if _alive() else None
    if target or _alive():           # (finding the tab may have closed a stuck player: then start a new one)
        target = target or _new_tab(url)
        with _tab(target) as tab:
            if video_id not in target.get("url", "") or "list=RD" in url:
                tab.call("Page.navigate", {"url": url})
            if config.MEDIA_BRING_TO_FRONT:
                tab.call("Page.bringToFront")
            return _ensure_playing(tab, video_id)
    target = _launch(url)
    if not wait:
        threading.Thread(target=_ensure_after_launch, args=(target, video_id), daemon=True).start()
        return None
    with _tab(target) as tab:
        return _ensure_playing(tab, video_id)


def _ensure_after_launch(target: dict, video_id: str):
    try:
        with _tab(target) as tab:
            _ensure_playing(tab, video_id)
    except Exception as e:
        print(f"[media] {e}")


def _yt_js(expression: str, await_promise: bool = False):
    """Run JS in the DIGIDAW YouTube tab. Returns None if the player isn't open."""
    if not _alive():
        return None
    target = _player_target()
    if not target:
        return None
    try:
        with _tab(target) as tab:
            return tab.js(expression, await_promise)
    except Exception:
        return None


def _yt_status() -> dict | None:
    info = _yt_js(_STATUS_JS)
    return info if info and info.get("ready") else None


# ───────────────────────── Windows media sessions (SMTC) ─────────────────────────

# Windows' media-session service can stop answering, and awaiting it then blocks the whole thread
# (asyncio timeouts never fire). So every call runs on a dedicated SMTC thread with a hard timeout;
# a stuck thread is abandoned and SMTC is skipped for a while. The session manager is requested once
# and reused, and code that must never wait (voice loop, HUD) reads a snapshot kept fresh by a poller.

SMTC_TIMEOUT = 3.0
SMTC_RETRY_AFTER = 30.0


# ─────────────────────── MPRIS (Linux system media sessions) ───────────────────────

_session_cache: list = [0.0, None]   # [updated_at, sessions]
_last_active: dict[str, float] = {}  # player -> last time it was seen playing


def smtc_sessions(timeout: float = SMTC_TIMEOUT) -> list[dict] | None:
    """All MPRIS media sessions, current one first. None if playerctl/MPRIS isn't available right now."""
    sessions = ld.media_sessions(timeout)
    if sessions is not None:
        for s in sessions:
            s["app"] = ld.player_label(s["aumid"])
            if s["status"] == PLAYING:
                _last_active[s["aumid"]] = time.time()
        # "current" = playing now, else the player that played most recently
        sessions.sort(key=lambda s: (s["status"] != PLAYING, -_last_active.get(s["aumid"], 0)))
        _session_cache[:] = [time.time(), sessions]
    return sessions


def cached_sessions(max_age: float = 6.0) -> list[dict] | None:
    """Last known sessions without waiting (None if unknown / too old)."""
    updated, sessions = _session_cache
    return sessions if sessions is not None and time.time() - updated <= max_age else None


def start_monitor(interval: float = 2.0):
    """Keep the session snapshot fresh in the background."""
    import scheduler
    scheduler.every("smtc-poller", interval, smtc_sessions, initial_delay=0.0, async_io=True, lane="fast")


def _smtc(action: str, only_status: int | None = None, aumids: list[str] | None = None,
          current_only: bool = False) -> list[str] | None:
    """Apply an action to matching MPRIS sessions. Returns affected player IDs."""
    return _mpris(action, only_status, aumids, current_only)


def _mpris(action: str, only_status: int | None, aumids: list[str] | None, current_only: bool) -> list[str] | None:
    """Linux version of _smtc through playerctl. The 'current' player is the playing one, else the one that
    played last (chat apps such as WhatsApp are never media players here, see linux_desktop.NOT_MEDIA)."""
    sessions = smtc_sessions()
    if sessions is None:
        return None
    if current_only:
        sessions = sessions[:1]
    done = []
    for s in sessions:
        if aumids is not None and s["aumid"] not in aumids:
            continue
        if only_status is not None and s["status"] != only_status:
            continue
        if ld.media_action(s["aumid"], action):
            done.append(s["aumid"])
    return done


# The next song in Digidaw's own player. The player's own nextVideo() first: clicking the button stopped doing anything (11 Nov, the title was the
# same 6 s later, with the button there and enabled). Then the button's link, then the first related video.
_NEXT_JS = """(() => {
  const p = document.getElementById('movie_player');
  const pl = p && typeof p.getPlaylist === 'function' ? p.getPlaylist() : null;
  const idx = p && typeof p.getPlaylistIndex === 'function' ? p.getPlaylistIndex() : -1;
  if (p && typeof p.nextVideo === 'function' && pl && pl.length > 0 && idx + 1 < pl.length) { p.nextVideo(); return 'api'; }
  const b = document.querySelector('.ytp-next-button');
  if (b && b.getAttribute('aria-disabled') !== 'true') { if (b.href) { location.href = b.href; return 'link'; } b.click(); return 'button'; }
  const r = document.querySelector('ytd-playlist-panel-video-renderer[selected] + ytd-playlist-panel-video-renderer a[href*="/watch?v="], yt-lockup-view-model a[href*="/watch?v="], ytd-compact-video-renderer a#thumbnail, #related a[href*="/watch?v="], a.ytp-endscreen-next');
  if (r) { if (r.href) { location.href = r.href; return 'related-link'; } r.click(); return 'related'; }
  return '';
})()"""

_NEXT_URL_JS = """(() => {
  const b = document.querySelector('.ytp-next-button');
  if (b && b.getAttribute('aria-disabled') !== 'true' && b.href && b.href !== location.href) return b.href;
  const r = document.querySelector('ytd-playlist-panel-video-renderer[selected] + ytd-playlist-panel-video-renderer a[href*="/watch?v="], yt-lockup-view-model a[href*="/watch?v="], ytd-compact-video-renderer a#thumbnail, #related a[href*="/watch?v="], a.ytp-endscreen-next');
  return (r && r.href && r.href !== location.href) ? r.href : '';
})()"""


def _ensure_yt_advanced(old_url: str):
    """Wayland freezes requestAnimationFrame on occluded/unfocused Chrome workspaces, so p.nextVideo() can stall
    until focused. Verify after 1.1s that the URL actually changed; if not, navigate directly via CDP Page.navigate."""
    time.sleep(1.1)
    try:
        cur = _yt_status()
        if not cur or cur.get("url") != old_url:
            return
        next_url = _yt_js(_NEXT_URL_JS) or ""
        if not next_url:
            vid = youtube_id(old_url)
            nxt = _mix_after(vid) if vid else None
            if nxt:
                next_url = f"https://www.youtube.com/watch?v={nxt['id']}&list=RD{vid}"
        if not next_url:
            return
        target = _player_target()
        if not target:
            return
        next_vid = youtube_id(next_url)
        with _tab(target) as tab:
            tab.call("Page.navigate", {"url": next_url})
            if next_vid:
                _ensure_playing(tab, next_vid, timeout=8)
    except Exception:
        pass


def _player_without_next(action: str) -> dict | None:
    """The current player, when it says it has no next / previous track (a single YouTube video in the user's own browser)."""
    sessions = smtc_sessions() or []
    if not sessions or ld.media_can_go(sessions[0]["aumid"], action) is not False:
        return None
    return sessions[0]


def _mix_after(video_id: str) -> dict | None:
    """The song YouTube would play after this one: the second of its mix. {"id", "title"} or None."""
    try:
        html = _http.get("https://www.youtube.com/watch", params={"v": video_id, "list": f"RD{video_id}"}, headers=HEADERS, timeout=8).text
    except requests.RequestException:
        return None
    for m in re.finditer(r'"playlistPanelVideoRenderer":\{', html):
        chunk = html[m.end(): m.end() + 4000]
        found = re.search(r'"videoId":"([\w-]{11})"', chunk)
        if not found or found[1] == video_id:
            continue
        t = re.search(r'"simpleText":"((?:[^"\\]|\\.)*)"', chunk)
        try:
            title = json.loads(f'"{t.group(1)}"') if t else ""
        except ValueError:
            title = ""
        return {"id": found[1], "title": title}
    return None


def _next_from_browser_tab(session: dict) -> str:
    """"ganti musik" with the music in a YouTube tab of the user's own browser: that tab can't be told to go on (no next track over MPRIS, and
    a key sent to an unfocused Firefox doesn't arrive, tried 11 Nov). The tab is paused and the next song of its mix plays in Digidaw's own
    player, where "next" works from then on."""
    video_id = youtube_id(ld.media_url(session["aumid"]))
    following = _mix_after(video_id) if video_id else None
    if not following:
        return f"{session['app']} tidak punya lagu berikutnya, dan lagu sejenisnya tidak bisa saya ambil, {T}. Sebutkan lagu yang ingin diputar."
    ld.media_action(session["aumid"], "pause")
    _last_video.update(id=following["id"], title=following["title"], at=time.time())
    _last_paused.clear()
    url = f"https://www.youtube.com/watch?v={following['id']}&list=RD{video_id}"
    if session["aumid"].startswith("firefox") and shutil.which("firefox"):
        if not config.MEDIA_NEXT_MAY_OPEN_TAB:
            ld.media_action(session["aumid"], "play")
            return (f"Lagu di Firefox belum bisa saya ganti, {T}: tab YouTube-nya sedang tidak tampil di jendela Firefox. "
                    f"Tampilkan tab itu, lalu ucapkan ganti musik lagi.")
        return _next_in_firefox(session, url, following)
    threading.Thread(target=_play_in_background, args=(url, following["id"], following["title"] or "lagu berikutnya"), daemon=True).start()
    return f"Lagu berikutnya, {following['title']}, saya putar di pemutar Digidaw, {T}." if following["title"] else f"Lagu berikutnya saya putar di pemutar Digidaw, {T}."


TAB_CHANGES_WITHIN = 5.0


def _keys_allowed() -> bool:
    """Never while the tests run: they read the real players of this machine, and a key would land in the user's browser."""
    return os.environ.get("SDL_AUDIODRIVER") != "dummy"


def _key_in_browser_tab(session: dict, action: str) -> bool:
    """YouTube's own Shift+N / Shift+P in the tab that plays, in the user's own browser: the song changes in that tab, nothing new is opened
    (what the user asked for, 11 Nov). The key only arrives in a focused window whose shown tab is that video (unfocused: nothing, tried
    three times), so the window gets the focus for a moment and the user's window gets it back. True only when the title really changed."""
    if not session.get("title") or not _keys_allowed():
        return False
    family = session["aumid"].split(".")[0].lower()
    shown = [w for w in ld.windows() if family in (w.get("class") or "").lower()]
    window = next((w for w in shown if session["title"].lower() in (w.get("title") or "").lower()), None) or \
        next((w for w in shown if "youtube" in (w.get("title") or "").lower()), None)      # (the window's title lags a moment behind the song's)
    if not window:
        return False                         # another tab is in front there: the key would go to that one
    back = ld.active_address()
    try:
        if back != window["hwnd"]:
            ld.focus(window["hwnd"])
            time.sleep(0.4)
        ld.send_keys(["shift", "n"] if action == "next" else ["alt", "left"], window["hwnd"])     # (Shift+P only works inside a playlist, tried)
        time.sleep(0.3)
    finally:
        if back and back != window["hwnd"]:
            ld.focus(back)
    until = time.time() + TAB_CHANGES_WITHIN
    while time.time() < until:
        time.sleep(0.4)
        now = next((s for s in ld.media_sessions() or [] if s["aumid"] == session["aumid"]), None)
        if now and now["title"] and now["title"] != session["title"]:
            return True
    return False


def _mpris_track_changed(aumid: str, old_title: str, wait_sec: float) -> bool:
    deadline = time.time() + wait_sec
    while time.time() < deadline:
        time.sleep(0.35)
        now = next((s for s in (ld.media_sessions() or []) if s["aumid"] == aumid), None)
        if now and now.get("title") and now["title"] != old_title:
            return True
    return False


def _advance_unfocused_browser(session: dict, action: str) -> bool:
    """When an unfocused browser (Firefox/Chrome on Wayland) accepts MPRIS `next` with exit code 0 but keeps playing
    the exact same song until focused: briefly lend focus to the music window, re-trigger MPRIS + YouTube key if shown,
    and restore the user's original workspace & window."""
    if not session.get("title") or not _keys_allowed():
        return False
    aumid = session["aumid"]
    old_title = session["title"]
    family = aumid.split(".")[0].lower()
    shown = [w for w in ld.windows() if family in (w.get("class") or "").lower()]
    if not shown:
        return False
    tab_visible = next(
        (w for w in shown if old_title.lower() in (w.get("title") or "").lower()
         or re.search(r"youtube|spotify|soundcloud|music", w.get("title") or "", re.IGNORECASE)),
        None,
    )
    window = tab_visible or (shown[0] if len(shown) == 1 else None)
    if not window:
        return False
    prev_ws = ld.active_workspace()
    back = ld.active_address()
    try:
        if back != window["hwnd"]:
            ld.focus(window["hwnd"])
            time.sleep(0.32)
        ld.media_action(aumid, action)
        if _mpris_track_changed(aumid, old_title, 0.9):
            return True
        if tab_visible is not None:
            ld.send_keys(["shift", "n"] if action == "next" else ["alt", "left"], window["hwnd"])
            time.sleep(0.30)
    finally:
        if prev_ws and ld.active_workspace() != prev_ws:
            ld.switch_workspace(prev_ws)
        if back and back != window["hwnd"]:
            ld.focus(back)
    return _mpris_track_changed(aumid, old_title, TAB_CHANGES_WITHIN)


BROWSER_CLASS_RE = re.compile(r"firefox|chrom|brave|vivaldi|librewolf|zen", re.IGNORECASE)


def youtube_window() -> dict | None:
    """The user's own browser window whose shown tab is a YouTube page, the one used last first."""
    return next((w for w in ld.windows() if BROWSER_CLASS_RE.search(w.get("class") or "")
                 and re.search(r"youtube", w.get("title") or "", re.IGNORECASE)), None)


_NATIVE_F_STREAM_RE = re.compile(r"\b(?:netflix|twitch|bilibili|vimeo|disney\+?|hotstar)\b", re.IGNORECASE)
_WEB_VIDEO_STREAM_RE = re.compile(
    r"\b(?:lk21|layarkaca|nonton|sub\s+indo|vidio|viu|iqiyi|wetv|prime\s+video|anime|movie|film|episode|streaming)\b",
    re.IGNORECASE,
)


def web_video_window() -> tuple[dict, str] | None:
    """Front browser window showing a non-YouTube video/streaming page: returns (window, 'key'|'click') or None."""
    if not _keys_allowed():
        return None
    active = ld.active_address()
    if not active:
        return None
    win = next((w for w in ld.windows() if w.get("hwnd") == active and BROWSER_CLASS_RE.search(w.get("class") or "")), None)
    if not win:
        return None
    title = win.get("title") or ""
    if _NATIVE_F_STREAM_RE.search(title):
        return win, "key"
    if _WEB_VIDEO_STREAM_RE.search(title):
        return win, "click"
    return None


def _fullscreen_elsewhere() -> str:
    """"full screen" without Digidaw's player: an already-fullscreen non-browser app (e.g. Kitty terminal) exits fullscreen first;
    YouTube / native-F players get key F; embedded web players (e.g. LK21) click the on-screen fullscreen button in one shot;
    non-video windows fall back to maximize."""
    active_win = ld.active_window() if hasattr(ld, "active_window") else None
    if active_win and active_win.get("fullscreen", 0) and not BROWSER_CLASS_RE.search(active_win.get("class") or ""):
        if hasattr(ld, "dispatch") and ld.dispatch("fullscreenstate", "0 0"):
            return f"Keluar dari layar penuh, {T}."
    window = youtube_window()
    if window and _keys_allowed():
        if ld.active_address() != window["hwnd"]:
            ld.focus(window["hwnd"])
            time.sleep(0.3)
        if ld.send_keys(["f"], window["hwnd"]):
            return f"Layar penuh YouTube diubah, {T}."
    if window:
        return f"Layar penuh YouTube diubah, {T}."      # (the tests: no key reaches the user's browser)
    web_video = web_video_window()
    if web_video:
        vwin, mode = web_video
        if mode == "key" and _keys_allowed():
            if ld.send_keys(["f"], vwin["hwnd"]):
                return f"Layar penuh diubah, {T}."
        if mode == "click":
            import screen_agent
            return screen_agent.click_on_screen("tombol full screen")
    import brain
    return str(brain.TOOL_MAP["window_action"](action="maximize"))


FIREFOX_STARTS_WITHIN = 6.0


def _next_in_firefox(session: dict, url: str, following: dict) -> str:
    """The user listens in their own Firefox and wants the next song there, not in Digidaw's Chrome player (asked 11 Nov). A tab of an ordinary
    Firefox can't be steered from outside (keys only reach the active tab of a focused window, tried), so the next song opens there as a new
    tab, in its mix: a playlist has a next track over MPRIS, so from then on "ganti musik" works inside that tab. Whether it really started is
    looked at before saying so: Firefox doesn't let a tab opened from outside play sound unless youtube.com is allowed to autoplay."""
    try:
        subprocess.Popen(oscompat.scope_cmd(["firefox", url]), **oscompat.detached())
    except OSError as e:
        return f"Firefox tidak bisa saya buka untuk lagu berikutnya, {T}: {e}."
    title = following["title"] or "lagu berikutnya"
    until = time.time() + FIREFOX_STARTS_WITHIN
    while time.time() < until:
        time.sleep(0.5)
        for s in ld.media_sessions() or []:
            if s["aumid"].startswith("firefox") and s["status"] == PLAYING and s["title"] != session.get("title"):
                return f"Lagu berikutnya di Firefox, {title}, {T}."
    return (f"{title} sudah saya buka di tab baru Firefox, {T}, tapi belum mulai berbunyi. Firefox menahan putar otomatis: izinkan sekali di "
            f"ikon gembok YouTube, Putar Otomatis, Izinkan Audio dan Video.")


def _press_media_key(vk: int):
    ld.media_key({0xB0: "next", 0xB1: "previous"}.get(vk, "toggle"))


# ─────────────────────────────── YouTube search ───────────────────────────────

_http = requests.Session()        # keeps the connection to YouTube warm between searches
_search_cache: dict[str, tuple[float, list]] = {}
_DEFAULT_SONG_CACHE_FILE = config.STATE_DIR / "data" / "songs.json"
SONG_CACHE_FILE = _DEFAULT_SONG_CACHE_FILE
SONG_CACHE_MAX = 150
FRESH_SONG_RE = re.compile(r"\b(?:lagu baru|versi lain|yang lain|cover lain|live)\b", re.IGNORECASE)


def _song_cache_enabled() -> bool:
    return not (os.environ.get("SDL_AUDIODRIVER") == "dummy" and SONG_CACHE_FILE == _DEFAULT_SONG_CACHE_FILE)


def _norm_song(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())).strip()


def _load_song_cache() -> dict[str, dict]:
    if not _song_cache_enabled():
        return {}
    data = storage.load_json(SONG_CACHE_FILE, {})
    return data if isinstance(data, dict) else {}


def remember_song(query: str, video: dict):
    """Persist played YouTube song metadata so favourite/repeated requests start in < 5 ms even if YouTube search lags."""
    if not _song_cache_enabled() or not video or not video.get("id"):
        return
    vid = str(video["id"]).strip()
    title = str(video.get("title") or query or "").strip()
    if not vid or not title:
        return
    q_norm = _norm_song(query)
    songs = _load_song_cache()
    entry = songs.get(vid) or {"id": vid, "title": title, "channel": str(video.get("channel") or ""),
                               "seconds": int(video.get("seconds") or 0), "count": 0, "last": 0.0, "queries": []}
    entry["title"] = title or entry["title"]
    if video.get("channel"):
        entry["channel"] = str(video["channel"])
    if video.get("seconds"):
        entry["seconds"] = int(video["seconds"])
    entry["count"] = int(entry.get("count") or 0) + 1
    entry["last"] = round(time.time(), 1)
    queries = list(entry.get("queries") or [])
    if q_norm and q_norm not in queries:
        queries.append(q_norm)
        del queries[:-12]
    entry["queries"] = queries
    songs[vid] = entry
    if len(songs) > SONG_CACHE_MAX:
        keep = sorted(songs.values(), key=lambda e: (e.get("count", 0) > 2, e.get("last", 0.0)), reverse=True)[:SONG_CACHE_MAX]
        songs = {e["id"]: e for e in keep}
    try:
        SONG_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        storage.save_json(SONG_CACHE_FILE, songs)
    except OSError:
        pass


def find_cached_song(query: str) -> dict | None:
    """Instant local lookup for previously played songs matching `query`."""
    if not _song_cache_enabled() or VIDEO_WORDS.search(query or "") or FRESH_SONG_RE.search(query or ""):
        return None
    q = _norm_song(query)
    words = [w for w in q.split() if len(w) >= 2]
    if not words:
        return None
    songs = _load_song_cache()
    if not songs:
        return None
    best_score, best_entry = None, None
    for entry in songs.values():
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        t_norm = _norm_song(entry.get("title", ""))
        c_norm = _norm_song(entry.get("channel", ""))
        queries = set(entry.get("queries") or ())
        hay_words = set(f"{t_norm} {c_norm}".split())
        exact_q = q in queries or q == t_norm
        # Require either an exact remembered query or every query word (>=5 chars total) present in title/channel
        if not exact_q and (len(q) < 5 or not all(w in hay_words for w in words)):
            continue
        phrase_hit = q in t_norm
        score = (exact_q, phrase_hit, int(entry.get("count") or 0), float(entry.get("last") or 0.0))
        if best_score is None or score > best_score:
            best_score, best_entry = score, entry
    return dict(best_entry) if best_entry else None


def _parse_ytdlp_json(raw: str, limit: int = 5) -> list[dict]:
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return []
    out = []
    for item in (data.get("entries") or []):
        if not isinstance(item, dict):
            continue
        vid = str(item.get("id") or "").strip()
        if len(vid) != 11:
            continue
        out.append({
            "id": vid,
            "title": str(item.get("title") or "").strip(),
            "seconds": int(float(item.get("duration") or 0)),
            "channel": str(item.get("channel") or item.get("uploader") or "").strip(),
        })
        if len(out) >= limit:
            break
    return out


def _run_ytdlp(query: str, limit: int = 5) -> list[dict]:
    """Fallback YouTube search via yt-dlp CLI when YouTube HTML scraping returns empty or times out."""
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return []
    import shutil
    exe = shutil.which("yt-dlp")
    if not exe:
        return []
    try:
        proc = subprocess.run(
            [exe, "--flat-playlist", "--dump-single-json", "--no-warnings", "--no-playlist", f"ytsearch{limit}:{query}"],
            capture_output=True, text=True, timeout=8,
        )
        if proc.returncode == 0 and proc.stdout:
            return _parse_ytdlp_json(proc.stdout, limit=limit)
    except (OSError, subprocess.SubprocessError):
        pass
    return []


def _search_youtube(query: str, limit: int = 5) -> list[dict]:
    key = query.lower().strip()
    cached = _search_cache.get(key)
    if cached and time.time() - cached[0] < 6 * 3600:
        return cached[1]
    html = ""
    http_err = None
    try:
        html = _http.get("https://www.youtube.com/results", params={"search_query": query},
                         headers=HEADERS, timeout=8).text
    except requests.RequestException as e:
        http_err = e
    results = []
    for m in re.finditer(r'"videoRenderer":\{"videoId":"([\w-]{11})"', html):
        chunk = html[m.end(): m.end() + 5000]
        t = re.search(r'"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"', chunk)
        try:
            title = json.loads(f'"{t.group(1)}"') if t else ""
        except ValueError:
            title = ""
        length = re.search(r'"lengthText":\{.*?"simpleText":"([\d:.]+)"', chunk[:3000])
        owner = re.search(r'"(?:ownerText|longBylineText)":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"', chunk)
        seconds = 0
        for part in re.split(r"[:.]", length.group(1)) if length else []:
            seconds = seconds * 60 + int(part or 0)
        results.append({"id": m.group(1), "title": title, "seconds": seconds,
                        "channel": owner.group(1) if owner else ""})
        if len(results) >= limit:
            break
    if not results and html:  # page layout changed: fall back to any video id
        ids = list(dict.fromkeys(re.findall(r'"videoId":"([\w-]{11})"', html)))
        results = [{"id": i, "title": ""} for i in ids[:limit]]
    if not results or all(not r.get("title") for r in results):
        fallback = _run_ytdlp(query, limit=limit)
        if fallback:
            results = fallback
        elif http_err is not None and not results:
            raise http_err
    if results:
        _search_cache[key] = (time.time(), results)
        if len(_search_cache) > 200:
            _search_cache.pop(next(iter(_search_cache)))
    return results


# "putar <x>" is nearly always a song: among the top results prefer what looks like one, unless the user asked
# for a video ("putar video cara masak", "putar podcast …")
VIDEO_WORDS = re.compile(r"\b(?:video|tutorial|cara|podcast|berita|news|film|movie|trailer|vlog|review|kuliah|materi|"
                         r"episode|eps|siaran|live|dokumenter|documentary|ceramah|kajian|resep|gameplay|walkthrough)\b",
                         re.IGNORECASE)
# in a title, "video"/"live" are often part of a song ("Official Video", "Live Lounge"): only these say "not music"
NOT_MUSIC_RE = re.compile(r"\b(?:tutorial|cara|podcast|berita|news|trailer|vlog|review|reaction|kuliah|materi|episode|"
                          r"eps|dokumenter|documentary|ceramah|kajian|resep|gameplay|walkthrough|penjelasan|teori|"
                          r"parodi|kata-kata|motivasi)\b", re.IGNORECASE)
MUSIC_CHANNEL_RE = re.compile(r" - Topic$|vevo|records|music|musik|official", re.IGNORECASE)
SONG_HINT_RE = re.compile(r"official|audio|lyric|lirik|music|musik|\bmv\b|\bft\.?|feat|remix|cover|acoustic|akustik|"
                          r"\blagu\b|\bsong\b|karaoke|sped up|slowed|playlist|lofi|kompilasi|full album", re.IGNORECASE)


def _song_score(r: dict) -> float:
    score = 0.0
    seconds, title = r.get("seconds", 0), r.get("title", "")
    if 90 <= seconds <= 480:
        score += 2
    elif seconds > 900:
        score -= 2                      # a lecture … or a long music compilation (the title tells which)
    elif seconds > 480 or not seconds:
        score -= 1                      # rather long for a song / a live stream
    if SONG_HINT_RE.search(title):
        score += 2
    elif " - " in title:
        score += 1                      # "Artist - Title" (but also "Speaker - Topic")
    if MUSIC_CHANNEL_RE.search(r.get("channel", "")):
        score += 2
    if NOT_MUSIC_RE.search(title):
        score -= 3
    return score


def _looks_musical(r: dict) -> bool:
    return bool((SONG_HINT_RE.search(r.get("title", "")) or MUSIC_CHANNEL_RE.search(r.get("channel", "")))
                and not NOT_MUSIC_RE.search(r.get("title", "")))


def _pick_song(query: str, results: list[dict]) -> dict:
    """The most song-like of the first results (an earlier one wins a near tie: YouTube's order matters).
    When none looks like a song ("konsumen" -> lectures), search once more as "<query> song"."""
    if VIDEO_WORDS.search(query):
        return results[0]
    ranked = lambda rs: max(enumerate(rs), key=lambda ir: _song_score(ir[1]) - ir[0] * 0.5)[1]
    best = ranked(results[:5])
    if any(_looks_musical(r) for r in results[:5]):
        return best
    try:
        more = _search_youtube(f"{query} song")
    except requests.RequestException:
        more = []
    if more and _song_score(ranked(more[:5])) > _song_score(best):
        return ranked(more[:5])
    return best


# ─────────────────────────────── public skills ───────────────────────────────

_last_paused: list[str] = []   # sessions DIGIDAW paused, so "lanjutkan" resumes the right thing
STATE_FILE = config.STATE_DIR / "media_state.json"


_last_video = {"id": "", "title": "", "at": 0.0}
_played: list[str] = []        # what was asked for lately, for "lagu sebelumnya" once the player is gone


def last_video(max_age: float = 3600) -> tuple[str, str] | None:
    """(address, title) of the last video Digidaw started, while that is recent."""
    if not _last_video["id"] or time.time() - _last_video["at"] > max_age:
        return None
    import alarm_sounds
    return f"https://www.youtube.com/watch?v={_last_video['id']}", alarm_sounds._clean_title(_last_video["title"])


def like_song() -> str:
    """Remember the song playing now as a favourite ("simpan lagu ini", "tambah ke favorit"): "putar lagu favorit" plays it."""
    import habits
    now = snapshot()
    title = (now.get("title") or "").strip()
    if not title:
        return f"Belum ada lagu yang diputar, {T}."
    habits.like("music", title)
    return f"{title} saya simpan sebagai lagu favorit, {T}."


def _last_query() -> str:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8")).get("last_query", "")
    except (OSError, ValueError):
        return ""


def _remember_query(query: str):
    try:
        storage.save_json(STATE_FILE, {"last_query": query})
    except OSError:
        pass


def play_youtube(query: str, mix: bool = False) -> str:
    """Play a song or video on YouTube immediately — it auto-plays, no click needed.
    Set mix=True for a continuous YouTube Mix of similar songs (e.g. 'putar playlist lagu galau',
    'putar lagu-lagu Tulus')."""
    video = find_cached_song(query)
    if video is None:
        try:
            results = _search_youtube(query)
        except requests.RequestException:
            results = []
        if not results:
            oscompat.open_url("https://www.youtube.com/results?search_query=" + urllib.parse.quote(query))
            return f"Saya tidak bisa mengambil hasil YouTube, jadi saya buka pencariannya, {T}."
        video = _pick_song(query, results)
    remember_song(query, video)
    _remember_query(query)
    _played.append(query)
    del _played[:-6]
    _last_video.update(id=video["id"], title=video["title"] or query, at=time.time())
    url = f"https://www.youtube.com/watch?v={video['id']}" + (f"&list=RD{video['id']}" if mix else "")
    if config.PAUSE_OTHER_MEDIA_ON_PLAY:
        threading.Thread(target=_smtc, args=("pause",), kwargs={"only_status": PLAYING}, daemon=True).start()
    _last_paused.clear()

    title = video["title"] or query
    if _alive():
        # the player is already open: navigate and answer right away; making sure it really
        # plays (and skipping ads) continues in the background
        threading.Thread(target=_play_in_background, args=(url, video["id"], title), daemon=True).start()
        return f"Memutar {title}{' dalam mode mix' if mix else ''}, {T}."
    try:
        info = _open_in_player(url, video["id"], wait=False)
    except Exception as e:
        oscompat.open_url(url)
        return f"Membuka {title} di browser biasa, {T} (pemutar otomatis gagal: {e})."
    return f"Memutar {(info or {}).get('title') or title}{' dalam mode mix' if mix else ''}, {T}."


YOUTUBE_ID_RE = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/|embed/)|youtu\.be/)([\w-]{11})")


def youtube_id(url: str) -> str:
    """The video id in a YouTube link (watch, youtu.be, shorts, music.youtube.com), or ''."""
    m = YOUTUBE_ID_RE.search(url or "")
    return m.group(1) if m else ""


def play_url(url: str) -> str:
    """Play a YouTube link (e.g. shared from the phone) in Digidaw's player, like 'putar …' does."""
    video_id = youtube_id(url)
    if not video_id:
        return f"Itu bukan link YouTube, {T}."
    playlist = re.search(r"[?&]list=([\w-]+)", url)
    url = f"https://www.youtube.com/watch?v={video_id}" + (f"&list={playlist.group(1)}" if playlist else "")
    if config.PAUSE_OTHER_MEDIA_ON_PLAY:
        threading.Thread(target=_smtc, args=("pause",), kwargs={"only_status": PLAYING}, daemon=True).start()
    _last_paused.clear()
    threading.Thread(target=_play_in_background, args=(url, video_id, "video dari HP"), daemon=True).start()
    return f"Memutar video dari HP, {T}."


def _play_in_background(url: str, video_id: str, title: str):
    try:
        info = _open_in_player(url, video_id)
    except Exception as e:
        print(f"[media] pemutar gagal ({e}); membuka {title} di browser biasa")
        oscompat.open_url(url)
        return
    if not info or (info.get("paused", True) and not info.get("ad")):
        print(f"[media] {title}: video belum mulai berputar")


def _span_said(seconds: int) -> str:
    """10 -> "10 detik", 60 -> "1 menit", 90 -> "1 menit 30 detik"."""
    minutes, rest = divmod(int(seconds), 60)
    return " ".join(p for p in (f"{minutes} menit" if minutes else "", f"{rest} detik" if rest or not minutes else "") if p)


def media_control(action: str, seconds: int = 10) -> str:
    """Control music/video playback on the PC (YouTube, Spotify, browsers, any player).
    action: 'pause' (pause/stop what is playing), 'play' (resume / lanjutkan), 'toggle',
    'next' (next song/video), 'previous', 'forward' / 'rewind' (seek by `seconds`),
    'restart' (current video from the beginning), 'fullscreen', 'loop' (repeat current video on/off),
    'skip_ad' (skip the YouTube ad that is playing: 'skip iklan'), 'close' (close the YouTube player window)."""
    action = action.lower().strip()
    action = {"stop": "pause", "jeda": "pause", "resume": "play", "lanjutkan": "play", "putar": "play",
              "skip": "next", "prev": "previous", "back": "previous", "ulang": "restart",
              "maju": "forward", "mundur": "rewind", "skip iklan": "skip_ad", "skip_ads": "skip_ad",
              "lewati iklan": "skip_ad"}.get(action, action)

    if action == "pause":
        paused = _smtc("pause", only_status=PLAYING)
        smtc_ok = paused is not None
        paused = paused or []
        yt = _yt_status()
        if yt and not yt["paused"]:
            _yt_js("document.querySelector('video').pause()")
            paused.append("youtube")
        if not paused and not smtc_ok:
            # media service not answering: use the last snapshot to decide, then the media key
            known = cached_sessions(max_age=30)
            if known is not None and not any(s["status"] == PLAYING for s in known):
                return f"Tidak ada media yang sedang diputar, {T}."
            _press_media_key(0xB3)
            return f"Media di-pause, {T}."
        if not paused:
            return f"Tidak ada media yang sedang diputar, {T}."
        _last_paused[:] = paused
        return f"Media di-pause, {T}."

    if action == "play":
        resumed, smtc_ok = [], True
        if _last_paused:
            result = _smtc("play", only_status=PAUSED, aumids=list(_last_paused))
            smtc_ok = result is not None
            resumed = result or []
            if "youtube" in _last_paused and _yt_js(_PLAY_JS, await_promise=True):
                resumed.append("youtube")
            _last_paused.clear()
        if not resumed:          # Digidaw's own player first: "lanjutkan musik" means the music it was playing
            yt = _yt_status()
            if yt and yt["paused"] and _yt_js(_PLAY_JS, await_promise=True):
                resumed = ["youtube"]
        if not resumed and smtc_ok:
            current = [s for s in (cached_sessions() or []) if s["status"] == PAUSED]
            if not current or not all(CHAT_APPS.search(f"{s.get('title', '')} {s.get('app', '')}") for s in current):
                result = _smtc("play", only_status=PAUSED, current_only=True)   # never a paused TikTok / chat
                smtc_ok = result is not None
                resumed = result or []
        if not resumed and not smtc_ok:
            _press_media_key(0xB3)   # media service not answering: best effort
            return f"Melanjutkan pemutaran, {T}."
        if not resumed:
            playing = [s for s in (cached_sessions() or []) if s["status"] == PLAYING
                       and not CHAT_APPS.search(f"{s.get('title', '')} {s.get('app', '')}")]
            if playing:
                return f"{playing[0]['title'] or 'Media'} sedang diputar, {T}."
            last = _last_query()
            if last:   # nothing paused: pick up the music where the user left off, as a mix
                return play_youtube(last, mix=True)
            return f"Tidak ada media yang bisa dilanjutkan, {T}. Sebutkan lagu yang ingin diputar."
        return f"Melanjutkan pemutaran, {T}."

    if action == "toggle":
        if _smtc("toggle", current_only=True) is None:
            _press_media_key(0xB3)
        return f"Play/pause, {T}."

    if action in ("next", "previous"):
        yt = _yt_status()
        if action == "previous" and yt and yt.get("paused") and _yt_js(_PLAY_JS, await_promise=True):
            return f"Melanjutkan pemutaran, {T}."        # "putar lagu tadi" with it paused: that one
        if yt:
            if action == "next":
                _yt_js(_NEXT_JS)
                if yt.get("paused"):
                    _yt_js(_PLAY_JS, await_promise=True)
                if yt.get("url") and _keys_allowed():
                    threading.Thread(target=_ensure_yt_advanced, args=(yt["url"],), daemon=True, name="yt-next-verify").start()
            else:
                _yt_js("history.back()")
        else:
            stuck = _player_without_next(action)
            if stuck and _key_in_browser_tab(stuck, action):
                return f"{'Lagu berikutnya' if action == 'next' else 'Lagu sebelumnya'}, {T}."
            if stuck and action == "next":
                return _next_from_browser_tab(stuck)
            if stuck and not _played:
                return f"{stuck['app']} tidak punya lagu sebelumnya untuk diputar, {T}."
            if stuck:
                return play_youtube(_played[-1])          # what Digidaw played before that
            cur_sessions = smtc_sessions() or []
            cur = cur_sessions[0] if cur_sessions else None
            affected = _smtc(action, current_only=True)
            if affected and cur and BROWSER_CLASS_RE.search(cur.get("aumid", "")) and cur.get("title") and _keys_allowed():
                if not _mpris_track_changed(cur["aumid"], cur["title"], 1.0):
                    if not _advance_unfocused_browser(cur, action):
                        if action == "next":
                            return _next_from_browser_tab(cur)
                        return f"Lagu di {cur.get('app') or 'browser'} belum berganti, {T}: tampilkan tab musiknya dulu."
            if not affected and action == "previous" and _played:
                return play_youtube(_played[-1])          # the player was closed: what it was playing
            if not affected:
                _press_media_key(0xB0 if action == "next" else 0xB1)
        return f"{'Lagu berikutnya' if action == 'next' else 'Lagu sebelumnya'}, {T}."

    yt = _yt_status()
    if not yt and action in ("forward", "rewind"):
        delta = abs(int(seconds or 10)) * (1 if action == "forward" else -1)      # ("maju 1 menit" with the music in Chrome: it said the player wasn't open, 9 Nov)
        if ld.media_seek(delta):
            return f"{'Maju' if delta > 0 else 'Mundur'} {_span_said(abs(delta))}, {T}."
        return f"Tidak ada media yang bisa dimajukan atau dimundurkan, {T}."
    if not yt and action in ("seek", "goto", "ke"):
        target_sec = max(0, int(seconds or 0))
        if ld.media_set_position(target_sec):
            mins, secs = target_sec // 60, target_sec % 60
            time_str = f"{mins} menit {secs} detik" if mins and secs else f"{mins} menit" if mins else f"{secs} detik"
            return f"Melompat ke {time_str}, {T}."
        return f"Tidak ada media yang bisa digeser posisinya, {T}."
    if not yt and action == "fullscreen":
        return _fullscreen_elsewhere()
    if not yt:
        return f"Perintah '{action}' hanya untuk pemutar YouTube DIGIDAW, dan pemutarnya belum terbuka, {T}."
    if action == "skip_ad":
        if not yt.get("ad"):
            return f"Tidak ada iklan yang sedang diputar, {T}."
        _yt_js(_SKIP_AD_JS)
        return f"Iklan dilewati, {T}."
    if action in ("forward", "rewind"):
        delta = abs(int(seconds or 10)) * (1 if action == "forward" else -1)
        _yt_js(f"(() => {{ const v = document.querySelector('video'); v.currentTime = Math.max(0, v.currentTime + ({delta})); }})()")
        return f"{'Maju' if delta > 0 else 'Mundur'} {_span_said(abs(delta))}, {T}."
    if action in ("seek", "goto", "ke"):
        target_sec = max(0, int(seconds or 0))
        _yt_js(f"(() => {{ const v = document.querySelector('video'); v.currentTime = {target_sec}; }})()")
        mins, secs = target_sec // 60, target_sec % 60
        time_str = f"{mins} menit {secs} detik" if mins and secs else f"{mins} menit" if mins else f"{secs} detik"
        return f"Melompat ke {time_str}, {T}."
    if action == "restart":
        _yt_js("(() => { const v = document.querySelector('video'); v.currentTime = 0; v.play(); })()")
        return f"Memutar ulang dari awal, {T}."
    if action == "fullscreen":
        if _yt_js("(() => { const b = document.querySelector('.ytp-fullscreen-button'); if (b) b.click(); return !!b; })()"):
            return f"Mode layar penuh diubah, {T}."
        return _fullscreen_elsewhere()
    if action == "loop":
        on = _yt_js("(() => { const v = document.querySelector('video'); v.loop = !v.loop; return v.loop; })()")
        return f"Pengulangan video {'aktif' if on else 'nonaktif'}, {T}."
    if action == "close":
        target = _player_target()
        if target and _firefox():
            firefox_player.close(target)
        elif target:
            requests.get(f"{CDP_URL}/json/close/{target['id']}", timeout=3)
        return f"Pemutar YouTube ditutup, {T}."
    return f"Aksi media '{action}' tidak dikenal, {T}."


_VOLUME_JS = r"""(() => {
  const v = document.querySelector('video.html5-main-video') || document.querySelector('video');
  if (!v) return null;
  const to = %s;
  if (to !== null) v.volume = Math.max(0, Math.min(1, to));
  return v.volume;
})()"""


def fade_out_and_pause(seconds: float = 20.0) -> str:
    """The end of a sleep timer: Digidaw's own player gets quieter over `seconds`, pauses, and gets its volume back while paused (the next
    "putar musik" is not silent). Another app's player is only paused: its volume is the app's own, and PipeWire would keep a lowered one."""
    start = None
    yt = _yt_status() if seconds > 0 and _keys_allowed() else None     # (never the real player while the tests run)
    if yt and not yt.get("paused") and not yt.get("ad"):
        start = _yt_js(_VOLUME_JS % "null")
    if isinstance(start, (int, float)) and start > 0.02:
        steps = max(2, int(seconds / 1.5))
        for k in range(1, steps + 1):
            if _yt_js(_VOLUME_JS % f"{start * (1 - k / steps) ** 2:.3f}") is None:
                break                                       # (the player was closed meanwhile)
            time.sleep(seconds / steps)
    try:
        return media_control("pause")
    finally:
        if isinstance(start, (int, float)):
            _yt_js(_VOLUME_JS % f"{start:.3f}")


def is_playing() -> bool:
    """Is any app playing audio/video? Never waits: reads the poller's snapshot. When unknown it
    answers True, so the voice loop stays strict (lyrics must not become commands)."""
    sessions = cached_sessions()
    if sessions is None:
        return True
    return any(s["status"] == PLAYING for s in sessions)


def now_playing() -> str:
    """Tell what song/video is currently playing (title, artist, app)."""
    sessions = smtc_sessions()
    if sessions is None:
        sessions = cached_sessions(max_age=30) or []
    yt = _yt_status()
    playing = [s for s in sessions if s["status"] == PLAYING]
    if yt and not yt["paused"]:
        if yt["ad"]:
            return f"Sedang diputar di YouTube: {yt['title']} oleh {yt['author']}, saat ini iklan sedang tayang, {T}."
        pos = f"{int(yt['time'] // 60)}:{int(yt['time'] % 60):02d}"
        dur = f"{int(yt['duration'] // 60)}:{int(yt['duration'] % 60):02d}" if yt["duration"] else "?"
        return f"Sedang diputar di YouTube: {yt['title']} oleh {yt['author']}, menit {pos} dari {dur}, {T}."
    if playing:
        s = playing[0]
        by = f" oleh {s['artist']}" if s["artist"] else ""
        return f"Sedang diputar di {s['app']}: {s['title']}{by}, {T}."
    paused = [s for s in sessions if s["status"] == PAUSED and s["title"]]
    if paused:
        return f"Tidak ada yang sedang diputar. Terakhir: {paused[0]['title']} di {paused[0]['app']} (di-pause), {T}."
    return f"Tidak ada media yang sedang diputar, {T}."


def snapshot() -> dict:
    """Compact now-playing info for the HUD."""
    yt = _yt_status()
    if yt and not yt["paused"]:
        return {"title": yt["title"], "artist": yt["author"], "app": "YouTube (DIGIDAW)",
                "playing": True, "position": yt["time"], "duration": yt["duration"]}
    sessions = cached_sessions(max_age=10) or []
    for s in sorted(sessions, key=lambda x: x["status"] != PLAYING):
        if s["title"]:
            return {"title": s["title"], "artist": s["artist"], "app": s["app"],
                    "playing": s["status"] == PLAYING, "position": s["position"], "duration": s["duration"]}
    if yt:
        return {"title": yt["title"], "artist": yt["author"], "app": "YouTube (DIGIDAW)",
                "playing": False, "position": yt["time"], "duration": yt["duration"]}
    return {}


# ─────────────────────────────── audio ducking ───────────────────────────────

_duck_lock = threading.Lock()
_duck_depth = 0
_ducked: dict[str, float] = {}
DUCK_FILE = config.LOG_DIR / "ducked.json"      # {app: volume before}: only while other apps are lowered


def _keep_ducked():
    try:
        storage.save_json(DUCK_FILE, _ducked, mode=storage.PRIVATE)
    except OSError as e:
        diag.warn_once("media.duck", "volume aplikasi tidak bisa dicatat", e)


def restore_left_ducked():
    """At start: Digidaw stopped while other apps were lowered (killed, a crash, the power). They get their volume back."""
    if not DUCK_FILE.exists():
        return
    left = storage.load_json(DUCK_FILE, {})
    if isinstance(left, dict) and left:
        ld.restore_streams({str(app): int(percent) for app, percent in left.items()})
    DUCK_FILE.unlink(missing_ok=True)


def is_ducked() -> bool:
    return _duck_depth > 0


def duck():
    """Lower every other app's audio (reference counted; pair with unduck())."""
    global _duck_depth
    if not config.DUCK_MEDIA:
        return
    with _duck_lock:
        _duck_depth += 1
        if _duck_depth > 1:
            newly = {app: pct for app, pct in ld.stream_volumes().items() if app not in _ducked}
            if newly:
                _ducked.update(newly)
                _keep_ducked()
                ld.lower_streams(newly, config.DUCK_LEVEL)
            return
        for app, percent in ld.stream_volumes().items():
            _ducked.setdefault(app, percent)
        _keep_ducked()               # on disk before anything is lowered: a crash mustn't leave the apps quiet for good
        ld.lower_streams(_ducked, config.DUCK_LEVEL)


def unduck(force: bool = False):
    global _duck_depth
    with _duck_lock:
        _duck_depth = 0 if force else max(0, _duck_depth - 1)
        if _duck_depth or not _ducked:
            return
        ld.restore_streams(dict(_ducked))
        _ducked.clear()
        DUCK_FILE.unlink(missing_ok=True)


def play_favourite() -> str:
    """Play one of the songs the user plays most ("putar lagu kesukaanku", "setel yang biasa")."""
    import random
    import habits
    songs = habits.favourites("music", 3)
    if not songs:
        return f"Saya belum tahu lagu kesukaan {config.USER_TITLE}. Putar satu dua lagu dulu, nanti saya ingat."
    return play_youtube(random.choice(songs))


AI_TOOLS = [play_youtube, play_favourite, like_song, media_control, now_playing]
