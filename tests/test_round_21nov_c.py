"""21 Nov (evening): the user tried features used rarely, 16.32 to 16.41.
- "Apakah ada pesan masuk": eight messages read out, "Dari Abang Yopi:" six times, cut off after 13 s.
- "pindahkan Hud ke WordPress 3" -> "Dipindah ke workspace 3." (what moved wasn't said).
- "Apakah besok hujan" -> "Besok, Minggu, di ...: badai petir, suhu ..., peluang hujan 99 persen" (no yes or no).
- "Ingatkan jam 8 malam untuk ke PS" -> "Baik. Pukul 20.00 aku ingatkan ke PS."
- "analisis layar" with Gemini busy -> "Error saat menjalankan analyze_screen: ..." read out as it was.
- "cari harga PS5 terbaru" -> "Mencari 'harga ps5 terbaru' di Google."
- "buka discord di PS4": Discord opened where the user was ("workspace 4" heard as "PS4").
- "buat project" with all Gemini models busy: "Saya akan membuat Saya Ingin Buat Game: ... Apakah game ini . ..."
- "Siapa anda" -> "Aku Digidaw, asisten pribadi. Aku cuma bantu sebisanya."
Nothing real here: no message, device, window, AI or network is touched."""
import datetime
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

import config
import persona
from test_round_11nov import replaced

T = persona.T


def _items(*rows):
    now = time.time()
    return [{"app": app, "summary": who, "body": body, "at": now - 60 + n, "read": False, "id": f"t{n}"}
            for n, (app, who, body) in enumerate(rows)]


def test_asked_whether_there_are_messages_says_who_first():
    import notifications
    rows = [("whatsapp", "Abang Yopi", f"pesan {n}") for n in range(6)] + [("whatsapp", "WISANGGENI", "ari Ps: halo"),
                                                                           ("whatsapp", "WISANGGENI", "ari Ps: oke")]
    offer = dict(notifications._offer)
    try:
        with replaced(notifications, _items=_items(*rows)):
            said = notifications.read_notifications(messages_only=True, ask_first=True)
            assert said == f"Ada, {T}: 8 pesan WhatsApp belum dibaca, 6 dari Abang Yopi dan 2 dari grup WISANGGENI. Mau saya bacakan?", said
            assert notifications.offered() is not None and not any(i["read"] for i in notifications._items)
            read = notifications.read_notifications(**notifications.offered_reading())       # "iya"
        assert read.count("Dari Abang Yopi") == 1 and "Lalu, pesan 1." in read and "Kemudian, pesan 2." in read, read
        assert read.startswith(f"Ada 8 pesan WhatsApp baru, {T}.") and "WhatsApp, 8:" not in read, read
        with replaced(notifications, _items=_items(*rows[:3])):
            one = notifications.read_notifications(messages_only=True, ask_first=True)      # a few: just read them
        assert one == f"Ada 3 pesan WhatsApp baru dari Abang Yopi, {T}: pesan 0. Lalu, pesan 1. Kemudian, pesan 2.", one
        with replaced(config, ADDRESS_STYLE="kamu", TITLE_AS_YOU=True), \
                replaced(notifications, _items=_items(("whatsapp", "Rina", "saya sudah sampai, kamu di mana?"))):
            mine = persona._pronouns(notifications.read_notifications(messages_only=True))
        assert mine.endswith("Rina, " + T + ": saya sudah sampai, kamu di mana?"), mine          # her words as she wrote them
    finally:
        notifications._offer.clear()
        notifications._offer.update(offer)


def test_the_routes_ask_first_only_for_a_question():
    import brain
    import test_router
    test_router.setup_module()
    assert brain._route("apakah ada pesan masuk")[1].get("ask_first") is True
    assert "ask_first" not in brain._route("cek pesan masuk")[1] and "ask_first" not in brain._route("bacakan pesan whatsapp")[1]
    assert brain._route("apakah besok hujan") == ("get_forecast", {"when": "besok", "rain": True})
    assert brain._route("cuaca besok") == ("get_forecast", {"when": "besok"})
    assert brain._route("buka discord di PS4") == ("open_on_workspace", {"name": "discord", "workspace": "4"})
    assert brain._route("pindah ke Words PS2") == ("switch_workspace", {"workspace": "2"})
    assert brain._route("cari harga PS5 terbaru")[0] == "google_search"                    # (a console, not a workspace)


def _forecast(pct):
    today = datetime.date.today()
    day = datetime.timedelta(days=1)
    return {"daily": {"time": [(today + i * day).isoformat() for i in range(3)], "precipitation_probability_max": [pct] * 3,
                      "weather_code": [95] * 3, "temperature_2m_min": [23] * 3, "temperature_2m_max": [30] * 3},
            "current": {"weather_code": 3, "temperature_2m": 29}}


def test_will_it_rain_is_answered_yes_or_no_first():
    import weather
    tomorrow_2pm = datetime.datetime.combine(datetime.date.today() + datetime.timedelta(days=1), datetime.time(15))
    for pct, start in ((99, f"Iya, {T}, besok kemungkinan besar hujan"), (60, f"Bisa jadi, {T}."), (20, f"Sepertinya tidak, {T}.")):
        with replaced(weather, place=lambda city="": {"name": "Kota Contoh"}, forecast=lambda where, p=pct: _forecast(p),
                      _hours=lambda d, p=pct: [(tomorrow_2pm, p, 1.0, 95)]):
            said = weather.get_forecast("besok", rain=True)
            plain = weather.get_forecast("besok")
        assert said.startswith(start) and "Kota Contoh" not in said and "23 sampai 30 derajat" in said, said
        assert plain.startswith("Besok, "), plain                         # "cuaca besok" is told as before
    with replaced(weather, place=lambda city="": {"name": "Bandung"}, forecast=lambda where: _forecast(20), _hours=lambda d: []):
        assert "besok di Bandung" in weather.get_forecast("besok", city="Bandung", rain=True)
    with replaced(weather, place=lambda city="": {"name": "Kota Contoh"}, forecast=lambda where: _forecast(20), _hours=lambda d: [],
                  _raining=lambda d: False, _first_rain=lambda *a, **k: None):
        assert weather.get_forecast("nanti", rain=True).startswith(f"Sepertinya tidak, {T}. Sampai")


def test_replies_say_what_was_done():
    with replaced(persona, is_cached=None):
        for form in persona.TERSE[persona._moved](None):
            assert "{x}" in form, form                                    # "HUD ke workspace 3.", not "Dipindah ke workspace 3."
        for said in persona.variants(f"Saya ingatkan 'ke PS' pukul 20.00, {T}.", tries=10):
            assert "untuk ke PS" in said and "20.00" in said and not said.startswith("Baik"), said
        for said in persona.variants(f"Saya ingatkan 'rapat' besok pukul 09.00, {T}.", tries=10):
            assert "untuk rapat" not in said and "rapat" in said, said
        for said in persona.variants("Error saat menjalankan analyze_screen: server AI Google sedang sibuk, coba lagi sebentar", tries=6):
            assert said.startswith("Maaf, analisis layarnya") and "sedang sibuk" in said and "analyze_screen" not in said, said
        for said in persona.variants("Error saat menjalankan play_youtube: list index out of range", tries=6):
            assert "list index" not in said and "kesalahan teknis" in said, said
        for said in persona.variants(f"Mencari 'harga ps5 terbaru' di Google, {T}.", tries=6):
            assert "harga ps5 terbaru" in said and not said.startswith("Mencari") and "'" not in said, said


def test_a_reminder_is_confirmed_without_an_empty_baik():
    import alarms
    with replaced(alarms, add=lambda kind, label, due, repeat=None: {"label": label, "due": due.timestamp() if hasattr(due, "timestamp") else due}):
        said = alarms._reminder_at(20, 0, "ke PS", "jam 8 malam")
    assert said.startswith("Saya ingatkan 'ke PS' ") and said.endswith(f", {T}."), said


def test_a_project_without_the_ai_still_has_a_name():
    import project_builder
    full = ("Saya ingin buat game sederhana dengan tampilan yang modern\n\nPertanyaan lanjutan: Apa genre permainannya? Apakah untuk web?\n"
            "Jawaban user: (user menyerahkan pilihannya; pilih yang paling masuk akal)")
    import llm

    def busy(*a, **k):
        raise RuntimeError("server AI Google sedang sibuk")

    with replaced(llm, generate=busy):
        plan = project_builder.plan(full, ask=True)
    assert plan["name"] == "Game Sederhana" and plan["summary"] == "Game sederhana dengan tampilan yang modern", plan
    assert plan["spec"] == full and plan["rough"] and not plan["questions"]
    assert project_builder._name_from("buatkan aplikasi kasir untuk warung") == "Aplikasi Kasir"


def test_who_are_you_has_its_own_example():
    import brain
    for said in ("Siapa anda", "kamu siapa", "siapa kamu"):
        assert brain._tone_example_for(said)[0] == "siapa kamu", said
    with replaced(config, ADDRESS_STYLE="kamu", TITLE_AS_YOU=True):
        answer = brain._tone_example_for("siapa anda")[1]
        assert "Digidaw" in answer and config.USER_TITLE in answer


def test_silent_mode_needs_the_name_and_a_call_ends_it():
    """17.28: "mode senyap" heard in the open conversation without the name, right after "lampu mode santai": 14 minutes of silence, and a
    clear "Digidaw" at 17.42 got nothing, so the user restarted Digidaw."""
    import threading
    import core
    import safety
    c = core.DigidawCore(voice_enabled=False)
    said = []
    c._say_back = lambda text, source, reply, follow=True: said.append(reply)
    with replaced(safety, _pending=None):
        c._unasked = True
        c._handle("mode senyap", "voice")
        assert said == [f"Mau aku diam dulu, {T}?"] and not c.is_paused() and safety.has_pending(), said
    ran = []
    done = threading.Event()
    done.set()
    c.submit = lambda text, source="text": ran.append(text) or done
    try:
        # Strict Mode Senyap: ordinary commands and bare calls stay silent; ONLY "Digidaw, aktif" exits Mode Senyap.
        for heard in ("Digidaw, buka firefox", "Digidaw", "orang lain bicara"):
            ran.clear()
            c.paused_until = time.time() + 3600
            with replaced(c, _voice=lambda started, ended: (0.9, None)):
                now = time.time()
                c.on_heard(heard, now, now + 1.2)
            assert ran == [] and c.is_paused(), (heard, ran)
        with replaced(c, _voice=lambda started, ended: (0.9, None)), replaced(core.tts, speak=lambda *a, **k: None), \
                replaced(core, chime=lambda *a, **k: None, _keep_pause=lambda *a, **k: None):
            now = time.time()
            c.on_heard("Digidaw, aktif", now, now + 1.2)
            assert not c.is_paused()
    finally:
        c.paused_until = 0.0


if __name__ == "__main__":
    import inspect
    for name, fn in list(globals().items()):
        if name.startswith("test_") and inspect.isfunction(fn):
            fn()
            print(f"✓ {name}")
    print("semua lulus")
