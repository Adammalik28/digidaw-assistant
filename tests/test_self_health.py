"""Tests for Digidaw internal self-health, structured diag incidents, crash detection, safe self-healing,
polite proactive alerts, voice routes, Antigravity redaction, and HUD self-health endpoints."""
import contextlib
import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

os.environ["SDL_AUDIODRIVER"] = "dummy"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import antigravity_analysis
import brain
import diag
import hud_server
import self_health


@contextlib.contextmanager
def replaced(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


def test_diag_incident_registry_dedup_resolve_and_persistence():
    diag.reset_for_tests()
    with tempfile.TemporaryDirectory() as tmp:
        inc_file = Path(tmp) / "incidents.json"
        with replaced(diag, INCIDENTS_FILE=inc_file):
            e1 = diag.record("tts.edge", "Edge TTS lambat", severity="warning")
            e2 = diag.record("tts.edge", "Edge TTS lambat", error=TimeoutError("5s"), severity="warning")
            assert e1["id"] == e2["id"] and e2["count"] == 2 and "TimeoutError" in e2["error"]
            assert diag.counts()["active"] == 1 and diag.counts()["warning"] == 1

            diag.warn_once("notif.bus", "Bus notifikasi terputus", RuntimeError("eof"))
            assert diag.counts()["active"] == 2
            diag.flush()
            saved = json.loads(inc_file.read_text(encoding="utf-8"))
            assert len(saved) == 2

            resolved = diag.resolve("tts.edge", healed=True, note="Pulih")
            assert resolved == 1 and diag.counts()["active"] == 1 and diag.counts()["healed"] == 1
            removed = diag.clear_resolved()
            assert removed == 1 and diag.counts()["total"] == 1
    diag.reset_for_tests()


def test_diag_crash_detection_from_lifecycle_and_log():
    diag.reset_for_tests()
    with tempfile.TemporaryDirectory() as tmp:
        lf = Path(tmp) / "lifecycle.json"
        logf = Path(tmp) / "digidaw.log"
        incf = Path(tmp) / "incidents.json"
        # Simulate previous process disappearing mid-run with a native segfault in digidaw.log
        lf.write_text(json.dumps({"running": True, "clean_exit": False, "pid": 999999, "started_at": time.time() - 600}))
        logf.write_text(
            "===== Digidaw start 2026-12-07 13:00:00 =====\n"
            "Fatal Python error: Segmentation fault\n"
            '  File "/home/adam/Project/digidaw/gesture_mouse.py", line 838 in _play_tick\n'
            "===== Digidaw start 2026-12-09 13:00:00 =====\n"
        )
        with replaced(diag, LIFECYCLE_FILE=lf, LOG_FILE=logf, INCIDENTS_FILE=incf):
            crash = diag.mark_boot()
            assert crash is not None and crash["kind"] == "native_crash", crash
            assert "Segmentation fault" in crash["summary"] and "gesture_mouse.py:_play_tick" in crash["summary"]
            assert diag.last_crash()["kind"] == "native_crash"
            assert any(i["key"] == "process.crash" and i["severity"] == "critical" for i in diag.recent(active_only=True))

            # Clean shutdown prevents false crash detection on the next boot
            diag.mark_clean_shutdown()
            diag.reset_for_tests()
            assert diag.mark_boot() is None
            assert diag.last_crash() is None
    diag.reset_for_tests()


def test_self_health_routes_and_voice_skills():
    import test_router
    test_router.setup_module()

    for phrase in (
        "cek kesehatan digidaw",
        "kesehatan digidaw",
        "kamu baik baik aja",
        "digidaw baik baik saja",
        "kamu ada masalah apa",
        "ada error apa di digidaw",
        "kenapa tadi error",
    ):
        assert brain._route(phrase) == ("check_digidaw_health", {}), phrase

    for phrase in ("pulihkan digidaw", "perbaiki masalah digidaw", "sembuhkan digidaw"):
        assert brain._route(phrase) == ("heal_digidaw", {}), phrase

    for phrase in ("analisis masalah digidaw", "analisis error digidaw", "kirim error digidaw ke antigravity"):
        assert brain._route(phrase) == ("diagnose_digidaw_with_antigravity", {}), phrase

    # Must NOT steal existing laptop system analysis or AI status routes
    assert brain._route("analisis sistem") == ("analisis_sistem", {})
    assert brain._route("cek koneksi ai") == ("ai_status", {})

    diag.reset_for_tests()
    self_health.reset_for_tests()
    healthy_subs = [
        {"id": "gemini", "name": "Gemini AI", "state": "ok", "status": "Sehat", "detail": "", "healable": False},
        {"id": "tts", "name": "Suara (TTS)", "state": "ok", "status": "Sehat", "detail": "", "healable": True},
    ]
    with replaced(self_health, _PROBES=(lambda: healthy_subs[0], lambda: healthy_subs[1])):
        ans = self_health.check_digidaw_health()
        assert "sehat" in ans.lower() and "100/100" in ans, ans

    warn_subs = [
        {"id": "ollama", "name": "Otak Lokal (Ollama)", "state": "warn", "status": "Tidak aktif", "detail": "mati", "healable": True},
    ]
    with replaced(self_health, _PROBES=(lambda: warn_subs[0],)):
        ans2 = self_health.check_digidaw_health()
        assert "ollama" in ans2.lower() and "pulihkan digidaw" in ans2.lower(), ans2
    diag.reset_for_tests()
    self_health.reset_for_tests()


def test_unavailable_private_gate_is_not_reported_as_repaired():
    from unittest.mock import Mock

    gate = {"id": "stt", "name": "Pendengaran", "state": "warn", "status": "Model belum tersedia",
            "detail": "Gunakan tombol bicara", "healable": False}
    with replaced(self_health, _PROBES=(lambda: gate,), _heal_keyboard_light=lambda: (False, ""), _heal_stt=Mock()):
        result = self_health.attempt_heal()
        self_health._heal_stt.assert_not_called()
        assert not result["ok"] and not result["healed"], result
        assert "Model belum tersedia" in result["message"], result


def test_command_failure_and_repeat_struggle_detection():
    diag.reset_for_tests()
    self_health.reset_for_tests()

    # Same tool failing twice creates an incident; succeeding resolves it
    self_health.note_command_outcome("nyalakan lampu", [("lamp_power", {}, "Gagal menghubungi lampu.")], "Gagal menghubungi lampu.")
    assert not any(i["key"] == "tool.lamp_power" for i in diag.recent(active_only=True))
    self_health.note_command_outcome("nyalakan lampu", [("lamp_power", {}, "Maaf, lampu tidak merespons.")], "Maaf, lampu tidak merespons.")
    assert any(i["key"] == "tool.lamp_power" for i in diag.recent(active_only=True))
    self_health.note_command_outcome("nyalakan lampu", [("lamp_power", {}, "Lampu menyala, Tuan.")], "Lampu menyala, Tuan.")
    assert not any(i["key"] == "tool.lamp_power" for i in diag.recent(active_only=True))

    # User repeating the same misunderstood command 3x triggers UX struggle incident
    for _ in range(3):
        self_health.note_command_outcome("buka aplikasi aneh", [], "Maaf, kurang jelas, Tuan.")
    assert any(i["key"] == "ux.repeat_struggle" for i in diag.recent(active_only=True))

    diag.reset_for_tests()
    self_health.reset_for_tests()


def test_tier1_silent_healing_and_tier2_proactive_etiquette():
    import safety
    diag.reset_for_tests()
    self_health.reset_for_tests()
    safety.cancel()

    # 1. Silent Tier-1 healing: degraded TTS circuit breaker is reset silently without interrupting user
    class _FakeLink:
        def __init__(self):
            self.warmed = False
        def prewarm(self):
            self.warmed = True

    class _FakeEng:
        def __init__(self):
            self.edge_down_until = time.time() + 120
            self.link = _FakeLink()

    import tts
    fake_eng = _FakeEng()
    spoken = []
    tts_probe = lambda: {
        "id": "tts", "name": "Suara (TTS)",
        "state": "warn" if fake_eng.edge_down_until > time.time() else "ok",
        "status": "Cadangan" if fake_eng.edge_down_until > time.time() else "Sehat",
        "detail": "", "healable": True,
    }
    with (
        replaced(tts, tts_engine=fake_eng),
        replaced(self_health, _PROBES=(tts_probe,), _can_speak_proactively=lambda: True),
    ):
        res = self_health.check_and_notify(lambda msg, *a, **kw: spoken.append(msg) or True)
        assert fake_eng.edge_down_until == 0.0 and fake_eng.link.warmed
        assert spoken == [] and res == [], "Silently healed issue must not interrupt user"

    # 2. Previous crash: silent while busy/away, speaks once with Antigravity offer when user is active
    diag._last_crash = {"kind": "native_crash", "summary": "Crash native (Segmentation fault) di gesture_mouse.py:_play_tick"}
    diag.record("process.crash", diag._last_crash["summary"], severity="critical", subsystem="core")
    ok_probe = lambda: {"id": "gemini", "name": "Gemini AI", "state": "ok", "status": "Sehat", "detail": "", "healable": False}
    with replaced(self_health, _PROBES=(ok_probe,), _can_speak_proactively=lambda: False):
        assert self_health.check_and_notify(lambda msg, *a, **kw: spoken.append(msg) or True) == []
    with replaced(self_health, _PROBES=(ok_probe,), _can_speak_proactively=lambda: True):
        out = self_health.check_and_notify(lambda msg, *a, **kw: spoken.append(msg) or True)
        assert len(out) == 1 and "mati mendadak" in out[0] and "Antigravity" in out[0], out
        assert safety.has_pending()
        safety.cancel()
        # Does not repeat on subsequent tick
        assert self_health.check_and_notify(lambda msg, *a, **kw: spoken.append(msg) or True) == []

    # 3. Persistent Ollama warning waits for 2 checks before speaking (ignores 1-tick transient blip)
    ollama_probe = lambda: {"id": "ollama", "name": "Otak Lokal (Ollama)", "state": "warn",
                            "status": "Tidak aktif", "detail": "mati", "healable": True}
    with replaced(self_health, _PROBES=(ollama_probe,), _can_speak_proactively=lambda: True):
        assert self_health.check_and_notify(lambda msg, *a, **kw: spoken.append(msg) or True, allow_heal=False) == []
        out2 = self_health.check_and_notify(lambda msg, *a, **kw: spoken.append(msg) or True, allow_heal=False)
        assert len(out2) == 1 and "Ollama" in out2[0], out2
        safety.cancel()
        # Cooldown suppresses immediate repeat
        assert self_health.check_and_notify(lambda msg, *a, **kw: spoken.append(msg) or True, allow_heal=False) == []

    diag.reset_for_tests()
    self_health.reset_for_tests()


def test_antigravity_redaction_and_hud_endpoints():
    fake_gkey = "AIza" + "SyAbCdEfGhIjKlMnOpQrStUvWxYz123456"
    redacted = antigravity_analysis._redact_secrets(
        f"GEMINI_API_KEY={fake_gkey} token=secret999 pin: 1234"
    )
    assert fake_gkey[:6] not in redacted and "secret999" not in redacted and "1234" not in redacted, redacted

    snap = hud_server.snapshot()
    assert "self_health" in snap and "subsystems" in snap["self_health"]
    # Real probes must never throw internal probe errors
    real_snap = self_health.probe_all(force=True)
    assert all(s["status"] != "Galat probe" for s in real_snap["subsystems"]), real_snap["subsystems"]

    # Verify HUD HTML contains Kesehatan tab and SSE handler
    html = hud_server.HUD_FILE.read_text(encoding="utf-8")
    assert 'data-deck="healthGrid"' in html and 'case "self_health":' in html and "renderSelfHealth" in html

    # Live local HTTP check on ephemeral port
    from http.server import ThreadingHTTPServer
    import threading
    srv = ThreadingHTTPServer(("127.0.0.1", 0), hud_server._Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with replaced(hud_server, ALLOWED_HOSTS={f"127.0.0.1:{port}", f"localhost:{port}"}):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/self-health",
                headers={"X-Digidaw-Token": hud_server.TOKEN},
            )
            with opener.open(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200 and "score" in data and isinstance(data["subsystems"], list)

            post_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/action",
                data=json.dumps({"action": "self_health:refresh"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Digidaw-Token": hud_server.TOKEN},
                method="POST",
            )
            with opener.open(post_req, timeout=5) as resp2:
                data2 = json.loads(resp2.read().decode("utf-8"))
            assert resp2.status == 200 and data2["ok"] is True and "self_health" in data2

            # Unknown heal target must not raise KeyError; non-dict JSON returns 400; Origin: file:// returns 403
            bad_heal = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/action",
                data=json.dumps({"action": "self_health:heal:nonexistent"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Digidaw-Token": hud_server.TOKEN},
                method="POST",
            )
            with opener.open(bad_heal, timeout=5) as resp3:
                d3 = json.loads(resp3.read().decode("utf-8"))
            assert resp3.status == 200 and d3["ok"] is False and "self_health" in d3

            for bad_headers, bad_body, expected_code in (
                ({"Content-Type": "application/json", "X-Digidaw-Token": hud_server.TOKEN}, b"[]", 400),
                ({"Content-Type": "application/json", "X-Digidaw-Token": hud_server.TOKEN, "Origin": "file://"}, b"{}", 403),
                ({"Content-Type": "application/json", "X-Digidaw-Token": hud_server.TOKEN, "Sec-Fetch-Site": "same-site"}, b"{}", 403),
                ({"Content-Type": "application/json", "Cookie": f"digidaw_hud_token={hud_server.TOKEN}"}, b"{}", 403),
            ):
                req_bad = urllib.request.Request(f"http://127.0.0.1:{port}/api/action", data=bad_body, headers=bad_headers, method="POST")
                try:
                    opener.open(req_bad, timeout=5)
                    raise AssertionError(f"Expected HTTP {expected_code}")
                except urllib.error.HTTPError as e:
                    assert e.code == expected_code, (e.code, expected_code, bad_headers)
    finally:
        srv.shutdown()
        srv.server_close()


def test_dec9_deep_audit_fixes():
    """Verify every high-priority finding from the Dec 9 deep audit."""
    import fast_click
    import linux_desktop as ld
    import llm
    import numpy as np
    import pc_control
    import safety
    import system_control as sc
    import test_router
    test_router.setup_module()

    # 1. _can_speak_proactively MUST honor safety.has_pending() (old pc_control.dnd_on() raised AttributeError!)
    safety.guard("uji pending", lambda: "ok", always=True)
    try:
        assert self_health._can_speak_proactively() is False
    finally:
        safety.cancel()

    # 2. _probe_gemini reports real llm.health() failure states ('network', 'key', 'internal', 'request') as down
    with replaced(self_health.config, GEMINI_API_KEY="", BRAIN_MODE="hybrid"):
        assert self_health._probe_gemini()["status"] == "API Key kosong"
    with replaced(self_health.config, GEMINI_API_KEY="test-only", BRAIN_MODE="hybrid"):
        for bad_state in ("network", "key", "request", "internal", "quota"):
            with replaced(llm, health=lambda s=bad_state: {"state": s, "detail": f"err {s}", "model": ""}):
                out = self_health._probe_gemini()
                assert out["state"] == "down", (bad_state, out)

    # 3. _scan_log_for_crash falls through to digidaw.log.old immediately after 2 MB log rotation
    diag.reset_for_tests()
    with tempfile.TemporaryDirectory() as tmp:
        lf = Path(tmp) / "lifecycle.json"
        logf = Path(tmp) / "digidaw.log"
        oldf = Path(tmp) / "digidaw.log.old"
        incf = Path(tmp) / "incidents.json"
        lf.write_text(json.dumps({"running": True, "clean_exit": False, "pid": 999999, "started_at": time.time() - 60}))
        logf.write_text("\n===== Digidaw start 2026-12-09 13:40:00 =====\n")
        oldf.write_text("Fatal Python error: Segmentation fault\n  File \"/x/foo.py\", line 12 in bar\n")
        with replaced(diag, LIFECYCLE_FILE=lf, LOG_FILE=logf, INCIDENTS_FILE=incf):
            crash = diag.mark_boot()
            assert crash is not None and crash["kind"] == "native_crash" and "foo.py:bar" in crash["summary"], crash
    diag.reset_for_tests()

    # 4. Quoted secrets & Bearer tokens are redacted before Antigravity handoff
    sec = antigravity_analysis._redact_secrets(
        '{"token": "mySuperSecretToken123"} MOBILE_PIN="4829" api_key: \'abc123456\' Authorization: Bearer eyJhbGciOi.xyz.sig'
    )
    for leaked in ("mySuperSecretToken123", "4829", "abc123456", "eyJhbGciOi"):
        assert leaked not in sec, (leaked, sec)

    # 5. Hyprland 0.57.2 Lua translations for PiP pin & movewindowpixel
    assert ld._as_lua("pin", ("address:0x123",)) == 'hl.dsp.window.pin({window="address:0x123"})'
    assert ld._as_lua("movewindowpixel", ("exact 1536 796,address:0x123",)) == 'hl.dsp.window.move({x=1536, y=796, window="address:0x123"})'

    # 6. Route audit fixes: destructive clicks stay guarded click_on_screen, ketik delete types text, open_first_result unshadowed
    assert brain._route("klik delete") == ("click_on_screen", {"target": "delete"})
    assert brain._route("klik tombol delete") == ("click_on_screen", {"target": "tombol delete"})
    assert brain._route("klik home") == ("click_on_screen", {"target": "home"})
    assert brain._route("klik tombol kanan") == ("click_on_screen", {"target": "tombol kanan"})
    assert brain._route("ketik delete") == ("type_text", {"text": "delete", "press_enter": False})
    assert brain._route("ketik enter") == ("press_keys", {"keys": "enter"})
    assert brain._route("tekan enter 3 kali") == ("press_keys", {"keys": "enter", "times": 3})
    assert brain._route("tekan tombol ctrl+c") == ("press_keys", {"keys": "ctrl+c"})
    assert brain._route("minta antigravity perbaiki digidaw") == ("diagnose_digidaw_with_antigravity", {})
    assert brain._route("lihat tampilan")[0] == "analyze_screen"
    kb_r = brain._route("matikan cahaya")
    assert kb_r is None or kb_r[0] != "keyboard_backlight", kb_r
    with replaced(sc, searched_lately=lambda *a, **kw: True):
        assert brain._route("klik hasil pertama") == ("open_first_result", {})
        assert brain._route("klik paling atas") == ("open_first_result", {})

    # 7. Guarded destructive fast_click aborts if foreground window changed before user confirms "ya"
    from PIL import Image
    clicked = []
    win_state = {"addr": "0xAAA"}
    img = Image.new("RGB", (400, 200), (240, 240, 240))
    with (
        replaced(pc_control, focused_picture=lambda hide_own=True: (img, {"x": 0, "y": 0, "width": 400, "height": 200, "scale": 1}),
                 front_window=lambda: win_state["addr"],
                 to_layout=lambda mon, nx, ny: (200, 100),
                 click=lambda *a, **kw: clicked.append(a)),
        replaced(fast_click, _active_window_crop=lambda im, mon, hide_own: (im, 0, 0, "app", False),
                 _cache_lookup=lambda *a, **kw: None,
                 find_best_match=lambda *a, **kw: {"x": 200.0, "y": 100.0, "text": "Hapus Permanen", "score": 0.95, "box": {}}),
    ):
        prompt = fast_click.click_target("tombol hapus permanen")
        assert safety.has_pending() and "hapus" in prompt.lower(), prompt
        win_state["addr"] = "0xBBB"  # user switched window before saying "ya"!
        res = safety.confirm()
        assert clicked == [] and "dibatalkan" in res.lower(), (clicked, res)


def test_dec17_edge_tts_resilience_and_self_health_window():
    """Verify EdgeLink fast-drop IPv4 retry and live 15-min TTS self-health window (no all-day false nagging)."""
    import asyncio
    import socket
    import metrics
    import tts

    # 1. EdgeLink auto-retries once on fast IPv4 NoAudioReceived / CLOSE drop before falling back
    link = tts.EdgeLink()
    link._ipv4_until = time.time() + 3600
    calls = []

    async def flaky_ipv4(family, text, voice, on_chunk, first_timeout, should_stop=None):
        calls.append(family)
        if len(calls) == 1:
            raise ConnectionError("koneksi suara tertutup (CLOSE)")
        on_chunk(b"recovered_mp3")

    try:
        link._synth_once = flaky_ipv4
        got = []
        link.stream("Tes suara pulih.", "id-ID-ArdiNeural", got.append, first_timeout=8.0)
        assert calls == [socket.AF_INET, socket.AF_INET] and got == [b"recovered_mp3"], (calls, got)
    finally:
        asyncio.run_coroutine_threadsafe(link._close(), link.loop).result(2)

    # 2. Historical all-day metrics (e.g. suara_cadangan=8 from morning) do NOT trigger false TTS warnings once Edge is ok
    eng = tts.tts_engine
    eng.reset_health_window()
    with replaced(self_health.config, TTS_ENGINE="edge"), \
         replaced(self_health.events, state={**self_health.events.state, "online": True}), \
         replaced(metrics, _today=lambda: {"counts": {"suara_cadangan": 8, "suara_tersendat": 14}}):
        p_ok = self_health._probe_tts()
        assert p_ok["state"] == "ok", f"Resolved historical fallbacks should not stay warn all day: {p_ok}"

        # Active burst of >=4 unrecovered fallbacks in last 15 min IS reported and IS healable
        for _ in range(4):
            eng._note_edge_fallback()
        p_warn = self_health._probe_tts()
        assert p_warn["state"] == "warn" and p_warn["healable"] is True, p_warn

        # Clean Edge utterances automatically clear the recent fallback streak
        eng._note_edge_healthy()
        eng._note_edge_healthy()
        assert eng.recent_tts_issues(900.0) == (0, 0)
        assert self_health._probe_tts()["state"] == "ok"

        # And Tier-1 silent healing / heal_digidaw("tts") also clears an unrecovered burst cleanly
        for _ in range(4):
            eng._note_edge_fallback()
        assert self_health._probe_tts()["state"] == "warn"
        healed = self_health.attempt_heal("tts")
        assert healed["ok"] and healed["healed"] and self_health._probe_tts()["state"] == "ok", healed


if __name__ == "__main__":
    for fn in (
        test_diag_incident_registry_dedup_resolve_and_persistence,
        test_diag_crash_detection_from_lifecycle_and_log,
        test_self_health_routes_and_voice_skills,
        test_unavailable_private_gate_is_not_reported_as_repaired,
        test_command_failure_and_repeat_struggle_detection,
        test_tier1_silent_healing_and_tier2_proactive_etiquette,
        test_antigravity_redaction_and_hud_endpoints,
        test_dec9_deep_audit_fixes,
        test_dec17_edge_tts_resilience_and_self_health_window,
    ):
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
