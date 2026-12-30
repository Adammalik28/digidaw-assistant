"""
Runtime orchestrator.

Every input source (microphone, console, HUD, hotkey) feeds one queue that a single worker
thread processes in order, so DIGIDAW never talks over himself.

Voice flow:
- The microphone listens continuously (see stt.py); phrases arrive here with their timestamps.
- "Digidaw, <command>" in one breath -> the command runs.
- A bare "Digidaw" (people naturally pause after a name) -> a chime, and the NEXT phrase is taken
  as the command, even if it was already being spoken while "Digidaw" was being recognized.
- After DIGIDAW answers there is a short follow-up window where "Digidaw" isn't needed,
  but only while no music is playing (otherwise song lyrics would become commands).
"""
import os
import random
import re
import sys
import difflib
import collections
import time
import queue
import threading

import speech_recognition as sr
from rich.console import Console
from rich.markup import escape

import oscompat

import config
from digidaw import performance, workflow
import diag
import metrics
import storage
import events
import brain
import tts
import name_spotter
import voiceprint
import mind
import assist
import stt
import safety
import media
import notifications
import logfile
import persona
import presence
import aec
import hearing
import routines
import screen_agent
import text_preprocessor

console = Console()
T = config.USER_TITLE

# "Digidaw" plus the ways Google STT tends to mishear it, with an optional greeting in front
WAKE_RE = re.compile(
    r"\b(?:(?:hey|hei|hai|halo|oke|ok|oi|oy|yo)\s+)?"
    r"(?:digi[\s-]?(?:daw|dau|dauw|dao|dow)|dikidaw|digidor|digidaw\w*)\b[,.!?]?",
    re.IGNORECASE,
)
# said during a conversation: "that's all" -> close the listening window
_CLOSER = (r"(?:terima ?kasih|makasih|thanks?(?: you)?|sudah|udah|cukup|itu saja|itu aja|diam|sudah cukup|tidak ada lagi|nggak ada lagi|"
           r"gak ada lagi)")
CLOSING_RE = re.compile(rf"(?:oke |ok |baik )?{_CLOSER}(?:,? {_CLOSER})*(?: ya| dulu| digidaw)*", re.IGNORECASE)     # ("cukup itu saja": two at once)
# while describing a project (brief mode)
BRIEF_DONE_RE = re.compile(r"(?:oke |ok |baik |ya )?(?:selesai|sudah|sudah selesai|sudah itu saja|itu saja|itu aja|cukup|"
                           r"sudah cukup|mulai|mulai sekarang|mulai buat|mulai bikin|buat sekarang|bikin sekarang|gas|"
                           r"lanjut|lanjut saja|lanjut aja|langsung saja|langsung aja|terserah|terserah kamu|terserah kau|"
                           r"terserah (?:digidaw|anda)|bebas|bebas saja|lewati|skip)"
                           r"(?: ya| digidaw| dong)?", re.IGNORECASE)
# "buat project" alone carries no information about the project itself
BRIEF_TRIGGER_ONLY_RE = re.compile(r"(?:tolong )?(?:buat|bikin|buatkan|bikinkan)(?:kan)?(?: saya| aku)?(?: sebuah| satu)?"
                                   r"(?: project| proyek| aplikasi| app| website| web| situs| game| program)?(?: baru)?",
                                   re.IGNORECASE)
BRIEF_FIRST_WAIT_SECONDS = 30   # time to start describing after Digidaw asks
BRIEF_CANCEL_RE = re.compile(r"(?:batal|batalkan|tidak jadi|gak jadi|nggak jadi|ga jadi)(?: saja| aja| deh)?"
                             r"(?: digidaw)?", re.IGNORECASE)
# a command verb said on its own: Digidaw asks what, and the answer completes the command
_WS_WORD = r"(?:workspace|work space|workspes|wordpress|word press|words? ?ps|works? ?ps|world ?ps|wars? ?ps|wors? ?ps|ruang kerja|space|spes)"
BARE_VERB_RE = re.compile(rf"(lebih|agak|buka|bukain|bukakan|buka aplikasi|tutup aplikasi|tutup|tutupin|pindah ke|beralih ke|fokus ke|putar|putarkan|setel|mainkan|"
                          rf"pindah ke {_WS_WORD}|(?:pindahkan|pindahin|tindakan|tindakkan|indahkan|bindahkan|pindakan|pendakan|mindahkan) .{{2,30}}? ke {_WS_WORD}|"
                          r"klik tombol|klik ikon|klik menu|klik link|"
                          r"cari|carikan|telusuri|cari di (?:kolom )?pencarian(?: youtube| google)?|matikan|nyalakan|hidupkan|kecilkan|besarkan|hapus|ketik|tulis|catat)", re.IGNORECASE)
BARE_QUESTIONS = {
    "buka": ["Buka apa", "Mau buka apa", "Aplikasi atau situs apa yang dibuka"],
    "bukain": ["Bukain apa", "Mau buka apa"],
    "bukakan": ["Bukakan apa", "Mau buka apa"],
    "tutup": ["Tutup apa", "Mau tutup yang mana"],
    "tutupin": ["Tutup yang mana"],
    "pindah ke": ["Pindah ke mana", "Mau pindah ke mana"],
    "beralih ke": ["Beralih ke mana", "Mau pindah ke jendela mana"],
    "fokus ke": ["Fokus ke mana", "Jendela mana yang mau difokuskan"],
    "putar": ["Putar lagu apa", "Mau putar apa", "Lagu apa yang disetel"],
    "putarkan": ["Putar lagu apa", "Mau diputarkan lagu apa"],
    "setel": ["Setel lagu apa", "Mau setel apa"],
    "mainkan": ["Mainkan lagu apa", "Mau putar apa"],
    "cari": ["Cari apa", "Mau cari apa", "Topiknya apa"],
    "carikan": ["Cari apa", "Mau dicarikan apa"],
    "telusuri": ["Telusuri apa", "Mau telusuri tentang apa"],
    "ketik": ["Ketik apa", "Teks apa yang mau diketik"],
    "tulis": ["Tulis apa", "Mau tulis apa"],
    "catat": ["Catat apa", "Mau dicatat apa"],
    "klik tombol": ["Klik tombol apa", "Tombol mana yang mau diklik"],
    "klik ikon": ["Klik ikon apa", "Ikon mana yang mau diklik"],
    "klik menu": ["Klik menu apa", "Menu mana yang mau diklik"],
    "klik link": ["Klik link apa", "Link mana yang mau diklik"],
}
# pausing Digidaw itself ("stop listening") vs. waking it up again
_DURATION = r"(?: (?:selama |untuk )?(\d+|satu|dua|tiga|lima|sepuluh|lima belas|tiga puluh|setengah) (menit|jam))?"
MESSAGES_SUMMARY_RE = re.compile(r"\b\d+ pesan baru\b|\bada pesan \w+ dari\b|\bpanggilan (?:video )?masuk\b", re.IGNORECASE)
ROUTINE_TIMEOUT_SECONDS = 180        # a routine's whole run (apps of several workspaces waited for) before it is called stuck
SILENT_MODE_HEAD_RE = re.compile(r"mode (?:senyap|privasi|diam|jeda|sinyal|senja)\b", re.IGNORECASE)     # ("mode sinyal": heard for "mode senyap", 18 Nov; "mode senja", 19 Nov)
PAUSE_RE = re.compile(r"(?:tolong )?(?:(?:berhenti|stop|jangan) (?:mendengar(?:kan)?|dengar(?:kan)?|nguping|dengerin)"
                      r"(?: dulu| sebentar| saya| kami)?|istirahat(?: dulu)?|(?:(?:aktifkan|nyalakan|masuk(?: ke)?) )?mode (?:senyap|privasi|diam|jeda|hening|se|se[- ]?nya|senya|dia|sinyal|senyam|senyab|seniap|senja)|diam dulu|"
                      r"(?:matikan|nonaktifkan) (?:mic|mik|mikrofon|pendengaran(?:nya)?)|(?:pause|jeda) (?:digidaw|pendengaran|mic|mikrofon)|"
                      r"tidur(?: dulu)?)" + _DURATION, re.IGNORECASE)
RESUME_RE = re.compile(r"(?:tolong )?(?:mode (?:on|aktif)|(?:di ?|jadi |mulai )?aktif(?:kan)?|bangun|dengar(?:kan)? lagi|dengerin lagi|mulai dengar(?:kan)?(?: lagi)?|"
                       r"lanjut(?:kan)? dengar(?:kan)?|resume|nyalakan (?:mic|mik|mikrofon|pendengaran)|on|hidup(?:kan| lagi)?|"
                       r"aktif(?:kan)? (?:lagi|kembali)|selesai istirahat)(?: lagi| kembali| dong| ya| sekarang| tuan)*", re.IGNORECASE)
BOOT_WAKE_RE = re.compile(
    r"(?:tolong |coba )?(?:mode (?:on|aktif)|(?:di ?|jadi |mulai )?aktif(?:kan)?|hidup(?:kan)?)(?: lagi| kembali| dong| ya| sekarang| tuan)*",
    re.IGNORECASE,
)
_WORD_NUMBERS = {"satu": 1, "dua": 2, "tiga": 3, "lima": 5, "sepuluh": 10, "lima belas": 15, "tiga puluh": 30}
# music control that works without "Digidaw" while something plays (Google writes "pause" as "paus")
MEDIA_PAUSE_RE = re.compile(r"(?:pause|paus|pos|jeda|stop|setop|stop musik|stop lagu|pause (?:musik|lagu|video)|"
                            r"paus (?:musik|lagu|video)|jeda (?:musik|lagu|video)|hentikan musik|matikan musik)", re.IGNORECASE)
MEDIA_NEXT_RE = re.compile(r"(?:next|skip|lagu selanjutnya|lagu berikutnya|next lagu|ganti lagu)", re.IGNORECASE)
MEDIA_PLAY_RE = re.compile(r"(?:play|lanjutkan musik|lanjutkan lagu|putar lagi|play lagi|lanjut musik)", re.IGNORECASE)
# after a doubtful wake (an alias like "digital" instead of "Digidaw") the phrase must look like a command
COMMAND_START_RE = re.compile(
    r"^(?:tolong |coba |bisa |bisakah |dong |langsung ){0,2}(?:buka|tutup|putar|putarkan|mainkan|setel|cari|carikan|search|atur|set|naikkan|"
    r"turunkan|kecilkan|besarkan|keraskan|pelankan|matikan|nyalakan|hidupkan|hentikan|stop|pause|jeda|lanjut|lanjutkan|next|skip|"
    r"ingatkan|catat|tulis|ketik|ketikkan|ambil|screenshot|kunci|ringkas|rangkum|simpan|salin|tempel|tempelkan|potong|pilih|klik|"
    r"scan|cek|periksa|analisis|kembalikan|tambah|tambahkan|hapus|hapuskan|buang|kosongkan|bersihkan|jadwalkan|"
    r"sambungkan|sambungin|hubungkan|konekin|connect|putuskan|jalankan|jalanin|"
    r"ubah|perbaiki|buat|bikin|pindah|beralih|minimize|maximize|tampilkan|lihat|baca|bacakan|terjemahkan|hitung|jelaskan|"
    r"berapa|apa|apakah|siapa|kapan|dimana|di mana|bagaimana|gimana|kenapa|mengapa|jam|tanggal|hari|cuaca|berita|volume|mute|"
    r"unmute|batalkan|status|restart|shutdown|sleep|scroll|gulir|kembali|refresh|muat|ya|tidak|enggak|nggak|oke|ok|terima kasih|"
    r"makasih|istirahat|aktif|bangun|diam|what|who|how|when|open|close|play|"
    r"ganti|gantikan|kirim|kirimkan|kirimin|balas|balaskan|balasin|bales|jawab|jawabin|bilang|bilangin|sampaikan|"
    r"kabari|kabarin|redupkan|terangkan|redupin|terangin|nyalain|matiin|hidupin|idupin|putarin|puterin|mainin|rekap)\b",
    re.IGNORECASE)
# after "digital" / "Didi" said on its own (then the chime), the next phrase is almost surely for Digidaw: requests and
# questions count too ("ada pesan masuk?", "lampu mode santai", "mau dengar musik"), not just a verb
ARMED_COMMAND_RE = re.compile(
    COMMAND_START_RE.pattern + r"|^(?:tolong |coba |bisa |dong )?(?:ada|mau|minta|pengen|ingin|saya|aku|gue|kamu|lampu|"
    r"mode|suasana|pesan|chat|notifikasi|notif|musik|lagu|video|youtube|agenda|jadwal|acara|rangkuman|alarm|timer|"
    r"pengingat|layar|wifi|bluetooth|baterai|suhu|matahari|kasih|beri|berikan|info|lanjut|sekarang|besok|nanti|kuliah|kelas|"
    r"buatkan|bikinin|ceritakan|ceritain|tingkatkan|turunkan|naikkan|situs|halaman|reboot|"
    r"halo+|hallo+|hai+|selamat|bantu(?:in)?|ajar(?:i|in|kan)|ngobrol|diskusi|"
    r"(?:menurut(?:mu| kamu| anda)?|saran(?:kan)?|rekomendasi(?:kan)?|enaknya|mending|kalau|lagi)\s+\w+)\b",
    re.IGNORECASE)
# "ubah lampu kamera" ("kamar merah" misheard), "ganti lampu": the lamp, but not what it should become — Digidaw asks
LAMP_BARE_RE = re.compile(r"(?:(?:tolong|coba) )?(?:\w+ )?(?:warna )?lampu(?:nya)?(?: \w+)?")
KB_LAMP_BARE_RE = re.compile(
    r"(?:(?:tolong|coba) )?(?:(?:ubah|ganti|atur|set|setel|warna|efek|mode) )?"
    r"(?:(?:lampu|rgb|cahaya|backlight) (?:rgb )?(?:keyboard|papan ketik)(?:nya)?(?: laptop)?|"
    r"(?:rgb|lampu rgb|backlight) (?:keyboard|papan ketik)(?:nya)?(?: laptop)?)",
    re.IGNORECASE,
)
KB_LAMP_MENU_RE = re.compile(
    r"(?:(?:buka|tampilkan) )?(?:menu|pengaturan|setting|panel)(?: (?:lampu )?keyboard(?:nya)?)?",
    re.IGNORECASE,
)
BARE_PERCENT_RE = re.compile(r"^[+\-]?\s*(\d{1,3})\s*(?:%|persen)$", re.IGNORECASE)
_PERCENT_TARGET_PATTERNS = (
    (re.compile(r"^(?:(?:untuk |ke )?(?:kipas|fan|angin)(?: laptop|nya)?)$", re.IGNORECASE), "kipas"),
    (re.compile(r"^(?:(?:untuk |ke )?(?:kecerahan |terang )?(?:layar|monitor|screen|kecerahan|brightness)(?: laptop|nya)?)$", re.IGNORECASE), "kecerahan layar"),
    (re.compile(r"^(?:(?:untuk |ke )?(?:volume|suara|audio)(?: laptop| sistem|nya)?)$", re.IGNORECASE), "volume"),
    (re.compile(r"^(?:(?:untuk |ke )?(?:kecerahan )?(?:lampu |rgb |backlight )?(?:keyboard|papan ketik)(?:nya)?)$", re.IGNORECASE), "kecerahan lampu keyboard"),
    (re.compile(r"^(?:(?:untuk |ke )?(?:kecerahan )?lampu(?: kamar| ruangan|nya)?)$", re.IGNORECASE), "lampu"),
)
# "layarnya" alone (not right after "terlalu terang", when it means the other one): the local brain switched the screen off (20 Nov, every command tried)
SCREEN_BARE_RE = re.compile(r"(?:(?:tolong|coba) )?(?:layar|layarnya|monitor|monitornya)(?: (?:laptop|laptopnya|ini|itu))?")
SCREEN_VERB_FIRST_RE = re.compile(r"(?:matikan|nyalakan|hidupkan|redupkan|terangkan|redupin|terangin|gelapkan|turunkan|naikkan|kecilkan|besarkan)\b")
# what answers "Layarnya mau diapakan?" (anything else is a new sentence: "selamat malam" became "layar selamat malam", 20 Nov)
SCREEN_ANSWER_RE = re.compile(r"(?:(?:lebih|agak|sedikit|dikit) )?(?:terang|terangin|terangkan|redup|redupin|redupkan|gelap|gelapkan)(?: (?:lagi|dikit|sedikit))?|"
                              r"(?:di)?matikan|mati|matiin|off|padamkan|(?:di)?nyalakan|hidupkan|on|\d{1,3}(?: ?persen|%)?")
LAMP_VERB_FIRST_RE = re.compile(r"(?:matikan|padamkan|matiin|nyalakan|hidupkan|nyalain|hidupin|redupkan|terangkan|"
                                r"redupin|terangin)\b")
DICTATION_STOP = ("selesai dikte", "stop dikte", "berhenti dikte", "akhiri dikte",
                  "selesai mendikte", "stop dictation", "matikan dikte")


FILLERS = list(tts.WAIT_WORDS)      # (short: they are cut off the moment the answer is there; kept in the voice cache, so they are in Ardi's voice)
# the answers to Digidaw's own questions after proactive news ("Mau saya bacakan?")
SHORT_REPLY_RE = re.compile(r"(?:ya|iya|iyah|yap|yes|boleh|oke|ok|silakan|silahkan|baik|sip|tidak|nggak|gak|enggak|"
                            r"jangan|no|nanti|nanti saja|nanti aja|sudah|udah|cukup|stop|bacakan|bacain|baca|"
                            r"rangkum|rangkumkan|ringkas|ringkaskan|intinya|poin pentingnya|kesimpulannya|"
                            r"apa isinya|isinya apa|terima kasih|makasih)(?: (?:dong|saja|aja|deh|ya|dulu|bacakan|"
                            r"baca|tuan|digidaw|pesannya|semuanya|semua))*")
# said while Digidaw is talking (barge-in, aec.py): stop talking, nothing else
BARGE_STOP_RE = re.compile(
    r"(?:(?:oke|ok|okay|ya|iya|eh|ah|oh|hei|hey|udah|sudah|tolong|coba) )?"
    r"(?:stop|setop|stoplah|berhenti|berhentilah|diam|diamlah|cukup|cukuplah|sudah|sudahlah|"
    r"udah|udahlah|udahan|hentikan|sudah cukup|udah cukup|cukup sudah|udah stop|sudah stop|"
    r"stop dulu|diam dulu|cukup dulu|berhenti dulu|shut up|stop bicara|berhenti bicara|"
    r"cukup bicara|jangan lanjut|skip|lewati)"
    r"(?: (?:dulu|digidaw|tuan|ya|yah|aja|saja|deh|dong|lah|makasih|terima kasih|itu|sekian)){0,2}"
)
HUSH_REPEAT_SECONDS = 4
ACK_RE = re.compile(r"(?:oke|ok|okay|okey|sip|siap|mantap|baiklah|baik|bagus|hmm+|hm|oh|ohh|oh gitu|oh begitu|gitu ya|nice)(?: (?:deh|dong|ya|tuan|digidaw|sip|lah))*", re.IGNORECASE)
LAMP_ASPECTS = ((re.compile(r"(?:ke)?(?:terang(?:an)?|cerah(?:an)?)(?:nya)?(?: (?:dan )?redup(?:nya)?)?|redup(?:nya)?|terang redup(?:nya)?"), "Kecerahannya berapa persen"),
                (re.compile(r"warna(?:nya)?"), "Warna apa"),
                (re.compile(r"suasana(?:nya)?|nuansa(?:nya)?"), "Suasana apa: baca, santai, film, tidur, atau pesta"))
LAMP_COLOUR_ONLY_RE = re.compile(r"(?:(?:ganti|ubah|atur|setel|pilih) )?warna(?:nya)?(?: (?:lampu|lampunya))?")
BARE_ANSWER_RE = re.compile(r"(?:tidak|nggak|enggak|ngga|gak|ga|iya|ya|yap|yoi|betul|benar|boleh)(?: (?:deh|dong|ya|tuan|digidaw|lah|sih|juga))*", re.IGNORECASE)
# Pure spontaneous exclamations in an unaddressed follow-up window ("Oh my God", "ya ampun", "astaga"): self-talk / reacting to a screen, not asking Digidaw
EXCLAMATION_RE = re.compile(
    r"(?:oh my god|omg|my god|what the hell|wtf|ya ampun|ya allah|astaga|astagfirullah|astaghfirullah|"
    r"subhanallah|masyaallah|alhamdulillah|anjir|anjay|anjrit|buset|waduh|aduh|alamak)"
    r"(?: (?:sih|dah|deh|banget|bgt|nih|tuh|ya|dong|lah|bro|bang|cuy))*",
    re.IGNORECASE,
)
THANKS_RE = re.compile(r"terima ?kasih|makasih|thanks?", re.IGNORECASE)
TEXT_ACK_RE = re.compile(r"(?:oke|ok|okay|okey|oce|sip|siap|mantap|baiklah|baik|bagus|nice)(?: (?:deh|dong|ya|tuan|digidaw|sip|lah))*", re.IGNORECASE)
# An exclamation alone ("ya Allah", "astaga", "aduh"): no command, and "Maaf, kurang paham" is no answer to it (16 and 18 Nov). Heard without the
# name it gets nothing; called by name, a short "ada apa?", and right after something Digidaw did, whether that went wrong.
EXCLAIM_RE = re.compile(r"(?:ya ?allah|allah|astaga(?:firullah)?|astag(?:h)?firullah|masya ?allah|subhanallah|alhamdulillah|aduh+|waduh|duh|"
                        r"hadeh|haduh|yaelah|ya ampun|anjir|anjay|buset|wah+|wow|ya tuhan)(?: (?:ya|deh|dong|sih|nih|lah|gusti|ya allah))*",
                        re.IGNORECASE)
UNDERSTOOD_SHARE = 0.7       # how often a command that works right after "kurang jelas" begins with "Nah, sekarang jelas."
TALK_STARTS = {"ya", "iya", "yah", "nggak", "gak", "ga", "enggak", "ngga", "tidak", "oke", "ok", "aduh", "anjir", "anjay", "astaga", "wah", "eh", "lah", "kok",
               "allah", "astagfirullah", "subhanallah", "alhamdulillah", "masyaallah"}
ASKING_STARTS = {"gimana", "bagaimana", "kenapa", "mengapa", "apa", "siapa", "kapan", "mana", "dimana"}
UNCLEAR_AGAIN_SECONDS = 45
QUESTION_OPEN_SECONDS = 25       # how long "Buka apa?" / "Warna apa?" waits for its answer (the same as where the answer is joined to it)
UNCLEAR_REPLY_RE = re.compile(r"^(?:maaf|hmm|waduh)\b.{0,60}(?:kurang jelas|maksudnya apa|kurang paham|tidak paham|kepotong|belum jelas|"
                              r"kurang tertangkap|belum tertangkap|salah dengar|bisa diulang|belum (?:aku |saya )?(?:menangkap|mengerti|paham))", re.IGNORECASE)
OFFER_DECLINED_RE = re.compile(r"(?:tidak|nggak|enggak|ngga|gak|ga|jangan|nanti|skip|lewati)"
                               r"(?: (?:usah|perlu|dulu|saja|aja|deh|nanti|sekarang|ya|dibacakan|dibaca|tuan))*")
OFFER_SUMMARY_RE = re.compile(
    r"(?:tolong |coba )?(?:rangkum(?:kan)?|ringkas(?:kan)?|intinya|inti(?:nya)? (?:saja|aja)|poin pentingnya|kesimpulannya)"
    r"(?: (?:saja|aja|dong|pesannya|semuanya|semua|ya|tuan))*",
    re.IGNORECASE,
)
STOP_WORDS = ("stop", "cukup", "berhenti", "diam", "sudah", "udah", "hentikan")
_STOP_MISHEARD = frozenset({"top", "stob", "staf", "stap", "stok", "stak", "setop", "istop", "estop",
                            "cukur", "cuku", "sukup", "jukup", "cakup", "chukup"})
COMMAND_OUTPUT_RE = re.compile(r"^(Perintah (?:berhasil|gagal[^.]*))\. Output: (.*)$", re.DOTALL)
OUTPUT_READ_OUT_MOST = 200


def _for_speech(reply: str) -> str:
    """A command's long output is for reading, not for hearing: a table of ports took 20 s until Esc ended it (6 Nov 15:26).
    All of it stays on the screen."""
    if config.NATURAL_TURN and "\n" in reply and not COMMAND_OUTPUT_RE.match(reply):
        reply = re.sub(r"(?<=[\w)])\n(?=\s*(?:[-•]|\d+[.)]))", ". ", reply)
    output = COMMAND_OUTPUT_RE.match(reply)
    if not output or len(output[2]) <= OUTPUT_READ_OUT_MOST:
        return reply
    return f"{output[1]}. Hasilnya {output[2].count(chr(10)) + 1} baris, lengkapnya ada di HUD."


def _sounds_like_stop(plain: str) -> bool:
    """One word, nearly a stop word: over a voice Google writes "cukur", "stok", or "top" (clipped s-)."""
    if " " in plain:
        return False
    if plain in _STOP_MISHEARD:
        return True
    return len(plain) >= 4 and any(difflib.SequenceMatcher(None, plain, word).ratio() >= 0.75 for word in STOP_WORDS)


def _stop_core_words(plain: str) -> str:
    return " ".join(w for w in plain.split() if w in STOP_WORDS or _sounds_like_stop(w))


def is_barge_stop(text: str) -> bool:
    """Does `text` purely ask Digidaw to stop speaking ("stop", "cukup", "Digidaw, stop", ...)?"""
    plain = _spoken_plainly(text)
    if not plain:
        return False
    if BARGE_STOP_RE.fullmatch(plain) or _sounds_like_stop(plain):
        return True
    addressed, command, _ = detect_wake(text)
    cmd_plain = _spoken_plainly(command)
    return bool(addressed and cmd_plain and (BARGE_STOP_RE.fullmatch(cmd_plain) or _sounds_like_stop(cmd_plain)))


def _spoken_plainly(text: str) -> str:
    """"Stop, stop!" -> "stop": without punctuation, capitals and a word said twice."""
    words: list[str] = []
    for word in re.sub(r"[^\w\s]", " ", text.lower()).split():
        if not words or words[-1] != word:
            words.append(word)
    return " ".join(words)
def _quiet_hours(hour: int | None = None) -> bool:
    start, end = config.QUIET_WELCOME_HOURS
    hour = time.localtime().tm_hour if hour is None else hour
    return (hour >= start or hour < end) if start > end else start <= hour < end


WELCOME_WITH_MEDIA_SECONDS = 60 * 60  # something played all along: maybe watched, not gone. Only after this long
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"
BRIEFING_AFTER_SECONDS = 3 * 3600    # back after a night away and today's summary not given yet: the summary


def _span(seconds: float) -> str:
    """40 menit / 1 jam 20 menit / 7 jam."""
    hours, minutes = divmod(int(round(seconds / 60)), 60)
    if not hours:
        return f"{max(minutes, 1)} menit"
    return f"{hours} jam" + (f" {minutes} menit" if minutes and hours < 3 else "")


def _since_said(since: float) -> str:
    """"3 jam lalu", "semalam", "kemarin", "2 hari lalu": when something began, as a person says it."""
    import datetime
    then, now = datetime.datetime.fromtimestamp(since), datetime.datetime.now()
    days = (now.date() - then.date()).days
    if days <= 0:
        return f"{max(1, round((now - then).total_seconds() / 3600))} jam lalu"
    if days == 1:
        return "semalam" if then.hour >= 18 else "kemarin"
    return f"{days} hari lalu"


_silent_osd_lock = threading.Lock()
_silent_osd_until = 0.0


def _desktop_osd(text: str, *, color: str = "rgb(50ebff)", ms: int = 1600):
    """Display a lightweight, non-stacking native Hyprland OSD toast."""
    if not text or os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return
    global _silent_osd_until
    try:
        import linux_desktop as ld
        if not ld.hyprland():
            return
        short = re.sub(r"\s+", " ", str(text)).strip()
        if len(short) > 105:
            short = short[:102].rstrip() + "…"
        msg = f"fontsize:14  Digidaw · {short}"
        now = time.monotonic()
        with _silent_osd_lock:
            replace = now < _silent_osd_until
            _silent_osd_until = now + (ms / 1000.0)
        if replace:
            ld.run(["hyprctl", "dismissnotify", "1"])
        ld.run(["hyprctl", "notify", "-1", str(int(ms)), color, msg])
    except Exception:
        pass


def _silent_osd(text: str, *, level: str = "ok", ms: int = 1600):
    """Show a crisp, non-stacking native Hyprland OSD toast while Mode Tanpa Suara is active
    so the user gets immediate visual confirmation (or misheard warning) without any voice or extra RAM."""
    if not text or not getattr(config, "SILENT_EXECUTION_MODE", False):
        return
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return
    global _silent_osd_until
    try:
        import linux_desktop as ld
        if not ld.hyprland():
            return
        prefix, color = {
            "ok": ("✓", "rgb(50ebff)"),
            "warn": ("⚠", "rgb(fbbf24)"),
            "error": ("✖", "rgb(f87171)"),
            "alert": ("🔔", "rgb(a78bfa)"),
        }.get(level, ("✓", "rgb(50ebff)"))
        short = re.sub(r"\s+", " ", str(text)).strip()
        if len(short) > 105:
            short = short[:102].rstrip() + "…"
        msg = f"fontsize:14  Digidaw {prefix} {short}"
        now = time.monotonic()
        with _silent_osd_lock:
            replace = now < _silent_osd_until
            _silent_osd_until = now + (ms / 1000.0)
        if replace:
            ld.run(["hyprctl", "dismissnotify", "1"])
        ld.run(["hyprctl", "notify", "-1", str(int(ms)), color, msg])
    except Exception:
        pass


def chime(up: bool = True):
    """Short two-tone beep: rising = 'I'm listening', falling = 'back to standby'."""
    tones = [(880, 55), (1320, 75)] if up else [(1320, 55), (880, 75)]
    threading.Thread(target=oscompat.beep, args=(tones,), daemon=True).start()


def ack():
    """A short 'tik': the command was heard and is being handled."""
    threading.Thread(target=oscompat.beep, args=([(1568, 40)],), daemon=True).start()


def com_init():
    pass


# Google often writes "Digidaw" as "digital", "digi", "lagi dong"... (config.WAKE_ALIASES). These are
# trusted only at the very start (optionally after a greeting) or the very end of what was said, so
# the same words in the middle of a sentence stay normal words.
_GREETING = r"(?:(?:hey|hei|hai|halo+|hallo+|oke+|ok|oki|oi|oy|yo)\s+)?"
_alias_cache: dict = {}


def _alias_patterns():
    key = tuple(config.WAKE_ALIASES)
    if key not in _alias_cache:
        words = "|".join(re.escape(a.strip()) for a in sorted(key, key=len, reverse=True) if a.strip())
        _alias_cache.clear()
        _alias_cache[key] = (re.compile(rf"^\s*{_GREETING}(?:{words})\b[,.!?]?", re.IGNORECASE),
                             re.compile(rf"[,\s]+(?:{words})[.!?]?\s*$", re.IGNORECASE)) if words else (None, None)
    return _alias_cache[key]


def _alias_first(text: str) -> bool:
    """The call is an alias at the very start ("digital, ada pesan masuk?"): much surer than one at the end
    ("…lagi dong"), which is how plenty of ordinary sentences end."""
    start_re, _ = _alias_patterns()
    return bool(start_re and start_re.match(text))


def split_wake_word(text: str) -> tuple[bool, str]:
    """Return (addressed, command). The command is what follows the last "Digidaw"; if nothing
    follows ("putar musik, Digidaw"), it is what came before."""
    addressed, command, _ = detect_wake(text)
    return addressed, command


# how a call on its own really came out (log, 4-5 Nov), loud and clear: alone (even twice) it is a call, in a sentence these stay words
_HEARD_AS_NAME = r"(?:gigi|biji|hijau|pigi|bigi|7|tujuh) (?:daun|dau|daw|dong|chord|kord)|gigi|biji|bidang|di bidang|dihidang|dido|gadgetaw|bikidau|bikidou|dikidau"
NAME_ALONE_RE = re.compile(rf"{_GREETING}(?:{_HEARD_AS_NAME})(?:[\s,.!?]+(?:{_HEARD_AS_NAME}))*[\s,.!?]*", re.IGNORECASE)


def detect_wake(text: str) -> tuple[bool, str, bool]:
    """(addressed, command, loose). loose = only an alias ("digital", "didi"...) was heard, not "Digidaw"
    itself — then the command has to look like one, so chatter ending in "...lagi dong" isn't obeyed."""
    if NAME_ALONE_RE.fullmatch(text.strip()):
        return True, "", True
    loose = not WAKE_RE.search(text)
    start_re, end_re = _alias_patterns()
    if start_re and (m := start_re.match(text)):
        # Repeated / merged bare aliases ("digital digital", "digital lagi dong") are still just a call, not a command
        rest = text[m.end():].lstrip(" ,.!?")
        while rest and (m2 := start_re.match(rest)):
            rest = rest[m2.end():].lstrip(" ,.!?")
        text = ("Digidaw " + rest) if rest else "Digidaw"
    elif end_re and (m := end_re.search(text)) and m.start() > 0:
        text = text[:m.start()] + " Digidaw"
    elif start_re and start_re.fullmatch(text.strip()):
        text = "Digidaw"
    matches = list(WAKE_RE.finditer(text))
    if not matches:
        return False, text.strip(" ,.!?"), False
    last = matches[-1]
    after = text[last.end():].strip(" ,.!?")
    if start_re and after and start_re.fullmatch(after):
        after = ""
    before = WAKE_RE.sub(" ", text[:last.start()]).strip(" ,.!?")
    return True, re.sub(r"\s+", " ", after or before), loose


# how Google really wrote "Digidaw" (log, Nov 2026)
_NAME_PAIR = r"(?:gigi|biji|hijau|pigi|bigi|digi|7|tujuh) (?:daun|dau|daw|da|dong|chord|kord)"
NAME_PAIR_RE = re.compile(rf"\b{_NAME_PAIR}\b", re.IGNORECASE)
NAME_MISHEARD_RE = re.compile(rf"{_NAME_PAIR}|hijau|biji|gigi|di ?bidang|bidang|dihidang|dicky|dido|ido|dino|dinda|daun", re.IGNORECASE)
# only before a command: "tidak tahu Buka terminal" (10 Nov) was "Digidaw, buka terminal", and opened a terminal in a folder "tidak tahu".
# Alone, "tidak tahu" is an answer, so it isn't a call (sounds_like_call)
NAME_BEFORE_COMMAND_RE = re.compile(r"(?:tidak|gak|nggak|enggak|ga) (?:tahu|digital|digitale|digi)|digitau|digi tahu", re.IGNORECASE)
FREE_WORDS_RE = re.compile(r"\s*(?:tolong |coba )?(?:putar|putarkan|play|setel|mainkan|nonton|tonton|cari|carikan|telusuri|ketik|ketikkan|tulis|catat|"
                           r"ingatkan|kirim|balas|bilang|katakan|ucapkan|ingat|jelaskan)\b", re.IGNORECASE)
NAME_AT_END_RE = re.compile(r"[\s,]+(?:gigi|biji|di ?bidang|bidang|dihidang|dicky|dido|dino)$", re.IGNORECASE)
COLOR_AT_END_RE = re.compile(r"^(?!.*\b(?:lampu|warna)\b)(?:tutup|buka|pindah)\b.*[\s,]+hijau$", re.IGNORECASE)


SAID_AGAIN_RE = re.compile(r"^(\w{3,})\s+(\S.{1,30}?)[\s,]+\1\s+(\S.{1,30})$", re.IGNORECASE)


def after_misheard_name(text: str) -> str:
    """"gigi buka Fire", "pigi chord Digi Buka terminal", "tutup Firefox di bidang", "set timer 20 menit biji daun set timer 20
    menit": the name misheard around a command. Only the command stays; the text unchanged when it doesn't look like that.
    Doesn't make a phrase a call: it's used on a phrase already taken."""
    if FREE_WORDS_RE.match(text):         # what follows these is the user's own words ("putar Hijau Daun", "cari gigi palsu")
        return text
    without = re.sub(r"\s+", " ", NAME_PAIR_RE.sub(" ", text)).strip(" ,.")
    if without:
        text = re.sub(r"^(.{3,40}?)[\s,]+\1$", r"\1", without, flags=re.IGNORECASE)      # said twice, the name in between
    again = SAID_AGAIN_RE.match(text)
    if again and (again[2].lower().startswith(again[3].lower()) or again[3].lower().startswith(again[2].lower())):
        # "buka Firefox buka Fire": said again, one of the two cut short. It opened mediafire.com in Firefox (14 Nov)
        text = f"{again[1]} {max(again[2], again[3], key=len)}"
    if COLOR_AT_END_RE.match(text):
        text = text[:text.lower().rindex("hijau")].rstrip(" ,")
    end = NAME_AT_END_RE.search(text)
    if end and len(text[:end.start()].split()) >= 2 and ARMED_COMMAND_RE.match(text):
        text = text[:end.start()]
    elif end and len(text[:end.start()].split()) == 1 and brain._route(text[:end.start()]):
        text = text[:end.start()]         # "Firefox di bidang"
    before = NAME_BEFORE_COMMAND_RE.match(text)
    if before and ARMED_COMMAND_RE.match(text[before.end():].lstrip(" ,")):
        return text[before.end():].lstrip(" ,")     # ("tidak ..." starts like a command itself)
    if COMMAND_START_RE.match(text):
        return text
    words = text.split()
    for n in range(1, min(4, len(words))):
        rest = " ".join(words[n:])
        if ARMED_COMMAND_RE.match(rest):
            import stt
            before = " ".join(words[:n])
            return rest if NAME_MISHEARD_RE.fullmatch(before) or stt.sounds_like_name(before) else text
    return text


def sounds_like_call(text: str) -> bool:
    """A short phrase that is most likely "Digidaw" misheard ("Dido", "gigi", "digido") while Digidaw is
    already waiting for a command: the user is calling again, it isn't the command. Real short commands
    ("diam", "lanjut", "stop") start like a command and are never caught by this."""
    text = text.strip(" .,!?")
    if NAME_MISHEARD_RE.fullmatch(text):
        return True
    if not 1 <= len(text.split()) <= 2 or COMMAND_START_RE.match(text):
        return False
    key = re.sub(r"[^a-z]", "", text.lower())
    # 0.5 caught ordinary Indonesian words ("dingin" 0.62, "dikit" 0.50, "ingat" 0.50, "dibawa" 0.62); 0.66 keeps
    # real mishearings ("digidau" 0.86, "digido" 0.77, "bikidaw" 0.71, "digital" 0.71) without false chimes.
    return len(key) >= 4 and difflib.SequenceMatcher(None, key, "digidaw").ratio() >= 0.66


ECHO_SECONDS = 8                 # after Digidaw said something (+ the time it takes to say it): its words heard
ECHO_SHARE = 0.8                 # back are its own voice, when this share of the phrase is one run of its words


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def own_echo(text: str, now: float | None = None) -> bool:
    """Is this phrase Digidaw's own answer coming back into the microphone: through the speakers, or from the phone
    reading the same answer aloud a moment later ("Oke lanjut lagi" right after it said "Oke, lanjut lagi.")? Only a
    long run of its exact words counts, so "lampu merah" after "Lampu sekarang merah" is still the user."""
    heard = _words(text)
    if len(heard) < 3:
        return False
    now = time.time() if now is None else now
    for event in reversed(list(events.history)):
        if event.get("type") not in ("digidaw", "alert"):
            continue
        said = _words(event.get("text", ""))
        if now - event.get("ts", 0) > ECHO_SECONDS + len(" ".join(said)) / 12:
            break
        if not said or len(heard) > len(said) + 2:
            continue
        run = difflib.SequenceMatcher(None, heard, said, autojunk=False).find_longest_match(0, len(heard), 0, len(said))
        if run.size >= ECHO_SHARE * len(heard):
            return True
    return False


def wake_echo(text: str) -> bool:
    """"Digidaw, digidaw, digidaw, …" and nothing else: the recogniser hearing the name in music or noise
    (it is told to expect it), not someone calling."""
    return len(WAKE_RE.findall(text)) >= 3 and not WAKE_RE.sub(" ", text).strip(" ,.!?")


def stray_before_call(text: str, command: str) -> bool:
    """"book Digidaw", "Jungan. Digidaw": nothing after the name and a word or two before it that isn't a
    command — the tail of other talk (or noise) before the call, not "putar musik, Digidaw"."""
    matches = list(WAKE_RE.finditer(text))
    return bool(matches) and not text[matches[-1].end():].strip(" ,.!?") \
        and len(command.split()) <= 2 and not COMMAND_START_RE.match(command)


def classify_call(text: str, armed: str = "") -> tuple[str, str]:
    """For a device that listens by itself (the phone's hands-free mode): what to do with one phrase.
    armed: "" = waiting for "Digidaw", "1" = it was just called, "loose" = called by an alias ("digital"),
    so the phrase has to look like a command, "followup" = right after an answer (no "Digidaw" needed, but a
    lone word that isn't a command is a scrap of other talk). Returns ("ignore" | "arm" | "command", command)."""
    text = text.strip()
    if not text or wake_echo(text):
        return "ignore", ""
    addressed, command, loose = detect_wake(text)
    if addressed and loose and command and not COMMAND_START_RE.match(command):
        addressed = False              # "…lagi dong" at the end of someone's sentence
    if addressed and not loose and command and stray_before_call(text, command):
        command = ""
    if addressed and not command:
        return ("ignore", "") if loose and len(text.split()) > 3 else ("arm", "loose" if loose else "")
    if addressed:
        return "command", command
    if armed:
        if sounds_like_call(text):
            return "arm", ""
        if armed == "loose" and not COMMAND_START_RE.match(text):
            return "ignore", ""
        if armed == "followup" and len(text.strip(" ,.!?").split()) < 2 and not COMMAND_START_RE.match(text.strip()):
            return "ignore", ""
        return "command", text.strip(" ,.!?")
    return "ignore", ""


def _device(source: str) -> str:
    return "hp" if source.startswith("hp") else "pc"


BRIEFING_STATE = config.LOG_DIR / "startup_state.json"
_REAL_BRIEFING_STATE = BRIEFING_STATE


PAUSE_STATE = config.LOG_DIR / "pause_state.json"
_REAL_PAUSE_STATE = PAUSE_STATE


def _this_boot() -> str:
    try:
        with open(BOOT_ID_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _keep_pause(until: float, boot_dormant: bool = False):
    """Remember "paused until" for this boot (0 = not paused). Not while the tests run: they pause and resume a made-up Digidaw."""
    if PAUSE_STATE == _REAL_PAUSE_STATE and os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return
    try:
        if not until:
            PAUSE_STATE.unlink(missing_ok=True)
            return
        payload = {"boot": _this_boot(), "until": "inf" if until == float("inf") else until}
        if boot_dormant:
            payload["boot_dormant"] = True
        storage.save_json(PAUSE_STATE, payload, mode=storage.PRIVATE)
    except Exception as e:
        diag.warn_once("core.keep_pause", "mode senyap tidak bisa diingat", e)


def _kept_pause_info() -> tuple[float, bool]:
    try:
        data = storage.load_json(PAUSE_STATE, {}) or {}
    except Exception:
        return 0.0, False
    if not data or not data.get("boot") or data.get("boot") != _this_boot():
        return 0.0, False
    until = float("inf") if data.get("until") == "inf" else float(data.get("until") or 0)
    return until, bool(data.get("boot_dormant"))


def _kept_pause() -> float:
    """The pause kept from before a restart on this boot; 0 when none (a pause doesn't outlive switching the laptop off)."""
    return _kept_pause_info()[0]


def _first_start_since_boot() -> bool:
    """True once per time the laptop is switched on: restarting Digidaw, or a crash, isn't the laptop coming on."""
    import json
    try:
        with open(BOOT_ID_FILE, encoding="utf-8") as f:
            boot = f.read().strip()
    except OSError:
        return False
    try:
        data = json.loads(BRIEFING_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if data.get("last_boot") == boot:
        return False
    data["last_boot"] = boot
    try:
        storage.save_json(BRIEFING_STATE, data, mode=storage.PRIVATE)
    except OSError:
        return False                     # (not remembered: it would greet again at every restart)
    return True


def _briefing_due() -> bool:
    import datetime
    import json
    try:
        last = json.loads(BRIEFING_STATE.read_text(encoding="utf-8")).get("last_morning")
    except (OSError, ValueError):
        last = None
    return last != datetime.date.today().isoformat() and datetime.datetime.now().hour >= 4


def _todays_report(greet: bool = True) -> str:
    """The words of today's report, if it hasn't been told yet; from now on it counts as told (also when interrupted: "cukup" means enough)."""
    import ai_skills
    if not _briefing_due():
        return ""
    said = ai_skills.morning_briefing(greet=greet)
    _briefing_done()
    return said


def _briefing_done():
    if BRIEFING_STATE == _REAL_BRIEFING_STATE and os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return
    import datetime
    import json
    try:
        data = json.loads(BRIEFING_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data["last_morning"] = datetime.date.today().isoformat()
    try:
        storage.save_json(BRIEFING_STATE, data, mode=storage.PRIVATE)
    except OSError:
        pass


LAMP_ANSWERS = {"nyala", "nyalakan", "hidup", "hidupkan", "mati", "matikan", "terang", "terangkan", "redup", "redupkan", "gelap"}
_active_core = None


def _woke_from_sleep(said: str) -> bool:
    """After "saya ingin tidur": "bangun", "saya bangun", "tidak jadi tidur", "aktif", or groggy phonetic variants mean the user is up."""
    import sleep_assistant
    said = said.strip(" .,!?")
    return sleep_assistant.asleep() and bool(
        sleep_assistant.WOKE_RE.fullmatch(said) or RESUME_RE.fullmatch(said) or sleep_assistant.sounds_like_woke(said)
    )


def _note_sleeper_command():
    import sleep_assistant
    sleep_assistant.commanded()


def _other_one_wanted() -> bool:
    try:
        import assist
        return assist.wants_other_one()
    except Exception:
        return False


def _sleeping() -> bool:
    import sleep_assistant
    return sleep_assistant.asleep()


def _bedside(said: str) -> bool:
    import sleep_assistant
    return sleep_assistant.bedside(said)


def _bedside_music(said: str):
    import sleep_assistant
    sleep_assistant.bedside_music(said)


def get_active():
    return _active_core


class DigidawCore:
    def __init__(self, voice_enabled: bool):
        global _active_core
        _active_core = self
        self.voice_enabled = voice_enabled
        events.state["voice_enabled"] = voice_enabled
        events.state["silent_mode"] = bool(getattr(config, "SILENT_EXECUTION_MODE", False))
        self.queue: queue.Queue = queue.Queue()
        self.shutdown = threading.Event()
        self.busy = threading.Event()
        self.armed_until = 0.0        # after "Digidaw"/hotkey: the next phrase is a command
        self.followup_until = 0.0     # after an answer: natural follow-up without "Digidaw"
        self._awaiting_command = False
        self._armed_loose = False     # armed by an alias ("digital"), not by "Digidaw" itself
        self._pending_verb = None     # ("buka", asked_at): "Buka apa?" was asked
        self._pending_lamp = 0.0      # "Lampunya mau diubah jadi apa?" was asked at
        self._pending_kb_lamp = 0.0   # "Lampu keyboardnya mau diapakan?" was asked at
        self._pending_screen = 0.0    # "Layarnya mau diapakan?" was asked at
        self._pending_percent = None  # (pct, asked_at): "5 persen untuk kipas, layar, atau volume?" was asked at
        self._summary_held_since = 0.0  # a welcome back with messages was kept, not said: the absence it began at
        self._ting_undone = False     # Google didn't hear the name in the last chime's phrase (a chime "taken back" if
                                      # no command follows; counted once, not also as "no command")
        self._doubted_at = 0.0        # when that was
        self._loose_rejected = False  # one phrase that isn't a command was heard since a call that wasn't sure
        self._briefing_waiting = False   # today's summary waits for the conversation to end
        self.paused_until = 0.0       # Digidaw told to stop listening (inf = until woken up)
        self._boot_dormant = False    # fresh laptop boot standby: stays completely silent until "Digidaw aktif"
        self._ducked = False
        self._last_command = ("", 0.0)   # (text, finished_at) — drops impatient repeats
        # spoken commands lately: one sentence may be heard by both the PC's microphone and the phone
        self._recent = collections.deque(maxlen=6)
        self._queued_at = 0.0            # when the command now being processed was queued
        self.restart_requested = False
        self.brief = None                # {"parts": [...], "last": t} while the user describes a project
        self._ting_how = "suara"         # what opened the wait: the voice, Esc, the hotkey, the HUD
        self._stretched_for = None       # the sentence that holds the wait open past its time
        self._hushed_at = 0.0            # "cukup" while Digidaw was talking
        self._live_answer = None         # the answer being spoken while it is written
        self._unasked = False            # the phrase on its way to the brain came in the conversation window, without the name
        self._unsure = False             # ...or after a call that wasn't a sure one (an alias, the name detector alone, a doubted chime)
        self._early_armed_at = 0.0       # the chime came from the laptop's recognizer, before Google confirmed
        self._early_by_sound = False     # ...and only its name detector heard the name
        self._unclear_at = 0.0           # when Digidaw last said it didn't understand (a second time in a row it says nothing)
        self._followup_only = None       # while listening after proactive news: the only replies accepted
        self._ids = iter(range(1, 10**12))
        self._worker = threading.Thread(target=self._work, daemon=True, name="digidaw-worker")

    def start(self):
        self._worker.start()

    # ───────────────────────── inputs ─────────────────────────

    def submit(self, text: str, source: str = "text") -> threading.Event:
        done = threading.Event()
        done.queued_at = time.time()
        done.turn = performance.current_turn() if source == "voice" else None
        done.id = next(self._ids)        # the replies to this command carry it (events.working_on)
        done.reply = ""                  # Digidaw's answer, once done is set
        if source in ("hud", "text", "hp", "hp-silent") and (
            tts.is_speaking() or (self._live_answer is not None and self._live_answer.speaking())
        ):
            import alarms
            if not alarms.is_ringing():
                if is_barge_stop(text):
                    self._hush(text)
                    chime(up=False)
                    events.emit("user", text=text, source=source)
                    done.reply = f"Baik, {T}."
                    done.quiet = True
                    done.set()
                    return done
                tts.stop()               # a new command from HUD/HP cuts off ongoing speech right away
        self.queue.put((text, source, done))
        return done

    def handle_action(self, action: str):
        """Buttons from the HUD."""
        com_init()
        if action == "talk":
            self.push_to_talk("hud")
        elif action == "stop_speaking":
            tts.stop()
        elif action in ("play", "pause", "toggle", "next", "previous"):
            media.media_control(action)
        elif action == "ai_check":
            def check():
                result = brain.self_check()
                if result["ok"]:
                    text = f"AI normal — {result['model'].replace('gemini-', '')}, {result['ms'] / 1000:.1f} dtk."
                else:
                    text = f"AI tidak bisa dipakai: {result['reason']}"
                events.emit("toast", text=text, level="info" if result["ok"] else "warning")
            threading.Thread(target=check, daemon=True, name="ai-check").start()
        elif action == "alarm_stop":
            import alarms
            alarms.stop_alarm()
        elif action == "alarm_snooze" or action.startswith("alarm_snooze:"):
            import alarms
            minutes = action.split(":", 1)[1] if ":" in action else ""
            alarms.snooze_alarm(int(minutes) if minutes.isdigit() and 0 < int(minutes) <= 120 else config.ALARM_SNOOZE_MINUTES)
        elif action == "alarm_test":
            import alarms
            alarms.test_alarm()
        elif action.startswith("delete_event:"):
            import agenda
            agenda.delete_event(action.split(":", 1)[1])
        elif action.startswith("cancel_timer:"):
            import alarms
            alarms.cancel_id(action.split(":", 1)[1], "HUD PC")
        elif action.startswith("lamp:"):             # lamp:toggle, lamp:brightness:40, lamp:color:merah, lamp:scene:film
            import smarthome
            parts = action.split(":", 2)
            result = smarthome.handle_action(parts[1], parts[2] if len(parts) > 2 else None)
            if not (smarthome.state() or {}).get("online"):
                events.emit("toast", text=result, level="warning")
        elif action == "escape":
            self.escape_key()
        elif action == "pause_listening":
            self.pause()
        elif action == "resume_listening":
            self.resume()
        elif action == "toggle_pause":
            self.resume() if self.is_paused() else self.pause()
        elif action == "toggle_silent_mode":
            import system_control as sc
            sc.set_silent_mode(not getattr(config, "SILENT_EXECUTION_MODE", False))
        elif action == "reset":
            brain.reset_conversation()
        elif action == "test_voice":
            tts.speak(persona._pronouns(f"Halo {T}, beginilah suara saya sekarang. Semua sistem siap."), force=True)
        elif action in ("restart", "shutdown"):
            console.print(f"[dim]· tombol {'restart' if action == 'restart' else 'matikan'} di HUD ditekan[/dim]")
            self.restart_requested = action == "restart"
            events.emit("shutdown", restart=self.restart_requested)
            self.shutdown.set()

    def _connectivity(self, online: bool):
        """Speech recognition lost / regained the internet (e.g. right after the laptop starts)."""
        events.state["online"] = online
        if online:
            status = "Pengenalan suara online tersambung lagi."
            mode = "online"
        elif stt.offline_available():
            status = "Pengenalan suara beralih ke Whisper di laptop. Perintah dasar tetap bisa diucapkan."
            mode = "local"
        else:
            status = "Pengenalan suara terputus. Anda tetap bisa mengetik perintah."
            mode = "unavailable"
        events.set_voice_input(recognition=mode)
        events.emit("toast", text=status, level="info" if online else "warning")
        if online:
            import llm
            if llm.health()["state"] in ("network", "unknown"):
                threading.Thread(target=brain.self_check, daemon=True, name="ai-recheck").start()

    def escape_key(self):
        """Esc anywhere: if Digidaw is listening / talking / thinking, cancel that; otherwise start
        listening right away (no need to say "Digidaw"). A job running on the screen stops first of all."""
        if screen_agent.cancel(say=True):
            console.print("[bold]⏹ tugas di layar dihentikan (Esc)[/bold]")
            return
        if not self.voice_enabled:
            return
        now = time.time()
        if now - getattr(self, "_last_escape", 0) < 0.3:
            return
        self._last_escape = now
        import alarms
        if alarms.is_ringing():
            alarms.stop_alarm()
            return
        listening = now < self.armed_until or (config.CONVERSATION_MODE and self.in_followup())
        if tts.is_speaking() or listening:
            tts.stop()
            self.close_conversation()
            if self._ducked:
                media.unduck()
                self._ducked = False
            chime(up=False)
            events.set_status("paused" if self.is_paused() else "idle")
            events.emit("listening", seconds=0)
            console.print("[dim]   (Esc: batal mendengarkan)[/dim]")
            return
        self.push_to_talk("esc")

    def push_to_talk(self, how: str = "tombol"):
        """Hotkey / HUD mic: interrupt DIGIDAW and take the next phrase as a command."""
        import alarms
        if alarms.is_ringing():          # the hotkey stops a ringing alarm first
            alarms.stop_alarm()
            return
        if not self.voice_enabled:
            return
        if tts.is_speaking():
            tts.stop()
        if not stt.stt_engine.online and not stt.offline_available():
            events.emit("toast", text="Pengenalan suara belum tersedia. Ketik perintah di HUD.", level="warning")
            return
        try:
            import pc_control
            if how in ("hud", "tombol"):
                pc_control.unmute_for_talking()
                mic = events.state.get("voice_input", {})
                volume, muted = mic.get("volume"), mic.get("muted")
            else:
                # An accidental gesture or Escape press must not undo a system mute.
                volume, muted = pc_control.get_mic_status()
            if volume == 0:
                events.emit("toast", text="Volume mikrofon 0%. Naikkan volumenya dulu untuk bicara.", level="warning")
                return
            if muted:
                events.emit("toast", text="Mikrofon dibisukan. Tekan tombol mikrofon di HUD untuk mengaktifkannya.", level="warning")
                return
        except Exception as e:
            print(f"[mikrofon] {e}")
        if self.is_paused():
            self.resume(speak=False)
        self.arm(how)

    # ───────────────────── pause (stop listening) ─────────────────────

    def is_paused(self) -> bool:
        return getattr(self, "paused_until", 0.0) > time.time()

    def _go_quiet(self, until: float, keep: bool = True, boot_dormant: bool = False):
        """The state of being paused (no words). keep: remembered, so that a restart of Digidaw (a crash, an update, the watchdog) on the
        same boot doesn't start listening again by itself: on 17 Nov at 21:37 "mode senyap" was said, and a restart would have undone it."""
        self.paused_until = until
        self._boot_dormant = bool(boot_dormant)
        self.close_conversation()
        if keep:
            if self._boot_dormant:
                try:
                    _keep_pause(until, boot_dormant=True)
                except TypeError:
                    _keep_pause(until)
            else:
                _keep_pause(until)
        stt.stt_engine.max_phrase_seconds = 4.5
        if self._ducked:
            media.unduck()
            self._ducked = False
        events.state["paused"] = True
        events.state["boot_dormant"] = self._boot_dormant
        events.emit("paused", paused=True, until=until if until != float("inf") else 0)
        events.set_status("paused")

    def enter_boot_standby(self):
        """Start silently at laptop boot: do not greet, open HUD, or obey commands until 'Digidaw aktif' is said."""
        self._go_quiet(float("inf"), keep=True, boot_dormant=True)
        console.print('[dim]· laptop baru menyala: siaga senyap — ucapkan "Digidaw aktif" untuk mengaktifkan[/dim]')

    def enter_boot_standby_if_fresh_boot(self) -> bool:
        if not getattr(config, "BOOT_STANDBY", True) or not _first_start_since_boot():
            return False
        self.enter_boot_standby()
        return True

    PAUSE_REPLIES = [
        f"Baik, {T}, saya akan diam.",
        f"Siap, {T}, saya diam dulu.",
        f"Oke, {T}, saya senyap dulu.",
        f"Baik, {T}, saya diam sekarang.",
        f"Dimengerti, {T}, saya tidak bersuara dulu.",
        f"Siap, {T}, mode senyap aktif.",
        f"Baik, saya diam dulu ya, {T}.",
        f"Oke, {T}, saya hening dulu.",
        f"Siap, {T}, saya diam sampai dipanggil.",
        f"Baik, {T}, saya sunyi dulu.",
    ]
    PAUSE_TIMED_REPLIES = [
        f"Baik, {T}, saya diam{{span}}.",
        f"Siap, {T}, saya senyap{{span}}.",
        f"Oke, {T}, mode senyap{{span}}.",
        f"Dimengerti, {T}, saya hening{{span}}.",
        f"Baik, saya diam dulu{{span}}, {T}.",
        f"Siap, {T}, saya tidak bersuara{{span}}.",
    ]

    def pause(self, minutes: float = 0) -> str:
        """Stop listening: speech is ignored (and long phrases aren't even sent for recognition)
        until 'Digidaw, aktif', the hotkey / HUD button, or the timer."""
        self._go_quiet(time.time() + minutes * 60 if minutes else float("inf"))
        span = f" selama {int(minutes)} menit" if minutes >= 1 else ""
        if span:
            return persona._pronouns(persona._pick(self.PAUSE_TIMED_REPLIES, span=span))
        return persona._pronouns(persona._pick(self.PAUSE_REPLIES))

    def restore_pause(self) -> bool:
        """At start: still paused if it was paused before this restart, on this boot, and the time hasn't run out."""
        until, boot_dormant = _kept_pause_info()
        if not until or until <= time.time():
            return False
        self._go_quiet(until, keep=False, boot_dormant=boot_dormant)
        left = 'menunggu "Digidaw aktif"' if boot_dormant else (
            "sampai dipanggil" if until == float("inf") else f"{(until - time.time()) / 60:.0f} menit lagi"
        )
        console.print(f"[dim]· mode senyap tetap berlaku setelah restart ({left})[/dim]")
        return True

    def resume(self, speak: bool = True, listen: bool = False) -> str:
        was_paused = self.paused_until > 0
        self._boot_dormant = False
        _keep_pause(0.0)
        self.paused_until = 0.0
        self._paused_call_until = 0.0
        stt.stt_engine.max_phrase_seconds = 0.0
        events.state["paused"] = False
        events.state["boot_dormant"] = False
        events.emit("paused", paused=False, until=0)
        events.set_status("idle")
        base = f"Saya aktif dan mendengarkan, {T}." if listen else (
            f"Saya mendengarkan lagi, {T}." if was_paused else f"Saya sudah mendengarkan, {T}."
        )
        reply = persona.speak(base)
        if speak and was_paused:
            events.emit("digidaw", text=reply)
            tts.speak(reply)
        if listen and self.voice_enabled:
            chime(up=True)
            self.open_conversation(config.FOLLOWUP_SECONDS + 5)
        return reply

    @staticmethod
    def _pause_minutes(match) -> float:
        amount, unit = match.group(1), match.group(2)
        if not amount:
            return 0
        n = 0.5 if amount == "setengah" else float(_WORD_NUMBERS.get(amount, amount) if not amount.isdigit() else amount)
        return n * (60 if unit == "jam" else 1)

    def _media_word(self, text: str) -> bool:
        """'pause' / 'next' / 'play' said alone while music plays: no "Digidaw" needed."""
        if not config.MEDIA_WORDS_WITHOUT_WAKE or len(text.split()) > 3:
            return False
        clean = text.strip(" .,!?").lower()
        if MEDIA_PAUSE_RE.fullmatch(clean) and media.is_playing():
            action = "pause"
        elif MEDIA_NEXT_RE.fullmatch(clean) and media.is_playing():
            action = "next"
        elif MEDIA_PLAY_RE.fullmatch(clean) and media._last_paused:
            action = "play"
        else:
            return False
        console.print(f"[bold yellow]Anda:[/bold yellow] {clean}  [dim](kontrol musik tanpa wake word)[/dim]")
        ack()
        result = media.media_control(action)
        events.emit("user", text=clean, source="voice")
        events.emit("digidaw", text=result)
        return True

    def _briefing_after_command(self, source: str):
        """Once a day: agenda, weather, battery — after the user's first command, once the conversation is over.
        (It used to answer the first bare "Digidaw" of the day instead of listening, and without the early chime:
        right after a start that felt like Digidaw not responding.)"""
        if source not in ("voice", "hud", "text", "hp") or not config.STARTUP_BRIEFING or not _briefing_due() \
                or self._briefing_waiting:
            return
        self._briefing_waiting = True

        def run():
            try:
                self.announce(_todays_report, "info", wait=120, push=False)
            except Exception as e:
                console.print(f"[dim red]\\[briefing] {escape(str(e))}[/dim red]")
            finally:
                self._briefing_waiting = False
        threading.Thread(target=run, daemon=True, name="briefing").start()

    def wake_hint(self, heard_here: str) -> bool:
        """The laptop's own recognizer heard the name in a phrase still on its way to Google (~0.5-1 s, at times
        much more): warm the voice up now and, when the phrase is only "Digidaw", chime right away instead of after
        Google. Returns True when it chimed (wake_unconfirmed takes it back if Google heard something else)."""
        tts.prewarm()
        called_again = self._armed_loose and time.time() < self.armed_until     # not a sure call yet: answer again
        in_voice_call = os.environ.get("SDL_AUDIODRIVER") != "dummy" and bool(presence.in_call())
        if not WAKE_RE.fullmatch(heard_here.strip()) or (time.time() < self.armed_until and not called_again) \
                or self.in_followup() or self.is_paused() or self.brief is not None or events.state.get("dictation") \
                or safety.has_pending() or in_voice_call:
            return False
        self.arm()
        self._early_armed_at = time.time()
        self._early_by_sound = bool(getattr(stt.stt_engine, "hint_by_sound", False))
        return True

    def wake_unconfirmed(self):
        """Google heard the phrase the early chime answered, and it wasn't the name. It's noise or a song, or the user
        called and Google missed it (about half of them on 3-4 Nov, who then had to call again): the chime stands for
        its few seconds, and only a phrase that sounds like a command gets through."""
        if self._early_armed_at and self._awaiting_command:
            self._early_armed_at = 0.0
            self._doubted_at = time.time()
            self._armed_loose = True
            self._ting_undone = True        # (counted when the wait ends with no command)
            console.print("[dim]· panggilan diragukan: Google tidak mendengar nama Digidaw; hanya kalimat perintah "
                          "yang diterima[/dim]")

    @staticmethod
    def _sounds_like_known_command(text: str) -> bool:
        """One Digidaw knows word for word: what counts when it may have been imagined."""
        try:
            import habits
            return brain._route(habits.apply_aliases(text)) is not None
        except Exception as e:
            diag.warn_once("core.knowncommand", "kalimat gagal dicek", e)
            return False

    @staticmethod
    def _sounds_like_command(text: str) -> bool:
        """After a call that wasn't quite heard: does this phrase start like a command, or is it one Digidaw knows?"""
        try:
            import habits
            known = brain._route(habits.apply_aliases(text)) is not None
        except Exception as e:
            diag.warn_once("core.commandlike", "kalimat sesudah panggilan gagal dicek", e)
            known = False
        if known:
            return True
        words = text.strip(" .,!?").lower().split()
        if words and (words[0] in TALK_STARTS or len(words) <= 2 and words[0] in ASKING_STARTS):
            return False               # "ya Allah", "nggak boleh", "gimana sih": talk between people, which starts like an answer or a question (11 Nov)
        return bool(ARMED_COMMAND_RE.match(text.strip()))

    def arm(self, how: str = "suara"):
        """The user addressed DIGIDAW without a command yet: chime, lower the music,
        and treat the next phrase as the command. No spoken reply, so nothing gets missed."""
        now = time.time()
        already_armed = self._awaiting_command and now < self.armed_until and now - getattr(self, "_last_arm_at", 0.0) < 1.2
        self.armed_until = now + config.WAKE_LISTEN_SECONDS
        self._awaiting_command = True
        self._doubted_at = 0.0
        self._ting_undone = False
        self._loose_rejected = False
        self._ting_how = how
        if already_armed:
            return
        self._last_arm_at = now
        metrics.count("ting")
        if how != "suara":
            metrics.count(f"ting_{how}")
        tts.prewarm()               # the voice connection warms up while the user is still talking
        chime()                     # ring immediately before pactl media ducking (~80-180 ms)
        if config.DUCK_MEDIA and not self._ducked:
            self._ducked = True
            threading.Thread(target=media.duck, daemon=True, name="duck").start()
        events.set_status("listening")
        events.emit("listening", seconds=config.WAKE_LISTEN_SECONDS)
        source = "" if how == "suara" else f" [dim]({how})[/dim]"
        console.print(f"[bold green]🎙  Ya, {T}? Silakan bicara...[/bold green]{source}")

    # ───────────────────── project brief mode ─────────────────────

    def start_brief(self, initial: str = "") -> str:
        """Called by the create_project skill: listen to the whole project description."""
        import project_builder  # noqa: F401  (make sure the builder is loaded)
        initial = initial.strip()
        if BRIEF_TRIGGER_ONLY_RE.fullmatch(initial.strip(" .,!?")):
            initial = ""
        if self.brief is not None:        # "buat project ..." said again while describing: keep going
            if initial:
                self.brief["parts"].append(initial)
            self.brief["last"] = time.time()
            events.emit("brief", active=True, text=" ".join(self.brief["parts"]))
            return f"Saya masih mendengarkan, {T}. Lanjutkan, atau ucapkan selesai kalau sudah."
        self.brief = {"parts": [initial] if initial else [], "last": time.time(), "heard": bool(initial)}
        events.emit("brief", active=True, text=initial)
        console.print("[bold magenta]📝 Mode brief project: ceritakan project Anda, ucapkan \"selesai\" kalau sudah.[/bold magenta]")
        if len(initial.split()) >= 12:
            return (f"Siap, {T}. Ada tambahan untuk project ini? Lanjutkan saja, "
                    f"atau ucapkan selesai kalau sudah lengkap.")
        return (f"Siap, {T}. Ceritakan project-nya selengkap mungkin: tujuannya, fiturnya, dan tampilannya. "
                f"Saya mendengarkan. Ucapkan selesai kalau sudah.")

    def _brief_input(self, text: str):
        """One more phrase of the project description (spoken or typed)."""
        _, command = split_wake_word(text)
        clean = (command or text).strip(" .,!?")
        if BRIEF_CANCEL_RE.fullmatch(clean):
            self.brief = None
            events.emit("brief", active=False, text="")
            reply = f"Baik, pembuatan project dibatalkan, {T}."
            events.emit("digidaw", text=reply)
            tts.speak(reply)
            return
        if BRIEF_DONE_RE.fullmatch(clean):
            self.finish_brief()
            return
        self.brief["parts"].append(text.strip())
        self.brief["last"] = time.time()
        self.brief["heard"] = True
        events.emit("brief", active=True, text=" ".join(self.brief["parts"]))
        events.emit("user", text=text, source="brief")
        console.print(f"[magenta]   📝 {text}[/magenta]")

    def finish_brief(self):
        if not self.brief:
            return
        transcript = " ".join(p for p in self.brief["parts"] if p).strip()
        clarify = self.brief.get("clarify")
        self.brief = None
        events.emit("brief", active=False, text=transcript)
        chime(up=False)
        if clarify:
            answers = transcript or "(user menyerahkan pilihannya; pilih yang paling masuk akal)"
            full = (f"{clarify['transcript']}\n\nPertanyaan lanjutan: {' '.join(clarify['questions'])}\n"
                    f"Jawaban user: {answers}")
            self.submit(full, "brief-final")
            return
        if not transcript:
            reply = persona._pronouns(f"Saya belum mendengar deskripsi project-nya, {T}. Coba lagi dengan bilang: buat project, lalu ceritakan.")
            events.emit("digidaw", text=reply)
            tts.speak(reply)
            return
        self.submit(transcript, "brief")

    def _plan_project(self, transcript: str, asked: bool = False):
        """Summarise the brief (asking up to two questions first if it's too thin), then ask for
        confirmation before the agent starts building."""
        import project_builder
        events.set_status("thinking")
        tts.speak(persona._pronouns(f"Baik, {T}, saya rangkum dulu."))
        plan = project_builder.plan(transcript, ask=not asked and config.BRIEF_ASK_QUESTIONS)
        if plan.get("questions"):
            questions = plan["questions"]
            self.brief = {"parts": [], "last": time.time(), "heard": False,
                          "clarify": {"transcript": transcript, "questions": questions}}
            events.emit("brief", active=True, text="", questions=questions)
            intro = "Satu pertanyaan dulu sebelum mulai" if len(questions) == 1 else "Dua pertanyaan dulu sebelum mulai"
            # (the AI writes "Anda" in its questions: said in Digidaw's own way, like every other reply)
            reply = persona._pronouns(f"{intro}, {T}. " + " ".join(questions) +
                                      " Jawab saja lalu ucapkan selesai, atau bilang terserah kalau saya yang pilih.")
            console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {reply}")
            events.emit("digidaw", text=reply)
            tts.speak(reply)
            events.set_status("listening")
            return
        agent = project_builder.AGENT_LABELS[plan["agent"]]
        result = safety.guard(f"membuat project {plan['name']} dengan {agent}", project_builder.start_build, p=plan)
        if result.startswith(safety.CONFIRMATION_TOKEN):
            summary = plan["summary"].strip().rstrip(".")
            summary = summary[:1].lower() + summary[1:] if summary[1:2].islower() else summary
            rough = "AI Google sedang sibuk, jadi aku pakai deskripsi Tuan apa adanya. " if plan.get("rough") else ""
            reply = persona._pronouns(f"{rough}Saya akan membuat {plan['name']} lewat {agent}: {summary}. Mulai sekarang, {T}?")
        else:
            reply = persona._pronouns(result)
        console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {reply}")
        events.emit("digidaw", text=reply)
        tts.speak(reply)
        events.set_status("idle")
        self.open_conversation(config.FOLLOWUP_SECONDS + 20)

    def announce(self, text, level: str = "info", listen: float = 0, wait: float = 0, push: bool = True) -> bool:
        """Proactive alerts (monitor, reminders, messages): print, show on HUD, speak.
        Small news (level "info") isn't said to an empty room: while the user is away from the computer it is kept
        and told when they are back (welcome_back); warnings and reminders are always said. Small news and messages
        also wait while the user watches something fullscreen, is in a call, or has Do Not Disturb on.
        text: the words, or a function giving them at the moment they are said (after the wait: news that came
        meanwhile can change them; "" = nothing to say any more).
        wait: first wait up to this many seconds for a moment nobody is talking with Digidaw; none came = say nothing.
        listen: keep listening this long afterwards, so the user can simply answer ("ya").
        push: also notify the phone. Returns whether it was said."""
        if getattr(self, "_boot_dormant", False):
            return False
        if _sleeping() and level in ("info", "message", "warning", "reminder"):
            # Never wake a sleeping user in a dark room for background watchers/reminders; send silent alert & save for morning wake_up
            if not callable(text) and "di depan laptop tanpa jeda" not in str(text):
                if level == "reminder":
                    import sleep_assistant
                    sleep_assistant.hold_note(str(text))
                elif level == "info":
                    presence.hold(str(text))
                events.emit("alert", text=str(text), level=level, push=push)
            return False
        if self.is_paused() and level in ("info", "message", "warning"):
            if level == "info" and not callable(text) and presence.is_away() and "di depan laptop tanpa jeda" not in str(text):
                presence.hold(text)
            return False
        if level == "info" and presence.is_away():
            if callable(text) or "di depan laptop tanpa jeda" in str(text):
                return False             # (worded only when said, or a desk-stretch reminder that makes no sense once away)
            presence.hold(text)
            console.print(f"[dim]· disimpan sampai Anda kembali: {text}[/dim]")
            events.emit("alert", text=text, level=level, push=push)
            return False
        if level in ("info", "message"):
            busy = presence.busy_reason()
            if busy:
                console.print(f"[dim]· tidak diucapkan ({busy})[/dim]")
                if not callable(text):
                    events.emit("alert", text=text, level=level, push=False)
                return False
        if wait:
            deadline = time.time() + wait
            while not self._quiet():
                if time.time() > deadline or self.shutdown.is_set():
                    return False
                time.sleep(0.5)
        elif not getattr(config, "SILENT_EXECUTION_MODE", False) and tts.is_speaking():
            # Never slam into tts._lock while Digidaw is mid-sentence (avoids the 20 s lock timeout killing active speech)
            speak_deadline = time.time() + 25.0
            while tts.is_speaking() and time.time() < speak_deadline and not self.shutdown.is_set():
                time.sleep(0.25)
        if callable(text):
            tts.prewarm()
            text = text()
            if not text:
                return False
        else:
            tts.prewarm()
        text = persona.announcement(text, level)
        style = "bold yellow" if level in ("warning", "reminder") else "bold cyan"
        console.print(f"[{style}]⚠ DIGIDAW:[/{style}] {text}")
        events.emit("alert", text=text, level=level, push=push)
        if getattr(config, "SILENT_EXECUTION_MODE", False):
            _silent_osd(text, level="warn" if level in ("warning", "reminder") else "alert", ms=2200)
        else:
            with tts.proactive_speech():
                tts.speak(text)
            if listen and self.voice_enabled:
                self.open_conversation(listen, only=SHORT_REPLY_RE)   # proactive news: listen for an answer only
        return True

    # ───────────────────── away and back ─────────────────────

    def _quiet(self) -> bool:
        """Nobody is talking with Digidaw right now: a good moment for news that can wait a little."""
        hp_armed = False
        try:
            import mobile_server
            hp_armed = mobile_server.is_armed()
        except Exception:
            pass
        return not (self.busy.is_set() or tts.is_speaking() or self.in_followup() or time.time() < self.armed_until
                    or hp_armed or self.brief is not None or events.state.get("dictation") or self.is_paused()
                    or safety.has_pending())

    def welcome_back(self, seconds: float, how: str, media_played: bool, left_at: float):
        """The user is back after config.AWAY_MINUTES or more (presence.py): what happened meanwhile, in one breath.
        Back by talking to Digidaw ("command"): after that answer, and only if there is news. Back in the morning
        before today's summary was given: the summary itself."""
        if getattr(self, "_boot_dormant", False) or self.is_paused() or _sleeping():
            return
        try:
            self._welcome_back_body(seconds, how, media_played, left_at)
        finally:
            self._welcome_pending = False

    def _welcome_back_body(self, seconds: float, how: str, media_played: bool, left_at: float):
        returned = time.time()
        console.print(f"[dim]· kembali setelah {_span(seconds)} ({'keyboard/mouse' if how == 'input' else 'perintah'}"
                      f"{', ada media berputar' if media_played else ''})[/dim]")
        deadline, patience = time.time() + 60, time.time() + 15 * 60
        while True:
            quiet = self._quiet()
            busy = bool(presence.busy_reason())
            self._welcome_pending = not busy
            if quiet and not busy:
                break
            # someone talks with Digidaw: a minute at most; a film / call / Do Not Disturb right after coming back:
            # the news waits for it to end (a while)
            if time.time() > (patience if quiet else deadline) or self.shutdown.is_set():
                return                       # (the news stays kept for the next time)
            time.sleep(5 if quiet else 0.5)
        self._welcome_pending = True
        quiet = how == "input" and _quiet_hours()     # (02:45 and 05:42 on 6 Nov: a hand on the laptop in the dark, and a voice saying welcome)
        held = [] if quiet else [
            persona.strip_title(t).strip() for t in presence.take_held()
            if not (seconds >= 900 and "di depan laptop tanpa jeda" in t)
        ]
        if not config.WELCOME_BACK:
            return
        import home_auto
        lamp_restored = home_auto.lamp_was_restored()
        lamp_text = f"Lampu kamar sudah saya nyalakan kembali, {T}." if lamp_restored else ""

        # a welcome of an earlier absence that was kept (the user went out again before it was said) is no news of its own: its
        # messages are counted with these ("Tadi waktu Tuan tinggal 2 jam 34 menit: Selama 19 menit tadi ada 9 pesan baru ... Mau
        # dibacakan? Juga ada 6 pesan baru ... Mau aku bacakan?", 23.55 on 20 Nov)
        since = left_at
        if any(MESSAGES_SUMMARY_RE.search(t) for t in held):
            held = [t for t in held if not MESSAGES_SUMMARY_RE.search(t)]
            since = min(left_at, self._summary_held_since or left_at)
        self._summary_held_since = 0.0
        messages = "" if notifications.declined_lately() else notifications.unread_summary(since=since)
        span = _span(seconds)
        away_lead = persona._pick([f"Selama {span} tadi", f"Selama {T} pergi {span} tadi", f"Selama {span} {T} pergi"])
        away_solo = persona._pick([f"Selama {span} tadi ", f"Selama {T} pergi {span} tadi, "])      # ("Pas lagi nggak di laptop selama 5 jam": chatty)
        news = ([f"{away_lead}:", *held] + ([f"Juga {messages}"] if messages else []) if held else
                [f"{away_solo}{messages}"] if messages else [])
        if lamp_text:
            news = [lamp_text, *news]
        if how == "input" and seconds >= BRIEFING_AFTER_SECONDS and time.localtime().tm_hour < 12 \
                and config.STARTUP_BRIEFING and not quiet and _briefing_due():
            import ai_skills
            try:
                parts = [ai_skills.morning_briefing(), *news]
            except Exception as e:                # (the greeting and the news of the night still count)
                console.print(f"[dim red]\\[briefing] {escape(str(e))}[/dim red]")
                parts = [f"{ai_skills.greeting()}, {T}.", *news]
            else:
                _briefing_done()
        elif news:
            if self._last_command_at >= returned and news == [lamp_text]:
                return
            parts = news if self._last_command_at >= returned else [persona.welcome(seconds), *news]
        elif (how == "input" or lamp_restored) and not quiet and self._last_command_at < returned \
                and (seconds >= (WELCOME_WITH_MEDIA_SECONDS if media_played else config.WELCOME_AFTER_MINUTES * 60) or lamp_restored):
            parts = [lamp_text or persona.welcome(seconds)]          # (not after they already gave a command: 18:50 on 6 Nov, two commands in)
        else:
            return
        has_msgs = bool(messages and re.search(r"\bpesan\b", messages, re.IGNORECASE))
        has_calls_too = bool(messages and "panggilan " in messages)
        ask_tail = (" Mau saya bacakan pesannya?" if has_calls_too else " Mau saya bacakan?") if has_msgs else ""
        text = " ".join(parts) + ask_tail   # the question last, only when unread text messages exist
        if messages:
            notifications.mark_told(since=since)      # their next message isn't announced again right after this
        said = self.announce(text, "info", listen=config.FOLLOWUP_SECONDS if has_msgs else 0, push=False)
        if said and messages:
            notifications.mark_calls_read(since=since)
            if has_msgs:
                notifications.offer_reading(exclude_calls=True)
                notifications.prepare_reading()
        elif messages:
            self._summary_held_since = since          # (kept for later: the next welcome counts these messages again, in one sentence)

    def greet_after_boot(self, speak: bool = True, open_hud: bool = False):
        """The laptop was just switched on: once, as soon as the screen is unlocked. Also at night: switching it on is meant."""
        if getattr(self, "_boot_dormant", False) or self.is_paused():
            return
        if not _first_start_since_boot() or not speak or not config.WELCOME_BACK:
            return
        give_up = time.time() + 30 * 60
        while presence._locked():
            if time.time() > give_up or self.shutdown.is_set():
                return
            time.sleep(1)
        if presence.is_away():
            return                       # (locked for long: the welcome back says it, at the first touch)
        if open_hud and config.HUD_AUTO_OPEN:
            try:
                import hud_server
                hud_server.open_window()
            except Exception:
                pass
        if getattr(self, "voice_enabled", False):
            mic_deadline = time.time() + 4.0
            while not stt.stt_engine._running.is_set() and time.time() < mic_deadline and not self.shutdown.is_set():
                time.sleep(0.2)
        import ai_skills
        before_hush = getattr(self, "_hushed_at", 0.0)
        said = self.announce(persona.boot_greeting(ai_skills.greeting()), "info", wait=60, push=False)
        hour = time.localtime().tm_hour
        if said and getattr(self, "_hushed_at", 0.0) == before_hush and config.STARTUP_BRIEFING and hour < 12 and not _quiet_hours(hour) and _briefing_due() and not self._briefing_waiting:
            self._briefing_waiting = True    # the morning: the report right after the greeting (its news is fetched meanwhile, morning_report.start)
            try:
                self.announce(lambda: _todays_report(greet=False), "info", wait=120, push=False)
            finally:
                self._briefing_waiting = False
        if said and getattr(self, "voice_enabled", False) and not self.shutdown.is_set() and getattr(self, "_hushed_at", 0.0) == before_hush:
            chime(up=True)
            self.open_conversation(config.FOLLOWUP_SECONDS + 5)

    # ───────────────────── conversation windows ─────────────────────

    def mic_muted(self) -> bool:
        """Gate for the microphone: DIGIDAW must not hear his own voice. (What is said over it is heard another way: aec.py.)"""
        return tts.is_audible()

    def _barge_phrase(self, audio: bytes, started: float, ended: float, clear_voice: bool = True) -> bool:
        """Someone spoke over Digidaw, and the speech is held (aec.py). True: it was for Digidaw, and it has stopped."""
        heard = sr.AudioData(audio, aec.RATE, 2)
        before = self._hushed_at
        # Check fast local Whisper on GPU first (~90-140ms on GPU vs 2.2s for Google network call)
        found = self._second_opinion(heard) if clear_voice else None
        if found:
            if self._barge_in(found):
                self.on_heard(found, started, ended)
            if self._hushed_at != before:
                return True
        guesses = stt.stt_engine.guesses(heard)
        for text in guesses:
            if self._barge_in(text):
                self.on_heard(text, started, ended)       # "Digidaw, putar musik": goes on like any command
            if self._hushed_at != before:
                return True
        if clear_voice:
            if not guesses and ended - started <= aec.SHORT_PHRASE_SECONDS:
                # Google leaves half of even clean lone words blank, so a short clear voice over Digidaw's is "stop" (it was, 6 Nov 00:44). But 5 of the 6 stops
                # of that day came this way, a morning summary among them: a sound nobody speaks in, or Digidaw's own words, don't count.
                share = aec.voice_share(audio)
                talking = found and len(found.split()) > aec.MOST_WORDS_TO_STOP
                barge_voice, _ = self._barge_voice(audio, started, ended)
                other_speaker = voiceprint.not_mine(barge_voice)
                own_share = aec.own_sound_share(started, ended)
                spk_share = aec.speaker_active_share(started, ended)
                unconfirmed_over_speaker = (
                    spk_share is not None and spk_share >= 0.35
                    and (barge_voice is None or barge_voice < max(voiceprint.line(), 0.38))
                )
                mostly_echo = (
                    (own_share is not None and own_share >= 0.50)
                    or unconfirmed_over_speaker
                    or bool(found and tts.echo_of_own_voice(_spoken_plainly(found)))
                )
                if found != "" and not talking and not other_speaker and not mostly_echo:
                    metrics.count("disela_tak_terbaca")
                    self._hush(f"(suara pendek {ended - started:.1f} dtk, {share:.0%} suara, Whisper: {self._overheard(found, started, ended) if found else 'tidak ada'})")
                    chime(up=False)
                    return True
                metrics.count("selaan_ditolak")
                why_keep = "bukan suara Tuan" if other_speaker else ("orang mengobrol" if talking else "gema sendiri" if mostly_echo else "tidak ada orang bicara")
                console.print(f"[dim]· suara pendek saat Digidaw bicara ({ended - started:.1f} dtk, {share:.0%} suara): {why_keep}, lanjut bicara[/dim]")
                return False
        metrics.count("disela_bukan")
        console.print(f"[dim]· suara saat Digidaw bicara ({ended - started:.1f} dtk, {'terbaca ' + str(len(guesses)) if guesses else 'tak terbaca'}, {'jelas' if clear_voice else 'bukan suara orang'}): lanjut bicara[/dim]")
        return False

    @staticmethod
    def _second_opinion(heard) -> str | None:
        import local_stt
        try:
            return local_stt.speech_in(heard)
        except Exception as e:
            diag.warn_once("core.second_opinion", "pendapat kedua untuk suara pendek gagal", e)
            return None

    def _hush(self, text: str):
        if self._live_answer is not None:
            self._live_answer.abort()
        tts.stop()
        self._hushed_at = time.time()
        metrics.count("disela")
        console.print(f"[bold]⏹ disela:[/bold] {text}")

    def _barge_in(self, text: str) -> bool:
        """A phrase heard while Digidaw was talking. Only "Digidaw …" (the real name) or a plain "stop" counts: the
        speech stops. Returns True when the phrase should then be handled like any other ("Digidaw, putar musik",
        or just "Digidaw" = listen for the command)."""
        plain = _spoken_plainly(text)
        if not plain:
            return False
        stop_phrase = BARGE_STOP_RE.fullmatch(plain) or _sounds_like_stop(plain)
        if tts.echo_of_own_voice(plain) and (not stop_phrase or tts.echo_of_own_voice(_stop_core_words(plain) or plain)):
            return False                     # its own "cukup" in "cuacanya cukup panas": what the echo canceller left of it
        addressed, command, loose = detect_wake(text)
        cmd_plain = _spoken_plainly(command)
        if addressed and not loose:
            self._hush(text)
            if BARGE_STOP_RE.fullmatch(cmd_plain) or _sounds_like_stop(cmd_plain):
                chime(up=False)
                return False
            return True
        if addressed and loose and cmd_plain and (BARGE_STOP_RE.fullmatch(cmd_plain) or _sounds_like_stop(cmd_plain)) \
                and not tts.echo_of_own_voice(_stop_core_words(cmd_plain) or cmd_plain):
            # "Digidaw, stop" / "Digidaw, cukup" where Google wrote an alias ("digital, stop", "digi cukup")
            self._hush(text)
            chime(up=False)
            return False
        if stop_phrase:
            self._hush(text)
            chime(up=False)
            return False
        words = plain.split()
        if 2 <= len(words) <= 3:
            if (BARGE_STOP_RE.fullmatch(words[-1]) or _sounds_like_stop(words[-1])) \
                    and not tts.echo_of_own_voice(words[-1]) and tts.echo_of_own_voice(" ".join(words[:-1])):
                # one pre-pause syllable of Digidaw's own voice fused onto the user's "stop"/"cukup" ("gerimis stop")
                self._hush(text)
                chime(up=False)
                return False
            if (BARGE_STOP_RE.fullmatch(words[0]) or _sounds_like_stop(words[0])) \
                    and not tts.echo_of_own_voice(words[0]) and tts.echo_of_own_voice(" ".join(words[1:])):
                # user's "stop"/"cukup" followed by a trailing speaker syllable ("stop proyek")
                self._hush(text)
                chime(up=False)
                return False
        if logfile.overhearing():
            console.print(f"[dim]· terdengar saat Digidaw bicara: {len(text.split())} kata (diabaikan)[/dim]")
        return False

    def in_followup(self) -> bool:
        return time.time() < self.followup_until

    def _question_open(self) -> bool:
        """Digidaw just asked something: a lone word can be the answer."""
        # ("Matikan apa, Tuan?" unanswered at 11:11 on 14 Nov kept this true for 38 minutes: talk after an unsure call got through the
        # check below and went to Gemini, 12.7 s, "Maaf, kurang paham")
        now = time.time()
        if (self._pending_verb and now - self._pending_verb[1] < QUESTION_OPEN_SECONDS) \
                or (self._pending_lamp and now - self._pending_lamp < QUESTION_OPEN_SECONDS) \
                or (getattr(self, "_pending_kb_lamp", 0.0) and now - getattr(self, "_pending_kb_lamp", 0.0) < QUESTION_OPEN_SECONDS) \
                or (getattr(self, "_pending_percent", None) and now - self._pending_percent[1] < QUESTION_OPEN_SECONDS) \
                or (self._pending_screen and now - self._pending_screen < QUESTION_OPEN_SECONDS) or notifications.offered() is not None:
            return True
        try:
            import whatsapp
            if whatsapp.composing():
                return True
        except Exception:
            pass
        turn = brain._dialog[-1] if brain._dialog else None
        return bool(turn and time.time() - turn.get("at", 0) < 60 and turn["reply"].rstrip().endswith("?"))

    @staticmethod
    def _lamp_answer(text: str) -> bool:
        """"merah" … "hijau" right after changing the lamp is a color, not the name misheard. "to" and "tolol" aren't."""
        import smarthome
        word = text.lower().strip(" .,!?")
        known = word in smarthome.COLOURS or word in smarthome.SCENES or word in LAMP_ANSWERS
        return known and brain._last_fast["tool"].startswith("lamp") and time.time() - brain._last_fast["at"] < 60

    def _scrap_after_answer(self, text: str) -> bool:
        if len(text.split()) != 1 or not self.in_followup() or time.time() < self.armed_until or self._followup_only is not None \
                or safety.has_pending() or self._question_open() or self._lamp_answer(text) or screen_agent.waiting():
            return False
        import alarms
        if alarms.is_ringing() or ARMED_COMMAND_RE.match(text.strip()) or CLOSING_RE.fullmatch(text.strip(" .,!?")) or routines.teaching():
            return False
        try:
            import habits
            return brain._route(habits.apply_aliases(text)) is None     # ("firefox", "instagram": known names still work)
        except Exception as e:
            diag.warn_once("core.scrap", "satu kata sesudah jawaban gagal dicek", e)
            return False

    def _video_after_answer(self, text: str, started: float, ended: float) -> bool:
        """The conversation stays open after an answer, and a video's sentence in it went to Gemini as a question (up to 23 s, once
        it looked at the screen). Mostly the laptop's own sound, and no command Digidaw knows word for word: not for Digidaw."""
        if not self.in_followup() or time.time() < self.armed_until or safety.has_pending() or self._question_open() \
                or screen_agent.waiting() or routines.teaching():
            return False
        try:
            share = aec.own_sound_share(started, ended)
        except Exception as e:
            diag.warn_once("core.videofollowup", "suara laptop sesudah jawaban gagal dicek", e)
            return False
        if share is None or share < stt.WEAK_CALL_SHARE or self._sounds_like_known_command(text):
            return False
        console.print(f"[dim]· terdengar: {self._overheard(text, started, ended)} (diabaikan — {share:.0%} suara speaker laptop, "
                      f"bukan perintah)[/dim]")
        metrics.count("lanjutan_suara_laptop")
        return True

    @staticmethod
    def _overheard(text: str, started: float, ended: float) -> str:
        """How an ignored phrase goes into the log: its words only when the user turned that on."""
        if logfile.overhearing():
            return f"\"{text}\" [{ended - started:.1f} dtk]"
        return f"{len(text.split())} kata"

    def _in_wait(self, started: float | None = None) -> bool:
        """Is the wait after the chime open? A phrase begun inside it counts, however long it takes to finish or to come back."""
        return time.time() < self.armed_until or (started is not None and started < self.armed_until)

    def _stretch_wait(self, now: float) -> bool:
        """The wait is up while the user is in the middle of a sentence begun inside it: hold on until it's done."""
        started = stt.stt_engine.phrase_in_progress_since
        if started is None or not (started < self.armed_until or started == self._stretched_for):
            return False
        self._stretched_for = started
        self.armed_until = now + 2.0
        return True

    JUST_OPENED_SECONDS = 90

    @staticmethod
    def _just_opened() -> str:
        """The app the last command opened or went to, a moment ago: what a lone "tutup" means."""
        last = brain._last_action
        if not last.get("calls") or time.time() - last.get("at", 0) > DigidawCore.JUST_OPENED_SECONDS:
            return ""
        name, kwargs, _ = last["calls"][-1]
        return str(kwargs.get("name") or "").strip() if name == "open_application" else ""

    @staticmethod
    def _voice(started: float, ended: float):
        """(how much the voice of this phrase is like the user's, its vector); (None, None) when that isn't known."""
        try:
            return stt.stt_engine.voice_of(started, ended)
        except Exception as e:
            diag.warn_once("core.voice", "suara frasa tidak bisa dinilai", e)
            return None, None

    def _barge_voice(self, audio: bytes, started: float, ended: float):
        """Speaker similarity for a barge-in phrase. stt_engine is muted while Digidaw speaks, so score the AEC phrase
        PCM directly when stt_engine has no overlapping phrase."""
        scored, vector = self._voice(started, ended)
        if scored is None and getattr(self, "voice_enabled", False):
            try:
                scored, vector = voiceprint.score_sound(audio)
            except Exception as e:
                diag.warn_once("core.barge_voice", "suara selaan tidak bisa dinilai", e)
        return scored, vector

    @staticmethod
    def _learn_voice(vector, scored):
        try:
            voiceprint.learn(vector, mine=True, scored=scored)
        except Exception as e:
            diag.warn_once("core.voice_learn", "sidik suara tidak bisa dipelajari", e)

    def _why_listening(self, started: float | None = None) -> str:
        """Why a phrase without the name counts right now, for the log: on 12 Nov talk between people was answered and nothing in the
        log said which wait was open."""
        if self._in_wait(started):
            return ""
        if safety.has_pending():
            return "menunggu ya/tidak"
        import alarms
        if alarms.is_ringing():
            return "alarm berbunyi"
        if self.in_followup():
            return f"percakapan masih terbuka {self.followup_until - time.time():.0f} dtk lagi"
        return "tanpa wake word"

    def _accepts_unaddressed(self, started: float | None = None) -> bool:
        """May a phrase without "Digidaw" be treated as a command right now?"""
        if not config.REQUIRE_WAKE_WORD or self._in_wait(started) or safety.has_pending():
            return True
        try:
            import whatsapp
            if whatsapp.composing():
                return True
        except Exception:
            pass
        import alarms
        if alarms.is_ringing():          # "stop" / "tunda" without saying Digidaw
            return True
        return config.CONVERSATION_MODE and self.in_followup()

    def open_conversation(self, seconds: float, only=None):
        """Keep listening after an answer so the user can simply reply. Other apps' audio is
        lowered meanwhile, which also keeps song lyrics from being taken as the reply."""
        self.followup_until = time.time() + seconds
        self._followup_only = only           # a pattern: only such replies are accepted (None = any)
        if self.voice_enabled and config.DUCK_MEDIA and not self._ducked:
            media.duck()
            self._ducked = True
        events.emit("listening", seconds=seconds, kind="conversation")

    def close_conversation(self):
        self.followup_until = 0.0
        self.armed_until = 0.0
        self._awaiting_command = False

    def _update_windows(self):
        now = time.time()
        if self.paused_until and now >= self.paused_until:
            self.resume(speak=not _sleeping())    # (the night's 8 hours over, the user maybe still asleep: listening again without a word)
            return
        if self.paused_until:
            events.set_status("paused")
            return
        if self.busy.is_set() or tts.is_speaking():
            if self.brief is not None:
                self.brief["last"] = now          # Digidaw talking is not the user being silent
            return
        if self.brief is not None:
            events.set_status("listening")
            limit = config.BRIEF_SILENCE_SECONDS if self.brief.get("heard") else max(config.BRIEF_SILENCE_SECONDS,
                                                                                    BRIEF_FIRST_WAIT_SECONDS)
            if now - self.brief["last"] > limit:
                self.finish_brief()
            return
        if self._awaiting_command and now >= self.armed_until and not self._stretch_wait(now):
            self._awaiting_command = False
            metrics.count("ting_dibatalkan" if self._ting_undone else "ting_tanpa_perintah")
            if self._ting_how != "suara":
                metrics.count(f"ting_tanpa_perintah_{self._ting_how}")
            self._ting_undone = False
            chime(up=False)
            console.print("[dim]   (kembali siaga)[/dim]")
        conversation = config.CONVERSATION_MODE and self.in_followup()
        if self._ducked and now >= self.armed_until and not conversation and not safety.has_pending():
            media.unduck()
            self._ducked = False
        if not self._ducked and media.is_ducked():       # speech that was cut off can leave it lowered: nothing needs it now
            import alarms
            if not alarms.is_ringing():
                media.unduck(force=True)
        events.set_status("listening" if now < self.armed_until or conversation else "idle")

    # ───────────────────────── worker ─────────────────────────

    def _work(self):
        com_init()
        while not self.shutdown.is_set():
            try:
                text, source, done = self.queue.get(timeout=0.5)
            except queue.Empty:
                continue
            queued_at = getattr(done, "queued_at", time.time())
            earlier = self._heard_twice(text, source, queued_at)
            if earlier:
                where = "HP" if earlier["device"] == "hp" else "mikrofon PC"
                console.print(f"[dim]· \"{text}\" sudah dijalankan lewat {where}, diabaikan[/dim]")
                self.armed_until = 0.0
                self._awaiting_command = False
                done.reply = earlier["reply"]
                done.duplicate = earlier["device"]       # (the phone then doesn't say the PC's answer again)
                done.set()
                continue
            self.busy.set()
            self._queued_at = queued_at
            events.working_on(done.id)
            try:
                with performance.bind_turn(getattr(done, "turn", None)):
                    self._process(text, source)
            except Exception as e:
                console.print(f"[dim red]Error: {e}[/dim red]")
            finally:
                events.working_on(None)
                self._last_command = (text.lower(), time.time())
                replies = [e.get("text", "") for e in list(events.history)
                           if e.get("type") == "digidaw" and e.get("cmd") == done.id]
                done.reply = replies[-1] if replies else ""
                if source in ("voice", "hp", "hp-silent"):
                    self._recent.append({"text": text.lower().strip(" .,!?"), "device": _device(source),
                                         "at": queued_at, "reply": done.reply})
                self.busy.clear()
                done.set()

    def _pc_speaks(self, source: str) -> bool:
        """Should the PC say the answer out loud? Not in Mode Tanpa Suara, not when it came from the phone set to "HP saja", and not when
        the PC's microphone caught the same sentence the phone (set to "HP saja") also heard: the user is holding
        the phone, so the answer belongs there (the phone gets the reply through the duplicate check)."""
        if getattr(config, "SILENT_EXECUTION_MODE", False):
            return False
        if source == "hp-silent":
            return False
        if source == "voice":
            try:
                import mobile_server
                return not mobile_server.phone_covers(self._queued_at)
            except Exception:
                return True
        return True

    def _heard_twice(self, text: str, source: str, queued_at: float):
        """The same spoken command that just came from the other device (the phone and the PC's microphone
        both heard the user): the earlier one ran, this one is skipped. The queue runs one at a time, so
        whichever arrived first wins however long it took."""
        if source not in ("voice", "hp", "hp-silent"):
            return None
        key = text.lower().strip(" .,!?")
        for r in reversed(self._recent):
            if r["device"] != _device(source) and abs(queued_at - r["at"]) <= 10 \
                    and difflib.SequenceMatcher(None, r["text"], key).ratio() >= 0.8:
                return r
        return None

    def _process(self, text: str, source: str):
        if source in ("brief", "brief-final"):
            return self._plan_project(text, asked=source == "brief-final")
        presence.touch()                     # talking to Digidaw = being here (also from the HUD or the phone)
        if source in ("hud", "text", "hp", "hp-silent"):
            metrics.count("perintah_hp" if source.startswith("hp") else "perintah_hud")
        try:
            import daily
            daily.note_command()
        except Exception as e:
            diag.warn_once("core.daily", "hitungan perintah harian gagal", e)
        self._last_command_at = time.time()
        try:
            self._handle(text, source)
        finally:
            notifications.clear_offer(older_than=self._last_command_at)     # (the reply may ask again) "Mau saya bacakan?" is answered by the very next command or not at all
        with performance.bind_turn(None):
            self._briefing_after_command(source)
            self._dnd_reminder(source)

    def _dnd_reminder(self, source: str):
        """Do Not Disturb left on: asked about once, after a command, when it has been on for hours. (10 Nov: switched on at 21:08 and still on the next
        morning; the morning report and every message were held back, and nothing said why.)"""
        if source not in ("voice", "hud", "text", "hp") or getattr(self, "_dnd_asking", False) or safety.has_pending():
            return
        self._dnd_asking = True

        def run():
            try:
                import pc_control
                since = pc_control.dnd_overdue()
                if not since:
                    return
                deadline = time.time() + 120
                while not self._quiet():
                    if time.time() > deadline or self.shutdown.is_set():
                        return           # (asked after a later command instead)
                    time.sleep(0.5)
                if not pc_control.dnd_overdue():
                    return               # (switched off meanwhile)
                asking = f"Mode jangan ganggu masih aktif sejak {_since_said(since)}, {T}. Mau saya matikan?"
                decline = lambda: persona._pick([f"Baik, tetap aku senyapkan dulu, {T}.", f"Oke, mode jangan ganggu tetap nyala, {T}."])
                safety.guard("mematikan mode jangan ganggu", pc_control.do_not_disturb, always=True, proactive_offer=True, asking=asking, on_cancel=decline, on=False)
                pc_control.dnd_reminded()
                if not self.announce(asking, "reminder", listen=config.FOLLOWUP_SECONDS + 5, push=False):
                    safety.cancel()
            except Exception as e:
                diag.warn_once("core.dnd", "pengingat mode jangan ganggu gagal", e)
            finally:
                self._dnd_asking = False
        threading.Thread(target=run, daemon=True, name="dnd-reminder").start()

    @staticmethod
    def _has_lamps() -> bool:
        try:
            import smarthome
            return smarthome.has_lamps()
        except Exception:
            return False

    @staticmethod
    def _kb_lamp_unfinished(clean: str) -> bool:
        """"lampu keyboard" / "rgb keyboard": keyboard backlight named without saying what to do with it."""
        low = clean.lower()
        if not KB_LAMP_BARE_RE.fullmatch(low):
            return False
        try:
            import habits
            return brain._route(habits.apply_aliases(low)) is None
        except Exception:
            return False

    @staticmethod
    def _lamp_unfinished(clean: str) -> bool:
        """"ubah lampu kamera" / "ganti lampu": the lamp is named but nothing says what it should become."""
        low = clean.lower()
        if KB_LAMP_BARE_RE.fullmatch(low) or not LAMP_BARE_RE.fullmatch(low):
            return False
        try:
            import habits
            import smarthome
            return smarthome.has_lamps() and brain._route(habits.apply_aliases(low)) is None
        except Exception:
            return False

    @staticmethod
    def _did_something() -> bool:
        """This command ran something, and none of it failed."""
        try:
            import habits
            calls = list(getattr(brain, "_calls_this_turn", []) or [])
            return bool(calls) and not any(habits.FAILED_RESULT.search(str(result)) for _, _, result in calls)
        except Exception:
            return False

    def _say_back(self, text: str, source: str, reply: str, follow: bool = True):
        if reply.startswith(safety.CONFIRMATION_TOKEN):      # (an instruction meant for the AI is never read out: 11 Nov)
            reply = persona.speak(safety.question())
        reply = persona._pronouns(reply)      # ("Belum saya tangkap" in a voice that otherwise says "aku": one way of speaking)
        events.emit("user", text=text, source=source)
        console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {reply}")
        events.emit("digidaw", text=reply)
        if self._pc_speaks(source):
            tts.speak(reply)
        if follow:
            self.open_conversation(config.FOLLOWUP_SECONDS + 5)

    def _handle(self, text: str, source: str):
        if self.brief is not None and source in ("hud", "text"):
            return self._brief_input(text)
        clean = text.strip(" .,!?")
        if notifications.offered() is not None and not safety.has_pending() and OFFER_DECLINED_RE.fullmatch(clean.lower()):
            notifications.decline_offer()    # "Mau saya bacakan?" "Tidak.": said, and heard
            self._say_back(text, source, persona._pick([f"Baik, {T}.", f"Baik, tidak apa-apa, {T}.", f"Baik, nanti saja kalau begitu, {T}.",
                                                        f"Oke, pesannya biar menunggu dulu, {T}.", f"Siap, nanti saja, {T}.",
                                                        f"Baik, bilang saja kalau mau dibacakan nanti, {T}."]), follow=False)
            return
        if notifications.offered() is not None and not safety.has_pending() and OFFER_SUMMARY_RE.fullmatch(clean.lower()):
            what = notifications.offered_reading()
            notifications.clear_offer()
            reply = notifications.summarize_notifications(
                app=what.get("app", ""),
                sender=what.get("sender", ""),
                include_read=bool(what.get("include_read")),
            )
            self._say_back(text, source, reply)
            return
        try:
            import whatsapp
            if whatsapp.composing() and not safety.has_pending():
                clean_cmd = clean.lower()
                if whatsapp.CANCEL_RE.fullmatch(clean_cmd):
                    whatsapp.stop_composing()
                    self._say_back(text, source, f"Baik, {T}, pesan tidak jadi dikirim.", follow=False)
                    return
                if not COMMAND_START_RE.match(clean) and not PAUSE_RE.fullmatch(clean) and not CLOSING_RE.fullmatch(clean):
                    reply = whatsapp.compose_answer(clean)
                    if reply.startswith(safety.CONFIRMATION_TOKEN):     # (11 Nov 14:35: "MENUNGGU_KONFIRMASI: Aksi ... Tanyakan ke user" was read out)
                        reply = persona.speak(safety.question())
                    self._say_back(text, source, reply, follow=True)
                    return
                else:
                    whatsapp.stop_composing()
        except Exception as e:
            diag.warn_once("core.whatsapp_compose", "gagal memproses draf balasan WhatsApp", e)
        if source != "voice" and is_barge_stop(clean) and not safety.has_pending():
            import alarms
            if not alarms.is_ringing():
                tts.stop()
                self.close_conversation()
                self._say_back(text, source, persona._pick([f"Baik, {T}.", "Oke, siap.", f"Oke, {T}."]), follow=False)
                return
        if source != "voice" and TEXT_ACK_RE.fullmatch(clean) and not safety.has_pending() and not self._question_open() \
                and not screen_agent.waiting() and not routines.teaching():
            # "oke" typed on the phone after an answer is a nod, not a talk (00.19 on 19 Nov the local brain answered it: "Oke, Tuan. Aku di
            # sini kapan saja kamu butuh"). By voice it gets no answer at all (on_heard); after a question it is the answer, so it goes on
            self._say_back(text, source, persona._pick([f"Siap, {T}.", f"Oke, {T}.", "Siap.", "Baik.", f"Sip, {T}.", "Oke."]), follow=False)
            return
        if EXCLAIM_RE.fullmatch(clean) and not safety.has_pending() and not self._question_open() and not routines.teaching():
            if source == "voice" and (self._unasked or self._unsure):
                self._unasked = self._unsure = False
                console.print(f"[dim]· \"{escape(clean)}\" seruan tanpa panggilan: tidak dijawab[/dim]")
                chime(up=False)
                events.set_status("idle")
                return
            self._say_back(text, source, persona.exclaimed(clean, just_answered=time.time() - persona._state["last_at"] < 30))
            return
        answered_kb_lamp = False
        if getattr(self, "_pending_kb_lamp", 0.0):
            asked_at, self._pending_kb_lamp = self._pending_kb_lamp, 0.0
            if time.time() - asked_at < 25 and not CLOSING_RE.fullmatch(clean) and not BRIEF_CANCEL_RE.fullmatch(clean):
                low = clean.lower()
                if KB_LAMP_MENU_RE.fullmatch(low):
                    text = clean = "buka menu keyboard"
                elif "keyboard" not in low.split():
                    text = clean = f"{clean} lampu keyboard" if LAMP_VERB_FIRST_RE.match(low) else f"lampu keyboard {clean}"
                answered_kb_lamp = True
                self._pending_verb = None
        answered_lamp = False
        if self._pending_lamp:
            asked_at, self._pending_lamp = self._pending_lamp, 0.0
            if time.time() - asked_at < 25 and not CLOSING_RE.fullmatch(clean) and not BRIEF_CANCEL_RE.fullmatch(clean):
                low = clean.lower()          # "merah" -> "lampu merah", "matikan" -> "matikan lampu"
                aspect = next((question for pattern, question in LAMP_ASPECTS if pattern.fullmatch(low)), None)
                if aspect:                   # "Warnanya, terang redupnya, atau suasananya?" "Terang redupnya.": the next question, not the same one
                    self._pending_lamp = time.time()
                    self._say_back(text, source, f"{aspect}, {T}?")
                    return
                if "lampu" not in low.split():     # ("Hidupkan lampu" as the answer became a lamp called "lampu lampu", 13 Nov)
                    text = clean = f"{clean} lampu" if LAMP_VERB_FIRST_RE.match(low) else f"lampu {clean}"
                answered_lamp = True
                self._pending_verb = None    # ("Nyalakan" … "lampu" … "merah" became "nyalakan lampu merah": on, but not red)
        if getattr(self, "_pending_percent", None):
            pending_pct, asked_at = self._pending_percent
            self._pending_percent = None
            low = clean.lower().strip(" .,!?")
            if time.time() - asked_at < 25 and not CLOSING_RE.fullmatch(low) and not BRIEF_CANCEL_RE.fullmatch(low):
                target_prefix = next((prefix for pat, prefix in _PERCENT_TARGET_PATTERNS if pat.fullmatch(low)), "")
                if target_prefix:
                    text = clean = f"{target_prefix} {pending_pct} persen"
        if self._pending_screen:
            asked_at, self._pending_screen = self._pending_screen, 0.0
            low = clean.lower().strip(" .,!?")
            if time.time() - asked_at < 25 and SCREEN_ANSWER_RE.fullmatch(low):
                text = clean = f"{clean} layar" if SCREEN_VERB_FIRST_RE.match(low) else f"layar {clean}"     # "matikan" -> "matikan layar"
        if not answered_lamp and LAMP_COLOUR_ONLY_RE.fullmatch(clean.lower().strip(" .,!?")) and self._has_lamps():
            self._pending_lamp = time.time()     # "warna" (10 Nov 18:27, the colour cut off): "Maaf, kurang paham" and the whole command again
            self._say_back(text, source, f"Warna apa, {T}?")
            return
        if clean.lower().strip(" .,!?") in ("tutup", "tutupin", "tutup aplikasi", "tutup lagi") and (app := self._just_opened()):
            # "Firefox" … "tutup": the app it had just opened. Asked "Tutup apa, Tuan?" four times in a row on 13 Nov 01:54
            text = clean = f"tutup {app}"
        verb = BARE_VERB_RE.fullmatch(clean.lower())
        if verb:
            if source == "voice":
                metrics.count("perintah_terpotong")      # ("Buka apa, Tuan?": mostly a command whose rest wasn't heard)
            self._pending_verb = (clean.lower(), time.time())
            said = verb.group(1).lower()
            if re.search(rf"\bke {_WS_WORD}$", said):
                prompt = persona._pick(["Workspace berapa", "Workspace berapa yang dituju", "Workspace berapa ya"])
            elif said in BARE_QUESTIONS:
                prompt = persona._pick(BARE_QUESTIONS[said])
            elif said.startswith("cari "):
                prompt = persona._pick(["Cari apa", "Mau cari apa"])
            else:
                prompt = f"{clean.capitalize()} apa"
            reply = f"{prompt}, {T}?"
            events.emit("user", text=text, source=source)
            console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {reply}")
            events.emit("digidaw", text=reply)
            if self._pc_speaks(source):
                tts.speak(reply)
            self.open_conversation(config.FOLLOWUP_SECONDS + 5)
            return
        if self._pending_verb and not answered_lamp and not answered_kb_lamp \
                and (LAMP_BARE_RE.fullmatch(clean.lower()) or KB_LAMP_BARE_RE.fullmatch(clean.lower())) \
                and time.time() - self._pending_verb[1] < 25 \
                and self._sounds_like_known_command(f"{self._pending_verb[0]} {clean}"):
            text = clean = f"{self._pending_verb[0]} {clean}"      # "Nyalakan" … "lampu": that is the whole command (it asked what the lamp should become)
            self._pending_verb = None
        if SCREEN_BARE_RE.fullmatch(clean.lower().strip(" .,!?")) and not _other_one_wanted():
            self._pending_screen = time.time()
            self._say_back(text, source, persona._pick([f"Layarnya mau diapakan, {T}? Lebih terang, lebih redup, atau dimatikan?",
                                                        f"Layar mau diatur apanya, {T}? Terang, redup, atau dimatikan?",
                                                        f"Layarnya dibuat bagaimana, {T}? Terang, redup, atau mati?"]))
            return
        if self._kb_lamp_unfinished(clean):
            if answered_kb_lamp:
                self._say_back(text, source, f"Belum saya tangkap, {T}. Misalnya lampu keyboard merah, mode pelangi, matikan, atau buka menu keyboard.", follow=False)
                return
            self._pending_kb_lamp = time.time()
            reply = persona._pick([
                f"Lampu keyboardnya mau diapakan, {T}? Nyalakan, matikan, ganti warna, ubah efek, atau buka menu keyboard?",
                f"Mau diatur bagaimana lampu keyboardnya, {T}? Warna, efek RGB, kecerahan, atau buka pengaturannya?",
                f"Lampu keyboard mau dibuat bagaimana, {T}? Matikan, ganti warna, efek pelangi, atau buka menu keyboard?",
            ])
            self._say_back(text, source, reply, follow=True)
            return
        if self._lamp_unfinished(clean):
            if answered_lamp:                # ("lahan", "keterangan": the same question three times on 6 Nov)
                self._say_back(text, source, f"Belum saya tangkap, {T}. Misalnya lampu merah, lampu 50 persen, atau lampu santai.", follow=False)
                return
            self._pending_lamp = time.time()
            reply = persona._pick([
                f"Lampunya mau diubah jadi apa, {T}? Warnanya, terang redupnya, atau suasananya.",
                f"Mau diapakan lampunya, {T}? Warna, kecerahan, atau mode suasana?",
                f"Lampu mau diatur apanya, {T}? Warna, terang redup, atau suasananya?",
                f"Lampunya dibuat bagaimana, {T}? Ganti warna, atur terang, atau pilih suasana?",
                f"Lampunya mau warna apa, seberapa terang, atau suasana apa, {T}?",
            ])
            events.emit("user", text=text, source=source)
            console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {reply}")
            events.emit("digidaw", text=reply)
            if self._pc_speaks(source):
                tts.speak(reply)
            self.open_conversation(config.FOLLOWUP_SECONDS + 5)
            return
        pct_text = clean.lower().strip(" .,!?")
        normalized_pct = text_preprocessor.normalize_command(pct_text) if pct_text.endswith(("%", "persen")) else ""
        if normalized_pct and not safety.has_pending() and not self._pending_verb and text_preprocessor.invalid_level(normalized_pct):
            self._say_back(text, source, f"Ulangi perintah dengan angka bulat dari 0 sampai 100 persen, {T}.", follow=True)
            return
        m_bare_pct = BARE_PERCENT_RE.fullmatch(normalized_pct)
        if m_bare_pct and not safety.has_pending() and not self._pending_verb and 0 <= int(m_bare_pct[1]) <= 100:
            if brain._expand_follow_up(clean) == clean:
                pct_val = int(m_bare_pct[1])
                self._pending_percent = (pct_val, time.time())
                self._say_back(text, source, f"{pct_val} persen untuk kipas, layar, atau volume, {T}?", follow=True)
                return
        if self._pending_verb:
            pending, asked_at = self._pending_verb
            self._pending_verb = None
            if time.time() - asked_at < 25 and not COMMAND_START_RE.match(clean) and not CLOSING_RE.fullmatch(clean) \
                    and not BRIEF_CANCEL_RE.fullmatch(clean):
                text = clean = f"{pending} {clean}"        # "buka" … "firefox" -> "buka firefox"
        pause = PAUSE_RE.fullmatch(clean)
        if not pause and source == "voice" and (head := SILENT_MODE_HEAD_RE.match(clean)) and len(clean.split()) <= 6 \
                and not self._sounds_like_known_command(clean):
            # "mode senyap karena tidak ada": the command, and words of a song or of someone else after it. The local brain turned the
            # notifications ON for it and read them out (13 Nov 01:46)
            pause = PAUSE_RE.fullmatch(head[0])
        if pause and source == "voice" and self._unasked and not self.paused_until:
            # "mode senyap" heard in the open conversation, without the name (17.28 on 21 Nov, right after "lampu mode santai"): Digidaw went
            # silent for 14 minutes nobody asked for. Going silent that way is asked first; "ya" does it
            minutes = self._pause_minutes(pause)
            safety.guard("mode senyap", lambda: self.pause(minutes), always=True, proactive_offer=True, asking=f"Mau aku diam dulu, {T}?",
                         on_cancel=lambda: f"Baik, aku tetap mendengarkan, {T}.")
            console.print(f"[dim]· \"{clean}\" tanpa panggilan: ditanyakan dulu[/dim]")
            self._say_back(text, source, f"Mau aku diam dulu, {T}?")
            return
        if not pause and _woke_from_sleep(clean):
            # "bangun" / "tidak jadi tidur" after "saya ingin tidur" (22.20 on 18 Nov: "Iya, aku sudah aktif kok", and the lamp and the screen
            # stayed off): what wake_up does, from the phone as well
            if self.paused_until:
                self.resume(speak=False)
            text = clean = "saya bangun"
        if not pause:
            _note_sleeper_command()
        if not pause and not self.paused_until and (RESUME_RE.fullmatch(clean) or clean.lower() == "tidak aktif") and not self._sounds_like_known_command(clean):
            # "aktif" when it isn't paused (after a reboot, 11 Nov: "kurang paham" twice, and two restarts)
            if source == "voice":
                chime(up=True)
            self._say_back(text, source, persona.speak(f"Saya aktif dan mendengarkan, {T}."))
            return
        if pause or (RESUME_RE.fullmatch(clean) and self.paused_until):
            reply = self.pause(self._pause_minutes(pause)) if pause else self.resume(speak=False, listen=(source == "voice"))
            events.emit("user", text=text, source=source)
            console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {reply}")
            events.emit("digidaw", text=reply)
            if self._pc_speaks(source):
                tts.speak(reply)
            return
        self.armed_until = 0.0
        self._awaiting_command = False
        if source in ("hud", "hp", "hp-silent"):
            console.print(f"\n[bold yellow]You ({'HP' if source.startswith('hp') else 'HUD'}):[/bold yellow] {text}")
        events.emit("user", text=text, source=source)
        events.set_status("thinking")
        if not getattr(config, "SILENT_EXECUTION_MODE", False):
            tts.prewarm()
        filler = None
        if source == "voice":
            if config.ACK_SOUND:
                ack()
            if self._filler_after() > 0 and not getattr(config, "SILENT_EXECUTION_MODE", False):
                filler = threading.Timer(self._filler_after(), self._say_filler)
                filler.daemon = True
                filler.start()
        started = time.time()
        # a long answer is spoken while the AI is still writing it (brain streams it into this)
        live = tts.LiveSpeech(shape=lambda sentence, first: persona.live_sentence(brain.fix_title(sentence), first)) \
            if config.STREAM_REPLIES and self._pc_speaks(source) else None
        brain.set_live(live)
        self._live_answer = live
        unasked, self._unasked = self._unasked, False
        unsure, self._unsure = self._unsure, False
        unasked = unasked or unsure
        brain.set_unsure_call(unsure)
        try:
            response, should_exit = self._run_with_deadline(text)
        finally:
            brain.set_unsure_call(False)
            brain.set_live(None)
            self._live_answer = None
            if filler:
                filler.cancel()
            if live is not None:
                live.close()
        route = {"local": "lokal", "gemini": "gemini"}.get(getattr(brain, "_brain_used", ""), "cepat")
        took = time.time() - started
        metrics.count(f"rute_{route}")
        performance.observe(f"proses_{route}", took)
        performance.command(route, took, list(brain._calls_this_turn), response, source)
        console.print(f"[dim]   ⏱ diproses dalam {took:.1f} dtk · {time.strftime('%d-%m %H:%M:%S')}"
                      f"{' (diucapkan sambil ditulis)' if live is not None and live.speaking() else ''}[/dim]")
        said_filler = source == "voice" and self._filler_after() > 0 and took >= self._filler_after()
        unclear = bool(response) and source == "voice" and bool(UNCLEAR_REPLY_RE.search(response))
        again = unclear and time.time() - self._unclear_at < UNCLEAR_AGAIN_SECONDS      # "Maaf, kurang jelas" … "Hmm, masih kurang jelas" … five in a row (11 Nov 21:43)
        after_unclear = source == "voice" and time.time() - self._unclear_at < UNCLEAR_AGAIN_SECONDS
        self._unclear_at = 0.0
        if (unasked or again) and response and not should_exit and unclear \
                and not (live is not None and live.speaking()) \
                and not (said_filler and COMMAND_START_RE.match(text.strip())):
            # nobody called it, and it didn't understand: mostly not meant for it ("Ya Allah dikit lagi"). A small sound is enough if it was
            console.print(f"[dim]· \"{escape(text)}\" sepertinya bukan untuk Digidaw: tidak dijawab[/dim]")
            metrics.count("lanjutan_tak_dijawab")
            if again:
                self.close_conversation()    # twice not understood: it stops listening on, the user calls when they mean it
            chime(up=False)
            events.set_status("idle")
            return
        if unclear:
            metrics.count("tidak_dipahami")
            self._unclear_at = time.time()       # (only one it said aloud counts: the next one in a row gets no answer)
        if after_unclear and response and not unclear and not should_exit and not (live is not None and live.speaking()) \
                and self._did_something() and not response.rstrip().endswith("?") and not response.lower().startswith(("maaf", "gagal")) \
                and random.random() < UNDERSTOOD_SHARE:
            # it said "kurang jelas", the user said it again, and this time it worked: said like a person who understood at last
            rest = re.sub(r"^(?:Oke|Siap|Baik|Beres|Sip),\s+", "", response)
            response = f"{persona.understood_now()} {rest[:1].upper()}{rest[1:]}"
        hushed = self._hushed_at >= started    # "cukup" while it worked on this: the answer is on the screen, and that's enough
        if live is not None and live.speaking() and (live.covered or not response):
            if response:
                console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {response}")
                events.emit("digidaw", text=response, brain=getattr(brain, "_brain_used", "") or "")
            live.wait(timeout=180)             # (already being said: wait for the end before listening again)
        elif response:
            if live is not None and live.speaking():
                live.wait(timeout=180)         # a part was said early; the reply changed after it (a question)
            console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {response}")
            events.emit("digidaw", text=response, brain=getattr(brain, "_brain_used", "") or "")
            if self._pc_speaks(source) and not hushed:     # (the phone reads it out itself when it is the one to answer)
                spoken = _for_speech(response)
                rapid = time.time() - self._last_command[1] < 12
                if not safety.has_pending() and workflow.brief_voice(text, rapid):
                    spoken = workflow.spoken_result(spoken, brain._calls_this_turn)
                tts.speak(spoken)
            elif getattr(config, "SILENT_EXECUTION_MODE", False) and not hushed:
                # In Mode Tanpa Suara, show a crisp Hyprland OSD toast so the user gets immediate silent feedback
                # (skip redundant toast for set_silent_mode which already displayed its own toggle toast).
                ran_tools = [c[0] for c in (brain._calls_this_turn or [])]
                if "set_silent_mode" not in ran_tools:
                    if unclear:
                        _silent_osd(f'Tidak dipahami: "{text[:55]}"', level="warn", ms=1800)
                    elif response.lower().startswith(("gagal", "error", "maaf")):
                        _silent_osd(response, level="warn", ms=1800)
                    else:
                        _silent_osd(response, level="ok", ms=1500)
        events.set_status("idle")
        if should_exit:
            if brain.consume_restart():
                self.restart_requested = True
                events.emit("shutdown", restart=True)
            self.shutdown.set()
            return
        question = brain.memory_question(text) if response and self._hushed_at < started else ""
        if question:
            console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {question}")
            events.emit("digidaw", text=question)
            if self._pc_speaks(source):
                tts.speak(question)
        # let the user reply naturally ("ya", "yang kedua", ...) without saying "Digidaw" again
        if safety.has_pending():
            self.open_conversation(config.FOLLOWUP_SECONDS + 15)
        elif source == "voice" and config.CONVERSATION_MODE and not brain.started_background_job() and not self.paused_until:
            extra = 3 if config.NATURAL_TURN and (question or (response or "").rstrip().endswith("?")) else 0
            self.open_conversation(config.FOLLOWUP_SECONDS + extra)
        if self._pending_verb and source == "voice" and not safety.has_pending():
            self.open_conversation(config.FOLLOWUP_SECONDS + 5)
        if routines.teaching() and source == "voice":
            self.open_conversation(routines.LISTEN_SECONDS)     # the next step of a routine, without calling again

    def _run_with_deadline(self, text: str) -> tuple[str, bool]:
        """Run the brain on a helper thread so one stuck request (network, a hanging app) can never
        freeze Digidaw: after COMMAND_TIMEOUT_SECONDS it apologises and is ready for the next command."""
        box = {}
        turn = performance.current_turn()

        def run():
            com_init()
            try:
                with performance.bind_turn(turn):
                    box["result"] = brain.process_command(text)
            except Exception as e:
                box["error"] = e

        worker = threading.Thread(target=run, daemon=True, name="digidaw-command")
        worker.start()
        import protocols
        deadline = time.time() + config.COMMAND_TIMEOUT_SECONDS
        while worker.is_alive() and time.time() < deadline:
            worker.join(0.5)
            routine = protocols.running()
            if routine:                          # a routine opening its apps one workspace at a time takes longer, and that is no hang
                deadline = max(deadline, routine["at"] + ROUTINE_TIMEOUT_SECONDS)       # (19.38 on 20 Nov: "mode gabut" cut off at 40 s,
        if worker.is_alive():                                                            # "sepertinya jaringan sedang lambat")
            routine = protocols.running()
            brain.cancel_current()               # it may not open / close / type anything after this answer
            console.print(f"[bold red]   ⚠ perintah \"{text}\" melebihi {config.COMMAND_TIMEOUT_SECONDS} dtk, dilewati[/bold red]")
            if routine:
                return persona._pronouns(f"Rutinitas {routine['key']} terlalu lama, {T}; langkah yang tersisa saya hentikan."), False
            return f"Maaf {T}, jawabannya terlalu lama, sepertinya jaringan sedang lambat. Coba sekali lagi, ya.", False
        if "error" in box:
            console.print(f"[dim red]Error: {box['error']}[/dim red]")
            return f"Maaf {T}, terjadi kesalahan: {box['error']}", False
        return box["result"]

    @staticmethod
    def _filler_after() -> float:
        """Seconds until "Sebentar." when nothing has been said yet. A lamp that answers late, a headset connecting, the news being
        fetched: 15% of commands took over 1.2 s before anything was heard (log of 5-16 Nov), and silence that long reads as "not heard"."""
        quick = getattr(config, "QUICK_ACK_SECONDS", 0) or 0
        slow = config.THINKING_FILLER_SECONDS or 0
        return min(quick, slow) if quick > 0 and slow > 0 else quick or slow

    def _say_filler(self):
        """The answer is taking a while (web search, slow network): let the user know. Not once it is being written: it will be heard in a moment."""
        if getattr(config, "SILENT_EXECUTION_MODE", False):
            return
        if self._live_answer is not None and self._live_answer.raw:
            return
        if self.busy.is_set() and not tts.is_speaking() and not tts.filler_said_within(30):
            tts.speak_filler(FILLERS[int(time.time()) % len(FILLERS)])
            if self.busy.is_set():
                events.set_status("thinking")

    # ───────────────────────── loops ─────────────────────────

    def console_loop(self, prompt: bool = True):
        while not self.shutdown.is_set():
            try:
                text = console.input("\n[bold yellow]Anda:[/bold yellow] ") if prompt else input()
            except (EOFError, KeyboardInterrupt):
                self.shutdown.set()
                break
            text = text.strip()
            if text:
                self.submit(text, "text").wait()

    _last_command_at = 0.0           # the last command that was handled (a welcome back isn't said after one)
    _loop_tick = 0.0                # the listening loop's last turn (systemd's watchdog asks alive())

    def alive(self, max_silence: float = 60) -> bool:
        """Is Digidaw still working? The listening loop turns every 0.2 s; not running at all (no microphone, still
        starting) counts as alive, only a loop that stopped turning doesn't."""
        return not self._loop_tick or time.time() - self._loop_tick < max_silence

    def voice_loop(self):
        stt.stt_engine.on_connectivity = self._connectivity
        stt.stt_engine.needs_full_text = lambda: (self._accepts_unaddressed() or self.brief is not None
                                                  or bool(events.state.get("dictation"))
                                                  or time.time() < getattr(self, "_paused_call_until", 0.0))
        stt.stt_engine.media_playing = lambda: config.MEDIA_WORDS_WITHOUT_WAKE and media.is_playing()
        stt.stt_engine.on_wake_hint = self.wake_hint
        stt.stt_engine.on_wake_unconfirmed = self.wake_unconfirmed
        stt.stt_engine.choose_guess = hearing.best_guess
        stt.stt_engine.on_phrase_for_us = tts.prewarm
        name_spotter.spotter.on_spot = lambda _score, _at: (not self.is_paused() and not self.mic_muted() and tts.prewarm())
        if not stt.start_background(self.on_heard, self.mic_muted):
            console.print("[bold red]Mikrofon tidak bisa dipakai untuk mendengarkan terus-menerus.[/bold red]")
            if sys.stdin is None:          # no console: the HUD is the only input
                return self.shutdown.wait()
            return self.console_loop()
        aec.start(self._barge_phrase)      # Digidaw can be interrupted while it talks
        import local_stt
        local_stt.preload()
        threading.Thread(target=name_spotter.spotter.start, daemon=True, name="name-spotter-load").start()
        voiceprint.start()
        mind.start()
        assist.start()
        try:
            from digidaw import obsidian_brain
            obsidian_brain.start_auto_sync()
        except Exception:
            pass
        next_health = time.time() + 600
        try:
            while not self.shutdown.is_set():
                self._loop_tick = time.time()
                self._update_windows()
                if time.time() > next_health:
                    next_health = time.time() + 600
                    self.log_health()
                time.sleep(0.2)
        finally:
            stt.stop_background()

    def log_health(self):
        """One line every 10 minutes: makes slowdowns after long use easy to diagnose from the log."""
        import psutil
        import llm
        proc = psutil.Process()
        ai = ", ".join(f"{m.replace('gemini-', '')}:{v['used']}" + (f"(rest {v['resting']}s)" if v["resting"] else "")
                       + ("(x)" if v["retired"] else "") for m, v in llm.status().items())
        import alarms
        waiting = " ".join(sorted(i["time"] for i in alarms._items if i["kind"] == "alarm"))
        rss_mb = proc.memory_info().rss / 2**20
        # Gently return fragmented CTranslate2/glibc pages to the OS when idle and RSS is elevated
        if rss_mb >= 1400 and not tts.is_speaking() and not getattr(self, "_busy", False):
            try:
                import local_stt
                local_stt._trim_heap()
                rss_mb = proc.memory_info().rss / 2**20
            except Exception:
                pass
        console.print(f"[dim]♥ health {time.strftime('%H:%M')} | threads {threading.active_count()} | "
                      f"RAM {rss_mb:.0f} MB | antrean suara {stt.stt_engine._phrases.qsize()} | "
                      f"{f'alarm {waiting} | ' if waiting else ''}AI/menit {ai}[/dim]")

    def on_heard(self, text: str, started: float, ended: float):
        """Called by the recognition thread for every phrase, in the order it was spoken."""
        if self.shutdown.is_set():
            return
        if events.state["dictation"]:
            self._dictate(text)
            return
        if self.brief is not None:
            self._brief_input(text)
            return

        if wake_echo(text):
            return                     # "Digidaw, digidaw, digidaw…" heard in music or noise
        if time.time() - self._hushed_at < HUSH_REPEAT_SECONDS and BARGE_STOP_RE.fullmatch(_spoken_plainly(text)):
            return                     # "cukup... cukup": it stopped at the first, the second must not pause the music too
        addressed, command, loose = detect_wake(text)
        if addressed and not loose and text in getattr(stt.stt_engine, "offline_heard", ()):
            loose = True               # (offline, Whisper writes its prompt's "Digidaw" in front of anything: stt._offline_text)
        if after_misheard_name(command) != command:
            command = after_misheard_name(command)
            text = command if not addressed else text
        if not addressed and (time.time() < self.armed_until or self.in_followup()) and sounds_like_call(text) \
                and not safety.has_pending() and not self._question_open() and not self._lamp_answer(text) \
                and not self._sounds_like_known_command(text):
            console.print(f"[dim]· \"{text}\" dianggap panggilan \"Digidaw\" (salah dengar)[/dim]")
            addressed, command, loose = True, "", False
        if addressed and command.lower().strip(" .,!?") in ("restart", "mulai ulang", "muat ulang", "reboot") and \
                re.search(r"\b(?:restart|mulai ulang|muat ulang|reboot)\W+digidaw\b", text, re.IGNORECASE):
            command = "restart digidaw"      # "restart Digidaw": the name is the object here, not only the call (before the check below:
                                             # "mulai ulang" there was "a stray word before the call", and nothing happened, 20 Nov)
        if addressed and not loose and command and stray_before_call(text, command):
            command = ""               # "book Digidaw": a stray word, then the call
        if self.is_paused():
            # Strict Mode Senyap & Boot Standby: NEVER wake on bare "Digidaw", spotter false positives, or ordinary commands!
            # Only explicit "Digidaw aktif" (one-breath or two-breath "Digidaw" ... "aktif") wakes Digidaw, plus sleep/bedside rules when asleep.
            p_voice, _ = self._voice(started, ended)
            mine_ok = not voiceprint.not_mine(p_voice)
            said = (command if addressed else text).strip(" .,!?")
            # A groggy morning voice in bed scores slightly lower than daytime speech: allow >=0.20 on explicit sleep-wake words
            sleep_wake_voice_ok = mine_ok or (_sleeping() and p_voice is not None and p_voice >= 0.20 and _woke_from_sleep(said))
            in_paused_wait = not addressed and started < getattr(self, "_paused_call_until", 0.0) and sleep_wake_voice_ok
            ok_call = (addressed and (not loose or sleep_wake_voice_ok)) or in_paused_wait
            if getattr(self, "_boot_dormant", False):
                if ok_call and said and BOOT_WAKE_RE.fullmatch(said) and mine_ok:
                    self._paused_call_until = 0.0
                    console.print(f"[bold yellow]Anda:[/bold yellow] {said}  [dim](diaktifkan dari siaga awal)[/dim]")
                    self.resume(speak=True, listen=True)
                elif ok_call and not said and mine_ok:
                    self._paused_call_until = time.time() + config.WAKE_LISTEN_SECONDS
                else:
                    self._paused_call_until = 0.0
                    if addressed and said:
                        console.print('[dim]· belum aktif: ucapkan "Digidaw aktif" terlebih dahulu[/dim]')
                        now_d = time.time()
                        if now_d - getattr(self, "_dormant_osd_at", 0.0) >= 15.0:
                            self._dormant_osd_at = now_d
                            _silent_osd('Siaga awal — ucapkan "Digidaw aktif"', level="alert", ms=1800) if getattr(config, "SILENT_EXECUTION_MODE", False) else _desktop_osd('Siaga awal — ucapkan "Digidaw aktif"', color="rgb(a78bfa)", ms=1800)
                return
            if ok_call and said and _woke_from_sleep(said) and sleep_wake_voice_ok:
                self._paused_call_until = 0.0
                console.print(f"[bold yellow]Anda:[/bold yellow] {said}  [dim](bangun setelah tidur)[/dim]")
                self.resume(speak=False)          # "Digidaw, saya bangun" / "Digidaw, aktif" after "saya ingin tidur": lamp & screen too
                self.submit("saya bangun", source="voice")
            elif ok_call and said and RESUME_RE.fullmatch(said) and mine_ok:
                self._paused_call_until = 0.0
                console.print(f"[bold yellow]Anda:[/bold yellow] {said}  [dim](diaktifkan kembali dari mode senyap)[/dim]")
                self.resume(speak=True, listen=True)
            elif ok_call and said and _bedside(said) and mine_ok:
                self._paused_call_until = 0.0
                console.print(f"[bold yellow]Anda:[/bold yellow] {said}  [dim](dari tempat tidur, Digidaw tetap istirahat)[/dim]")
                self.submit(said, source="voice")  # "Digidaw, matikan musik" with the music on after "saya ingin tidur"
                _bedside_music(said)
            elif ok_call and not said and mine_ok:
                # Bare "Digidaw" in Mode Senyap: quietly allow "... aktif" in the next breath, WITHOUT waking or chiming!
                self._paused_call_until = time.time() + config.WAKE_LISTEN_SECONDS
            else:
                self._paused_call_until = 0.0
                if addressed and said:
                    console.print('[dim]· mode senyap aktif: diabaikan (ucapkan "Digidaw aktif" untuk mengaktifkan)[/dim]')
            return
        import alarms
        if not addressed and not alarms.is_ringing() and self._media_word(text):
            return                     # (while an alarm rings, "stop" is for the alarm)
        was_loose_alias = addressed and loose
        if addressed and loose and command and not (ARMED_COMMAND_RE if _alias_first(text) else COMMAND_START_RE).match(command):
            addressed = False          # "…lagi dong" at the end of someone's sentence
        if not addressed and own_echo(text):
            console.print(f"[dim]· terdengar: {len(text.split())} kata (diabaikan — suara Digidaw sendiri)[/dim]")
            metrics.count("gema_sendiri")
            return
        if self._hushed_at and 1.0 < self._hushed_at - ended <= 30.0:
            return                     # recorded right before the user said "cukup"/"stop": don't run stale pre-hush audio
        if not addressed and self._doubted_at and ended <= self._doubted_at:
            return                     # the very phrase the chime answered (Whisper: "Digidaw"), not what comes next
        if not addressed and self._early_armed_at and ended <= self._early_armed_at:
            self._early_armed_at = 0.0
            return                     # the same, when Google's other guess confirmed the name but its first was "lagi": that is no command
        armed_loose = self._armed_loose and self._in_wait(started)
        # Whose voice it is (voiceprint.py) is asked where Digidaw already doubts: an alias instead of the name, a phrase after a call that
        # wasn't sure, a phrase without the name while the conversation is open, or non-command speech during a voice-triggered wait
        # (23-24 Nov: bystander chatter at 0.21-0.29 slipped past an armed wait when _armed_loose was False and even played YouTube at 01:21).
        # A sure call or a known command or an Esc/hotkey press is still obeyed.
        voice, voice_vector = self._voice(started, ended)
        voice_armed_unknown = (not addressed and self._in_wait(started) and getattr(self, "_ting_how", "suara") == "suara"
                               and not self._sounds_like_known_command(text))
        doubtful = (was_loose_alias or (addressed and loose)
                    or (not addressed and (armed_loose or voice_armed_unknown or (self.in_followup() and time.time() >= self.armed_until))))
        if doubtful and voiceprint.not_mine(voice) and not safety.has_pending() and not self._question_open() and not alarms.is_ringing():
            if addressed and time.time() < self.armed_until:
                self._armed_loose = True       # (the laptop had already chimed for it: what follows has to be a command)
            console.print(f"[dim]· terdengar: {self._overheard(text, started, ended)} (diabaikan — bukan suara {T}, kemiripan {voice:.2f})[/dim]")
            metrics.count("bukan_suara_tuan")
            events.emit("heard", text=text, ignored=True)
            return
        if not addressed and armed_loose and not safety.has_pending() and not self._question_open() and not self._sounds_like_command(text):
            # the call wasn't sure and this isn't a command either: chatter, or a command badly heard. One such phrase
            # is forgiven (it made the user call again, twice in one evening); a second one ends the wait
            if self._loose_rejected:
                self.armed_until = 0.0
            self._loose_rejected = True
            console.print(f"[dim]· terdengar: {self._overheard(text, started, ended)} (diabaikan — dipanggil dengan nama mirip, "
                          f"kalimatnya tidak seperti perintah)[/dim]")
            metrics.count("dibuang_nama_mirip")
            events.emit("heard", text=text, ignored=True)
            return
        if not addressed and self._followup_only is not None and self.in_followup() \
                and time.time() >= self.armed_until and not safety.has_pending() \
                and not self._followup_only.fullmatch(text.strip(" .,!?").lower()):
            # after "Mau saya bacakan?" only an answer counts: a TV or people talking nearby is not a command
            console.print(f"[dim]· terdengar: {len(text.split())} kata (diabaikan — bukan jawaban)[/dim]")
            return
        if not addressed and self._scrap_after_answer(text):
            # the conversation stays open after an answer, and a lone word in it is mostly the name misheard: "hijau"
            # turned the lamp green. (The phone's listening has the same rule: classify_call.)
            console.print(f"[dim]· terdengar: {self._overheard(text, started, ended)} (diabaikan — bukan perintah)[/dim]")
            metrics.count("dibuang_satu_kata")
            return
        if not addressed and self._video_after_answer(text, started, ended):
            return
        if not addressed and not self._accepts_unaddressed(started):
            detail = self._overheard(text, started, ended)
            console.print(f"[dim]· terdengar: {detail} (diabaikan — panggil \"Digidaw\" dulu; "
                          f"{time.time() - ended:.1f} dtk setelah selesai bicara)[/dim]")
            metrics.count("terdengar_diabaikan")
            events.emit("heard", text=text, ignored=True)
            return
        if not addressed and (why := self._why_listening(started)):
            console.print(f"[dim]· tanpa panggilan, diterima: {why}[/dim]")
        if not command:            # just "Digidaw" — the command follows in the next phrase
            if not loose:
                self._learn_voice(voice_vector, voice)      # the name clearly said: this is what the user sounds like
            if not loose:              # a call that wasn't sure (the name detector on a TV's voices, 11 Nov evening: three "Selamat datang kembali" with the
                presence.touch("command")   # messages' summary said to an empty room); the command that follows is what shows the user is here
            if loose and len(text.split()) > 3:
                return                 # an alias inside a longer sentence isn't a call
            # (no spoken "Ya, Tuan? Lampu sudah saya nyalakan kembali." here: on 18 Nov it filled the seconds the user had for the
            # command after the chime, behind a "Sebentar.", and the command was lost; the lamp is seen, and the chime answers the call)
            if self._early_armed_at and time.time() - self._early_armed_at < 10 and self._awaiting_command:
                self.armed_until = time.time() + config.WAKE_LISTEN_SECONDS   # already chimed (wake_hint)
                # the laptop itself read "Digidaw" (Google wrote "digital"): a sure call. Heard by the name detector alone it stays unsure: what
                # follows has to look like a command. On the evening of 11 Nov the user's talk with others was answered "Maaf, kurang jelas" a dozen
                # times ("gimana sih", "ya Allah"), until Digidaw was switched off; of 298 such calls 39% led to a command
                loose = loose and self._early_by_sound
            else:
                self.arm()
            self._early_armed_at = 0.0
            self._armed_loose = loose
            return
        # Not a sure call: Google didn't write the name. Only the name detector heard it ("Siapa yang dapat", "ya Allah", "gimana What
        # happened to you": each answered on 14 Nov), or an alias came first, or the chime was doubted, or a lone non-command word
        # followed the name ("Digidaw Allah" from "ya Allah" on 16 Nov). A command still runs; what isn't understood then gets no
        # "Maaf, kurang paham" and no Gemini (a dozen on 14 Nov, two of them 12.7 s at Gemini)
        lone_word = len(command.strip(" .,!?").split()) == 1 and not self._in_wait(started) \
            and not self._sounds_like_command(command) and not BARE_VERB_RE.fullmatch(command.strip(" .,!?").lower())
        unsure_call = bool(addressed and (loose or lone_word) and command) or bool(not addressed and armed_loose)
        sure_voice = bool(addressed and not loose) or bool(not addressed and not armed_loose and self._in_wait(started))
        self._armed_loose = False
        self._doubted_at = 0.0
        if CLOSING_RE.fullmatch(command.strip(" .,!?")) and not safety.has_pending() and not screen_agent.waiting() \
                and not routines.teaching():
            self.close_conversation()   # "terima kasih" / "sudah": end the conversation
            reply = persona.speak(f"Sama-sama, {T}." if THANKS_RE.search(command) else f"Baik, {T}.")
            console.print(f"[bold yellow]Anda:[/bold yellow] {command}")
            console.print(f"[bold cyan]DIGIDAW:[/bold cyan] {reply}")
            events.emit("user", text=command, source="voice")
            events.emit("digidaw", text=reply)
            tts.speak(reply)
            return
        if (ACK_RE.fullmatch(command.strip(" .,!?")) or BARE_ANSWER_RE.fullmatch(command.strip(" .,!?"))
                or (not addressed and time.time() >= self.armed_until and EXCLAMATION_RE.fullmatch(command.strip(" .,!?")))) \
                and not safety.has_pending() and not self._question_open() and self._followup_only is None \
                and not screen_agent.waiting() and not routines.teaching():
            # "oke" after an answer needs none: the local brain made one up ("Setelah selesai, aku akan bilang siap"); the same for a "tidak" or "ya" to nothing Digidaw asked,
            # or a spontaneous exclamation ("Oh my God", "astaga") spoken in passing during the open follow-up window
            console.print(f"[dim]· \"{command}\": tidak perlu dijawab[/dim]")
            metrics.count("oke_tanpa_jawaban")
            self.close_conversation()
            return

        last_text, finished_at = self._last_command
        if command.lower() == last_text and started < finished_at:
            console.print(f"[dim]· \"{command}\" sudah diproses, diabaikan[/dim]")
            return

        console.print(f"[bold yellow]Anda:[/bold yellow] {command}  "
                      f"[dim](dikenali {time.time() - ended:.1f} dtk setelah selesai bicara"
                      f"{f'; suara {voice:.2f}' if voice is not None else ''})[/dim]")
        if voice is not None:
            metrics.timing("kemiripan_suara_perintah", max(0.0, voice))
        if sure_voice and self._sounds_like_known_command(command):
            self._learn_voice(voice_vector, voice)          # called by name, and a command Digidaw knows: the user's voice
        metrics.count("perintah_suara")
        performance.observe("dikenali", time.time() - ended)
        if self._awaiting_command and time.time() < self.armed_until + 2:
            metrics.count("ting_berhasil")
            self._awaiting_command = self._ting_undone = False       # (the chime's outcome is counted once)
        elif addressed:
            metrics.count("panggilan_langsung")
        self._unasked = not addressed and time.time() >= self.armed_until and not self._question_open() and not safety.has_pending() and not routines.teaching()
        self._unsure = unsure_call and not self._question_open() and not safety.has_pending() and not routines.teaching()
        if self._unsure:
            metrics.count("panggilan_belum_pasti")
        with performance.bind_turn(performance.VoiceTurn(ended)):
            self.submit(command, "voice").wait()

    def _dictate(self, text: str):
        import system_control
        if any(p in text.lower() for p in DICTATION_STOP):
            events.set_dictation(False)
            chime(up=False)
            reply = f"Mode dikte selesai, {T}."
            events.emit("digidaw", text=reply)
            tts.speak(reply)
            return
        system_control.type_text(text + " ")
        events.emit("user", text=text, source="dictation")
