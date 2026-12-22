"""Local regression tests for command cost, learning, speech, sources and latency."""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

_tmp = tempfile.TemporaryDirectory()
os.environ.update(DIGIDAW_RUNTIME_DIR=_tmp.name, SDL_AUDIODRIVER="dummy")

import brain
import config
import core
import experience
import habits
import local_llm
import local_router
import safety
import tts
import web_agent as web
from digidaw import performance, studio, workflow


class Responses(unittest.TestCase):
    def setUp(self):
        safety.cancel()
        self.enterContext(patch.object(experience, "_items", []))
        self.enterContext(patch.object(experience, "_lookup_pairs", {}))
        self.enterContext(patch.object(experience, "FILE", Path(_tmp.name) / "learning.json"))
        self.enterContext(patch.object(habits, "_data", {"usage": {}, "aliases": {}}))
        self.enterContext(patch.object(config, "SPEECH_STYLE", "auto"))
        self.enterContext(patch.object(workflow, "_focus_until", 0.))
        performance._samples.clear()

    def test_one_local_call(self):
        def open_folder(name: str):
            return "Folder " + name
        with patch.dict(brain.TOOL_MAP, open_folder=open_folder), \
                patch.object(local_llm, "generate", return_value='{"pilihan":"open_folder"}') as model:
            result = brain._ask_routed("tolong tampilkan folder Kuliah", offline=True)
            self.assertEqual(result, "Folder Kuliah")
            self.assertEqual(model.call_count, 1)

    def test_literal_limits(self):
        for tool, text, args in [
            ("play_youtube", "putarkan musik jazz dong", {"query": "musik jazz"}),
            ("play_spotify", "play di spotify Tulus", {"query": "Tulus"}),
            ("get_weather", "gimana cuaca di Banda Aceh?", {"city": "Banda Aceh"}),
            ("switch_tab", "pindah ke tab kerja", {"name": "kerja"}),
            ("play_youtube", "putar lagu yang tadi", None),
            ("play_youtube", "putar mix jazz", None),
            ("open_folder", "buka folder kerja dan tutup tab", None),
            ("get_weather", "cuaca di Bandung besok", None),
            ("close_application", "tutup firefox", None),
        ]:
            with self.subTest(text=text):
                self.assertEqual(local_router.literal_args(brain.TOOL_MAP[tool], text), args)

    def test_direct_reply_only_for_simple_questions(self):
        def get_ram():
            return "RAM terpakai 35 persen."
        with patch.dict(brain.TOOL_MAP, get_ram=get_ram), patch.object(brain, "_stream_short_reply", return_value="Penjelasan") as model:
            self.assertEqual(brain._routed_tool("get_ram", "RAM berapa?", "", True), get_ram())
            model.assert_not_called()
            self.assertEqual(brain._routed_tool("get_ram", "Kenapa RAM penuh?", "", True), "Penjelasan")
            model.assert_called_once()

    def learn(self, heard="firefoks", name="firefox", verb="buka"):
        self.assertTrue(experience.note_correction(f"{verb} {heard}", f"{verb} {name}", "open_application", {"name": name}))

    def test_review_before_generalizing(self):
        self.learn()
        self.assertEqual(experience.alias_suggestions(), [])
        self.learn(verb="jalankan")
        suggestion, = workflow.review()["candidates"]
        self.assertEqual(suggestion, dict(heard="firefoks", meant="firefox", count=2))
        self.assertEqual(habits.apply_aliases("pilih firefoks"), "pilih firefoks")
        with patch("routines.understood", return_value=True):
            studio.change(dict(op="accept_word", name="firefoks", meant="firefox"))
        self.assertEqual(habits.apply_aliases("pilih firefoks"), "pilih firefox")
        self.assertEqual(workflow.review()["candidates"], [])
        studio.change(dict(op="forget", name="firefoks"))
        self.assertEqual(habits.apply_aliases("pilih firefoks"), "pilih firefoks")
        self.assertFalse(experience.alias_suggestions())

    def test_lookup_retry_is_suggestion_only(self):
        with patch.object(brain, "_puzzle", {}), patch.object(brain, "_calls_this_turn", []) as calls:
            for _ in range(2):
                calls[:] = [("open_application", {"name": "firefoks"}, "Aplikasi tidak ditemukan.")]
                brain._learn_from_retry("buka firefoks", calls[0][2])
                calls[:] = [("open_application", {"name": "firefox"}, "Membuka Firefox.")]
                brain._learn_from_retry("buka firefox", calls[0][2])
        self.assertEqual(experience.alias_suggestions()[0]["count"], 2)
        self.assertEqual(experience.meant("buka firefoks"), "")
        self.assertFalse(experience._items)
        self.assertFalse(habits.learned_aliases())

    def test_conflict_and_dismissal(self):
        self.learn()
        self.learn()
        self.assertEqual(experience.alias_suggestions()[0]["count"], 2)
        self.learn(name="firefly", verb="jalankan")
        self.assertEqual(experience.alias_suggestions(), [])
        with self.assertRaises(ValueError):
            studio.change(dict(op="accept_word", name="firefoks", meant="firefox"))
        experience.forget("jalankan firefoks")
        studio.change(dict(op="dismiss_word", name="firefoks", meant="firefox"))
        self.assertFalse(experience.alias_suggestions())
        self.assertFalse(habits.learned_aliases())

    def test_voice_modes(self):
        self.assertFalse(workflow.brief_voice("volume"))
        self.assertTrue(workflow.brief_voice("volume", rapid=True))
        workflow._focus(5)
        self.assertTrue(workflow.brief_voice("volume"))
        for word, key in [("lengkap", "full"), ("singkat", "brief"), ("otomatis", "auto")]:
            self.assertIn(word, workflow.handle("respons suara " + word, []))
            self.assertEqual(config.SPEECH_STYLE, key)
            self.assertEqual(workflow.brief_voice("volume", rapid=True), key != "full")
            self.assertFalse(workflow.brief_voice("jelaskan secara rinci", rapid=True))

    def test_preserve_actual_values_failures_and_next_questions(self):
        calls = [("set_volume", {"level": 5}, "Volume diatur ke 50 persen.")]
        reply = "Suaranya kini sudah di 50 persen."
        self.assertEqual(workflow.spoken_result(reply, calls), "Volume 50 persen.")
        self.assertEqual(workflow.spoken_result(reply, calls * 2), reply)
        for other in ["Volume gagal diatur ke 50 persen.", reply + " Lanjutkan?", reply + " Cek layarnya."]:
            self.assertEqual(workflow.spoken_result(other, calls), other)
        self.assertEqual(workflow.spoken_result(reply, [("set_volume", {}, "Gagal.")]), reply)

    def test_capture_to_voice_includes_silence_and_ignores_filler(self):
        ended = time.time() - .2
        performance.vad_ending(ended, .3)
        turn = performance.VoiceTurn(ended)
        with performance.bind_turn(turn):
            live = tts.LiveSpeech()
            performance.command("lokal", .1, [], "isi privat", "voice")
        self.assertIsNone(performance.current_turn())
        engine = object.__new__(tts.NeuralVoice)
        for filler in (True, False, False):
            engine._answer_start = time.monotonic()
            engine._answer_turn = live.turn
            engine._saying_filler = filler
            engine._note_answer()
            if filler:
                self.assertFalse(turn.times)
        turn.mark("e2e_tool")
        state = performance.snapshot()
        row = state["commands"][0]
        self.assertGreaterEqual(row["e2e_voice"], .499)
        self.assertEqual(row["e2e_first"], row["e2e_voice"])
        self.assertNotIn("privat", str(row))
        for k in ("e2e_voice", "e2e_tool", "e2e_first"):
            self.assertEqual(state["timings"][k]["n"], 1)

    def test_command_thread_propagates_turn(self):
        turn = performance.VoiceTurn(time.time())
        def run(text):
            return performance.current_turn(), False
        with performance.bind_turn(turn), patch.object(brain, "process_command", side_effect=run):
            self.assertIs(core.DigidawCore._run_with_deadline(None, "uji")[0], turn)
        self.assertIsNone(performance.current_turn())

    def test_tool_timing_excludes_questions_and_failures(self):
        turn = performance.VoiceTurn(time.time())
        with performance.bind_turn(turn), patch.object(brain, "_calls_this_turn", []), patch.object(brain, "_tools_used", []), \
                patch.object(brain, "_tool_results", []), patch.object(brain.undo, "snapshot", return_value=None), \
                patch.object(brain.daily, "note_tool"), patch.object(brain.mind, "record"):
            @brain._logged
            def sample(result):
                return result

            sample("Tidak bisa membuka.")
            sample("Lanjutkan?")
            self.assertFalse(turn.times)
            sample("Sudah dibuka.")
            sample("Selesai.")
            self.assertEqual(turn.times["e2e_first"], turn.times["e2e_tool"])
            self.assertEqual(performance.snapshot()["timings"]["e2e_tool"]["n"], 1)

    def test_parallel_diverse_links(self):
        barrier = threading.Barrier(3, timeout=2)
        def search(q):
            barrier.wait()
            if q == "fail":
                raise ValueError()
            return [f"https://{q}.example/1", "https://shared.example/", f"https://{q}2.example/"]
        with patch.object(web, "search_links", side_effect=search):
            urls = web._parallel_links(["a", "b", "fail", "a"], set(), lambda: False)
        self.assertEqual([web.host_of(u) for u in urls], ["a.example", "b.example", "shared.example", "a2.example", "b2.example"])

    def test_search_cancelled(self):
        cancel, release = threading.Event(), threading.Event()
        def search(q):
            cancel.set()
            release.wait(2)
            return ["https://example.org/"]
        try:
            with patch.object(web, "search_links", side_effect=search):
                self.assertEqual(web._parallel_links(["a"], set(), cancel.is_set), [])
        finally:
            release.set()

    def test_duplicate_article_and_invalid_citations(self):
        body = "Awan dan hujan. " * 40
        pages = [dict(title="Cuaca", url="https://" + host, text=body) for host in ("blog.example", "bmkg.go.id")]
        self.assertEqual(web._rank_pages(pages, ["hujan"]), [pages[1]])
        answer = dict(jawaban="Jawaban", sumber=[True, -1, 0, 8])
        with patch.object(web, "_plan", return_value=["kueri"]), patch.object(web, "_parallel_links", return_value=["a"]), \
                patch.object(web, "_read_pages", return_value=pages), patch.object(web, "_answer", return_value=answer), patch.object(web, "_keep") as keep:
            self.assertIn("belum bisa", web._research("cuaca", lambda: False))
            keep.assert_not_called()
            answer["sumber"] = [1, 1, 6]
            self.assertIn("hanya merujuk", web._research("cuaca", lambda: False))
            self.assertEqual(keep.call_args.args[3], [pages[1]])


if __name__ == "__main__":
    result = unittest.main(exit=False)
    if not result.result.wasSuccessful():
        raise SystemExit(1)
    print("semua lulus")
