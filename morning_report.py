"""
The morning report: the first meeting of the day, spoken like someone who looked at the day for you. "Selamat pagi, Tuan. Sabtu berawan, hari yang pas
untuk istirahat. Tanggal 7 November. ..." The day itself (agenda, alarms, weather) comes from the same sources as ever; the local brain writes
the opening line and turns news headlines into spoken sentences, so it needs no Gemini quota and goes on working without it.

Qwen writes after seeing examples, and a sentence is only used if it passes a check (6 Nov, what it wrote otherwise: "dua acara jadi bisa ngeliatnya"):
_opening_ok for the opening line, _keeps_news for a headline. Otherwise a plain wording is said: nothing here depends on it.
News is fetched ahead of time (start), so the report doesn't make anyone wait.
"""
import datetime
import random
import re
import threading
import time

import config
import diag
import local_llm
import storage

T = config.USER_TITLE
TOPICS_FILE = config.LOG_DIR / "news_topics.json"
NEWS_FILE = config.LOG_DIR / "morning_news.json"
DEFAULT_TOPICS = ["teknologi"]
MAX_TOPICS = 5
GENERAL_NEWS = 2                     # headlines of the day...
NEWS_TOTAL = 5                       # ...and with the topics at most this many: half a minute of speech is enough
TOPIC_NEWS = 3
NEWS_ASKED_WAIT = 10
NEWS_WAIT = 12                       # seconds the report waits for news that isn't there yet
STALE_SECONDS = 3 * 3600
MORNING = (4, 12)
TITLE_MAX = 130                      # longer "headlines" are whole paragraphs
CHECK_EVERY = 60
RETRY_AFTER = 300
# Google News' own sections are real news about the subject; a search for "teknologi" brought "BKN Dorong ASN Banggai Melayani dengan Hati dan Teknologi"
SECTIONS = {"teknologi": "TECHNOLOGY", "tekno": "TECHNOLOGY", "olahraga": "SPORTS", "bisnis": "BUSINESS", "ekonomi": "BUSINESS",
            "hiburan": "ENTERTAINMENT", "sains": "SCIENCE", "kesehatan": "HEALTH", "dunia": "WORLD", "internasional": "WORLD"}
SAY_TOPIC = ["Soal {t}: ", "Dari {t}: ", "Kabar {t}: "]
HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober", "November", "Desember"]
NOT_LATIN_RE = re.compile(r"[^\x00-ɏ‐-‧]")      # ("Baterainya 88 pers的": it happens)
BAD_RE = re.compile(r"[!*#\n\[\]{}<>]|\b(?:aku|saya) (?:ngerasa|merasa|inget|ingat|paham)\b")
SAME_MEANING = [("tidak", "nggak", "gak", "enggak", "belum", "tak"), ("gagal",), ("bukan",), ("jangan",), ("batal", "dibatalkan"), ("tewas", "meninggal"), ("hampir",)]

_lock = threading.Lock()
_started = False


# ───────────────────────────── topics ─────────────────────────────

def topics() -> list[str]:
    saved = storage.load_json(TOPICS_FILE, None)
    return [str(t) for t in saved if str(t).strip()][:MAX_TOPICS] if isinstance(saved, list) else list(DEFAULT_TOPICS)


def _save_topics(names: list[str]):
    storage.save_json(TOPICS_FILE, names, mode=storage.PRIVATE)


def add_news_topic(topic: str) -> str:
    """Add a topic to the news of the morning report ("tambah topik berita bola", "tambahkan topik berita harga emas"). topic: the subject."""
    topic = re.sub(r"\s+", " ", (topic or "").lower()).strip(" .,")
    names = topics()
    if not topic:
        return f"Topik apa, {T}?"
    if topic in names:
        return f"{topic.capitalize()} sudah ada di laporan pagi, {T}."
    if len(names) >= MAX_TOPICS:
        return f"Sudah ada {MAX_TOPICS} topik, {T}: {', '.join(names)}. Hapus satu dulu."
    _save_topics(names + [topic])
    return f"Oke, {topic} masuk laporan pagi mulai berikutnya, {T}."


def remove_news_topic(topic: str) -> str:
    """Remove a topic from the news of the morning report ("hapus topik berita bola"). topic: the subject."""
    topic = re.sub(r"\s+", " ", (topic or "").lower()).strip(" .,")
    names = topics()
    if topic not in names:
        return f"{topic.capitalize()} tidak ada di laporan pagi, {T}. Yang ada: {', '.join(names) or 'belum ada'}."
    _save_topics([n for n in names if n != topic])
    return f"Oke, {topic} saya hapus dari laporan pagi, {T}."


def list_news_topics() -> str:
    """The topics in the news of the morning report ("topik berita apa saja")."""
    names = topics()
    return f"Topik laporan pagi: berita umum, ditambah {', '.join(names)}, {T}." if names else f"Laporan pagi hanya berisi berita umum, {T}."


# ───────────────────────────── the news ─────────────────────────────

def _clean_title(title: str) -> str:
    title = re.sub(r"\s+[-–|]\s+[^-–|]{2,40}$", "", title.strip())     # " - detikNews"
    return re.sub(r"\s+", " ", title).strip()


def _fetch(topic: str = "") -> list[dict]:
    """Headlines, newest news first: the day's, a section of Google News, or a search for anything else."""
    import ai_skills
    place = {"hl": "id", "gl": "ID", "ceid": "ID:id"}
    if not topic:
        return ai_skills._rss_items("https://news.google.com/rss", place, limit=12)
    if topic in SECTIONS:
        return ai_skills._rss_items(f"https://news.google.com/rss/headlines/section/topic/{SECTIONS[topic]}", place, limit=12)
    items = ai_skills._rss_items("https://news.google.com/rss/search", {"q": f"{topic} when:2d", **place}, limit=12)
    return sorted(items, key=lambda i: i["date"] or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc), reverse=True)


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def _numbers(text: str) -> list[str]:
    return sorted(re.sub(r"[:,]", ".", n) for n in re.findall(r"\d+(?:[.,:]\d+)*", text))


def _keeps_news(title: str, said: str) -> bool:
    """The same headline in spoken form: every number, the same "no", most of its words, and nearly nothing else."""
    if not said or NOT_LATIN_RE.search(said) or BAD_RE.search(said) or _numbers(title) != _numbers(said) or not said.endswith((".", "?")):
        return False
    before, after = _words(title), _words(said)
    if not len(before) * 0.6 <= len(after) <= len(before) * 1.3 + 2:
        return False
    for alternatives in SAME_MEANING:
        if any(a in before for a in alternatives) != any(a in after for a in alternatives):
            return False
    long_before, long_after = [w for w in before if len(w) >= 4], [w for w in after if len(w) >= 4]
    kept = sum(any(w[:5] == a[:5] for a in long_after) for w in long_before)
    invented = sum(not any(w[:5] == a[:5] for a in long_before) for w in long_after)
    return kept >= len(long_before) * 0.6 and invented <= 3


NEWS_RULES = ("Ubah judul berita jadi kalimat lisan pendek bahasa Indonesia yang santai, satu kalimat, tanpa nama media, tanpa gaya judul sensasional. "
              "Jangan menambah fakta di luar judul. Angka dan nama tetap persis. Tulis kalimatnya saja, akhiri dengan titik.")
NEWS_EXAMPLES = [("Harga Beras Naik Lagi, Pemerintah Siapkan Operasi Pasar", "Harga beras naik lagi, dan pemerintah menyiapkan operasi pasar."),
                 ("Terungkap! Ini Alasan Timnas U-23 Gagal ke Final", "Ternyata ada alasan kenapa Timnas U-23 gagal ke final."),
                 ("BMKG: Hujan Lebat Berpotensi Guyur Jakarta 3 Hari ke Depan", "Kata BMKG, hujan lebat bisa mengguyur Jakarta 3 hari ke depan."),
                 ("Apple Rilis iOS 26.2, Apa Saja yang Baru?", "Apple merilis iOS 26.2 dengan beberapa hal baru."),
                 ("Rupiah Menguat ke 15.800 per Dolar AS Pagi Ini", "Rupiah menguat ke 15.800 per dolar AS pagi ini."),
                 ("Kereta Cepat Tambah 4 Jadwal Baru Mulai Desember", "Kereta cepat menambah 4 jadwal baru mulai Desember.")]


def _plain_headline(title: str) -> str:
    return re.sub(r"[!?]+$", "", title.replace(": ", ", ")).rstrip(".") + "."


def _use_local_llm() -> bool:
    """Use Qwen only when enabled, reachable, and NOT intentionally unloaded from VRAM (e.g. overnight sleep / fullscreen game)."""
    return config.BRAIN_MODE != "gemini" and not local_llm.vram_released() and local_llm.available()


def _spoken(title: str) -> str:
    """A headline as a spoken sentence; the headline itself if Qwen is away or wrote something else."""
    if _use_local_llm():
        try:
            said = local_llm.generate(NEWS_RULES, title, history=random.sample(NEWS_EXAMPLES, 4), max_tokens=len(title) // 2 + 15, temperature=0.4, stop=["\n"]).strip()
            if _keeps_news(title, said):
                return said
            print(f"[laporan] kalimat berita ditolak: {said[:100]}")
        except Exception as e:
            diag.warn_once("report.news", "otak lokal tidak bisa menulis berita", e)
    return _plain_headline(title)


TOPIC_SCHEMA = {"type": "object", "required": ["jawaban"], "properties": {"jawaban": {"type": "string", "enum": ["ya", "tidak"]}}}
TOPIC_EXAMPLES = [("Topik: teknologi\nJudul: Samsung Rilis Chip Memori Baru untuk AI", '{"jawaban": "ya"}'), ("Topik: teknologi\nJudul: Polisi Tangkap Dua Pencuri Kayu di Hutan Lindung", '{"jawaban": "tidak"}'),
                  ("Topik: olahraga\nJudul: Persib Menang 2-0 di Kandang", '{"jawaban": "ya"}'), ("Topik: olahraga\nJudul: Harga Cabai Naik Jelang Akhir Tahun", '{"jawaban": "tidak"}')]


def _on_topic(title: str, topic: str) -> bool:
    """Really about it? Google's technology section brought "Perhutani Mojokerto dan Polsek Mantup Perkuat Sinergi". Unknown stays in: a missing answer is no reason to lose news."""
    if not _use_local_llm():
        return True
    try:
        answer = local_llm.generate("Jawab apakah judul berita ini benar-benar tentang topik itu.", f"Topik: {topic}\nJudul: {title}", schema=TOPIC_SCHEMA, history=TOPIC_EXAMPLES, max_tokens=12, temperature=0)
        return '"tidak"' not in answer
    except Exception as e:
        diag.warn_once("report.topic", "otak lokal tidak bisa memeriksa topik berita", e)
        return True


# Adverts for online gambling written as phone reviews: in the technology news of every report on 12-14 Nov ("HP baru diuji untuk akses
# Mahjong Ways dan Starlight Princess", "Spin Turbo Mahjong Ways 2 terasa lebih cepat", "mode perlindungan baterai saat membuka Gates of Olympus")
GAMBLING_RE = re.compile(r"mahjong (?:ways|wins)|gates of (?:olympus|gatot ?kaca)|starlight princess|sweet bonanza|wild bandito|pragmatic play|pg ?soft|"
                         r"wild bounty(?: showdown)?|wild west gold|lucky neko|koi gate|fortune (?:tiger|ox|rabbit|dragon|mouse)|sugar rush|aztec gems|"
                         r"treasures? of aztec|dragon hatch|caishen wins|ganesha (?:gold|fortune)|candy (?:burst|bonanza)|bonanza gold|zeus (?:vs|x) hades|"
                         r"spaceman|slot88|\bhabanero\b|\bjoker ?123\b|"
                         r"\bslot (?:gacor|online|maxwin|demo)|\bgacor\b|\bmaxwin\b|\bscatter\b|\brtp\b|spin turbo|\btogel\b|"
                         r"judi (?:online|slot)|\bjudol\b|\bkasino\b|\bcasino\b", re.IGNORECASE)


_TECH_TOPIC_RE = re.compile(
    r"\b(?:ai|kecerdasan buatan|google|apple|iphone|ipad|macbook|android|samsung|xiaomi|huawei|oppo|vivo|"
    r"nvidia|amd|intel|qualcomm|snapdragon|microsoft|openai|anthropic|gemini|claude|chatgpt|meta|tesla|spacex|"
    r"chip|chipset|prosesor|smartphone|ponsel|laptop|gpu|cpu|linux|windows|macos|ios|software|perangkat lunak|"
    r"aplikasi|gadget|robot|satelit|5g|6g|siber|cyber|komputasi|kuantum|quantum|semikonduktor|cloud|server|fitur)\b",
    re.IGNORECASE,
)


def _choose(general: list[dict], by_topic: dict[str, list[dict]], total: int = NEWS_TOTAL) -> list[dict]:
    """A few of the day's, then one for each topic and more if there's room; never the same story twice."""
    chosen: list[dict] = []
    seen: list[set] = []

    def take(item: dict, topic: str) -> bool:
        title = _clean_title(item["title"])
        words = {w for w in _words(title) if len(w) >= 4}
        if not 20 <= len(title) <= TITLE_MAX or any(len(words & old) * 2 >= max(1, min(len(words), len(old))) for old in seen):
            return False
        if GAMBLING_RE.search(title):
            print(f"[laporan] iklan judi, dilewati: {title[:70]}")
            return False
        if topic:
            title_low = title.lower()
            topic_words = [w for w in re.findall(r"\w+", topic.lower()) if len(w) >= 3 and w not in ("tentang", "soal", "berita", "kabar", "hari", "ini", "terbaru")]
            direct_match = any(w in title_low for w in topic_words) if topic_words else False
            if not direct_match and topic.lower().strip() in ("teknologi", "tech", "ai", "sains dan teknologi"):
                direct_match = bool(_TECH_TOPIC_RE.search(title))
            if not direct_match and not _on_topic(title, topic):
                print(f"[laporan] bukan {topic}: {title[:70]}")
                return False
        seen.append(words)
        chosen.append({"title": title, "link": item.get("link", ""), "topic": topic})
        return True
    for item in general:
        if len(chosen) >= GENERAL_NEWS:
            break
        take(item, "")
    room = total - len(chosen)
    for round_number in range(room):
        for topic, items in by_topic.items():
            if len(chosen) >= total:
                break
            if sum(c["topic"] == topic for c in chosen) <= round_number:
                while items and not take(items.pop(0), topic):
                    pass
    return chosen


def prepare(force: bool = False) -> bool:
    """Fetch today's news and write them as speech, ahead of time. True when they are there."""
    if not force and _fresh_news():
        return True
    if not _lock.acquire(blocking=False):
        return False                     # (being done right now)
    try:
        by_topic = {}
        try:
            general = _fetch()
        except Exception as e:
            print(f"[laporan] berita tidak bisa diambil: {type(e).__name__}")
            return False
        for topic in topics():
            try:
                by_topic[topic] = _fetch(topic)
            except Exception as e:
                print(f"[laporan] topik {topic}: {type(e).__name__}")
        news = _choose(general, by_topic)
        for item in news:
            item["said"] = _spoken(item["title"])
        if _use_local_llm():
            local_llm.rewarm()
        storage.save_json(NEWS_FILE, {"day": datetime.date.today().isoformat(), "at": time.time(), "news": news}, mode=storage.PRIVATE)
        print(f"[laporan] {len(news)} berita siap")
        return bool(news)
    finally:
        _lock.release()


def _saved_news() -> dict:
    data = storage.load_json(NEWS_FILE, {})
    return data if isinstance(data, dict) else {}


def _today_saved_news() -> list[dict]:
    data = _saved_news()
    return data.get("news", []) if data.get("day") == datetime.date.today().isoformat() else []


def _fresh_news() -> list[dict]:
    data = _saved_news()
    return data.get("news", []) if data.get("day") == datetime.date.today().isoformat() and time.time() - data.get("at", 0) < STALE_SECONDS else []


def _news_part(wait: float) -> tuple[str, list[dict]]:
    news = _fresh_news()
    if not news and wait:
        if _lock.locked():
            if _lock.acquire(timeout=wait):
                _lock.release()
        else:
            worker = threading.Thread(target=prepare, daemon=True, name="news")
            worker.start()
            worker.join(wait)
        news = _fresh_news()
    if not news:
        news = _today_saved_news()
    if not news:
        return "Beritanya belum bisa saya ambil.", []
    said, last_topic = ["Kabar hari ini."], None
    for item in news:
        lead = random.choice(SAY_TOPIC).format(t=item["topic"]) if item["topic"] and item["topic"] != last_topic else ""
        said.append(lead + item["said"])
        last_topic = item["topic"]
    return " ".join(said), news


# ───────────────────────────── the day ─────────────────────────────

OPENING_RULES = ("Kamu Digidaw, asisten pribadi yang akrab dengan majikannya. Tulis SATU kalimat pembuka laporan pagi, paling banyak 12 kata, dari fakta pengguna. "
                 "Santai, hangat, sopan, bahasa lisan sehari-hari. Boleh sedikit berkomentar. Jangan menambah fakta dan jangan menyebut angka. Tanpa tanda seru. Tulis kalimatnya saja.")
OPENING_EXAMPLES = [("Senin, cerah, agenda 3 acara", f"Senin yang cerah, {T}, dan agendanya lumayan padat."), ("Sabtu, hujan, tidak ada agenda", f"Sabtu hujan tanpa agenda, {T}, enak buat santai."),
                    ("Rabu, berawan, agenda 1 acara", f"Rabu agak mendung, {T}, tapi agendanya cuma satu."), ("Jumat, cerah, tidak ada agenda", f"Jumat cerah dan kosong, {T}, hari yang enak."),
                    ("Kamis, hujan, agenda 2 acara", f"Hujan lagi, {T}, jangan sampai terlambat ke agenda hari ini."), ("Minggu, berawan, tidak ada agenda", f"Minggu yang tenang, {T}, tidak ada yang mengejar."),
                    ("Selasa, cerah, agenda 4 acara", f"Hari yang sibuk, {T}, untung cuacanya bagus.")]
# what an opening line may be made of, with the words of the facts themselves: an odd word is how a wrong sentence showed itself
OPENING_WORDS = set("""yang dan tapi dengan untuk hari ini agendanya agenda acara acaranya cuma saja satu dua tiga empat lima enam lumayan cukup padat sibuk banyak penuh kosong tanpa tidak ada
    tenang santai enak pas istirahat nyaman lagi agak sedikit bagus indah cerah cuacanya cuaca mendung berawan hujan turun ringan gerimis deras sedang lebat sejuk untung jangan sampai terlambat
    mengejar pagi buat semoga lancar semangat selamat kerja bersantai mulai dulu sambil juga masih tetap harinya terasa waktu luang bisa kita harus diatur dijalani jalani dilalui dihadiri
    baik semua berjalan tugas teratur cocok""".split())
NUMBER_WORDS = {"satu": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5, "enam": 6}
OPENING_EMPTY = {"kosong", "tanpa"}                        # only true of a day with nothing planned...
OPENING_CALM = {"tenang", "santai", "istirahat", "bersantai"}   # ...of one with nearly nothing...
OPENING_BUSY = {"padat", "sibuk", "banyak", "penuh"}       # ...and of a full one
WET_WORDS = {"hujan", "gerimis", "deras", "lebat"}
GREY_WORDS = {"mendung", "berawan", "sejuk"}
SUNNY_WORDS = {"cerah", "indah", "bagus"}


def _opening_ok(line: str, day: str, condition: str, count: int) -> bool:
    words = _words(line)
    if not 4 <= len(words) <= 15 or NOT_LATIN_RE.search(line) or BAD_RE.search(line) or re.search(r"\d", line):
        return False
    known = OPENING_WORDS | {w.lower() for w in HARI} | set(_words(condition))
    if any(w not in known for w in words):
        return False
    said, sky = set(words), set(_words(condition))
    if not said & ({day.lower(), "hari"} | sky) or any(d.lower() in said for d in HARI if d != day):
        return False
    text = " ".join(words)
    if (said & OPENING_EMPTY or "tidak ada" in text) and count:
        return False
    if said & OPENING_CALM and count > 1:
        return False
    if said & OPENING_BUSY and count < 3 and "tidak banyak" not in text:
        return False
    if any(word in said and number != count for word, number in NUMBER_WORDS.items()) or "cuma" in said and count != 1:
        return False
    wet, grey = bool(sky & WET_WORDS), bool(sky & (GREY_WORDS | WET_WORDS))
    return not (said & WET_WORDS and not wet or said & GREY_WORDS and not grey or said & SUNNY_WORDS and not sky & SUNNY_WORDS)


def _opening_plain(day: str, condition: str, count: int) -> str:
    start = f"{day} {condition}" if condition else day
    if not count:
        return random.choice([f"{start}, agendanya kosong.", f"{start}, tidak ada agenda hari ini."])
    return random.choice([f"{start}, agendanya lumayan padat.", f"{start}, dan agendanya cukup banyak."] if count >= 3 else
                         [f"{start}, agendanya tidak banyak.", f"{start}, ada sedikit agenda hari ini."])


def _opening(day: str, condition: str, count: int) -> str:
    """One line about the day, written by Qwen when it writes something that holds."""
    if _use_local_llm():
        facts = ", ".join(x for x in (day, condition, f"agenda {count} acara" if count else "tidak ada agenda") if x)
        for _ in range(3):
            try:
                line = local_llm.generate(OPENING_RULES, facts, history=random.sample(OPENING_EXAMPLES, 4), max_tokens=40, temperature=0.9, stop=["\n"])
            except Exception as e:
                diag.warn_once("report.opening", "otak lokal tidak bisa menulis pembuka", e)
                break
            line = re.sub(rf",?\s*\b{re.escape(T)}\b,?", ",", line).strip(" ,")
            line = re.sub(r"\bnggak\b", "tidak", re.sub(r"\baja\b", "saja", line))
            line = re.sub(r"\s*,\s*(?=[,.]|$)", "", line)
            line = re.sub(r"\s*,\s*", ", ", line)
            if _opening_ok(line, day, condition, count):
                return line[:1].upper() + line[1:]
            print(f"[laporan] pembuka ditolak: {line[:80]}")
    return _opening_plain(day, condition, count)


def _weather() -> dict:
    import ai_skills
    weather = None
    try:
        import hud_server
        weather = hud_server._latest.get("weather") or None      # already fetched for the HUD
    except Exception:
        pass
    return weather or ai_skills.weather_data() or {}


def _spoken_list(events_today: list[str]) -> str:
    return events_today[0] if len(events_today) == 1 else ", ".join(events_today[:-1]) + ", lalu " + events_today[-1]


def _agenda_part() -> tuple[list[str], int]:
    """(sentences, how many things are planned today)."""
    import agenda
    import alarms
    import jadwal_kuliah
    today_date = datetime.date.today()
    parts = []
    today = [(e["title"] + (f" jam {e['time'].replace(':', '.')}" if e.get("time") else "")) for _, e in agenda.upcoming(0)[:4]]
    if today:
        parts.append(f"Hari ini ada {_spoken_list(today)}.")
    classes = jadwal_kuliah.briefing_line()
    if classes:
        parts.append(classes)
    count = len(today) + len(jadwal_kuliah.on_date(today_date, classes_only=True))
    tomorrow = [e["title"] for d, e in agenda.upcoming(1) if (d - today_date).days == 1][:3]
    if tomorrow:
        parts.append(f"Besok ada {_spoken_list(tomorrow)}.")
    if [i for i in alarms.snapshot() if i["kind"] in ("alarm", "reminder") and i["due"][:10] == today_date.isoformat()]:
        parts.append(alarms.list_timers())
    try:
        import obsidian_notes
        obs_line = obsidian_notes.morning_tasks_line()
        if obs_line:
            parts.append(obs_line)
    except Exception:
        pass
    return parts, count


def words(greet: bool = True, with_news: bool | None = None, wait: float = NEWS_WAIT) -> str:
    """The whole report, as it will be said. with_news: None = in the morning, if switched on."""
    import ai_skills
    import psutil
    import weather as weather_module
    now = datetime.datetime.now()
    day = HARI[now.weekday()]
    if with_news is None:
        with_news = getattr(config, "MORNING_NEWS", True) and MORNING[0] <= now.hour < MORNING[1]
    agenda_parts, count = _agenda_part()
    weather = _weather()
    condition = (weather.get("condition") or "").lower()
    parts = [f"{ai_skills.greeting()}, {T}."] if greet else []
    parts += [_opening(day, re.sub(r"\s+di sekitar$", "", condition), count), f"Tanggal {now.day} {BULAN[now.month - 1]}.", *agenda_parts]
    if weather:
        place = " ".join(weather["place"].split()[:2])         # "Kota Bekasi bantar" -> "Kota Bekasi"
        parts.append(random.choice([
            f"Di {place} sekarang {condition}, {weather['temp']}.",
            f"Cuaca {place} saat ini {condition}, sekitar {weather['temp']}.",
        ]))
    try:
        rain = weather_module.briefing_line()
        if rain:
            parts.append(rain)
    except Exception as e:
        diag.warn_once("report.rain", "prakiraan hujan untuk laporan tidak bisa diambil", e)
    battery = psutil.sensors_battery()
    if battery and not battery.power_plugged and battery.percent < 30:
        parts.append(f"Baterainya tinggal {battery.percent:.0f} persen, sebaiknya segera dicas.")
    if with_news:
        said, news = _news_part(wait)
        parts.append(said)
        if news:
            _keep_sources(said, news)
            parts.append(random.choice(["Kalau ada yang menarik, bilang saja berita yang mana.", "Mau tahu lebih jauh, sebut saja beritanya.", "Itu dulu. Kalau mau lengkapnya, tinggal sebut beritanya."]))
    return " ".join(parts)


def _keep_sources(said: str, news: list[dict]):
    """So "buka berita kedua" and "buka sumbernya" work after the report."""
    import web_agent
    web_agent._keep("laporan pagi", said, "", [{"title": n["title"], "url": n["link"]} for n in news if n.get("link")], kind="news")


def latest_news(topic: str = "") -> str:
    """The news now, read out, without an AI ("berita hari ini", "carikan berita terbaru", "berita tentang harga emas", "berita di Lampung hari ini"). topic: what about; empty for the day's news."""
    topic = re.sub(r"\s+", " ", (topic or "").lower()).strip(" .,")
    # the asking words around the topic aren't the topic ("berita Indonesia Munculkan" was read out as "Soal indonesia munculkan", 18 Nov)
    topic = re.sub(r"^(?:(?:tolong|coba|dong)\s+)+|(?:\s+(?:munculkan|tampilkan|tunjukkan|bacakan|bacain|sebutkan|kasih tahu|kasih tau|dong|ya|"
                   r"saja|aja|tolong))+$", "", topic).strip(" .,")
    if topic in ("berita", "news", "kabar"):
        topic = ""
    if topic:
        try:
            fetched = _fetch(topic)
            news = _choose([], {topic: list(fetched)}, total=TOPIC_NEWS)
            if not news and fetched:
                for it in fetched:
                    t = _clean_title(it["title"])
                    if 20 <= len(t) <= TITLE_MAX:
                        news.append({"title": t, "link": it.get("link", ""), "topic": topic})
                        if len(news) >= TOPIC_NEWS:
                            break
        except Exception as e:
            print(f"[laporan] topik {topic}: {type(e).__name__}")
            return f"Beritanya belum bisa saya ambil, {T}."
        if not news:
            return f"Belum ada berita baru tentang {topic}, {T}."
        for item in news:
            item["said"] = _spoken(item["title"])
        if _use_local_llm():
            local_llm.rewarm()
        said = f"Soal {topic}. " + " ".join(item["said"] for item in news)
        storage.save_json(NEWS_FILE, {**_saved_news(), "news": news} if _fresh_news() else {"day": datetime.date.today().isoformat(), "at": 0, "news": news}, mode=storage.PRIVATE)
        _keep_sources(said, news)
        return said
    said, news = _news_part(NEWS_ASKED_WAIT)
    if news:
        _keep_sources(said, news)
    return said


def news_details(number: int = 1) -> str:
    """Find out more about a news item of the morning report: reads several pages and says the result ("ceritakan berita kedua", "rincian berita pertama").
    number: which one, from 1."""
    import web_agent
    news = _saved_news().get("news") or []
    number = int(number or 1)
    if not news:
        return f"Belum ada berita di laporan hari ini, {T}."
    if not 1 <= number <= len(news):
        return f"Hanya ada {len(news)} berita, {T}."
    return web_agent.research_web(news[number - 1]["title"])


def _due_soon() -> bool:
    import core
    now = datetime.datetime.now()
    return getattr(config, "MORNING_NEWS", True) and MORNING[0] <= now.hour < MORNING[1] and core._briefing_due() and not _fresh_news()


def start():
    """The news is ready before anyone asks: from 04:00 until the report is told, at most 3 hours old."""
    global _started
    if _started:
        return
    _started = True
    next_try_after = 0.0

    def _tick():
        nonlocal next_try_after
        if time.monotonic() < next_try_after:
            return
        try:
            if _due_soon() and not prepare():
                next_try_after = time.monotonic() + RETRY_AFTER
        except Exception as e:
            diag.warn_once("report.prepare", "berita laporan pagi tidak bisa disiapkan", e)

    import scheduler
    scheduler.every("morning-news", CHECK_EVERY, _tick, initial_delay=2.0, async_io=True)


AI_TOOLS = [latest_news, add_news_topic, remove_news_topic, list_news_topics, news_details]
