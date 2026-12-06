"""Regression tests for deep-audit fixes: installer/uv, web_details collision, router guards,
HUD notes XSS, file_tools secret coverage, private QR file, mobile TTS timeouts,
scheduler fast-lane isolation, AEC vocal onset pre-filter, brain cancellation/pruning, and memory cache.
"""
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

os.environ["SDL_AUDIODRIVER"] = "dummy"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

import aec
import brain
import config
import file_tools
import local_router
import memory
import mobile_server
import morning_report
import scheduler
import tts
import web_agent


@contextmanager
def replaced(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


def test_installer_requirements_and_lf():
    req = (config.BASE_DIR / "requirements.txt").read_text(encoding="utf-8")
    assert "--no-deps" not in "\n".join(l for l in req.splitlines() if not l.lstrip().startswith("#"))
    setup = (config.BASE_DIR / "setup_digidaw.sh").read_text(encoding="utf-8")
    assert "--no-deps openwakeword==0.6.0" in setup
    pv_bytes = (config.BASE_DIR / "project_versions.py").read_bytes()
    assert b"\r\n" not in pv_bytes


def test_web_details_does_not_leak_morning_news():
    with tempfile.TemporaryDirectory() as td:
        last_file = Path(td) / "web_last.json"
        with replaced(web_agent, LAST_FILE=last_file):
            morning_report._keep_sources(
                "Kabar hari ini. Berita pagi contoh.",
                [{"title": "Judul 1", "link": "https://example.com/1"}, {"title": "Judul 2", "link": "https://example.com/2"}],
            )
            # Sources remain available for open_web_source ("buka berita kedua")
            assert len(web_agent._last()["sources"]) == 2
            # web_details must NOT blurt out stale morning news
            reply = web_agent.web_details()
            assert "Kabar hari ini" not in reply
            assert "Belum ada hasil riset" in reply

            # Real research results still work normally
            web_agent._keep("laptop terbaik", "Ringkasan", "Rincian lengkap riset.", [{"title": "Src", "url": "https://example.org/a"}])
            assert web_agent.web_details() == "Rincian lengkap riset."


def test_holiday_queries_and_gemini_tool_pruning():
    assert brain.GEMINI_QUESTION_RE.search("Desember ini ada tanggal merah Apa saja")
    assert brain.GEMINI_QUESTION_RE.search("berapa harga emas hari ini")
    assert brain.gemini_reason("Desember ini ada tanggal merah Apa saja") == "butuh internet"
    assert brain.gemini_reason("bulan Desember ini ada libur nasional apa saja") == "butuh internet"

    # local_router must refuse list_events for national holiday queries
    assert local_router.settle("list_events", "bulan Desember ini ada libur apa saja", online=True) == local_router.AI
    assert local_router.settle("list_events", "Desember ini ada tanggal merah apa saja", online=True) == local_router.AI
    # Personal schedule queries still pass through to list_events
    assert local_router.settle("list_events", "jadwal agenda saya minggu ini apa", online=True) == "list_events"

    # Dynamic tool pruning cuts 285 tools sharply and keeps web_details hidden unless explicitly asked
    pruned = brain._gemini_tools("Desember ini ada tanggal merah Apa saja")
    names = {f.__name__ for f in pruned}
    assert len(pruned) < len(brain.TOOLS) // 2
    assert "web_search" in names
    assert "web_details" not in names

    detail_tools = {f.__name__ for f in brain._gemini_tools("bacakan rincian hasil riset tadi")}
    assert "web_details" in detail_tools
    assert len(brain._gemini_tools("")) == len(brain.TOOLS)


def test_hud_notes_markdown_xss_prevented():
    html_src = (config.BASE_DIR / "hud" / "notes.html").read_text(encoding="utf-8")
    assert '.replace(/"/g, "&quot;")' in html_src
    assert ".replace(/'/g, \"&#39;\")" in html_src
    assert "${escapeHtml(note.date" in html_src
    if shutil.which("node"):
        m_md = re.search(r"function renderMarkdown\(md\)\s*\{[\s\S]*?\n  \}", html_src)
        m_esc = re.search(r"function escapeHtml\(str\)\s*\{[\s\S]*?\n  \}", html_src)
        assert m_md and m_esc
        js = (
            m_esc.group(0) + "\n" + m_md.group(0) + "\n"
            + 'const evil = renderMarkdown(\'[klik](https://x.com"onmouseover="alert(1))\');\n'
            + 'if (evil.includes("<a ") || evil.includes("onmouseover=\\"")) { console.error("XSS:", evil); process.exit(1); }\n'
            + 'const ok = renderMarkdown("[Google](https://google.com/search?q=digidaw&a=39)\\n> kutipan");\n'
            + 'if (!ok.includes(\'href="https://google.com/search?q=digidaw&amp;a=39"\') || !ok.includes("<blockquote")) { console.error("BROKEN:", ok); process.exit(2); }\n'
            + 'console.log("JS_OK");\n'
        )
        res = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=10)
        assert res.returncode == 0 and "JS_OK" in res.stdout, res.stderr or res.stdout


def test_file_tools_blocks_extended_secrets():
    home = Path.home()
    sensitive = [
        home / ".aws" / "credentials",
        home / ".kube" / "config",
        home / ".docker" / "config.json",
        home / ".netrc",
        home / ".git-credentials",
        home / ".npmrc",
        home / ".pypirc",
        home / ".config" / "gh" / "hosts.yml",
        home / ".config" / "rclone" / "rclone.conf",
        home / ".config" / "chromium" / "Default" / "Cookies",
        home / ".config" / "BraveSoftware" / "Brave-Browser" / "Default" / "Login Data",
        home / ".config" / "mozilla" / "firefox" / "profiles.ini",
    ]
    for p in sensitive:
        assert file_tools._secret(p), f"Harus diblokir: {p}"


def test_mobile_qr_page_private_and_tts_timeouts():
    with tempfile.TemporaryDirectory() as td:
        opened = []
        import oscompat
        with replaced(config, LOG_DIR=Path(td)), replaced(oscompat, open_url=lambda u: opened.append(u)):
            mobile_server._open_qr_page("https://192.168.1.5:8766/")
        qr_path = Path(td) / "hud_hp_qr.html"
        assert qr_path.exists()
        assert stat.S_IMODE(qr_path.stat().st_mode) == 0o600
        assert opened and "hud_hp_qr.html" in opened[0]

    src = (config.BASE_DIR / "mobile_server.py").read_text(encoding="utf-8")
    assert "tts.PREFETCH_FIRST_TIMEOUT" in src and "tts.EDGE_FIRST_AUDIO_DEADLINE" in src


def test_scheduler_fast_lane_not_blocked_by_slow_io():
    release = threading.Event()
    started = [threading.Event() for _ in range(scheduler._IO_WORKERS)]
    fast_done = threading.Event()

    def make_slow(idx):
        def _slow():
            started[idx].set()
            release.wait(timeout=5.0)
        return _slow

    now = time.monotonic()
    slow_names = [f"audit-slow-{i}" for i in range(scheduler._IO_WORKERS)]
    fast_name = "audit-fast-thermal"
    try:
        for i, nm in enumerate(slow_names):
            scheduler.once(nm, 0.0, make_slow(i), async_io=True, lane="io")
        scheduler.tick(now + 1.0, sync=False)
        for ev in started:
            assert ev.wait(timeout=2.0), "slow IO workers harus mulai"

        # All general IO workers are now occupied; fast lane must still execute immediately!
        scheduler.once(fast_name, 0.0, fast_done.set, async_io=True, lane="fast")
        scheduler.tick(time.monotonic() + 1.0, sync=False)
        assert fast_done.wait(timeout=2.0), "fast lane terblokir oleh slow IO workers!"
    finally:
        release.set()
        for nm in slow_names + [fast_name]:
            scheduler.cancel(nm)


def test_aec_vocal_onset_prefilter():
    t = np.arange(aec.FRAME_SAMPLES) / aec.RATE
    beep = (np.sin(2 * np.pi * 2460.0 * t) * 6000 * 1.414).astype(np.int16).tobytes()
    voice = (np.sin(2 * np.pi * 400.0 * t) * 6000 * 1.414).astype(np.int16).tobytes()
    # Non-vocal sharp high-frequency tone must NOT pause TTS even over loud wired echo
    assert aec._should_pause_voice(bt=False, echo_peak=6000.0, frames=[beep, beep]) is False
    # Genuine speech band over loud wired echo DOES pause TTS
    assert aec._should_pause_voice(bt=False, echo_peak=6000.0, frames=[voice, voice]) is True
    # Bluetooth never pauses TTS
    assert aec._should_pause_voice(bt=True, echo_peak=6000.0, frames=[voice, voice]) is False
    # Low echo never pauses TTS
    assert aec._should_pause_voice(bt=False, echo_peak=500.0, frames=[voice, voice]) is False


def test_brain_cancelled_tool_does_not_pollute_next_turn():
    started = threading.Event()
    proceed = threading.Event()

    def slow_tool() -> str:
        started.set()
        proceed.wait(timeout=3.0)
        return "telat"

    wrapped = brain._logged(slow_tool)
    brain._tools_used.clear()
    brain._calls_this_turn.clear()
    brain._tool_results.clear()

    def run_late():
        with brain._state_lock:
            brain._current_command = next(brain._command_ids)
            brain._command_local.id = brain._current_command
        wrapped()

    th = threading.Thread(target=run_late, daemon=True)
    th.start()
    assert started.wait(timeout=2.0)
    brain.cancel_current()
    proceed.set()
    th.join(timeout=2.0)
    assert "slow_tool" not in brain._tools_used
    assert not any(n == "slow_tool" for n, _, _ in brain._calls_this_turn)


def test_memory_query_embedding_cache():
    calls = []

    def fake_embed(text: str) -> list[float]:
        calls.append(text)
        return [1.0, 0.0, 0.0]

    with tempfile.TemporaryDirectory() as td:
        sf = Path(td) / "memory_semantic.json"
        mf = Path(td) / "memory.json"
        with replaced(memory, SEMANTIC_FILE=sf, MEMORY_FILE=mf, _get_embedding=fake_embed, EMBED_DIMS=3):
            memory.add("Saya suka kopi tubruk hitam")
            calls.clear()
            r1 = memory.retrieve_relevant("kopi favorit saya")
            r2 = memory.retrieve_relevant("kopi favorit saya")
            assert "kopi tubruk" in r1 and r1 == r2
            assert len(calls) == 1, f"Seharusnya pakai cache query embedding, dipanggil {len(calls)}x"


def test_real_usage_dec4_to_dec6_bugs():
    import io
    import agenda
    import alarms
    import logfile
    import notifications
    import persona
    import safety
    import window_manager_linux as wm

    # 1. "Apakah besok ada agenda" must LIST, never save an event titled "Apakah"!
    with tempfile.TemporaryDirectory() as td:
        af = Path(td) / "agenda.json"
        with replaced(agenda, STATE_FILE=af, _events=[], _loaded={"file": af}, _draft={}, _delete_draft={}):
            ans = agenda.handle("Apakah besok ada agenda")
            assert ans is not None and "Apakah" not in ans and not agenda._events, (ans, agenda._events)
            # 2. "tambah agenda refresh graffiti" (no date) opens a draft and bare add_event() never crashes
            draft_ans = agenda.handle("tambah agenda refresh graffiti")
            assert draft_ans and ("kapan" in draft_ans.lower() or "tanggal" in draft_ans.lower()), draft_ans
            bare_ans = agenda.add_event()
            assert "acaranya apa" in bare_ans.lower() or "kapan" in bare_ans.lower(), bare_ans

    # 3. "ganti lagi" right after music expands to "lagu berikutnya" (never toggle/pause)
    with replaced(brain, _last_fast={"tool": "media_control", "args": {"action": "next"}, "at": time.time()}):
        assert brain._expand_follow_up("ganti lagi") == "lagu berikutnya"

    # 4. "ya mati kah" confirms pending "mematikan mode jangan ganggu" instead of falling through
    safety.guard("mematikan mode jangan ganggu", lambda: "dnd_off", always=True)
    try:
        assert safety.classify_answer("ya mati kah") == "yes"
        assert safety.classify_answer("ya mati kan") == "yes"
        assert safety.classify_answer("ya sudah") == "other"
    finally:
        safety.cancel()

    # 5. Reminder label strips trailing "1 jam lagi" when "untuk" is present
    assert alarms._label("Ingatkan saya untuk olahraga 1 jam lagi") == "olahraga"
    assert alarms._label("Ingatkan saya untuk minum obat jam 8 malam") == "minum obat"

    # 6. Repeated seek stumble, fullscreen with space, brightness mishearings, workspace mishearings, and "music" guard
    assert brain._route("baju 1 menit maju 1 menit") == ("media_control", {"action": "forward", "seconds": 60})
    assert brain._route("keluar dari full screen") is not None
    assert brain._route("berikan keterangan layar ke 80") == ("set_brightness", {"level": 80})
    assert brain._route("atur keterangan layar ke 30") == ("set_brightness", {"level": 30})
    assert brain._route("peran layar 10%") == ("set_brightness", {"level": 10})
    assert brain._route("Tron layar 80") == ("set_brightness", {"level": 80})
    assert brain._route("chord PS2") == ("switch_workspace", {"workspace": "2"})
    assert brain._route("chord PS3") == ("switch_workspace", {"workspace": "3"})
    assert brain._route("towers PS3") == ("switch_workspace", {"workspace": "3"})
    assert brain._route("power SP1") == ("switch_workspace", {"workspace": "1"})
    assert brain._route("Terminal lanjutkan music") is None

    # 7. local_router guards: bare numbers don't hijack set_volume, notes don't route to delete_event, world_time grounded
    assert not local_router.believable("set_volume", "+ 5%")
    assert not local_router.believable("set_volume", "45%")
    assert local_router.believable("set_volume", "45%", recent="set_volume")
    assert not local_router.believable("delete_event", "Hapus catatan buat SMM")
    assert local_router.believable("delete_last_note", "Hapus catatan buat SMM")
    assert not local_router._makes_sense("world_time", "place", "Tokyo", "jam 4 am subuh atau", {})
    assert local_router._makes_sense("world_time", "place", "Tokyo", "jam berapa di tokyo", {})

    # 8. Log redaction uses word boundaries so "udah" never mangles "Sudah" into "S‹isi pesan›"
    buf = io.StringIO()
    log = logfile.TimestampedLog(buf)
    notifications.PRIVATE_TEXTS.append("udah")
    try:
        log.write("DIGIDAW: Sudah selesai. Dari Rina: udah.\n")
    finally:
        if "udah" in notifications.PRIVATE_TEXTS:
            notifications.PRIVATE_TEXTS.remove("udah")
    out = buf.getvalue()
    assert "Sudah selesai" in out and "S‹isi pesan›" not in out and "Dari Rina: ‹isi pesan›." in out, out

    # 9. _music_window finds a YouTube Chrome window for "pindahkan musik ke workspace 5"
    fake_wins = [
        {"hwnd": "0x1", "pid": 100, "process": "kitty", "class": "kitty", "title": "zsh", "workspace": "2"},
        {"hwnd": "0x2", "pid": 200, "process": "chrome", "class": "google-chrome", "title": "Arctic Monkeys - YouTube - Google Chrome", "workspace": "3"},
    ]
    with replaced(wm, _windows=lambda: fake_wins):
        found = wm._window_by_word("musik")
        assert found and found["hwnd"] == "0x2", found

    # 10. Battery at 100% never says "tinggal 100 persen"
    for _ in range(30):
        said = persona.speak("Pengisi daya dicabut. Baterai 100 persen, Tuan.")
        assert "tinggal 100" not in said.lower(), said


if __name__ == "__main__":
    tests = [
        test_installer_requirements_and_lf,
        test_web_details_does_not_leak_morning_news,
        test_holiday_queries_and_gemini_tool_pruning,
        test_hud_notes_markdown_xss_prevented,
        test_file_tools_blocks_extended_secrets,
        test_mobile_qr_page_private_and_tts_timeouts,
        test_scheduler_fast_lane_not_blocked_by_slow_io,
        test_aec_vocal_onset_prefilter,
        test_brain_cancelled_tool_does_not_pollute_next_turn,
        test_memory_query_embedding_cache,
        test_real_usage_dec4_to_dec6_bugs,
    ]
    for fn in tests:
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
