"""Integration and regression checks for Studio. Always use a clean profile."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

_tmp = tempfile.TemporaryDirectory()
root = Path(_tmp.name)
os.environ["DIGIDAW_RUNTIME_DIR"] = str(root)
os.environ["SDL_AUDIODRIVER"] = "dummy"

import brain
import config
import habits
import hud_server
import memory
import notifications
import protocols
import safety
import settings
import storage
import tts
import workspace_sessions as ws
from digidaw import listening, performance, resilience, studio, workflow


class TestStudio(unittest.TestCase):
    def setUp(self):
        safety.cancel()
        workflow._macro.clear()
        workflow._retry.clear()
        workflow._recent.clear()
        performance._samples.clear()
        performance._sample_times.clear()
        performance._failures.clear()
        self.enterContext(patch.object(config, "ADAPTIVE_LATENCY", True))
        self.enterContext(patch.object(config, "ADAPTIVE_AUDIO", True))
        self.enterContext(patch.object(workflow, "_focus_until", 0.))
        self.enterContext(patch.object(ws, "STATE_FILE", root / (self._testMethodName + ".json")))

    def test_limits_and_latency(self):
        for i in range(150):
            performance.observe("edge_first", i / 100)
        sample = performance.snapshot()["timings"]["edge_first"]
        self.assertEqual((sample["n"], sample["p95"]), (120, 1.43))
        self.assertLess(performance.retry_delay("edge_first", 3.), 3.)
        for _ in range(10):
            performance.observe("qwen_short", .4)
        self.assertEqual(performance.local_timeout(50), 6)
        self.assertEqual(performance.local_timeout(400), config.LOCAL_TIMEOUT_SECONDS)
        for _ in range(3):
            performance.outcome("Ollama", False)
        self.assertTrue(performance.cooling("Ollama"))
        performance.outcome("Ollama", True)
        self.assertFalse(performance.cooling("Ollama"))

    def test_hybrid_latency_recovery_and_quota(self):
        self.enterContext(patch.object(config, "BRAIN_MODE", "hybrid"))
        self.enterContext(patch("stt.stt_engine.online", True, create=True))
        self.enterContext(patch("local_llm.is_cold", return_value=False))
        self.enterContext(patch("llm.configured_keys", return_value=["fake"]))
        candidates = self.enterContext(patch("llm.candidates", return_value=["gemini-test"]))
        local = self.enterContext(patch("brain.ask_local", return_value="lokal"))
        agent = self.enterContext(patch("brain.ask_agent", return_value="online"))
        prompt = "apa itu gravitasi"
        for seconds in (4, 4, .5, 4):
            performance.observe("qwen_short", seconds)
        self.assertEqual(brain._think(prompt), "lokal")
        performance.observe("qwen_short", 4)
        self.assertEqual(brain._think(prompt), "online")
        self.assertEqual(brain._think("buka aplikasi apa saja"), "lokal")
        with patch.object(config, "ADAPTIVE_LATENCY", False):
            self.assertEqual(brain._think(prompt), "lokal")
        with patch.object(config, "BRAIN_MODE", "local"):
            self.assertEqual(brain._think(prompt), "lokal")
        with patch.object(performance.time, "monotonic", return_value=time.monotonic() + 61):
            self.assertEqual(brain._think(prompt), "lokal")
        agent.return_value = None
        self.assertEqual(brain._think(prompt), "lokal")
        local.assert_called_with(prompt, offline=True)
        agent.reset_mock()
        candidates.return_value = []
        self.assertEqual(brain._think(prompt), "lokal")
        local.assert_called_with(prompt, offline=True, tools_only=False)
        local.return_value = None
        self.assertIsNone(brain._think(prompt))
        agent.assert_not_called()
        candidates.return_value = ["gemini-test"]
        local.return_value = "lokal"
        for _ in range(5):
            performance.observe("gemini_first", 7)
        self.assertEqual(brain._think(prompt), "lokal")
        agent.assert_not_called()

    def test_meter_and_device(self):
        listening.select("source A")
        studio.change({"op": "profile", "mode": "pelan"})
        self.assertLess(listening.threshold(140, 2.5), 350)
        listening.select("source B")
        self.assertEqual(listening.profile(), "otomatis")
        listening.select("source A")
        self.assertEqual(listening.profile(), "pelan")
        listening.note(2200, 40, 100, True, 32767)
        self.assertEqual(listening.snapshot()["quality"], "Puncak terlalu tinggi")
        self.assertNotIn("source A", json.dumps(listening.snapshot()))
        self.assertGreater(listening.ending(10, 13, 80, 4), 13)
        self.assertEqual(listening.ending(10, 13, 10, 0), 10)
        with self.assertRaises(ValueError):
            studio.change({"op": "profile", "mode": []})

    def test_filler_and_actual_answer(self):
        engine = tts.tts_engine
        with patch.object(engine, "_answer_start", time.monotonic() - 2, create=True), patch.object(engine, "_saying_filler", True):
            engine._note_answer()
            engine._saying_filler = False
            engine._answer_start = time.monotonic() - 1
            engine._note_answer()
            engine._note_answer()
        self.assertEqual(performance.snapshot()["timings"]["jawaban"]["n"], 1)
        self.assertEqual(performance.snapshot()["timings"]["pengisi"]["n"], 1)

    def test_backup_validation_and_versions(self):
        with patch.object(config, "MOBILE_PIN", "987654"), patch.object(config, "FOLLOWUP_SECONDS", 5):
            for i in range(5, 14):
                config.FOLLOWUP_SECONDS = i
                resilience.checkpoint()
            versions = resilience.versions()
            self.assertEqual(len(versions), 7)
            oldest = versions[-1]["id"]
            self.assertNotIn("987654", (resilience._versions / (oldest+".json")).read_text())
            result = studio.change({"op": "restore", "id": oldest})
            self.assertIn("FOLLOWUP_SECONDS", result["changed"])
            self.assertEqual(config.FOLLOWUP_SECONDS, 7)
            self.assertEqual(config.MOBILE_PIN, "987654")
            with self.assertRaises(ValueError):
                resilience.restore("../settings")
            path = resilience._versions / (resilience.versions()[0]["id"] + ".json")
            path.write_text('{"MOBILE_PIN":"0000"}')
            with self.assertRaises(ValueError):
                resilience.restore(path.stem)

    def test_integrity_is_read_only(self):
        path = config.STATE_DIR / "agenda.json"
        storage.save_json(path, {"events": []})
        self.assertFalse(any("agenda.json" in s for s in resilience.check_data()))
        path.write_text("{}")
        self.assertTrue(any("agenda.json berbeda" in s for s in resilience.check_data()))
        path.write_text("{")
        self.assertTrue(any("agenda.json tidak terbaca" in s for s in resilience.check_data()))
        self.assertEqual(path.read_text(), "{")
        path.unlink()

    def test_exact_memory_and_links(self):
        memory._save([dict(fact="skripsi audio", embedding=[1]), dict(fact="skripsi bisnis")])
        studio.change(dict(op="edit", fact="skripsi audio", replacement="skripsi sensor"))
        self.assertNotIn("embedding", memory._load()[0])
        with self.assertRaises(ValueError):
            studio.change(dict(op="edit", fact="skripsi sensor"))
        with self.assertRaises(ValueError):
            studio.change(dict(op="delete", fact="skripsi"))
        studio.change(dict(op="delete", fact="skripsi bisnis"))
        self.assertEqual(memory.all_facts(), ["skripsi sensor"])
        links = studio.connections([("Memori", "skripsi sensor"), ("Agenda", "sidang skripsi")])
        self.assertEqual(links[0]["topic"], "skripsi")
        json.dumps(studio.context())

    def test_explicit_bookmark(self):
        turn = {"user": "kapan ujian", "reply": "selasa"}
        workflow.handle("simpan percakapan sebagai kuliah", [turn])
        self.assertFalse(workflow.pins())
        safety.confirm()
        self.assertIn("selasa", workflow.handle("lanjutkan percakapan kuliah", []))
        studio.change({"op": "unpin", "name": "kuliah"})
        self.assertFalse(workflow.pins())

    def test_plan_via_brain_and_retry(self):
        first = Mock(side_effect=["Gagal membuka", "Berhasil"])
        timer = Mock(return_value="Timer aktif")
        with patch.dict(brain.TOOL_MAP, open_application=first, set_timer=timer):
            result, _ = brain.process_command("siapkan sesi belajar 25 menit")
            self.assertTrue(safety.has_pending(), result)
            timer.assert_not_called()
            result, _ = brain.process_command("ya")
            self.assertIn("langkah gagal", result)
            self.assertIn("firefox", brain.process_command("ulangi langkah gagal")[0].lower())
            brain.process_command("ya")
            self.assertEqual(first.call_count, 2)
            timer.assert_called_once_with(minutes=25)
            self.assertFalse(workflow._retry)

    def test_voice_macro_confirmation(self):
        with patch.object(protocols, "PROTOCOLS_FILE", root / "macros.json"):
            self.assertIn("rekam", brain.process_command("rekam makro unggul")[0])
            workflow.note_action("type_text", {"text": "private"}, "ok")
            workflow.note_action("open_application", {"name": "terminal"}, "gagal")
            workflow.note_action("set_volume", {"level": 28}, "ok")
            reply, _ = brain.process_command("selesai rekam makro")
            self.assertTrue(safety.has_pending(), reply)
            self.assertNotIn("unggul", protocols.load())
            brain.process_command("ya")
            self.assertEqual(protocols.load()["unggul"]["steps"], [{"tool": "set_volume", "args": {"level": 28}}])
            self.assertIn("unggul", protocols.names())

    def test_round_trip_from_spoken_phrase_to_replayed_action(self):
        seen = []

        def set_volume(level: int):
            seen.append(level)
            return f"Volume {level} persen."

        with patch.dict(brain.TOOL_MAP, set_volume=brain._logged(set_volume)), \
                patch.object(protocols, "PROTOCOLS_FILE", root / "spoken.json"), \
                patch.object(protocols, "_window_ids", return_value=set()), \
                patch.object(protocols, "_browser_is_open", return_value=False), \
                patch("undo.snapshot", return_value=None), patch("brain._think", return_value=None):
            brain.process_command("rekam makro uji suara")
            brain.process_command("atur volume 28 persen")
            self.assertEqual(seen, [28])
            self.assertEqual(workflow.review()["steps"], ["volume 28"])
            brain.process_command("selesai rekam makro")
            self.assertTrue(safety.has_pending())
            brain.process_command("ya")
            self.assertEqual(seen, [28])
            brain.process_command("jalankan rutinitas uji suara")
            self.assertEqual(seen, [28, 28])

    def test_focus_respects_priority(self):
        workflow.handle("fokus pesan 10 menit", [])
        self.assertTrue(workflow.focused())
        with patch.object(notifications, "_chat", return_value=("a", False)), patch.object(notifications, "is_priority", side_effect=lambda m: m["id"] == 1), patch.object(notifications, "call_info", return_value=None):
            messages = [{"read": False, "app": "WhatsApp", "id": i, "at": time.time()} for i in range(2)]
            self.assertEqual(notifications.worth_telling(messages), messages[1:])
        workflow.handle("akhiri fokus pesan", [])
        self.assertFalse(workflow.focused())
        with patch.object(config, "SMART_FOCUS", True):
            self.assertTrue(workflow.focused({"class": "code-oss"}))
            self.assertFalse(workflow.focused({"class": "firefox"}))

    def test_resume_session(self):
        sample = dict(name="Lanjut otomatis", windows=[{"workspace": "1"}], updated_at=time.time(), slug="lanjut-otomatis")
        with patch.object(config, "AUTO_SESSION", True), patch("presence.is_away", return_value=False), patch("presence._locked", return_value=False), patch.object(ws, "capture_current", return_value=sample):
            workflow.capture_session()
            self.assertIn("Lanjut otomatis", workflow.handle("lanjutkan sesi terakhir", []))
            self.assertTrue(safety.has_pending())
            safety.cancel()
            ws._save_all({"lanjut-otomatis": {"name": "Manual"}})
            workflow.capture_session()
            self.assertEqual(ws._load_all()["lanjut-otomatis"]["name"], "Manual")

    def test_command_history_redacts_arguments(self):
        performance.command("lokal", .1, [("type_text", {"text": "private"}, "private")], "private", "voice")
        self.assertNotIn("private", json.dumps(studio.overview()["commands"]))

    def test_adaptive_offline_and_prosody(self):
        import stt
        for _ in range(3):
            performance.outcome("Google STT", False)
        engine = stt.SpeechToText()
        engine.online = True
        with patch.object(stt, "offline_available", return_value=True), \
                patch.object(engine, "_recognize_offline", return_value="lokal"), \
                patch.object(engine, "_google", side_effect=AssertionError("unnecessary upload")):
            self.assertEqual(engine._recognize_smart(None, 1.), "lokal")
            self.assertTrue(engine.online)
        with patch.object(config, "NATURAL_TURN", True), patch.object(config, "EDGE_PITCH", "-2Hz"):
            self.assertEqual(tts._prosody("Sudah?")[1], "+0Hz")
            self.assertEqual(tts._prosody("Sudah.")[1], "-2Hz")

    def test_automatic_profile_marked_only_after_action(self):
        folder = root / "verified"
        with patch.object(resilience, "_versions", folder), patch.object(resilience, "_successful", None), \
                patch.object(config, "FOLLOWUP_SECONDS", 10):
            performance.command("cepat", .1, [("get_time", {}, "ok")], "ok", "hud")
            resilience.checkpoint(automatic=True)
            self.assertTrue(resilience.versions()[0]["verified"])
            config.FOLLOWUP_SECONDS = 15
            resilience.checkpoint(automatic=True)
            self.assertFalse(resilience.versions()[0]["verified"])

    def test_compound_timing(self):
        with patch.object(workflow, "time") as clock:
            workflow.await_window("", "ok", "set_timer", Mock())
            clock.sleep.assert_not_called()
            workflow.await_window("", "ok", "type_text", Mock())
            clock.sleep.assert_called_once_with(1.)

    def test_correction_feedback_and_suggestions(self):
        with patch.object(habits, "learned_aliases", return_value={"koda": "code"}):
            for _ in range(3):
                workflow.note_result("buka koda", "buka code", [("open_application", {}, "ok"), ("set_volume", {}, "ok")], "ok")
            workflow.note_result("buka koda", "buka code", [("open_application", {}, "gagal")], "gagal")
            review = workflow.review()
            self.assertIn(("open_application", "set_volume", 3), review["suggestions"])
            self.assertEqual(review["corrections"][0]["failed"], 1)
            self.assertEqual(review["corrections"][0]["ok"], 3)

    def test_project_is_confirmed_before_run(self):
        import project_builder
        with patch.object(project_builder, "all_projects", return_value=[dict(name="Skripsi", updated=time.time()-86400)]), \
                patch.dict(brain.TOOL_MAP, open_last_project=Mock(return_value="ok")):
            answer = workflow.handle("buka proyek yang kemarin saya kerjakan", [])
            self.assertIn("Skripsi", answer)
            brain.TOOL_MAP["open_last_project"].assert_not_called()
            safety.confirm()
            brain.TOOL_MAP["open_last_project"].assert_called_once_with(project="Skripsi")

    def test_http_access(self):
        req = Mock(path="/api/studio")
        req._host_ok.return_value = req._origin_ok.return_value = True
        req._token_ok.return_value = False
        req._json.side_effect = lambda code, doc: code
        self.assertEqual(hud_server._Handler.do_GET(req), 401)
        self.assertEqual(hud_server._Handler.do_POST(req), 403)
        req._token_ok.return_value = True
        for view in ("overview", "versions", "meter", "memory"):
            req.path = "/api/studio?view=" + view
            self.assertEqual(hud_server._Handler.do_GET(req), 200)


if __name__ == "__main__":
    result = unittest.main(exit=False)
    if result.result.wasSuccessful():
        print("semua lulus")
    else:
        raise SystemExit(1)
