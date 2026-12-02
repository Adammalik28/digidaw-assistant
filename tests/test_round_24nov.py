"""24 Nov: regression tests for real-world bugs audited from the 20-24 Nov live logs.
1. local_stt VRAM guard, tiny-on-GPU fallback, GC + exponential backoff (stops 21x CUDA OOM thrashing & RAM bloat).
2. agenda._due_now(catch_up=True) skips stale 'Besok ...' reminders on the event day itself; 'bulan ini Indonesia ...' not hijacked.
3. core.on_heard applies voiceprint to unaddressed non-command speech during a voice-triggered arm & strips 'tidak digital ...'.
4. tts isolates background cache warming from live prefetch_link, tightens prefetch first_timeout, and uses warm primary link when chunk 0 is cached.
5. web_agent cools down Yahoo after 500s and falls back to open APIs (Wikipedia / Google News RSS) instead of returning 0 pages.
6. oscompat.open_url, main._relaunch (--no-block), and project_builder.open_terminal keep firefox/kitty/systemctl out of digidaw.service cgroup.
7. persona.announcement deduplicates vocative title after subject title; notifications._name cleans generic Discord bot senders; routes accepts offline 'Nyolakan/Naikkan wifi'.
8. storage.py checkpoints SQLite WAL periodically and truncates cleanly on exit.
Strictly offline: no real audio, network, GPU, clipboard, lamps, or user state file writes."""
import ast
import datetime
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(__file__))

import agenda
import brain
import config
import core
import local_stt
import notifications
import oscompat
import persona
import project_builder
import safety
import storage
import stt
import tts
import voiceprint
import web_agent
from test_round_11nov import replaced

T = config.USER_TITLE


def test_local_stt_vram_guard_and_backoff():
    calls = []

    class FakeModel:
        def __init__(self, path, device="cpu", compute_type="int8", cpu_threads=4):
            calls.append((Path(path).name, device))
            self.device = device

        def transcribe(self, samples, **kw):
            return [], None

    fake_fw = SimpleNamespace(WhisperModel=FakeModel)

    # 1. Free VRAM below GPU_MIN_FREE_MB_TINY (260 MiB): must skip CUDA entirely and go straight to CPU
    calls.clear()
    with replaced(local_stt, _models={}, _gate_on_gpu={},
                  _gpu={"down_until": 0.0, "fails": 0, "base_oom": 0, "gpu_since": 0.0},
                  _cuda_ok=lambda: True, _free_gpu_mb=lambda: 260, available=lambda s="tiny": True):
        with replaced(sys, modules={**sys.modules, "faster_whisper": fake_fw}):
            m = local_stt._model(local_stt.GATE_MODEL)
            assert m.device == "cpu" and calls == [("whisper-tiny", "cpu")], calls
            assert local_stt._gpu.get("on_cpu") is True and local_stt._gpu["down_until"] > time.time()

    # 2. Free VRAM between TINY and BASE (500 MiB): picks whisper-tiny on GPU instead of OOM-prone base
    calls.clear()
    with replaced(local_stt, _models={}, _gate_on_gpu={},
                  _gpu={"down_until": 0.0, "fails": 0, "base_oom": 0, "gpu_since": 0.0},
                  _cuda_ok=lambda: True, _free_gpu_mb=lambda: 500, available=lambda s="tiny": True):
        with replaced(sys, modules={**sys.modules, "faster_whisper": fake_fw}):
            m = local_stt._model(local_stt.GATE_MODEL)
            assert m.device == "cuda" and calls == [("whisper-tiny", "cuda")], calls

    # 3. Repeated _to_cpu applies exponential backoff (30m -> 60m) and increments base_oom
    gpu_state = {"down_until": 0.0, "fails": 0, "base_oom": 0, "gpu_since": 0.0}
    with replaced(local_stt, _models={"tiny": object()}, _gate_on_gpu={"size": "base"}, _gpu=gpu_state):
        t0 = time.time()
        local_stt._to_cpu(RuntimeError("CUDA failed with error out of memory"))
        assert gpu_state["base_oom"] == 1 and gpu_state["fails"] == 1
        wait1 = gpu_state["down_until"] - t0
        assert 29 * 60 <= wait1 <= 31 * 60, wait1
    with replaced(local_stt, _models={"tiny": object()}, _gate_on_gpu={"size": "base"}, _gpu=gpu_state):
        t1 = time.time()
        local_stt._to_cpu(RuntimeError("CUDA failed with error out of memory"))
        assert gpu_state["base_oom"] == 2 and gpu_state["fails"] == 2
        wait2 = gpu_state["down_until"] - t1
        assert 59 * 60 <= wait2 <= 61 * 60, wait2


def test_agenda_skips_stale_besok_on_event_day_and_indonesia_question():
    # On Monday 23 Nov 08:44, an all-day event 'kuliah' on 23 Nov with remind_days=1 must NOT say "Besok kuliah..."
    fake_now = datetime.datetime(2026, 11, 23, 8, 44, 0)

    class FakeDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now

    ev = {"id": "k1", "title": "kuliah", "date": "2026-11-23", "time": "", "yearly": False, "remind_days": 1}
    notified = set()
    with replaced(agenda, _events=[ev], _notified=notified, _today=lambda: fake_now.date()), \
         replaced(agenda.datetime, datetime=FakeDateTime), \
         replaced(agenda.jadwal_kuliah, due_reminders=lambda n: []):
        due = agenda._due_now(catch_up=True)
    texts = [t for _, t, _, _ in due]
    assert len(texts) == 1 and "Hari ini kuliah" in texts[0], texts
    assert not any("Besok" in t for t in texts), texts
    assert "k1|2026-11-23|before1" in notified

    # General question about Indonesia must NOT be hijacked by personal agenda
    with replaced(agenda, _events=[ev], _draft={}, _delete_draft={}):
        assert agenda.handle("bulan ini Indonesia ada acara apa saja") is None


def test_core_voiceprint_blocks_weak_bystander_during_voice_arm_and_tidak_digital():
    # "tidak digital buka sistem" strips the misheard wake lead -> routes to show_hud
    cleaned = core.after_misheard_name("tidak digital buka sistem")
    assert cleaned == "buka sistem", cleaned
    assert brain._route(cleaned) == ("show_hud", {})

    # During a voice-triggered armed window (_armed_loose=False), bystander gibberish (voice=0.21) is dropped
    c = core.DigidawCore.__new__(core.DigidawCore)
    c.shutdown = threading.Event()
    c.paused_until = 0.0
    c.brief = None
    c._hushed_at = 0.0
    c._doubted_at = 0.0
    c._early_armed_at = 0.0
    c._early_by_sound = False
    c._armed_loose = False
    c._loose_rejected = False
    c._awaiting_command = True
    c._ting_how = "suara"
    c._ting_undone = False
    c.armed_until = time.time() + 10
    c.followup_until = 0.0
    c._followup_only = None
    c._pending_verb = None
    c._pending_lamp = 0.0
    c._pending_screen = 0.0
    c._last_command = ("", 0.0)
    c._unasked = False
    c._unsure = False
    submitted = []

    class DummyDone:
        def wait(self):
            return None

    c.submit = lambda text, source="voice": (submitted.append((text, source)) or DummyDone())
    c._voice = lambda s, e: (0.21, None)
    c._learn_voice = lambda *a, **kw: None
    c._media_word = lambda text: False

    now = time.time()
    safety.cancel()
    with replaced(voiceprint, not_mine=lambda score: score is not None and score < 0.33), \
         replaced(core.events, state={"dictation": False}), \
         replaced(core.metrics, count=lambda *a, **kw: None, timing=lambda *a, **kw: None), \
         replaced(core.events, emit=lambda *a, **kw: None):
        # 1. Bystander gibberish during voice arm: DROPPED
        c.on_heard("Kira lagu, bukaan yang bad-buai", now - 1.5, now - 0.1)
        assert not submitted, f"bystander chatter should have been dropped: {submitted}"
        # 2. Gibberish with trailing alias ("Gak, gak, gak. digital"): DROPPED
        c.on_heard("Gak, gak, gak. digital", now - 1.5, now - 0.1)
        assert not submitted, f"trailing alias chatter should have been dropped: {submitted}"
        # 3. Known fast command ("buka terminal") even with hoarse voice 0.21: STILL OBEYED
        c.on_heard("buka terminal", now - 1.0, now - 0.1)
        assert submitted == [("buka terminal", "voice")], submitted
        # 4. Hotkey/Esc arm (_ting_how="esc") with free-form phrase: STILL OBEYED
        submitted.clear()
        c._ting_how = "esc"
        c.armed_until = time.time() + 10
        c.on_heard("ceritakan tentang kucing", now - 1.0, now - 0.1)
        assert submitted == [("ceritakan tentang kucing", "voice")], submitted


def test_tts_prefetch_uses_warm_link_for_cached_first_and_background_isolated():
    eng = tts.NeuralVoice.__new__(tts.NeuralVoice)
    eng._stop = threading.Event()
    eng._answer_cut = False
    eng._answer_voice = "edge"
    link_calls = []
    race_calls = []

    class FakeLink:
        def __init__(self, label):
            self.label = label

        def stream(self, text, voice, on_chunk, first_timeout=3.0, should_stop=None, timeout=20):
            link_calls.append((self.label, text, first_timeout))
            on_chunk(b"MP3DATA")

    async def fake_race(text, on_chunk, stoppable=True):
        race_calls.append(text)
        on_chunk(b"RACEDATA")

    eng.link = FakeLink("primary")
    eng.prefetch_link = FakeLink("prefetch")
    eng._race_stream = fake_race
    eng._voice_for = lambda t: "id-ID-ArdiNeural"

    with tempfile.TemporaryDirectory() as tmp:
        p1 = Path(tmp) / "bg.mp3"
        eng._synth_edge("Halo latar belakang.", p1, timeout=10, use_link=None)
        assert not link_calls and race_calls == ["Halo latar belakang."], (link_calls, race_calls)

        p2 = Path(tmp) / "pf.mp3"
        eng._synth_edge("Kalimat dua.", p2, timeout=10, use_link=False)
        assert link_calls == [("prefetch", "Kalimat dua.", tts.PREFETCH_FIRST_TIMEOUT)], link_calls
        assert tts.PREFETCH_FIRST_TIMEOUT < tts.NEXT_SENTENCE_WAIT

        # _speak_chunks passes use_link=True for chunk 1 when chunk 0 is cached on disk
        ahead_args = []
        eng._is_cached = lambda c: c == "Kalimat satu."
        eng._begin_answer = lambda n: None
        eng._fetch_ahead = lambda text, use_link=False: (ahead_args.append((text, use_link)) or (None, False))
        eng._speak_one = lambda chunk, prefetched=None, late=None: None
        eng._note_gap = lambda s: None
        eng._speak_chunks(["Kalimat satu.", "Kalimat dua.", "Kalimat tiga."])
        assert ahead_args == [("Kalimat dua.", True), ("Kalimat tiga.", False)], ahead_args


def test_web_agent_yahoo_cooldown_and_open_api_fallback():
    # 1. Two consecutive Yahoo 500 queries activate cooldown so the 3rd query skips HTTP entirely
    yahoo_hits = []

    class Resp500:
        status_code = 500
        text = ""

    with replaced(web_agent, _yahoo_down={"fails": 0, "until": 0.0}), \
         replaced(web_agent.time, sleep=lambda s: None), \
         replaced(web_agent.requests, get=lambda url, **kw: (yahoo_hits.append(url) or Resp500())):
        assert web_agent._yahoo_search("uji satu") == []
        assert len(yahoo_hits) == 3 and web_agent._yahoo_down["fails"] == 1
        assert web_agent._yahoo_search("uji dua") == []
        assert len(yahoo_hits) == 6 and web_agent._yahoo_down["until"] > time.time()
        assert web_agent._yahoo_search("uji tiga") == []
        assert len(yahoo_hits) == 6, "third query should skip Yahoo during cooldown"

    # 2. When Yahoo=500 and Bing returns empty/off-topic HTML, search_links falls back to Wikipedia + Google News RSS
    class FakeResp:
        def __init__(self, status=200, text="", data=None):
            self.status_code, self.text, self._data = status, text, data

        def json(self):
            return self._data or {}

    wiki_extract = "Syarat pernikahan resmi di Indonesia meliputi pencatatan di KUA atau catatan sipil. " * 8
    rss_xml = (
        "<rss><channel>"
        "<item><title>Syarat nikah di Indonesia terbaru di KUA 2026</title><pubDate>Mon, 23 Nov 2026 08:00:00 GMT</pubDate></item>"
        "<item><title>Prosedur pencatatan nikah resmi di catatan sipil Indonesia lengkap</title><pubDate>Mon, 23 Nov 2026 09:00:00 GMT</pubDate></item>"
        "<item><title>Dokumen penting untuk syarat nikah di KUA bagi calon pengantin Indonesia</title><pubDate>Mon, 23 Nov 2026 10:00:00 GMT</pubDate></item>"
        "<item><title>Panduan daftar nikah online resmi Kementerian Agama Republik Indonesia</title><pubDate>Mon, 23 Nov 2026 11:00:00 GMT</pubDate></item>"
        "</channel></rss>"
    )

    def fake_get(url, params=None, **kw):
        if "search.yahoo.com" in url:
            return FakeResp(500, "")
        if "bing.com" in url:
            return FakeResp(200, "<html></html>")
        if "id.wikipedia.org/w/api.php" in url:
            if (params or {}).get("list") == "search":
                return FakeResp(200, data={"query": {"search": [{"title": "Pernikahan di Indonesia", "snippet": "Syarat nikah resmi di Indonesia"}]}})
            return FakeResp(200, data={"query": {"pages": {"1": {"extract": wiki_extract}}}})
        if "en.wikipedia.org/w/api.php" in url:
            return FakeResp(200, data={"query": {"search": []}})
        if "news.google.com/rss/search" in url:
            return FakeResp(200, rss_xml)
        return FakeResp(404, "")

    with replaced(web_agent, _yahoo_down={"fails": 0, "until": 0.0}, is_public=lambda u: True), \
         replaced(web_agent.time, sleep=lambda s: None), \
         replaced(web_agent.requests, get=fake_get):
        links = web_agent.search_links("syarat nikah di Indonesia")
        assert any("id.wikipedia.org/wiki/Pernikahan_di_Indonesia" in u for u in links), links
        assert any("news.google.com/rss/search" in u for u in links), links
        w_title, w_text = web_agent._fetch("https://id.wikipedia.org/wiki/Pernikahan_di_Indonesia")
        assert "Wikipedia" in w_title and "KUA" in w_text, (w_title, w_text)
        g_title, g_text = web_agent._fetch(next(u for u in links if "news.google.com" in u))
        assert "Google News" in g_title and "KUA" in g_text and len(g_text) >= 200, (g_title, g_text)


def _load_main_relaunch(ns: dict):
    """Extract main._relaunch without importing main.py (whose top level runs _single_instance)."""
    src = (Path(__file__).resolve().parent.parent / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_relaunch")
    mod = ast.Module(body=[fn], type_ignores=[])
    exec(compile(mod, "main.py", "exec"), ns)
    return ns["_relaunch"]


def test_cgroup_scoping_open_url_systemctl_and_project_terminal():
    # 1. oscompat.open_url uses scope_cmd(["xdg-open", url]) on Linux when webbrowser.open is unpatched
    popen_calls = []
    with replaced(oscompat, IS_LINUX=True, _ORIG_WEBBROWSER_OPEN=oscompat._webbrowser.open,
                  scope_cmd=lambda cmd, force=False: ["systemd-run", "--user", "--scope", *cmd],
                  detached=lambda: {"start_new_session": True}), \
         replaced(oscompat.shutil, which=lambda x: "/usr/bin/xdg-open" if x == "xdg-open" else None), \
         replaced(oscompat.subprocess, Popen=lambda cmd, **kw: popen_calls.append(cmd)):
        oscompat.open_url("https://example.com")
    assert popen_calls == [["systemd-run", "--user", "--scope", "xdg-open", "https://example.com"]], popen_calls

    # 2. oscompat.open_url still respects monkeypatched webbrowser.open in tests
    mocked = []
    with replaced(oscompat._webbrowser, open=lambda url: mocked.append(url)):
        oscompat.open_url("https://example.org")
    assert mocked == ["https://example.org"], mocked

    # 3. main._relaunch passes --no-block to systemctl --user restart
    sys_calls = []
    relaunch = _load_main_relaunch({
        "sys": SimpleNamespace(executable="/usr/bin/python3", argv=["main.py"]),
        "os": os,
        "NO_CONSOLE": True,
        "BASE": "/tmp",
        "oscompat": SimpleNamespace(detached=lambda: {}, user_env=lambda: {}),
        "_systemd_unit": lambda: "digidaw.service",
        "subprocess": SimpleNamespace(Popen=lambda cmd, **kw: sys_calls.append(cmd)),
    })
    relaunch()
    assert sys_calls == [["systemctl", "--user", "--no-block", "restart", "digidaw.service"]], sys_calls

    # 4. project_builder.open_terminal scopes terminal command on Linux
    pb_calls = []
    import linux_desktop as ld
    with replaced(project_builder, _servers={}), \
         replaced(ld, terminal_argv=lambda cwd, cmd, title: ["kitty", "--title", title, "bash", "-lc", cmd]), \
         replaced(project_builder.oscompat, scope_cmd=lambda cmd, force=False: ["systemd-run", "--user", "--scope", *cmd],
                  user_env=lambda: {}), \
         replaced(project_builder.subprocess, Popen=lambda cmd, **kw: (pb_calls.append(cmd) or SimpleNamespace(pid=123))):
        project_builder.open_terminal("npm run dev", Path("/tmp"), "Demo")
    assert pb_calls and pb_calls[0][:4] == ["systemd-run", "--user", "--scope", "kitty"], pb_calls


def test_persona_announcement_dedups_title_and_discord_bot_and_wifi_typo():
    # Double title after subject T must be deduplicated
    for sample in (
        f"Selama 3 jam {T} pergi: Pengisi daya dicabut. Baterai 100 persen, {T}.",
        f"Senang {T} sudah kembali. Lampu kamar sudah aku nyalakan kembali, {T}.",
    ):
        for _ in range(8):
            out = persona.announcement(sample, "info")
            count = len(out.split(T)) - 1
            assert count <= 1, (sample, out)

    # Generic Discord bot name -> "server <ServerName>", named bots/real users stay "<User> di <ServerName>"
    assert notifications._name({"app": "discord", "summary": "Notification (#alerts, Meta4sec)", "body": "x"}) == "server Meta4sec"
    assert notifications._name({"app": "discord", "summary": "Webhook (#info, Coding)", "body": "x"}) == "server Coding"
    assert notifications._name({"app": "discord", "summary": "NotifyMe (#info, IMPORTANT)", "body": "x"}) == "NotifyMe di IMPORTANT"
    assert notifications._name({"app": "discord", "summary": "Budi (#umum, Meta4sec)", "body": "x"}) == "Budi di Meta4sec"

    # Offline Whisper WiFi typos route to wifi_power(on=True)
    assert brain._route("Nyolakan wifi") == ("wifi_power", {"on": True})
    assert brain._route("Naikkan wifi") == ("wifi_power", {"on": True})


def test_storage_wal_checkpoint_and_close():
    with tempfile.TemporaryDirectory() as tmp:
        db_file = Path(tmp) / "test.db"
        with replaced(storage, DB_PATH=db_file, _db_conn=None, _db_writes=0, WAL_CHECKPOINT_EVERY=5):
            for i in range(6):
                storage.db_set(f"k{i}", {"v": i})
            assert storage.db_get("k5") == {"v": 5}
            storage.checkpoint("TRUNCATE")
            storage.close_db()
            assert storage._db_conn is None
            assert storage.db_get("k5") == {"v": 5}
            storage.close_db()


if __name__ == "__main__":
    for fn in (
        test_local_stt_vram_guard_and_backoff,
        test_agenda_skips_stale_besok_on_event_day_and_indonesia_question,
        test_core_voiceprint_blocks_weak_bystander_during_voice_arm_and_tidak_digital,
        test_tts_prefetch_uses_warm_link_for_cached_first_and_background_isolated,
        test_web_agent_yahoo_cooldown_and_open_api_fallback,
        test_cgroup_scoping_open_url_systemctl_and_project_terminal,
        test_persona_announcement_dedups_title_and_discord_bot_and_wifi_typo,
        test_storage_wal_checkpoint_and_close,
    ):
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
