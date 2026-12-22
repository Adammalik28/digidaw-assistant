"""Tests for Digidaw's first-time setup wizard, credential hygiene, HUD setup APIs, and voice routes."""
import contextlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@contextlib.contextmanager
def replaced(obj, **attrs):
    saved = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in saved.items():
            setattr(obj, k, v)


def test_env_save_append_clear_and_0600_permissions():
    import config
    import setup_manager
    import settings

    with tempfile.TemporaryDirectory() as tmp:
        env_file = Path(tmp) / ".env"
        env_file.write_text("# Komentar penting\nUNRELATED_KEY=hello\n", encoding="utf-8")
        old_env = os.environ.get("GEMINI_API_KEY")
        try:
            with replaced(config, ENV_FILE=env_file, GEMINI_API_KEY=""):
                res1 = setup_manager.save_gemini_keys("KEY_SATU_12345678", mode="replace")
                assert res1["ok"] and res1["count"] == 1
                assert res1["masked"] == ["KEY_••••5678"]
                assert "KEY_SATU_12345678" not in res1["masked"][0]
                mode = stat.S_IMODE(env_file.stat().st_mode)
                assert mode == 0o600, f"Expected 0600, got {oct(mode)}"
                content = env_file.read_text(encoding="utf-8")
                assert "# Komentar penting" in content and "UNRELATED_KEY=hello" in content

                # Append backup key without duplicating existing
                res2 = setup_manager.save_gemini_keys("KEY_SATU_12345678, KEY_DUA_87654321", mode="append")
                assert res2["count"] == 2
                assert len(res2["masked"]) == 2
                assert config.GEMINI_API_KEY == "KEY_SATU_12345678,KEY_DUA_87654321"

                # Schema exposes masked summary & count, never raw value
                sec_field = next(f for f in settings.schema() if f["key"] == "GEMINI_API_KEY")
                assert sec_field["value"] == ""
                assert sec_field["has_value"] is True
                assert sec_field["count"] == 2
                assert "KEY_SATU_12345678" not in json.dumps(sec_field)

                # Clear removes GEMINI_API_KEY while preserving UNRELATED_KEY
                res3 = setup_manager.save_gemini_keys("", mode="clear")
                assert res3["count"] == 0 and not res3["configured"]
                after = env_file.read_text(encoding="utf-8")
                assert "GEMINI_API_KEY=" not in after and "UNRELATED_KEY=hello" in after
        finally:
            if old_env is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = old_env
            import llm
            llm.reset_keys()


def test_gcal_oauth_upload_validation_and_permissions():
    import gcal_sync
    import setup_manager

    with tempfile.TemporaryDirectory() as tmp:
        cfg_dir = Path(tmp) / "digidaw"
        client_file = cfg_dir / "google_client.json"
        token_file = cfg_dir / "google_token.json"
        with replaced(gcal_sync, CONFIG_DIR=cfg_dir, CLIENT_FILE=client_file, TOKEN_FILE=token_file):
            for bad in (b"", b"not json", json.dumps({"web": {"client_id": "x"}}).encode(), b"x" * 70_000):
                try:
                    setup_manager.save_gcal_client_json(bad)
                    raise AssertionError("Expected ValueError for invalid OAuth JSON")
                except ValueError:
                    pass

            good = json.dumps({"installed": {"client_id": "123.apps.googleusercontent.com", "client_secret": "sec_abc"}}).encode()
            res = setup_manager.save_gcal_client_json(good)
            assert res["ok"] and res["gcal"]["configured"] and not res["gcal"]["connected"]
            assert client_file.exists()
            assert stat.S_IMODE(client_file.stat().st_mode) == 0o600


def test_tuya_lamp_save_list_delete_and_secret_masking():
    import config
    import setup_manager
    import smarthome

    with tempfile.TemporaryDirectory() as tmp:
        env_file = Path(tmp) / ".env"
        dev_file = Path(tmp) / "smarthome.json"
        dev_id = "bf1234567890abcd"
        env_key = f"TUYA_KEY_{dev_id}"
        try:
            with replaced(config, ENV_FILE=env_file), replaced(smarthome, DEVICES_FILE=dev_file):
                # Reject invalid IP / missing key
                try:
                    setup_manager.save_lamp({"name": "kamar", "id": dev_id, "ip": "999.bad", "local_key": "1234567890abcdef"})
                    raise AssertionError("Expected ValueError on bad IP")
                except ValueError:
                    pass
                try:
                    setup_manager.save_lamp({"name": "kamar", "id": dev_id, "ip": "192.168.1.20", "local_key": ""})
                    raise AssertionError("Expected ValueError on missing Local Key")
                except ValueError:
                    pass

                res = setup_manager.save_lamp({
                    "name": "lampu meja",
                    "id": dev_id,
                    "ip": "192.168.1.25",
                    "version": "3.4",
                    "local_key": "supersecret12345",
                })
                assert res["ok"] and len(res["lamps"]) == 1
                lamp = res["lamps"][0]
                assert lamp["name"] == "lampu meja" and lamp["has_key"] is True
                assert "supersecret12345" not in json.dumps(lamp)
                assert lamp["masked_key"] == "supe••••2345"
                assert stat.S_IMODE(env_file.stat().st_mode) == 0o600

                dres = setup_manager.delete_lamp(dev_id)
                assert dres["ok"] and dres["lamps"] == []
                assert env_key not in os.environ
                assert env_key not in env_file.read_text(encoding="utf-8")
        finally:
            os.environ.pop(env_key, None)


def test_quick_setup_apply_and_readiness_status():
    import config
    import setup_manager

    with tempfile.TemporaryDirectory() as tmp:
        env_file = Path(tmp) / ".env"
        settings_file = Path(tmp) / "settings.json"
        old_env = os.environ.get("GEMINI_API_KEY")
        try:
            with replaced(config, ENV_FILE=env_file, SETTINGS_FILE=settings_file,
                          GEMINI_API_KEY="", SETUP_COMPLETED=False,
                          USER_TITLE="Sir", DEFAULT_CITY="", MOBILE_PIN="9988"):
                assert setup_manager.is_setup_needed() is True
                st0 = setup_manager.readiness_status(probe_ollama=False)
                assert st0["setup_needed"] is True and not st0["gemini"]["configured"]

                res = setup_manager.apply_quick_setup({
                    "gemini_api_key": "TEMP_KEY_ABCDEF12",
                    "values": {
                        "USER_TITLE": "Tuan",
                        "DEFAULT_CITY": "Bandung",
                        "MOBILE_PIN": "",        # blank must NOT erase existing PIN
                    },
                    "mark_completed": True,
                })
                assert res["ok"]
                assert "GEMINI_API_KEY" in res["changed"]
                assert config.USER_TITLE == "Tuan"
                assert config.DEFAULT_CITY == "Bandung"
                assert config.MOBILE_PIN == "9988"
                assert config.SETUP_COMPLETED is True
                assert setup_manager.is_setup_needed() is False
                saved = json.loads(settings_file.read_text(encoding="utf-8"))
                assert saved["SETUP_COMPLETED"] is True
                assert "GEMINI_API_KEY" not in saved
        finally:
            if old_env is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = old_env
            import llm
            llm.reset_keys()


def test_failed_settings_are_not_applied_to_the_running_session():
    import config
    import settings
    import setup_manager

    with tempfile.TemporaryDirectory() as tmp, \
         replaced(config, SETTINGS_FILE=Path(tmp) / "settings.json", ENV_FILE=Path(tmp) / ".env",
                  GEMINI_API_KEY="old", MIC_AUTO_RESTORE=True, SETUP_COMPLETED=False), \
         patch.dict(os.environ, GEMINI_API_KEY="old"), patch.object(setup_manager, "readiness_status", return_value={}):
        config.SETTINGS_FILE.write_text('{"USER_TITLE":"Test"}')
        config.ENV_FILE.write_text("GEMINI_API_KEY=old\n")
        before = config.SETTINGS_FILE.read_bytes()
        for invalid in [{"MOBILE_PIN": "wrong"}, {"STT_PRIVACY_MODE": "maybe"}, {"FOLLOWUP_SECONDS": "inf"}]:
            try:
                setup_manager.apply_quick_setup({
                    "gemini_api_key": "temporary",
                    "values": {"MIC_AUTO_RESTORE": "false", **invalid},
                })
                raise AssertionError("invalid form accepted")
            except ValueError:
                pass
            assert config.SETTINGS_FILE.read_bytes() == before
            assert config.ENV_FILE.read_text() == "GEMINI_API_KEY=old\n"
            assert config.MIC_AUTO_RESTORE and not config.SETUP_COMPLETED
            assert config.GEMINI_API_KEY == os.environ["GEMINI_API_KEY"] == "old"
        with patch("storage.save_json", side_effect=OSError("disk full")):
            try:
                settings.save({"MIC_AUTO_RESTORE": False})
                raise AssertionError("disk failure ignored")
            except OSError:
                pass
            assert config.MIC_AUTO_RESTORE
        with patch.object(setup_manager, "_write_env_lines", side_effect=OSError("disk full")):
            try:
                setup_manager.apply_quick_setup({"gemini_api_key": "temporary", "values": {"MIC_AUTO_RESTORE": False}})
                raise AssertionError("credential write failure ignored")
            except OSError:
                pass
            assert json.loads(config.SETTINGS_FILE.read_text()) == json.loads(before)
            assert config.GEMINI_API_KEY == os.environ["GEMINI_API_KEY"] == "old"
            assert config.MIC_AUTO_RESTORE and not config.SETUP_COMPLETED


def test_pin_is_write_only_and_can_only_be_removed_explicitly():
    import config
    import settings
    import setup_manager

    with tempfile.TemporaryDirectory() as tmp, \
         replaced(config, SETTINGS_FILE=Path(tmp) / "settings.json", SETUP_COMPLETED=False, MOBILE_PIN="051286"), \
         patch.object(setup_manager, "readiness_status", return_value={}), patch("mobile_server.logout_all") as logout:
        field = next(item for item in settings.schema() if item["key"] == "MOBILE_PIN")
        assert field["type"] == "pin" and field["has_value"] and field["value"] == ""
        assert config.MOBILE_PIN not in json.dumps(field)
        for blank in (None, "", " "):
            setup_manager.apply_quick_setup({"values": {"MOBILE_PIN": blank}, "mark_completed": "false",
                                             "clear_mobile_pin": "false"})
            assert config.MOBILE_PIN == "051286" and not config.SETUP_COMPLETED
        logout.assert_not_called()
        settings.save({"MOBILE_PIN": "006789"})
        assert config.MOBILE_PIN == "006789" and logout.call_count == 1
        settings.save({"MOBILE_PIN": None}, clear_mobile_pin=True)
        assert config.MOBILE_PIN == "" and logout.call_count == 2
        assert not next(f for f in settings.schema() if f["key"] == "MOBILE_PIN")["has_value"]


def test_reloading_switches_preserves_profile_paths_and_ignores_bad_flags():
    import config

    with tempfile.TemporaryDirectory() as tmp, \
         replaced(config, SETTINGS_FILE=Path(tmp) / "settings.json", STT_PRIVACY_MODE=True, MIC_AUTO_RESTORE=True,
                  ENV_FILE=Path(tmp) / ".env"):
        config.SETTINGS_FILE.write_text(json.dumps({"MIC_AUTO_RESTORE": "false", "STT_PRIVACY_MODE": "?", "ENV_FILE": "/bad"}))
        config._load_user_settings()
        assert config.MIC_AUTO_RESTORE is False and config.STT_PRIVACY_MODE is True
        assert config.ENV_FILE == Path(tmp) / ".env"


def test_custom_runtime_starts_clean_and_only_loads_its_own_settings():
    # Copy just the configuration module, with synthetic installation data beside it.
    # The test must also work on a machine with no Digidaw settings or API keys.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        profile = root / "profile"
        (root / "config.py").write_bytes((ROOT / "config.py").read_bytes())
        (root / ".env").write_text("GEMINI_API_KEY=installation-key\n")
        (root / "settings.json").write_text('{"USER_TITLE":"Installation"}')
        (root / "habits.json").write_text('{"app":"example"}')
        env = {"DIGIDAW_RUNTIME_DIR": str(profile), "PYTHONPATH": str(ROOT), "HOME": str(root)}

        def read_profile():
            code = ("import config, json; print(json.dumps([config.USER_TITLE, config.GEMINI_API_KEY, "
                    "str(config.SETTINGS_FILE.parent), str(config.ENV_FILE.parent)]))")
            return json.loads(subprocess.check_output([sys.executable, "-c", code], cwd=root, env=env, text=True))

        assert read_profile() == ["Sir", "", str(profile), str(profile)]
        assert not (profile / "settings.json").exists() and not (profile / "habits.json").exists()
        (profile / ".env").write_text("GEMINI_API_KEY=profile-key\n")
        (profile / "settings.json").write_text('{"USER_TITLE":"Kak"}')
        assert read_profile() == ["Kak", "profile-key", str(profile), str(profile)]


def test_parallel_control_panel_updates_and_private_backups():
    import config
    import settings

    with tempfile.TemporaryDirectory() as tmp, \
         replaced(config, SETTINGS_FILE=Path(tmp) / "settings.json", MIC_AUTO_RESTORE=True,
                  STT_PRIVACY_MODE=False, OFFLINE_STT=True):
        file = config.SETTINGS_FILE
        edits = [{"MIC_AUTO_RESTORE": "false"}, {"STT_PRIVACY_MODE": "true"}, {"OFFLINE_STT": 0}]
        with ThreadPoolExecutor(max_workers=len(edits)) as pool:
            results = list(pool.map(settings.save, edits))
        assert [result["changed"] for result in results] == [list(edit) for edit in edits]
        assert config.MIC_AUTO_RESTORE is False and config.STT_PRIVACY_MODE is True and config.OFFLINE_STT is False
        assert json.loads(file.read_text()) == {"MIC_AUTO_RESTORE": False, "STT_PRIVACY_MODE": True, "OFFLINE_STT": False}
        backup = file.with_name(file.name + ".bak")
        assert stat.S_IMODE(file.stat().st_mode) == stat.S_IMODE(backup.stat().st_mode) == 0o600
        assert len(json.loads(backup.read_text())) == 2
        settings.save({"MIC_AUTO_RESTORE": "off"})
        assert len(json.loads(backup.read_text())) == 2, "saving unchanged preferences replaced the useful backup"


def test_voice_routes_and_tools_registered():
    import brain
    import setup_manager

    assert "open_setup_settings" in brain.TOOL_MAP
    assert "check_setup_status" in brain.TOOL_MAP
    assert "open_setup_settings" not in brain.DROPPED_TOOLS
    assert "check_setup_status" not in brain.DROPPED_TOOLS

    cases = [
        ("buka setup cepat", "open_setup_settings", "Setup Cepat"),
        ("setup awal digidaw", "open_setup_settings", "Setup Cepat"),
        ("atur api key", "open_setup_settings", "Setup Cepat"),
        ("ganti api key digidaw", "open_setup_settings", "Setup Cepat"),
        ("buka control panel", "open_setup_settings", "Setup Cepat"),
        ("buka pengaturan suara", "open_setup_settings", "suara"),
        ("buka pengaturan ai", "open_setup_settings", "ai"),
        ("cek kesiapan setup", "check_setup_status", None),
        ("status konfigurasi digidaw", "check_setup_status", None),
    ]
    for phrase, expected_tool, expected_sec in cases:
        hit = brain._route(phrase)
        assert hit is not None, f"Route missed: {phrase!r}"
        tool, kwargs = hit
        assert tool == expected_tool, f"{phrase!r} -> {tool!r}, expected {expected_tool!r}"
        if expected_sec is not None:
            assert kwargs.get("section") == expected_sec, f"{phrase!r} -> {kwargs!r}"

    # Must NOT hijack alarm settings or unrelated system settings
    alarm_hit = brain._route("pengaturan alarm")
    assert alarm_hit is not None and alarm_hit[0] == "sound_settings", alarm_hit
    wifi_hit = brain._route("buka pengaturan wifi")
    assert wifi_hit is None or wifi_hit[0] != "open_setup_settings", wifi_hit

    # Tool opens requested section
    opened = []
    import hud_server
    with replaced(hud_server, open_settings=lambda sec: opened.append(sec)):
        msg = setup_manager.open_setup_settings("suara")
    assert opened == ["Suara"] and "Suara" in msg


def test_cli_wizard_status_and_shell_syntax():
    import setup_wizard

    rc = setup_wizard.main(["--status"])
    assert rc == 0
    proc = subprocess.run(["bash", "-n", str(ROOT / "setup_digidaw.sh")], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"  ✓ {name}")
    print("semua lulus")
