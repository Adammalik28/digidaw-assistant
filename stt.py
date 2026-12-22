"""
Voice input.

A capture thread keeps the microphone open and cuts the audio into phrases. A bounded pool handles
local wake checks and recognition. Results are delivered in speaking order, even when recognition
finishes out of order. Text mode never starts capture.

Phrases are detected with WebRTC voice-activity detection (VAD): it recognises the shape of human
speech instead of just loudness, so soft words are caught, fan/room noise is ignored, and the end
of a sentence is detected after only ~0.5 s of silence. If you pause briefly and keep talking, the
pieces are merged back into one sentence before DIGIDAW acts on it. While DIGIDAW is
speaking the microphone is gated (fed silence) so he never hears himself.

Without webrtcvad (or if the mic can't run at 16 kHz) an energy-threshold detector is used instead.
"""
import array
import math
import re
import sys
import time
import queue
import warnings
import threading
import collections
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import DefaultCookiePolicy

import pyaudio
import requests
import speech_recognition as sr

import config
from digidaw import performance, listening as input_meter
import diag
import logfile
import metrics
import name_spotter

# Google's speech service, over one kept-alive connection instead of a new one per sentence (the library's way: a
# DNS lookup and a TCP handshake every time; on a lossy network the lookup alone sometimes took 5 s). HTTPS: what the
# user says is not sent in clear text (the library uses plain http).
GOOGLE_STT_URL = "https://www.google.com/speech-api/v2/recognize"
OWN_SOUND_SHARE = 0.75    # aec.own_sound_share: a phrase this much the laptop's own sound is the video, not the user. Measured live 9 Nov: speech from the speakers 0.79-0.94,
                          # a "person" (another speaker, not in the monitor) over it: not even counted (the speakers weren't the main sound)
WEAK_CALL_SHARE = 0.5     # a call only the laptop heard (name detector or Whisper, Google wrote other words) needs less of the speakers than this. On 11 Nov 30 chimes
                          # led to nothing while video played; phrases of 0.4-0.75 speaker sound got through the gate above. A call Google writes as "Digidaw" is not affected.
WAKE_PHRASE_RE = re.compile(
    r"(?:[\w-]+ ){0,2}?(aktif|mode on|mode aktif|aktifkan|bangun|bangun tidur|bangun pagi|mode bangun|"
    r"aktif lagi|aktif kembali|saya bangun|aku bangun|gue bangun|sudah bangun|udah bangun|baru bangun|"
    r"saya sudah bangun|saya udah bangun|aku sudah bangun|aku udah bangun|"
    r"(?:daya|kaya|cahaya|sayang|saja|saia) bangun|(?:saya|aku) (?:bangunan|bangunin)|selamat pagi|hidup|dengarkan lagi)",
    re.IGNORECASE,
)
SILENT_CALL_SECONDS = 3.5 # a sound Google reads nothing in, with the name detector sure: a call under music up to this long (2-3 s on 6 Nov). 4-6 s of a TV's
                          # voices chimed and "welcomed back" an empty room on 11 Nov
REPEATED_RE = re.compile(r"^(.{3,30}?)(?:[\s.,!?]+\1){2,}[\s.,!?]*$", re.IGNORECASE)   # "Terima kasih. Terima kasih. Terima kasih": what Whisper writes for music
SECOND_EAR_SECONDS = 0.8  # (a shorter sound in a wait is mostly nothing, and a command is at least two words)
WAKE_LENGTH = (0.3, 1.8)  # seconds: "Digidaw" alone; the laptop's recognizer "hears" the name in longer music / TV


def offline_available() -> bool:
    """Whether voice commands can still be transcribed when the online service is unreachable."""
    if not config.OFFLINE_STT:
        return False
    import local_stt
    return local_stt.available(local_stt.OFFLINE_MODEL)


def sounds_like_name(text: str) -> bool:
    """Does Google's text confirm the name the laptop heard: the name (or an alias) itself, or a short phrase that
    sounds like it ("pigi chord" 0.53, "gigi kau" 0.57)? Chatter scores below 0.3 ("tulang lunak", "kok bisa")."""
    import difflib
    import local_stt
    if local_stt.mentions_wake(text):
        return True
    words = text.lower().split()
    if not 1 <= len(words) <= 3:
        return False
    key = "".join(words)
    return max(difflib.SequenceMatcher(None, "digidaw", key[i:i + 8]).ratio()
               for i in range(max(1, len(key) - 6))) >= 0.5
def confirm_alias(local: str | None, text: str) -> str:
    """The laptop's own recognizer heard "Digidaw" itself, and Google wrote one of the words it mishears the name as
    ("digital, ganti lampu ke hijau"): two recognizers agree it's a call, so the name is written as such and the
    phrase counts as a sure call (an alias alone only lets commands that start like one through)."""
    if not local or not text:
        return text
    import core
    import local_stt
    if core.WAKE_RE.search(text):
        return text
    if core.WAKE_RE.search(local):
        start_re, end_re = core._alias_patterns()
        if start_re and (m := start_re.match(text)):
            return ("Digidaw " + text[m.end():].lstrip(" ,.!?")).strip()
        if end_re and (m := end_re.search(text)) and m.start() > 0:
            return text[:m.start()].rstrip(" ,.!?") + ", Digidaw"
    if (core.WAKE_RE.search(local) or local_stt.FUZZY_WAKE.search(local)):
        wake = WAKE_PHRASE_RE.fullmatch(text.strip().lower().strip(" .,!?"))
        if wake:
            return f"Digidaw {wake[1]}"
    return text


# a phrase ending like this isn't finished ("lebih…", "pindah ke…"): wait a little longer for the rest of it
# a verb alone too: "buka" (17 times in the log), the user then said it all over again ("buka" … "buka Firefox")
DANGLING_RE = re.compile(r"\b(?:lebih|agak|paling|kurang|ke|di|dari|yang|dan|atau|tapi|untuk|buat|dengan|kalau|"
                         r"jadi|biar|supaya|mau|ingin|pengen|tolong|coba|warna|mode|sama)[\s,.]*$|"
                         r"^\s*(?:buka|tutup|pindah|matikan|nyalakan|hidupkan|putar|jalankan|ubah|ganti|atur)[\s,.]*$", re.IGNORECASE)
DANGLING_HOLD = 1.6        # seconds after such a phrase ends (the usual mid-sentence gap is config.STT_MERGE_GAP)


def dangling(text: str) -> bool:
    return bool(DANGLING_RE.search(text or ""))


def _new_google_session():
    session = requests.Session()
    session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))   # no cookies, as before: not traceable
    return session


_google_session = _new_google_session()
# A request that got no answer after this long is asked again over a new connection, and the first answer counts. On 12 Nov four commands in
# one evening waited 6-14 s: one request hung on a Wi-Fi that stalled (router ping 9-625 ms) until the 7 s timeout, though a new request a
# moment later went through in 0.5 s. Normal answers take 0.3-0.5 s (p90 under 1 s), so this is rarely reached.
GOOGLE_ASK_AGAIN_AFTER = 1.5
# Google drops or cuts the last word when the recording ends right after it: "buka Fire", "putuskan bluetooth real", "ganti", "matikan",
# "volume ke 7" for seventy, "lampu model sa" (dozens in the log of 12-15 Nov, each said again). A phrase ends 280-400 ms after the last
# loud frame, and a quiet last syllable is already inside that. Measured 15 Nov on 16 sentences in the fallback voice, each clear and with
# a quiet ending in a noisy room: with this much silence added after the same audio 7 readings changed, all 7 to the whole sentence, and
# noise alone stayed unread. It costs no waiting: the silence is added, not listened for.
GOOGLE_QUIET_END_MS = 400


def normalize_quiet_audio(audio):
    """Gently boost quiet speech phrases (e.g. distant voice or low mic gain) up to 4x without clipping
    before sending to Google Speech Recognition. Leaves normal/loud speech and pure silence untouched."""
    if audio is None or getattr(audio, "sample_width", 2) != 2:
        return audio
    try:
        raw = audio.frame_data
        if not raw or len(raw) < 640:
            return audio
        rms = audioop.rms(raw, 2)
        peak = audioop.max(raw, 2)
        if rms < 40 or rms >= 1100 or peak >= 10000 or peak <= 0:
            return audio
        gain = min(4.0, 2200.0 / rms, 22000.0 / peak)
        if gain <= 1.25:
            return audio
        boosted = audioop.mul(raw, 2, gain)
        return sr.AudioData(boosted, audio.sample_rate, audio.sample_width)
    except Exception:
        return audio


def with_quiet_end(audio):
    """The phrase with GOOGLE_QUIET_END_MS of silence after it, for Google."""
    try:
        extra = b"\0" * (audio.sample_rate * GOOGLE_QUIET_END_MS // 1000 * audio.sample_width)
        return sr.AudioData(audio.frame_data + extra, audio.sample_rate, audio.sample_width)
    except Exception:
        return audio


_hedge_ctx = threading.local()


def _worth_hedging_audio(audio, *, expected: bool = False) -> bool:
    """Return True when a slow (>1.5 s) Google STT request deserves a speculative second HTTP POST (`google_ditanya_lagi`).
    Always True during an active conversation/wake turn (`expected=True`); skips duplicate uploads on short, low-energy,
    or unvoiced ambient room noise so clatter/fan hum never triggers double HTTP requests."""
    if expected or audio is None:
        return True
    try:
        raw = getattr(audio, "frame_data", b"") or b""
        rate = int(getattr(audio, "sample_rate", 16000) or 16000)
        width = int(getattr(audio, "sample_width", 2) or 2)
        if width != 2 or rate <= 0 or not raw:
            return True
        duration = len(raw) / float(rate * width)
        if duration < 0.55 or len(raw) < 640:
            return False
        rms = audioop.rms(raw, 2)
        if rms < 180:
            return False
        if webrtcvad is not None and rate in (8000, 16000, 32000, 48000):
            frame_bytes = int(rate * 0.03) * 2
            if frame_bytes > 0 and len(raw) >= frame_bytes * 4:
                vad = webrtcvad.Vad(2)
                total_f = voiced_f = 0
                for off in range(0, len(raw) - frame_bytes + 1, frame_bytes):
                    total_f += 1
                    if vad.is_speech(raw[off:off + frame_bytes], rate):
                        voiced_f += 1
                if total_f >= 4 and (voiced_f / float(total_f)) < 0.25:
                    return False
        return True
    except Exception:
        return True


NON_HEDGED_TIMEOUT = 4.5   # cap non-hedged quiet/short Google STT requests so slow Wi-Fi never stalls 15 s


def _post_to_google(url, data, headers, timeout):
    """The answer to one recognition request. Asked a second time, over a new connection, when the first hangs or its kept connection turns
    out dead ("Remote end closed connection" after sitting idle); raises the requests error when neither answers."""
    global _google_session
    answers: queue.Queue = queue.Queue()
    allow_hedge = bool(getattr(_hedge_ctx, "allow", True))

    def post(session, which):
        try:
            answers.put((which, session, session.post(url, data=data, headers=headers, timeout=timeout), None))
        except Exception as e:
            answers.put((which, session, None, e))

    def ask(session, which):
        threading.Thread(target=post, args=(session, which), daemon=True, name=f"stt-google-post-{which}").start()

    started = time.monotonic()
    delay = performance.retry_delay("google_stt", GOOGLE_ASK_AGAIN_AFTER)
    ask(_google_session, 1)
    eff_deadline = (time.time() + min(NON_HEDGED_TIMEOUT, timeout)) if not allow_hedge else (time.time() + timeout + GOOGLE_ASK_AGAIN_AFTER + 2)
    waiting, again, error, deadline = 1, False, None, eff_deadline
    while waiting:
        try:
            wait_s = max(0.05, deadline - time.time()) if (again or not allow_hedge) else delay
            which, session, response, failed = answers.get(timeout=wait_s)
        except queue.Empty:
            if again or not allow_hedge:
                break
            again, waiting = True, waiting + 1
            metrics.count("google_ditanya_lagi")
            ask(_new_google_session(), 2)
            continue
        waiting -= 1
        if response is not None:
            if which == 2:
                _google_session = session         # the new connection is the one that works: keep it
            duration = time.monotonic() - started
            performance.observe("google_stt", duration)
            performance.outcome("Google STT", duration < 2.5)
            return response
        error = error or failed
        if not again and isinstance(failed, requests.ConnectionError):
            again, waiting = True, waiting + 1
            ask(_new_google_session(), 2)
    raise error or requests.Timeout("no answer from the speech service")

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    import audioop               # Python 3.13+: provided by the audioop-lts package

try:
    import webrtcvad
except ImportError:
    webrtcvad = None

import linux_desktop
_device_scan_quiet = linux_desktop.quiet_stderr     # PortAudio's device scan otherwise floods the console



class _SharedPortAudio:
    """PortAudio started once for the whole run. speech_recognition starts and stops ("terminate") PortAudio every
    time the microphone is (re)opened; after an audio buffer overrun the microphone is reopened, and stopping
    PortAudio then hits a failing assertion in its JACK backend (PipeWire) that aborts the WHOLE process
    ("Fatal Python error: Aborted"). Never stopping it avoids that path; reopening the stream still works."""
    _instance = None

    def __init__(self, module):
        self._module = module

    def __getattr__(self, name):
        return getattr(self._module, name)

    def PyAudio(self):
        if _SharedPortAudio._instance is None:
            _SharedPortAudio._instance = self._module.PyAudio()
        return _KeptPyAudio(_SharedPortAudio._instance)


class _KeptPyAudio:
    def __init__(self, audio):
        self._audio = audio

    def __getattr__(self, name):
        return getattr(self._audio, name)

    def terminate(self):
        pass             # see _SharedPortAudio


def _keep_portaudio(microphone):
    microphone.pyaudio_module = _SharedPortAudio(microphone.pyaudio_module)
    return microphone


# Guard sr.Microphone.__exit__ against 'NoneType' object has no attribute 'close' on open failures
_orig_mic_exit = sr.Microphone.__exit__


def _safe_mic_exit(self, exc_type, exc_val, exc_tb):
    if getattr(self, "stream", None) is not None:
        try:
            self.stream.close()
        except Exception:
            pass
    self.stream = None


sr.Microphone.__exit__ = _safe_mic_exit

GATE_TAIL_SECONDS = 8.0


try:
    import numpy as _np
    from scipy.signal import sosfilt as _sosfilt
except ImportError:
    _np = None
    _sosfilt = None


class _HighPass:
    """Takes away what's below the voice. A low rumble in the room (22-42 Hz, 3000+ on the meter, 5 Nov) passes for speech: phrases
    never ended, so a call came out 3.4 s late inside 5 s of noise. Two Butterworth biquads, 24 dB per octave."""

    def __init__(self, cutoff: float, rate: int):
        w = 2 * math.pi * cutoff / rate
        cos, alpha = math.cos(w), math.sin(w) / math.sqrt(2)
        norm = 1 + alpha
        self.b0, self.b1 = (1 + cos) / 2 / norm, -(1 + cos) / norm
        self.a1, self.a2 = -2 * cos / norm, (1 - alpha) / norm
        self.state = [0.0, 0.0, 0.0, 0.0]
        if _sosfilt is not None and _np is not None:
            self._sos = _np.array(
                [[self.b0, self.b1, self.b0, 1.0, self.a1, self.a2],
                 [self.b0, self.b1, self.b0, 1.0, self.a1, self.a2]],
                dtype=_np.float64,
            )
            self._zi = _np.zeros((2, 2), dtype=_np.float64)
        else:
            self._sos = None
            self._zi = None

    def __call__(self, frame: bytes) -> bytes:
        if self._sos is not None:
            x = _np.frombuffer(frame, dtype=_np.int16).astype(_np.float64)
            if x.size == 0:
                return frame
            y, self._zi = _sosfilt(self._sos, x, zi=self._zi)
            return _np.clip(y, -32768.0, 32767.0).astype(_np.int16).tobytes()
        samples = array.array("h", frame)
        b0, b1, a1, a2 = self.b0, self.b1, self.a1, self.a2
        s1, s2, s3, s4 = self.state
        for i, x in enumerate(samples):
            y = b0 * x + s1                  # (b2 == b0)
            s1 = b1 * x - a1 * y + s2
            s2 = b0 * x - a2 * y
            z = b0 * y + s3
            s3 = b1 * y - a1 * z + s4
            s4 = b0 * y - a2 * z
            samples[i] = -32768 if z < -32768 else 32767 if z > 32767 else int(z)
        self.state = [s1, s2, s3, s4]
        return samples.tobytes()


class _VadSegmenter:
    """Turns a stream of 30 ms frames into phrases using WebRTC VAD + a relative energy gate."""

    FRAME_MS = 30
    START_WINDOW, START_VOICED = 5, 3      # 3 voiced frames out of the last 5 (~90 ms) starts a phrase
    PREROLL_MS = 300                       # audio kept from just before speech started
    TRAIL_KEEP_MS = 500                    # what the detector calls silence after the last word is kept: a soft ending ("Fire-fox", "kuli-ah")
                                           # is often in it. (All of it: costs nothing, the phrase ended anyway.)
    MIN_VOICED_MS = 240                    # shorter blips (clicks, coughs) are dropped
    FAST_END_SILENCE_MS = 280              # shorter end-of-phrase wait when actively awaiting a short command (~100 ms faster)
    ENERGY_FACTOR = 2.5                    # a speech frame must also be this much louder than the room (1.8: phrases never ended in
                                           # a noisy room; 3.5: a soft call was lost. Measured on recordings, 5 Nov)

    def __init__(self, sample_rate: int, fast_end=None):
        self.rate = sample_rate
        self.fast_end = fast_end
        self.frame_samples = sample_rate * self.FRAME_MS // 1000
        self.vad = webrtcvad.Vad(config.STT_VAD_AGGRESSIVENESS)
        self.end_frames = max(1, config.STT_END_SILENCE_MS // self.FRAME_MS)
        self.fast_end_frames = min(self.end_frames, max(1, (self.FAST_END_SILENCE_MS + self.FRAME_MS - 1) // self.FRAME_MS))
        self.max_frames = int(config.PHRASE_TIME_LIMIT * 1000 / self.FRAME_MS)
        self.energies = collections.deque(maxlen=int(5000 / self.FRAME_MS))   # ~5 s for the noise floor
        self._floor = 0
        self._floor_age = 0
        self.reset()

    def reset(self):
        self.triggered = False
        self.frames: list[bytes] = []
        self.voiced = 0
        self.longest_pause = 0
        self.silence_run = 0
        self.recent = collections.deque(maxlen=self.START_WINDOW)
        self.preroll = collections.deque(maxlen=self.PREROLL_MS // self.FRAME_MS)
        self.started_at = None

    def _is_speech(self, frame: bytes) -> bool:
        energy = audioop.rms(frame, 2)
        self.energies.append(energy)
        self._floor_age += 1
        if self._floor_age >= 10 or len(self.energies) < 15:
            self._floor_age = 0
            self._floor = sorted(self.energies)[len(self.energies) // 5]   # 20th percentile = room noise
        gate = input_meter.threshold(self._floor, self.ENERGY_FACTOR)
        speech = energy > gate and self.vad.is_speech(frame, self.rate)
        input_meter.note(energy, self._floor, gate, speech, audioop.max(frame, 2))
        return speech

    def feed(self, frame: bytes, now: float) -> bytes | None:
        """Add one frame; returns the phrase audio when a phrase has just ended."""
        speech = self._is_speech(frame)
        if not self.triggered:
            self.preroll.append(frame)
            self.recent.append(speech)
            if sum(self.recent) >= self.START_VOICED:
                self.triggered = True
                self.frames = list(self.preroll)
                self.voiced = sum(self.recent)
                self.silence_run = 0
                self.started_at = now - len(self.frames) * self.FRAME_MS / 1000
            return None

        self.frames.append(frame)
        if speech:
            self.voiced += 1
            self.longest_pause = max(self.longest_pause, self.silence_run)
            self.silence_run = 0
        else:
            self.silence_run += 1
        target_end = self.fast_end_frames if (self.fast_end and self.fast_end()) else self.end_frames
        target_end = input_meter.ending(target_end, self.end_frames, self.voiced, self.longest_pause)
        if self.silence_run >= target_end or len(self.frames) >= self.max_frames:
            return self.finish()
        return None

    def finish(self) -> bytes | None:
        """End the current phrase now (returns None if it was too short to be speech)."""
        if not self.triggered:
            return None
        self.trailing_seconds = self.silence_run * self.FRAME_MS / 1000
        extra_silence = max(0, self.silence_run - self.TRAIL_KEEP_MS // self.FRAME_MS)
        audio = b"".join(self.frames[:len(self.frames) - extra_silence])
        long_enough = self.voiced * self.FRAME_MS >= self.MIN_VOICED_MS
        self.reset()
        return audio if long_enough else None


class _MicGate:
    """Energy-threshold fallback: wraps the microphone stream for SpeechRecognition's listen().

    - While is_muted() (DIGIDAW speaking) it returns silence.
    - The threshold only learns from quiet audio (SpeechRecognition 3.17 also adapts during speech,
      which cuts off the quieter end of sentences), except when sound stays loud for several seconds
      without a pause (music, TV), where it may rise so phrases can still end.
    """

    SUSTAINED_NOISE_SECONDS = 6.0

    def __init__(self, stream, recognizer, is_muted, sample_rate, chunk):
        self._stream = stream
        self._rec = recognizer
        self._is_muted = is_muted
        recognizer.dynamic_energy_threshold = False
        self._seconds_per_chunk = chunk / float(sample_rate)
        self._damping = recognizer.dynamic_energy_adjustment_damping ** self._seconds_per_chunk
        self._ratio = recognizer.dynamic_energy_ratio
        self._loud_for = 0.0

    def read(self, size):
        data = self._stream.read(size)
        if self._is_muted():
            self._loud_for = 0.0
            return bytes(len(data))
        energy = audioop.rms(data, 2)
        rec = self._rec
        if energy > rec.energy_threshold:
            self._loud_for += self._seconds_per_chunk
            if self._loud_for < self.SUSTAINED_NOISE_SECONDS:
                return data   # someone is talking: leave the threshold alone
        else:
            self._loud_for = 0.0
        target = energy * self._ratio
        rec.energy_threshold = max(config.STT_MIN_ENERGY,
                                   rec.energy_threshold * self._damping + target * (1 - self._damping))
        return data

    def close(self):
        self._stream.close()


def _preferred_input(p) -> dict | None:
    """Use PipeWire's own ALSA device. Through ALSA's "default" device, 16 kHz capture with the
    480-frame VAD buffer corrupts memory in PortAudio and crashes Digidaw; "pipewire" resamples safely."""
    devices = [p.get_device_info_by_index(i) for i in range(p.get_device_count())]
    for name in ("pipewire", "pulse"):
        for d in devices:
            if d.get("name") == name and d.get("maxInputChannels", 0) > 0:
                return d
    return None


class SpeechToText:
    MAX_PHRASES = 8
    RECOGNITION_WORKERS = 3

    def __init__(self, language=None):
        self.recognizer = sr.Recognizer()
        self.recognizer.pause_threshold = config.STT_PAUSE_THRESHOLD
        self.recognizer.operation_timeout = 7    # never hang forever on a slow network
        self.language = language or config.STT_LANGUAGE
        self.microphone = None
        self.device_index = None
        self.is_available = False
        self.device_name = ""
        self.mode = "energy"
        self.vad_microphone = None
        self.phrase_in_progress_since = None     # set while the user is mid-phrase (VAD mode)
        self.last_frame_at = 0.0                 # the microphone last delivered sound (VAD mode)
        self.phrases_heard = 0
        self._voices: collections.deque = collections.deque(maxlen=40)    # (started, ended, future of voiceprint.score_sound) of the last phrases
        self._other_voice_at = 0.0
        self._capture_gen = 0                    # a stalled capture thread is replaced; the old one then stops
        self._segmenter = None
        self._running = threading.Event()
        self._phrases: queue.Queue = queue.Queue(maxsize=self.MAX_PHRASES)
        self._mic_lock = threading.Lock()
        self._connection_lock = threading.Lock()
        self._probe_cancel: threading.Event | None = None
        self.gate_failed = False
        self.offline_heard = collections.deque(maxlen=8)

    def prepare_microphone(self) -> bool:
        """Only probe audio devices on a voice request. Imports and --text must not open an input."""
        with self._mic_lock:
            if not self.is_available:
                with _device_scan_quiet():
                    self._init_microphone()
            return self.is_available

    def _init_microphone(self):
        """Safely find and initialize a working microphone."""
        # First test PyAudio device availability
        p = None
        working_index = None
        self.mode = "energy"
        self.vad_microphone = None
        self.device_index = None
        self.device_name = ""

        try:
            p = pyaudio.PyAudio()
            # Try to test default first
            try:
                def_info = _preferred_input(p) or p.get_default_input_device_info()
                def_idx = def_info.get("index")
                stream = p.open(format=pyaudio.paInt16, channels=1, rate=int(def_info.get('defaultSampleRate', 16000)), input=True, input_device_index=def_idx, frames_per_buffer=1024)
                stream.close()
                working_index = def_idx
                self.device_name = def_info.get("name", "Default Microphone")
            except Exception:
                pass

            # If default failed, scan other input devices
            if working_index is None:
                for i in range(p.get_device_count()):
                    info = p.get_device_info_by_index(i)
                    if info.get("maxInputChannels", 0) > 0:
                        try:
                            stream = p.open(format=pyaudio.paInt16, channels=1, rate=int(info.get('defaultSampleRate', 16000)), input=True, input_device_index=i, frames_per_buffer=1024)
                            stream.close()
                            working_index = i
                            self.device_name = info.get("name", f"Microphone {i}")
                            break
                        except Exception:
                            continue

            # VAD needs 16 kHz audio; most Windows drivers resample for us
            if working_index is not None and webrtcvad and config.STT_USE_VAD:
                try:
                    stream = p.open(format=pyaudio.paInt16, channels=1, rate=16000, input=True,
                                    input_device_index=working_index, frames_per_buffer=480)
                    stream.close()
                    self.mode = "vad"
                except Exception:
                    self.mode = "energy"
        except Exception as e:
            print(f"[Microphone Init Error] {e}")
        finally:
            if p:
                try:
                    p.terminate()
                except Exception:
                    pass

        # If a working device was found, initialize SpeechRecognition Microphone
        if working_index is not None:
            try:
                mic = _keep_portaudio(sr.Microphone(device_index=working_index))
                with mic as source:
                    self.recognizer.adjust_for_ambient_noise(source, duration=0.5)
                self.microphone = mic
                self.device_index = working_index
                self.is_available = True
                if self.mode == "vad":
                    self.vad_microphone = _keep_portaudio(sr.Microphone(device_index=working_index, sample_rate=16000,
                                                                        chunk_size=480))
            except Exception:
                self.microphone = None
                self.is_available = False
        else:
            self.microphone = None
            self.is_available = False

    # ───────────────────────── continuous listening ─────────────────────────

    def start_background(self, on_text, is_muted=lambda: False) -> bool:
        """Listen continuously. on_text(text, started, ended) runs on the recognition thread for
        every recognized utterance; started/ended are wall-clock times of the captured audio."""
        if self._running.is_set() or not self.prepare_microphone():
            return False
        self._running.set()
        with self._connection_lock:
            if not self.online and self._probe_cancel is None:
                self._start_probe()
        capture = self._capture_loop_vad if self.mode == "vad" else self._capture_loop_energy
        threading.Thread(target=capture, args=(is_muted,), daemon=True, name="stt-capture").start()
        threading.Thread(target=self._recognize_loop, args=(on_text,), daemon=True, name="stt-recognize").start()
        if self.mode == "vad":
            threading.Thread(target=self._watch_mic, args=(is_muted,), daemon=True, name="stt-mic-watch").start()
        return True

    MIC_STALL_SECONDS = 8          # no sound at all from the microphone this long: its stream is stuck
    MIC_LOUD_LEVEL = 26000         # the limit is 32767: at 142% Google missed the name in 38% of calls instead of 11%
    MIC_SILENT_LEVEL = 3           # a real room is never this quiet: the microphone only sends zeros (muted?)

    def mic_report(self) -> str:
        """'level ruangan 40–2100, 3 frasa' for the log: is the microphone really hearing anything?"""
        seg = self._segmenter
        levels = sorted(seg.energies) if seg and seg.energies else []
        if not levels:
            return "belum ada suara dari mikrofon"
        loud = " (mikrofon terlalu keras: suara bisa pecah, cek volumenya)" if levels[-1] >= self.MIC_LOUD_LEVEL else ""
        return f"level ruangan {levels[len(levels) // 5]}–{levels[-1]}, {self.phrases_heard} frasa tertangkap{loud}"

    def _watch_mic(self, is_muted):
        """A microphone that stops delivering sound (its stream stuck after a device change) or delivers only
        silence used to leave Digidaw deaf without a word. Now it says so, and a stuck stream is opened again."""
        import events
        started, told_level, told_stall, reported = time.time(), False, False, False
        last_tick = started
        last_gain_check = 0.0
        while self._running.is_set():
            time.sleep(2)
            if not self._running.is_set():
                break
            now = time.time()
            if now - last_gain_check >= 12.0:
                last_gain_check = now
                try:
                    import pc_control
                    pc_control.ensure_mic_level()
                except Exception:
                    pass
            if now - last_tick > 30:             # the laptop slept (suspend): wait briefly for PipeWire source before reopening
                last_tick = self.last_frame_at = now
                print("[STT] laptop bangun dari tidur: menunggu audio siap lalu menyegarkan mikrofon")
                _wait_pipewire_ready(timeout=4.0)
                self._capture_gen += 1
                try:
                    self.vad_microphone = _keep_portaudio(sr.Microphone(device_index=self.device_index,
                                                                        sample_rate=16000, chunk_size=480))
                    threading.Thread(target=self._capture_loop_vad, args=(is_muted,), daemon=True,
                                     name="stt-capture").start()
                except Exception as e:
                    print(f"[STT] mikrofon pasca-bangun belum siap ({e}); akan dicoba lagi")
                continue
            last_tick = now
            if not reported and now - started > 20:
                reported = True
                print(f"[STT] mikrofon: {self.mic_report()}")
            stalled_for = now - (self.last_frame_at or started)
            if stalled_for > (self.MIC_STALL_SECONDS if self.last_frame_at else 20):   # (opening takes a moment)
                if not told_stall:
                    told_stall = True
                    print(f"[STT] mikrofon tidak mengirim suara sejak {stalled_for:.0f} dtk: dibuka ulang")
                    import metrics
                    metrics.count("mikrofon_macet")
                    events.emit("alert", text="Mikrofon tidak mengirim suara; sedang dibuka ulang.", level="warning",
                                push=False)
                self.last_frame_at = now             # (one new try per MIC_STALL_SECONDS)
                self._capture_gen += 1
                try:                                 # a new microphone object: the stuck one is still "in use"
                    self.vad_microphone = _keep_portaudio(sr.Microphone(device_index=self.device_index,
                                                                        sample_rate=16000, chunk_size=480))
                except Exception as e:
                    print(f"[STT] mikrofon tidak bisa dibuka ulang: {e}")
                    continue
                threading.Thread(target=self._capture_loop_vad, args=(is_muted,), daemon=True,
                                 name="stt-capture").start()
                continue
            if told_stall and stalled_for < 2:
                told_stall = False
                print("[STT] mikrofon mengirim suara lagi")
            seg = self._segmenter
            if seg and len(seg.energies) == seg.energies.maxlen and not is_muted():
                loudest = max(seg.energies)
                if loudest <= self.MIC_SILENT_LEVEL and not told_level:
                    mic = events.state.get("voice_input", {})
                    if mic.get("muted") or mic.get("volume") == 0:
                        continue
                    told_level = True
                    print("[STT] mikrofon hanya mengirim keheningan (mati / di-mute?): Digidaw tidak bisa mendengar")
                    events.emit("alert", text="Mikrofon hanya mengirim keheningan. Cek apakah mic di-mute.",
                                level="warning", push=False)
                elif loudest > self.MIC_SILENT_LEVEL * 4:
                    told_level = False

    def stop_background(self):
        self._running.clear()
        self._capture_gen += 1
        self.phrase_in_progress_since = None
        with self._connection_lock:
            if self._probe_cancel is not None:
                self._probe_cancel.set()
                self._probe_cancel = None

    def _enqueue_phrase(self, audio, started: float, ended: float):
        """Keep capture moving under load. The oldest recording is the least useful one."""
        while self._running.is_set():
            try:
                self._phrases.put_nowait((audio, started, ended))
                return
            except queue.Full:
                try:
                    self._phrases.get_nowait()
                except queue.Empty:
                    continue
                metrics.count("frasa_antrean_penuh")

    _recording = None

    def record_for(self, seconds: float) -> bytes:
        """The microphone for this long; while a lesson runs (until stop_recording) no phrase is formed from what is said."""
        self._recording = []
        time.sleep(seconds)
        heard, self._recording = self._recording, []
        return b"".join(heard)

    def stop_recording(self):
        self._recording = None

    def _capture_loop_vad(self, is_muted):
        input_meter.select(self.device_name or "default")
        segmenter = _VadSegmenter(16000, fast_end=self.needs_full_text)
        self._segmenter = segmenter
        frame_samples = segmenter.frame_samples
        highpass = _HighPass(config.STT_HIGHPASS_HZ, 16000) if config.STT_HIGHPASS_HZ else None
        gen = self._capture_gen
        while self._running.is_set() and gen == self._capture_gen:
            try:
                with self.vad_microphone as source:
                    if source.stream is None:
                        raise RuntimeError("mikrofon tidak bisa dibuka")
                    while self._running.is_set():
                        frame = source.stream.read(frame_samples)
                        now = time.time()
                        if gen != self._capture_gen:
                            return                        # this stream got stuck and was replaced meanwhile
                        self.last_frame_at = now
                        if highpass:
                            frame = highpass(frame)
                        if is_muted():
                            segmenter.reset()             # DIGIDAW is talking: hear nothing
                            self.phrase_in_progress_since = None
                            continue
                        if self._recording is not None:   # a lesson in saying the name: nothing else is listened to meanwhile
                            self._recording.append(frame)
                            segmenter.reset()
                            self.phrase_in_progress_since = None
                            continue
                        name_spotter.spotter.feed(frame, now)
                        audio = segmenter.feed(frame, now)
                        self.phrase_in_progress_since = segmenter.started_at if segmenter.triggered else None
                        if audio:
                            performance.vad_ending(now, segmenter.trailing_seconds)
                            duration = len(audio) / 32000
                            self.phrases_heard += 1
                            self._enqueue_phrase(sr.AudioData(audio, 16000, 2), now - duration, now)
            except Exception as e:
                self.phrase_in_progress_since = None
                if self._running.is_set():
                    print(f"[Microphone Error] {e} — mencoba lagi...")
                    time.sleep(2)

    def _capture_loop_energy(self, is_muted):
        while self._running.is_set():
            try:
                with self.microphone as source:
                    if source.stream is None:
                        raise RuntimeError("mikrofon tidak bisa dibuka")
                    source.stream = _MicGate(source.stream, self.recognizer, is_muted,
                                             source.SAMPLE_RATE, source.CHUNK)
                    while self._running.is_set():
                        try:
                            audio = self.recognizer.listen(source, timeout=1,
                                                           phrase_time_limit=config.PHRASE_TIME_LIMIT)
                        except sr.WaitTimeoutError:
                            continue
                        ended = time.time()
                        duration = len(audio.frame_data) / float(audio.sample_rate * audio.sample_width)
                        self._enqueue_phrase(audio, ended - duration, ended)
            except Exception as e:
                if self._running.is_set():
                    print(f"[Microphone Error] {e} — mencoba lagi...")
                    time.sleep(2)

    def _google(self, audio):
        """Google's raw answer for one phrase, like recognize_google(show_all=True) but over the kept connection.
        Raises sr.UnknownValueError (nothing understood) / sr.RequestError (no connection) like the library."""
        from speech_recognition.recognizers import google
        builder = google.create_request_builder(endpoint=GOOGLE_STT_URL, language=self.language)
        raw_audio = audio
        expected = bool(getattr(_hedge_ctx, "expected", False) or self.needs_full_text())
        prev_allow = getattr(_hedge_ctx, "allow", True)
        _hedge_ctx.allow = _worth_hedging_audio(raw_audio, expected=expected)
        audio = with_quiet_end(normalize_quiet_audio(audio))
        url, data, headers = builder.build_url(), builder.build_data(audio), builder.build_headers(audio)
        try:
            performance.used("Google STT")
            response = _post_to_google(url, data, headers, self.recognizer.operation_timeout)
        except requests.RequestException as e:
            # requests includes the full URL (including the recognizer key) in many errors.
            raise sr.RequestError(f"recognition connection failed: {type(e).__name__}") from None
        finally:
            _hedge_ctx.allow = prev_allow
        if response.status_code >= 400:
            raise sr.RequestError(f"recognition request failed: {response.status_code} {response.reason}")
        return google.OutputParser(show_all=True, with_confidence=False).parse(response.text)

    def guesses(self, audio) -> list[str]:
        """All of Google's readings of a phrase, best first; the laptop's own reading when it can't be reached."""
        if self.online:
            try:
                result = self._google(audio)
                return [a.get("transcript", "").strip() for a in result.get("alternative", [])] if isinstance(result, dict) else []
            except sr.UnknownValueError:
                return []
            except (sr.RequestError, OSError) as e:
                self._set_online(False, e)
        import local_stt
        return [text for text in [local_stt.speech_in(audio)] if text]    # (not the prompted reading: that one "hears" the name in an echo)

    def _recognize(self, audio) -> str:
        """Best transcript — but if any of Google's alternatives contains the assistant's name, use
        that one (Google's top guess usually "corrects" an unusual name like Digidaw to "digital")."""
        try:
            result = self._google(audio)
            self._set_online(True)          # Google answered (even "nothing recognised" means we're online)
            alternatives = [a.get("transcript", "").strip() for a in result.get("alternative", [])] \
                if isinstance(result, dict) else []
            self._guesses.items = alternatives
            if not alternatives:
                return ""
            name = config.WAKE_WORDS[0].lower()
            named = next((a for a in alternatives if name in a.lower()), None)
            chosen = self._understood_guess(alternatives)
            if named and name not in chosen.lower():
                import core
                addr, cmd, _ = core.detect_wake(chosen)
                return f"Digidaw {cmd}".strip() if addr and cmd else named
            return chosen
        except sr.UnknownValueError:
            return ""
        except sr.RequestError as e:
            self._set_online(False, e)
            return ""
        except Exception:
            return ""

    def _understood_guess(self, guesses: list[str]) -> str:
        """Which of Google's guesses to use: see hearing.py. Whatever goes wrong there, Google's first choice stands."""
        chosen = guesses[0]
        if self.choose_guess and len(guesses) > 1:
            try:
                chosen = self.choose_guess(guesses) or chosen
            except Exception as e:
                diag.warn_once("stt.guess", "tebakan Google gagal dipilih", e)
        if chosen != guesses[0]:
            if logfile.overhearing():
                print(f"[STT] tebakan lain dipakai: \"{chosen}\" (pilihan pertama Google: \"{guesses[0]}\")")
            try:
                import metrics
                metrics.count("tebakan_lain")
            except Exception:
                pass
        return chosen

    def _user_kept_talking(self, ended: float, next_started: float | None = None, gap: float | None = None) -> bool:
        """Did a new phrase start within STT_MERGE_GAP (or `gap`) of this one ending? (mid-sentence pause)"""
        gap = config.STT_MERGE_GAP if gap is None else gap
        if next_started is not None:
            return next_started - ended <= gap
        with self._phrases.mutex:
            if self._phrases.queue:
                return self._phrases.queue[0][1] - ended <= gap
        started = self.phrase_in_progress_since
        return started is not None and started - ended <= gap

    online = True
    offline_heard: collections.deque    # recognized by Whisper while offline (core: no sure call)
    on_connectivity = None     # set by core: called with True/False when internet comes back / drops
    needs_full_text = staticmethod(lambda: False)   # set by core: Digidaw is listening (armed / follow-up / brief)
    media_playing = staticmethod(lambda: False)     # set by core: short phrases may be "pause" / "next"
    # set by core, so Digidaw reacts before Google has answered (~0.5-1 s, at times much more):
    on_wake_hint = None        # fn(local_text) -> bool: the laptop heard the name; True = it already chimed
    hint_by_sound = False      # the last on_wake_hint came from the name detector alone, not from words the laptop read
    on_wake_unconfirmed = None  # fn(): ...but Google heard something else: undo the chime
    on_phrase_for_us = None    # fn(): a phrase Digidaw is waiting for goes to Google (warm the voice up)
    choose_guess = None        # fn(guesses) -> the one to use (hearing.best_guess)
    _guesses = threading.local()    # all of Google's guesses for the phrase this thread just sent
    gated = 0                  # phrases that stayed on this PC (privacy mode)

    @staticmethod
    def _call(fn, *args):
        try:
            return fn(*args) if fn else None
        except Exception as e:
            print(f"[STT callback error] {e}")
            return None

    @staticmethod
    def _tail(audio, duration: float):
        """Of a long phrase nobody is waiting for, the laptop reads the end: reading all of it held up the next one (a call came out
        8 s late), and a call within a long sound is mostly what ends it."""
        if duration <= GATE_TAIL_SECONDS:
            return audio
        keep = int(GATE_TAIL_SECONDS * audio.sample_rate) * audio.sample_width
        return sr.AudioData(audio.get_raw_data()[-keep:], audio.sample_rate, audio.sample_width)

    @staticmethod
    def _with_spot(text: str, spot: float, duration: float, own: float | None = None,
                   user_voice: bool = False, active_ready: bool = False) -> str:
        """The laptop heard the name in the sound, and Google's words don't have it. Alone: the call. Before something that starts like a command:
        the name was misheard. Otherwise the words stand. An alias, not the name: what follows still has to look like a command, unless all three
        independent signals (personal acoustic wake model + CAM++ owner voiceprint + low speaker echo) agree while Digidaw is active."""
        import core
        addressed, cmd_part, is_loose = core.detect_wake(text)
        if not name_spotter.spotter.sure(spot) or (addressed and not is_loose) or not config.WAKE_ALIASES:
            return text
        if addressed and is_loose:
            # Google wrote an alias ("digital aktif", "digi aktif", or bare "digital") while the name spotter confirmed "Digidaw":
            # promote wake/activation calls to the real name so paused/sleep mode wakes up reliably instead of dropping loose=True.
            wake_cmd = WAKE_PHRASE_RE.fullmatch(cmd_part.strip().lower().strip(" .,!?")) if cmd_part else None
            if wake_cmd:
                metrics.count("nama_tertolong")
                speakers = f", suara laptop {own:.0%}" if own is not None else ""
                print(f"[nama] nama terdengar (skor {spot:.2f}, {duration:.1f} dtk{speakers}) walau Google menulis lain")
                return f"Digidaw {wake_cmd[1]}"
            if not cmd_part.strip() and duration <= SILENT_CALL_SECONDS:
                metrics.count("nama_tertolong")
                speakers = f", suara laptop {own:.0%}" if own is not None else ""
                print(f"[nama] nama terdengar (skor {spot:.2f}, {duration:.1f} dtk{speakers}) walau Google menulis lain")
                return "Digidaw"
            if active_ready and user_voice and not SpeechToText._speakers_loud(own) and cmd_part.strip():
                metrics.count("nama_tertolong")
                speakers = f", suara laptop {own:.0%}" if own is not None else ""
                print(f"[nama] fusi tri-modal cocok (skor {spot:.2f}, sidik suara cocok{speakers}) -> Digidaw")
                return f"Digidaw {cmd_part.strip()}"
            return text
        metrics.count("nama_tertolong")
        speakers = f", suara laptop {own:.0%}" if own is not None else ""
        print(f"[nama] nama terdengar (skor {spot:.2f}, {duration:.1f} dtk{speakers}) walau Google menulis lain")
        wake = WAKE_PHRASE_RE.fullmatch(text.strip().lower().strip(" .,!?"))
        if wake:                         # "tidak aktif", "itu mode on": "Digidaw, aktif" with the name misheard. With only an alias it was dropped while
            return f"Digidaw {wake[1]}"  # paused, and the phone was the only way out of "mode senyap" (three tries at 23:50 on 10 Nov)
        alias = config.WAKE_ALIASES[0]
        if not text.strip() and duration <= SILENT_CALL_SECONDS or \
                text.strip() and len(text.split()) <= 2 and WAKE_LENGTH[0] <= duration <= WAKE_LENGTH[1] + 0.4 and not core.COMMAND_START_RE.match(text):
            return alias
        if not text.strip():
            return text
        return f"{alias} {text}" if core.COMMAND_START_RE.match(text) and len(text.split()) <= 8 else text

    @staticmethod
    def _second_ear(audio, duration: float) -> str:
        """Google left nothing of a phrase Digidaw was waiting for, or one with its name in it: mostly a command under music (23:15 on 6 Nov: three calls of 2-3 s, each with the name
        heard and no words, then the user took the phone). The laptop reads it too. Whisper imagines words in music, so only what is clearly a command counts."""
        import core
        import local_stt
        metrics.count("google_tak_terbaca")
        try:
            words = local_stt.speech_in(audio) or ""
            command = core.detect_wake(words)[1] or words
            import brain
            import habits
            if REPEATED_RE.match(command.strip()):
                metrics.count("whisper_mengulang")      # (11 Nov 18:02: five seconds of a song became four "Terima kasih", answered "Sama-sama")
                return ""
            plain = command.strip(" .,!?")
            if core.CLOSING_RE.fullmatch(plain) or core.ACK_RE.fullmatch(plain) or core.BARE_ANSWER_RE.fullmatch(plain):
                return ""                               # Whisper hallucinates "Terima kasih" / "Oke" on music and coughs (~25 times in 12 days)
            route = brain._route(habits.apply_aliases(command))
            if len(command.split()) >= 2 and route and route[0] != "small_talk":
                metrics.count("whisper_tertolong")
                print(f"[STT] Google tidak membaca frasa {duration:.1f} dtk, laptop mendengar perintah")
                return words
        except Exception as e:
            diag.warn_once("stt.second_ear", "pengenalan kedua gagal", e)
        return ""

    @staticmethod
    def _speakers_loud(own: float | None) -> bool:
        """So much of the phrase came out of the laptop's speakers that only Google writing the name counts as a call."""
        return own is not None and own >= WEAK_CALL_SHARE

    SURE_USER_VOICE = 0.45

    def _confirmed_users_voice(self, started: float | None, ended: float | None) -> bool:
        """True when CAM++ speaker embedding positively matches the owner's voice (>= 0.45, vs <= 0.30 for others)."""
        if started is None or ended is None:
            return False
        try:
            import voiceprint
            scored, _ = self.voice_of(started, ended, wait=0.15)
            return scored is not None and not voiceprint.not_mine(scored) and scored >= self.SURE_USER_VOICE
        except Exception:
            return False

    def _not_the_users_voice(self, started: float | None, ended: float | None) -> bool:
        """The voiceprint says this phrase isn't the user's voice (False when it can't tell: a short phrase, no line yet). Asked before
        the early chime: on 20 Nov it rang 4 times in an hour for voices nearby that Google then didn't hear call (the voiceprint is
        active again since 15.41, ~12 ms a score)."""
        if started is None or ended is None:
            return False
        try:
            import voiceprint
            scored, _ = self.voice_of(started, ended, wait=0.3)
            return voiceprint.not_mine(scored)
        except Exception:
            return False

    def _recognize_offline(self, audio, duration: float, spot: float = 0.0, own: float | None = None,
                           started: float | None = None, ended: float | None = None) -> str:
        """Fast, sensitive 100% offline pipeline:
        - Uses personal wake spotter (~5 ms) & GPU whisper-tiny (~60 ms) as gate when idle so background noise
          never queues up slow CPU whisper-base (eliminates 7-12 s lag).
        - Confirms bare wake calls in <150 ms with chime and marks owner-verified calls as sure (not dubious).
        - Uses accurate whisper-base (beam=2 + audio normalization + typo cleanup) for actual commands."""
        import core
        import local_stt
        spot_sure = name_spotter.spotter.sure(spot)
        if spot_sure and self._speakers_loud(own):
            spot_sure = False
        listening = self.needs_full_text()
        if not listening:
            # 1. Instant wake when personal wake spotter confirms a short wake call
            if spot_sure and WAKE_LENGTH[0] <= duration <= WAKE_LENGTH[1] and not self.max_phrase_seconds:
                if not self._not_the_users_voice(started, ended):
                    user_ok = self._confirmed_users_voice(started, ended)
                    self.hint_by_sound = not user_ok
                    self._call(self.on_wake_hint, config.WAKE_WORDS[0])
                    return self._offline_text(config.WAKE_WORDS[0], audio, confirmed_wake=True)
            # 2. Fast GPU whisper-tiny gate to drop room noise before touching CPU whisper-base
            if local_stt.available(local_stt.GATE_MODEL):
                try:
                    local = local_stt.transcribe(self._tail(audio, duration), local_stt.GATE_MODEL)
                except Exception:
                    local = None
                if local is not None:
                    short_media = duration <= 2.5 and self.media_playing()
                    wake = local_stt.mentions_wake(local)
                    if self.max_phrase_seconds and not wake and not WAKE_PHRASE_RE.search(local) and duration > WAKE_LENGTH[1]:
                        self.gated += 1
                        return ""
                    if not wake and not short_media and not spot_sure:
                        self.gated += 1
                        return ""
                    if (wake or spot_sure) and WAKE_LENGTH[0] <= duration <= WAKE_LENGTH[1] and not self._speakers_loud(own):
                        addressed, cmd_part, _ = core.detect_wake(local)
                        if (addressed and not cmd_part.strip()) or (spot_sure and len(local.split()) <= 2):
                            if not self._not_the_users_voice(started, ended):
                                user_ok = spot_sure or self._confirmed_users_voice(started, ended)
                                self.hint_by_sound = not wake
                                self._call(self.on_wake_hint, config.WAKE_WORDS[0])
                                return self._offline_text(config.WAKE_WORDS[0], audio, confirmed_wake=bool(user_ok))
        # 3. Accurate local transcription for commands (armed / follow-up / wake+command)
        raw = local_stt.transcribe(audio, local_stt.OFFLINE_MODEL)
        if spot_sure and raw and not local_stt.mentions_wake(raw) and not listening and not self._speakers_loud(own):
            raw = f"{config.WAKE_WORDS[0]}, {raw}"
        confirmed = bool(listening or spot_sure or (started is not None and self._confirmed_users_voice(started, ended)))
        return self._offline_text(raw, audio, confirmed_wake=confirmed)

    def _recognize_smart(self, audio, duration: float, spot: float = 0.0, own: float | None = None,
                         started: float | None = None, ended: float | None = None) -> str:
        """Local-first recognition. In private mode, a failed wake check is not permission to upload."""
        import local_stt
        if self.online and performance.cooling("Google STT") and offline_available():
            # Preserve the private gate and try online recognition again after the cooldown.
            self._guesses.items = []
            metrics.count("stt_lokal_adaptif")
            return self._recognize_offline(audio, duration, spot, own, started, ended)
        if not self.online:
            if not offline_available():
                return ""  # the connectivity probe handles recovery, without retrying with each recording
            return self._recognize_offline(audio, duration, spot, own, started, ended)
        chimed = False
        fast_wake = False
        local = None
        spot_sure = name_spotter.spotter.sure(spot)
        if spot_sure and self._speakers_loud(own):
            spot_sure = False             # the detector scores the voices in a video as high as the user's (0.9-1.0 in the 11 Nov false chimes)
            metrics.count("nama_diragukan_suara_laptop")
            print(f"[nama] skor {spot:.2f}, tapi {own:.0%} suara dari speaker laptop: tunggu Google")
        listening = self.needs_full_text()
        not_owner = bool(not listening and started is not None and ended is not None and self._not_the_users_voice(started, ended))
        owner_ok = bool(not listening and not not_owner and started is not None and ended is not None and self._confirmed_users_voice(started, ended))
        speaker_bleed = bool(not listening and own is not None and own >= 0.25 and not owner_ok)
        expected = listening or (spot_sure and not not_owner and not speaker_bleed)
        self._guesses.items = []
        google_job = None
        google_box = {"heard": "", "guesses": [], "err": None}
        if config.STT_PRIVACY_MODE and not listening:
            if spot_sure and not self.max_phrase_seconds and not not_owner and not speaker_bleed:
                # Personal wake spotter confirmed our wake word while active: overlap Google STT in parallel immediately.
                # (While paused in Mode Senyap, or when voiceprint/speaker bleed doubts ownership, run local Whisper gate first.)
                self._call(self.on_phrase_for_us)

                def _bg_google(exp_flag=expected):
                    prev_exp = getattr(_hedge_ctx, "expected", False)
                    _hedge_ctx.expected = exp_flag
                    try:
                        google_box["heard"] = self._recognize(audio)
                        google_box["guesses"] = list(getattr(self._guesses, "items", []))
                    except Exception as exc:
                        google_box["err"] = exc
                    finally:
                        _hedge_ctx.expected = prev_exp

                google_job = threading.Thread(target=_bg_google, daemon=True, name="stt-google-parallel")
                google_job.start()
                if WAKE_LENGTH[0] <= duration <= WAKE_LENGTH[1] and owner_ok:
                    # Sub-150ms fast wake: personal wake model + CAM++ owner voiceprint both agree — chime right now
                    # without waiting 350-500 ms for local CPU Whisper gate!
                    fast_wake = True
                    self.hint_by_sound = False
                    chimed = bool(self._call(self.on_wake_hint, config.WAKE_WORDS[0]))
                    metrics.count("ting_cepat_spotter")
            if not fast_wake:
                try:
                    if local_stt.available(local_stt.GATE_MODEL):
                        local = local_stt.transcribe(self._tail(audio, duration), local_stt.GATE_MODEL)
                except Exception as e:
                    diag.warn_once("stt.gate", "pemeriksaan panggilan lokal gagal", e)
                if self.gate_failed != (local is None):
                    import events
                    self.gate_failed = local is None
                    if self.online and self is stt_engine:
                        events.set_voice_input(recognition="manual" if self.gate_failed else "online")
                if local is None and google_job is None:
                    self.gated += 1
                    metrics.count("gerbang_lokal_tidak_siap")
                    return ""
                if local is not None:
                    wake = local_stt.mentions_wake(local)
                    if self.max_phrase_seconds and not wake and not WAKE_PHRASE_RE.search(local) and duration > WAKE_LENGTH[1]:
                        self.gated += 1
                        return local          # paused & longer non-wake chatter: stay silent without calling Google
                    if not wake and not spot_sure:
                        self.gated += 1
                        # Core can handle "pause" / "next" locally. Playing music must not
                        # send every short conversation around the laptop to Google.
                        return local
                    if wake and not spot_sure and self._speakers_loud(own):
                        # Whisper hallucinated "Digidaw" in loud speaker/video audio while acoustic wake spotter stayed silent:
                        # drop locally without wasting a Google STT upload or retry.
                        metrics.count("whisper_nama_suara_laptop")
                        self.gated += 1
                        return ""
                    if not wake and spot_sure and (not_owner or speaker_bleed):
                        # Acoustic spotter fired on another person's voice or speaker bleed while local Whisper heard no wake word:
                        # drop locally instead of uploading 190+ non-owner/video clips a day to Google STT.
                        metrics.count("ting_awal_ditahan_suara_lain")
                        self.gated += 1
                        return ""
                    if (wake or spot_sure) and WAKE_LENGTH[0] <= duration <= WAKE_LENGTH[1] and not_owner:
                        metrics.count("ting_awal_ditahan_suara_lain")      # someone else's voice: no early chime, Google decides
                    elif (wake or spot_sure) and WAKE_LENGTH[0] <= duration <= WAKE_LENGTH[1]:
                        self.hint_by_sound = not wake     # only the name detector heard it: core keeps the call unsure (39% of those led to a command)
                        chimed = bool(self._call(self.on_wake_hint, local if wake else config.WAKE_WORDS[0]))
        elif expected:
            self._call(self.on_phrase_for_us)
        if google_job is not None:
            google_job.join()
            if google_box["err"] is not None:
                raise google_box["err"]
            self._guesses.items = google_box["guesses"]
            raw_heard = google_box["heard"]
        else:
            prev_exp = getattr(_hedge_ctx, "expected", False)
            _hedge_ctx.expected = expected
            try:
                raw_heard = self._recognize(audio)
            finally:
                _hedge_ctx.expected = prev_exp
        heard = confirm_alias(local, raw_heard)
        if not heard and expected and self.online and duration >= SECOND_EAR_SECONDS and not self._speakers_loud(own):
            # (with the speakers loud Whisper reads a command into the song: "Oke, kembali" went back a page, 11 Nov 21:08)
            heard = self._second_ear(audio, duration)
        if not heard and spot_sure and (fast_wake or (local and local_stt.mentions_wake(local))) and WAKE_LENGTH[0] <= duration <= WAKE_LENGTH[1]:
            text = config.WAKE_WORDS[0]
        else:
            active_core = __import__("core").get_active()
            active_ready = (not self.max_phrase_seconds
                            and not bool(getattr(active_core, "_boot_dormant", False))
                            and not bool(getattr(active_core, "is_paused", lambda: False)()))
            user_voice = self._confirmed_users_voice(started, ended) if (spot_sure and active_ready) else False
            text = self._with_spot(heard, spot if spot_sure else 0.0, duration, own,
                                   user_voice=user_voice, active_ready=active_ready)
        if WAKE_LENGTH[0] <= duration <= WAKE_LENGTH[1] and sounds_like_name(text):
            metrics.timing("skor_nama_panggilan", spot)      # how the detector does on real calls (it only watches until it has learned)
            if config.WAKE_WORDS[0].lower() in (raw_heard or "").lower() and (own is None or own < 0.15) \
                    and self._confirmed_users_voice(started, ended):
                name_spotter.record_live_sample(self._voice_sound(audio), positive=True)
        # the early chime stands when Google heard the name or something like it ("pigi chord"), or when the user's
        # personal voiceprint detector confirmed a silent-to-Google call; other words still undo an imagined wake
        if chimed and not (spot_sure and not heard) and not any(sounds_like_name(g) for g in [text, *getattr(self._guesses, "items", [])]):
            if not (fast_wake and len(heard.split()) <= 2):
                self._call(self.on_wake_unconfirmed)
                if not fast_wake and WAKE_LENGTH[0] <= duration <= 2.5:
                    name_spotter.record_live_sample(self._voice_sound(audio), positive=False)
        if not text and not self.online and offline_available():
            text = self._offline_text(local_stt.transcribe(audio, local_stt.OFFLINE_MODEL), audio)   # Google just failed: use the local one
        return text

    def _offline_text(self, text: str, audio=None, confirmed_wake: bool = False) -> str:
        """What Whisper wrote while Google can't be reached. Its prompt (with "Digidaw" in every sentence) leaks into it: on 18 Nov, while a 7.7 GB
        update filled the line, a noise became "Digidaw, jam berapa sekarang?" (a sentence of the prompt) and someone else's voice "Digidaw, buka,
        buka, buka", answered. A prompt sentence is dropped; unconfirmed names are tracked in offline_heard (core decides via voiceprint)."""
        import local_stt
        if not text:
            return ""
        text = local_stt.clean_offline_text(text)
        if not text:
            return ""
        if local_stt.repeated_prompt(text):
            metrics.count("whisper_mengulang")
            return ""
        if not confirmed_wake and local_stt.prompt_echo(text) and not (audio is not None and local_stt.speech_in(audio)):
            metrics.count("whisper_gema_prompt")
            return ""
        if logfile.overhearing():
            print(f"[STT] (offline, dikenali di laptop) {text}")
        if not confirmed_wake:
            self.offline_heard.append(text)
        return text

    def _start_probe(self):
        """Called under the connection lock. A probe belongs to one outage only."""
        self._probe_cancel = threading.Event()
        threading.Thread(target=self._probe_until_online, args=(self._probe_cancel,),
                         daemon=True, name="stt-probe").start()

    def _probe_until_online(self, cancel: threading.Event):
        import local_stt
        while not cancel.wait(4):
            if local_stt.internet_ok(timeout=1.5):
                self._set_online(True, probe=cancel)
                return

    def _set_online(self, online: bool, error=None, *, probe=None):
        with self._connection_lock:
            if online == self.online or (probe is not None and probe is not self._probe_cancel):
                return
            self.online = online
            if online:
                print("[STT] Internet tersambung lagi; pengenalan suara normal.")
                if self._probe_cancel is not None:
                    self._probe_cancel.set()
                    self._probe_cancel = None
            else:
                print(f"[STT] Pengenalan suara online terputus ({error}).")
                self._start_probe()
            if self.on_connectivity:
                try:
                    self.on_connectivity(online)
                except Exception as e:
                    diag.warn_once("stt.connectivity", "kabar internet putus/tersambung gagal diteruskan", e)
        if online:
            import local_stt
            local_stt.unload(local_stt.OFFLINE_MODEL)   # free the CPU fallback outside the connection lock

    max_phrase_seconds = 0.0   # >0 while Digidaw is paused: longer phrases are dropped without being sent anywhere

    @staticmethod
    def _own_sound(started: float, ended: float) -> float | None:
        """aec.own_sound_share, when that runs (it hears the speakers through their monitor)."""
        try:
            import aec
            share = aec.own_sound_share(started, ended)
            if share is not None:
                metrics.timing("bagian_suara_laptop", share)
            return share
        except Exception as e:
            diag.warn_once("stt.own_sound", "suara laptop sendiri tidak bisa dicek", e)
            return None

    _voices: collections.deque = collections.deque(maxlen=40)    # (until the listening starts)
    _other_voice_at = 0.0
    OTHER_VOICE_EVERY = 15.0       # seconds between two phrases of the laptop's own speakers kept as "not the user" (a video is one long stream of them)

    @staticmethod
    def _voice_sound(audio) -> bytes:
        try:
            return audio.get_raw_data(convert_rate=16000, convert_width=2)
        except Exception:
            return b""

    def _score_voice(self, audio, started: float, ended: float, own: float | None, voice_pool):
        """Whose voice this phrase is (voiceprint.py), worked out beside the recognition. What the laptop's own speakers played is kept as
        an example of a voice that isn't the user's."""
        try:
            import voiceprint
            if not voiceprint.available():
                return
            if own is not None and own >= OWN_SOUND_SHARE:
                if time.time() - self._other_voice_at >= self.OTHER_VOICE_EVERY and ended - started >= 1.5:
                    self._other_voice_at = time.time()

                    def other(sound=self._voice_sound(audio)):
                        scored, vector = voiceprint.score_sound(sound)
                        if scored is not None:
                            metrics.timing("kemiripan_suara_lain", max(0.0, scored))
                        voiceprint.learn(vector, mine=False, scored=scored)
                    voice_pool.submit(other)
                return
            self._voices.append((started, ended, voice_pool.submit(voiceprint.score_sound, self._voice_sound(audio))))
        except Exception as e:
            diag.warn_once("stt.voice", "suara frasa tidak bisa dinilai", e)

    def voice_of(self, started: float, ended: float, wait: float = 0.4):
        """(score, vector) of the voice in what was said between these moments; (None, None) when unknown. Of several phrases joined
        into one sentence, the longest counts."""
        best = None
        for began, finished, future in list(self._voices):
            if finished > started - 0.05 and began < ended + 0.05:
                if best is None or finished - began > best[1] - best[0]:
                    best = (began, finished, future)
        if best is None:
            return None, None
        try:
            return best[2].result(timeout=wait)
        except Exception:
            return None, None

    def _recognize_loop(self, on_text):
        """Phrases are sent to Google in parallel (one slow request no longer holds up the next
        phrase), and delivered strictly in the order they were spoken without stalling recognition."""
        pending = None                  # (text, started, ended) while the user is still talking
        inflight = collections.deque()  # (future, started, ended), oldest first
        deliver_q: queue.Queue = queue.Queue()
        pool = ThreadPoolExecutor(max_workers=self.RECOGNITION_WORKERS, thread_name_prefix="stt-google")
        voice_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stt-voice")

        def deliver_worker():
            while self._running.is_set():
                item = deliver_q.get()
                if item is None or not self._running.is_set():
                    break
                if time.time() - item[2] <= 25:   # never run ancient audio behind a long turn
                    self._deliver(on_text, item)

        def submit(audio, started, ended):
            if time.time() - ended > (20 if self.online else 8):
                metrics.count("frasa_kedaluwarsa")
                return
            if self.max_phrase_seconds and ended - started > self.max_phrase_seconds:
                return
            own = self._own_sound(started, ended)
            self._score_voice(audio, started, ended, own, voice_pool)
            if own is not None and own >= OWN_SOUND_SHARE:
                metrics.count("suara_laptop_diabaikan")
                return
            spot = name_spotter.spotter.score_during(started, ended)
            future = pool.submit(self._recognize_smart, audio, ended - started, spot, own, started, ended)
            inflight.append((future, started, ended))

        threading.Thread(target=deliver_worker, daemon=True, name="stt-deliver").start()
        try:
            while self._running.is_set():
                # Leave excess work in the bounded capture queue, not in the executor's unbounded queue.
                if len(inflight) < self.RECOGNITION_WORKERS:
                    try:
                        phrase = self._phrases.get(timeout=0.03 if inflight or pending else 0.25)
                        if not self._running.is_set():
                            break
                        submit(*phrase)
                    except queue.Empty:
                        pass
                    except Exception as e:
                        diag.warn_once("stt.capture", "frasa tidak bisa diproses", e)
                elif not inflight[0][0].done():
                    time.sleep(0.03)

                while inflight:
                    future, started, ended = inflight[0]
                    if pending:
                        gap = DANGLING_HOLD if dangling(pending[0]) else None
                        if not self._user_kept_talking(pending[2], started, gap):
                            deliver_q.put(pending)
                            pending = None
                    if time.time() - ended > 20:
                        inflight.popleft()
                        future.cancel()
                        metrics.count("frasa_kedaluwarsa")
                        continue
                    if not future.done():
                        break
                    inflight.popleft()
                    try:
                        text = future.result()
                    except Exception as e:
                        # A failed transcription must not kill the only thread that drains the mic.
                        metrics.count("pengenalan_gagal")
                        diag.warn_once("stt.recognize", "satu frasa gagal dikenali", e)
                        continue
                    if not text:
                        if logfile.overhearing():
                            print(f"· frasa {ended - started:.1f} dtk tidak terbaca")
                        continue
                    try:
                        import presence
                        presence.note_voice(ended)    # someone talks in the room (for the lamp, not for "here")
                    except Exception:
                        pass
                    if pending:
                        pending = (f"{pending[0]} {text}".strip(), pending[1], ended)
                    else:
                        pending = (text, started, ended)

                if pending and not inflight:
                    unfinished = dangling(pending[0])
                    if not self._user_kept_talking(pending[2], gap=DANGLING_HOLD if unfinished else None) and not (
                            unfinished and time.time() - pending[2] < DANGLING_HOLD):
                        deliver_q.put(pending)       # ("lebih" … "terang": one sentence, said with a pause)
                        pending = None
        finally:
            deliver_q.put(None)
            pool.shutdown(wait=False, cancel_futures=True)
            voice_pool.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _deliver(on_text, item):
        try:
            on_text(*item)
        except Exception as e:
            print(f"[STT callback error] {e}")

    # ───────────────────────── single phrase (legacy) ─────────────────────────

    def listen(self, timeout=6, phrase_time_limit=8) -> str:
        """
        Listen to microphone and return transcribed text.
        Returns empty string if timed out or microphone unavailable.
        """
        if not self.prepare_microphone() or not self.microphone:
            return ""

        try:
            with self.microphone as source:
                audio = self.recognizer.listen(
                    source,
                    timeout=timeout,
                    phrase_time_limit=phrase_time_limit
                )
            text = self.recognizer.recognize_google(audio, language=self.language)
            return text.strip()
        except sr.WaitTimeoutError:
            return ""
        except sr.UnknownValueError:
            return ""
        except Exception:
            return ""


def _wait_pipewire_ready(timeout: float = 4.0) -> bool:
    """Wait briefly after resume-from-sleep until PipeWire/WirePlumber exposes a default audio source."""
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return True
    deadline = time.time() + max(0.5, timeout)
    time.sleep(1.2)
    while time.time() < deadline:
        try:
            r = subprocess.run(
                ["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"],
                capture_output=True, text=True, timeout=1.5, stdin=subprocess.DEVNULL,
            )
            if r.returncode == 0 and "volume" in (r.stdout or "").lower():
                return True
        except Exception:
            return True
        time.sleep(0.4)
    return False


# Global instance
stt_engine = SpeechToText()


def listen_command(timeout=6, phrase_time_limit=8) -> str:
    return stt_engine.listen(timeout=timeout, phrase_time_limit=phrase_time_limit)


def start_background(on_text, is_muted=lambda: False) -> bool:
    return stt_engine.start_background(on_text, is_muted)


def stop_background():
    stt_engine.stop_background()


def is_mic_working() -> bool:
    return stt_engine.is_available
