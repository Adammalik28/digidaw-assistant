"""
Voice output.

Engine chain: Microsoft Edge neural voices (British "Ryan" for English, "Ardi" for Indonesian)
-> Google gTTS -> offline Windows SAPI (espeak-ng on Linux).

Speed matters here:
- The Edge voice is *streamed*: playback starts as soon as ~0.25 s of audio has arrived instead of
  after the whole sentence is downloaded.
- Connections to the Edge service are sometimes reset instantly by the network; such failures take
  ~0.1 s, so they are retried a few times before falling back to another engine.
- Long replies are split into sentences; later sentences are downloaded while the first one plays.
- Short phrases are cached, so frequent replies play instantly.

Speech can be interrupted with stop(), and before/after hooks let the media engine "duck" other
apps' audio while DIGIDAW talks.
"""
import io
import os
import re
import glob
import time
import uuid
import queue
import random
import ctypes
import asyncio
import collections
import contextlib
import hashlib
import socket
import threading
import unicodedata
import urllib.parse
import subprocess
from concurrent.futures import Future
from pathlib import Path

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
# Digidaw's voice under its own name in PipeWire / PulseAudio, not "python3.12": the volume the sound server remembers
# per name was shared with every other Python program, so one that ended while ducked left Digidaw at 9 % (no voice).
os.environ.setdefault("SDL_AUDIO_DEVICE_APP_NAME", "Digidaw")
import pygame

import config
from digidaw import performance
import metrics
import storage
import events

# pygame.mixer.music.pause() and unpause() wait for SDL's audio lock while holding Python's GIL. Whoever has that lock may
# be waiting for the GIL just then: the sound thread when a sound ends, Sound(file=<a Python object>) at every read. Then
# nothing in Digidaw runs any more: on 6 Nov at 16:26 it stood still for 110 s until systemd's watchdog killed it (core
# dump; tests/test_more_use.py reproduces it). ctypes lets go of the GIL while it waits, and these two are all that freeze:
# every other pygame call used here was stress-tested next to the same decoding and ending sounds.
_sdl_mixer_lib = None


def _sdl_mixer():
    global _sdl_mixer_lib
    if _sdl_mixer_lib is None:
        found = glob.glob(os.path.join(os.path.dirname(pygame.__file__), "..", "pygame.libs", "libSDL2_mixer*"))
        try:
            _sdl_mixer_lib = ctypes.CDLL(os.path.realpath(found[0])) if found else False
        except OSError:
            _sdl_mixer_lib = False
    return _sdl_mixer_lib


def _pause_music():
    lib = _sdl_mixer()
    lib.Mix_PauseMusic() if lib else pygame.mixer.music.pause()


def _resume_music():
    lib = _sdl_mixer()
    lib.Mix_ResumeMusic() if lib else pygame.mixer.music.unpause()


def _pause_channels():
    lib = _sdl_mixer()
    lib.Mix_Pause(-1) if lib else pygame.mixer.pause()


def _resume_channels():
    lib = _sdl_mixer()
    lib.Mix_Resume(-1) if lib else pygame.mixer.unpause()


def _decoded(mp3: bytes) -> bytes:
    """The sound of an MP3 (or the part of one that has arrived). From a file in memory, not a Python object: SDL decodes
    with its audio lock held, and each read through Python needs the GIL as well, for as long as that takes."""
    if not pygame.mixer.get_init():
        pygame.mixer.init(frequency=MIXER_FREQ, size=-16, channels=2, buffer=MIXER_BUFFER)
    if not hasattr(os, "memfd_create"):
        return pygame.mixer.Sound(file=io.BytesIO(mp3)).get_raw()
    fd = os.memfd_create("digidaw-suara")
    try:
        left = memoryview(mp3)
        while left:
            left = left[os.write(fd, left):]
        return pygame.mixer.Sound(file=f"/proc/self/fd/{fd}").get_raw()
    finally:
        os.close(fd)


_REAL_DECODED = _decoded
_EDGE_MP3_FRAME_BYTES = 144
_EDGE_MP3_OVERLAP_FRAMES = 12


def _decode_stream_slice(mp3: bytearray, pcm_done: int, freq: int, channels: int) -> tuple[bytes, int]:
    """Decode only the unplayed tail (+ 12 warmup frames) of Edge's 24 kHz 48 kbps mono CBR MP3 stream (O(1) per chunk
    instead of O(N^2) full-buffer re-decoding). Zeroes side_info on the first 2 warmup frames while chaining their
    262-byte reservoir so libmpg123 starts cleanly with zero warnings and <= 1 LSB difference."""
    pcm_per_frame = 576 * (freq // 24000) * channels * 2 if freq % 24000 == 0 else 0
    if (
        _decoded is _REAL_DECODED
        and pcm_per_frame > 0
        and len(mp3) >= 4 * _EDGE_MP3_FRAME_BYTES
        and mp3[0] == 0xFF
        and (mp3[1] & 0xFE) == 0xF2
        and mp3[0:3] == mp3[_EDGE_MP3_FRAME_BYTES:_EDGE_MP3_FRAME_BYTES + 3] == mp3[2 * _EDGE_MP3_FRAME_BYTES:2 * _EDGE_MP3_FRAME_BYTES + 3]
        and pcm_done >= 24 * pcm_per_frame
    ):
        done_frames = pcm_done // pcm_per_frame
        start_frame = max(0, done_frames - _EDGE_MP3_OVERLAP_FRAMES)
        byte_off = start_frame * _EDGE_MP3_FRAME_BYTES
        if start_frame > 0 and byte_off + 3 * _EDGE_MP3_FRAME_BYTES <= len(mp3) and mp3[byte_off:byte_off + 3] == mp3[0:3]:
            sl = bytearray(mp3[byte_off:])
            sl[4:13] = b"\x00" * 9
            sl[_EDGE_MP3_FRAME_BYTES + 4] = 131
            sl[_EDGE_MP3_FRAME_BYTES + 5 : _EDGE_MP3_FRAME_BYTES + 13] = b"\x00" * 8
            return _decoded(bytes(sl)), start_frame * pcm_per_frame
    return _decoded(bytes(mp3)), 0


AUDIO_DIR = config.AUDIO_DIR
CACHE_DIR = AUDIO_DIR / "cache"
CACHE_DIR.mkdir(parents=True, mode=0o700, exist_ok=True)
CACHE_MAX_CHARS = 90
MIXER_FREQ = 48000            # 2x Edge's 24 kHz (exact integer upsample) and native 48 kHz of PipeWire / Bluetooth A2DP
MIXER_BUFFER = 4096           # samples (~85 ms at 48 kHz): smooths out Bluetooth / Wi-Fi jitter without micro-underruns
MIXER_IDLE_SECONDS = 60.0     # suspend SDL audio thread (SDLAudioP2) after 60 s of silence; wakes in <5 ms on next sound
STREAM_START_SECONDS = 0.30   # of a short sentence in hand before it starts: saves 100 ms on first word
STREAM_CHUNK_SECONDS = 0.50   # subsequent streamed slices (0.15 s caused ~7 Sound transitions + memfd re-decodes/sec, starving Bluetooth)


def _prosody(text: str):
    """Slight lift for questions, slower reading for dense numeric replies."""
    rate, pitch = config.EDGE_RATE, config.EDGE_PITCH
    if config.NATURAL_TURN:
        if text.rstrip().endswith("?") and re.fullmatch(r"[+-]?\d+Hz", pitch):
            pitch = f"{int(pitch[:-2]) + 2:+d}Hz"
        if len(re.findall(r"\d+", text)) >= 4 and re.fullmatch(r"[+-]?\d+%", rate):
            rate = f"{max(-50, int(rate[:-1]) - 5):+d}%"
    return rate, pitch


def _stream_buffer_seconds(text_len: int) -> tuple[float, float]:
    """Adaptive (start_seconds, chunk_seconds): short sentences start at 0.30 s, while long coalesced paragraphs
    pre-buffer 0.55-0.80 s so uneven mid-sentence Edge packets don't cause audible stalls."""
    if text_len > 150:
        return 0.80, 0.70
    if text_len > 75:
        return 0.55, 0.60
    return STREAM_START_SECONDS, STREAM_CHUNK_SECONDS
STALL_SECONDS = 0.1           # the voice ran dry for this long: heard. Logged, and counted as suara_tersendat
GAP_SECONDS = 0.4             # waiting this long for the next sentence's recording: heard as well (suara_jeda)
CACHE_MAX_FILES = 12000       # ~10 KB each; frequent replies then always play instantly
CACHE_MAX_MB = 180            # byte cap beside the file count: keeps ~10k+ cached replies while preventing unbounded disk growth
EDGE_MAX_ATTEMPTS = 2       # avoid burst reconnect storms that trigger Edge's 5-6 s rate-limit tar-pit
# ONE VOICE. Both local voices are a woman's (measured 17 Nov: Piper 262 Hz, gTTS 268 Hz; Ardi 110 Hz), so every sentence given to them
# is heard as "the voice turned into a woman". From 13 Nov the fallback took over as soon as Edge seemed slow (after 3 s, or at once
# when the last sentences had been slow), and 19-26% of all answers came in the woman's voice (2-7% before), some of them changing in
# the middle of an answer. Now Ardi is waited for: asked again over a fresh connection when the first try is slow, a "Sebentar." in his
# own voice (from the cache) when nothing is heard yet, and the local voice only when Edge gives no sound at all (no internet).
EDGE_FIRST_AUDIO_DEADLINE = 10.2  # ArdiNeural cold synthesis on 150-240 char batches can take 6.5-8.5 s; offline fails in <0.5 s
# nothing from the primary connection after this long: ask over one fresh connection (must stay < EDGE_FIRST_AUDIO_DEADLINE / 2)
EDGE_HEDGE_AFTER = 3.0
STREAM_IDLE_GIVE_UP = 4.5         # only give up on a missing turn.end after 4.5 s of total silence (0.6 s cut off mid-sentence pauses!)
STREAM_GROUP_CHARS = 280          # coalesce adjacent uncached sentences in speak()/speak_live() so multi-sentence replies stream in one breath
IPV6_DEAD_COOLDOWN = 21600        # 6 hours: skip broken IPv6 globally across EdgeLink and _race_stream (survives idle & sleep)
_ipv6_dead_until = {"at": 0.0}
WAIT_WORD_AFTER = 2.0             # nothing heard of an answer after this long: a short "Sebentar." in the same voice
WAIT_WORD_GAP = 45                # ...at most once in this many seconds (core's own "Sebentar." counts): 4 in 10 sentences was too many
WAIT_WORDS = [f"Sebentar, {config.USER_TITLE}.", "Sebentar.", f"Satu momen, {config.USER_TITLE}.",
              "Sebentar ya.", "Tunggu sebentar.", "Cek dulu ya."]   # (core.FILLERS: <= 3 words, kept in the cache)
# An answer is said in one voice: the voice it began in. When Edge gives no sound for a sentence in the middle of an answer in Ardi's
# voice (even asked again over a fresh connection), the rest isn't said in the woman's fallback voice (14.45 on 18 Nov, in the middle of
# the news): Ardi says this, from the cache, and "ulangi" says the whole answer again.
CUT_SHORT = [f"Maaf, {config.USER_TITLE}, suaranya terputus. Bilang ulangi kalau mau dengar lagi."]
# the fallback voice starts making the sentence this long before the deadline, so that it is ready at the deadline (4.7-6.8 s of silence
# before "Suhu CPU 47 derajat" and three other answers on 12-13 Nov, when it only began then)
EDGE_FALLBACK_HEAD_START = EDGE_FIRST_AUDIO_DEADLINE - 1.5
# How long the next sentence of an answer is waited for after the one before it ended (it was 30 s once, and without end for an answer
# still being written: "Nah, sudah balik, Tuan." ... 30 s of silence, 13 Nov 13:22). After that it is asked for once more, in the same voice.
NEXT_SENTENCE_WAIT = 9.0
NEXT_SENTENCE_EDGE_TIMEOUT = 15.0
PROACTIVE_PRELOAD_TIMEOUT = 6.5            # tighter cap for silent pre-synthesis so a cold/failing Edge socket never double-waits 25 s
PREFETCH_FIRST_TIMEOUT = 7.5      # > 4.6-6.5 s real ArdiNeural synthesis latency, still < NEXT_SENTENCE_WAIT (9.0 s)
IPV6_PROBE_TIMEOUT = 7.0          # dead IPv6 fails in ws_connect (<=2.8 s) or CLOSE; never abort healthy 4.6-6.5 s ArdiNeural synthesis
FIRST_PIECE_CHARS = 85            # keeps normal 55-85 char sentences in one smooth breath while still splitting 120+ char forecasts
LONG_SENTENCE_CHARS, LONG_PIECE_CHARS = 130, 100
EDGE_BREAK_SECONDS = 20           # after an Edge failure, sentences skip Edge briefly...
EDGE_PROBE_EVERY = 3              # ...first recovery probe fires fast after 3 s (then backs off on repeat failures)
EDGE_PROBE_MAX_SECONDS = 90       # cap exponential probe backoff during prolonged Edge outages
EDGE_BREAK_MAX_SECONDS = 120      # cap circuit-breaker open window on repeated consecutive outages
PIPER_MODEL = config.BASE_DIR / "models" / "piper" / "id_ID-news_tts-medium.onnx"   # local Indonesian voice
PIPER_MODEL_EN = config.BASE_DIR / "models" / "piper" / "en_GB-alan-medium.onnx"   # local British English voice

ID_WORDS = {
    "tuan", "saya", "selamat", "apakah", "bisa", "adalah", "ini", "itu", "dan", "di", "ke",
    "dari", "yang", "tidak", "ya", "sudah", "lagi", "buka", "cari", "kunci", "mati", "suara",
    "jam", "hari", "sekarang", "ada", "apa", "halo", "terima", "kasih", "bagaimana", "sistem",
    "sedang", "akan", "untuk", "dengan", "baik", "sudah", "memutar", "membuka", "menit", "pukul",
    "baterai", "anda", "sampai", "jumpa", "siap", "maaf", "dibatalkan", "tersimpan", "catatan",
    "sebentar", "satu", "momen", "proses",
}


ID_STARTS = {"oke", "siap", "baik", "beres", "cuaca", "alarm", "timer", "volume", "tab", "jendela", "lagu", "musik",
             "hai", "hmm", "wah", "aduh", "waduh", "iya", "tidak", "belum", "ini", "itu", "sekarang", "semua", "kecerahan"}
EN_WORDS = {"the", "is", "are", "was", "were", "you", "your", "i", "i'm", "my", "me", "we", "it", "it's", "this",
            "that", "with", "for", "of", "to", "and", "a", "an", "in", "on", "what", "how", "why", "have", "has", "be",
            "will", "can", "do", "does", "not", "please", "here", "there", "sir", "good", "morning", "evening",
            "playing", "opening", "closing", "done", "sure", "okay", "thanks", "thank", "hello"}
ID_AFFIX = re.compile(r"^(?:me|mem|men|meng|meny|ber|ter|di|ke|pe|pem|pen|peng)\w{3,}|\w{3,}(?:kan|nya|lah|an)$")


def is_indonesian(text: str) -> bool:
    """Indonesian unless the text is clearly English: Digidaw mostly speaks Indonesian, and an Indonesian sentence
    read by the English voice ("Beres, Firefox ditutup.") sounds far worse than the reverse. Names and titles
    ("Arctic Monkeys - Do I Wanna Know?") inside an Indonesian sentence don't make it English."""
    words = re.findall(r"[a-zA-Z']+", text.lower())
    if not words:
        return True
    if words[0] in ID_WORDS or ID_AFFIX.match(words[0]) or words[0] in ID_STARTS:
        return True             # "Memutar Arctic Monkeys - Do I Wanna Know?": an Indonesian sentence with a title in it
    indonesian = sum(1 for w in words if w in ID_WORDS or ID_AFFIX.match(w))
    english = sum(1 for w in words if w in EN_WORDS)
    return not (english >= 2 and english > indonesian * 1.5)


def clean_for_speech(text: str) -> str:
    """Remove things that sound awful when read aloud (markdown, URLs, full file paths, emoji)."""
    text = re.sub(r"(?<=\d)\s*[*×]\s*(?=\d)", " kali " if is_indonesian(text) else " times ", text)
    text = text.replace("*", "").replace("#", "").replace("`", "")
    text = re.sub(r"https?://\S+", "tautan", text)
    text = re.sub(r"[A-Za-z]:\\[^\s,;]*", lambda m: Path(m.group(0).rstrip(".")).name or "folder", text)
    text = re.sub(r"(?<![\w/])(?:~|/(?:home|mnt|media|tmp|usr|opt|etc|var|run))/[^\s,;]*",
                  lambda m: Path(m.group(0).rstrip(".")).name or "folder", text)
    if is_indonesian(text):
        text = speakable(text)          # before the symbol clean-up below: it needs "°"
    text = "".join(ch for ch in text if unicodedata.category(ch) not in ("So", "Cs", "Co"))
    return re.sub(r"\s+", " ", text).strip()


# ───────────────── how Indonesian text is said out loud ─────────────────
# The voice reads "0:02" as "pukul nol dua", "81/100" as "delapan ratus satu seratus" and "01.43" as "satu koma empat
# tiga"; these rewrite such text into what a person would actually say.
_UNITS = [(r"(\d)\s?GB\b", r"\1 giga"), (r"(\d)\s?MB\b", r"\1 mega"), (r"(\d)\s?TB\b", r"\1 tera"),
          (r"(\d)\s?GHz\b", r"\1 gigahertz"), (r"(\d)\s?km/jam\b", r"\1 kilometer per jam"), (r"(\d)\s?km/h\b", r"\1 kilometer per jam"),
          (r"(\d)\s?km\b", r"\1 kilometer"), (r"(\d)\s?kg\b", r"\1 kilogram"), (r"(\d)\s?cm\b", r"\1 senti")]
_ABBREV = [(r"\bdll\b\.?", "dan lain-lain"), (r"\bdsb\b\.?", "dan sebagainya"), (r"\byg\b", "yang"),
           (r"\btdk\b", "tidak"), (r"\bdgn\b", "dengan"), (r"\butk\b", "untuk"), (r"\bvs\.?\b", "lawan"),
           (r"\b(feat|ft)\.", r"\1"), (r"\bkm/jam\b", "kilometer per jam"), (r"&", " dan ")]
_LAUGH = re.compile(r"[,.]?\s*\b(?:he){2,}\b|\b(?:ha){2,}\b|\bwk(?:wk)+\b", re.IGNORECASE)


def _clock(m: re.Match) -> str:
    """'pukul 05.00' -> 'pukul 5'; '16.45' -> '16 lewat 45'."""
    word, hour, minute = m[1] or "", int(m[2]), int(m[3])
    said = f"{hour}" if minute == 0 else f"{hour} lewat {minute}"
    return f"{word + 'jam ' if word.strip().lower() == 'alarm' else word}{said}"


def _duration(m: re.Match) -> str:
    """A media position '4:44' -> '4 menit 44 detik', '0:02' -> '2 detik'."""
    minutes, seconds = int(m[1]), int(m[2])
    parts = ([f"{minutes} menit"] if minutes else []) + ([f"{seconds} detik"] if seconds or not minutes else [])
    return " ".join(parts)


def speakable(text: str) -> str:
    # Indonesian phone numbers: "+62 896-7236-0211" / "+6281234567890" / "0896-7236-0211"
    def _clean_phone(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if digits.startswith("62"):
            digits = "0" + digits[2:]
        parts = [digits[i:i + 4] for i in range(0, len(digits), 4)]
        prefix = "" if (m.start() > 5 and "nomor" in text[m.start() - 6:m.start()].lower()) else "nomor "
        return f"{prefix}{' '.join(parts)}"

    text = re.sub(r"(?:\+62\s*|08)\d{1,3}[-.\s]?\d{3,5}[-.\s]?\d{3,5}\b", _clean_phone, text)
    for pattern, word in _ABBREV + _UNITS:
        text = re.sub(pattern, word, text)
    # clock times: after pukul/jam/alarm, or HH.MM / HH:MM with a two-digit minute
    text = re.sub(r"((?:pukul|jam|alarm|sampai|hingga|sejak|mulai) )?\b([01]?\d|2[0-3])[.:]([0-5]\d)\b(?![.,]?\d)",
                  lambda m: _clock(m) if (m[1] or len(m[0]) >= 4) and not re.match(r"\d:\d\d$", m[0]) else m[0], text,
                  flags=re.IGNORECASE)
    text = re.sub(r"\bmenit (?=\d{1,3}:[0-5]\d\b)", "", text)                       # "menit 0:02 dari 4:44"
    text = re.sub(r"\b(\d{1,3}):([0-5]\d)\b", _duration, text)                       # media positions
    text = re.sub(r"\b(\d+)\s?/\s?(10|100)\b", r"\1 dari \2", text)                 # scores: 81/100
    text = re.sub(r"\b(\d+)\s?/\s?(\d+)\b", r"\1 per \2", text)
    if re.search(r"\d\s*=\s*-?\d", text):                                               # a calculation
        text = re.sub(r"(?<=\d)\s+-\s+(?=\d)", " kurang ", text)
        text = re.sub(r"(?<=\d)\s*=\s*(?=-?\d)", " sama dengan ", text)
    text = re.sub(r"(?<=\d)\s*\+\s*(?=\d)", " tambah ", text)                            # "10 + 300"
    text = re.sub(r"(?<![\w])\+\s?(\d)", r"\1", text)                                  # "+21°C" -> "21"
    text = re.sub(r"(?<![\w])-\s?(\d+(?:[.,]\d+)?)\s?°", r"minus \1°", text)
    text = re.sub(r"\s?°\s?C\b", " derajat", text).replace("°", " derajat")
    text = re.sub(r"\s+[—–]\s+|[—–]", ", ", text)                                        # dashes = a short pause
    text = re.sub(r"\s+-\s+", ", ", text)                                                 # "Dewa 19 - Kangen"
    text = re.sub(r"[\u2190-\u21ff\u2b00-\u2bff]", "", text)                             # arrows (wind direction)
    text = _LAUGH.sub("", text)
    text = re.sub(r"\s+([,.!?])", r"\1", text)
    text = re.sub(r"([,.!?])\1+", r"\1", text)
    text = re.sub(r"([?!])\.", r"\1", text)
    return re.sub(r"\s{2,}", " ", text).strip(" ,")


_SALUTATIONS = "|".join(sorted({
    "tuan", "sir", "bos", "boss", "kak", "mas", "mbak", "pak", "bu",
    *((config.USER_TITLE.strip().lower(),) if getattr(config, "USER_TITLE", "") else ()),
}, key=len, reverse=True))
# Never split right before a trailing salutation (", Tuan." / ", Sir.") or inside single-letter initials ("B.J. Habibie")
CLAUSE_RE = re.compile(rf"(?<=[,;:])\s+(?=(?!(?:{_SALUTATIONS})[.!?](?:\s|$))\S)", re.IGNORECASE)
SENTENCE_SPLIT_RE = re.compile(r"(?<!\b[A-Z]\.)(?<=[.!?])\s+(?=\S)")
JOINING_WORD_RE = re.compile(r"\s+(?=(?:dan|yang|karena|tetapi|tapi|namun|atau|untuk|dengan|sehingga|agar|supaya|ketika|saat|jika|kalau|dari)\s)")
SHORTEST_PIECE = 15
SHORTEST_BEFORE_JOIN = 25         # "Presiden Indonesia | dari yang pertama..." is no place to breathe


def _at_joining_words(clause: str, most: int) -> list[str]:
    parts, rest = [], clause
    while len(rest) > most:
        cuts = [m.start() for m in JOINING_WORD_RE.finditer(rest) if SHORTEST_BEFORE_JOIN <= m.start() <= most]
        if not cuts:
            break
        parts.append(rest[:cuts[-1]])
        rest = rest[cuts[-1]:].lstrip()
    return parts + [rest]


def in_clauses(sentence: str, most: int = FIRST_PIECE_CHARS) -> list[str]:
    """A long sentence as pieces that end where a person would breathe: at sentences/commas (never before ', Tuan.'), or before a joining word."""
    pieces: list[str] = []
    for sub in SENTENCE_SPLIT_RE.split(sentence):
        for clause in CLAUSE_RE.split(sub):
            for part in _at_joining_words(clause, most):
                if pieces and len(pieces[-1]) + len(part) < most:
                    pieces[-1] += " " + part
                else:
                    pieces.append(part)
    if len(pieces) > 1 and len(pieces[-1]) < SHORTEST_PIECE:      # ", Tuan." doesn't stand alone
        # (not `pieces[-2] += " " + pieces.pop()`: that stores after the pop, one place off. With two pieces it raised,
        # and the reply was never said, 6 Nov 15:26; with three it lost the first and said the middle one twice)
        tail = pieces.pop()
        pieces[-1] += " " + tail
    return pieces


_edge_warned = {"at": 0.0}
EDGE_WARN_EVERY = 600        # seconds between two warnings about the Edge voice


def note_edge_failure(error: Exception):
    """The Edge voice failed and the robotic fallback voice will speak: say why (once in a while), on the console
    and the HUD. A 403 means Microsoft changed its service and edge-tts must be updated."""
    if time.time() - _edge_warned["at"] < EDGE_WARN_EVERY:
        return
    _edge_warned["at"] = time.time()
    text = str(error)
    if "403" in text:
        hint = ("Suara Edge ditolak server (403): Microsoft mengubah layanannya. Perbarui edge-tts: "
                "uv pip install --python ~/.local/share/digidaw/venv/bin/python -U edge-tts")
    else:
        hint = f"Suara Edge gagal ({type(error).__name__}: {text[:80]}); sementara memakai suara cadangan."
    print(f"[TTS] {hint}")
    events.emit("alert", text=hint, level="warning")


class EdgeLink:
    """Warm HTTP/TLS/DNS session for Edge TTS with clean single-turn WebSockets.

    Microsoft's Edge TTS server closes each WebSocket right after `Path:turn.end` (and closes idle pre-opened sockets
    after ~1.5 s), while also tar-pitting bursts of >2 rapid WebSockets for 4-6 s. Keeping a warm ClientSession +
    5-minute DNS cache (without burning dummy 'Ya.' WebSockets on prewarm, and automatically pinning IPv4 when an ISP's
    IPv6 route blackholes audio) delivers first audio in ~0.4-0.6 s reliably."""

    IDLE_CLOSE = 300         # keep DNS/TLS connector warm for 5 min across normal conversation pauses
    STALE_SESSION_SECONDS = 45.0   # refresh connector after 45 s idle so NAT/Azure half-open sockets never stall ws_connect
    IPV4_FALLBACK_SECONDS = 21600

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name="edge-link").start()
        self.session = None
        self.session_family = 0
        self.ws = None
        self.warm = False
        self.last_used = 0.0
        self.warming = None
        self._ipv4_until = 0.0
        self._lock = asyncio.Lock()
        asyncio.run_coroutine_threadsafe(self._idle_closer(), self.loop)

    def is_warm(self) -> bool:
        return (self.warm and self.session is not None and not self.session.closed
                and time.time() - self.last_used < min(self.STALE_SESSION_SECONDS, self.IDLE_CLOSE))

    async def _close(self):
        ws, session = self.ws, self.session
        self.ws = self.session = None
        self.warm = False
        for thing in (ws, session):
            if thing is not None:
                with contextlib.suppress(Exception):
                    await thing.close()

    async def _ensure_session(self, family: int):
        stale = self.last_used > 0.0 and (time.time() - self.last_used) >= self.STALE_SESSION_SECONDS
        if self.session is not None and not self.session.closed and self.session_family == family and not stale:
            return
        old = self.session
        self.session = None
        if old is not None:
            with contextlib.suppress(Exception):
                await old.close()
        import aiohttp
        kw = {"happy_eyeballs_delay": 0.15} if family == 0 else {}
        connector = aiohttp.TCPConnector(
            family=family,
            ttl_dns_cache=300,
            keepalive_timeout=20,
            enable_cleanup_closed=True,
            **kw,
        )
        self.session = aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=2.5, sock_read=None),
        )
        self.session_family = family

    async def _warm_dns(self):
        async with self._lock:
            if self.is_warm():
                return
            from edge_tts.constants import WSS_URL
            use_v4 = time.time() < max(self._ipv4_until, _ipv6_dead_until["at"])
            family = socket.AF_INET if use_v4 else 0
            await self._ensure_session(family)
            parsed = urllib.parse.urlparse(WSS_URL)
            host, port = parsed.hostname, parsed.port or 443
            if host and self.session is not None:
                try:
                    await self.session.connector._resolve_host(host, port)
                except Exception:
                    with contextlib.suppress(Exception):
                        await self.loop.getaddrinfo(host, port, type=socket.SOCK_STREAM, family=family)
            self.warm = True
            self.last_used = time.time()

    async def _synth_once(self, family: int, text: str, voice: str, on_chunk, first_timeout: float, should_stop=None):
        import aiohttp
        from edge_tts import communicate as C
        from edge_tts.drm import DRM
        from edge_tts.constants import WSS_URL, SEC_MS_GEC_VERSION, WSS_HEADERS
        await self._ensure_session(family)
        performance.used("Edge TTS")
        ws = await asyncio.wait_for(self.session.ws_connect(
            f"{WSS_URL}&ConnectionId={C.connect_id()}&Sec-MS-GEC={DRM.generate_sec_ms_gec()}"
            f"&Sec-MS-GEC-Version={SEC_MS_GEC_VERSION}",
            compress=15, headers=DRM.headers_with_muid(WSS_HEADERS), ssl=C._SSL_CTX), 2.5)
        self.ws = ws
        try:
            await ws.send_str(
                f"X-Timestamp:{C.date_to_string()}\r\nContent-Type:application/json; charset=utf-8\r\n"
                "Path:speech.config\r\n\r\n"
                '{"context":{"synthesis":{"audio":{"metadataoptions":{"sentenceBoundaryEnabled":"true",'
                '"wordBoundaryEnabled":"false"},"outputFormat":"audio-24khz-48kbitrate-mono-mp3"}}}}\r\n')
            rate, pitch = _prosody(text)
            tc = C.TTSConfig(voice, rate, "+0%", pitch, "SentenceBoundary")
            await ws.send_str(C.ssml_headers_plus_data(C.connect_id(), C.date_to_string(),
                                                       C.mkssml(tc, C.escape(C.remove_incompatible_characters(text)))))
            got_audio = False
            while True:
                msg = await asyncio.wait_for(ws.receive(), first_timeout if not got_audio else 5.5)
                if msg.type == aiohttp.WSMsgType.BINARY:
                    header_length = int.from_bytes(msg.data[:2], "big")
                    _, data = C.get_headers_and_data(msg.data, header_length)
                    if data:
                        got_audio = True
                        on_chunk(data)
                    if should_stop and should_stop():
                        raise InterruptedError     # the rest of this answer would arrive on the socket: drop it
                elif msg.type == aiohttp.WSMsgType.TEXT:
                    if "Path:turn.end" in msg.data:
                        break
                else:
                    raise ConnectionError(f"koneksi suara tertutup ({msg.type.name})")
            if not got_audio:
                raise ConnectionError("tidak ada audio dari Edge")
        finally:
            if self.ws is ws:
                self.ws = None
            with contextlib.suppress(Exception):
                await ws.close()

    async def _run(self, text, voice, on_chunk, first_timeout, should_stop):
        async with self._lock:
            if should_stop and should_stop():
                raise InterruptedError("suara dihentikan")
            emitted = False

            def tracked_chunk(data: bytes):
                nonlocal emitted
                emitted = True
                on_chunk(data)

            use_v4 = time.time() < max(self._ipv4_until, _ipv6_dead_until["at"])
            family = socket.AF_INET if use_v4 else 0
            probe_timeout = min(first_timeout, IPV6_PROBE_TIMEOUT) if family == 0 else first_timeout
            attempt_t0 = time.monotonic()
            try:
                await self._synth_once(family, text, voice, tracked_chunk, probe_timeout, should_stop)
            except InterruptedError:
                raise
            except Exception:
                elapsed = time.monotonic() - attempt_t0
                if not emitted and not (should_stop and should_stop()):
                    if family == 0:
                        # IPv6 route accepted TCP/TLS then stalled or closed without audio: pin IPv4 globally and retry at once
                        until = time.time() + max(self.IPV4_FALLBACK_SECONDS, IPV6_DEAD_COOLDOWN)
                        self._ipv4_until = until
                        _ipv6_dead_until["at"] = until
                        await self._synth_once(socket.AF_INET, text, voice, tracked_chunk, first_timeout, should_stop)
                    elif family == socket.AF_INET and elapsed < min(4.2, first_timeout * 0.70):
                        # Microsoft Edge backend occasionally closes a socket early (~2.8 s NoAudioReceived / CLOSE):
                        # refresh session and retry once over a clean IPv4 socket before falling back to Piper.
                        await self._close()
                        await asyncio.sleep(0.06)
                        rem = max(3.5, first_timeout - elapsed)
                        await self._synth_once(socket.AF_INET, text, voice, tracked_chunk, rem, should_stop)
                    else:
                        raise
                else:
                    raise
            self.warm = True
            self.last_used = time.time()

    def stream(self, text: str, voice: str, on_chunk, first_timeout: float = 3.0, should_stop=None, timeout=20):
        """Speak over a fresh WebSocket on the warm session (blocking). Raises if it doesn't work: the caller falls back."""
        future = asyncio.run_coroutine_threadsafe(
            self._run(text, voice, on_chunk, first_timeout, should_stop), self.loop)
        try:
            return future.result(timeout)
        except TimeoutError:
            # A blocking wait timing out does not cancel the coroutine or release its session lock.
            future.cancel()
            raise

    def prewarm(self):
        """Warm the HTTP session + DNS cache in the background without opening dummy Edge WebSockets."""
        if self.is_warm() or (self.warming and not self.warming.done()):
            return
        self.warming = asyncio.run_coroutine_threadsafe(self._warm_dns(), self.loop)

    async def _idle_closer(self):
        while True:
            await asyncio.sleep(10)
            if self.session is not None and not self._lock.locked() and time.time() - self.last_used > self.IDLE_CLOSE:
                await self._close()


def _recording_ready(path: Path) -> bool:
    try:
        return path.stat().st_size > 0
    except OSError:
        return False


def _write_edge_audio(path: Path, chunks: list[bytes]):
    """Publish a complete recording at once, even when another thread is reading the same cache key."""
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
    try:
        tmp.write_bytes(b"".join(chunks))
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _voice_of(path) -> str:
    """'edge' for a recording in Ardi's voice, 'fallback' for Piper's and Google's."""
    path = Path(path)
    if path.parent == CACHE_DIR:
        return "fallback" if path.suffix == ".wav" else "edge"
    made = re.match(r"speech_(edge|piper|gtts)_", path.name)
    if made:
        return "edge" if made[1] == "edge" else "fallback"
    return "fallback" if path.suffix == ".wav" else "edge"


class _PiperFallback:
    """One speculative recording. The playback thread either takes it or arranges its cleanup."""

    def __init__(self, text: str, got_audio: threading.Event, synthesize, stop: threading.Event):
        self.text = text
        self._wake = got_audio
        self._needed = threading.Event()
        self._result: Future = Future()

        def run():
            path = AUDIO_DIR / f"speech_piper_{uuid.uuid4().hex[:12]}.wav"
            ready = False
            try:
                # Edges that fail immediately should never incur the speculative delay.
                if self._wake.wait(EDGE_FALLBACK_HEAD_START) and not self._needed.is_set():
                    return
                if stop.is_set():
                    return
                synthesize(text, path)
                ready = path.stat().st_size > 0
            except Exception:
                pass  # normal fallback chain handles a missing or broken local voice
            finally:
                if not ready:
                    with contextlib.suppress(OSError):
                        path.unlink(missing_ok=True)
                self._result.set_result(path if ready else None)

        threading.Thread(target=run, daemon=True, name="tts-fallback-ready").start()

    def discard(self):
        def cleanup(result):
            path = result.result()
            if path is not None:
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)

        self._wake.set()
        # Also runs if synthesis finishes after playback has already moved on.
        self._result.add_done_callback(cleanup)

    def take(self, stop: threading.Event) -> Path | None:
        self._needed.set()
        self._wake.set()
        deadline = time.monotonic() + 8
        while not stop.is_set() and time.monotonic() < deadline:
            try:
                return self._result.result(timeout=0.05)
            except TimeoutError:
                continue
        self.discard()
        return None


class NeuralVoice:
    _answer_voice = None                  # (class defaults: the tests make engines without __init__)
    _answer_cut = False
    _paused = False
    edge_down_until = 0.0
    _edge_clean_streak = 0
    link = None
    prefetch_link = None
    _piper = None
    _piper_en = None

    def __init__(self):
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._proc = None
        self._channel = None
        self._speak_count = 0
        self.speaking = False
        self.last_activity = 0.0          # last moment audio was coming out of the speakers
        self.before_speak = None          # hooks set by main (media ducking)
        self.after_speak = None
        self.first_audio_delay = None
        self._spoken_at = 0.0
        self._answer_start = None
        self._buffer_extra = 0.
        self.voice_since = 0.0            # when this answer's first sound came out of the speakers
        self.saying = ""                  # the pieces being said now (what the microphone may hear of itself)
        self._paused = False              # it holds its breath while it checks whether someone said "cukup"
        self._saying_filler = False       # "Sebentar, Tuan.": gives way as soon as the answer is there
        self._proactive = False           # proactive alerts pre-synthesize silently and never blurt "Sebentar."
        self._answer_voice = None         # the voice this answer is said in (_begin_answer)
        self._answer_cut = False
        self.link = EdgeLink()
        self.prefetch_link = EdgeLink()   # second kept WebSocket for background clause prefetch (no connection storms)
        self.edge_down_until = 0.0        # circuit breaker: Edge failed, don't make every sentence wait for it
        self._edge_clean_streak = 0
        self._edge_fail_streak = 0
        self._recent_fallbacks: collections.deque[float] = collections.deque(maxlen=24)
        self._recent_stalls: collections.deque[float] = collections.deque(maxlen=24)
        self._piper = None
        self._piper_en = None
        self._piper_lock = threading.Lock()
        self._mixer_lock = threading.Lock()
        self._probing = False
        self.last_activity = time.time()
        self._init_mixer()
        if PIPER_MODEL.exists() or PIPER_MODEL_EN.exists():
            self.preload_fallback()
        try:
            import scheduler
            scheduler.once("tts-startup-prune", 25.0, lambda: self._prune_cache(force=True), async_io=True)
            if os.environ.get("SDL_AUDIODRIVER") != "dummy":
                scheduler.every("tts-mixer-idle", 30.0, self._check_idle_mixer, async_io=False)
        except Exception:
            pass

    def _init_mixer(self):
        lock = getattr(self, "_mixer_lock", None)
        ctx = lock if lock is not None else contextlib.nullcontext()
        with ctx:
            try:
                if not pygame.mixer.get_init():
                    pygame.mixer.init(frequency=MIXER_FREQ, size=-16, channels=2, buffer=MIXER_BUFFER)
            except Exception as e:
                print(f"[Pygame Init Warning] {e}")

    def _suspend_mixer(self) -> bool:
        """Close SDL audio device when idle so SDLAudioP2 + PipeWire graph sleep completely (0% audio CPU while silent)."""
        if os.environ.get("SDL_AUDIODRIVER") == "dummy":
            return False
        lock = getattr(self, "_mixer_lock", None)
        ctx = lock if lock is not None else contextlib.nullcontext()
        with ctx:
            if self.speaking or self._paused or self._lock.locked() or not pygame.mixer.get_init():
                return False
            try:
                if pygame.mixer.get_busy() or pygame.mixer.music.get_busy():
                    return False
                import sys as _sys
                ld = _sys.modules.get("linux_desktop")
                if ld is not None and hasattr(ld, "_tone_sounds"):
                    ld._tone_sounds.clear()
                self._channel = None
                pygame.mixer.quit()
                return True
            except Exception:
                return False

    def _check_idle_mixer(self):
        if not self.speaking and not self._paused and time.time() - self.last_activity >= MIXER_IDLE_SECONDS:
            self._suspend_mixer()

    # ── state helpers used by the voice loop ──
    def is_speaking(self) -> bool:
        return self.speaking

    def spoke_since(self, t: float) -> bool:
        return self.speaking or self.last_activity >= t

    def voice_seconds(self) -> float:
        """How long this answer has been coming out of the speakers."""
        return time.time() - self.voice_since if self.speaking and self.voice_since else 0.0

    def is_audible(self, tail: float = 0.3) -> bool:
        """True while DIGIDAW's voice (or its room echo) can reach the microphone."""
        return self.speaking or time.time() - self.last_activity < tail

    def pause(self):
        """Hold the voice where it is (aec.py: someone may be saying "cukup", and over Digidaw's voice not even Google can read it)."""
        if not self.speaking or self._paused:
            return
        self._paused = True
        try:
            _pause_music()
            _pause_channels()
        except Exception:
            pass

    def resume(self):
        """Go on from where it was held."""
        if not self._paused:
            return
        try:
            _resume_music()
            _resume_channels()
        except Exception:
            pass
        # Clear _paused AFTER SDL resumes audio: Mix_ResumeMusic releases the GIL while waiting for SDL's audio lock,
        # and pygame.mixer.music.get_busy() returns False while paused (clearing _paused first made _play() exit early!).
        self._paused = False

    def _wait_while_paused(self):
        while self._paused and not self._stop.is_set():
            time.sleep(0.03)

    def stop(self):
        """Interrupt current speech immediately."""
        if self.speaking or self._lock.locked():
            self._stop.set()
        self._paused = False
        try:
            pygame.mixer.music.stop()
            if self._channel:
                self._channel.stop()
        except Exception:
            pass
        if self._proc and self._proc.poll() is None:
            self._proc.kill()

    # ── synthesis ──
    def _voice_for(self, text: str) -> str:
        if "Multilingual" in config.EDGE_VOICE_ID:      # one voice for both languages: Digidaw sounds like one person
            return config.EDGE_VOICE_ID
        return config.EDGE_VOICE_ID if is_indonesian(text) else config.EDGE_VOICE_EN

    def _cache_path(self, text: str, engine: str) -> Path:
        if engine == "piper":
            model = self._piper_model_for(text)
            key = f"piper|{model.name if model else 'none'}|{self._piper_length_scale()}|{text}"
            return CACHE_DIR / f"{hashlib.md5(key.encode('utf-8')).hexdigest()}.wav"
        rate, pitch = _prosody(text)
        key = f"{engine}|{self._voice_for(text)}|{rate}|{pitch}|{text}"
        return CACHE_DIR / f"{hashlib.md5(key.encode('utf-8')).hexdigest()}.mp3"

    def _edge(self, text: str, connector=None):
        import edge_tts
        performance.used("Edge TTS")
        rate, pitch = _prosody(text)
        return edge_tts.Communicate(text, self._voice_for(text), rate=rate, pitch=pitch,
                                    connector=connector, connect_timeout=5, receive_timeout=15)

    async def _race_stream(self, text: str, on_chunk, stoppable: bool = True, cancel=None, single_socket: bool = False):
        """Fetch Edge audio over a fresh connection. When `single_socket=True` (used for hedging while `self.link`
        already holds one socket), opens at most one fresh IPv4/dual-stack WebSocket so total concurrency stays <=2
        and avoids Microsoft Edge's burst tar-pit."""
        import socket
        import aiohttp
        state = {"winner": None}
        tasks: list[asyncio.Task] = []

        def aborted() -> bool:
            return bool((stoppable and self._stop.is_set()) or (cancel is not None and cancel.is_set()))

        async def attempt(family, tries: int) -> bool:
            for _ in range(tries):
                if aborted():
                    return False
                try:
                    kw = {"happy_eyeballs_delay": 0.15} if family == 0 else {}
                    stream = self._edge(text, aiohttp.TCPConnector(family=family, **kw)).stream()
                    async with contextlib.aclosing(stream):
                        async for chunk in stream:
                            if aborted():
                                raise InterruptedError("suara dihentikan")
                            if chunk["type"] != "audio":
                                continue
                            if state["winner"] is None:
                                state["winner"] = family
                                for t in tasks:
                                    if t is not asyncio.current_task():
                                        t.cancel()   # the other path lost the race
                            on_chunk(chunk["data"])
                    if state["winner"] == family:
                        return True
                except asyncio.CancelledError:
                    raise
                except Exception:
                    if state["winner"] == family:
                        raise   # broke in the middle of the sentence: can't restart cleanly
                if state["winner"] is not None or aborted():
                    return False
                await asyncio.sleep(0.05)
            return False

        v6_dead = time.time() < _ipv6_dead_until["at"]
        if single_socket:
            # Primary link already holds 1 socket: hedge sequentially on IPv4 (at most 1 socket at a time, 2 sequential tries)
            tasks.append(asyncio.create_task(attempt(socket.AF_INET, 2)))
        else:
            if not v6_dead:
                tasks.append(asyncio.create_task(attempt(socket.AF_INET6, EDGE_MAX_ATTEMPTS)))
            tasks.append(asyncio.create_task(attempt(socket.AF_INET, 2)))
        results = await asyncio.gather(*tasks, return_exceptions=True)
        if not single_socket and not v6_dead and state["winner"] == socket.AF_INET and results and results[0] is not True:
            _ipv6_dead_until["at"] = time.time() + IPV6_DEAD_COOLDOWN
        for result in results:
            if isinstance(result, Exception) and not isinstance(result, asyncio.CancelledError):
                raise result
        if aborted():
            raise InterruptedError("suara dihentikan")
        if not any(r is True for r in results):
            raise ConnectionError("layanan suara Edge tidak terjangkau")

    def _synth_edge(self, text: str, path: Path, timeout: float = 20, use_link: bool | None = True, stoppable: bool = True):
        chunks: list[bytes] = []
        try:
            if not stoppable or use_link is None:
                raise LookupError
            link = self.link if use_link else self.prefetch_link
            first_timeout = PREFETCH_FIRST_TIMEOUT
            if isinstance(link, EdgeLink):
                self._synth_edge_hedged(link, text, chunks.append, first_timeout=first_timeout, timeout=timeout)
            else:
                link.stream(text, self._voice_for(text), chunks.append, first_timeout=first_timeout,
                            should_stop=self._stop.is_set, timeout=timeout)
        except InterruptedError:
            raise
        except Exception:
            if stoppable and self._stop.is_set():
                raise InterruptedError("suara dihentikan") from None
            chunks.clear()
            asyncio.run(asyncio.wait_for(self._race_stream(text, chunks.append, stoppable), timeout))
        if stoppable and self._stop.is_set():
            raise InterruptedError("suara dihentikan")
        if not chunks:
            raise ConnectionError("tidak ada audio dari Edge")
        _write_edge_audio(path, chunks)

    def _synth_edge_hedged(self, link: EdgeLink, text: str, on_chunk, first_timeout: float, timeout: float):
        """Fetch a prefetched sentence on `link`, and if zero audio has arrived after EDGE_HEDGE_AFTER, hedge on one
        single IPv4 socket so a stalled prefetch doesn't cause a 7-9 s gap between sentences."""
        lock = threading.Lock()
        winner = {"which": None}
        ended = {"link": threading.Event(), "fresh": threading.Event()}
        errors: dict[str, BaseException] = {}
        cancel = threading.Event()

        def aborted() -> bool:
            return bool(self._stop.is_set() or cancel.is_set())

        def sink(which: str):
            def put(data: bytes):
                if aborted():
                    return
                with lock:
                    if winner["which"] is None:
                        winner["which"] = which
                    mine = winner["which"] == which
                if mine:
                    on_chunk(data)
            return put

        def by_link():
            try:
                link.stream(text, self._voice_for(text), sink("link"), first_timeout=first_timeout,
                            should_stop=lambda: aborted() or winner["which"] not in (None, "link"), timeout=timeout)
            except BaseException as e:
                errors["link"] = e
            finally:
                ended["link"].set()

        def by_fresh():
            try:
                asyncio.run(asyncio.wait_for(
                    self._race_stream(text, sink("fresh"), cancel=cancel, single_socket=True), timeout))
            except BaseException as e:
                errors["fresh"] = e
            finally:
                ended["fresh"].set()

        threading.Thread(target=by_link, daemon=True, name="tts-pf-link").start()
        began, fresh = time.time(), False
        retry_after = performance.retry_delay("edge_first", EDGE_HEDGE_AFTER)
        try:
            while True:
                if self._stop.is_set():
                    raise InterruptedError("suara dihentikan")
                which = winner["which"]
                if which and ended[which].is_set():
                    err = errors.get(which)
                    if err is not None:
                        raise err
                    if which == "fresh" and not ended["link"].is_set() and getattr(link, "loop", None):
                        if time.time() >= max(getattr(link, "_ipv4_until", 0.0), _ipv6_dead_until["at"]):
                            until = time.time() + IPV6_DEAD_COOLDOWN
                            link._ipv4_until = until
                            _ipv6_dead_until["at"] = until
                        with contextlib.suppress(Exception):
                            asyncio.run_coroutine_threadsafe(link._close(), link.loop)
                    return
                if not fresh and which is None and (time.time() - began >= retry_after or ended["link"].is_set()):
                    fresh = True
                    threading.Thread(target=by_fresh, daemon=True, name="tts-pf-fresh").start()
                if which is None and fresh and ended["link"].is_set() and ended["fresh"].is_set():
                    with lock:
                        which = winner["which"]
                    if which is None:
                        raise errors.get("fresh") or errors.get("link") or ConnectionError("tidak ada audio dari Edge")
                    continue
                if which is None and time.time() - began > timeout:
                    raise TimeoutError("Prefetch Edge timeout")
                time.sleep(0.02)
        finally:
            cancel.set()

    def _synth_gtts(self, text: str, path: Path):
        performance.used("gTTS")
        from gtts import gTTS
        if is_indonesian(text):
            gTTS(text=text, lang="id", slow=False, timeout=6).save(str(path))
        else:
            gTTS(text=text, lang="en", tld="co.uk", slow=False, timeout=6).save(str(path))

    def _synthesize(self, text: str, engines: list[str] | None = None,
                    edge_timeout: float = 20, use_link: bool = True, trip: bool = True, force: bool = False) -> tuple[Path | None, bool]:
        """Download the whole phrase to an mp3. Returns (path, is_cached_file). trip=False: an Edge failure here doesn't send the next
        sentences to the fallback voice (a sentence fetched in advance is simply asked for again when its turn comes). force: only these
        engines, also Edge while it is thought down (the rest of an answer in Ardi's voice)."""
        if engines is None:
            engines = {"edge": ["edge", "piper", "gtts"], "piper": ["piper"], "gtts": ["gtts", "edge"]}.get(config.TTS_ENGINE, [])
        if events.state.get("online") is False and engines:
            engines = ["piper"]
        elif not self.edge_ok() and not force and "edge" in engines:
            engines = [e for e in engines if e != "edge"] or ["piper", "gtts"]
        cacheable = len(text) <= CACHE_MAX_CHARS
        for engine in engines:
            if self._stop.is_set():
                return None, False
            keep = cacheable and engine == config.TTS_ENGINE and engine in ("edge", "piper")
            cache = self._cache_path(text, engine) if keep else None
            if cache and _recording_ready(cache):
                return cache, True
            # Each synthesis owns its temporary file. A failed attempt must not remove another thread's recording.
            path = AUDIO_DIR / f"speech_{engine}_{uuid.uuid4().hex[:12]}.{'wav' if engine == 'piper' else 'mp3'}"
            try:
                if engine == "edge":
                    self._synth_edge(text, path, timeout=edge_timeout, use_link=use_link)
                elif engine == "piper":
                    self._synth_piper(text, path)
                else:
                    self._synth_gtts(text, path)
                if self._stop.is_set():
                    raise InterruptedError("suara dihentikan")
                if _recording_ready(path):
                    if engine == "edge":
                        self._note_edge_healthy()
                    if cache:
                        try:
                            path.replace(cache)
                        except OSError:
                            # Playback can use the finished file even if caching is unavailable.
                            return path, False
                        return cache, True
                    if engine != config.TTS_ENGINE:
                        print(f"[TTS] suara cadangan ({engine}) dipakai")
                        metrics.count("suara_cadangan")
                        self._note_edge_fallback()
                    return path, False
            except InterruptedError:
                path.unlink(missing_ok=True)
                return None, False
            except Exception as e:
                if engine == "edge":
                    note_edge_failure(e)
                    if trip:
                        self.edge_failed()
                elif engine == "piper":
                    print(f"[TTS] suara lokal Piper gagal: {str(e)[:100]}")
            path.unlink(missing_ok=True)
        return None, False

    # ── circuit breaker & live 15-min health window for the Edge voice ──
    def _note_edge_healthy(self, stalled: bool = False):
        if not stalled:
            self._edge_fail_streak = 0
        self._edge_clean_streak = getattr(self, "_edge_clean_streak", 0) + (0 if stalled else 1)
        if self._edge_clean_streak >= 2:
            fb_q = getattr(self, "_recent_fallbacks", None)
            st_q = getattr(self, "_recent_stalls", None)
            if fb_q is not None:
                fb_q.clear()
            if st_q is not None and not stalled:
                st_q.clear()

    def _note_edge_fallback(self):
        self._edge_clean_streak = 0
        fb_q = getattr(self, "_recent_fallbacks", None)
        if fb_q is not None:
            fb_q.append(time.time())

    def _note_edge_stall(self, gap_sec: float):
        if gap_sec >= 0.35:
            self._edge_clean_streak = 0
            st_q = getattr(self, "_recent_stalls", None)
            if st_q is not None:
                st_q.append(time.time())

    def recent_tts_issues(self, window_sec: float = 900.0) -> tuple[int, int]:
        """Return `(recent_fallbacks, recent_audible_stalls)` within `window_sec` that haven't yet recovered."""
        cutoff = time.time() - window_sec
        fb_q = getattr(self, "_recent_fallbacks", ())
        st_q = getattr(self, "_recent_stalls", ())
        return sum(1 for t in fb_q if t >= cutoff), sum(1 for t in st_q if t >= cutoff)

    def reset_health_window(self):
        """Clear transient Edge circuit-breaker & fallback streak and refresh HTTP/TLS sessions."""
        self.edge_down_until = 0.0
        self._edge_clean_streak = 0
        for q_name in ("_recent_fallbacks", "_recent_stalls"):
            q = getattr(self, q_name, None)
            if q is not None:
                q.clear()
        for lnk in (getattr(self, "link", None), getattr(self, "prefetch_link", None)):
            if lnk is not None and getattr(lnk, "loop", None) and hasattr(lnk, "_close"):
                with contextlib.suppress(Exception):
                    asyncio.run_coroutine_threadsafe(lnk._close(), lnk.loop)
        if getattr(self, "link", None) is not None and hasattr(self.link, "prewarm"):
            self.link.prewarm()

    def edge_ok(self) -> bool:
        return events.state.get("online") is not False and time.time() >= self.edge_down_until

    def edge_failed(self):
        """Edge didn't answer: skip Edge with exponential backoff (20 -> 40 -> 80 -> 120 s) so flaky Wi-Fi
        stops causing repeated 9 s mid-sentence stalls, while probing back fast at 3 s on the first drop."""
        streak = int(getattr(self, "_edge_fail_streak", 0))
        self._edge_fail_streak = min(streak + 1, 8)
        hold = min(EDGE_BREAK_MAX_SECONDS, EDGE_BREAK_SECONDS * (2 ** min(streak, 3)))
        self.edge_down_until = time.time() + hold
        if not self._probing:
            self._probing = True
            threading.Thread(target=self._probe_edge, daemon=True, name="tts-edge-probe").start()

    def _probe_edge(self):
        try:
            attempt = 0
            while True:
                delay = min(EDGE_PROBE_MAX_SECONDS, EDGE_PROBE_EVERY * (2 ** min(attempt, 5)))
                time.sleep(delay)
                attempt += 1
                if events.state.get("online") is False:
                    continue
                test = AUDIO_DIR / f"probe_{uuid.uuid4().hex[:8]}.mp3"
                try:
                    self._synth_edge("Ya.", test, timeout=8, use_link=False, stoppable=False)
                    ok = test.exists() and test.stat().st_size > 0
                except Exception:
                    ok = False
                finally:
                    test.unlink(missing_ok=True)
                if ok:
                    self.edge_down_until = 0.0
                    self._edge_fail_streak = 0
                    self._note_edge_healthy()
                    print("[TTS] suara Edge pulih kembali")
                    return
                hold = min(EDGE_BREAK_MAX_SECONDS, EDGE_BREAK_SECONDS * (2 ** min(attempt, 3)))
                self.edge_down_until = time.time() + hold
        finally:
            self._probing = False

    @staticmethod
    def _piper_model_for(text: str) -> Path | None:
        if is_indonesian(text):
            return PIPER_MODEL if PIPER_MODEL.exists() else None
        if PIPER_MODEL_EN.exists():
            return PIPER_MODEL_EN
        if config.TTS_ENGINE == "piper" and PIPER_MODEL.exists():
            return PIPER_MODEL
        return None

    def _piper_voice(self, lang: str = "id"):
        attr = "_piper_en" if lang == "en" else "_piper"
        model = PIPER_MODEL_EN if lang == "en" else PIPER_MODEL
        if getattr(self, attr, None) is None:
            lock = getattr(self, "_piper_lock", None)
            if lock is None:
                lock = self._piper_lock = threading.Lock()
            with lock:
                if getattr(self, attr, None) is None:
                    try:
                        from piper import PiperVoice
                        if model.exists():
                            setattr(self, attr, PiperVoice.load(str(model)))
                    except Exception as e:
                        print(f"[TTS] Suara lokal Piper ({lang}) belum bisa dimuat: {e}")
        return getattr(self, attr, None)

    @staticmethod
    def _piper_length_scale() -> float:
        """Match Piper's speaking tempo to `config.EDGE_RATE` (e.g. '+5%' -> ~0.952 length_scale) so speech
        tempo stays consistent between Edge and local Piper."""
        m = re.match(r"^\s*([+-]?\d+)\s*%\s*$", str(getattr(config, "EDGE_RATE", "") or ""))
        pct = int(m.group(1)) if m else 0
        factor = max(0.5, min(1.8, 1.0 + pct / 100.0))
        return round(max(0.65, min(1.5, 1.0 / factor)), 3)

    def _synth_piper(self, text: str, path: Path):
        """Local 100% offline Piper neural voice (~0.1-0.2 s on CPU, 0 MB VRAM, no internet, no quota).
        Uses id_ID-news_tts-medium for Indonesian and en_GB-alan-medium for English."""
        import wave
        clean = clean_for_speech(text)
        model = self._piper_model_for(clean) if clean else None
        if not clean or model is None:
            raise RuntimeError("tidak ada suara Piper untuk teks ini")
        lang = "en" if model == PIPER_MODEL_EN else "id"
        performance.used("Piper")
        voice = self._piper_voice(lang)
        if voice is None:
            raise RuntimeError(f"model Piper ({lang}) tidak bisa dimuat")
        syn_cfg = None
        try:
            from piper import SynthesisConfig
            syn_cfg = SynthesisConfig(length_scale=self._piper_length_scale(), normalize_audio=True)
        except Exception:
            pass
        with wave.open(str(path), "wb") as out:
            if syn_cfg is not None:
                voice.synthesize_wav(clean, out, syn_config=syn_cfg)
            else:
                voice.synthesize_wav(clean, out)

    def preload_fallback(self):
        """Load the local Piper voice(s) in the background so the first offline sentence is instant."""
        def load_all():
            if PIPER_MODEL.exists():
                self._piper_voice("id")
            if config.TTS_ENGINE == "piper" and PIPER_MODEL_EN.exists():
                self._piper_voice("en")
        if PIPER_MODEL.exists() or PIPER_MODEL_EN.exists():
            threading.Thread(target=load_all, daemon=True, name="piper-load").start()

    def preload(self, phrases: list[str]):
        """Warm the cache in the background so these phrases play instantly later."""
        if config.TTS_ENGINE == "piper":
            self.preload_fallback()
            return
        if config.TTS_ENGINE != "edge":
            return
        def run():
            for p in phrases:
                if not self.edge_ok():
                    break
                p = clean_for_speech(p)
                if len(p) <= CACHE_MAX_CHARS and not _recording_ready(self._cache_path(p, "edge")):
                    try:
                        self._synth_edge(p, self._cache_path(p, "edge"))
                    except Exception:
                        continue
        threading.Thread(target=run, daemon=True, name="tts-preload").start()

    # ── streaming Edge playback ──
    def _stream_edge(self, text: str, fallback: bool = True) -> bool:
        """Speak `text` with the Edge voice, starting as soon as audio arrives.
        Returns False if no audio could be fetched (the caller then tries another engine). fallback=False: the answer stays in Ardi's
        voice whatever happens, so the fallback voice isn't made meanwhile."""
        incoming: queue.Queue = queue.Queue()
        cacheable = len(text) <= CACHE_MAX_CHARS
        requested = time.monotonic()
        got_audio = threading.Event()
        cancel = threading.Event()
        complete = threading.Event()
        chunks: list[bytes] = []
        if fallback:
            self._prepare_fallback(text, got_audio)
        else:
            self._drop_fallback()

        def producer():
            def on_chunk(data: bytes):
                if cancel.is_set():
                    return
                if not got_audio.is_set():
                    performance.observe("edge_first", time.monotonic() - requested)
                got_audio.set()
                chunks.append(data)
                incoming.put(data)
            try:
                self._stream_edge_link(text, on_chunk, chunks, incoming, cancel=cancel)
                complete.set()
            except InterruptedError:
                pass
            except Exception as e:
                incoming.put(e)
            finally:
                incoming.put(None)

        threading.Thread(target=producer, daemon=True, name="tts-stream").start()
        import inspect
        try:
            ps_sig = inspect.signature(self._play_stream)
            spoken = self._play_stream(incoming, text_len=len(text)) if "text_len" in ps_sig.parameters else self._play_stream(incoming)
        except Exception:
            self._drop_fallback()
            raise
        finally:
            # Stop any unfinished request, including one interrupted by "cukup".
            cancel.set()
            if not complete.is_set() and getattr(self.link, "loop", None) and hasattr(self.link, "_close"):
                with contextlib.suppress(Exception):
                    asyncio.run_coroutine_threadsafe(self.link._close(), self.link.loop)
        if spoken or self._stop.is_set():
            self._drop_fallback()
        if spoken and complete.is_set() and cacheable and chunks and not self._stop.is_set():
            with contextlib.suppress(OSError):
                _write_edge_audio(self._cache_path(text, "edge"), chunks)
        return spoken

    _fallback: _PiperFallback | None = None

    def _prepare_fallback(self, text: str, got_audio: threading.Event):
        """While Edge is asked for a sentence: when it has sent no sound after EDGE_FALLBACK_HEAD_START, the local voice makes the
        sentence too. _take_fallback hands it over once Edge is given up on; _drop_fallback throws it away when Edge did speak."""
        self._drop_fallback()
        if not self._saying_filler and self._piper_model_for(text) is not None:
            self._fallback = _PiperFallback(text, got_audio, self._synth_piper, self._stop)

    def _drop_fallback(self):
        prepared, self._fallback = getattr(self, "_fallback", None), None
        if prepared:
            prepared.discard()

    def _take_fallback(self, text: str):
        """The sentence in the local voice, begun while Edge was still being waited for; None when there is none."""
        prepared, self._fallback = getattr(self, "_fallback", None), None
        if not prepared:
            return None
        if prepared.text != text:
            prepared.discard()
            return None
        return prepared.take(self._stop)

    def _stream_edge_link(self, text, on_chunk, chunks, incoming=None, cancel=None):
        """The Edge part of _stream_edge, asked twice when the first try is slow: over the kept connection, and when that has given no
        sound after EDGE_HEDGE_AFTER (or failed) over one fresh connection as well (keeping total sockets <= 2). Whichever speaks first
        is heard; the other is dropped. Raises InterruptedError when the speech was stopped or cancelled, the error when neither gave
        a sound by the deadline."""
        lock = threading.Lock()
        winner = {"which": None}
        ended = {"link": threading.Event(), "fresh": threading.Event()}
        errors: dict[str, BaseException] = {}

        def aborted() -> bool:
            return bool(self._stop.is_set() or (cancel is not None and cancel.is_set()))

        def sink(which):
            def put(data: bytes):
                if aborted():
                    return
                with lock:
                    if winner["which"] is None:
                        winner["which"] = which
                    mine = winner["which"] == which
                if mine:
                    on_chunk(data)
            return put

        def by_link():
            try:
                self.link.stream(text, self._voice_for(text), sink("link"), first_timeout=EDGE_FIRST_AUDIO_DEADLINE + 1,
                                 should_stop=lambda: aborted() or winner["which"] not in (None, "link"))
            except BaseException as e:
                errors["link"] = e
            finally:
                ended["link"].set()

        async def fresh_race():
            # Pass single_socket=True only to the real _race_stream (keep test mocks with 2-arg signatures compatible)
            import inspect
            race = self._race_stream
            sig = inspect.signature(race)
            if "single_socket" in sig.parameters:
                coro = race(text, sink("fresh"), cancel=cancel, single_socket=True)
            else:
                coro = race(text, sink("fresh"))
            await asyncio.wait_for(coro, EDGE_FIRST_AUDIO_DEADLINE + 6)
            if winner["which"] == "fresh" and incoming is not None:
                incoming.put(None)        # the end, before asyncio's (slow) teardown

        def by_fresh():
            try:
                asyncio.run(fresh_race())
            except BaseException as e:
                errors["fresh"] = e
            finally:
                ended["fresh"].set()

        threading.Thread(target=by_link, daemon=True, name="tts-edge-link").start()
        began, fresh = time.time(), False
        retry_after = performance.retry_delay("edge_first", EDGE_HEDGE_AFTER)
        while True:
            if aborted():
                raise InterruptedError("suara dihentikan")
            which = winner["which"]
            if which and ended[which].is_set():
                error = errors.get(which)
                if error is not None:
                    raise error           # broke in the middle of the sentence: can't restart it cleanly
                if which == "fresh" and not ended["link"].is_set():
                    # the kept connection is stuck on this sentence: closed, so that the next sentence doesn't wait behind it
                    if getattr(self.link, "loop", None) and hasattr(self.link, "_close"):
                        asyncio.run_coroutine_threadsafe(self.link._close(), self.link.loop)
                if fresh:
                    metrics.count("edge_baru_menang" if which == "fresh" else "edge_lama_menang")
                return
            if not fresh and which is None and (time.time() - began >= retry_after or ended["link"].is_set()):
                fresh = True
                metrics.count("edge_ditanya_lagi")
                threading.Thread(target=by_fresh, daemon=True, name="tts-edge-fresh").start()
            if which is None and fresh and ended["link"].is_set() and ended["fresh"].is_set():
                with lock:
                    which = winner["which"]
                if which is None:
                    error = errors.get("fresh") or errors.get("link") or ConnectionError("tidak ada audio dari Edge")
                    note_edge_failure(error)
                    raise error
                continue
            if which is None and time.time() - began > EDGE_FIRST_AUDIO_DEADLINE + 1:
                raise TimeoutError("Edge tidak bersuara")
            time.sleep(0.02)

    def _play_stream(self, incoming: queue.Queue, text_len: int = 0) -> bool:
        """Play mp3 data from `incoming` as it arrives (None = the end, an exception = failed)."""
        self._init_mixer()
        freq, _, channels = pygame.mixer.get_init()
        start_buf_sec, chunk_buf_sec = _stream_buffer_seconds(text_len)
        if config.ADAPTIVE_LATENCY:
            start_buf_sec += getattr(self, "_buffer_extra", 0.)
        stalled = False
        bytes_per_sec = freq * channels * 2
        hold_back = int(0.12 * freq) * channels * 2   # last ~2 mp3 frames change as more data arrives
        mp3, pcm_done, segments, sounds = bytearray(), 0, [], []
        finished = tail_done = False
        decoded_len, decoded_at, last_data = 0, 0.0, time.time()
        started = time.time()
        warm_at_start = bool(getattr(self.link, "is_warm", lambda: False)())
        self._channel = None
        dry_since = 0.0
        playback_start = None
        waited_word = asked_word = False

        while True:
            try:
                item = incoming.get(timeout=0.03)
            except queue.Empty:
                item = False
            if not mp3 and not isinstance(item, bytes) and time.time() - started > EDGE_FIRST_AUDIO_DEADLINE:
                return False   # no sound from Edge at all: let the caller use the fallback voice
            if not mp3 and not isinstance(item, bytes) and not asked_word and time.time() - started >= WAIT_WORD_AFTER:
                asked_word = True
                waited_word = self._say_wait_word(started)
            if self._paused:
                last_data = time.time()     # (no "the sentence has ended" while it is held)
            if item is None or isinstance(item, Exception):
                finished = True
            elif item:
                mp3 += item
                while True:
                    try:
                        more = incoming.get_nowait()
                    except queue.Empty:
                        break
                    if more is None or isinstance(more, Exception):
                        finished = True
                        break
                    if more:
                        mp3 += more
                last_data = time.time()
                tail_done = False

            if self._stop.is_set():
                if self._channel:
                    self._channel.stop()
                return True

            now = time.time()
            idle = now - last_data
            playing_now = self._channel is not None and self._channel.get_busy()
            # Never flush or cut off an unfinished stream on normal 0.6-2.0 s inter-sentence/clause pauses from Edge
            # (0.6 s cut off 4+ seconds of speech mid-chunk!). Only treat an unfinished stream as done after STREAM_IDLE_GIVE_UP.
            flush_tail = finished or (not playing_now and not segments and idle > STREAM_IDLE_GIVE_UP)
            need_segment = not segments and (self._channel is None or self._channel.get_queue() is None)
            due_decode = flush_tail or (need_segment and now - decoded_at >= (0.025 if self._channel is None else 0.05))
            if mp3 and due_decode and (len(mp3) != decoded_len or (flush_tail and not tail_done) or (self._channel is not None and not playing_now)):
                decoded_at = now
                tail_done = flush_tail
                try:
                    pcm, base_pcm = _decode_stream_slice(mp3, pcm_done, freq, channels)
                except Exception:
                    pcm, base_pcm = b"", 0   # not enough data to decode yet
                total_pcm = base_pcm + len(pcm)
                limit = total_pcm if flush_tail else total_pcm - hold_back
                pending = limit - pcm_done
                chunk_sec = start_buf_sec if self._channel is None else (0.18 if not playing_now else chunk_buf_sec)
                needed = int(chunk_sec * bytes_per_sec)
                if pending > 0 and (pending >= needed or flush_tail):
                    segments.append(pcm[pcm_done - base_pcm:limit - base_pcm])
                    pcm_done = limit
                    decoded_len = len(mp3)
                elif pending <= 0:
                    decoded_len = len(mp3)

            if segments and not self._paused:
                if playback_start is None:
                    playback_start = time.monotonic()
                    self._note_answer()
                if waited_word:               # the answer itself, after the "Sebentar.": no stall to report, fresh speaker-onset guard
                    waited_word, dry_since = False, 0.0
                    self.voice_since = time.time()
                    print(f"   🔊 jawaban menyusul {time.time() - started:.1f} dtk sesudah diminta")
                if self._channel is None:
                    self.first_audio_delay = time.time() - started
                    if self._spoken_at:
                        metrics.timing("suara_mulai", time.time() - self._spoken_at)
                        print(f"   🔊 suara mulai {time.time() - self._spoken_at:.1f} dtk"
                              f"{' (koneksi hangat)' if warm_at_start else ''}")
                        self._spoken_at = 0.0
                    self.voice_since = self.voice_since or time.time()
                    sound = pygame.mixer.Sound(buffer=segments.pop(0))
                    sounds.append(sound)
                    self._channel = pygame.mixer.find_channel(True)
                    self._channel.play(sound)
                elif self._channel.get_queue() is None:
                    sound = pygame.mixer.Sound(buffer=segments.pop(0))
                    sounds.append(sound)
                    if dry_since and time.time() - dry_since >= STALL_SECONDS:
                        gap_s = time.time() - dry_since
                        stalled = True
                        metrics.count("suara_tersendat")
                        self._note_edge_stall(gap_s)
                        print(f"   ⚠ suara tersendat {gap_s:.1f} dtk (menunggu data dari Edge)")
                    dry_since = 0.0
                    if self._channel.get_busy():
                        self._channel.queue(sound)
                    else:
                        self._channel.play(sound)

            playing = self._channel is not None and self._channel.get_busy()
            if playing:
                self.last_activity = time.time()
            elif self._channel is not None and not dry_since and not self._paused and not segments:
                dry_since = time.time()
            # the "done" message sometimes lags seconds behind the audio: don't keep the mic closed forever if a socket dies
            done = finished or (bool(mp3) and idle > STREAM_IDLE_GIVE_UP)
            if done and not segments and not playing and not self._paused:
                break
        if playback_start is not None:
            performance.observe("playback", time.monotonic() - playback_start)
        if sounds:
            self._note_edge_healthy(stalled=stalled)
        if sounds and config.ADAPTIVE_LATENCY:
            extra = getattr(self, "_buffer_extra", 0.)
            self._buffer_extra = min(.35, extra + .12) if stalled else max(0., extra - .04)
        return bool(sounds)

    def _say_wait_word(self, started: float) -> bool:
        """Edge hasn't started the answer yet: "Sebentar." in the same voice, from the cache, on the channel the answer will follow on.
        Only before the first sound of an answer, never in the other voice, at most once in WAIT_WORD_GAP. True when it was said."""
        if (self._saying_filler or getattr(self, "_proactive", False) or not self._spoken_at
                or self._stop.is_set() or filler_said_within(WAIT_WORD_GAP)):
            return False
        ready = [p for p in (self._cache_path(clean_for_speech(w), "edge") for w in WAIT_WORDS) if _recording_ready(p)]
        if not ready:
            return False
        try:
            sound = pygame.mixer.Sound(buffer=_decoded(random.choice(ready).read_bytes()))
            self._channel = pygame.mixer.find_channel(True)
            self._channel.play(sound)
        except Exception as e:
            print(f"[TTS] 'Sebentar' tidak bisa diputar: {e}")
            self._channel = None
            return False
        _filler_at["at"] = time.time()
        metrics.count("suara_sebentar")
        performance.observe("pengisi", time.time() - self._spoken_at)
        metrics.timing("suara_mulai", time.time() - self._spoken_at)
        print(f"   🔊 suara mulai {time.time() - self._spoken_at:.1f} dtk (\"sebentar\": Edge belum bersuara setelah {time.time() - started:.1f} dtk)")
        self._spoken_at = 0.0
        return True

    # ── playback ──
    def _play(self, path: Path):
        if not pygame.mixer.get_init():
            pygame.mixer.init(frequency=MIXER_FREQ, size=-16, channels=2, buffer=MIXER_BUFFER)
        self._wait_while_paused()
        if self._stop.is_set():
            return
        pygame.mixer.music.load(str(path))
        pygame.mixer.music.play()
        began = time.monotonic()
        self._note_answer()
        self.voice_since = self.voice_since or time.time()
        if self._paused:                  # (held between the check and here)
            _pause_music()
        while pygame.mixer.music.get_busy() or self._paused:   # (get_busy says False while paused)
            if self._stop.is_set():
                pygame.mixer.music.stop()
                break
            self.last_activity = time.time()
            time.sleep(0.03)
        pygame.mixer.music.unload()
        performance.observe("playback", time.monotonic() - began)

    def _speak_sapi(self, text: str):
        """Offline last-resort voice via espeak-ng on Linux."""
        import shutil
        engine = shutil.which("espeak-ng") or shutil.which("espeak")
        if not engine:
            print("[TTS] tidak ada suara offline: install espeak-ng")
            return
        args = [engine, "-v", "id" if is_indonesian(text) else "en-gb", "-s", "165", text]
        self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._note_answer()
        while self._proc.poll() is None:
            self.last_activity = time.time()
            time.sleep(0.05)

    def _prune_cache(self, force: bool = False):
        self._speak_count += 1
        if not force and self._speak_count % 25:
            return
        keep = {self._cache_path(clean_for_speech(w), "edge") for w in WAIT_WORDS + CUT_SHORT} | _protected_cache
        entries = []
        priorities = performance.cache_priorities()
        for f in CACHE_DIR.iterdir():
            if f.suffix not in (".mp3", ".wav") or f in keep:
                continue
            try:
                st = f.stat()
            except OSError:
                continue
            entries.append((st.st_mtime + priorities.get(f, 0), st.st_size, f))
        entries.sort(key=lambda x: x[0])
        while len(entries) > CACHE_MAX_FILES:
            _, _, f = entries.pop(0)
            f.unlink(missing_ok=True)
        max_bytes = CACHE_MAX_MB * 1024 * 1024
        total = sum(sz for _, sz, _ in entries)
        while entries and total > max_bytes:
            _, sz, f = entries.pop(0)
            f.unlink(missing_ok=True)
            total -= sz
        now = time.time()
        for pattern in ("speech_*.mp3", "speech_*.wav"):   # leftovers from interrupted speech
            for f in AUDIO_DIR.glob(pattern):
                try:
                    if now - f.stat().st_mtime > 600:
                        f.unlink(missing_ok=True)
                except OSError:
                    pass
        for pattern in ("tone_*.wav", "speed_test.mp3"):   # 0-byte / broken temp audio leftovers
            for f in AUDIO_DIR.glob(pattern):
                try:
                    st = f.stat()
                    if st.st_size <= 64 and now - st.st_mtime > 60:
                        f.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _chunks(text: str) -> list[str]:
        """Split long replies into sentence-sized pieces (tiny ones stay with their neighbour)."""
        if len(text) <= 110:
            return [text]
        chunks: list[str] = []
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            if chunks and (len(chunks[-1]) < 40 or len(sentence) < 25):
                chunks[-1] += " " + sentence
            elif sentence:
                chunks.append(sentence)
        return chunks

    def _is_cached(self, chunk: str) -> bool:
        return len(chunk) <= CACHE_MAX_CHARS and any(
            _recording_ready(self._cache_path(chunk, name)) for name in self._cache_engines())

    def _quick_start(self, chunks: list[str]) -> list[str]:
        """A long first sentence is said clause by clause, unless its whole recording is already here. Further on the same for a very long sentence: the one
        before it could end long before Edge has made it (5.8 s of silence inside the system analysis, 6 Nov). When the first chunk starts with a sentence
        already in the cache (an answer followed by a habit offer or remark), split it off so the answer plays at once while the rest is fetched."""
        first = chunks[0] if chunks else ""
        if config.TTS_ENGINE != "edge":
            return chunks
        if first and not self._is_cached(first):
            parts = re.split(r"(?<=[.!?])\s+", first, maxsplit=1)
            if len(parts) == 2 and parts[0] and parts[1] and self._is_cached(parts[0]):
                chunks = [parts[0], *self._chunks(parts[1]), *chunks[1:]]
                first = chunks[0]
        first_cached = bool(first and self._is_cached(first))
        tail_chunks = []
        for idx, chunk in enumerate(chunks[1:]):
            if idx == 0 and first_cached and not self._is_cached(chunk) and len(chunk) > FIRST_PIECE_CHARS:
                # Short cached opener ("Halo lagi, Tuan.", ~0.7 s) followed by an uncached dynamic sentence:
                # split chunk 1 at FIRST_PIECE_CHARS so prefetch finishes before the short opener ends (eliminates 3-5 s gaps).
                tail_chunks.extend(in_clauses(chunk, FIRST_PIECE_CHARS))
            elif len(chunk) > LONG_SENTENCE_CHARS:
                tail_chunks.extend(in_clauses(chunk, LONG_PIECE_CHARS))
            else:
                tail_chunks.append(chunk)
        chunks = chunks[:1] + tail_chunks
        if len(first) <= FIRST_PIECE_CHARS or first_cached:
            return chunks
        return in_clauses(first) + chunks[1:]

    def _ahead_engines(self) -> list[str] | None:
        """What a sentence fetched in advance may be made with: the voice of this answer (a later sentence in the other voice changed
        the voice in the middle of an answer)."""
        if config.TTS_ENGINE != "edge":
            return None
        if self._answer_voice == "fallback":
            return ["piper", "gtts"]
        if self._answer_voice in ("edge", "pending"):
            return ["edge"]
        return ["edge"] if self.edge_ok() else ["piper", "gtts"]

    def _fetch_ahead(self, text: str, use_link: bool | None = False):
        """A later sentence of this answer, fetched while the one before plays."""
        return self._synthesize(text, self._ahead_engines(), use_link=use_link, edge_timeout=NEXT_SENTENCE_EDGE_TIMEOUT, trip=False,
                                force=self._answer_voice in ("edge", "pending"))

    def _begin_answer(self, sentences: int | None):
        """The voice a whole answer is said in. Edge up: Ardi ("pending" until its first sentence is heard: when even that one had to be
        the fallback voice, the rest is too). Edge known to be down: the fallback voice for every sentence, also one that is in Ardi's
        cache, when there is more than one sentence (sentences None: an answer still being written)."""
        self._answer_cut = False
        if config.TTS_ENGINE != "edge":
            self._answer_voice = None
        elif self.edge_ok():
            self._answer_voice = "pending"
        else:
            self._answer_voice = "fallback" if sentences is None or sentences > 1 else None

    def _settle_voice(self, path):
        """The first sentence was heard: from now on the answer keeps that voice."""
        if self._answer_voice == "pending" and path is not None:
            self._answer_voice = _voice_of(path)

    def _cut_short(self, chunk: str):
        """Edge gave no sound for this sentence in the middle of an answer in Ardi's voice, asked again over a fresh connection, and the
        copy fetched ahead didn't come either. The rest isn't said in another voice: Ardi says so from the cache, and the answer ends
        ("ulangi" says all of it again, tts.last_spoken)."""
        self._answer_cut = True
        metrics.count("jawaban_terputus")
        print(f"   ⚠ suara Edge terputus di tengah jawaban: sisanya tidak diucapkan dengan suara lain ({chunk[:50]})")
        if self._stop.is_set():
            return
        self.edge_failed()                      # the next answer doesn't wait 7 s for it again
        for words in CUT_SHORT:
            cache = self._cache_path(clean_for_speech(words), "edge")
            if _recording_ready(cache):
                self._play(cache)
                with contextlib.suppress(OSError):
                    os.utime(cache)
                return

    @staticmethod
    def _cache_engines() -> list[str]:
        """The recordings that may be replayed for the voice in use."""
        if config.TTS_ENGINE == "edge":
            return ["edge"]
        if config.TTS_ENGINE == "piper":
            return ["piper"]
        return ["gtts"]

    def _speak_one(self, chunk: str, prefetched=None, late=None):
        """Speak one sentence: cached file, prefetched file, streamed Edge, then fallbacks; in the voice of this answer (_begin_answer).
        late: gives the copy fetched ahead if it has come meanwhile (it was given up on, and the sentence asked for again)."""
        self.saying = f"{self.saying} {chunk}"[-300:]
        voice = self._answer_voice
        path, cached = prefetched or (None, False)
        if path is not None and voice in ("edge", "fallback") and _voice_of(path) != voice:
            if not cached:
                path.unlink(missing_ok=True)    # fetched ahead in the other voice
            path, cached = None, False
        if voice == "fallback":
            if path is None and not self._stop.is_set():
                path, cached = self._synthesize(chunk, ["piper", "gtts"])
        if path is None and len(chunk) <= CACHE_MAX_CHARS and voice != "fallback":
            for name in self._cache_engines():
                cache = self._cache_path(chunk, name)
                if _recording_ready(cache):
                    path, cached = cache, True
                    break
        edge = config.TTS_ENGINE == "edge"
        if (path is None and edge and voice != "fallback" and not self._stop.is_set()
                and (self.edge_ok() or (voice == "edge" and events.state.get("online") is not False))):
            if self._stream_edge(chunk, fallback=voice != "edge"):
                if self._answer_voice == "pending":
                    self._answer_voice = "edge"
                return
            if voice == "edge" and not self._stop.is_set():
                got = late() if late else None
                if got and got[0] and _voice_of(got[0]) == "edge":
                    path, cached = got
                else:
                    if got and got[0] and not got[1]:
                        got[0].unlink(missing_ok=True)
                    self._cut_short(chunk)
                    return
            elif not self._stop.is_set() and not self._saying_filler:
                self.edge_failed()      # no sound at all from two connections: Edge is down, the next sentences don't wait for it again
        if path is None and self._saying_filler and edge:
            return                      # ("Sebentar." in a woman's voice is worse than none: the answer comes in a moment anyway)
        if path is None and voice != "fallback" and not self._stop.is_set():
            # Edge is down: the local Piper voice (instant), the Google voice only as the last resort
            path = self._take_fallback(chunk) if edge else None
            if path:
                print("[TTS] suara cadangan (piper) dipakai")
                metrics.count("suara_cadangan")
                self._note_edge_fallback()
            elif not self._stop.is_set():
                path, cached = self._synthesize(chunk, ["piper", "gtts"] if edge else None)
        self._settle_voice(path)
        try:
            if self._stop.is_set():
                return
            if path:
                if self._spoken_at:
                    metrics.timing("suara_mulai", time.time() - self._spoken_at)
                    origin = "cache" if cached else ("lokal" if str(path).endswith(".wav") else "unduhan")
                    print(f"   🔊 suara mulai {time.time() - self._spoken_at:.1f} dtk ({origin})")
                    self._spoken_at = 0.0
                if cached:
                    performance.cache_hit(path)
                self._play(path)
            else:
                self._speak_sapi(chunk)
        finally:
            if path and not cached:
                path.unlink(missing_ok=True)
            elif path:
                with contextlib.suppress(OSError):
                    os.utime(path)  # refresh existing entries without recreating a pruned file

    def _note_answer(self):
        started = getattr(self, "_answer_start", None)
        if started is not None:
            if not self._saying_filler and getattr(self, "_answer_turn", None):
                self._answer_turn.mark("e2e_voice")
            self._answer_turn = None
            performance.observe("pengisi" if self._saying_filler else "jawaban", time.monotonic() - started)
            self._answer_start = None

    def _note_gap(self, seconds: float):
        if seconds >= GAP_SECONDS and not self._stop.is_set():
            metrics.count("suara_jeda")
            print(f"   ⚠ jeda {seconds:.1f} dtk menunggu kalimat berikutnya dari Edge")

    def _speak_chunks(self, chunks: list[str], preloaded: list | None = None):
        """Stream the first sentence right away while the next sentences download in the background."""
        if preloaded is None:
            preloaded = getattr(self, "_preloaded_chunks", None)
        self._preloaded_chunks = None
        prefetched: list = [None] * len(chunks)
        ready = [threading.Event() for _ in chunks]
        given_up: set[int] = set()
        if preloaded:
            for idx, item in enumerate(preloaded[:len(chunks)]):
                if item and item[0] is not None:
                    prefetched[idx] = item
                    ready[idx].set()

        first_cached = bool(chunks) and (self._is_cached(chunks[0]) or bool(prefetched[0] and prefetched[0][0] is not None))

        def _fetch_one(idx: int, use_link, started: threading.Event | None = None):
            if started is not None:
                started.set()
            if ready[idx].is_set() or self._stop.is_set() or self._answer_cut:
                ready[idx].set()
                return
            result = self._fetch_ahead(chunks[idx], use_link=use_link)
            if idx in given_up:              # it was asked for again and spoken meanwhile: this recording has no use any more
                if result[0] and not result[1]:
                    result[0].unlink(missing_ok=True)
            else:
                prefetched[idx] = result
            ready[idx].set()

        def prefetch():
            try:
                # Never open >2 simultaneous Edge WebSockets (Microsoft tar-pits bursts of 3+ for 4-6 s):
                # - When chunk 0 plays from disk cache (0 sockets), prefetch chunks 1 & 2 concurrently (self.link + prefetch_link = 2 sockets).
                # - When chunk 0 is live-streaming on self.link (1 socket), prefetch chunk 1 on prefetch_link first (total = 2 sockets).
                if len(chunks) >= 3 and first_cached and config.TTS_ENGINE == "edge" and self.edge_ok():
                    t1_started = threading.Event()
                    t1 = threading.Thread(target=_fetch_one, args=(1, True, t1_started), daemon=True, name="tts-prefetch-1")
                    t1.start()
                    t1_started.wait(0.05)
                    _fetch_one(2, False)
                    t1.join(timeout=NEXT_SENTENCE_EDGE_TIMEOUT)
                    start_idx = 3
                else:
                    start_idx = 1
                for i in range(start_idx, len(chunks)):
                    if self._stop.is_set() or self._answer_cut:
                        break
                    _fetch_one(i, (i == 1 and first_cached))
            finally:
                for event in ready:
                    event.set()

        self._begin_answer(len(chunks))
        all_local_ready = all(
            self._is_cached(c) or bool(prefetched[idx] and prefetched[idx][0] is not None)
            for idx, c in enumerate(chunks)
        )
        if first_cached and self._answer_voice == "fallback" and all_local_ready:
            # Offline, keep the chosen voice when the complete answer is already on disk.
            self._answer_voice = "edge"
            for event in ready:
                event.set()
        elif len(chunks) > 1 and not all(ev.is_set() for ev in ready[1:]):
            if first_cached and len(chunks) > 2 and config.TTS_ENGINE == "edge" and self.edge_ok():
                # Never prewarm self.link here: prefetch() calls self.link.stream(chunks[1]) right below and would block behind "Ya."
                if hasattr(self.prefetch_link, "prewarm"):
                    self.prefetch_link.prewarm()
            threading.Thread(target=prefetch, daemon=True, name="tts-prefetch").start()
        for i, chunk in enumerate(chunks):
            late = None
            if i:
                waiting = time.time()
                paused_wait = 0.0
                deadline = waiting + NEXT_SENTENCE_WAIT
                while not ready[i].wait(timeout=0.05):
                    if self._paused:
                        paused_wait += 0.05
                        deadline += 0.05
                    # If this utterance already settled on the local fallback voice, don't sit waiting 5 s on a hung Edge prefetch
                    if self._stop.is_set() or self._answer_voice == "fallback" or time.time() >= deadline:
                        break
                if self._answer_voice != "fallback":
                    self._note_gap(max(0.0, time.time() - waiting - paused_wait))
                if not ready[i].is_set():     # asked for again below, in the same voice (it used to go to the other voice)
                    late = (lambda i=i: prefetched[i] if ready[i].is_set() else None)
            if self._stop.is_set() or self._answer_cut:
                break
            self._speak_one(chunk, prefetched[i], late=late)
            if late:
                given_up.add(i)
                if prefetched[i] and prefetched[i][0] and not prefetched[i][1]:
                    prefetched[i][0].unlink(missing_ok=True)   # (came too late, or was played and is gone already)
                prefetched[i] = None
        for item in prefetched:   # files prefetched but never played (speech was interrupted)
            if item and item[0] and not item[1]:
                item[0].unlink(missing_ok=True)
        self._answer_voice = None     # (between answers the breaker alone decides)

    def _coalesce_stream_chunks(self, chunks: list[str], max_chars: int = STREAM_GROUP_CHARS) -> list[str]:
        """Merge consecutive uncached chunks up to `max_chars` so multi-sentence replies stream smoothly over one Edge
        WebSocket (avoiding mid-reply connection storms, Microsoft burst rate-limiting, and inter-sentence silences),
        while keeping disk-cached pieces separate and keeping the first prefetched bridge right after a cached opener
        short (<= 95 chars) so it finishes downloading before the opener ends."""
        if len(chunks) <= 1 or config.TTS_ENGINE != "edge" or not self.edge_ok():
            return chunks
        merged: list[str] = []
        buf = ""
        for ch in chunks:
            if self._is_cached(ch):
                if buf:
                    merged.append(buf)
                    buf = ""
                merged.append(ch)
                continue
            limit = min(max_chars, 95) if (len(merged) == 1 and self._is_cached(merged[0])) else max_chars
            if not buf:
                buf = ch
            elif len(buf) + 1 + len(ch) <= limit:
                buf = f"{buf} {ch}"
            else:
                merged.append(buf)
                buf = ch
        if buf:
            merged.append(buf)
        return merged

    def speak_live(self, live: "LiveSpeech"):
        """Speak the sentences of an answer while the AI is still writing it: the first one is streamed as soon as it
        is complete, and already-arrived subsequent uncached sentences are coalesced into smooth streamed/prefetched batches."""
        if getattr(config, "SILENT_EXECUTION_MODE", False):
            live.finished.set()
            return
        queued = time.monotonic()
        if self._saying_filler:
            self.stop()
        if not self._lock.acquire(timeout=20):
            self.stop()
            if not self._lock.acquire(timeout=5):
                live.finished.set()
                return
        batches: list[list] = []      # [text, result_tuple_or_None, is_ready_bool]
        state = {"done": False}
        ready = threading.Condition()

        def prefetch():
            from concurrent.futures import ThreadPoolExecutor
            cursor = 1
            pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tts-pre")
            try:
                while not self._stop.is_set():
                    text = live.sentence(cursor, wait=True)
                    if text is None:
                        break
                    cursor += 1
                    if not self._is_cached(text) and config.TTS_ENGINE == "edge" and self.edge_ok():
                        while True:
                            nxt = live.sentence(cursor, wait=False)
                            if nxt is None or self._is_cached(nxt) or len(text) + 1 + len(nxt) > STREAM_GROUP_CHARS:
                                break
                            text = f"{text} {nxt}"
                            cursor += 1
                    entry = [text, None, False]
                    with ready:
                        batches.append(entry)
                        ready.notify_all()

                    def _fetch_job(e=entry, t=text):
                        res = self._fetch_ahead(t) if not self._stop.is_set() and not self._answer_cut else (None, False)
                        with ready:
                            e[1] = res
                            e[2] = True
                            ready.notify_all()

                    pool.submit(_fetch_job)
                    # Backpressure: keep at most 2 in-flight prefetches ahead of playback
                    while not self._stop.is_set():
                        with ready:
                            pending_cnt = sum(1 for e in batches if not e[2])
                        if pending_cnt < 2:
                            break
                        time.sleep(0.05)
            finally:
                pool.shutdown(wait=True)
                with ready:
                    state["done"] = True
                    ready.notify_all()

        def take_entry(entry):
            with ready:
                res, entry[1] = entry[1], None
                return res

        try:
            self._stop.clear()
            self._begin_answer(None)
            self.saying = ""
            self.voice_since = 0.0
            self._answer_start = queued
            self._answer_turn = getattr(live, "turn", None)
            performance.observe("antrean_tts", time.monotonic() - queued)
            self._spoken_at = live.started
            self.speaking = True
            self.last_activity = time.time()
            events.set_status("speaking")
            if self.before_speak:
                try:
                    self.before_speak()
                except Exception:
                    pass
            threading.Thread(target=prefetch, daemon=True, name="tts-live-prefetch").start()
            first_text = live.sentence(0, wait=True)
            if first_text is not None and not self._stop.is_set() and not self._answer_cut:
                events.emit("speaking", text=first_text)
                self._speak_one(first_text)
                if not self._answer_cut:
                    live.spoken.append(first_text)
                b_idx = 0
                while not self._stop.is_set() and not self._answer_cut:
                    with ready:
                        while b_idx >= len(batches) and not state["done"] and not self._stop.is_set():
                            ready.wait(0.1)
                        if b_idx >= len(batches) or self._stop.is_set():
                            break
                        entry = batches[b_idx]
                    b_idx += 1
                    text = entry[0]
                    events.emit("speaking", text=text)
                    waiting = time.time()
                    with ready:
                        while (not entry[2] and not self._stop.is_set()
                               and self._answer_voice != "fallback"
                               and time.time() - waiting < NEXT_SENTENCE_WAIT):
                            ready.wait(0.1)
                        late = not entry[2]
                    if self._answer_voice != "fallback":
                        self._note_gap(time.time() - waiting)
                    self._speak_one(
                        text,
                        None if late else take_entry(entry),
                        late=(lambda e=entry: take_entry(e) if e[2] else None) if late else None,
                    )
                    if not self._answer_cut:
                        live.spoken.append(text)
            if live.spoken:
                joined = " ".join(live.spoken)
                if not _NOT_WORTH_REPEATING.match(joined):
                    _last_said.update(text=joined, at=time.time())
        except Exception as e:
            print(f"[TTS Error] {e}")
        finally:
            self._answer_voice = None
            with ready:
                leftover = [e[1] for e in batches if e[1]]
            for item in leftover:   # fetched but never played (speech was interrupted)
                if item and item[0] and not item[1]:
                    item[0].unlink(missing_ok=True)
            if self.after_speak:
                try:
                    self.after_speak()
                except Exception:
                    pass
            self.speaking = False
            self._paused = False
            self._stop.clear()
            self.last_activity = time.time()
            events.set_status("idle")
            self._prune_cache()
            self._lock.release()
            live.finished.set()

    def _prepare_speak_chunks(self, text: str, *, proactive: bool = False) -> list[str]:
        """Keep interactive multi-sentence replies snappy by streaming a short complete opening sentence right away
        while prefetching the coalesced remainder in parallel; never split mid-clause without terminal punctuation."""
        raw = self._quick_start(self._chunks(text))
        if (not proactive and len(raw) >= 2 and config.TTS_ENGINE == "edge" and self.edge_ok()
                and not self._is_cached(raw[0]) and raw[0].rstrip().endswith((".", "!", "?"))
                and len(raw[0]) <= 115 and sum(len(c) for c in raw) >= 150):
            return [raw[0], *self._coalesce_stream_chunks(raw[1:])]
        return self._coalesce_stream_chunks(raw)

    def _preload_proactive(self, chunks: list[str]) -> list[tuple[Path | None, bool] | None]:
        """Pre-synthesize uncached proactive alert chunks before ducking media or starting playback so alerts
        play seamlessly in one breath at 0.0 s with zero 'Sebentar' filler and zero silent media ducking."""
        out: list[tuple[Path | None, bool] | None] = [None] * len(chunks)
        if not chunks or config.TTS_ENGINE != "edge" or not self.edge_ok() or events.state.get("online") is False:
            return out
        for idx, ch in enumerate(chunks):
            if self._stop.is_set():
                break
            if self._is_cached(ch):
                continue
            res = self._synthesize(ch, ["edge"], edge_timeout=PROACTIVE_PRELOAD_TIMEOUT,
                                   use_link=(idx == 0), trip=(idx == 0))
            if not res[0]:
                break
            out[idx] = res
        return out

    def speak(self, text: str, filler: bool = False, proactive: bool = False, force: bool = False):
        if getattr(config, "SILENT_EXECUTION_MODE", False) and not force:
            return
        text = clean_for_speech(text or "")
        if not text:
            return
        queued = time.monotonic()
        if self._saying_filler:
            self.stop()                   # the answer has come: 10 s went by on 6 Nov, with the text ready after 3
        # never wait forever behind a previous sentence that got stuck (allow up to 30 s so long recaps finish cleanly)
        if not self._lock.acquire(timeout=30):
            if self.speaking:
                print("[TTS] suara sebelumnya macet — dihentikan paksa")
                self.stop()
            if not self._lock.acquire(timeout=5):
                return
        preloaded: list | None = None
        preloaded_consumed = False
        try:
            self._stop.clear()
            ctx_proactive = bool(getattr(_proactive_ctx, "active", False))
            self._proactive = bool((proactive or ctx_proactive) and not filler)
            self._preloaded_chunks = None
            chunks = [] if config.TTS_ENGINE == "sapi" else self._prepare_speak_chunks(text, proactive=self._proactive)
            if self._proactive and chunks:
                preloaded = self._preload_proactive(chunks)
                if self._stop.is_set():
                    return
                self._preloaded_chunks = preloaded
            self._answer_start = queued
            self._answer_turn = performance.current_turn()
            performance.observe("antrean_tts", time.monotonic() - queued)
            self._saying_filler = filler
            self._answer_voice, self._answer_cut = None, False
            self.saying = ""
            self.voice_since = 0.0
            self._spoken_at = time.time()
            self.speaking = True
            self.last_activity = time.time()
            events.set_status("speaking")
            events.emit("speaking", text=text)
            if self.before_speak:
                try:
                    self.before_speak()
                except Exception:
                    pass
            try:
                if config.TTS_ENGINE == "sapi":
                    self._speak_sapi(text)
                else:
                    preloaded_consumed = True
                    self._speak_chunks(chunks)
            except Exception as e:
                print(f"[TTS Error] {e}")
            finally:
                if self.after_speak:
                    try:
                        self.after_speak()
                    except Exception:
                        pass
                self.speaking = False
                self._paused = False
                self._saying_filler = False
                self._proactive = False
                self._stop.clear()
                self.last_activity = time.time()
                events.set_status("idle")
                self._prune_cache()
        finally:
            self._proactive = False
            self._preloaded_chunks = None
            if preloaded and not preloaded_consumed:
                for item in preloaded:
                    if item and item[0] and not item[1]:
                        item[0].unlink(missing_ok=True)
            self._lock.release()


class LiveSpeech:
    """An answer that arrives piece by piece (the brain passes on the AI's text while it is being written): it is cut
    into sentences, and each one is spoken as soon as it is complete (NeuralVoice.speak_live), instead of after the
    whole answer. close() = no more text is coming. covered = the brain's final reply is exactly what was spoken here,
    so it must not be said a second time."""

    MIN_CHARS = 18          # punchy sentence-1 starts quickly without choppy single-word bursts
    BREAK_RE = re.compile(r"(?<=[.!?])\s+(?=\S)|\s*\n+\s*")

    def __init__(self, shape=None):
        self.started = time.time()
        self.turn = performance.current_turn()
        self.shape = shape                  # fn(sentence, first) -> the wording to say (persona.live_sentence)
        self.raw = ""                       # all the text received
        self.spoken: list[str] = []
        self.covered = False
        self.finished = threading.Event()
        self._buffer = ""
        self._sentences: list[str] = []
        self._closed = False
        self._cond = threading.Condition()
        self._speaker = None

    def feed(self, text: str):
        if not text:
            return
        with self._cond:
            if self._closed:
                return
            self.raw += text
            self._buffer += text
            self._cut(final=False)

    def flush(self):
        """The text so far is a whole thought (the AI paused to use a tool): say what is left of it too."""
        with self._cond:
            self._cut(final=True)

    def close(self):
        with self._cond:
            if not self._closed:
                self._cut(final=True)
                self._closed = True
            self._cond.notify_all()
        if self._speaker is None:
            self.finished.set()

    def abort(self):
        """User said "stop"/"cukup": discard unspoken buffered text and never start speaking later."""
        with self._cond:
            self._buffer = ""
            self._closed = True
            self._cond.notify_all()
        if self._speaker is None:
            self.finished.set()

    def _cut(self, final: bool):
        pieces = self.BREAK_RE.split(self._buffer)
        done, rest = (pieces, "") if final else (pieces[:-1], pieces[-1])
        ready, carry = [], ""
        for piece in done:
            piece = f"{carry} {piece}".strip() if carry else piece.strip()
            if len(piece) < self.MIN_CHARS and not final:
                carry = piece
                continue
            carry = ""
            if piece:
                ready.append(piece)
        if carry:
            ready.append(carry) if final else None
        self._buffer = (f"{carry} {rest}" if carry and not final else rest).lstrip()
        for piece in ready:
            text = self.shape(piece, not self._sentences) if self.shape else piece
            text = clean_for_speech(text or "")
            if text:
                self._sentences.extend(in_clauses(text) if not self._sentences else in_clauses(text, LONG_PIECE_CHARS) if len(text) > LONG_SENTENCE_CHARS else [text])   # (see FIRST_PIECE_CHARS)
        if ready:
            self._cond.notify_all()
            if self._speaker is None and self._sentences:
                self._speaker = threading.Thread(target=tts_engine.speak_live, args=(self,), daemon=True,
                                                 name="tts-live")
                self._speaker.start()

    def sentence(self, i: int, wait: bool = True) -> str | None:
        """The i-th sentence (waiting for it while more may come); None when there is none and none will come."""
        with self._cond:
            while i >= len(self._sentences):
                if self._closed or not wait or tts_engine._stop.is_set():
                    return None
                self._cond.wait(0.2)
            return self._sentences[i]

    def speaking(self) -> bool:
        """Something was (or is being) said this way."""
        return self._speaker is not None

    def wait(self, timeout: float | None = None):
        self.finished.wait(timeout)


# Global instance
tts_engine = NeuralVoice()


_last_said = {"text": "", "at": 0.0}
_NOT_WORTH_REPEATING = re.compile(r"(?:Sebentar|Satu momen|Tunggu sebentar|Cek dulu|Baik, \S+, sedang saya proses)\b")
_protected_cache: set[Path] = set()


_proactive_ctx = threading.local()


@contextlib.contextmanager
def proactive_speech():
    """Mark `tts.speak(text)` inside this block as a proactive alert while keeping the 1-arg `tts.speak(text)` call signature."""
    prev = getattr(_proactive_ctx, "active", False)
    _proactive_ctx.active = True
    try:
        yield
    finally:
        _proactive_ctx.active = prev


def speak(text: str, *, proactive: bool = False, force: bool = False):
    if text and not _NOT_WORTH_REPEATING.match(text):
        _last_said.update(text=text, at=time.time())
    if getattr(config, "SILENT_EXECUTION_MODE", False) and not force:
        return
    use_proactive = bool(proactive or getattr(_proactive_ctx, "active", False))
    if force:
        tts_engine.speak(text, proactive=use_proactive, force=True)
    elif use_proactive:
        tts_engine.speak(text, proactive=True)
    else:
        tts_engine.speak(text)


_filler_at = {"at": 0.0}


def speak_filler(text: str):
    """"Sebentar, Tuan.": not worth repeating, and it stops the moment the answer is there."""
    if getattr(config, "SILENT_EXECUTION_MODE", False):
        return
    _filler_at["at"] = time.time()
    tts_engine.speak(text, filler=True)


def filler_said_within(seconds: float) -> bool:
    return time.time() - _filler_at["at"] < seconds


def last_spoken() -> tuple[str, float]:
    """(what Digidaw said last, when): for "tadi kamu bilang apa"."""
    return _last_said["text"], _last_said["at"]


def stop():
    tts_engine.stop()


def is_cached(text: str) -> bool:
    """Is the voice for this whole reply already in the cache (so it plays instantly)?"""
    try:
        engine = tts_engine
        chunks = engine._chunks(clean_for_speech(text or ""))
        names = engine._cache_engines()
        return bool(chunks) and all(len(c) <= CACHE_MAX_CHARS and any(_recording_ready(engine._cache_path(c, n)) for n in names)
                                    for c in chunks)
    except Exception:
        return False


WARM_EVERY_SECONDS = 1200                 # what is left is recorded over the day, not only at a start: Digidaw runs for days now
WARM_PAUSE_SECONDS = 4.0
WARM_BACKOFF, WARM_BACKOFF_MAX = 30.0, 600.0      # after a recording in advance failed: wait this long, doubled each time, at most ten minutes
# new recordings per run / per day: bursts got the voice service throttled. (200 a day until 21 Nov; the wordings grew to up to 12 per
# reply that day, and the cap was reached every day already)
WARM_PER_RUN, WARM_PER_DAY = 50, 600
BACKGROUND_QUIET_SECONDS = 18.0          # wait until active follow-up / conversation settles before background cache synthesis


def _background_should_wait() -> bool:
    """True while the user or Digidaw is in an active conversation turn, so background caching never steals Edge's burst quota."""
    if tts_engine.speaking or is_audible(1.0) or not tts_engine.edge_ok():
        return True
    if events.state.get("status") in ("listening", "thinking", "speaking"):
        return True
    return bool(tts_engine.last_activity and time.time() - tts_engine.last_activity < BACKGROUND_QUIET_SECONDS)


WARM_STATE = CACHE_DIR / "warm_state.json"


def warm_cache(phrases: list[str], pause: float = WARM_PAUSE_SECONDS):
    """Fill the voice cache with these replies, slowly, in the background. Capped (WARM_PER_RUN / WARM_PER_DAY) and
    paused while Edge is failing: many requests in a row made Microsoft throttle the voice for minutes."""
    _protected_cache.update(
        tts_engine._cache_path(chunk, "edge")
        for phrase in phrases
        for chunk in tts_engine._chunks(clean_for_speech(phrase))
        if len(chunk) <= CACHE_MAX_CHARS
    )

    def one_run() -> bool:
        """True when something is left to record."""
        import datetime
        import json
        today = datetime.date.today().isoformat()
        try:
            state = json.loads(WARM_STATE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        done_today = state.get("count", 0) if state.get("day") == today else 0
        made = 0
        left = False
        failed = 0
        for phrase in phrases:
            for chunk in tts_engine._chunks(clean_for_speech(phrase)):
                path = tts_engine._cache_path(chunk, "edge")
                if len(chunk) > CACHE_MAX_CHARS:
                    continue
                if _recording_ready(path):
                    with contextlib.suppress(OSError):
                        os.utime(path)
                    continue
                if made >= WARM_PER_RUN or done_today + made >= WARM_PER_DAY:
                    left = True
                    break
                while tts_engine.speaking or not tts_engine.edge_ok() or (pause > 0 and _background_should_wait()):
                    time.sleep(5)
                if not tts_engine.speaking and not tts_engine._lock.locked():
                    tts_engine._stop.clear()     # a stop from an earlier answer must not abort background recordings
                try:
                    tts_engine._synth_edge(chunk, path, timeout=10, use_link=None)   # never contend for live prefetch_link
                    made += 1
                    failed = 0
                except InterruptedError:
                    pass
                except Exception:
                    # A recording made in advance that fails is no reason to give the next ANSWER to the fallback voice: this used to
                    # call edge_failed(), and on an evening with a slow Edge (16 Nov: 37 "pulih kembali" in 18 minutes) answers kept
                    # coming out in the robot voice because of sentences nobody was waiting for. It waits by itself instead, longer each time.
                    failed += 1
                    if pause:                    # (a test passes pause=0 and waits for nothing)
                        time.sleep(min(WARM_BACKOFF_MAX, WARM_BACKOFF * 2 ** (failed - 1)))
                time.sleep(pause)
            if left:
                break
        try:
            storage.save_json(WARM_STATE, {"day": today, "count": done_today + made})
        except OSError:
            pass
        return left

    def run():
        if config.TTS_ENGINE != "edge":
            return
        while one_run():
            time.sleep(WARM_EVERY_SECONDS)
    threading.Thread(target=run, daemon=True, name="tts-warm-cache").start()


NEXT_QUEUE_MAX = 6                       # wordings waiting to be recorded by prepare_wordings (older ones are dropped)
_next_wordings: "queue.Queue[str]" = queue.Queue()
_next_worker: dict = {"thread": None}


def prepare_wordings(texts: list[str]):
    """The wording a reply will most likely have next time (persona._prepare_next), recorded in the background after this answer, one at a
    time and never while Digidaw speaks: the next time that reply is both new and ready."""
    if config.TTS_ENGINE != "edge":
        return
    for text in texts:
        if _next_wordings.qsize() >= NEXT_QUEUE_MAX:
            try:
                _next_wordings.get_nowait()
            except queue.Empty:
                pass
        _next_wordings.put(text)
    worker = _next_worker["thread"]
    if worker is None or not worker.is_alive():
        _next_worker["thread"] = threading.Thread(target=_record_next_wordings, daemon=True, name="tts-next-wording")
        _next_worker["thread"].start()


def _record_next_wordings():
    while True:
        try:
            text = _next_wordings.get(timeout=60)
        except queue.Empty:
            return
        try:
            for chunk in tts_engine._chunks(clean_for_speech(text))[:2]:
                path = tts_engine._cache_path(chunk, "edge")
                if len(chunk) > CACHE_MAX_CHARS or _recording_ready(path):
                    continue
                waited = time.time()
                while _background_should_wait() and time.time() - waited < 90:
                    time.sleep(1.0)
                if _background_should_wait() or not tts_engine.edge_ok():
                    break
                try:
                    tts_engine._synth_edge(chunk, path, timeout=10, use_link=None)   # never contend for live prefetch_link
                except Exception:
                    break
            time.sleep(4.0)
        except Exception:
            pass


PREPARE_MAX = 4                          # recordings per prepare(): a likely answer, not a whole speech


def prepare(text: str, first_chunks: int = 2):
    """A reply Digidaw will very likely say next ("ya" after "Mau saya bacakan?", "Terkirim ke Rina" while the
    message is being sent): its voice is made now, in the background, so it starts at once instead of ~1.3 s later.
    The wordings persona.speak() would pick from (with and without the title), only the first pieces of each (the
    rest is made while the first plays)."""
    if config.TTS_ENGINE != "edge" or not text:
        return

    def run():
        try:
            import persona
            options = persona.variants(text, tries=4)[:2]
            wanted: list[str] = []
            for option in options + [persona._add_title(o) for o in options[:1]]:
                for chunk in tts_engine._chunks(clean_for_speech(option))[:first_chunks]:
                    if len(chunk) <= CACHE_MAX_CHARS and chunk not in wanted:
                        wanted.append(chunk)
            for chunk in wanted[:PREPARE_MAX]:
                path = tts_engine._cache_path(chunk, "edge")
                if _recording_ready(path):
                    continue
                waited = time.time()
                while (tts_engine.speaking or is_audible(0.8)) and time.time() - waited < 20:
                    time.sleep(0.4)
                if not tts_engine.edge_ok():
                    return
                try:
                    tts_engine._synth_edge(chunk, path, timeout=10, use_link=None)   # (the live & prefetch links stay free)
                except Exception:
                    continue
        except Exception:
            pass
    threading.Thread(target=run, daemon=True, name="tts-prepare").start()


def prewarm():
    """Get both primary and prefetch voice connections ready while the user is still talking (eliminates 1.5 s cold gaps on sentence 2)."""
    if getattr(config, "SILENT_EXECUTION_MODE", False):
        return
    if config.TTS_ENGINE == "edge" and tts_engine.edge_ok():
        try:
            tts_engine.link.prewarm()
            tts_engine.prefetch_link.prewarm()
        except Exception:
            pass


def is_speaking() -> bool:
    return tts_engine.is_speaking()


_REAL_IS_SPEAKING = is_speaking


def voice_seconds() -> float:
    return tts_engine.voice_seconds()


def pause():
    tts_engine.pause()


def resume():
    tts_engine.resume()


_DIGIT_WORDS = ("nol", "satu", "dua", "tiga", "empat", "lima", "enam", "tujuh", "delapan", "sembilan")


def _number_words_id(n: int) -> set[str]:
    out: set[str] = set()
    if n < 0:
        out.add("minus")
        n = -n
    for ch in str(n):
        out.add(_DIGIT_WORDS[int(ch)])
    if n == 10:
        out.add("sepuluh")
    elif n == 11:
        out.add("sebelas")
    elif 12 <= n <= 19:
        out.update((_DIGIT_WORDS[n - 10], "belas"))
    elif 20 <= n <= 99:
        out.update((_DIGIT_WORDS[n // 10], "puluh"))
        if n % 10:
            out.add(_DIGIT_WORDS[n % 10])
    elif 100 <= n <= 999:
        out.add("seratus" if n // 100 == 1 else "ratus")
        if n // 100 > 1:
            out.add(_DIGIT_WORDS[n // 100])
        if n % 100:
            out |= _number_words_id(n % 100)
    elif n >= 1000:
        out.add("seribu" if n // 1000 == 1 else "ribu")
        if n % 1000:
            out |= _number_words_id(n % 1000)
    return out


def _saying_word_set(raw: str) -> set[str]:
    low = (raw or "").lower()
    tokens = set(re.sub(r"[^\w\s]", " ", low).split())
    if "+" in low:
        tokens.add("plus")
    for num_str in re.findall(r"\d{1,4}", low):
        tokens |= _number_words_id(int(num_str))
    for w in list(tokens):
        phon = w.replace("ph", "f").replace("v", "f").replace("y", "i")
        if phon != w:
            tokens.add(phon)
        m = re.match(r"^(anti|auto|multi|inter|super|cyber|micro)([a-z]{4,})$", w)
        if m:
            tokens.update((m[1], m[2], m[2].replace("ph", "f").replace("v", "f").replace("y", "i")))
    return tokens


def echo_of_own_voice(plain_words: str) -> bool:
    """Is what was heard over Digidaw's voice only words it is saying itself right now?"""
    import difflib
    saying = _saying_word_set(tts_engine.saying)
    words = plain_words.split()
    if not words or not saying:
        return False
    hits = 0
    for word in words:
        phon = word.replace("ph", "f").replace("v", "f").replace("y", "i")
        if word in saying or phon in saying or (
            len(word) >= 4 and any(len(s) >= 4 and difflib.SequenceMatcher(None, phon, s).ratio() >= 0.80 for s in saying)
        ):
            hits += 1
    return hits >= max(1, len(words) * 0.6)   # (a mishearing or two among them)


def spoke_since(t: float) -> bool:
    return tts_engine.spoke_since(t)


def is_audible(tail: float = 0.3) -> bool:
    return tts_engine.is_audible(tail)


_REAL_IS_AUDIBLE = is_audible


def is_emitting_sound(tail: float = 0.45) -> bool:
    """True only when audio was actually coming out of the speakers within `tail` s (False during silent inter-sentence waits)."""
    return bool(tts_engine.speaking and (time.time() - tts_engine.last_activity < tail))


def voice_ended_at() -> float:
    """When Digidaw's voice last came out of the speakers (now, while it talks)."""
    return time.time() if tts_engine.speaking else tts_engine.last_activity


def preload_fallback():
    tts_engine.preload_fallback()


def preload(phrases: list[str]):
    tts_engine.preload(phrases)


def set_hooks(before=None, after=None):
    tts_engine.before_speak = before
    tts_engine.after_speak = after


if __name__ == "__main__":
    speak("Selamat datang kembali, Tuan. Semua sistem sudah online.")
    speak("Good evening, Sir. All systems are online and at your service.")
