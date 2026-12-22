"""Regression checks for local speech, the microphone and voice fallback. No device or cloud needed."""
import asyncio
import contextlib
import io
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ["SDL_AUDIODRIVER"] = "dummy"
    if not os.environ.get("DIGIDAW_RUNTIME_DIR"):
        _profile = tempfile.TemporaryDirectory()
        os.environ["DIGIDAW_RUNTIME_DIR"] = _profile.name

import config
import core
import events
import local_stt
import pc_control
import presence
import self_health
import setup_manager
import stt
import tts


class MicrophoneTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, SDL_AUDIODRIVER="pipewire"))
        self.enterContext(patch.dict(events.state, voice_enabled=True, text_mode=False))
        self.enterContext(patch.object(config, "MIC_AUTO_RESTORE", True))
        self.enterContext(patch.object(pc_control, "_user_mic_volume", None))
        self.in_call = self.enterContext(patch.object(presence, "in_call", return_value=False))
        self.mute = self.enterContext(patch.object(pc_control, "_set_mic_mute", return_value=True))
        self.volume = self.enterContext(patch.object(pc_control, "set_mic_volume", return_value=True))
        self.enterContext(patch.object(self_health.diag, "resolve"))

    def test_text_mode_and_setup_do_not_open_microphone(self):
        events.state.update(voice_enabled=False, text_mode=True)
        with patch.object(stt.pyaudio, "PyAudio") as open_audio:
            engine = stt.SpeechToText()
            self.assertFalse(engine.is_available)
            self.assertEqual(self_health._probe_stt()["state"], "off")
            self.assertTrue(setup_manager._mic_info()["text_mode"])
            open_audio.assert_not_called()

    def test_prepare_retries_until_ready_then_reuses_device(self):
        engine = stt.SpeechToText()
        with patch.object(engine, "_init_microphone") as init:
            self.assertFalse(engine.prepare_microphone())
            init.side_effect = lambda: setattr(engine, "is_available", True)
            self.assertTrue(engine.prepare_microphone())
            self.assertTrue(engine.prepare_microphone())
            self.assertEqual(init.call_count, 2)

    def test_volume_parsing_and_unknown_mute_state(self):
        with patch.object(pc_control.shutil, "which", return_value="present"), \
             patch.object(pc_control.ld, "out") as out:
            out.return_value = "Volume: 0,39 [MUTED]\n"
            self.assertEqual(pc_control.get_mic_status(), (39, True))
            out.side_effect = ["", "Mute: no", "Volume: front-left: 49152 / 75% / -7.50 dB"]
            self.assertEqual(pc_control.get_mic_status(), (75, False))
            out.side_effect = ["", "Mute: yes", ""]
            self.assertEqual(pc_control.get_mic_status(), (None, True))
            out.side_effect = ["unexpected", "unknown"]
            self.assertIn("belum bisa", pc_control.mic_control())

    def test_restoring_gain_never_unmutes_or_overrides_zero_and_calls(self):
        with patch.object(pc_control, "get_mic_status") as status:
            for pct, muted in [(39, True), (0, False), (0, True)]:
                status.return_value = pct, muted
                report = self_health._probe_stt()
                self.assertEqual(report["state"], "off")
                self.assertFalse(report["healable"])
                self.assertFalse(self_health._heal_stt()[0])
            status.return_value = 39, False
            self.in_call.return_value = True
            self.assertFalse(self_health._heal_stt()[0])
            self.in_call.return_value = False
            with patch.object(config, "MIC_AUTO_RESTORE", False):
                self.assertFalse(self_health._heal_stt()[0])
            self.volume.assert_not_called()
            self.assertTrue(self_health._probe_stt()["healable"])
            self.assertTrue(self_health._heal_stt()[0])
            self.volume.assert_called_once_with(pc_control.MIC_RESTORE_PCT)
            self.mute.assert_not_called()

    def test_manual_gain_and_explicit_unmute_are_independent(self):
        with patch.object(pc_control, "get_mic_status", return_value=(20, True)):
            self.assertIn("20 persen", pc_control.mic_control(level=20))
            self.mute.assert_not_called()
            self.assertTrue(pc_control.unmute_for_talking())
            self.mute.assert_called_once_with(False)
        with patch.object(pc_control, "get_mic_status", return_value=(20, False)):
            self.assertFalse(pc_control.ensure_mic_level()[0])
        self.volume.assert_called_once_with(20)

    def test_only_an_explicit_talk_request_may_unmute(self):
        assistant = core.DigidawCore.__new__(core.DigidawCore)
        assistant.voice_enabled = True
        assistant.arm = Mock()
        with patch.dict(events.state, voice_input={}), patch("alarms.is_ringing", return_value=False), \
             patch.object(tts, "is_speaking", return_value=False), patch.object(stt.stt_engine, "online", True), \
             patch.object(pc_control, "_read_mic_status", return_value=(40, True)) as status:
            for how in ("gestur", "esc"):
                assistant.push_to_talk(how)
            status.return_value = 0, True
            assistant.push_to_talk("tombol")
            assistant.arm.assert_not_called()
            self.mute.assert_not_called()
            status.return_value = 40, True
            self.mute.side_effect = lambda muted: events.set_voice_input(muted=muted) or True
            assistant.push_to_talk("hud")
            self.mute.assert_called_once_with(False)
            assistant.arm.assert_called_once_with("hud")
            self.assertEqual(events.state["voice_input"], {"volume": 40, "muted": False})

    def test_hud_keeps_complete_input_state_and_suppresses_duplicates(self):
        with patch.dict(events.state, voice_input={}), patch.object(events, "emit") as emit:
            events.set_voice_input(recognition="local")
            events.set_voice_input(volume=75, muted=False)
            events.set_voice_input(volume=75, muted=False)
            self.assertEqual(emit.call_count, 2)
            emit.assert_called_with("voice_input", volume=75, muted=False, recognition="local")
            self.assertEqual(events.state["voice_input"], emit.call_args.kwargs)


class WhisperTests(unittest.TestCase):
    def test_cuda_failure_during_lazy_decoding_selects_cpu_and_updates_panel(self):
        import ai_status

        def fail_on_iteration():
            raise RuntimeError("CUDA out of memory")
            yield

        cuda, cpu = Mock(), Mock()
        cuda.transcribe.return_value = (fail_on_iteration(), None)
        whisper = Mock(WhisperModel=Mock(side_effect=[cuda, cpu]))
        gpu = dict(down_until=0, fails=0)
        with patch.dict(sys.modules, faster_whisper=whisper), \
             patch.multiple(local_stt, _models={}, _gate_on_gpu={}, _gpu=gpu,
                            _cuda_ok=lambda: True, _free_gpu_mb=lambda: 1000,
                            _total_gpu_mb=lambda: 4096, available=lambda size: True), \
             patch.object(config, "BRAIN_MODE", "hybrid"):
            model = local_stt._model(local_stt.GATE_MODEL)
            self.assertIs(model, cpu)
            self.assertEqual([call.kwargs["device"] for call in whisper.WhisperModel.call_args_list], ["cuda", "cpu"])
            self.assertGreater(gpu["down_until"], time.time())
            self.assertEqual(local_stt.loaded_devices(), [("tiny", "CPU")])
            self.assertEqual(dict(ai_status._whisper()["stats"])["Berjalan di"], "CPU")

    def test_gpu_gate_shared_with_offline_recognizer_is_counted_once(self):
        import ai_status

        shared = object()
        with patch.multiple(local_stt, _models={"tiny": shared, "base": shared}, _gate_on_gpu={"size": "base"}), \
             patch.object(local_stt, "_cuda_ok", side_effect=AssertionError("must not start CUDA")):
            self.assertEqual(local_stt.loaded_devices(), [("base", "GPU")])
            self.assertEqual(ai_status._whisper()["detail"], "base · GPU")
            local_stt.unload("base")
            self.assertEqual(local_stt.loaded_devices(), [("base", "GPU")])


class RecognitionTests(unittest.TestCase):
    def setUp(self):
        self.engine = stt.SpeechToText()
        self.count = self.enterContext(patch.object(stt.metrics, "count"))
        self.enterContext(patch.object(stt.logfile, "overhearing", return_value=False))
        self.enterContext(patch.object(stt.diag, "warn_once"))
        self.enterContext(patch.object(config, "STT_PRIVACY_MODE", True))
        self.enterContext(patch.object(stt.name_spotter.spotter, "sure", return_value=False))
        self.engine._recognize = Mock(return_value="buka terminal")

    def test_private_room_speech_stays_local_even_while_music_plays(self):
        self.engine.media_playing = lambda: True
        with patch.object(local_stt, "available", return_value=True), \
             patch.object(local_stt, "transcribe", side_effect=["lagi ngobrol", "pause", RuntimeError("model")]):
            self.assertEqual(self.engine._recognize_smart(None, 0.9), "lagi ngobrol")
            self.assertEqual(self.engine._recognize_smart(None, 0.9), "pause")
            self.assertEqual(self.engine._recognize_smart(None, 0.9), "")
        with patch.object(local_stt, "available", return_value=False):
            self.assertEqual(self.engine._recognize_smart(None, 0.9), "")
            self.engine._recognize.assert_not_called()
            self.engine.needs_full_text = lambda: True
            self.assertEqual(self.engine._recognize_smart(None, 1.2), "buka terminal")
            self.engine._recognize.assert_called_once_with(None)

    def test_offline_without_model_never_retries_google_with_room_audio(self):
        self.engine.online = False
        with patch.object(config, "OFFLINE_STT", False), patch.object(local_stt, "speech_in", return_value="cukup"):
            self.assertEqual(self.engine._recognize_smart(None, 1), "")
            self.engine._recognize.assert_not_called()
            with patch.object(self.engine, "_google") as google:
                self.assertEqual(self.engine.guesses(None), ["cukup"])
                google.assert_not_called()

    def test_offline_notice_only_promises_installed_recognition(self):
        with patch.dict(events.state), patch.object(events, "emit") as emit:
            for available, expected in [(True, "Whisper"), (False, "mengetik")]:
                with patch.object(stt, "offline_available", return_value=available):
                    core.DigidawCore._connectivity(None, False)
                self.assertIn(expected, emit.call_args.kwargs["text"])
                self.assertIs(events.state["online"], False)

    def test_only_the_current_connection_probe_can_end_an_outage(self):
        engine = self.engine
        changes = []
        engine.on_connectivity = changes.append
        with patch.object(stt.threading, "Thread") as thread, patch.object(local_stt, "unload") as unload:
            engine._set_online(False, "simulasi")
            engine._set_online(False, "simulasi")
            first = engine._probe_cancel
            self.assertEqual(thread.call_count, 1)
            engine._set_online(True)
            self.assertTrue(first.is_set())
            engine._set_online(False, "simulasi")
            second = engine._probe_cancel
            engine._set_online(True, probe=first)
            self.assertFalse(engine.online)
            self.assertFalse(second.is_set())
            unload.assert_called_once_with(local_stt.OFFLINE_MODEL)
            engine.stop_background()
            self.assertTrue(second.is_set())
            engine._set_online(True, probe=second)
            self.assertEqual(changes, [False, True, False])

    def test_broken_wake_model_switches_to_button_until_it_recovers(self):
        with patch.dict(events.state, voice_enabled=True, text_mode=False, voice_input={}), \
             patch.object(stt, "stt_engine", self.engine), patch.object(local_stt, "available", return_value=True), \
             patch.object(pc_control, "get_mic_status", return_value=(75, False)), \
             patch.object(local_stt, "transcribe", side_effect=[RuntimeError("bad model"), "obrolan"]):
            self.assertEqual(self.engine._recognize_smart(None, 1), "")
            self.assertEqual(self_health._probe_stt()["state"], "warn")
            self.assertEqual(events.state["voice_input"]["recognition"], "manual")
            self.engine._recognize_smart(None, 1)
            self.assertEqual(events.state["voice_input"]["recognition"], "online")
            self.assertEqual(self_health._probe_stt()["state"], "ok")
            self.engine._recognize.assert_not_called()

    def test_spoken_percentages_keep_the_number_and_question_context(self):
        import brain
        from text_preprocessor import normalize_command

        units = "nol satu dua tiga empat lima enam tujuh delapan sembilan".split()
        words = units + ["sepuluh", "sebelas"] + [unit + " belas" for unit in units[2:]]
        words.extend(tens + " puluh" + (" " + unit if unit else "")
                     for tens in units[2:] for unit in ["", *units[1:]])
        words.append("seratus")
        self.assertEqual(len(words), 101)
        for percent, word in enumerate(words):
            self.assertEqual(normalize_command(f"volume {word} persen"), f"volume {percent} persen")
        with patch.dict(brain._last_fast, tool="set_brightness", at=time.time()):
            self.assertEqual(brain._expand_follow_up("empat puluh lima persen."), "kecerahan layar 45 persen")
        with patch.dict(brain._last_fast, tool="", at=0), patch.dict(tts._last_said, at=0), patch.dict(events.state):
            assistant = core.DigidawCore(voice_enabled=False)
            assistant._say_back = Mock()
            assistant._run_with_deadline = Mock(return_value=("ok", False))
            assistant._pc_speaks = lambda source: False
            assistant._handle("tiga puluh lima persen", "text")
            self.assertEqual(assistant._pending_percent[0], 35)
            assistant._run_with_deadline.assert_not_called()
            assistant._handle("volume", "text")
            assistant._run_with_deadline.assert_called_once_with("volume 35 persen")

    def test_explicit_or_fractional_levels_are_never_guessed(self):
        import system_control as sc

        for said in ("naikkan volume ke 5%", "naikkan volume ke lima persen", "naikkan volume ke 5,0 persen"):
            with patch.dict(sc._last_command, text=said, at=time.time()):
                self.assertEqual(sc.raised_level(5, 30), 5)
        with patch.dict(events.state):
            assistant = core.DigidawCore(voice_enabled=False)
            assistant._say_back = Mock()
            assistant._run_with_deadline = Mock(return_value=("ok", False))
            assistant._pc_speaks = lambda source: False
            for invalid in ("kecerahan 17,5 persen", "volume 150%", "5.55%"):
                assistant._handle(invalid, "text")
                self.assertIn("angka bulat", assistant._say_back.call_args.args[2])
                self.assertIsNone(assistant._pending_percent)
            self.assertEqual(assistant._say_back.call_count, 3)
            assistant._run_with_deadline.assert_not_called()

    def test_prompt_loop_filtered_without_erasing_dictation_or_logging_it(self):
        engine = self.engine
        engine.choose_guess = lambda guesses: guesses[1]
        with contextlib.redirect_stdout(io.StringIO()) as log:
            for repeated in ["Terima kasih. Terima kasih.", "Digidaw, terimakasih! Terima kasih!"]:
                self.assertEqual(engine._offline_text(repeated, confirmed_wake=True), "")
            for said in ["Terima kasih.", "ketik terima kasih terima kasih", "buka berkas pribadi"]:
                self.assertEqual(engine._offline_text(said, confirmed_wake=True), said)
            self.assertEqual(engine._understood_guess(["tebakan satu", "tebakan dua"]), "tebakan dua")
        self.assertEqual(log.getvalue(), "")

    def test_connection_error_does_not_publish_recognizer_url(self):
        builder = Mock()
        with patch("speech_recognition.recognizers.google.create_request_builder", return_value=builder), \
             patch.object(stt, "_post_to_google", side_effect=stt.requests.ConnectionError("url?key=secret")):
            with self.assertRaises(stt.sr.RequestError) as error:
                self.engine._google(stt.sr.AudioData(bytes(32000), 16000, 2))
        self.assertNotIn("secret", str(error.exception))
        self.assertIn("ConnectionError", str(error.exception))

    def test_capture_overflow_keeps_the_most_recent_audio(self):
        engine = self.engine
        engine._running.set()
        for i in range(engine.MAX_PHRASES + 2):
            engine._enqueue_phrase(i, i, i + 1)
        self.assertEqual(engine._phrases.qsize(), engine.MAX_PHRASES)
        self.assertEqual(engine._phrases.get_nowait()[0], 2)
        self.assertEqual(self.count.call_count, 2)
        engine.stop_background()

    def test_parallel_results_delivered_in_order_after_failed_and_stale_phrases(self):
        engine = self.engine
        later_finished = threading.Event()
        delivered = queue.Queue()
        engine._own_sound = lambda *args: None
        engine._score_voice = lambda *args: None

        def recognize(audio, *args):
            if audio == "error":
                raise RuntimeError("simulated transcription failure")
            if audio == "buka":
                if not later_finished.wait(2):
                    raise TimeoutError("next phrase did not run concurrently")
            if audio == "firefox":
                later_finished.set()
            return audio

        engine._recognize_smart = recognize
        engine._running.set()
        now = time.time()
        for audio, age in [("expired", 30), ("error", 12), ("buka", 8), ("firefox", 7.3), ("cek baterai", 3)]:
            engine._enqueue_phrase(audio, now - age - 0.5, now - age)
        worker = threading.Thread(target=engine._recognize_loop, args=(lambda *item: delivered.put(item),), daemon=True)
        with patch.object(stt.name_spotter.spotter, "score_during", return_value=0), patch.object(presence, "note_voice"):
            worker.start()
            try:
                self.assertEqual(delivered.get(timeout=4), ("buka firefox", now - 8.5, now - 7.3))
                self.assertEqual(delivered.get(timeout=4)[0], "cek baterai")
                self.count.assert_any_call("pengenalan_gagal")
                self.count.assert_any_call("frasa_kedaluwarsa")
            finally:
                engine.stop_background()
                worker.join(2)
        self.assertFalse(worker.is_alive())


class VoiceOutputTests(unittest.TestCase):
    def setUp(self):
        self.audio = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.audio / "cache"
        self.cache.mkdir()
        self.enterContext(patch.multiple(tts, AUDIO_DIR=self.audio, CACHE_DIR=self.cache))
        self.enterContext(patch.object(tts.metrics, "count"))
        self.enterContext(patch.object(config, "TTS_ENGINE", "edge"))
        self.enterContext(patch.dict(events.state, online=True))
        self.voice = object.__new__(tts.NeuralVoice)
        self.voice._stop = threading.Event()
        self.voice._saying_filler = False
        self.voice._spoken_at = 0
        self.voice.saying = ""
        self.voice._piper_model_for = Mock(return_value=Path("id.onnx"))
        self.voice._synth_piper = Mock(side_effect=lambda text, path: path.write_bytes(b"RIFFdata"))

    def test_immediate_edge_failure_wakes_waiting_piper(self):
        with patch.object(tts, "EDGE_FALLBACK_HEAD_START", 30.0):
            self.voice._prepare_fallback("Baterai penuh.", threading.Event())
            start = time.monotonic()
            path = self.voice._take_fallback("Baterai penuh.")
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(path.read_bytes(), b"RIFFdata")
        self.voice._synth_piper.assert_called_once()

    def test_edge_success_skips_unnecessary_synthesis(self):
        got_audio = threading.Event()
        got_audio.set()
        self.voice._prepare_fallback("Baterai penuh.", got_audio)
        prepared = self.voice._fallback
        self.voice._drop_fallback()
        self.assertIsNone(prepared._result.result(timeout=2))
        self.voice._synth_piper.assert_not_called()

    def test_late_local_audio_deleted_after_interruption(self):
        started, finish, cleaned = threading.Event(), threading.Event(), threading.Event()

        def delayed(text, path):
            started.set()
            finish.wait(3)
            path.write_bytes(b"RIFFdata")

        self.voice._synth_piper = delayed
        with patch.object(tts, "EDGE_FALLBACK_HEAD_START", 0):
            self.voice._prepare_fallback("Satu.", threading.Event())
            prepared = self.voice._fallback
            self.assertTrue(started.wait(2))
            self.voice._stop.set()
            self.assertIsNone(self.voice._take_fallback("Satu."))
            prepared._result.add_done_callback(lambda _: cleaned.set())
            finish.set()
            self.assertTrue(cleaned.wait(2))
        self.assertFalse(list(self.audio.glob("speech_*")))

    def test_known_disconnection_uses_only_piper_and_recovers(self):
        events.state["online"] = False
        voice = self.voice
        voice._stream_edge = Mock()
        voice._synth_edge = Mock()
        voice._synth_gtts = Mock()
        voice._play = Mock()
        voice._speak_sapi = Mock()
        with patch.object(tts, "tts_engine", voice):
            voice.link = Mock()
            tts.prewarm()
            voice.link.prewarm.assert_not_called()
        for name in ["edge", "gtts"]:
            with patch.object(config, "TTS_ENGINE", name):
                voice._begin_answer(1)
                voice._speak_one("Tidak ada koneksi.")
        voice._stream_edge.assert_not_called()
        voice._synth_edge.assert_not_called()
        voice._synth_gtts.assert_not_called()
        self.assertEqual(voice._play.call_count, 2)
        self.assertFalse(list(self.audio.glob("speech_*")))
        events.state["online"] = True
        self.assertTrue(voice.edge_ok())

    def test_interrupted_stream_cancels_producer_and_keeps_cache_clean(self):
        cancelled = threading.Event()

        def stream(text, on_chunk, chunks, incoming, cancel):
            on_chunk(b"start")
            if cancel.wait(3):
                cancelled.set()
            raise InterruptedError

        def stop(incoming):
            self.assertEqual(incoming.get(timeout=2), b"start")
            self.voice._stop.set()
            return True

        self.voice._stream_edge_link = stream
        self.voice._play_stream = stop
        self.assertTrue(self.voice._stream_edge("Tolong berhenti."))
        self.assertTrue(cancelled.wait(2))
        self.assertIsNone(self.voice._fallback)
        self.assertFalse(list(self.cache.iterdir()))

    def test_stream_only_caches_complete_playable_audio(self):
        def stream(text, on_chunk, *args, **kwargs):
            on_chunk(b"one")
            on_chunk(b"two")

        def consume(incoming):
            while incoming.get(timeout=2) is not None:
                pass
            return playable

        self.voice._stream_edge_link = stream
        self.voice._play_stream = consume
        for playable in [False, True]:
            self.assertEqual(self.voice._stream_edge("Halo.", fallback=False), playable)
            self.assertEqual(self.voice._is_cached("Halo."), playable)
        self.assertEqual([p.read_bytes() for p in self.cache.iterdir()], [b"onetwo"])

    def test_failed_synthesis_preserves_concurrent_cache_writer(self):
        path = self.voice._cache_path("Halo.", "piper")

        def broken(text, out):
            out.write_bytes(b"unfinished")
            path.write_bytes(b"complete")
            raise RuntimeError("local model failed")

        self.voice._synth_piper = broken
        with patch.object(config, "TTS_ENGINE", "piper"):
            self.assertEqual(self.voice._synthesize("Halo."), (None, False))
        self.assertEqual(path.read_bytes(), b"complete")
        self.assertFalse(list(self.audio.glob("speech_*")))

    def test_unwritable_cache_does_not_throw_away_finished_audio(self):
        voice = self.voice
        heard = []
        voice._play = lambda path: heard.append(path.read_bytes())
        voice._speak_sapi = Mock()
        with patch.object(config, "TTS_ENGINE", "piper"), patch.object(Path, "replace", side_effect=OSError("read only")):
            voice._begin_answer(1)
            voice._speak_one("Tidak bisa disimpan.")
        voice._speak_sapi.assert_not_called()
        self.assertEqual(heard, [b"RIFFdata"])
        self.assertFalse(list(self.cache.iterdir()))
        self.assertFalse(list(self.audio.glob("speech_*")))

    def test_incomplete_mp3_without_end_marker_releases_playback(self):
        incoming = queue.Queue()
        incoming.put(b"invalid audio")
        result = queue.Queue()
        worker = threading.Thread(target=lambda: result.put(self.voice._play_stream(incoming)), daemon=True)
        with patch.object(tts, "STREAM_IDLE_GIVE_UP", 0.06), \
             patch.object(tts, "_decode_stream_slice", side_effect=ValueError("incomplete")):
            worker.start()
            try:
                self.assertFalse(result.get(timeout=2))
            finally:
                incoming.put(None)
                worker.join(1)
        self.assertFalse(worker.is_alive())

    def test_timed_out_coroutine_is_cancelled(self):
        link = object.__new__(tts.EdgeLink)
        link.loop = object()
        future = Mock()
        future.result.side_effect = TimeoutError

        def schedule(coroutine, loop):
            coroutine.close()
            return future

        with patch.object(asyncio, "run_coroutine_threadsafe", side_effect=schedule):
            with self.assertRaises(TimeoutError):
                link.stream("Halo.", "test", lambda chunk: None, timeout=0.01)
        future.cancel.assert_called_once()

    def test_cancelling_edge_does_not_pin_ipv4_or_restart_synthesis(self):
        link = object.__new__(tts.EdgeLink)
        link._lock = asyncio.Lock()
        link._ipv4_until = 0

        async def cancelled(*args):
            raise asyncio.CancelledError

        link._synth_once = Mock(side_effect=cancelled)
        with patch.dict(tts._ipv6_dead_until, at=0):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(link._run("Halo.", "test", lambda chunk: None, 1.0, None))
            self.assertEqual(tts._ipv6_dead_until["at"], 0)
        link._synth_once.assert_called_once()


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    if not result.wasSuccessful():
        sys.exit(1)
    print(f"{result.testsRun} tes suara, semua lulus")
