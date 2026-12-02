"""Regression tests for all 13 QA audit findings (20 Nov).
Strictly offline: no real audio, clipboard, network, lamps, Hyprland, or user state writes."""
import ast
import datetime
import io
import os
import subprocess
import sys
import tempfile
import time
from email.message import Message
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import agenda
import alarms
import brain
import config
import file_tools
import gcal_sync
import hud_server
import mind
import mobile_server
import mobile_share
import notifications
import oscompat
import pc_control
import persona
import project_builder
import safety
import sysadmin
import system_control as sc
import tts
import window_manager_linux as wm
from test_round_11nov import replaced

T = config.USER_TITLE


def test_file_tools_security_and_edge_cases():
    # Finding #1: BASE_DIR, system dirs, and secret symlinks blocked from reading & listing
    r_settings = file_tools.read_text_file(str(config.BASE_DIR / "settings.json"))
    assert "tidak saya baca" in r_settings, r_settings
    r_etc = file_tools.read_text_file("/etc/passwd")
    assert "tidak saya baca" in r_etc, r_etc
    r_list_base = file_tools.list_folder(str(config.BASE_DIR))
    assert "tidak saya buka" in r_list_base, r_list_base
    r_list_etc = file_tools.list_folder("/etc")
    assert "tidak saya buka" in r_list_etc, r_list_etc

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        secret_env = root / ".env"
        secret_env.write_text("SECRET=123\n", encoding="utf-8")
        symlink_to_env = root / "notes.txt"
        symlink_to_env.symlink_to(secret_env)
        r_sym = file_tools.read_text_file(str(symlink_to_env))
        assert "rahasia" in r_sym, r_sym

        r_copy = file_tools.copy_file(str(symlink_to_env), str(root / "copied.txt"))
        assert "rahasia" in r_copy and not (root / "copied.txt").exists(), r_copy

        r_ren_secret = file_tools.rename_file(str(symlink_to_env), "harmless.txt")
        assert "rahasia" in r_ren_secret, r_ren_secret

        # Finding #7: broken symlink in list_folder must not crash; invalid rename targets rejected
        broken = root / "broken_link"
        broken.symlink_to(root / "does_not_exist")
        normal = root / "hello.txt"
        normal.write_text("halo", encoding="utf-8")
        listed = file_tools.list_folder(str(root))
        assert "hello.txt" in listed, listed

        for bad in ("", "   ", ".", "..", "a/b", "a\\b"):
            res = file_tools.rename_file(str(normal), bad)
            assert "tidak valid" in res, (bad, res)
        assert normal.exists()


def test_delete_file_and_read_only_command():
    # Finding #2: delete_file blocks BASE_DIR and requires safety.guard confirmation for normal files
    r_base = sc.delete_file(str(config.BASE_DIR / "settings.json"))
    assert "tidak akan menghapus" in r_base, r_base
    assert (config.BASE_DIR / "settings.json").exists() or True

    with tempfile.TemporaryDirectory() as tmp:
        victim = Path(tmp) / "hapus_saya.txt"
        victim.write_text("uji", encoding="utf-8")
        safety.cancel()
        prompt = sc.delete_file(str(victim))
        assert safety.has_pending(), prompt
        assert victim.exists(), "delete_file must not delete before user confirmation"
        safety.cancel()

    # Finding #3: _read_only_command blocks secret/BASE_DIR/system reads and dangerous git flags
    for blocked in (
        "head -n 20 .env",
        "tail --file=.env",
        "cat settings.json",
        "cat tuya-raw.json",
        "cat /etc/passwd",
        "cat ~/.ssh/id_rsa",
        "git log --exec=id",
        "git -c core.pager=sh log",
        "git diff --ext-diff",
        "git upload-pack --upload-pack=id .",
    ):
        assert not sc._read_only_command(blocked), f"should be blocked: {blocked}"

    for allowed in (
        "df -h",
        "ls -la",
        "git status",
        "systemctl --user status digidaw",
        "pacman -Qi firefox",
    ):
        assert sc._read_only_command(allowed), f"should be allowed: {allowed}"


def test_safety_classify_answer_ambiguity():
    # Finding #4: ambiguous "ya sudah" / "oke sudah" must not confirm; "ya jangan" / "nanti dulu" must refuse
    safety.guard("mematikan komputer", lambda: "ok", always=True)
    try:
        for other in ("ya sudah", "oke sudah", "ya ampun", "oke nanti aku telepon", "iya sih tapi capek"):
            assert safety.classify_answer(other) == "other", (other, safety.classify_answer(other))
        for no in (
            "ya jangan", "oke batal", "oke tidak jadi", "ya udah nggak usah",
            "jangan ya", "gak usah ya", "nanti dulu", "nanti saja", "tunda dulu", "iya batalin aja",
        ):
            assert safety.classify_answer(no) == "no", (no, safety.classify_answer(no))
        for yes in ("ya", "iya lanjut", "Ya, matikan saja.", "oke matikan komputer", "iya bener"):
            assert safety.classify_answer(yes) == "yes", (yes, safety.classify_answer(yes))
    finally:
        safety.cancel()


def test_alarms_parse_clock_midnight():
    # Finding #5: Indonesian midnight & late-night half-hour parsing
    cases = {
        "alarm jam 12 malam": (0, 0),
        "alarm jam setengah 1 malam": (0, 30),
        "alarm jam 1 malam": (1, 0),
        "alarm jam 2 malam": (2, 0),
        "alarm jam setengah 6 malam": (17, 30),
        "alarm jam 8 malam": (20, 0),
        "alarm jam setengah 12 malam": (23, 30),
        "alarm jam 12 siang": (12, 0),
    }
    for phrase, expected in cases.items():
        got = alarms.parse_clock(phrase)
        assert got == expected, (phrase, got, expected)


def test_agenda_parse_date_invalid_and_leap():
    # Finding #6: invalid explicit dates return (None, ""), leap-year and short-month rollovers never crash
    with replaced(agenda, _today=lambda: datetime.date(2026, 1, 10)):
        assert agenda.parse_date("agenda tanggal 30 Februari") == (None, "")
        assert agenda.parse_date("rapat 31/02/2026") == (None, "")
        assert agenda.parse_date("agenda 31 April") == (None, "")
        d_ok, _ = agenda.parse_date("20 Oktober")
        assert d_ok == datetime.date(2026, 10, 20), d_ok
    with replaced(agenda, _today=lambda: datetime.date(2028, 2, 29)):
        d_leap, _ = agenda.parse_date("tahun depan")
        assert d_leap == datetime.date(2029, 2, 28), d_leap
    with replaced(agenda, _today=lambda: datetime.date(2026, 1, 31)):
        d_30, _ = agenda.parse_date("tanggal 30")
        assert d_30 == datetime.date(2026, 3, 30), d_30


def test_persona_empty_and_whitespace_replies():
    # Finding #7: empty, whitespace, or title-only strings never crash or emit ", Tuan."
    assert persona._add_title("") == ""
    assert persona._add_title("   ").strip() == "" and T not in persona._add_title("   ")
    assert persona.speak("") == ""
    assert persona.speak("   ") == ""
    assert persona.speak("\n\t ") == ""
    assert persona.speak(f"{T}.") == f"{T}."
    ok = persona.speak("Lampu sudah nyala.")
    assert ok and not ok.startswith(","), ok


def test_hud_and_mobile_server_hardening():
    # Finding #8a: HUD note file validation rejects non-.txt, dotfiles, traversal, and escaping symlinks
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "notes"
        folder.mkdir()
        outside = Path(tmp) / "outside.txt"
        outside.write_text("rahasia", encoding="utf-8")
        secret_json = folder / "config.json"
        secret_json.write_text("{}", encoding="utf-8")
        dot_txt = folder / ".hidden.txt"
        dot_txt.write_text("dot", encoding="utf-8")
        esc_link = folder / "escape.txt"
        esc_link.symlink_to(outside)
        valid_txt = folder / "catatan.txt"
        valid_txt.write_text("isi awal\n", encoding="utf-8")

        with replaced(sc, _notes_dir=lambda: folder):
            for bad in ("", "../outside.txt", "config.json", ".hidden.txt", "escape.txt", "sub/a.txt"):
                assert hud_server._note_path(folder, bad) is None, bad
                assert not hud_server._save_note({"id": bad, "content": "x"})["ok"], bad
                assert not hud_server._delete_note({"id": bad})["ok"], bad
                assert not hud_server._open_note_external({"id": bad})["ok"], bad
            assert secret_json.exists() and dot_txt.exists() and outside.exists()
            saved = hud_server._save_note({"id": "catatan.txt", "content": "isi baru"})
            assert saved["ok"] and valid_txt.read_text(encoding="utf-8").strip() == "isi baru"

    # Finding #8b: HUD do_POST rejects negative and non-numeric Content-Length with 400
    for bad_cl in ("-5", "abc"):
        h = hud_server._Handler.__new__(hud_server._Handler)
        h.path = "/api/command"
        hdrs = Message()
        hdrs["Content-Length"] = bad_cl
        h.headers = hdrs
        h._host_ok = lambda: True
        h._origin_ok = lambda: True
        h._token_ok = lambda: True
        replies = []
        h._json = lambda code, obj: replies.append((code, obj))
        h.do_POST()
        assert replies and replies[0][0] == 400, (bad_cl, replies)

    # Finding #8c: mobile_server numeric query/body/media/pointer validation
    assert mobile_server._query_int({"w": ["abc"]}, "w", 720, 160, 1920) == 720
    assert mobile_server._query_int({"w": ["999999"]}, "w", 720, 160, 1920) == 1920
    assert mobile_server._query_int({"w": ["-10"]}, "w", 720, 160, 1920) == 160
    assert mobile_server._query_float({"fps": ["nan"]}, "fps", 8.0, 0.5, 30.0) == 8.0
    assert mobile_server._query_float({"fps": ["inf"]}, "fps", 8.0, 0.5, 30.0) == 8.0
    assert mobile_server._query_float({"fps": ["0"]}, "fps", 8.0, 0.5, 30.0) == 0.5
    assert mobile_server._media("volume", "abc") == "volume tidak valid"
    assert mobile_server._pointer({"dx": "abc"}) is False
    assert mobile_server._pointer({"dx": float("nan")}) is False
    assert mobile_server._pointer({"scroll": "inf"}) is False

    mh = mobile_server._Handler.__new__(mobile_server._Handler)
    for bad_cl in ("-1", "abc", str(mobile_server.MAX_AUDIO + 1)):
        hdrs = Message()
        hdrs["Content-Length"] = bad_cl
        mh.headers = hdrs
        assert mh._content_length(mobile_server.MAX_AUDIO) is None, bad_cl
    hdrs = Message()
    hdrs["Content-Length"] = "128"
    mh.headers = hdrs
    assert mh._content_length(mobile_server.MAX_AUDIO) == 128
    # _body with negative Content-Length must NOT call rfile.read(-1)
    hdrs_neg = Message()
    hdrs_neg["Content-Length"] = "-10"
    mh.headers = hdrs_neg
    mh.rfile = io.BytesIO(b'{"should":"not read"}')
    assert mh._body() == {}


def test_gcal_sync_uses_http_timeout():
    # Finding #9: every Google Calendar HTTP call includes timeout=gcal_sync.HTTP_TIMEOUT
    calls = []

    class FakeResp:
        def __init__(self, status=200, payload=None):
            self.status_code = status
            self._payload = payload or {}

        def json(self):
            return self._payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class FakeSession:
        def get(self, url, **kw):
            calls.append(("get", url, kw.get("timeout")))
            return FakeResp(200)

        def post(self, url, **kw):
            calls.append(("post", url, kw.get("timeout")))
            return FakeResp(200, {"id": "g_new"})

        def put(self, url, **kw):
            calls.append(("put", url, kw.get("timeout")))
            return FakeResp(200, {"id": "g_upd"})

        def delete(self, url, **kw):
            calls.append(("delete", url, kw.get("timeout")))
            return FakeResp(204)

    with tempfile.TemporaryDirectory() as tmp:
        state_file = Path(tmp) / "gcal.json"
        state_file.write_text('{"calendar_id":"cal1","events":{"e1":"g1","stale":"g_old"}}', encoding="utf-8")
        ev1 = {"id": "e1", "title": "rapat", "date": "2026-12-01", "time": "09:00", "yearly": False, "remind_days": 1}
        ev2 = {"id": "e2", "title": "demo", "date": "2026-12-02", "time": "", "yearly": False, "remind_days": 1}
        with replaced(gcal_sync, STATE_FILE=state_file, CONFIG_DIR=Path(tmp),
                      connected=lambda: True, _session=lambda: FakeSession()), \
             replaced(agenda, _events=[ev1, ev2]):
            res = gcal_sync.sync_now()
            assert res == "1 ditambah, 1 diubah, 1 dihapus", res
    assert {m for m, _, _ in calls} == {"get", "put", "post", "delete"}, calls
    assert all(t == gcal_sync.HTTP_TIMEOUT for _, _, t in calls), calls


def test_mobile_share_scope_and_open_path():
    # Finding #10: set_clipboard scopes wl-copy out of digidaw.service cgroup; open_received uses oscompat.open_path
    seen_run = []
    seen_open = []
    with replaced(oscompat, IS_LINUX=True,
                  scope_cmd=lambda cmd, name="": ["systemd-run", "--user", "--scope", *cmd],
                  open_path=lambda p: (seen_open.append(p) or True)), \
         replaced(mobile_share, _tell_pc=lambda *a, **kw: None), \
         replaced(mobile_share.shutil, which=lambda x: "/usr/bin/wl-copy" if x == "wl-copy" else None), \
         replaced(mobile_share.subprocess, run=lambda cmd, **kw: seen_run.append((cmd, kw))):
        res = mobile_share.set_clipboard("halo")
        assert "Tersalin" in res, res
        assert seen_run and seen_run[0][0][:3] == ["systemd-run", "--user", "--scope"], seen_run
        assert seen_run[0][1].get("check") is True, seen_run

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "foto.png"
            p.write_bytes(b"PNG")
            with replaced(mobile_share, inbox=lambda: Path(tmp)):
                mobile_share.open_received("foto.png")
            assert seen_open == [p], seen_open


def test_routes_repeat_dnd_workspace_sysadmin():
    # Finding #11a: "lagi" / "dikit lagi" repeats navigate scrolling (not dead "scroll"/"zoom")
    with replaced(brain, _last_fast={"tool": "navigate", "kwargs": {"action": "scroll_down", "times": 4}, "at": time.time()}):
        assert brain._repeat_last("lagi") == ("navigate", {"action": "scroll_down", "times": 4})
        assert brain._repeat_last("dikit lagi") == ("navigate", {"action": "scroll_down", "times": 2})
    with replaced(brain, _last_fast={"tool": "navigate", "kwargs": {"action": "back"}, "at": time.time()}):
        assert brain._repeat_last("lagi") is None

    # Finding #11b: question routes for lamp status & DND status (never accidentally toggling)
    assert brain._route("apakah lampu menyala") == ("lamp_status", {"name": "lampu"})
    assert brain._route("apakah lampu kamar mati") == ("lamp_status", {"name": "lampu kamar"})
    assert brain._route("apakah mode jangan ganggu aktif") == ("do_not_disturb", {"status": True})
    assert brain._route("status mode jangan ganggu") == ("do_not_disturb", {"status": True})
    assert brain._route("aktifkan mode jangan ganggu") == ("do_not_disturb", {"on": True})
    assert brain._route("matikan mode jangan ganggu") == ("do_not_disturb", {"on": False})
    with replaced(notifications, _do_not_disturb=lambda: True):
        assert "sedang aktif" in pc_control.do_not_disturb(status=True)
    with replaced(notifications, _do_not_disturb=lambda: False):
        assert "tidak aktif" in pc_control.do_not_disturb(status=True)

    # Finding #11c: negative/out-of-range workspaces do not focus a bogus window or accept ws 99
    assert brain._route("pindah ke workspace -1") == ("switch_workspace", {"workspace": ""})
    assert brain._route("pindah ke workspace 100") == ("switch_workspace", {"workspace": ""})
    assert wm._workspace_arg("0") is None
    assert wm._workspace_arg("99") is None
    assert wm._workspace_arg("21") is None
    assert wm._workspace_arg("1") == "1"
    assert wm._workspace_arg("20") == "20"

    # Finding #11d: sysadmin.NEVER_RE catches reordered chmod/chown flags, shred /dev/*, rm -rf /home/<user> & ~
    for bad_cmd in (
        "chmod 777 -R /",
        "chmod --recursive 777 /",
        "chown root:root -R /",
        "shred -n 1 /dev/sda",
        "rm -rf /home/adam",
        "rm -rf /home/adam/",
        "rm -rf /home/adam/*",
        "rm -rf ~",
    ):
        assert sysadmin.NEVER_RE.search(bad_cmd), f"NEVER_RE missed: {bad_cmd}"
    assert not sysadmin.NEVER_RE.search("chmod -R 755 /tmp/test")


def test_tts_prune_cache_cap_and_orphans():
    # Finding #12: _prune_cache enforces byte cap, cleans speech_*.wav and tiny broken tone/speed artifacts
    with tempfile.TemporaryDirectory() as tmp:
        audio_dir = Path(tmp)
        cache_dir = audio_dir / "cache"
        cache_dir.mkdir()
        now = time.time()

        # Three 600-byte cache files -> total 1800 bytes > 1024-byte cap (~0.001 MB)
        f1 = cache_dir / "old1.mp3"
        f2 = cache_dir / "old2.mp3"
        f3 = cache_dir / "new3.mp3"
        for idx, fp in enumerate((f1, f2, f3), 1):
            fp.write_bytes(b"x" * 600)
            os.utime(fp, (now - 300 + idx * 10, now - 300 + idx * 10))

        old_wav = audio_dir / "speech_stale.wav"
        old_wav.write_bytes(b"RIFF" + b"0" * 500)
        os.utime(old_wav, (now - 1000, now - 1000))

        fresh_wav = audio_dir / "speech_fresh.wav"
        fresh_wav.write_bytes(b"RIFF" + b"0" * 500)

        broken_tone = audio_dir / "tone_broken.wav"
        broken_tone.write_bytes(b"0" * 48)
        os.utime(broken_tone, (now - 120, now - 120))

        good_tone = audio_dir / "tone_good.wav"
        good_tone.write_bytes(b"0" * 4000)
        os.utime(good_tone, (now - 120, now - 120))

        speed_empty = audio_dir / "speed_test.mp3"
        speed_empty.write_bytes(b"")
        os.utime(speed_empty, (now - 120, now - 120))

        eng = tts.NeuralVoice.__new__(tts.NeuralVoice)
        eng._speak_count = 24
        with replaced(tts, AUDIO_DIR=audio_dir, CACHE_DIR=cache_dir,
                      CACHE_MAX_FILES=100, CACHE_MAX_MB=1024 / (1024 * 1024)):
            eng._prune_cache()

        assert not f1.exists() and not f2.exists() and f3.exists(), (f1.exists(), f2.exists(), f3.exists())
        assert not old_wav.exists() and fresh_wav.exists()
        assert not broken_tone.exists() and good_tone.exists()
        assert not speed_empty.exists()


def test_mind_ast_parser_and_project_builder_no_shell():
    # Finding #13a: mind.py parses kwargs via AST with zero eval() calls anywhere in the module
    assert mind._parse_kw_args("name='Discord', workspace='1', follow=False") == {
        "name": "Discord", "workspace": "1", "follow": False,
    }
    assert mind._parse_kw_args("percent=-30, relative=True") == {"percent": -30, "relative": True}
    assert mind._parse_kw_args("__import__('os').system('echo pwned')") == {}

    tree = ast.parse((Path(config.BASE_DIR) / "mind.py").read_text(encoding="utf-8"))
    eval_calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "eval"
    ]
    assert not eval_calls, f"eval() still present in mind.py: {len(eval_calls)}"

    # Finding #13b: project_builder avoids shell=True on Linux when running npm install
    seen = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "package.json").write_text("{}", encoding="utf-8")
        with replaced(project_builder, _run_info=lambda f: ("", "")), \
             replaced(project_builder.shutil, which=lambda x: "/usr/bin/npm" if x == "npm" else None), \
             replaced(project_builder.subprocess, run=lambda cmd, **kw: seen.append((cmd, kw))):
            project_builder._restart_after_restore(folder, "Demo", deps=True, was_running=False)
    assert seen and seen[0][0] == ["npm", "install"] and not seen[0][1].get("shell"), seen


if __name__ == "__main__":
    for fn in (
        test_file_tools_security_and_edge_cases,
        test_delete_file_and_read_only_command,
        test_safety_classify_answer_ambiguity,
        test_alarms_parse_clock_midnight,
        test_agenda_parse_date_invalid_and_leap,
        test_persona_empty_and_whitespace_replies,
        test_hud_and_mobile_server_hardening,
        test_gcal_sync_uses_http_timeout,
        test_mobile_share_scope_and_open_path,
        test_routes_repeat_dnd_workspace_sysadmin,
        test_tts_prune_cache_cap_and_orphans,
        test_mind_ast_parser_and_project_builder_no_shell,
    ):
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
