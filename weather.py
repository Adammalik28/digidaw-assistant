"""
Weather that looks ahead, like a butler glancing at the sky: "besok hujan nggak?" is answered from a real forecast
instead of a guess, and shortly before rain starts Digidaw says so ("sebentar lagi hujan, jemurannya diangkat").

Data: Open-Meteo (free, no key). The place is config.DEFAULT_CITY, looked up once with Open-Meteo's geocoding and
kept in logs/weather_place.json. The weather right now still comes from get_weather (wttr.in).
"""
import datetime
import json
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

import config
import storage

T = config.USER_TITLE
ANNOUNCE = None                     # set by main (core.announce)
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
PLACE_FILE = config.LOG_DIR / "weather_place.json"
CACHE_SECONDS = 10 * 60             # one forecast serves the answers and the rain watch this long
CHECK_EVERY = 15 * 60               # the rain watch looks this often
RAIN_CHANCE = 60                    # percent in the coming hour that counts as "it is going to rain"...
RAIN_MM = 0.2                       # ...with at least this much rain in that hour
SPELL_GAP = 3 * 3600                # one warning per rainy spell
ALERT_HOURS = range(6, 21)          # nobody wants a rain warning at 3 a.m.
AWAY_TOO_LONG = 2 * 3600            # away this long: probably out or asleep (the phone still gets it)
LIKELY = 50                         # a forecast answer says "kemungkinan hujan" from this chance on
SURE_RAIN = 70                      # "apakah besok hujan": "Iya, ... kemungkinan besar hujan" from this chance on ("Bisa jadi" below it)
HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
# WMO weather codes (what Open-Meteo reports)
WMO = {0: "cerah", 1: "cerah berawan", 2: "berawan sebagian", 3: "berawan", 45: "berkabut", 48: "berkabut",
       51: "gerimis ringan", 53: "gerimis", 55: "gerimis lebat", 56: "gerimis beku", 57: "gerimis beku",
       61: "hujan ringan", 63: "hujan sedang", 65: "hujan lebat", 66: "hujan beku", 67: "hujan beku",
       71: "salju ringan", 73: "salju", 75: "salju lebat", 77: "butiran salju", 80: "hujan lokal ringan",
       81: "hujan lokal", 82: "hujan lokal sangat lebat", 85: "hujan salju", 86: "hujan salju lebat",
       95: "badai petir", 96: "badai petir disertai hujan es", 99: "badai petir disertai hujan es"}
RAINY = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}

_places: dict = {}
_cache = {"key": None, "at": 0.0, "data": None}
_last_warning = 0.0
_started = False


def describe(code) -> str:
    return WMO.get(code, "berawan")


# ───────────────────────────── place & forecast ─────────────────────────────

def candidates(city: str) -> list[str]:
    """Names to look the place up by, the most specific first. "Kota Bekasi bantar gebang" is a district of a
    city: the geocoder knows neither the whole phrase nor "bantar gebang", but it does know "Bantargebang"."""
    words = city.split()
    names = []
    for n in range(len(words), 0, -1):
        for start in range(len(words) - n, -1, -1):          # the last words first: they name the smaller place
            part = words[start:start + n]
            names.append(" ".join(part))
            if n > 1:
                names.append("".join(part))
    return [name for name in dict.fromkeys(names) if len(name) >= 3]


def place(city: str = "") -> dict | None:
    """{'name', 'lat', 'lon'} of the city (default: the user's own, config.DEFAULT_CITY), or None when it is
    unknown or there is no internet."""
    city = " ".join((city or config.DEFAULT_CITY or "").split())
    key = city.lower()
    if not key:
        return None
    if key not in _places:
        try:
            _places.update(json.loads(PLACE_FILE.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    if key in _places:
        return _places[key]

    def look(name: str):
        try:
            return requests.get(GEOCODE_URL, params={"name": name, "count": 1, "language": "id"},
                                timeout=8).json().get("results") or []
        except (requests.RequestException, ValueError):
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:        # one by one took ~12 s for a district's name
        found = list(pool.map(look, candidates(city)[:12]))
    hit = next((hits[0] for hits in found if hits), None)
    if hit is None:
        if None not in found:
            _places[key] = None              # no such place: not looked up again until Digidaw restarts
        return None                          # (offline: looked up again next time)
    _places[key] = {"name": hit["name"], "lat": hit["latitude"], "lon": hit["longitude"]}
    try:
        storage.save_json(PLACE_FILE, {k: v for k, v in _places.items() if v})
    except OSError:
        pass
    return _places[key]


def forecast(where: dict) -> dict | None:
    key = (round(where["lat"], 3), round(where["lon"], 3))
    if _cache["key"] == key and time.time() - _cache["at"] < CACHE_SECONDS:
        return _cache["data"]
    try:
        data = requests.get(FORECAST_URL, timeout=8, params={
            "latitude": where["lat"], "longitude": where["lon"], "timezone": "auto", "forecast_days": 3,
            "current": "temperature_2m,precipitation,weather_code,relative_humidity_2m,wind_speed_10m",
            "hourly": "temperature_2m,precipitation_probability,precipitation,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        }).json()
    except (requests.RequestException, ValueError):
        return None
    if "hourly" not in data or "daily" not in data:
        return None
    _cache.update(key=key, at=time.time(), data=data)
    return data


def now_here(city: str = "") -> dict | None:
    """The weather right now in the user's place (or `city`), from the same forecast the rain watch and "besok hujan?" use: one source and one
    name. On 20 Nov "cuaca sekarang" (wttr.in, which echoes the shortened city name it was asked) gave another place name and another
    temperature than "nanti hujan?" (Open-Meteo). None when the place or the forecast can't be had (wttr.in is asked then)."""
    where = place(city)
    data = where and forecast(where)
    current = (data or {}).get("current") or {}
    if current.get("temperature_2m") is None:
        return None
    humidity, wind = current.get("relative_humidity_2m"), current.get("wind_speed_10m")
    return {"place": where["name"], "temp": f"{current['temperature_2m']:.0f}°C", "condition": describe(current.get("weather_code")),
            "humidity": f"{humidity:.0f}%" if humidity is not None else "", "wind": f"{wind:.0f} km/j" if wind is not None else "",
            "raining": _raining(data)}


def _local_now(data: dict) -> datetime.datetime:
    """The time at that place (the forecast's hours are in its own time zone)."""
    utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    return utc + datetime.timedelta(seconds=data.get("utc_offset_seconds", 0))


def _hours(data: dict):
    """(end of the hour, chance %, mm, code). Open-Meteo reports each hour's rain at the hour's END: 15:00 = the
    rain between 14:00 and 15:00."""
    h = data["hourly"]
    for i, stamp in enumerate(h["time"]):
        yield (datetime.datetime.fromisoformat(stamp), h["precipitation_probability"][i] or 0,
               h["precipitation"][i] or 0, h["weather_code"][i])


def _raining(data: dict) -> bool:
    current = data.get("current") or {}
    return (current.get("precipitation") or 0) >= 0.1 or current.get("weather_code") in RAINY


def _first_rain(data: dict, after: datetime.datetime, until: datetime.datetime, chance: int = LIKELY):
    """(start of the first hour likely to be rainy, its chance) between the two times, or None."""
    for end, pct, mm, code in _hours(data):
        if after < end <= until and pct >= chance and (mm >= 0.1 or code in RAINY):
            return end - datetime.timedelta(hours=1), pct
    return None


# ───────────────────────────── answers ─────────────────────────────

def rain_soon(data: dict, now: datetime.datetime) -> tuple[str, int] | None:
    """It is dry now and rain is expected within about an hour: ("sebentar lagi" | "sekitar jam 14.00", chance)."""
    if _raining(data):
        return None                          # already raining: that's no news
    for end, pct, mm, code in _hours(data):
        start = end - datetime.timedelta(hours=1)
        if end <= now:
            continue
        if start > now + datetime.timedelta(minutes=60):
            break
        if pct >= RAIN_CHANCE and mm >= RAIN_MM:
            return ("sebentar lagi" if start <= now + datetime.timedelta(minutes=10) else f"sekitar jam {start:%H.%M}"), pct
    return None


def _day(data: dict, name: str, index: int) -> str:
    d = data["daily"]
    date = datetime.date.fromisoformat(d["time"][index])
    pct = d["precipitation_probability_max"][index] or 0
    import agenda
    text = (f"{'Besok' if index == agenda.tomorrow_offset() else 'Lusa'}, {HARI[date.weekday()]}, di {name}: {describe(d['weather_code'][index])}, "
            f"suhu {d['temperature_2m_min'][index]:.0f} sampai {d['temperature_2m_max'][index]:.0f} derajat")
    day = datetime.datetime.combine(date, datetime.time())
    rainy = [(end - datetime.timedelta(hours=1), p) for end, p, mm, code in _hours(data)
             if day < end <= day + datetime.timedelta(days=1) and p >= LIKELY and (mm >= 0.1 or code in RAINY)]
    daytime = [r for r in rainy if 6 <= r[0].hour < 22]            # rain at 2 a.m. matters less than at 2 p.m.
    if pct >= LIKELY:
        text += f", peluang hujan {pct} persen"
        if daytime:
            text += f", paling mungkin sekitar jam {max(daytime, key=lambda r: r[1])[0]:%H.%M}"
        elif rainy:
            text += ", terutama malam hari"
    else:
        text += f", peluang hujannya kecil ({pct} persen)"
    return text + f", {T}."


def _rain_on_day(data: dict, place_said: str, index: int) -> str:
    """Will it rain tomorrow / the day after: "Iya, Tuan, besok kemungkinan besar hujan: ..." / "Sepertinya tidak, Tuan. ..." """
    d = data["daily"]
    date = datetime.date.fromisoformat(d["time"][index])
    pct = d["precipitation_probability_max"][index] or 0
    import agenda
    day = "besok" if index == agenda.tomorrow_offset() else f"lusa, hari {HARI[date.weekday()]}"
    day += f" di {place_said}" if place_said else ""
    start = datetime.datetime.combine(date, datetime.time())
    rainy = [(end - datetime.timedelta(hours=1), p) for end, p, mm, code in _hours(data)
             if start < end <= start + datetime.timedelta(days=1) and p >= LIKELY and (mm >= 0.1 or code in RAINY)]
    daytime = [r for r in rainy if 6 <= r[0].hour < 22]
    hour = (f", paling mungkin sekitar jam {max(daytime, key=lambda r: r[1])[0]:%H.%M}" if daytime else
            ", terutama malam hari" if rainy else "")
    sky = f"{describe(d['weather_code'][index])}, suhu {d['temperature_2m_min'][index]:.0f} sampai {d['temperature_2m_max'][index]:.0f} derajat"
    if pct >= SURE_RAIN:
        return f"Iya, {T}, {day} kemungkinan besar hujan, peluangnya {pct} persen{hour}. Cuacanya {sky}."
    if pct >= LIKELY:
        return f"Bisa jadi, {T}. Peluang hujan {day} {pct} persen{hour}; cuacanya {sky}."
    return f"Sepertinya tidak, {T}. Peluang hujan {day} cuma {pct} persen; cuacanya {sky}."


def _rain_coming(data: dict, place_said: str) -> str:
    """Will it rain in the coming hours ("nanti hujan nggak", "apakah hujan"): yes or no first."""
    now = _local_now(data)
    current = data.get("current") or {}
    here = f" di {place_said}" if place_said else ""
    sky = f"{describe(current.get('weather_code'))}, {current.get('temperature_2m', 0):.0f} derajat"
    midnight = datetime.datetime.combine(now.date() + datetime.timedelta(days=1), datetime.time())
    horizon = max(midnight, now + datetime.timedelta(hours=6))
    if _raining(data):
        dry = next((end - datetime.timedelta(hours=1) for end, pct, mm, _ in _hours(data)
                    if now < end <= horizon and pct < 30 and mm < 0.1), None)
        until = f", kemungkinan reda sekitar jam {dry:%H.%M}" if dry else ", dan sepertinya masih akan turun"
        return f"Iya, {T}, sekarang{here} sedang hujan{until}. Cuacanya {sky}."
    rain = _first_rain(data, now, horizon)
    if rain:
        start = "sebentar lagi" if rain[0] <= now + datetime.timedelta(minutes=10) else f"sekitar jam {rain[0]:%H.%M}"
        return f"Kemungkinan iya, {T}: hujan{here} {start}, peluangnya {rain[1]} persen. Sekarang {sky}."
    until = "malam" if horizon == midnight else "beberapa jam ke depan"
    return f"Sepertinya tidak, {T}. Sampai {until}{here} tidak ada tanda hujan; sekarang {sky}."


def _coming_hours(data: dict, name: str, with_day: bool) -> str:
    now = _local_now(data)
    current, d = data.get("current") or {}, data["daily"]
    text = f"Sekarang di {name} {describe(current.get('weather_code'))}, {current.get('temperature_2m', 0):.0f} derajat"
    if with_day:
        text += f"; hari ini {d['temperature_2m_min'][0]:.0f} sampai {d['temperature_2m_max'][0]:.0f} derajat"
    midnight = datetime.datetime.combine(now.date() + datetime.timedelta(days=1), datetime.time())
    horizon = max(midnight, now + datetime.timedelta(hours=6))
    if _raining(data):
        dry = next((end - datetime.timedelta(hours=1) for end, pct, mm, _ in _hours(data)
                    if now < end <= horizon and pct < 30 and mm < 0.1), None)
        return text + (f". Hujannya kemungkinan reda sekitar jam {dry:%H.%M}, {T}." if dry else
                       f". Hujannya diperkirakan masih akan turun, {T}.")
    rain = _first_rain(data, now, horizon)
    if rain:
        start = "sebentar lagi" if rain[0] <= now + datetime.timedelta(minutes=10) else f"sekitar jam {rain[0]:%H.%M}"
        return text + f". Kemungkinan hujan {start}, peluangnya {rain[1]} persen, {T}."
    return text + f". Sampai {'malam' if horizon == midnight else 'beberapa jam ke depan'} sepertinya tidak hujan, {T}."


def get_forecast(when: str = "besok", city: str = "", rain: bool = False) -> str:
    """Weather forecast with the chance of rain and when it starts. when: "nanti" (the coming hours), "hari ini",
    "besok" or "lusa"; city: empty = the user's own city. Use for "besok hujan nggak", "nanti sore hujan?",
    "cuaca besok", "prakiraan cuaca lusa di Bandung". rain: True when the user asks WHETHER it will rain ("apakah besok
    hujan", "nanti hujan nggak"): the answer then starts with yes or no."""
    asked = city or config.DEFAULT_CITY
    where = place(city)
    if not where:
        return (f"Maaf {T}, kota '{asked}' tidak ditemukan di layanan cuaca, atau internet sedang putus." if asked else
                f"Maaf {T}, kota Anda belum diatur. Isi 'Kota untuk cuaca' di Control Panel.")
    data = forecast(where)
    if not data:
        return f"Maaf {T}, prakiraan cuaca sedang tidak bisa diakses."
    when = (when or "").lower()
    import agenda
    if rain:      # "apakah besok hujan": yes or no first (21 Nov it was "Besok, Minggu, di ...: badai petir, suhu ..., peluang hujan 99 persen")
        said_place = where["name"] if city else ""
        if "lusa" in when:
            return _rain_on_day(data, said_place, agenda.tomorrow_offset() + 1)
        if "besok" in when or "tomorrow" in when:
            return _rain_on_day(data, said_place, agenda.tomorrow_offset())
        return _rain_coming(data, said_place)
    if "lusa" in when:
        return _day(data, where["name"], agenda.tomorrow_offset() + 1)
    if "besok" in when or "tomorrow" in when:
        return _day(data, where["name"], agenda.tomorrow_offset())
    return _coming_hours(data, where["name"], with_day="hari ini" in when or "today" in when)


def briefing_line() -> str:
    """For the morning summary, only when it matters: "Peluang hujan hari ini 80 persen, mulai sekitar jam 14.00." """
    where = place()
    data = where and forecast(where)
    if not data or (data["daily"]["precipitation_probability_max"][0] or 0) < LIKELY:
        return ""
    now = _local_now(data)
    pct = data["daily"]["precipitation_probability_max"][0]
    if _raining(data):
        return f"Sekarang sedang hujan; peluang hujan hari ini {pct} persen."
    rain = _first_rain(data, now, datetime.datetime.combine(now.date() + datetime.timedelta(days=1), datetime.time()))
    if rain and rain[0] <= now + datetime.timedelta(minutes=15):
        return f"Peluang hujan hari ini {pct} persen, kemungkinan sebentar lagi."    # (not "mulai sekitar jam 13.00" said at 13.42, 20 Nov)
    return f"Peluang hujan hari ini {pct} persen" + (f", kemungkinan mulai sekitar jam {rain[0]:%H.%M}." if rain else ".")


# ───────────────────────────── the rain watch ─────────────────────────────

def check_rain() -> str | None:
    """Warn once per rainy spell, shortly before it starts. Returns what was said."""
    global _last_warning
    if time.time() - _last_warning < SPELL_GAP:
        return None
    where = place()
    data = where and forecast(where)
    if not data:
        return None
    now = _local_now(data)
    soon = now.hour in ALERT_HOURS and rain_soon(data, now)
    if not soon:
        return None
    import presence
    if presence.away_for() > AWAY_TOO_LONG:
        return None
    out, asleep = _nobody_to_tell()
    import persona
    tip = persona._pick(["Kalau ada jemuran, sebaiknya diangkat.", "Kalau mau keluar, jangan lupa payung.", "Jemuran di luar sebaiknya diangkat dulu.",
                         "Kalau mau bepergian, bawa payung atau jas hujan.", "Mungkin jendela perlu ditutup.",
                         "Kalau ada yang dijemur, lebih aman diangkat sekarang."]) if not out else "Kalau masih di luar, cari tempat berteduh."
    text = f"{T}, {soon[0]} kemungkinan hujan di {where['name']}, peluangnya {soon[1]} persen. {tip}"
    _last_warning = time.time()
    if out or asleep:
        # 13.11 on 20 Nov: said to the empty room 14 minutes after "saya ingin pergi" (whose goodbye had already said "bawa payung").
        # The phone has it; the room doesn't need it
        import events
        events.emit("alert", text=text, level="reminder", push=True)
        print(f"[cuaca] peringatan hujan hanya ke HP ({'pengguna sedang pergi' if out else 'pengguna sedang tidur'})")
        return text
    ANNOUNCE(text, "reminder")
    return text


def told_on_the_way_out():
    """The goodbye of "aku pergi" said "bawa payung": that is this spell's warning (assist._rain_note)."""
    global _last_warning
    _last_warning = time.time()


def _nobody_to_tell() -> tuple[bool, bool]:
    """(gone out after saying so, asleep after saying so)."""
    try:
        import assist
        out = assist.gone_out()
    except Exception:
        out = False
    try:
        import sleep_assistant
        asleep = sleep_assistant.asleep()
    except Exception:
        asleep = False
    return out, asleep


def _watch():
    time.sleep(20)
    try:
        place()                              # looked up early, so the first "besok hujan?" is quick
    except Exception:
        pass
    time.sleep(100)                          # let the start settle (network, the first greeting)
    while True:
        try:
            if config.RAIN_ALERTS and ANNOUNCE is not None:
                check_rain()
        except Exception as e:
            print(f"[cuaca] {e}")
        time.sleep(CHECK_EVERY)


def _tick_rain():
    try:
        if config.RAIN_ALERTS and ANNOUNCE is not None:
            check_rain()
    except Exception as e:
        print(f"[cuaca] {e}")


def _warm_place():
    try:
        place()                              # looked up early, so the first "besok hujan?" is quick
    except Exception:
        pass


def start():
    global _started
    if not _started:
        _started = True
        import scheduler
        scheduler.once("weather-place", 20.0, _warm_place, async_io=True)
        scheduler.every("rain-watch", CHECK_EVERY, _tick_rain, initial_delay=120.0, async_io=True)


AI_TOOLS = [get_forecast]
