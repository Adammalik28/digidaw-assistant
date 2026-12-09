"""
Unit tests for multi-target disambiguation across Digidaw:
1. Multi-window close disambiguation (close_application + inline qualifiers + follow-up answers)
2. Multi-window focus & move-to-workspace disambiguation (focus_window cycling & asking, move_to_workspace asking)
3. Multi-alarm/timer cancel disambiguation (cancel_timers + answer_which_alarm)
4. Multi-event agenda delete disambiguation (delete_event + _continue_delete_draft)
5. Multi-app audio volume disambiguation (app_volume + answer_which_audio_app)
"""
import datetime
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agenda
import alarms
import brain
import linux_desktop as ld
import pc_control
import routes  # noqa: F401
import system_control as sc
import window_manager


def _fake_terminal_windows(count: int = 2):
    return [
        {
            "hwnd": f"0x10{i}",
            "title": f"adam@arch: ~/project-{i}",
            "process": "kitty",
            "class": "kitty",
            "pid": 5000 + i,
            "workspace": str(i),
        }
        for i in range(1, count + 1)
    ]


def test_multi_window_close_disambiguation():
    wins = _fake_terminal_windows(2)
    closed_hwnds = []

    class FakeProc:
        def __init__(self, pid):
            self.info = {"pid": pid, "name": "kitty"}
            self.pid = pid

    fake_procs = [FakeProc(5001), FakeProc(5002)]

    with mock.patch.object(window_manager, "_windows", return_value=wins), \
         mock.patch.object(ld, "close", side_effect=lambda h: closed_hwnds.append(h)), \
         mock.patch.object(ld, "active_address", return_value="0x101"), \
         mock.patch.object(sc, "_matching_processes", return_value=fake_procs):

        # 1. Plain "tutup terminal" with 2 open terminals asks which one
        sc._last_command.clear()
        reply = sc.close_application("terminal")
        assert "Ada 2 Terminal yang terbuka" in reply, reply
        assert "workspace 1" in reply and "workspace 2" in reply
        assert closed_hwnds == []

        # 2. Answering "yang kedua" closes only the second terminal
        ans = window_manager.answer_which_window("yang kedua")
        assert ans and "ditutup" in ans
        assert closed_hwnds == ["0x102"]

        # 3. Inline qualifier: "tutup terminal di workspace 1" closes only workspace 1
        closed_hwnds.clear()
        r1 = sc.close_application("terminal di workspace 1")
        assert "ditutup" in r1
        assert closed_hwnds == ["0x101"]

        # 4. Inline qualifier: "tutup terminal ini" closes the active window (0x101)
        closed_hwnds.clear()
        r2 = sc.close_application("terminal ini")
        assert "ditutup" in r2
        assert closed_hwnds == ["0x101"]

        # 5. "tutup semua terminal" closes all of them without asking
        closed_hwnds.clear()
        sc.close_application("terminal")
        ans_all = window_manager.answer_which_window("semuanya")
        assert ans_all and "ditutup" in ans_all

        # 6. Answering "batal" cancels without closing
        closed_hwnds.clear()
        sc.close_application("terminal")
        cancel_reply = window_manager.answer_which_window("batal")
        assert cancel_reply and "tidak jadi" in cancel_reply
        assert closed_hwnds == []


def test_multi_window_focus_and_move_disambiguation():
    wins2 = _fake_terminal_windows(2)
    wins3 = _fake_terminal_windows(3)
    focused = []
    moved = []

    with mock.patch.object(window_manager, "_windows", return_value=wins2), \
         mock.patch.object(ld, "focus", side_effect=lambda h: focused.append(h)), \
         mock.patch.object(ld, "active_address", return_value="0x101"), \
         mock.patch.object(ld, "move_to_workspace", side_effect=lambda h, ws, follow=False: moved.append((h, ws, follow)) or True):

        # 1. With 2 terminals and 0x101 focused, focus_window("terminal") cycles to 0x102 automatically
        r_cycle = window_manager.focus_window("terminal")
        assert "workspace 2" in r_cycle, r_cycle
        assert focused == ["0x102"]

        # 2. move_to_workspace with 2 terminals asks which one
        r_move = window_manager.move_to_workspace("4", "terminal")
        assert "Ada 2 Terminal yang terbuka" in r_move, r_move
        assert moved == []

        # 3. Replying "semuanya" moves both to workspace 4
        r_move_all = window_manager.answer_which_window("semuanya")
        assert r_move_all and "workspace 4" in r_move_all, r_move_all
        assert [m[0] for m in moved] == ["0x101", "0x102"]

    # 4. With 3 terminals, focus_window("terminal") asks which one, and "nomor 3" focuses 0x103
    focused.clear()
    with mock.patch.object(window_manager, "_windows", return_value=wins3), \
         mock.patch.object(ld, "focus", side_effect=lambda h: focused.append(h)), \
         mock.patch.object(ld, "active_address", return_value="0x999"):
        r_ask = window_manager.focus_window("terminal")
        assert "Ada 3 Terminal yang terbuka" in r_ask, r_ask
        r_pick = window_manager.answer_which_window("nomor 3")
        assert r_pick and "Beralih ke" in r_pick, r_pick
        assert focused == ["0x103"]


def test_multi_alarm_cancel_disambiguation():
    with tempfile.TemporaryDirectory() as tmp:
        with mock.patch.object(alarms, "STATE_FILE", Path(tmp) / "alarms.json"):
            alarms._items.clear()
            alarms._pending_cancel.clear()
            sc._last_command.clear()

            import datetime
            base_dt = datetime.datetime.now()
            t1_hhmm = (base_dt + datetime.timedelta(hours=2)).strftime("%H:%M")
            t2_hhmm = (base_dt + datetime.timedelta(hours=3)).strftime("%H:%M")
            t3_hhmm = (base_dt + datetime.timedelta(hours=4)).strftime("%H:%M")
            t1_dot, t2_dot = t1_hhmm.replace(":", "."), t2_hhmm.replace(":", ".")

            alarms.set_alarm(t1_hhmm, label="olahraga")
            alarms.set_alarm(t2_hhmm, label="kuliah")
            assert len(alarms._items) == 2

            # 1. "batalkan alarm" (keyword="alarm") with 2 alarms asks which one
            r_ask = alarms.cancel_timers("alarm")
            assert "Ada 2 timer/alarm yang cocok" in r_ask
            assert t1_dot in r_ask and t2_dot in r_ask
            assert len(alarms._items) == 2

            # 2. Answering "yang pertama" cancels only the soonest alarm (t1)
            r_ans = alarms.answer_which_alarm("yang pertama")
            assert r_ans and "1 dibatalkan" in r_ans and t1_dot in r_ans
            assert len(alarms._items) == 1
            assert alarms._items[0]["time"] == t2_hhmm

            # 3. Add another alarm and cancel all with "semua alarm"
            alarms.set_alarm(t3_hhmm, label="rapat")
            assert len(alarms._items) == 2
            r_all = alarms.cancel_timers("semua alarm")
            assert "2 dibatalkan" in r_all
            assert len(alarms._items) == 0


def test_multi_agenda_delete_disambiguation():
    with tempfile.TemporaryDirectory() as tmp:
        with mock.patch.object(agenda, "STATE_FILE", Path(tmp) / "agenda.json"), \
             mock.patch.object(agenda, "_sync_google", lambda: None):
            agenda._events.clear()
            agenda._delete_draft.clear()
            sc._last_command.clear()

            tomorrow = agenda.parse_date("besok")[0].isoformat()
            agenda.add_event("Rapat Tim", tomorrow, "09:00")
            agenda.add_event("Dokter Gigi", tomorrow, "14:00")
            assert len(agenda._events) == 2

            # 1. "hapus agenda besok" without "semua" asks which one
            r_ask = agenda.handle("hapus agenda besok")
            assert r_ask and "Ada 2 acara yang cocok" in r_ask
            assert "Rapat Tim" in r_ask and "Dokter Gigi" in r_ask
            assert len(agenda._events) == 2

            # 2. Answering "yang kedua" deletes only "Dokter Gigi"
            r_ans = agenda.handle("yang kedua")
            assert r_ans and "Dokter Gigi dihapus dari agenda" in r_ans
            assert len(agenda._events) == 1
            assert agenda._events[0]["title"] == "Rapat Tim"

            # 3. Re-add second event and test "hapus semua agenda besok"
            agenda.add_event("Dokter Gigi", tomorrow, "14:00")
            assert len(agenda._events) == 2
            r_all = agenda.handle("hapus semua agenda besok")
            assert r_all and "dihapus dari agenda" in r_all
            assert len(agenda._events) == 0


def test_multi_audio_app_disambiguation():
    fake_inputs = [
        {"index": 11, "mute": False, "properties": {"application.name": "Firefox", "application.process.binary": "firefox"}},
        {"index": 22, "mute": False, "properties": {"application.name": "Spotify", "application.process.binary": "spotify"}},
    ]
    pactl_calls = []

    with mock.patch.object(ld, "_sink_inputs", return_value=fake_inputs), \
         mock.patch.object(ld, "_own_stream", return_value=False), \
         mock.patch.object(ld, "_app_of", side_effect=lambda i: i["properties"]["application.process.binary"]), \
         mock.patch.object(ld, "_input_percent", return_value=80), \
         mock.patch.object(ld, "run", side_effect=lambda cmd, **kw: pactl_calls.append(cmd)):

        pc_control._pending_audio_app.clear()
        sc._last_command.clear()

        # 1. Generic "aplikasi" when 2 apps are playing asks which one
        r_ask = pc_control.app_volume("aplikasi", level=40)
        assert "Ada 2 aplikasi yang sedang bersuara" in r_ask
        assert "Firefox" in r_ask and "Spotify" in r_ask
        assert pactl_calls == []

        # 2. Answering "nomor 2" adjusts Spotify to 40%
        r_ans = pc_control.answer_which_audio_app("nomor 2")
        assert r_ans and "Spotify" in r_ans and "40 persen" in r_ans
        assert ["pactl", "set-sink-input-volume", "22", "40%"] in pactl_calls


def test_qualifier_routes():
    assert brain._route("tutup terminal di workspace 2") == ("close_application", {"name": "terminal di workspace 2"})
    assert brain._route("tutup terminal ini") == ("close_application", {"name": "terminal ini"})
    assert brain._route("tutup terminal yang kedua") == ("close_application", {"name": "terminal yang kedua"})
    assert brain._route("pindah ke terminal di workspace 2") == ("focus_window", {"name": "terminal di workspace 2"})


def test_terminal_title_shortening():
    clean = getattr(window_manager, "_clean_terminal_title", None)
    assert clean is not None
    assert clean("adam@arch: ~/project-1") == "project-1"
    assert clean("adam@adam: ~/Project/digidaw") == "digidaw"
    assert clean("adam@adam: ~") == "home"
    assert clean("adam@adam: /home/adam/Downloads") == "Downloads"
    assert clean("agy --continue") == "agy"
    assert clean("nvim main.py") == "nvim main.py"
    assert clean("python tests/test_golden.py") == "test_golden.py"
    assert clean("htop") == "htop"
    assert clean("kitty") == ""
    assert clean("bash") == ""

    # Formatted description for speech / TTS
    desc_fn = getattr(window_manager, "_window_short_desc", None)
    assert desc_fn is not None
    w1 = {"title": "adam@arch: ~/project-1", "process": "kitty", "class": "kitty", "workspace": "1"}
    w2 = {"title": "adam@adam: ~", "process": "kitty", "class": "kitty", "workspace": "2"}
    w3 = {"title": "kitty", "process": "kitty", "class": "kitty", "workspace": "3"}
    assert desc_fn(w1, "Terminal") == "project-1 (workspace 1)"
    assert desc_fn(w2, "Terminal") == "home (workspace 2)"
    assert desc_fn(w3, "Terminal") == "di workspace 3"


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
