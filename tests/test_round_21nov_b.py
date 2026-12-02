"""21 Nov (afternoon): how Digidaw says things, from the 211 replies in the log since 19 Nov.
- "Tuan" and "kamu" in one reply ("Oke, Tuan. Aku di sini kapan saja kamu butuh"): an assistant says the title where it would say "kamu".
- with "Tuan" said in place of "kamu", "aku di sini untuk Tuan." must not lose its last word to the title clean-up.
- the short forms of commands in a row were one word: "Terminal.", "Nyala.", "Suara 15.", "Dipindah.".
- "Nomor tak dikenal berakhiran 9 6 7 7 kirim pesan WhatsApp", "Yakin menutup semua aplikasi (5 jendela: Desktop, ... Google-chrome ...)".
- what someone else wrote is read as written ("Dari Rina: saya otw" was "aku otw").
- "oke" typed on the phone was answered with a talk; "hujan ringan di sekitar dengan suhu sekitar 24°C" in the morning.
Nothing real here: no message is read, no window closed, no device touched, no AI asked."""
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

import config
import persona
from test_round_11nov import replaced

T = persona.T


def test_the_title_where_kamu_would_be():
    with replaced(config, ADDRESS_STYLE="kamu", TITLE_AS_YOU=True):
        assert persona._pronouns(f"Oke, {T}. Aku di sini kapan saja kamu butuh.") == f"Oke, {T}. Aku di sini kapan saja {T} butuh."
        assert persona._pronouns("Semoga tidurmu nyenyak.") == f"Semoga tidur {T} nyenyak."
        assert persona._pronouns("Aku siap membantumu.") == f"Aku siap membantu {T}."
        assert persona._pronouns("Alarm Anda aktif, saya cek dulu.") == f"Alarm {T} aktif, aku cek dulu."
        assert persona._pronouns("Senang bertemu lagi.") == "Senang bertemu lagi."          # ("-temu" is part of the word)
    with replaced(config, ADDRESS_STYLE="kamu", TITLE_AS_YOU=False):                       # the old way, for whoever wants it
        assert persona._pronouns("Kapan saja kamu butuh.") == "Kapan saja kamu butuh."
    with replaced(config, ADDRESS_STYLE="anda"):
        assert persona._pronouns("Kapan saja kamu butuh, aku siap.") == "Kapan saja Anda butuh, saya siap."


def test_someone_elses_words_stay_theirs():
    with replaced(config, ADDRESS_STYLE="kamu", TITLE_AS_YOU=True):
        said = "Ada 2 pesan WhatsApp, saya bacakan. Dari Rina: saya sudah sampai, kamu di mana?"
        assert persona._pronouns(said) == "Ada 2 pesan WhatsApp, aku bacakan. Dari Rina: saya sudah sampai, kamu di mana?"
        assert persona._pronouns('Rina bilang "kamu jadi datang?" Mau saya balas?') == 'Rina bilang "kamu jadi datang?" Mau aku balas?'
        assert persona._pronouns("Catatan terakhir (belanja): saya beli susu.") == "Catatan terakhir (belanja): saya beli susu."


def test_the_title_stays_where_it_is_part_of_the_sentence():
    assert persona.strip_title(f"Aku di sini untuk {T}.") == f"Aku di sini untuk {T}."
    assert persona.strip_title(f"Kalau {T}, aku sarankan istirahat.") == f"Kalau {T}, aku sarankan istirahat."
    assert persona.strip_title(f"Oke, {T}.") == "Oke."
    assert persona.strip_title(f"{T}, ada pesan baru.") == "ada pesan baru."
    assert persona.strip_title(f"Sama-sama {T}.") == "Sama-sama."
    with replaced(config, ADDRESS_STYLE="kamu", TITLE_AS_YOU=True):
        assert all(v.endswith(f"untuk {T}.") for v in persona.variants(f"Aku di sini untuk {T}.", tries=5))
        assert all(v.endswith(f"kapan saja {T} butuh.") for v in persona.variants("Aku di sini kapan saja kamu butuh.", tries=5))


def test_commands_in_a_row_are_short_but_whole():
    values = {"x": "Terminal", "n": "15", "c": "merah", "l": "lampunya", "s": "nyala", "d": "maju", "t": "10 detik"}
    for fn, forms in persona.TERSE.items():
        for form in forms(None):
            said = form.format(**values)
            assert len(said.split()) >= 2, (fn.__name__, said)
    saved = list(persona._state["times"])
    try:
        with replaced(persona, is_cached=None):
            now = time.time()
            persona._state["times"].clear()
            persona._state["times"].extend([now - 8, now - 4])
            said = persona.speak(f"Membuka Terminal, {T}.")
        assert "Terminal" in said and len(said.split()) >= 2, said
    finally:
        persona._state["times"].clear()
        persona._state["times"].extend(saved)


def test_the_usual_wordings_name_what_was_done():
    for reply in (f"Lampu sekarang merah, {T}.", f"Lampu menyala, {T}.", f"Lampu dimatikan, {T}.", f"Volume diatur ke 15 persen, {T}.",
                  f"Membuka Terminal, {T}.", f"Menampilkan HUD, {T}."):
        for said in persona.variants(reply, tries=12):
            assert len(said.split()) >= 3 or said.startswith(("HUD", "Ini")), (reply, said)
            assert not re.search(r"\b(?:nih|taruh|gelap dulu)\b", said, re.IGNORECASE), (reply, said)
    found = persona.variants(f"Menampilkan hasil pencarian YouTube untuk asus speed, {T}.", tries=6)
    assert all("asus speed" in v and not v.startswith("Menampilkan") for v in found), found


def test_who_sent_a_message_is_said_properly():
    for _ in range(20):
        said = persona.announcement(f"{T}, ada pesan WhatsApp dari nomor tak dikenal berakhiran 9 6 7 7.")
        assert not re.search(r"(?<!meng)kirim pesan", said), said
        assert "berakhiran 9 6 7 7" in said, said


def test_close_all_asks_like_a_person():
    import safety
    import system_control
    import window_manager
    wins = [{"class": "google-chrome", "process": "chrome"}, {"class": "discord", "process": "Discord"},
            {"class": "desktop", "process": "desktop"}]
    with replaced(window_manager, closable_windows=lambda: wins), replaced(config, CONFIRM_DANGEROUS_ACTIONS=True), \
            replaced(safety, _pending=None):
        result = system_control.close_all_apps()
        asked = safety.question()
    assert result.startswith(safety.CONFIRMATION_TOKEN), result
    assert asked == f"Yakin semua aplikasi ditutup, {T}? Yang terbuka: Discord dan Google Chrome.", asked
    assert persona.speak(asked) == asked                         # (a confirmation is said exactly as asked)


def test_a_message_is_read_as_its_sender_wrote_it():
    import brain

    def read_notifications(app: str = "", messages_only: bool = False, include_read: bool = False, sender: str = "") -> str:
        return f"Ada 1 pesan WhatsApp, {T}. Dari Rina: saya sudah sampai, kamu di mana?"

    with replaced(config, ADDRESS_STYLE="kamu", TITLE_AS_YOU=True), \
            replaced(brain, TOOL_MAP={**brain.TOOL_MAP, "read_notifications": brain._logged(read_notifications)}):
        assert brain._route("bacakan pesan whatsapp")[0] == "read_notifications"
        reply, _ = brain.process_command("bacakan pesan whatsapp")
    assert reply.endswith("Dari Rina: saya sudah sampai, kamu di mana?"), reply


def test_typed_ok_gets_a_nod_not_a_talk():
    import brain
    import core
    c = core.DigidawCore(voice_enabled=False)
    said, ran = [], []
    c._say_back = lambda text, source, reply, follow=True: said.append(reply)
    c._pc_speaks = lambda source: False
    c._run_with_deadline = lambda text: ran.append(text) or ("Oke.", False)
    with replaced(brain, _dialog=[]):
        c._handle("oke", "hp")
        c._handle("sip deh", "hud")
    assert not ran and len(said) == 2 and all(re.fullmatch(rf"(?:Siap|Oke|Baik|Sip)(?:, {T})?\.", s) for s in said), (said, ran)
    with replaced(brain, _dialog=[{"at": time.time(), "reply": f"Lampunya mau aku ganti merah seperti biasa, {T}?", "said": "x"}]):
        c._handle("oke", "hp")                                   # after a question it is the answer
    assert ran == ["oke"], ran


def test_prompts_ask_for_the_title_not_kamu():
    import brain
    with replaced(config, ADDRESS_STYLE="kamu", TITLE_AS_YOU=True):
        assert f'panggil user "{T}"' in brain._local_system_prompt(False)
        assert f"say '{T}' instead" in brain._system_prompt()
    with replaced(config, ADDRESS_STYLE="kamu", TITLE_AS_YOU=False):
        assert 'panggil user "kamu"' in brain._local_system_prompt(False)


def test_small_talk_gets_its_own_example_and_the_title():
    import brain
    assert brain._tone_example_for("kamu lagi ngapain")[0] == "kamu lagi ngapain"
    assert brain._tone_example_for("makasih ya udah bantu")[0] == "makasih ya"
    assert brain._tone_example_for("buka firefox") is None and brain._tone_example_for("siapa presiden pertama indonesia") is None
    with replaced(brain, _tone_example_for=lambda text: ("makasih ya", "Sama-sama, kapan saja.")):
        prompt = brain._talk_prompt(False, "makasih ya udah bantu")
    assert prompt.rstrip().endswith("User: makasih ya → Sama-sama, kapan saja.")
    assert brain._talk_trim("Teman, selalu senang bisa bantu.") == "Selalu senang bisa bantu."
    assert brain._talk_trim("Oke deh, bro.") == "Oke deh."
    assert brain._talk_trim("Temanku baik hari ini.") == "Temanku baik hari ini."


def test_the_morning_weather_is_said_plainly():
    import ai_skills
    import sleep_assistant
    weather = {"place": "Kota Contoh", "condition": "Hujan ringan di sekitar", "temp": "24°C"}
    with replaced(ai_skills, weather_data=lambda *a, **k: weather):
        for _ in range(4):
            line = sleep_assistant._weather_line()
            assert "di sekitar" not in line and "°" not in line and "24 derajat" in line, line


if __name__ == "__main__":
    import inspect
    for name, fn in list(globals().items()):
        if name.startswith("test_") and inspect.isfunction(fn):
            fn()
            print(f"✓ {name}")
    print("semua lulus")
