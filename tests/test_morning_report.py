"""How Digidaw sounds and the morning report. No network, no real AI; files are temporary."""
import contextlib
import datetime
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import agenda
import ai_skills
import alarms
import config
import core
import events
import hud_server
import jadwal_kuliah
import local_llm
import morning_report as m
import persona
import psutil
import weather
import web_agent

T = config.USER_TITLE


@contextlib.contextmanager
def replaced(owner, **values):
    old = {name: getattr(owner, name) for name in values}
    for name, value in values.items():
        setattr(owner, name, value)
    try:
        yield
    finally:
        for name, value in old.items():
            setattr(owner, name, value)


@contextlib.contextmanager
def fresh_voice(hour=14):
    """A new memory of what was said, at this hour."""
    state = {k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v) for k, v in persona._state.items() if k != "recent"}
    recent = list(persona._state["recent"])
    persona._state.update(replies=0, last_title=-99, last_offer=-99, last_at=time.time(), last="", unclear_at=0.0, raw="", raw_at=0.0, remark_at=0.0,
                          late_day="", songs_day="", songs={}, colours=[], closed={})
    persona._state["recent"].clear()
    real = time.localtime
    at = time.struct_time((2026, 11, 6, hour, 30, 0, 4, 310, 0))
    with replaced(time, localtime=lambda *a: at):
        try:
            yield
        finally:
            persona._state.update(state)
            persona._state["recent"].clear()
            persona._state["recent"].extend(recent)
    assert time.localtime is real


# ── the wordings ──

def test_replies_keep_what_they_say():
    with fresh_voice():
        for raw, must in [(f"Volume diatur ke 40 persen, {T}.", "40"), (f"Membuka firefox, {T}.", "Firefox"), (f"Firefox sudah ditutup, {T}.", "Firefox"),
                          (f"Lampu sekarang merah, {T}.", "merah"), (f"Timer 5 menit diset, berbunyi pukul 20.50, {T}.", "20.50"), (f"Pindah ke workspace 2, {T}.", "2"),
                          (f"Baik, {T}. Saya ingatkan 'minum obat' besok pukul 07.00.", "minum obat"), (f"Sekarang pukul 20.30, {T}.", "20.30")]:
            for wording in persona.variants(raw, tries=40):
                assert must.lower() in wording.lower(), (raw, wording)
                assert "{" not in wording and (wording[0].isupper() or wording[0].isdigit()), wording


def test_every_common_reply_has_several_wordings():
    for raw in (f"Membuka firefox, {T}.", f"Firefox sudah ditutup, {T}.", f"Volume diatur ke 40 persen, {T}.", f"Lampu sekarang merah, {T}.", f"Lampu menyala, {T}.", f"Lampu dimatikan, {T}.",
                f"Lampu mode santai: hangat dan lembut, {T}.", f"Maaf {T}, kurang jelas. Maksudnya apa?", f"Sama-sama, {T}.", f"Baik, {T}.", f"Timer 5 menit diset, berbunyi pukul 20.50, {T}.",
                f"Buka apa, {T}?", f"Media di-pause, {T}.", f"Lagu berikutnya, {T}.", f"Pemutar YouTube ditutup, {T}."):
        assert len(persona.variants(raw, tries=40)) >= 3, raw


def test_the_same_wording_does_not_come_back_soon():
    with fresh_voice():
        said = [persona._plain(persona.speak(f"Membuka firefox, {T}.")) for _ in range(5)]
        assert len(set(said)) == 5, said
    with fresh_voice():
        said = [persona._plain(persona.speak(f"Baik, {T}.")) for _ in range(30)]
        assert all(a != b for a, b in zip(said, said[1:])), said


def test_no_opener_where_it_sounds_silly():
    with fresh_voice():
        for raw in (f"Sama-sama, {T}.", f"Sekarang pukul 20.30, {T}.", f"Buka apa, {T}?"):
            for wording in persona.variants(raw, tries=40):
                assert not wording.lower().startswith(("oke, sama", "siap, sama", "oke, jam", "siap, jam", "siap, buka", "oke, buka")), wording


def test_what_must_stay_exact_stays():
    with fresh_voice():
        for raw in ("Apakah Anda yakin ingin menghapus file ini?", "Yakin matikan komputer?"):
            assert persona.speak(raw) == raw
        sending = f"Kirim pesan ke Rina: besok jam 7, {T}?"
        assert "Rina" in persona.speak(sending) and "besok jam 7" in persona.speak(sending)


def test_core_still_knows_every_way_of_not_understanding():
    for wording in persona.UNCLEAR + persona.UNCLEAR_AGAIN:
        assert core.UNCLEAR_REPLY_RE.search(wording), wording
        assert core.UNCLEAR_REPLY_RE.search(persona._add_title(wording)), wording


def test_not_understood_twice_is_said_differently():
    with fresh_voice():
        first = persona.speak(f"Maaf {T}, kurang jelas. Maksudnya apa?")
        second = persona.speak(f"Maaf {T}, kurang jelas. Maksudnya apa?")
        assert persona._plain(first) in persona.UNCLEAR and any(w.split(".")[0] in second for w in persona.UNCLEAR_AGAIN), (first, second)
        persona._state["unclear_at"] = time.time() - persona.UNCLEAR_AGAIN_SECONDS - 1
        assert persona._plain(persona.speak(f"Maaf {T}, kurang jelas. Maksudnya apa?")) in persona.UNCLEAR


# ── at the right moment ──

def test_late_at_night_said_once():
    with fresh_voice(hour=1):
        first = persona.speak(f"Membuka firefox, {T}.")
        assert any(w in first for w in ("larut", "malam")), first
        persona._state["remark_at"] = 0
        second = persona.speak(f"Membuka discord, {T}.")
        assert not any(w in second for w in ("larut", "lewat", "malam sekali")), second


def test_not_late_during_the_day():
    with fresh_voice(hour=14):
        assert not any(w in persona.speak(f"Membuka firefox, {T}.") for w in ("larut", "malam"))


def test_no_remark_after_a_question_or_a_failure():
    with fresh_voice(hour=1):
        assert "larut" not in persona.speak(f"Buka apa, {T}?") and "larut" not in persona.speak(f"Gagal pindah workspace, {T}.")


def test_a_remark_can_be_switched_off():
    with fresh_voice(hour=1), replaced(config, PERSONA_REMARKS=False):
        assert not any(w in persona.speak(f"Membuka firefox, {T}.") for w in ("larut", "lewat", "malam sekali"))


def test_remarks_keep_their_distance():
    with fresh_voice():
        persona.speak(f"Memutar Lagu Satu, {T}.")
        persona.speak(f"Memutar Lagu Satu, {T}.")
        third = persona.speak(f"Memutar Lagu Satu, {T}.")
        assert "ke-3" in third or "favorit" in third, third
        fourth = persona.speak(f"Memutar Lagu Satu, {T}.")
        assert "ke-4" not in fourth and "favorit" not in fourth, "one remark in 20 minutes, not one per reply"


def test_the_fourth_colour_gets_noticed():
    with fresh_voice():
        for colour in ("merah", "biru", "hijau"):
            assert "warna" not in persona.speak(f"Lampu sekarang {colour}, {T}.").lower()
        assert "keempat" in persona.speak(f"Lampu sekarang ungu, {T}.")


def test_asked_twice_is_answered_as_twice():
    with fresh_voice():
        persona.speak(f"Lampu sekarang biru, {T}.")
        again = persona.speak(f"Lampu sekarang biru, {T}.")
        assert "biru" in again and any(w in again for w in ("Masih", "masih", "dari tadi")), again
        persona.speak(f"Volume diatur ke 40 persen, {T}.")
        again = persona.speak(f"Volume diatur ke 40 persen, {T}.")
        assert "40" in again and "asih" in again, again
        persona._state["raw_at"] = time.time() - persona.SAME_AGAIN - 1
        assert "asih" not in persona.speak(f"Volume diatur ke 40 persen, {T}.")


def test_opened_right_after_closing():
    with fresh_voice():
        persona.speak(f"Discord sudah ditutup, {T}.")
        again = persona.speak(f"Membuka discord, {T}.")
        assert "Discord" in again and any(w in again for w in ("Balik lagi", "dibuka lagi")), again
        assert not any(w in persona.speak(f"Membuka firefox, {T}.") for w in ("Balik lagi", "dibuka lagi"))


# ── said without being asked ──

def test_common_news_has_several_wordings_and_keeps_its_facts():
    for raw, must in [(f"Waktu habis, {T}. Timer sudah selesai.", ["aktu", "imer"]), (f"{T}, ada pesan WhatsApp dari Rina. Mau saya bacakan?", ["WhatsApp", "Rina", "?"]),
                      (f"{T}, Rina mengirim 3 pesan di WhatsApp. Mau saya bacakan?", ["3", "Rina", "WhatsApp"]), (f"{T}, ada pesan baru di grup Kelas TI. Mau saya bacakan?", ["grup Kelas TI"]),
                      (f"Pengisi daya dicabut. Baterai 88 persen, perkiraan sisa 3 jam 20 menit, {T}.", ["88", "3 jam 20 menit"]), (f"Alarm 07.30, {T}.", ["07.30"]),
                      (f"Pengisi daya terhubung. Baterai 62 persen, {T}.", ["62"])]:
        said = {persona.announcement(raw) for _ in range(30)}
        assert len(said) >= 2, raw
        for text in said:
            assert all(word in text for word in must), text
            assert text.count(T) <= 1, text


def test_it_asks_in_the_same_voice_as_it_answers():
    with replaced(config, ADDRESS_STYLE="kamu"):
        assert "saya" not in persona.announcement(f"{T}, ada pesan WhatsApp dari Rina. Mau saya bacakan?")
    with replaced(config, ADDRESS_STYLE="anda"):
        assert "aku" not in persona.announcement(f"{T}, ada pesan WhatsApp dari Rina. Mau saya bacakan?")


def test_warnings_are_not_played_with():
    raw = f"{T}, memori hampir penuh (92 persen). Pemakai terbesar: Firefox."
    with replaced(config, ADDRESS_STYLE="anda"):
        assert {persona.announcement(raw, "warning") for _ in range(10)} == {raw}


def test_the_title_once_in_a_long_welcome():
    said = persona.announcement(f"Selamat datang kembali, {T}. Selama 45 menit tadi: Baterai sudah terisi penuh, {T}. Mau saya bacakan?")
    assert said.count(T) == 1 and "45 menit" in said and "  " not in said, said


def test_an_announcement_is_worded_at_the_moment_it_is_said():
    c = core.DigidawCore.__new__(core.DigidawCore)
    spoken, shown = [], []
    with replaced(core.tts, speak=spoken.append), replaced(events, emit=lambda kind, **k: shown.append(k.get("text"))), replaced(core.presence, is_away=lambda: False, busy_reason=lambda: None):
        c.voice_enabled = False
        assert c.announce(f"Waktu habis, {T}.", "reminder", push=False)
    assert spoken == shown and spoken[0].count(T) == 1 and spoken[0] != f"Waktu habis, {T}. Timer"


def test_welcome_and_greeting_prefer_a_voice_that_is_ready():
    ready = persona.WELCOME[2]
    with replaced(persona, is_cached=lambda text: text == ready):
        persona._state.pop("welcome", None)
        assert persona.welcome() == ready
    morning = f"Selamat pagi, {T}. Saya sudah siap."
    with replaced(persona, is_cached=lambda text: persona._pronouns(morning) == text or text == morning), replaced(config, ADDRESS_STYLE="anda"):
        assert persona.boot_greeting("Selamat pagi") == morning
    with replaced(persona, is_cached=None), replaced(config, ADDRESS_STYLE="anda"):
        assert persona.boot_greeting("Selamat pagi") == f"Selamat pagi, {T}. Selamat datang kembali."
    assert persona.welcome(4 * 3600) in persona.WELCOME_LONG


def test_the_voice_cache_gets_the_greetings_first():
    phrases = persona.warm_phrases()
    assert persona._pronouns(f"Selamat pagi, {T}. Selamat datang kembali.") == phrases[0]
    assert set(persona.WELCOME) <= set(phrases[:30])


# ── the report: what Qwen may write ──

def test_a_headline_keeps_what_it_said():
    title = "Harga Beras Naik 12 Persen, Pemerintah Tidak Siapkan Operasi Pasar"
    assert m._keeps_news(title, "Harga beras naik 12 persen, dan pemerintah tidak menyiapkan operasi pasar.")
    assert not m._keeps_news(title, "Harga beras naik 15 persen, dan pemerintah tidak menyiapkan operasi pasar."), "another number"
    assert not m._keeps_news(title, "Harga beras naik 12 persen, dan pemerintah menyiapkan operasi pasar."), "no longer \"tidak\""
    assert not m._keeps_news(title, "Harga naik 12 persen."), "too short"
    assert not m._keeps_news(title, "Harga beras naik 12 persen, pemerintah tidak siapkan operasi pasar"), "cut off"
    assert not m._keeps_news(title, "Harga beras naik 12 pers的, pemerintah tidak siapkan operasi pasar."), "another alphabet"
    assert not m._keeps_news(title, "Harga beras melonjak 12 persen karena gagal panen besar akibat kekeringan parah, pemerintah tidak bertindak."), "new facts"


def test_an_opening_line_must_be_true_of_this_day():
    good = [("Sabtu berawan, hari yang tenang tanpa agenda.", "Sabtu", "berawan", 0), ("Minggu tanpa agenda, waktu yang pas untuk istirahat.", "Minggu", "", 0),
            ("Senin hujan, tapi dua acara masih bisa dijalani.", "Senin", "hujan", 2), ("Rabu cerah, dan ada tiga acara yang harus dijalani.", "Rabu", "cerah", 3),
            ("Sabtu cerah, satu acara saja, cukup santai.", "Sabtu", "cerah berawan", 1), ("Jumat berawan, tapi penuh acara.", "Jumat", "berawan", 5)]
    for line, *facts in good:
        assert m._opening_ok(line, *facts), line
    bad = [("Sabtu berawan, tanpa agenda.", "Sabtu", "berawan", 2, "has an agenda"), ("Senin penuh acara hari ini.", "Senin", "cerah", 1, "isn't full"),
           ("Senin hujan terus hari ini.", "Senin", "cerah", 0, "no rain"), ("Senin cerah sekali hari ini.", "Senin", "hujan", 0, "no sun"), ("Selasa cerah, hari yang enak.", "Senin", "cerah", 0, "another day"),
           ("Senin hujan, tapi dua acara jadi bisa ngeliatnya.", "Senin", "hujan", 2, "an odd word"), ("Senin cerah, 5 acara hari ini.", "Senin", "cerah", 5, "a number"),
           ("Senin cerah, dua acara hari ini.", "Senin", "cerah", 3, "another count"), ("Senin", "Senin", "cerah", 0, "too short"), ("Senin berawan, hari yang tenang untuk 休息.", "Senin", "berawan", 0, "another alphabet")]
    for line, day, condition, count, why in bad:
        assert not m._opening_ok(line, day, condition, count), why


def test_the_opening_is_written_and_the_title_said_only_once():
    with replaced(local_llm, available=lambda *a: True, generate=lambda *a, **k: f"Sabtu berawan, {T}, hari yang tenang tanpa agenda."):
        assert m._opening("Sabtu", "berawan", 0) == "Sabtu berawan, hari yang tenang tanpa agenda."


def test_a_bad_opening_or_no_brain_gets_a_plain_one():
    def broken(*a, **k):
        raise OSError("Ollama away")
    plain = {"Sabtu berawan, agendanya kosong.", "Sabtu berawan, tidak ada agenda hari ini."}
    with replaced(local_llm, available=lambda *a: True, generate=lambda *a, **k: "Sabtu berawan, dua acara jadi bisa ngeliatnya."):
        assert m._opening("Sabtu", "berawan", 0) in plain
    with replaced(local_llm, available=lambda *a: True, generate=broken):
        assert m._opening("Sabtu", "berawan", 0) in plain
    with replaced(local_llm, available=lambda *a: False):
        assert m._opening("Sabtu", "berawan", 0) in plain
        busy = m._opening("Sabtu", "berawan", 4)
        assert "padat" in busy or "banyak" in busy, busy


def test_a_headline_without_a_brain_is_still_said():
    with replaced(local_llm, available=lambda *a: False):
        assert m._spoken("Kepala BIN Buka Suara: Mengarah Makar") == "Kepala BIN Buka Suara, Mengarah Makar."


# ── choosing the news ──

def item(title, link="https://news.example/x"):
    return {"title": title, "link": link, "date": None}


def test_a_few_of_the_day_then_each_topic_and_no_story_twice():
    general = [item("Harga Beras Naik Lagi di Seluruh Indonesia - Kompas"), item("Harga Beras Naik Lagi di Seluruh Negeri - Detik"), item("Presiden Resmikan Bendungan Baru di Sumatra - Tempo"),
               item("Gempa Kecil Terasa di Pulau Jawa Pagi Ini - CNN")]
    topics = {"teknologi": [item("Chip Baru Samsung Dirilis untuk Pasar Asia - Tekno"), item("Google Rilis Android Versi Terbaru Hari Ini - Tekno")],
              "bola": [item("Persib Menang di Kandang Sendiri Tadi Malam - Bola"), item("Timnas Latihan Perdana di Jakarta Pekan Ini - Bola")]}
    with replaced(m, _on_topic=lambda title, topic: True):
        chosen = m._choose(general, topics)
    assert [c["title"] for c in chosen[:2]] == ["Harga Beras Naik Lagi di Seluruh Indonesia", "Presiden Resmikan Bendungan Baru di Sumatra"]
    assert len(chosen) == m.NEWS_TOTAL and [c["topic"] for c in chosen[2:4]] == ["teknologi", "bola"]


def test_off_topic_and_overlong_headlines_stay_out():
    with replaced(m, _on_topic=lambda title, topic: "Perhutani" not in title):
        chosen = m._choose([], {"teknologi": [item("Perhutani dan Polsek Perkuat Sinergi Pengamanan Hutan"), item("Kata " * 40), item("Chip Baru Samsung Dirilis untuk Pasar Asia")]})
    assert [c["title"] for c in chosen] == ["Chip Baru Samsung Dirilis untuk Pasar Asia"]


def test_a_wrong_topic_check_answer_is_understood():
    with replaced(local_llm, available=lambda *a: True, generate=lambda *a, **k: '{"jawaban": "tidak"}'):
        assert not m._on_topic("Perhutani", "teknologi")
    with replaced(local_llm, available=lambda *a: True, generate=lambda *a, **k: '{"jawaban": "ya"}'):
        assert m._on_topic("Chip", "teknologi")
    def broken(*a, **k):
        raise OSError("Ollama away")
    with replaced(local_llm, available=lambda *a: True, generate=broken):
        assert m._on_topic("Chip", "teknologi"), "unknown stays in"


# ── the whole report ──

@contextlib.contextmanager
def a_day(agenda_today=(), classes=(), tomorrow=(), alarm_today=False, battery=None, rain="", news=None, plugged=True):
    with tempfile.TemporaryDirectory() as folder:
        today = datetime.date.today()
        def upcoming(days):
            events_ = [(today, {"title": t, "time": at}) for t, at in agenda_today]
            if days:
                events_ += [(today + datetime.timedelta(days=1), {"title": t}) for t in tomorrow]
            return events_
        due = datetime.datetime.now().isoformat()
        with replaced(m, NEWS_FILE=Path(folder) / "news.json", TOPICS_FILE=Path(folder) / "topics.json"), replaced(web_agent, LAST_FILE=Path(folder) / "web.json"), \
                replaced(events, emit=lambda *a, **k: None), replaced(agenda, upcoming=upcoming), \
                replaced(jadwal_kuliah, briefing_line=lambda: "Hari ini kuliah Jaringan jam 08.00." if classes else "", on_date=lambda d, classes_only=False: list(classes)), \
                replaced(alarms, snapshot=lambda: [{"kind": "alarm", "due": due}] if alarm_today else [], list_timers=lambda: "Ada alarm jam 21.00."), \
                replaced(weather, briefing_line=lambda: rain), replaced(ai_skills, weather_data=lambda *a: {}), \
                replaced(hud_server, _latest={"weather": {"place": "Kota Bekasi bantar", "condition": "Berawan", "temp": "28°C"}}), \
                replaced(psutil, sensors_battery=lambda: type("B", (), {"percent": battery, "power_plugged": plugged})() if battery is not None else None), \
                replaced(local_llm, available=lambda *a: False, rewarm=lambda: None):
            if news is not None:
                m.storage.save_json(m.NEWS_FILE, {"day": today.isoformat(), "at": time.time(), "news": news})
            yield


NEWS = [{"title": "Harga Beras Naik", "said": "Harga beras naik.", "link": "https://news.example/1", "topic": ""},
        {"title": "Chip Baru", "said": "Ada chip baru.", "link": "https://news.example/2", "topic": "teknologi"}]


def test_the_report_tells_the_day_and_the_news():
    with a_day(agenda_today=[("Rapat tim", "09:00")], classes=[{}], tomorrow=["Ujian"], alarm_today=True, rain="Peluang hujan hari ini 80 persen.", news=NEWS):
        said = m.words(with_news=True)
        for part in ("Selamat", T, "Tanggal", "Rapat tim jam 09.00", "Hari ini kuliah Jaringan", "Besok ada Ujian", "Ada alarm", "Kota Bekasi", "28°C", "Peluang hujan", "Harga beras naik.", "Ada chip baru.", "teknologi"):
            assert part in said, part
        assert "bantar" not in said and said.count(T) == 1
        assert web_agent.open_web_source.__doc__ and web_agent._last()["sources"][1]["url"] == "https://news.example/2", "\"buka berita kedua\" opens it"


def test_without_a_greeting_when_already_greeted():
    with a_day(news=NEWS):
        assert not m.words(greet=False, with_news=False).startswith("Selamat")


def test_later_in_the_day_no_news_by_itself():
    class Afternoon(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 6, 15, 0)
    with a_day(news=NEWS), replaced(m.datetime, datetime=Afternoon):
        assert "Harga beras" not in m.words()


def test_morning_news_can_be_switched_off():
    class Morning(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 6, 8, 0)
    with a_day(news=NEWS), replaced(m.datetime, datetime=Morning):
        with replaced(config, MORNING_NEWS=True):
            assert "Harga beras" in m.words()
        with replaced(config, MORNING_NEWS=False):
            assert "Harga beras" not in m.words()


def test_no_network_is_said_and_the_day_is_still_told():
    def no_network(*a, **k):
        raise OSError("no network")
    with a_day(), replaced(ai_skills, _rss_items=no_network):
        said = m.words(with_news=True, wait=2)
        assert "belum bisa" in said and "Tanggal" in said


def test_nothing_about_the_battery_unless_it_matters():
    with a_day(battery=25, plugged=False):
        assert "25 persen" in m.words(with_news=False)
    with a_day(battery=25, plugged=True):
        assert "Baterai" not in m.words(with_news=False)
    with a_day(battery=80, plugged=False):
        assert "Baterai" not in m.words(with_news=False)


def test_news_is_kept_ready_until_it_gets_old():
    with a_day(), replaced(m, _fetch=lambda topic="": [item("Harga Beras Naik Lagi di Seluruh Negeri")]), replaced(m, _on_topic=lambda *a: True):
        assert m.prepare() and m._fresh_news()[0]["said"] == "Harga Beras Naik Lagi di Seluruh Negeri."
        data = m._saved_news()
        data["at"] = time.time() - m.STALE_SECONDS - 1
        m.storage.save_json(m.NEWS_FILE, data)
        assert not m._fresh_news()
        data.update(at=time.time(), day="2020-01-01")
        m.storage.save_json(m.NEWS_FILE, data)
        assert not m._fresh_news()


def test_a_report_never_waits_longer_than_it_said():
    release = threading.Event()

    def slow(topic=""):
        release.wait(5)
        return []
    finished = threading.Event()
    prepare = m.prepare

    def prepare_and_signal():
        try:
            return prepare()
        finally:
            finished.set()

    with a_day(), replaced(m, _fetch=slow, prepare=prepare_and_signal):
        started = time.time()
        try:
            said = m.words(with_news=True, wait=0.2)
            assert time.time() - started < 2 and "belum bisa" in said
        finally:
            release.set()
            # Keep the temporary news file and fetch mock until prepare() finishes.
            assert finished.wait(5), "news worker did not finish"


def test_more_about_a_news_item():
    asked = []
    with a_day(news=NEWS), replaced(web_agent, research_web=lambda q: asked.append(q) or "Baik."):
        assert m.news_details(2) == "Baik." and asked == ["Chip Baru"]
        assert "Hanya ada 2" in m.news_details(3)
    with a_day():
        assert "Belum ada" in m.news_details(1)


# ── topics ──

def test_topics_by_voice():
    with a_day():
        assert m.topics() == ["teknologi"]
        assert "masuk" in m.add_news_topic("Harga Emas") and m.topics() == ["teknologi", "harga emas"]
        assert "sudah ada" in m.add_news_topic("harga emas")
        assert "hapus" in m.remove_news_topic("teknologi") and m.topics() == ["harga emas"]
        assert "tidak ada" in m.remove_news_topic("bola")
        for name in ("a1", "b2", "c3", "d4"):
            m.add_news_topic(name)
        assert "Hapus satu" in m.add_news_topic("kelebihan") and len(m.topics()) == m.MAX_TOPICS
        assert "harga emas" in m.list_news_topics()


def test_a_topic_goes_to_its_section_or_to_a_search():
    asked = []

    def rss(url, params, limit):
        asked.append((url, params.get("q")))
        return []
    with replaced(ai_skills, _rss_items=rss):
        m._fetch("teknologi")
        m._fetch("harga emas")
        m._fetch()
    assert asked[0][0].endswith("/topic/TECHNOLOGY") and asked[1] == ("https://news.google.com/rss/search", "harga emas when:2d") and asked[2][0] == "https://news.google.com/rss"


# ── when it is told ──

def test_told_once_and_then_it_counts():
    with tempfile.TemporaryDirectory() as folder, replaced(core, BRIEFING_STATE=Path(folder) / "state.json"), replaced(ai_skills, morning_briefing=lambda greet=True: f"Laporan {greet}."):
        hour = datetime.datetime.now().hour
        if hour < 4:
            return                       # (not due before 04:00: nothing to test at this hour)
        assert core._todays_report(greet=False) == "Laporan False."
        assert core._todays_report() == "", "not twice"


def test_after_the_greeting_comes_the_report_in_the_morning():
    c = core.DigidawCore.__new__(core.DigidawCore)
    c._briefing_waiting, c.shutdown = False, threading.Event()
    told = []

    def announce(text, level="info", **k):
        told.append(text if isinstance(text, str) else "laporan")
        return True
    c.announce = announce

    def run(hour):
        told.clear()
        at = time.struct_time((2026, 11, 6, hour, 30, 0, 4, 310, 0))
        with replaced(core, _first_start_since_boot=lambda: True, _briefing_due=lambda: True), replaced(core.presence, _locked=lambda: False, is_away=lambda: False), replaced(time, localtime=lambda *a: at):
            c.greet_after_boot()
        return list(told)
    assert run(8)[1:] == ["laporan"]
    assert run(15)[1:] == [], "after noon only the greeting"
    assert run(23)[1:] == [], "in the middle of the night only the greeting"


def test_asking_for_it_counts_as_told():
    with tempfile.TemporaryDirectory() as folder, a_day(news=NEWS), replaced(core, BRIEFING_STATE=Path(folder) / "state.json"):
        said = ai_skills.daily_briefing()
        assert "Harga beras" in said and not core._briefing_due()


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
