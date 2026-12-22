"""Tests for Hyprland Workspace & Session Snapshots (workspace_sessions.py)."""
from contextlib import contextmanager
import os
import stat
import tempfile
from pathlib import Path
from types import SimpleNamespace

import brain
import routes
import safety
import workspace_sessions as ws


@contextmanager
def replaced(owner, **values):
    missing = object()
    old = {k: getattr(owner, k, missing) for k in values}
    for k, v in values.items():
        setattr(owner, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is missing:
                delattr(owner, k)
            else:
                setattr(owner, k, v)


SAMPLE_CLIENTS = [
    {
        "address": "0x1001",
        "mapped": True,
        "class": "chrome-127.0.0.1__-Default",
        "initialClass": "chrome-127.0.0.1__-Default",
        "title": "DIGIDAW HUD",
        "pid": 9001,
        "workspace": {"id": 4, "name": "4"},
        "floating": False,
        "fullscreen": 0,
        "at": [0, 0],
        "size": [1900, 1000],
    },
    {
        "address": "0x1002",
        "mapped": True,
        "class": "kitty",
        "initialClass": "kitty",
        "title": "nvim main.py",
        "pid": 9002,
        "workspace": {"id": 2, "name": "2"},
        "floating": False,
        "fullscreen": 0,
        "at": [960, 40],
        "size": [940, 1000],
    },
    {
        "address": "0x1003",
        "mapped": True,
        "class": "firefox",
        "initialClass": "firefox",
        "title": "Arch Wiki — Mozilla Firefox",
        "pid": 9003,
        "workspace": {"id": 2, "name": "2"},
        "floating": False,
        "fullscreen": 0,
        "at": [10, 40],
        "size": [940, 1000],
    },
    {
        "address": "0x1004",
        "mapped": True,
        "class": "com.ktechpit.whatsie",
        "initialClass": "com.ktechpit.whatsie",
        "title": "WhatsApp — Whatsie",
        "pid": 9004,
        "workspace": {"id": 1, "name": "1"},
        "floating": True,
        "fullscreen": 0,
        "at": [200, 150],
        "size": [800, 620],
    },
    {
        "address": "0x1005",
        "mapped": True,
        "class": "spotify",
        "initialClass": "spotify",
        "title": "Spotify",
        "pid": 9005,
        "workspace": {"id": -99, "name": "special:minimized"},
        "floating": False,
        "fullscreen": 0,
        "at": [0, 0],
        "size": [800, 600],
    },
]

PROC_MAP = {9001: "chrome", 9002: "kitty", 9003: "firefox", 9004: "whatsie", 9005: "spotify"}
DESKTOP_APPS = [
    {"Name": "Whatsie", "AppID": "com.ktechpit.whatsie", "Exec": "/usr/bin/whatsie %u"},
]


def _mock_which(name):
    if name in ("kitty", "firefox", "hyprctl", "brightnessctl", "powerprofilesctl"):
        return f"/usr/bin/{name}"
    return None


def test_capture_skips_digidaw_and_special_and_captures_cwd():
    with tempfile.TemporaryDirectory() as tmp:
        proj = Path(tmp) / "skripsi"
        proj.mkdir()
        with replaced(ws.ld, _hypr_json=lambda q: SAMPLE_CLIENTS if q == "clients" else {"id": 2},
                      _active_workspace=lambda: "2",
                      _process_name=lambda pid: PROC_MAP.get(pid, ""),
                      desktop_apps=lambda: DESKTOP_APPS,
                      get_volume=lambda: (55, False)), \
             replaced(ws, _terminal_cwd=lambda pid: str(proj) if pid == 9002 else "",
                      _get_brightness=lambda: 75,
                      _get_power_profile=lambda: "balanced"), \
             replaced(ws.shutil, which=_mock_which):
            snap = ws.capture_current("Skripsi")

    classes = [w["class"] for w in snap["windows"]]
    assert "chrome-127.0.0.1__-Default" not in classes, "Digidaw HUD must be excluded"
    assert "spotify" not in classes, "special:minimized windows must be excluded"
    assert classes == ["com.ktechpit.whatsie", "firefox", "kitty"], classes

    kitty = next(w for w in snap["windows"] if w["class"] == "kitty")
    assert kitty["cwd"] == str(proj), kitty
    assert kitty["launch_cmd"] == ["kitty", "--directory", str(proj)], kitty

    whatsie = next(w for w in snap["windows"] if w["class"] == "com.ktechpit.whatsie")
    assert whatsie["launch_cmd"] == ["/usr/bin/whatsie"], whatsie
    assert whatsie["floating"] is True and whatsie["size"] == [800, 620]

    assert snap["active_workspace"] == "2"
    assert snap["environment"]["brightness"] == 75
    assert snap["environment"]["power_profile"] == "balanced"


def test_save_list_describe_and_permissions():
    with tempfile.TemporaryDirectory() as tmp:
        state_file = Path(tmp) / "workspace_sessions.json"
        with replaced(ws, STATE_FILE=state_file, _terminal_cwd=lambda pid: tmp,
                      _get_brightness=lambda: 60, _get_power_profile=lambda: "power-saver"), \
             replaced(ws.ld, _hypr_json=lambda q: SAMPLE_CLIENTS if q == "clients" else {"id": 2},
                      _active_workspace=lambda: "2",
                      _process_name=lambda pid: PROC_MAP.get(pid, ""),
                      desktop_apps=lambda: DESKTOP_APPS,
                      get_volume=lambda: (40, False)), \
             replaced(ws.shutil, which=_mock_which):
            reply = ws.save_workspace_session("Skripsi")
            assert "Skripsi" in reply and "disimpan" in reply and "3 jendela" in reply, reply

            mode = stat.S_IMODE(state_file.stat().st_mode)
            assert mode == 0o600, oct(mode)

            listed = ws.list_workspace_sessions()
            assert "Skripsi" in listed and "1 ruang kerja" in listed, listed

            desc = ws.describe_workspace_session("Skripsi")
            assert "workspace 1" in desc and "workspace 2" in desc and "60%" in desc, desc

            # Reserved undo slug rejected
            bad = ws.save_workspace_session("sebelumnya")
            assert "otomatis" in bad.lower(), bad


def test_restore_moves_existing_spawns_missing_and_creates_undo():
    with tempfile.TemporaryDirectory() as tmp:
        state_file = Path(tmp) / "workspace_sessions.json"
        dispatches = []
        brightness_set = []
        power_cmds = []

        # Live desktop currently has firefox on WS 5 + an extra unrelated thunar on WS 3
        live_now = [
            {
                "address": "0x2001", "mapped": True, "class": "firefox", "initialClass": "firefox",
                "title": "Tab", "pid": 9003, "workspace": {"id": 5, "name": "5"},
                "floating": False, "fullscreen": 0, "at": [0, 0], "size": [1900, 1000],
            },
            {
                "address": "0x2002", "mapped": True, "class": "thunar", "initialClass": "thunar",
                "title": "Files", "pid": 9099, "workspace": {"id": 3, "name": "3"},
                "floating": False, "fullscreen": 0, "at": [0, 0], "size": [1000, 800],
            },
        ]

        # Seed saved snapshot
        saved = {
            "skripsi": {
                "slug": "skripsi", "name": "Skripsi", "saved_at": "2026-12-02 12:00", "updated_at": 100.0,
                "active_workspace": "2",
                "windows": [
                    {"class": "firefox", "initialClass": "firefox", "process": "firefox", "workspace": "2",
                     "floating": False, "fullscreen": 0, "at": [10, 40], "size": [940, 1000],
                     "cwd": "", "launch_cmd": ["firefox"], "app_label": "Firefox"},
                    {"class": "kitty", "initialClass": "kitty", "process": "kitty", "workspace": "2",
                     "floating": False, "fullscreen": 0, "at": [960, 40], "size": [940, 1000],
                     "cwd": tmp, "launch_cmd": ["kitty", "--directory", tmp], "app_label": "Kitty"},
                ],
                "environment": {"brightness": 70, "power_profile": "balanced"},
            }
        }
        import storage
        storage.save_json(state_file, saved, mode=0o600)

        closed_addrs = []
        with replaced(ws, STATE_FILE=state_file, _terminal_cwd=lambda pid: "",
                      _get_brightness=lambda: 50, _get_power_profile=lambda: "balanced"), \
             replaced(ws.ld,
                      _hypr_json=lambda q: live_now if q == "clients" else {"id": 5},
                      _active_workspace=lambda: "5",
                      _process_name=lambda pid: {9003: "firefox", 9099: "thunar"}.get(pid, ""),
                      desktop_apps=lambda: [],
                      get_volume=lambda: (50, False),
                      dispatch=lambda *a: dispatches.append(a) or True,
                      close=lambda addr: closed_addrs.append(addr) or True,
                      set_brightness=lambda p: brightness_set.append(p) or True,
                      run=lambda cmd, **kw: (power_cmds.append(cmd) or SimpleNamespace(returncode=0))), \
             replaced(ws.shutil, which=_mock_which):
            reply = ws.restore_workspace_session("Skripsi", replace=False)

        assert "dipulihkan" in reply and "1 aplikasi dibuka" in reply and "1 jendela ditata ulang" in reply, reply
        assert ("movetoworkspacesilent", "2,address:0x2001") in dispatches, dispatches
        assert any(d[0] == "exec" and "[workspace 2 silent]" in d[1] and "kitty" in d[1] for d in dispatches), dispatches
        assert ("workspace", "2") in dispatches, dispatches
        assert brightness_set == [70], brightness_set
        assert ["powerprofilesctl", "set", "balanced"] in power_cmds, power_cmds
        assert closed_addrs == [], "Non-destructive restore must NOT close unrelated windows"

        # Auto undo snapshot 'sebelumnya' must have been saved
        reloaded = storage.load_json(state_file, {})
        assert ws.PREVIOUS_SLUG in reloaded, reloaded
        assert len(reloaded[ws.PREVIOUS_SLUG]["windows"]) == 2

        # Destructive replace=True must ask confirmation via safety.guard first
        safety.cancel()
        with replaced(ws, STATE_FILE=state_file):
            guard_msg = ws.restore_workspace_session("Skripsi", replace=True)
        assert "MENUNGGU_KONFIRMASI" in guard_msg, guard_msg

        # Confirming replace=True closes unrelated thunar (0x2002) but keeps firefox (0x2001)
        with replaced(ws, STATE_FILE=state_file, _terminal_cwd=lambda pid: "",
                      _get_brightness=lambda: 50, _get_power_profile=lambda: "balanced"), \
             replaced(ws.ld,
                      _hypr_json=lambda q: live_now if q == "clients" else {"id": 5},
                      _active_workspace=lambda: "5",
                      _process_name=lambda pid: {9003: "firefox", 9099: "thunar"}.get(pid, ""),
                      desktop_apps=lambda: [],
                      get_volume=lambda: (50, False),
                      dispatch=lambda *a: True,
                      close=lambda addr: closed_addrs.append(addr) or True,
                      set_brightness=lambda p: True,
                      run=lambda cmd, **kw: SimpleNamespace(returncode=0)), \
             replaced(ws.shutil, which=_mock_which):
            confirmed = safety.confirm()
        assert "1 jendela lain ditutup" in confirmed, confirmed
        assert closed_addrs == ["0x2002"], closed_addrs


def test_delete_guarded_and_direct():
    with tempfile.TemporaryDirectory() as tmp:
        state_file = Path(tmp) / "workspace_sessions.json"
        import storage
        storage.save_json(state_file, {"ngoding": {"slug": "ngoding", "name": "Ngoding", "windows": []}}, mode=0o600)

        safety.cancel()
        with replaced(ws, STATE_FILE=state_file):
            ask = ws.delete_workspace_session("Ngoding")
            assert "MENUNGGU_KONFIRMASI" in ask, ask
            done = safety.confirm()
            assert "sudah dihapus" in done, done
            assert ws.snapshot() == []

        # Direct UI delete
        storage.save_json(state_file, {"kuliah": {"slug": "kuliah", "name": "Kuliah", "windows": []}}, mode=0o600)
        with replaced(ws, STATE_FILE=state_file):
            res = ws.delete_workspace_session_direct("kuliah")
            assert "dihapus" in res and ws.snapshot() == []


def test_fast_routes_and_brain_registration():
    cases = [
        ("simpan ruang kerja ini sebagai skripsi", "save_workspace_session", {"name": "skripsi"}),
        ("simpan ruang ini sebagai tes", "save_workspace_session", {"name": "tes"}),
        ("simpan ruang ini sebagai", "save_workspace_session", {"name": ""}),
        ("simpan sesi kerja ngoding", "save_workspace_session", {"name": "ngoding"}),
        ("buka ruang kerja skripsi", "restore_workspace_session", {"name": "skripsi", "replace": False}),
        ("jalankan sesi tes", "restore_workspace_session", {"name": "tes", "replace": False}),
        ("jalankan sesi kerja tes", "restore_workspace_session", {"name": "tes", "replace": False}),
        ("jalankan sesi kerja", "restore_workspace_session", {"name": "", "replace": False}),
        ("pulihkan sesi", "restore_workspace_session", {"name": "", "replace": False}),
        ("pulihkan sesi kerja ngoding", "restore_workspace_session", {"name": "ngoding", "replace": False}),
        ("ganti ruang kerja ke skripsi", "restore_workspace_session", {"name": "skripsi", "replace": True}),
        ("kembalikan ruang kerja sebelumnya", "restore_workspace_session", {"name": "sebelumnya"}),
        ("kembalikan sesi sebelumnya", "restore_workspace_session", {"name": "sebelumnya"}),
        ("daftar ruang kerja", "list_workspace_sessions", {}),
        ("ruang kerja", "list_workspace_sessions", {}),
        ("ruang kerja apa saja yang tersimpan", "list_workspace_sessions", {}),
        ("isi ruang kerja skripsi", "describe_workspace_session", {"name": "skripsi"}),
        ("hapus ruang kerja skripsi", "delete_workspace_session", {"name": "skripsi"}),
        ("hapus sesi tes", "delete_workspace_session", {"name": "tes"}),
    ]
    for phrase, expected_tool, expected_args in cases:
        hit = routes.match_route(phrase)
        assert hit is not None, f"Unmatched phrase: {phrase}"
        assert hit[0] == expected_tool, f"{phrase!r} -> {hit}, expected {expected_tool}"
        for k, v in expected_args.items():
            assert hit[1].get(k) == v, f"{phrase!r} args {hit[1]} != {expected_args}"

    # Must NOT hijack regular workspace switching or app opening
    assert routes.match_route("pindah ke workspace 2")[0] == "switch_workspace"
    assert routes.match_route("buka firefox")[0] == "open_application"

    # Registered in brain.TOOL_MAP
    for fn in ws.AI_TOOLS:
        assert fn.__name__ in brain.TOOL_MAP, f"{fn.__name__} missing from brain.TOOL_MAP"


def test_interactive_followup_hearing_and_aec_short_frame():
    import aec
    import hearing
    import numpy as np
    import storage

    # 1. aec.frame_level must never crash on short frames (e.g. 240 samples during idle->active transition)
    assert aec.frame_level(np.zeros(240, dtype=np.float64)) == 0.0
    assert aec.frame_level(np.zeros(0, dtype=np.float64)) == 0.0

    # 2. hearing.best_guess must prefer "jalankan sesi" over "jalankan saya"
    assert hearing.best_guess(["jalankan sesi", "jalankan saya"]) == "jalankan sesi"
    assert hearing.best_guess(["jalankan sesi kerja tes", "jalankan saya kerja tes"]) == "jalankan sesi kerja tes"

    # 3. Interactive half-commands: "pulihkan sesi" -> "ya" restores single saved session; "simpan ruang ini" -> "kuliah" saves it
    with tempfile.TemporaryDirectory() as tmp:
        state_file = Path(tmp) / "workspace_sessions.json"
        storage.save_json(state_file, {
            "tes": {
                "slug": "tes", "name": "tes", "saved_at": "2026-12-02 12:00", "updated_at": 100.0,
                "active_workspace": "2", "windows": [], "environment": {},
            }
        }, mode=0o600)
        with replaced(ws, STATE_FILE=state_file, _pending_session={}), \
             replaced(ws.ld, _hypr_json=lambda q: [], _active_workspace=lambda: "2", dispatch=lambda *a: True):
            ask = ws.restore_workspace_session("")
            assert "Mau pulihkan tes" in ask, ask
            done = ws.answer_about_session("ya")
            assert done and "dipulihkan" in done, done

            # Shorthand saved-session route: "jalankan tes"
            hit = routes.match_route("jalankan tes")
            assert hit == ("restore_workspace_session", {"name": "tes", "replace": False}), hit

            # Half-command save -> follow-up name
            ask_save = ws.save_workspace_session("")
            assert "mau disebut apa" in ask_save.lower(), ask_save
            with replaced(ws, capture_current=lambda name: {
                "slug": "kuliah", "name": name, "saved_at": "2026-12-02 12:25", "updated_at": 200.0,
                "active_workspace": "1",
                "windows": [{"class": "kitty", "workspace": "1", "app_label": "Kitty"}],
                "environment": {},
            }):
                saved_reply = ws.answer_about_session("kuliah")
            assert saved_reply and "kuliah" in saved_reply and "disimpan" in saved_reply, saved_reply


def test_floating_terminal_and_commands_window():
    import re
    import hud_server
    import linux_desktop as ld
    import system_control as sc
    import window_manager

    # 1. commands.html <title> must match hud_server.COMMANDS_TITLE so _commands_window & _float_commands match
    html = (Path(__file__).resolve().parents[1] / "hud" / "commands.html").read_text(encoding="utf-8")
    m = re.search(r"<title>([^<]+)</title>", html)
    assert m and m.group(1) == hud_server.COMMANDS_TITLE, (m.group(1) if m else None, hud_server.COMMANDS_TITLE)
    assert "simpan ruang kerja" in html and "buka ruang kerja" in html and "kembalikan ruang kerja sebelumnya" in html

    # 2. _float_panel floats, resizes, focuses, and centers the Daftar Perintah window
    dispatched = []
    fake_win = {"hwnd": "0xabc1", "title": hud_server.COMMANDS_TITLE, "class": "chrome-127.0.0.1__commands-Default"}
    with replaced(window_manager, _windows=lambda: [fake_win]), \
         replaced(ld,
                  _hypr_json=lambda q: [{"focused": True, "width": 1920, "height": 1080, "scale": 1.0}] if q == "monitors"
                  else [{"address": "0xabc1", "floating": False}],
                  dispatch=lambda *a: dispatched.append(a) or True):
        assert hud_server._commands_window() == fake_win
        hud_server._float_commands()
    assert ("togglefloating", "address:0xabc1") in dispatched, dispatched
    assert any(d[0] == "resizewindowpixel" and "address:0xabc1" in d[1] for d in dispatched), dispatched
    assert ("focuswindow", "address:0xabc1") in dispatched and ("centerwindow",) in dispatched, dispatched

    # 3. Opening a terminal via ld.open_terminal or sc._linux_launch("kitty") dispatches floating & centered exec
    term_cmds = []
    with replaced(ld,
                  terminal=lambda: "/usr/bin/kitty",
                  _hypr_json=lambda q: [{"focused": True, "width": 1920, "height": 1080, "scale": 1.0}] if q == "monitors" else [],
                  opening_quietly=lambda: False,
                  dispatch=lambda *a: term_cmds.append(a) or True,
                  spawn=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should use floating hyprctl exec"))), \
         replaced(ld.shutil, which=lambda x: f"/usr/bin/{x}" if x in ("hyprctl", "kitty") else None):
        assert sc._linux_launch("kitty") == "kitty"
    assert term_cmds and term_cmds[0][0] == "exec" and term_cmds[0][1].startswith("[float;size ") and ";center]" in term_cmds[0][1], term_cmds


def test_local_piper_primary_engine_offline():
    import config
    import settings
    import tts

    # 1. Control Panel offers Piper as a first-class TTS engine
    tts_field = next(f for f in settings.schema() if f["key"] == "TTS_ENGINE")
    opt_vals = [o["value"] if isinstance(o, dict) else o[0] for o in tts_field["options"]]
    assert "piper" in opt_vals and "edge" in opt_vals, opt_vals

    # 2. When TTS_ENGINE == "piper", _synthesize uses ONLY piper (zero Edge / gTTS calls) and caches .wav
    called = []
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = Path(tmp) / "cache"
        cache_dir.mkdir()
        audio_dir = Path(tmp) / "audio"
        audio_dir.mkdir()
        id_model = Path(tmp) / "id.onnx"
        en_model = Path(tmp) / "en.onnx"
        id_model.write_bytes(b"id")
        en_model.write_bytes(b"en")

        eng = object.__new__(tts.NeuralVoice)
        eng.edge_down_until = 0.0
        eng._stop = __import__("threading").Event()

        def fake_piper(text, path):
            called.append((text, tts.NeuralVoice._piper_model_for(text).name))
            path.write_bytes(b"RIFF1234WAVE")

        with replaced(config, TTS_ENGINE="piper"), \
             replaced(tts, CACHE_DIR=cache_dir, AUDIO_DIR=audio_dir, PIPER_MODEL=id_model, PIPER_MODEL_EN=en_model), \
             replaced(eng,
                      _synth_piper=fake_piper,
                      _synth_edge=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("edge must NOT be called")),
                      _synth_gtts=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("gtts must NOT be called"))):
            assert eng._cache_engines() == ["piper"]
            p_id, kept_id = eng._synthesize("Halo Tuan, sistem normal.")
            p_en, kept_en = eng._synthesize("Hello, the system is ready for you.")
            assert p_id and p_id.suffix == ".wav" and kept_id is True
            assert p_en and p_en.suffix == ".wav" and kept_en is True
            assert called == [("Halo Tuan, sistem normal.", "id.onnx"), ("Hello, the system is ready for you.", "en.onnx")], called
            # Cache hit on second call -> no re-synthesis
            p_id2, kept_id2 = eng._synthesize("Halo Tuan, sistem normal.")
            assert p_id2 == p_id and kept_id2 is True and len(called) == 2


def test_agenda_notes_open_and_active_workspace_placement():
    import agenda
    import brain
    import hud_server
    import linux_desktop as ld
    import media
    import window_manager

    # 1. "daftar agenda" / "buka daftar agenda" / variants open the Agenda window instead of reading events
    opened_agenda, listed_agenda, closed_agenda = [], [], []
    with replaced(hud_server,
                  open_agenda=lambda: opened_agenda.append(True) or True,
                  close_agenda=lambda: closed_agenda.append(True) or True), \
         replaced(agenda,
                  list_events=lambda days=30, start=0, keyword="": listed_agenda.append((days, start, keyword)) or "daftar"):
        for phrase in (
            "daftar agenda",
            "buka daftar agenda",
            "tampilkan daftar agenda",
            "lihat daftar agenda",
            "daftar agenda saya",
            "daftar jadwal",
            "buka jendela agenda",
            "pengelola agenda",
            "tampilkan kalender",
            "buka kalender",
        ):
            opened_agenda.clear()
            listed_agenda.clear()
            reply = agenda.handle(phrase)
            assert opened_agenda == [True] and not listed_agenda, (phrase, opened_agenda, listed_agenda, reply)
            assert brain._route(phrase) == ("open_agenda_page", {}), (phrase, brain._route(phrase))

        # Spoken queries with timeframe or explicit read/check verb still call list_events
        for phrase in ("agenda minggu ini", "cek agenda", "apa saja jadwal saya", "bacakan agenda", "daftar agenda hari ini"):
            opened_agenda.clear()
            listed_agenda.clear()
            agenda.handle(phrase)
            assert listed_agenda and not opened_agenda, (phrase, opened_agenda, listed_agenda)

        # Closing variants
        for phrase in ("tutup daftar agenda", "tutup jendela agenda", "tutup agenda"):
            closed_agenda.clear()
            agenda.handle(phrase)
            assert closed_agenda == [True], (phrase, closed_agenda)

    # 2. Notes panel routing includes "buka daftar catatan" & "daftar catatan" while keeping verbal list_notes
    for phrase in ("buka daftar catatan", "daftar catatan", "daftar catatan saya", "tampilkan daftar catatan", "lihat daftar catatan"):
        assert brain._route(phrase) == ("open_last_note", {}), (phrase, brain._route(phrase))
    for phrase in ("catatan saya apa saja", "cek catatan", "ada catatan apa saja"):
        assert brain._route(phrase) == ("list_notes", {}), (phrase, brain._route(phrase))

    # 3. Dedicated Digidaw Chrome profile avoids chrome-.+-Default browser workspace rules
    cmd = hud_server._panel_cmd("/usr/bin/google-chrome-stable", "http://127.0.0.1:8765/agenda", 1280, 880)
    assert any(a.startswith("--user-data-dir=") and "hud_browser" in a for a in cmd), cmd
    assert "--profile-directory=Digidaw" in cmd, cmd
    assert "--app=http://127.0.0.1:8765/agenda" in cmd, cmd

    # 4. Opening a brand-new panel while on workspace 3 launches it on workspace 3 (not workspace 2)
    dispatched = []
    with replaced(window_manager, _windows=lambda: []), \
         replaced(media, browser_exe=lambda: "/usr/bin/google-chrome-stable"), \
         replaced(hud_server, _server=object(), _float_agenda=lambda ws="": None, _float_notes=lambda ws="": None,
                  _float_commands=lambda ws="": None, _place_panel=lambda *a, **kw: None), \
         replaced(ld,
                  hyprland=lambda: True,
                  _hypr_json=lambda q: {"id": 3, "name": "3"} if q == "activeworkspace"
                  else ([{"focused": True, "width": 1920, "height": 1080, "scale": 1.0}] if q == "monitors" else []),
                  dispatch=lambda *a: dispatched.append(a) or True):
        assert hud_server.open_agenda() is True
        assert hud_server.open_notes() is True
        assert hud_server.open_commands() is True
        hud_server.open_window()
    exec_lines = [d[1] for d in dispatched if d[0] == "exec"]
    assert len(exec_lines) == 4, exec_lines
    assert exec_lines[0].startswith("[workspace 3;float;size ") and "/agenda" in exec_lines[0], exec_lines[0]
    assert exec_lines[1].startswith("[workspace 3;float;size ") and "/notes" in exec_lines[1], exec_lines[1]
    assert exec_lines[2].startswith("[workspace 3;float;size ") and "/commands" in exec_lines[2], exec_lines[2]
    assert exec_lines[3].startswith("[workspace 3] ") and "--start-maximized" in exec_lines[3], exec_lines[3]

    # 5. An already-open panel sitting on workspace 2 is moved onto the user's current workspace (3), not jumping away to 2
    moved_calls, focused_calls = [], []
    existing_agenda = {"hwnd": "0xag2", "title": hud_server.AGENDA_TITLE, "class": "chrome-127.0.0.1__agenda-Digidaw", "workspace": "2"}
    with replaced(window_manager,
                  _windows=lambda: [existing_agenda],
                  _force_foreground=lambda hwnd: focused_calls.append(hwnd)), \
         replaced(hud_server, _float_panel=lambda *a, **kw: None), \
         replaced(ld,
                  _hypr_json=lambda q: {"id": 3, "name": "3"} if q == "activeworkspace" else [],
                  dispatch=lambda *a: moved_calls.append(a) or True):
        assert hud_server.open_agenda() is True
    assert ("movetoworkspacesilent", "3,address:0xag2") in moved_calls, moved_calls
    assert focused_calls == ["0xag2"], focused_calls

    # 6. Fallback guard in _place_panel rescues a panel that landed on workspace 2 back to target_ws=1
    rescue_calls = []
    stray_win = {"hwnd": "0xnt2", "title": hud_server.NOTES_TITLE, "class": "chrome-127.0.0.1__notes-Digidaw", "workspace": "2"}
    with replaced(window_manager, _windows=lambda: [stray_win]), \
         replaced(ld,
                  _hypr_json=lambda q: {"id": 2, "name": "2"} if q == "activeworkspace"
                  else ([{"focused": True, "width": 1920, "height": 1080, "scale": 1.0}] if q == "monitors"
                        else [{"address": "0xnt2", "floating": False, "workspace": {"id": 2, "name": "2"}}]),
                  dispatch=lambda *a: rescue_calls.append(a) or True):
        hud_server._place_panel(hud_server._notes_window, target_ws="1", floating=True)
    assert ("movetoworkspacesilent", "1,address:0xnt2") in rescue_calls, rescue_calls
    assert ("workspace", "1") in rescue_calls, rescue_calls
    assert ("togglefloating", "address:0xnt2") in rescue_calls, rescue_calls
    assert ("focuswindow", "address:0xnt2") in rescue_calls and ("centerwindow",) in rescue_calls, rescue_calls


def test_silent_mode_varied_replies_workspace_optimizations_and_launcher():
    import core
    import hud_server
    import linux_desktop as ld
    import media
    import persona
    import storage
    import window_manager

    # 1. Mode diam/senyap: crisp, short, varied, includes requested phrasing, zero wordy lecture
    persona.forget_said()
    c = core.DigidawCore(voice_enabled=False)
    try:
        seen = [c.pause() for _ in range(6)]
        assert all(len(r.split()) <= 8 and "tombol di HUD" not in r and "Digidaw, aktif" not in r for r in seen), seen
        assert len(set(seen)) == 6, seen
        assert any("saya akan diam" in r.lower() or "aku akan diam" in r.lower() for r in core.DigidawCore.PAUSE_REPLIES)
        timed = c.pause(minutes=15)
        assert "15 menit" in timed and len(timed.split()) <= 10, timed
        # Resume is also varied across repeated pauses
        wakes = []
        for _ in range(3):
            c.pause()
            wakes.append(c.resume(speak=False))
        assert len(set(wakes)) >= 2, wakes
    finally:
        c.resume(speak=False)

    # 2. Persona rewrites produce varied natural speech for notes, mute, power mode, keyboard light, workspace sessions
    persona.forget_said()
    title = persona.T
    for raw, min_vars in (
        (f"Membuka pengelola catatan, {title}.", 4),
        (f"Suara dimatikan, {title}.", 4),
        (f"Mode daya sekarang seimbang, {title}.", 4),
        (f"Lampu keyboard saya matikan, {title}.", 4),
        (f"Ruang kerja Ngoding dipulihkan, {title}: 2 aplikasi dibuka; daya balanced.", 4),
        (f"Ruang kerja Ngoding sudah disimpan, {title}: 3 jendela di workspace 1, 2 (Firefox, Kitty).", 4),
    ):
        vs = persona.variants(raw)
        assert len(vs) >= min_vars, (raw, vs)
    assert all("balanced" not in v for v in persona.variants(f"Ruang kerja X dipulihkan, {title}: daya balanced.")), "should speak 'seimbang'"

    # 3. Workspace session optimizations: bare name route, delete all, interactive half-delete, scored matching, settler
    with tempfile.TemporaryDirectory() as tmp:
        state_file = Path(tmp) / "workspace_sessions.json"
        dir_a = str(Path(tmp) / "projA")
        dir_b = str(Path(tmp) / "projB")
        Path(dir_a).mkdir()
        Path(dir_b).mkdir()
        seeded = {
            "tempur": {
                "slug": "tempur", "name": "tempur", "saved_at": "2026-12-02 18:00", "updated_at": 100.0,
                "active_workspace": "2",
                "windows": [
                    {"class": "kitty", "initialClass": "kitty", "process": "kitty", "title": "projA", "workspace": "1",
                     "floating": False, "fullscreen": 0, "at": [0, 0], "size": [900, 900], "cwd": dir_a, "launch_cmd": ["kitty", "--directory", dir_a], "app_label": "Kitty"},
                    {"class": "kitty", "initialClass": "kitty", "process": "kitty", "title": "projB", "workspace": "2",
                     "floating": False, "fullscreen": 0, "at": [0, 0], "size": [900, 900], "cwd": dir_b, "launch_cmd": ["kitty", "--directory", dir_b], "app_label": "Kitty"},
                ],
                "environment": {},
            },
            "tes": {
                "slug": "tes", "name": "tes", "saved_at": "2026-12-02 12:00", "updated_at": 90.0,
                "active_workspace": "1", "windows": [], "environment": {},
            },
        }
        storage.save_json(state_file, seeded, mode=0o600)

        with replaced(ws, STATE_FILE=state_file):
            # Direct bare name route ("ruang kerja tempur" / "sesi tempur")
            assert brain._route("ruang kerja tempur") == ("restore_workspace_session", {"name": "tempur", "replace": False})
            assert brain._route("sesi tempur") == ("restore_workspace_session", {"name": "tempur", "replace": False})
            # Half-command delete & delete-all routes
            assert brain._route("hapus ruang kerja") == ("delete_workspace_session", {"name": ""})
            assert brain._route("hapus semua ruang kerja") == ("delete_workspace_session", {"name": "semua"})

            # Smart scored matching: 2 live terminals already in their matching cwd & workspace stay untouched (0 moves!)
            live_terms = [
                {"address": "0xk2", "mapped": True, "class": "kitty", "initialClass": "kitty", "title": "projB", "pid": 202,
                 "workspace": {"id": 2, "name": "2"}, "floating": False, "fullscreen": 0, "at": [0, 0], "size": [900, 900]},
                {"address": "0xk1", "mapped": True, "class": "kitty", "initialClass": "kitty", "title": "projA", "pid": 201,
                 "workspace": {"id": 1, "name": "1"}, "floating": False, "fullscreen": 0, "at": [0, 0], "size": [900, 900]},
            ]
            dispatches = []
            with replaced(ws, _terminal_cwd=lambda pid: {201: dir_a, 202: dir_b}.get(pid, ""),
                          _get_brightness=lambda: None, _get_power_profile=lambda: ""), \
                 replaced(ws.ld,
                          _hypr_json=lambda q: live_terms if q == "clients" else {"id": 2, "name": "2"},
                          _active_workspace=lambda: "2",
                          _process_name=lambda pid: "kitty",
                          get_volume=lambda: None,
                          dispatch=lambda *a: dispatches.append(a) or True):
                reply = ws.restore_workspace_session("tempur", replace=False)
            assert not any(d[0] == "movetoworkspacesilent" for d in dispatches), dispatches
            assert "sudah di posisinya" in reply, reply

            # Background settler rescues a newly spawned app pulled to wrong workspace (e.g. firefox -> WS 1 instead of 2)
            settle_dispatches = []
            new_ff = {"address": "0xff9", "mapped": True, "class": "firefox", "initialClass": "firefox", "title": "Firefox",
                      "pid": 303, "workspace": {"id": 1, "name": "1"}, "floating": False, "fullscreen": 0, "at": [0, 0], "size": [1900, 1000]}
            with replaced(ws.time, sleep=lambda _s: None), \
                 replaced(ws.ld,
                          _hypr_json=lambda q: [new_ff] if q == "clients" else {"id": 1, "name": "1"},
                          _active_workspace=lambda: "1",
                          _process_name=lambda pid: "firefox",
                          dispatch=lambda *a: settle_dispatches.append(a) or True):
                settled = ws._settle_spawned_windows(
                    [{"class": "firefox", "initialClass": "firefox", "process": "firefox", "workspace": "2", "floating": False}],
                    before_addrs={"0xold"},
                    active_ws="2",
                    timeout=1.0,
                )
            assert settled == 1 and ("movetoworkspacesilent", "2,address:0xff9") in settle_dispatches, (settled, settle_dispatches)
            assert ("workspace", "2") in settle_dispatches, settle_dispatches

            # Half-command delete -> reply "semua" -> confirm -> all deleted
            safety.cancel()
            ask = ws.delete_workspace_session("")
            assert "mana yang mau dihapus" in ask and "tempur" in ask, ask
            guard_all = ws.answer_about_session("semua")
            assert guard_all and "MENUNGGU_KONFIRMASI" in guard_all, guard_all
            done_all = safety.confirm()
            assert "Semua 2 ruang kerja tersimpan sudah dihapus" in done_all, done_all
            assert storage.load_json(state_file, {}) == {}

    # 4. App menu launcher (start_digidaw.sh + hud_server.open_window_blocking) opens HUD on active workspace
    launcher = (Path(__file__).resolve().parents[1] / "start_digidaw.sh").read_text(encoding="utf-8")
    assert "hud_server.py" in launcher and "--open" in launcher and "--background" in launcher
    moved, focused = [], []
    existing_hud = {"hwnd": "0xhud2", "title": "DIGIDAW HUD", "class": "chrome-127.0.0.1__-Digidaw", "workspace": "2"}
    with replaced(hud_server, _server=object()), \
         replaced(window_manager, _windows=lambda: [existing_hud], _force_foreground=lambda h: focused.append(h)), \
         replaced(ld,
                  _hypr_json=lambda q: {"id": 1, "name": "1"} if q == "activeworkspace" else [],
                  dispatch=lambda *a: moved.append(a) or True):
        assert hud_server.open_window_blocking(wait_server=0.1) is True
    assert ("movetoworkspacesilent", "1,address:0xhud2") in moved and focused == ["0xhud2"], (moved, focused)


if __name__ == "__main__":
    for fn in (
        test_capture_skips_digidaw_and_special_and_captures_cwd,
        test_save_list_describe_and_permissions,
        test_restore_moves_existing_spawns_missing_and_creates_undo,
        test_delete_guarded_and_direct,
        test_fast_routes_and_brain_registration,
        test_interactive_followup_hearing_and_aec_short_frame,
        test_floating_terminal_and_commands_window,
        test_local_piper_primary_engine_offline,
        test_agenda_notes_open_and_active_workspace_placement,
        test_silent_mode_varied_replies_workspace_optimizations_and_launcher,
    ):
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
