"""21 Nov: from the log of 20.05 on 20 Nov to 14.50 on 21 Nov.
- Whisper on the GPU failed 172 times in a row ("CUDA failed with error out of memory": Qwen holds ~3.4 of the 4 GB, the routine's apps took the
  rest), and never went to the CPU.
Nothing real here: no model is loaded, no device touched."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

import numpy as np

import local_stt
from test_round_11nov import replaced


class _Segment:
    def __init__(self, text):
        self.text, self.no_speech_prob = text, 0.0


class _GpuModel:
    def transcribe(self, samples, **kw):
        raise RuntimeError("CUDA failed with error out of memory")


class _CpuModel:
    made = 0

    def __init__(self, *a, **kw):
        _CpuModel.made += 1
        self.device = kw.get("device")

    def transcribe(self, samples, **kw):
        return [_Segment("buka firefox")], None


class _Audio:
    def get_raw_data(self, convert_rate=16000, convert_width=2):
        return (np.ones(16000, np.int16) * 300).tobytes()


def test_whisper_goes_to_the_cpu_when_the_gpu_is_full():
    import faster_whisper
    with replaced(local_stt, _models={local_stt.GATE_MODEL: _GpuModel()}, _gate_on_gpu={"size": local_stt.GATE_MODEL},
                  _gpu={"down_until": 0.0}, model_path=lambda size: __import__("pathlib").Path("/nonexistent"), available=lambda size=None: True), \
            replaced(faster_whisper, WhisperModel=_CpuModel):
        assert local_stt.transcribe(_Audio()) == "buka firefox", "the same phrase, on the CPU"
        assert local_stt._gpu["on_cpu"] and local_stt._gpu["down_until"] > time.time() + 25 * 60
        assert not local_stt._gate_on_gpu
        made = _CpuModel.made
        assert local_stt.transcribe(_Audio()) == "buka firefox" and _CpuModel.made == made, "the CPU model is kept meanwhile"
        assert local_stt.speech_in(_Audio()) == "buka firefox"
        local_stt._gpu["down_until"] = time.time() - 1
        with replaced(local_stt, _cuda_ok=lambda: False):
            local_stt.transcribe(_Audio())
        assert _CpuModel.made == made + 1 and not local_stt._gpu["on_cpu"], "half an hour later the GPU is tried again"


def _welcome(held, summary, declined=False, said_ok=True, held_since=0.0):
    import core
    import home_auto
    import notifications
    import presence
    c = core.DigidawCore(voice_enabled=False)
    c._summary_held_since = held_since
    said, asked = [], []
    c.announce = lambda text, level="info", **k: said.append(text) or said_ok
    c._quiet = lambda: True
    with replaced(core, _quiet_hours=lambda h=None: False), replaced(presence, busy_reason=lambda: "", take_held=lambda: list(held)), \
            replaced(notifications, unread_summary=lambda since=0: asked.append(since) or summary, mark_told=lambda since=0: None,
                     offer_reading=lambda *a, **k: None, prepare_reading=lambda *a, **k: None, _declined={"at": time.time() if declined else 0.0}), \
            replaced(home_auto, lamp_was_restored=lambda: False):
        left = time.time() - 9000
        c.welcome_back(9000, "command", False, left)
    return said, asked, left, c


def test_one_sentence_about_the_messages_of_two_absences():
    """23.55 on 20 Nov: "Tadi waktu Tuan tinggal 2 jam 34 menit: Selama 19 menit tadi ada 9 pesan baru, ... Mau dibacakan? Juga ada 6 pesan
    baru, ... Mau aku bacakan?" (the first welcome had been kept while the user was out again)."""
    earlier = time.time() - 12000
    said, asked, left, _ = _welcome(["Selama 19 menit tadi ada 9 pesan baru, dari Abar. Mau saya bacakan?"], "ada 15 pesan baru, dari Abar dan grup.",
                                    held_since=earlier)
    assert len(said) == 1 and said[0].count("bacakan?") == 1 and "9 pesan" not in said[0] and "15 pesan" in said[0], said
    assert asked == [earlier], "counted from the earlier absence"
    said, asked, left, c = _welcome([], "ada 2 pesan baru, dari Rina.", said_ok=False)
    assert c._summary_held_since == left, "kept, not said: remembered for the next welcome"


def test_no_second_offer_right_after_no():
    """11.59 on 21 Nov: "enggak" to reading one sender's message, and 18 s later the welcome back asked about the same sender's three."""
    said, _, _, _ = _welcome([], "ada 3 pesan baru, dari nomor tak dikenal.", declined=True)
    assert not said or "pesan" not in said[0], said


def test_more_ways_back_home_and_to_a_routine():
    import assist
    import brain
    import test_router
    test_router.setup_module()
    with replaced(assist, gone_out=lambda: True):
        for heard in ("saya kambali", "saya kombal di", "nggak usah kembali", "tidak ku kembali"):
            assert brain._route(heard) == ("arriving", {}), heard
        assert brain._route("saya ingin keluar") == ("leaving", {})
    with replaced(assist, gone_out=lambda: False, just_back=lambda within=30: False):
        assert brain._route("nggak usah kembali") is None, "at home it means nothing of the kind"
    import protocols
    import routines
    ran = []
    with replaced(protocols, load=lambda: {"jam terbang": {"steps": []}}), replaced(routines, _run=lambda key: ran.append(key) or "ok"):
        routines.handle("mobil jam terbang")
    assert ran == ["jam terbang"]


def test_a_long_routine_is_given_its_time():
    import protocols
    assert protocols.running() is None
    seen = []
    with replaced(protocols, load=lambda: {"x": {"steps": [{"say": "a"}]}}, _run_step=lambda step: seen.append(protocols.running()) or "ok",
                  _quietly=__import__("contextlib").nullcontext):
        protocols.run_protocol("x")
    assert seen and seen[0]["key"] == "x" and protocols.running() is None


if __name__ == "__main__":
    failed = 0
    for name, test in list(globals().items()):
        if name.startswith("test_") and callable(test):
            try:
                test()
                print(f"✓ {name}")
            except Exception as e:
                failed += 1
                import traceback
                print(f"✗ {name}: {e!r}")
                traceback.print_exc()
    print("semua lulus" if not failed else "ADA YANG GAGAL")
    sys.exit(1 if failed else 0)
