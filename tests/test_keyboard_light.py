"""The keyboard's RGB off at bedtime and when going out, back as it was (20 Nov). A made-up driver folder: the real keyboard, and the real
logs/keyboard_light.json, are never touched."""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import assist
import keyboard_light as kb
import sleep_assistant as sa
from test_round_11nov import replaced


def _driver(effect="3,2,100,1,0,255,0", zones="000000,000000,000000,000000,100"):
    folder = Path(tempfile.mkdtemp())
    (folder / "four_zone_mode").write_text(effect + "\n")
    (folder / "per_zone_mode").write_text(zones + "\n")
    return folder


def _fake(folder):
    return replaced(kb, KB_DIR=folder, STATE_FILE=folder / "state.json")


def test_off_and_back_as_it_was():
    folder = _driver()
    with _fake(folder):
        assert kb.available()
        assert kb.off()
        assert (folder / "per_zone_mode").read_text().strip() == "000000,000000,000000,000000,0", "dark"
        assert not kb.off(), "already dark: nothing to do, the first saved state stays"
        assert kb.restore()
        assert (folder / "four_zone_mode").read_text().strip() == "3,2,100,1,0,255,0", "the wave effect back"
        assert (folder / "per_zone_mode").read_text().strip() == "000000,000000,000000,000000,100"
        assert not kb.restore(), "once"
    folder = _driver(effect="0,1,100,1,0,0,0", zones="ff0000,00ff00,0000ff,ffffff,80")
    with _fake(folder):
        assert kb.off() and kb.restore()
        assert (folder / "per_zone_mode").read_text().strip() == "ff0000,00ff00,0000ff,ffffff,80", "static colours back"
        assert (folder / "four_zone_mode").read_text().strip() == "0,1,100,1,0,0,0", "no effect switched on"


def test_nothing_without_the_right_to_write():
    folder = _driver()
    for f in folder.iterdir():
        f.chmod(0o444)
    with _fake(folder):
        assert not kb.available() and not kb.off()
    with replaced(kb, KB_DIR=Path("/sys/devices/platform/acer-wmi/four_zoned_kb")):
        assert not kb.available(), "never the real keyboard while the tests run"


def test_bedtime_and_going_out_switch_it_off_and_back():
    import test_round_18nov_c as night
    folder = _driver()
    with _fake(folder):
        world = night._World(playing=False)
        reply, _ = night._sleep(world)
        assert "lampu keyboard" in reply and "dimatikan" in reply, reply
        assert (folder / "per_zone_mode").read_text().strip().endswith(",0")
        said = night._woke(world, 30, 22)
        assert "keyboard" in said and (folder / "four_zone_mode").read_text().strip() == "3,2,100,1,0,255,0", said
        assert not (folder / "state.json").exists()
    import test_going_out as going
    folder = _driver()
    with _fake(folder):
        screen, done = going._Screen(), []
        with going._leave(screen, done):
            said = assist.leaving()
            assert "lampu keyboard" in said, said
            assert (folder / "per_zone_mode").read_text().strip().endswith(",0")
            assist._on_return(600, "input", False, time.time() - 600)
        assert (folder / "per_zone_mode").read_text().strip().endswith(",100"), "back when the user is"


def test_switched_off_by_hand_stays_off():
    """"matikan RGB keyboard" (21 Nov: not understood). Off by hand, it doesn't come back by itself at a return or in the morning."""
    import brain
    import test_router
    test_router.setup_module()
    assert brain._route("matikan lampu keyboard") == ("keyboard_backlight", {"on": False}), "not the room lamp"
    assert brain._route("nyalakan rgb keyboard") == ("keyboard_backlight", {"on": True})
    folder = _driver()
    with _fake(folder):
        assert "matikan" in kb.keyboard_backlight(False)
        assert not kb.waiting() and not kb.restore(), "not brought back by a return or a wake"
        assert (folder / "per_zone_mode").read_text().strip().endswith(",0")
        assert "nyalakan" in kb.keyboard_backlight(True)
        assert (folder / "four_zone_mode").read_text().strip() == "3,2,100,1,0,255,0"
        assert kb.off() and kb.waiting(), "bedtime: comes back by itself"
        kb.keyboard_backlight(False)
        assert not kb.waiting(), "and switched off by hand meanwhile: stays off"
    folder = _driver(effect="0,1,0,1,0,0,0", zones="000000,000000,000000,000000,0")
    with _fake(folder):
        assert "nyalakan" in kb.keyboard_backlight(True)
        assert (folder / "per_zone_mode").read_text().strip() == "ffffff,ffffff,ffffff,ffffff,100", "dark by itself: white, full"


def test_rgb_laptop_is_never_the_room_lamp():
    """21 Nov 15.55, twice: "matikan RGB laptop" -> the local brain -> lamp_power(on=False, name='RGB laptop') -> the room lamp went off (a name no
    lamp has fell back to the first lamp)."""
    import brain
    import local_router
    import smarthome
    import test_router
    test_router.setup_module()
    for said, on in (("matikan RGB laptop", False), ("nyalakan RGB laptop", True), ("matikan rgb", False), ("matikan lampu laptop", False)):
        assert brain._route(said) == ("keyboard_backlight", {"on": on}), said
    assert brain._route("matikan laptop") == ("shutdown_pc", {}), "the laptop itself stays the laptop"
    assert not local_router.believable("lamp_power", "matikan RGB laptop") and local_router.believable("lamp_power", "matikan lampu kamar")
    sent = []
    folder = _driver()
    with _fake(folder), replaced(smarthome, _send=lambda d, change: sent.append(change) or "", _devices=lambda: [{"name": "lampu", "id": "x"}]):
        assert "keyboard" in smarthome.lamp_power(on=False, name="RGB laptop").lower()
        assert "keyboard" in smarthome.lamp_color("merah", name="rgb keyboard").lower()
    assert sent == [], "the room lamp is not touched"
    assert (folder / "per_zone_mode").read_text().strip().endswith(",0"), "the keyboard went dark instead"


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
