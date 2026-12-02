"""
Offline regression tests for the 7 further-development features (25 Nov):
1. Instant song cache & yt-dlp anti-fail search fallback
2. Waybar live status indicator & authenticated local token helper
3. Private local group-chat summarization & priority contacts
4. Sub-150ms wake-word spotter prewarm & owner-voiceprint gate bypass
5. Adaptive VRAM management for 4 GB RTX 3050
6. Bluetooth audio connect automation & smart 3-step routine discovery
7. Vision-to-Agenda (extracting schedules/deadlines from screen into agenda)
"""
import contextlib
import datetime
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import agenda
import ai_skills
import brain
import config
import core
import events
import hud_server
import local_llm
import local_stt
import media
import mind
import monitor
import name_spotter
import notifications
import protocols
import safety
import settings
import stt
import voiceprint


@contextlib.contextmanager
def replaced(obj, **attrs):
    NOT_SET = object()
    saved = {k: getattr(obj, k, NOT_SET) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is NOT_SET:
                delattr(obj, k)
            else:
                setattr(obj, k, v)


def test_song_cache_and_ytdlp_fallback():
    with tempfile.TemporaryDirectory() as tmp:
        songs_path = Path(tmp) / "songs.json"
        state_path = Path(tmp) / "media_state.json"
        with replaced(media, SONG_CACHE_FILE=songs_path, STATE_FILE=state_path):
            media.remember_song(
                "into you",
                {"id": "abc12345678", "title": "Into You X bye (altare remix) - Ariana Grande", "channel": "Altare", "seconds": 198},
            )
            media.remember_song(
                "i was never there",
                {"id": "wknd9876543", "title": "The Weeknd - I Was Never There feat. Gesaffelstein (Official Audio)", "channel": "The Weeknd", "seconds": 241},
            )
            t0 = time.perf_counter()
            hit1 = media.find_cached_song("into you")
            hit2 = media.find_cached_song("ariana grande into you")
            hit3 = media.find_cached_song("weeknd never there")
            elapsed_ms = (time.perf_counter() - t0) * 1000
            assert hit1 and hit1["id"] == "abc12345678", hit1
            assert hit2 and hit2["id"] == "abc12345678", hit2
            assert hit3 and hit3["id"] == "wknd9876543", hit3
            assert elapsed_ms < 25, elapsed_ms
            assert media.find_cached_song("tutorial into you") is None
            assert media.find_cached_song("into you versi lain") is None

            # play_youtube hits cache without calling _search_youtube
            searched = []
            with replaced(media, _search_youtube=lambda q, limit=5: searched.append(q) or [], _alive=lambda: True,
                          _play_in_background=lambda *a: None, _smtc=lambda *a, **k: []):
                reply = media.play_youtube("into you")
            assert not searched and "Into You" in reply, (searched, reply)

    # yt-dlp JSON parser + fallback when HTTP scrape returns empty
    sample_ytdlp = json.dumps({
        "entries": [
            {"id": "ytdlp123456", "title": "Ariana Grande - Into You (Official Audio)", "duration": 244, "channel": "ArianaGrandeVevo"},
            {"id": "bad_short", "title": "Skip"},
        ]
    })
    parsed = media._parse_ytdlp_json(sample_ytdlp)
    assert len(parsed) == 1 and parsed[0]["id"] == "ytdlp123456" and parsed[0]["seconds"] == 244, parsed

    class _DummyResp:
        text = "<html>no results here</html>"

    media._search_cache.pop("lagu langka sekali", None)
    with replaced(media._http, get=lambda *a, **k: _DummyResp()), \
            replaced(media, _run_ytdlp=lambda q, limit=5: parsed):
        res = media._search_youtube("lagu langka sekali")
    assert res and res[0]["id"] == "ytdlp123456", res


def test_waybar_endpoint_and_cli():
    with tempfile.TemporaryDirectory() as tmp:
        tok_file = Path(tmp) / "hud_token"
        actions = []
        srv = hud_server._Server(("127.0.0.1", 0), hud_server._Handler)
        port = srv.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with replaced(hud_server, TOKEN_FILE=tok_file, ALLOWED_HOSTS=allowed), \
                    replaced(hud_server._handlers, action=lambda a: actions.append(a)) if hasattr(hud_server._handlers, "action") else contextlib.nullcontext():
                hud_server._handlers["action"] = lambda a: actions.append(a)
                hud_server._write_token_file()
                mode = tok_file.stat().st_mode & 0o777
                assert mode == 0o600, oct(mode)

                # Unauthorized without token -> 401
                req = urllib.request.Request(f"http://127.0.0.1:{port}/api/waybar", headers={"Host": f"127.0.0.1:{port}"})
                try:
                    urllib.request.urlopen(req, timeout=2)
                    raise AssertionError("expected 401 without token")
                except urllib.error.HTTPError as e:
                    assert e.code == 401, e.code

                # CLI helper status + actions
                env = dict(os.environ, DIGIDAW_HUD_PORT=str(port), DIGIDAW_TOKEN_FILE=str(tok_file))
                events.set_status("listening")
                out = subprocess.run(
                    [sys.executable, str(config.BASE_DIR / "scripts" / "waybar_digidaw.py"), "status"],
                    env=env, capture_output=True, text=True, timeout=5, check=True,
                ).stdout.strip()
                payload = json.loads(out)
                assert payload["class"] == "listening" and "Mendengar" in payload["text"], payload

                subprocess.run(
                    [sys.executable, str(config.BASE_DIR / "scripts" / "waybar_digidaw.py"), "pause"],
                    env=env, capture_output=True, text=True, timeout=5, check=True,
                )
                deadline = time.time() + 1.0
                while not actions and time.time() < deadline:
                    time.sleep(0.02)
                assert "toggle_pause" in actions, actions
        finally:
            events.set_status("idle")
            srv.shutdown()
            srv.server_close()


def test_private_chat_summary_and_priority_contacts():
    now = time.time()
    saved_items = list(notifications._items)
    saved_told = dict(notifications._told)
    try:
        notifications._items.clear()
        notifications._told.clear()
        items = [
            {"app": "WhatsApp", "summary": "Grup Kelas TI", "body": "Budi: Tugas dikumpul besok jam 9 pagi ya", "at": now - 30, "read": False},
            {"app": "WhatsApp", "summary": "Grup Kelas TI", "body": "Sari: Siap, formatnya PDF kan?", "at": now - 20, "read": False},
            {"app": "WhatsApp", "summary": "Grup Keluarga", "body": "Mama: Jangan lupa makan malam ya nak", "at": now - 10, "read": False},
        ]
        notifications._items.extend(items)

        # Priority contact passes group filter even when ANNOUNCE_MESSAGES == 'personal'
        with replaced(config, ANNOUNCE_MESSAGES="personal", PRIORITY_CONTACTS=["mama"]):
            worth = notifications.worth_telling(items, front=None, now=now)
            assert len(worth) == 1 and "Mama" in worth[0]["body"], worth

        # Local summarization NEVER calls cloud Gemini llm.generate
        local_calls = []

        def _fake_local_gen(sys_p, usr_p, **kw):
            local_calls.append(usr_p)
            return f"Di Grup Kelas TI, Budi dan Sari membahas tugas PDF besok jam 9, sedangkan Mama mengingatkan makan malam, {config.USER_TITLE}."

        def _forbid_cloud(*a, **kw):
            raise AssertionError("Private chat text must NEVER go to cloud Gemini!")

        with replaced(local_llm, available=lambda refresh=False: True, generate=_fake_local_gen), \
                replaced(ai_skills.llm, generate=_forbid_cloud):
            summary = notifications.summarize_notifications()
        assert len(local_calls) == 1 and "Grup Kelas TI" in summary, (local_calls, summary)
        assert all(i["read"] for i in notifications._items)

        # Offline extractive fallback when Ollama is down
        for i in notifications._items:
            i["read"] = False
        with replaced(local_llm, available=lambda refresh=False: False), \
                replaced(ai_skills.llm, generate=_forbid_cloud):
            fallback = notifications.summarize_notifications()
        assert "Inti dari 3 pesan masuk" in fallback and "di Grup Kelas TI" in fallback, fallback

        # Answering "rangkum saja" right after "Mau saya bacakan?"
        for i in notifications._items:
            i["read"] = False
        assert core.SHORT_REPLY_RE.fullmatch("rangkum saja")
        assert not brain.GEMINI_SKILL_RE.search("rangkum pesan masuk")
        assert brain._route("rangkum pesan grup") == ("summarize_notifications", {"app": "", "sender": ""})

        notifications.offer_reading()
        spoken = []
        with replaced(local_llm, available=lambda refresh=False: True, generate=_fake_local_gen), \
                replaced(core.tts, speak=lambda t: spoken.append(t), prewarm=lambda: None):
            c = core.DigidawCore(voice_enabled=False)
            c.open_conversation = lambda *a, **k: None
            c._handle("rangkum saja", "voice")
        assert spoken and "Grup Kelas TI" in spoken[0] and notifications.offered() is None, spoken
    finally:
        notifications._items.clear()
        notifications._items.extend(saved_items)
        notifications._told.clear()
        notifications._told.update(saved_told)
        notifications.clear_offer()


def test_fast_spotter_prewarm_and_voiceprint_gate_bypass():
    sp = name_spotter.Spotter()
    sp.personal = True

    class _DummyNet:
        threshold = 0.85

    sp.network = _DummyNet()
    spotted = []
    sp.on_spot = lambda s, at: spotted.append((round(s, 2), at))
    sp._push_score(1.00, 0.92)
    assert not spotted  # single frame isn't enough
    sp._push_score(1.08, 0.95)
    assert len(spotted) == 1 and spotted[0][0] == 0.92, spotted
    sp._push_score(1.16, 0.96)
    assert len(spotted) == 1  # debounced by SPOT_COOLDOWN

    # Owner voiceprint (>= 0.45) + spot_sure bypasses local Whisper gate and chimes immediately
    engine = stt.stt_engine
    local_calls, hints = [], []
    with replaced(local_stt, available=lambda size=None: True,
                  transcribe=lambda *a, **k: local_calls.append(1) or "Digidaw."), \
            replaced(name_spotter.spotter, sure=lambda s: s >= 0.9), \
            replaced(voiceprint, not_mine=lambda s: s is not None and s < 0.35), \
            replaced(engine, voice_of=lambda s, e, wait=0.15: (0.61, None),
                     _recognize=lambda audio: "", online=True,
                     on_wake_hint=lambda text: hints.append(text) or True,
                     on_wake_unconfirmed=lambda: hints.append("UNDO")), \
            replaced(config, STT_PRIVACY_MODE=True):
        heard = engine._recognize_smart(None, 0.85, spot=0.97, own=0.02, started=10.0, ended=10.85)
    assert heard == config.WAKE_WORDS[0] and local_calls == [] and hints == [config.WAKE_WORDS[0]], (heard, local_calls, hints)

    # Bystander voice (0.21) does NOT fast-wake and does NOT early-chime
    hints.clear()
    with replaced(local_stt, available=lambda size=None: True, transcribe=lambda *a, **k: " Halo "), \
            replaced(name_spotter.spotter, sure=lambda s: s >= 0.9), \
            replaced(voiceprint, not_mine=lambda s: s is not None and s < 0.35), \
            replaced(engine, voice_of=lambda s, e, wait=0.3: (0.21, None),
                     _recognize=lambda audio: "halo apa kabar", online=True,
                     on_wake_hint=lambda text: hints.append(text) or True), \
            replaced(config, STT_PRIVACY_MODE=True):
        heard2 = engine._recognize_smart(None, 0.9, spot=0.95, own=0.0, started=20.0, ended=20.9)
    assert hints == [], (heard2, hints)


def test_adaptive_vram_management():
    unloads, rewarms = [], []

    class _OkResp:
        def raise_for_status(self):
            return None

    saved_last = local_llm._last_request
    saved_rel = local_llm._vram_released
    try:
        local_llm._last_request = time.time() - 600
        local_llm._vram_released = False
        with replaced(local_llm, _post=lambda url, **kw: unloads.append(kw.get("json")) or _OkResp(),
                      rewarm=lambda: rewarms.append(1)), \
                replaced(config, LOCAL_VRAM_AUTO=True, BRAIN_MODE="hybrid"):
            # 1) Away > 20 min releases VRAM
            res1 = local_llm.maybe_manage_vram(front=None, away_seconds=25 * 60)
            assert res1 == "released" and local_llm.vram_released() and unloads[-1]["keep_alive"] == 0, (res1, unloads)

            # 2) User returns -> rewarms automatically
            local_llm.on_user_return(1500, "input", False, time.time() - 1500)
            assert not local_llm.vram_released() and len(rewarms) == 1, rewarms

            # 3) Fullscreen game releases VRAM, exiting fullscreen rewarms
            res2 = local_llm.maybe_manage_vram(
                front={"process": "eldenring.exe", "class": "steam_app_1245620", "title": "ELDEN RING", "fullscreen": 2},
                away_seconds=0,
            )
            assert res2 == "released" and local_llm.vram_released(), res2
            res3 = local_llm.maybe_manage_vram(
                front={"process": "kitty", "class": "kitty", "title": "zsh", "fullscreen": 0},
                away_seconds=0,
            )
            assert res3 == "rewarmed" and not local_llm.vram_released() and len(rewarms) == 2, (res3, rewarms)
    finally:
        local_llm._last_request = saved_last
        local_llm._vram_released = saved_rel


def test_bluetooth_trigger_and_routine_discovery():
    # Part A: Bluetooth earbuds connect trigger
    bt_state = {"initialized": False, "sink": "", "last_offer": 0.0}
    announced, played = [], []
    safety.cancel()
    with replaced(monitor, oscompat=monitor.oscompat), \
            replaced(media, snapshot=lambda: {"playing": False, "title": "Into You"},
                     media_control=lambda act: played.append(act) or "Melanjutkan pemutaran."), \
            replaced(core.presence, is_away=lambda: False, busy_reason=lambda front=None: ""):
        # Initial poll records state quietly
        assert not monitor.check_bluetooth_trigger(lambda t, lvl, **kw: announced.append(t) or True, current_bt=None, state=bt_state)
        # Earbuds connect -> offers music resume
        ok = monitor.check_bluetooth_trigger(
            lambda t, lvl, **kw: announced.append(t) or True,
            current_bt=("bluez_output.AA_BB_CC", "Realme Buds Air8"),
            state=bt_state,
        )
        assert ok and announced and "Realme Buds Air8" in announced[0], announced
        assert safety.has_pending()
        res = safety.confirm()
        assert played == ["play"] and "Melanjutkan" in res, (played, res)

    # Part B: Smart 3-step routine discovery
    with tempfile.TemporaryDirectory() as tmp:
        proto_path = Path(tmp) / "protocols.json"
        saved_events = list(mind._events)
        saved_loaded = mind._loaded
        try:
            mind._loaded = True
            mind._events.clear()
            base_now = time.time()
            for day_back in (4, 3, 2):
                t_day = base_now - day_back * 86400
                mind._events.extend([
                    {"at": t_day, "tool": "open_application", "key": "open_application:discord", "args": {"name": "discord"}, "turn": day_back * 10 + 1, "by": "user"},
                    {"at": t_day + 25, "tool": "lamp_scene", "key": "lamp_scene:santai", "args": {"scene": "santai"}, "turn": day_back * 10 + 2, "by": "user"},
                    {"at": t_day + 50, "tool": "fan_speed", "key": "fan_speed:40", "args": {"percent": 40}, "turn": day_back * 10 + 3, "by": "user"},
                ])
            with replaced(protocols, PROTOCOLS_FILE=proto_path):
                assert brain._route("saran rutinitas") == ("suggest_routine", {})
                cands = mind.routine_candidates(now=base_now)
                assert cands and len(cands[0]["steps"]) == 3 and cands[0]["days"] == 3, cands
                offer = mind.suggest_routine()
                assert "rutinitas" in offer.lower() and safety.has_pending(), offer
                saved_msg = safety.confirm()
                loaded = protocols.load()
                assert cands[0]["name"] in loaded and len(loaded[cands[0]["name"]]["steps"]) == 3, (saved_msg, loaded)
        finally:
            safety.cancel()
            mind._events[:] = saved_events
            mind._loaded = saved_loaded


def test_vision_to_agenda():
    assert brain._route("masukkan jadwal di layar ke agenda")[0] == "capture_agenda_from_screen"
    assert brain._route("catat deadline di layar ke agenda")[0] == "capture_agenda_from_screen"

    tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
    next_week = (datetime.date.today() + datetime.timedelta(days=5)).isoformat()
    fake_json = json.dumps({
        "events": [
            {"title": "Kumpul Tugas Jaringan Komputer", "date": tomorrow, "time": "23:59"},
            {"title": "Presentasi Proyek Akhir", "date": next_week, "time": "10:00"},
        ],
        "note": "",
    })
    with tempfile.TemporaryDirectory() as tmp:
        temp_agenda = Path(tmp) / "agenda.json"
        saved_events = list(agenda._events)
        saved_loaded = dict(agenda._loaded)
        try:
            with replaced(agenda, STATE_FILE=temp_agenda, _sync_google=lambda: None), \
                    replaced(ai_skills, _capture_screen=lambda max_side=1600: b"\xff\xd8\xff\xd9"), \
                    replaced(ai_skills.llm, generate=lambda *a, **kw: fake_json):
                said = ai_skills.capture_agenda_from_screen("masukkan jadwal di layar ke agenda")
                assert "2 jadwal" in said and "Kumpul Tugas Jaringan Komputer" in said, said
                assert len(agenda._events) == 2

                # Running again deduplicates cleanly
                said_again = ai_skills.capture_agenda_from_screen("masukkan jadwal di layar ke agenda")
                assert "sudah tercatat" in said_again and len(agenda._events) == 2, said_again
        finally:
            agenda._events[:] = saved_events
            agenda._loaded.update(saved_loaded)


def test_settings_schema_includes_new_controls():
    keys = {item["key"] for item in settings.schema()}
    assert "PRIORITY_CONTACTS" in keys and "LOCAL_VRAM_AUTO" in keys, keys

    # Guard against late function-local imports in main.py shadowing top-level globals (UnboundLocalError)
    import ast
    import symtable
    src = (config.BASE_DIR / "main.py").read_text(encoding="utf-8")
    top_tbl = symtable.symtable(src, "main.py", "exec")
    top_defs = {s.get_name() for s in top_tbl.get_symbols() if s.is_imported() or s.is_assigned()}
    tree = ast.parse(src, "main.py")
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            fn_tbl = next(c for c in top_tbl.get_children() if c.get_name() == "main")
            fn_locals = {s.get_name() for s in fn_tbl.get_symbols() if s.is_local()}
            first_def: dict[str, int] = {}
            first_load: dict[str, int] = {}
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                    first_def[sub.id] = min(first_def.get(sub.id, 10**9), sub.lineno)
                elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                    for alias in sub.names:
                        nm = (alias.asname or alias.name).split(".")[0]
                        first_def[nm] = min(first_def.get(nm, 10**9), sub.lineno)
                elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                    first_load[sub.id] = min(first_load.get(sub.id, 10**9), sub.lineno)
            for nm in fn_locals & top_defs:
                if nm in first_load and first_load[nm] < first_def.get(nm, 10**9):
                    raise AssertionError(f"UnboundLocalError in main(): {nm!r} read at L{first_load[nm]} before L{first_def.get(nm)}")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"  ✓ {name}")
    print("semua lulus")
