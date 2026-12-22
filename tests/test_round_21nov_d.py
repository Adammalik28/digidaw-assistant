"""21 Nov (night): "as varied as possible, so the words feel real and not the same few again and again; more vocabulary, more sensitive
and smarter". From the 1,900 replies in the logs since 25 Oct:
- the same wording for the same thing: "Sekarang merah" answered 9 of 31 "lampu warna merah", "Lanjut lagu berikutnya" 8 of 23;
- "Maaf, kurang paham. Maksudnya gimana?" said 43 times, the most said reply of all;
- one reply in nine began with "Oke", one in sixteen with "Baik";
- "ya Allah" said to Digidaw got "Maaf, kurang paham";
- after "kurang jelas" the user said it again and it worked: nothing showed it understood now.
Nothing real here: no voice is recorded, no message, device or AI is touched, and the memory of what was said stays in memory."""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import config
import persona
from test_round_11nov import replaced

T = persona.T


def _calm():
    """A state where replies are neither a burst nor after a long silence."""
    persona._state["times"].clear()
    persona._state["last_at"] = time.time() - 30


def _fresh():
    persona.forget_said()
    persona._state["recent"].clear()
    persona._state.update(raw="", raw_at=0.0, last="", remark_at=time.time())


def test_the_same_command_ten_times_is_said_in_many_ways():
    with replaced(persona, is_cached=None, prepare_voice=None):
        _fresh()
        for raw in (f"Melanjutkan pemutaran, {T}.", f"Membuka terminal, {T}.", f"Kipas saya atur ke 20 persen, {T}."):
            said = []
            for _ in range(10):
                _calm()
                persona._state["raw"] = ""            # (not "asked twice": that has its own words)
                said.append(persona._plain(persona.speak(raw)))
            assert len(set(said)) >= 8, (raw, said)
            assert all(a != b for a, b in zip(said, said[1:])), said


def test_each_everyday_reply_has_many_wordings():
    for raw, at_least in ((f"Lampu sekarang merah, {T}.", 10), (f"Lagu berikutnya, {T}.", 8), (f"Melanjutkan pemutaran, {T}.", 8),
                          (f"Lampu mode santai: hangat dan lembut, {T}.", 8), (f"Sama-sama, {T}.", 8), (f"Maaf {T}, kurang jelas. Maksudnya apa?", 10),
                          (f"Volume diatur ke 40 persen, {T}.", 8), (f"Membuka firefox, {T}.", 10), (f"Lampu dimatikan, {T}.", 8)):
        assert len(persona.variants(raw, tries=80)) >= at_least, (raw, persona.variants(raw, tries=80))


def test_new_wordings_keep_what_matters():
    for raw, must in ((f"Lampu sekarang biru, {T}.", ["biru"]), (f"Volume diatur ke 35 persen, {T}.", ["35"]), (f"Pindah ke workspace 3, {T}.", ["3"]),
                      (f"Membuka discord, {T}.", ["Discord"]), (f"Saya ingatkan 'minum obat' pukul 21.00, {T}.", ["minum obat", "21.00"]),
                      (f"Agenda saya buka, {T}. Ada 2 acara, terdekat rapat besok.", ["2", "rapat besok"]),
                      (f"Musik akan saya hentikan dalam 30 menit, {T}.", ["30 menit"]), (f"Realme Buds Air8 tersambung, {T}.", ["Realme Buds Air8"])):
        for wording in persona.variants(raw, tries=60):
            assert all(m.lower() in wording.lower() for m in must), (raw, wording)
            assert not any(w in wording.lower().split() for w in ("nih", "taruh", "kebuka")), wording


def test_what_was_said_is_remembered_across_a_restart():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "said.json"
        with replaced(persona, SAID_FILE=path, SAID_SAVE_EVERY=0.01):
            persona.forget_said()
            persona.mark_said(f"Lampunya sudah merah, {T}.")
            time.sleep(0.3)
            assert path.exists()
            persona.forget_said()
            persona._said_flags["loaded"] = False             # (a new start reads the file)
            assert persona.last_said("Lampunya sudah merah.") > 0, "the title and the way of speaking don't make it another wording"
            assert persona.last_said("Lampunya sudah biru.") == 0.0
        persona.forget_said()
        persona._said_flags["loaded"] = False


def test_numbers_are_one_wording():
    persona.forget_said()
    persona.mark_said("Volume sudah di 40 persen.")
    assert persona.last_said("Volume sudah di 60 persen.") > 0, "'volume sudah di 40' and 'di 60' are the same words to the ear"
    persona.forget_said()


def test_a_reply_does_not_start_like_the_last_two():
    with replaced(persona, is_cached=None, prepare_voice=None):
        _fresh()
        persona._openers().extend(["oke", "siap"])
        _calm()
        options = ["Oke, Terminal sudah terbuka.", "Siap, Terminal sudah terbuka.", "Terminal sudah siap dipakai."]
        with replaced(persona, variants=lambda reply: options):
            said = persona._plain(persona.speak(f"Membuka terminal, {T}."))
    assert said == "Terminal sudah siap dipakai.", said


def test_pick_is_random_while_making_candidates_and_fresh_when_said():
    persona.forget_said()
    options = ["satu.", "dua.", "tiga.", "empat."]
    said = [persona._pick(options) for _ in range(4)]
    assert sorted(said) == sorted(options), "said one after another: each before any comes back"
    persona._making.on = True
    try:
        assert len({persona._pick(options) for _ in range(60)}) == 4
    finally:
        persona._making.on = False
    persona.forget_said()


def test_every_way_of_not_understanding_is_known():
    import brain
    import core
    for wording in persona.UNCLEAR + persona.UNCLEAR_AGAIN:
        assert core.UNCLEAR_REPLY_RE.search(wording) and brain.NOT_UNDERSTOOD_RE.search(wording), wording


def test_an_unclear_reply_is_not_one_of_the_last():
    with replaced(persona, is_cached=None, prepare_voice=None):
        _fresh()
        said = []
        for _ in range(8):
            _calm()
            persona._state["unclear_at"] = 0.0          # (each a first time: not "masih kurang jelas")
            said.append(persona.speak(f"Maaf {T}, kurang jelas. Maksudnya apa?"))
    assert len({persona._said_key(s) for s in said}) == 8, said


def test_an_exclamation_gets_a_short_question_not_kurang_paham():
    import core
    spoken = []
    c = core.DigidawCore(voice_enabled=False)
    c._say_back = lambda text, source, reply, follow=True: spoken.append(reply)
    chimes = []
    with replaced(core, chime=lambda up=True: chimes.append(up)):
        c._unasked = True
        c._handle("ya Allah", "voice")
        assert not spoken and chimes == [False], "not called by name: it wasn't for Digidaw"
        c._handle("ya Allah", "voice")
        assert spoken and "?" in spoken[-1] and "paham" not in spoken[-1], spoken
        persona._state["last_at"] = time.time() - 5
        c._handle("astaga", "voice")
        assert any(w in spoken[-1] for w in ("salah", "kurang pas", "belum benar", "keliru")), spoken[-1]
        c._handle("alhamdulillah", "voice")
        assert any(w in spoken[-1] for w in ("kabar baik", "senang", "menyenangkan", "ada apa")), spoken[-1]
    assert core.EXCLAIM_RE.fullmatch("aduh") and core.EXCLAIM_RE.fullmatch("ya ampun") and not core.EXCLAIM_RE.fullmatch("buka firefox")
    assert not core.EXCLAIM_RE.fullmatch("ya") and not core.EXCLAIM_RE.fullmatch("oke")


def test_after_kurang_jelas_a_command_that_works_says_it_understood():
    import brain
    import core
    import events
    spoken = []
    with replaced(core.tts, speak=lambda text: spoken.append(text), prewarm=lambda: None), \
            replaced(core, chime=lambda up=True: None, ack=lambda: None), replaced(config, THINKING_FILLER_SECONDS=0, QUICK_ACK_SECONDS=0, STREAM_REPLIES=False), \
            replaced(core.random, random=lambda: 0.0), replaced(events, emit=lambda kind, **k: None):
        c = core.DigidawCore(voice_enabled=False)
        c.open_conversation = lambda seconds: None
        c._pc_speaks = lambda source: True

        def opened(text):
            brain._calls_this_turn[:] = [("open_application", {"name": "terminal"}, "Membuka terminal")]
            return f"Oke, Terminal sudah terbuka, {T}.", False
        c._run_with_deadline = opened
        c._unclear_at = time.time() - 10                  # "Maaf, kurang jelas" ten seconds ago
        c._handle("buka terminal", "voice")
        prefixes = tuple(persona._pronouns(line) for line in persona.UNDERSTOOD_NOW)
        assert spoken and spoken[-1].startswith(prefixes) and "Terminal sudah terbuka" in spoken[-1], spoken
        assert "Oke, Terminal" not in spoken[-1], "one way of saying 'understood' is enough"
        c._handle("buka terminal", "voice")                # no "kurang jelas" before it: just the answer
        assert spoken[-1] == f"Oke, Terminal sudah terbuka, {T}.", spoken
    brain._calls_this_turn.clear()


def test_the_next_wording_is_recorded_meanwhile():
    prepared = []
    with replaced(persona, is_cached=lambda text: False, prepare_voice=prepared.extend):
        _fresh()
        _calm()
        said = persona._plain(persona.speak(f"Lagu sebelumnya, {T}."))
    assert prepared and persona._said_key(prepared[0]) != persona._said_key(said), (said, prepared)


def test_remarks_of_the_week():
    monday_morning = time.mktime((2026, 11, 23, 8, 0, 0, 0, 0, -1))
    friday_evening = time.mktime((2026, 11, 27, 19, 0, 0, 0, 0, -1))
    persona._state["day_remarks"] = {}
    persona._state["late_day"] = ""
    persona._state.update(break_day=time.strftime("%Y-%m-%d", time.localtime(monday_morning)), weather_day="")
    monday_said = persona._remark_of_the_moment(monday_morning, 8, "2026-11-23", "Membuka terminal").lower()
    assert "pekan" in monday_said or "minggu" in monday_said, monday_said
    assert persona._remark_of_the_moment(monday_morning + 60, 8, "2026-11-23", "Membuka terminal") == "", "once a day"
    persona._state["break_day"] = "2026-11-27"
    said = persona._remark_of_the_moment(friday_evening, 19, "2026-11-27", "Membuka terminal")
    assert "jumat" in said.lower() or "akhir pekan" in said.lower(), said
    persona._state["day_remarks"] = {}


def test_small_talk_knows_the_hour_and_the_music():
    import datetime
    import everyday
    import media
    with replaced(media, cached_sessions=lambda max_age=6.0: [{"status": media.PLAYING, "title": "x", "app": "firefox"}]):
        got = {everyday.small_talk("doing") for _ in range(40)}
    assert any("musik" in g or "lagu" in g for g in got), got
    with replaced(media, cached_sessions=lambda max_age=6.0: []):
        got = {everyday.small_talk("doing") for _ in range(40)}
    assert not any("musik" in g or "lagu" in g for g in got), got
    assert len({everyday.small_talk("hello") for _ in range(40)}) >= 6


def test_moods_have_their_own_tone():
    import brain
    for said, key in (("aku stres banget", "aku stres"), ("aku lagi sakit nih", "aku lagi sakit"), ("aku ngantuk", "aku ngantuk"),
                      ("aku kangen rumah", "aku kangen rumah")):
        found = brain._tone_example_for(said)
        assert found and found[0] == key, (said, found)
    assert all(len(v) >= 1 for v in config.LOCAL_TONE_EXAMPLES.values()) and len(config.LOCAL_TONE_EXAMPLES) >= 35


def test_welcome_is_one_heard_longest_ago():
    with replaced(persona, is_cached=None):
        persona.forget_said()
        persona._state.pop("welcome", None)
        got = [persona.welcome() for _ in range(len(persona.WELCOME))]
    assert len(set(got)) == len(persona.WELCOME), got
    persona.forget_said()


if __name__ == "__main__":
    import inspect
    for name, fn in list(globals().items()):
        if name.startswith("test_") and inspect.isfunction(fn):
            fn()
            print(f"✓ {name}")
    print("semua lulus")
