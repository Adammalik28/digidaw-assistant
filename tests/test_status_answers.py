"""One thing asked, one thing answered: RAM, CPU, GPU and heat; and the RTX on the HUD. No sound, no network; nvidia-smi is faked where it matters."""
import os
import subprocess
import sys
from pathlib import Path

import config
import hud_server
import persona
import psutil
import system_control as sc

T = config.USER_TITLE


class Result:
    def __init__(self, stdout):
        self.stdout = stdout


def with_gpu(line="NVIDIA GeForce RTX 3050 Laptop GPU, 37, 3404, 4096, 46", asleep=False, installed=True):
    """Returns a function that undoes it."""
    saved = (sc.subprocess.run, sc.shutil.which, sc._nvidia_asleep)
    sc.subprocess.run = lambda *a, **k: Result(line + "\n")
    sc.shutil.which = lambda name: "/usr/bin/nvidia-smi" if installed else None
    sc._nvidia_asleep = lambda: asleep

    def undo():
        sc.subprocess.run, sc.shutil.which, sc._nvidia_asleep = saved
    return undo


def test_ram_says_only_the_ram():
    said = sc.get_ram()
    mem = psutil.virtual_memory()
    assert said.startswith("RAM terpakai") and f"{mem.percent:.0f} persen" in said and "GB" in said
    for other in ("CPU", "Diagnostik", "Baterai", "tersisa"):
        assert other not in said, other


def test_cpu_says_only_the_cpu():
    said = sc.get_cpu()
    assert said.startswith("CPU") and "persen" in said and "RAM" not in said and "Baterai" not in said


def test_the_whole_status_is_still_there_when_asked():
    assert sc.get_system_status(detail=True).startswith("Diagnostik sistem")
    assert sc.get_system_status().startswith(("Semua normal", "Ada yang perlu diperhatikan")), "what matters first, not the whole list"


def test_numbers_are_said_with_a_comma():
    assert sc._gb(6.24) == "6,2" and sc._gb(16.0) == "16" and sc._gb(0.5) == "0,5"


def test_gpu_read_from_the_card():
    undo = with_gpu()
    try:
        assert sc.gpu_info() == {"name": "RTX 3050", "load": 37, "vram_used": 3.3, "vram_total": 4.0, "temp": 46}
        said = sc.get_gpu()
        for part in ("RTX 3050", "37 persen", "3,3 dari 4 GB", "46 derajat"):
            assert part in said, part
    finally:
        undo()


def test_other_card_names():
    for raw, name in (("NVIDIA GeForce RTX 4060 Ti", "RTX 4060 Ti"), ("NVIDIA GeForce GTX 1650 with Max-Q Design", "GTX 1650 with"), ("NVIDIA GeForce MX450", "MX450")):
        undo = with_gpu(f"{raw}, 1, 100, 2048, 40")
        try:
            assert sc.gpu_info()["name"] == name, raw
        finally:
            undo()


def test_a_sleeping_gpu_is_not_woken():
    calls = []
    undo = with_gpu(asleep=True)
    sc.subprocess.run = lambda *a, **k: calls.append(a) or Result("")
    try:
        assert sc.gpu_info() == {"asleep": True} and "tidur" in sc.get_gpu()
        assert "tidur" in sc.get_temperature("gpu") and not calls, "asking would wake it up"
    finally:
        undo()


def test_no_gpu_and_broken_answers():
    undo = with_gpu(installed=False)
    try:
        assert sc.gpu_info() == {} and "tidak terbaca" in sc.get_gpu()
    finally:
        undo()
    undo = with_gpu(line="NVIDIA-SMI has failed because it couldn't communicate")
    try:
        assert sc.gpu_info() == {}
    finally:
        undo()

    def hangs(*a, **k):
        raise subprocess.TimeoutExpired("nvidia-smi", 2)
    undo = with_gpu()
    sc.subprocess.run = hangs
    try:
        assert sc.gpu_info() == {}
    finally:
        undo()


def test_heat_of_one_part():
    real = sc.temperatures
    sc.temperatures = lambda sensors=None, gpu=True: {"cpu": 52.0, "ssd": 41.0, **({"gpu": 83.0} if gpu else {})}
    try:
        said = sc.get_temperature("gpu")
        assert said.startswith("Suhu GPU 83 derajat") and "cukup panas" in said and "CPU" not in said and "SSD" not in said
        said = sc.get_temperature("cpu")
        assert said.startswith("Suhu CPU 52 derajat") and "normal" not in said and "GPU" not in said
        said = sc.get_temperature("ssd")
        assert said.startswith("Suhu SSD 41 derajat")
        for whole in (sc.get_temperature(), sc.get_temperature("laptop")):
            assert all(p in whole for p in ("CPU 52", "GPU 83", "SSD 41")), whole
    finally:
        sc.temperatures = real


def test_a_part_that_cannot_be_read_says_so():
    real = (sc.temperatures, sc._nvidia_asleep)
    sc.temperatures, sc._nvidia_asleep = (lambda sensors=None, gpu=True: {"cpu": 52.0}), (lambda: False)
    try:
        assert "tidak bisa dibaca" in sc.get_temperature("gpu")
    finally:
        sc.temperatures, sc._nvidia_asleep = real


def test_wordings_keep_every_number():
    for raw, numbers in ((f"RAM terpakai 10,5 dari 15,3 GB, 68 persen, {T}.", ["10,5", "15,3", "68"]), (f"CPU 6 persen, 88 derajat, {T}.", ["6 persen", "88"]), (f"CPU 6 persen, {T}.", ["6 persen"]),
                         (f"GPU RTX 3050 dipakai 37 persen, VRAM 3,3 dari 4 GB, 46 derajat, {T}.", ["37", "3,3", "4 GB", "46"])):
        wordings = persona.variants(raw, tries=40)
        assert len(wordings) >= 2, raw
        for wording in wordings:
            assert all(n in wording for n in numbers), wording


def test_the_hud_gets_the_card_and_the_same_ram():
    undo = with_gpu()
    try:
        stats = hud_server._stats()
    finally:
        undo()
    assert stats["gpu"]["name"] == "RTX 3050" and stats["gpu"]["temp"] == 46
    assert abs(stats["ram_used"] / stats["ram_total"] * 100 - stats["ram"]) < 3, "the gauge and its GB say the same"


def test_the_hud_page_shows_it():
    page = Path("hud/index.html").read_text(encoding="utf-8")
    for part in ('id="g-gpu"', 'id="gpuName"', 'id="gpuSub"', "updateGpu(s.gpu)", ".gauges.no-gpu"):
        assert part in page, part
    assert page.index('id="g-cpu"') < page.index('id="g-gpu"') < page.index('id="g-ram"')


if __name__ == "__main__":
    ok = True
    for test in [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]:
        try:
            test()
            print(f"✓ {test.__name__}")
        except Exception as e:
            ok = False
            import traceback
            print(f"✗ {test.__name__}: {e!r}")
            traceback.print_exc()
    print("semua lulus" if ok else "ADA YANG GAGAL")
    sys.stdout.flush()
    os._exit(0 if ok else 1)
