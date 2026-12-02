"""Regression tests for 26 Nov user requests & real-usage log findings:
1. WhatsApp / chat call detection: missed & incoming voice/video calls announced naturally ("ada panggilan masuk tidak terjawab dari ..."),
   without offering "Mau saya bacakan?" on pure calls, plus dedicated voice routes ("apakah ada telepon masuk", "siapa yang tadi menelepon").
2. Immediate close-all-apps ("langsung tutup semua aplikasi") closes all windows right away without confirmation, while plain
   "tutup semua aplikasi" keeps its safety confirmation.
3. Real-usage log fixes (25-26 Nov):
   - "Hidupkan bluetooth" unblocks rfkill & verifies Powered: yes instead of failing falsely.
   - "agenda besok olahraga jam 9 pagi" adds an event instead of answering "Belum ada jadwal besok".
   - "Matikan alarm" stops a ringing timer/alarm immediately, and offers active reminders when no alarm of that exact kind exists.
   - "ganti musik Arctic Monkey" hits fast route (0.0 s).
   - Blueman & "Now Playing" desktop OSD notifications are ignored.
   - Malformed RSS XML (unescaped '&' / control chars) parses cleanly without ParseError.
Offline, silent, isolated temporary state."""
import contextlib
import datetime
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

os.environ["SDL_AUDIODRIVER"] = "dummy"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agenda
import ai_skills
import alarms
import brain
import config
import core
import notifications
import pc_control
import safety
import system_control as sc
import window_manager

T = config.USER_TITLE


@contextlib.contextmanager
def replaced(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


def _reset_notifications():
    notifications._items.clear()
    notifications._waiting.clear()
    notifications._told.clear()
    notifications.clear_offer()
    if notifications._timer is not None:
        notifications._timer.cancel()
        notifications._timer = None


def test_whatsapp_call_detection_and_announcements():
    """Missed and incoming WhatsApp/chat calls are spoken as calls ('ada panggilan masuk tidak terjawab dari ...'), never as messages."""
    _reset_notifications()
    try:
        # 1. Missed voice call (Indonesian & English & counter & unknown phone number)
        c1 = {"app": "WhatsApp", "summary": "Budi Santoso", "body": "Panggilan suara tak terjawab", "at": time.time(), "read": False}
        info1 = notifications.call_info(c1)
        assert info1 and info1["kind"] == "missed" and not info1["video"] and info1["caller"] == "Budi Santoso", info1
        assert notifications.announcement([c1]) == f"{T}, ada panggilan masuk tidak terjawab dari Budi Santoso di WhatsApp."

        c_vid = {"app": "wasistlos", "summary": "Rina", "body": "📹 Panggilan video tidak terjawab", "at": time.time(), "read": False}
        info_vid = notifications.call_info(c_vid)
        assert info_vid and info_vid["kind"] == "missed" and info_vid["video"] and info_vid["label"] == "WhatsApp Bisnis", info_vid
        assert notifications.announcement([c_vid]) == f"{T}, ada panggilan video masuk tidak terjawab dari Rina di WhatsApp Bisnis."

        c_multi = {"app": "WhatsApp", "summary": "Ayah", "body": "2 panggilan suara tak terjawab", "at": time.time(), "read": False}
        assert notifications.announcement([c_multi]) == f"{T}, ada 2 panggilan masuk tidak terjawab dari Ayah di WhatsApp."

        c_en = {"app": "Telegram", "summary": "+62 812-3456-7890", "body": "Missed voice call", "at": time.time(), "read": False}
        ann_en = notifications.announcement([c_en])
        assert "panggilan masuk tidak terjawab dari nomor tak dikenal berakhiran 7 8 9 0 di Telegram" in ann_en, ann_en

        # 2. Incoming ringing call
        c_inc = {"app": "WhatsApp", "summary": "Ibu", "body": "📞 Panggilan suara masuk", "at": time.time(), "read": False}
        info_inc = notifications.call_info(c_inc)
        assert info_inc and info_inc["kind"] == "incoming" and info_inc["caller"] == "Ibu", info_inc
        assert notifications.announcement([c_inc]) == f"{T}, ada panggilan masuk dari Ibu di WhatsApp."

        # 3. Guardrail: normal chat message mentioning 'panggilan tak terjawab' in a sentence stays a text message!
        msg_talk = {
            "app": "WhatsApp",
            "summary": "Dina",
            "body": "Maaf tadi ada panggilan tak terjawab dari kamu soalnya aku lagi mandi ya",
            "at": time.time(),
            "read": False,
        }
        assert notifications.call_info(msg_talk) is None and not notifications.is_call(msg_talk)
        assert notifications.announcement([msg_talk]) == f"{T}, ada pesan WhatsApp dari Dina."

        # 4. _announce_waiting on pure missed call does NOT ask 'Mau saya bacakan?' or open reading offer
        spoken = []
        def fake_announce(words_fn, level, listen=0, wait=0, push=False):
            txt = words_fn() if callable(words_fn) else words_fn
            spoken.append((txt, listen))
            return True

        import presence
        with replaced(notifications, ANNOUNCE=fake_announce, _kept_file=None), \
                replaced(presence, is_away=lambda: False, busy_reason=lambda front=None: ""):
            notifications._items.append(dict(c1))
            notifications._waiting.append(notifications._items[-1])
            notifications._announce_waiting()
            assert len(spoken) == 1, spoken
            assert spoken[0][0] == f"{T}, ada panggilan masuk tidak terjawab dari Budi Santoso di WhatsApp.", spoken[0]
            assert "bacakan" not in spoken[0][0].lower(), spoken[0]
            assert spoken[0][1] == 0, "pure call should not open followup listening for 'Mau saya bacakan?'"
            assert notifications.offered() is None
            assert notifications._items[-1]["read"] is True, "announced missed call should be marked read"

        # 5. Mixed missed call + unread text message announces both and offers reading ONLY for the text message
        _reset_notifications()
        spoken.clear()
        with replaced(notifications, ANNOUNCE=fake_announce, _kept_file=None), \
                replaced(presence, is_away=lambda: False, busy_reason=lambda front=None: ""):
            call_item = {"app": "WhatsApp", "summary": "Budi", "body": "Panggilan tak terjawab", "at": time.time(), "read": False}
            text_item = {"app": "WhatsApp", "summary": "Sari", "body": "Halo, jadi rapat jam 4?", "at": time.time(), "read": False}
            notifications._items.extend([call_item, text_item])
            notifications._waiting.extend([call_item, text_item])
            notifications._announce_waiting()
            assert len(spoken) == 1, spoken
            assert "panggilan masuk tidak terjawab dari Budi di WhatsApp" in spoken[0][0], spoken[0]
            assert "ada pesan WhatsApp dari Sari" in spoken[0][0], spoken[0]
            assert spoken[0][0].endswith("Mau saya bacakan pesannya?"), spoken[0]
            assert notifications.offered() == "Sari"
            assert call_item["read"] is True and text_item["read"] is False
            read_out = notifications.read_notifications(**notifications.offered_reading())
            assert "Sari" in read_out and "rapat jam 4" in read_out and "Budi" not in read_out, read_out

        # 6. Welcome-back unread_summary & calls_only reading routes
        _reset_notifications()
        with replaced(notifications, _kept_file=None):
            missed = {"app": "WhatsApp", "summary": "Andi", "body": "Missed call", "at": time.time(), "read": False}
            notifications._items.append(missed)
            assert notifications.unread_summary() == "ada panggilan masuk tidak terjawab dari Andi di WhatsApp."
            assert not notifications.has_unread_messages(), "pure missed call has no text body to read out"
            ans = notifications.read_notifications(calls_only=True)
            assert ans == f"Ada panggilan masuk tidak terjawab dari Andi di WhatsApp, {T}.", ans
            # Asking again after it was read tells who called earlier with timestamp
            ans2 = notifications.read_notifications(calls_only=True)
            assert "Yang terakhir tadi ada panggilan masuk tidak terjawab dari Andi di WhatsApp pukul" in ans2, ans2

        for phrase in (
            "apakah ada telepon masuk",
            "cek panggilan tak terjawab",
            "ada panggilan tidak terjawab di whatsapp",
            "siapa yang tadi menelepon",
            "tadi siapa yang nelpon saya",
        ):
            r = brain._route(phrase)
            assert r and r[0] == "read_notifications" and r[1].get("calls_only") is True, (phrase, r)
    finally:
        _reset_notifications()


def test_immediate_close_all_apps_without_confirmation():
    """'langsung tutup semua aplikasi' closes windows immediately without safety.guard; 'tutup semua aplikasi' still asks."""
    safety._pending = None
    for phrase in (
        "langsung tutup semua aplikasi",
        "langsung tutup semua",
        "tutup semua aplikasi langsung",
        "tutup langsung semua aplikasi",
        "tutup semua jendela langsung",
        "tutup semua aplikasi tanpa konfirmasi",
        "tolong langsung tutup semua aplikasi",
    ):
        assert brain._route(phrase) == ("close_all_apps", {"immediate": True}), (phrase, brain._route(phrase))
        assert core.COMMAND_START_RE.match(phrase), f"COMMAND_START_RE must accept {phrase!r}"

    # Plain 'tutup semua aplikasi' keeps confirmation
    assert brain._route("tutup semua aplikasi") == ("close_all_apps", {})

    fake_wins = [
        {"hwnd": "0x1", "title": "Mozilla Firefox", "class": "firefox", "process": "firefox", "workspace": "1"},
        {"hwnd": "0x2", "title": "Terminal", "class": "kitty", "process": "kitty", "workspace": "2"},
    ]
    closed_calls = []
    try:
        with replaced(window_manager, closable_windows=lambda: list(fake_wins),
                      close_all_windows=lambda: closed_calls.append(True) or f"Semua aplikasi sudah ditutup, {T}."):
            # Normal -> asks first
            res_ask = sc.close_all_apps()
            assert safety.has_pending() and not closed_calls, (res_ask, closed_calls)
            safety._pending = None

            # Immediate -> closes right away without pending confirmation
            res_now = sc.close_all_apps(immediate=True)
            assert not safety.has_pending(), "immediate close_all_apps must NOT wait for confirmation"
            assert closed_calls == [True], closed_calls
            assert "Semua aplikasi sudah ditutup" in res_now, res_now
    finally:
        safety._pending = None


def test_bluetooth_power_on_unblocks_rfkill():
    """26 Nov 22:20: 'Hidupkan bluetooth' failed when soft-blocked; now unblocks rfkill and checks Powered: yes."""
    calls = []
    state = {"powered": False}

    def fake_run(argv, timeout=8):
        calls.append(list(argv))
        if argv[:2] == ["rfkill", "unblock"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if argv[:3] == ["bluetoothctl", "power", "on"]:
            state["powered"] = True
            return SimpleNamespace(returncode=0, stdout="Changing power on succeeded", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    def fake_out(argv, timeout=5):
        if argv[:2] == ["bluetoothctl", "show"]:
            return "Controller AA:BB\n\tPowered: yes\n" if state["powered"] else "Controller AA:BB\n\tPowered: no\n"
        return ""

    with replaced(pc_control.ld, run=fake_run, out=fake_out), replaced(pc_control.shutil, which=lambda name: "/usr/bin/rfkill"):
        res = pc_control._bluetooth("on")
        assert res == f"Bluetooth menyala, {T}.", res
        assert ["rfkill", "unblock", "bluetooth"] in calls, calls
        assert ["bluetoothctl", "power", "on"] in calls, calls


def test_agenda_statement_without_tambah_adds_event():
    """26 Nov 22:17: 'agenda besok olahraga jam 9 pagi' must add Olahraga at 09:00 instead of saying 'Belum ada jadwal besok'."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_file = Path(tmp) / "agenda.json"
        with replaced(agenda, STATE_FILE=tmp_file, _events=[], _notified=set(), _loaded={"file": tmp_file}), \
                replaced(agenda, _sync_google=lambda: None):
            # Asking without a title still lists events
            empty_reply = agenda.handle("agenda besok")
            assert "Tidak ada jadwal" in empty_reply or "Belum ada" in empty_reply, empty_reply

            # Naming an event + time ('agenda besok olahraga jam 9 pagi') adds it!
            add_reply = agenda.handle("agenda besok olahraga jam 9 pagi")
            assert add_reply and "Olahraga" in add_reply and "09.00" in add_reply, add_reply
            assert len(agenda._events) == 1 and agenda._events[0]["title"].lower() == "olahraga"
            assert agenda._events[0]["time"] == "09:00"


def test_matikan_alarm_stops_ringing_timer_and_offers_other_active_kind():
    """25-26 Nov 21:13 & 23:25: 'Matikan alarm' stops a ringing timer and offers active reminders when no alarm exists."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_file = Path(tmp) / "alarms.json"
        with replaced(alarms, STATE_FILE=tmp_file, _items=[], _loaded={"file": tmp_file}):
            alarms._pending_cancel.clear()
            alarms._stop_ring.clear()
            # 1. Ringing timer is stopped by cancel_timers('alarm')
            with replaced(alarms, _ringing={"id": "t1", "kind": "timer", "label": "1 jam"}):
                res = alarms.cancel_timers("alarm")
                assert "dimatikan" in res.lower() and alarms._stop_ring.is_set(), res
            alarms._stop_ring.clear()

            # 2. Active reminder ('beli air') is offered when user says 'Matikan alarm' and no kind=='alarm' exists
            due = datetime.datetime.now() + datetime.timedelta(minutes=30)
            alarms.add("reminder", "beli air", due)
            res2 = alarms.cancel_timers("alarm")
            assert "Tidak ada alarm yang sedang berjalan" in res2 and "beli air" in res2 and "Mau dibatalkan?" in res2, res2
            ans = alarms.answer_which_alarm("iya")
            assert ans and "dibatalkan" in ans and "beli air" in ans and not alarms._items, (ans, alarms._items)


def test_ganti_musik_route_osd_filter_and_malformed_rss():
    """26 Nov 22:19 & 10:01: 'ganti musik Arctic Monkey' fast route, Blueman/Now Playing spam filter, and malformed RSS XML."""
    r = brain._route("ganti musik Arctic Monkey")
    assert r == ("play_youtube", {"query": "arctic monkey", "mix": False}), r
    assert brain._route("ganti lagu") == ("media_control", {"action": "next"})

    _reset_notifications()
    with replaced(notifications, _kept_file=None, ANNOUNCE=None):
        notifications._add("blueman", "Bluetooth Connected", "Realme Buds Air8")
        notifications._add("notify-send", "Now Playing", "Arctic Monkeys - Do I Wanna Know?")
        assert len(notifications._items) == 0, list(notifications._items)

    bad_xml = b'<?xml version="1.0"?><rss><channel><item><title>Riset R&D AI &amp; Robotik\x0c 2026</title><link>https://example.com</link></item></channel></rss>'
    root = ai_skills._parse_rss_xml(bad_xml)
    titles = [it.findtext("title") for it in root.iter("item")]
    assert titles == ["Riset R&D AI & Robotik 2026"], titles


def test_mobile_hud_layout_and_upgrades():
    """Mobile HUD upgrades: CSP font allowance, live SSE, PC mode/inbox/stats in _state(), close_all/mute/seek, and layout hooks."""
    import mobile_server

    server_src = (Path(__file__).resolve().parent.parent / "mobile_server.py").read_text(encoding="utf-8")
    assert "fonts.googleapis.com" in server_src and "fonts.gstatic.com" in server_src
    assert '"/api/events"' in server_src
    assert mobile_server.MANIFEST["theme_color"] == "#070b12"
    assert any(s.get("url") == "/?tab=remote" for s in mobile_server.MANIFEST["shortcuts"])

    # _state() exposes boot_dormant, pc_stats, and inbox counts (calls vs messages)
    _reset_notifications()
    try:
        notifications._items.extend([
            {"app": "WhatsApp", "summary": "Budi", "body": "Panggilan suara tak terjawab", "at": time.time(), "read": False},
            {"app": "WhatsApp", "summary": "Rina", "body": "Halo", "at": time.time(), "read": False},
        ])
        st = mobile_server._state()
        assert "boot_dormant" in st and "pc_stats" in st and "inbox" in st, st
        assert st["inbox"] == {"unread_messages": 1, "missed_calls": 1}, st["inbox"]
    finally:
        _reset_notifications()

    # close_all window action & media seek/mute
    closed_all = []
    with replaced(window_manager, close_all_windows=lambda: closed_all.append(True) or f"Semua aplikasi sudah ditutup, {T}."):
        assert "Semua aplikasi" in mobile_server._window_action("close_all", "")
        assert closed_all == [True]

    html = (Path(__file__).resolve().parent.parent / "hud" / "mobile.html").read_text(encoding="utf-8")
    for required in (
        'id="pcModeBtn"',
        'id="msgPill"',
        'id="pcStatsCard"',
        'id="closeAllWins"',
        'id="fullBar"',
        'id="sheetGrab"',
        'EventSource("/api/events"',
        "kb-open",
        "popstate",
        "scroll-padding-bottom",
    ):
        assert required in html, f"missing in mobile.html: {required}"


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except Exception as e:
                failed += 1
                import traceback
                traceback.print_exc()
                print(f"  ✗ {name}: {e}")
    if failed:
        sys.exit(1)
    print("semua lulus")
