"""Regression tests for real-world usage issues observed on 27 Nov 2026 (07:00 - 12:28 WIB):
1. "pindahkan musik ke workspace 3" / "pindahkan musick ke word PS3" / "tindakan musik word PS3" /
   "pindahkan musik ke WordPress 3" / "pindahkan musik ke Words PS3" -> move_to_workspace (never play_youtube!)
2. "ganti musik lagi" / "ganti musik lagii" -> media_control(next); "sebelumnya lagi" -> media_control(previous)
3. "baju 30 detik", "chip 1 menit", "padukan musik 1 menit" -> media_control(forward) (never set_timer!)
4. WhatsApp call lifecycle deduplication: "Panggilan suara masuk" followed by "2 panggilan suara tak terjawab"
   or stale (>60s) incoming call -> never announces both "panggilan masuk" AND "panggilan masuk tidak terjawab"
5. "matikan pengingat dan alarm" -> compound kind cancellation (never searches for label 'dan alarm')
6. Morning report race condition at 07:00: _news_part waits for an already-running prepare() lock and falls back
   to same-day saved news rather than saying "Beritanya belum bisa saya ambil."
7. "pas 5%" / "kelas 5 persen" -> fan_speed(5) + Mobile HUD fan preset buttons
8. "bilang Roar" / "coba bilang halo" -> say(text=...) without breaking WhatsApp "bilang ke Rina..."
9. "UUD full screen" / "Hud full screen" + "di works Facebook 1" -> HUD window & workspace resolution
"""
import datetime
import os
import pathlib
import sys
import tempfile
import threading
import time
from unittest.mock import patch

os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import alarms
import brain
import morning_report
import notifications
import window_manager_linux as wml


def test_move_music_to_workspace_never_plays_youtube():
    cases = [
        "pindahkan musik ke workspace 3",
        "pindahkan musick ke word PS3",
        "pindahkan musik ke WordPress 3",
        "tindakan musik word PS3",
        "pindahkan musik ke Words PS3",
        "pindahkan music ke workspace 2",
    ]
    for phrase in cases:
        act = brain._route(phrase)
        assert act is not None, f"Failed to route: {phrase}"
        assert act[0] == "move_to_workspace", f"{phrase!r} routed to {act}, expected move_to_workspace"
        assert act[1]["workspace"] in ("2", "3"), f"Unexpected workspace in {act}"

    # Verify window_manager_linux resolves "musik", "musick", "music" to DigidawPlayer
    fake_wins = [
        {"hwnd": "0x111", "title": "Mozilla Firefox", "process": "firefox", "class": "firefox", "pid": 101, "workspace": "1", "fullscreen": 0, "floating": False},
        {"hwnd": "0x222", "title": "YouTube Music", "process": "chrome", "class": "DigidawPlayer", "pid": 102, "workspace": "1", "fullscreen": 0, "floating": False},
    ]
    moved = []
    with patch.object(wml, "_windows", return_value=fake_wins), \
         patch.object(wml.ld, "move_to_workspace", side_effect=lambda h, ws, f: moved.append((h, ws, f)) or True):
        reply = wml.move_to_workspace("3", name="musick", follow=False)
    assert moved == [("0x222", "3", False)], f"Expected DigidawPlayer moved, got {moved}"
    assert "Musik" in reply and "workspace 3" in reply, f"Unexpected reply: {reply}"


def test_media_next_prev_and_forward_seek_mishearings():
    for nxt in ("ganti musik", "ganti musik lagi", "ganti musik lagii", "lagu selanjutnya lagi"):
        act = brain._route(nxt)
        assert act == ("media_control", {"action": "next"}), f"{nxt!r} -> {act}"

    for prv in ("sebelumnya", "sebelumnya lagi", "lagu sebelumnya lagi"):
        act = brain._route(prv)
        assert act == ("media_control", {"action": "previous"}), f"{prv!r} -> {act}"

    assert brain._route("baju 30 detik") == ("media_control", {"action": "forward", "seconds": 30})
    assert brain._route("chip 1 menit") == ("media_control", {"action": "forward", "seconds": 60})
    assert brain._route("padukan musik 1 menit") == ("media_control", {"action": "forward", "seconds": 60})
    # Ensure legitimate "putar lagu X" still plays YouTube
    play_act = brain._route("putar lagu bohemian rhapsody")
    assert play_act and play_act[0] == "play_youtube", f"Unexpected: {play_act}"


def test_whatsapp_call_deduplication_incoming_then_missed():
    saved_items = list(notifications._items)
    saved_waiting = list(notifications._waiting)
    saved_announce = notifications.ANNOUNCE
    saved_kept = notifications._kept_file
    try:
        notifications._items.clear()
        notifications._waiting.clear()
        notifications.ANNOUNCE = None
        notifications._kept_file = None

        t0 = time.time() - 3600
        # Step 1: Call rings while user is away
        notifications._add("WhatsApp", "Ayuk Oci", "Panggilan suara masuk")
        notifications._items[-1]["at"] = t0
        # Step 2: 35s later WhatsApp posts missed call badge
        notifications._add("WhatsApp", "Ayuk Oci", "2 panggilan suara tak terjawab")
        notifications._items[-1]["at"] = t0 + 35
        # Step 3: Text message arrives too
        notifications._add("WhatsApp", "Ayuk Oci", "Halo dek")
        notifications._items[-1]["at"] = t0 + 50

        summary = notifications.unread_summary(since=t0 - 10)
        assert "2 panggilan masuk tidak terjawab dari Ayuk Oci di WhatsApp" in summary, summary
        assert "ada panggilan masuk dari Ayuk Oci" not in summary, f"Duplicate incoming call leaked: {summary}"

        # Also test stale (>60s) incoming call when app never emitted a separate missed notification
        notifications._items.clear()
        notifications._items.append({
            "app": "WhatsApp", "summary": "Budi", "body": "Panggilan suara masuk",
            "at": time.time() - 300, "read": False,
        })
        stale_summary = notifications.unread_summary(since=time.time() - 600)
        assert "panggilan masuk tidak terjawab dari Budi di WhatsApp" in stale_summary, stale_summary
    finally:
        notifications._items.clear()
        notifications._items.extend(saved_items)
        notifications._waiting[:] = saved_waiting
        notifications.ANNOUNCE = saved_announce
        notifications._kept_file = saved_kept


def test_cancel_compound_alarm_and_reminder():
    act = brain._route("matikan pengingat dan alarm")
    assert act and act[0] == "cancel_timers", f"Unexpected route: {act}"
    assert "pengingat" in act[1]["keyword"] and "alarm" in act[1]["keyword"], act

    alarm_act = brain._alarm_route("matikan pengingat dan alarm")
    assert alarm_act and alarm_act[0] == "cancel_timers", f"Unexpected _alarm_route: {alarm_act}"

    saved_items = list(alarms._items)
    saved_pending = dict(alarms._pending_cancel)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            fake_file = pathlib.Path(tmp) / "alarms.json"
            with patch.object(alarms, "STATE_FILE", fake_file), patch.object(alarms, "_note"):
                alarms._items.clear()
                alarms._pending_cancel.clear()
                # Empty state: must NOT say "cocok dengan 'dan alarm'"
                msg_empty = alarms.cancel_timers(act[1]["keyword"])
                assert "dan alarm'" not in msg_empty, msg_empty
                assert "Tidak ada pengingat dan alarm yang sedang berjalan" in msg_empty, msg_empty

                # Active reminder: cancels it cleanly
                alarms._items.append({
                    "id": "r1", "kind": "reminder", "label": "Minum air",
                    "due": time.time() + 600, "time": "14:00", "repeat": None,
                })
                msg_hit = alarms.cancel_timers("pengingat dan alarm")
                assert "1 dibatalkan" in msg_hit and "Minum air" in msg_hit, msg_hit
    finally:
        alarms._items[:] = saved_items
        alarms._pending_cancel.clear()
        alarms._pending_cancel.update(saved_pending)


def test_morning_report_waits_for_in_progress_prepare_and_falls_back():
    with tempfile.TemporaryDirectory() as tmp:
        news_file = pathlib.Path(tmp) / "morning_news.json"
        today = datetime.date.today().isoformat()
        with patch.object(morning_report, "NEWS_FILE", news_file):
            # Case A: prepare() is currently holding _lock and finishes 0.15s later
            morning_report._lock.acquire()

            def finish_soon():
                time.sleep(0.15)
                news_file.write_text(
                    f'{{"day": "{today}", "at": {time.time()}, "news": [{{"title": "Judul Berita Uji Coba Hari Ini", "said": "Berita uji coba hari ini.", "topic": ""}}]}}',
                    encoding="utf-8",
                )
                morning_report._lock.release()

            threading.Thread(target=finish_soon, daemon=True).start()
            said, items = morning_report._news_part(wait=2.0)
            assert len(items) == 1 and "Berita uji coba hari ini." in said, f"Failed lock wait: {said!r}"

            # Case B: News from earlier today is slightly older than STALE_SECONDS and refresh fails
            stale_at = time.time() - (morning_report.STALE_SECONDS + 10)
            news_file.write_text(
                f'{{"day": "{today}", "at": {stale_at}, "news": [{{"title": "Berita Pagi Jam Empat", "said": "Berita pagi jam empat masih tersimpan.", "topic": ""}}]}}',
                encoding="utf-8",
            )
            with patch.object(morning_report, "prepare", return_value=False):
                said2, items2 = morning_report._news_part(wait=0.2)
            assert len(items2) == 1 and "Berita pagi jam empat" in said2, f"Failed same-day fallback: {said2!r}"


def test_fan_mishearings_bilang_hud_uud_and_works_facebook():
    # Fan mishearings from phone mic
    assert brain._route("pas 5%") == ("fan_speed", {"percent": 5})
    assert brain._route("kelas 5 persen") == ("fan_speed", {"percent": 5})
    # Must NOT match without % / persen
    assert brain._route("kelas 5 sd") != ("fan_speed", {"percent": 5})

    # "bilang Roar" preserves capitalization and doesn't break WhatsApp "bilang ke Rina..."
    assert brain._route("bilang Roar") == ("say", {"text": "Roar"})
    assert brain._route("coba bilang Halo Dunia") == ("say", {"text": "Halo Dunia"})
    assert brain._route("bilang apa tadi") == ("repeat_reply", {})
    assert brain.TELL_RE.match("bilang ke Rina kalau saya telat") is not None

    # "UUD full screen" / "Hud full screen"
    assert brain._route("UUD full screen") == ("window_action", {"action": "fullscreen", "name": "hud"})
    assert brain._route("Hud full screen") == ("window_action", {"action": "fullscreen", "name": "hud"})

    fake_hud = [{"hwnd": "0x999", "title": "DIGIDAW HUD", "process": "python3", "class": "digidaw-hud", "pid": os.getpid(), "workspace": "1", "fullscreen": 0, "floating": False}]
    fs_called = []
    with patch.object(wml, "_windows", return_value=fake_hud), \
         patch.object(wml.ld, "fullscreen", side_effect=lambda h: fs_called.append(h) or True):
        res = wml.window_action("fullscreen", "UUD")
    assert fs_called == ["0x999"] and "layar penuh" in res, f"Unexpected HUD fullscreen result: {res}"

    # "buka WhatsApp bisnis di works Facebook 1"
    ws_act = brain._route("buka WhatsApp bisnis di works Facebook 1")
    assert ws_act == ("open_on_workspace", {"name": "whatsapp bisnis", "workspace": "1"}), f"Got: {ws_act}"

    # Mobile HUD has Kipas laptop presets
    mobile_html = (pathlib.Path(__file__).resolve().parents[1] / "hud" / "mobile.html").read_text(encoding="utf-8")
    assert 'id="fanPresets"' in mobile_html and 'data-say="kipas 5 persen"' in mobile_html


if __name__ == "__main__":
    test_move_music_to_workspace_never_plays_youtube()
    test_media_next_prev_and_forward_seek_mishearings()
    test_whatsapp_call_deduplication_incoming_then_missed()
    test_cancel_compound_alarm_and_reminder()
    test_morning_report_waits_for_in_progress_prepare_and_falls_back()
    test_fan_mishearings_bilang_hud_uud_and_works_facebook()
    print("test_round_27nov: semua lulus")
