"""Test Studio buffers, audio segmentation, storage and scheduler with a temporary profile.

Default simulates 24 hours at one command per five seconds. --realtime uses actual wall time.
"""
import argparse
import os
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=int, choices=range(1, 25), default=24)
    parser.add_argument("--realtime", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        os.environ.update(HOME=root, DIGIDAW_RUNTIME_DIR=root, SDL_AUDIODRIVER="dummy", HF_HUB_OFFLINE="1")
        import psutil
        import metrics
        import scheduler
        import storage
        import stt
        from digidaw import performance, resilience, listening, workflow
        proc = psutil.Process()
        listening.select("simulasi")
        vad = stt._VadSegmenter(16000)
        resilience.start()
        start = time.monotonic()
        rss, threads = proc.memory_info().rss, proc.num_threads()
        ticks = args.hours * 720
        for i in range(ticks):
            if args.realtime:
                time.sleep(max(0., start + 5 * i - time.monotonic()))
            # Each sample includes three seconds of synthesized quiet/noisy PCM.
            for frame in range(100):
                amplitude = (i * 97) % 3000 if 20 <= frame < 67 else 16
                vad.feed(amplitude.to_bytes(2, "little") * 480, 5 * i + frame * .03)
            performance.observe("dikenali", (i % 19) / 10)
            ended = time.time() - .25
            performance.vad_ending(ended, .3)
            turn = performance.VoiceTurn(ended)
            with performance.bind_turn(turn):
                turn.mark("e2e_tool")
                performance.command("cepat", .05, [("get_time", {}, "ok")], "ok", "voice")
                turn.mark("e2e_voice")
            performance.cache_hit(i % 3000)
            workflow.note_result("jam", "jam", [("get_time", {}, "ok")], "ok")
            scheduler.tick(start + 5 * i, sync=True)
            if i % 60 == 0:
                performance.snapshot()
                assert len(vad.frames) <= vad.max_frames
                assert len(workflow._recent) <= 80
                assert len(performance._hits) <= 2048
                assert proc.num_threads() <= threads + 5
                assert proc.memory_info().rss - rss < 128 * 1024 * 1024
        metrics.save()
        state = performance.snapshot()
        assert state["timings"]["dikenali"]["n"] == 120
        for stage in ("e2e_first", "e2e_tool", "e2e_voice"):
            assert state["timings"][stage]["n"] == 120
        assert len(performance._endings) <= 128
        assert all(c["e2e_first"] == c["e2e_tool"] <= c["e2e_voice"] for c in state["commands"])
        assert len(state["commands"]) == 50
        assert len(resilience.snapshot()["resources"]) == 60
        assert not resilience.snapshot()["check"]["issues"]
        assert len(resilience.versions()) == 1
        storage.close_db()
        print(f"{args.hours} h {'real time' if args.realtime else 'simulated'} · {ticks} commands · "
              f"{time.monotonic()-start:.1f} s elapsed · RSS delta {(proc.memory_info().rss-rss)/1048576:.1f} MB · "
              f"thread delta {proc.num_threads()-threads}")


if __name__ == "__main__":
    main()
