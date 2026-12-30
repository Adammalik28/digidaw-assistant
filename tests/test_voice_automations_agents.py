"""Comprehensive tests for the 3-pillar upgrade:
1. Voice Accuracy, Tri-Modal Wake Fusion, Phonetic N-Best, & Tier-0 Experience Fast-Path (<1 ms)
2. Smart Automation Rules ("Kalau X maka Y" & Scheduled Routines), Fast Routine Website-Tab Batching, & Mind Streak Preservation
3. Terminal AI Coding Agent Companion (Antigravity / agy, Claude Code, Gemini CLI, Codex, Aider) + Long Builds + 15m Class/Agenda Reminders + Focus DND
"""
import datetime
import os
import pathlib
import sys
import tempfile
import time
from unittest.mock import MagicMock, patch

os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import agenda
import agent_monitor
import automations
import brain
import experience
import hearing
import jadwal_kuliah
import mind
import name_spotter
import notifications
import protocols
import safety
import stt
import watchers


def test_wake_aware_nbest_and_indonesian_phonetic_matching():
    # Wake-prefixed N-best: candidate #1 has garbled command ("klip 1 menit"), candidate #2 has clean command ("skip 1 menit") + candidate #3 confirms exact "Digidaw"
    picked = hearing.best_guess(["digital klip 1 menit", "digital skip 1 menit", "digidaw klip 1 menit"])
    assert picked == "Digidaw skip 1 menit", f"Unexpected N-best pick: {picked!r}"

    # Alias-only candidates preserve alias (so loose=True safety stays intact unless spotter+voiceprint confirm)
    picked_alias = hearing.best_guess(["digital tutup bread", "digital tutup brave"])
    assert picked_alias.lower() == "digital tutup brave", f"Unexpected alias N-best: {picked_alias!r}"

    # Unrelated random candidate ("lagi dong" vs "IG") is still rejected
    assert not hearing._sounds_alike("lagi dong", "ig")
    # Indonesian phonetic confusions ("chip" ~ "skip", "padukan" ~ "majukan") are recognized as alike
    assert hearing._sounds_alike("chip 1 menit", "skip 1 menit")
    assert hearing._sounds_alike("padukan musik", "majukan musik")


def test_trimodal_wake_fusion_and_boot_dormant_guard():
    with patch.object(name_spotter.spotter, "sure", return_value=True):
        # Active & confirmed owner voice + low speaker echo -> promotes loose alias to exact "Digidaw ..."
        promoted = stt.SpeechToText._with_spot(
            "digital hari ini enaknya ngapain",
            spot=0.95, duration=2.1, own=0.05,
            user_voice=True, active_ready=True,
        )
        assert promoted == "Digidaw hari ini enaknya ngapain", f"Expected tri-modal promotion, got: {promoted!r}"

        # When boot_dormant / paused (active_ready=False), MUST NOT promote arbitrary sentences!
        blocked = stt.SpeechToText._with_spot(
            "digital hari ini enaknya ngapain",
            spot=0.95, duration=2.1, own=0.05,
            user_voice=True, active_ready=False,
        )
        assert blocked == "digital hari ini enaknya ngapain", f"Boot dormant / paused leaked promotion: {blocked!r}"

        # When speaker echo is loud (own=0.65), MUST NOT promote!
        loud_blocked = stt.SpeechToText._with_spot(
            "digital hari ini enaknya ngapain",
            spot=0.95, duration=2.1, own=0.65,
            user_voice=True, active_ready=True,
        )
        assert loud_blocked == "digital hari ini enaknya ngapain"


def test_experience_tier0_fast_route_and_slot_transfer():
    with tempfile.TemporaryDirectory() as tmp:
        exp_file = pathlib.Path(tmp) / "experience.json"
        with patch.object(experience, "FILE", exp_file):
            experience._items = None
            # Seen once -> not yet promoted
            experience.note("bikin kipasnya jadi 25", "fan_speed", {"percent": 25})
            assert experience.fast_route("bikin kipasnya jadi 25") is None

            # Seen twice -> promoted to <1ms Tier-0 fast path + single-number slot transfer!
            experience.note("bikin kipasnya jadi 25", "fan_speed", {"percent": 25})
            t0 = time.perf_counter()
            hit_exact = experience.fast_route("bikin kipasnya jadi 25")
            dt_ms = (time.perf_counter() - t0) * 1000
            assert hit_exact == ("fan_speed", {"percent": 25}) and dt_ms < 25, f"Got {hit_exact} in {dt_ms:.2f}ms"

            # Safe numeric slot transfer ("25" -> "60")
            hit_slot = brain._route("bikin kipasnya jadi 60")
            assert hit_slot == ("fan_speed", {"percent": 60}), f"Slot transfer failed: {hit_slot}"

            # Out-of-range slot ("250" percent) rejected
            assert experience.fast_route("bikin kipasnya jadi 250") is None

            # Forget removes it immediately
            experience.forget("bikin kipasnya jadi 25")
            assert experience.fast_route("bikin kipasnya jadi 25") is None
            experience._items = None


def test_smart_automations_parsing_safety_and_execution():
    with tempfile.TemporaryDirectory() as tmp:
        auto_file = pathlib.Path(tmp) / "automations.json"
        with patch.object(automations, "STATE_FILE", auto_file):
            automations._loaded = False
            automations._rules.clear()

            # 1. Dangerous tools are blocked permanently
            bad = automations.add_automation("kalau baterai di bawah 20 persen, matikan komputer")
            assert "tidak diizinkan" in bad.lower() and len(automations.snapshot()) == 0, bad

            # 2. Scheduled rule ("Setiap hari kerja jam 8 pagi jalankan mode santai")
            res1 = automations.add_automation("Setiap hari kerja jam 8 pagi jalankan mode santai")
            assert "Aturan otomatis tersimpan" in res1, res1

            # 3. App open rule ("Setiap kali buka Discord pindahkan ke workspace 1")
            res2 = automations.add_automation("Setiap kali buka Discord pindahkan ke workspace 1")
            assert "Aturan otomatis tersimpan" in res2 and "workspace 1" in res2, res2

            # 4. Agent done rule ("Kalau Antigravity selesai lampu warna hijau")
            res3 = automations.add_automation("Kalau Antigravity selesai, lampu warna hijau")
            assert "Aturan otomatis tersimpan" in res3, res3
            assert len(automations.snapshot()) == 3

            # Verify agent_done execution triggers lamp_color(hijau)
            called = []
            with patch.dict(brain.TOOL_MAP, {"lamp_color": lambda **kw: called.append(kw) or "Lampu hijau."}):
                automations.on_agent_done({"slug": "antigravity", "brand": "Antigravity", "project": "digidaw"})
                time.sleep(0.15)
            assert any(c.get("color") == "hijau" for c in called), f"Expected lamp_color hijau, got {called}"

            # Toggle & delete via voice routes
            assert brain._route("daftar aturan otomatis") == ("list_automations", {})
            tog_msg = automations.toggle_automation("discord", enabled=False)
            assert "dinonaktifkan" in tog_msg
            del_msg = automations.delete_automation("semua")
            assert "3 aturan otomatis dihapus" in del_msg and len(automations.snapshot()) == 0


def test_terminal_coding_agent_monitor_and_companion_skills():
    saved_sessions = dict(agent_monitor._sessions)
    saved_announce = agent_monitor.ANNOUNCE
    try:
        with tempfile.TemporaryDirectory() as tmp:
            proj_file = pathlib.Path(tmp) / "last_projects.json"
            with patch.object(agent_monitor, "PROJECTS_HISTORY_FILE", proj_file):
                agent_monitor._sessions.clear()
                agent_monitor._last_announce_at = 0.0
                safety._pending = None
                spoken = []
                agent_monitor.ANNOUNCE = lambda text, level="info", **kw: spoken.append((text, level, kw))

                # Webhook / external event: working -> done while user is on workspace 2 (agent on workspace 3)
                agent_monitor.on_external_event({
                    "agent": "Antigravity", "project": "digidaw",
                    "cwd": str(pathlib.Path(__file__).resolve().parents[1]),
                    "workspace": "3", "status": "working",
                })
                agent_monitor._sessions["ext:antigravity:digidaw"]["hwnd"] = "0xabc3"

                st_working = agent_monitor.agent_status("antigravity")
                assert "Antigravity sedang bekerja di proyek digidaw di workspace 3" in st_working, st_working

                # Case A: User is staring directly at 0xabc3 -> must stay quiet!
                with patch.object(agent_monitor, "_user_looking_at_terminal", return_value=True), \
                     patch("presence.is_away", return_value=False):
                    agent_monitor.on_external_event({
                        "agent": "Antigravity", "project": "digidaw",
                        "cwd": str(pathlib.Path(__file__).resolve().parents[1]),
                        "workspace": "3", "status": "done", "duration": 25,
                    })
                    time.sleep(0.2)
                assert len(spoken) == 0, f"Should not speak when user is staring at terminal: {spoken}"

                # Case B: User is on another workspace -> speaks & offers workspace jump ("ya" focuses 0xabc3!)
                agent_monitor._sessions["ext:antigravity:digidaw"]["hwnd"] = "0xabc3"
                with patch.object(agent_monitor, "_user_looking_at_terminal", return_value=False), \
                     patch.object(agent_monitor, "_quiet_voice_blocked", return_value=False), \
                     patch("presence.is_away", return_value=False):
                    agent_monitor.on_external_event({
                        "agent": "Antigravity", "project": "digidaw",
                        "cwd": str(pathlib.Path(__file__).resolve().parents[1]),
                        "workspace": "3", "status": "done", "duration": 25,
                    })
                    time.sleep(0.25)
                assert len(spoken) == 1 and "Antigravity di proyek digidaw" in spoken[0][0], f"Got: {spoken}"
                assert safety.has_pending(), "Expected pending workspace-jump confirmation"

                focused = []
                with patch("linux_desktop.switch_workspace", side_effect=lambda ws: focused.append(("ws", ws)) or True), \
                     patch("linux_desktop.focus", side_effect=lambda h: focused.append(("focus", h)) or True):
                    ans = safety.confirm()
                assert ("ws", "3") in focused and ("focus", "0xabc3") in focused, f"Focus failed: {focused}, ans={ans}"

                # Voice routes for coding agents & watchers
                assert brain._route("apakah Antigravity sudah selesai")[0] == "agent_status"
                assert brain._route("Claude lagi ngapain")[0] == "agent_status"
                assert brain._route("pindah ke terminal Antigravity") == ("focus_agent", {"agent": "antigravity"})
                assert brain._route("ringkas perubahan agen") == ("agent_changes", {})
                assert brain._route("ketik ke Antigravity pytest -q") == (
                    "send_to_agent", {"agent": "antigravity", "instruction": "pytest -q", "press_enter": False}
                )
                assert watchers.parse("kabari saya kalau Antigravity selesai") == ("agen", "antigravity", "")
    finally:
        agent_monitor._sessions.clear()
        agent_monitor._sessions.update(saved_sessions)
        agent_monitor.ANNOUNCE = saved_announce
        safety._pending = None


def test_fast_routine_website_tabs_mind_streak_and_15m_class_reminder():
    # 1. Website tab steps in protocols._expected_windows_for expect 0 new OS windows when browser is already open
    step_many_sites = {"say": "Buka Instagram dan tiktok", "tool": "open_many", "args": {"names": ["instagram", "tiktok"]}}
    assert protocols._expected_windows_for(step_many_sites, "open_many", "Membuka Instagram dan TikTok.", browser_open=True) == 0
    assert protocols._expected_windows_for({"tool": "open_website"}, "open_website", "Membuka GitHub.", browser_open=True) == 0

    # 2. Mind streak decays by at most 1 on ignore (2 -> 1, not 0!) and recovers via implicit confirmation
    with tempfile.TemporaryDirectory() as tmp:
        mind_dir = pathlib.Path(tmp) / "mind"
        with patch.object(mind, "DIR", mind_dir), \
             patch.object(mind, "HISTORY", mind_dir / "history.jsonl"), \
             patch.object(mind, "STATE", mind_dir / "state.json"):
            mind._loaded = True
            mind._events.clear()
            oid = "open_application:discord>move_to_workspace:discord:1"
            mind._state = {"offers": {oid: {"asked": 2, "yes": 2, "no": 0, "streak": 2, "snooze_until": 0.0, "auto": False}}}
            mind._ignored(oid)
            assert mind._state["offers"][oid]["streak"] == 1, f"Streak was wiped to 0: {mind._state}"
            # User performs that exact move within 2 minutes -> implicit confirmation bumps streak back to 2!
            mind.record("move_to_workspace", {"name": "discord", "workspace": "1"}, "Discord dipindah ke workspace 1.")
            assert mind._state["offers"][oid]["streak"] == 2 and mind._state["offers"][oid]["snooze_until"] == 0.0

    # 3. 15-minute pre-agenda step exists during daytime hours
    today = datetime.date.today()
    ev = {"id": "ev1", "title": "Kuliah Kecerdasan Buatan", "date": today.isoformat(), "time": "14:00", "remind_days": 1}
    step_keys = [s[0] for s in agenda._steps(ev, today)]
    assert "mins15" in step_keys, f"Expected 15m reminder step in {step_keys}"

    # 4. Mobile HUD includes Agents & Automations cards
    mobile_html = (pathlib.Path(__file__).resolve().parents[1] / "hud" / "mobile.html").read_text(encoding="utf-8")
    assert 'id="agentsCard"' in mobile_html and 'id="autoCard"' in mobile_html


def test_live_session_27nov_pm_fixes():
    import core
    import mobile_server
    import tts

    # 1. `bash -c "... antigravity ..."` and `python -c` one-liners MUST NOT match as fake duplicate agent sessions!
    assert agent_monitor._match_agent_spec("bash", ["bash", "-c", "grep antigravity ~/.gemini/antigravity-cli/x"]) is None
    assert agent_monitor._match_agent_spec("python", ["python", "-c", "import agy; print(1)"]) is None
    assert agent_monitor._match_agent_spec("agy", ["agy", "--continue"]) == ("antigravity", "Antigravity")
    assert agent_monitor._match_agent_spec("node", ["node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"]) == ("claude", "Claude Code")

    # 2. Natural location wording: never say awkward "di proyek home" when an agent runs in `~`
    assert agent_monitor._where_phrase("home", "5") == " di workspace 5"
    assert agent_monitor._where_phrase("terminal", "") == " di terminal"
    assert agent_monitor._where_phrase("digidaw", "3") == " di proyek digidaw di workspace 3"

    # 3. Multi-agent exact `(hwnd, workspace)` jump + workspace/project voice disambiguation
    saved_sessions = dict(agent_monitor._sessions)
    saved_announce = agent_monitor.ANNOUNCE
    try:
        agent_monitor._sessions.clear()
        agent_monitor._last_announce_at = 0.0
        safety._pending = None
        agent_monitor._sessions["101"] = {
            "key": "101", "pid": 101, "slug": "antigravity", "brand": "Antigravity",
            "project": "digidaw", "cwd": "/home/adam/Project/digidaw",
            "hwnd": "0xws3", "workspace": "3", "state": "idle",
            "started_at": 10.0, "work_started": 0.0, "idle_since": 0.0, "last_done_at": 20.0, "last_duration": 18.0,
            "changed_files": 0, "tool_children": 0, "summary": "",
        }
        agent_monitor._sessions["202"] = {
            "key": "202", "pid": 202, "slug": "antigravity", "brand": "Antigravity",
            "project": "home", "cwd": str(pathlib.Path.home()),
            "hwnd": "0xws5", "workspace": "5", "state": "done",
            "started_at": 10.0, "work_started": 0.0, "idle_since": 0.0, "last_done_at": 50.0, "last_duration": 22.0,
            "changed_files": 0, "tool_children": 0, "summary": "",
        }
        spoken = []
        agent_monitor.ANNOUNCE = lambda text, level="info", **kw: spoken.append(text)
        with patch.object(agent_monitor, "_user_looking_at_terminal", return_value=False), \
             patch.object(agent_monitor, "_quiet_voice_blocked", return_value=False), \
             patch("presence.is_away", return_value=False):
            agent_monitor._fire_done(agent_monitor._sessions["202"])
        assert len(spoken) == 1 and "proyek home" not in spoken[0] and "di workspace 5" in spoken[0], spoken
        focused = []
        with patch("linux_desktop.switch_workspace", side_effect=lambda ws: focused.append(("ws", ws)) or True), \
             patch("linux_desktop.focus", side_effect=lambda h: focused.append(("focus", h)) or True):
            safety.confirm()
            assert ("ws", "5") in focused and ("focus", "0xws5") in focused, focused
            focused.clear()
            agent_monitor.focus_agent("antigravity", workspace="3")
            assert ("ws", "3") in focused and ("focus", "0xws3") in focused, focused
            focused.clear()
            agent_monitor.focus_agent("antigravity digidaw")
            assert ("ws", "3") in focused and ("focus", "0xws3") in focused, focused

        assert brain._route("pindah ke Antigravity workspace 5") == ("focus_agent", {"agent": "antigravity", "workspace": "5"})
        assert brain._route("status Antigravity") == ("agent_status", {"agent": "antigravity"})
    finally:
        agent_monitor._sessions.clear()
        agent_monitor._sessions.update(saved_sessions)
        agent_monitor.ANNOUNCE = saved_announce
        safety._pending = None

    # 4. Mobile HUD armed state blocks `core._quiet()` so proactive alerts wait for user's command
    c = core.DigidawCore(voice_enabled=False)
    mobile_server.note_mobile_armed(5.0)
    try:
        assert mobile_server.is_armed()
        assert not c._quiet(), "core._quiet() must be False while Mobile HUD is armed"
    finally:
        mobile_server.clear_mobile_armed()
    assert not mobile_server.is_armed()

    # 5. Speaker echo rejection in `_barge_phrase` (high `aec.own_sound_share` + near-homophone `echo_of_own_voice`)
    old_saying = tts.tts_engine.saying
    try:
        tts.tts_engine.saying = "Pesan baru masuk di grup Keluarga Cendana sekarang"
        assert tts.echo_of_own_voice("cendana")
        assert tts.echo_of_own_voice("cendan")     # near-homophone fragment of own speech
        stopped = []
        with patch.object(tts, "stop", side_effect=lambda: stopped.append(1)), \
             patch.object(core, "chime", side_effect=lambda **kw: None), \
             patch.object(stt.stt_engine, "guesses", return_value=[]), \
             patch.object(core.aec, "voice_share", return_value=0.95), \
             patch.object(core.aec, "own_sound_share", return_value=0.88):
            c._second_opinion = lambda _h: "apa"
            c._voice = lambda _s, _e: (None, None)
            assert c._barge_phrase(b"\x10\x00" * 4000, 10.0, 10.7, clear_voice=True) is False and not stopped
    finally:
        tts.tts_engine.saying = old_saying


def test_commands_catalog_completeness_and_js_syntax():
    import everyday
    import re
    import shutil
    import subprocess

    cmd_path = pathlib.Path(__file__).resolve().parents[1] / "hud" / "commands.html"
    html = cmd_path.read_text(encoding="utf-8")

    # 1. All 14 capability categories (including dedicated obsidian) must be present in both nav pills and DATABASE cards
    expected_cats = {"core", "agents", "auto", "media", "time", "notes", "obsidian", "agenda", "msg", "lamp", "desktop", "sys", "info", "ai"}
    for cat in expected_cats:
        assert f'data-cat="{cat}"' in html, f"Missing nav pill for category {cat}"
        assert f'cat: "{cat}"' in html, f"Missing DATABASE entries for category {cat}"

    cards = re.findall(r'\bcat:\s*"([a-z]+)"', html)
    assert len(cards) >= 120, f"Expected >=120 comprehensive command cards, got {len(cards)}"

    # 2. Key newer capabilities must be searchable in commands.html
    for kw in (
        "344 SKILL AKTIF",
        "Digidaw, aktif", "Antigravity", "Claude Code", "aturan otomatis",
        "buat project", "buat gambar", "buat dokumen PDF", "kipas 50 persen",
        "lampu keyboard", "buka menu keyboard", "cek kesehatan digidaw",
        "mode gesture", "klik tombol", "langsung tutup semua aplikasi",
        "analisis keamanan", "riset tentang", "salin teks di layar",
        "mulai dikte", "QR HUD HP",
        "apa yang saya tunjuk", "terjemahkan ini", "buka pengaturan",
        "volume alarm 100 persen", "masukkan jadwal di layar ke agenda",
        "siapkan sesi belajar 25 menit", "rekam makro", "fokus pesan 30 menit",
        "respons suara singkat", "simpan percakapan sebagai",
        "buka papan tugas obsidian", "buka jaringan otak",
        "buka otak digidaw di obsidian", "buka canvas otak digidaw",
        "buka instruksi digidaw", "jalankan playbook", "buat review mingguan di obsidian",
    ):
        assert kw in html, f"Missing '{kw}' in hud/commands.html"

    # 3. Validate inline <script> JavaScript syntax with node --check if node is installed
    script_match = re.search(r"<script>([\s\S]+)</script>", html)
    assert script_match, "Missing <script> block in hud/commands.html"
    if shutil.which("node"):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as jsf:
            jsf.write(script_match.group(1))
            js_path = jsf.name
        try:
            chk = subprocess.run(["node", "--check", js_path], capture_output=True, text=True, timeout=5)
            assert chk.returncode == 0, f"JS syntax error in commands.html: {chk.stderr}"
        finally:
            os.unlink(js_path)

    # 4. Mobile HUD links to /commands and spoken help covers coding agents & daftar perintah
    mob_html = (pathlib.Path(__file__).resolve().parents[1] / "hud" / "mobile.html").read_text(encoding="utf-8")
    assert 'href="/commands"' in mob_html
    help_text = everyday.what_i_can_do()
    assert "Antigravity" in help_text and "daftar perintah" in help_text and "kesehatan" not in help_text.lower()


def test_morning_wake_up_and_28nov_log_fixes():
    import core
    import local_stt
    import sleep_assistant as sa

    # 1. Sleep pause covers the full 16h asleep() window so welcome_back never hijacks morning wake-up after 8-10h
    assert sa.SLEEP_PAUSE_MINUTES == 16 * 60

    # 2. All natural & sleepy-voice STT mishearings of "saya bangun" route cleanly to wake_up
    for phrase in (
        "saya bangun", "aku bangun", "udah bangun", "sudah bangun", "baru bangun",
        "daya bangun", "kaya bangun", "cahaya bangun", "sayang bangun", "saya bangunan",
        "ayo bangun", "bangun tidur", "saya bangun dong", "aku sudah bangun ya",
    ):
        assert brain._route(phrase) == ("wake_up", {}), f"Failed wake_up route for {phrase!r}: {brain._route(phrase)}"

    assert hearing.best_guess(["baya bangun", "saya bangun"], prefer_wake=False) == "saya bangun"
    assert hearing.best_guess(["buka kamera", "buka kamarnya"], prefer_wake=False) == "buka kamera"

    # 3. Context-aware fuzzy sleep wake ("sepanil" at 28 Nov 10:44) ONLY while asleep() is True
    saved_asleep = dict(sa._asleep)
    try:
        sa._asleep.clear()
        assert not core._woke_from_sleep("sepanil")
        sa._asleep.update(at=time.time() - 9 * 3600)
        assert core._woke_from_sleep("sepanil")
        assert core._woke_from_sleep("daya bangun")
        assert brain._route("selamat pagi") == ("wake_up", {})
        assert not core._woke_from_sleep("matikan musik")   # bedside command stays bedside!
    finally:
        sa._asleep.clear()
        sa._asleep.update(saved_asleep)

    # 4. Clipped "kan layar" routes to screen_power(on=True) in 0ms + truncated Whisper prompt echo rejected
    assert brain._route("kan layar") == ("screen_power", {"on": True})
    assert local_stt.prompt_echo("Digidaw, buka")

    # 5. "Ingatkan saya di anti Gravity sudah selesai" & contextual "Ingatkan saya jika sudah selesai"
    assert watchers.parse("Ingatkan saya di anti Gravity sudah selesai") == ("agen", "anti gravity", "")
    assert watchers.parse("Ingatkan jika Project di anti Gravity sudah selesai") == ("agen", "anti gravity", "")
    with tempfile.TemporaryDirectory() as tmp, patch.object(watchers, "STATE_FILE", pathlib.Path(tmp) / "w.json"):
        watchers._watches.clear()
        with patch.object(agent_monitor, "snapshot", return_value=[{"slug": "antigravity", "brand": "Antigravity", "state": "working"}]):
            assert watchers.parse("Ingatkan saya jika sudah selesai") == ("agen", "antigravity", "")
            msg = watchers.watch_for("program", "Antigravity")
            assert "agen antigravity selesai" in msg.lower(), msg
        watchers._watches.clear()

    # 6. Mobile/HUD "Cukup" when PC isn't speaking replies cleanly instead of local LLM "salah dengar"
    c = core.DigidawCore(voice_enabled=False)
    replied = []
    c._say_back = lambda text, source, reply, follow=True: replied.append((reply, follow))
    c._handle("Cukup", "hp")
    assert len(replied) == 1 and replied[0][1] is False and "salah dengar" not in replied[0][0].lower(), replied


def test_sleep_duration_and_29nov_fixes():
    import datetime
    import agenda
    import ai_status
    import brain
    import core
    import local_llm
    import persona
    import sleep_assistant as sa

    # 1. Bedtime route variants ("saya akan tidur", "sayakan tidur", "saya ingin tidur") & sleep_summary routes
    for phrase in ("saya ingin tidur", "saya akan tidur", "sayakan tidur", "saya kan tidur", "aku akan tidur",
                   "berangkat tidur", "pergi tidur", "tidur sekarang"):
        assert brain._route(phrase) == ("go_to_sleep", {}), f"Failed go_to_sleep route for {phrase!r}: {brain._route(phrase)}"
    for q in ("berapa lama saya tidur", "berapa jam saya tidur semalam", "tadi malam saya tidur berapa lama",
              "durasi tidur saya", "jam berapa saya tidur semalam"):
        assert brain._route(q) == ("sleep_summary", {}), f"Failed sleep_summary route for {q!r}: {brain._route(q)}"

    # 2. Automatic sleep duration calculation (bedtime -> wake_up), persistence across restore(), and silent overnight notes
    with tempfile.TemporaryDirectory() as tmp:
        sleep_file = pathlib.Path(tmp) / "sleep_state.json"
        with patch.object(sa, "STATE_FILE", sleep_file), \
             patch.object(sa, "_weather_line", return_value="Cuaca cerah 26 derajat."):
            sa._asleep.clear()
            sa._last_woke_sleep.clear()
            sa._overnight_notes.clear()
            sa.go_to_sleep()
            # Backdate bedtime by 7h 45m (27900 s) and simulate service restart restore()
            bed_ts = time.time() - (7 * 3600 + 45 * 60)
            sa._asleep["at"] = bed_ts
            sa._save_disk(active=sa._asleep)
            sa._asleep.clear()
            assert sa.restore() is True and sa.asleep() is True

            # A background reminder firing while asleep must NOT speak out loud, and must be held for wake_up()
            c = core.DigidawCore(voice_enabled=False)
            spoken = []
            with patch("tts.speak", side_effect=spoken.append):
                said_now = c.announce("Tuan, Antigravity di proyek digidaw sudah selesai mengerjakan tugasnya.", "reminder", push=False)
            assert said_now is False and spoken == [], spoken
            assert any("Antigravity" in n for n in sa._overnight_notes), sa._overnight_notes

            # Now wake up in the morning and verify exact duration + overnight note in morning report + sleep_summary()
            real_dt = datetime.datetime
            wake_dt = real_dt.fromtimestamp(time.time()).replace(hour=8, minute=30)
            with patch.object(sa.datetime, "datetime") as dt_mock:
                dt_mock.now.return_value = wake_dt
                report = sa.wake_up()
            assert "7 jam 45 menit" in report, report
            assert "Antigravity" in report, report
            summary = sa.sleep_summary()
            assert "7 jam 45 menit" in summary, summary
            sa._asleep.clear()
            sa._last_woke_sleep.clear()
            sa._overnight_notes.clear()

    # 3. Fullscreen VRAM thrashing guard: free VRAM rising after unload must NOT rewarm while browser stays fullscreen
    saved_rel = (local_llm._vram_released, local_llm._vram_release_kind, local_llm._last_request)
    try:
        local_llm._vram_released = False
        local_llm._vram_release_kind = ""
        local_llm._last_request = time.time() - 600
        fs_browser = {"process": "firefox", "class": "firefox", "fullscreen": 2, "title": "YouTube"}
        windowed_browser = {"process": "firefox", "class": "firefox", "fullscreen": 0, "title": "YouTube"}
        rewarms = []
        with patch.object(local_llm, "release_vram", side_effect=lambda reason="", kind="": (
            setattr(local_llm, "_vram_released", True),
            setattr(local_llm, "_vram_release_kind", kind or "fullscreen"),
            True,
        )[-1]), patch.object(local_llm, "rewarm", side_effect=lambda: rewarms.append(1)), \
             patch.object(local_llm, "_quiet_or_asleep", return_value=False):
            act1 = local_llm.maybe_manage_vram(front=fs_browser, away_seconds=0, free_vram_mb=100)
            assert act1 == "released"
            # 20s later, VRAM is now 3400 MB free because Qwen was unloaded, but browser is STILL fullscreen: must NOT rewarm!
            act2 = local_llm.maybe_manage_vram(front=fs_browser, away_seconds=0, free_vram_mb=3400)
            assert act2 == "" and rewarms == [], (act2, rewarms)
            # Once user exits fullscreen -> rewarms cleanly once
            act3 = local_llm.maybe_manage_vram(front=windowed_browser, away_seconds=0, free_vram_mb=3400)
            assert act3 == "rewarmed" and len(rewarms) == 1
    finally:
        local_llm._vram_released, local_llm._vram_release_kind, local_llm._last_request = saved_rel

    # 4. "pegada agenda besok" (misheard "cek ada agenda besok") lists tomorrow's agenda instead of adding "Pegada"
    with tempfile.TemporaryDirectory() as tmp, patch.object(agenda, "STATE_FILE", pathlib.Path(tmp) / "agenda.json"):
        agenda._loaded["file"] = None
        agenda._events.clear()
        res = agenda.handle("pegada agenda besok")
        assert res and any(w in res.lower() for w in ("kosong", "belum ada", "tidak ada jadwal")), res
        assert agenda._events == [], agenda._events
        # Whereas "agenda besok olahraga jam 9 pagi" STILL adds the event cleanly
        res_add = agenda.handle("agenda besok olahraga jam 9 pagi")
        assert res_add and "olahraga" in res_add.lower() and len(agenda._events) == 1, (res_add, agenda._events)
        agenda._events.clear()

    # 5. "IPA 10%" -> fan_speed(10), "butuh berapa lama laptop menyala" -> uptime, and "Semua aplikasi sudah ditutup" grammar
    assert brain._route("IPA 10%") == ("fan_speed", {"percent": 10})
    assert brain._route("butuh berapa lama laptop menyala") == ("uptime", {})
    closed_all_spoken = persona.speak("Semua aplikasi sudah ditutup, Tuan.")
    assert "jendela semua aplikasi" not in closed_all_spoken.lower(), closed_all_spoken

    # 6. Desktop HUD ai_status includes terminal coding agents & automations
    with patch("agent_monitor.snapshot", return_value=[{"slug": "antigravity", "brand": "Antigravity", "state": "working", "project": "digidaw", "workspace": "5"}]):
        ag_list = ai_status.agents()
        term_card = next((a for a in ag_list if a["id"] == "terminal_agent"), None)
        assert term_card and term_card["active"] is True and term_card.get("focus") == "antigravity", term_card


def test_lifelike_persona_rapport_and_30nov_upgrades():
    import brain
    import config
    import everyday
    import persona
    import personal_rapport

    # 1. Robotic alarm cancellation & double-"sudah waktunya" timer ring are transformed into natural Indonesian
    persona.forget_said()
    cancel_said = persona.speak(f"1 dibatalkan: alarm (05.30), {config.USER_TITLE}.")
    assert "1 dibatalkan" not in cancel_said and "pukul 05.30" in cancel_said, cancel_said
    # Immediate reschedule continuity ("diganti ke pukul 10.00")
    resched_said = persona.speak(f"Alarm 10.00 diset, {config.USER_TITLE}.")
    assert any(w in resched_said.lower() for w in ("diganti", "pindah", "berganti")) and "10.00" in resched_said, resched_said

    ring_said = persona.announcement(f"Waktu habis, {config.USER_TITLE}. Timer sudah selesai.", "reminder")
    assert ring_said.lower().count("waktunya") <= 1, f"No repeated 'waktunya' in {ring_said!r}"

    missed_said = persona.announcement(f"Saat Digidaw mati ada pengingat yang terlewat, {config.USER_TITLE}: alarm (10.00).", "reminder")
    assert "alarm pukul 10.00" in missed_said.lower(), missed_said

    # 2. New companion small_talk routes & context-aware 'doing' (notices working coding agent & watchers)
    assert brain._route("kamu masih di sana nggak") == ("small_talk", {"kind": "presence"})
    assert brain._route("temani saya begadang") == ("small_talk", {"kind": "accompany"})
    assert brain._route("semangati saya dong") == ("small_talk", {"kind": "encourage"})
    assert brain._route("ceritakan lelucon") == ("small_talk", {"kind": "joke"})
    assert brain._route("hahaha") == ("small_talk", {"kind": "laugh"})
    for kind in ("presence", "accompany", "encourage", "joke", "laugh"):
        reply = everyday.small_talk(kind)
        assert len(reply) >= 12, (kind, reply)
    with patch("agent_monitor.snapshot", return_value=[{"slug": "antigravity", "brand": "Antigravity", "state": "working"}]):
        doing_samples = {everyday.small_talk("doing") for _ in range(35)}
        assert any("Antigravity" in s for s in doing_samples), doing_samples

    # 3. Expanded emotional rapport: joy/accomplishment, sleepiness, hunger, frustration, nervousness
    for phrase in ("akhirnya tugasku selesai", "aku senang banget hari ini", "aduh ngantuk banget",
                   "aku lapar nih", "aduh kesal banget", "lagi deg-degan banget"):
        assert brain._route(phrase) == ("handle_emotion", {"text": phrase}), f"Failed emotion route for {phrase!r}: {brain._route(phrase)}"
        ans = personal_rapport.handle_emotion(phrase)
        assert len(ans) >= 20, (phrase, ans)

    # 4. Ambient vibe injected into local chat prompt ONLY when relevant (AMBIENT_TALK_RE)
    with patch.object(brain.hud_server, "_latest", {**brain.hud_server._latest, "weather": {"condition": "Hujan ringan", "temp": "25°C"}}), \
         patch("agent_monitor.snapshot", return_value=[{"slug": "antigravity", "brand": "Antigravity", "state": "working", "project": "digidaw"}]):
        p_mood = brain._talk_prompt(False, "malam ini hujan terus enaknya ngapain ya")
        assert "hujan ringan" in p_mood.lower() and "antigravity" in p_mood.lower(), p_mood
        p_fact = brain._talk_prompt(False, "siapa presiden pertama indonesia")
        assert "Suasana sekitar saat ini" not in p_fact, p_fact


def test_no_false_mid_speech_cutoffs_30nov_pm():
    import collections
    import os
    import numpy as np
    import aec
    import config
    import core
    import stt
    import tts
    import voiceprint

    # 1. Trust.good() must NOT trust an unconverged/drifted filter where predicted <= 1000 while mic echo is loud (6000)
    broken_trust = aec.Trust()
    for _ in range(180):
        broken_trust.note(6000, 500, 400)
    assert not broken_trust.good(), "Drifted filter (level 6000, predicted 500) must not be trusted"
    quiet_trust = aec.Trust()
    for _ in range(180):
        quiet_trust.note(900, 700, 600)
    assert quiet_trust.good(), "Genuinely quiet speaker/room remains trusted"

    # 2. _sync_streams drains drifted OS pipe backlogs in exact block multiples without breaking sample framing
    r_mic, w_mic = os.pipe()
    r_spk, w_spk = os.pipe()
    try:
        os.write(w_mic, b"\x01\x00" * (aec.BLOCK * 6))   # 6 blocks queued in mic pipe (> 4)
        os.write(w_spk, b"\x02\x00" * (aec.BLOCK * 3))   # 3 blocks queued in speaker pipe (>= 2)

        class _PipeWrap:
            def __init__(self, fobj):
                self.stdout = fobj

        with os.fdopen(r_mic, "rb", buffering=0) as fm, os.fdopen(r_spk, "rb", buffering=0) as fs:
            r_mic = r_spk = -1
            wrap_m, wrap_s = _PipeWrap(fm), _PipeWrap(fs)
            drained = aec._sync_streams(wrap_m, wrap_s, aec.BLOCK * 2)
            assert drained == (5 + 3), drained
            assert aec._pipe_unread(wrap_m) == aec.BLOCK * 2   # 1 causal lead block preserved
            assert aec._pipe_unread(wrap_s) == 0               # speaker backlog cleared
    finally:
        for fd in (r_mic, w_mic, r_spk, w_spk):
            if fd >= 0:
                os.close(fd)

    # 3. EchoCanceller (PARTITIONS=22, ~330ms) cancels 260ms delayed USB speaker echo (>14 dB)
    rng = np.random.default_rng(42)
    spk_sig = rng.normal(0, 3500, 16000 * 12)
    path = np.zeros(5000)
    path[4160], path[4360] = 1.4, -0.5                   # 260 ms USB buffer + room lag
    mic_sig = np.convolve(spk_sig, path)[:len(spk_sig)] + rng.normal(0, 35, len(spk_sig))
    canceller = aec.EchoCanceller()
    tail_left = []
    for i in range(0, len(mic_sig) - aec.BLOCK, aec.BLOCK):
        left, _ = canceller.process(spk_sig[i:i + aec.BLOCK], mic_sig[i:i + aec.BLOCK])
        if i >= (2 * len(mic_sig)) // 3:
            tail_left.append(left)
    gain_db = 10 * np.log10(np.mean(mic_sig[(2 * len(mic_sig)) // 3:] ** 2) / np.mean(np.concatenate(tail_left) ** 2))
    assert gain_db > 14, f"260ms USB speaker echo must be cancelled (>14 dB), got {gain_db:.1f} dB"

    # 4. echo_of_own_voice matches spoken Indonesian numbers & compound tech names ("Antigravity", "+65", "20", "34")
    saved_saying = tts.tts_engine.saying
    try:
        tts.tts_engine.saying = "Antigravity sedang bekerja di proyek digidaw di workspace 2 (3 menit 34 detik), kode +65 volume 20 persen."
        assert tts.echo_of_own_voice("tiga puluh empat")
        assert tts.echo_of_own_voice("dua puluh persen")
        assert tts.echo_of_own_voice("enam lima")
        assert tts.echo_of_own_voice("anti grafiti sedang")
        assert not tts.echo_of_own_voice("stop")
        assert not tts.echo_of_own_voice("cukup")
    finally:
        tts.tts_engine.saying = saved_saying

    # 5. Live barge-in (voice_enabled=True, stt_engine muted so _voice -> (None, None)):
    #    - Rejects Ardi's own voice via direct PCM voiceprint scoring (0.18 < 0.32)
    #    - Rejects short <0.7s unconfirmed speaker bursts when speaker monitor is active
    #    - Still stops immediately on explicit "cukup" / "stop proyek", AND stops on Tuan's voice (0.58)
    stopped = []
    c = core.DigidawCore(voice_enabled=False)
    c.voice_enabled = True
    t = np.arange(int(0.9 * aec.RATE)) / aec.RATE
    voice_pcm = (np.sin(2 * np.pi * 380 * t) * 5500).astype(np.int16).tobytes()
    short_pcm = voice_pcm[:int(0.55 * aec.RATE) * 2]
    fake_recent = collections.deque(maxlen=100)
    for k in range(35):
        fake_recent.append((10.0 + k * 0.03, 5e7, 3.5e7, 1.2e7, float((2500 ** 2) * aec.FRAME_SAMPLES)))

    saved_ready = aec._ready.is_set()
    aec._ready.set()
    try:
        with patch.object(tts, "stop", side_effect=lambda: stopped.append(1)), \
             patch.object(core, "chime", side_effect=lambda **kw: None), \
             patch.object(stt.stt_engine, "guesses", return_value=[]), \
             patch.object(c, "_voice", return_value=(None, None)), \
             patch.object(c, "_second_opinion", return_value="terima kasih"), \
             patch.object(aec, "_recent", fake_recent), \
             patch.object(tts.tts_engine, "saying", "Mode santai ya, hangat dan lembut, Tuan."), \
             patch.object(voiceprint, "line", return_value=0.32), \
             patch.object(voiceprint, "not_mine", side_effect=lambda sc: sc is not None and sc < 0.32):
            # (a) Ardi's TTS residual voice (score 0.18) -> must NOT stop Digidaw
            with patch.object(voiceprint, "score_sound", return_value=(0.18, None)):
                assert c._barge_phrase(voice_pcm, 10.0, 10.9, clear_voice=True) is False and not stopped
            # (b) Short 0.55s unconfirmed burst while speaker is booming (score None) -> must NOT stop Digidaw
            with patch.object(voiceprint, "score_sound", return_value=(None, None)):
                assert c._barge_phrase(short_pcm, 10.0, 10.55, clear_voice=True) is False and not stopped
            # (c) Tuan's real voice (score 0.58) -> DOES stop Digidaw
            with patch.object(voiceprint, "score_sound", return_value=(0.58, None)):
                assert c._barge_phrase(voice_pcm, 10.0, 10.9, clear_voice=True) is True and len(stopped) == 1
            # (d) Explicit "stop" with trailing speaker echo word ("stop hangat") -> ALWAYS stops even if score=0.18
            stopped.clear()
            with patch.object(c, "_second_opinion", return_value="stop hangat"), \
                 patch.object(voiceprint, "score_sound", return_value=(0.18, None)):
                assert c._barge_phrase(voice_pcm, 10.0, 10.9, clear_voice=True) is True and len(stopped) == 1
    finally:
        if not saved_ready:
            aec._ready.clear()

    # 6. _speak_chunks does NOT block self.link with prewarm("Ya.") right before prefetching chunk 1 on self.link
    eng = tts.NeuralVoice.__new__(tts.NeuralVoice)
    eng._stop = __import__("threading").Event()
    eng._answer_cut = False
    link_prewarms, prefetch_prewarms = [], []
    eng.link = type("L", (), {"prewarm": lambda self: link_prewarms.append(1)})()
    eng.prefetch_link = type("L", (), {"prewarm": lambda self: prefetch_prewarms.append(1)})()
    eng._is_cached = lambda ch: ch == "Selamat datang, Tuan."
    eng._begin_answer = lambda n: None
    eng._fetch_ahead = lambda text, use_link=False: (None, False)
    eng._speak_one = lambda chunk, prefetched=None, late=None: None
    eng._note_gap = lambda s: None
    with patch.object(config, "TTS_ENGINE", "edge"), patch.object(eng, "edge_ok", return_value=True):
        eng._speak_chunks(["Selamat datang, Tuan.", "Selama 13 menit tadi ada 4 pesan baru.", "Mau aku bacakan?"])
    assert link_prewarms == [] and prefetch_prewarms == [1], (link_prewarms, prefetch_prewarms)


def test_long_speech_no_pauses_or_skipped_words():
    import queue
    import socket
    import threading
    import config
    import tts

    # 1. _play_stream must NOT drop the rest of a chunk when Edge pauses 0.9s (> old 0.6s cutoff) between sentences
    engine = tts.tts_engine
    freq, _, channels = tts.pygame.mixer.get_init()
    per_sec = freq * channels * 2
    part1 = b"\x01\x00\x01\x00" * (int(0.50 * per_sec) // 4)
    part2 = b"\x02\x00\x02\x00" * (int(0.60 * per_sec) // 4)
    played_buffers = []
    real_sound = tts.pygame.mixer.Sound

    def tracking_sound(*a, **kw):
        if "buffer" in kw:
            played_buffers.append(bytes(kw["buffer"]))
        return real_sound(*a, **kw)

    incoming = queue.Queue()
    engine._stop.clear()
    engine._spoken_at = 0.0
    res_box = []
    with patch.object(tts, "_decoded", side_effect=lambda mp3: bytes(mp3)), \
         patch.object(tts.pygame.mixer, "Sound", side_effect=tracking_sound):
        worker = threading.Thread(target=lambda: res_box.append(engine._play_stream(incoming)), daemon=True)
        worker.start()
        incoming.put(part1)
        time.sleep(1.15)      # > 0.6s after part1 finishes playing: previously cut off _play_stream and skipped part2!
        assert worker.is_alive(), "_play_stream exited prematurely during 0.8s inter-sentence synthesis pause!"
        incoming.put(part2)
        incoming.put(None)
        worker.join(5)
        engine._channel = None
    assert res_box == [True]
    assert sum(len(b) for b in played_buffers) == len(part1) + len(part2), (
        sum(len(b) for b in played_buffers), len(part1) + len(part2)
    )

    # 2. NeuralVoice.resume() keeps _paused=True until SDL _resume_music() & _resume_channels() complete (no _play() race)
    paused_during_sdl = []
    engine.speaking = True
    engine._paused = True
    try:
        with patch.object(tts, "_resume_music", side_effect=lambda: paused_during_sdl.append(engine._paused)), \
             patch.object(tts, "_resume_channels", side_effect=lambda: paused_during_sdl.append(engine._paused)):
            engine.resume()
        assert paused_during_sdl == [True, True] and engine._paused is False, paused_during_sdl
    finally:
        engine.speaking = False
        engine._paused = False

    # 3. _coalesce_stream_chunks merges uncached multi-sentence replies into one smooth stream, preserving cached boundaries
    eng = tts.NeuralVoice.__new__(tts.NeuralVoice)
    nvidia = (
        "Soal nvidia. CEO Nvidia akan memberikan kesaksian di hadapan Kongres AS mulai 1 Desember. "
        "Chip Nvidia ditemukan di pusat data di China, terkait Alice Huang. "
        "Nvidia pangkas pasokan GPU gaming hingga 30 persen."
    )
    with patch.object(config, "TTS_ENGINE", "edge"), patch.object(eng, "edge_ok", return_value=True):
        eng._is_cached = lambda ch: False
        grouped = eng._coalesce_stream_chunks(eng._quick_start(eng._chunks(nvidia)))
        assert len(grouped) == 1 and "CEO Nvidia" in grouped[0] and "30 persen" in grouped[0], grouped

        eng._is_cached = lambda ch: ch in ("Selamat datang, Tuan.", "Mau aku bacakan?")
        mixed = eng._coalesce_stream_chunks([
            "Selamat datang, Tuan.",
            "Selama 13 menit tadi ada 4 pesan baru,",
            "dari grup Keluarga Bahagia.",
            "Mau aku bacakan?",
        ])
        assert mixed == [
            "Selamat datang, Tuan.",
            "Selama 13 menit tadi ada 4 pesan baru, dari grup Keluarga Bahagia.",
            "Mau aku bacakan?",
        ], mixed

    # 4. speak_live coalesces already-queued uncached AI sentences into a single prefetch batch
    live = tts.LiveSpeech()
    live._speaker = object()     # prevent auto-thread before test setup
    live.feed("Kalimat pembuka yang cukup panjang di sini. Kalimat kedua menyusul cepat. Kalimat ketiga juga sudah siap. Kalimat keempat menutup jawaban.")
    live.close()
    assert len(live._sentences) == 4, live._sentences
    fetched_batches, spoken_batches = [], []
    with patch.object(config, "TTS_ENGINE", "edge"), \
         patch.object(engine, "edge_ok", return_value=True), \
         patch.object(engine, "_is_cached", return_value=False), \
         patch.object(engine, "_fetch_ahead", side_effect=lambda txt, **kw: (fetched_batches.append(txt) or (None, False))), \
         patch.object(engine, "_speak_one", side_effect=lambda txt, *a, **kw: (time.sleep(0.05) if not spoken_batches else None, spoken_batches.append(txt))):
        engine.speak_live(live)
    assert len(fetched_batches) == 1, f"Expected 1 coalesced prefetch batch for sentences 1..3, got {fetched_batches}"
    assert " ".join(spoken_batches) == " ".join(live._sentences), (spoken_batches, live._sentences)

    # 5. EdgeLink auto-retries over IPv4 and pins _ipv4_until & global _ipv6_dead_until when family=0 closes before audio
    link = tts.EdgeLink()
    attempts = []
    seen_timeouts = []

    async def fake_synth_once(family, text, voice, on_chunk, first_timeout, should_stop=None):
        attempts.append(family)
        seen_timeouts.append(first_timeout)
        if family == 0:
            raise ConnectionError("koneksi suara tertutup (CLOSED)")
        on_chunk(b"audio_ok")

    saved_v6 = tts._ipv6_dead_until["at"]
    tts._ipv6_dead_until["at"] = 0.0
    try:
        link._synth_once = fake_synth_once
        got = []
        link.stream("Halo Tuan.", config.EDGE_VOICE_ID, got.append, first_timeout=8.0)
        assert attempts == [0, socket.AF_INET] and got == [b"audio_ok"], (attempts, got)
        assert seen_timeouts == [tts.IPV6_PROBE_TIMEOUT, 8.0], seen_timeouts
        assert link._ipv4_until > time.time() and tts._ipv6_dead_until["at"] > time.time()
        # A second EdgeLink (e.g. prefetch_link) immediately uses IPv4 without wasting 1.5s on dead IPv6 again
        link2 = tts.EdgeLink()
        attempts2 = []

        async def fake_synth_once_2(family, text, voice, on_chunk, first_timeout, should_stop=None):
            attempts2.append(family)
            on_chunk(b"pf_ok")

        try:
            link2._synth_once = fake_synth_once_2
            got2 = []
            link2.stream("Kalimat kedua.", config.EDGE_VOICE_ID, got2.append, first_timeout=2.0)
            assert attempts2 == [socket.AF_INET] and got2 == [b"pf_ok"], (attempts2, got2)
        finally:
            import asyncio
            asyncio.run_coroutine_threadsafe(link2._close(), link2.loop).result(2)
    finally:
        tts._ipv6_dead_until["at"] = saved_v6
        import asyncio
        asyncio.run_coroutine_threadsafe(link._close(), link.loop).result(2)


def test_ardi_stability_ducking_and_late_night_fixes():
    import json
    import brain
    import config
    import events
    import linux_desktop as ld
    import media
    import personal_rapport
    import safety
    import tts

    # 1. _background_should_wait holds off background cache synthesis during active follow-up / recent speech
    saved_act = tts.tts_engine.last_activity
    saved_status = events.state.get("status")
    try:
        tts.tts_engine.speaking = False
        tts.tts_engine.last_activity = time.time() - 3.0     # spoke 3s ago (inside 18s follow-up buffer)
        events.state["status"] = "idle"
        assert tts._background_should_wait() is True
        tts.tts_engine.last_activity = time.time() - 60.0
        events.state["status"] = "listening"
        assert tts._background_should_wait() is True
        events.state["status"] = "idle"
        assert tts._background_should_wait() is False
    finally:
        tts.tts_engine.last_activity = saved_act
        events.state["status"] = saved_status

    # 2. _coalesce_stream_chunks keeps bridge chunk[1] <= 95 chars after a cached opener so it finishes before opener ends
    eng = tts.NeuralVoice.__new__(tts.NeuralVoice)
    with patch.object(config, "TTS_ENGINE", "edge"), patch.object(eng, "edge_ok", return_value=True):
        eng._is_cached = lambda ch: ch == "Selamat istirahat."
        sleep_chunks = eng._coalesce_stream_chunks([
            "Selamat istirahat.",
            "Belum ada alarm yang terpasang untuk besok.",
            "Semua sudah aku siapkan: lampu kamar dan lampu keyboard sudah dimatikan dan layar laptop akan mati.",
            "Mimpi indah.",
        ])
        assert sleep_chunks[0] == "Selamat istirahat."
        assert sleep_chunks[1] == "Belum ada alarm yang terpasang untuk besok." and len(sleep_chunks[1]) <= 95
        assert len(sleep_chunks) == 3 and sleep_chunks[2].endswith("Mimpi indah."), sleep_chunks

    # 3. media.duck() lowers newly started/unpaused streams (e.g. Firefox 153% after "lanjutkan musik") even when _duck_depth > 1
    with tempfile.TemporaryDirectory() as tmp:
        streams = [
            {"index": 1, "corked": True, "volume": {"a": {"value_percent": "153%"}},
             "properties": {"application.name": "Firefox", "application.process.id": "99991"}},
        ]

        def fake_run(args, **kw):
            if args[:2] == ["pactl", "set-sink-input-volume"]:
                idx, pct = int(args[2]), args[3]
                for s in streams:
                    if s["index"] == idx:
                        s["volume"]["a"]["value_percent"] = pct

        with patch.object(ld, "_sink_inputs", side_effect=lambda: streams), \
             patch.object(ld, "run", side_effect=fake_run), \
             patch.object(ld, "_is_child", return_value=False), \
             patch.object(ld, "_remember_volume", side_effect=lambda *a: None), \
             patch.object(media, "DUCK_FILE", pathlib.Path(tmp) / "ducked.json"), \
             patch.object(config, "DUCK_LEVEL", 0.3), \
             patch.object(config, "DUCK_MEDIA", True):
            media._ducked.clear()
            media._duck_depth = 0
            try:
                # Step A: user says "Digidaw" while music is paused (corked=True) -> _duck_depth=1, _ducked={}
                media.duck()
                assert media._duck_depth == 1 and media._ducked == {}
                # Step B: "lanjutkan musik" unpauses Firefox at 153%, then tts.speak() calls duck() (_duck_depth=2)
                streams[0]["corked"] = False
                media.duck()
                assert media._duck_depth == 2 and media._ducked == {"Firefox": 153}
                assert streams[0]["volume"]["a"]["value_percent"] == "45%", streams[0]
                # Step C: both unduck() calls finish -> Firefox returns to 153%
                media.unduck()
                media.unduck()
                assert streams[0]["volume"]["a"]["value_percent"] == "153%" and not media.is_ducked()
            finally:
                media._ducked.clear()
                media._duck_depth = 0

    # 4. Self-corrected compound command ("putar lanjutkan musik") runs media_control('play') ONCE instead of twice
    play_calls = []
    with patch.dict(brain.TOOL_MAP, {"media_control": lambda action="play", **kw: (play_calls.append(action) or "Memutar Arctic Monkeys, Tuan.")}):
        out = brain._compound("putar lanjutkan musik")
    assert play_calls == ["play"], (play_calls, out)

    # 5. "tindakan Hud ke workspace" routes with name='hud' (not 'hud que workspace'), and "tidak saya tidak bisa tidur" -> handle_emotion
    assert brain._route("tindakan Hud ke workspace") == ("move_to_workspace", {"workspace": "", "name": "hud"})
    for insom in ("saya tidak bisa tidur", "tidak saya tidak bisa tidur", "aku susah tidur nih", "lagi insomnia"):
        assert brain._route(insom) == ("handle_emotion", {"text": insom}), (insom, brain._route(insom))
    try:
        ans = personal_rapport.handle_emotion("saya tidak bisa tidur")
        assert len(ans) >= 20 and "nafas in" not in ans.lower(), ans
    finally:
        safety.cancel()


def test_all_seven_engineering_upgrades():
    from pathlib import Path
    import subprocess
    import tempfile
    import threading
    import time
    import config
    import brain
    import tts
    import storage
    import local_stt
    import local_llm
    import scheduler
    import intent_router
    import routes
    import digidaw
    import memory
    import hud_server
    import mobile_server

    # 1. Secondary Whisper model auto-eviction + heap trim leaves GATE_MODEL intact
    dummy_gate = object()
    dummy_sec = object()
    old_models = dict(local_stt._models)
    old_idle = local_stt.SECONDARY_IDLE_SECONDS
    try:
        local_stt.SECONDARY_IDLE_SECONDS = 0.05
        local_stt._models[local_stt.GATE_MODEL] = dummy_gate
        local_stt._models["test-secondary-base"] = dummy_sec
        local_stt._schedule_secondary_evict("test-secondary-base")
        time.sleep(0.12)
        assert "test-secondary-base" not in local_stt._models
        assert local_stt._models.get(local_stt.GATE_MODEL) is dummy_gate
    finally:
        prev_t = local_stt._evict_timer.pop("timer", None)
        if prev_t is not None:
            prev_t.cancel()
        local_stt._models.clear()
        local_stt._models.update(old_models)
        local_stt.SECONDARY_IDLE_SECONDS = old_idle

    # 2. Cold local LLM detection & async warm hook
    old_vram = local_llm._vram_released
    try:
        local_llm._vram_released = True
        assert local_llm.is_cold() is True
        local_llm._vram_released = False
        assert local_llm.is_cold() is False
    finally:
        local_llm._vram_released = old_vram

    # 3. O(1) sliding-window CBR 24 kHz 48 kbps MP3 decoding matches full decode within 2 LSB
    sample_mp3s = sorted((config.BASE_DIR / "temp_audio" / "cache").glob("*.mp3"), key=lambda p: p.stat().st_size, reverse=True)
    raw_mp3 = sample_mp3s[0].read_bytes() if sample_mp3s else b""
    if raw_mp3:
        import pygame
        freq, _fmt, channels = pygame.mixer.get_init() or (48000, -16, 2)
        pcm_per_frame = 576 * (freq // 24000) * channels * 2
        hold_back = 2 * pcm_per_frame
        full_pcm = tts._REAL_DECODED(raw_mp3)
        buf = bytearray()
        sent = 0
        streamed = bytearray()
        for off in range(0, len(raw_mp3), 720):
            buf.extend(raw_mp3[off : off + 720])
            is_last = (off + 720 >= len(raw_mp3))
            pcm_win, pcm_base = tts._decode_stream_slice(buf, sent, freq, channels)
            total_pcm = pcm_base + len(pcm_win)
            limit = total_pcm if is_last else max(0, total_pcm - hold_back)
            if limit > sent:
                piece = pcm_win[sent - pcm_base : limit - pcm_base]
                streamed.extend(piece)
                sent = limit
        assert len(streamed) == len(full_pcm) and len(full_pcm) > 10000
        import array
        a_full = array.array("h", full_pcm)
        a_str = array.array("h", streamed)
        max_diff = max(abs(x - y) for x, y in zip(a_full, a_str))
        assert max_diff <= 2, f"unexpected PCM drift: {max_diff}"

    # 4. Central monotonic scheduler & shared TTL cache
    fired = []
    scheduler.every("unit-periodic", 10.0, lambda: fired.append("p"), initial_delay=1.0)
    scheduler.once("unit-once", 0.5, lambda: fired.append("o"))
    try:
        base_now = time.monotonic()
        assert scheduler.tick(base_now + 0.6, sync=True) >= 1
        assert "o" in fired and "p" not in fired
        assert scheduler.tick(base_now + 1.2, sync=True) >= 1
        assert "p" in fired
    finally:
        scheduler.cancel("unit-periodic")
        scheduler.cancel("unit-once")
    calls = 0

    def _expensive():
        nonlocal calls
        calls += 1
        return 42

    scheduler.invalidate_cache("unit-ttl")
    assert scheduler.cached("unit-ttl", 5.0, _expensive) == 42
    assert scheduler.cached("unit-ttl", 5.0, _expensive) == 42
    assert calls == 1

    # 5. Keyword-indexed intent router + domain facades
    ridx = routes.route_index()
    st = ridx.stats()
    assert st["indexed_routes"] >= st["total_routes"] - 5, st
    for sample in ("nyalakan lampu kamar", "volume 65", "buka firefox", "besok hujan nggak", "matikan bluetooth"):
        cands = ridx.candidate_indices(sample)
        assert len(cands) < st["total_routes"] * 0.20, (sample, len(cands), st["total_routes"])
        linear = None
        for pat, h in routes.FAST_ROUTES:
            m = pat.fullmatch(sample)
            if m and (act := h(m)):
                linear = act
                break
        assert routes.match_route(sample) == linear, sample
    assert digidaw.audio.tts is tts
    assert digidaw.cognition.brain is brain
    assert digidaw.platform.scheduler is scheduler

    # 6. Transactional SQLite db_update + concurrent memory.add lock + offline n-gram semantic retrieval
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        old_db = storage.DB_PATH
        old_sem, old_mem = memory.SEMANTIC_FILE, memory.MEMORY_FILE
        old_emb = memory._get_embedding
        try:
            storage.DB_PATH = td_path / "digidaw.db"
            storage.close_db()
            memory.SEMANTIC_FILE = td_path / "memory_semantic.json"
            memory.MEMORY_FILE = td_path / "memory.json"
            memory._get_embedding = lambda _t: []

            res = storage.db_update("counter", {"n": 0}, lambda d: {"n": d["n"] + 5})
            assert res == {"n": 5} and storage.db_get("counter") == {"n": 5}

            barrier = threading.Barrier(8)

            def _writer(idx: int):
                barrier.wait(timeout=5)
                memory.add(f"saya menyukai eksperimen sains nomor {idx}")

            threads = [threading.Thread(target=_writer, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
            facts = memory.all_facts()
            assert len(facts) == 8, f"lost concurrent updates: {facts}"

            memory.add("saya alergi kacang tanah")
            rel = memory.retrieve_relevant("makanan kacang-kacangan apa yang aman")
            assert "alergi kacang tanah" in rel, rel
        finally:
            storage.close_db()
            storage.DB_PATH = old_db
            memory.SEMANTIC_FILE, memory.MEMORY_FILE = old_sem, old_mem
            memory._get_embedding = old_emb

    # 7. Security hardening: Sec-Fetch-Site check + persistent mobile PIN lockout (0600) + LAN IP
    class _DummyHUD:
        headers = {"Host": f"127.0.0.1:{config.HUD_PORT}", "Sec-Fetch-Site": "cross-site"}
    assert hud_server._Handler._origin_ok(_DummyHUD()) is False
    _DummyHUD.headers = {"Host": f"127.0.0.1:{config.HUD_PORT}", "Sec-Fetch-Site": "same-origin"}
    assert hud_server._Handler._origin_ok(_DummyHUD()) is True

    with tempfile.TemporaryDirectory() as td:
        lock_file = Path(td) / "mobile_lockout.json"
        old_lock_file = mobile_server.LOCKOUT_FILE
        old_tries = dict(mobile_server._tries)
        try:
            mobile_server.LOCKOUT_FILE = lock_file
            now = time.time()
            mobile_server._tries.clear()
            mobile_server._tries["192.168.1.77"] = [now - 10, now - 5, now - 1]
            mobile_server._save_lockouts()
            assert lock_file.exists() and (lock_file.stat().st_mode & 0o777) == 0o600
            mobile_server._tries.clear()
            mobile_server._load_lockouts()
            assert len(mobile_server._tries.get("192.168.1.77", [])) == 3
        finally:
            mobile_server.LOCKOUT_FILE = old_lock_file
            mobile_server._tries.clear()
            mobile_server._tries.update(old_tries)
    ip = mobile_server.lan_ip()
    assert ip and "." in ip


def test_qa_bugfixes_2dec():
    """Regression tests for all 6 QA bugs (BUG-01..BUG-06) audited on 2 Dec 2026."""
    import io
    import threading
    import time
    from pathlib import Path
    import agent_monitor
    import config
    import mobile_server
    import oscompat
    import tts

    # BUG-01a: in_clauses never splits right before ', Tuan.' / ', Sir.' and keeps 'B.J. Habibie' intact
    temp_reply = "Suhu CPU 54 derajat, GPU 38 derajat, SSD 39 derajat, kipas 4054 rpm, Tuan. Masih sejuk."
    pieces = tts.in_clauses(temp_reply)
    assert pieces == [temp_reply], f"Should stay 1 natural breath without orphaning Tuan.: {pieces}"
    assert not any(p.startswith("Tuan") for p in pieces), pieces

    longer_reply = "Suhu CPU 54 derajat, GPU 38 derajat, SSD 39 derajat, kipas 4054 rpm, Tuan. Suhu ini masih tergolong sangat aman dan sejuk."
    pieces2 = tts.in_clauses(longer_reply)
    assert len(pieces2) == 2 and pieces2[0].endswith(", Tuan.") and pieces2[1].startswith("Suhu ini"), pieces2

    bj = "Presiden Indonesia dari yang pertama sampai ketujuh adalah Soekarno, Soeharto, B.J. Habibie, dan Joko Widodo."
    pieces_bj = tts.in_clauses(bj)
    assert any("B.J. Habibie" in p for p in pieces_bj), pieces_bj

    # BUG-01b: Edge deadline accommodates real 4.6-6.5s ArdiNeural latency while still hedging before deadline/2,
    # & no NEXT_SENTENCE_WAIT stall once fallback settled
    assert 6.0 <= tts.EDGE_FIRST_AUDIO_DEADLINE <= 10.5 and tts.EDGE_HEDGE_AFTER < tts.EDGE_FIRST_AUDIO_DEADLINE / 2
    eng = tts.NeuralVoice.__new__(tts.NeuralVoice)
    eng._stop = threading.Event()
    eng._answer_cut = False
    eng._answer_voice = None
    eng._saying_filler = False
    eng.saying = ""
    eng._spoken_at = 0.0
    eng.edge_down_until = 0.0
    eng.link = type("L", (), {})()
    eng.prefetch_link = type("L", (), {})()
    hang = threading.Event()
    played, synth_calls = [], []

    def slow_edge_fetch(text, use_link=False):
        hang.wait(5)
        return (None, False)

    def fake_speak_one(chunk, prefetched=None, late=None):
        if eng._answer_voice == "pending":
            eng._answer_voice = "fallback"   # chunk 0 fell back to local Piper
        played.append((chunk, eng._answer_voice, prefetched))

    with patch.object(config, "TTS_ENGINE", "edge"), \
         patch.object(eng, "edge_ok", return_value=True), \
         patch.object(eng, "_is_cached", return_value=False), \
         patch.object(eng, "_fetch_ahead", side_effect=slow_edge_fetch), \
         patch.object(eng, "_speak_one", side_effect=fake_speak_one), \
         patch.object(eng, "_note_gap", side_effect=lambda s: synth_calls.append(s)), \
         patch.object(tts, "NEXT_SENTENCE_WAIT", 3.0):
        t0 = time.time()
        eng._speak_chunks(["Potongan satu jatuh ke piper.", "Potongan dua langsung piper."])
        elapsed = time.time() - t0
    hang.set()
    assert elapsed < 0.8, f"Expected immediate fallback without waiting NEXT_SENTENCE_WAIT, took {elapsed:.2f}s"
    assert played == [
        ("Potongan satu jatuh ke piper.", "fallback", None),
        ("Potongan dua langsung piper.", "fallback", None),
    ], played
    assert synth_calls == [], f"No false Edge gap warning when already on fallback: {synth_calls}"

    # BUG-02: recursive child builds (make/ninja under yay) are skipped, and repeated top-level builds honor 90s cooldown
    class _FakeProc:
        def __init__(self, pid, name, created, parents_list, cwd="/tmp/whatsie"):
            self.pid = pid
            self.info = {"pid": pid, "name": name, "create_time": created}
            self._parents = parents_list
            self._cwd = cwd

        def parent(self):
            return self._parents[0] if self._parents else None

        def parents(self):
            return list(self._parents)

        def cwd(self):
            return self._cwd

    term_proc = _FakeProc(10, "kitty", 100.0, [], "/tmp")
    yay_proc = _FakeProc(20, "yay", 100.0, [term_proc], "/tmp/whatsie")
    make_under_yay = _FakeProc(21, "make", 100.0, [yay_proc, term_proc], "/tmp/whatsie")
    solo_make_1 = _FakeProc(30, "make", 100.0, [term_proc], "/tmp/solo")
    solo_make_2 = _FakeProc(31, "make", 105.0, [term_proc], "/tmp/solo")
    term_map = {10: {"hwnd": "h1", "workspace": "3"}}
    announced = []
    saved_builds = dict(agent_monitor._builds)
    saved_last = dict(agent_monitor._build_last_announced)
    saved_sessions = dict(agent_monitor._sessions)
    try:
        agent_monitor._builds.clear()
        agent_monitor._build_last_announced.clear()
        agent_monitor._sessions.clear()
        with patch.object(agent_monitor, "ANNOUNCE", side_effect=lambda msg, *a, **k: announced.append(msg)), \
             patch.object(agent_monitor, "_quiet_voice_blocked", return_value=False), \
             patch.object(agent_monitor, "_user_looking_at_terminal", return_value=False):
            # Step 1: yay + child make both running -> only yay tracked, child make ignored
            with patch.object(agent_monitor.psutil, "process_iter", return_value=[yay_proc, make_under_yay]):
                agent_monitor._scan_long_builds(150.0, term_map)
            assert 20 in agent_monitor._builds and 21 not in agent_monitor._builds, agent_monitor._builds
            # Step 2: child make exits while yay still runs -> NO announcement
            with patch.object(agent_monitor.psutil, "process_iter", return_value=[yay_proc]):
                agent_monitor._scan_long_builds(160.0, term_map)
            assert announced == [], announced
            # Step 3: standalone make #1 runs > 35s and finishes -> announced ONCE
            with patch.object(agent_monitor.psutil, "process_iter", return_value=[yay_proc, solo_make_1]):
                agent_monitor._scan_long_builds(165.0, term_map)
            with patch.object(agent_monitor.psutil, "process_iter", return_value=[yay_proc]):
                agent_monitor._scan_long_builds(170.0, term_map)
            assert len(announced) == 1 and "Build Make" in announced[0], announced
            # Step 4: standalone make #2 on same project finishes 10s later (< 90s cooldown) -> suppressed
            with patch.object(agent_monitor.psutil, "process_iter", return_value=[yay_proc, solo_make_2]):
                agent_monitor._scan_long_builds(175.0, term_map)
            with patch.object(agent_monitor.psutil, "process_iter", return_value=[yay_proc]):
                agent_monitor._scan_long_builds(180.0, term_map)
            assert len(announced) == 1, f"Cooldown should suppress duplicate announcement: {announced}"
    finally:
        agent_monitor._builds.clear()
        agent_monitor._builds.update(saved_builds)
        agent_monitor._build_last_announced.clear()
        agent_monitor._build_last_announced.update(saved_last)
        agent_monitor._sessions.clear()
        agent_monitor._sessions.update(saved_sessions)

    # BUG-03: oscompat.open_url prefers non-blocking gio open (with async reap) when available, else xdg-open
    launched, reaped = [], []

    class _DummyPopen:
        def wait(self):
            reaped.append(1)
            return 0

    with patch.object(oscompat, "IS_LINUX", True), \
         patch.object(oscompat, "_ORIG_WEBBROWSER_OPEN", oscompat._webbrowser.open), \
         patch.object(oscompat, "scope_cmd", side_effect=lambda cmd, force=False: ["systemd-run", "--user", "--scope", *cmd]), \
         patch.object(oscompat, "detached", return_value={"start_new_session": True}), \
         patch.object(oscompat.shutil, "which", side_effect=lambda x: f"/usr/bin/{x}" if x in ("gio", "xdg-open") else None), \
         patch.object(oscompat.subprocess, "Popen", side_effect=lambda cmd, **kw: (launched.append(cmd), _DummyPopen())[1]):
        oscompat.open_url("https://gemini.google.com")
    time.sleep(0.05)
    assert launched == [["systemd-run", "--user", "--scope", "gio", "open", "https://gemini.google.com"]], launched
    assert reaped == [1], "gio launcher process should be reaped cleanly"

    # BUG-05: mobile_server rejects malformed / non-dict JSON on POST /api/pointer with HTTP 400
    def _make_handler(path: str, raw: bytes):
        h = mobile_server._Handler.__new__(mobile_server._Handler)
        h.path = path
        h.client_address = ("127.0.0.1", 12345)
        h.headers = {"Content-Length": str(len(raw)), "X-Digidaw": "1"}
        h.rfile = io.BytesIO(raw)
        h._sent = []
        h._client_ok = lambda: True
        h._session_ok = lambda: True
        h._json = lambda code, obj, extra=None: h._sent.append((code, obj))
        h._send = lambda code, body, ct, extra=None: h._sent.append((code, body))
        return h

    pointer_calls = []
    with patch.object(mobile_server, "_pointer", side_effect=lambda d: (pointer_calls.append(d) or True)), \
         patch.object(mobile_server, "_screen_in_use", side_effect=lambda *a, **k: None), \
         patch.object(config, "MOBILE_SCREEN", True):
        h_bad = _make_handler("/api/pointer", b"{invalid")
        h_bad.do_POST()
        assert h_bad._sent == [(400, {"error": "JSON tidak valid"})], h_bad._sent

        h_arr = _make_handler("/api/pointer", b"[1, 2, 3]")
        h_arr.do_POST()
        assert h_arr._sent == [(400, {"error": "JSON tidak valid"})], h_arr._sent
        assert pointer_calls == [], f"_pointer must not run on invalid JSON: {pointer_calls}"

        h_ok = _make_handler("/api/pointer", b'{"dx": 5, "dy": -3}')
        h_ok.do_POST()
        assert h_ok._sent == [(200, {"ok": True})] and pointer_calls == [{"dx": 5, "dy": -3}], (h_ok._sent, pointer_calls)

    # BUG-04 & BUG-06: Desktop gallery lazy-mount + onerror fallback, Mobile touch targets >= 36px & v11 sync
    base = Path(__file__).resolve().parent.parent
    idx_html = (base / "hud" / "index.html").read_text(encoding="utf-8")
    mob_html = (base / "hud" / "mobile.html").read_text(encoding="utf-8")
    sw_js = (base / "hud" / "sw.js").read_text(encoding="utf-8")
    assert "function renderGallery()" in idx_html and 'img.addEventListener("error"' in idx_html
    assert ".sec .link" in mob_html and "min-height: 36px" in mob_html
    assert f'const UI_VERSION = "{mobile_server.UI_VERSION}"' in mob_html
    assert "digidaw-v11" in sw_js


def test_analyst_upgrades_2dec():
    """Regression tests for ANL-01..ANL-06 + P3 polish from 2 Dec 2026 QA & Systems Analysis."""
    import io
    import threading
    import time
    from pathlib import Path
    import numpy as np
    import config
    import health_tracker
    import local_llm
    import mobile_server
    import morning_report
    import name_spotter
    import project_builder
    import tts

    # ANL-01: Edge probe & prefetch timeouts accommodate real 1.74-2.99s ISP latency without aborting healthy sockets
    assert tts.IPV6_PROBE_TIMEOUT >= 2.5 and tts.PREFETCH_FIRST_TIMEOUT >= 3.0
    assert tts.PREFETCH_FIRST_TIMEOUT < tts.NEXT_SENTENCE_WAIT
    assert tts.EDGE_HEDGE_AFTER >= 3.0 and tts.EDGE_HEDGE_AFTER < tts.EDGE_FIRST_AUDIO_DEADLINE / 2

    # ANL-02: name_spotter RMS energy pre-gate skips ONNX inference on silence and replays preroll + speech on wake
    sp = name_spotter.Spotter()
    feat_calls = []

    class _FakeFeatures:
        def __call__(self, audio):
            feat_calls.append(len(audio))
            return True

        def get_features(self, n):
            return np.zeros((n, 1), dtype=np.float32)

    class _FakeNet:
        threshold = 0.9

        def score(self, x):
            return 0.95

    sp.features = _FakeFeatures()
    sp.network = _FakeNet()
    sp.personal = True
    sp.started = True
    # Run _run in a daemon thread briefly: feed 10 silent chunks -> 0 ONNX calls; then 2 loud chunks -> preroll + loud fed
    t = threading.Thread(target=sp._run, daemon=True)
    t.start()
    silent = (np.zeros(1280, dtype=np.int16)).tobytes()
    loud = (np.full(1280, 3500, dtype=np.int16)).tobytes()
    now = time.time()
    for i in range(10):
        sp.feed(silent, now + i * 0.08)
    time.sleep(0.12)
    assert len(feat_calls) == 0, f"Silent frames must skip ONNX inference, got {len(feat_calls)} calls"
    sp.feed(loud, now + 1.0)
    sp.feed(loud, now + 1.08)
    time.sleep(0.15)
    # 6 preroll chunks + 2 loud chunks = 8 feature calls, and scores populated!
    assert len(feat_calls) >= 4 and len(sp.scores) >= 2, (len(feat_calls), list(sp.scores))

    # ANL-03: mobile_server drains small bodies on 403, returns explicit 413 for >20KB JSON, and serves /favicon.ico
    def _mk_mob(path, raw=b"", headers=None, session_ok=True):
        h = mobile_server._Handler.__new__(mobile_server._Handler)
        h.path = path
        h.client_address = ("127.0.0.1", 12345)
        h.headers = {"Content-Length": str(len(raw)), **(headers or {})}
        h.rfile = io.BytesIO(raw)
        h.close_connection = False
        h._sent = []
        h._client_ok = lambda: True
        h._session_ok = lambda: session_ok
        h._json = lambda code, obj, extra=None: h._sent.append((code, obj))
        h._send = lambda code, body, ct, extra=None: h._sent.append((code, ct, len(body)))
        return h

    h403 = _mk_mob("/api/pointer", b"{}", headers={})
    h403.do_POST()
    assert h403._sent[0][0] == 403 and h403.rfile.read() == b"" and h403.close_connection, h403._sent

    h413 = _mk_mob("/api/pointer", b"x" * 25000, headers={"X-Digidaw": "1"})
    h413.do_POST()
    assert h413._sent == [(413, {"error": "Permintaan terlalu besar"})] and h413.close_connection, h413._sent

    hfav = _mk_mob("/favicon.ico")
    hfav.do_GET()
    assert hfav._sent and hfav._sent[0][0] in (200, 204), hfav._sent

    # ANL-04: morning_report skips local_llm when VRAM is intentionally released (no overnight 3.4GB reload loop)
    saved_rel = local_llm._vram_released
    llm_called = []
    try:
        local_llm._vram_released = True
        with patch.object(config, "BRAIN_MODE", "hybrid"), \
             patch.object(local_llm, "available", return_value=True), \
             patch.object(local_llm, "generate", side_effect=lambda *a, **k: (llm_called.append(1) or "x")):
            assert morning_report._use_local_llm() is False
            plain = morning_report._spoken("Apple Rilis Chip Baru Hari Ini")
            assert plain.endswith(".") and llm_called == [], (plain, llm_called)
            assert morning_report._on_topic("Chip AI Baru", "teknologi") is True and llm_called == []
    finally:
        local_llm._vram_released = saved_rel

    # ANL-05: health_tracker uses shutil.which (not subprocess 'which') & project_builder has zero shell=True
    base = Path(__file__).resolve().parent.parent
    assert "shell=True" not in (base / "project_builder.py").read_text(encoding="utf-8")
    with patch.object(health_tracker.shutil, "which", return_value=None):
        res_sync = health_tracker.sync_cloud(remote="gdrive:Health", background=False)
        assert res_sync["success"] is False and "rclone" in res_sync["message"].lower(), res_sync

    # ANL-06: local_llm releases VRAM when windowed GPU app pushes free VRAM < 120 MiB and avoids thrashing on same app
    saved_state = (local_llm._vram_released, local_llm._vram_release_kind, local_llm._vram_release_app, local_llm._last_request)
    try:
        local_llm._vram_released = False
        local_llm._vram_release_kind = ""
        local_llm._vram_release_app = ""
        local_llm._last_request = time.time() - 600
        blender = {"process": "blender", "class": "blender", "fullscreen": 0, "title": "Blender"}
        kitty = {"process": "kitty", "class": "kitty", "fullscreen": 0, "title": "zsh"}
        rewarms = []
        with patch.object(local_llm, "release_vram", side_effect=lambda r="", kind="": (
            setattr(local_llm, "_vram_released", True), setattr(local_llm, "_vram_release_kind", kind), True)[-1]), \
             patch.object(local_llm, "rewarm", side_effect=lambda: rewarms.append(1)), \
             patch.object(local_llm, "_quiet_or_asleep", return_value=False):
            # Normal 190 MiB free -> stays warm
            assert local_llm.maybe_manage_vram(front=kitty, away_seconds=0, free_vram_mb=190) == ""
            # Critical 80 MiB free on windowed Blender -> releases cleanly
            assert local_llm.maybe_manage_vram(front=blender, away_seconds=0, free_vram_mb=80) == "released"
            # Still in Blender after VRAM frees up -> does NOT thrash-rewarm
            assert local_llm.maybe_manage_vram(front=blender, away_seconds=0, free_vram_mb=3500) == "" and not rewarms
            # Switches back to Kitty -> rewarms cleanly
            assert local_llm.maybe_manage_vram(front=kitty, away_seconds=0, free_vram_mb=3500) == "rewarmed" and len(rewarms) == 1
    finally:
        (local_llm._vram_released, local_llm._vram_release_kind,
         local_llm._vram_release_app, local_llm._last_request) = saved_state

    # P3: protocols.json mode 0600 and no <10px font rules in hud/index.html
    assert ((base / "protocols.json").stat().st_mode & 0o777) == 0o600
    idx_css = (base / "hud" / "index.html").read_text(encoding="utf-8")
    assert "font-size: 9" not in idx_css


if __name__ == "__main__":
    test_wake_aware_nbest_and_indonesian_phonetic_matching()
    test_trimodal_wake_fusion_and_boot_dormant_guard()
    test_experience_tier0_fast_route_and_slot_transfer()
    test_smart_automations_parsing_safety_and_execution()
    test_terminal_coding_agent_monitor_and_companion_skills()
    test_fast_routine_website_tabs_mind_streak_and_15m_class_reminder()
    test_live_session_27nov_pm_fixes()
    test_commands_catalog_completeness_and_js_syntax()
    test_morning_wake_up_and_28nov_log_fixes()
    test_sleep_duration_and_29nov_fixes()
    test_lifelike_persona_rapport_and_30nov_upgrades()
    test_no_false_mid_speech_cutoffs_30nov_pm()
    test_long_speech_no_pauses_or_skipped_words()
    test_ardi_stability_ducking_and_late_night_fixes()
    test_all_seven_engineering_upgrades()
    test_qa_bugfixes_2dec()
    test_analyst_upgrades_2dec()
    print("test_voice_automations_agents: semua lulus")
