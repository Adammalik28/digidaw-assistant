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
    ]
    for fn in tests:
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
