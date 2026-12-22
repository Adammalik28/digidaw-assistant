"""Offline checks for idle work, audio boundaries and live responsiveness."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

if __name__ == "__main__":
    os.environ["SDL_AUDIODRIVER"] = "dummy"
    if not os.environ.get("DIGIDAW_RUNTIME_DIR"):
        _profile = tempfile.TemporaryDirectory()
        os.environ["DIGIDAW_RUNTIME_DIR"] = _profile.name

import aec
import agent_monitor as agents
import config
import local_llm
import local_stt
import monitor
import name_spotter
import screen_context
import system_control


class IdleAudio(unittest.TestCase):
    def test_same_feature_windows_and_timestamps(self):
        sp = name_spotter.Spotter()
        sp.started = True
        sp.wake = Mock()
        pending = b""
        expected = []
        frames = [960] * 90 + [2560, 640, 640, 1280, 960]
        for i, size in enumerate(frames):
            frame = bytes([i]) * size
            at = i * .03
            sp.feed(frame, at)
            pending += frame
            if len(pending) >= 2560:
                expected.append((pending, at))
                pending = b""
            self.assertEqual(sp.wake.set.call_count, len(expected))
        self.assertEqual(list(sp.frames), expected)
        self.assertEqual(sp._pending, pending)

    def test_room_level_matches_sort_through_multiple_evictions(self):
        listener = aec.Listener(lambda: None)
        self.assertEqual(listener.room_level(), 0)
        for i in range(aec.ROOM_FRAMES * 4):
            listener.note_room(float((i * 19 + i // 23) % 53))
            self.assertEqual(listener.room_level(), sorted(listener.room)[len(listener.room) // 3])


class IdleMonitoring(unittest.TestCase):
    def test_one_process_pass_including_builds(self):
        build = Mock(pid=402)
        build.info = dict(name="cargo", pid=402, cmdline=["cargo", "build"])
        build.create_time.return_value = 10.0
        build.parents.return_value = []
        build.cwd.return_value = "/tmp"
        terminal = dict(pid=301, hwnd="h", workspace="1")
        with patch.object(agents, "_sessions", {}), patch.object(agents, "_builds", {}), \
                patch.object(agents, "_terminal_windows", return_value=[terminal]), \
                patch.object(agents, "_find_terminal_for_proc", return_value=terminal), \
                patch.object(agents.psutil, "process_iter", return_value=[build]) as scan:
            agents.scan_once(now=30)
            scan.assert_called_once()
            self.assertEqual(agents._builds[402]["started"], 10)

    def test_agent_wrappers_and_transient_processes(self):
        for name, args, expected in [
            ("node", ["/usr/bin/node", "/opt/@openai/codex/cli.js"], "codex"),
            ("renamed", ["/usr/bin/claude"], "claude"),
            ("python3.12", ["python3.12", "/opt/aider.py"], "aider"),
            ("python3", ["python3", "-c", "aider.py"], None),
            ("firefox", ["/usr/bin/claude"], None),
            ("codex", ["codex", "--help"], None),
            ("codex", [], "codex"),
        ]:
            with self.subTest(name=name):
                match = agents._match_agent_spec(name, args)
                self.assertEqual(match and match[0], expected)

    def test_fan_guard_checks_all_hot_samples_and_stops_on_cool(self):
        for readings, expected, calls in [([50], 50, 1), ([91, 72], 72, 2), ([91, 90, 95], 90, 3)]:
            with patch.object(system_control, "temperatures", side_effect=[{"cpu": x} for x in readings]) as sensor:
                self.assertEqual(monitor.steady_cpu_temperature(gap=0, stop_below=75), expected)
                self.assertEqual(sensor.call_count, calls)


class IdleGPU(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(config, LOCAL_VRAM_AUTO=True, BRAIN_MODE="hybrid"))
        self.enterContext(patch.multiple(local_llm, _vram_released=False, _vram_release_kind="",
                                        _last_request=0., _warm_request=("prompt", [])))
        self.enterContext(patch.object(local_llm, "_quiet_or_asleep", return_value=False))
        self.release = self.enterContext(patch.object(local_llm, "release_vram", return_value=True))
        self.probe = self.enterContext(patch.object(local_stt, "_free_gpu_mb", return_value=900))
        self.asleep = self.enterContext(patch.object(system_control, "_nvidia_asleep", return_value=False))
        self.front = self.enterContext(patch.object(screen_context, "foreground", return_value={"process": "kitty"}))

    def test_no_probe_when_suspended(self):
        self.asleep.return_value = True
        self.assertEqual(local_llm.maybe_manage_vram(away_seconds=0), "")
        self.probe.assert_not_called()
        self.release.assert_not_called()

    def test_no_background_checks_when_away_and_unloaded(self):
        local_llm._vram_released = True
        with patch.object(local_llm, "_runner_memory_mb") as memory:
            self.assertFalse(local_llm.tidy_runner())
            memory.assert_not_called()
        self.assertEqual(local_llm.maybe_manage_vram(away_seconds=1400), "")
        self.front.assert_not_called()
        self.probe.assert_not_called()

    def test_browser_probes_only_once_even_when_unavailable(self):
        for amount in (900, None):
            self.probe.reset_mock()
            self.probe.return_value = amount
            front = {"process": "firefox", "fullscreen": 2}
            with patch.object(screen_context, "is_browser", return_value=True):
                self.assertEqual(local_llm.maybe_manage_vram(front=front, away_seconds=0), "")
            self.probe.assert_called_once_with()

    def test_do_not_evict_during_new_request(self):
        def during_probe():
            local_llm._options(10)
            return 50
        self.probe.side_effect = during_probe
        self.assertEqual(local_llm.maybe_manage_vram(away_seconds=0), "")
        self.assertEqual(local_llm.maybe_manage_vram(away_seconds=0), "")
        self.probe.assert_called_once_with()
        self.release.assert_not_called()


if __name__ == "__main__":
    result = unittest.main(exit=False)
    if not result.result.wasSuccessful():
        raise SystemExit(1)
    print("semua lulus")
