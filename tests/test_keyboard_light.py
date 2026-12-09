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
    return replaced(kb, KB_DIR=folder, STATE_FILE=folder / "state.json", LAST_LIT_FILE=folder / "pref.json")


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
        assert (folder / "per_zone_mode").read_text().strip().endswith(",0"), "the keyboard went dark instead"
        assert "keyboard" in smarthome.lamp_color("merah", name="rgb keyboard").lower()
    assert sent == [], "the room lamp is not touched"
    assert (folder / "per_zone_mode").read_text().strip() == "ff0000,ff0000,ff0000,ff0000,100"


def test_stale_state_file_never_blocks_turning_off():
    """Dec 7 bug: a stale logs/keyboard_light.json left behind after reboot, Fn+F10, or workspace_sessions
    restore caused leaving(), go_to_sleep(), and keyboard_backlight(False) to skip hardware writes and lie."""
    import json
    import test_going_out as going
    import test_round_18nov_c as night

    # 1. Manual "matikan keyboard" with a stale state.json while hardware is physically LIT
    folder = _driver(effect="3,2,100,1,0,0,0", zones="000000,000000,000000,000000,100")
    state_file = folder / "state.json"
    state_file.write_text(json.dumps({"effect": "3,2,100,1,0,0,0", "zones": "000000,000000,000000,000000,100",
                                      "why": "manual", "active": "effect"}))
    with _fake(folder):
        reply = kb.keyboard_backlight(False)
        assert "matikan" in reply and "sudah mati" not in reply, reply
        assert kb._is_off(*kb._read()), f"Hardware stayed ON: {kb._read()}"
        # Calling again when genuinely off says "sudah mati" honestly
        assert "sudah mati" in kb.keyboard_backlight(False)
        # Turning back on restores the wave effect
        assert "nyalakan" in kb.keyboard_backlight(True)
        assert (folder / "four_zone_mode").read_text().strip() == "3,2,100,1,0,0,0"

    # 2. "saya akan keluar" with a stale state.json while hardware is physically LIT
    folder = _driver(effect="3,2,100,1,0,0,0", zones="000000,000000,000000,000000,100")
    (folder / "state.json").write_text(json.dumps({"effect": "3,2,100,1,0,0,0", "zones": "000000,000000,000000,000000,100",
                                                   "why": "manual", "active": "effect"}))
    with _fake(folder):
        screen, done = going._Screen(), []
        with going._leave(screen, done):
            said = assist.leaving()
            assert "lampu keyboard" in said, said
            assert kb._is_off(*kb._read()), f"leaving() left keyboard ON: {kb._read()}"
            assert kb.waiting(), "leaving() must arm auto-restore on return"
            assist._on_return(600, "input", False, time.time() - 600)
        assert (folder / "four_zone_mode").read_text().strip() == "3,2,100,1,0,0,0"

    # 3. "saya mau tidur" with a stale state.json while hardware is physically LIT
    folder = _driver(effect="3,2,100,1,0,0,0", zones="000000,000000,000000,000000,100")
    (folder / "state.json").write_text(json.dumps({"effect": "3,2,100,1,0,0,0", "zones": "000000,000000,000000,000000,100",
                                                   "why": "manual", "active": "effect"}))
    with _fake(folder):
        world = night._World(playing=False)
        reply, _ = night._sleep(world)
        assert "lampu keyboard" in reply, reply
        assert kb._is_off(*kb._read()), f"go_to_sleep() left keyboard ON: {kb._read()}"
        night._woke(world, 30, 22)
        assert (folder / "four_zone_mode").read_text().strip() == "3,2,100,1,0,0,0"

    # 4. keyboard_backlight(True) while already physically ON clears stale state.json instead of overwriting
    folder = _driver(effect="3,2,100,1,0,0,0", zones="000000,000000,000000,000000,100")
    (folder / "state.json").write_text(json.dumps({"effect": "0,1,100,1,0,0,0", "zones": "ff0000,ff0000,ff0000,ff0000,50",
                                                   "why": "auto", "active": "zones"}))
    with _fake(folder):
        assert "sudah menyala" in kb.keyboard_backlight(True)
        assert not (folder / "state.json").exists()
        assert (folder / "four_zone_mode").read_text().strip() == "3,2,100,1,0,0,0"


def test_keyboard_color_brightness_and_effects():
    """Dec 9 feature/fix: Acer Nitro keyboard RGB supports colours, brightness, and animated effects directly."""
    import brain
    import smarthome
    import test_router
    test_router.setup_module()

    assert brain._route("ubah lampu keyboard ke warna merah") == ("keyboard_color", {"color": "merah"})
    assert brain._route("lampu keyboard warna biru") == ("keyboard_color", {"color": "biru"})
    assert brain._route("lampu keyboard mode pelangi") == ("keyboard_effect", {"effect": "pelangi"})
    assert brain._route("lampu keyboard mode bernapas") == ("keyboard_effect", {"effect": "bernapas"})
    assert brain._route("kecerahan lampu keyboard 50 persen") == ("keyboard_brightness", {"percent": 50})
    assert brain._route("redupkan lampu keyboard") == ("keyboard_brightness", {"percent": -30, "relative": True})

    folder = _driver(effect="0,1,100,1,0,0,0", zones="ffffff,ffffff,ffffff,ffffff,100")
    (folder / "state.json").write_text('{"why":"manual"}')
    sent = []
    with _fake(folder), replaced(smarthome, _send=lambda d, change: sent.append(change) or "", _devices=lambda: [{"name": "lampu", "id": "x"}]):
        # Colour change writes per_zone_mode and clears stale state.json
        reply = kb.keyboard_color("merah")
        assert "merah" in reply.lower() and "keyboard" in reply.lower(), reply
        assert (folder / "per_zone_mode").read_text().strip() == "ff0000,ff0000,ff0000,ff0000,100"
        assert not (folder / "state.json").exists()

        # Brightness absolute & relative on static zones
        assert "50 persen" in kb.keyboard_brightness(50)
        assert (folder / "per_zone_mode").read_text().strip() == "ff0000,ff0000,ff0000,ff0000,50"
        assert "20 persen" in kb.keyboard_brightness(-30, relative=True)
        assert (folder / "per_zone_mode").read_text().strip() == "ff0000,ff0000,ff0000,ff0000,20"

        # Animated effects write valid acer-wmi four_zone_mode (wave requires direction=1)
        assert "pelangi" in kb.keyboard_effect("pelangi").lower()
        assert (folder / "four_zone_mode").read_text().strip() == "3,5,20,1,0,0,0"
        # Simulate driver zeroing per_zone brightness while effect is active, then adjust brightness
        (folder / "per_zone_mode").write_text("000000,000000,000000,000000,0")
        assert "80 persen" in kb.keyboard_brightness(80)
        assert (folder / "four_zone_mode").read_text().strip() == "3,5,80,1,0,0,0"

        # Delegation via smarthome never touches room lamp
        assert "keyboard" in smarthome.lamp_scene("neon", name="keyboard laptop").lower()
        assert (folder / "four_zone_mode").read_text().strip() == "2,5,80,0,0,0,0"
        assert "keyboard" in smarthome.lamp_brightness(60, name="rgb keyboard").lower()
        assert (folder / "four_zone_mode").read_text().strip() == "2,5,60,0,0,0,0"
    assert sent == [], "room lamp must remain untouched"


def test_rgb_effect_preserved_when_per_zone_has_nonblack_colours():
    """Dec 9 real Acer Nitro acer-wmi bug: per_zone_mode_show ALWAYS reports the last EC colours + effect.brightness
    (e.g. ffffff,ffffff,ffffff,ffffff,100) even when four_zone_mode runs an RGB wave (3,5,100,1,0,0,0).
    off() -> restore() and brightness changes must keep the RGB effect instead of collapsing into static white."""
    import brain
    import test_router
    test_router.setup_module()
    assert brain._route("ubah lampu keyboard ke rgb") == ("keyboard_effect", {"effect": "rgb"})
    assert brain._route("lampu keyboard mode rgb") == ("keyboard_effect", {"effect": "rgb"})

    # Real hardware state when RGB wave runs after white was ever set in EC registers:
    folder = _driver(effect="3,5,100,1,0,0,0", zones="ffffff,ffffff,ffffff,ffffff,100")
    with _fake(folder):
        assert kb._effect_active(*kb._read()) is True
        assert kb.off("manual")
        assert (folder / "per_zone_mode").read_text().strip().endswith(",0")
        assert kb.restore(force=True)
        assert (folder / "four_zone_mode").read_text().strip() == "3,5,100,1,0,0,0", "RGB wave must come back, not white!"

        # Brightness adjustment while RGB wave runs with non-black per_zone_mode updates four_zone_mode, NOT per_zone_mode
        assert "60 persen" in kb.keyboard_brightness(60)
        assert (folder / "four_zone_mode").read_text().strip() == "3,5,60,1,0,0,0"

        # If keyboard goes dark externally (e.g. Fn+F10 / reboot) without state.json, turning on restores remembered RGB pref
        (folder / "four_zone_mode").write_text("0,0,0,0,0,0,0\n")
        (folder / "per_zone_mode").write_text("000000,000000,000000,000000,0\n")
        (folder / "state.json").unlink(missing_ok=True)
        assert "nyalakan" in kb.keyboard_backlight(True)
        assert (folder / "four_zone_mode").read_text().strip() == "3,5,100,1,0,0,0"


def test_keyboard_settings_menu_api_and_routes():
    """Full /keyboard floating settings menu: voice routes, 4-zone independent colours, 8 effects, presets, HTTP API."""
    import json
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    import brain
    import hud_server
    import test_router
    test_router.setup_module()

    for phrase in (
        "buka menu keyboard",
        "buka pengaturan keyboard",
        "buka pengaturan lampu keyboard",
        "pengaturan rgb keyboard",
        "atur lampu keyboard",
    ):
        assert brain._route(phrase) == ("open_keyboard_settings", {}), phrase
    for phrase in ("tutup menu keyboard", "tutup pengaturan keyboard", "tutup pengaturan lampu keyboard"):
        assert brain._route(phrase) == ("close_keyboard_settings", {}), phrase

    folder = _driver(effect="3,5,100,1,0,0,0", zones="ffffff,ffffff,ffffff,ffffff,100")
    with _fake(folder):
        st = kb.status()
        assert st["available"] is True and st["on"] is True and st["mode"] == 3 and st["brightness"] == 100
        assert len(st["effects"]) == 8 and len(st["presets"]) == 8

        # 4 independent zone colours
        r1 = kb.apply_config({"mode": 0, "zones": ["#ff0000", "#00ff00", "#0000ff", "#ffdd00"], "brightness": 80})
        assert r1["ok"] is True
        assert (folder / "per_zone_mode").read_text().strip() == "ff0000,00ff00,0000ff,ffdd00,80"

        # Wave with speed=7 & direction=2 (LTR)
        r2 = kb.apply_config({"mode": 3, "speed": 7, "brightness": 90, "direction": 2})
        assert r2["ok"] is True
        assert (folder / "four_zone_mode").read_text().strip() == "3,7,90,2,0,0,0"

        # Shifting with custom colour
        r3 = kb.apply_config({"mode": 4, "speed": 4, "brightness": 75, "direction": 1, "color": "#ff1493"})
        assert r3["ok"] is True
        assert (folder / "four_zone_mode").read_text().strip() == "4,4,75,1,255,20,147"

        # One-click Cyberpunk preset
        r4 = kb.apply_config({"preset": "cyberpunk"})
        assert r4["ok"] is True
        assert (folder / "per_zone_mode").read_text().strip() == "00e5ff,8800ff,ff1493,0044ff,100"

        # HTTP /keyboard page & /api/keyboard-light GET + POST
        srv = ThreadingHTTPServer(("127.0.0.1", 0), hud_server._Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with replaced(hud_server, ALLOWED_HOSTS={f"127.0.0.1:{port}", f"localhost:{port}"}):
                with opener.open(f"http://127.0.0.1:{port}/keyboard", timeout=5) as resp:
                    html = resp.read().decode("utf-8")
                assert resp.status == 200 and "PENGATURAN KEYBOARD RGB" in html and "zonesGrid" in html

                get_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/keyboard-light",
                    headers={"X-Digidaw-Token": hud_server.TOKEN},
                )
                with opener.open(get_req, timeout=5) as resp2:
                    gdata = json.loads(resp2.read().decode("utf-8"))
                assert resp2.status == 200 and gdata["available"] is True

                post_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/keyboard-light",
                    data=json.dumps({"preset": "sunset"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Digidaw-Token": hud_server.TOKEN},
                    method="POST",
                )
                with opener.open(post_req, timeout=5) as resp3:
                    pdata = json.loads(resp3.read().decode("utf-8"))
                assert resp3.status == 200 and pdata["ok"] is True
                assert (folder / "per_zone_mode").read_text().strip() == "ff2200,ff6600,ffbb00,ff1493,100"
        finally:
            srv.shutdown()
            srv.server_close()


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
