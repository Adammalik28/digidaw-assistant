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


def test_web_click_fullscreen_and_concise_replies():
    import core
    import media
    import pc_control
    import persona
    import presence
    import screen_agent

    # 1. click_on_screen executes in ONE shot: stops right after click, never calls step 2 (no Esc press on Firefox banner!)
    decide_calls = []
    clicked = []
    steps = [
        {"aksi": "klik", "x": 850, "y": 920, "langkah": "Mengklik tombol fullscreen", "sasaran": "Fullscreen", "berisiko": False},
        {"aksi": "tekan", "teks": "esc", "langkah": "Menekan Esc untuk keluar dari layar penuh", "berisiko": False},
    ]

    def fake_decide(task, history, image):
        decide_calls.append(len(decide_calls) + 1)
        return steps[min(len(decide_calls) - 1, len(steps) - 1)]

    with replaced(pc_control, capture=lambda **kw: (b"img", {"x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1}),
                  front_window=lambda: "0x1", changed_near=lambda x, y: False,
                  click=lambda x, y, btn="left", double=False: clicked.append((x, y))), \
         replaced(screen_agent, _decide=fake_decide, _aim=lambda s: None, _locked=lambda: False,
                  CALM_SECONDS=0, SETTLE=0), \
         replaced(presence, _watching=False):
        screen_agent._cancel.clear()
        res = screen_agent._run("Klik tombol full screen", max_steps=3, one_shot=True)
        assert res.startswith("Sudah diklik"), res
        assert len(clicked) == 1, f"Harus klik 1x saja, bukan {clicked}"
        assert len(decide_calls) == 1, f"Seharusnya berhenti setelah 1 klik, tidak masuk step 2: {decide_calls}"

    # 2. one_shot rejects non-click actions (e.g. switching to WhatsApp on vague click)
    decide_calls.clear()
    with replaced(pc_control, capture=lambda **kw: (b"img", {"x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1}),
                  front_window=lambda: "0x1", changed_near=lambda x, y: False), \
         replaced(screen_agent, _decide=lambda t, h, i: {"aksi": "alat", "alat": "focus_window", "argumen": '{"name":"WhatsApp"}', "langkah": "pindah", "berisiko": False},
                  _aim=lambda s: None, _locked=lambda: False, CALM_SECONDS=0, SETTLE=0), \
         replaced(presence, _watching=False):
        screen_agent._cancel.clear()
        res = screen_agent._run("Klik tombol", max_steps=3, one_shot=True)
        assert "tidak terlihat" in res.lower() or "belum selesai" in res.lower(), res
        assert "->" not in res and "diklik di" not in res, f"Raw log tidak boleh dibacakan TTS: {res}"

    # 3. Concise start replies for click_on_screen Vision fallback (no repetitive "Tekan Esc kalau mau menghentikan")
    import fast_click
    with replaced(screen_agent, _job_thread=lambda *a, **kw: None), replaced(fast_click, click_target=lambda *a, **k: None):
        r = screen_agent.click_on_screen("ikon roda gigi")
        assert len(r) <= 25 and "Tekan Esc" not in r, r
        assert "klik" in persona.speak(r).lower()

    # 4. Bare "klik tombol" is NOT routed to click_on_screen and is caught as a bare verb asking "Klik tombol apa?"
    assert brain._route("klik tombol") is None
    assert brain._route("klik ikon") is None
    assert core.BARE_VERB_RE.fullmatch("klik tombol") is not None
    assert brain._route("klik tombol full screen") == ("click_on_screen", {"target": "tombol full screen"})
    assert brain._route("klik tombol play") == ("click_on_screen", {"target": "tombol play"})
    assert brain._route("klik tombol full screen dan tombol play")[0] == "do_on_screen"

    # 5. STT & web routing fixes from Dec 6 session: "kedap lk21", "ke tab lk21", "word's PS2", "besarkan layar dan putar"
    assert brain._route("kedap lk21") == ("switch_tab", {"name": "lk21"})
    assert brain._route("ke tab lk21") == ("switch_tab", {"name": "lk21"})
    assert brain._route("kedap suara") is None
    assert brain._route("ke word's PS2") == ("switch_workspace", {"workspace": "2"})
    assert brain.gemini_reason("besarkan layar dan putar") == "beberapa perintah sekaligus"

    # 6. Non-YouTube web video fullscreen (LK21 -> one-shot click_on_screen; Netflix -> key F)
    clicks_requested = []
    with replaced(media, _yt_js=lambda *a, **k: None, youtube_window=lambda: None,
                  web_video_window=lambda: ({"hwnd": "0x2", "title": "Lk21 Nonton Iron Man 2 Sub Indo"}, "click")), \
         replaced(media.ld, active_window=lambda: None), \
         replaced(screen_agent, click_on_screen=lambda target: clicks_requested.append(target) or "Oke, saya klik."):
        ans = media.media_control("fullscreen")
        assert clicks_requested == ["tombol full screen"] and ans == "Oke, saya klik.", (clicks_requested, ans)

    # 7. one_shot click succeeds even when user wiggled mouse during AI latency & video pixels moved behind button,
    #    but STILL aborts if active window changed!
    clicked.clear()
    with replaced(pc_control, capture=lambda **kw: (b"img", {"x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1}),
                  front_window=lambda: "0x1", changed_near=lambda x, y: True,
                  click=lambda x, y, btn="left", double=False: clicked.append((x, y))), \
         replaced(screen_agent, _decide=lambda t, h, i: {"aksi": "klik", "x": 850, "y": 920, "langkah": "Klik fullscreen", "sasaran": "Fullscreen", "berisiko": False},
                  _aim=lambda s: None, _locked=lambda: False, CALM_SECONDS=3, SETTLE=0), \
         replaced(presence, _watching=True, _last_input=time.time() - 0.5):
        screen_agent._cancel.clear()
        res = screen_agent._run("Klik tombol full screen", max_steps=3, one_shot=True)
        assert res.startswith("Sudah diklik") and len(clicked) == 1, (res, clicked)

    clicked.clear()
    win_seq = iter(["0x1", "0x2", "0x2", "0x3", "0x3", "0x4"])
    with replaced(pc_control, capture=lambda **kw: (b"img", {"x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1}),
                  front_window=lambda: next(win_seq, "0x9"), changed_near=lambda x, y: False,
                  click=lambda x, y, btn="left", double=False: clicked.append((x, y))), \
         replaced(screen_agent, _decide=lambda t, h, i: {"aksi": "klik", "x": 850, "y": 920, "langkah": "Klik fullscreen", "sasaran": "Fullscreen", "berisiko": False},
                  _aim=lambda s: None, _locked=lambda: False, CALM_SECONDS=0, SETTLE=0), \
         replaced(presence, _watching=False):
        screen_agent._cancel.clear()
        res = screen_agent._run("Klik tombol full screen", max_steps=3, one_shot=True)
        assert not clicked and "berganti" in res.lower(), (res, clicked)

    # 8. Clean failure text when one_shot returns gagal with "Mencari ..."
    with replaced(pc_control, capture=lambda **kw: (b"img", {"x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1}),
                  front_window=lambda: "0x1", changed_near=lambda x, y: False), \
         replaced(screen_agent, _decide=lambda t, h, i: {"aksi": "gagal", "langkah": "Mencari tombol cari di layar", "teks": "Mencari tombol cari", "berisiko": False},
                  _locked=lambda: False, CALM_SECONDS=0, SETTLE=0), \
         replaced(presence, _watching=False):
        screen_agent._cancel.clear()
        res = screen_agent._run("Klik tombol cari", max_steps=3, one_shot=True)
        assert "tidak terlihat di layar" in res.lower(), res

    # 9. llm.generate hedging races backup model quickly when primary stalls
    from types import SimpleNamespace
    import llm as llm_mod
    release_slow = threading.Event()
    class _FakeModels:
        def generate_content(self, model, contents, config):
            if model == "slow-model":
                release_slow.wait(timeout=2.0)
                return SimpleNamespace(text="slow")
            return SimpleNamespace(text="fast-hedged")
    fake_client = SimpleNamespace(models=_FakeModels())
    try:
        with replaced(llm_mod, get_client=lambda: fake_client, candidates=lambda: ["slow-model", "fast-model"],
                      can_hedge=lambda m: True, record_call=lambda m: None, mark_ok=lambda m: None,
                      thinking_config=lambda m: None):
            t0 = time.perf_counter()
            out = llm_mod.generate("hi", hedge_after=0.06)
            dt = time.perf_counter() - t0
            assert out == "fast-hedged" and dt < 1.8, (out, dt)
    finally:
        release_slow.set()


def test_bluetooth_app_and_unfocused_music_next():
    import media
    import system_control as sc

    # 1. "buka bluetooth" resolves to blueman-manager (Bluetooth Manager), NEVER Bluetooth Adapters!
    assert "bluetooth" in sc.APPS and sc.APPS["bluetooth"][0] == "blueman-manager"
    assert sc.PROCESS_ALIASES.get("bluetooth") == "blueman-manager"
    picked = sc._prefer_used(
        [{"Name": "Bluetooth Adapters", "Exec": "blueman-adapters"},
         {"Name": "Bluetooth Manager", "Exec": "blueman-manager"}],
        "bluetooth",
    )
    assert picked["Name"] == "Bluetooth Manager", picked

    # 2. "your Space 1" mishearing resolves to workspace 1
    assert brain._route("pindah ke your Space 1") == ("switch_workspace", {"workspace": "1"})

    # 3. Unfocused Firefox YouTube Mix (CanGoNext=True, but MPRIS next is ignored while unfocused):
    #    media_control("next") detects unchanged title, briefly focuses the music window, advances, and restores focus!
    session = {"aumid": "firefox.instance_1_99", "app": "Firefox", "title": "I Wanna Be Yours", "status": media.PLAYING}
    state = {"focused": "0x11", "ws": "1", "title": "I Wanna Be Yours"}
    events_log = []
    fake_wins = [
        {"hwnd": "0x11", "class": "kitty", "title": "terminal", "workspace": "1"},
        {"hwnd": "0x22", "class": "firefox", "title": "I Wanna Be Yours - YouTube — Mozilla Firefox", "workspace": "5"},
    ]

    def fake_media_action(inst, act):
        events_log.append(("mpris", act, state["focused"]))
        # Simulates real Wayland Firefox bug: MPRIS next returns True, but ONLY changes track when Firefox is focused!
        if state["focused"] == "0x22":
            state["title"] = "505 - Arctic Monkeys"
        return True

    with replaced(media, _yt_status=lambda: None, _keys_allowed=lambda: True, TAB_CHANGES_WITHIN=0.5,
                  smtc_sessions=lambda *a, **k: [dict(session, title=state["title"])]), \
         replaced(media.ld, media_can_go=lambda inst, action="next": True,
                  media_action=fake_media_action,
                  media_sessions=lambda *a, **k: [dict(session, title=state["title"])],
                  windows=lambda: list(fake_wins),
                  active_address=lambda: state["focused"],
                  active_workspace=lambda: state["ws"],
                  focus=lambda h: events_log.append(("focus", h)) or state.update(focused=h, ws="5" if h == "0x22" else "1") or True,
                  switch_workspace=lambda w: events_log.append(("ws", w)) or state.update(ws=w) or True,
                  send_keys=lambda k, addr="": events_log.append(("keys", tuple(k), addr)) or True):
        ans = media.media_control("next")
        assert ans.startswith("Lagu berikutnya"), ans
        assert state["title"] == "505 - Arctic Monkeys", state
        assert state["focused"] == "0x11" and state["ws"] == "1", f"Must restore user window & workspace: {state}"


def test_dec6_full_day_usage_fixes():
    """Real usage audit from 2026-12-06 full-day log (10:33–22:13 WIB, 224 commands)."""
    import brain
    import hud_server
    import local_router
    import pc_control
    import system_control as sc
    import watchers
    import window_manager_linux as wm

    # 1. Compound "mode senyap" (with and without 'dan') switches workspace & pauses listening (never runs protocol 'fokus'!)
    ws_switched = []
    paused_calls = []
    fake_map = {
        **brain.TOOL_MAP,
        "switch_workspace": lambda workspace="": ws_switched.append(workspace) or f"Pindah ke workspace {workspace}, Tuan.",
        "pause_listening": lambda minutes=0: paused_calls.append(minutes) or "Siap, Tuan, mode senyap aktif.",
    }
    with replaced(brain, TOOL_MAP=fake_map):
        r1 = brain.fast_route("ke Words PS2 dan aktifkan mode senyap")
        r2 = brain.fast_route("ke Words PS2 mode senyap")
    assert ws_switched == ["2", "2"] and paused_calls == [0, 0], (ws_switched, paused_calls, r1, r2)

    # 2. "keluar dari catatan" / "tutup catatan" closes notes window via close_application and NEVER triggers delete_last_note
    assert brain._route("keluar dari catatan") == ("close_application", {"name": "catatan"})
    assert brain._route("tutup catatan") == ("close_application", {"name": "catatan"})
    assert brain._route("keluar dari pengelola catatan") == ("close_notes_window", {})
    assert local_router.settle("delete_last_note", "keluar dari catatan") != "delete_last_note"
    assert local_router.settle("delete_last_note", "hapus catatan terakhir") == "delete_last_note"
    with replaced(hud_server, close_notes=lambda: True):
        assert "Pengelola catatan sudah ditutup" in sc.close_application("catatan")

    # 3. "buka Hud di Word PS3" & "buka system di workspace 4" open HUD on target workspace (never hud.com or System Monitor)
    assert brain._route("buka Hud di Word PS3") == ("open_on_workspace", {"name": "hud", "workspace": "3"})
    assert brain._route("buka system di workspace 4") == ("open_on_workspace", {"name": "system", "workspace": "4"})
    assert brain._route("tutup Hud di Firefox") == ("hide_hud", {})
    hud_ws = []
    with replaced(pc_control.ld, opening_quietly=lambda: False, switch_workspace=lambda w: True), \
         replaced(hud_server, _hud_window=lambda: None, open_window=lambda workspace="": hud_ws.append(workspace)):
        out_hud = pc_control.open_on_workspace("hud", "3")
        out_sys = pc_control.open_on_workspace("system", "4")
    assert hud_ws == ["3", "4"] and "HUD" in out_hud and "HUD" in out_sys, (hud_ws, out_hud, out_sys)

    # 4. "tutup gambar" closes GNOME Loupe / image viewer when a generated picture is open
    loupe_win = {"hwnd": "0x99", "title": "south_sulawesi_detective.jpg", "pid": 999999,
                 "process": "loupe", "class": "org.gnome.Loupe", "workspace": "1"}
    closed_wins = []
    with replaced(wm, _windows=lambda: [loupe_win], close_window=lambda w: closed_wins.append(w["hwnd"])), \
         replaced(sc, _screenshot_windows=lambda shots=None: []):
        assert brain._route("tutup gambar") == ("close_last_screenshot", {})
        res_img = sc.close_last_screenshot()
    assert closed_wins == ["0x99"] and "Gambarnya sudah ditutup" in res_img, (closed_wins, res_img)

    # 5. Minimize -> "Munculkan lagi" & "Munculkan kembali terminal" & "minimalis terminal"
    assert brain._route("minimalis terminal") == ("window_action", {"action": "minimize", "name": "terminal"})
    assert brain._route("Munculkan lagi") == ("window_action", {"action": "restore"})
    term_win = {"hwnd": "0x77", "title": "~", "pid": 777777, "process": "kitty", "class": "kitty", "workspace": "1"}
    focused = []
    with replaced(wm, _windows=lambda: [term_win]), \
         replaced(wm.ld, minimize=lambda h: term_win.update(workspace="special:minimized") or True,
                  window_exists=lambda h: term_win if h == "0x77" else None,
                  focus=lambda h: focused.append(h) or term_win.update(workspace="1") or True):
        wm.window_action("minimize")
        assert term_win["workspace"] == "special:minimized"
        # While minimized, "Munculkan kembali terminal" still finds kitty in special:minimized!
        assert brain._route("Munculkan kembali terminal") == ("focus_window", {"name": "terminal"})
        res_restore = wm.window_action("restore")
    assert focused == ["0x77"] and "dimunculkan kembali" in res_restore, (focused, res_restore)

    # 6. "putar musik di WordPress 4" & "dengarkan musik keyword PS2 3" -> play_music_on_workspace (never YouTube search "musik di workspace 4")
    assert brain._route("putar musik di WordPress 4") == ("play_music_on_workspace", {"workspace": "4"})
    assert brain._route("dengarkan musik keyword PS2 3") == ("play_music_on_workspace", {"workspace": "3"})

    # 7. "gambar jika agen Sulsel" (STT misheard "kabari jika agen selesai") -> watch_for("agen"), NOT generate_image!
    assert watchers.parse("gambar jika agen Sulsel") == ("agen", "", "")
    assert not brain.GEMINI_SKILL_RE.search("gambar jika agen sulsel")

    # 8. "cari Doraemon di tik tok" -> search_site(site="tiktok", query="doraemon")
    assert brain._route("cari Doraemon di tik tok") == ("search_site", {"site": "tiktok", "query": "doraemon"})
    opened_urls = []
    with replaced(sc.oscompat, open_url=lambda u: opened_urls.append(u)):
        sc.search_site("tiktok", "doraemon")
    assert opened_urls == ["https://www.tiktok.com/search?q=doraemon"], opened_urls

    # 9. "kedap sebelumnnya" & "ke tab berikutnya" -> browser tab navigation
    assert brain._route("kedap sebelumnnya") == ("navigate", {"action": "previous_tab"})
    assert brain._route("ke tab berikutnya") == ("navigate", {"action": "next_tab"})

    # 10. "Hapus semua teks" -> edit_action(clear)
    assert brain._route("Hapus semua teks") == ("edit_action", {"action": "clear"})

    # 11. "Pos 5%" -> fan_speed(percent=5), while bare "pos" stays media pause
    assert brain._route("Pos 5%") == ("fan_speed", {"percent": 5})
    assert brain._route("pos") == ("media_control", {"action": "pause"})


def test_dec7_morning_log_fixes():
    """Real usage audit from 2026-12-06 22:13 through 2026-12-07 05:06 WIB."""
    import experience
    import gesture_mouse
    import media
    import persona

    # 1. "ke word P1" & "keluar P1" switch to workspace 1 instead of launching LibreOffice Writer
    assert brain._route("ke word P1") == ("switch_workspace", {"workspace": "1"})
    assert brain._route("keluar P1") == ("switch_workspace", {"workspace": "1"})
    assert brain._route("buka word") == ("open_application", {"name": "word"})

    # 2. Self-correction prefix "maksud ..." routes directly, and experience.note_correction rejects target/verbless hijacks
    assert brain._route("maksud tutup semua aplikasi") == ("close_all_apps", {})
    assert brain._route("maksudnya pindah ke workspace 2") == ("switch_workspace", {"workspace": "2"})
    with tempfile.TemporaryDirectory() as td:
        ef = Path(td) / "exp.json"
        with replaced(experience, FILE=ef, _items=None):
            assert not experience.note_correction("semua aplikasi", "maksud tutup semua aplikasi", "close_all_apps", {})
            assert not experience.note_correction("munculkan lagi", "munculkan lagi firefox", "focus_window", {"name": "firefox"})
            assert experience.note_correction("putuskan blue", "putuskan bluetooth", "bluetooth", {"action": "disconnect"})

    # 3. Bare "mode gesture" hits fast route (0.0s), and gesture_mouse.stop() returns quickly without blocking 2.2s
    assert brain._route("mode gesture") == ("gesture_mode", {"on": True, "mode": ""})
    assert brain._route("mode gestur relatif") == ("gesture_mode", {"on": True, "mode": "relatif"})
    slow_done = threading.Event()
    slow_th = threading.Thread(target=lambda: slow_done.wait(1.5), daemon=True)
    slow_th.start()
    try:
        with replaced(gesture_mouse, _thread=slow_th):
            gesture_mouse._state["active"] = True
            t0 = time.perf_counter()
            msg = gesture_mouse.stop()
            dt = time.perf_counter() - t0
            assert "dimatikan" in msg and dt < 0.5, (msg, dt)
    finally:
        slow_done.set()

    # 4. Edge TTS pins IPv4 for 6h even when _synth_edge_hedged's fresh socket wins before link hits IPV6_PROBE_TIMEOUT
    assert tts.IPV6_DEAD_COOLDOWN >= 21600
    assert tts.EdgeLink.IPV4_FALLBACK_SECONDS >= 21600
    eng = object.__new__(tts.NeuralVoice)
    eng._stop = threading.Event()
    eng._voice_for = lambda _: config.EDGE_VOICE_ID
    link = tts.EdgeLink()
    rel = threading.Event()

    def stalled_stream(text, voice, on_chunk, first_timeout=3.0, should_stop=None, timeout=20):
        rel.wait(1.0)

    async def fast_fresh(text, on_chunk, stoppable=True, cancel=None, single_socket=False):
        on_chunk(b"mp3_ok")

    saved_dead = tts._ipv6_dead_until["at"]
    tts._ipv6_dead_until["at"] = 0.0
    link._ipv4_until = 0.0
    try:
        with replaced(tts, EDGE_HEDGE_AFTER=0.05), replaced(link, stream=stalled_stream), replaced(eng, _race_stream=fast_fresh):
            got = []
            eng._synth_edge_hedged(link, "Halo Tuan.", got.append, first_timeout=7.5, timeout=3.0)
            assert got == [b"mp3_ok"]
            assert link._ipv4_until > time.time() + 3600 and tts._ipv6_dead_until["at"] > time.time() + 3600
    finally:
        rel.set()
        tts._ipv6_dead_until["at"] = saved_dead
        import asyncio
        asyncio.run_coroutine_threadsafe(link._close(), link.loop).result(2)

    # 5. Closing "Semua 2 jendela Libreoffice-writer" never claims "Semua jendela aplikasi sudah tertutup"
    for _ in range(20):
        spoken = persona.speak("Semua 2 jendela Libreoffice-writer sudah ditutup, Tuan.")
        assert "semua jendela aplikasi" not in spoken.lower() and "semua aplikasi" not in spoken.lower(), spoken

    # 6. "keluar dari full screen" exits fullscreen on an active fullscreen Terminal instead of touching background browser
    dispatched = []
    term_fs = {"hwnd": "0x55", "class": "kitty", "process": "kitty", "title": "~", "fullscreen": 2}
    with replaced(media.ld, active_window=lambda: term_fs, dispatch=lambda k, v: dispatched.append((k, v)) or True):
        out_fs = media._fullscreen_elsewhere()
    assert dispatched == [("fullscreenstate", "0 0")] and "layar penuh" in out_fs.lower(), (dispatched, out_fs)

    # 7. "setelan layar 10%" fast route & bare "45%" contextual follow-up after proactive fan speed announcement
    assert brain._route("setelan layar 10%") == ("set_brightness", {"level": 10})
    with replaced(tts, _last_said={"text": "Tuan, CPU sudah 90 derajat, jadi kipasnya aku naikkan ke 35 persen.", "at": time.time()}), \
         replaced(brain, _last_fast={"tool": "", "kwargs": {}, "at": 0.0}):
        assert brain._expand_follow_up("45%") == "kipas 45 persen"
        assert brain._route(brain._expand_follow_up("10%")) == ("fan_speed", {"percent": 10})


def test_dec7_midday_usage_fixes():
    """Real usage audit from 2026-12-07 05:06 through 11:51 WIB (110 commands)."""
    import experience
    import json
    import llm
    import local_router
    import media
    import monitor
    import pc_control
    import screen_context
    import system_control as sc
    import watchers
    import window_manager_linux as wm

    # 1. "sembunyikan music" & "Tampilkan music" control the music window instead of playing a song!
    assert brain._route("sembunyikan music") == ("window_action", {"action": "minimize", "name": "music"})
    assert brain._route("sembunyikan musik") == ("window_action", {"action": "minimize", "name": "musik"})
    yt_win = {"hwnd": "0x88", "title": "YouTube Music — Google Chrome", "pid": 8888, "process": "chrome",
              "class": "DigidawPlayer", "workspace": "special:minimized"}
    focused = []
    with replaced(wm, _windows=lambda: [yt_win]), \
         replaced(wm.ld, focus=lambda h: focused.append(h) or yt_win.update(workspace="1") or True):
        assert brain._route("Tampilkan music") == ("focus_window", {"name": "music"})
        res_show = wm.focus_window("music")
    assert focused == ["0x88"] and "Beralih ke" in res_show, (focused, res_show)
    # "tampilkan ruang kerja" still routes to list_workspace_sessions (not stolen by bare tampilkan)
    assert brain._route("tampilkan ruang kerja")[0] == "list_workspace_sessions"

    # 2. "Hud ke WordPress 3" & "musik ke workspace 2" move HUD / music instead of switch_workspace!
    assert brain._route("Hud ke WordPress 3") == ("move_to_workspace", {"workspace": "3", "follow": False, "name": "hud"})
    assert brain._route("musik ke workspace 2") == ("move_to_workspace", {"workspace": "2", "follow": False, "name": "musik"})

    # 3. "buka situs yang paling atas" right after Google search -> open_first_result()
    with replaced(sc, searched_lately=lambda: True):
        assert brain._route("buka situs yang paling atas") == ("open_first_result", {})
        assert brain._route("situs yang paling atas") == ("open_first_result", {})

    # 4. Lo-Fi STT mishearings ("musik santai Luffy", "musik lovy") -> lofi, while One Piece Luffy stays untouched!
    assert brain._route("putar musik santai Luffy") == ("play_youtube", {"query": "musik santai lofi", "mix": False})
    assert brain._route("putar musik lovy") == ("play_youtube", {"query": "musik lofi", "mix": False})
    assert brain._route("putar lagu one piece luffy") == ("play_youtube", {"query": "one piece luffy", "mix": False})

    # 5. "makna lagu ini" routes directly, reads LIVE track from media.snapshot(), and NEVER caches in experience.json!
    assert brain._route("makna lagu ini")[0] == "summarize_current_page"
    assert brain._route("makna lagu")[0] == "summarize_current_page"
    prompts = []
    with replaced(media, snapshot=lambda: {"title": "Simalakama", "artist": "Vita Alvia", "playing": True}), \
         replaced(llm, generate=lambda prompt, **kw: prompts.append(prompt) or "Lagu ini tentang dilema serba salah."):
        ans = screen_context.summarize_current_page("Jelaskan makna lagu yang sedang diputar ini.")
    assert "dilema" in ans and prompts and "Simalakama" in prompts[0] and "Vita Alvia" in prompts[0], (ans, prompts)
    with tempfile.TemporaryDirectory() as td:
        ef = Path(td) / "exp.json"
        ef.write_text(json.dumps([
            {"text": "makna lagu ini", "tool": "summarize_current_page", "args": {"question": "Hannah Montana"}, "seen": 2},
            {"text": "cek ram", "tool": "get_ram", "args": {}, "seen": 2},
        ]), encoding="utf-8")
        with replaced(experience, FILE=ef, _items=None):
            experience.note("makna lagu ini", "summarize_current_page", {"question": "stale"})
            experience.note("apa ini di layar", "analyze_screen", {"question": "stale"})
            loaded = experience._load()
            assert [x["tool"] for x in loaded] == ["get_ram"], loaded

    # 6. Bluetooth STT alias ("trail" -> "realme") + "Aktifkan bluetooth trail" -> connect
    assert brain._route("Aktifkan bluetooth trail") == ("bluetooth", {"action": "connect", "device": "trail"})
    bt_calls = []

    def fake_bt_out(cmd, timeout=5):
        if cmd[:2] == ["bluetoothctl", "devices"]:
            return "Device 11:22:33:44:55:66 realme Buds Air8\nDevice AA:BB:CC:DD:EE:FF Sony WH"
        if cmd[:2] == ["bluetoothctl", "info"]:
            return "Connected: yes" if bt_calls and bt_calls[-1][1] == "connect" else "Connected: no"
        return ""

    def fake_bt_run(cmd, timeout=7):
        bt_calls.append(cmd)
        return type("R", (), {"returncode": 0})()

    with replaced(pc_control.ld, out=fake_bt_out, run=fake_bt_run):
        res_bt = pc_control.bluetooth("connect", "trail")
    assert "realme Buds Air8" in res_bt and "tersambung" in res_bt, res_bt

    # 7. Duplicate proactive Bluetooth "tersambung" suppressed right after explicit pc_control.bluetooth() command
    st = {"initialized": True, "sink": "", "last_offer": 0.0}
    announced = []
    with replaced(pc_control, _bt_command_at=time.time()):
        fired_right_after = monitor.check_bluetooth_trigger(
            lambda msg, *a, **kw: announced.append(msg) or True,
            current_bt=("bluez_output.11_22", "realme Buds Air8"),
            state=st,
        )
    assert not fired_right_after and not announced and st["sink"] == "bluez_output.11_22", (fired_right_after, st)

    # 8. "Ingatkan mengecas laptop saat baterai 30%" -> instant watchers.parse() ("baterai", "", "<30")
    assert watchers.parse("Ingatkan mengecas laptop saat baterai 30%") == ("baterai", "", "<30")
    assert watchers.parse("Ingatkan cabut charger saat baterai 80%") == ("baterai", "", ">80")
    assert watchers.parse("kabari aku kalau baterainya penuh") == ("baterai", "", "penuh")

    # 9. Bare 1-word KNOW ("kode") asks back instead of escalating to Gemini with desktop tools
    assert local_router.settle(local_router.KNOW, "kode", online=True, asked=False) == local_router.ASK
    assert local_router.settle(local_router.KNOW, "kode", online=True, asked=True) == local_router.KNOW


def test_dec9_usage_fixes():
    """Dec 7-9 real usage log fixes:
    1. 'ketik enter' / 'aku kan enter' press Enter (without breaking 'ketik enter your password').
    2. STT fast routes: 'buka UD', 'crown layar 30', 'reboot system', 'lampu udah mode santai'.
    3. 'hapus agenda tanggal 7' on a later day of the same month finds and deletes that month's event.
    4. 'Buka folder di works PS4' normalizes bare 'folder' -> 'file manager' in open_on_workspace.
    5. Chat file-download toasts ('Download complete' from Whatsie) are excluded from messages & daily recap.
    6. Morning report keeps unambiguous tech headlines (Google/iPhone/AMD) under topic='teknologi'.
    7. TTS hedge timeout tightened safely within stability invariants.
    """
    import datetime
    import agenda
    import brain
    import daily
    import morning_report
    import notifications
    import pc_control
    import test_router
    import tts
    test_router.setup_module()

    # 1. Bare key presses vs normal typing (all typed voice text must be lowercase, punctuation preserved)
    assert brain._route("ketik enter") == ("press_keys", {"keys": "enter"})
    assert brain._route("aku kan enter") == ("press_keys", {"keys": "enter"})
    assert brain._route("ketik halo dunia") == ("type_text", {"text": "halo dunia", "press_enter": False})
    assert brain._route("Ketik Adam") == ("type_text", {"text": "adam", "press_enter": False})
    assert brain._route("Ketik Adam@Gmail.com lalu enter") == ("type_text", {"text": "adam@gmail.com", "press_enter": True})
    assert brain._route("ketikin Halo Dunia") == ("type_text", {"text": "halo dunia", "press_enter": False})
    assert brain._route("ketik enter your password") == ("type_text", {"text": "enter your password", "press_enter": False})
    # Even if called directly by AI/dictation with capitals, system_control.type_text types all lowercase
    import system_control as sc_type
    pasted = []
    with replaced(sc_type.ld, clipboard_get=lambda: "", clipboard_image=lambda: b"",
                  clipboard_set=lambda s: pasted.append(s), send_keys=lambda k: True):
        sc_type.type_text("Adam Pratama")
    assert pasted == ["adam pratama"], pasted

    # 2. Spoken STT fast-route misses
    assert brain._route("buka UD") == ("show_hud", {})
    assert brain._route("crown layar 30") == ("set_brightness", {"level": 30})
    assert brain._route("reboot system") == ("restart_pc", {})
    assert brain._route("lampu udah mode santai") == ("lamp_scene", {"scene": "santai", "name": "lampu"})

    # 3. agenda.delete_event("tanggal <past-day>") finds existing event in current/previous month
    today = datetime.date.today()
    past_day = today - datetime.timedelta(days=1)
    fake_events = [{"id": "e1", "title": "Rapat Kemarin", "date": past_day.isoformat(), "time": "10:00"}]
    with replaced(agenda, _events=fake_events, _ensure_loaded=lambda: None, _save=lambda: None, _sync_google=lambda: None):
        out = agenda.delete_event(f"tanggal {past_day.day}")
    assert "Rapat Kemarin" in out and "dihapus" in out and fake_events == [], (out, fake_events)

    fake_events2 = [{"id": "e2", "title": "Tugas Kemarin", "date": past_day.isoformat(), "time": ""}]
    with replaced(agenda, _events=fake_events2, _ensure_loaded=lambda: None, _save=lambda: None, _sync_google=lambda: None):
        out2 = agenda.delete_event("kemarin")
    assert "Tugas Kemarin" in out2 and fake_events2 == [], (out2, fake_events2)

    # 4. open_on_workspace("folder", "4") maps bare "folder" -> "file manager" (never site_finder)
    import resolver
    import site_finder
    import system_control as sc
    import window_manager as wm
    opened = []
    with (
        replaced(pc_control.ld, switch_workspace=lambda w: None, opening_quietly=lambda: True),
        replaced(sc, _match_key=lambda n, d: None, open_app_or_web=lambda n: opened.append(n) or f"Membuka {n}"),
        replaced(site_finder, is_address=lambda n: False, find=lambda n: (_ for _ in ()).throw(AssertionError("site_finder should not run for folder"))),
        replaced(resolver, resolve=lambda n, *a, **kw: ("sure", n) if n == "file manager" else ("no", "")),
        replaced(pc_control, place_on_workspace=lambda *a, **kw: None),
        replaced(wm, find_app=lambda n: None),
    ):
        pc_control.open_on_workspace("folder", "4")
    assert opened == ["file manager"], opened

    # 5. Chat download-status toast ('Download complete') filtered from notifications & daily recap
    assert notifications._own_status("Whatsie", "Download complete", "WhatsApp Image.jpeg") is True
    assert notifications._own_status("Whatsie", "Budi", "Download complete ya filenya") is False
    now_ts = time.time()
    fake_items = [
        {"app": "Whatsie", "summary": "Download complete", "body": "img.jpg", "at": now_ts, "read": False},
        {"app": "Whatsie", "summary": "Download complete", "body": "img2.jpg", "at": now_ts, "read": False},
        {"app": "Whatsie", "summary": "Rina", "body": "Halo bro", "at": now_ts, "read": False},
    ]
    with replaced(notifications, _fresh=lambda: fake_items):
        recap = daily._messages_today()
    assert "Rina" in recap and "Download complete" not in recap and "satu pesan" in recap, recap

    # 6. Morning report keeps unambiguous tech stories even if local LLM topic-check returns False
    tech_items = [
        {"title": "Google Meluncurkan Nano Banana 3 dengan Fitur Pengeditan Gambar", "link": "https://a"},
        {"title": "iPhone 20 Pro Dibingkai Titanium dengan Chip Baru", "link": "https://b"},
        {"title": "Perhutani Mojokerto dan Polsek Mantup Perkuat Sinergi", "link": "https://c"},
    ]
    with replaced(morning_report, _on_topic=lambda title, topic: False):
        picked = morning_report._choose([], {"teknologi": list(tech_items)}, total=3)
    titles = [p["title"] for p in picked]
    assert len(titles) == 2 and any("Google" in t for t in titles) and any("iPhone" in t for t in titles), titles

    # 7. Tightened TTS hedge stays within stability invariants
    assert 3.0 <= tts.EDGE_HEDGE_AFTER <= 3.5 and tts.EDGE_HEDGE_AFTER < tts.EDGE_FIRST_AUDIO_DEADLINE / 2


def test_dec14_usage_and_system_fixes():
    """Dec 14 usage & system audit fixes:
    1. 'tutup semua aplikasi di Word PS1' / 'langsung tutup semua aplikasi di workspace 1' close only that workspace.
    2. 'semua aplikasi di Wars PS1' normalizes Wars PS1 -> workspace 1 and lists only that workspace locally.
    3. 'tanggal 20 hari apa' / 'hari apa tanggal 1 januari 2027' / '17 agustus 1945 hari apa' compute exact weekdays.
    4. Trailing dangling conjunction ('Matikan mode gesture dan', 'lampu mode santai dan') still hits fast routes safely.
    5. Chrome HUD subpages ('chrome-127.0.0.1__gesture-digidaw') are detected as Digidaw in _is_digidaw & daily.py.
    6. gesture_mouse._reclaim_memory() runs cleanly on stop.
    7. experience.py blocks verbless sleep/leave learning ('saya ingin' -> go_to_sleep) and empty required-arg replay.
    """
    import datetime
    import json
    import brain
    import daily
    import experience
    import gesture_mouse
    import safety
    import system_control as sc
    import test_router
    import window_manager_linux as wm
    test_router.setup_module()

    # 1 & 2. Workspace close-all, workspace list, and STT 'Wars PS1' normalization
    assert brain._route("tutup semua aplikasi di Word PS1") == ("close_all_apps", {"workspace": "1"})
    assert brain._route("langsung tutup semua aplikasi di workspace 1") == ("close_all_apps", {"workspace": "1", "immediate": True})
    assert brain._route("tutup semua aplikasi di Wars PS2 langsung") == ("close_all_apps", {"workspace": "2", "immediate": True})
    assert brain._route("semua aplikasi di Wars PS1") == ("list_windows", {"workspace": "1"})
    assert brain._route("aplikasi apa saja di workspace 3") == ("list_windows", {"workspace": "3"})
    assert brain._route("tutup semua aplikasi") == ("close_all_apps", {})

    fake_wins = [
        {"hwnd": "0x1", "title": "WhatsApp — Whatsie", "pid": 1001, "process": "whatsie", "class": "com.ktechpit.whatsie", "workspace": "1"},
        {"hwnd": "0x2", "title": "terminal", "pid": 1002, "process": "kitty", "class": "kitty", "workspace": "1"},
        {"hwnd": "0x3", "title": "Mozilla Firefox", "pid": 1003, "process": "firefox", "class": "firefox", "workspace": "2"},
        {"hwnd": "0x4", "title": "Menu Perintah Gestur Digidaw", "pid": 1004, "process": "chrome", "class": "chrome-127.0.0.1__gesture-digidaw", "workspace": "1"},
    ]
    closed_hwnds = []
    with replaced(wm, _windows=lambda: [w for w in fake_wins if w["hwnd"] not in closed_hwnds]), \
         replaced(wm.ld, close=lambda h: closed_hwnds.append(h) or True), \
         replaced(wm.time, sleep=lambda s: None):
        # Digidaw subpage is excluded from closable_windows and list_windows
        assert [w["hwnd"] for w in wm.closable_windows(workspace="1")] == ["0x1", "0x2"]
        listed = wm.list_windows(workspace="1")
        assert "workspace 1" in listed and "WhatsApp" in listed and "Terminal" in listed and "Firefox" not in listed, listed
        # Closing workspace 1 immediately closes only 0x1 and 0x2, leaving Firefox (ws 2) and Gesture menu (Digidaw)
        res = sc.close_all_apps(immediate=True, workspace="1")
        assert closed_hwnds == ["0x1", "0x2"] and "workspace 1" in res, (closed_hwnds, res)

    # Defensive delegation if close_application ever receives "semua aplikasi di workspace 2"
    safety.cancel()
    with replaced(wm, _windows=lambda: [fake_wins[2]]):
        res_guard = sc.close_application("semua aplikasi di workspace 2")
        assert "workspace 2" in res_guard and "Firefox" in res_guard, res_guard
    safety.cancel()

    # 3. Specific date weekday lookup
    assert brain._route("tanggal 20 hari apa") == ("get_date", {"when": "tanggal 20"})
    assert brain._route("tanggal 25 desember hari apa") == ("get_date", {"when": "tanggal 25 desember"})
    assert brain._route("hari apa tanggal 1 januari 2027") == ("get_date", {"when": "tanggal 1 januari 2027"})
    assert brain._route("17 agustus 1945 hari apa") == ("get_date", {"when": "17 agustus 1945"})
    assert brain._route("hari ini tanggal berapa") == ("get_date", {})

    assert "Jumat" in sc.get_date("17 agustus 1945") and "1945" in sc.get_date("17 agustus 1945")
    assert "Jumat" in sc.get_date("tanggal 1 januari 2027")
    ans_20 = sc.get_date("tanggal 20")
    assert "Tanggal 20 " in ans_20 and "jatuh pada hari " in ans_20 or "itu hari ini" in ans_20, ans_20

    # 4. Trailing dangling conjunction fallback (only >=2-word prefix, never bare 1-word routes like 'pindah'/'jam')
    assert brain._route("Matikan mode gesture dan") == ("gesture_mode", {"on": False})
    assert brain._route("lampu mode santai dan") == ("lamp_scene", {"scene": "santai", "name": "lampu"})
    assert brain._route("pindah dan") is None
    assert brain._route("jam dan") is None
    assert brain._route("ketik halo dan") == ("type_text", {"text": "halo dan", "press_enter": False})

    # 5. Digidaw Chrome HUD subpage recognition in _is_digidaw & daily.py
    for cls in (
        "chrome-127.0.0.1__gesture-digidaw",
        "chrome-127.0.0.1__agenda-digidaw",
        "chrome-127.0.0.1__commands-digidaw",
        "chrome-127.0.0.1__keyboard-digidaw",
        "chrome-127.0.0.1__notes-digidaw",
    ):
        w = {"pid": 999999, "title": "Pengaturan Digidaw", "class": cls, "process": "chrome"}
        assert wm._is_digidaw(w) is True, cls
        assert daily.app_name(w) == "Digidaw", cls
    # Unrelated editor window working on digidaw repo is NOT marked as Digidaw HUD
    code_w = {"pid": 999999, "title": "routes.py — digidaw — VS Code", "class": "code", "process": "code"}
    assert wm._is_digidaw(code_w) is False
    merged = daily._clean_app_totals({"Digidaw": 600, "1__gesture-digidaw": 300, "1__agenda-digidaw": 120, "Firefox": 900})
    assert merged == {"Digidaw": 1020, "Firefox": 900}, merged

    # 6. Gesture memory reclamation helper runs cleanly
    assert isinstance(gesture_mouse._reclaim_memory(), bool)

    # 7. Experience safety guards: block bare 'saya ingin' -> go_to_sleep and empty required-arg fast_route
    with tempfile.TemporaryDirectory() as td:
        ef = Path(td) / "exp.json"
        ef.write_text(json.dumps([
            {"text": "30 detik", "tool": "media_control", "args": {}, "seen": 2},
            {"text": "cek pemakaian memori", "tool": "get_ram", "args": {}, "seen": 2},
        ]), encoding="utf-8")
        with replaced(experience, FILE=ef, _items=None, _under_test=lambda: False):
            assert experience.note_correction("saya ingin", "saya ingin tidur", "go_to_sleep", {}) is False
            assert experience.note_correction("kabarnya jika sudah selesai", "kabari jika update sudah selesai", "watch_for", {}) is True
            assert experience.fast_route("30 detik") is None
            assert experience.fast_route("kabarnya jika sudah selesai") is None
            assert experience.fast_route("cek pemakaian memori") == ("get_ram", {})

    # 8. Compound open-and-type commands ("Buka terminal dan ketik DG [dan enter]") run both steps in order
    ran_steps = []
    with replaced(brain, _run_steps=lambda steps: ran_steps.append(list(steps)) or "ok"):
        assert brain._compound("Buka terminal dan ketik DG") == "ok"
        assert brain._compound("Buka terminal dan ketik DG dan enter") == "ok"
    assert ran_steps[0] == [("open_application", {"name": "terminal"}), ("type_text", {"text": "dg", "press_enter": False})], ran_steps[0]
    assert ran_steps[1] == [("open_application", {"name": "terminal"}), ("type_text", {"text": "dg", "press_enter": True})], ran_steps[1]

    # 9. Bare "lampu keyboard" / "rgb keyboard" asks keyboard-specific prompt and resolves follow-ups cleanly
    import core
    assert core.DigidawCore._kb_lamp_unfinished("lampu keyboard") is True
    assert core.DigidawCore._kb_lamp_unfinished("rgb keyboard") is True
    assert core.DigidawCore._lamp_unfinished("lampu keyboard") is False
    c = core.DigidawCore(voice_enabled=False)
    said_kb = []
    routed_kb = []
    c._pc_speaks = lambda source: False
    c._say_back = lambda text, source, reply, follow=True: said_kb.append(reply)
    c._run_with_deadline = lambda text: (routed_kb.append(text) or "ok", False)
    c._handle("lampu keyboard", "text")
    assert c._pending_kb_lamp > 0 and c._pending_lamp == 0.0 and said_kb and "keyboard" in said_kb[-1].lower(), (c._pending_kb_lamp, said_kb)
    c._handle("matikan", "text")
    c._pending_kb_lamp = time.time()
    c._handle("buka menu", "text")
    c._pending_kb_lamp = time.time()
    c._handle("merah", "text")
    assert routed_kb == ["matikan lampu keyboard", "buka menu keyboard", "lampu keyboard merah"], routed_kb


def test_dec15_health_and_voice_hearing_fixes():
    """Dec 15 self-health & voice-reception fixes:
    1. everyday._usage() & monitor._top_process() never raise KeyError('cmdline') if another thread mutates psutil p.info during sleep.
    2. pc_control.ensure_mic_level() auto-restores mic dragged below 55% (e.g. Chromium WebRTC AGC 39% -> 80%), while respecting calls, mute, and user-chosen volume.
    3. stt.normalize_quiet_audio() amplifies quiet speech safely without clipping and leaves silence/normal speech untouched.
    4. stt._recognize_smart() never poisons name_spotter negative samples or unconfirms a CAM++ owner-verified short fast_wake.
    5. self_health caps repeated proactive alerts for unresolved tool.* incidents and heals low mic via _heal_stt().
    """
    import audioop
    import struct
    from types import SimpleNamespace
    import diag
    import everyday
    import local_stt
    import monitor
    import name_spotter
    import pc_control
    import presence
    import self_health
    import speech_recognition as sr
    import stt
    import voiceprint

    # 1. Concurrent psutil process.info overwrite during sleep() never triggers KeyError: 'cmdline'
    class _FakeProc:
        def __init__(self, pid, name, cmdline):
            self.pid = pid
            self.info = {"name": name, "cmdline": cmdline}
        def cpu_percent(self, _): return 12.0
        def memory_info(self): return SimpleNamespace(rss=200 * 1024 * 1024)
        def memory_full_info(self): return SimpleNamespace(uss=180 * 1024 * 1024)
        def username(self): return "adam"

    fake_procs = [_FakeProc(5001, "firefox", ["firefox"]), _FakeProc(5002, "python", ["python", "main.py", "digidaw"])]

    def _mutate_during_sleep(_s):
        # Simulate monitor.py calling psutil.process_iter(["name", "memory_info"]) on another thread
        for p in fake_procs:
            p.info = {"name": p.info["name"], "memory_info": p.memory_info()}

    with replaced(everyday.psutil, process_iter=lambda attrs=None: list(fake_procs)), \
         replaced(everyday.time, sleep=_mutate_during_sleep):
        res = everyday._usage(seconds=0.01)
    assert {a["name"] for a in res} == {"Firefox", "Digidaw"}, res

    with replaced(monitor.psutil, process_iter=lambda attrs=None: list(fake_procs)), \
         replaced(monitor.time, sleep=lambda _s: [setattr(p, "info", {}) for p in fake_procs]):
        assert monitor._top_process("cpu") in ("firefox", "python")

    # 2. Auto mic volume recovery from WebRTC AGC drop (39% -> 80%), respecting active calls, mute, and explicit user setting
    set_calls = []
    orig_user_mic = pc_control._user_mic_volume
    orig_driver = os.environ.get("SDL_AUDIODRIVER")
    try:
        os.environ["SDL_AUDIODRIVER"] = "pipewire"
        pc_control._user_mic_volume = None
        with replaced(pc_control, get_mic_status=lambda: (39, False), set_mic_volume=lambda pct: set_calls.append(pct) or True), \
             replaced(presence, in_call=lambda: ""):
            ok, old = pc_control.ensure_mic_level()
            assert ok is True and old == 39 and set_calls == [80], (ok, old, set_calls)
        # Never override during an active voice call
        set_calls.clear()
        with replaced(pc_control, get_mic_status=lambda: (39, False), set_mic_volume=lambda pct: set_calls.append(pct) or True), \
             replaced(presence, in_call=lambda: "Chromium input"):
            ok_call, _ = pc_control.ensure_mic_level()
            assert ok_call is False and set_calls == []
        # Never override if user explicitly set mic volume to 35% via Digidaw
        pc_control._user_mic_volume = 35
        with replaced(pc_control, get_mic_status=lambda: (35, False), set_mic_volume=lambda pct: set_calls.append(pct) or True), \
             replaced(presence, in_call=lambda: ""):
            ok_user, _ = pc_control.ensure_mic_level()
            assert ok_user is False and set_calls == []
    finally:
        pc_control._user_mic_volume = orig_user_mic
        if orig_driver is None:
            os.environ.pop("SDL_AUDIODRIVER", None)
        else:
            os.environ["SDL_AUDIODRIVER"] = orig_driver

    # 3. Soft quiet-audio normalization amplifies quiet speech without clipping, leaves silence/normal untouched
    quiet_pcm = struct.pack("<" + "h" * 1600, *([300, -300] * 800))
    quiet_audio = sr.AudioData(quiet_pcm, 16000, 2)
    boosted = stt.normalize_quiet_audio(quiet_audio)
    assert audioop.rms(boosted.frame_data, 2) >= 1000 and audioop.max(boosted.frame_data, 2) <= 22000

    loud_pcm = struct.pack("<" + "h" * 1600, *([4000, -4000] * 800))
    loud_audio = sr.AudioData(loud_pcm, 16000, 2)
    assert stt.normalize_quiet_audio(loud_audio).frame_data == loud_pcm

    silent_pcm = struct.pack("<" + "h" * 1600, *([5, -5] * 800))
    silent_audio = sr.AudioData(silent_pcm, 16000, 2)
    assert stt.normalize_quiet_audio(silent_audio).frame_data == silent_pcm

    # 4. Owner-confirmed fast_wake does not poison live_adapt negative samples or trigger undo on short mishearing
    engine = stt.stt_engine
    neg_recorded = []
    undone = []
    with replaced(local_stt, available=lambda size=None: True), \
         replaced(name_spotter.spotter, sure=lambda s: s >= 0.9), \
         replaced(name_spotter, record_live_sample=lambda pcm, positive=False: neg_recorded.append(positive) or True), \
         replaced(voiceprint, not_mine=lambda s: s is not None and s < 0.35), \
         replaced(engine, voice_of=lambda s, e, wait=0.15: (0.62, None),
                  _recognize=lambda audio: "tiga", online=True,
                  on_wake_hint=lambda text: True,
                  on_wake_unconfirmed=lambda: undone.append(1)), \
         replaced(config, STT_PRIVACY_MODE=True):
        engine._recognize_smart(quiet_audio, 0.90, spot=0.98, own=0.02, started=10.0, ended=10.90)
    assert undone == [] and False not in neg_recorded, (undone, neg_recorded)

    # 5. self_health caps repeated proactive alerts for the same tool.* incident to MAX_TOOL_ALERTS_PER_SESSION
    import safety
    diag.reset_for_tests()
    self_health.reset_for_tests()
    safety.cancel()
    try:
        diag.record("tool.heavy_apps", "Fitur heavy_apps gagal 2 kali beruntun", severity="warning")
        spoken = []
        with replaced(self_health, _PROBES=(), _can_speak_proactively=lambda: True, WARN_COOLDOWN_SEC=0.0):
            for _ in range(5):
                safety.cancel()
                spoken += self_health.check_and_notify(lambda msg, *a, **k: True, allow_heal=False)
        assert len(spoken) == self_health.MAX_TOOL_ALERTS_PER_SESSION, spoken
    finally:
        safety.cancel()
        diag.reset_for_tests()
        self_health.reset_for_tests()

    # 6. Bare ambiguous percentage ("+ 5%", "10%") without recent context asks target instead of guessing brightness
    import core
    import persona
    import tts
    c = core.DigidawCore(voice_enabled=False)
    c._pc_speaks = lambda source: False
    asked_pct = []
    routed_pct = []
    c._say_back = lambda text, source, reply, follow=True: asked_pct.append(reply)
    c._run_with_deadline = lambda text: (routed_pct.append(text) or "ok", False)
    with replaced(brain, _last_fast={"tool": "", "kwargs": {}, "at": 0.0}), \
         replaced(tts, _last_said={"text": "", "at": 0.0}):
        c._handle("+ 5%", "text")
        assert c._pending_percent and c._pending_percent[0] == 5 and asked_pct and "kipas" in asked_pct[-1].lower(), (c._pending_percent, asked_pct)
        c._handle("kipas", "text")
        c._handle("10%", "text")
        c._handle("layar", "text")
    assert routed_pct == ["kipas 5 persen", "kecerahan layar 10 persen"], routed_pct

    # 7. EdgeLink refreshes sessions idle > STALE_SESSION_SECONDS & warm_phrases covers frequent daily replies
    import asyncio
    link = tts.EdgeLink()
    try:
        closed_old = []

        class _FakeSession:
            closed = False
            async def close(self):
                self.closed = True
                closed_old.append(1)

        link.session = _FakeSession()
        link.session_family = 0
        link.last_used = time.time() - (tts.EdgeLink.STALE_SESSION_SECONDS + 10.0)
        asyncio.run_coroutine_threadsafe(link._ensure_session(0), link.loop).result(5)
        assert closed_old == [1] and link.session is not None and not link.session.closed
    finally:
        asyncio.run_coroutine_threadsafe(link._close(), link.loop).result(5)
    warm = persona.warm_phrases()
    assert any("kipas diatur ke 5 persen" in w.lower() for w in warm)

    # 8. name_spotter rejects faint low-RMS clips & stt holds spotter-only early chime under moderate speaker bleed
    with tempfile.TemporaryDirectory() as td:
        af = Path(td) / "adapt.npz"
        with replaced(name_spotter, ADAPT_FILE=af):
            faint = struct.pack("<" + "h" * 8000, *([100, -100] * 4000))
            clear = struct.pack("<" + "h" * 8000, *([1200, -1200] * 4000))
            assert name_spotter.record_live_sample(faint, positive=False) is False
            assert name_spotter.record_live_sample(clear, positive=True) is True

    chimes_bleed = []
    with replaced(local_stt, available=lambda size=None: True, transcribe=lambda *a, **k: "selamat sore"), \
         replaced(name_spotter.spotter, sure=lambda s: s >= 0.9), \
         replaced(voiceprint, not_mine=lambda s: False), \
         replaced(engine, voice_of=lambda s, e, wait=0.15: (0.38, None),
                  _recognize=lambda audio: "selamat sore", online=True,
                  on_wake_hint=lambda text: chimes_bleed.append(text) or True,
                  on_wake_unconfirmed=lambda: None), \
         replaced(config, STT_PRIVACY_MODE=True):
        engine._recognize_smart(quiet_audio, 1.0, spot=0.95, own=0.35, started=30.0, ended=31.0)
    assert chimes_bleed == [], f"Spotter-only moderate speaker bleed should not early-chime: {chimes_bleed}"


def test_dec16_alarm_100_percent_and_hyprcontrol_settings():
    """Dec 16 user preferences:
    1. Alarm sound always rings at 100% volume immediately (independent of current volume/mute) and restores previous volume/mute afterwards.
    2. 'buka pengaturan' opens ~/Project/hyprland (HyprControl v3.0) with system Python, supports tab switching & closing,
       and does not break dedicated Digidaw sub-settings routes.
    """
    import alarms
    import brain
    import config
    import linux_desktop as ld
    import resolver
    import system_control as sc
    import test_router
    import window_manager_linux as wm
    from unittest.mock import patch
    test_router.setup_module()

    # 1. Alarm volume defaults, toggleable ALARM_FULL_VOLUME setting, & full ring->restore cycle
    import settings
    assert config.ALARM_FULL_VOLUME is True
    assert config.ALARM_RISE_SECONDS == 0
    schema_keys = {f["key"]: f for f in settings.schema()}
    assert "ALARM_FULL_VOLUME" in schema_keys and schema_keys["ALARM_FULL_VOLUME"]["section"] == "Alarm"
    assert schema_keys["ALARM_FULL_VOLUME"]["type"] == "bool"

    vol_ops = []

    class DummyLoop:
        def __init__(self, path, fallback=None):
            vol_ops.append(("loop_start", path))

        def stop(self):
            vol_ops.append(("loop_stop", None))

    with replaced(alarms.ld, get_volume=lambda: (25, True),
                  set_volume=lambda v: vol_ops.append(("vol", v)) or True,
                  set_mute=lambda m: vol_ops.append(("mute", m)) or True,
                  LoopingSound=DummyLoop, dispatch=lambda *a: True), \
         replaced(alarms, _say=lambda *a, **k: None), \
         replaced(config, ALARM_SHOW_HUD=False, ALARM_RISE_SECONDS=0, ALARM_FULL_VOLUME=True):
        item = {"id": "t100", "kind": "alarm", "label": "Bangun", "time": "06:00", "test": True}
        t = threading.Thread(target=alarms._ring, args=(item, ""), daemon=True)
        t.start()
        for _ in range(40):
            if any(op[0] == "loop_start" for op in vol_ops):
                break
            time.sleep(0.02)
        alarms.stop_alarm()
        t.join(timeout=2.0)

    # Raised to 100% before/at loop_start, then restored back to 25% + muted on stop
    loop_idx = next(i for i, op in enumerate(vol_ops) if op[0] == "loop_start")
    assert ("vol", 100) in vol_ops[:loop_idx], vol_ops
    assert ("vol", 25) in vol_ops[loop_idx:] and ("mute", True) in vol_ops[loop_idx:], vol_ops

    # When ALARM_FULL_VOLUME is False, active unmuted volume (e.g. 25%) is NOT altered at all
    vol_ops.clear()
    with replaced(alarms.ld, get_volume=lambda: (25, False),
                  set_volume=lambda v: vol_ops.append(("vol", v)) or True,
                  set_mute=lambda m: vol_ops.append(("mute", m)) or True,
                  LoopingSound=DummyLoop, dispatch=lambda *a: True), \
         replaced(alarms, _say=lambda *a, **k: None), \
         replaced(config, ALARM_SHOW_HUD=False, ALARM_RISE_SECONDS=0, ALARM_FULL_VOLUME=False):
        item2 = {"id": "t25", "kind": "alarm", "label": "Pelan", "time": "06:05", "test": True}
        t2 = threading.Thread(target=alarms._ring, args=(item2, ""), daemon=True)
        t2.start()
        for _ in range(40):
            if any(op[0] == "loop_start" for op in vol_ops):
                break
            time.sleep(0.02)
        alarms.stop_alarm()
        t2.join(timeout=2.0)
    assert not any(op[0] == "vol" for op in vol_ops), f"Volume should follow active 25% untouched when ALARM_FULL_VOLUME=False: {vol_ops}"

    # Voice routes for toggling alarm volume mode and opening alarm settings
    assert brain._route("buka pengaturan alarm") == ("sound_settings", {})
    assert brain._route("volume alarm selalu 100 persen") == ("set_alarm_full_volume", {"enabled": True})
    assert brain._route("suara alarm selalu penuh") == ("set_alarm_full_volume", {"enabled": True})
    assert brain._route("volume alarm ikuti volume") == ("set_alarm_full_volume", {"enabled": False})
    assert brain._route("volume alarm sesuai volume laptop") == ("set_alarm_full_volume", {"enabled": False})
    assert brain._route("matikan volume alarm penuh") == ("set_alarm_full_volume", {"enabled": False})

    with tempfile.TemporaryDirectory() as tmp:
        with replaced(config, SETTINGS_FILE=Path(tmp) / "settings.json", ALARM_FULL_VOLUME=True):
            msg_off = alarms.set_alarm_full_volume(False)
            assert config.ALARM_FULL_VOLUME is False and "mengikuti volume" in msg_off
            msg_on = alarms.set_alarm_full_volume(True)
            assert config.ALARM_FULL_VOLUME is True and "100 persen" in msg_on

    # 2. "buka pengaturan" routes to open_application("pengaturan") -> ~/Project/hyprland/main.py
    resolver._cache["at"] = 0.0
    for phrase in ("buka pengaturan", "buka setelan", "buka settings", "tampilkan pengaturan",
                   "buka pengaturan sistem", "buka pengaturan laptop", "buka hyprcontrol"):
        hit = brain._route(phrase)
        assert hit == ("open_application", {"name": "pengaturan"}), f"{phrase!r} -> {hit!r}"

    assert brain._route("buka pengaturan hyprland") == ("open_application", {"name": "pengaturan hyprland"})
    assert brain._route("buka pengaturan layar") == ("open_application", {"name": "pengaturan layar"})

    # Dedicated Digidaw sub-settings remain intact
    assert brain._route("buka pengaturan keyboard") == ("open_keyboard_settings", {})
    assert brain._route("buka pengaturan gestur") == ("open_gesture_settings", {})
    assert brain._route("buka control panel") == ("open_setup_settings", {"section": "Setup Cepat"})
    assert brain._route("buka pengaturan digidaw") == ("open_setup_settings", {"section": "Setup Cepat"})
    assert brain._route("buka pengaturan suara") == ("open_setup_settings", {"section": "suara"})
    assert brain._route("buka pengaturan ai") == ("open_setup_settings", {"section": "ai"})
    assert brain._route("pengaturan alarm") == ("sound_settings", {})
    assert brain._route("buka pengaturan bluetooth") == ("open_application", {"name": "pengaturan bluetooth"})

    # Launching "pengaturan" invokes system python3 on ~/Project/hyprland/main.py with clean env
    spawned = []

    class FakePopen:
        def __init__(self, argv, cwd=None, **kw):
            spawned.append((list(argv), cwd, dict(kw.get("env") or {})))

    with tempfile.TemporaryDirectory() as tmp:
        fake_dir = Path(tmp) / "hyprland"
        fake_dir.mkdir()
        fake_main = fake_dir / "main.py"
        fake_main.write_text("#!/usr/bin/env python3\n")
        with replaced(sc, HYPRCONTROL_DIR=fake_dir, HYPRCONTROL_MAIN=fake_main,
                      bring_forward=lambda *a, **k: None, _hwnds=lambda: set()), \
             replaced(sc.oscompat, scope_cmd=lambda a, force=False: list(a)), \
             replaced(sc.subprocess, Popen=FakePopen), \
             replaced(wm, _windows=lambda: [], find_app=lambda n: None, find_minimized_app=lambda n: None), \
             patch.dict(os.environ, {"VIRTUAL_ENV": "/tmp/fake_venv", "PYTHONPATH": "/tmp/fake_py"}):
            reply = sc.open_application("pengaturan")
            assert "Membuka pengaturan" in reply, reply
            assert len(spawned) == 1
            argv, cwd, child_env = spawned[0]
            assert argv[-1] == str(fake_main) and "python3" in argv[0], argv
            assert cwd == str(fake_dir)
            assert "VIRTUAL_ENV" not in child_env and "PYTHONPATH" not in child_env

            # Sub-page passes --page hyprland
            spawned.clear()
            sc.open_application("pengaturan hyprland")
            assert spawned and spawned[0][0][-2:] == ["--page", "hyprland"], spawned

        # Closing "pengaturan" cleanly closes com.adam.hyprcontrol window even though its process is python3
        hypr_win = {"hwnd": "0xabc", "title": "HyprControl", "pid": os.getpid(),
                    "process": "python3", "class": "com.adam.hyprcontrol", "workspace": "1"}
        closed = []
        with replaced(wm, _windows=lambda: [hypr_win], _is_digidaw=lambda w: False), \
             replaced(wm.ld, close=lambda h: closed.append(h) or True), \
             replaced(sc, _matching_processes=lambda n: []):
            close_reply = sc.close_application("pengaturan")
        assert closed == ["0xabc"] and "sudah ditutup" in close_reply, (closed, close_reply)


def test_dec17_five_refinements_tts_agents_gesture_hyprcontrol_stt():
    """Verify the 5 Dec 17 telemetry-backed refinements:
    1) Proactive TTS pre-synthesizes before media ducking and never blurts 'Sebentar.'
    2) Agent Monitor per-turn git delta & idle terminal re-announce suppression
    3) Gesture native Hyprland OSD & fullscreen game auto-pause
    4) All 15 HyprControl v3.0 tabs mapped to Indonesian voice commands without breaking keyboard RGB / Digidaw AI settings
    5) Google STT skips redundant 1.5s retry hedge on short/quiet ambient noise while preserving active/voiced retries
    """
    from unittest.mock import patch
    import speech_recognition as sr
    import agent_monitor
    import brain
    import config
    import gesture_mouse as gm
    import settings
    import stt
    import system_control as sc
    import tts
    import window_manager as wm

    # ── 1. Proactive TTS: pre-synthesizes BEFORE before_speak() and suppresses _say_wait_word() ──
    order = []
    with tempfile.TemporaryDirectory() as tmp:
        fake_mp3 = Path(tmp) / "proactive.mp3"
        fake_mp3.write_bytes(b"ID3" + b"\x00" * 512)
        eng = tts.NeuralVoice.__new__(tts.NeuralVoice)
        eng._lock = threading.Lock()
        eng._stop = threading.Event()
        eng._saying_filler = False
        eng._proactive = False
        eng._paused = False
        eng._answer_voice = None
        eng._answer_cut = False
        eng._speak_count = 0
        eng.speaking = False
        eng.saying = ""
        eng.voice_since = 0.0
        eng.last_activity = 0.0
        eng._spoken_at = time.time()
        eng.edge_down_until = 0.0
        eng.before_speak = lambda: order.append("duck")
        eng.after_speak = lambda: order.append("unduck")

        # While _proactive is True, _say_wait_word must never blurt "Sebentar."
        eng._proactive = True
        assert eng._say_wait_word(time.time()) is False

        def fake_synth(text, engines=None, **kw):
            order.append(("synth", text))
            return fake_mp3, True

        def fake_speak_chunks(chunks):
            pre = getattr(eng, "_preloaded_chunks", None)
            order.append(("play", list(chunks), bool(pre and pre[0] and pre[0][0] == fake_mp3)))

        with replaced(config, TTS_ENGINE="edge"), \
             patch.object(eng, "edge_ok", return_value=True), \
             patch.object(eng, "_is_cached", return_value=False), \
             patch.object(eng, "_synthesize", side_effect=fake_synth), \
             patch.object(eng, "_speak_chunks", side_effect=fake_speak_chunks), \
             patch.object(eng, "_prune_cache", lambda force=False: None):
            eng.speak("Ada pesan WhatsApp dari Abang Yopi, Tuan. Mau dengar isinya?", proactive=True)

            # Long interactive (>=150 chars) multi-sentence reply splits complete opening sentence for faster first audio
            long_interactive = (
                "Suhu prosesor saat ini 54 derajat, Tuan. "
                "Kipas berputar sangat tenang di dua ribu putaran per menit dan sisa memori masih sangat lega untuk sesi koding panjang."
            )
            prep_inter = eng._prepare_speak_chunks(long_interactive, proactive=False)
            assert len(prep_inter) == 2 and prep_inter[0].endswith("Tuan."), prep_inter

            # Mid-clause split without period stays smoothly coalesced into 1 natural breath
            mid_clause_long = (
                "Suhu prosesor saat ini lima puluh empat derajat Celcius dengan beban kerja ringan, Tuan. "
                "Kipas berputar tenang di dua ribu putaran per menit dan memori masih lega."
            )
            prep_mid = eng._prepare_speak_chunks(mid_clause_long, proactive=False)
            assert len(prep_mid) == 1, prep_mid

    assert order[0][0] == "synth" and order[1] == "duck" and order[2][0] == "play" and order[2][2] is True, order

    # ── 2. Agent Monitor: per-turn git delta & idle terminal no-diff re-announce suppression ──
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t.local"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
        f1 = repo / "stale.py"
        f2 = repo / "active.py"
        f1.write_text("x = 1\n")
        f2.write_text("y = 1\n")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
        # Pre-existing dirty file BEFORE work turn begins
        f1.write_text("x = 2\n")
        base_snap = agent_monitor._git_dirty_snapshot(str(repo))
        assert "stale.py" in base_snap

        # Turn finishes without touching any file -> delta must be 0 (not stale 1!)
        d0 = agent_monitor.turn_git_summary(str(repo), base_snap)
        assert d0["changed"] == 0, d0

        # Turn edits active.py -> delta must report only active.py (1 file, not 2!)
        f2.write_text("y = 99\n")
        d1 = agent_monitor.turn_git_summary(str(repo), base_snap)
        assert d1["changed"] == 1 and d1["files"] == ["active.py"], d1

        # Heuristic _fire_done suppresses repeat no-diff chatter within IDLE_REANNOUNCE_COOLDOWN when untouched
        saved_sessions = dict(agent_monitor._sessions)
        saved_announce = agent_monitor.ANNOUNCE
        saved_last_ann = agent_monitor._last_announce_at
        try:
            spoken_ag = []
            agent_monitor._sessions.clear()
            agent_monitor._last_announce_at = 0.0
            agent_monitor.ANNOUNCE = lambda text, level="info", **kw: spoken_ag.append(text)
            now_ts = time.time()
            cur_snap = agent_monitor._git_dirty_snapshot(str(repo))
            sess = {
                "key": "9991", "pid": 9991, "slug": "codex", "brand": "Codex",
                "project": "myskrip", "cwd": str(repo), "hwnd": "", "workspace": "4",
                "state": "done", "last_duration": 20.0,
                "last_announced_at": now_ts - 60.0,
                "user_interacted_at": now_ts - 120.0,
                "git_baseline": cur_snap,
            }
            agent_monitor._sessions["9991"] = dict(sess)
            with patch.object(agent_monitor, "_quiet_voice_blocked", return_value=False), \
                 patch("presence.is_away", return_value=False):
                agent_monitor._fire_done(dict(sess))
                assert spoken_ag == [], f"Expected idle repeat chatter to be suppressed: {spoken_ag}"
                # Once user interacted after last_announced_at, completion announces normally!
                sess["user_interacted_at"] = now_ts - 10.0
                agent_monitor._sessions["9991"]["user_interacted_at"] = now_ts - 10.0
                agent_monitor._fire_done(dict(sess))
                assert len(spoken_ag) == 1 and "file berubah" not in spoken_ag[0], spoken_ag
        finally:
            agent_monitor._sessions.clear()
            agent_monitor._sessions.update(saved_sessions)
            agent_monitor.ANNOUNCE = saved_announce
            agent_monitor._last_announce_at = saved_last_ann

    # ── 3. Gesture native OSD & fullscreen game auto-pause ──
    assert "GESTURE_OSD" in settings.FIELD_MAP and "GESTURE_PAUSE_FULLSCREEN" in settings.FIELD_MAP
    with patch.dict(os.environ, {"SDL_AUDIODRIVER": "pipewire"}), \
         replaced(config, GESTURE_PAUSE_FULLSCREEN=True, GESTURE_OSD=True), \
         patch.dict(gm._state, profile_override="auto"):
        assert gm._should_pause_fullscreen({"fullscreen": 2, "profile": "desktop", "win_class": "cs2", "win_title": "Counter-Strike 2"}) is True
        assert gm._should_pause_fullscreen({"fullscreen": 1, "profile": "desktop", "win_class": "kitty", "win_title": "kitty"}) is False
        assert gm._should_pause_fullscreen({"fullscreen": 2, "profile": "browser", "win_class": "firefox", "win_title": "YouTube"}) is False
        assert gm._should_pause_fullscreen({"fullscreen": 2, "profile": "media", "win_class": "mpv", "win_title": "Movie"}) is False
        assert gm._should_pause_fullscreen({"fullscreen": 2, "profile": "desktop", "win_class": "digidaw-hud", "win_title": "Digidaw"}) is False
        hypr_calls = []
        with patch("linux_desktop.hyprland", return_value=True), \
             patch("linux_desktop.run", side_effect=lambda cmd, **kw: hypr_calls.append(list(cmd))):
            gm._osd_until = 0.0
            gm._notify_osd("Workspace 2 → 3", kind="palm_swipe")
        assert hypr_calls and hypr_calls[-1][:2] == ["hyprctl", "notify"] and "Workspace 2 → 3" in hypr_calls[-1][-1], hypr_calls

    # ── 4. All 15 HyprControl v3.0 tabs mapped to Indonesian voice commands ──
    expected_pages = {
        "buka pengaturan monitor sistem": "overview",
        "buka pengaturan kipas": "power",
        "buka pengaturan nitrosense": "nitrosense",
        "buka pengaturan kernel": "kernel",
        "buka pengaturan layar": "display",
        "buka pengaturan hyprland": "hyprland",
        "buka pengaturan wallpaper": "theming",
        "buka hyprcontrol keyboard": "keyboard",
        "buka pengaturan wifi": "ports",
        "buka pengaturan keamanan": "security",
        "buka pengaturan penyimpanan": "storage",
        "buka pengaturan pemeliharaan": "maintenance",
        "buka pengaturan android": "ai_android",
        "buka pengaturan produktivitas": "productivity",
        "buka pengaturan docker": "containers",
    }
    assert len(set(expected_pages.values())) == 15
    with tempfile.TemporaryDirectory() as tmp:
        fake_dir = Path(tmp) / "hyprland"
        fake_dir.mkdir()
        fake_main = fake_dir / "main.py"
        fake_main.write_text("#!/usr/bin/env python3\n")
        launched_pages = []
        with replaced(sc, HYPRCONTROL_DIR=fake_dir, HYPRCONTROL_MAIN=fake_main,
                      _launch_hyprcontrol=lambda page="": launched_pages.append(page) or sc.HYPRCONTROL_CLASS,
                      bring_forward=lambda *a, **k: None, _hwnds=lambda: set()), \
             replaced(wm, _windows=lambda: [], find_app=lambda n: None, find_minimized_app=lambda n: None):
            for phrase, page_id in expected_pages.items():
                route = brain._route(phrase)
                assert route and route[0] == "open_application", (phrase, route)
                launched_pages.clear()
                sc.open_application(route[1]["name"])
                assert launched_pages == [page_id], (phrase, route, launched_pages)

    # Protected Digidaw-specific settings routes remain untouched
    assert brain._route("buka pengaturan keyboard") == ("open_keyboard_settings", {})
    assert brain._route("buka pengaturan ai") == ("open_setup_settings", {"section": "ai"})

    # ── 5. Google STT skips redundant retry hedge on short/quiet ambient noise ──
    quiet_short = sr.AudioData(b"\x08\x00" * 4000, 16000, 2)      # 0.25s very quiet noise (RMS 8)
    quiet_long = sr.AudioData(b"\x10\x00" * 16000, 16000, 2)      # 1.0s low hum (RMS 16 < 180)
    assert stt._worth_hedging_audio(quiet_short, expected=False) is False
    assert stt._worth_hedging_audio(quiet_long, expected=False) is False
    assert stt._worth_hedging_audio(quiet_short, expected=True) is True


def test_dec20_storage_cleanup_full_arch():
    """Verify 'bersihkan penyimpanan' voice routes, read-only audit, safe allow-list/symlink guards,
    AUR + app cache + temp + Trash cleanup, and single-pkexec Pacman/journal cleanup flow."""
    from unittest.mock import patch
    import datetime
    import json
    import brain
    import config
    import safety
    import system_control as sc

    # 1. Instant offline voice routes (all natural Indonesian phrasings)
    route_cases = [
        ("bersihkan penyimpanan", ("system_cleanup", {"scope": "all"})),
        ("bersihkan penyimpanan saya", ("system_cleanup", {"scope": "all"})),
        ("bersihkan penyimpanan dari file temp cache dan bekas update aur", ("system_cleanup", {"scope": "all"})),
        ("bersihkan storage laptop", ("system_cleanup", {"scope": "all"})),
        ("pembersihan sistem", ("system_cleanup", {"scope": "all"})),
        ("bersihkan penyimpanan tanpa password", ("system_cleanup", {"scope": "user"})),
        ("bersihkan cache aur", ("system_cleanup", {"scope": "aur"})),
        ("bersihkan bekas update aur", ("system_cleanup", {"scope": "aur"})),
        ("bersihkan cache yay", ("system_cleanup", {"scope": "aur"})),
        ("bersihkan cache pacman", ("system_cleanup", {"scope": "pacman"})),
        ("bersihkan log sistem", ("system_cleanup", {"scope": "journal"})),
        ("bersihkan cache", ("system_cleanup", {"scope": "cache"})),
        ("cek sampah penyimpanan", ("storage_cleanup_status", {})),
        ("audit penyimpanan", ("storage_cleanup_status", {})),
        ("bersihkan file temp", ("clean_temp_files", {})),
        ("kosongkan tempat sampah", ("empty_recycle_bin", {})),
        ("cek sisa penyimpanan", ("disk_space", {})),
    ]
    for phrase, expected in route_cases:
        got = brain._route(phrase)
        assert got == expected, f"Route mismatch for {phrase!r}: got {got!r}, expected {expected!r}"

    # 2. Isolated sandbox filesystem test: safe caches & AUR deleted, protected caches & symlink targets preserved
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fake_home = root / "home"
        fake_tmp = root / "tmp"
        fake_pac = root / "pacman_pkg"
        fake_jrn = root / "journal"
        outside_secret = root / "secret_dir"
        for d in (
            fake_home / ".cache" / "yay" / "pkg-a",
            fake_home / ".cache" / "paru" / "pkg-b",
            fake_home / ".cache" / "thumbnails",
            fake_home / ".cache" / "mozilla",
            fake_home / ".cache" / "pip",
            fake_home / ".cache" / "digidaw",
            fake_home / ".cache" / "huggingface",
            fake_home / ".cache" / "wasistlos",
            fake_tmp,
            fake_pac,
            fake_jrn,
            outside_secret,
        ):
            d.mkdir(parents=True, exist_ok=True)

        # Cleanable user files
        (fake_home / ".cache" / "yay" / "pkg-a" / "build.tar.zst").write_bytes(b"A" * 2048)
        (fake_home / ".cache" / "paru" / "pkg-b" / "src.tar").write_bytes(b"B" * 1024)
        (fake_home / ".cache" / "thumbnails" / "thumb.png").write_bytes(b"T" * 1500)
        (fake_home / ".cache" / "mozilla" / "cache.bin").write_bytes(b"M" * 4096)
        (fake_home / ".cache" / "pip" / "wheel.whl").write_bytes(b"P" * 1024)

        # Protected caches that MUST NEVER be deleted
        keep_digidaw = fake_home / ".cache" / "digidaw" / "voice.mp3"
        keep_hf = fake_home / ".cache" / "huggingface" / "whisper.bin"
        keep_wa = fake_home / ".cache" / "wasistlos" / "session.db"
        keep_outside = outside_secret / "important.txt"
        for p in (keep_digidaw, keep_hf, keep_wa, keep_outside):
            p.write_text("KEEP")
        # Symlink inside yay pointing outside: symlink removed, target untouched!
        (fake_home / ".cache" / "yay" / "escape_link").symlink_to(outside_secret)

        # Temp dir: 1 old (>24h) deletable file, 1 fresh (<24h) file, 1 protected digidaw temp file
        old_tmp = fake_tmp / "stale_junk.tmp"
        old_tmp.write_bytes(b"X" * 2048)
        old_ts = time.time() - 48 * 3600
        os.utime(old_tmp, (old_ts, old_ts))
        fresh_tmp = fake_tmp / "fresh_active.tmp"
        fresh_tmp.write_bytes(b"F" * 1024)
        prot_tmp = fake_tmp / "digidaw_ticks_1000"
        prot_tmp.write_bytes(b"D" * 512)
        os.utime(prot_tmp, (old_ts, old_ts))

        # Simulated Pacman & journal dirs
        pac_blob = fake_pac / "oldpkg.pkg.tar.zst"
        jrn_blob = fake_jrn / "system.journal"
        pac_blob.write_bytes(b"P" * 4096)
        jrn_blob.write_bytes(b"J" * 8192)

        elevated_cmds = []
        announced = []
        trash_emptied = []

        def fake_elevated(script, timeout=120):
            elevated_cmds.append(script)
            pac_blob.unlink(missing_ok=True)
            jrn_blob.unlink(missing_ok=True)
            return True, "ok"

        saved_pending = safety._pending
        try:
            safety._pending = None
            with replaced(
                sc,
                _CLEANUP_HOME=fake_home,
                _CLEANUP_TEMP_DIR=fake_tmp,
                _CLEANUP_PACMAN_DIR=fake_pac,
                _CLEANUP_JOURNAL_DIR=fake_jrn,
                _PACMAN_AUTO_MIN_BYTES=1024,
                _JOURNAL_AUTO_MIN_BYTES=1024,
                _recycle_bin_info=lambda: (2, 3072),
                run_elevated=fake_elevated,
                _announce_storage=lambda text, level="info": announced.append((text, level)),
            ), replaced(sc.ld, empty_trash=lambda: trash_emptied.append(True) or True), \
               replaced(config, CONFIRM_DANGEROUS_ACTIONS=True), \
               patch.object(sc.shutil, "which", side_effect=lambda cmd: f"/usr/bin/{cmd}" if cmd in ("pkexec", "paccache", "pacman", "journalctl") else None):

                # A. Read-only audit reports sizes without deleting anything
                audit = sc.storage_cleanup_status()
                assert "penyimpanan masih sangat bersih" in audit.lower() or "bisa dibersihkan" in audit.lower(), audit
                assert old_tmp.exists() and (fake_home / ".cache" / "yay" / "pkg-a" / "build.tar.zst").exists()

                # B. AUR-only cleanup asks confirmation, supports 'apa saja?' details, then deletes only AUR cache
                ask_aur = sc.system_cleanup("aur")
                assert safety.has_pending() and "bekas update AUR" in safety.question(), (ask_aur, safety.question())
                assert "bekas update AUR" in safety.details()
                res_aur = safety.confirm()
                assert "bekas update AUR" in res_aur and not elevated_cmds, (res_aur, elevated_cmds)
                assert not (fake_home / ".cache" / "yay" / "pkg-a").exists()
                assert not (fake_home / ".cache" / "paru" / "pkg-b").exists()
                assert keep_outside.exists() and keep_outside.read_text() == "KEEP"
                assert (fake_home / ".cache" / "mozilla" / "cache.bin").exists()  # untouched by AUR-only scope

                # C. Full 'all' cleanup deletes temp (>24h), Trash, thumbnails, safe caches, AND runs single pkexec for Pacman+journal
                ask_all = sc.system_cleanup("all")
                assert safety.has_pending() and "kata sandi admin" in safety.question(), (ask_all, safety.question())
                res_all = safety.confirm()
                assert "Ruang pengguna sudah dibersihkan" in res_all and "kata sandi" in res_all, res_all
                # Wait briefly for daemon thread running fake_elevated
                deadline = time.time() + 3.0
                while not announced and time.time() < deadline:
                    time.sleep(0.02)

                assert not old_tmp.exists()
                assert fresh_tmp.exists() and prot_tmp.exists()
                assert trash_emptied == [True]
                assert not (fake_home / ".cache" / "mozilla" / "cache.bin").exists()
                assert not (fake_home / ".cache" / "pip" / "wheel.whl").exists()
                assert not (fake_home / ".cache" / "thumbnails" / "thumb.png").exists()
                # Protected caches MUST remain intact!
                assert keep_digidaw.exists() and keep_hf.exists() and keep_wa.exists() and keep_outside.exists()
                # Single combined pkexec command ran both paccache and journalctl vacuum
                assert len(elevated_cmds) == 1
                assert "paccache -rk2" in elevated_cmds[0] and "journalctl --vacuum-size=100M" in elevated_cmds[0], elevated_cmds
                assert announced and "Pembersihan sistem selesai" in announced[0][0], announced
        finally:
            safety._pending = saved_pending
            sc._storage_sys_running = False


def test_dec20_silent_execution_mode():
    """Verify Mode Tanpa Suara (SILENT_EXECUTION_MODE):
    - Voice routes enable/disable/query cleanly without colliding with volume_mute or pause_listening
    - TTS (speak, speak_filler, speak_live, prewarm, core.announce) stays completely muted (except force=True)
    - User commands guarded by safety.guard (both normal & always=True) execute DIRECTLY without confirmation
    - Proactive unsolicited offers & misheard guesses (proactive_offer=True) NEVER auto-execute
    - HUD/settings integration updates events.state['silent_mode'] cleanly
    """
    from unittest.mock import patch
    import datetime
    import json
    import brain
    import config
    import core
    import events
    import safety
    import settings
    import system_control as sc
    import tts

    # 1. Voice routes & zero collision with volume_mute / pause_listening
    for phrase, expected in [
        ("mode tanpa suara", ("set_silent_mode", {"enabled": True})),
        ("aktifkan mode tanpa suara", ("set_silent_mode", {"enabled": True})),
        ("mode bisu", ("set_silent_mode", {"enabled": True})),
        ("mode eksekusi langsung", ("set_silent_mode", {"enabled": True})),
        ("matikan suara digidaw", ("set_silent_mode", {"enabled": True})),
        ("matikan mode tanpa suara", ("set_silent_mode", {"enabled": False})),
        ("keluar dari mode tanpa suara", ("set_silent_mode", {"enabled": False})),
        ("mode bersuara", ("set_silent_mode", {"enabled": False})),
        ("aktifkan suara digidaw", ("set_silent_mode", {"enabled": False})),
        ("status mode tanpa suara", ("set_silent_mode", {"enabled": None})),
        ("matikan suara", ("volume_mute", {})),
        ("mode senyap", ("pause_listening", {})),
    ]:
        got = brain._route(phrase)
        assert got == expected, f"Route mismatch for {phrase!r}: got {got!r}, expected {expected!r}"

    assert "SILENT_EXECUTION_MODE" in settings.FIELD_MAP

    # 2. Direct execution for user commands (normal + always=True), NEVER auto-executing proactive_offer=True
    saved_pending = safety._pending
    saved_silent = config.SILENT_EXECUTION_MODE
    saved_confirm = config.CONFIRM_DANGEROUS_ACTIONS
    saved_state_silent = events.state.get("silent_mode", False)
    try:
        safety._pending = None
        config.CONFIRM_DANGEROUS_ACTIONS = True
        config.SILENT_EXECUTION_MODE = True

        ran = []
        r1 = safety.guard("kosongkan Tempat Sampah", lambda: ran.append("trash") or "Trash kosong")
        assert r1 == "Trash kosong" and ran == ["trash"] and not safety.has_pending()

        r2 = safety.guard("kirim WhatsApp", lambda: ran.append("wa") or "WA terkirim", always=True)
        assert r2 == "WA terkirim" and ran == ["trash", "wa"] and not safety.has_pending()

        # Unsolicited proactive offer MUST NOT auto-execute even in Mode Tanpa Suara!
        r3 = safety.guard("pindah ke terminal", lambda: ran.append("offer") or "Pindah", always=True, proactive_offer=True)
        assert r3.startswith(safety.CONFIRMATION_TOKEN) and "offer" not in ran and safety.has_pending()
        safety._pending = None

        # 3. TTS stays 100% muted in Mode Tanpa Suara (speak, speak_filler, speak_live, core.announce), while force=True works
        spoke = []
        with patch.object(tts.tts_engine, "speak", side_effect=lambda text, **kw: spoke.append((text, kw))):
            tts.speak("Halo Tuan")
            tts.speak_filler("Sebentar, Tuan.")
            assert spoke == [], f"TTS must stay silent in SILENT_EXECUTION_MODE: {spoke}"
            tts.speak("Tes suara manual", force=True)
            assert len(spoke) == 1 and spoke[0][1].get("force") is True, spoke

        live = tts.LiveSpeech()
        tts.tts_engine.speak_live(live)
        assert live.finished.is_set()

        # core.DigidawCore._pc_speaks returns False and announce emits alert silently without opening mic
        c = core.DigidawCore(voice_enabled=True)
        assert c._pc_speaks("voice") is False and c._pc_speaks("hud") is False
        spoken_core = []
        opened_conv = []
        with patch.object(tts, "speak", side_effect=lambda *a, **k: spoken_core.append(a)), \
             patch.object(c, "open_conversation", side_effect=lambda *a, **k: opened_conv.append(a)), \
             patch("presence.is_away", return_value=False), \
             patch("presence.busy_reason", return_value=""):
            assert c.announce("Ada pesan baru dari Rina.", "info", listen=10, push=False) is True
        assert spoken_core == [] and opened_conv == [], (spoken_core, opened_conv)

        # 4. Toggle via set_silent_mode persists cleanly via settings.save (isolated to temp settings.json)
        with tempfile.TemporaryDirectory() as td:
            sf = Path(td) / "settings.json"
            with replaced(config, SETTINGS_FILE=sf, SILENT_EXECUTION_MODE=False):
                msg_on = sc.set_silent_mode(True)
                assert config.SILENT_EXECUTION_MODE is True and events.state["silent_mode"] is True
                assert msg_on == f"Mode tanpa suara aktif, {config.USER_TITLE}.", msg_on
                msg_status = sc.set_silent_mode(None)
                assert "sedang aktif" in msg_status
                msg_off = sc.set_silent_mode(False)
                assert config.SILENT_EXECUTION_MODE is False and events.state["silent_mode"] is False
                assert msg_off == f"Mode suara aktif, {config.USER_TITLE}.", msg_off
                assert "konfirmasi" not in msg_off.lower()
                assert tts.PROACTIVE_PRELOAD_TIMEOUT <= 7.0
    finally:
        safety._pending = saved_pending
        config.SILENT_EXECUTION_MODE = saved_silent
        config.CONFIRM_DANGEROUS_ACTIONS = saved_confirm
        events.state["silent_mode"] = saved_state_silent


def test_dec20_five_telemetry_fixes():
    """Verify all 5 Dec 20 telemetry-backed fixes:
    1) paccache -dk2/-duk0 dry-run skips pointless pkexec when 0 packages can be pruned + clean wording
    2) core.announce(wait=0) waits politely while tts.is_speaking() instead of colliding on tts._lock
    3) Mode Tanpa Suara Hyprland OSD toast + Mobile HUD silent_mode sync
    4) STT drops non-owner / speaker-bleed spotter-only & loud-speaker Whisper hallucinations without uploading to Google
    5) local_llm keeps VRAM loaded on lightweight fullscreen apps (soffice.bin / kitty) unless VRAM is actually low
    """
    from types import SimpleNamespace
    from unittest.mock import patch
    import config
    import core
    import local_llm
    import local_stt
    import mobile_server
    import name_spotter
    import stt
    import system_control as sc
    import tts
    import voiceprint

    # 1. paccache dry-run parsing: 0 candidates -> 0 bytes; real candidates -> exact bytes
    with replaced(sc, _CLEANUP_PACMAN_DIR=Path("/var/cache/pacman/pkg")), \
         patch.object(Path, "is_dir", return_value=True), \
         patch.object(sc.shutil, "which", return_value="/usr/bin/paccache"):
        with patch.object(sc.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="==> no candidate packages found for pruning\n", stderr="")):
            b0, n0 = sc._pacman_prunable_bytes()
            assert b0 == 0 and n0 == 0, (b0, n0)
        with patch.object(sc.subprocess, "run", side_effect=[
            SimpleNamespace(returncode=0, stdout="==> finished: 3 packages removed (disk space saved: 100.00 MiB)\n", stderr=""),
            SimpleNamespace(returncode=0, stdout="==> finished: 1 package removed (disk space saved: 24.50 MiB)\n", stderr=""),
        ]):
            b1, n1 = sc._pacman_prunable_bytes()
            assert n1 == 4 and abs(b1 - int(124.5 * 1024 * 1024)) < 4096, (b1, n1)

    # 2. core.announce(wait=0) waits politely until tts.is_speaking() finishes before speaking
    c = core.DigidawCore(voice_enabled=False)
    speaking_checks = [True, True, False]
    spoke_order = []

    def fake_is_speaking():
        val = speaking_checks.pop(0) if speaking_checks else False
        spoke_order.append(("speaking", val))
        return val

    with replaced(config, SILENT_EXECUTION_MODE=False), \
         patch.object(tts, "is_speaking", side_effect=fake_is_speaking), \
         patch.object(tts, "speak", side_effect=lambda t: spoke_order.append(("speak", t))), \
         patch.object(tts, "prewarm", lambda: None), \
         patch("presence.is_away", return_value=False), \
         patch("presence.busy_reason", return_value=""):
        assert c.announce("Pembersihan sistem selesai.", "info", wait=0, push=False) is True
    assert spoke_order[-1][0] == "speak" and ("speaking", False) in spoke_order, spoke_order

    # 3. Mode Tanpa Suara Hyprland OSD toast & Mobile HUD silent_mode sync
    osd_calls = []
    with patch.dict(os.environ, {"SDL_AUDIODRIVER": "pipewire"}), \
         replaced(config, SILENT_EXECUTION_MODE=True), \
         patch("linux_desktop.hyprland", return_value=True), \
         patch("linux_desktop.run", side_effect=lambda cmd, **kw: osd_calls.append(list(cmd))):
        core._silent_osd_until = 0.0
        core._silent_osd("Mode santai.", level="ok")
        core._silent_osd('Tidak dipahami: "Komodo santai"', level="warn")
    assert any(c[:2] == ["hyprctl", "notify"] and "✓ Mode santai." in c[-1] for c in osd_calls), osd_calls
    assert any(c[:2] == ["hyprctl", "dismissnotify"] for c in osd_calls), osd_calls
    assert any(c[:2] == ["hyprctl", "notify"] and "⚠ Tidak dipahami" in c[-1] for c in osd_calls), osd_calls

    mobile_html = (Path(__file__).resolve().parents[1] / "hud" / "mobile.html").read_text(encoding="utf-8")
    assert 'id="silentModeBtn"' in mobile_html and "pcSilent" in mobile_html
    with replaced(config, SILENT_EXECUTION_MODE=True):
        st_mob = mobile_server._state()
        assert st_mob.get("silent_mode") is True, st_mob

    # 4. STT drops non-owner / speaker-bleed spotter hits & loud-speaker Whisper hallucinations with ZERO Google STT calls
    eng = stt.stt_engine
    google_calls = []
    with replaced(local_stt, available=lambda size=None: True, transcribe=lambda *a, **k: "selamat siang semuanya"), \
         replaced(name_spotter.spotter, sure=lambda s: s >= 0.9), \
         replaced(voiceprint, not_mine=lambda s: True), \
         replaced(eng, voice_of=lambda s, e, wait=0.15: (0.10, None),
                  _recognize=lambda audio: google_calls.append("google") or "selamat siang",
                  online=True, needs_full_text=lambda: False,
                  on_wake_hint=lambda text: True, on_wake_unconfirmed=lambda: None), \
         replaced(config, STT_PRIVACY_MODE=True):
        out_other = eng._recognize_smart(None, 1.0, spot=0.98, own=0.05, started=10.0, ended=11.0)
    assert out_other == "" and google_calls == [], (out_other, google_calls)

    with replaced(local_stt, available=lambda size=None: True, transcribe=lambda *a, **k: "Digidaw mantap"), \
         replaced(name_spotter.spotter, sure=lambda s: False), \
         replaced(eng, _recognize=lambda audio: google_calls.append("google") or "Digidaw",
                  online=True, needs_full_text=lambda: False,
                  on_wake_hint=lambda text: True, on_wake_unconfirmed=lambda: None), \
         replaced(config, STT_PRIVACY_MODE=True):
        out_vid = eng._recognize_smart(None, 1.0, spot=0.1, own=0.75, started=20.0, ended=21.0)
    assert out_vid == "" and google_calls == [], (out_vid, google_calls)

    # 5. local_llm keeps VRAM loaded on fullscreen soffice.bin / kitty when VRAM is healthy, still releases for games
    saved_last = local_llm._last_request
    saved_rel = local_llm._vram_released
    saved_kind = local_llm._vram_release_kind
    try:
        local_llm._last_request = time.time() - 600
        local_llm._vram_released = False
        local_llm._vram_release_kind = ""
        released = []
        with replaced(local_llm, release_vram=lambda r, kind="": released.append((r, kind)) or True), \
             replaced(config, LOCAL_VRAM_AUTO=True, BRAIN_MODE="hybrid"):
            office_fs = {"process": "soffice.bin", "class": "libreoffice-impress", "title": "Slide", "fullscreen": 2}
            assert local_llm.maybe_manage_vram(front=office_fs, away_seconds=0, free_vram_mb=900) == ""
            assert released == [], f"LibreOffice fullscreen should not unload VRAM when free_vram_mb=900: {released}"
            # Low VRAM while fullscreen LibreOffice still releases safely
            assert local_llm.maybe_manage_vram(front=office_fs, away_seconds=0, free_vram_mb=180) == "released"
            assert len(released) == 1
    finally:
        local_llm._last_request = saved_last
        local_llm._vram_released = saved_rel
        local_llm._vram_release_kind = saved_kind


def test_dec22_all_stability_and_features():
    """Verify all Dec 22 stability fixes (A1-A5) and new features (B1-B5):
    A1: User-input misses ('tidak ditemukan') never create tool.* health incidents + diag.resolve_by_id
    A2: Edge TTS exponential backoff while keeping EDGE_PROBE_EVERY <= 5
    A3: Non-hedged Google STT capped at NON_HEDGED_TIMEOUT (<= 5s) + whisper-base kept warm longer offline
    A4: _wait_pipewire_ready helper + _desktop_osd helper for boot_dormant calls
    A5: agent_monitor filters /tmp & .work from remember_project and _discover_projects
    B1: Notification burst gathering window (8s) + per-contact summarize_notifications route
    B2: HUD /api/memory endpoint & Memori & Konteks panel present
    B3: jadwal_kuliah.activate_class_mode() + 'mode kuliah' route
    B4: Developer cockpit routes (daftar proyek, status proyek X, buka proyek X)
    B5: Mobile HUD quick action buttons (Bersihkan, Kesehatan, Mode kuliah, Mode fokus, Proyek)
    """
    from unittest.mock import patch
    import datetime
    import agent_monitor
    import brain
    import core
    import diag
    import events
    import jadwal_kuliah
    import local_stt
    import notifications
    import stt
    import tts

    # A1: User-input miss must not create tool.run_protocol incident
    with tempfile.TemporaryDirectory() as td:
        inc_file = Path(td) / "incidents.json"
        saved_inc_file = diag.INCIDENTS_FILE
        saved_incs = list(diag._incidents)
        saved_loaded = diag._loaded
        import self_health
        saved_tf = dict(self_health._tool_failures)
        try:
            diag.INCIDENTS_FILE = inc_file
            diag._incidents.clear()
            diag._loaded = True
            self_health._tool_failures.clear()
            miss = "Rutinitas 'selfie' tidak ditemukan, Tuan. Yang ada: santai, fokus."
            self_health.note_command_outcome("mode selfie", [("run_protocol", {}, miss)], miss)
            self_health.note_command_outcome("mode selfie", [("run_protocol", {}, miss)], miss)
            assert not any(i["key"] == "tool.run_protocol" for i in diag.recent(active_only=True)), diag.recent()
            # Genuine internal error DOES record and can be dismissed by id
            inc = diag.record("tool.fake", "Fitur fake gagal 2x", severity="warning", subsystem="tools")
            assert diag.resolve_by_id(inc["id"]) is True
            assert not any(i["id"] == inc["id"] for i in diag.recent(active_only=True))
        finally:
            diag.INCIDENTS_FILE = saved_inc_file
            diag._incidents[:] = saved_incs
            diag._loaded = saved_loaded
            self_health._tool_failures.clear()
            self_health._tool_failures.update(saved_tf)

    # A2: Edge backoff constants & streak escalation
    assert tts.EDGE_PROBE_EVERY <= 5 and tts.EDGE_PROBE_MAX_SECONDS >= 60 and tts.EDGE_BREAK_MAX_SECONDS >= 90
    eng_t = tts.NeuralVoice.__new__(tts.NeuralVoice)
    eng_t._probing = True
    eng_t._edge_fail_streak = 0
    eng_t.edge_down_until = 0.0
    t0 = time.time()
    eng_t.edge_failed()
    d1 = eng_t.edge_down_until - t0
    t0 = time.time()
    eng_t.edge_failed()
    d2 = eng_t.edge_down_until - t0
    assert d2 > d1 + 10.0, (d1, d2)

    # A3: Non-hedged timeout <= 5.0 s & offline keep-warm > 90 s
    assert stt.NON_HEDGED_TIMEOUT <= 5.0
    assert local_stt.SECONDARY_IDLE_SECONDS <= 90.0
    with patch.dict(events.state, online=False):
        assert local_stt._secondary_idle_limit() >= 240.0

    # A4: _desktop_osd emits hyprctl notify & _wait_pipewire_ready exists
    osd_calls = []
    with patch.dict(os.environ, {"SDL_AUDIODRIVER": "pipewire"}), \
         patch("linux_desktop.hyprland", return_value=True), \
         patch("linux_desktop.run", side_effect=lambda cmd, **kw: osd_calls.append(list(cmd))):
        core._silent_osd_until = 0.0
        core._desktop_osd('Siaga awal — ucapkan "Digidaw aktif"')
    assert osd_calls and osd_calls[0][:2] == ["hyprctl", "notify"] and "Digidaw aktif" in osd_calls[0][-1]
    assert callable(stt._wait_pipewire_ready)

    # A5: Filter /tmp & .work from coding project history
    assert agent_monitor._is_temp_project("/tmp/digidaw-diag") is True
    assert agent_monitor._is_temp_project("/home/adam/Documents/.work/g123") is True
    assert agent_monitor._is_temp_project("/home/adam/Project/digidaw") is False
    cleaned = agent_monitor._clean_project_history([
        {"name": "digidaw-diag", "path": "/tmp/digidaw-diag"},
        {"name": "digidaw", "path": "/home/adam/Project/digidaw"},
    ])
    assert [x["name"] for x in cleaned] == ["digidaw"], cleaned

    # B1: Burst gather window >= 6s & per-contact summary routing
    assert notifications.GATHER_SECONDS >= 6
    assert brain._route("ringkas chat dari Myprincess")[0] == "summarize_notifications"

    # B2 & B5: HUD Memory panel & Mobile HUD quick chips present
    hud_html = (Path(__file__).resolve().parents[1] / "hud" / "index.html").read_text(encoding="utf-8")
    assert "Memori & Konteks" in hud_html and "/api/memory" in hud_html and "self_health:dismiss:" in hud_html
    mob_html = (Path(__file__).resolve().parents[1] / "hud" / "mobile.html").read_text(encoding="utf-8")
    for label in ("bersihkan penyimpanan", "cek kesehatan digidaw", "mode kuliah", "mode fokus", "daftar proyek"):
        assert label in mob_html, f"Missing mobile quick chip: {label}"

    # B3: Class mode helper & voice route
    assert brain._route("mode kuliah") == ("activate_class_mode", {})
    with patch("protocols.load", return_value={}), \
         patch("media.media_control", return_value="ok"), \
         patch("pc_control.do_not_disturb", return_value="ok"), \
         patch("system_control.set_brightness", return_value="ok"), \
         patch.object(jadwal_kuliah, "day_sentence", return_value="Hari ini tidak ada kuliah, Tuan."), \
         patch.object(jadwal_kuliah, "_rain_hint_soon", return_value=""), \
         patch("agenda._ensure_loaded", return_value=None), \
         patch("agenda.upcoming", return_value=[]):
        cm = jadwal_kuliah.activate_class_mode()
        assert "Mode kuliah aktif" in cm and "Jangan Ganggu aktif" in cm, cm
    with patch("protocols.load", return_value={}), \
         patch("media.media_control", return_value="ok"), \
         patch("pc_control.do_not_disturb", return_value="ok"), \
         patch("system_control.set_brightness", return_value="ok"), \
         patch.object(jadwal_kuliah, "day_sentence", return_value="Hari ini tidak ada kuliah, Tuan."), \
         patch.object(jadwal_kuliah, "_rain_hint_soon", return_value=""), \
         patch("agenda._ensure_loaded", return_value=None), \
         patch("agenda.upcoming", return_value=[(datetime.date.today(), {"title": "Kumpul Tugas"})]), \
         patch("agenda.when_text", return_value="hari ini"):
        cm2 = jadwal_kuliah.activate_class_mode()
        assert "Agenda dekat: Kumpul Tugas hari ini." in cm2, cm2

    # B4: Developer cockpit voice routes
    assert brain._route("daftar proyek") == ("list_coding_projects", {})
    assert brain._route("status proyek digidaw") == ("project_status", {"name": "digidaw"})
    assert brain._route("buka proyek hyprland") == ("open_last_coding_project", {"name": "hyprland"})
    assert brain._route("buka proyek terakhir") == ("open_last_coding_project", {})


def test_dec30_obsidian_second_brain_integration():
    """Verify Obsidian Second Brain & Skill Notes integration:
    - Vault auto-structure, YAML frontmatter, smart fuzzy matching, section appending, & traversal safety
    - Daily note logging, listing, reading, URI opening
    - Automatic offline SQLite FTS5 RAG sync (`kind='obsidian'`) without colliding with `notes` count
    - Natural Indonesian voice routing + original capitalization/punctuation preservation
    - HUD Control Panel /api/obsidian endpoint & UI presence + Gemini tool schema usability
    """
    from unittest.mock import patch
    import datetime
    import json
    import brain
    import config
    import local_llm
    import local_rag
    import obsidian_notes

    # 1. All AI_TOOLS are valid Gemini tool schemas
    for fn in obsidian_notes.AI_TOOLS:
        assert brain._usable(fn), f"Gemini cannot parse tool schema: {fn.__name__}"

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        vault = root / "Obsidian Vault"
        db_file = root / "rag.db"
        notes_dir = root / "digidaw_notes"
        notes_dir.mkdir()
        (notes_dir / "biasa.md").write_text("Catatan biasa Digidaw.", encoding="utf-8")

        import system_control as sc
        with replaced(config, OBSIDIAN_VAULT=str(vault)), \
             replaced(local_rag, INDEX_DB=db_file), \
             replaced(sc, _notes_dir=lambda: notes_dir), \
             replaced(local_llm, available=lambda: False):

            # 2. Structure creation & traversal / .obsidian write blocking
            res_init = obsidian_notes.ensure_vault_structure()
            assert res_init["ok"] and (vault / "02-Skills").is_dir() and (vault / "05-Playbooks").is_dir()
            assert obsidian_notes._safe_vault_file(vault, "../escape.md") is None
            assert obsidian_notes._safe_vault_file(vault, ".obsidian/app.json") is None
            assert obsidian_notes._safe_vault_file(vault, "02-Skills/Python.md") is not None

            # 3. Create new skill note, then append via fuzzy match
            r1 = obsidian_notes.obsidian_add_note("Linux & Hyprland", "Gunakan hyprctl notify untuk OSD ringan.", "skill")
            assert "dibuat di" in r1 and "Linux & Hyprland" in r1, r1
            r2 = obsidian_notes.obsidian_add_note("hyprland", "Pakai wpctl status untuk cek PipeWire.", "skill")
            assert "ditambahkan ke" in r2 and "Linux & Hyprland" in r2, r2
            skill_file = vault / "02-Skills" / "Linux & Hyprland.md"
            body = skill_file.read_text(encoding="utf-8")
            assert "type: skill" in body and "hyprctl notify" in body and "PipeWire" in body, body

            # 4. Daily log & inbox quick capture
            rd = obsidian_notes.obsidian_daily_log("Berhasil integrasi Obsidian ke Digidaw.")
            assert "Daily Note Obsidian" in rd, rd
            ri = obsidian_notes.obsidian_add_note("", "Ide plugin grafik skill otomatis.", "inbox")
            assert "Quick Capture" in ri, ri

            # 5. List & read notes
            rl = obsidian_notes.obsidian_list_notes("skill")
            assert "Linux & Hyprland" in rl, rl
            rr = obsidian_notes.obsidian_read_note("hyprland")
            assert "PipeWire" in rr and "hyprctl" in rr, rr

            # 6. Offline RAG indexes Obsidian separately (`kind='obsidian'`) and answers offline
            st = local_rag.index_stats()
            assert st["obsidian"] >= 3 and st["notes"] == 1, st
            ans = obsidian_notes.obsidian_search("PipeWire")
            assert "Linux & Hyprland" in ans and "PipeWire" in ans, ans

            # 7. Open URI safely
            opened_urls = []
            with patch("oscompat.open_url", side_effect=lambda u: opened_urls.append(u)):
                ro = obsidian_notes.obsidian_open_note("hyprland")
                assert "Membuka 'Linux & Hyprland'" in ro, ro
            assert opened_urls and opened_urls[0].startswith("obsidian://open?")
            assert "02-Skills%2FLinux%20%26%20Hyprland" in opened_urls[0], opened_urls[0]

            # 7b. Open ALL Digidaw notes + vault overview in Obsidian without duplicating RAG sources
            opened_all = []
            with patch("oscompat.open_url", side_effect=lambda u: opened_all.append(u)):
                ra = obsidian_notes.obsidian_open_all_notes()
                assert "1 catatan Digidaw" in ra and "Semua Catatan Digidaw" in ra, ra
            assert opened_all and "Semua%20Catatan%20Digidaw" in opened_all[0], opened_all
            idx_file = vault / "Semua Catatan Digidaw.md"
            assert idx_file.is_file()
            idx_txt = idx_file.read_text(encoding="utf-8")
            assert "Catatan biasa Digidaw." in idx_txt and "Linux & Hyprland" in idx_txt, idx_txt
            assert (vault / "06-Digidaw-Notes" / "Biasa.md").is_file()
            local_rag.sync_memories_and_notes(use_embed=False)
            st_after = local_rag.index_stats()
            assert st_after["obsidian"] == st["obsidian"] and st_after["notes"] == 1, (st, st_after)

            # 7c. Neural Knowledge Graph builder (wikilinks, tag bridges, synced Digidaw notes, memories)
            (vault / "Home.md").write_text("---\ntype: dashboard\ntags:\n  - home\n---\n# Home\n- [[Linux & Hyprland]]\n", encoding="utf-8")
            (vault / "04-Proyek" / "Digidaw.md").write_text("---\ntype: proyek\ntags:\n  - skill\n  - proyek\n---\n# Digidaw\nPakai [[Linux & Hyprland]].\n", encoding="utf-8")
            g = obsidian_notes.build_graph(include_tags=True, include_memories=False)
            assert g["available"] and len(g["nodes"]) >= 4 and len(g["edges"]) >= 2, g["stats"]
            edge_pairs = {(e["source"], e["target"]) for e in g["edges"]} | {(e["target"], e["source"]) for e in g["edges"]}
            assert ("04-Proyek/Digidaw", "02-Skills/Linux & Hyprland") in edge_pairs, edge_pairs
            assert any(n["id"] == "tag:skill" for n in g["nodes"]), g["nodes"]
            assert any(n["category"] == "digidaw" for n in g["nodes"]), g["nodes"]

            # 8. Voice routes (including verbatim punctuation preservation + no collision with daftar proyek)
            assert brain._route("buka jaringan otak") == ("open_knowledge_graph", {})
            assert brain._route("buka jaringan saraf otak") == ("open_knowledge_graph", {})
            assert brain._route("buka graph catatan") == ("open_knowledge_graph", {})
            assert brain._route("tampilkan node catatan") == ("open_knowledge_graph", {})
            assert brain._route("buka graph obsidian") == ("open_knowledge_graph", {})
            assert brain._route("tutup jaringan otak") == ("close_knowledge_graph", {})
            assert brain._route("buka semua isi catatan digidaw di obsidian") == ("obsidian_open_all_notes", {})
            assert brain._route("buka semua catatan di obsidian") == ("obsidian_open_all_notes", {})
            assert brain._route("buka catatan digidaw di obsidian") == ("obsidian_open_all_notes", {})
            assert brain._route("sinkronkan catatan digidaw ke obsidian") == ("obsidian_open_all_notes", {})
            rt1 = brain._route("catat skill Python: pakai asyncio.wait_for()")
            assert rt1 == ("obsidian_add_note", {"topic": "Python", "content": "pakai asyncio.wait_for()", "category": "skill"}), rt1
            rt2 = brain._route("catat skill linux hyprland tentang hyprctl notify")
            assert rt2[0] == "obsidian_add_note" and rt2[1]["category"] == "skill" and "hyprctl notify" in rt2[1]["content"], rt2
            rt3 = brain._route("catat harian Selesai rapikan Vault Obsidian!")
            assert rt3 == ("obsidian_daily_log", {"content": "Selesai rapikan Vault Obsidian!"}), rt3
            rt4 = brain._route("catat ke obsidian ide fitur dashboard baru")
            assert rt4 == ("obsidian_add_note", {"topic": "", "content": "ide fitur dashboard baru", "category": "inbox"}), rt4
            assert brain._route("cari di obsidian tentang PipeWire") == ("obsidian_search", {"query": "pipewire"})
            assert brain._route("daftar catatan skill") == ("obsidian_list_notes", {"category": "skill"})
            assert brain._route("daftar catatan obsidian") == ("obsidian_list_notes", {"category": ""})
            assert brain._route("baca catatan skill python") == ("obsidian_read_note", {"query": "python"})
            assert brain._route("buka catatan skill python") == ("obsidian_open_note", {"query": "python"})
            # Must NOT collide with existing developer cockpit / generic note routes
            assert brain._route("daftar proyek") == ("list_coding_projects", {})
            assert brain._route("catat beli susu") == ("write_note", {"content": "beli susu", "show": False})

            # 9. HUD Control Panel & Neural Graph page integration present
            hud_html = (Path(__file__).resolve().parents[1] / "hud" / "index.html").read_text(encoding="utf-8")
            assert "Obsidian Second Brain" in hud_html and '"/api/obsidian"' in hud_html and "open_knowledge_graph" in hud_html
            graph_html = (Path(__file__).resolve().parents[1] / "hud" / "graph.html").read_text(encoding="utf-8")
            assert "Jaringan Otak Digidaw" in graph_html and "/api/obsidian/graph" in graph_html and '"/api/obsidian"' in graph_html
            srv_py = (Path(__file__).resolve().parents[1] / "hud_server.py").read_text(encoding="utf-8")
            assert '"/api/obsidian"' in srv_py and '"/api/obsidian/graph"' in srv_py and '"/graph"' in srv_py


def test_dec30_obsidian_second_brain_v2():
    """Verify Obsidian Second Brain v2 upgrades:
    - Auto-[[wikilink]] on capture (preserving inline code, URLs, and never self-linking)
    - Bidirectional node linking (`obsidian_link_notes`)
    - Skill level/status progression + Skills MOC table sync (`obsidian_update_skill`)
    - Task checklists (`obsidian_add_task`, `obsidian_complete_task`, `toggle_task_in_note`)
    - Inline Markdown editing preserving frontmatter (`edit_note_body`)
    - Capture bridges: last analysis/research, dev git log, daily recap
    - Offline Active-Recall Quiz (`obsidian_quiz`) & Vault Audit (`obsidian_vault_insights`)
    - Collision-free voice routing (Bluetooth/Wi-Fi untouched)
    """
    from unittest.mock import patch
    import datetime
    import json
    import brain
    import config
    import local_llm
    import local_rag
    import obsidian_notes

    for fn in obsidian_notes.AI_TOOLS:
        assert brain._usable(fn), f"Gemini cannot parse tool schema: {fn.__name__}"

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        vault = root / "Obsidian Vault"
        db_file = root / "rag.db"
        notes_dir = root / "digidaw_notes"
        notes_dir.mkdir()
        import system_control as sc
        import rag_skills

        with replaced(config, OBSIDIAN_VAULT=str(vault)), \
             replaced(local_rag, INDEX_DB=db_file), \
             replaced(sc, _notes_dir=lambda: notes_dir), \
             replaced(local_llm, available=lambda: False):

            obsidian_notes.ensure_vault_structure()
            (vault / "02-Skills" / "Skills MOC.md").write_text(
                "---\ntype: moc\n---\n\n# Skills MOC\n\n| Skill | Level | Status | Proyek Terkait |\n| --- | --- | --- | --- |\n| [[Python]] | dasar | aktif | [[Digidaw]] |\n",
                encoding="utf-8",
            )
            obsidian_notes.obsidian_add_note("Python", "Konsep async dan context manager untuk efisiensi IO.", "skill")
            obsidian_notes.obsidian_add_note("Linux & Hyprland", "Konfigurasi PipeWire dan hyprctl.", "skill")
            obsidian_notes.obsidian_add_note("Docker", "Multi-stage build ringan.", "skill")

            # 1. Auto-wikilink turns plain mentions into [[wikilink]], preserves `code` & URLs
            obsidian_notes.obsidian_add_note(
                "Digidaw",
                "Pakai Python dan Hyprland dengan `python -m venv` serta https://python.org.",
                "proyek",
            )
            dig_txt = (vault / "04-Proyek" / "Digidaw.md").read_text(encoding="utf-8")
            assert "[[Python]]" in dig_txt and "[[Linux & Hyprland|Hyprland]]" in dig_txt, dig_txt
            assert "`python -m venv`" in dig_txt and "https://python.org" in dig_txt, dig_txt

            # 2. Bidirectional link between Docker and Digidaw
            lnk = obsidian_notes.obsidian_link_notes("Docker", "Digidaw")
            assert "dihubungkan" in lnk, lnk
            assert "[[Digidaw]]" in (vault / "02-Skills" / "Docker.md").read_text(encoding="utf-8")
            assert "[[Docker]]" in (vault / "04-Proyek" / "Digidaw.md").read_text(encoding="utf-8")

            # 3. Skill mastery progression & Skills MOC sync
            u1 = obsidian_notes.obsidian_update_skill("Python", level="naik")
            assert "bertumbuh" in u1, u1
            u2 = obsidian_notes.obsidian_update_skill("Python", level="mahir", status="fokus")
            assert "mahir" in u2 and "fokus" in u2, u2
            assert "| [[Python]] | mahir | fokus | [[Digidaw]] |" in (vault / "02-Skills" / "Skills MOC.md").read_text(encoding="utf-8")

            # 4. Checklist task add, graph task metadata, and voice completion
            t_add = obsidian_notes.obsidian_add_task("Pelajari FastAPI dan async streaming", "Python", "skill")
            assert "ditambahkan" in t_add, t_add
            g = obsidian_notes.build_graph(include_tags=False, include_memories=False)
            py_node = next(n for n in g["nodes"] if n["title"] == "Python")
            assert py_node["open_tasks"] == 1 and py_node["level"] == "mahir", py_node
            t_done = obsidian_notes.obsidian_complete_task("FastAPI")
            assert "ditandai selesai" in t_done, t_done
            assert "- [x] Pelajari FastAPI" in (vault / "02-Skills" / "Python.md").read_text(encoding="utf-8")

            # 5. Safe inline edit preserving frontmatter
            ed = obsidian_notes.edit_note_body("02-Skills/Docker.md", "# Docker\n\nCatatan diedit langsung dari Jaringan Otak.\n")
            assert ed["ok"]
            dk_txt = (vault / "02-Skills" / "Docker.md").read_text(encoding="utf-8")
            assert dk_txt.startswith("---") and "Catatan diedit langsung dari Jaringan Otak." in dk_txt, dk_txt
            assert not obsidian_notes.edit_note_body("../escape.md", "bad")["ok"]

            # 6. Capture bridges: analysis, dev log, daily recap
            saved_last = dict(rag_skills._last)
            try:
                rag_skills._last.update(file="/tmp/materi.pdf", label="Ringkasan TCP", question="Beda TCP UDP", full="TCP terjamin urutan, UDP cepat untuk Python.", when=time.time())
                sa = obsidian_notes.obsidian_save_last_analysis("", "kuliah")
                assert "disimpan ke Obsidian" in sa and (vault / "03-Kuliah" / "Ringkasan TCP.md").is_file(), sa
                assert "[[Python]]" in (vault / "03-Kuliah" / "Ringkasan TCP.md").read_text(encoding="utf-8")
            finally:
                rag_skills._last.clear()
                rag_skills._last.update(saved_last)

            with patch("agent_monitor._discover_projects", return_value=[{"name": "Digidaw", "path": "/tmp/fake_dig"}]), \
                 patch("agent_monitor.git_summary", return_value={"branch": "main", "files": ["obsidian_notes.py", "hud/graph.html"]}):
                dl = obsidian_notes.obsidian_save_dev_log("Digidaw")
                assert "Log koding proyek 'Digidaw'" in dl, dl

            with patch("daily.daily_recap", return_value="Hari ini aktif 3 jam di Digidaw dan Python."):
                dr = obsidian_notes.obsidian_daily_recap()
                assert "Rekap hari ini" in dr, dr

            # 7. Offline quiz & vault insights
            qz = obsidian_notes.obsidian_quiz("Python")
            assert "Kuis cepat" in qz and "Python" in qz, qz
            ins = obsidian_notes.obsidian_vault_insights()
            assert "Audit Vault Obsidian" in ins and "skill aktif" in ins, ins

            # 8. Voice routes (and verify Bluetooth/Wi-Fi routes stay untouched!)
            assert brain._route("hubungkan catatan Python ke Digidaw") == ("obsidian_link_notes", {"source": "python", "target": "digidaw"})
            assert brain._route("naikkan level skill Python ke mahir") == ("obsidian_update_skill", {"skill": "python", "level": "mahir"})
            assert brain._route("naikkan level skill Python") == ("obsidian_update_skill", {"skill": "python", "level": "naik"})
            assert brain._route("ubah status skill jaringan jadi fokus") == ("obsidian_update_skill", {"skill": "jaringan", "status": "fokus"})
            rt_task = brain._route("tambah target skill python pelajari fastapi")
            assert rt_task[0] == "obsidian_add_task" and rt_task[1]["topic"].lower() == "python" and rt_task[1]["task"] == "pelajari fastapi" and rt_task[1]["category"] == "skill", rt_task
            assert brain._route("tambah fokus harian selesaikan graph") == ("obsidian_add_task", {"task": "selesaikan graph", "topic": "", "category": "daily"})
            assert brain._route("tandai selesai fastapi di obsidian") == ("obsidian_complete_task", {"query": "fastapi"})
            assert brain._route("simpan hasil analisis ke obsidian") == ("obsidian_save_last_analysis", {"category": "inbox", "topic": ""})
            assert brain._route("catat progres koding ke obsidian") == ("obsidian_save_dev_log", {"project": ""})
            assert brain._route("rekap hari ini ke obsidian") == ("obsidian_daily_recap", {})
            assert brain._route("uji skill python saya") == ("obsidian_quiz", {"topic": "python"})
            assert brain._route("audit vault obsidian") == ("obsidian_vault_insights", {})
            # Must NOT collide with Bluetooth / Wi-Fi
            assert brain._route("sambungkan bluetooth ke speaker")[0] == "bluetooth"


def test_dec30_obsidian_brain_mirror():
    """Verify Digidaw Brain Mirror (`07-Otak-Digidaw/`) into Obsidian:
    - Exports all registered skills (`brain.ALL_SKILLS`), AI architecture, memories, habits, routines,
      automations, agenda/alarms/classes, coding projects, and self-health into 15 linked notes
    - Strictly never leaks API keys, tokens, or MOBILE_PIN into exported Markdown
    - Read-only protection via `_editable_note`, excluded from `task_board`/`local_rag`, yet rendered as
      category 'brain' inside `build_graph()`
    - Voice routes (`buka otak digidaw di obsidian`, `sinkronkan otak digidaw ke obsidian`,
      and both word orders of `tunda tugas ... sampai ... di obsidian`)
    """
    from unittest.mock import patch
    import datetime
    import json
    import brain
    import config
    import local_rag
    import memory
    import obsidian_notes
    from digidaw import obsidian_brain

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        vault = root / "Obsidian Vault"
        db_file = root / "rag.db"
        mem_file = root / "mem.json"
        sem_file = root / "mem_sem.json"

        with replaced(config, OBSIDIAN_VAULT=str(vault), MOBILE_PIN="987654321", GEMINI_API_KEY="AIzaFakeSecretKey1234567890"), \
             replaced(local_rag, INDEX_DB=db_file), \
             replaced(memory, MEMORY_FILE=mem_file, SEMANTIC_FILE=sem_file, _get_embedding=lambda *a, **kw: []):
            memory.add("Pengguna suka kopi hitam dan Python.")
            res = obsidian_brain.sync_brain_to_vault(vault)
            assert res["ok"] and res["total_files"] == 16 and res["skills"] >= 200, res
            brain_dir = vault / "07-Otak-Digidaw"
            hub_file = brain_dir / "Otak Digidaw.md"
            skills_file = brain_dir / "Daftar Skill Digidaw.md"
            mem_md = brain_dir / "Memori Digidaw.md"
            assert hub_file.is_file() and skills_file.is_file() and mem_md.is_file()
            assert "kopi hitam" in mem_md.read_text(encoding="utf-8")

            # Strict secret non-leak check across EVERY generated brain note
            for md in brain_dir.glob("*.md"):
                txt = md.read_text(encoding="utf-8")
                assert "AIzaFakeSecretKey" not in txt and "987654321" not in txt, md.name

            # Idempotent re-sync writes 0 files when nothing changed
            res2 = obsidian_brain.sync_brain_to_vault(vault)
            assert res2["ok"] and res2["files_written"] == 0, res2

            # Read-only protection + excluded from task_board & local_rag, included in Neural Graph as 'brain'
            assert not obsidian_notes.note_for_edit("07-Otak-Digidaw/Otak Digidaw.md")["ok"]
            assert not obsidian_notes.task_board()["tasks"]
            local_rag.sync_memories_and_notes(use_embed=False)
            assert local_rag.index_stats()["obsidian"] == 0
            g = obsidian_notes.build_graph(include_tags=False, include_digidaw_notes=False, include_digidaw_brain=True)
            assert g["stats"]["brain_notes"] == 17 and g["stats"]["links"] >= 14, g["stats"]
            assert any(n["category"] == "brain" and n["title"] == "Otak Digidaw" and not n["editable"] for n in g["nodes"])

            # Voice tools & routes
            opened = []
            with patch("oscompat.open_url", side_effect=lambda u: opened.append(u)):
                msg = obsidian_notes.obsidian_open_brain()
                assert "Membuka Otak Digidaw" in msg, msg
            assert opened and "07-Otak-Digidaw%2FOtak%20Digidaw" in opened[0], opened

            assert brain._route("buka otak digidaw di obsidian") == ("obsidian_open_brain", {})
            assert brain._route("lihat isi otak digidaw") == ("obsidian_open_brain", {})
            assert brain._route("sinkronkan otak digidaw ke obsidian") == ("obsidian_sync_brain", {})
            assert brain._route("tunda tugas laporan sampai besok di obsidian") == ("obsidian_reschedule_task", {"query": "laporan", "due": "besok"})

            # ── 6 Living Brain Upgrades: Canvas, Two-Way Instructions, Playbook SOP, Weekly Review, Morning Briefing, Live SSE ──
            # 1. Native Obsidian JSON Canvas valid & non-overlapping
            canvas_file = brain_dir / "Peta Otak Digidaw.canvas"
            assert canvas_file.is_file()
            canvas_obj = json.loads(canvas_file.read_text(encoding="utf-8"))
            assert len(canvas_obj["nodes"]) >= 16 and len(canvas_obj["edges"]) >= 14, canvas_obj

            # 2. Two-Way Brain: Instruksi Pribadi & Kamus Koreksi Suara are editable & loaded into AI prompt + aliases
            assert obsidian_notes.note_for_edit("07-Otak-Digidaw/Instruksi/Instruksi Pribadi.md")["ok"]
            inst_p = vault / "07-Otak-Digidaw" / "Instruksi" / "Instruksi Pribadi.md"
            inst_p.write_text(
                "---\ntype: digidaw-instruction\n---\n# Instruksi\n## Aturan & Preferensi Aktif\n- Prioritaskan contoh perintah Arch Linux.\n",
                encoding="utf-8",
            )
            kamus_p = vault / "07-Otak-Digidaw" / "Instruksi" / "Kamus Koreksi Suara.md"
            kamus_p.write_text(
                "---\ntype: digidaw-aliases\n---\n# Kamus\n| Terdengar | Maksud Sebenarnya |\n| --- | --- |\n| kodeks | codex |\n",
                encoding="utf-8",
            )
            with patch("habits.learn_alias", return_value=True) as mock_alias:
                rel_msg = obsidian_notes.obsidian_reload_instructions()
                assert "1 aturan pribadi" in rel_msg and "1 koreksi suara" in rel_msg, rel_msg
                mock_alias.assert_called_with("kodeks", "codex", max_words=4)
            prompt_blk = obsidian_brain.custom_instructions_prompt()
            assert "Arch Linux" in prompt_blk, prompt_blk

            # 3. Executable Playbook SOP (`05-Playbooks/`) parses & enforces routines.understood whitelist
            (vault / "05-Playbooks" / "Fokus Tes.md").write_text(
                "# Fokus Tes\n```digidaw-steps\nmode jangan ganggu\nkecerahan 65\n```\n",
                encoding="utf-8",
            )
            assert obsidian_brain.parse_playbook_steps((vault / "05-Playbooks" / "Fokus Tes.md").read_text()) == ["mode jangan ganggu", "kecerahan 65"]
            with patch("protocols._run_steps", return_value="Playbook jalan.") as mock_run:
                pr = obsidian_notes.obsidian_run_playbook("Fokus Tes")
                assert pr == "Playbook jalan." and mock_run.called, pr
            (vault / "05-Playbooks" / "Bahaya.md").write_text(
                "# Bahaya\n```digidaw-steps\nbalas pesannya oke\n```\n",
                encoding="utf-8",
            )
            bad_pr = obsidian_notes.obsidian_run_playbook("Bahaya")
            assert "tidak diizinkan" in bad_pr, bad_pr

            # 4. Morning briefing line & Weekly review generation
            today_iso = datetime.date.today().isoformat()
            past_iso = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
            (vault / "02-Skills" / "Python.md").write_text(
                f"# Python\n- [ ] Latihan async 📅 {today_iso}\n- [ ] Review PR 📅 {past_iso}\n- [x] Setup venv ✅ {today_iso}\n",
                encoding="utf-8",
            )
            ml = obsidian_notes.morning_tasks_line()
            assert "1 tugas hari ini" in ml and "1 tugas terlambat" in ml, ml
            wr = obsidian_notes.obsidian_weekly_review()
            assert "Review mingguan" in wr and "1 tugas selesai" in wr, wr

            # 5. Live Neural Firing event emitted & Hebbian domain mapping works
            import events
            fired = []
            q = events.subscribe()
            try:
                wrapped = brain._logged(obsidian_notes.obsidian_vault_insights)
                wrapped()
                while not q.empty():
                    fired.append(q.get_nowait())
            finally:
                events.unsubscribe(q)
            assert any(e.get("type") == "neural_fire" and e.get("tool") == "obsidian_vault_insights" and e.get("domain") == "Skill Memori, RAG & Obsidian" for e in fired), fired

            # 6. Voice routes & Gemini schemas for all new tools
            for fn in obsidian_notes.AI_TOOLS:
                assert brain._usable(fn), f"Gemini schema error: {fn.__name__}"
            assert brain._route("buka canvas otak digidaw") == ("obsidian_open_canvas", {})
            assert brain._route("buka instruksi digidaw") == ("obsidian_open_instructions", {})
            assert brain._route("muat ulang instruksi obsidian") == ("obsidian_reload_instructions", {})
            assert brain._route("jalankan playbook Mode Fokus Kerja") == ("obsidian_run_playbook", {"name": "mode fokus kerja"})
            assert brain._route("buat review mingguan di obsidian") == ("obsidian_weekly_review", {})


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
        test_web_click_fullscreen_and_concise_replies,
        test_bluetooth_app_and_unfocused_music_next,
        test_dec6_full_day_usage_fixes,
        test_dec7_morning_log_fixes,
        test_dec7_midday_usage_fixes,
        test_dec9_usage_fixes,
        test_dec14_usage_and_system_fixes,
        test_dec15_health_and_voice_hearing_fixes,
        test_dec16_alarm_100_percent_and_hyprcontrol_settings,
        test_dec17_five_refinements_tts_agents_gesture_hyprcontrol_stt,
        test_dec20_storage_cleanup_full_arch,
        test_dec20_silent_execution_mode,
        test_dec20_five_telemetry_fixes,
        test_dec22_all_stability_and_features,
        test_dec30_obsidian_second_brain_integration,
        test_dec30_obsidian_second_brain_v2,
        test_dec30_obsidian_brain_mirror,
    ]
    for fn in tests:
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
