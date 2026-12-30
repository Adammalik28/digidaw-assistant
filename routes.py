"""
Digidaw's fast routes: sentences it understands by itself, instantly, without asking an AI — grouped by what they
are about. The groups are tried in ORDER and, inside a group, from top to bottom: the first pattern that matches the
whole (normalized) sentence and whose handler returns an action wins, so the specific ones come before the general
ones (the WINDOWS group, "buka …" / "tutup …" / "cari …", is last on purpose).

Each route is (pattern, handler(match) -> (tool, kwargs) | ("_ask", {...}) | None); None = "not me after all, try
the next one". Changing anything here: tests/test_router.py and tests/test_golden.py (261 real commands) tell what
else changed. Imported by brain.py at its end (it uses brain's helpers).
"""
import re
import time

import quick_facts

import agenda
import alarms
import calculator
import media
import assist
import pc_control
import smarthome
import system_control as sc
import workspace_sessions
from route_constants import FORECAST_WHEN, NUMBER_WORDS, WORKSPACE, WS_NUM
def _brain():
    import brain
    return brain

def _ask_close(*a, **kw): return _brain()._ask_close(*a, **kw)
def _close_known(*a, **kw): return _brain()._close_known(*a, **kw)
def _flagged_delete(*a, **kw): return _brain()._flagged_delete(*a, **kw)
def _focus_known(*a, **kw): return _brain()._focus_known(*a, **kw)
def _forecast_when(*a, **kw): return _brain()._forecast_when(*a, **kw)
def _num(*a, **kw): return _brain()._num(*a, **kw)
def _open_in_browser(*a, **kw): return _brain()._open_in_browser(*a, **kw)
def _open_known(*a, **kw): return _brain()._open_known(*a, **kw)
def _play(*a, **kw): return _brain()._play(*a, **kw)
def _read_offered(*a, **kw): return _brain()._read_offered(*a, **kw)
def _read_unread(*a, **kw): return _brain()._read_unread(*a, **kw)
def _repeat_last(*a, **kw): return _brain()._repeat_last(*a, **kw)
def _resolved(*a, **kw): return _brain()._resolved(*a, **kw)
def _search_route(*a, **kw): return _brain()._search_route(*a, **kw)
def _that_app(*a, **kw): return _brain()._that_app(*a, **kw)
def _ws(*a, **kw): return _brain()._ws(*a, **kw)
def _ws_route(*a, **kw): return _brain()._ws_route(*a, **kw)


_NOT_A_WORKSPACE = {"kiri", "kanan", "atas", "bawah", "tengah", "monitor", "layar", "sana", "sini", "situ", "folder", "tab", "jendela",
                    "berikutnya", "selanjutnya", "sebelumnya", "depan", "belakang", "fullscreen", "pojok", "samping"}


def _ws_known(word: str) -> bool:
    """A word after "ke" that is a place Digidaw understands (a number, a side of the screen): not a misheard "workspace"."""
    word = word.lower()
    return word.isdigit() or word in NUMBER_WORDS or word in _NOT_A_WORKSPACE

_COIN = "|".join(sorted(quick_facts.COINS, key=len, reverse=True))
_CURRENCY = "|".join(sorted(quick_facts.CURRENCIES, key=len, reverse=True))
# a lamp named in a command ("lampu", "lampu kamar"), not the words after it ("lampu ke merah", "lampu lebih terang")
_LAMP = (r"(lampu(?:nya)?(?: (?!jadi\b|ke\b|warna\b|menjadi\b|di\b|nyala|mati|hidup|padam|on\b|off\b|mode\b|model\b|mood\b|suasana\b|nuansa\b|"
         r"untuk\b|buat\b|lebih\b|agak\b|sedikit\b|dikit\b|kurang\b|udah\b|sudah\b|\d)\w+)?)")
_SCENE = (r"(baca|membaca|kerja|bekerja|fokus|belajar|konsentrasi|santai|rileks|relax|chill|malam|tidur|film|nonton|"
          r"menonton|bioskop|romantis|pesta|party|disko|warna warni|pelangi)")
_KB_TARGET = (r"(?:(?:lampu |rgb |cahaya |backlight |lampu rgb )?(?:keyboard|papan ketik)(?:nya)?(?: laptop)?|"
              r"(?:rgb|lampu rgb|backlight)(?:nya)?(?: (?:laptop|keyboard))?|lampu laptop(?:nya)?)")
_KB_COLOR = (r"(merah muda|biru muda|putih hangat|putih dingin|kuning hangat|merah|hijau|biru|kuning|oranye|jingga|ungu|"
             r"pink|magenta|toska|cyan|putih|hangat|dingin|netral|emas|red|green|blue|yellow|orange|purple|violet|white|warm|cool|gold)")
_KB_EFFECT = (r"(statis|static|diam|bernapas|napas|breathing|breathe|neon|gelombang|wave|pelangi|rainbow|rgb|warna warni|"
              r"geser|shifting|shift|mengalir|zoom|meteor|berkedip|kedip|kelap kelip|twinkling|twinkle|"
              r"santai|rileks|relax|chill|malam|tidur|pesta|party|disko|fokus|kerja|baca|film|nonton|romantis)")


# after "volume" / "suara" these aren't an app: "naikkan volume lagi", "turunkan suara dikit", "matikan suara laptop"
_NOT_AN_APP = frozenset("""lagi dikit sedikit banyak aja saja dong deh ya yuk nih sih dulu banget tolong tuan digidaw kamu
    kau anda aku saya laptop komputer pc sistem system speaker headset headphone earphone earbud bluetooth hdmi semua utama
    master keseluruhan notifikasi notif alarm sekarang berapa penuh full maksimal maksimum max minimal minimum min kecil
    besar pelan keras kencang rendah tinggi setengah nol""".split())


def _app_sound(app: str, **what):
    """The sound of one app, or None (the general volume routes below) when the word is no app. ("turunkan volume 20"
    lowers the volume by 20; it was an app called "20" for an hour on 6 Nov.)"""
    return None if any(word.isdigit() or word in _NOT_AN_APP for word in app.split()) else ("app_volume", {"app": app, **what})


# what "musik …" can be followed by when it is a kind of music rather than a title
_GENRE_RE = re.compile(r"\S+$|(?:santai|tradisional|pop|rock|rok|jazz|dangdut|klasik|indie|lo ?fi|lovy|lovi|lufi|akustik|religi|sedih|galau|semangat|tidur|belajar|fokus|"
                       r"indonesia|jawa|sunda|barat|korea|jepang|anime|instrumental|piano|gitar|edm|remix|reggae|kerja|olahraga)\b")


def _known_ws_target(name: str) -> bool:
    """True when `name` is a known app/window OR special Digidaw target ('hud', 'sistem', 'musik')."""
    try:
        import window_manager as wm
        low = (name or "").lower().strip()
        if hasattr(wm, "HUD_WORDS") and wm.HUD_WORDS.fullmatch(low):
            return True
        if hasattr(wm, "MUSIC_WORDS") and wm.MUSIC_WORDS.fullmatch(low):
            return True
    except Exception:
        pass
    return bool(_resolved("focus", name, sure_only=True))


_POINT = r"(?:yang (?:saya |aku |ku)?tunjuk(?: ini)?|(?:di )?bawah kursor|(?:yang |bagian |teks |tulisan |tombol |ikon )?ini)"


def _point_followup(action: str, online: bool = False):
    import point_speak
    if point_speak.can_follow_up():
        return "point_and_speak", {"action": action, "followup": True, "online": online}
    return None


# "cari …" with a site: YouTube search or just the site
SITE_SEARCH = [
    # ── "cari di pencarian youtube doraemon" (without a word to look for: core asks "cari apa") ──
    (r"(?:cari|carikan|cariin|telusuri)(?: di)? (?:kolom )?pencarian(?: (youtube|google))? (.{2,80})",
     lambda m: ("search_youtube" if m[1] == "youtube" else "google_search", {"query": m[2]}) if m[1] else _search_route(m[2])),
    # ── "cari ..." with a site: search on YouTube / TikTok / Shopee / etc., or just open the site ("cari youtube" cut off by the mic) ──
    (r"(?:cari|carikan|cariin|search)(?: di)? youtube (?!di$)(.+)|(?:cari|carikan|cariin|search) (.+) di youtube",
     lambda m: ("search_youtube", {"query": m[1] or m[2]})),
    (r"(?:cari|carikan|cariin|search)(?: di)? (tiktok|tik tok|tokopedia|shopee|github|reddit|wikipedia|pinterest) (?!di$)(.+)|"
     r"(?:cari|carikan|cariin|search) (.+) di (tiktok|tik tok|tokopedia|shopee|github|reddit|wikipedia|pinterest)",
     lambda m: ("search_site", {"site": (m[1] or m[4]).replace(" ", ""), "query": m[2] or m[3]})),
    (r"(?:cari|carikan|cariin|search)(?: di)? ([\w ]+?)(?: di| dong)?",
     lambda m: ("open_website", {"site": m[1]}) if m[1] in sc.WEBSITES else None),
    (r"(?:hubungkan|sambungkan|koneksikan|sinkronkan|sinkron|sync)(?: agenda| jadwal)?(?: (?:ke|dengan))? (?:google calendar|google kalender|kalender google|google)",
     lambda m: ("connect_google_calendar", {})),
    (r"(?:status|cek) (?:sinkron )?(?:google calendar|kalender google|google kalender)", lambda m: ("google_calendar_status", {})),
    (r"(?:putuskan|hentikan|matikan) (?:sinkron )?(?:google calendar|kalender google|google kalender)",
     lambda m: ("disconnect_google_calendar", {})),
    (r"(?:alamat|qr|kode qr|link|buka|tampilkan|cara buka) (?:hud|digidaw|panel)(?: digidaw)? (?:di |untuk |lewat |dari )?(?:hp|handphone|ponsel|hape)",
     lambda m: ("mobile_hud_info", {})),
    (r"(?:nonton|tonton|menonton|lihat video|tampilkan video)(?: video)? (?!apa\b)(.{3,}?)(?: di youtube)?",
     lambda m: _play(m[1])),
    (r"(?:skip|lewati|lewatin|lompati) (?:iklan|ads|ad)(?:nya)?(?: youtube)?", lambda m: ("media_control", {"action": "skip_ad"})),
    # Point & Speak — explicit references take precedence over app, document and window names.
    (r"(?:apa artinya|artinya apa|(?:terjemahkan|artikan|translate) (?:teks |tulisan )?yang tadi)( dengan gemini| pakai gemini)?",
     lambda m: _point_followup("translate", bool(m[1]))),
    (r"apa maksudnya|maksudnya apa|(?:jelaskan|jelasin|terangkan) (?:teks |tulisan )?yang tadi",
     lambda m: _point_followup("explain")),
    (rf"apa {_POINT}|ini apa|(?:baca|bacakan) {_POINT}",
     lambda m: ("point_and_speak", {"action": "read"})),
    (rf"(?:jelaskan|jelasin|terangkan) (?:apa )?{_POINT}(?: apa)?",
     lambda m: ("point_and_speak", {"action": "explain"})),
    (rf"(?:terjemahkan|artikan|translate) {_POINT}(?: ke (?:bahasa )?indonesia)?",
     lambda m: ("point_and_speak", {"action": "translate"})),
    (rf"(?:kenapa|mengapa) (?:pesan )?(?:error|eror|galat) {_POINT}",
     lambda m: ("point_and_speak", {"action": "debug"})),
    (rf"bandingkan {_POINT} (?:dengan|sama) (?:yang )?(?:tadi|sebelumnya)",
     lambda m: ("point_and_speak", {"action": "compare"})),
    (rf"(buka|klik) {_POINT}",
     lambda m: ("point_and_speak", {"action": "open" if m[1] == "buka" else "click"})),
    (rf"(?:pindahkan|pindahin|geser) (?:jendela |aplikasi )?{_POINT} ke {WORKSPACE} ?({WS_NUM})",
     lambda m: ("point_and_speak", {"action": "move", "workspace": _ws(m[1])})),
    # ── camera hand-gesture mouse ──
    (r"(?:buka|tampilkan|lihat|munculkan|open|show) (?:menu|daftar|panduan|pengaturan|setelan|setting|settings|halaman|panel|kontrol)(?: perintah)? (?:mode )?(?:gestur(?:e)?(?: tangan| kamera)?|mouse (?:tangan|kamera))|"
     r"(?:menu|daftar|panduan|pengaturan|setelan) (?:perintah )?(?:mode )?(?:gestur(?:e)?(?: tangan| kamera)?|mouse (?:tangan|kamera))",
     lambda m: ("open_gesture_settings", {})),
    (r"(?:tutup|sembunyikan|close) (?:menu|daftar|panduan|pengaturan|setelan|halaman|panel) (?:perintah )?(?:mode )?(?:gestur(?:e)?(?: tangan| kamera)?|mouse (?:tangan|kamera))",
     lambda m: ("close_gesture_settings", {})),
    (r"(?:(?:nyalakan|aktifkan|hidupkan|buka|mulai|pakai|gunakan) )?(?:mode )+(?:gestur(?:e)?(?: tangan| kamera)?|mouse (?:tangan|kamera|gestur(?:e)?)|kursor (?:tangan|kamera|gestur(?:e)?))(?: (absolut|absolute|relatif|relative|trackpad))?|"
     r"(?:nyalakan|aktifkan|hidupkan|buka|mulai|pakai|gunakan) (?:(?:mode|kontrol|kendali) )*(?:gestur(?:e)?(?: tangan| kamera)?|mouse (?:tangan|kamera|gestur(?:e)?)|kursor (?:tangan|kamera|gestur(?:e)?))(?: (absolut|absolute|relatif|relative|trackpad))?",
     lambda m: ("gesture_mode", {"on": True, "mode": m[1] or m[2] or ""})),
    (r"(?:matikan|nonaktifkan|hentikan|stop|tutup) (?:(?:mode|kontrol|kendali) )*(?:gestur(?:e)?(?: tangan| kamera)?|mouse (?:tangan|kamera|gestur(?:e)?)|kursor (?:tangan|kamera|gestur(?:e)?))",
     lambda m: ("gesture_mode", {"on": False})),
    (r"(?:ganti |ubah )?(?:mode )?(?:gestur(?:e)?|mouse tangan|mouse kamera) (?:ke |jadi )?(absolut|absolute|relatif|relative|trackpad)",
     lambda m: ("gesture_mode", {"on": True, "mode": m[1]})),
    (r"(?:profil|profile) (?:mode )?(?:gestur(?:e)?|mouse tangan) (?:ke |jadi )?(otomatis|auto|adaptif|desktop|standar|presentasi|presentation|slide|pdf|media|video|musik|browser|web)",
     lambda m: ("gesture_profile", {"profile": m[1]})),
    (r"(?:ganti |ubah |atur |pakai )?profil (?:mode )?(?:gestur(?:e)?|mouse tangan)(?: (?:ke |jadi )?(otomatis|auto|adaptif|desktop|standar|presentasi|presentation|slide|pdf|media|video|musik|browser|web))?",
     lambda m: ("gesture_profile", {"profile": m[1] or ""})),
    (r"(?:mode )?(?:gestur(?:e)?|mouse tangan) (?:untuk |mode )?(presentasi|presentation|slide|media|browser)",
     lambda m: ("gesture_profile", {"profile": m[1]})),
    (r"(?:atur |ubah |set |setel )?(?:sensitivitas|kecepatan) (?:pointer |kursor )?(?:mode )?(?:gestur(?:e)?|mouse tangan)(?: (?:ke |jadi )?(\d{1,2}))",
     lambda m: ("gesture_sensitivity", {"level": int(m[1])})),
    (r"(?:naikkan|tingkatkan|tambah|besarkan|percepat) (?:sensitivitas|kecepatan) (?:pointer |kursor )?(?:mode )?(?:gestur(?:e)?|mouse tangan)|"
     r"(?:pointer |kursor )?(?:mode )?(?:gestur(?:e)?|mouse tangan) (?:lebih |agak )?(?:sensitif|cepat|kencang)",
     lambda m: ("gesture_sensitivity", {"delta": 4})),
    (r"(?:turunkan|kurangi|kecilkan|pelankan) (?:sensitivitas|kecepatan) (?:pointer |kursor )?(?:mode )?(?:gestur(?:e)?|mouse tangan)|"
     r"(?:pointer |kursor )?(?:mode )?(?:gestur(?:e)?|mouse tangan) (?:lebih |agak )?(?:pelan|lambat)",
     lambda m: ("gesture_sensitivity", {"delta": -4})),
    (r"(?:reset|kembalikan) kalibrasi (?:mode )?(?:gestur(?:e)?|mouse tangan|kamera)",
     lambda m: ("gesture_calibrate", {"reset": True})),
    (r"(?:kalibrasi|pusatkan|sesuaikan posisi) (?:kotak |posisi |mode |kamera )?(?:gestur(?:e)?|mouse tangan|tangan)",
     lambda m: ("gesture_calibrate", {"reset": False})),
    (r"(?:status|cek) (?:mode )?(?:gestur(?:e)?|mouse tangan|mouse kamera)|(?:apakah |apa )?(?:mode )?gestur(?:e)? (?:sedang |lagi )?(?:aktif|nyala|menyala)(?: (?:gak|nggak|tidak|kah))?",
     lambda m: ("gesture_status", {})),
    (r"(?:buka|tampilkan|lihat|munculkan) (?:pratinjau|preview|kamera|tampilan|layar|jendela) (?:mode )?(?:gestur(?:e)?|mouse tangan)",
     lambda m: ("gesture_preview", {"show": True})),
    (r"(?:tutup|sembunyikan) (?:pratinjau|preview|kamera|tampilan|jendela) (?:mode )?(?:gestur(?:e)?|mouse tangan)",
     lambda m: ("gesture_preview", {"show": False})),
]


# Digidaw itself: is the AI working, the HUD window
def _in_minutes(number: str, unit: str) -> float:
    return int(number) * {"jam": 60, "menit": 1, "detik": 1 / 60}[unit]


def _heat_part(said: str) -> dict:
    """Which part the question about heat is about; none = all of them."""
    for part, words in (("gpu", r"gpu|vga|kartu grafis|rtx|nvidia"), ("cpu", r"cpu|prosesor|processor"), ("ssd", r"ssd")):
        if re.search(words, said):
            return {"part": part}
    return {}


_NEWS_NUMBER = {"pertama": 1, "kedua": 2, "ketiga": 3, "keempat": 4, "kelima": 5}
ASSISTANT = [
    # on the internet by itself (web_agent): reads several pages and says what it found; "cari X" alone still opens Google
    # the index, the news: no AI needed (15.8 s for one headline, 6 Nov)
    (r"(?:(?:cari tahu|cari|carikan|cek|lihat|berapa)(?: harga| nilai| indeks| posisi)? |(?:harga|nilai|indeks|posisi) )?ihsg(?: (?:hari ini|sekarang|saat ini|berapa|terakhir))*",
     lambda m: ("ihsg", {})),
    (r"(?:(?:cari|carikan|cariin|kasih|berikan|bacakan|lihat|minta|ada|apa) )*(?:rangkuman |ringkasan )?berita(?: apa)?(?: (?:terbaru|terkini|hari ini|sekarang|saat ini|di indonesia|indonesia))*",
     lambda m: ("latest_news", {})),
    # the morning report and its news
    (r"(?:(?:bacakan|berikan|kasih|minta|mana)(?: lagi)? )?(?:laporan pagi|briefing(?: pagi| harian| hari ini)?|laporan harian|berita pagi)(?: lagi| ini| hari ini| dong| sekarang)?",
     lambda m: ("daily_briefing", {})),
    (r"(?:buka|tampilkan) berita (?:(?:yang|nomor|ke) ?)?(pertama|kedua|ketiga|keempat|kelima|\d)(?: tadi)?",
     lambda m: ("open_web_source", {"number": _NEWS_NUMBER.get(m[1], int(m[1]) if m[1].isdigit() else 1)})),
    (r"(?:ceritakan|jelaskan|rincian|detail|cari tahu|lengkapnya) (?:soal |tentang )?berita (?:(?:yang|nomor|ke) ?)?(pertama|kedua|ketiga|keempat|kelima|\d)(?: tadi)?|"
     r"(?:apa|jelaskan|ceritakan|bacakan|lihat)?\s*(?:paket|poin|berita|nomor|opsi|bagian|rincian)\s+(?:ke[- ]?)?(pertama|kedua|ketiga|keempat|kelima|[1-5])(?: itu| tadi)?",
     lambda m: ("news_details", {"number": _NEWS_NUMBER.get(m[1] or m[2], int(m[1] or m[2]) if (m[1] or m[2]).isdigit() else 1)})),
    (r"(?:tambah|tambahkan|masukkan) topik(?: berita| laporan pagi)? (.{2,40})", lambda m: ("add_news_topic", {"topic": m[1]})),
    (r"(?:hapus|buang|hilangkan) topik(?: berita| laporan pagi)? (.{2,40})", lambda m: ("remove_news_topic", {"topic": m[1]})),
    (r"topik(?: berita| laporan pagi)?(?: saya)?(?: apa saja| apa)?", lambda m: ("list_news_topics", {})),
    (r"(?:cari|carikan|cariin|kasih|berikan|bacakan|lihat|minta)?(?: rangkuman| ringkasan)? ?berita (?:(?:terbaru|terkini|hari ini) )*(?:tentang |soal |di |dari )?(?!pagi\b)(.{2,40}?)(?: (?:terbaru|terkini|hari ini|sekarang|saat ini))*",
     lambda m: ("latest_news", {"topic": m[1]})),
    (r"(?:cari tahu|carikan tahu|riset|risetkan|cari informasi|carikan informasi|cari info|carikan info|telusuri internet)",
     lambda m: ("research_web", {"question": ""})),                # (cut off: it went off to read about what had been said before, 7 Nov)
    (r"(?:browsing|jelajahi|jelajah)(?: (?:web|internet))? (?:di|ke) (.{3,200})", lambda m: ("browse_web", {"task": m[0]})),
    (r"(?:cari tahu|carikan tahu|riset|risetkan|cek di internet|cek internet|cari di internet|carikan di internet|cari informasi|carikan informasi|cari info|"
     r"carikan info|telusuri internet|telusuri di internet|browsing|browsing internet|jelajahi internet)(?: (?:tentang|soal|mengenai) (.{2,200})| (.{3,200}))",
     lambda m: ("research_web", {"question": m[1] or m[2]})),
    (r"bandingkan .{3,200}", lambda m: ("research_web", {"question": m[0]})),
    (r"(?:baca|bacakan|apa|lihat) (?:rincian|hasil riset|detail riset|hasil pencarian)(?:nya)?(?: (?:riset|tadi))*|rincian(?:nya)? riset(?:nya)?(?: tadi)?|hasil riset(?:nya)?(?: tadi)?(?: apa)?",
     lambda m: ("web_details", {})),
    (r"buka (?:sumber|link sumber)(?:nya)?(?: (pertama|kedua|ketiga|keempat|kelima|\d))?",
     lambda m: ("open_web_source", {"number": {"pertama": 1, "kedua": 2, "ketiga": 3, "keempat": 4, "kelima": 5}.get(m[1], int(m[1]) if (m[1] or "").isdigit() else 1)})),
    (r"(?:latih|ajari|belajar|rekam)(?: ulang)?(?: suara)? (?:panggilan|nama digidaw|suara panggilan|panggil digidaw)(?: saya|ku)?", lambda m: ("train_my_call", {})),
    (r"(?:perbarui|adaptasi|optimalkan|segarkan) (?:model |suara |deteksi )?panggilan(?: saya|ku)?", lambda m: ("refresh_wake_model", {})),
    (r"(?:hapus|lupakan) (?:latihan|rekaman|suara) panggilan(?: saya|ku)?", lambda m: ("forget_my_call", {})),
    # ── terminal coding agents (Antigravity, Claude Code, Gemini CLI, Codex, Aider) ──
    (r"(?:cek |lihat |apa |bagaimana )?(?:status|keadaan|progres) (agen(?: koding)?|agent|antigravity|anti gravity|antifravity|agy|claude(?: code)?|gemini cli|codex|aider|opencode)(?: sekarang| di terminal)?|"
     r"(?:apakah |apa )?(antigravity|anti gravity|antifravity|agy|claude(?: code)?|gemini cli|codex|aider|opencode|agen(?: koding)?)(?:nya)? (?:sudah |udah |masih )?(?:selesai|beres|kelar|jalan|bekerja|ngapain)(?: belum| sekarang)?|"
     r"(antigravity|anti gravity|antifravity|agy|claude(?: code)?|gemini cli|codex|aider|opencode) (?:lagi |sedang )?ngapain",
     lambda m: ("agent_status", {"agent": m[1] or m[2] or m[3] or ""})),
    (r"(?:pindah|beralih|fokus|lompat|buka|lihat|tampilkan)(?: ke)? (?:jendela |terminal )?(antigravity|anti gravity|antifravity|agy|claude code|codex|aider|opencode)(?: (?:di )?(?:workspace|work space|ws) (\d+)| (?:proyek |project )?([a-z0-9_-]{2,25}))?|"
     r"(?:pindah|beralih|fokus|lompat|buka|lihat|tampilkan)(?: ke)? (?:terminal|jendela) (antigravity|anti gravity|antifravity|agy|claude(?: code)?|gemini(?: cli)?|codex|aider|opencode|agen|agent)(?: (?:di )?(?:workspace|work space|ws) (\d+)| (?:proyek |project )?([a-z0-9_-]{2,25}))?",
     lambda m: ("focus_agent", {
         "agent": " ".join(x for x in (m[1] or m[4] or "", m[3] or m[6] or "") if x),
         **({"workspace": m[2] or m[5]} if (m[2] or m[5]) else {}),
     })),
    (r"(?:apa (?:saja |aja )?yang |file apa (?:saja )?yang )?(?:diubah|diedit|dimodifikasi)(?: oleh)? (?:agen|agent|antigravity|anti gravity|antifravity|agy|claude(?: code)?|codex|aider)(?: tadi)?|"
     r"(?:ringkas|rangkum|cek|lihat) perubahan (?:agen|proyek|project|git)(?: (?:tadi|terakhir|sekarang))?",
     lambda m: ("agent_changes", {})),
    (r"(?:ketik|ketikkan|kirim|kirimkan)(?: instruksi| perintah| pesan)? ke (?:terminal |agen )?(antigravity|anti gravity|antifravity|agy|claude(?: code)?|gemini cli|codex|aider|opencode|agen) "
     r"(.+?)(?: (?:dan|lalu) (?:tekan |klik )?enter)?",
     lambda m: ("send_to_agent", {"agent": m[1], "instruction": m[2], "press_enter": bool(re.search(r" (?:dan|lalu) (?:tekan |klik )?enter$", m[0]))})),
    (r"(?:setujui|izinkan|acc|approve)(?: langkah| perubahan| perintah)? (?:agen|agent|antigravity|anti gravity|antifravity|agy|claude(?: code)?|gemini(?: cli)?|codex|aider|opencode)",
     lambda m: ("respond_to_agent", {"decision": "approve", "agent": "" if "agen" in m[0].split()[-1] or "agent" in m[0].split()[-1] else m[0].split()[-1]})),
    (r"(?:tolak|batalkan|deny|reject)(?: langkah| perubahan| perintah)? (?:agen|agent|antigravity|anti gravity|antifravity|agy|claude(?: code)?|gemini(?: cli)?|codex|aider|opencode)",
     lambda m: ("respond_to_agent", {"decision": "reject", "agent": "" if "agen" in m[0].split()[-1] or "agent" in m[0].split()[-1] else m[0].split()[-1]})),
    (r"(?:jalankan|run) (?:test|tes|pytest|uji) (?:di |pada )?(?:terminal )?(?:(antigravity|anti gravity|antifravity|agy|claude(?: code)?|gemini(?: cli)?|codex|aider|opencode|agen|agent))",
     lambda m: ("respond_to_agent", {"decision": "test", "agent": "" if m[1] in ("agen", "agent") else m[1]})),
    (r"balas(?: ke)? (?:terminal )?(antigravity|anti gravity|antifravity|agy|claude(?: code)?|gemini(?: cli)?|codex|aider|opencode|agen|agent) (.+)",
     lambda m: ("respond_to_agent", {"decision": "reply", "agent": "" if m[1] in ("agen", "agent") else m[1], "message": m[2]})),
    (r"(?:lanjutkan|buka)(?: lagi)? (?:ngoding |koding |coding )?(?:proyek|project) (?:koding )?(?:terakhir|kemarin|tadi|yang dikerjakan agen(?: tadi)?)",
     lambda m: ("open_last_coding_project", {})),
    (r"(?:daftar|lihat|apa saja|apa aja) (?:proyek|project)(?: (?:koding|saya|ku|yang ada))?|(?:proyek|project) apa(?: saja| aja)?",
     lambda m: ("list_coding_projects", {})),
    (r"(?:cek |lihat )?status (?:proyek|project) ([a-z0-9_.\- ]{2,40})",
     lambda m: ("project_status", {"name": m[1].strip()})),
    (r"(?:buka|lanjutkan) (?:proyek|project) (?!saya$|ku$|terakhir$|baru$)(.{2,40})",
     lambda m: ("open_last_coding_project", {"name": m[1].strip()})),
    # ── smart automation rules ("aturan otomatis") ──
    (r"(?:daftar|lihat|cek|apa saja|apa aja) (?:aturan otomatis|otomasi|aturan otomasi)(?: saya| yang aktif)?|"
     r"(?:aturan otomatis|otomasi)(?: saya)? apa(?: saja| aja)?",
     lambda m: ("list_automations", {})),
    (r"(?:matikan|nonaktifkan) (?:aturan(?: otomatis)?|otomasi) (.{2,40})",
     lambda m: ("toggle_automation", {"keyword": m[1], "enabled": False})),
    (r"(?:aktifkan|nyalakan|hidupkan) (?:aturan(?: otomatis)?|otomasi) (.{2,40})",
     lambda m: ("toggle_automation", {"keyword": m[1], "enabled": True})),
    (r"(?:hapus|buang) (?:semua )?(?:aturan(?: otomatis)?|otomasi)(?: (.{2,40}))?",
     lambda m: ("delete_automation", {"keyword": "semua" if "semua" in m[0] and not m[1] else (m[1] or "")})),
    (r"(?:tes|test|uji|coba|coba bunyikan|bunyikan)(?: suara)? alarm(?: nya)?", lambda m: ("test_alarm", {})),
    (r"(?:jadikan|jadiin|pakai)(?: (?:lagu|musik|video))?(?: (?:ini|yang ini))? (?:sebagai |jadi |untuk |menjadi )?(?:nada |suara |bunyi )?alarm(?:nya| saya|ku)?",
     lambda m: ("song_as_alarm", {})),
    (r"(?:jadikan|jadiin|pakai) (?:lagu |musik )?(.{2,60}?) (?:sebagai |jadi |untuk |menjadi )?(?:nada |suara |bunyi )?alarm(?:nya| saya|ku)?",
     lambda m: ("song_as_alarm", {"title": m[1]})),
    (r"(?:atur |buat |set |setel |aktifkan |nyalakan )?(?:volume|suara) alarm(?:nya)? (?:selalu )?(?:100(?: ?persen| ?%)?|penuh|maksimal|maksimum|full|"
     r"jangan (?:ikuti|mengikuti|ikut|sesuai) volume(?: (?:laptop|sistem|aktif|sekarang))?)|"
     r"(?:aktifkan|nyalakan) (?:mode )?(?:volume|suara) alarm (?:penuh|100(?: ?persen| ?%)?|maksimal)",
     lambda m: ("set_alarm_full_volume", {"enabled": True})),
    (r"(?:atur |buat |set |setel )?(?:volume|suara) alarm(?:nya)? (?:ikuti|mengikuti|ikut|sesuai(?: dengan)?) volume(?: (?:laptop|sistem|aktif|sekarang|yang sedang digunakan))?|"
     r"(?:matikan|nonaktifkan) (?:mode )?(?:volume|suara) alarm (?:penuh|100(?: ?persen| ?%)?|maksimal)",
     lambda m: ("set_alarm_full_volume", {"enabled": False})),
    (r"(?:ganti|ubah|atur|pilih|setel|tambah|tambahkan)(?: suara| nada| bunyi| lagu| audio| musik)+ alarm(?:nya)?|"
     r"(?:(?:buka|tampilkan|lihat) )?(?:pengaturan|setelan) alarm", lambda m: ("sound_settings", {})),
    # ── Digidaw quick setup, API keys, and Control Panel sections (instant, works offline) ──
    (r"(?:buka |tampilkan |mulai )?(?:panduan setup|setup cepat|setup awal|setup digidaw|pengaturan awal|wizard setup)(?: digidaw)?|"
     r"(?:atur|isi|ganti|ubah|tambah|buka pengaturan|pengaturan|setelan) (?:api key|kunci api|gemini api key|kunci gemini)(?: digidaw)?",
     lambda m: ("open_setup_settings", {"section": "Setup Cepat"})),
    (r"(?:buka|tampilkan) (?:control panel|kontrol panel|pengaturan digidaw|setelan digidaw|pengaturan cepat)(?: digidaw)?|"
     r"(?:buka|tampilkan) (?:pengaturan|setelan) (ai|suara|pendengaran|folder|media|hp|hud hp|lampu|rutinitas|ruang kerja|umum|proaktif)(?: digidaw)?",
     lambda m: ("open_setup_settings", {"section": m[1] if m[1] else "Setup Cepat"})),
    (r"(?:cek|periksa|status) (?:kesiapan setup|setup digidaw|konfigurasi digidaw|kesiapan digidaw|pengaturan awal)",
     lambda m: ("check_setup_status", {})),
    # ── prices and the time elsewhere: straight from the source, not through a web search and an AI (13 s at the median) ──
    (rf"(?:cek |berapa )?harga (?:koin |crypto |kripto )?({_COIN})(?: (?:hari ini|sekarang|saat ini|berapa))*|({_COIN}) (?:sekarang |hari ini )?(?:harganya )?berapa",
     lambda m: ("coin_price", {"coin": m[1] or m[2]})),
    (r"(?:cek |berapa )?harga emas(?: (?:antam|hari ini|sekarang|saat ini|per gram|segram|berapa))*|emas (?:hari ini |sekarang )?(?:harganya )?berapa", lambda m: ("gold_price", {})),
    (rf"(?:cek |berapa )?(?:kurs|nilai tukar|harga)(?: rupiah)?(?: ke| terhadap)? ({_CURRENCY})(?: (?:hari ini|sekarang|saat ini|berapa|ke rupiah))*",
     lambda m: ("exchange_rate", {"currency": m[1]})),
    (rf"(?:konversi |ubah |tukar |berapa )?(\d+|[a-z]+) ({_CURRENCY})(?: (?:ke|jadi|dalam|berapa|sama dengan))*(?: rupiah| idr)?(?: berapa)?",
     lambda m: ("exchange_rate", {"currency": m[2], "amount": _num(m[1])}) if _num(m[1]) else None),
    (r"(?:sekarang |saat ini )?(?:jam|pukul) berapa(?: sekarang)? di (.{2,20})|di (.{2,20}?) (?:sekarang )?(?:jam|pukul) berapa(?: sekarang)?",
     lambda m: ("world_time", {"place": m[1] or m[2]}) if quick_facts.knows_place(m[1] or m[2]) else None),
    (r"(?:jam|waktu|pukul)(?: sekarang)?(?: di)? (.{2,20})",                      # "jam london", "waktu new york" (Gemini, 20 Nov)
     lambda m: ("world_time", {"place": m[1]}) if quick_facts.knows_place(m[1]) else None),
    # ── counting out loud is not a sum ("berhitung 1-50" is not 1 minus 50) ──
    (r"(?:coba )?(?:berhitung|menghitung)(?: dari)? (\w+) ?(?:-|sampai|hingga|ke) ?(\w+)|(?:coba )?hitung(?: dari)? (\w+) (?:sampai|hingga) (\w+)",
     lambda m: ("count_aloud", {"start": _num(m[1] or m[3]), "end": _num(m[2] or m[4])}) if str(m[1] or m[3]) == "0" or _num(m[1] or m[3]) else None),
    (r"(?:coba )?(?:berhitung|menghitung|hitung) mundur(?: dari)? (\w+)(?: (?:sampai|hingga|ke) (\w+))?",
     lambda m: ("count_aloud", {"start": _num(m[1]), "end": _num(m[2]) if m[2] else 1}) if _num(m[1]) else None),
    # ── sums: exact and instant ("berapa 20 * 30", "10 + 10 berapa", "hitung 25 persen dari 80") ──
    (r"(?:berapa(?: hasil(?:nya)?)?(?: dari)?|hitung(?:kan)?|hasil(?: dari)?)? ?(.*\d.*?)"
     r"(?: (?:berapa|hasilnya(?: berapa)?|sama dengan(?: berapa)?))?(?: ?=)?",
     lambda m: ("calculate", {"sum_said": m[1]}) if calculator.parse(m[1]) else None),
    # ── is the AI working? (must work without the AI) ──
    (r"(?:cek|tes|test|periksa|status)(?: koneksi)? (?:ai|a i|gemini|otak(?: ai)?)(?: (?:saya|digidaw|nya))?|"
     r"(?:apakah|kenapa) ai(?: ?nya)? (?:berfungsi|jalan|normal|tidak (?:jalan|berfungsi|bisa)|error)",
     lambda m: ("ai_status", {})),
    # ── Digidaw self-health, self-healing & Antigravity internal diagnosis ──
    (r"(?:cek|periksa|lihat|status|bagaimana|gimana) (?:kesehatan|kondisi|error|galat|masalah)(?: internal)? (?:digidaw|kamu|dirimu|anda)|"
     r"kesehatan(?: internal)? (?:digidaw|kamu|dirimu)|"
     r"(?:apakah )?(?:kamu|digidaw) (?:baik baik saja|baik baik aja|sehat|normal|aman)(?: kan| nggak| gak| tidak)?|"
     r"(?:kamu|digidaw) (?:ada )?(?:masalah|error|galat|gangguan) apa(?: saja| aja)?|"
     r"(?:ada )?(?:masalah|error|galat|gangguan) apa(?: saja| aja)? (?:di |pada )?(?:digidaw|kamu)|"
     r"(?:kenapa|mengapa) (?:tadi |barusan )?(?:kamu |digidaw )?(?:error|galat|crash|mati|berhenti|bermasalah)",
     lambda m: ("check_digidaw_health", {})),
    (r"(?:coba |tolong )?(?:pulihkan|sembuhkan|perbaiki|reset|segarkan)(?: masalah| gangguan| error)? (?:digidaw|dirimu|kamu|diri sendiri)",
     lambda m: ("heal_digidaw", {})),
    (r"(?:tolong |coba |minta |suruh )?(?:(?:antigravity|antigrafity) (?:untuk )?(?:analisis|analisa|perbaiki|diagnosa|cek) "
     r"(?:(?:masalah|error|galat|crash|gangguan) )?(?:digidaw|kamu|dirimu)|"
     r"(?:analisis|analisa|perbaiki|diagnosa|cek) (?:masalah|error|galat|crash|gangguan) (?:digidaw|kamu|dirimu)"
     r"(?: (?:dengan|lewat|pakai|ke) (?:antigravity|antigrafity))?)|"
     r"(?:kirim|kirimkan|serahkan) (?:catatan |log )?(?:error|galat|crash|masalah)(?: digidaw)? ke (?:antigravity|antigrafity)",
     lambda m: ("diagnose_digidaw_with_antigravity", {})),
    # ── the HUD window ──
    (r"(?:buka|tampilkan|munculkan|perlihatkan|lihat|open|show|keluarkan)(?: lagi)? (?:hud|h u d|ud|u d|uud|u u d|hut|had|ho|hood|hot|"
     r"hut|hat|dashboard|sistem|system|sistim|"
     r"tampilan digidaw|panel digidaw|aplikasi digidaw|jendela digidaw|layar digidaw|digidaw)(?: nya|nya| digidaw)?",
     lambda m: ("show_hud", {})),
    (r"(?:tutup|sembunyikan|minimize|minimalkan|kecilkan) (?:hud|h u d|ud|u d|uud|u u d|hut|dashboard|sistem|system|sistim|tampilan digidaw|jendela digidaw)(?:nya)?(?: (?:di|pada) (?:firefox|chrome|google chrome|brave|edge|chromium|browser))?",
     lambda m: ("hide_hud", {})),
    (r"(?:(?:aktifkan|nyalakan|hidupkan|masuk(?: ke)?|pakai|nyalain|hidupin) )?(?:mode (?:tanpa suara|bisu|mute|silent|eksekusi langsung|cepat tanpa suara)|"
     r"tanpa suara saja|digidaw jangan (?:bicara|berbicara|ngomong)|jangan (?:bicara|berbicara|ngomong)(?: lagi)?|"
     r"(?:matikan|nonaktifkan|bisukan|matiin) suara digidaw)",
     lambda m: ("set_silent_mode", {"enabled": True})),
    (r"(?:matikan|nonaktifkan|hentikan|keluar(?: dari)?|matiin) mode (?:tanpa suara|bisu|mute|silent|eksekusi langsung|cepat tanpa suara)|"
     r"(?:(?:aktifkan|nyalakan|hidupkan|kembali(?: ke)?|pakai) )?mode (?:bersuara|suara)|"
     r"(?:aktifkan|nyalakan|hidupkan|nyalain|hidupin) suara digidaw|"
     r"(?:digidaw )?(?:boleh )?(?:bicara|berbicara|ngomong|bersuara) lagi|kembali bersuara",
     lambda m: ("set_silent_mode", {"enabled": False})),
    (r"(?:cek |lihat )?status mode (?:tanpa suara|bisu|mute|silent|eksekusi langsung)|"
     r"(?:apakah |apa )?mode (?:tanpa suara|bisu|mute|silent|eksekusi langsung) (?:aktif|nyala|hidup|mati)",
     lambda m: ("set_silent_mode", {"enabled": None})),
    (r"(?:(?:aktifkan|nyalakan|hidupkan|masuk(?: ke)?|pakai) )?mode (?:senyap|privasi|diam|jeda|hening)"
     r"(?: (?:selama |untuk )?(\d+|satu|dua|tiga|lima|sepuluh|lima belas|tiga puluh) (menit|jam))?",
     lambda m: ("pause_listening", {"minutes": (_num(m[1]) or 0) * (60 if m[2] == "jam" else 1)} if m[1] else {})),
    (r"(?:(?:perbesar|maksimalkan|maximize|layar penuh(?:kan)?|fullscreen(?:kan)?|full screen(?:kan)?) "
     r"(?:hud|h u d|ud|u d|uud|u u d|hut|had|hood|dashboard|jendela digidaw|tampilan digidaw)(?:nya)?|"
     r"(?:hud|h u d|ud|u d|uud|u u d|hut|had|hood|jendela digidaw|tampilan digidaw)(?:nya)? "
     r"(?:layar penuh|fullscreen|full screen|maksimal|maximize|diperbesar))",
     lambda m: ("window_action", {"action": "fullscreen" if re.search(r"full ?screen|layar penuh", m[0]) else "maximize", "name": "hud"})),
]


# built projects, generated images / files, project versions
PROJECTS = [
    # ── open a built project by name ──
    (r"(?:buka|jalankan|lihat|tampilkan) (?:project|proyek) (?!saya$|ku$)(.+)",
     lambda m: ("open_last_project", {"project": "" if re.fullmatch(r"(?:yang )?(?:terakhir|terbaru)(?: (?:di)?buat)?", m[1]) else m[1]})),
    # ── generate images / files with Antigravity ──
    (r"(?:buat|buatkan|bikin|bikinkan|generate|gambarkan|lukiskan|desain|desainkan)(?: saya| aku| kan)?(?: sebuah| satu| (\d|dua|tiga|empat))?"
     r" (?:gambar|foto|ilustrasi|logo|poster|wallpaper|ikon|icon|banner|lukisan|karikatur|stiker|sticker|thumbnail|avatar|"
     r"desain gambar|image)\b.*", lambda m: ("generate_image", {"description": m[0], "count": _num(m[1]) or 1})),
    (r"(?:buat|buatkan|bikin|bikinkan|generate|susun|susunkan|tulis|tuliskan)(?: saya| aku| kan)?(?: sebuah| satu)?"
     r" (?:file|dokumen|document|word|excel|spreadsheet|tabel excel|presentasi|powerpoint|ppt|slide|pdf|laporan|surat|makalah|"
     r"proposal|cv|resume|daftar riwayat hidup|invoice|faktur|template|rpp|esai|essay|artikel|modul|kuesioner)\b.*",
     lambda m: ("create_file", {"description": m[0]})),
    (r"(?:buka )?(?:hasil generate|file (?:yang )?(?:tadi|terakhir) (?:dibuat|di-?generate))",
     lambda m: ("open_generated", {"which": "terakhir"})),
    (r"(?:buka |lihat )?gambar (?:tadi|terakhir|yang tadi)",
     lambda m: ("open_last_screenshot", {}) if sc.screenshot_lately() else ("open_generated", {"which": "terakhir"})),
    (r"buka folder (?:hasil )?(?:generate|gambar|hasil)", lambda m: ("open_generated", {"which": "folder"})),
    (r"(?:status|progres) (?:pembuatan )?(?:gambar|file|generate)", lambda m: ("generate_status", {})),
    (r"(?:batalkan|batal|hentikan) (?:pembuatan )?(?:gambar|file)(?: nya)?", lambda m: ("cancel_generate", {})),
    # ── projects: where, versions ──
    (r"(?:di ?mana|dimana) (?:lokasi |letak |folder )?(?:project|proyek)(?: saya| ku| yang (?:sudah )?dibuat)?"
     r"(?: (?:disimpan|berada|ada|tersimpan))?|(?:lokasi|letak) (?:folder )?(?:project|proyek)(?: saya| ku)?",
     lambda m: ("project_location", {})),
    (r"(?:kembalikan|pulihkan|rollback|undo) (?:project|proyek) (.+?)(?: ke versi (?:sebelumnya|lama|(\w+)))?",
     lambda m: ("restore_project_version", {"project": m[1], "version": _num(m[2])})),
    (r"(?:kembalikan|pulihkan|rollback) (?:project|proyek)?(?: ?nya)? ?ke versi (?:sebelumnya|lama|(\w+))",
     lambda m: ("restore_project_version", {"project": "", "version": _num(m[1])})),
    (r"(?:batalkan|undo) perubahan (?:terakhir|tadi)(?: (?:di|pada|ke) (?:project|proyek) (.+))?",
     lambda m: ("restore_project_version", {"project": m[1] or "", "version": 0})),
    (r"(?:riwayat|history|daftar) versi(?: (?:project|proyek))?(?: (.+))?|riwayat (?:project|proyek)(?: (.+))?",
     lambda m: ("project_history", {"project": m[1] or m[2] or ""})),
    (r"apa (?:saja )?yang (?:di)?ubah (?:di|pada|dari) (?:project|proyek)(?: (.+))?|"
     r"(?:perubahan|update) (?:terakhir )?(?:di |pada )?(?:project|proyek)(?: (.+))?",
     lambda m: ("project_changes", {"project": m[1] or m[2] or ""})),
]


# security follow-ups
SECURITY = [
    # ── security follow-ups ──
    (r"(?:bersihkan|hapus) (?:entri |program )?startup(?: (?:yang )?yatim)?|bersihkan entri yatim",
     lambda m: ("clean_orphan_startup", {})),
    (r"(?:tutup|matikan|hentikan) (?:semua )?(?:aplikasi |app )?(?:remote(?: access)?|teamviewer|anydesk|rustdesk|ultraviewer)",
     lambda m: ("close_remote_access_apps", {})),
    (r"(?:jalankan|lakukan|mulai) (?:quick scan|scan cepat)(?: defender)?|scan virus(?: sekarang)?|quick scan(?: defender)?",
     lambda m: ("defender_scan", {"kind": "quick"})),
    (r"(?:jalankan|lakukan|mulai) (?:full scan|scan penuh|scan menyeluruh)(?: defender)?|full scan(?: defender)?",
     lambda m: ("defender_scan", {"kind": "full"})),
    (r"(?:scan|pindai|cek|periksa) file (?:itu|tadi|terakhir|yang tadi|yang baru)", lambda m: ("scan_file", {})),
    (r"hapus file (?:itu|tadi|yang tadi)", lambda m: _flagged_delete()),
]


# sleep timer, browser navigation, the open document, what's on screen
SCREEN = [
    # ── vision-to-agenda: save schedules / deadlines visible on screen into Digidaw's agenda ──
    (r"(?:tolong |coba )?(?:masukkan|catat(?:kan)?|simpan(?:kan)?|tambahkan|tambah|ambil|ekstrak|jadwalkan) "
     r"(?:semua )?(?:jadwal|agenda|acara|deadline|tenggat(?: tugas| waktu)?|tugas|rapat|meeting)"
     r"(?: (?:yang (?:ada |tampak )?)?(?:di|dari|pada) layar(?: ini)?)(?: (?:ini )?(?:ke|di|dalam) agenda)?|"
     r"(?:tolong |coba )?(?:masukkan|catat(?:kan)?|simpan(?:kan)?|tambahkan|tambah) "
     r"(?:jadwal|acara|deadline|tenggat|tugas)(?: ini)? (?:dari layar )?ke agenda(?: dari layar)?",
     lambda m: ("capture_agenda_from_screen", {"hint": m[0]})),
    # ── screen vision & debugging ──
    (r"(?:bantu |tolong )?debug(?:kan)?(?:\s+(?:error|kodenya|kodingannya|programnya|skripnya|kode|program|skrip))?(?:\s+(?:ini|di terminal|di layar|layar))?|"
     r"kenapa (?:kodenya|programnya|skripnya|kodingannya) error|"
     r"(?:cek|periksa|analisis) error (?:kodenya|kodingannya|programnya|skripnya)|"
     r"ada bug apa(?: di layar| di kode)?",
     lambda m: ("debug_screen", {"question": m[0]})),
    (r"(?:apa|lihat|baca|jelaskan) (?:yang ada di )?(?:layar(?:ku)?|tampilan)(?: ini)?|"
     r"layarku lagi (?:buka|tampilkan) apa",
     lambda m: ("analyze_screen", {"question": m[0]})),
    # ── sleep timer ──
    (r"(?:matikan|hentikan|stop|pause) (?:musik|lagu)(?:nya)? (?:(?:dalam|setelah|sesudah) )?(\d+) (menit|jam|detik)(?: lagi)?|sleep timer (\d+) (menit|jam|detik)",
     lambda m: ("sleep_timer", {"minutes": _in_minutes(m[1] or m[3], m[2] or m[4]), "target": "music"})),
    (r"(?:matikan|shutdown) (?:laptop|komputer|pc)(?:nya)? (?:dalam|setelah|sesudah) (\d+) (menit|jam)",
     lambda m: ("sleep_timer", {"minutes": int(m[1]) * (60 if m[2] == "jam" else 1), "target": "laptop"})),
    # ── browser / window navigation ──
    (r"(?:scroll|gulir|geser)(?: ke)? (?:bawah|turun)(?: (\d+) kali)?|(?:scroll|gulir)(?: aja)?(?: (?:instagram|halaman(?:nya)?|layar|terus))?",
     lambda m: ("navigate", {"action": "scroll_down", "times": int(m[1] or 1)})),
    (r"(?:scroll|gulir|geser)(?: ke)? (?:atas|naik)(?: (\d+) kali)?", lambda m: ("navigate", {"action": "scroll_up", "times": int(m[1] or 1)})),
    (r"(?:kembali|balik|back)(?: lagi)?(?: ke halaman sebelumnya)?|halaman sebelumnya", lambda m: ("navigate", {"action": "back"})),
    (r"(?:maju|forward)(?: ke halaman berikutnya)?|halaman berikutnya", lambda m: ("navigate", {"action": "forward"})),
    (r"(?:refresh|reload|muat ulang)(?: (?:halaman|page|tab))?(?: ini)?", lambda m: ("navigate", {"action": "refresh"})),
    (r"(?:buka )?tab baru", lambda m: ("navigate", {"action": "new_tab"})),
    (r"(?:(?:pindah|beralih|lanjut) )?(?:(?:ke )?tab|ke tap|ketab|kedap) (?:berikutnya|selanjutnya|sebelah)", lambda m: ("navigate", {"action": "next_tab"})),
    (r"(?:(?:pindah|beralih|balik|kembali) )?(?:(?:ke )?tab|ke tap|ketab|kedap) sebelumn+ya", lambda m: ("navigate", {"action": "previous_tab"})),
    (r"buka (?:lagi )?tab yang (?:tadi|baru) (?:di)?tutup", lambda m: ("navigate", {"action": "reopen_tab"})),
    (r"(?:ke )?paling (atas|bawah)(?: halaman)?", lambda m: ("navigate", {"action": "top" if m[1] == "atas" else "bottom"})),
    # ── offline local semantic RAG ("indeks dokumen", "cari di dokumen saya tentang ...") ──
    # ── Obsidian Second Brain & Skill Notes (checked before generic notes/RAG) ──
    (r"(?:buka|tampilkan|lihat) (?:papan |pusat |panel )?tugas (?:di )?obsidian",
     lambda m: ("open_obsidian_tasks", {})),
    (r"(?:tutup|sembunyikan) (?:papan |pusat |panel )?tugas (?:di )?obsidian",
     lambda m: ("close_obsidian_tasks", {})),
    (r"(?:(?:apa saja|apa aja|apa|cek|sebutkan|bacakan|lihat|daftar|list) )?tugas(?: saya)?"
     r"(?: (?:yang )?(hari ini|besok|lusa|terlambat|tanpa tenggat|selesai|aktif))? (?:di )?obsidian"
     r"(?: (?:yang )?(hari ini|besok|lusa|terlambat|tanpa tenggat|selesai|aktif))?",
     lambda m: ("obsidian_list_tasks", {"period": m[1] or m[2] or "aktif"})),
    (r"(?:tambah|tambahkan|catat|buat) tugas (?:di )?obsidian (.{2,500})",
     lambda m: ("obsidian_add_task", {"task": m[1], "topic": "", "category": "daily"})),
    (r"(?:tunda|jadwalkan|ubah tenggat) tugas (.{2,160}?) (?:di )?obsidian (?:sampai|ke|jadi|untuk) (.{2,35})|"
     r"(?:tunda|jadwalkan|ubah tenggat) tugas (.{2,160}?) (?:sampai|ke|jadi|untuk) (.{2,35}?) (?:di )?obsidian",
     lambda m: ("obsidian_reschedule_task", {"query": (m[1] or m[3]).strip(), "due": (m[2] or m[4]).strip()})),
    (r"(?:buka|tampilkan|lihat|liat) (?:canvas|kanvas|peta visual|peta) otak digidaw(?: (?:di |ke )?obsidian)?",
     lambda m: ("obsidian_open_canvas", {})),
    (r"(?:buka|tampilkan|lihat|liat) (?:isi )?otak digidaw(?: (?:di |ke )?obsidian)?",
     lambda m: ("obsidian_open_brain", {})),
    (r"(?:sinkron(?:kan)?|perbarui|update|ekspor|salin) (?:isi )?otak digidaw(?: (?:ke|di) obsidian)?",
     lambda m: ("obsidian_sync_brain", {})),
    (r"(?:buka|edit|ubah) instruksi (?:pribadi|digidaw)(?: (?:di |ke )?obsidian)?",
     lambda m: ("obsidian_open_instructions", {})),
    (r"(?:muat ulang|reload|refresh|sinkron(?:kan)?) instruksi (?:obsidian|digidaw|pribadi)",
     lambda m: ("obsidian_reload_instructions", {})),
    (r"(?:jalankan|jalanin|eksekusi|mulai) (?:playbook|sop)(?: obsidian)? (.{2,80})",
     lambda m: ("obsidian_run_playbook", {"name": m[1].strip()})),
    (r"(?:buat|bikin|simpan|jalankan)? ?(?:review|rekap|rangkuman) mingguan(?: (?:di |ke )?obsidian)?",
     lambda m: ("obsidian_weekly_review", {})),
    (r"(?:cari|carikan|cariin|cek|tanya)(?: di| ke)? (?:obsidian|vault obsidian)(?: tentang| soal| mengenai)? (.{2,200})|"
     r"(?:cari|carikan|cariin)(?: di)? catatan (?:skill|proyek|kuliah|playbook)(?: obsidian)?(?: tentang| soal| mengenai)? (.{2,200})|"
     r"di obsidian(?: saya| ku)? (.{2,200})",
     lambda m: ("obsidian_search", {"query": (m[1] or m[2] or m[3]).strip()})),
    (r"(?:indeks|perbarui indeks|scan indeks|memindai indeks) (?:dokumen|berkas|file|catatan|materi|pengetahuan|obsidian)(?: (?:saya|ku|lokal))?(?: (?:di |folder )?(.+))?",
     lambda m: ("index_local_knowledge", {"folder": (m[1] or "").strip()})),
    (r"(?:status|cek|lihat) indeks (?:dokumen|pengetahuan|catatan|lokal)(?: saya)?",
     lambda m: ("knowledge_index_status", {})),
    (r"(?:cari|carikan|cariin|cek|tanya)(?: di| ke)? (?:dokumen|catatan|materi|memori|catatan dan dokumen|dokumen dan catatan)(?: (?:saya|ku|lokal))?(?: tentang| soal| mengenai)? (.+)|"
     r"di (?:dokumen|catatan|materi|memori)(?: (?:saya|ku))?(?: kemarin| minggu lalu)? (.+)",
     lambda m: ("search_local_knowledge", {"query": (m[1] or m[2]).strip()})),
    # ── the document that is open ──
    (r"(?:(?:analisis|analisa|cek|lihat) )?(?:(?:ini )?(?:file|dokumen|berkas) apa(?: ini)?|ini (?:file|dokumen|berkas) apa|info file(?: ini)?)",
     lambda m: ("analisis_dokumen", {"pertanyaan": "file apa ini"})),
    (r"(?:rangkum|ringkas|rangkumkan|ringkaskan|buat (?:ringkasan|rangkuman)|simpulkan|jelaskan|terjemahkan|analisis|analisa)"
     r"(?: isi)? (?:dokumen|file|berkas|pdf|word|excel|presentasi|slide|tabel|laporan|makalah|skripsi|jurnal)(?: ini| yang (?:sedang )?(?:saya )?buka)?"
     r"(?: (?:secara )?(?:lengkap|detail|singkat))?", lambda m: ("analisis_dokumen", {"pertanyaan": m[0]})),
    (r"apa (?:isi|inti|kesimpulan|poin penting) (?:dari )?(?:dokumen|file|pdf|laporan|presentasi) ini",
     lambda m: ("analisis_dokumen", {"pertanyaan": m[0]})),
    (r"(?:simpan|catat) (?:hasil )?(?:analisis|rangkuman|ringkasan)(?: dokumen)?(?: tadi| itu| ini)?",
     lambda m: ("simpan_hasil_analisis", {})),
    (r"(?:diagnosa|diagnosis|cek masalah|periksa masalah) (?:sistem|komputer|laptop|pc|windows)(?: (?:minggu ini|seminggu))?",
     lambda m: ("diagnosa_sistem", {"jam_terakhir": 168 if "minggu" in m[0] else 24})),
    # ── what's on screen ──
    (r"tutup tab(?: (?:ini|sekarang|yang ini|yang sedang dibuka))?", lambda m: ("close_current_tab", {})),
    (r"(?:tutup|close) tab (.+?)(?: (?:di|pada) (?:chrome|firefox|browser|brave|edge))?", lambda m: ("close_tab", {"name": m[1]})),
    (r"(?:(?:pindah|beralih|switch|balik|kembali|buka) )?(?:ke tab|ke tap|ketab|kedap) "
     r"(?!baru\b|berikutnya\b|selanjutnya\b|sebelah\b|sebelumn+ya\b|suara\b|air\b|udara\b)(.+)",
     lambda m: ("switch_tab", {"name": m[1]})),
    (r"(?:ringkas|ringkaskan|rangkum|rangkumkan|jelaskan|simpulkan|ringkasan|rangkuman) (?:isi )?(?:halaman|artikel|berita|web|website|situs|page|tab)"
     r"(?: web)? (?:ini|yang (?:lagi |sedang )?(?:saya |aku )?(?:buka|baca|kebuka|terbuka|dibuka|dibaca))", lambda m: ("summarize_current_page", {})),
    (r"(?:halaman|artikel|berita) ini (?:tentang|membahas) apa", lambda m: ("summarize_current_page", {})),
    (r"(?:simpan|bookmark|tandai) (?:link|halaman|url|alamat|situs)(?: web)? ini", lambda m: ("save_current_link", {})),
    (r"(?:salin|copy|kopi) (?:link|url|alamat)(?: (?:halaman|web))?(?: ini)?", lambda m: ("copy_current_link", {})),
    (r"(?:saya )?(?:sedang )?(?:buka|lihat) (?:halaman |jendela |aplikasi )?apa(?: sekarang)?|ini (?:halaman|jendela|aplikasi) apa",
     lambda m: ("active_window_info", {})),
]


# the daily recap, Digidaw's own performance, watches
DAY = [
    # the day in one breath (daily.py) and what Digidaw keeps an eye on (watchers.py)
    (r"(?:(?:berikan|kasih|bacakan|buatkan|minta) )?(?:rangkuman|ringkasan|rekap|recap|rekapan|laporan|resume)"
     r"(?: (?:kegiatan|aktivitas|harian))?(?: (?:saya|ku|aku))? (?:hari ini|harian)|"
     r"(?:apa saja|apa aja|ngapain aja|ngapain saja) (?:yang )?(?:saya|aku) (?:lakukan |kerjakan )?hari ini|"
     r"hari ini (?:saya|aku) ngapain (?:aja|saja)",
     lambda m: ("daily_recap", {})),
    # how well Digidaw itself did ("laporan kinerja minggu ini")
    (r"(?:(?:berikan|kasih|bacakan|minta) )?(?:laporan )?(?:kinerja|performa)(?: (?:kamu|digidaw|anda|mu))?"
     r"(?: (hari ini|minggu ini|seminggu|tujuh hari|7 hari))?|seberapa (?:bagus|baik) (?:kamu|digidaw)"
     r"(?: (hari ini|minggu ini))?",
     lambda m: ("performance_report", {"days": 7 if (m[1] or m[2] or "").startswith(("minggu", "seminggu", "tujuh", "7"))
                                       else 1})),
    (r"(?:(?:berikan|kasih|bacakan|minta|cek|bagaimana|gimana) )?(?:laporan )?mutu(?: (?:kamu|digidaw|anda|mu))?(?: (?:hari ini|minggu ini|mingguan|seminggu))?|"
     r"apa (?:saja )?yang (?:memburuk|membaik)(?: minggu ini)?|apakah (?:kamu|digidaw) (?:membaik|memburuk)(?: minggu ini)?",
     lambda m: ("quality_report", {"days": 7})),
    (r"(?:sudah |tadi |ada )?berapa lama(?: (?:saya|aku))?(?: tadi)? (?:pergi|keluar|meninggalkan laptop|tidak di sini|nggak di sini)(?: tadi)?|"
     r"(?:tadi )?(?:saya|aku) (?:pergi|keluar) (?:sudah )?berapa lama(?: tadi)?",       # 11 Nov 20:29: answered with the day's screen time
     lambda m: ("how_long_away", {})),
    (r"(?:sudah )?berapa lama (?:saya|aku) (?:di depan|pakai|main|memakai|menggunakan|nge-?laptop di) (?:laptop|komputer|pc)"
     r"(?: hari ini)?|(?:screen time|waktu layar)(?: (?:saya|ku|aku))?(?: hari ini)?",
     lambda m: ("screen_time", {})),
    (r"(?:apa saja |apa aja |apa )?yang (?:sedang )?(?:kamu |digidaw |anda )?pantau(?: sekarang)?|daftar pantauan",
     lambda m: ("list_watches", {})),
    (r"(?:batalkan|hentikan|stop|matikan) (?:semua )?pantauan(?: (.+))?|(?:tidak|nggak|gak|ga) usah (?:dipantau|pantau|"
     r"dikabari|kabari)(?: lagi)?",
     lambda m: ("cancel_watch", {"what": m[1] or ""})),
]


# smart lamps (smarthome.py)
def _sounds_back(said: str) -> bool:
    """A phrase of at most four words, one of them close to "kembali"/"pulang"/"balik", while the user is out or just back."""
    import difflib
    words = said.split()
    if not 1 <= len(words) <= 4 or re.search(r"\b(?:pergi|keluar|berangkat|tidur|jangan|kabari|kabarin)\b", said):
        return False
    if not any(max(difflib.SequenceMatcher(None, w, t).ratio() for t in ("kembali", "pulang", "balik")) >= 0.75 for w in words if len(w) >= 4):
        return False
    return assist.gone_out() or assist.just_back(60)


def _is_routine(name: str) -> bool:
    """A routine of this name exists ("mode santai" is the routine, which runs first: this route stays out of its way)."""
    import protocols
    return name.lower() in protocols.names()


LAMPS = [
    # full 4-zone RGB keyboard settings window (/keyboard)
    (r"(?:buka|tampilkan|lihat|munculkan|open|show) (?:menu|pengaturan|setelan|setting|settings|halaman|jendela|panel|kontrol) "
     r"(?:lampu |rgb |warna |backlight )?(?:keyboard|papan ketik)(?:nya)?(?: laptop)?|"
     r"(?:menu|pengaturan|setelan) (?:lampu |rgb |warna |backlight )?(?:keyboard|papan ketik)(?:nya)?(?: laptop)?|"
     r"(?:atur|setting) (?:lampu |rgb )(?:keyboard|papan ketik)(?:nya)?(?: laptop)?",
     lambda m: ("open_keyboard_settings", {})),
    (r"(?:tutup|close|sembunyikan) (?:menu|pengaturan|setelan|setting|settings|halaman|jendela|panel) "
     r"(?:lampu |rgb |warna |backlight )?(?:keyboard|papan ketik)(?:nya)?(?: laptop)?",
     lambda m: ("close_keyboard_settings", {})),
    # the keyboard's own light first: "matikan lampu keyboard" is no lamp called "keyboard" (the room lamp would have gone off)
    (r"(?:matikan|padamkan|matiin|offkan|nonaktifkan) (?:lampu |rgb |cahaya |backlight |lampu rgb )?(?:keyboard|papan ketik)(?:nya)?(?: laptop)?|"
     r"(?:matikan|padamkan|matiin|offkan|nonaktifkan) (?:rgb|lampu rgb|backlight)(?:nya)?(?: (?:laptop|keyboard))?|"
     r"(?:matikan|padamkan|matiin|offkan|nonaktifkan) (?:lampu|cahaya) laptop(?:nya)?|"
     r"(?:lampu |rgb |cahaya |backlight )(?:keyboard|papan ketik|laptop)(?:nya)? (?:mati|matikan|off|dimatikan)|rgb(?: laptop| keyboard)?(?:nya)? (?:mati|matikan|off)",
     lambda m: ("keyboard_backlight", {"on": False})),                      # ("matikan RGB keyboard": "kurang jelas", 21 Nov)
    (r"(?:nyalakan|hidupkan|nyalain|hidupin|aktifkan) (?:lampu |rgb |cahaya |backlight |lampu rgb )?(?:keyboard|papan ketik)(?:nya)?(?: laptop)?(?: lagi)?|"
     r"(?:nyalakan|hidupkan|nyalain|hidupin|aktifkan) (?:rgb|lampu rgb|backlight)(?:nya)?(?: (?:laptop|keyboard))?(?: lagi)?|"
     r"(?:nyalakan|hidupkan|nyalain|hidupin|aktifkan) (?:lampu|cahaya) laptop(?:nya)?(?: lagi)?|"
     r"(?:lampu |rgb |cahaya |backlight )(?:keyboard|papan ketik|laptop)(?:nya)? (?:nyala|nyalakan|on|hidup|dinyalakan)|rgb(?: laptop| keyboard)?(?:nya)? (?:nyala|nyalakan|on|hidup)",
     lambda m: ("keyboard_backlight", {"on": True})),
    # laptop keyboard RGB colour, animated effect, and brightness (Acer Nitro acer-wmi)
    (rf"(?:(?:ubah|ganti|set|setel|atur|buat|bikin|nyalakan|hidupkan|pasang) )?(?:warna )?{_KB_TARGET} "
     rf"(?:ke |jadi |menjadi |di )?(?:warna )?{_KB_COLOR}|"
     rf"(?:(?:ubah|ganti|set|setel|atur|pasang) )?warna {_KB_COLOR} (?:untuk |di |pada )?{_KB_TARGET}",
     lambda m: ("keyboard_color", {"color": m[1] or m[2]})),
    (rf"(?:(?:ubah|ganti|set|setel|atur|aktifkan|pasang|buat|bikin) )?(?:(?:mode|model|efek|effect|gaya|suasana) )?{_KB_TARGET} "
     rf"(?:ke |jadi |menjadi )?(?:(?:mode|model|efek|effect|gaya|suasana|warna) )?{_KB_EFFECT}|"
     rf"(?:(?:ubah|ganti|set|setel|atur|aktifkan|pasang) )?(?:mode|efek|effect) {_KB_EFFECT} (?:untuk |di |pada )?{_KB_TARGET}",
     lambda m: ("keyboard_effect", {"effect": m[1] or m[2]})),
    (rf"(?:(?:atur|set|setel|ubah|naikkan|tingkatkan|turunkan|kecilkan|besarkan|redupkan|terangkan) )?"
     rf"(?:(?:kecerahan|terang|brightness) )?{_KB_TARGET} (?:ke |jadi |di )?(\d{{1,3}}) ?(?:persen|%)?",
     lambda m: ("keyboard_brightness", {"percent": int(m[1])})),
    (rf"{_KB_TARGET} (?:lebih|agak|sedikit|dikit|kurang) (terang|redup|gelap)(?:in|kan)?(?: lagi| sedikit| dikit)?|"
     rf"(?:(?:tingkatkan|naikkan|tambah|besarkan|turunkan|kurangi|kecilkan) kecerahan|(?:terangkan|terangin|redupkan|redupin|gelapkan)) "
     rf"{_KB_TARGET}(?: lagi| sedikit| dikit)?",
     lambda m: ("keyboard_brightness", {"percent": 30 if re.search(r"terang|naik|tingkat|tambah|besar", m[0]) else -30, "relative": True})),
    # smart lamps (smarthome.py): moods, a bit brighter / dimmer, then on / off, brightness, colour, status
    # (not "matikan lampu kamar tidur": that's the bedroom lamp going off, not the "tidur" mood)
    (rf"(?!(?:matikan|padamkan|matiin|padamin|nyalakan|hidupkan|nyalain|hidupin|idupin|redupkan|terangkan|redupin|"
     rf"terangin|status|cek) )(?:\w+ )?{_LAMP} (?:(?:udah|sudah) )?(?:ke |jadi |menjadi )?(?:(?:mode|model|mood|suasana|nuansa|untuk|buat) )?{_SCENE}",
     lambda m: ("lamp_scene", {"scene": m[2], "name": m[1]})),     # ("lampu model santai": "model" was taken for the lamp's name, 18 Nov)
    (rf"(?:(?:aktifkan|nyalakan|pasang|ubah ke|ganti ke|set) )?(?:suasana|nuansa|mode lampu|lampu mode) {_SCENE}",
     lambda m: ("lamp_scene", {"scene": m[1]})),
    # "mode kerja" with no routine of that name (the user deleted the built-in one): the lamp's mood of that name. A routine called so
    # runs first (routines.handle), and "mode tidur" is the smart sleep
    (rf"(?:(?:aktifkan|pasang|ubah ke|ganti ke|set) )?mode (?!tidur\b){_SCENE}",
     lambda m: ("lamp_scene", {"scene": m[1]}) if smarthome.has_lamps() and not _is_routine(m[1]) else None),
    (rf"{_LAMP} (?:lebih|agak|sedikit|dikit|kurang) (terang|redup|gelap)(?:in|kan)?(?: lagi| sedikit| dikit)?|"
     rf"(?:terangkan|redupkan|terangin|redupin|gelapkan) {_LAMP} (?:lagi|sedikit|dikit|sedikit lagi)",
     lambda m: ("lamp_brightness", {"percent": 30 if "terang" in m[0] else -30,     # ("kurang terang" = brighter)
                                    "relative": True, "name": m[1] or m[3]})),
    (r"(?:lebih|agak|sedikit|dikit) (terang|redup|gelap)(?:an|in|kan)?(?: lagi| sedikit| dikit)?|"
     r"(?:terangkan|redupkan|terangin|redupin|gelapkan|gelapin)(?: lagi| sedikit| dikit)?",
     lambda m: ("lamp_brightness", {"percent": 30 if "terang" in m[0] else -30, "relative": True})
     if smarthome.has_lamps() and smarthome.changed_by_user_since(time.time() - 600) else None),
    (r"(?:sekali |dikit |sedikit |tambah |naik |turun |kurang )?lagi(?: dong| deh| ya)?|(?:dikit|sedikit)(?: (?:dong|aja|saja))?|"
     r"sekali lagi|ulangi(?: lagi)?", lambda m: _repeat_last(m[0])),
    (r"bukan (?!itu\b|ini\b|yang\b|begitu\b|gitu\b|dia\b|saya\b|aku\b|kamu\b|anda\b|apa\b)(.{2,40})",
     lambda m: _resolved("open", m[1], sure_only=True)),
    (r"(?:kapan|jam berapa|pukul berapa) matahari (?:terbenam|terbit|tenggelam)(?: hari ini)?|"
     r"matahari (?:terbenam|terbit|tenggelam) (?:jam|pukul) berapa(?: hari ini)?",
     lambda m: ("sun_today", {})),
    (r"(?:nyalakan|hidupkan|nyalain|idupin|hidupin) lampu(?:nya)? (?:(?:jadi|ke|warna|menjadi) )*(merah muda|biru muda|putih hangat|putih dingin|kuning hangat|merah|hijau|biru|kuning|oranye|jingga|ungu|pink|toska|cyan|putih)",
     lambda m: ("lamp_color", {"color": m[1], "name": "lampu"})),      # on, and that colour (it was a lamp called "lampu merah": on, in whatever colour it had)
    (r"(?:ada )?(?:pengingat|alarm|timer) apa(?: saja| aja)?(?: hari ini| sekarang)?", lambda m: ("list_timers", {})),
    (r"(?:nyalakan|hidupkan|nyalain|idupin|hidupin|aktifkan) (?:semua )?(lampu(?: (?!jadi\b|ke\b|warna\b|menjadi\b|di\b|nyala|mati|hidup|padam|on\b|off\b|\d)\w+)?)|(lampu(?: (?!jadi\b|ke\b|warna\b|menjadi\b|di\b|nyala|mati|hidup|padam|on\b|off\b|\d)\w+)?) (?:nyala|on|hidup)(?:kan)?",
     lambda m: ("lamp_power", {"on": True, "name": m[1] or m[2]})),
    (r"(?:matikan|padamkan|matiin|padamin) (?:semua )?(lampu(?: (?!jadi\b|ke\b|warna\b|menjadi\b|di\b|nyala|mati|hidup|padam|on\b|off\b|\d)\w+)?)|(lampu(?: (?!jadi\b|ke\b|warna\b|menjadi\b|di\b|nyala|mati|hidup|padam|on\b|off\b|\d)\w+)?) (?:mati|off|padam)(?:kan)?",
     lambda m: ("lamp_power", {"on": False, "name": m[1] or m[2]})),
    (r"(?:tingkatkan|naikkan|tambah|besarkan|terangkan) kecerahan (lampu(?:nya)?)", lambda m: ("lamp_brightness", {"percent": 30, "relative": True, "name": m[1]})),
    (r"(?:turunkan|kurangi|kecilkan|redupkan) kecerahan (lampu(?:nya)?)", lambda m: ("lamp_brightness", {"percent": -30, "relative": True, "name": m[1]})),
    (r"(?:\w{3,8} |(?:atur|set|setel|ubah|turunkan|naikkan|tingkatkan) )?(?:kecerahan )?(lampu(?: (?!jadi\b|ke\b|warna\b|menjadi\b|di\b|nyala|mati|hidup|padam|on\b|off\b|\d)\w+)?) (?:ke |jadi |di )?(\d{1,3}) ?(?:persen|%)?|"
     r"(?:redupkan|terangkan|redupin|terangin) (lampu(?: (?!jadi\b|ke\b|warna\b|menjadi\b|di\b|nyala|mati|hidup|padam|on\b|off\b|\d)\w+)?)(?: (?:ke |jadi )?(\d{1,3}) ?(?:persen|%)?)?",
     lambda m: ("lamp_brightness", {"percent": int(m[2] or m[4] or (30 if "redup" in m[0] else 100)), "name": m[1] or m[3]})),
    (r"(lampu)(?:nya)? (?:redupin|redupkan|diredupin|diredupkan|dibikin redup|dibuat redup)(?: dong| dikit| sedikit)?",
     lambda m: ("lamp_brightness", {"percent": 30, "name": "lampu"})),
    (r"(?:\w+ )?(?:warna )?(lampu(?: (?!jadi\b|ke\b|warna\b|menjadi\b|di\b|nyala|mati|hidup|padam|on\b|off\b|\d|putih\b|merah\b|biru\b|kuning\b|hijau\b|ungu\b)\w+)?) (?:jadi |ke |warna |menjadi |mode )*"
     r"(merah muda|biru muda|putih hangat|putih dingin|kuning hangat|merah|hijau|biru|kuning|oranye|jingga|ungu|pink|toska|"
     r"cyan|putih|hangat|netral)",
     lambda m: ("lamp_color", {"color": m[2], "name": re.sub(r"\s+(?:mode|warna)$", "", m[1])})),     # ("lampu mode merah": a lamp called "lampu mode")
    (r"(?:\w{3,8} )?warna (merah muda|biru muda|putih hangat|putih dingin|kuning hangat|merah|hijau|biru|kuning|oranye|jingga|ungu|pink|toska|cyan|putih)",
     lambda m: ("lamp_color", {"color": m[1], "name": "lampu"}) if smarthome.has_lamps() else None),
    (r"(?:apakah |apa )(lampu(?:nya)?(?: (?!jadi\b|ke\b|warna\b|menjadi\b|di\b|sedang\b|lagi\b|masih\b|nyala|menyala|mati|hidup|padam|on\b|off\b|\d)\w+)?) (?:(?:sedang|lagi|masih) )?(?:nyala|menyala|hidup|mati|padam|on|off)(?: (?:gak|nggak|tidak|enggak|ga|ngga|kah|ya|sekarang))?",
     lambda m: ("lamp_status", {"name": m[1]})),
    (r"(?:status|cek) (lampu(?: (?!jadi\b|ke\b|warna\b|menjadi\b|di\b|nyala|mati|hidup|padam|on\b|off\b|\d)\w+)?)|(lampu(?: (?!jadi\b|ke\b|warna\b|menjadi\b|di\b|nyala|mati|hidup|padam|on\b|off\b|\d)\w+)?) (?:nyala|menyala|mati) (?:nggak|gak|tidak|enggak)",
     lambda m: ("lamp_status", {"name": m[1] or m[2]})),
]


def _seek(action: str, amount: str, unit: str):
    return "media_control", {"action": action, "seconds": _num(amount) * (60 if unit == "menit" else 1)}


def _fullscreen():
    """The video: in Digidaw's player, else in the user's own YouTube tab; no video, the window in front (media_control decides, at run time:
    the route stays quick)."""
    return "media_control", {"action": "fullscreen"}


_AMOUNT = rf"(\d+|{'|'.join(NUMBER_WORDS)})"
_LAPTOP = r"(?:laptop|komputer|pc)(?: (?:saya|ini|ku))?"
_REALLY = r"(?: (?:gak|nggak|tidak|enggak|ga|engga|kah))?"


# what an assistant is asked all day (everyday.py): each of these used to be a guess by the small model, or seconds of the big one
EVERYDAY = [
    # ── a greeting ──
    (r"(?:halo+|hallo+|hai+|hei|hey|hi)(?: digidaw| lagi)?", lambda m: ("small_talk", {"kind": "hello"})),
    (r"(?:selamat )?(pagi|siang|sore|malam)(?: digidaw)?",
     lambda m: ("wake_up", {}) if m[1].lower() == "pagi" and __import__("sleep_assistant").asleep() else ("small_talk", {"kind": "part", "said": m[1]})),
    (r"(?:apa kabar|gimana kabar(?:nya|mu)?|kabar(?:mu|nya)? (?:gimana|bagaimana))(?: digidaw)?", lambda m: ("small_talk", {"kind": "how"})),
    (r"(?:makasih|terima ?kasih|thanks|thank you)(?: banyak| ya| sekali| digidaw)*", lambda m: ("small_talk", {"kind": "thanks"})),
    (r"(?:wah |kamu |digidaw )?(?:keren|hebat|mantap|pintar|pinter|bagus)(?: banget| sekali| juga| ya)*(?: digidaw)?", lambda m: ("small_talk", {"kind": "praise"})),
    (r"(?:(?:kamu |digidaw )?(?:(?:lagi|sedang) (?:apa(?:an)?|ngapain)|ngapain))(?:\s+(?:sekarang|sih|nih))?(?:\s+digidaw)?", lambda m: ("small_talk", {"kind": "doing"})),
    (r"(?:aduh )?maaf(?: ya| banget| sekali)?(?: digidaw)?", lambda m: ("small_talk", {"kind": "apology"})),
    (r"(?:(?:kamu|digidaw)\s+)?masih\s+(?:di\s+(?:sana|situ|sini)|hidup|nyala|bangun|melek|mendengarkan|dengar)(?:\s+(?:nggak|gak|tidak|ga|kan|ya))?(?:\s+digidaw)?|"
     r"(?:tes(?:\s+tes)?|cek\s+suara|cek\s+mikrofon|halo\s+tes)(?:\s+(?:satu\s+dua(?:\s+tiga)?|1\s*2(?:\s*3)?|digidaw))?|"
     r"(?:kamu|digidaw)\s+(?:nggak|gak|tidak)\s+(?:mati|tidur)(?:\s+kan)?",
     lambda m: ("small_talk", {"kind": "presence"})),
    (r"(?:tolong\s+)?(?:temani|temenin)\s+(?:saya|aku|gue)(?:\s+(?:(kerja|ngoding|koding|belajar|nugas)|begadang|lembur|malam\s+ini|dulu|sebentar|ya))*|"
     r"jangan\s+tidur\s+dulu(?:\s+ya)?(?:\s+digidaw)?",
     lambda m: ("small_talk", {"kind": "accompany", "said": m[1]} if m[1] else {"kind": "accompany"})),
    (r"(?:tolong\s+)?(?:semangati|kasih\s+semangat(?:\s+buat)?|beri\s+semangat|doakan|doain)\s+(?:saya|aku|gue)(?:\s+(?:dong|ya|biar\s+lancar|lancar|berhasil))*|"
     r"kasih\s+(?:saya|aku)\s+semangat(?:\s+dong)?|wish\s+me\s+luck",
     lambda m: ("small_talk", {"kind": "encourage"})),
    (r"(?:hahaha+|hehehe+|wkwkwk+|awok\w*|lucu\s+(?:banget|sekali|juga)|ngakak(?:\s+banget)?)(?:\s+digidaw)?",
     lambda m: ("small_talk", {"kind": "laugh"})),
    (r"(?:ceritakan|kasih|buatkan|bikin|coba)\s+(?:satu\s+)?(?:lelucon|jokes?|candaan|lawakan)(?:\s+(?:dong|lucu|receh|lagi))?|"
     r"ngelawak\s+dong(?:\s+digidaw)?",
     lambda m: ("small_talk", {"kind": "joke"})),
    # ── emotional empathy & rapport ──
    (r"(?:aduh |duh )?(?:(?:saya|aku|gue)\s+)?(?:lagi\s+)?(?:capek|lelah|letih|cape)(?:\s+(?:banget|sekali|nih|hari ini|deh|ya|beneran|parah|amat|bgt))*|"
     r"(?:aduh |duh )?(?:(?:saya|aku|gue)\s+)?(?:lagi\s+)?(?:pusing|mumet|sakit kepala|migrain)(?:\s+(?:banget|sekali|nih|hari ini|deh|ya|beneran|parah|amat|kepala(?: saya|ku)?|bgt))*|"
     r"(?:aduh |duh )?(?:(?:saya|aku|gue)\s+)?(?:lagi\s+)?(?:stres|stress|penat|tertekan)(?:\s+(?:banget|sekali|nih|hari ini|deh|ya|beneran|parah|amat|bgt|kerjaan))*|"
     r"(?:aduh |duh )?(?:(?:saya|aku|gue)\s+)?(?:lagi\s+)?(?:bad mood|sedih|galau|down|kecewa)(?:\s+(?:banget|sekali|nih|hari ini|deh|ya|beneran|parah|amat|bgt))*|"
     r"(?:aduh |duh )?(?:(?:saya|aku|gue)\s+)?(?:lagi\s+)?(?:bosan|bosen|gabut|jenuh|mager)(?:\s+(?:banget|sekali|nih|hari ini|deh|ya|beneran|parah|amat|bgt))*|"
     r"(?:aduh |duh |hoa+m+ )?(?:(?:saya|aku|gue)\s+)?(?:lagi\s+|sudah\s+|udah\s+)?(?:ngantuk|mengantuk|mata berat)(?:\s+(?:banget|sekali|nih|berat|parah|deh|ya|bgt))*|"
     r"(?:aduh |duh )?(?:(?:saya|aku|gue)\s+)?(?:lagi\s+|sudah\s+|udah\s+)?(?:lapar|laper|keroncongan|belum makan)(?:\s+(?:banget|sekali|nih|parah|deh|ya|bgt))*|"
     r"(?:aduh |duh )?(?:(?:saya|aku|gue)\s+)?(?:lagi\s+)?(?:kesal|kesel|sebel|jengkel|bete)(?:\s+(?:banget|sekali|nih|hari ini|parah|deh|ya|bgt))*|"
     r"(?:aduh |duh )?(?:(?:saya|aku|gue)\s+)?(?:lagi\s+)?(?:gugup|deg[- ]?degan|grogi|cemas|overthinking)(?:\s+(?:banget|sekali|nih|parah|deh|ya|bgt))*|"
     r"(?:(?:aduh|duh|tidak|enggak|nggak|gak)\s+)?(?:(?:saya|aku|gue)\s+)?(?:masih\s+|kok\s+|lagi\s+)?(?:tidak bisa|nggak bisa|enggak bisa|gak bisa|ga bisa|susah|sulit|belum bisa)\s+tidur(?:\s+(?:nih|ya|deh|banget|malam ini|dari tadi))*|"
     r"(?:aduh |duh )?(?:(?:saya|aku|gue)\s+)?(?:lagi\s+)?insomnia(?:\s+(?:nih|ya|deh|banget|malam ini))*|"
     r"(?:hore+|yeay|yey|alhamdulillah|akhirnya)\s+(?:tugas(?:ku|nya|\s+saya)?|kerjaan(?:ku|nya|\s+saya)?|kodingan(?:ku|nya)?|proyek(?:ku|nya)?|skripsi(?:ku)?|bug(?:nya)?)\s+(?:sudah\s+|udah\s+)?(?:selesai|kelar|beres|ketemu)(?:\s+juga)?|"
     r"(?:saya|aku|gue)\s+(?:lagi\s+|hari ini\s+)?(?:senang|bahagia|lega)(?:\s+(?:banget|sekali|hari ini|nih|ya|deh|bgt))+",
     lambda m: ("handle_emotion", {"text": m[0]})),
    # ── what was said ──
    (r"(?:tadi )?(?:kamu |anda |digidaw )?(?:bilang|ngomong|berkata) apa(?: tadi)?|apa tadi|ulangi(?: lagi)?|coba ulangi|bisa (?:di)?ulangi|"
     r"ulangi (?:jawaban|yang tadi)(?:nya)?|(?:kurang|nggak|gak|tidak|ga) (?:dengar|denger|kedengaran|kedengeran|jelas tadi)", lambda m: ("repeat_reply", {})),
    (r"(?:apa )?perintah (?:saya |aku )?(?:terakhir|tadi)(?: apa)?", lambda m: ("last_command", {})),
    # ── sleep & wake assistant ──
    (r"(?:(?:saya|aku|gue|gw|kita)\s+)?(?:mau|ingin|pengen|akan|bakal|hendak|mulai|lanjut|waktunya|saatnya)\s+(?:pergi\s+|berangkat\s+|istirahat\s+)?tidur(?:nya)?(?:\s+(?:dulu|sekarang|malam(?:\s+ini)?|ya|nih|deh))*|"
     r"(?:sayakan|saya\s+kan|akukan|aku\s+kan)\s+(?:pergi\s+)?tidur(?:\s+(?:dulu|sekarang|malam(?:\s+ini)?|ya|nih))*|"
     r"(?:(?:saya|aku|gue|gw)\s+)?(?:pergi|berangkat)\s+tidur(?:\s+(?:dulu|sekarang|ya))*|"
     r"(?:saya|aku)\s+tidur(?:\s+(?:dulu|sekarang))?(?:\s+ya)?|"
     r"tidur\s+(?:dulu|sekarang)(?:\s+ya)?|selamat malam(?:,?\s+(?:saya|aku)\s+(?:mau|ingin|akan)\s+tidur)?|mode tidur|good ?night|selamat tidur",
     lambda m: ("go_to_sleep", {})),
    (r"(?:(?:cek|lihat)\s+)?(?:sudah\s+|tadi\s+|semalam\s+|tadi\s+malam\s+)?berapa\s+(?:lama|jam)\s+(?:(?:saya|aku|gue)\s+)?(?:sudah\s+|tadi\s+)?tidur(?:\s+(?:tadi(?:\s+malam)?|semalam|hari\s+ini|barusan))*|"
     r"(?:semalam|tadi\s+malam|tadi|hari\s+ini)\s+(?:saya|aku|gue)\s+tidur\s+berapa\s+(?:lama|jam)|"
     r"(?:(?:cek|lihat|berapa)\s+)?(?:durasi|waktu|lama|catatan|riwayat)\s+tidur(?:\s+(?:saya|aku|ku|semalam|tadi(?:\s+malam)?))*|"
     r"jam\s+berapa\s+(?:tadi\s+|semalam\s+|tadi\s+malam\s+)?(?:saya|aku|gue)\s+(?:mulai\s+)?tidur(?:\s+(?:semalam|tadi(?:\s+malam)?))?",
     lambda m: ("sleep_summary", {})),
    (r"(?:(?:saya|aku|gue|gw|kita|daya|kaya|cahaya|sayang|saja|saia|sy)\s+)?(?:sudah|udah|baru|telah)\s+(?:bangun|kebangun|terbangun|bangunan|bangunin)(?:\s+(?:tidur|pagi|siang|sore|nih|ya|dong|kok|sekarang|lagi))*|"
     r"(?:saya|aku|gue|gw|daya|kaya|cahaya|sayang|saja|saia|sy)\s+(?:bangun|kebangun|terbangun|bangunan|bangunin|mangun|pangun)(?:\s+(?:tidur|pagi|siang|sore|nih|ya|dong|kok|sekarang|lagi))*|"
     r"bangun\s+(?:tidur|pagi|dong|ya|sekarang)|ayo\s+bangun|mode\s+bangun|"
     r"(?:selamat\s+pagi,?\s+)?(?:saya|aku|gue)\s+(?:(?:sudah|udah|baru)\s+)?bangun",
     lambda m: ("wake_up", {})),
    (r"selamat\s+pagi(?:\s+digidaw)?|(?:(?:saya|aku|gue)\s+)?(?:tidak|gak|nggak|enggak|ga|batal)\s+jadi\s+tidur|batal\s+tidur",
     lambda m: ("wake_up", {}) if __import__("sleep_assistant").asleep() else None),
    (r"(?:tutup|close|sembunyikan|hilangkan) (?:daftar|kumpulan|list|menu) (?:perintah|print|printer|printah)(?: digidaw)?(?:nya)?",   # "tutup daftar printer" (10 Nov)
     lambda m: ("hide_commands", {})),
    (r"(?:buka |tampilkan |lihat |tunjukkan |tunjukin )?(?:daftar|kumpulan|list|menu) perintah(?: digidaw)?|"
     r"(?:buka |tampilkan |lihat )perintah(?: digidaw)?|"
     r"daftar perintah(?: digidaw)?|cheat sheet(?: digidaw)?|semua perintah(?: digidaw)?",
     lambda m: ("show_commands", {})),
    (r"(?:kamu |anda |digidaw )?bisa apa(?: saja| aja)?|apa (?:saja |aja )?yang bisa (?:kamu|anda|digidaw) (?:lakukan|kerjakan|bantu)|bantuan|help|"
     r"(?:fitur|kemampuan)(?:mu| kamu| digidaw)?(?: apa saja| apa aja)?|perintah apa saja(?: yang (?:ada|bisa))?", lambda m: ("what_i_can_do", {})),
    (r"batal|batalkan|batalin|cancel|(?:tidak|nggak|gak|enggak|ga|ngga) jadi|gajadi|(?:tidak|nggak|gak|enggak|ga|ngga) usah|jangan(?: deh| dulu)?", lambda m: ("undo_last_alarm", {}) if alarms.just_added() else ("never_mind", {})),      # (right after a deed, "tidak jadi" takes it back: undo.py)
    (r"(?:batalkan|batalin|hapus|matikan|hentikan|cancel|stop)\s+(?:semua\s+)?(timer|alarm|pengingat|reminder)(?:nya)?(?:\s+(.+))?",
     lambda m: ("cancel_timers", {"keyword": (("semua " if "semua" in m[0] else "") + (f"{m[1]} {m[2]}" if m[2] and re.match(r"^(?:dan|serta|sama|atau|,)\b", m[2]) else (m[2] or m[1]))).strip()})),
    # ── music ──
    (r"(?:volume|suara)(?:nya)?(?: sekarang| saat ini)? berapa(?: sekarang)?|berapa volume(?:nya)?(?: sekarang)?|cek volume", lambda m: ("get_volume", {})),
    (r"(?:musik|lagu|video)(?:nya)? berhenti|berhentikan (?:musik|lagu|video)(?:nya)?", lambda m: ("media_control", {"action": "pause"})),
    (r"(?:ulang|ulangi|putar ulang|mulai ulang)(?: lagi)? (?:lagu|musik|video)(?:nya)?(?: ini)?(?: dari awal)?|(?:ulang|ulangi)(?: lagu)? dari awal|"
     r"(?:putar|mulai)(?: lagi)? dari awal|ulang lagunya", lambda m: ("media_control", {"action": "restart"})),
    (rf"(?:mundur|mundurkan|mundurin|balik)(?:kan)?(?: (?:musik|lagu|video)(?:nya)?)?(?: sebanyak| sejauh)? {_AMOUNT} (detik|menit)", lambda m: _seek("rewind", m[1], m[2])),
    (rf"(?:kurangi|kurangin|kurangkan|mundurkan|undur|undurkan) (?:pemutaran|putaran|waktu|durasi|posisi)(?:nya)?(?: (?:musik|lagu|video)(?:nya)?)?(?: sebanyak| sejauh)? "
     rf"{_AMOUNT} (detik|menit)", lambda m: _seek("rewind", m[1], m[2])),        # "kurangi pemutaran 1 menit": the local brain first chose a timer (18 Nov)
    (rf"(?:(?:maju|majukan|majuin|madu|laju|baju|padu) {_AMOUNT} (?:detik|menit) )?"
     rf"(?:maju|majukan|majuin|madu|laju|baju|padu|lompat|skip|keep|skep|chip|cip|skib|lewati|percepat)(?:kan|in)?(?: (?:musik|lagu|video)(?:nya)?)?(?: ke| sebanyak| sejauh)? {_AMOUNT} (detik|menit)",
     lambda m: _seek("forward", m[2], m[3])),
    (rf"(?:lompat|pindah|geser)(?: ke)? (?:menit|detik) {_AMOUNT}(?: (?:musik|lagu|video)(?:nya)?)?|"
     rf"(?:lompat|pindah|geser|ke|menuju)(?: ke)? {_AMOUNT} (menit|detik)(?: (?:musik|lagu|video)(?:nya)?)?",
     lambda m: ("media_control", {"action": "seek", "seconds": _num(m[1] or m[2]) * (60 if (m[2] if len(m.groups()) > 1 and m[2] else "") == "menit" or "menit" in m[0] else 1)})),
    (r"(?:ulang|ulangi) (?:lagu ini )?terus|loop(?: lagu| video)?(?: ini)?|putar berulang", lambda m: ("media_control", {"action": "loop"})),
    (r"(?:ini )?lagu siapa(?: ini)?|siapa (?:yang )?(?:nyanyi|penyanyi(?:nya)?|menyanyikan)(?: lagu ini| ini)?|lagu ini siapa(?: yang (?:nyanyi|menyanyikan))?",
     lambda m: ("now_playing", {})),
    (r"(?:simpan|tandai) (?:lagu|musik)(?: ini)?(?: (?:ke|sebagai|jadi) (?:favorit|kesukaan))?|favoritkan(?: lagu)?(?: ini)?|tambah(?:kan)?(?: lagu(?: ini)?)? ke favorit|"
     r"(?:aku|saya) suka lagu ini", lambda m: ("like_song", {})),
    (r"(?:(?:youtube|video|videonya) )?(?:layar penuh|full ?screen)(?:kan)?(?: video(?:nya)?| lagu| youtube(?:nya)?)?|keluar(?: dari)? (?:layar penuh|full ?screen)|perbesar video", lambda m: _fullscreen()),
    (r"(?:putar|setel|mainkan|lanjutkan) (?:lagu|musik)(?: yang)? terakhir|lanjutkan (?:lagu|musik)(?: yang)? (?:tadi|sebelumnya)", lambda m: ("media_control", {"action": "play"})),
    (r"(?:matikan|hentikan|stop|pause) (?:musik|lagu)(?:nya)? (\d+) (menit|jam|detik) lagi",
     lambda m: ("sleep_timer", {"minutes": _in_minutes(m[1], m[2]), "target": "music"})),
    # ── Obsidian Second Brain v2 (linking, skill mastery, tasks, analysis/dev capture, quiz, audit) ──
    (r"(?:hubungkan|tautkan|sambungkan) (?:catatan|node|skill|proyek|kuliah|playbook|obsidian) (?:(?:skill|proyek|kuliah|playbook) )?(.{2,50}?) (?:ke|dengan|sama) (?:(?:catatan|node|skill|proyek|kuliah|playbook) )?(.{2,50})",
     lambda m: ("obsidian_link_notes", {"source": m[1].strip(), "target": m[2].strip()})),
    (r"(?:naikkan|tingkatkan) level skill (.{2,50}?)(?: (?:ke|jadi|menjadi) (pemula|dasar|bertumbuh|menengah|mahir|ahli))?",
     lambda m: ("obsidian_update_skill", {"skill": m[1].strip(), "level": m[2] or "naik"})),
    (r"(?:ubah|ganti|atur|set) level skill (.{2,50}?) (?:ke|jadi|menjadi) (pemula|dasar|bertumbuh|menengah|mahir|ahli)",
     lambda m: ("obsidian_update_skill", {"skill": m[1].strip(), "level": m[2]})),
    (r"(?:ubah|ganti|atur|set) status skill (.{2,50}?) (?:ke|jadi|menjadi) (aktif|fokus|selesai|arsip|jeda)",
     lambda m: ("obsidian_update_skill", {"skill": m[1].strip(), "status": m[2]})),
    (r"(?:tambah|tambahkan|buat|catat) (?:target|tugas|checklist) (skill|proyek|kuliah|playbook) (.{2,300})",
     lambda m: (lambda t, c: ("obsidian_add_task", {"topic": t, "task": c or t, "category": m[1]}))(*__import__("obsidian_notes").parse_cat_body(m[1], m[2]))),
    (r"(?:tambah|tambahkan|buat|catat) (?:target|fokus|tugas) harian(?: obsidian)? (.{2,300})",
     lambda m: ("obsidian_add_task", {"task": m[1].strip(), "topic": "", "category": "daily"})),
    (r"(?:tandai selesai|selesaikan|centang)(?: tugas| target)? (.{2,120}?) (?:di |pada )?obsidian",
     lambda m: ("obsidian_complete_task", {"query": m[1].strip()})),
    (r"simpan hasil (?:analisis|analisa|riset|pencarian)(?: terakhir)? (?:ke|di) obsidian(?: (skill|proyek|kuliah|playbook|inbox))?(?: (.{2,60}))?",
     lambda m: ("obsidian_save_last_analysis", {"category": m[1] or "inbox", "topic": (m[2] or "").strip()})),
    (r"(?:catat|simpan) (?:progres|log|perubahan) (?:koding|coding|git)(?: proyek)?(?: (.{2,40}?))? (?:ke|di) obsidian",
     lambda m: ("obsidian_save_dev_log", {"project": (m[1] or "").strip()})),
    (r"(?:simpan |catat )?(?:rekap|rangkuman) hari ini (?:ke|di) obsidian",
     lambda m: ("obsidian_daily_recap", {})),
    (r"(?:uji|kuis|tes pemahaman|tes) (?:skill|catatan|materi)(?: obsidian)? (.{2,60})",
     lambda m: ("obsidian_quiz", {"topic": re.sub(r"\s+(?:saya|ku|aku)$", "", m[1].strip())})),
    (r"(?:audit|cek kesehatan|ringkas progres) (?:vault )?obsidian|cek catatan yatim(?: di obsidian)?|ringkas progres skill(?: saya| ku)?",
     lambda m: ("obsidian_vault_insights", {})),
    # ── Obsidian notes (skill, proyek, kuliah, playbook, daily, inbox) ──
    (r"(?:catat|catatkan|tulis|tambah|tambahkan)(?: ke)? (?:catatan harian|jurnal harian|daily note|log harian)(?: obsidian)? (.{2,350})|"
     r"catat harian(?: obsidian)? (.{2,350})",
     lambda m: ("obsidian_daily_log", {"content": (m[1] or m[2]).strip()})),
    (r"(?:catat|catatkan|tulis|buat|bikin|tambah|tambahkan|simpan)(?: ke| di)?(?: catatan| note)?(?: obsidian)? "
     r"(skill|proyek|project|kuliah|matkul|playbook|sop) (.{2,350})",
     lambda m: (lambda t, c: ("obsidian_add_note", {"topic": t, "content": c, "category": m[1]}))(*__import__("obsidian_notes").parse_cat_body(m[1], m[2]))),
    (r"(?:catat|catatkan|tulis|tambah|tambahkan|simpan)(?: catatan)? (?:ke|di) obsidian (.{2,350})",
     lambda m: ("obsidian_add_note", {"topic": "", "content": m[1].strip(), "category": "inbox"})),
    (r"(?:daftar|list|lihat|cek|apa saja|apa aja) catatan (skill|proyek|kuliah|playbook|harian|obsidian)(?: (?:di )?obsidian)?(?: saya| ku)?|"
     r"(?:daftar|list|lihat|cek) (skill|playbook)(?: (?:di )?obsidian)?(?: saya| ku)?|"
     r"catatan obsidian(?: saya| ku)?(?: apa saja| apa aja)?",
     lambda m: ("obsidian_list_notes", {"category": "" if (m[1] or m[2] or "") in ("", "obsidian") else (m[1] or m[2])})),
    (r"(?:baca|bacakan|lihat isi|isi) (?:catatan|note) (?:obsidian|skill|proyek|kuliah|playbook)(?: obsidian)? (.{2,100})|"
     r"(?:baca|bacakan) obsidian (.{2,100})",
     lambda m: ("obsidian_read_note", {"query": (m[1] or m[2]).strip()})),
    (r"(?:buka|tampilkan|lihat|liat|perlihatkan|tunjukkan) (?:(?:jaringan (?:saraf|syaraf|otak)|neural ?graph|graph|graf)(?: (?:saraf|syaraf|otak|catatan|pengetahuan|skill|obsidian|digidaw|memori|view))*|"
     r"(?:peta|node) (?:saraf|syaraf|otak|catatan|pengetahuan|skill|obsidian|digidaw|memori)(?: (?:otak|catatan|pengetahuan|obsidian|digidaw))*)|"
     r"(?:jaringan (?:saraf|syaraf|otak)|graph|neural ?graph) (?:catatan|pengetahuan|obsidian|digidaw|skill)",
     lambda m: ("open_knowledge_graph", {})),
    (r"(?:tutup|sembunyikan|keluar(?: dari)?) (?:jaringan (?:saraf|syaraf|otak)|neural ?graph|graph|graf|node)(?: (?:saraf|syaraf|otak|catatan|pengetahuan|skill|obsidian|digidaw|memori|view))*",
     lambda m: ("close_knowledge_graph", {})),
    (r"(?:buka|tampilkan|lihat|liat|perlihatkan|tunjukkan) (?:semua )?(?:isi )?(?:catatan|note) (?:digidaw )?(?:di |ke )?obsidian|"
     r"(?:buka|tampilkan|lihat|liat) semua (?:isi )?(?:catatan|note)(?: digidaw)? obsidian|"
     r"(?:sinkron(?:kan)?|ekspor|pindahkan|salin) (?:semua )?(?:isi )?catatan(?: digidaw)? (?:ke|di) obsidian",
     lambda m: ("obsidian_open_all_notes", {})),
    (r"(?:buka|tampilkan) (?:catatan|note) (?:obsidian|skill|proyek|kuliah|playbook)(?: obsidian)? (.{2,100})|"
     r"buka (?:vault )?obsidian (.{2,100})",
     lambda m: ("obsidian_open_note", {"query": (m[1] or m[2]).strip()})),
    # ── notes ──
    (r"(?:tambah|tambahkan)(?: ke)? catatan (.{2,300})", lambda m: ("append_to_last_note", {"content": m[1], "show": False})),
    (r"(?:baca|bacakan)(?: lagi)? catatan(?: (?:terakhir|saya|ku|tadi))?|catatan terakhir(?: saya)?(?: apa)?|apa catatan (?:terakhir|tadi)(?: saya)?",
     lambda m: ("read_last_note", {})),
    (r"catatan (?:saya|ku)(?: apa saja| apa aja)?|cek catatan(?: saya|ku)?|ada catatan apa(?: saja| aja)?", lambda m: ("list_notes", {})),
    (r"(?:buka|bukakan|tampilkan|perlihatkan|tunjukkan|tunjukin|lihat|liat) (?:(?:daftar|list|halaman|pengelola|manajer|jendela|aplikasi|panel|menu) )?catatan(?:ku)?(?: (?:yang )?(?:terakhir|saya|tadi|ku))?|"
     r"(?:buka|kelola) catatan(?:ku)?(?: (?:saya|ku))?|"
     r"(?:daftar|list|halaman|pengelola|manajer|jendela|aplikasi|panel|menu) catatan(?:ku)?(?: (?:saya|ku))?", lambda m: ("open_last_note", {})),
    (r"(?:tutup|sembunyikan|keluar(?: dari)?) (?:daftar|list|halaman|pengelola|manajer|jendela|panel|menu) catatan(?:ku)?(?: (?:saya|ku|ini))?",
     lambda m: ("close_notes_window", {})),
    (r"(?:hapus|buang) catatan(?: (?:terakhir|tadi|ini))?", lambda m: ("delete_last_note", {})),
    (r"(?:catat|catatkan|tulis catatan|buat catatan|bikin catatan)(?: ini| bahwa| kalau)? (.{2,300})", lambda m: ("write_note", {"content": m[1], "show": False})),
    # ── deadlines & proactive memory ──
    (r"(?:ada |cek |lihat |tampilkan )?(?:daftar )?deadline(?: tugas)?(?: saya)?(?: apa saja| apa aja| apa)?|"
     r"deadline(?: tugas)?(?: saya)?(?: apa saja| apa aja| apa)?|"
     r"(?:ada |cek )?tugas (?:apa )?(?:yang )?(?:mendekati deadline|di catatan|dari catatan)|"
     r"ingatkan tugas (?:dari|di) catatan|deadline catatan",
     lambda m: ("check_deadlines", {})),
    # ── the machine ──
    (r"(?:cek |berapa |lihat )?(?:sisa |kapasitas |ruang )?(?:penyimpanan|storage|disk|hardisk|harddisk|hard disk|hdd|ssd)(?: (?:saya|laptop|ku))?(?: (?:sisa|tersisa|berapa|sekarang|masih))*",
     lambda m: ("disk_space", {})),
    (rf"(?:(?:cek|lihat|itu|udah|sudah|butuh|tahu|kira[- ]?kira)\s+)*berapa lama {_LAPTOP} (?:sudah\s+)?(?:menyala|nyala|hidup|aktif)(?:\s+(?:sekarang|hari ini))?|"
     rf"{_LAPTOP} (?:sudah )?(?:menyala|nyala|hidup) berapa lama|uptime", lambda m: ("uptime", {})),
    (rf"(?:aplikasi|proses|program) apa(?: saja| aja)? yang (?:paling )?(?:berat|makan ram|makan cpu|boros)|apa yang (?:bikin|membuat) {_LAPTOP} (?:lambat|lemot|berat|panas|lelet)|"
     rf"kenapa {_LAPTOP} (?:lambat|lemot|berat|lelet)|(?:cek |lihat )?(?:pemakaian|penggunaan) (?:aplikasi|proses)|"
     r"(?:(?:apa|siapa)(?: saja| aja)? |berapa |cek |lihat )?(?:pemakaian|penggunaan|pemakai|pengguna|konsumsi) (?:ram|memori|memory|cpu|prosesor)(?: yang)?(?: paling)? (?:terbesar|terbanyak|tertinggi|terberat|besar|banyak|tinggi|boros)|"
     r"(?:apa|siapa)(?: saja| aja)?(?: yang)?(?: paling)? (?:makan|memakan|menghabiskan|boros) (?:ram|memori|memory|cpu)", lambda m: ("heavy_apps", {})),
    (r"tutup(?: (?:aplikasi|program|proses))?(?: yang)?(?: paling)? berat", lambda m: ("close_heaviest", {})),
    (rf"(?:tes|test|cek|ukur)(?: kecepatan)? (?:internet|koneksi|wi ?fi)(?: saya)?(?<!cek internet)(?<!cek koneksi)(?<!cek wifi)|speed ?test|(?:berapa )?kecepatan internet(?: saya| berapa)?|"
     rf"internet(?:nya)? (?:lambat|lemot|kencang|cepat){_REALLY}", lambda m: ("internet_speed", {})),
    (rf"(?:berapa |apa |cek )?(?:alamat )?ip(?: (?:saya|laptop|ku|publik|lokal))?(?: berapa| apa)?|(?:nama )?wi ?fi(?: (?:saya|ku))?(?: apa| yang (?:dipakai|tersambung))?(?<!^wifi)(?<!^wi fi)|"
     rf"(?:pakai|tersambung ke|konek ke) wi ?fi apa|cek (?:internet|koneksi|jaringan)|internet(?:nya)? (?:nyala|jalan|aman|tersambung){_REALLY}", lambda m: ("get_network_info", {})),
    (r"(?:kamu |anda )?(?:bisa|dapat) apa(?: saja)?|apa (?:yang )?(?:kamu|anda) bisa(?: lakukan)?|apa saja (?:kemampuan(?:mu| kamu| anda)?|yang (?:kamu|anda) bisa(?: lakukan)?)",
     lambda m: ("what_i_can_do", {})),
    (r"(?:apa )?(?:aplikasi|program) (?:apa )?(?:yang )?(?:paling )?(?:berat|boros)(?: sekarang)?|kenapa laptop(?:nya)? (?:lambat|lemot|berat)", lambda m: ("heavy_apps", {})),
    (r"(?:berapa )?isi (?:tempat sampah|recycle bin|sampah)|tempat sampah(?:nya)? (?:isinya )?berapa|(?:cek|lihat|status) (?:tempat sampah|recycle bin)(?:nya)?",
     lambda m: ("recycle_bin_status", {})),
    (r"apakah (.{2,50}?) (?:masih )?(?:berjalan|jalan|terbuka|kebuka|dibuka)(?: sekarang)?",
     lambda m: ("apps_open", {"names": m[1]}) if not re.search(r"\b(?:lampu|internet|wifi|wi fi|timer|alarm|musik|lagu|update)\b", m[1]) else None),
    (r"(?:daftar|apa saja) (?:pengawasan|pantauan)|apa (?:saja )?yang (?:sedang )?(?:kamu|anda) pantau", lambda m: ("list_watches", {})),
    (r"batalkan (?:pengawasan|pantauan)(?: (.{2,40}))?", lambda m: ("cancel_watch", {"what": m[1] or ""})),
    (r"daftar (?:rutinitas|protokol)|(?:rutinitas|protokol) apa saja", lambda m: ("list_protocols", {})),
    (r"(?:bersihkan|hapus|lupakan) (?:semua )?notifikasi", lambda m: ("clear_notifications", {})),
    (r"buka hasil(?: yang)? pertama", lambda m: ("open_first_result", {})),
    (r"(?:mulai )?(?:mode )?dikte", lambda m: ("start_dictation", {})),
    (r"(?:sukai|like) lagu(?: ini)?", lambda m: ("like_song", {})),
    (r"(?:status|progres|progress) (?:update|pembaruan)(?: sistem)?|(?:update|pembaruan)(?:nya)?(?: sistem)?(?: sudah)? sampai mana|sampai mana (?:update|pembaruan)(?:nya)?|"
     r"(?:sudah |udah )?berapa persen(?: (?:update|pembaruan)(?:nya)?(?: sistem)?)|(?:update|pembaruan)(?:nya)?(?: sistem)? (?:sudah |udah )?berapa persen|"
     r"(?:update|pembaruan)(?:nya)?(?: sistem)? (?:sudah|udah) (?:selesai|beres)(?: belum)?|(?:apakah |apa )?(?:update|pembaruan)(?:nya)? (?:sudah|udah) selesai",
     lambda m: ("update_status", {})),      # ("sudah berapa persen update": Gemini, 3.4 s, 18 Nov)
    (r"(?:update|perbarui|upgrade)(?: sistem)? (?:lewat|di|pakai) terminal", lambda m: ("update_in_terminal", {})),
    (r"(?:update|perbarui|upgrade) (?:paket )?(?:aur|yay)", lambda m: ("update_aur", {})),
    (r"(?:apakah |apa )?(?:cek|ada|lihat) (?:update|pembaruan)(?: (?:sistem|gak|nggak|apa saja|apa aja))*|update apa saja", lambda m: ("check_updates", {})),
    (rf"update|(?:update|perbarui|upgrade) (?:sistem|arch|{_LAPTOP})|(?:jalankan|lakukan) update(?: sistem)?", lambda m: ("system_update", {})),
    (r"(?:kecerahan|brightness)(?: layar)?(?: sekarang)? berapa|berapa kecerahan(?: layar)?", lambda m: ("get_brightness", {})),
    (r"(?:naikkan|tingkatkan|tambah|besarkan) (?:kecerahan|brightness)(?: layar)?|terangkan layar|layar(?:nya)? (?:lebih|agak) terang", lambda m: ("brightness_step", {"change": 15})),
    (r"(?:turunkan|kurangi|kecilkan) (?:kecerahan|brightness)(?: layar)?|(?:redupkan|gelapkan) layar|layar(?:nya)? (?:lebih|agak) (?:redup|gelap)", lambda m: ("brightness_step", {"change": -15})),
    (r"(?:lebih|agak|sedikit|dikit) (terang|redup|gelap)(?:an|in|kan)?(?: lagi| sedikit| dikit)?", lambda m: ("brightness_step", {"change": 15 if m[1] == "terang" else -15})),
    (r"(?:(?:nyalakan|aktifkan|pakai) )?(?:mode|tema|tampilan) gelap|dark mode", lambda m: ("dark_mode", {"on": True})),
    (r"(?:(?:pakai|aktifkan) )?(?:mode|tema|tampilan) terang|light mode|matikan (?:mode|tema) gelap", lambda m: ("dark_mode", {"on": False})),
    (r"(?:bersihkan|bersihin|kosongkan|buang|hapus)(?: isi)? (?:sampah|recycle bin|tempat sampah|trash)", lambda m: ("empty_recycle_bin", {})),
    (r"(?:cek|lihat|berapa|audit) (?:ukuran )?(?:sampah|cache|sisa sampah)(?: (?:penyimpanan|storage|disk|sistem|laptop|aur|pacman))?|"
     r"audit (?:penyimpanan|storage|disk)|apa(?: saja| aja)? yang bisa dibersihkan(?: di (?:penyimpanan|laptop))?",
     lambda m: ("storage_cleanup_status", {})),
    (r"(?:bersihkan|bersihin|hapus|kosongkan) (?:penyimpanan|storage|disk|harddisk|hardisk|ssd)(?: (?:saya|laptop|ku))? (?:tanpa password|tanpa sandi|cepat|pengguna)|"
     r"(?:bersihkan|bersihin|hapus) cache pengguna",
     lambda m: ("system_cleanup", {"scope": "user"})),
    (r"(?:bersihkan|bersihin|hapus|buang) (?:(?:cache|sisa|bekas)(?: (?:update|build))? )?(?:aur|yay|paru)(?:nya)?",
     lambda m: ("system_cleanup", {"scope": "aur"})),
    (r"(?:bersihkan|bersihin|hapus|buang) (?:(?:cache|sisa|bekas)(?: update)? )?pacman(?:nya)?",
     lambda m: ("system_cleanup", {"scope": "pacman"})),
    (r"(?:bersihkan|bersihin|hapus|pangkas) (?:log (?:sistem|journal|systemd)|journal(?:ctl)?)(?: lama)?",
     lambda m: ("system_cleanup", {"scope": "journal"})),
    (r"(?:bersihkan|bersihin|hapus|kosongkan) (?:ruang |memori )?(?:penyimpanan|storage|disk|harddisk|hardisk|hard disk|ssd|sistem)(?: (?:saya|laptop|ku|komputer|pc|lengkap|total|mendalam|semuanya|dari .+|termasuk .+))?|"
     r"(?:pembersihan|clean) (?:penyimpanan|storage|sistem|slate)|"
     r"(?:bersihkan|bersihin|hapus) (?:(?:semua )?(?:file )?(?:temp|sementara|sampah|cache) (?:dan|sama|serta) (?:file )?(?:temp|sementara|sampah|cache|aur|bekas update(?: aur)?).*)",
     lambda m: ("system_cleanup", {"scope": "all"})),
    (r"(?:bersihkan|bersihin|hapus) (?:semua )?cache(?: (?:aplikasi|browser|dev|thumbnail|laptop|sementara))?",
     lambda m: ("system_cleanup", {"scope": "cache"})),
    (r"(?:bersihkan|bersihin|hapus) (?:file (?:sementara|temp|sampah)|temp)", lambda m: ("clean_temp_files", {})),
    (rf"(?:apakah |apa )?bluetooth(?:nya)? (?:nyala|hidup|aktif|mati|tersambung){_REALLY}|(?:status|cek) bluetooth", lambda m: ("bluetooth", {"action": "status"})),
    (r"(?:sambungkan|hubungkan|konek\w*|connect) bluetooth", lambda m: ("bluetooth", {"action": "connect"})),
    (r"(?:sambungan|sambungkan|sambungin|hubungkan|konekin|konek|connect)(?: ke)? (keyboard|mouse|headset|earphone|earbuds|tws|speaker)(?: bluetooth)?(?: .{1,20})?",
     lambda m: ("bluetooth", {"action": "connect", "device": m[1]})),
    (r"(?:situs|web|website|halaman|tab) apa ini|ini (?:situs|web|website) apa", lambda m: ("active_window_info", {})),
    # ── the window in front, and what is typed in it ──
    (r"tutup (?:jendela )?ini|tutup jendela(?: aktif)?|keluar dari (?:aplikasi|jendela) ini|close window", lambda m: ("window_action", {"action": "close"})),
    (r"tutup (?:lagi|itu|dia|barusan|(?:yang|aplikasi) (?:tadi|barusan|itu))", lambda m: ("close_application", {"name": _that_app("opened")}) if _that_app("opened")
     else ("window_action", {"action": "close"})),
    (r"buka (?:lagi|kembali)(?: (?:yang|aplikasi) tadi)?|buka (?:yang|aplikasi) tadi(?: lagi)?", lambda m: ("open_application", {"name": _that_app("closed") or _that_app("opened")})
     if _that_app("closed") or _that_app("opened") else None),
    (r"minimize|minimalkan|minimalis(?:ir)?|perkecil(?: ini)?|(?:perkecil|kecilkan|sembunyikan|minimize|minimalkan|minimalis(?:ir)?) jendela(?: ini)?", lambda m: ("window_action", {"action": "minimize"})),
    (r"maximize|maksimalkan|perbesar(?: ini)?|(?:perbesar|besarkan|maximize|maksimalkan) jendela(?: ini)?", lambda m: ("window_action", {"action": "maximize"})),
    (r"pulihkan jendela(?: ini)?|kembalikan ukuran jendela|(?:munculkan|tampilkan) (?:lagi|kembali)|kembalikan jendela(?: tadi)?", lambda m: ("window_action", {"action": "restore"})),
    (r"jendela (?:apa )?(?:yang )?aktif(?: apa)?|sekarang di (?:aplikasi|jendela) apa|aplikasi apa yang (?:sedang )?aktif", lambda m: ("active_window_info", {})),
    (r"(?:jendela|aplikasi|window|program) apa(?: saja| aja)? yang (?:sedang )?(?:terbuka|dibuka|jalan|berjalan)(?: sekarang)?", lambda m: ("list_windows", {})),
    (r"(?:salin|copy|kopi) semua(?: (?:teks|tulisan|ketikan|isi))?(?: ini)?", lambda m: ("edit_action", {"action": "copy_all"})),
    (r"salin(?: (?:teks|ini|itu|tulisan)(?: ini)?)?|copy(?: ini)?|kopi ini", lambda m: ("edit_action", {"action": "copy"})),
    (r"potong(?: (?:teks|ini|itu))?|cut(?: ini)?", lambda m: ("edit_action", {"action": "cut"})),
    (r"tempel(?:kan)?(?: (?:di sini|ini|teks|(?:salinan |yang )?tadi))?|paste(?:kan)?(?: (?:di sini|(?:yang )?tadi))?", lambda m: ("edit_action", {"action": "paste"})),
    (r"undo|urungkan|batalkan ketikan", lambda m: ("edit_action", {"action": "undo"})),
    (r"redo", lambda m: ("edit_action", {"action": "redo"})),
    (r"simpan(?: (?:file|ini|dokumen)(?: ini)?)?|save", lambda m: ("edit_action", {"action": "save"})),
    (r"pilih semua|select all|blok semua", lambda m: ("edit_action", {"action": "select_all"})),
    (r"(?:hapus|bersihkan) (?:semua )?(?:teks|tulisan|ketikan)(?: ini| yang ini| semuanya)?", lambda m: ("edit_action", {"action": "clear"})),
    (r"(?:tekan |pencet )?(?:tombol )?(ctrl|control|alt|shift|super)(?: ?\+? ?(ctrl|control|shift|alt))? ?\+? ?([a-z0-9]|f\d{1,2}|enter|tab)",
     lambda m: ("press_keys", {"keys": "+".join(k for k in (m[1], m[2], m[3]) if k)})),
    (r"(?:baca|bacakan|apa isi|isi|lihat|cek) clipboard(?:nya| saya)?|clipboard(?:nya)? isinya apa|apa yang (?:saya|aku) (?:salin|copy)(?: tadi)?", lambda m: ("get_clipboard", {})),
    (r"(?:lihat |baca |cek |daftar )?riwayat clipboard|apa saja yang (?:saya|aku) (?:salin|copy)(?: tadi)?", lambda m: ("clipboard_history", {})),
    (r"(?:tempel|paste)(?:kan)? (?:salinan |clipboard )?(?:yang )?(?:sebelumnya|kedua|ke-?2)", lambda m: ("paste_previous", {"index": 2})),
    (r"(?:tempel|paste)(?:kan)? (?:salinan |clipboard )?(?:yang )?(?:ketiga|ke-?3)", lambda m: ("paste_previous", {"index": 3})),
    (r"(?:salin|copy|ambil) (?:semua )?(?:teks|tulisan) (?:di |dari )?layar|ocr(?: layar)?", lambda m: ("copy_screen_text", {})),
    # ("port" comes back from Google as "power", "faktor" or "chord": all heard on the first day of asking, 6 Nov)
    (r"(?:port|faktor|chord|kord|power) (?:apa|mana)(?: saja| aja)? (?:yang )?terbuka(?: (?:sekarang|saat ini))?|"
     r"port (?:apa|mana)(?: saja| aja)? (?:yang )?(?:aktif|dibuka|dipakai|jalan|berjalan)(?: (?:sekarang|saat ini))?|"
     r"(?:daftar|cek|lihat|tampilkan|sebutkan) port(?: (?:yang )?(?:terbuka|aktif))?|port (?:yang )?terbuka|ada port apa(?: saja| aja)?",
     lambda m: ("open_ports", {})),
    (r"(?:siapa|proses apa|aplikasi apa|apa) (?:yang )?(?:pakai|memakai|menggunakan|jalan di) (?:port |power |faktor )?(\d{2,5})|cek port (\d{2,5})|port (\d{2,5}) dipakai (?:siapa|apa)",
     lambda m: ("port_process", {"port": int(m[1] or m[2] or m[3])})),
    (r"(?:matikan|hentikan|tutup|kill|bebaskan) (?:proses (?:di )?)?port (\d{2,5})", lambda m: ("port_process", {"port": int(m[1]), "kill": True})),
    (r"(?:cek |lihat )?status (?:service|servis|layanan) ([\w@.-]+)|(?:apakah )?(?:service|servis|layanan) ([\w@.-]+) (?:jalan|berjalan|aktif|nyala|mati)",
     lambda m: ("service_control", {"name": m[1] or m[2], "action": "status"})),
    (r"(?:nyalakan|hidupkan|jalankan|start|mulai) (?:service|servis|layanan) ([\w@.-]+)", lambda m: ("service_control", {"name": m[1], "action": "start"})),
    (r"(?:matikan|hentikan|stop) (?:service|servis|layanan) ([\w@.-]+)", lambda m: ("service_control", {"name": m[1], "action": "stop"})),
    (r"(?:restart|mulai ulang) (?:service|servis|layanan) ([\w@.-]+)", lambda m: ("service_control", {"name": m[1], "action": "restart"})),
    (r"(?:jelaskan|apa|kenapa) error (?:ini|tadi|terakhir|di layar|di terminal)|error apa (?:ini|tadi)|ini error apa|kenapa (?:perintah|terminal)(?:nya)? (?:tadi )?(?:error|gagal)|bantu(?: perbaiki)? error (?:ini|di layar)",
     lambda m: ("explain_last_error", {})),
    (r"(?:baca|bacakan) (?:teks )?yang (?:saya |aku )?(?:pilih|blok|sorot)", lambda m: ("get_selected_text", {})),
    (r"(?:mulai )?rekam layar|rekam(?: layar)? sekarang", lambda m: ("screen_record", {"action": "start"})),
    (r"(?:hentikan|stop|selesai|matikan|berhenti) (?:rekaman|rekam|merekam)(?: layar)?", lambda m: ("screen_record", {"action": "stop"})),
    # ── time ──
    (r"(?:(?:mulai|nyalakan|start|jalankan) )?stopwatch", lambda m: ("stopwatch", {"action": "start"})),
    (r"(?:stop|setop|hentikan|matikan) stopwatch", lambda m: ("stopwatch", {"action": "stop"})),
    (r"stopwatch(?:nya)? (?:berapa|sudah berapa)|berapa stopwatch(?:nya)?|cek stopwatch", lambda m: ("stopwatch", {"action": "read"})),
    (r"(?:hari apa|tanggal berapa|hari|tanggal) (besok|lusa|kemarin)|(besok|lusa|kemarin) (?:hari apa|tanggal berapa)", lambda m: ("get_date", {"when": m[1] or m[2]})),
    (r"(?:tanggal|tgl) (?!berapa\b)(.{1,30}?) (?:itu |jatuh (?:pada |di )?)?hari apa(?: ya| sih)?|"
     r"hari apa(?: ya| sih)? (?:tanggal|tgl) (?!berapa\b)(.{1,30})",
     lambda m: ("get_date", {"when": f"tanggal {(m[1] or m[2]).strip()}"})
     if agenda.parse_date(f"tanggal {(m[1] or m[2]).strip()}")[0] else None),
    (r"(\d{1,2} [a-z]{3,12}(?: \d{4})?|\d{1,2}[/\-.]\d{1,2}(?:[/\-.]\d{2,4})?) (?:itu |jatuh (?:pada |di )?)?hari apa(?: ya| sih)?|"
     r"hari apa(?: ya| sih)? (\d{1,2} [a-z]{3,12}(?: \d{4})?|\d{1,2}[/\-.]\d{1,2}(?:[/\-.]\d{2,4})?)",
     lambda m: ("get_date", {"when": (m[1] or m[2]).strip()})
     if agenda.parse_date((m[1] or m[2]).strip())[0] else None),
    (r"(?:sekarang )?bulan (?:apa|berapa)(?: (?:sekarang|ini))?", lambda m: ("get_date", {"when": "bulan"})),
    (r"(?:sekarang )?tahun (?:berapa|apa)(?: (?:sekarang|ini))?", lambda m: ("get_date", {"when": "tahun"})),
    (r"berapa hari lagi(?: (?:ke|sampai|menuju))? (.{3,40})", lambda m: ("days_until", {"when": m[1]}) if agenda.parse_date(m[1])[0] else None),
]


# messages and notifications
MESSAGES = [
    # "Mau saya bacakan?" after a message was announced (or the welcome back): "ya" / "bacakan" reads the messages
    (r"(?:ya|iya|iyah|yap|yes|boleh|oke|ok|silakan|silahkan|baik|sip)(?: (?:bacakan|bacain|baca|silakan|boleh|saja|aja))*",
     lambda m: _read_offered()),
    (r"(?:coba )?(?:bacakan|bacain|baca)(?: (?:saja|aja|pesannya|semuanya|semua))*|apa isinya|isinya apa",
     lambda m: _read_offered() or _read_unread()),
    # voice / video calls (missed or incoming) in WhatsApp, Telegram, Discord, etc.
    (r"(?:tolong |coba )?(?:cek|lihat|periksa|baca|bacakan)(?: semua)? (?:panggilan|telepon|telpon|telfon|missed call)"
     r"(?: (?:suara|video))?(?: (?:yang )?(?:masuk|tak terjawab|tidak terjawab|baru|tadi))?"
     r"(?: (?:di |dari )?(whatsapp bisnis|whatsapp business|wa bisnis|wa business|wasistlos|whatsapp|wa|telegram|signal|discord|instagram|messenger))?(?: (?:ada )?apa(?: saja)?)?|"
     r"(?:apakah |apa )?ada (?:yang )?(?:panggilan|telepon|telpon|telfon|missed call|nelpon|menelepon|menelpon)"
     r"(?: (?:suara|video))?(?: (?:masuk|tak terjawab|tidak terjawab|baru|tadi|ke saya|saya))?"
     r"(?: (?:di |dari )?(whatsapp bisnis|whatsapp business|wa bisnis|wa business|wasistlos|whatsapp|wa|telegram|signal|discord|instagram|messenger))?(?: tidak| nggak| gak| enggak)?|"
     r"(?:tadi )?siapa(?: saja)? yang (?:tadi |barusan )?(?:telepon|telpon|telfon|nelpon|menelepon|menelpon|memanggil|panggil)(?: saya| aku)?(?: tadi| barusan)?",
     lambda m: ("read_notifications", {"calls_only": True, "app": next((g for g in m.groups() if g), "")})),
    # private local summarization of unread / group chats (100% local Ollama, never sent to cloud)
    (r"(?:tolong |coba )?(?:rangkum(?:kan)?|ringkas(?:kan)?|buat(?:kan)? ringkasan|apa inti|intinya)(?: (?:semua|isi))? "
     r"(?:pesan|chat|obrolan|percakapan)(?: (?:grup|group))?(?: yang)?(?: (?:masuk|baru|terbaru|tadi|belum dibaca))?"
     r"(?: (?:di |dari )?(whatsapp bisnis|whatsapp business|wa bisnis|wa business|wasistlos|whatsapp|wa|telegram|signal|discord|slack|gmail|email|instagram))?"
     r"(?: (?:dari|di) (.{2,40}))?",
     lambda m: ("summarize_notifications", {"app": m[1] or "", "sender": (m[2] or "").strip()})),
    (r"(?:tolong |coba )?(?:aktifkan|nyalakan|mulai|masuk(?: ke)?|jalankan)? ?mode kuliah",
     lambda m: ("activate_class_mode", {})),
    # notifications that came in (WhatsApp etc.): who sent it and what it says
    (r"(?:tolong )?(?:cek|lihat|baca|bacakan|bacain|periksa|tampilkan|kode|cok|cik|check|jek)(?: semua)? (?:pesan|chat)(?: yang)?(?: (?:masuk|baru|terbaru|tadi|belum dibaca))?"
     r"(?: (?:di |dari )?(whatsapp bisnis|whatsapp business|wa bisnis|wa business|wasistlos|whatsapp|wa|telegram|signal|discord|slack|gmail|email|instagram))?(?: (?:ada )?apa(?: saja)?)?|"
     r"(?:apakah |apa )?ada (?:pesan|chat)(?:(?: yang)? (?:baru|masuk|baru masuk|belum dibaca))?(?: (?:di |dari )?(whatsapp bisnis|whatsapp business|wa bisnis|wa business|wasistlos|whatsapp|wa|telegram|signal|discord|slack|gmail|email|instagram))?(?: tidak| nggak| gak)?|"
     r"(?:apakah |apa )?ada (?:pesan|chat) (whatsapp bisnis|whatsapp business|wa bisnis|wa business|wasistlos|whatsapp|wa|telegram|signal|discord|slack|gmail|email|instagram)(?: (?:baru|masuk))?",
     lambda m: ("read_notifications", {"messages_only": True, "app": next((g for g in m.groups() if g), ""),
                                       **({"ask_first": True} if re.match(r"(?:apakah |apa )?ada ", m[0]) else {})})),   # asked whether: who and how many first
    (r"(?:tolong )?(?:cek|lihat|baca|bacakan|bacain|periksa|tampilkan)(?: semua)? (?:notifikasi|notif)(?: (?:yang )?(?:masuk|baru|tadi))?"
     r"(?: (?:di |dari )?(whatsapp bisnis|whatsapp business|wa bisnis|wa business|wasistlos|whatsapp|wa|telegram|signal|discord|slack|gmail|email|instagram))?(?: (?:ada )?apa(?: saja)?)?|"
     r"(?:apakah |apa )?ada (?:notifikasi|notif)(?: (?:baru|masuk))?(?: (?:di |dari )?(whatsapp bisnis|whatsapp business|wa bisnis|wa business|wasistlos|whatsapp|wa|telegram|signal|discord|slack|gmail|email|instagram))?(?: tidak| nggak| gak)?|"
     r"notifikasi apa(?: saja)?(?: yang masuk)?",
     lambda m: ("read_notifications", {"app": next((g for g in m.groups() if g), "")})),
    (r"(?=.*(?:ulang|lagi|tadi|itu))(?:baca|bacakan|bacain|ulangi)(?: ulang| lagi)?(?: (?:pesan|notifikasi|notif))?(?: (?:tadi|itu))?(?: lagi)?"
     r"(?: (?:dari |di )?(whatsapp bisnis|whatsapp business|wa bisnis|wa business|wasistlos|whatsapp|wa|telegram|signal|discord|slack|gmail|email|instagram))?",
     lambda m: ("read_notifications", {"include_read": True, "app": next((g for g in m.groups() if g), "")})),
    (r"(?:sekarang )?(?:jam|pukul|gak|tidak|nggak|enggak) berapa(?: sekarang)?|jam|waktu|jam sekarang|sekarang jam(?: berapa)?",
     lambda m: ("get_time", {})),
    (r"(?:(?:bagaimana|gimana|apa|cek|lihat)\s+)?cuaca(?: (?:hari ini|sekarang|saat ini|di luar|di sini|hari ini gimana|bagaimana))?",
     lambda m: ("get_weather", {})),
    (r"(?:(?:bagaimana|gimana|apa|cek|lihat)\s+)?cuaca (?:di )?(?!hari|sekarang|saat|luar|sini|bagaimana|besok|lusa|nanti|malam|pagi|sore|siang|minggu)([a-z]{3,}(?: [a-z]{3,})?)",
     lambda m: ("get_weather", {"city": m[1].strip()})),
]


# rain and the forecast (weather.py)
WEATHER = [
    # rain and tomorrow's weather: from a real forecast (weather.py), never a guess
    (rf"(?:(?:apakah|apa|kira kira) )?{FORECAST_WHEN} (?:akan |bakal |bakalan )?(?:hujan|turun hujan|cerah)"
     rf"(?: (?:nggak|gak|tidak|enggak|ga|engga|kah))?|"
     rf"(?:(?:apakah|apa|kira kira) )?(?:akan |bakal |bakalan )?(?:hujan|turun hujan)(?: {FORECAST_WHEN})?"
     rf"(?: (?:nggak|gak|tidak|enggak|ga|engga|kah))?(?: {FORECAST_WHEN})?|"
     rf"(?:(?:bagaimana|gimana|apa|cek|lihat) )?(?:(?:prakiraan|ramalan|perkiraan) )?cuaca(?: untuk)? {FORECAST_WHEN}"
     r"(?: (?:gimana|bagaimana|seperti apa|kayak apa))?(?: (?:hujan|cerah))?(?: (?:nggak|gak|tidak|enggak))?|"
     rf"(?:prakiraan|ramalan|perkiraan) cuaca(?: {FORECAST_WHEN})?",
     lambda m: ("get_forecast", {"when": _forecast_when(m[0]), **({"rain": True} if "hujan" in m[0] else {})})),     # "apakah besok hujan": yes or no first
    (r"(?:hari ini |sekarang |ini )?(?:tanggal|hari) (?:berapa|apa)(?: (?:hari ini|sekarang|ini))?", lambda m: ("get_date", {})),
]


# volume and music
SOUND = [
    # per-app volume and system microphone (before general volume so "volume discord 30" hits app_volume)
    (r"(?:(?:atur|set|ubah|setel|kecilkan|besarkan|naikkan|turunkan|pelankan|keraskan) )?(?:volume|suara) (?:whatsapp|wa) (?:bisnis|business) (?:ke |jadi |menjadi |di |pada )?(\d{1,3})(?: ?(?:persen|%))?",
     lambda m: ("app_volume", {"app": "wasistlos", "level": int(m[1])})),
    (r"(?:bisukan|mute|matikan) (?:suara|volume|audio) (?:whatsapp|wa) (?:bisnis|business)", lambda m: ("app_volume", {"app": "wasistlos", "action": "mute"})),
    (r"(?:nyalakan|hidupkan|unmute|bunyikan) (?:lagi )?(?:suara|volume|audio) (?:whatsapp|wa) (?:bisnis|business)(?: lagi)?",
     lambda m: ("app_volume", {"app": "wasistlos", "action": "unmute"})),
    (r"(?:(?:atur|set|ubah|setel|kecilkan|besarkan|naikkan|turunkan|pelankan|keraskan) )?(?:volume|suara) (?!ke\b|jadi\b|menjadi\b|sampai\b|hingga\b|di\b|pada\b|naik\b|turun\b|lebih\b|mikrofon\b|mic\b|mike\b|sistem\b|laptop\b)(\w{2,20}(?: (?!ke\b|jadi\b|menjadi\b|di\b|pada\b)[a-z]\w{1,19})?) (?:ke[- ]|jadi |menjadi |di |pada )?(\d{1,3})(?: ?(?:persen|%))?",
     lambda m: _app_sound(m[1], level=int(m[2]))),          # ("atur volume Google Chrome ke-70" went the slow way through the local brain, 13 Nov)
    (r"(?:bisukan|mute|matikan) (?:suara|volume|audio) (?!mikrofon\b|mic\b|mike\b)(\w{2,20})|(?:suara|volume) (?!mikrofon\b|mic\b|mike\b)(\w{2,20}) (?:dibisukan|mute|mati)",
     lambda m: _app_sound(m[1] or m[2], action="mute")),
    (r"(?:nyalakan|hidupkan|unmute|bunyikan) (?:lagi )?(?:suara|volume|audio) (?!mikrofon\b|mic\b|mike\b)(\w{2,20})(?: lagi)?",
     lambda m: _app_sound(m[1], action="unmute")),
    (r"(?:naikkan|besarkan|keraskan|tambah) (?:volume|suara) (?!mikrofon\b|mic\b|mike\b)(\w{2,20})",
     lambda m: _app_sound(m[1], action="up")),
    (r"(?:turunkan|kecilkan|pelankan|kurangi) (?:volume|suara) (?!mikrofon\b|mic\b|mike\b)(\w{2,20})",
     lambda m: _app_sound(m[1], action="down")),
    (r"(?:berapa |cek )?(?:volume|suara) (?!sekarang\b|saat\b|mikrofon\b|mic\b|mike\b)(\w{2,20})(?: berapa| sekarang)+",
     lambda m: _app_sound(m[1])),
    (r"(?:bisukan|mute|matikan|nonaktifkan) (?:mikrofon|mic|mike)(?: sistem| laptop| saya)?",
     lambda m: ("mic_control", {"action": "mute"})),
    (r"(?:nyalakan|hidupkan|aktifkan|unmute) (?:lagi )?(?:mikrofon|mic|mike)(?: sistem| laptop| saya)?(?: lagi)?",
     lambda m: ("mic_control", {"action": "unmute"})),
    (r"(?:(?:atur|set|ubah|setel) )?(?:volume|suara) (?:mikrofon|mic|mike) (?:ke |jadi |di )?(\d{1,3})(?: ?(?:persen|%))?",
     lambda m: ("mic_control", {"level": int(m[1])})),
    (r"(?:status|cek) (?:mikrofon|mic|mike)|(?:mikrofon|mic)(?:nya)? (?:nyala|mati|aktif|dibisukan)(?: (?:gak|nggak|tidak))?",
     lambda m: ("mic_control", {"action": "status"})),
    # "volume 50" / "naikkan volume ke 80" set a level; "turunkan volume 5 persen" (no "ke") lowers BY 5 (below)
    (r"(?:(?:atur|set|ubah|setel|aktifkan) )?(?:volume|suara)(?:nya)? (?:ke |jadi |menjadi |sampai |hingga |di |pada )?(\d{1,3})(?: ?(?:persen|%))?|"
     r"(?:naikkan|turunkan|kecilkan|besarkan|keraskan|pelankan|kurangi|tambah) (?:volume|suara)(?:nya)? "
     r"(?:ke|jadi|menjadi|sampai|hingga) (\d{1,3})(?: ?(?:persen|%))?",
     lambda m: ("set_volume", {"level": int(m[1] or m[2])})),
    (r"(?:naikkan|naikin|besarkan|besarin|gedein|gedekan|keraskan|kerasin|kencangkan|kencengin|tambah(?:kan)?) (?:volume|suara)(?:nya)?(?: (?:sebanyak |sebesar )?(\d{1,3}) ?(?:persen|%)?)?(?: lagi| dikit| sedikit)?"
     r"|(?:volume|suara) (?:naik|lebih (?:keras|besar|kencang))(?: (\d{1,3}) ?(?:persen|%)?)?(?: lagi)?"
     r"|(?:naikkan|naikin|besarkan|keraskan|kencangkan|tambah(?:kan)?) (\d{1,3}) ?(?:persen|%) (?:volume|suara)(?:nya)?",     # "naikkan 10% volume"
     lambda m: ("volume_up", {"amount": int(m[1] or m[2] or m[3] or 10)})),
    (r"(?:turunkan|turunin|kecilkan|kecilin|pelankan|pelanin|kurangi|kurangin|kurangkan) (?:volume|suara)(?:nya)?(?: (?:sebanyak |sebesar )?(\d{1,3}) ?(?:persen|%)?)?(?: lagi| dikit| sedikit)?"
     r"|(?:volume|suara) (?:turun|lebih (?:pelan|kecil))(?: (\d{1,3}) ?(?:persen|%)?)?(?: lagi)?"
     r"|(?:turunkan|turunin|kecilkan|pelankan|kurangi|kurangin|kurangkan) (\d{1,3}) ?(?:persen|%) (?:volume|suara)(?:nya)?",   # "kurangkan 10% volume": Gemini, 3.1 s (18 Nov)
     lambda m: ("volume_down", {"amount": int(m[1] or m[2] or m[3] or 10)})),
    (r"(?:pelankan|pelanin)(?: dikit| sedikit)?(?: lagi)?|(?:kecilkan|kecilin) (?:dikit|sedikit)(?: lagi)?|(?:lebih )?pelan (?:dikit|sedikit|lagi)",
     lambda m: ("volume_down", {"amount": 10})),                    # (no object: what plays, not a window ("kecilkan" alone is minimize))
    (r"mute|unmute|bisukan|matikan suara|nyalakan suara|hidupkan suara", lambda m: ("volume_mute", {})),
    (r"next(?: (?:song|music|track|video|lagu|lagunya|musik|musiknya|videonya))?|"
     r"(?:skip|lewati)(?: (?:lagu|lagunya|musik|musiknya|music|video|videonya)(?: ini)?)?|"
     r"(?:putar|putarkan|setel|mainkan|play|lanjut ke|pindah(?: ke)?|ganti(?: ke)?|ke)(?: lagii*)? "
     r"(?:(?:lagu|musik|music|video)(?:nya)? )?(?:selanjutnya|berikutnya|selanjut nya|berikut nya|(?:yang )?lain(?:nya)?)(?: lagii*| dong)?|"
     r"(?:(?:lagu|musik|music|video)(?:nya)? )?(?:selanjutnya|berikutnya|selanjut nya|berikut nya)(?: lagii*| dong)?|"
     r"(?:ganti|pindah) (?:lagu|musik|music|video)(?:nya)?(?: lagii*| dong)?|"
     r"(?:lagu|musik|music) (?:yang )?lain(?:nya)?(?: lagii*| dong)?",
     lambda m: ("media_control", {"action": "next"})),
    (r"(?:pause|paus|pos|jeda|stop|setop|hentikan|berhenti|matikan)(?: dulu)?(?: (?:musik|musiknya|music|lagu|lagunya|song|video|videonya|youtube|youtubenya))?(?: sekarang)?"
     r"|(?:pause|paus|jeda|stop|matikan) (?:musik|lagu|video|youtube)(?:nya)?(?: dulu| sekarang| sekarang juga)?",
     lambda m: ("media_control", {"action": "pause"})),
    (r"musik|music|musiknya|(?:hidupkan|nyalain|nyalakan) (?:musik|lagu)(?:nya)?(?: lagi)?|play music|"
     r"(?:play|resume|lanjut|lanjutkan|putar lagi|putar kembali|putar|putarkan|nyalakan|setel)(?: (?:musik|musiknya|lagu|lagunya|video|videonya))?"
     r"|(?:play|resume|lanjut|lanjutkan|putar lagi|putar kembali)(?: (?:musik|musiknya|lagu|lagunya|video|videonya))?|(?:play|resume) lagi",
     lambda m: ("media_control", {"action": "play"})),
    (r"previous(?: (?:song|music|track|video|lagu|lagunya|musik|musiknya|videonya))?|prev(?: (?:song|track|lagu|musik))?|"
     r"(?:putar|putarkan|setel|mainkan|play|balik ke|kembali ke|pindah(?: ke)?|ke)(?: lagii*)? "
     r"(?:(?:lagu|musik|music|video)(?:nya)? )?(?:yang )?(?:sebelumnya|sebelum nya|tadi)(?: lagii*| dong)?|"
     r"(?:(?:lagu|musik|music|video)(?:nya)? )(?:yang )?(?:sebelumnya|sebelum nya|tadi)(?: lagii*| dong)?|"
     r"(?:sebelumnya|sebelum nya)(?: lagii*| dong)?|"
     r"(?:lagu|musik|music)(?: yang)? tadi(?: lagii*| dong)?",
     lambda m: ("media_control", {"action": "previous"})),
    (r"(?:mau|pengen|pingin|ingin|kepengen) (?:denger|dengar|dengerin|mendengarkan|nonton)(?: (?:lagu|musik|video))? (.{2,60})", lambda m: _play(m[1])),
    (r"(?:ini )?lagu apa(?: ini)?|judul lagu(?: ini|nya)?(?: apa)?|lagu apa yang (?:sedang )?(?:diputar|main)|(?:lagu|musik) ini judulnya apa|judulnya apa(?: lagu ini)?",
     lambda m: ("now_playing", {})),
    (r"(?:apa )?(?:makna|arti|maksud|cerita|kisah)(?: dari)? (?:lagu|lirik(?: lagu)?)(?: (?:ini|yang (?:lagi |sedang )?diputar|tersebut))?|"
     r"(?:lagu|lirik(?: lagu)?) ini (?:tentang|bercerita tentang|menceritakan|maknanya|artinya) apa",
     lambda m: ("summarize_current_page", {"question": "Jelaskan makna lagu yang sedang diputar ini."})),
    (r"(?:putar|putarkan|play|setel|mainkan) (?:playlist|lagu-lagu|mix) (.+)", lambda m: _play(m[1], mix=True)),
    # "putar youtube / putar musik / lanjutkan musik": resume (or pick up the last music), not a search for "youtube"
    (r"(?:putar|putarkan|play|setel|mainkan|lanjutkan|lanjut)(?: lagi)? (?:pemutaran )?(?:youtube|musik(?:nya)?|lagu(?:nya)?|video(?:nya)?)"
     r"(?: (?:di )?youtube)?(?: lagi)?", lambda m: ("media_control", {"action": "play"})),
    (rf"(?:putar|putarkan|play|setel|mainkan|dengar(?:kan)?|dengerin) (?:musik|lagu)(?:nya)? (?:(?:di|ke) )?{WORKSPACE} (?:\d+ )?({WS_NUM})",
     lambda m: _ws_route("play_music_on_workspace", {"workspace": _ws(m[1])})),
    (rf"(?:putar|putarkan|play|setel|mainkan) (?:lagu |musik )?(.{{2,50}}?) (?:di|ke) {WORKSPACE} ({WS_NUM})",
     lambda m: _ws_route("play_music_on_workspace", {"workspace": _ws(m[2]), "query": m[1]})),
    # "putar musik tradisional": "musik" stays in the search (a genre); "putar musik I was never there": a title, and the extra
    # word found the wrong song twice; "putar lagu X": X is the title (never "pindahkan musik ke workspace 3": 27 Nov)
    (rf"(?:putar|putarkan|play|setel|mainkan|ganti|gantikan|ubah) (lagu|musik|music|video)(?:nya)? (?:ke |jadi |dengan )?(?!(?:selanjutnya|berikutnya|selanjut nya|berikut nya|sebelumnya|sebelum nya|tadi|(?:yang )?lain(?:nya)?|alarm|lagii*|dong)\b)(?!(?:ke |di )?{WORKSPACE}\b)(.+?)(?: di youtube)?",
     lambda m: _play(re.sub(r"^(?:dari|oleh|by) ", "", m[2]) if re.match(r"(?:dari|oleh|by) ", m[2])
                     else f"musik {m[2]}" if m[1] in ("musik", "music") and _GENRE_RE.match(m[2]) else m[2])),
    (r"(?:putar|putarkan|setel|mainkan) (?!(?:lagu|musik|video|playlist)$)(?!(?:layar|kecerahan|volume|suara|kipas|lampu|alarm|timer|wifi|bluetooth|mode|daya|mic|mikrofon|jam)\b)(.{3,}?)(?: di youtube)?", lambda m: _play(m[1])),
    (r"(?:ambil |tangkap )?(?:screenshot|tangkapan layar|tangkap layar)(?: layar)?|(?:ambil )?foto layar(?:nya)?", lambda m: ("take_screenshot", {})),
    (r"buka kunci(?: (?:komputer|laptop|pc|layar))?", lambda m: ("unlock_screen", {})),
    (r"kunci (?:komputer|laptop|pc|layar)|lock (?:screen|layar|laptop|komputer|pc)", lambda m: ("lock_workstation", {})),
]


SCRIPT_WORD = r"(?:skrip|script|scrip|sekrip)"
# the PC's settings and jobs on the screen (pc_control.py, screen_agent.py, file_tools.py)
CONTROL = [
    (r"(?:matikan|nonaktifkan|off(?:kan)?) (?:koneksi )?wi ?fi", lambda m: ("wifi_power", {"on": False})),
    (r"(?:nyalakan|hidupkan|aktifkan|nyolakan|nyolain|naikkan|on(?:kan)?) (?:koneksi )?wi ?fi", lambda m: ("wifi_power", {"on": True})),
    (r"(?:sambungkan|hubungkan|konek\w*|connect)(?: ke)? wi ?fi(?: ke)? (.{2,40})", lambda m: ("wifi_connect", {"name": m[1]})),
    (r"(?:matikan|nonaktifkan) bluetooth", lambda m: ("bluetooth", {"action": "off"})),
    (r"(?:nyalakan|hidupkan|aktifkan) bluetooth", lambda m: ("bluetooth", {"action": "on"})),
    (r"(?:sambungkan|sambungin|hubungkan|konek\w*|connect|aktifkan|nyalakan|hidupkan) (?:ke )?(?:perangkat )?bluetooth (?:ke )?(.{2,40})|"
     r"(?:sambungkan|sambungin|hubungkan|konek\w*|connect) (?:ke )?((?:headset|earphone|earbuds|tws|speaker bluetooth|(?!bluetooth\b).{2,30} bluetooth).*)",
     lambda m: ("bluetooth", {"action": "connect", "device": re.sub(r"^(?:ke|dengan|sama)\s+", "", re.sub(r"\s*\bbluetooth\b\s*", " ", m[1] or m[2]).strip(), flags=re.I).strip()})),
    (r"putuskan bluetooth(?: (.{2,40}))?", lambda m: ("bluetooth", {"action": "disconnect", "device": m[1] or ""})),
    (r"(?:atur |ubah |ganti |set )?(?:power|daya|mode daya)", lambda m: ("power_mode", {})),
    (r"(?:atur |ubah |ganti |set |\w+ )?(?:power|daya|mode daya|profil daya|profil power|power profile)(?: ke| jadi)?(?: mode)? (hemat(?: daya| baterai| batre)?|seimbang|performa(?: tinggi)?)",
     lambda m: ("power_mode", {"mode": m[1]})),
    (r"(?:pakai |aktifkan |ubah ke |ganti ke |set )?mode (hemat(?: daya| baterai| batre)?|seimbang|performa(?: tinggi)?|gaming|game)",
     lambda m: ("power_mode", {"mode": m[1]})),
    (r"(?:apakah |apa )?(?:mode )?jangan ganggu(?:nya)? (?:(?:sedang|lagi|masih) )?(?:aktif|nyala|menyala|hidup|mati|on|off)(?: (?:gak|nggak|tidak|enggak|ga|ngga|kah|ya|sekarang))?|"
     r"(?:status|cek) (?:mode )?jangan ganggu(?:nya)?",
     lambda m: ("do_not_disturb", {"status": True})),
    (r"(?:matikan|nonaktifkan)(?: mode)? jangan ganggu", lambda m: ("do_not_disturb", {"on": False})),
    (r"(?:aktifkan |nyalakan |pakai )?(?:mode )?jangan ganggu", lambda m: ("do_not_disturb", {"on": True})),
    # "matikan notifikasi" is the opposite of "matikan jangan ganggu": notifications off = do not disturb ON
    (r"(?:matikan|nonaktifkan|senyapkan|diamkan|bisukan) (?:semua )?(?:notifikasi|notif)(?: (?:dulu|semua))?",
     lambda m: ("do_not_disturb", {"on": True})),
    (r"(?:notifikasi|notif)(?:nya)? (?:diem|diam|senyap|mati|matiin|matikan)(?:in|kan)?(?: dulu)?", lambda m: ("do_not_disturb", {"on": True})),
    (r"(?:nyalakan|hidupkan|aktifkan|bunyikan) (?:lagi )?(?:semua )?(?:notifikasi|notif)(?: lagi)?",
     lambda m: ("do_not_disturb", {"on": False})),
    # the user's "fanset 50" (Google also writes "fan set 50"), and the same in words
    (r"(?:fan ?set|van ?set|pan ?set|(?:atur |set |setel |ubah |ganti |naikkan |turunkan |kecilkan |besarkan )?(?:kecepatan )?"
     r"(?:kipas|fan)(?:nya)?(?: laptop)?(?: ke| jadi| di)?) (\d{1,3})(?: ?persen| ?%)?",
     lambda m: ("fan_speed", {"percent": int(m[1])})),
    # phone / far-field mic often clips or mishears "kipas 5%" into "pas 5%", "pos 5%", "kelas 5 persen", or "IPA 10%" (27-28 Nov, 6 Dec)
    (r"(?:atur |set |setel |ubah )?(?:pas|pos|kupas|kapas|kibas|kelas|ipa|ipas|kipa|pipa) (\d{1,3}) ?(?:persen|%)",
     lambda m: ("fan_speed", {"percent": int(m[1])}) if 0 <= int(m[1]) <= 100 else None),
    (r"(?:atur |set |setel |ubah |ganti )?(?:kecepatan )?(?:kipas|fan)(?:nya)?(?: laptop)?(?: ke| jadi| di)? (?:maksimal|maksimum|penuh|full)",
     lambda m: ("fan_speed", {"percent": 100})),
    (r"(?:fan ?set |(?:atur |set |setel |ubah |ganti |kembalikan |balikin )?(?:kecepatan )?(?:kipas|fan)(?:nya)?(?: laptop)?(?: ke| jadi| di)? )"
     r"(?:otomatis|auto)", lambda m: ("fan_speed", {"auto": True})),
    (r"(?:matikan|padamkan) kipas(?:nya)?(?: laptop)?", lambda m: ("fan_speed", {"percent": 0})),
    (r"(?:cek |lihat |berapa )?(?:kecepatan |status )(?:kipas|fan)(?:nya)?(?: laptop)?(?: berapa| sekarang)*|"
     r"kipas(?:nya)?(?: laptop)? berapa(?: persen)?(?: sekarang)?", lambda m: ("fan_speed", {})),
    # the user's scripts in ~/myskrip: by name, or the fzf manager behind Super+S
    (rf"(?:jalankan|jalanin|eksekusi|run|buka) {SCRIPT_WORD} (?!saya$|ku$)(.{{2,40}})", lambda m: ("run_script", {"name": m[1]})),
    (r"(?:jalankan|jalanin|eksekusi|run) (.{2,40})", lambda m: ("run_script", {"name": m[1]}) if pc_control.is_my_script(m[1]) else None),
    # "terangkan bersih": "jalankan" misheard (a lamp verb otherwise, and that sentence has no lamp in it), so it asks
    (r"terangkan (.{2,40})", lambda m: ("run_script", {"name": m[1], "unsure": True}) if pc_control.is_my_script(m[1]) else None),
    # Google hears "skrip" as "SC" and "screen": not on its own, only with a verb that says what's meant
    (r"(?:buka|jalankan|jalanin) (?:sc|screen)", lambda m: ("open_script_manager", {})),
    (rf"tutup(?: jendela)? (?:{SCRIPT_WORD}|sc|screen)(?: saya|ku|nya)?", lambda m: ("close_script_window", {})),
    (rf"(?:buka|tampilkan|lihat|jalankan)?(?: ?(?:pengelola|manajer|manager|menu|daftar))? ?{SCRIPT_WORD}(?: saya|ku)?",
     lambda m: ("open_script_manager", {})),
    (r"(?:pindahkan |pindah |alihkan |ubah |ganti )?(?:suara|audio|keluaran suara)(?:nya)? ke (.{2,30})|"
     r"(?:keluarkan|keluarin) (?:suara|audio)(?:nya)? (?:lewat|melalui|ke|di) (.{2,30})",
     lambda m: ("audio_output", {"name": m[1] or m[2]})),
    (r"(?:matikan|padamkan|offkan) (?:layar|monitor)(?: laptop)?|(?:layar|monitor)(?:nya)? (?:matikan|dimatikan|mati|off)", lambda m: ("screen_power", {"on": False})),
    (r"(?:layar|monitor)(?:nya)? (?:lebih )?(terang|terangin|terangkan|redup|redupin|redupkan|gelap)(?: lagi| dikit| sedikit)?",      # (the answer to "Layarnya mau diapakan?")
     lambda m: ("brightness_step", {"change": 15 if m[1].startswith("terang") else -15})),
    (r"(?:layar|monitor)(?:nya)? (?:ke |jadi )?(?:(\d{2,3}) ?(?:persen|%)?|(\d) ?(?:persen|%))",      # ("layar 2" may be the second screen: a digit alone needs "persen")
     lambda m: ("set_brightness", {"level": int(m[1] or m[2])})),
    (r"(?:nyalakan|hidupkan|nyalain|hidupin|aktifkan|onkan|kan) (?:layar|monitor)(?: laptop|nya)?", lambda m: ("screen_power", {"on": True})),
    (r"(?:hentikan|batalkan|stop|setop) tugas(?:nya)?(?: (?:di )?layar)?", lambda m: ("stop_task", {})),
    (r"lanjutkan tugas(?:nya)?", lambda m: ("resume_task", {})),
    (r"(?:apa )?isi folder (.{2,40}?)(?: apa saja| apa aja)?", lambda m: ("list_folder", {"path": m[1]})),
]


# what Digidaw knows about the user (the facts themselves: memory.py)
MEMORY = [
    (r"(?:lupakan|hapus|jangan ingat)(?: yang)? (?:itu|tadi)(?: saja| aja)?", lambda m: ("forget_latest", {})),
    (r"(?:ingat|ingatlah|simpan di ingatan|catat di ingatan)(?: ya)?(?: bahwa| kalau)? (?!kan\b|gak\b|nggak\b|tidak\b|apa\b|kah\b|ya$)(.{3,120})",
     lambda m: ("remember", {"fact": m[1]})),
    (r"(?:lupakan|hapus (?:ingatan|memori)(?: tentang| soal)?|jangan ingat(?: lagi)?(?: kalau| bahwa)?) (?!percakapan\b)(.{2,60})",
     lambda m: ("forget", {"keyword": m[1]})),
    (r"(?:apa|apa saja|apa aja) yang (?:kamu|anda|kau|lu|digidaw) (?:ingat|tahu|ketahui)(?: tentang (?:aku|saya|diriku))?|"
     r"(?:kamu|anda|kau|lu) (?:ingat|tahu) apa(?: saja| aja)? tentang (?:aku|saya|diriku)|"
     r"apa yang (?:kamu|anda) pelajari tentang (?:aku|saya)", lambda m: ("recall_memories", {})),
    (r"(?:putar|putarkan|setel|mainkan)(?: lagu| musik)?(?: yang)? (?:favorit|kesukaan|biasa|biasanya)(?:ku| aku| saya)?",
     lambda m: ("play_favourite", {})),
]


# power, keyboard, closing everything, "katakan", analysis, security scan, temperature, …
SYSTEM = [
    # ── power: always the real skill (it asks "yakin?"), never an AI that might only SAY it is restarting ──
    (r"(?:restart|reboot|mulai ulang|nyalakan ulang|hidupkan ulang) (?:komputer|laptop|pc|sistem|system)(?: (?:saya|ku|sekarang))?|restart|reboot",
     lambda m: ("restart_pc", {})),
    (r"(?:matikan|shutdown|shut down|matiin) (?:komputer|laptop|pc|sistem|system|daya)(?: (?:saya|ku|sekarang))?|shutdown|shut down",
     lambda m: ("shutdown_pc", {})),
    (r"(?:sleep|tidurkan|sleepkan) (?:komputer|laptop|pc)(?: (?:saya|ku))?", lambda m: ("sleep_pc", {})),
    (r"(?:batalkan|batal|cancel) (?:shutdown|restart|matikan komputer|mematikan komputer)", lambda m: ("cancel_shutdown", {})),
    # ── keyboard (press_keys BEFORE type_text: bare "ketik enter" / "aku kan enter" presses Enter; UI buttons like "klik delete/home/kanan" stay click_on_screen!) ──
    (r"(?:ketik|ketikkan|ketikin) (?:tombol )?(enter)(?: (\d) ?kali)?|"
     r"(?:tekan |tekan kan |aku kan |pencet |press )(?:tombol )?"
     r"(enter|tab|escape|esc|spasi|space|backspace|delete|home|end|f\d{1,2}|page ?up|page ?down|atas|bawah|kiri|kanan)(?: (\d) ?kali)?|"
     r"klik (?:tombol )?(enter|escape|esc|spasi|space|backspace|f\d{1,2}|page ?up|page ?down)(?: (\d) ?kali)?",
     lambda m: ("press_keys", {
         "keys": {"spasi": "space", "atas": "up", "bawah": "down", "kiri": "left", "kanan": "right",
                  "page up": "pageup", "page down": "pagedown"}.get(m[1] or m[3] or m[5], m[1] or m[3] or m[5]),
         **({"times": int(m[2] or m[4] or m[6])} if (m[2] or m[4] or m[6]) else {}),
     })),
    (r"(?:ketik|ketikkan|ketikin|tuliskan di sini|type) (.+?)(?: (?:dan|lalu|terus|kemudian) (?:tekan |klik |pencet )?enter)?",
     lambda m: ("type_text", {"text": m[1].lower(), "press_enter": bool(re.search(r" (?:dan|lalu|terus|kemudian) (?:tekan |klik |pencet )?enter$", m[0]))})),
    # ── open_first_result BEFORE generic "klik (.+)" so "klik hasil pertama" / "klik paling atas" works right after a search ──
    (r"(?:(?:buka|klik|pilih) )?(?:(?:hasil|link|situs|web|website|pilihan) (?:yang )?|yang )(?:pertama|paling atas|teratas)|"
     r"(?:buka|klik|pilih) (?:pertama|paling atas|teratas)",
     lambda m: ("open_first_result", {}) if sc.searched_lately() else None),
    # ── the mouse: where the pointer is, or something described in words (the AI looks for it) ──
    (r"klik(?: kiri)?(?: di ?sini)?", lambda m: ("click_here", {})),
    (r"klik kanan(?: di ?sini)?", lambda m: ("click_here", {"button": "right"})),
    (r"klik (?:dua kali|dobel|double)(?: di ?sini)?", lambda m: ("click_here", {"double": True})),
    (r"klik (?!tombol$|button$|ikon$|icon$|menu$|link$|tautan$|gambar$|teks$|tulisan$|itu$|ini$|sana$|situ$)(.{2,60})",
     lambda m: ("do_on_screen", {"task": f"Klik {m[1]}, lalu selesai."})
               if re.search(r"\b(?:dan|lalu|terus|kemudian)\b", m[1])
               else ("click_on_screen", {"target": m[1]})),
    (r"(?:pencet|tekan) (tombol|button|ikon|icon|link|tautan|tulisan) "
     r"(?!enter\b|tab\b|escape\b|esc\b|spasi\b|space\b|backspace\b|delete\b|home\b|end\b|f\d{1,2}\b|page ?up\b|page ?down\b|atas\b|bawah\b|kiri\b|kanan\b)(.{2,50})",
     lambda m: ("click_on_screen", {"target": f"{m[1]} {m[2]}"})),
    # ── close everything on a specific workspace: immediate vs asks first ──
    (rf"(?:tolong |coba )?(?:"
     rf"langsung tutup semua(?:nya)?(?: (?:aplikasi|jendela|program|app|window))?(?: yang (?:ada |sedang )?(?:terbuka|ada|berjalan|jalan))? (?:di|pada) {WORKSPACE} ({WS_NUM})|"
     rf"tutup (?:langsung|paksa) semua(?:nya)?(?: (?:aplikasi|jendela|program|app|window))?(?: yang (?:ada |sedang )?(?:terbuka|ada|berjalan|jalan))? (?:di|pada) {WORKSPACE} ({WS_NUM})|"
     rf"tutup semua(?:nya)?(?: (?:aplikasi|jendela|program|app|window))?(?: yang (?:ada |sedang )?(?:terbuka|ada|berjalan|jalan))? (?:di|pada) {WORKSPACE} ({WS_NUM}) "
     rf"(?:langsung|sekarang langsung|tanpa konfirmasi|tanpa tanya(?: dulu)?|paksa)"
     rf")",
     lambda m: _ws_route("close_all_apps", {"workspace": _ws(m[1] or m[2] or m[3]), "immediate": True})),
    (rf"(?:tutup|close) semua(?:nya)?(?: (?:aplikasi|jendela|program|app|window))?(?: yang (?:ada |sedang )?(?:terbuka|ada|berjalan|jalan))? (?:di|pada) {WORKSPACE} ({WS_NUM})",
     lambda m: _ws_route("close_all_apps", {"workspace": _ws(m[1])})),
    # ── close everything: immediate ("langsung tutup semua aplikasi") vs asks first ("tutup semua aplikasi") ──
    (r"(?:tolong |coba )?(?:"
     r"langsung tutup semua(?:nya)?(?: (?:aplikasi|jendela|program|app|window))?(?: yang (?:sedang )?(?:terbuka|ada|berjalan|jalan))?(?: sekarang)?|"
     r"tutup (?:langsung|paksa) semua(?:nya)?(?: (?:aplikasi|jendela|program|app|window))?(?: yang (?:sedang )?(?:terbuka|ada|berjalan|jalan))?(?: sekarang)?|"
     r"tutup semua(?:nya)?(?: (?:aplikasi|jendela|program|app|window))?(?: yang (?:sedang )?(?:terbuka|ada|berjalan|jalan))?(?: sekarang)? "
     r"(?:langsung|sekarang langsung|tanpa konfirmasi|tanpa tanya(?: dulu)?|paksa)"
     r")",
     lambda m: ("close_all_apps", {"immediate": True})),
    (r"tutup semua(?: (?:aplikasi|jendela|program|app|window))?(?: yang (?:sedang )?(?:terbuka|ada|berjalan|jalan))?(?: sekarang)?",
     lambda m: ("close_all_apps", {})),
    # ── "katakan X" / "bilang X": just say it (never steal "bilang ke Rina..." or "bilang apa tadi") ──
    (r"(?:katakan|ucapkan|bilang|coba katakan|coba ucapkan|coba bilang) (?!apa\b|kenapa\b|ke\b|kepada\b|sama\b|pada\b|kalau\b|bahwa\b)(.{1,80})",
     lambda m: ("say", {"text": m[1]})),
    (r"(?:atur |set |ubah |setel |setelan |berikan |turunkan |kecilkan |kurangi |naikkan |tingkatkan |tambah |besarkan |redupkan |terangkan )?"
     r"(?:(?:kecerahan|brightness)(?: layar)?|(?:keterangan|peran|terang|tron|crown|keren|setelan) layar|layar)(?:nya)? (?:ke |jadi |menjadi |di )?(\d{1,3})(?: ?(?:persen|%))"
     r"|(?:atur |set |ubah |setel |setelan |berikan |turunkan |kecilkan |kurangi |naikkan |tingkatkan |tambah |besarkan |redupkan |terangkan )?"
     r"(?:(?:kecerahan|brightness)(?: layar)?|(?:keterangan|peran|terang|tron|crown|keren) layar)(?:nya)? (?:ke |jadi |menjadi |di )?(\d{1,3})",
     lambda m: ("set_brightness", {"level": int(m[1] or m[2])})),
    # ── Antigravity system analysis ──
    (r"(?:lakukan |jalankan |tolong |minta |suruh )?(?:sambungkan ke )?(?:antigravity |antigrafity )?(?:untuk )?"
     r"(?:analisis|analisa|analisi|periksa|cek) (?:seluruh |kondisi |kesehatan )?(?:sistem|laptop|komputer|pc)"
     r"(?: (?:saya|ku))?(?: (?:secara )?(?:menyeluruh|lengkap|total))?(?: (?:dengan|menggunakan|lewat|pake|pakai) (?:antigravity|antigrafity))?|"
     r"(?:minta |suruh )?(?:antigravity|antigrafity) (?:untuk )?(?:analisis|analisa|periksa|cek)(?: (?:seluruh |kondisi |kesehatan )?(?:sistem|laptop|komputer|pc))?",
     lambda m: ("analisis_sistem", {})),
    (r"(?:buka )?laporan (?:analisis sistem|antigravity)(?: terakhir)?",
     lambda m: ("last_system_analysis", {})),
    # ── Security scan ──
    (r"(?:lakukan |jalankan |tolong )?(?:analisis|analisa|analisi|scan|pindai|periksa|cek) (?:keamanan|security|virus|malware|ancaman)"
     r"(?: (?:sistem|laptop|komputer|pc))?(?: saya| ku)?(?: (?:secara )?(?:menyeluruh|lengkap|total))?|cek virus|apakah (?:laptop|komputer|pc|sistem) (?:saya |ku )?aman",
     lambda m: ("security_scan", {})),
    (r"(?:buka )?laporan (?:keamanan|analisis keamanan)(?: terakhir)?", lambda m: ("last_security_report", {})),
    # how hot the laptop is (not the weather)
    (r"(?:cek |lihat |berapa |cek berapa )?(?:suhu|temperatur|temperature|panas)(?: (?:cpu|prosesor|processor|gpu|vga|rtx|nvidia|"
     r"kartu grafis|laptop|komputer|pc|mesin|hardware|ssd|perangkat))+(?: (?:saya|ku|aku|sekarang|berapa|saat ini|sih))*|"
     r"(?:cek |lihat |berapa |cek berapa )?(?:suhu|temperatur|temperature)(?: (?:sekarang|berapa|saat ini|sih))*|"
     r"(?:berapa derajat (?:cpu|prosesor|gpu|vga|rtx|ssd)|(?:cpu|prosesor|gpu|vga|rtx|ssd)(?:nya)? berapa derajat)(?: sekarang)?|"
     r"(?:apakah |apa )?(?:laptop|komputer|pc|cpu|prosesor|gpu|vga|rtx)(?:nya)?(?: (?:saya|ku|aku|ini))? (?:panas|kepanasan|overheat|terlalu panas)"
     r"(?: (?:nggak|gak|tidak|enggak|ga|banget|sekali))*|kenapa kipas(?:nya)?(?: laptop)? (?:kencang|berisik|bunyi)(?: banget| sekali)?",
     lambda m: ("get_temperature", _heat_part(m[0]))),
    (r"(?:status|diagnostik|detail|rincian)(?: sistem)? (?:lengkap|detail|rinci|semuanya)|(?:detail|rincian) sistem|status sistem (?:secara )?lengkap",
     lambda m: ("get_system_status", {"detail": True})),
    (r"(?:status sistem|diagnostik(?: sistem)?)|(?:semua(?:nya)?|sistem(?:nya)?|laptop(?:nya)?) (?:aman|normal|baik baik saja|beres)(?: kan| nggak| tidak| gak)?|"
     r"(?:bagaimana|gimana) (?:kondisi |keadaan |status )?(?:sistem|laptop|komputer)(?:nya)?(?: sekarang)?|status",
     lambda m: ("get_system_status", {})),
    # one thing asked: that one thing (a question about the RAM got the whole "Diagnostik sistem: ...", 6 Nov)
    (r"(?:cek |lihat |berapa |cek berapa )?(?:penggunaan |pemakaian |pakai |sisa |kapasitas )?(?:ram|memori|memory)"
     r"(?: (?:saya|laptop|komputer|ku|nya))?(?: yang)?(?: (?:berapa|sekarang|sudah berapa|terpakai|kepakai|dipakai|tersisa|saat ini))*(?: persen)?",
     lambda m: ("get_ram", {})),
    (r"(?:cek |lihat |berapa |cek berapa )?(?:penggunaan |pemakaian |beban )?(?:cpu|prosesor|processor)"
     r"(?: (?:saya|laptop|komputer|ku|nya))?(?: yang)?(?: (?:berapa|sekarang|sudah berapa|terpakai|kepakai|dipakai|saat ini))*(?: persen)?",
     lambda m: ("get_cpu", {})),
    (r"(?:cek |lihat |berapa |cek berapa )?(?:penggunaan |pemakaian |beban |status |kondisi )?(?:gpu|vga|kartu grafis|vram|nvidia|rtx(?: 3050)?)"
     r"(?: (?:saya|laptop|komputer|ku|nya))?(?: yang)?(?: (?:berapa|sekarang|sudah berapa|terpakai|kepakai|dipakai|saat ini))*(?: persen)?",
     lambda m: ("get_gpu", {})),
    (r"(?:cek |lihat |tampilkan |apa )?(?:penggunaan|pemakaian|utilisasi)(?: (?:sistem|laptop|komputer|pc|sumber daya))?(?: saat ini| sekarang)?",
     lambda m: ("get_system_status", {})),
    (r"(?:cek |lihat |berapa )?beban (?:sistem|laptop|komputer|pc|cpu)(?: sekarang)?", lambda m: ("get_system_status", {})),
    (r"(?:status|cek|kondisi|lihat) (?:wifi|wi-fi|jaringan|koneksi internet)(?:nya)?", lambda m: ("get_network_info", {})),
    (r"(?:apakah |apa )?(?:wifi|wi-fi)(?:nya)? (?:nyala|menyala|aktif|hidup|mati|tersambung|nyambung|konek|connect)(?: (?:gak|nggak|tidak|enggak|ga|ngga|kah|ya|nggak sih))?",
     lambda m: ("get_network_info", {})),          # (a question, not a switch: "wifi nyala gak" became wifi_power(on=False), 20 Nov)
    (r"mode daya(?:nya)?(?: sekarang)?(?: apa)?|(?:profil|mode) daya (?:apa|yang aktif)(?: sekarang)?", lambda m: ("power_mode", {})),
    (r"(?:cek |lihat |berapa |berapa persen |sisa |tinggal berapa |status |kondisi |keadaan )*(?:baterai|batre|batrai)(?: (?:saya|laptop|laptopnya|ku|nya))?(?: (?:berapa|tinggal berapa|sisa berapa|sisa|sekarang))*(?: persen)?(?: sekarang)?|"
     r"(?:apakah |apakah ada |cek |lihat |status )?(?:charger|casan|cas|adaptor)(?: (?:laptop|komputer|nya))?(?: (?:terpasang|dicolok|nyambung|terhubung|masuk|aktif|ada|berjalan|tersambung|bagaimana))?|"
     r"(?:apakah |sedang |apakah sedang )?(?:dicas|di-charge|di charge)",
     lambda m: ("get_battery", {})),
    (r"(?:tambah(?:kan)?|jadwalkan|catat|buat)(?:kan)? agenda (?:baru )?(.+)",
     lambda m: ("add_event", {})),
    (r"(?:buka|bukakan|tampilkan|perlihatkan|tunjukkan|tunjukin|lihat|liat) (?:(?:halaman|daftar|list|jendela|aplikasi|pengelola|manajer|panel|menu|tampilan|layar) )?(?:agenda|jadwal)(?:\s?(?:saya|ku|aku|digidaw))?|"
     r"(?:daftar|list|halaman|jendela|pengelola|manajer|menu|panel|aplikasi) (?:agenda|jadwal)(?:\s?(?:saya|ku|aku|digidaw))?|"
     r"(?:buka|bukakan|tampilkan|perlihatkan|lihat|liat) (?:(?:halaman|daftar|jendela) )?kalender(?: (?:saya|ku|aku|agenda|digidaw))?",
     lambda m: ("open_agenda_page", {})),
    (r"(?:tutup|sembunyikan) (?:(?:halaman|daftar|list|jendela|aplikasi|pengelola|manajer|panel|menu) )?(?:agenda|jadwal)(?:\s?(?:saya|ku|aku|digidaw))?",
     lambda m: ("close_agenda_page", {})),
    (r"(?:ada )?agenda apa (?:saja )?(?:hari ini|besok|nanti)|(?:cek|baca|bacakan|sebutkan) agenda(?: (?:hari ini|besok|lusa|minggu ini|bulan ini|saya))?|"
     r"(?:lihat|tampilkan|daftar) agenda (?:hari ini|besok|lusa|minggu ini|bulan ini)",
     lambda m: ("list_events", {})),
    (rf"(?:cek |lihat |tampilkan |sebutkan |coba cek |daftar |list )?(?:ada )?(?:semua )?(?:jendela|aplikasi|window|program)(?: apa(?: saja| aja)?)?(?: yang)?(?: (?:sedang )?(?:terbuka|dibuka|berjalan|jalan|ada))? (?:di|pada) {WORKSPACE} ({WS_NUM})|"
     rf"(?:ada )?apa(?: saja| aja)?(?: yang (?:sedang )?(?:terbuka|dibuka|jalan|berjalan|ada))? (?:di|pada) {WORKSPACE} ({WS_NUM})",
     lambda m: _ws_route("list_windows", {"workspace": _ws(m[1] or m[2])})),
    (r"(?:cek |lihat |tampilkan |sebutkan |coba cek )?(?:ada )?(?:jendela|aplikasi|window) apa saja(?: yang)? (?:terbuka|sedang terbuka|dibuka|berjalan|jalan)(?: sekarang)?|"
     r"(?:daftar|list) (?:jendela|window)(?: yang terbuka)?", lambda m: ("list_windows", {})),
    (r"(?:buka|open|tampilkan|lihat) folder (?:project|proyek|projek)(?:nya| saya| ku)?", lambda m: ("open_project", {"app": "explorer"})),   # "folder": the files, not the editor (18 Nov: asked three times, VS Code didn't come)
    (r"(?:buka|open) (?:project|proyek)(?: saya| ku)?", lambda m: ("open_project", {})),
    (r"(?:buat|bikin|buatkan|bikinkan)(?: saya| aku)?(?: sebuah| satu)? (?:project|proyek|aplikasi|app|website|web|situs|game|program)\b.*",
     lambda m: ("create_project", {"description": m[0]})),
    (r"(?:status|progres|progress) (?:project|proyek|pembuatan project)(?: (.+))?",
     lambda m: ("project_build_status", {"project": m[1] or ""})),
    (r"(?:batalkan|batal|hentikan|stop) (?:pembuatan|pengerjaan|antrean) (?:project|proyek)(?: (.+))?",
     lambda m: ("cancel_project_build", {"project": m[1] or ""})),
    (r"(?:hentikan|matikan|stop|tutup) (?:project|proyek)(?: (.+))?", lambda m: ("stop_project", {"project": m[1] or ""})),
    (r"(?:daftar|list) (?:project|proyek)(?: saya)?|project apa saja(?: yang (?:sudah )?(?:dibuat|ada))?",
     lambda m: ("list_projects", {})),
]


# workspaces, windows and apps (the most general routes: last)
WINDOWS = [
    # ── arranging windows ──
    (r"(?:bagi|belah|split|pisah|pecah) (?:layar|jendela)(?: antara)? (.{2,30}?) (?:dan|sama|dengan) (.{2,30})|"
     r"(?:sandingkan|jejerkan|sejajarkan|dampingkan) (.{2,30}?) (?:dan|sama|dengan) (.{2,30})",
     lambda m: ("side_by_side", {"left": m[1] or m[3], "right": m[2] or m[4]})),
    (r"(.{2,30}?)(?: di)? kiri(?: dan|,)? (.{2,30}?)(?: di)? kanan", lambda m: ("side_by_side", {"left": m[1], "right": m[2]})),
    (r"(.{2,30}?)(?: di)? kanan(?: dan|,)? (.{2,30}?)(?: di)? kiri", lambda m: ("side_by_side", {"left": m[2], "right": m[1]})),
    (r"(?:taruh|letakkan|tempatkan|pindahkan|pindahin|geser|buka) (?!jendela ini\b|jendela\b|ini\b|ke\b)(.{2,30}?) (?:di|ke)(?: sebelah| bagian)? (kiri|kanan)(?: layar)?",
     lambda m: ("place_window", {"name": m[1], "side": m[2]})),
    (r"(?:taruh|letakkan|tempatkan|pindahkan|pindahin|geser)(?: jendela)?(?: ini)? (?:di|ke)(?: sebelah| bagian)? (kiri|kanan)(?: layar)?",
     lambda m: ("place_window", {"name": "", "side": m[1]})),
    (r"tukar(?: posisi)?(?: jendela(?:nya)?| kiri kanan| layar)?", lambda m: ("swap_windows", {})),
    (r"(?:rapikan|susun|tata)(?: semua)? (?:jendela|aplikasi)(?:nya)?(?: ini)?|rapikan layar", lambda m: ("tidy_windows", {})),
    (r"(?:kembali|balik|pindah)(?: lagi)? ke (?:aplikasi |jendela )?(?:tadi|sebelumnya|terakhir)|(?:aplikasi|jendela) (?:tadi|sebelumnya)",
     lambda m: ("focus_previous", {})),
    (r"tutup semua(?: aplikasi| jendela)?(?: yang)? kecuali (.{2,50})", lambda m: ("close_others", {"keep": m[1]})),
    (rf"(?:pindahkan|pindahin|kirim|kirimkan) semua(?: jendela| aplikasi)?(?: yang (?:ada|terbuka))?(?: di sini)? ke {WORKSPACE} ({WS_NUM})",
     lambda m: _ws_route("move_all_to_workspace", {"workspace": _ws(m[1])})),
    (rf"(?:buka|open|jalankan) (?!{WORKSPACE}\b)(?:(?:situs|website|web|laman|halaman|aplikasi) )?(.{{2,30}}?)(?: (?:di|ke))? {WORKSPACE} ({WS_NUM})",
     lambda m: _ws_route("open_on_workspace", {"name": m[1], "workspace": _ws(m[2])})),
    (r"(?:buka|open|jalankan) (.{2,30}?) di ([1-9])",                                       # "buka discord di 3": the number was dropped (8 Nov)
     lambda m: _ws_route("open_on_workspace", {"name": m[1], "workspace": m[2]}) if _resolved("open", m[1], sure_only=True) else None),
    # "buka discord di PS4" (21 Nov): "workspace 4" heard as "PS4", and Discord opened where the user was. Only with a number and an app it
    # knows: "ke PS" alone is a place the user goes to
    (r"(?:buka|open|jalankan) (.{2,30}?) (?:di|ke) ps ?([1-9])",
     lambda m: _ws_route("open_on_workspace", {"name": m[1], "workspace": m[2]}) if _resolved("open", m[1], sure_only=True) else None),
    (rf"(?!pindah|beralih|pergi|ke |balik|kembali|tutup|close|fokus|lihat|buka)\w{{3,14}} (.{{2,30}}?) ke {WORKSPACE} ({WS_NUM})(?: \w{{2,10}})?",
     lambda m: _ws_route("move_to_workspace", {"workspace": _ws(m[2]), "follow": False, "name": m[1]}) if _known_ws_target(m[1]) else None),   # "menyenangkan discord ke word PS3": the AI moved Firefox (8 Nov)
    (rf"(?:pindahkan|pindahin) (?!semua\b)(.{{2,30}}?) (?:ke|que|di) {WORKSPACE}$",
     lambda m: ("move_to_workspace", {"workspace": "", "name": m[1]})),
    (rf"(?:pindahkan|pindahin) (?!semua\b)(?!.* (?:ke|di|dari) )(?!.* {WORKSPACE} (?:{WS_NUM}|berikutnya|selanjutnya|sebelumnya)$)(.{{2,30}})", lambda m: ("move_to_workspace", {"workspace": "", "name": m[1]})),
    (rf"(?:pindahkan|pindahin) (?!semua\b)(.{{2,30}}?) ke (?!{WORKSPACE}\b)(\w{{3,12}})",                 # "pindahkan WhatsApp bisnis ke urbex": the workspace misheard
     lambda m: ("move_to_workspace", {"workspace": "", "name": m[1]}) if _resolved("focus", m[1], sure_only=True) and not _ws_known(m[2]) else None),     # no place heard ("pindahkan musik": a YouTube video played, 8 Nov)
    (rf"(?:tutup|close) (.{{2,30}}?)(?: yang)? (?:di|pada) {WORKSPACE} ({WS_NUM})",
     lambda m: ("close_application", {"name": f"{m[1]} di workspace {_ws(m[2])}"})),
    (r"(?:tutup|close) (?!jendela\b|tab\b|halaman\b|aplikasi\b|musik\b|lagu\b|folder\b|pengelola file\b)(.{2,30}?) ((?:yang )?(?:ini|aktif|pertama|kesatu|kedua|ketiga|keempat|kelima|terakhir)|nomor [1-5]|ke-[1-5])",
     lambda m: ("close_application", {"name": f"{m[1]} {m[2]}"})),
    (rf"(?!pindah|beralih|pergi|ke |balik|kembali|tutup|close|fokus|lihat|buka|switch|lompat)(.{{2,30}}?) ke {WORKSPACE} ({WS_NUM})",   # "WhatsApp ke word PS1" / "Hud ke WordPress 3"
     lambda m: _ws_route("move_to_workspace", {"workspace": _ws(m[2]), "follow": False, "name": m[1]})
     if _known_ws_target(m[1]) else None),
    (rf"(?!pindah|beralih|pergi|ke |balik|kembali|tutup|close|fokus|lihat)(.{{2,30}}?) di {WORKSPACE} ({WS_NUM})",        # "whatsapp di workspace 1" / "hud di workspace 3"
     lambda m: _ws_route("open_on_workspace", {"name": m[1], "workspace": _ws(m[2])}) if (_resolved("open", m[1], sure_only=True) or _known_ws_target(m[1])) else None),
    (r"(?:(?:buka|klik|pilih) )?(?:(?:hasil|link|situs|web|website|pilihan) (?:yang )?|yang )(?:pertama|paling atas|teratas)|"
     r"(?:buka|klik|pilih) (?:pertama|paling atas|teratas)",
     lambda m: ("open_first_result", {}) if sc.searched_lately() else None),
    (r"(?:buka|lihat|tampilkan) folder", lambda m: ("open_folder", {"name": "home"})),
    (r"(?:(?:buka|lihat|tampilkan)(?:kan|in)? )?(?:hasil|gambar|foto|file)(?:nya)? (?:screen ?sho+ts?|skrin ?sh?o+t|tangkapan layar)(?:nya| (?:yang )?(?:terakhir|terbaru|tadi))?|"
     r"(?:buka|lihat|tampilkan)(?:kan|in)? (?:screen ?sho+ts?|skrin ?sh?o+t|tangkapan layar)(?:nya| (?:yang )?(?:terakhir|terbaru|tadi))",
     lambda m: ("open_last_screenshot", {})),
    (r"(?:(?:buka|lihat|tampilkan)(?:kan|in)? )?(?:hasilnya|hasil tadi|gambarnya)",
     lambda m: ("open_last_screenshot", {}) if sc.screenshot_lately(60) else None),
    # "tutup hasil screenshot": the picture being looked at (18 Nov: the local brain closed the file manager instead)
    (r"(?:tutup|close|tutupkan|tutupin)(?: (?:hasil|gambar|foto|jendela|file))?(?: (?:hasil|gambar|foto))? (?:screen ?sho+ts?|skrin ?sh?o+t|tangkapan layar)"
     r"(?:nya| (?:yang )?(?:terakhir|terbaru|tadi|itu|ini))?",
     lambda m: ("close_last_screenshot", {})),
    (r"(?:tutup|close|tutupkan|tutupin) (?:hasilnya|hasil tadi|gambar(?:nya)?|gambar (?:tadi|itu|ini|terakhir)|foto(?:nya)?|foto (?:tadi|itu|ini))",
     lambda m: ("close_last_screenshot", {}) if (sc._screenshot_windows() or sc._image_viewer_windows()) else None),
    (r"(?:untuk|untung|utuk|tuk)(?: (?:hasil|gambar|foto|jendela|file))? (?:screen ?sho+ts?|skrin ?sh?o+t|tangkapan layar)"
     r"(?:nya| (?:yang )?(?:terakhir|terbaru|tadi|itu|ini))?",
     lambda m: ("_ask", {"heard": m[0], "purpose": "close", "options": [("Screenshot", "screenshot", ("close_last_screenshot", {}))]})
     if sc._screenshot_windows() else None),
    (r"(?:buka|lihat|tampilkan) (?:folder )?(?:screen ?sho+ts?|tangkapan layar)", lambda m: ("open_folder", {"name": "screenshots"})),
    (r"(?:buka|lihat|tampilkan) folder (.{2,40})", lambda m: ("open_folder", {"name": m[1]})),
    (r"(?:tutup|close) (?:semua )?(?:folder|pengelola file)(?: ini| itu| tadi|nya)?", lambda m: ("close_application", {"name": "file manager"})),
    (r"(?:buka|jalankan) (?:terminal|kitty|konsol|console)(?: baru)? (?:di|ke|pada)(?: folder| direktori)? (.{2,40})",
     lambda m: ("open_terminal_in", {"folder": m[1]})),
    # ── workspaces (Hyprland) ──
    (rf"(?:pindahkan|pindahin|kirim|kirimkan|lempar|taruh) ke {WORKSPACE} ({WS_NUM})",      # right after "buka whatsapp": that app
     lambda m: _ws_route("move_to_workspace", {"workspace": _ws(m[1]), "follow": False, "name": _that_app("opened")}) if _that_app("opened") else _ws_route("switch_workspace", {"workspace": _ws(m[1])})),
    (rf"(?:pindah|beralih|switch|pergi|lompat)(?: ke)? {WORKSPACE}", lambda m: ("switch_workspace", {"workspace": ""})),   # no number heard ("pindah ke wordpres"): it opened Word
    (rf"(?:(?:pindah|beralih|switch|balik|kembali|pergi|buka|lompat)(?: ke)? |ke |\w{{3,8}}(?: ke)? )?{WORKSPACE} ({WS_NUM}|berikutnya|selanjutnya|sebelumnya)",
     lambda m: _ws_route("switch_workspace", {"workspace": _ws(m[1])})),
    (rf"(?:pindah|beralih|switch|balik|kembali|pergi|lompat)(?: ke)? {WORKSPACE} (?:-?\d+|minus \d+)",
     lambda m: ("switch_workspace", {"workspace": ""})),
    (rf"(?:pindahkan|pindahin|kirim|kirimkan|lempar|taruh|move) (?!ke\b)(.+?) (?:(?:ke|di) )?{WORKSPACE} ({WS_NUM}|berikutnya|selanjutnya|sebelumnya)"
     r"( (?:dan|lalu|terus) (?:ikut(?: pindah)?|ikuti|ke sana|pindah ke sana))?",
     lambda m: _ws_route("move_to_workspace", {"workspace": _ws(m[2]), "follow": bool(m[3]),
                                               "name": "" if re.fullmatch(r"(?:jendela|aplikasi)? ?(?:ini|itu|dia|aktif|yang aktif|sekarang)|jendela|aplikasi", m[1]) else m[1]})),
    (rf"pindah(?: ke)? (?!{WORKSPACE} )(.{{2,30}}?) ke {WORKSPACE} ({WS_NUM})",      # "pindah ke Terminal ke WordPress 3": it goes there, it doesn't open
     lambda m: _ws_route("move_to_workspace", {"workspace": _ws(m[2]), "follow": False, "name": m[1]})),
    (r"(?:pindah|beralih|switch|fokus|balik) ke (?:jendela |aplikasi )?(?!halaman|tab|versi|mode)(.+)",
     lambda m: _focus_known(m[1])),
    # "ke WhatsApp" / "kembali ke discord": the same, without the verb (speech often drops it)
    (r"(?:ke|kembali ke|balik ke) (?!halaman|tab|versi|mode|paling|atas|bawah|sana|sini|mana|situ)(.{2,40})",
     lambda m: _focus_known(m[1], raw_fallback=False)),
    (r"(?:pindah|beralih) (?!ke\b|keluar\b|dong\b|lagi\b)(.{2,30})", lambda m: _focus_known(m[1], raw_fallback=False)),   # "pindah WhatsApp"
    (r"(?:pindah|pindah dong|pindah lagi|geser)", lambda m: _ws_route("switch_workspace", {"workspace": "next"})),
    (r"(?:lagu|song) (?!apa\b|ini\b|itu\b|berikutnya\b|berikut nya\b|selanjutnya\b|selanjut nya\b|sebelumnya\b|sebelum nya\b|yang\b|lagi\b|tadi\b|favorit|lain\b)(.{2,60})",
     lambda m: _play(m[1])),
    (r"(?!(?:pindah\w*|tutup|matikan|hentikan|stop|buka|ganti|kecilkan|besarkan|keraskan|pelankan|"
     r"sembunyikan|sembunyiin|tampilkan|munculkan|minimize|minimalkan|minimalis\w*|maximize|maksimalkan|"
     r"perbesar|perkecil|fokus|lihat|cek|status|pulihkan|kembalikan)\b)"
     r"(?!.*\b(?:lanjut\w*|jeda|pause|resume|play|skip|next|stop|matikan|hentikan|tutup)\b)([a-z][a-z ]{1,30}) music", lambda m: _play(m[0])),
    (r"(?:buka|open) (.+?) (?:di|pakai|pake|lewat|dengan) (firefox|chrome|google chrome|brave|edge|chromium)",
     lambda m: _open_in_browser(m[1], m[2])),
    (r"(?:butuh|perlu|pengen buka|mau buka) (.{2,40})", lambda m: _open_known(m[1], single=True)),
    # "untuk Firefox": usually "tutup Firefox" misheard — when it is open, ask instead of answering into the void
    (r"(?:untuk|untung|utuk|tuk|youtube) (.{2,30})", lambda m: _ask_close(m[1])),
    # "pindah" heard as these ("Bina ke Firefox", "menuju Firefox"), when the rest is something that is really there
    (r"(?:indah|bina|binah|dinda|menuju|minta)(?: ke)? (.{2,30})", lambda m: _focus_known(m[1], raw_fallback=False)),
    (r"(?:buka|tampilkan|munculkan|lihat|open) (?:(?:menu |aplikasi |jendela )?(?:pengaturan|setelan|settings)(?: (?:sistem|laptop|komputer|pc))?|hypr ?control)",
     lambda m: ("open_application", {"name": "pengaturan"})),
    (r"(?:buka|tampilkan|munculkan|lihat|open) (?:menu |halaman |tab )?((?:pengaturan|setelan) [a-z0-9 ]{2,32}|hypr ?control [a-z0-9_ ]{2,24})",
     lambda m: _open_known(m[1], single=True)),
    (r"(?:buka|open) (?!.* (?:dan|sama|serta) )(.{2,30}?) (?:baru|lagi)", lambda m: ("open_application", {"name": m[1], "new_window": True})
     if (_open_known(m[1], single=True) or [""])[0] == "open_application" else None),
    (r"(?:buka|open|jalankan) (.+)", lambda m: _open_known(m[1])),
    (r"(?:minimize|minimalkan|minimalis(?:ir)?|sembunyikan|sembunyiin) (?!jendela\b|ini\b|semua\b|hud\b|sistem\b|system\b|agenda\b|catatan\b|daftar\b)(.{2,30})",
     lambda m: ("window_action", {"action": "minimize", "name": m[1]})),
    (r"(?:maximize|maksimalkan) (?!jendela\b|ini\b|hud\b|video\b|suara\b|volume\b)(.{2,30})",
     lambda m: ("window_action", {"action": "maximize", "name": m[1]})),
    (r"(?:munculkan|tampilkan)(?: lagi| kembali) (?!hud\b|agenda\b|jadwal\b|catatan\b|daftar\b)(.{2,30})|"
     r"munculkan (?!lagi$|kembali$|hud\b|agenda\b|jadwal\b|catatan\b|daftar\b)(.{2,30})|"
     r"tampilkan (?!lagi$|kembali$|hud\b|agenda\b|jadwal\b|catatan\b|daftar\b|folder\b|foto\b|gambar\b|berita\b|pesan\b|notifikasi\b|notif\b|penggunaan\b|pemakaian\b|utilisasi\b|port\b|ruang\b|sesi\b|layout\b|workspace\b)(.{2,30})",
     lambda m: _focus_known(m[1] or m[2] or m[3], raw_fallback=bool(m[1] or m[2]))),
    (r"keluar dari (?!layar penuh\b|full ?screen\b|mode\b|rumah\b|kamar\b|kos\b|kost\b|kosan\b|sini\b|aplikasi ini\b|jendela ini\b)(.{2,30})",
     lambda m: _close_known(m[1])),
    (r"(?:tutup|close) (?:musik|lagu|pemutar(?: musik| youtube| lagu)?|player)(?:nya)?", lambda m: ("media_control", {"action": "close"})),
    (r"(?:tutup|close) (.+)", lambda m: _close_known(m[1])),
    # "cari kepiting": on YouTube when YouTube is in front, otherwise Google (not a chat about crabs)
    (r"(?:cari|carikan|search|googling|telusuri)(?: di google)? (?!tahu\b|tau\b|file\b|folder\b|dokumen\b|berkas\b|"
     r"jendela\b|aplikasi\b|tab\b)(.{2,80})", lambda m: _search_route(m[1])),
]


# ── what is meant, when it isn't a command (assist.py, undo.py, mind.py) ──
_VERY = r"(?: (?:banget|sekali|amat|nih|ya|deh|sih|bgt|parah|dong|kok))*"
_ME = r"(?:aku|saya|gue|gua|gw)"
# going out: "saya ingin pergi keluar", "aku berangkat kuliah", "aku mau ke kampus" (18 Nov: "Saya ingin keluar" got the gold price, twice)
_WANT = r"(?:(?:mau|ingin|pengen|pingin|pengin|kepingin|akan|hendak|mo|izin|pamit|harus|mesti|musti|udah mau|sudah mau|lagi mau|siap siap|siap) )"
_GO = r"(?:pergi|keluar|berangkat|cabut|pamit|otw|jalan)"
_OUT = r"(?: (?:ke luar|keluar)| (?:dari )?(?:rumah|kamar|kos|kost|kosan))?"
_NOT_A_PLACE = (r"(?!(?:workspace|work space|ws|wordpress|space|sp|ps|desktop|layar|tab|situs|website|web|link|url|folder|direktori|file|berkas|"
                r"aplikasi|app|menu|pengaturan|setting|settings|mode|lagu|musik|video|menit|detik|nomor|chat|pesan|grup|group|kontak|obrolan|jendela|"
                r"window|halaman (?:berikutnya|sebelumnya|utama|web|awal)|youtube|google|github|whatsapp|wa|instagram|ig|facebook|fb|tiktok|twitter|"
                r"discord|spotify|chrome|firefox|terminal|netflix|shopee|tokopedia|gmail|email|drive|chatgpt|gemini|hud|tidur|\d)\b)")
_ERRAND = (r"(?:kuliah|ngampus|kampus|kerja|ngantor|kantor|sekolah|belanja|olahraga|jogging|joging|lari pagi|jalan jalan|jalan|nongkrong|ngopi|"
           r"jumatan|cari makan|makan di luar|beli [a-z]+(?: [a-z]+)?|main(?: [a-z]+)?|ketemu [a-z]+(?: [a-z]+)?|jemput [a-z]+(?: [a-z]+)?|"
           r"antar [a-z]+(?: [a-z]+)?|nganter [a-z]+(?: [a-z]+)?)")
_TO = rf"(?: ke {_NOT_A_PLACE}[a-z]+(?: [a-z]+){{0,2}}| {_ERRAND})?"
_A_BIT = r"(?: (?:dulu|sebentar|bentar|ya|yah|nih|deh|dong|sekarang|duluan|aja|saja|kok|lagi))*"
_SOON = r"(?: (?:dulu|sebentar|bentar))+(?: (?:ya|yah|nih|deh|dong))*"
_WHERE_RE = re.compile(rf"\bke ({_NOT_A_PLACE}(?!luar\b)[a-z]+(?: [a-z]+)?)|\b({_ERRAND})\b")


def _going_where(said: str) -> str:
    """Where to, from "aku berangkat kuliah" / "saya mau ke kampus dulu" ("kuliah", "kampus"); "" when not said."""
    found = _WHERE_RE.search(said)
    where = (found[1] or found[2]) if found else ""
    return re.sub(r"(?: (?:dulu|sebentar|bentar|ya|yah|nih|deh|dong|sekarang|duluan|aja|saja|kok|lagi))+$", "", where).strip()
UNDERSTAND = [
    # taking back what was just done
    (r"(?:tolong )?(?:kembalikan|balikin|balikkan|urungkan)(?: lagi| dong| saja| aja)*(?: (?:yang |perintah )?(?:tadi|barusan|itu|terakhir))?"
     r"(?: (?:seperti|kayak|ke) (?:tadi|semula|sebelumnya|awal))?|(?:batalkan|batalin) (?:yang |perintah )?(?:tadi|barusan|itu|terakhir)|"
     r"kembali (?:seperti|kayak) (?:tadi|semula|sebelumnya)|(?:bukan|jangan) (?:begitu|gitu)(?: maksud(?:ku|nya| saya))?",
     lambda m: ("undo_last", {})),
    # how it feels: too bright / too dark / too loud / too quiet
    (rf"(?:(lampu|layar)(?:nya)? )?(?:terlalu|kelewat|agak) (?:terang|silau|cerah){_VERY}(?: (lampu|layar)(?:nya)?)?|"
     rf"(?:(lampu|layar)(?:nya)? )?(?:silau|kesilauan|terang banget|terang sekali){_VERY}|mata(?:ku| saya)? silau{_VERY}",
     lambda m: ("comfort", {"feeling": "terang", "target": m[1] or m[2] or m[3] or ""})),
    # ("lampu redup" is a command, the lamp made dim: only a complaint counts here, "terlalu redup", "redup banget", "kok gelap")
    (rf"(?:(lampu|layar)(?:nya)? )?(?:terlalu|kelewat|agak|kok) (?:gelap|remang|redup){_VERY}(?: (lampu|layar)(?:nya)?)?|"
     rf"(?:(lampu|layar)(?:nya)? )?(?:kegelapan|(?:gelap|redup|remang) (?:banget|sekali|amat)){_VERY}|"
     rf"gelap{_VERY}|remang remang{_VERY}|kurang (?:terang|cerah){_VERY}",       # ("lampunya kurang terang" has its own route: brighter by 30)
     lambda m: ("comfort", {"feeling": "gelap", "target": m[1] or m[2] or m[3] or ""})),
    (rf"kipas(?:nya)? (?:berisik|(?:terlalu|kelewat|agak) (?:keras|kencang|kenceng|berisik|nyaring|bising)|kekencangan|kekencengan|kebesaran){_VERY}",
     lambda m: ("comfort", {"feeling": "keras", "target": "kipas"})),
    (rf"kipas(?:nya)? (?:(?:terlalu|kelewat|agak) (?:pelan|kecil|lemah)|kurang (?:kencang|kenceng|cepat|kuat)|kepelanan){_VERY}",
     lambda m: ("comfort", {"feeling": "pelan", "target": "kipas"})),
    (rf"berisik{_VERY}|(?:(?:suara|musik|volume|lagu)(?:nya)? )?(?:terlalu|kelewat|agak) (?:keras|kencang|kenceng|besar|gede|nyaring|bising){_VERY}|"
     rf"(?:(?:suara|musik|volume|lagu)(?:nya)? )?(?:kekencangan|kekencengan|kekerasan|kegedean|kebesaran){_VERY}",
     lambda m: ("comfort", {"feeling": "keras"})),
    (rf"(?:(?:suara|musik|volume|lagu)(?:nya)? )?(?:terlalu|kelewat|agak) (?:pelan|kecil|lirih){_VERY}|"
     rf"(?:(?:suara|musik|volume|lagu)(?:nya)? )?(?:kekecilan|kepelanan|kurang keras|kurang kenceng|kurang kencang|kurang gede){_VERY}|"
     rf"(?:suara|musik|volume|lagu)(?:nya)? (?:kurang|nggak|tidak|ga|gak) (?:kedengeran|kedengaran|terdengar){_VERY}",
     lambda m: ("comfort", {"feeling": "pelan"})),
    (r"(?:bukan(?: (?:itu|lampu|layar|suara)(?:nya)?)?,? ?)?(?:(?:tapi|melainkan) )?(?:maksud(?:nya|ku| saya) )?(?:yang )?(layar|lampu|kipas)(?:nya)?(?: maksud(?:nya|ku| saya))?(?: saja| aja| dong)?",
     lambda m: ("comfort_other", {"target": m[1]}) if assist.wants_other_one() else None),
    # going out and coming back
    (rf"{_ME} {_WANT}?{_GO}{_OUT}{_TO}{_A_BIT}|"                        # "saya ingin pergi keluar", "aku berangkat kuliah", "aku pergi ke warung dulu"
     rf"{_ME} {_WANT}?ke {_NOT_A_PLACE}[a-z]+(?: [a-z]+){{0,2}}|"        # "aku mau ke kampus", "saya ke warung dulu" (not "ke workspace 2")
     # (not "aku kuliah dulu" / "aku mau kerja" without a going word: that may be a class or work at this laptop, and the screen would go dark)
     rf"{_ME} tinggal(?: dulu| sebentar| bentar| ya)+|(?:tinggal|pamit) dulu(?: ya)?|"
     rf"{_WANT}?{_GO}{_OUT}{_TO}{_SOON}|{_WANT}{_GO}{_OUT}{_TO}",            # "pergi dulu", "keluar sebentar ya", "mau keluar", "pengen keluar rumah"
     lambda m: ("leaving", {"where": _going_where(m[0])} if _going_where(m[0]) else {})),
    (rf"{_ME} (?:sudah |udah |baru )?(?:pulang|balik|kembali|datang|sampai|di rumah)(?: lagi| nih| ya)*",
     lambda m: ("arriving", {})),
    (r"(?:sudah |udah )?(?:kembali|pulang|balik|datang|sampai)(?: lagi| nih| ya| dong)*",     # only right after "aku pergi" (17.04 on 18 Nov:
     lambda m: ("arriving", {}) if assist.just_back() else None),                              # "kembali" went back a page in the browser)
    # the usual
    (r"lampu(?:nya)? (?:seperti|kayak|yang) biasa(?:nya)?|(?:nyalakan |hidupkan |atur )?lampu(?:nya)? (?:seperti|kayak) biasa(?:nya)?",
     lambda m: ("as_usual", {"what": "lampu"})),
    (r"(?:musik|lagu)(?:nya)? (?:seperti|kayak) biasa(?:nya)?", lambda m: ("as_usual", {"what": "musik"})),
    (r"(?:seperti|kayak) biasa(?:nya)?(?: saja| aja| dong)?|yang biasa(?:nya)?(?: saja| aja)?", lambda m: ("as_usual", {"what": ""})),
    # what was learned, and stopping it
    (r"(?:jangan|berhenti|stop|nggak usah|tidak usah|gak usah|ga usah) (?:lakukan |melakukan |dilakukan )?(?:itu )?(?:secara )?(?:otomatis|sendiri)(?: lagi)?(?: (semua|semuanya))?|"
     r"jangan (?:tawarkan|tawari|tawarin|tanya|tanyakan) (?:itu )?lagi|matikan (semua )?otomatis(?:nya)?",
     lambda m: ("stop_automatic", {"what": "semua" if (m[1] or m[2]) else ""})),
    (r"(?:apa (?:saja |aja )?)?kebiasaan(?:ku| saya| aku)(?: apa(?: saja| aja)?)?|"
     r"apa (?:saja |aja )?yang (?:sudah )?(?:kamu|digidaw) (?:pelajari|perhatikan|tahu|ketahui) (?:tentang|soal|dari) (?:aku|saya|kebiasaan(?:ku| saya| aku)?)",
     lambda m: ("learned_habits", {})),
    (r"apa (?:saja |aja )?yang (?:kamu |digidaw )?(?:lakukan|kerjakan) (?:secara )?(?:otomatis|sendiri)|"
     r"(?:apa |sebutkan )?kebiasaan (?:harian|sehari hari)(?:ku| saya| aku)?(?: apa(?: saja)?)?", lambda m: ("learned_routines", {})),
    (r"(?:ada |minta |kasih |berikan )?(?:saran|usulan|rekomendasi|ide) rutinitas(?: baru| saya|ku)?|"
     r"rutinitas apa (?:yang )?(?:cocok|bisa)(?: dibuat)?(?: dari kebiasaan(?:ku| saya)?)?|"
     r"(?:buat(?:kan)?|susun(?:kan)?) rutinitas dari kebiasaan(?:ku| saya| aku)",
     lambda m: ("suggest_routine", {})),
]

_WS_NOUN = r"(?:ruang kerja|sesi ruang kerja|sesi kerja|sesi workspace|sesi|layout workspace|snapshot workspace|snapshot ruang kerja|profil workspace|setup workspace)"
_WS_OPEN_VERB = r"(?:buka|pulihkan|muat|nyalakan|nyalain|hidupkan|hidupin|aktifkan|aktifin|jalankan|jalanin|eksekusi|run|mulai|pindah ke|pakai)"

WORKSPACE_SESSIONS = [
    (rf"(?:kembalikan|balikin|pulihkan|balik ke|kembali ke) (?:{_WS_NOUN}|ruang(?:an)?)(?: yang)? (?:sebelumnya|tadi)",
     lambda m: ("restore_workspace_session", {"name": "sebelumnya"})),
    (rf"(?:daftar|list|lihat|tampilkan|apa saja|apa aja|cek) {_WS_NOUN}(?: yang)?(?: tersimpan| ada| saya|ku)?|"
     rf"{_WS_NOUN} apa(?: saja| aja)?(?: yang)?(?: tersimpan| ada)?|"
     r"ruang kerja(?: saya|ku)?",
     lambda m: ("list_workspace_sessions", {})),
    # Half-commands (no name spoken yet) must come BEFORE the with-name patterns so "jalankan sesi kerja" doesn't capture "kerja" as name
    (rf"{_WS_OPEN_VERB} {_WS_NOUN}(?: ini| sekarang| yang tersimpan| saya|ku)?",
     lambda m: ("restore_workspace_session", {"name": "", "replace": False})),
    (rf"(?:simpan|simpen|save|rekam|buat snapshot) (?:{_WS_NOUN}|ruang(?:an)?|workspace)(?: ini| sekarang)?(?: (?:sebagai|dengan nama|jadi|namanya|untuk|buat))?",
     lambda m: ("save_workspace_session", {"name": ""})),
    (rf"(?:hapus|buang|delete|bersihkan|kosongkan) (?:semua|seluruh) (?:{_WS_NOUN}|ruang kerja)(?: yang tersimpan| tersimpan| saya|ku)?|"
     rf"(?:kosongkan|bersihkan) (?:{_WS_NOUN}|daftar ruang kerja)(?: saya|ku)?",
     lambda m: ("delete_workspace_session", {"name": "semua"})),
    (rf"(?:hapus|buang|delete) {_WS_NOUN}(?: saya|ku)?",
     lambda m: ("delete_workspace_session", {"name": ""})),
    (rf"(?:apa )?isi {_WS_NOUN} (.{{1,40}}?)(?: apa(?: saja| aja)?)?|"
     rf"(?:detail|rincian|cek) {_WS_NOUN} (.{{1,40}})",
     lambda m: ("describe_workspace_session", {"name": (m[1] or m[2]).strip()})),
    (rf"(?:hapus|buang|delete) {_WS_NOUN} (.{{1,40}})",
     lambda m: ("delete_workspace_session", {"name": m[1].strip()})),
    (rf"(?:simpan|simpen|save|rekam|buat snapshot) (?:{_WS_NOUN}|ruang(?:an)?|workspace)(?: ini| sekarang)?(?: (?:sebagai|dengan nama|jadi|namanya|untuk|buat))? (.{{1,40}})",
     lambda m: ("save_workspace_session", {"name": m[1].strip()})),
    (rf"(?:ganti|tukar|bersihkan (?:dan|lalu) buka) {_WS_NOUN}(?: ke| jadi)? (.{{1,40}})",
     lambda m: ("restore_workspace_session", {"name": m[1].strip(), "replace": True})),
    (rf"{_WS_OPEN_VERB} {_WS_NOUN}(?: bernama| namanya)? (.{{1,40}})",
     lambda m: ("restore_workspace_session", {"name": m[1].strip(), "replace": False})),
    (rf"(?:{_WS_NOUN}) (.{{1,40}})",
     lambda m: ("restore_workspace_session", {"name": m[1].strip(), "replace": False})
     if workspace_sessions.is_saved_session(m[1]) else None),
    (r"(?:jalankan|jalanin|pulihkan|nyalakan|nyalain|hidupkan|hidupin|aktifkan|aktifin) (.{1,40})",
     lambda m: ("restore_workspace_session", {"name": m[1].strip(), "replace": False})
     if workspace_sessions.is_saved_session(m[1]) and not pc_control.is_my_script(m[1]) else None),
]

DOMAIN_GROUPS = [
    ("site_search", SITE_SEARCH),
    ("assistant", ASSISTANT),
    ("workspace_sessions", WORKSPACE_SESSIONS),
    ("understand", UNDERSTAND),
    ("projects", PROJECTS),
    ("security", SECURITY),
    ("screen", SCREEN),
    ("day", DAY),
    ("lamps", LAMPS),
    ("everyday", EVERYDAY),
    ("messages", MESSAGES),
    ("weather", WEATHER),
    ("sound", SOUND),
    ("control", CONTROL),
    ("memory", MEMORY),
    ("system", SYSTEM),
    ("windows", WINDOWS),
]
ORDER = [group for _name, group in DOMAIN_GROUPS]
FAST_ROUTES = [(re.compile(p), h) for group in ORDER for p, h in group]

import intent_router as _intent_router  # noqa: E402


def match_route(cmd: str):
    """Match ``cmd`` against ``FAST_ROUTES`` via the keyword-indexed router."""
    return _intent_router.match_fast_route(cmd, FAST_ROUTES, DOMAIN_GROUPS)


def route_index() -> _intent_router.RouteIndex:
    return _intent_router.get_index(FAST_ROUTES, DOMAIN_GROUPS)
