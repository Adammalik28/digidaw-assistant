"""
Skills powered by Gemini vision or live internet data:
screen analysis, web search, news headlines, weather data for the HUD, daily briefing.
"""
import io
import re
import html
import datetime
import time
import urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor

import requests

import config
import llm

T = config.USER_TITLE
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/140.0 Safari/537.36",
    "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
}


def _strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


# ─────────────────────────────── vision ───────────────────────────────

def _capture_screen(max_side: int = 1600) -> bytes:
    import oscompat
    image = oscompat.grab_screen()
    image.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    image.convert("RGB").save(buf, "JPEG", quality=80)
    return buf.getvalue()


def analyze_screen(question: str = "Apa yang ada di layar saya?") -> str:
    """Look at the user's screen and answer a question about it: describe what's visible, read
    text or error messages, explain code, translate on-screen text, summarize an article, etc."""
    import brain
    from google.genai import types
    image = _capture_screen()
    prompt = (f"Ini tangkapan layar komputer user saat ini. Pertanyaan user: {question}\n"
              "Jawab akurat berdasarkan isi gambar, ringkas (maksimal 4 kalimat), dalam bahasa yang "
              "dipakai user, tanpa markdown. Abaikan jendela DIGIDAW sendiri kecuali ditanya.")
    return brain.stream_gemini([types.Part.from_bytes(data=image, mime_type="image/jpeg"), prompt], max_tokens=700)


def debug_screen(question: str = "") -> str:
    """Analyze the user's screen or active terminal/window to detect and explain programming errors,
    compiler bugs, traceback exceptions, or system faults, and provide exact actionable fixes or terminal commands."""
    import brain
    from google.genai import types
    image = _capture_screen()
    q = question.strip() if question else "Cari dan analisis error atau masalah yang tampak di layar ini."
    prompt = (
        "Ini tangkapan layar komputer pengguna. Pengguna meminta bantuan debugging atau analisis error.\n"
        f"Pertanyaan pengguna: {q}\n"
        "Instruksi Khusus Debugging:\n"
        "1. Periksa area terminal, konsol browser, atau editor kode untuk menemukan pesan error, exception traceback, atau status kegagalan.\n"
        "2. Jelaskan dalam 1-2 kalimat ringkas dan jelas apa akar masalahnya dalam Bahasa Indonesia.\n"
        "3. Berikan solusi konkret: baris kode perbaikan atau perintah terminal yang harus dijalankan.\n"
        "Format: langsung padat to the point, tanpa basa-basi salam berulang, tanpa markdown tebal/bintang berlebihan agar enak didengar oleh TTS."
    )
    return brain.stream_gemini([types.Part.from_bytes(data=image, mime_type="image/jpeg"), prompt], max_tokens=700)


AGENDA_SCREEN_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "events": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "title": {"type": "STRING"},
                    "date": {"type": "STRING"},
                    "time": {"type": "STRING"},
                },
                "required": ["title", "date"],
            },
        },
        "note": {"type": "STRING"},
    },
    "required": ["events"],
}


def capture_agenda_from_screen(hint: str = "") -> str:
    """Read schedules, deadlines, meetings, or assignments visible on the user's screen (chat, LMS, poster, email,
    calendar) and save them directly into Digidaw's agenda ('masukkan jadwal di layar ke agenda', 'catat deadline di layar')."""
    import json
    from google.genai import types
    import agenda
    import system_control as sc

    image = _capture_screen()
    now = datetime.datetime.now()
    today_label = f"{sc.HARI[now.weekday()]}, {now:%Y-%m-%d} (jam {now:%H:%M})"
    extra = f"\nPetunjuk pengguna: {hint.strip()}" if hint and hint.strip() else ""
    prompt = (
        f"Hari ini adalah {today_label}.{extra}\n"
        "Baca tangkapan layar ini dan ekstrak semua acara, rapat, jadwal kuliah/kegiatan, ujian, atau tenggat tugas (deadline) "
        "yang tampak jelas di layar (abaikan jam sistem di pojok layar atau jendela DIGIDAW sendiri).\n"
        "Aturan output JSON:\n"
        "- `title`: nama singkat & jelas dalam Bahasa Indonesia (mis. 'Pengumpulan Tugas Basis Data', 'Rapat Kelompok').\n"
        "- `date`: wajib format 'YYYY-MM-DD' (ubah kata relatif seperti 'besok', 'Jumat ini', '30 Nov' menjadi tanggal pasti berdasarkan hari ini).\n"
        "- `time`: format 24 jam 'HH:MM' bila jamnya tertulis di layar, atau string kosong '' bila tidak ada jam.\n"
        "- Jika tidak ada jadwal/deadline sama sekali di layar, kembalikan `events: []` dan jelaskan singkat di `note`."
    )
    raw = llm.generate(
        [types.Part.from_bytes(data=image, mime_type="image/jpeg"), prompt],
        max_tokens=600,
        temperature=0.1,
        response_schema=AGENDA_SCREEN_SCHEMA,
    )
    try:
        parsed = json.loads(raw or "{}")
    except ValueError:
        parsed = {}
    items = parsed.get("events") or []
    if not items:
        return f"Saya belum menemukan jadwal atau tanggal tenggat yang jelas di layar saat ini, {T}."

    added, existing, skipped = [], [], 0
    for item in items[:6]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        date_str = str(item.get("date") or "").strip()
        time_str = str(item.get("time") or "").strip()
        if not title or not date_str:
            continue
        res = agenda.add_event(title=title, date=date_str, time=time_str)
        if "saya catat" in res:
            at_part = f" jam {time_str.replace(':', '.')}" if time_str else ""
            added.append(f"{title} ({date_str}{at_part})")
        elif "sudah ada di agenda" in res:
            existing.append(title)
        else:
            skipped += 1

    if added:
        dup = f" ({len(existing)} lainnya sudah ada di agenda.)" if existing else ""
        return f"Siap, {T}. Saya mencatat {len(added)} jadwal dari layar ke agenda: {'; '.join(added)}.{dup}"
    if existing:
        return f"Jadwal di layar sudah tercatat di agenda, {T}: {', '.join(existing)}."
    return f"Jadwal di layar sudah lewat atau tanggalnya belum jelas, sehingga belum saya masukkan ke agenda, {T}."


# ───────────────────────────── web & news ─────────────────────────────

WIKI_HEADERS = {"User-Agent": "DigidawDesktopAssistant/1.0 (personal assistant; local use)"}
STOPWORDS = {"yang", "dan", "di", "ke", "dari", "untuk", "hari", "ini", "itu", "apa", "siapa", "berapa",
             "kapan", "dimana", "bagaimana", "sekarang", "terbaru", "the", "what", "who", "how", "is", "of"}


_BAD_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BARE_AMP_RE = re.compile(r"&(?!(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]{1,15});)")


def _parse_rss_xml(raw: bytes):
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        cleaned = _BARE_AMP_RE.sub("&amp;", _BAD_XML_CHARS_RE.sub("", raw.decode("utf-8", errors="replace")))
        return ET.fromstring(cleaned.encode("utf-8"))


def _rss_items(url: str, params: dict, limit: int) -> list[dict]:
    r = requests.get(url, params=params, headers=HEADERS, timeout=10)
    items = []
    for item in _parse_rss_xml(r.content).iter("item"):
        try:
            date = parsedate_to_datetime(item.findtext("pubDate"))
        except (TypeError, ValueError):
            date = None
        items.append({"title": _strip_html(item.findtext("title")), "date": date, "link": item.findtext("link") or ""})
        if len(items) >= limit:
            break
    return items


def _news_search(query: str, days: int = 7) -> list[str]:
    items = _rss_items("https://news.google.com/rss/search",
                       {"q": f"{query} when:{days}d", "hl": "id", "gl": "ID", "ceid": "ID:id"}, limit=8)
    items.sort(key=lambda i: i["date"] or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc), reverse=True)
    return [f"[{i['date']:%d-%m-%Y}] {i['title']}" if i["date"] else i["title"] for i in items]


def _wikipedia(query: str) -> str:
    api = "https://id.wikipedia.org/w/api.php"
    hits = requests.get(api, params={"action": "query", "list": "search", "srsearch": query, "format": "json",
                                     "srlimit": 1, "utf8": 1}, headers=WIKI_HEADERS, timeout=8).json()
    results = hits.get("query", {}).get("search", [])
    if not results:
        return ""
    title = results[0]["title"]
    pages = requests.get(api, params={"action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1,
                                      "titles": title, "format": "json", "exchars": 700},
                         headers=WIKI_HEADERS, timeout=8).json()["query"]["pages"]
    extract = next(iter(pages.values())).get("extract", "")
    return f"{title}: {extract}" if extract else ""


def _bing(query: str) -> list[str]:
    """Bing sometimes answers automated requests with unrelated pages, so keep only results
    that actually mention the query's key words."""
    r = requests.get("https://www.bing.com/search", params={"q": query, "setlang": "id", "cc": "ID"},
                     headers=HEADERS, timeout=10)
    keywords = [w for w in re.findall(r"\w+", query.lower()) if len(w) >= 4 and w not in STOPWORDS]
    results = []
    for block in re.findall(r'<li class="b_algo"(.*?)</li>', r.text, re.S):
        title = re.search(r"<h2[^>]*>(.*?)</h2>", block, re.S)
        snippet = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        text = f"{_strip_html(title.group(1)) if title else ''} — {_strip_html(snippet.group(1)) if snippet else ''}"
        hits = sum(1 for k in keywords if k in text.lower())
        if keywords and hits >= max(1, len(keywords) // 2):
            results.append(text)
    return results[:5]


def web_search(query: str) -> str:
    """Search the internet for up-to-date information: news, prices (emas, kurs, crypto, BBM), scores,
    schedules, public figures, facts after your knowledge cutoff, or anything the user wants
    'dicari/dicek'. Returns dated news headlines, a Wikipedia summary and web snippets; answer
    the user from them (prefer the newest dated information)."""
    return _search(query, 12)


def quick_search(query: str) -> str:
    """The same in about 2.5 s, with whatever has arrived by then (one source can take 5 s: it held up everything)."""
    return _search(query, 2.5)


SEARCH_ENOUGH_SECONDS = 4


def _search(query: str, patience: float) -> str:
    pool = ThreadPoolExecutor(max_workers=3)
    futures = {name: pool.submit(fn, query) for name, fn in
               (("news", _news_search), ("wiki", _wikipedia), ("web", _bing))}
    pool.shutdown(wait=False)
    deadline = time.time() + patience
    enough_at = time.time() + SEARCH_ENOUGH_SECONDS
    while time.time() < deadline and not all(f.done() for f in futures.values()):
        if time.time() >= enough_at and any(f.done() and not f.exception() and f.result() for f in futures.values()):
            break                          # one slow source doesn't hold an answer that's already there (web_search: 13 s at the median)
        time.sleep(0.05)
    results = {}
    for name, future in futures.items():
        try:
            results[name] = future.result(timeout=0) if future.done() else None
        except Exception:
            results[name] = None

    sections = [f"Hasil pencarian untuk '{query}' (hari ini {datetime.date.today():%d-%m-%Y}):"]
    if results["news"]:
        sections.append("Berita terbaru (Google News):\n" + "\n".join(f"- {n}" for n in results["news"]))
    if results["wiki"]:
        sections.append("Wikipedia: " + results["wiki"])
    if results["web"]:
        sections.append("Web:\n" + "\n".join(f"- {w}" for w in results["web"]))
    if len(sections) == 1:
        return f"Pencarian untuk '{query}' tidak menemukan hasil atau internet sedang bermasalah."
    return "\n\n".join(sections)


def get_news(topic: str = "") -> str:
    """Latest news headlines in Indonesia, optionally about a topic (e.g. 'teknologi', 'bola')."""
    if topic:
        titles = _news_search(topic, days=3)[:6]
    else:
        titles = [i["title"] for i in _rss_items("https://news.google.com/rss",
                                                 {"hl": "id", "gl": "ID", "ceid": "ID:id"}, limit=6)]
    if not titles:
        return f"Belum ada berita{' tentang ' + topic if topic else ''}, {T}."
    return f"Berita terkini{' tentang ' + topic if topic else ''}: " + " | ".join(titles)


def weather_data(city: str = "") -> dict:
    """Structured weather for the HUD. Like get_weather, an unknown long name ("Kota Bekasi bantar gebang") is
    shortened word by word, then the connection's own location is used."""
    import system_control as sc
    try:
        import weather
        now = weather.now_here(city) if (city or config.DEFAULT_CITY) else None      # (one source with "cuaca sekarang" and the rain watch)
    except Exception:
        now = None
    if now:
        return {key: now[key] for key in ("place", "temp", "condition", "humidity", "wind")}
    words = (city or config.DEFAULT_CITY or "").split()
    for place in dict.fromkeys([" ".join(words[:n]) for n in range(len(words), 0, -1)] + [""]):
        try:
            text = requests.get(f"https://wttr.in/{urllib.parse.quote(place)}?format=%l|%t|%C|%h|%w&lang=id",
                                timeout=8).text.strip()
        except Exception:
            return {}
        parts = text.split("|")
        if len(parts) != 5 or re.search(r"unknown location|not found|sorry", text, re.IGNORECASE):
            continue
        name, temp, cond, hum, wind = parts
        cond = sc.WEATHER_ID.get(cond.strip().lower(), cond.strip())
        return {"place": name.split(",")[0].strip(), "temp": temp.replace("+", "").strip(), "condition": cond,
                "humidity": hum.strip(), "wind": re.sub(r"[←↑→↓↖↗↘↙]", "", wind).replace("km/h", " km/j").strip()}
    return {}


# ───────────────────────────── briefing ─────────────────────────────

def greeting() -> str:
    hour = datetime.datetime.now().hour
    if 4 <= hour < 11:
        return "Selamat pagi"
    if 11 <= hour < 15:
        return "Selamat siang"
    if 15 <= hour < 18:
        return "Selamat sore"
    return "Selamat malam"


def daily_briefing() -> str:
    """The morning report, whenever asked ('laporan pagi', 'briefing pagi', 'briefing harian', 'bacakan berita pagi'): the day, agenda, weather
    and the news of the day, with the user's chosen topics."""
    import core
    import morning_report
    said = morning_report.words(with_news=True, wait=8)
    core._briefing_done()                # (it isn't told again by itself after this)
    return said


def morning_briefing(greet: bool = True) -> str:
    """What is told by itself on the first meeting of the day: with the news before noon, later only the day itself."""
    import morning_report
    return morning_report.words(greet=greet)


def startup_briefing() -> str:
    """Short spoken summary for the first start of the day (no news: that's 'briefing harian')."""
    import psutil
    import system_control as sc
    parts = [f"{greeting()}, {T}. Digidaw online.", sc.get_date().removesuffix(f", {T}.") + "."]
    weather = None
    try:
        import hud_server
        weather = hud_server._latest.get("weather") or None      # already fetched for the HUD
    except Exception:
        pass
    for _ in range(2):
        if weather:
            break
        weather = weather_data()
    if weather:
        parts.append(f"Cuaca di {weather['place']} {weather['condition'].lower()}, {weather['temp']}.")
    battery = psutil.sensors_battery()
    if battery and not battery.power_plugged and battery.percent < 40:
        parts.append(f"Baterai tinggal {battery.percent:.0f} persen.")
    import alarms
    if [i for i in alarms.snapshot() if i["kind"] != "action"]:
        parts.append(alarms.list_timers())
    try:
        import security_scan
        state = security_scan._load_state()
        if state.get("score") is not None and state["score"] < 80:
            parts.append(f"Skor keamanan terakhir {state['score']}; detailnya ada di panel Keamanan.")
    except Exception:
        pass
    try:
        import project_builder
        busy = [j for j in project_builder._jobs.values() if j["status"] in ("building", "queued")]
        if busy:
            parts.append(f"{len(busy)} project masih dikerjakan.")
    except Exception:
        pass
    parts.append("Panggil saya kapan saja.")
    return " ".join(parts)


import rag_skills
import diagnostics

AI_TOOLS = [analyze_screen, debug_screen, capture_agenda_from_screen, web_search, get_news, daily_briefing] + rag_skills.AI_TOOLS + diagnostics.AI_TOOLS
