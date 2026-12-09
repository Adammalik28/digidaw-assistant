"""Tests for Digidaw UX & Intelligence Leap:
1. AT-SPI2 Fast Click (Tier 0.5) & Hybrid Screen Agent local _aim_local()
2. End-to-End Sentence Streaming TTS across Gemini & RAG (brain.stream_gemini, rag_skills._ask)
3. Per-App Gesture Mouse Profiles + Deep-Idle Battery Throttle
4. Offline Semantic Memory & SQLite FTS5 + Embedding Document RAG (local_rag)
5. Voice Approval & Test Execution for Terminal Coding Agents (agent_monitor)
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_monitor  # noqa: E402
import ai_skills  # noqa: E402
import atspi_bridge  # noqa: E402
import brain  # noqa: E402
import fast_click  # noqa: E402
import gesture_mouse  # noqa: E402
import hud_server  # noqa: E402
import llm  # noqa: E402
import local_llm  # noqa: E402
import local_rag  # noqa: E402
import memory  # noqa: E402
import pc_control  # noqa: E402
import rag_skills  # noqa: E402
import safety  # noqa: E402
import screen_agent  # noqa: E402
import tts  # noqa: E402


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


def test_atspi_fast_click_and_hybrid_screen_agent():
    nodes = [
        {"name": "Settings Gear", "desc": "Open application settings", "role": "push button",
         "actions": ["click"], "x": 1800, "y": 40, "w": 36, "h": 36, "action_ref": {"app_idx": 0, "path": [1], "action_idx": 0}},
        {"name": "Hapus Akun", "desc": "", "role": "push button",
         "actions": ["click"], "x": 400, "y": 500, "w": 120, "h": 40, "action_ref": None},
        {"name": "Skip Ad", "desc": "", "role": "button",
         "actions": ["press"], "x": 1600, "y": 800, "w": 90, "h": 34, "action_ref": None},
    ]
    hit = atspi_bridge.find_node(["settings"], nodes=nodes)
    assert hit is not None and hit["x"] == 1818 and hit["y"] == 58 and hit["source"] == "atspi", hit

    # Window-relative AT-SPI coordinates normalize cleanly onto global Hyprland layout
    rel_node = {"name": "Submit", "desc": "", "role": "push button", "actions": ["click"], "x": 100, "y": 50, "w": 80, "h": 30}
    pt = atspi_bridge._resolve_layout_point(rel_node, win_rect=(800.0, 200.0, 600.0, 400.0))
    assert pt == (940, 265), pt

    # fast_click Tier 0.5 clicks Settings icon via AT-SPI2 without taking a screenshot!
    clicked = []
    cap_calls = []
    with (
        replaced(fast_click, _active_window_info=lambda hide_own=True: {"pid": 123, "win_class": "firefox", "title": "App", "rect": (0, 0, 1920, 1080), "is_browser": True, "raw": {}}),
        replaced(atspi_bridge, fetch_nodes=lambda **kw: nodes),
        replaced(pc_control, click=lambda x, y, button="left", double=False: clicked.append((x, y, button, double)),
                 front_window=lambda: "0x1",
                 focused_picture=lambda **kw: cap_calls.append(1) or (None, {})),
    ):
        res = fast_click.click_target("ikon settings")
        assert res and "sudah diklik" in res.lower(), res
        assert clicked == [(1818, 58, "left", False)], clicked
        assert cap_calls == [], "AT-SPI2 click should not even need screenshot capture"

        # Destructive button via AT-SPI2 stays strictly safety-guarded!
        res_del = fast_click.click_target("tombol hapus akun")
        assert safety.has_pending() and "hapus" in res_del.lower(), res_del
        safety.cancel()

    # Hybrid screen_agent._aim skips cloud Vision _aim call when AT-SPI2 locates target cleanly
    vision_calls = []
    with (
        replaced(fast_click, _active_window_info=lambda hide_own=True: {"pid": 123, "win_class": "firefox", "title": "App", "rect": (0, 0, 1920, 1080), "is_browser": True, "raw": {}}),
        replaced(atspi_bridge, fetch_nodes=lambda **kw: nodes),
        replaced(pc_control, _latest={"picture": None, "monitor": {"x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0}}),
        replaced(llm, generate=lambda *a, **kw: vision_calls.append(1) or '{"ada": true, "x": 500, "y": 500}'),
    ):
        step = {"aksi": "klik", "x": 930.0, "y": 55.0, "sasaran": "ikon settings", "langkah": "klik settings"}
        screen_agent._aim(step)
        assert vision_calls == [], f"Expected 0 cloud Vision calls on AT-SPI aim hit, got {vision_calls}"
        assert step["tulisan"] == "Settings Gear" and step["aim_source"] == "atspi", step


def test_end_to_end_sentence_streaming_tts():
    fed: list[str] = []

    class FakeLive:
        covered = False

        def feed(self, text: str):
            fed.append(text)

        def flush(self):
            fed.append("<FLUSH>")

    fake_live = FakeLive()

    def mock_gen(contents, system_instruction=None, max_tokens=600, temperature=0.4):
        return "Kalimat pertama layar sudah tampak jelas. Kalimat kedua juga langsung terbaca."

    from PIL import Image
    img = Image.new("RGB", (120, 80), (10, 20, 30))
    import io
    buf = io.BytesIO()
    img.save(buf, "JPEG")

    brain.set_live(fake_live)
    try:
        with replaced(llm, generate=mock_gen), replaced(ai_skills, _capture_screen=lambda: buf.getvalue()):
            out = ai_skills.analyze_screen("apa ini")
        assert "Kalimat pertama" in out and fake_live.covered is True
        assert any("Kalimat pertama" in c for c in fed) and fed[-1] == "<FLUSH>", fed

        # RAG _ask should stream LISAN and hold back LENGKAP markdown!
        fed.clear()
        fake_live.covered = False

        def mock_rag_gen(contents, system_instruction=None, max_tokens=1800, temperature=0.4):
            return (
                "LISAN: Ini adalah panduan jaringan komputer tentang TCP dan UDP.\n"
                "LENGKAP: ## Rincian Lengkap\n- TCP berorientasi koneksi."
            )

        with replaced(llm, generate=mock_rag_gen):
            spoken, full = rag_skills._ask(
                "file apa ini", "modul.pdf", "dokumen PDF",
                {"text": "[Halaman 1]\nTCP vs UDP", "meta": {"pages": "1"}, "images": []},
                info_mode=True,
                prefix="Ini modul.pdf, 1 halaman.",
            )
        joined = "".join(fed)
        assert "Ini modul.pdf" in joined and "TCP dan UDP" in joined, joined
        assert "Rincian Lengkap" not in joined and fake_live.covered is True, joined
        assert "Rincian Lengkap" in full and "TCP dan UDP" in spoken
    finally:
        brain.set_live(None)


def test_gesture_per_app_profiles_and_routes():
    assert gesture_mouse.detect_app_profile("libreoffice-impress", "Bab 1 - Impress") == "presentation"
    assert gesture_mouse.detect_app_profile("firefox", "Slide Deck - Google Slides") == "presentation"
    assert gesture_mouse.detect_app_profile("org.kde.okular", "skripsi.pdf") == "presentation"
    assert gesture_mouse.detect_app_profile("firefox", "Lofi Radio - YouTube") == "media"
    assert gesture_mouse.detect_app_profile("mpv", "film.mkv") == "media"
    assert gesture_mouse.detect_app_profile("firefox", "GitHub - Pull Requests") == "browser"
    assert gesture_mouse.detect_app_profile("kitty", "~") == "desktop"

    assert gesture_mouse.TARGET_DEEP_IDLE_FPS <= 3.0 < gesture_mouse.TARGET_IDLE_FPS < gesture_mouse.TARGET_ACTIVE_FPS

    # Check voice routes & HUD action
    assert brain._route("profil gestur presentasi") == ("gesture_profile", {"profile": "presentasi"})
    assert brain._route("profil gestur otomatis") == ("gesture_profile", {"profile": "otomatis"})

    sent_keys = []
    dispatched = []
    import linux_desktop as ld
    with (
        replaced(ld, _hypr_json=lambda *a: {"class": "firefox", "title": "Deck.pdf", "address": "0x1"},
                 send_keys=lambda keys, addr=None: sent_keys.append((keys, addr)) or True,
                 dispatch=lambda *a: dispatched.append(a) or True),
    ):
        msg = gesture_mouse.set_profile("auto")
        assert "presentasi" in msg.lower(), msg
        gesture_mouse._run_digidaw_shortcut(("workspace_delta", 1))
        assert (["right"], "0x1") in sent_keys, sent_keys
        assert gesture_mouse.status()["last_action"] == "Slide Berikutnya"

        sent_keys.clear()
        gesture_mouse.set_profile("browser")
        gesture_mouse._run_digidaw_shortcut(("workspace_delta", -1))
        assert (["ctrl", "shift", "tab"], "0x1") in sent_keys, sent_keys

        gesture_mouse.set_profile("auto")


def test_offline_semantic_memory_and_local_rag():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        mem_file = root / "mem.json"
        sem_file = root / "mem_sem.json"
        notes_dir = root / "notes"
        docs_dir = root / "docs"
        db_file = root / "knowledge.db"
        notes_dir.mkdir()
        docs_dir.mkdir()

        # Real markdown note & PDF-style document on TCP vs UDP
        (notes_dir / "catatan_kuliah.md").write_text(
            "# Catatan Pertemuan 4\nJadwal bimbingan skripsi dipindahkan ke hari Kamis jam 10 pagi.\n",
            encoding="utf-8",
        )
        (docs_dir / "materi_jaringan.txt").write_text(
            "[Halaman 12]\nProtokol TCP bersifat connection-oriented dengan jaminan urutan paket dan retransmission.\n"
            "Sebaliknya protokol UDP bersifat connectionless tanpa jaminan pengiriman namun latensinya sangat rendah.\n",
            encoding="utf-8",
        )

        import system_control as sc
        with (
            replaced(memory, MEMORY_FILE=mem_file, SEMANTIC_FILE=sem_file),
            replaced(local_rag, INDEX_DB=db_file),
            replaced(sc, _notes_dir=lambda: notes_dir),
            replaced(local_llm, available=lambda: False),
            replaced(llm, get_client=lambda: None),
        ):
            memory.add("saya alergi udara dingin dan kopi hitam")
            msg_idx = local_rag.index_local_knowledge(str(docs_dir))
            assert "1 dokumen" in msg_idx or "siap dicari offline" in msg_idx, msg_idx

            st_msg = local_rag.knowledge_index_status()
            assert "1 dokumen" in st_msg and "1 catatan" in st_msg, st_msg

            # Search hits document completely offline even without any LLM running!
            ans_tcp = local_rag.search_local_knowledge("apa beda TCP dan UDP")
            assert "materi_jaringan.txt" in ans_tcp and "Halaman 12" in ans_tcp, ans_tcp

            # Mock Ollama local synthesis to confirm offline summarization + citations
            with (
                replaced(local_llm, available=lambda: True),
                replaced(local_llm, generate=lambda sys_p, u_p, **kw: "Menurut catatan_kuliah.md, jadwal bimbingan pindah ke Kamis jam 10 pagi."),
            ):
                ans_note = local_rag.search_local_knowledge("kapan jadwal bimbingan skripsi")
                assert "Kamis jam 10 pagi" in ans_note, ans_note
                assert rag_skills._last["file"].endswith("catatan_kuliah.md"), rag_skills._last

        # Check voice routes
        assert brain._route("indeks dokumen saya") == ("index_local_knowledge", {"folder": ""})
        assert brain._route("status indeks dokumen") == ("knowledge_index_status", {})
        assert brain._route("cari di dokumen saya tentang TCP dan UDP") == (
            "search_local_knowledge", {"query": "tcp dan udp"}
        )


def test_agent_voice_approval_and_test_dispatch():
    saved_sessions = dict(agent_monitor._sessions)
    saved_announce = agent_monitor.ANNOUNCE
    saved_pending = dict(agent_monitor._pending_approval)
    try:
        agent_monitor._sessions.clear()
        agent_monitor._pending_approval.clear()
        agent_monitor._last_announce_at = 0.0
        safety._pending = None
        spoken = []
        agent_monitor.ANNOUNCE = lambda text, level="info", **kw: spoken.append((text, level, kw))

        with (
            patch.object(agent_monitor, "_user_looking_at_terminal", return_value=False),
            patch.object(agent_monitor, "_quiet_voice_blocked", return_value=False),
            patch("presence.is_away", return_value=False),
        ):
            res = agent_monitor.on_external_event({
                "agent": "Antigravity",
                "project": "digidaw",
                "workspace": "4",
                "hwnd": "0xdead",
                "status": "waiting",
                "prompt": "Jalankan rm build cache dan rebuild?",
                "approve_text": "y",
            })
            assert res["state"] == "waiting"
            time.sleep(0.15)
        assert spoken and "menunggu konfirmasi" in spoken[0][0], spoken
        assert safety.has_pending()

        # Voice route checks
        assert brain._route("setujui Antigravity") == ("respond_to_agent", {"decision": "approve", "agent": "antigravity"})
        assert brain._route("tolak Claude") == ("respond_to_agent", {"decision": "reject", "agent": "claude"})
        assert brain._route("jalankan test di Antigravity") == ("respond_to_agent", {"decision": "test", "agent": "antigravity"})
        assert brain._route("balas ke agen lanjutkan ke tahap 2") == (
            "respond_to_agent", {"decision": "reply", "agent": "", "message": "lanjutkan ke tahap 2"}
        )

        # Deliver approval + run test without touching host clipboard or Hyprland
        delivered = []
        with patch.object(agent_monitor, "_deliver_to_terminal", side_effect=lambda sess, text="", **kw: delivered.append((sess["brand"], text, kw)) or True):
            r_app = agent_monitor.respond_to_agent("approve", "antigravity")
            assert "Persetujuan dikirim ke Antigravity" in r_app, r_app
            assert not safety.has_pending(), "Stale approval safety prompt must be cleared on explicit respond_to_agent"
            r_tst = agent_monitor.respond_to_agent("test", "antigravity")
            assert "Menjalankan tes" in r_tst and delivered[-1][1], (r_tst, delivered)
        assert delivered[0][:2] == ("Antigravity", "y"), delivered
    finally:
        agent_monitor._sessions.clear()
        agent_monitor._sessions.update(saved_sessions)
        agent_monitor._pending_approval.clear()
        agent_monitor._pending_approval.update(saved_pending)
        agent_monitor.ANNOUNCE = saved_announce
        safety._pending = None


if __name__ == "__main__":
    for fn in (
        test_atspi_fast_click_and_hybrid_screen_agent,
        test_end_to_end_sentence_streaming_tts,
        test_gesture_per_app_profiles_and_routes,
        test_offline_semantic_memory_and_local_rag,
        test_agent_voice_approval_and_test_dispatch,
    ):
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
