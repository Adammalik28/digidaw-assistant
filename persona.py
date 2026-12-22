"""
How Digidaw sounds: turns the fixed sentences skills return ("Membuka firefox, KING.") into natural, varied speech
("Nih, Firefox-nya.") and keeps the user's title from ending every single sentence. A relaxed assistant with a little
character at the right moment (the user's choice, 6 Nov): now and then a remark that is true right now ("Sudah larut").

Skills keep returning their plain, predictable sentences (the AI and the logs rely on them); only what is spoken
and shown changes. The wordings are written here, not by the local AI: an answer to a command must be instant, and asked for
short variants Qwen wrote "Terima kasih juga" as a reply to thanks (6 Nov). It writes the morning report instead (morning_report.py).
"""
import collections
import os
import random
import re
import threading
import time

import config

T = config.USER_TITLE
TITLE_EVERY = 4               # say the title about once every this many replies...
TITLE_AFTER_IDLE = 600        # ...and always in the first reply after this many seconds of silence
OPENERS = ["", "", "", "Oke, ", "Siap, "]     # (most wordings need none: "Baik, " in front of everything is what sounded stiff)
RECENT = 12                   # a wording said among the last this many replies isn't said again if another exists
REMARK_GAP = 20 * 60          # at most one remark in this many seconds: a joke every minute is tiring
SAME_AGAIN = 180              # the same volume or colour asked again within this many seconds: "masih ..."
OPENED_AGAIN = 120            # an app opened this soon after closing it: "balik lagi"
COLOUR_WINDOW = 300           # colour changes counted over this long
BURST_GAP = 1.0               # replies closer together than this aren't two commands
BURST_LAST = 12               # commands in a row: the one before was answered this few seconds ago...
BURST_BEFORE = 30             # ...and the one before that within this many
SKIPPING = 90                 # "ganti musik" for the third time within this many seconds: still looking for a song
ORDINAL = {4: "keempat", 5: "kelima", 6: "keenam", 7: "ketujuh", 8: "kedelapan"}
# how app / site names are written (and so pronounced)
BRANDS = {"firefox": "Firefox", "chrome": "Chrome", "google chrome": "Google Chrome", "google-chrome": "Google Chrome", "tiktok": "TikTok",
          "youtube": "YouTube", "instagram": "Instagram", "whatsapp": "WhatsApp", "whatsapp web": "WhatsApp Web",
          "facebook": "Facebook", "twitter": "Twitter", "x": "X", "github": "GitHub", "gmail": "Gmail",
          "spotify": "Spotify", "mousepad": "Mousepad", "terminal": "Terminal", "kitty": "Terminal",
          "thunar": "File manager", "whatsie": "WhatsApp", "wasistlos": "WhatsApp Bisnis", "whatsapp bisnis": "WhatsApp Bisnis", "file manager": "File manager", "discord": "Discord", "telegram": "Telegram", "vscode": "VS Code", "code": "VS Code",
          "netflix": "Netflix", "shopee": "Shopee", "tokopedia": "Tokopedia", "chatgpt": "ChatGPT",
          "gemini": "Gemini", "claude": "Claude", "brave": "Brave", "edge": "Edge", "waydroid": "Waydroid",
          "steam": "Steam", "obs": "OBS", "vlc": "VLC", "gimp": "GIMP", "libreoffice": "LibreOffice",
          "bluetooth": "Bluetooth", "blueman-manager": "Bluetooth"}

_state = {"replies": 0, "last_title": -99, "last_offer": -99, "last_at": 0.0, "last": "", "recent": collections.deque(maxlen=RECENT),
          "unclear_at": 0.0, "raw": "", "raw_at": 0.0, "remark_at": 0.0, "late_day": "", "songs_day": "", "songs": {}, "colours": [], "closed": {},
          "times": collections.deque(maxlen=3), "skips": collections.deque(maxlen=6), "usual": False,
          "session_at": 0.0, "session_count": 0, "session_last_replies": 0, "break_day": "", "weather_day": "",
          "openers": collections.deque(maxlen=2), "day_remarks": {},
          "cancelled_alarm_at": 0.0, "cancelled_alarm_clock": "", "last_vol": None, "last_vol_at": 0.0}
MARATHON_SECONDS = 90 * 60
MARATHON_MIN_REPLIES = 15

# ── what was said, and when ──
# The wording heard longest ago comes next, kept across restarts (Digidaw restarts often). The user on 21 Nov: replies should be as varied
# as possible and stop feeling like the same few words. In the log until then "Sekarang merah" answered 9 of 31 "lampu warna merah",
# "Maaf, kurang paham. Maksudnya gimana?" was said 43 times, and one in nine replies began with "Oke".
SAID_FILE = _SAID_FILE = config.LOG_DIR / "said.json"
SAID_KEEP = 3000              # wordings remembered
SAID_SAVE_EVERY = 30.0        # the file is written at most this often (and always this soon after something was said)
HOT_PER_KIND = 2              # of the wordings of one reply, the last this many said wait while another one exists
_said: dict[str, float] = {}
_said_flags = {"loaded": False, "pending": False}
_said_lock = threading.Lock()
_making = threading.local()   # on while variants() makes candidate wordings: _pick then picks at random and speak() chooses among them
prepare_voice = None          # set by the voice module: texts -> their voice recorded in the background (the next wording of a reply)


def _said_key(text: str) -> str:
    """One key for a wording however it came out: without the title, in one way of speaking, numbers as # ("volume 40 persen" and
    "volume 60 persen" are the same words)."""
    t = strip_title(text or "").lower()
    # Changing only the polite lead-in isn't a new reply. Keep standalone
    # acknowledgments and phrases like "siap membantu" distinct.
    t = re.sub(r"^(?:oke|baik|siap),\s+(?=\w)", "", t)
    t = re.sub(r"\b(?:saya|aku)\b", "aku", t)
    t = re.sub(r"\b(?:anda|kamu)\b", "kamu", t)
    t = re.sub(r"\d+(?:[.,:]\d+)*", "#", t)
    return re.sub(r"[^\w#]+", " ", t).strip()


def _said_file_is_real() -> bool:
    return not (SAID_FILE == _SAID_FILE and os.environ.get("SDL_AUDIODRIVER") == "dummy")     # (the tests keep it in memory only)


def _load_said():
    if _said_flags["loaded"]:
        return
    _said_flags["loaded"] = True
    if not _said_file_is_real():
        return
    try:
        import storage
        data = storage.load_json(SAID_FILE, {}) or {}
        with _said_lock:
            for key, at in data.items():
                if isinstance(at, (int, float)):
                    _said.setdefault(key, float(at))
    except Exception:
        pass


def _save_said():
    _said_flags["pending"] = False
    if not _said_file_is_real():
        return
    try:
        import storage
        with _said_lock:
            data = dict(_said)
        storage.save_json(SAID_FILE, data)
    except Exception:
        pass


def last_said(text: str) -> float:
    """When this wording was last said (0.0: never)."""
    _load_said()
    return _said.get(_said_key(text), 0.0)


def mark_said(text: str, now: float | None = None):
    _load_said()
    key = _said_key(text)
    if not key:
        return
    with _said_lock:
        _said[key] = now or time.time()
        if len(_said) > SAID_KEEP + 300:
            for old in sorted(_said, key=_said.get)[:len(_said) - SAID_KEEP]:
                del _said[old]
    if _said_file_is_real() and not _said_flags["pending"]:
        _said_flags["pending"] = True
        timer = threading.Timer(SAID_SAVE_EVERY, _save_said)
        timer.daemon = True
        timer.start()


def forget_said():
    """(For the tests: a clean memory of what was said.)"""
    with _said_lock:
        _said.clear()
    _openers().clear()


def _hot(texts: list[str]) -> set[str]:
    """Of these wordings, the ones said last: the last HOT_PER_KIND of them, and any among the last RECENT replies."""
    said = sorted((t for t in texts if last_said(t) > 0), key=last_said, reverse=True)
    recent = {_said_key(r) for r in _state["recent"]}
    return set(said[:HOT_PER_KIND]) | {t for t in texts if _said_key(t) in recent}


def _oldest(texts: list[str]) -> str:
    """One of the wordings heard longest ago: one never heard if there is one, else one of the older half (not a fixed round either)."""
    if len(texts) <= 1:
        return texts[0]
    ranked = sorted(texts, key=last_said)
    never = [t for t in ranked if last_said(t) == 0.0]
    return random.choice(never or ranked[:max(1, (len(ranked) + 1) // 2)])


def _openers() -> collections.deque:
    """The first words of the last two replies."""
    return _state.setdefault("openers", collections.deque(maxlen=2))


def _opener(text: str) -> str:
    found = re.match(r"\W*([\w-]+)", text or "")
    return found[1].lower() if found else ""


def brand(name: str) -> str:
    n = name.strip()
    key = n.lower()
    if key in BRANDS:
        return BRANDS[key]
    return n[:1].upper() + n[1:] if n.islower() else n


def page_name(title: str) -> str:
    """'(7)TikTok - Make Your Day' -> 'TikTok'; 'Timothy Ronald meaning | TikTok — Mozilla Firefox' -> 'Timothy Ronald meaning'."""
    t = re.sub(r"\(\d+\)\s*", "", title.strip())                        # unread counters: "(13) WhatsApp"
    t = re.split(r"\s+[—–·|-]\s+|\s*\|\s*", t)[0].strip()                 # ("GitHub · Change is constant. …" was said whole)
    t = re.sub(r"^\w+:\s+(?=\S)", "", t)                                  # "WhatSie: WhatsApp" -> "WhatsApp"
    t = t or title
    return t if len(t) <= 50 else t[:50].rsplit(" ", 1)[0]                # (never half a word)


def _pick(options: list[str], **values) -> str:
    """One of these wordings. Said now: the one heard longest ago (one never heard first), and remembered as said. While speak() is
    making its candidates (variants()): any, at random; speak() chooses among them."""
    choices = list(dict.fromkeys(o.format(**values) for o in options))
    if len(choices) <= 1:
        return choices[0]
    if getattr(_making, "on", False):
        step = getattr(_making, "step", None)
        if step is not None and step < len(choices):
            return choices[step]
        return random.choice(choices)
    hot = _hot(choices)
    chosen = _oldest([c for c in choices if c not in hot] or choices)
    mark_said(chosen)
    return chosen


def _site_name(name: str) -> str:
    """Nobody wants "Https://www.idntimes.com/men/attitude/asal-usul-..." read out (21:35 on 6 Nov): the site is enough."""
    found = re.match(r"^(?:https?://)?(?:www\.)?([\w-]+(?:\.[\w-]+)+)(?:[/?#]\S*)?$", name.strip(), re.IGNORECASE)
    return found[1] if found else name


def _open(m):  # noqa: D401 — small rewrite helpers below: regex match -> sentence (no title)
    site = _site_name(m[1])
    x = brand(site.split(".")[0] if "." in site and site.split(".")[0].lower() in BRANDS else site)     # "Tiktok.com-nya" -> "TikTok-nya"
    return _pick(["{x} sudah terbuka.", "{x} saya bukakan.", "ini {x}-nya.", "{x} sudah siap.", "{x} sudah siap dipakai.",
                  "{x} sudah saya buka.", "silakan, {x} sudah terbuka.", "{x} sudah di layar.", "ini dia, {x}.", "{x} sudah muncul.",
                  "{x} siap, silakan.", "{x} sudah jalan."], x=x)


def _closed(m):
    names = [brand(n) for n in re.split(r",\s*", m[1]) if "crashpad" not in n and "helper" not in n.lower()]
    x = " dan ".join(dict.fromkeys(names)) or brand(m[1])
    if re.fullmatch(r"semua(?: aplikasi| jendela(?: aplikasi)?)?", x.lower().strip()):
        return _pick(["semua aplikasi yang terbuka sudah saya tutup.", "beres, semua aplikasi sudah ditutup.",
                      "semua jendela aplikasi sudah tertutup.", "sudah, semua aplikasi saya tutup."])
    if x.lower().startswith("semua "):
        return _pick(["{x} sudah saya tutup.", "{x} sudah ditutup.", "beres, {x} ditutup."], x=x)
    return _pick(["{x} sudah saya tutup.", "{x} sudah tertutup.", "beres, {x} ditutup.", "{x} sudah ditutup.", "{x} saya tutupkan.",
                  "selesai, {x} sudah tertutup.", "jendela {x} sudah saya tutup.", "sudah, {x} saya tutup.", "{x} sudah tidak terbuka lagi."], x=x)


def _workspace(m):
    return _pick(["sekarang di workspace {n}.", "pindah ke workspace {n}.", "ini workspace {n}.", "sudah di workspace {n}.",
                  "workspace {n}, silakan.", "kita di workspace {n} sekarang.", "sudah pindah ke workspace {n}.", "masuk ke workspace {n}."], n=m[1])


def _volume(m):
    return _pick(["volume {n} persen.", "suaranya {n} persen sekarang.", "suaranya saya atur ke {n} persen.", "volumenya sudah {n} persen.",
                  "volume sudah di {n} persen.", "suaranya sekarang {n} persen.", "volumenya saya ubah ke {n} persen.", "sudah, volume {n} persen.",
                  "suara di {n} persen."], n=m[1])


def _brightness(m):
    return _pick(["layarnya {n} persen.", "kecerahan layar {n} persen.", "layarnya {n} persen sekarang.", "layarnya saya atur ke {n} persen.",
                  "kecerahan layar sudah {n} persen.", "terang layar sekarang {n} persen.", "sudah, kecerahan {n} persen.",
                  "layar saya buat {n} persen."], n=m[1])


def _tab_closed(m):
    return _pick(["tab {x} sudah saya tutup.", "tab {x} ditutup.", "beres, tab {x} ditutup.", "tab {x} sudah tertutup.", "sudah, tab {x} saya tutup."],
                 x=page_name(m[1]))


def _switched(m):
    return _pick(["ini {x}-nya.", "{x} sudah di depan.", "sekarang di {x}.", "{x} sudah saya bawa ke depan.", "beralih ke {x}.",
                  "ini {x}, silakan.", "sudah di {x}."], x=page_name(m[1]))


def _playing(m):
    mix = " dalam mode mix" if m[2] else ""
    return _pick(["ini dia, {x}{mix}.", "{x}{mix}, silakan dinikmati.", "memutar {x}{mix}.", "{x}, diputar sekarang{mix}.",
                  "{x}{mix}, selamat menikmati.", "saya putarkan {x}{mix}.", "{x}{mix} mulai diputar.", "silakan, {x}{mix}."],
                 x=song_title(m[1]), mix=mix)


def _no_window(m):
    return _pick(["jendela {x} tidak ada yang terbuka.", "hmm, {x} sepertinya tidak sedang terbuka.", "{x} tidak kelihatan terbuka.",
                  "{x} sedang tidak terbuka.", "saya tidak menemukan jendela {x} yang terbuka."], x=brand(m[1]))


def _moved(m):
    return _pick(["{x} sudah pindah ke workspace {n}.", "{x} saya pindahkan ke workspace {n}.", "{x} sekarang di workspace {n}.",
                  "{x} sudah saya letakkan di workspace {n}.", "beres, {x} di workspace {n}."], x=page_name(m[1]), n=m[2])


def _the_lamp(label: str) -> str:
    return "lampunya" if label.lower() == "lampu" else label[0].lower() + label[1:]


def _lamp_colour(m):
    return _pick(["{l} sudah {c}.", "beres, {l} {c}.", "{l} jadi {c}.", "{l} sekarang {c}.", "{l} sudah berganti {c}.",
                  "{l} kini {c}.", "{l} sudah saya ganti {c}.", "siap, {l} {c}.", "{l} saya buat {c}.", "{l} berubah jadi {c}.",
                  "{c} sudah menyala."], l=_the_lamp(m[1]), c=m[2])     # (no "warna" here: "warna keempat dalam lima menit" is the remark)


def _lamp_on(m):
    return _pick(["{l} sudah nyala.", "{l} saya nyalakan.", "{l} sudah saya nyalakan.", "beres, {l} nyala.", "{l} sudah menyala.",
                  "{l} sudah hidup.", "{l} saya hidupkan.", "{l} menyala sekarang.", "sudah, {l} menyala."], l=_the_lamp(m[1]))


def _lamp_off(m):
    return _pick(["{l} sudah mati.", "{l} saya matikan.", "{l} sudah saya matikan.", "beres, {l} mati.", "{l} sudah padam.",
                  "{l} saya padamkan.", "sudah, {l} mati.", "{l} sudah dimatikan.", "{l} mati sekarang."], l=_the_lamp(m[1]))


def _lamp_mode(m):
    return _pick(["mode {x}, {d}.", "mode {x}: {d}.", "{l} mode {x}, {d}.", "mode {x} ya, {d}.", "mode {x} sudah aktif, {d}.",
                  "suasana {x} siap: {d}.", "{l} sudah mode {x}, {d}.", "sudah, mode {x}: {d}.", "mode {x} menyala, {d}."],
                 l=_the_lamp(m[1]), x=m[2], d=m[3])


def _lamp_bright(m):
    return _pick(["{l} sekarang {n} persen.", "terangnya {n} persen.", "terangnya {n} persen sekarang.", "kecerahan {l} {n} persen.",
                  "{l} saya atur ke {n} persen.", "terang {l} sudah {n} persen.", "sudah, {l} {n} persen.", "{l} di {n} persen."],
                 l=_the_lamp(m[1]), n=m[2])


def _fan(m):
    return _pick(["kipasnya {n} persen.", "kipas {n} persen.", "kipasnya saya atur ke {n} persen.", "kipas sudah di {n} persen.",
                  "putaran kipas {n} persen.", "kipas saya pasang di {n} persen.", "sudah, kipasnya {n} persen.", "kecepatan kipas {n} persen."], n=m[1])


def _bt_device(m):
    if m[2].lower() == "tersambung":
        return _pick(["{x} tersambung.", "sudah nyambung ke {x}.", "{x} sudah terhubung.", "sip, pakai {x} sekarang.", "{x} sudah tersambung.",
                      "terhubung ke {x}.", "{x} siap dipakai.", "sambungan ke {x} berhasil."], x=m[1])
    return _pick(["{x} terputus.", "sambungan {x} dilepas.", "{x} diputus.", "{x} sudah terputus.", "{x} sudah saya lepas.",
                  "{x} tidak tersambung lagi.", "sambungan ke {x} sudah diputus."], x=m[1])


def _bt_already(m):
    return _pick(["{x} sudah {s} kok.", "{x} memang sudah {s}.", "sekarang {x} sudah dalam posisi {s}.", "{x} dari tadi sudah {s}."],
                 x=m[1], s=m[2].lower())


def _bt_power(m):
    return _pick(["Bluetooth sudah {s}.", "Bluetooth {s}.", "Bluetooth sekarang {s}.", "sudah, Bluetooth {s}."], s=m[1].lower())


def _bt_which(m):
    return _pick(["disambungkan ke yang mana?", "mau disambungkan ke perangkat yang mana?", "pilih perangkat yang mana?",
                  "perangkat yang mana?"], )


def _bt_list(m):
    return _pick(["yang dikenal: {x}.", "perangkat yang ada: {x}.", "daftarnya: {x}.", "yang tersimpan: {x}."], x=m[1])


def _media_seek(m):
    d = m[1].lower()
    return _pick(["{d} {t}.", "{d_low} {t}.", "geser {d_low} {t}.", "sudah {d_low} {t}.", "{d_low} {t}, sudah."], d=m[1], d_low=d, t=m[2])


def _screen_power(m):
    if m[1].lower() == "nyalakan":
        return _pick(["layarnya sudah nyala.", "layar aku nyalakan.", "layarnya nyala lagi.", "layar sudah menyala.", "layarnya sudah menyala.",
                      "layar sudah saya nyalakan."])
    return _pick(["layarnya dimatikan.", "layar aku matikan.", "layarnya mati dulu ya.", "layar sudah mati.", "layarnya saya padamkan.",
                  "layar saya matikan dulu."])


def _wifi_power(m):
    if m[1].lower() == "menyala":
        return _pick(["Wi-Fi sudah nyala.", "Wi-Fi nyala.", "Wi-Fi aktif lagi.", "Wi-Fi sudah saya nyalakan.", "Wi-Fi sudah hidup."])
    return _pick(["Wi-Fi dimatikan.", "Wi-Fi aku matikan.", "Wi-Fi mati dulu ya.", "Wi-Fi sudah mati.", "Wi-Fi sudah saya matikan."])


def _battery(m):
    n, state, left = m[1], m[2], m[3]
    if left:
        return _pick(["baterainya {n} persen, {s}, kira-kira {l}.", "sekarang {n} persen, {s}, cukup sekitar {l}.",
                      "baterai {n} persen ({s}), perkiraan {l}.", "baterai tinggal {n} persen, {s}, kira-kira tahan {l}."], n=n, s=state, l=left)
    return _pick(["baterainya {n} persen, {s}.", "sekarang {n} persen, {s}.", "baterai di {n} persen, {s}.", "baterai {n} persen, {s}."], n=n, s=state)


def _internet(m):
    return _pick(["internet {v}: unduh sekitar {mb} megabit per detik, respons {ms} milidetik.",
                  "kecepatannya {v}, unduh sekitar {mb} megabit per detik dengan respons {ms} milidetik.",
                  "koneksi {v}, sekitar {mb} megabit per detik dan latensi {ms} milidetik.",
                  "jaringannya {v}: sekitar {mb} megabit per detik, respons {ms} milidetik."], v=m[1], mb=m[2], ms=m[3])


def _no_media(m):
    return _pick(["sekarang lagi tidak ada yang diputar.", "tidak ada media yang sedang diputar.", "belum ada musik atau video yang berjalan.",
                  "sedang tidak ada yang diputar.", "tidak ada yang diputar saat ini."])


def _hud(m):
    return _pick(["HUD-nya sudah muncul.", "ini HUD-nya.", "HUD sudah saya tampilkan.", "HUD sudah terbuka.", "HUD sudah di layar.",
                  "ini HUD, silakan.", "HUD siap."])


def _next_song(m):
    return _pick(["lagu berikutnya.", "lanjut lagu berikutnya.", "ganti lagu.", "ini lagu berikutnya.", "lagu selanjutnya.",
                  "ganti ke lagu berikutnya.", "saya putar lagu berikutnya.", "pindah ke lagu berikutnya.", "lanjut ke lagu selanjutnya.",
                  "ini yang berikutnya."])


def _prev_song(m):
    return _pick(["lagu sebelumnya.", "mundur satu lagu.", "balik ke lagu sebelumnya.", "kembali ke lagu tadi.", "saya putar lagu sebelumnya.",
                  "lagu yang tadi lagi."])


def _current_song_short() -> str:
    """Short clean title of the currently playing/paused track from the media cache (0ms, no I/O)."""
    try:
        import media
        sessions = media.cached_sessions() or []
        for s in sessions:
            raw_title = (s.get("title") or "").strip()
            if len(raw_title) >= 4:
                cleaned = song_title(raw_title)
                if 3 <= len(cleaned) <= 42:
                    return cleaned
    except Exception:
        pass
    return ""


def _resumed(m):
    song = _current_song_short()
    base = ["musiknya jalan lagi.", "oke, musiknya saya lanjutkan.", "kita lanjutkan musiknya.", "lanjut diputar ya.",
            "pemutarannya jalan lagi.", "kembali diputar.", "oke, lanjut lagi musiknya.", "siap, musik lanjut."]
    if song:
        base += [f"lanjut memutar {song}.", f"oke, {song} jalan lagi."]
    return _pick(base)


def _paused(m):
    return _pick(["musiknya saya jeda dulu.", "oke, dijeda sebentar.", "berhenti sebentar ya.", "jeda dulu ya.",
                  "saya tahan dulu musiknya.", "pemutaran saya jeda.", "sudah dijeda.", "berhenti dulu, nanti tinggal lanjut."])


# a skill that failed (brain._logged): "Error saat menjalankan analyze_screen: server AI Google sedang sibuk" was read out as it was (21 Nov)
FAILED_ACTIONS = {"analyze_screen": "analisis layarnya", "read_screen": "membaca layarnya", "describe_screen": "melihat layarnya",
                  "screen_task": "tugas di layarnya", "copy_screen_text": "menyalin teks layarnya", "play_youtube": "memutar YouTube-nya",
                  "google_search": "pencariannya", "web_research": "pencariannya", "latest_news": "mengambil beritanya",
                  "get_weather": "cek cuacanya", "get_forecast": "cek prakiraannya", "open_application": "membuka aplikasinya",
                  "send_whatsapp": "mengirim pesannya", "reply_message": "membalas pesannya", "create_project": "membuat project-nya",
                  "take_screenshot": "mengambil screenshot-nya", "lamp_power": "mengatur lampunya", "lamp_color": "mengganti warna lampunya"}
# a reason worth saying is in plain words ("server AI Google sedang sibuk"); "list index out of range" is not
_SAYABLE_REASON_RE = re.compile(r"\b(?:sedang|tidak|belum|coba|gagal|sibuk|koneksi|internet|izin|ditemukan|terputus|penuh|habis|kosong|"
                                r"lambat|mati|terbuka|tertutup|lagi)\b", re.IGNORECASE)


def _failed(m):
    what = FAILED_ACTIONS.get(m[1], "perintahnya")
    reason = m[2].strip().rstrip(".")
    if _SAYABLE_REASON_RE.search(reason) and len(reason) <= 120:
        reason = reason[:1].lower() + reason[1:]
        return _pick(["maaf, {w} belum berhasil: {r}.", "maaf, {w} gagal: {r}.", "maaf, {w} belum bisa: {r}."], w=what, r=reason)
    return _pick(["maaf, {w} gagal karena ada kesalahan teknis. Rinciannya ada di log.",
                  "maaf, {w} belum berhasil, ada kesalahan teknis. Rinciannya aku catat di log.",
                  "maaf, {w} tersandung kesalahan teknis. Detailnya sudah aku simpan di log."], w=what)


# what a reminder is for, said with "untuk" when it is something to do or somewhere to go: "aku ingatkan ke PS" (21 Nov) was unclear
_TO_DO_RE = re.compile(r"^(?:ke|di|dari|pergi|berangkat|pulang|mandi|makan|minum|tidur|bangun|belajar|olahraga|kerja|kuliah|jemput|beli|bayar|"
                       r"telepon|telpon|nelpon|cek|kirim|bawa|ambil|angkat|matikan|nyalakan|siapkan|kerjakan|selesaikan|masak|cuci|isi|minum)\b",
                       re.IGNORECASE)


def _reminder_set(m):
    what, when = m[1], m[2]
    what = f"untuk {what}" if _TO_DO_RE.match(what) else what
    return _pick(["nanti saya ingatkan {x}, {w}.", "{w} saya ingatkan {x}.", "saya ingatkan {x} {w}.", "siap, {w} saya ingatkan {x}.",
                  "{w} nanti saya ingatkan {x}.", "tercatat, {w} saya ingatkan {x}.", "oke, {w} saya ingatkan {x}."], x=what, w=when)


def _timer(m):
    return _pick(["oke, timer {d}{x}. Nanti bunyi {w}.", "siap, {d}{x}, sampai {w}.", "timer {d}{x} jalan, bunyi {w}.", "{d}{x} ya, nanti bunyi {w}.",
                  "timer {d}{x} mulai, selesai {w}.", "baik, {d}{x}. Saya kabari {w}.", "timer {d}{x} sudah jalan, berbunyi {w}."],
                 d=m[1].strip(), x=m[2] or "", w=m[3])


def _clean_Schedule_names(raw: str) -> str:
    """Turn 'alarm (05.30)' -> 'alarm pukul 05.30', 'Bangun pagi (06.00)' -> 'alarm Bangun pagi pukul 06.00'."""
    def _one(piece: str) -> str:
        piece = piece.strip()
        m = re.fullmatch(r"(.+?)\s*\((\d{1,2}[.:]\d{2})\)", piece)
        if m:
            lbl, clk = m[1].strip(), m[2].replace(":", ".")
            if lbl.lower() == "alarm":
                return f"alarm pukul {clk}"
            return f"alarm {lbl} pukul {clk}"
        return piece
    parts = [_one(p) for p in raw.split(",")]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " dan " + parts[-1]


def _cancelled_timers(m):
    count = int(m[1])
    raw_names = m[2].strip()
    clean = _clean_Schedule_names(raw_names)
    if count == 1:
        return _pick(["{x} sudah saya batalkan.", "beres, {x} dibatalkan.", "oke, {x} tidak jadi berbunyi.",
                      "sudah, {x} saya matikan.", "{x} sudah saya hapus."], x=clean)
    return _pick(["{n} jadwal sudah saya batalkan: {x}.", "beres, {n} pengingat dibatalkan: {x}.",
                  "oke, {x} sudah saya batalkan semuanya."], n=count, x=clean)


# what the voice says first when someone wasn't understood; core.UNCLEAR_REPLY_RE and brain.NOT_UNDERSTOOD_RE must know each of them (a test checks)
UNCLEAR_RE = re.compile(rf"^Maaf,? ?(?:{re.escape(T)})?,? kurang jelas\. Maksudnya apa\?$", re.IGNORECASE)
UNCLEAR = ["Maaf, kurang jelas. Maksudnya apa?", "Maaf, tadi kurang jelas. Bisa diulang?", "Hmm, kurang jelas tadi. Coba sekali lagi?", "Hmm, maksudnya apa ya?",
           "Maaf, kurang paham. Maksudnya bagaimana?", "Maaf, aku belum menangkap maksudnya. Bisa diulang?",
           "Maaf, tadi terdengar kurang jelas. Coba sekali lagi?", "Hmm, aku kurang menangkap. Maksudnya apa?",
           "Maaf, bisa diulang? Tadi kurang tertangkap.", "Maaf, sepertinya aku salah dengar. Bisa diulang?",
           "Hmm, belum tertangkap jelas. Sekali lagi?", "Maaf, aku belum mengerti. Maksudnya apa?"]
UNCLEAR_AGAIN = ["Maaf, masih kurang jelas. Coba lebih pelan?", "Hmm, masih kurang jelas. Mungkin agak berisik?", "Maaf, kurang jelas lagi. Coba pakai kata lain?",
                 "Maaf, masih belum tertangkap. Coba dengan kalimat yang lebih pendek?",
                 "Hmm, masih belum jelas juga. Coba sedikit lebih dekat ke mikrofon?", "Maaf, aku masih belum menangkapnya. Coba diucapkan pelan-pelan?"]
UNCLEAR_AGAIN_SECONDS = 60
# said before an answer when the one before it was "kurang jelas" and this time it worked (core.after_unclear)
UNDERSTOOD_NOW = ["Nah, sekarang jelas.", "Oh, itu maksudnya.", "Oke, kali ini tertangkap.", "Siap, sekarang jelas.", "Baik, sekarang aku paham."]


def understood_now() -> str:
    return _pronouns(_pick(UNDERSTOOD_NOW))


# an exclamation alone, said to Digidaw (core.EXCLAIM_RE): "ya Allah" answered "Maaf, kurang paham" was no answer
_GLAD_RE = re.compile(r"^(?:alhamdulillah|masya ?allah|subhanallah|wah+|wow)\b", re.IGNORECASE)


def exclaimed(said: str, just_answered: bool = False) -> str:
    """The answer to "ya Allah" / "aduh" / "alhamdulillah" said to Digidaw: what happened, and right after its own answer whether that was wrong."""
    if _GLAD_RE.match(said.strip()):
        return _pronouns(_pick([f"Ada kabar baik, {T}?", f"Ikut senang, {T}. Ada apa?", f"Sepertinya ada yang menyenangkan, {T}?",
                                f"Wah, ada apa, {T}?"]))
    if just_answered:
        return _pronouns(_pick([f"Ada yang salah, {T}?", f"Kenapa, {T}? Yang tadi kurang pas?", f"Ada apa, {T}? Yang tadi belum benar?",
                                f"Yang tadi keliru, {T}? Bilang saja yang benar."]))
    return _pronouns(_pick([f"Ada apa, {T}?", f"Kenapa, {T}?", f"Iya, {T}? Ada apa?", f"Ada yang bisa aku bantu, {T}?", f"Ada masalah, {T}?"]))

def _ws_env_clean(summary: str) -> str:
    """Turn technical power profile tokens into smooth Indonesian for spoken workspace replies."""
    s = summary.replace("daya balanced", "daya seimbang").replace("daya power-saver", "daya hemat").replace("daya performance", "daya performa")
    return s.replace("; ", ", ")


def _ws_restored(m):
    name, detail = m[1], _ws_env_clean(m[2])
    return _pick([
        "ruang kerja {x} sudah siap: {d}.",
        "beres, ruang kerja {x} sudah dipulihkan — {d}.",
        "ruang kerja {x} aktif kembali: {d}.",
        "sip, sesi {x} sudah dibuka: {d}.",
        "oke, ruang kerja {x} sudah tertata: {d}.",
        "ruang kerja {x} berhasil dipulihkan: {d}.",
    ], x=name, d=detail)


def _ws_saved(m):
    name, verb, detail = m[1], m[2].lower(), m[3]
    if verb == "diperbarui":
        return _pick([
            "ruang kerja {x} sudah diperbarui: {d}.",
            "beres, isi ruang kerja {x} sudah di-update: {d}.",
            "sip, snapshot {x} sudah diperbarui: {d}.",
            "ruang kerja {x} sudah saya perbarui: {d}.",
        ], x=name, d=detail)
    return _pick([
        "ruang kerja {x} sudah tersimpan: {d}.",
        "beres, ruang kerja {x} saya simpan: {d}.",
        "sip, sesi {x} sudah direkam: {d}.",
        "oke, ruang kerja {x} siap dipakai lagi kapan saja: {d}.",
        "ruang kerja {x} sudah masuk daftar simpanan: {d}.",
    ], x=name, d=detail)


def _ws_deleted(m):
    name = m[1]
    return _pick([
        "ruang kerja {x} sudah dihapus.",
        "beres, ruang kerja {x} sudah saya hapus.",
        "sip, sesi {x} sudah dibuang dari daftar.",
        "oke, ruang kerja {x} sudah tidak ada lagi.",
        "ruang kerja {x} berhasil dihapus.",
    ], x=name)


def _kb_light(m):
    act = m[1].lower()
    if "mati" in act:
        if "sudah mati" in act:
            return _pick(["lampu keyboard memang sudah mati.", "lampu keyboard-nya dari tadi sudah mati.", "sudah padam kok lampu keyboard-nya."])
        return _pick(["lampu keyboard sudah dimatikan.", "oke, lampu keyboard mati.", "beres, lampu keyboard saya matikan.",
                      "lampu keyboard padam dulu ya.", "sudah, lampu keyboard dimatikan."])
    if "sudah menyala" in act:
        return _pick(["lampu keyboard memang sudah menyala.", "lampu keyboard-nya sudah nyala kok.", "sudah menyala dari tadi lampu keyboard-nya."])
    return _pick(["lampu keyboard sudah menyala.", "oke, lampu keyboard nyala lagi.", "beres, lampu keyboard saya hidupkan.",
                  "lampu keyboard sudah saya nyalakan.", "sip, lampu keyboard nyala."])


def _power_mode(m):
    mode = m[1].strip()
    return _pick([
        "mode daya sekarang {m}.",
        "siap, laptop masuk mode {m}.",
        "beres, daya diatur ke mode {m}.",
        "oke, sekarang pakai mode daya {m}.",
        "mode daya sudah berpindah ke {m}.",
        "sip, daya laptop disetel {m}.",
    ], m=mode)


def _sound_mute(m):
    muted = m[1].lower() == "dimatikan"
    if muted:
        return _pick(["suaranya saya bisukan.", "oke, suara dimatikan.", "beres, audio di-mute dulu.",
                      "suara sudah saya senyapkan.", "sip, suara mati dulu ya.", "audio dibisukan."])
    return _pick(["suara sudah nyala lagi.", "oke, suara dinyalakan kembali.", "beres, audio aktif lagi.",
                  "suaranya sudah kembali terdengar.", "sip, audio tidak dibisukan lagi.", "suara aktif lagi."])


REWRITES = [(re.compile(p + rf",? ?(?:{re.escape(T)})?[.?]?$", re.IGNORECASE), fn) for p, fn in [
    (r"^Lampu keyboard (saya matikan|sudah mati|saya nyalakan lagi|saya nyalakan|sudah menyala)", _kb_light),
    (r"^(Lampu(?: [\w ]+?)?) sekarang (.+?)", _lamp_colour),
    (r"^(Lampu(?: [\w ]+?)?) menyala", _lamp_on),
    (r"^(Lampu(?: [\w ]+?)?) dimatikan", _lamp_off),
    (r"^(Lampu(?: [\w ]+?)?) mode (\w+): (.+?)", _lamp_mode),
    (r"^Kecerahan (lampu(?: [\w ]+?)?) (\d+) persen", _lamp_bright),
    (r"^Timer ((?:\d+ jam ?)?(?:\d+ menit ?)?(?:\d+ detik)?|beberapa detik)( untuk .+?)? diset, berbunyi (.+?)", _timer),
    (r"^Alarm (\d\d\.\d\d.*?) diset", lambda m: _pick(["alarm {x} siap.", "oke, alarm {x}.", "alarm {x} sudah dipasang.", "alarm {x} sudah saya pasang.",
                                                        "alarm {x} aktif.", "beres, alarm {x}.", "alarm pukul {x} sudah siap."], x=m[1])),
    (r"^Alarm dimatikan", lambda m: _pick(["alarmnya sudah mati.", "oke, alarm dimatikan.", "alarm mati.", "alarm sudah saya matikan.",
                                           "alarmnya saya matikan.", "sudah, alarm mati."])),
    (r"^(\d+) dibatalkan: (.+?)", _cancelled_timers),
    (r"^Saya kabari kalau (.+?)", lambda m: _pick(["siap, nanti langsung saya kabari begitu {x}.", "beres, saya pasang mata untuk {x}.",
                                                   "tenang, begitu {x} langsung saya beri tahu.", "oke, saya jagakan — nanti saya kabari kalau {x}."], x=m[1])),
    (r"^Baik(?:,? ?" + re.escape(T) + r")?\. Saya kabari kalau (.+?)",
     lambda m: _pick(["siap, nanti langsung saya kabari begitu {x}.", "beres, saya pasang mata untuk {x}.",
                      "tenang, begitu {x} langsung saya beri tahu.", "oke, saya jagakan — nanti saya kabari kalau {x}."], x=m[1])),
    (r"^Siap(?:,? ?" + re.escape(T) + r")?\. (.+?) saya catat (.+?)",
     lambda m: _pick(["sip, {x} sudah masuk agenda {d}.", "beres, {x} saya catat untuk {d}.",
                      "oke, {x} tersimpan di jadwal {d}.", "tercatat, {x} untuk {d}."], x=m[1], d=m[2])),
    (r"^Saya ingatkan '(.+?)' (.+?)", _reminder_set),
    (r"^Sekarang pukul (\d\d\.\d\d)", lambda m: _pick(["jam {t}.", "sekarang jam {t}.", "sudah jam {t}.", "pukul {t}.", "sekarang pukul {t}.",
                                                       "jam {t} sekarang."], t=m[1])),
    (r"^RAM terpakai ([\d,]+) dari ([\d,]+) GB, (\d+) persen", lambda m: _pick(["RAM terpakai {a} dari {b} GB, {p} persen.", "{a} dari {b} GB, {p} persen.", "RAM-nya {p} persen, {a} dari {b} GB.", "memori terpakai {a} dari {b} GB, sekitar {p} persen."], a=m[1], b=m[2], p=m[3])),
    (r"^CPU (\d+) persen(, \d+ derajat)?", lambda m: _pick(["CPU {n} persen{h}.", "CPU-nya {n} persen{h}.", "Prosesornya {n} persen{h}.", "beban CPU {n} persen{h}."], n=m[1], h=m[2] or "")),
    (r"^GPU (.+?) dipakai (\d+) persen, VRAM ([\d,]+) dari ([\d,]+) GB(, \d+ derajat)?", lambda m: _pick(["{x} dipakai {n} persen, VRAM {a} dari {b} GB{h}.", "GPU {n} persen, VRAM {a} dari {b} GB{h}.", "{x}-nya {n} persen, VRAM {a} dari {b} GB{h}."], x=m[1], n=m[2], a=m[3], b=m[4], h=m[5] or "")),
    (r"^Baterai (\d+) persen, ([^,]+?)(?:, cukup sekitar (.+?))?", _battery),
    (rf"^Internet (lambat|cukup|kencang)(?:,? ?{re.escape(T)})?: unduh sekitar (\d+) megabit per detik, respons (\d+) milidetik", _internet),
    (r"^Semua normal", lambda m: _pick(["semua normal.", "semua aman.", "aman semua kok.", "kondisinya normal.", "semuanya baik.",
                                        "tidak ada masalah."])),
    (r"^Laptop sudah menyala (.+?)", lambda m: _pick(["laptop sudah menyala {d}.", "udah nyala selama {d}.", "total nyalanya {d}.",
                                                      "laptop menyala sejak {d} yang lalu."], d=m[1])),
    (r"^Kipas saya atur ke (\d+) persen", _fan),
    (r"^Kipas kembali otomatis", lambda m: _pick(["kipas kembali otomatis.", "kipas aku kembalikan ke mode otomatis.", "oke, kipas otomatis lagi.",
                                                  "kipas sudah diatur otomatis lagi.", "kipas saya serahkan ke mode otomatis."])),
    (r"^Menampilkan HUD", _hud),
    (r"^HUD saya sembunyikan", lambda m: _pick(["HUD saya sembunyikan.", "HUD-nya saya simpan dulu.", "oke, HUD disembunyikan.", "HUD sudah saya tutup.",
                                                "HUD disembunyikan dulu."])),
    (r"^Menampilkan daftar perintah lengkap Digidaw", lambda m: _pick(["ini daftar perintah lengkapnya.", "daftar perintah sudah muncul.",
                                                                       "ini panduan perintahnya.", "daftar perintahnya sudah di layar.",
                                                                       "silakan, ini semua perintahnya.", "daftar perintah sudah terbuka.",
                                                                       "ini kumpulan perintah Digidaw.", "daftar perintah siap dilihat."])),
    (r"^Daftar perintah sudah saya tutup", lambda m: _pick(["daftar perintah sudah ditutup.", "oke, daftar perintahnya aku tutup.", "beres, jendela perintah ditutup.",
                                                            "daftar perintah saya tutup.", "sip, jendela daftar perintah sudah tertutup."])),
    (r"^(?:Membuka|Menampilkan) pengelola catatan", lambda m: _pick(["catatannya sudah saya buka.", "ini pengelola catatannya.", "jendela catatan sudah di layar.",
                                                                     "silakan, catatannya sudah siap.", "pengelola catatan sudah terbuka.",
                                                                     "ini catatan-catatannya.", "jendela catatan sudah muncul.", "catatannya sudah tampil."])),
    (r"^Saya tetap mendengarkan", lambda m: _pick(["saya tetap mendengarkan.", "tetap saya dengarkan kok.", "saya tetap dengar.", "aku masih mendengarkan."])),
    (r"^Saya sudah mendengarkan", lambda m: _pick(["saya sudah aktif kok.", "tenang, saya sudah mendengarkan dari tadi.", "iya, saya sudah aktif dan siap.",
                                                   "sudah aktif kok, ada yang bisa dibantu?", "saya memang sedang menyimak."])),
    (r"^Saya (?:mendengarkan lagi|aktif dan mendengarkan)", lambda m: _pick(["siap, saya aktif lagi.", "saya kembali mendengarkan.", "kembali siaga, silakan.",
                                                                            "oke, saya aktif kembali.", "hadir, ada yang mau dikerjakan?",
                                                                            "siap mendengarkan lagi.", "saya sudah aktif, silakan bicara.",
                                                                            "aku kembali menyimak.", "aktif lagi, ada yang bisa dibantu?",
                                                                            "siap, telinga pasang penuh lagi."])),
    (r"^Pemutar YouTube ditutup", lambda m: _pick(["pemutarnya sudah ditutup.", "oke, YouTube-nya saya tutup.", "pemutar YouTube ditutup.",
                                                   "YouTube-nya sudah saya tutup."])),
    (r"^Lagu berikutnya", _next_song),
    (r"^Lagu sebelumnya", _prev_song),
    (r"^(Maju|Mundur) (.+?)", _media_seek),
    (r"^Melompat ke (.+?)", lambda m: _pick(["langsung ke {t}.", "oke, lompat ke {t}.", "loncat ke {t}.", "sudah di {t}."], t=m[1])),
    (r"^Memutar ulang dari awal", lambda m: _pick(["diputar ulang dari awal.", "oke, mulai dari awal lagi.", "ulang dari awal ya.", "kembali ke awal."])),
    (r"^Iklan dilewati", lambda m: _pick(["iklannya sudah dilewati.", "beres, iklannya diskip.", "oke, iklan lewat.", "iklannya saya lewati."])),
    (r"^Tidak ada media yang sedang diputar", _no_media),
    (r"^Tidak ada media yang bisa dilanjutkan", lambda m: _pick(["belum ada musik yang bisa dilanjutkan.", "tidak ada lagu yang sedang dijeda.",
                                                                 "belum ada lagu yang terhenti.", "tidak ada yang bisa dilanjutkan."])),
    (r"^([^\n,.]{2,70}?) saya simpan sebagai lagu favorit", lambda m: _pick(["{x} masuk daftar favorit.", "sip, {x} aku simpan jadi favorit.", "oke, {x} ditandai favorit.",
                                                                              "{x} sekarang jadi lagu favorit."], x=song_title(m[1]))),
    (r"^Layar saya (nyalakan|matikan)", _screen_power),
    (r"^Wi-?Fi (menyala|dimatikan)", _wifi_power),
    (r"^Disambungkan ke yang mana", _bt_which),
    (r"^Yang dikenal: (.+?)", _bt_list),
    (r"^Bluetooth (menyala|dimatikan|mati)", _bt_power),
    (r"^Bluetooth terputus", lambda m: _pick(["Bluetooth terputus.", "sambungan Bluetooth dilepas.", "oke, Bluetooth diputus.", "Bluetooth sudah terputus."])),
    (r"^([^\n,.]{2,45}?) (?:memang )?sudah (tersambung|terputus)", _bt_already),
    (r"^([^\n,.]{2,45}?) (tersambung|terputus)", _bt_device),
    (r"^Tidak ada jadwal (.+?)", lambda m: _pick(["belum ada jadwal {x}.", "jadwal {x} masih kosong.", "kosong, belum ada acara {x}.",
                                                  "{x} belum ada acara."], x=m[1])),
    (r"^Belum ada catatan", lambda m: _pick(["catatan masih kosong.", "belum ada catatan.", "belum ada catatan yang tersimpan.", "catatannya masih kosong."])),
    (r"^Sudah saya catat", lambda m: _pick(["oke, sudah aku catat.", "sip, masuk catatan.", "tersimpan di catatan.", "sudah tercatat.",
                                            "catatannya sudah saya simpan.", "beres, tercatat."])),
    (r"^Sudah saya tambahkan ke catatan terakhir", lambda m: _pick(["sudah aku tambahkan ke catatan terakhir.", "oke, masuk ke catatan terakhir.", "sip, catatan terakhir sudah ditambah.",
                                                                    "catatan terakhir sudah saya tambah."])),
    (r"^Buka apa", lambda m: _pick(["buka apa?", "mau buka apa?", "yang mana yang dibuka?", "mau dibukakan apa?", "aplikasi apa yang dibuka?"])),
    (r"^Cari apa", lambda m: _pick(["cari apa?", "mau cari apa?", "topiknya apa?", "mau dicarikan apa?", "yang dicari apa?"])),
    (r"^Putar lagu apa", lambda m: _pick(["mau putar lagu apa?", "putar lagu apa?", "lagu apa yang mau disetel?", "mau dengar lagu apa?",
                                          "lagunya apa?"])),
    (r"^Pindah ke mana", lambda m: _pick(["pindah ke mana?", "mau pindah ke mana?", "workspace atau jendela mana?", "ke jendela mana?"])),
    (r"^Tutup apa", lambda m: _pick(["tutup apa?", "mau tutup yang mana?", "yang mana yang ditutup?", "mau ditutup apa?"])),
    (r"^Acaranya apa dan kapan", lambda m: _pick(["acaranya apa dan kapan?", "mau catat acara apa, tanggal berapa?", "sebutkan acara sama waktunya ya.",
                                                  "acara apa, dan kapan?"])),
    (r"^Acaranya apa", lambda m: _pick(["acaranya apa?", "mau catat acara apa?", "nama acaranya apa?", "acara apa yang dicatat?"])),
    (r"^Baik(?:,? ?" + re.escape(T) + r")?,? tidak jadi", lambda m: _pick(["oke, tidak jadi.", "ya sudah, tidak jadi.", "baik, batal.", "oke, dibatalkan.",
                                                                           "baik, tidak saya jalankan.", "siap, batal."])),
    (r"^Sama-sama", lambda m: _pick(["sama-sama.", "santai saja.", "iya, sama-sama.", "dengan senang hati.", "kapan saja.",
                                     "sama-sama, senang bisa membantu.", "tidak masalah.", "senang bisa bantu.", "terima kasih kembali.",
                                     "sama-sama, itu sudah tugasku."])),
    (r"^Baik", lambda m: _pick(["oke.", "siap.", "baik.", "beres.", "dimengerti.", "sip.", "mengerti.", "oke, siap."])),
    (r"^Semua teks disalin", lambda m: _pick(["semua teks sudah disalin.", "disalin semuanya.", "oke, semua teks tersalin.", "semuanya sudah saya salin."])),
    (r"^Disalin", lambda m: _pick(["disalin.", "sudah saya salin.", "oke, tersalin.", "sudah tersalin."])),
    (r"^Ditempel", lambda m: _pick(["ditempel.", "sudah saya tempel.", "sudah tertempel."])),
    (r"^Disimpan", lambda m: _pick(["disimpan.", "sudah tersimpan.", "oke, tersimpan.", "sudah saya simpan."])),
    (r"^Mencari '(.+?)' di Google(?: lewat \w+)?",
     lambda m: _pick(["ini hasil Google untuk {q}.", "hasil pencarian {q} sudah terbuka.", "oke, aku carikan {q} di Google.",
                      "hasil Google untuk {q} sudah terbuka.", "ini yang ditemukan Google untuk {q}."], q=m[1])),
    (r"^Error saat menjalankan (\w+): (.+?)", _failed),
    (r"^Menampilkan hasil pencarian (YouTube|Google) untuk (.+?)",
     lambda m: _pick(["ini hasil pencarian {s} untuk {q}.", "hasil {s} untuk {q} sudah muncul.", "oke, ini yang ada di {s} untuk {q}.",
                      "pencarian {s} untuk {q} sudah di layar."], s=m[1], q=m[2])),
    (r"^Membuka screenshot terakhir", lambda m: _pick(["screenshot terakhir saya buka.", "oke, ini hasil screenshot terakhirnya.", "ini hasil screenshotnya.",
                                                       "screenshot terakhir sudah terbuka."])),
    (r"^Screenshot tersimpan di folder (\w+)( dan sudah disalin ke clipboard)?",
     lambda m: _pick(["screenshot tersimpan di {f}{c}.", "sudah saya ambil, tersimpan di folder {f}{c}.", "screenshot-nya ada di folder {f}{c}.",
                      "layar sudah saya potret, tersimpan di {f}{c}."], f=m[1], c=", sudah disalin juga" if m[2] else "")),
    (r"^Agenda saya buka", lambda m: _pick(["agenda saya buka.", "ini agendanya.", "agenda sudah terbuka.", "agendanya sudah di layar.",
                                           "ini daftar agendanya.", "jendela agenda sudah siap.", "kalender agendanya sudah terbuka.",
                                           "agenda sudah muncul di layar."])),
    (r"^Belum ada acara yang tercatat", lambda m: _pick(["belum ada acara yang tercatat.", "masih kosong, belum ada acara.", "belum ada acara apa pun.",
                                                         "acaranya masih kosong."])),
    (r"^Ada (\d+) acara, terdekat (.+?)", lambda m: _pick(["ada {n} acara, terdekat {x}.", "{n} acara tercatat, yang terdekat {x}.",
                                                            "ada {n} acara, paling dekat {x}.", "total {n} acara, yang paling dekat {x}."], n=m[1], x=m[2])),
    (r"^Agenda saya tutup", lambda m: _pick(["agenda saya tutup.", "agendanya sudah ditutup.", "beres, agenda ditutup.", "agenda sudah tertutup.",
                                            "jendela agenda sudah saya tutup.", "sip, agenda ditutup."])),
    (r"^Ruang kerja (.+?) dipulihkan(?:, " + re.escape(T) + r")?: (.+?)", _ws_restored),
    (r"^Ruang kerja (.+?) sudah (disimpan|diperbarui)(?:, " + re.escape(T) + r")?: (.+?)", _ws_saved),
    (r"^Ruang kerja (.+?) sudah dihapus", _ws_deleted),
    (r"^Semua (\d+) ruang kerja tersimpan sudah dihapus",
     lambda m: _pick(["semua {n} ruang kerja tersimpan sudah dihapus.", "beres, {n} ruang kerja sudah dibersihkan semuanya.",
                      "oke, seluruh {n} ruang kerja tersimpan sudah saya hapus."], n=m[1])),
    (r"^Suara (dimatikan|dinyalakan kembali)", _sound_mute),
    (r"^Mode daya sekarang (.+?)", _power_mode),
    (r"^Suara sekarang keluar lewat (.+?)",
     lambda m: _pick(["audio pindah ke {x}.", "suara sekarang lewat {x}.", "beres, keluaran suara pakai {x}.",
                      "oke, suara diarahkan ke {x}."], x=m[1])),
    (r"^Tersambung ke Wi-?Fi (.+?)",
     lambda m: _pick(["sudah tersambung ke Wi-Fi {x}.", "sip, nyambung ke {x}.", "oke, sudah konek ke Wi-Fi {x}.",
                      "berhasil terhubung ke {x}."], x=m[1])),
    (r"^Sudah diklik", lambda m: _pick(["sudah diklik.", "beres, sudah saya klik.", "oke, diklik.", "sip, sudah diklik."])),
    (r"^Oke, saya klik yang itu", lambda m: _pick(["oke, saya klik yang itu.", "siap, saya klik yang itu."])),
    (r"^Oke, saya klik", lambda m: _pick(["oke, saya klik.", "siap, saya klik.", "sebentar, saya klik."])),
    (r"^Layar penuh(?: YouTube)? diubah", lambda m: _pick(["layar penuh diubah.", "oke, layar penuh.", "sudah layar penuh."])),
    (r"^Mode gestur tangan aktif \((absolut|relatif)\)", lambda m: _pick(["mode gestur {x} aktif.", "siap, mode gestur {x} nyala.", "mouse tangan mode {x} aktif."], x=m[1])),
    (r"^Mode gestur dimatikan", lambda m: _pick(["mode gestur dimatikan.", "kamera gestur sudah mati.", "oke, mode gestur mati."])),
    (r"^Pindah ke workspace kosong", lambda m: _pick(["masuk ke workspace kosong.", "sudah di ruang kosong.", "oke, ini workspace kosong.",
                                                      "pindah ke workspace kosong, silakan."])),
    (r"^Anda sudah di workspace (\d+)", lambda m: _pick(["kita memang sudah di workspace {n}.", "sekarang sudah di workspace {n} kok.",
                                                        "sudah berada di workspace {n}."], n=m[1])),
    (r"^(.+?) dimaksimalkan", lambda m: _pick(["{x} sudah dimaksimalkan.", "beres, {x} dibesarkan penuh.", "{x} sudah penuh di layar.",
                                               "oke, {x} dimaksimalkan."], x=page_name(m[1]))),
    (r"^(.+?) ditampilkan layar penuh", lambda m: _pick(["{x} sekarang layar penuh.", "oke, {x} masuk mode layar penuh.",
                                                         "beres, {x} sudah fullscreen."], x=page_name(m[1]))),
    (r"^(.+?) dikembalikan", lambda m: _pick(["{x} kembali ke ukuran normal.", "oke, ukuran {x} dikembalikan.", "beres, {x} normal lagi."], x=page_name(m[1]))),
    (r"^(.+?) dipindah ke (kiri|kanan) layar", lambda m: _pick(["{x} saya geser ke {s} layar.", "beres, {x} di sisi {s}.",
                                                                "oke, {x} sudah di sebelah {s}."], x=page_name(m[1]), s=m[2])),
    (r"^Musik akan saya hentikan dalam (.+?)",
     lambda m: _pick(["musik akan saya hentikan dalam {t}.", "{t} lagi musiknya saya hentikan.", "oke, musiknya berhenti sendiri dalam {t}.",
                      "nanti setelah {t} musiknya saya matikan.", "baik, musik saya hentikan {t} lagi."], t=m[1])),
    (r"^Pengelola skrip saya buka", lambda m: _pick(["pengelola skrip saya buka.", "ini pengelola skripnya.", "pengelola skrip sudah terbuka.",
                                                     "jendela pengelola skrip sudah di layar.", "silakan, daftar skripnya sudah siap."])),
    (r"^Rutinitas (\w+) sudah jalan", lambda m: _pick(["rutinitas {x} sudah jalan.", "mode {x} sudah berjalan.", "rutinitas {x} sudah saya jalankan.",
                                                       "semua langkah mode {x} sudah jalan."], x=m[1])),
    (r"^Tidak ada aplikasi '(.+?)' yang sedang berjalan",
     lambda m: _pick(["{x} sedang tidak berjalan.", "tidak ada {x} yang sedang jalan.", "{x} memang tidak sedang terbuka."], x=brand(m[1]))),
    (r"^Jendela '(.+?)' tidak ditemukan",
     lambda m: _pick(["jendela {x} tidak ketemu.", "saya tidak menemukan jendela {x}.", "jendela {x} tidak ada."], x=brand(m[1]))),
    (r"^Membuka (.+?)(?: di \w+)?", _open),
    (r"^(?!Tab )(.+?) sudah ditutup(?: paksa tanpa konfirmasi)?", _closed),
    (r"^Pindah ke workspace (\d+)", _workspace),
    (r"^Volume diatur ke (\d+) persen", _volume),
    (r"^Kecerahan layar diatur ke (\d+) persen", _brightness),
    (r"^Tab (.+?) sudah ditutup", _tab_closed),
    (r"^Beralih ke (?:tab )?(.+?)", _switched),
    (r"^Memutar (.+?)( dalam mode mix)?", _playing),
    (r"^Tidak ada jendela '(.+?)' yang terbuka", _no_window),
    (r"^(.+?) dipindah ke workspace (\d+)", _moved),
    (r"^Melanjutkan pemutaran", _resumed),
    (r"^Media di-pause", _paused),
    (r"^Teks sudah saya ketik", lambda m: _pick(["sudah saya ketik.", "beres, sudah diketik.", "sudah tertulis.", "teksnya sudah saya ketik."])),
    (r"^Mikrofon sistem dinyalakan kembali", lambda m: _pick(["mikrofon nyala lagi.", "mikrofon sudah aktif.", "mikrofon sudah saya nyalakan lagi."])),
    (r"^Mode jangan ganggu aktif\. Notifikasi disenyapkan", lambda m: _pick(["mode jangan ganggu aktif.", "notifikasi saya senyapkan.",
                                                                             "notifikasi dibisukan dulu.", "mode jangan ganggu sudah nyala."])),
    (r"^Mode jangan ganggu dimatikan", lambda m: _pick(["mode jangan ganggu dimatikan.", "notifikasi aktif lagi.", "notifikasi sudah bisa masuk lagi."])),
]]
# a reply that already sounds natural is left alone; these only drop the stiff ", KING." / "KING, " parts
# every place the title sits in a reply ("..., KING." / "KING, ..." / "Halo KING!" / "— KING —"); removed, then put
# back at most once by the title policy
TITLE_ANY = re.compile(rf"(?:,\s*|\s+)\b{re.escape(T)}\b(?=\s*[,.!?;:—–-]|\s*$)|^\s*{re.escape(T)}\b[,!]?\s*", re.IGNORECASE)
# ...but not where it is part of the sentence: "aku di sini untuk Tuan." / "kalau Tuan, ..." (with "Tuan" said instead of "kamu", 21 Nov, these
# lost their last word: "aku di sini untuk.")
TITLE_KEPT_AFTER = frozenset(
    "untuk dengan pada kepada bersama bagi buat dari oleh ke punya milik tentang seperti daripada "
    "bantu membantu temani menemani ingatkan mengingatkan tunggu menunggu kabari mengabari hubungi menghubungi layani melayani "
    "dukung mendukung jaga menjaga kenal mengenal ajak mengajak beritahu memberitahu beri memberi sapa menyapa bangunkan membangunkan "
    "dengar mendengar mendengarkan panggil memanggil mengerti memahami percaya temui menemui doakan mendoakan ganggu mengganggu "
    "kalau jika bila apakah semoga agar supaya biar bahwa saat ketika selama sementara asal karena sebelum setelah sesudah sampai hingga tanpa".split())


def strip_title(text: str) -> str:
    """The title taken out where it sits as a title ("Oke, Tuan." / "Tuan, ..."), kept where it is part of the sentence ("untuk Tuan.")."""
    def cut(m):
        if m.start() > 0 and not m[0].startswith(","):
            before = re.search(r"([\w-]+)\W*$", text[:m.start()])
            if before and before[1].lower() in TITLE_KEPT_AFTER:
                return m[0]
        return ""
    return TITLE_ANY.sub(cut, text)
# "aku/kamu" vs "saya/Anda": one consistent way of speaking (config.ADDRESS_STYLE)
TO_FORMAL = [(r"\bkamu\b", "Anda"), (r"\bkau\b", "Anda"), (r"\bengkau\b", "Anda"), (r"\baku\b", "saya"),
             (r"\bAku\b", "Saya"), (r"\bKamu\b", "Anda")]
TO_CASUAL = [(r"\bAnda\b", "kamu"), (r"\banda\b", "kamu"), (r"\bsaya\b", "aku"), (r"\bSaya\b", "Aku")]
ROBOTIC_LEADS = re.compile(r"^(?:Tentu(?: saja)?[,!.]\s*|Baiklah[,!.]\s*|Berikut (?:adalah |ini )?|(?:Wa)?duh[,!.]\s*|"
                           r"Aduh[,!.]\s*)", re.IGNORECASE)


# Said when commands come one after another (the third within half a minute): the thing itself and no more. Someone who gives five
# orders in a row doesn't want five sentences back (16:51 on 16 Nov: timer, pengingat, HUD, terminal, bluetooth, each answered in full).
TERSE = {
    _open: lambda m: ["oke, {x}.", "{x} siap.", "{x} terbuka.", "ini {x}.", "{x} sudah siap."],
    _closed: lambda m: ["semua aplikasi ditutup.", "oke, semua ditutup."] if (m and re.fullmatch(r"semua(?: aplikasi| jendela(?: aplikasi)?)?", str(m[1]).lower().strip())) else ["{x} ditutup.", "oke, {x} ditutup.", "{x} tertutup."],
    _workspace: lambda m: ["workspace {n}.", "oke, workspace {n}.", "ke workspace {n}."],
    _volume: lambda m: ["volume {n} persen.", "suara {n} persen.", "volume jadi {n}."],
    _brightness: lambda m: ["layar {n} persen.", "kecerahan {n} persen.", "terang {n} persen."],
    _lamp_colour: lambda m: ["lampu {c}.", "oke, {c}.", "sudah {c}.", "{c}, siap."],
    _lamp_on: lambda m: ["lampu nyala.", "oke, lampu nyala.", "lampu menyala.", "lampu hidup."],
    _lamp_off: lambda m: ["lampu mati.", "oke, lampu mati.", "lampu padam.", "lampu dimatikan."],
    _lamp_mode: lambda m: ["mode {x}.", "oke, mode {x}.", "mode {x} aktif."],
    _lamp_bright: lambda m: ["lampu {n} persen.", "terangnya {n} persen.", "terang {n} persen."],
    _fan: lambda m: ["kipas {n} persen.", "putaran {n} persen."], _hud: lambda m: ["HUD terbuka.", "oke, HUD.", "HUD siap."],
    _next_song: lambda m: ["lagu berikutnya.", "oke, berikutnya.", "lagu selanjutnya.", "ganti lagu."],
    _prev_song: lambda m: ["lagu sebelumnya.", "oke, sebelumnya.", "lagu tadi."],
    _resumed: lambda m: ["lanjut ya.", "musik lanjut.", "jalan lagi."], _paused: lambda m: ["oke, dijeda.", "musik dijeda.", "jeda dulu."],
    _switched: lambda m: ["{x} di depan.", "oke, {x}.", "ini {x}."],
    _moved: lambda m: ["{x} ke workspace {n}.", "oke, {x} ke workspace {n}."], _tab_closed: lambda m: ["tab ditutup.", "oke, tab ditutup.", "tab tertutup."],
    _bt_device: lambda m: ["{x} {s}.", "oke, {s}."], _bt_power: lambda m: ["Bluetooth {s}."],
    _screen_power: lambda m: ["layar {s}.", "oke, layar {s}."], _media_seek: lambda m: ["{d} {t}.", "oke, {d} {t}."],
    _battery: lambda m: ["baterai {n} persen."],
}
# (21 Nov: "Terminal.", "Nyala.", "Suara 15.", "Dipindah.": the thing alone sounded clipped, not like someone helping; the short forms keep
# their subject now)
# Said when it is what the user does around this hour on most days (mind.is_usual), once a day for each: an assistant that knows you
USUAL = {
    _lamp_colour: lambda m: ["{l} {c}, seperti biasa.", "seperti biasa, {l} jadi {c}.", "{c} seperti biasa.", "{c} lagi, seperti biasanya.",
                             "seperti biasa jam segini, {l} {c}."],
    _lamp_mode: lambda m: ["mode {x} seperti biasa.", "seperti biasa, mode {x}.", "{l} mode {x}, seperti biasa.", "mode {x} lagi, seperti biasanya.",
                           "seperti biasa jam segini, mode {x}."],
    _fan: lambda m: ["kipasnya {n} persen seperti biasa.", "{n} persen, seperti biasa.", "kipas {n} persen, seperti biasanya."],
    _open: lambda m: ["{x}, seperti biasa.", "{x} seperti biasa jam segini.", "seperti biasa, {x}.", "{x} lagi, seperti biasanya.",
                      "jam segini memang waktunya {x}."],
}


def _values(fn, m) -> dict:
    """The words a short or "as usual" form is filled with, from the match of that reply."""
    if fn in (_open,):
        site = _site_name(m[1])
        return {"x": brand(site.split(".")[0] if "." in site and site.split(".")[0].lower() in BRANDS else site)}
    if fn is _closed:
        names = [brand(n) for n in re.split(r",\s*", m[1]) if "crashpad" not in n and "helper" not in n.lower()]
        return {"x": " dan ".join(dict.fromkeys(names)) or brand(m[1])}
    if fn in (_switched, _tab_closed):
        return {"x": page_name(m[1])}
    if fn is _moved:
        return {"x": page_name(m[1]), "n": m[2]}
    if fn is _lamp_colour:
        return {"l": _the_lamp(m[1]), "c": m[2]}
    if fn is _lamp_mode:
        return {"l": _the_lamp(m[1]), "x": m[2]}
    if fn is _lamp_bright:
        return {"n": m[2]}
    if fn in (_workspace, _volume, _brightness, _fan, _battery):
        return {"n": m[1]}
    if fn is _bt_device:
        return {"x": m[1], "s": m[2].lower()}
    if fn is _bt_power:
        return {"s": m[1].lower()}
    if fn is _screen_power:
        return {"s": "nyala" if m[1].lower() == "nyalakan" else "mati"}
    if fn is _media_seek:
        return {"d": m[1].lower(), "t": m[2]}
    return {}


INTERJECTION = re.compile(r"^(?:siap|oke|baik|beres|hmm|ini dia|ini|nih|sudah|sekarang|ke|sip|selesai|silakan|tercatat|kita|warna|suasana|"
                          r"terhubung|terang|kecerahan|putaran|kecepatan|sambungan|jendela)\b|\bsiap\b", re.IGNORECASE)
# only these can take "Oke, " in front: "Oke, sama-sama" and "Oke, jam 20.30" were silly. (Deeds: "Oke, lampunya merah" is how one says it)
WITH_OPENER = {_open, _closed, _moved, _tab_closed, _lamp_colour, _lamp_on, _lamp_off, _lamp_mode, _volume, _workspace, _next_song, _fan}


def song_title(title: str) -> str:
    """A title that sounds good spoken: '(Official Music Video)', '[4K]', '| Lyrics' and hashtags go, long ones are
    cut at a word boundary."""
    t = re.sub(r"\s*[\(\[][^\)\]]*(?:official|video|audio|lyric|lirik|mv|hd|4k|visuali[sz]er|live|remaster)[^\)\]]*[\)\]]",
               "", title, flags=re.IGNORECASE)
    t = re.sub(r"\[\s*([^\]]*?)\s*\]", r"\1", t)                                 # "Consume [ feat.Goon Des Garcons ]": the brackets were read out
    t = re.sub(r"\b(feat|ft)\.(?=\S)", r"\1. ", t)
    t = re.split(r"\s+[|]\s+|\s+#", t)[0]
    t = re.sub(r"\s+-\s+YouTube$", "", t).strip(" -|,?!")
    if len(t) > 60:
        t = t[:60].rsplit(" ", 1)[0].rstrip(",;:-")
        t = re.sub(r"\s+(?:in|di|the|and|dan|of|full|ft|feat|-)$", "", t, flags=re.IGNORECASE)
    return t or title[:60]


def _part(text: str, first: bool, style: str = "") -> str:
    """One sentence of a reply in natural words. style: "terse" (commands in a row), "usual" (what the user does at this hour)."""
    for pattern, fn in REWRITES:
        m = pattern.match(text.strip())
        if m:
            special = (TERSE if style == "terse" else USUAL if style == "usual" else {}).get(fn)
            if special:
                sentence = random.choice(special(m)).format(**_values(fn, m))
                return sentence[:1].upper() + sentence[1:]
            sentence = fn(m)
            opener = random.choice(OPENERS) if first and fn in WITH_OPENER and not INTERJECTION.search(sentence) else ""
            sentence = opener + sentence
            return sentence[:1].upper() + sentence[1:]
    return _swap_opener(text.strip()) if first else text.strip()


# An opener that only says "understood" is one of three: "Baik, lampu dan layar aku matikan" may as well begin with "Oke," or "Siap,"
# (in the log until 21 Nov, 49 replies began with "Baik" and 93 with "Oke"). Only at the very start, and only before more words.
SWAP_OPENER_RE = re.compile(r"^(Baik|Oke|Siap)(,\s+|\.\s+)(?=\S)")
SWAPPED_OPENERS = ("Baik", "Oke", "Siap")


def _swap_opener(text: str) -> str:
    found = SWAP_OPENER_RE.match(text)
    return f"{random.choice(SWAPPED_OPENERS)}{found[2]}{text[found.end():]}" if found else text


def _wants_title(reply: str) -> bool:
    now = time.time()
    idle = now - _state["last_at"] > TITLE_AFTER_IDLE
    due = _state["replies"] - _state["last_title"] >= TITLE_EVERY
    return idle or due or reply.rstrip().endswith("?") and random.random() < 0.5


# "-mu" means "your" only after these words; elsewhere it is part of the word (penemu, ilmu, bertemu, jamu, tamu)
MU_BASES = ("untuk|dengan|pada|kepada|bersama|tentang|milik|hari|tidur|kerja|kerjaan|tugas|lagu|musik|file|catatan|"
            "rumah|keluarga|teman|kesehatan|waktu|pilihan|selera|perasaan|semangat|hati|pikiran|komputer|laptop|"
            "pertanyaan|permintaan|jadwal|alarm|mimpi|istirahat|nama|suara|layar|aplikasi|kamar|tubuh|badan|mata|"
            "kepala|kopi|makan|sarapan|ujian|kuliah|project|proyek|kode|harapan|cerita|ide|rencana|usaha|kabar|"
            "diri|pagi|siang|sore|malam|pekan|minggu|pekerjaan|kegiatan|aktivitas|pesan|agenda|kebiasaan|favorit|kesukaan|"
            "akun|ponsel|perangkat|keputusan|bantuan|hidup|kesempatan")
# a verb with "-mu" ("membantumu", "menemanimu", "mengingatkanmu"); "-temu" is part of the word
MU_VERB_RE = re.compile(r"\b(me\w{3,})mu\b", re.IGNORECASE)
MU_RE = re.compile(rf"\b({MU_BASES})mu\b", re.IGNORECASE)


# someone else's words inside a reply: in quotes, or after "pesan dari Rina:" / "Rina bilang:". Their "saya" and "kamu" are theirs
_QUOTED_RE = re.compile(r"\"[^\"]*\"|“[^”]*”|«[^»]*»|(?<!\w)'[^'\n]{1,80}'(?!\w)")
_THEIR_WORDS_RE = re.compile(r"\b(?:pesan|bilang|menulis|tulis|membalas|balasan|berkata|isinya|katanya|dari|catatan)\b[^:.!?\n]{0,60}:\s",
                             re.IGNORECASE)         # ("Dari Rina: saya otw" is hers; "Catatan terakhir (belanja): ..." is the user's)


def _pronouns(text: str) -> str:
    """Digidaw's own words in its way of speaking; what it quotes (a message, a note) as it was written."""
    if not text:
        return text
    theirs = _THEIR_WORDS_RE.search(text)
    if theirs:
        return _outside_quotes(text[:theirs.end()]) + text[theirs.end():]
    return _outside_quotes(text)


def _outside_quotes(text: str) -> str:
    parts, last = [], 0
    for quoted in _QUOTED_RE.finditer(text):
        parts.append(_own_pronouns(text[last:quoted.start()]))
        parts.append(quoted[0])
        last = quoted.end()
    parts.append(_own_pronouns(text[last:]))
    return "".join(parts)


def _own_pronouns(text: str) -> str:
    casual = getattr(config, "ADDRESS_STYLE", "anda") == "kamu"
    for pattern, word in (TO_CASUAL if casual else TO_FORMAL):
        text = re.sub(pattern, word, text)
    if not casual:      # "tidurmu" -> "tidur Anda"
        text = MU_RE.sub(lambda m: f"{m[1]} Anda", text)
    elif T and getattr(config, "TITLE_AS_YOU", True):
        # an assistant says "Tuan", not "kamu", to the one it serves: "Oke, Tuan. Aku di sini kapan saja kamu butuh" mixed the two (21 Nov).
        # "aku" stays (ADDRESS_STYLE "kamu" is the user's choice: close, not stiff)
        text = re.sub(r"\b[Kk]amu\b", T, text)
        text = MU_RE.sub(lambda m: f"{m[1]} {T}", text)
        text = MU_VERB_RE.sub(lambda m: m[0] if m[1].lower().endswith("te") else f"{m[1]} {T}", text)
    return re.sub(r"(?<=[.!?]\s)(anda|kamu|aku|saya)\b", lambda m: m[1].capitalize(), text)


def _add_title(text: str) -> str:
    """Put the title back once, naturally: 'Oke, Firefox saya buka, KING.' / 'Halo, KING! ...'"""
    if not text or not text.strip() or re.search(rf"\b{re.escape(T)}\b", text):
        return text
    cut = None
    for cand in re.finditer(r"[.!?](?=\s|$)", text):
        idx = cand.start()
        if idx > 0 and text[idx - 1].isdigit():          # (not after "1." / "23.36.")
            continue
        if _ABBREV_DOT_RE.search(text[:idx + 1]):         # (not inside "ft.", "feat.", "Mr.", "Dr.")
            continue
        cut = idx
        break
    if cut is None:
        end = text[-1] if text and text[-1] in ".!?" else "."      # ("Sudah jam 23.36., Tuan.": the only full stop came after a digit)
        body = text.rstrip(" .!?")
        return f"{body}, {T}{end}" if body else f"{T}{end}"
    body = text[:cut].strip()
    return (text[:cut] + f", {T}" + text[cut:]) if body else f"{T}{text[cut:]}"


# a closing offer ("Ada yang bisa saya bantu?") is fine now and then, tiring after every reply
OFFER_RE = re.compile(r"^(?:ada (?:lagi |hal lain )?yang (?:bisa|ingin|mau|perlu)|ada lagi\b|mau saya bantu\b|"
                      r"apa (?:lagi )?yang (?:bisa|ingin|mau) (?:saya bantu|anda lakukan|dilakukan)|butuh bantuan lain|"
                      r"kalau (?:butuh|perlu) (?:apa-apa|sesuatu|bantuan)|jika (?:butuh|perlu) (?:apa-apa|sesuatu|bantuan))",
                      re.IGNORECASE)
SELF_PRAISE_RE = re.compile(r"^[^.!?]*\b(?:selalu (?:siap|ada|di sini)|siap membantu kapan saja|asisten (?:terbaik|"
                            r"yang (?:hebat|canggih|pintar)))\b[^.!?]*[.!?]?$", re.IGNORECASE)
OFFER_GAP = 4                  # replies between two closing offers
_ABBREV_DOT_RE = re.compile(r"\b(?:feat|ft|vs|mr|mrs|ms|dr|prof|jr|sr|st|no|vol|pt|ch|ep|inc|ltd|co)\.$", re.IGNORECASE)


def _split_sentences(text: str, capital_only: bool = True) -> list[str]:
    """Split into sentences without cutting abbreviations like 'feat. Gesaffelstein' or 'Mr. Brightside'."""
    pattern = r"(?<=[.!?])\s+(?=[A-Z])" if capital_only else r"(?<=[.!?])\s+"
    parts: list[str] = []
    for piece in re.split(pattern, text.strip()):
        if parts and _ABBREV_DOT_RE.search(parts[-1]):
            parts[-1] = f"{parts[-1]} {piece}"
        else:
            parts.append(piece)
    return parts


def _modest(text: str, commit: bool = False) -> str:
    """Drop a closing offer if one was made recently, and drop self-praise ("saya selalu siap membantu")."""
    sentences = _split_sentences(text, capital_only=False)
    if len(sentences) < 2:
        return text             # a reply that IS only the question ("Ada yang bisa saya bantu?") stays
    kept = []
    for i, sentence in enumerate(sentences):
        if SELF_PRAISE_RE.match(sentence):
            continue
        if i == len(sentences) - 1 and OFFER_RE.search(sentence):
            if _state["replies"] - _state["last_offer"] < OFFER_GAP:
                continue
            if commit:
                _state["last_offer"] = _state["replies"]
        kept.append(sentence)
    return " ".join(kept) or text


CANDIDATES = 30                # wordings tried per reply; one whose voice is already cached plays instantly
WARM_WORDINGS = 12             # wordings of each everyday reply recorded in advance (warm_phrases)
is_cached = None               # set by the voice module: text -> True when its audio is in the cache


def _render(reply: str, style: str = "") -> str:
    if UNCLEAR_RE.match(reply.strip()):
        return random.choice(UNCLEAR_AGAIN if time.time() - _state["unclear_at"] < UNCLEAR_AGAIN_SECONDS else UNCLEAR)
    parts = _split_sentences(reply)
    rewritten = []
    for part in parts:
        rewritten.append(_part(part, first=not rewritten, style=style if len(parts) == 1 else ""))
    text = " ".join(rewritten)
    text = re.sub(r"([?!])\.", r"\1", text)            # "Do I Wanna Know?." -> "Do I Wanna Know?"
    text = strip_title(text).strip()
    text = ROBOTIC_LEADS.sub("", text)
    text = _pronouns(text)
    text = _modest(text)
    text = re.sub(r"!(?=\s|$)", ".", text, count=max(0, text.count("!") - 1))   # at most one "!"
    return text[:1].upper() + text[1:]


def variants(reply: str, tries: int = CANDIDATES, style: str = "") -> list[str]:
    """Different natural wordings of one reply (without the title)."""
    seen = []
    was = getattr(_making, "on", False)
    _making.on = True               # (each _pick in them picks at random: these are candidates, speak() chooses)
    try:
        for idx in range(tries):
            _making.step = idx
            text = _render(reply, style)
            if text not in seen:
                seen.append(text)
    finally:
        _making.step = None
        _making.on = was
    return seen


def live_sentence(sentence: str, first: bool) -> str:
    """One sentence of an answer that is spoken while the AI is still writing it (tts.LiveSpeech): the same clean-up
    as speak() does for a whole reply, a sentence at a time. The title stays only where the first sentence has it."""
    text = MATH_STAR_RE.sub(" × ", sentence).replace("*", "").replace("#", "").strip()
    text = re.sub(r"^(?:[-•–]|\d{1,2}[.)])\s+", "", text)          # a list item: its bullet / number isn't said
    if not first:
        text = strip_title(text).strip()
    else:
        text = ROBOTIC_LEADS.sub("", text)
    if SELF_PRAISE_RE.match(text):
        return ""
    if not first and OFFER_RE.search(text):
        return ""
    parts = _split_sentences(text, capital_only=False)
    if len(parts) >= 2:
        kept = [p for i, p in enumerate(parts)
                if not SELF_PRAISE_RE.match(p) and not (i == len(parts) - 1 and OFFER_RE.search(p))]
        text = " ".join(kept) or text
    text = _pronouns(text)
    return text[:1].upper() + text[1:]


MATH_STAR_RE = re.compile(r"(?<=\d)\s*\*\s*(?=\d)")


# ───────────────────────────── at the right moment ─────────────────────────────

_COLOUR_RE = re.compile(r"^Lampu(?: [\w ]+?)? sekarang (.+?)\.?$", re.IGNORECASE)
_LEVEL_RE = re.compile(r"^(Volume|Kecerahan layar) diatur ke (\d+) persen\.?$", re.IGNORECASE)
_SONG_RE = re.compile(r"^Memutar (.+?)(?: dalam mode mix)?\.?$", re.IGNORECASE)
_OPEN_RE = re.compile(r"^Membuka (.+?)(?: di \w+)?\.?$", re.IGNORECASE)
_CLOSE_RE = re.compile(r"^(?!Tab )(.+?) sudah ditutup\.?$", re.IGNORECASE)
_NEXT_RE = re.compile(r"^Lagu berikutnya\.?$", re.IGNORECASE)
_ALARM_SET_RE = re.compile(r"^Alarm (\d\d\.\d\d.*?) diset", re.IGNORECASE)
LATE_NIGHT = (0, 4)                    # from midnight until 04:00: one "sudah larut" a night


def _plain(reply: str) -> str:
    return strip_title(reply).strip()


def _special(raw: str, now: float) -> list[str]:
    """Wordings that only make sense right now: the same thing asked twice, an app that was just closed, an alarm rescheduled."""
    same = raw == _state["raw"] and now - _state["raw_at"] < SAME_AGAIN
    found = _COLOUR_RE.match(raw)
    if found and same:
        return [f"Masih {found[1]}.", f"Sudah {found[1]} kok, dari tadi.", f"Lampunya masih {found[1]}.", f"Sudah {found[1]} dari tadi.",
                f"Masih {found[1]}, belum berubah."]
    found = _LEVEL_RE.match(raw)
    if found and same:
        what = "Suaranya" if found[1].lower() == "volume" else "Layarnya"
        return [f"{what} masih {found[2]} persen.", f"Masih {found[2]} persen kok.", f"Masih di {found[2]} persen dari tadi."]
    if found and found[1].lower() == "volume":
        vol = int(found[2])
        prev_vol, prev_at = _state.get("last_vol"), _state.get("last_vol_at", 0.0)
        _state["last_vol"], _state["last_vol_at"] = vol, now
        if prev_vol is not None and prev_vol != vol and abs(vol - prev_vol) <= 15 and 1.5 <= now - prev_at <= 25:
            return [f"Sekarang di {vol} persen — semoga segini pas.", f"Kita coba di {vol} persen, ya.",
                    f"Oke, digeser ke {vol} persen sekarang."]
    found = _ALARM_SET_RE.match(raw)
    if found and now - _state.get("cancelled_alarm_at", 0.0) < 90:
        new_clk = found[1].strip()
        old_clk = _state.get("cancelled_alarm_clock", "")
        _state["cancelled_alarm_at"] = 0.0
        if old_clk and not new_clk.startswith(old_clk):
            rest_part = raw[found.end():].lstrip(" .")
            tail = f" {rest_part}" if rest_part else ""
            return [f"Oke, diganti ke pukul {new_clk}.{tail}", f"Siap, alarmnya pindah ke jam {new_clk}.{tail}",
                    f"Beres, jadwal bangunnya berganti ke pukul {new_clk}.{tail}"]
    found = _OPEN_RE.match(raw)
    if found and now - _state["closed"].get(found[1].lower(), 0) < OPENED_AGAIN:
        return [f"Balik lagi ke {brand(found[1])}.", f"Oke, {brand(found[1])} dibuka lagi.", f"{brand(found[1])} dibuka lagi.",
                f"Balik lagi ke {brand(found[1])}, ternyata masih perlu, ya."]
    if _NEXT_RE.match(raw):
        skips = [at for at in _state["skips"] if now - at < SKIPPING]
        if len(skips) >= 2:             # the third in a row and after: still looking for the right song
            return ["Coba yang ini.", "Yang ini, mungkin.", "Oke, yang lain lagi.", "Belum cocok juga, ya. Ini yang berikutnya.", "Kita coba yang ini.",
                    "Masih mencari yang pas, ya. Ini yang lain.", "Semoga yang ini cocok.", "Yang ini bagaimana?"]
    return []


def expect(usual: bool = False):
    """What brain knows about the reply that comes next: it is what the user does at this hour on most days (said once a day)."""
    _state["usual"] = bool(usual)


def _in_a_row(now: float) -> bool:
    """Commands are coming one after another: the third (and later) within half a minute."""
    times = _state["times"]
    # (two replies less than a second apart are one command answered in two parts, or a test: nobody speaks that fast)
    return len(times) >= 2 and BURST_GAP <= now - times[-1] <= BURST_LAST and now - times[-2] <= BURST_BEFORE and times[-1] - times[-2] >= BURST_GAP


def _can_remark(now: float) -> bool:
    return getattr(config, "PERSONA_REMARKS", True) and now - _state["remark_at"] >= REMARK_GAP


def _weather_is_rainy() -> bool:
    """True if cached HUD weather reports rain or drizzle (never performs network I/O)."""
    try:
        import hud_server
        cond = ((hud_server._latest.get("weather") or {}).get("condition") or "").lower()
        return any(w in cond for w in ("hujan", "gerimis", "badai", "rain", "drizzle"))
    except Exception:
        return False


def _remark(raw: str, now: float) -> str:
    """Now and then something that is true right now. Counters are kept here, once per reply (variants() tries wordings many times)."""
    hour, day = time.localtime(now).tm_hour, time.strftime("%Y-%m-%d", time.localtime(now))
    if _state["songs_day"] != day:
        _state.update(songs_day=day, songs={})
    if not _state.get("session_at") or _state["replies"] < _state.get("session_last_replies", 0) or (
            _state["last_at"] and now - _state["last_at"] > 30 * 60):
        _state["session_at"] = now
        _state["session_count"] = 0
    _state["session_count"] = _state.get("session_count", 0) + 1
    _state["session_last_replies"] = _state["replies"]
    remark = ""
    found = _CLOSE_RE.match(raw)
    if found:
        _state["closed"][found[1].lower()] = now
    if re.match(r"^\d+ dibatalkan:", raw):
        clk_match = re.search(r"\((\d{1,2}[.:]\d{2})\)", raw)
        if clk_match:
            _state["cancelled_alarm_at"] = now
            _state["cancelled_alarm_clock"] = clk_match[1].replace(":", ".")
    found = _SONG_RE.match(raw)
    if found:
        name = song_title(found[1]).lower()
        _state["songs"][name] = _state["songs"].get(name, 0) + 1
        if _state["songs"][name] >= 3:
            times = _state["songs"][name]
            remark = _pick([f"Ini yang ke-{times} hari ini.", "Sepertinya ini lagu favorit hari ini.", f"Sudah yang ke-{times} kali hari ini, ya.",
                            "Lagu ini sepertinya sedang jadi favorit."])
    found = _COLOUR_RE.match(raw)
    if found:
        _state["colours"] = [(at, c) for at, c in _state["colours"] if now - at < COLOUR_WINDOW] + [(now, found[1])]
        count = len({c for _, c in _state["colours"]})
        if count in ORDINAL:
            remark = _pick([f"Itu warna {ORDINAL[count]} dalam lima menit. Susah memilih, ya.", f"Warna {ORDINAL[count]}. Pelan-pelan saja memilihnya.",
                            f"Sudah warna {ORDINAL[count]}, sepertinya belum ketemu yang pas."])
    quiet_ok = not raw.endswith("?") and not raw.lower().startswith(("maaf", "gagal")) and len(raw) < 120
    if not remark and quiet_ok:
        remark = _remark_of_the_moment(now, hour, day, raw)
    if not remark or not _can_remark(now):
        return ""
    _state["remark_at"] = now
    return remark


def _once_today(kind: str, day: str) -> bool:
    """True the first time this day for this kind of remark."""
    told = _state.setdefault("day_remarks", {})
    if told.get(kind) == day:
        return False
    told[kind] = day
    return True


def _remark_of_the_moment(now: float, hour: int, day: str, raw: str) -> str:
    """Something true about the hour, the day or the weather, at most once a day each: the late night, a long sitting, rain while
    something relaxing starts, the very early morning, the start of the week, Friday evening, a weekend morning."""
    weekday = time.localtime(now).tm_wday
    if LATE_NIGHT[0] <= hour < LATE_NIGHT[1]:
        if _state["late_day"] != day:
            _state["late_day"] = day
            return _pick(["Sudah larut, jangan lupa istirahat.", f"Sudah lewat jam {hour} malam, lho." if hour else "Sudah lewat tengah malam, lho.",
                          "Sudah malam sekali, jangan begadang terlalu lama.", "Sudah larut malam. Kalau bisa, jangan terlalu lama lagi, ya.",
                          "Sudah larut malam, istirahat juga penting."])
        return ""
    if _state.get("break_day") != day and _state.get("session_count", 0) >= MARATHON_MIN_REPLIES and now - _state.get("session_at", now) >= MARATHON_SECONDS:
        _state["break_day"] = day
        return _pick(["Sudah cukup lama di depan laptop, jangan lupa minum atau regangkan badan sebentar.",
                      "Sudah lama fokus. Sempatkan minum air sebentar, ya.", "Sudah lama fokus di depan layar. Istirahatkan mata sebentar.",
                      "Jangan lupa berdiri dan meregangkan badan sebentar.", "Sudah lama duduk. Minum dulu sebentar, biar tetap segar."])
    if _state.get("weather_day") != day and (_SONG_RE.match(raw) or "mode santai" in raw.lower()) and _weather_is_rainy():
        _state["weather_day"] = day
        return _pick(["Di luar lagi hujan, pas sekali untuk suasana santai.", "Cuaca lagi hujan di luar, lumayan bikin adem.",
                      "Hujan di luar, cocok untuk bersantai.", "Sambil ditemani hujan di luar."])
    if 4 <= hour < 6 and _once_today("early", day):
        return _pick(["Pagi sekali sudah mulai, semangat.", "Masih subuh, pelan-pelan saja.", "Pagi-pagi sudah aktif, semoga harinya lancar."])
    if weekday == 0 and 6 <= hour < 11 and _once_today("monday", day):
        return _pick(["Awal pekan, semoga minggunya lancar.", "Senin lagi. Semangat untuk minggu ini.", "Minggu baru dimulai, semoga ringan."])
    if weekday == 4 and 17 <= hour < 23 and _once_today("friday", day):
        return _pick(["Sudah Jumat malam, waktunya sedikit santai.", "Akhir pekan sudah dekat. Selamat beristirahat nanti.",
                      "Jumat malam. Semoga pekan ini ditutup dengan baik."])
    if weekday in (5, 6) and 6 <= hour < 11 and _once_today("weekend", day):
        return _pick(["Selamat berakhir pekan.", "Akhir pekan, semoga bisa istirahat cukup.", "Pagi akhir pekan, nikmati santainya."])
    if 17 <= hour < 19 and (_SONG_RE.match(raw) or _COLOUR_RE.match(raw) or "mode santai" in raw.lower()) and _once_today("sunset", day):
        return _pick(["Sudah sore menjelang malam, enak buat mulai santai.", "Sore yang pas buat meredakan tempo sedikit.",
                      "Hari sudah beranjak sore, semoga urusan hari ini lancar."])
    if 12 <= hour < 14 and _state.get("session_count", 0) >= 6 and _once_today("lunch", day):
        return _pick(["Sudah jam makan siang, jangan lupa isi tenaga dulu.", "Siang begini jangan sampai kelewatan makan, ya."])
    if re.search(r"\b(?:terminal|vs code|code)\b", raw.lower()):
        try:
            import agent_monitor
            working = [s for s in agent_monitor.snapshot() if s.get("state") == "working"]
            if working and _once_today("coding_flow", day):
                brand_name = working[0].get("brand", "agen koding")
                return _pick([f"{brand_name} juga lagi sibuk membantu di latar belakang — semoga lancar ngodingnya.",
                              "Sesi ngodingnya lagi jalan terus nih, semangat."])
        except Exception:
            pass
    return ""


def speak(reply: str) -> str:
    """The final wording of a reply: natural skill sentences, the title only now and then. A wording said lately isn't said again; among
    the rest one whose voice is already cached is preferred, so frequent replies are spoken without delay."""
    if not reply or not reply.strip():
        return ""
    if reply.startswith(("Apakah Anda yakin", "Yakin ")):     # confirmations stay exactly as they are
        return reply
    now, raw = time.time(), _plain(reply)
    if not raw or not raw.strip(" .!?,"):
        return reply.strip()
    usual, _state["usual"] = _state["usual"], False
    in_a_row = config.SPEECH_STYLE != "full" and _in_a_row(now)
    style = "terse" if in_a_row else "usual" if usual else ""
    options = _special(raw, now) or (variants(reply, style=style) if style else []) or variants(reply)
    if style and options == [raw]:
        style = ""                       # (nothing short to say about this one: an answer, not a deed)
    want_title = _wants_title(options[0]) and style != "terse"
    must_title = want_title and now - _state["last_at"] > TITLE_AFTER_IDLE
    text, want_title = _choose(options, want_title, must_title, patient=style != "terse")
    _modest(text, commit=True)
    _state["replies"] += 1
    if want_title:
        _state["last_title"] = _state["replies"]
    _state["recent"].append(_plain(text))
    mark_said(text, now)
    _openers().append(_opener(_plain(text)))
    if style != "terse":
        _prepare_next(options, text)
    if UNCLEAR_RE.match(reply.strip()):
        _state["unclear_at"] = now
    remark = _remark(raw, now)
    if _NEXT_RE.match(raw):
        _state["skips"].append(now)
    _state["times"].append(now)
    _state.update(last_at=now, last=_plain(text), raw=raw, raw_at=now)
    return f"{text} {_pronouns(remark)}" if remark and style != "terse" else text


def _ready(texts: list[str]) -> list[str]:
    return [t for t in texts if is_cached and is_cached(t)]


def _choose(options: list[str], want_title: bool, must_title: bool, patient: bool = True) -> tuple[str, bool]:
    """The wording said now, and whether it carries the title.

    Not one said lately (the last HOT_PER_KIND of this reply, or among the last replies); of the rest one heard longest ago, and one that
    doesn't start like the last two replies before one that does ("Oke, ..." again and again). Among those a voice that is ready first:
    when the wordings grew on 6 Nov without that, answers from the cache fell from 57% to 31% and the median time to the voice from 0 to
    1.4 s. But a new wording before the same one again (the user on 21 Nov: as varied as possible): its voice is kept once said, and
    _prepare_next records the next one in the background, so the ready ones widen by themselves. patient=False (commands in a row):
    any ready voice before a new wording."""
    hot = _hot(options)
    cool = [o for o in options if o not in hot]
    openers = _openers()
    varied = [o for o in cool if _opener(_plain(o)) not in openers]
    titles = [True] if must_title else [True, False] if want_title else [False]
    for pool in (varied, cool):
        for titled in titles:
            found = _ready([_add_title(o) if titled else o for o in pool])
            if found:
                return _oldest(found), titled
    if cool and patient:
        chosen = _oldest(varied or cool)
        return (_add_title(chosen) if want_title else chosen), want_title
    last = _said_key(_state["last"])
    not_last = [o for o in options if _said_key(o) != last] or options
    for titled in titles:
        found = _ready([_add_title(o) if titled else o for o in not_last])
        if found:
            return _oldest(found), titled
    chosen = _oldest(cool or not_last)
    return (_add_title(chosen) if want_title else chosen), want_title


def _prepare_next(options: list[str], said: str):
    """The wording this reply will most likely have next time, recorded now in the background: next time it is new AND ready."""
    if not prepare_voice or len(options) < 2:
        return
    key = _said_key(said)
    waiting = [o for o in options if _said_key(o) != key and last_said(o) == 0.0 and not _ready([o])]
    if waiting:
        try:
            prepare_voice([random.choice(waiting)])
        except Exception:
            pass


# ───────────────────────────── what is said without being asked ─────────────────────────────

def _told(p: str):
    return re.compile(rf"^(?:{re.escape(T)},? )?{p},? ?(?:{re.escape(T)})?[.?]?$", re.IGNORECASE)


# the sentences said most without being asked, from the log of 25 Oct to 6 Nov ("Waktu habis" alone 36 times, word for word), and to 21 Nov
# (the rain warning 21 times, the fan 22, "Pengingat, Tuan: ..." and the day's summary every evening)
_RAIN_WHEN = r"(sebentar lagi|sekitar jam \d\d\.\d\d)"
TOLD = [
    (_told(r"Musik saya hentikan karena waktunya habis"), lambda m: _pick(["Sudah waktunya, {T}, musiknya saya hentikan.", "Musiknya saya hentikan, {T}, waktunya sudah habis.", "Waktunya sudah habis, {T}. Musik aku hentikan dulu.",
                                                                           "Waktunya habis, {T}, musiknya sudah saya matikan.", "{T}, musiknya saya hentikan, waktunya sudah tiba."], T=T)),
    (_told(r"Waktu habis"), lambda m: _pick(["Waktunya habis, {T}.", "Sudah waktunya, {T}.", "{T}, waktunya habis.", "Sudah masuk waktunya, {T}.",
                                             "Waktunya sudah tiba, {T}.", "{T}, waktunya sudah habis."], T=T)),
    (_told(r"Timer sudah selesai"), lambda m: _pick(["Timernya sudah selesai.", "Timernya selesai.", "Timernya sudah berhenti.",
                                                     "Timernya sudah habis.", "Hitungan mundur timernya selesai."])),
    (_told(r"Saat Digidaw mati ada pengingat yang terlewat(?:,? " + re.escape(T) + r")?: (.+?)"),
     lambda m: _pick(["{T}, sewaktu saya mati tadi ada jadwal yang terlewat: {x}.",
                      "Sekadar mengabari, {T}, saat laptop mati tadi ada pengingat yang lewat: {x}.",
                      "{T}, tadi waktu saya belum aktif ada yang sempat terlewat: {x}."], x=_clean_Schedule_names(m[1]), T=T)),
    (_told(r"Timer (.+?) selesai"), lambda m: _pick(["Timer {x} selesai, {T}.", "{T}, timer {x} sudah selesai.", "Waktu untuk {x} habis, {T}.",
                                                     "{T}, waktu {x} sudah habis.", "Timer {x} sudah berbunyi, {T}."], x=m[1], T=T)),
    (_told(r"Alarm (\d\d\.\d\d)"), lambda m: _pick(["Alarm {t}, {T}.", "Sudah jam {t}, {T}.", "{T}, sudah jam {t}.", "Alarm pukul {t}, {T}.",
                                                    "{T}, ini alarm pukul {t}.", "Sudah pukul {t}, {T}."], t=m[1], T=T)),
    (_told(rf"Pengingat(?:,? {re.escape(T)})?: (.+?)"), lambda m: _pick(["Pengingat, {T}: {x}.", "{T}, jangan lupa: {x}.", "Ini pengingatnya, {T}: {x}.",
                                                                         "{T}, ada pengingat: {x}.", "Mengingatkan, {T}: {x}."], x=m[1], T=T)),
    (_told(r"ada pesan (.+?) dari (.+?)"), lambda m: _pick(["Ada pesan {a} dari {x}, {T}.", "{T}, ada pesan {a} dari {x}.", "{x} baru saja mengirim pesan {a}, {T}.", "Pesan {a} masuk dari {x}, {T}.",
                                                            "{T}, {x} mengirim pesan lewat {a}.", "Ada pesan {a} baru, {T}, dari {x}."], a=m[1], x=m[2], T=T)),
    (_told(r"(.+?) mengirim (\d+) pesan di (.+?)"), lambda m: _pick(["{x} mengirim {n} pesan di {a}, {T}.", "{T}, ada {n} pesan {a} dari {x}.", "Ada {n} pesan dari {x} di {a}, {T}.",
                                                                     "{T}, {x} baru mengirim {n} pesan lewat {a}."], x=m[1], n=m[2], a=m[3], T=T)),
    (_told(r"ada pesan baru di (.+?)"), lambda m: _pick(["Ada pesan baru di {x}, {T}.", "{T}, ada pesan baru di {x}.", "Ada yang baru di {x}, {T}.",
                                                         "Pesan baru masuk di {x}, {T}.", "{T}, {x} ada pesan baru."], x=m[1], T=T)),
    (_told(r"Mau saya bacakan"), lambda m: _pick(["Mau saya bacakan?", "Mau dibacakan?", "Perlu saya bacakan?", "Aku bacakan sekarang?", "Mau dengar isinya?",
                                                  "Saya bacakan?"])),
    (_told(r"Pengisi daya terhubung"), lambda m: _pick(["Charger terhubung.", "Lagi dicas sekarang.", "Oke, chargernya masuk.", "Daya sudah masuk, lagi ngecas.",
                                                        "Pengisian daya dimulai.", "Charger sudah tersambung."])),
    (_told(r"Pengisi daya dicabut"), lambda m: _pick(["Charger dicabut.", "Chargernya lepas.", "Oke, charger dicabut.", "Sekarang pakai baterai lagi.",
                                                      "Sekarang berjalan dengan baterai."])),
    (_told(r"Baterai (\d+) persen"), lambda m: _pick(
        ["Baterainya {n} persen, {T}.", "{n} persen, {T}.", "Baterai {n} persen, {T}.", "Sekarang di {n} persen, {T}."]
        + (["{T}, baterai tinggal {n} persen."] if int(m[1]) < 80 else []), n=m[1], T=T)),
    (_told(r"Baterai (\d+) persen, perkiraan sisa (.+?)"), lambda m: _pick(["Baterainya {n} persen, cukup sekitar {s}, {T}.", "Baterai {n} persen, kira-kira {s} lagi, {T}.", "Sekarang {n} persen, tahan sekitar {s}, {T}.",
                                                                            "{T}, baterai {n} persen, masih cukup kira-kira {s}."], n=m[1], s=m[2], T=T)),
    (_told(r"Baterai sudah terisi penuh"), lambda m: _pick(["Baterainya sudah penuh, {T}.", "Sudah penuh, {T}, chargernya boleh dicabut.", "Baterai penuh, {T}.", "Baterai penuh 100 persen, {T}.",
                                                            "{T}, baterai sudah terisi penuh."], T=T)),
    (_told(_RAIN_WHEN + r" kemungkinan hujan(?: di (.+?))?, peluangnya (\d+) persen"),
     lambda m: _pick(["{T}, {w} kemungkinan hujan{d}, peluangnya {p} persen.", "Sepertinya {w} hujan{d}, {T}. Peluangnya {p} persen.",
                      "{T}, {w} ada kemungkinan hujan{d}, sekitar {p} persen.", "Ada tanda hujan {w}{d}, {T}, peluangnya {p} persen.",
                      "Siap-siap hujan {w}{d}, {T}. Peluangnya {p} persen."], w=m[1], d=f" di {m[2]}" if m[2] else "", p=m[3], T=T)),
    (_told(r"CPU sudah (\d+) derajat, jadi kipasnya saya naikkan pelan-pelan ke (\d+) persen"),
     lambda m: _pick(["{T}, CPU sudah {h} derajat, jadi kipasnya saya naikkan pelan-pelan ke {n} persen.",
                      "CPU mulai hangat, {h} derajat, {T}. Kipasnya saya naikkan bertahap ke {n} persen.",
                      "{T}, suhu CPU {h} derajat. Kipas saya naikkan pelan-pelan ke {n} persen.",
                      "Prosesornya {h} derajat, {T}, jadi kipas saya naikkan ke {n} persen."], h=m[1], n=m[2], T=T)),
    (_told(r"Rangkuman hari ini"), lambda m: _pick(["Rangkuman hari ini, {T}.", "Ringkasan hari ini, {T}.", "{T}, ini rangkuman hari ini.",
                                                    "Sedikit catatan tentang hari ini, {T}."], T=T)),
]


_told_lately = collections.deque(maxlen=RECENT)


_WHOLE_TIMER_RING_RE = re.compile(rf"^Waktu habis,? ?(?:{re.escape(T)})?\. Timer sudah selesai\.?$", re.IGNORECASE)


def _told_once(text: str) -> str:
    if _WHOLE_TIMER_RING_RE.match(text.strip()):
        return _pick([f"Waktunya habis, {T}, timernya sudah selesai.", f"Sudah waktunya, {T} — timernya sudah beres.",
                      f"{T}, waktunya habis, timernya sudah berhenti.", f"Timer selesai, {T}, sudah masuk waktunya.",
                      f"Waktunya sudah tiba, {T}. Timernya selesai."])
    parts = []
    for part in _split_sentences(text):
        for pattern, fn in TOLD:
            found = pattern.match(part)
            if found:
                part = fn(found)
                break
        parts.append(part)
    return " ".join(parts)


def announcement(text: str, level: str = "info") -> str:
    """The words of something said without being asked. A warning stays as it is: nobody needs a new way of hearing it, only the same way of speaking."""
    if level == "warning" or len(text) > 400:
        return _pronouns(text)
    was = getattr(_making, "on", False)
    _making.on = True
    try:
        options = list(dict.fromkeys(_told_once(text) for _ in range(12)))
    finally:
        _making.on = was
    said, _ = _choose([o for o in options if o not in _told_lately] or options, want_title=False, must_title=False)
    mark_said(said)
    _told_lately.append(said)
    first_title = re.search(rf"\b{re.escape(T)}\b", said)
    if first_title:
        # Remove any LATER vocative title (", Tuan." / "Tuan, ") once T already appeared (including as subject, e.g.
        # "Selama 3 jam Tuan pergi: ... 100 persen, Tuan." or "Senang Tuan sudah kembali. Lampu ... kembali, Tuan.")
        vocatives = list(re.finditer(rf",\s*\b{re.escape(T)}\b(?=\s*[,.!?;:—–-]|\s*$)|(?<=[.!?]\s)\b{re.escape(T)}\b,\s+", said))
        for extra in reversed(vocatives):
            if extra.start() >= first_title.end():
                said = said[:extra.start()] + said[extra.end():]
    said = re.sub(r"\s+([.?!,])", r"\1", said)
    said = re.sub(r"(?<=[.?!] )([a-z])", lambda m: m[1].upper(), said)
    return _pronouns(said[:1].upper() + said[1:])


WELCOME = [f"Selamat datang kembali, {T}.", f"Selamat datang lagi, {T}.", f"Hai lagi, {T}.", f"Senang {T} sudah kembali.",
           f"Halo lagi, {T}.", f"Sudah ditunggu, {T}.", f"Selamat datang, {T}.", f"{T} sudah kembali. Silakan dilanjutkan.",
           f"Selamat datang kembali, {T}. Siap melanjutkan.", f"Halo, {T}. Selamat datang kembali."]
# ("Kembali juga, Tuan." and "Nah, sudah balik, Tuan." sounded like a friend teasing)
WELCOME_LONG = [f"Selamat datang kembali, {T}. Lumayan lama tadi.", f"Lama juga, {T}. Selamat datang kembali.",
                f"Selamat datang kembali, {T}. Cukup lama juga perginya.", f"Akhirnya {T} kembali. Selamat datang."]
WELCOME_LONG_SECONDS = 3 * 3600


def welcome(seconds: float = 0) -> str:
    """"Selamat datang kembali", said in several ways: one heard longest ago, and of those one whose voice is ready if there is one (the
    network may not be up yet)."""
    pool = list(dict.fromkeys(WELCOME_LONG if seconds >= WELCOME_LONG_SECONDS else WELCOME))
    options = [o for o in pool if o != _state.get("welcome")] or pool
    hot = _hot(options)
    cool = [o for o in options if o not in hot]
    said = _oldest(_ready(cool) or _ready(options) or cool or options)
    _state["welcome"] = said
    mark_said(said)
    return said


def _boot_options(greeting: str) -> list[str]:
    return [f"{greeting}, {T}. Selamat datang kembali.", f"{greeting}, {T}. Saya sudah siap.", f"{greeting}, {T}. Senang {T} kembali.",
            f"{greeting}, {T}. Semua sudah siap.", f"{greeting}, {T}. Saya siap membantu.", f"{greeting}, {T}. Mari kita mulai."]


def boot_greeting(greeting: str) -> str:
    """The first words after switching on. Ready in the voice cache: the network may not be up yet, and the greeting must not come in the robot voice."""
    options = _boot_options(greeting)
    ready = [o for o in options if is_cached and (is_cached(o) or is_cached(_pronouns(o)))]
    said = _oldest(ready) if ready else options[0]
    mark_said(said)
    return _pronouns(said)


TOLD_FILE = _TOLD_FILE = config.LOG_DIR / "told.json"


def once(what: str, days: float = 7) -> bool:
    """True at most once in this many days for each `what` (kept across restarts): an explanation heard yesterday isn't news today.
    ("Biarkan laptop tetap menyala ya; kalau laptopnya tidur, alarm tidak bisa berbunyi" came with every day's first alarm.)"""
    import os
    import storage
    if TOLD_FILE == _TOLD_FILE and os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return True                 # (the tests: they must not write "said today" into the real file, as one did on 16 Nov)
    try:
        told = storage.load_json(TOLD_FILE, {}) or {}
        if time.time() - float(told.get(what, 0)) < days * 86400:
            return False
        told[what] = time.time()
        storage.save_json(TOLD_FILE, told)
    except Exception:
        return False                # (when it can't be remembered, it isn't said again and again either)
    return True


def warm_phrases() -> list[str]:
    """Replies worth having ready in the voice cache: the user's favourite apps and sites, workspaces and the
    everyday answers (a few wordings each)."""
    import habits
    replies = [f"Maaf {T}, kurang jelas. Maksudnya apa?", f"Baik, {T}.", f"Sama-sama, {T}.", f"Baik, {T}, tidak jadi.",
               f"Mode suara aktif, {T}."]
    replies += [f"Membuka {brand(n)}, {T}." for n in habits.favourites("app", 8) + habits.favourites("web", 6)]
    replies += [f"{brand(n)} sudah ditutup, {T}." for n in habits.favourites("app", 6)]
    replies += [f"Pindah ke workspace {n}, {T}." for n in range(1, 7)]
    replies += [f"Volume diatur ke {n} persen, {T}." for n in (5, 10, 15, 20, 25, 30, 40, 50, 60, 70, 80, 100)]
    replies += [f"Kecerahan layar diatur ke {n} persen, {T}." for n in (5, 10, 20, 30, 40, 50, 60, 70, 80, 100)]
    replies += [f"Kecepatan kipas diatur ke {n} persen, {T}." for n in (5, 10, 20, 30, 50)]
    replies += [f"Lampu diubah ke warna merah, {T}.", f"Lampu mode santai aktif, {T}."]
    replies += [f"Melanjutkan pemutaran, {T}.", f"Media di-pause, {T}.", f"Teks sudah saya ketik, {T}.",
                f"Mikrofon sistem dinyalakan kembali, {T}.",
                f"Mode jangan ganggu aktif. Notifikasi disenyapkan, {T}.", f"Mode jangan ganggu dimatikan, {T}.",
                f"Menampilkan HUD, {T}.", f"HUD saya sembunyikan, {T}.",
                f"Membuka pengelola catatan, {T}.", f"Agenda saya buka, {T}.", f"Agenda saya tutup, {T}.",
                f"Menampilkan daftar perintah lengkap Digidaw, {T}.", f"Daftar perintah sudah saya tutup, {T}.",
                f"Suara dimatikan, {T}.", f"Suara dinyalakan kembali, {T}.",
                f"Lampu keyboard saya matikan, {T}.", f"Lampu keyboard saya nyalakan, {T}.",
                f"Mode daya sekarang hemat, {T}.", f"Mode daya sekarang seimbang, {T}.", f"Mode daya sekarang performa, {T}.",
                f"Pemutar YouTube ditutup, {T}.", f"Lagu berikutnya, {T}.", f"Lagu sebelumnya, {T}.",
                f"Memutar ulang dari awal, {T}.", f"Iklan dilewati, {T}.", f"Tidak ada media yang sedang diputar, {T}.",
                f"Layar saya nyalakan, {T}.", f"Layar saya matikan, {T}.",
                f"Wi-Fi menyala, {T}.", f"Wi-Fi dimatikan, {T}.",
                f"Bluetooth menyala, {T}.", f"Bluetooth dimatikan, {T}.", f"Bluetooth terputus, {T}.",
                f"Saya mendengarkan lagi, {T}.", f"Saya aktif dan mendengarkan, {T}.",
                f"Kipas kembali otomatis, {T}.", f"Alarm dimatikan, {T}.",
                f"Sudah saya catat, {T}.", f"Belum ada catatan, {T}.",
                f"Semua teks disalin, {T}.", f"Disalin, {T}.", f"Ditempel, {T}.", f"Disimpan, {T}.",
                f"Sudah diklik, {T}.", "Oke, saya klik.", "Oke, saya klik yang itu.", f"Layar penuh diubah, {T}.",
                f"Mode gestur tangan aktif (absolut), {T}.", f"Mode gestur tangan aktif (relatif), {T}.", f"Mode gestur dimatikan, {T}.",
                f"Membuka menu perintah gestur, {T}.", f"Menampilkan menu perintah gestur, {T}.", f"Menu perintah gestur saya tutup, {T}.",
                f"Membuka pengaturan lampu keyboard, {T}.", f"Menampilkan pengaturan lampu keyboard, {T}.", f"Menu pengaturan keyboard saya tutup, {T}.",
                f"Pratinjau kamera gestur saya tampilkan di pojok layar, {T}.", f"Pratinjau kamera gestur ditutup, {T}.",
                f"Pusat kotak gestur sudah disesuaikan ke posisi tangan Anda sekarang, {T}.", f"Kalibrasi posisi gestur dikembalikan ke tengah, {T}.",
                "Ini Menu perintah gestur.", "Siap, mode gestur absolut nyala.", "Oke, mode gestur mati.",
                f"Buka apa, {T}?", f"Cari apa, {T}?", f"Putar lagu apa, {T}?", f"Pindah ke mana, {T}?", f"Acaranya apa, {T}?", f"Klik tombol apa, {T}?"]
    replies += [f"Kipas saya atur ke {n} persen, {T}." for n in (0, 5, 10, 20, 30, 40, 50, 60, 80, 100)]
    try:                                 # the lamp: the colours and moods said most (half of them weren't cached)
        import smarthome
        if smarthome.has_lamps():
            label = smarthome._label(smarthome._pick()).capitalize()
            replies += [f"{label} menyala, {T}.", f"{label} dimatikan, {T}."]
            replies += [f"{label} sekarang {c}, {T}." for c in ("merah", "putih", "biru", "hijau", "kuning", "ungu",
                                                                  "pink", "putih hangat")]
            # moods and brightness, said every evening (20 Nov: "Mode santai ya, hangat dan lembut" and "terangnya 100 persen"
            # both waited 2 s for "Sebentar." and 4-5 s for the voice)
            replies += [f"{label} mode {key}: {preset['say']}, {T}." for key, preset in smarthome.SCENES.items()]
            replies += [f"Kecerahan {label.lower()} {n} persen, {T}." for n in (10, 20, 30, 50, 70, 80, 100)]
    except Exception:
        pass
    # the same wordings every start (a fixed seed): restarts reuse the recordings instead of ordering new ones. Every reply's first five
    # wordings first, then the rest of them (21 Nov: up to 12 each, so what comes next is new and still ready)
    state = random.getstate()
    random.seed(20261014)
    try:
        each = [variants(reply, tries=40)[:WARM_WORDINGS] for reply in replies]
    finally:
        random.setstate(state)
    phrases = [w for ws in each for w in ws[:5]] + [w for ws in each for w in ws[5:]]
    # first: right after switching on the network may not be up yet, and the greeting must not come in the robot voice
    parts_of_day = ("Selamat pagi", "Selamat siang", "Selamat sore", "Selamat malam")
    greetings = [boot for part in parts_of_day for boot in _boot_options(part)[:2]]
    more_greetings = [boot for part in parts_of_day for boot in _boot_options(part)[2:]]
    import tts
    told = [f"Waktunya habis, {T}, timernya sudah selesai.", f"Sudah waktunya, {T} — timernya sudah beres.",
            f"{T}, waktunya habis, timernya sudah berhenti.", f"Timer selesai, {T}, sudah masuk waktunya.", f"Waktunya sudah tiba, {T}. Timernya selesai.",
            f"Waktunya habis, {T}.", f"Sudah waktunya, {T}.", "Timernya sudah selesai.", "Mau saya bacakan?", "Mau dibacakan?",
            "Perlu saya bacakan?", "Aku bacakan sekarang?", "Mau dengar isinya?", "Saya bacakan?"]
    told = list(tts.WAIT_WORDS) + list(tts.CUT_SHORT) + told   # first: said while Edge is slow or gone, so they exist only from the cache (tts._say_wait_word, tts._cut_short)
    # the short forms of commands in a row, and of a song skipped again: said in a hurry, so they must be ready
    told += ["Oke.", "Beres.", "Siap.", "Dimengerti.", "Sip.", "Mengerti.", "Lampu nyala.", "Oke, lampu nyala.", "Lampu menyala.", "Lampu hidup.",
             "Lampu mati.", "Oke, lampu mati.", "Lampu padam.", "Lampu dimatikan.", "HUD terbuka.", "Oke, HUD.", "HUD siap.",
             "Lagu berikutnya.", "Oke, berikutnya.", "Lagu selanjutnya.", "Ganti lagu.", "Lagu sebelumnya.", "Lagu tadi.", "Lanjut ya.", "Musik lanjut.",
             "Jalan lagi.", "Oke, dijeda.", "Musik dijeda.", "Jeda dulu.", "Tab ditutup.", "Oke, tab ditutup.", "Tab tertutup.", "Oke, mode santai.",
             "Mode santai aktif.", f"Baik, {T}.",
             "Coba yang ini.", "Yang ini, mungkin.", "Oke, yang lain lagi.", "Belum cocok juga, ya. Ini yang berikutnya.", "Kita coba yang ini.",
             "Masih mencari yang pas, ya. Ini yang lain.", "Semoga yang ini cocok.", "Yang ini bagaimana?",
             f"Oke, tidak jadi aku jalankan, {T}.", f"Oke, maaf salah tangkap, {T}.", f"Oke, tidak aku catat, {T}."]
    told += UNDERSTOOD_NOW
    told += [f"{brand(n)} terbuka." for n in habits.favourites("app", 8)] + [f"Oke, {brand(n)}." for n in habits.favourites("app", 5)]
    told += [f"Volume {n} persen." for n in (5, 10, 20, 30, 40, 50, 60, 70, 80, 100)] + [f"Workspace {n}." for n in range(1, 7)]
    told += [f"Lampu {c}." for c in ("merah", "putih", "biru", "hijau")] + [f"Oke, {c}." for c in ("merah", "putih")] + \
            [f"Sudah {c}." for c in ("merah", "putih")] + [f"{c.capitalize()}, siap." for c in ("merah", "putih")]
    told += ["Mode santai.", "Lampunya merah, seperti biasa.", "Merah seperti biasa.", "Mode santai seperti biasa.", "Seperti biasa, mode santai.",
             "Merah lagi, seperti biasanya.", "Mode santai lagi, seperti biasanya."]
    told += ["Sudah larut, jangan lupa istirahat.", "Sudah lewat tengah malam, lho.", "Sudah malam sekali, jangan begadang terlalu lama.",
             "Sudah larut malam. Kalau bisa, jangan terlalu lama lagi, ya.", "Sudah larut malam, istirahat juga penting.",
             "Di luar lagi hujan, pas sekali untuk suasana santai.", "Cuaca lagi hujan di luar, lumayan bikin adem.", "Hujan di luar, cocok untuk bersantai.",
             "Sudah cukup lama di depan laptop, jangan lupa minum atau regangkan badan sebentar.", "Sudah lama fokus. Sempatkan minum air sebentar, ya.",
             "Jangan lupa berdiri dan meregangkan badan sebentar.", "Sudah lama duduk. Minum dulu sebentar, biar tetap segar.",
             "Awal pekan, semoga minggunya lancar.", "Senin lagi. Semangat untuk minggu ini.", "Sudah Jumat malam, waktunya sedikit santai.",
             "Selamat berakhir pekan.", "Akhir pekan, semoga bisa istirahat cukup."]
    try:
        import core
        told += list(core.DigidawCore.PAUSE_REPLIES)
    except Exception:
        pass
    try:
        import everyday
        told += everyday.warm_phrases()
    except Exception:
        pass
    try:
        import mind
        told += mind.warm_phrases()
    except Exception:
        pass
    return list(dict.fromkeys([_pronouns(p) for p in greetings] + list(dict.fromkeys(WELCOME)) + WELCOME_LONG + [_pronouns(p) for p in more_greetings]
                              + [_pronouns(p) for p in told] + phrases))
