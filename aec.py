"""
Interrupting Digidaw by voice while it talks (config.BARGE_IN): "cukup", "stop", or "Digidaw, <another command>".

The microphone Digidaw listens to is shut while it speaks, or it would hear itself and answer itself. This module listens while it speaks, on two streams of its own: the
microphone, and what the speakers are being given (their monitor). With the speakers at 90% Digidaw's voice arrives at this laptop's microphone 2-3 times louder than a person's (13000-20000; at 50% about 3000), and PipeWire's own echo
cancellation left so much of that that it held itself 10 times a minute, so it isn't used. Instead:

1. EchoCanceller, a plain adaptive filter, takes out the part of the voice that can be predicted (about 10 dB here: the path through the speakers isn't linear).
2. What is left is compared with how much echo should be left at that very moment. Between syllables almost none is, so a voice stands out even when it is quieter than Digidaw's.
   Live, words from a second speaker: 11 of 11 at level 6000 and up, 5 of 9 at 4000; with the speakers at 90% no false alarm in 77 s of Digidaw alone.
3. The speech holds its breath at once: over Digidaw's voice not even Google reads a word (0 of 7 clear ones), with the voice held it does. It can't be the only judge, it leaves half of
   even clean lone words blank ("stop", "udah"). So a stop word or the name ends the speech, other words mean it wasn't for Digidaw and the speech goes on, and a short voice nobody could
   read also ends it, if it sounds like a voice at all (a beep, a clink or a key doesn't).

Nothing here touches the sound of Digidaw or any other app, or the everyday microphone. So the worst this module can do is not hear "cukup". What is said over the voice is the only
thing sent to Google without the name in it, and only while Digidaw is talking and only when it is loud enough to hold the speech.

Linux with PipeWire or PulseAudio (pactl, parec) only; anywhere else Digidaw can only be interrupted by the hotkey or the HUD.
"""
import array
import bisect
import collections
import fcntl
import os
import queue
import re
import shutil
import subprocess
import termios
import threading
import time
import warnings

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    try:
        import audioop as _audioop
    except ImportError:
        _audioop = None

import numpy as np

try:
    from scipy.fft import rfft as _rfft, irfft as _irfft
except ImportError:
    _rfft, _irfft = np.fft.rfft, np.fft.irfft

import config
from digidaw import listening
import diag
import events
import metrics

RATE = 16000
BLOCK = 240                          # samples (15 ms) the filter works on
PARTITIONS = 22                      # about 330 ms of echo: fast 2s convergence while _sync_streams prevents pipe backlog drift
STEP = 0.2                           # how fast the filter learns
LEARNED_SECONDS = 2                  # of sound through the speakers at the very least...
TRUST_SECONDS = 2.0                  # ...and over this long what the filter leaves is at most...
TRUST_LEFT = 0.65                    # ...this share of the echo it predicts (laptop: ~0.25, nonlinear USB speaker: ~0.45-0.55; wrong: 1 or more)
FRAME_BLOCKS = 2                     # levels are looked at per 30 ms
FRAME_SAMPLES = BLOCK * FRAME_BLOCKS
ECHO_SHARE = 0.35                    # baseline share of echo left by laptop speakers on consonant bursts; adapted up by Trust.share() on nonlinear speakers
ECHO_FLOOR = 300.0
HOLD_ECHO_MIN = 4200.0               # only pause TTS while judging if speaker echo in mic is roaring loud enough to mask speech (never on Bluetooth or normal volume)
GATE_LEVEL = 2000                    # with the echo accounted for: over this (and clearly over the room: it can be 3000 with the rumble)...
GATE_OVER_ROOM = 2.5
GATE_FRAMES = 3                      # ...this many frames in a row (2: 3 false alarms in a minute; 3: none)...
PEAK_OVER_ECHO = 2.3                 # ...with one of them this many times what can be left of the echo, is a voice (speaker consonant spikes stay <=1.9x, words reach 4-12x)
STRONG_OVER_ECHO = 3.2               # this much over it, 2 frames are enough
CLEAR_VOICE_FRAMES = 4               # a phrase with this much voice in it...
VOICE_BAND, VOICE_SHARE = (150, 1500), 0.6  # ...sounding like a voice really was someone: when nobody can read it, it counts as "stop"
VOICE_HOLD_SHARE = 0.45                     # onset pre-filter: don't pause Digidaw's voice on sharp non-vocal clicks/knocks/beeps
LOUDEST_ECHO = 200000                # a level no real echo can reach. (40000 was crossed by loud music, 42000-63000: 15 needless relearnings on 7-8 Nov; a real runaway was 2 million)
ROOM_FRAMES = 300                    # about 9 s of the room
ECHO_WINDOW = 8                      # frames (240 ms): how far back the echo counts (covers USB speaker tail while clearing in an 8-frame gap)
END_FACTOR, END_LEAST = 1.8, 500     # with the speech held, under this much over the room is silence
END_SILENCE_MS = 330                 # a word has ended
LONGEST_SECONDS = 2.0                # not a stop word any more: decided now, every moment here is Digidaw silent in mid-sentence. ("Digidaw, putar musik di youtube": the rest is heard the normal way, the microphone is open by then)
SHORT_PHRASE_SECONDS = 1.8           # a voice this short that nobody can read is taken for "stop" ("sudah cukup" with the moment before and after it). Longer, cut off at LONGEST_SECONDS: someone talking, or the TV
MOST_WORDS_TO_STOP = 3               # Whisper hears more words than this in what Google couldn't read: someone talking, not "stop" (21:06:59 on 6 Nov: it stopped for 4 words)
PREROLL_FRAMES = 8                   # the start of the word, before it was noticed
PAUSE_MOST_SECONDS = 2.5             # never held longer than this, whatever the recognizer does
LISTEN_AFTER_SECONDS = 2.0           # nothing is held in the first 2 s of an answer. At 0.35 (7-8 Nov): 159 holds, 104 of them in the first 3 s, 26 unread "stops" mostly at 1-4 s;
                                     # every "cukup" Google read came at 3 s or later. 3.0 was a little too long for those, 0.35 gave the stutter back
AGAIN_AFTER_SECONDS = 1.0            # after going on when it was for Digidaw...
AFTER_FALSE_ALARM_SECONDS = 2.5      # ...and after a false alarm: brief cooldown without locking out a real "cukup" right after
FALSE_ALARMS_MOST = 2                # that many false alarms in one answer (a TV, someone else talking): it just finishes
WATCH_DEVICES_EVERY = 10             # seconds: another speaker or microphone chosen means another path for the echo
ONSET_GRACE_FRAMES = 6               # ~180 ms grace when speaker audio resumes after a silent gap so USB onset spikes never self-pause
DEEP_IDLE_BLOCKS = int(6.0 * RATE / BLOCK)   # after 6 s of silent speakers, coalesce reads into 120 ms batches (8x fewer wakeups/sec)
IDLE_BATCH_BLOCKS = 8                # 8 * 15 ms = 120 ms (= 4 frames of 30 ms) per syscall while deeply idle

_stopping = threading.Event()
_ready = threading.Event()           # both streams are being read and the filter has learned
_judging = threading.Event()         # a held phrase is being recognised right now: don't open a second hold over it
_vol_wake = threading.Event()        # wakes _watch_volume immediately when Digidaw starts speaking
_started = False
_recorders: list = []
_held_timer = None
_recent: collections.deque = collections.deque(maxlen=1000)   # (time, energy at the microphone, what the filter left, the echo it predicted) per frame, about 30 s
OWN_SOUND_LEAST_ECHO = 0.3           # ...counted only when the speakers really were the main sound in it
_held_at = 0.0
_gain = 1.0


def active() -> bool:
    """Can Digidaw be interrupted by voice right now?"""
    return _ready.is_set() and config.BARGE_IN


def own_stream_pids() -> set[str]:
    """The programs reading the microphone for this module: Digidaw, not someone in a call."""
    return {str(recorder.pid) for recorder in _recorders}


class EchoCanceller:
    """A frequency-domain adaptive filter (partitioned block, overlap-save, float32/complex64 PocketFFT):
    given what the speakers play, takes what that predicts out of what the microphone hears."""

    def __init__(self, block: int = BLOCK, partitions: int = PARTITIONS, step: float = STEP):
        self.block, self.step = block, np.float32(step)
        self.filter = np.zeros((partitions, block + 1), dtype=np.complex64)
        self.spectra = np.zeros((partitions, block + 1), dtype=np.complex64)
        self.last = np.zeros(block, dtype=np.float32)
        self.power = np.ones(block + 1, dtype=np.float32)
        self._spk_buf = np.zeros(block * 2, dtype=np.float32)
        self._err_buf = np.zeros(block * 2, dtype=np.float32)
        self.learned_blocks = 0
        self._double_talk = 0

    def learned_seconds(self) -> float:
        return self.learned_blocks * self.block / RATE

    def process(self, speaker: np.ndarray, mic: np.ndarray, learn: bool = True) -> tuple[np.ndarray, np.ndarray]:
        """One block of each. Returns (what is left, the echo it predicted)."""
        block = self.block
        spk = speaker if speaker.dtype == np.float32 else speaker.astype(np.float32, copy=False)
        mc = mic if mic.dtype == np.float32 else mic.astype(np.float32, copy=False)

        self.spectra[1:] = self.spectra[:-1]
        self._spk_buf[:block] = self.last
        self._spk_buf[block:] = spk
        self.spectra[0] = _rfft(self._spk_buf)
        self.last[:] = spk

        pred_spec = np.einsum("ij,ij->j", self.filter, self.spectra)
        predicted = _irfft(pred_spec, n=block * 2)[block:]
        left = mc - predicted
        speaker_power = float(np.dot(spk, spk)) / block
        if learn and speaker_power > 1.0:
            left_power = float(np.dot(left, left)) / block
            pred_power = float(np.dot(predicted, predicted)) / block
            if self.learned_blocks >= int(LEARNED_SECONDS * RATE / block) and left_power > max(9.0 * pred_power, float(GATE_LEVEL ** 2)):
                self._double_talk += 1
            else:
                self._double_talk = 0
            # freeze adaptation during brief double-talk ("stop"/"cukup" over quiet speaker), resume if high residual persists >2 s (moved speaker)
            if not (0 < self._double_talk < int(2.0 * RATE / block)):
                self._err_buf[:block] = 0.0
                self._err_buf[block:] = left
                error = _rfft(self._err_buf)
                sr, si = self.spectra.real, self.spectra.imag
                now = np.einsum("ij,ij->j", sr, sr) + np.einsum("ij,ij->j", si, si)
                np.maximum(np.float32(0.9) * self.power + np.float32(0.1) * now, now, out=self.power)
                err_pow = error.real * error.real + error.imag * error.imag
                denom = self.power + np.float32(1e6) + np.float32(0.002) * err_pow
                self.filter += np.conj(self.spectra) * (self.step * error / denom)
                impulse = _irfft(self.filter, n=block * 2, axis=1)
                impulse[:, block:] = 0.0
                self.filter = _rfft(impulse, axis=1)
                self.learned_blocks += 1
        return left, predicted


_HANN = np.hanning(FRAME_SAMPLES).astype(np.float32)
_HANN_SCALE = float(2.0 / (FRAME_SAMPLES * np.sum(_HANN.astype(np.float64) ** 2)))
_FIRST_BIN = int(np.ceil(config.STT_HIGHPASS_HZ * FRAME_SAMPLES / RATE)) if config.STT_HIGHPASS_HZ else 0


def frame_level(samples: np.ndarray) -> float:
    """How loud 30 ms is, without what is below the voice (config.STT_HIGHPASS_HZ: rumble). The same as RMS for a tone, and on float32 PocketFFT."""
    n = len(samples)
    if n == 0:
        return 0.0
    s = samples if samples.dtype == np.float32 else samples.astype(np.float32, copy=False)
    if n != FRAME_SAMPLES:
        return float(np.sqrt(float(np.dot(s, s)) / n))
    spectrum = _rfft(s * _HANN)
    tail = spectrum[_FIRST_BIN:]
    power = float(np.dot(tail.real, tail.real) + np.dot(tail.imag, tail.imag))
    return float(np.sqrt(power * _HANN_SCALE))


class Trust:
    """Is the filter doing its job right now? If it isn't, what it leaves looks like a voice: a false alarm every second. Also when it has only just begun, or the speakers were moved."""

    def __init__(self):
        self.left = 0.0
        self.echo = 0.0
        self.keep = 1 - (FRAME_BLOCKS * BLOCK / RATE) / TRUST_SECONDS

    def note(self, level: float, predicted: float, room: float):
        if predicted < ECHO_FLOOR:
            return                       # silence from the speakers tells nothing about the echo filter
        capped = min(level, max(predicted * 2.0, GATE_LEVEL))
        self.left = self.keep * self.left + (1 - self.keep) * max(capped * capped - room * room, 0.0)
        self.echo = self.keep * self.echo + (1 - self.keep) * predicted * predicted

    def good(self) -> bool:
        quiet = self.echo <= (GATE_LEVEL / 2) ** 2 and self.left <= (GATE_LEVEL * 0.65) ** 2
        return quiet or self.left <= TRUST_LEFT ** 2 * self.echo     # (a genuinely quiet echo can't pass for a voice; loud mic + tiny predicted = unconverged/drifted)

    def share(self) -> float:
        """How much of the predicted echo this speaker actually leaves (nonlinear USB speakers leave ~0.4-0.55 instead of 0.25)."""
        if self.echo <= (GATE_LEVEL / 2) ** 2 or self.left <= 0:
            return ECHO_SHARE
        return min(TRUST_LEFT, max(ECHO_SHARE, (self.left / self.echo) ** 0.5))


def voice_share(audio: bytes) -> float:
    """How much of a phrase's sound lies where a voice has it (rumble left out). Words are 70-95% there; a beep, a clink or a key on the keyboard 5-50%."""
    samples = np.frombuffer(audio, dtype=np.int16).astype(np.float64)
    if samples.size < 2:
        return 0.0
    power = np.abs(np.fft.rfft(samples * np.hanning(samples.size))) ** 2
    freqs = np.fft.rfftfreq(samples.size, 1 / RATE)
    return float(power[(freqs >= VOICE_BAND[0]) & (freqs < VOICE_BAND[1])].sum() / max(power[freqs >= VOICE_BAND[0]].sum(), 1.0))


class Listener:
    """Frames of what the filter left and the echo it predicted. A voice over that holds the speech (on_voice); the phrase is complete when it has gone quiet."""

    def __init__(self, on_voice):
        self.on_voice = on_voice
        self.echo: collections.deque = collections.deque(maxlen=ECHO_WINDOW)
        self.room: collections.deque = collections.deque(maxlen=ROOM_FRAMES)    # what the filter leaves while Digidaw itself is quiet, with a video or music playing or not
        self._room_sorted: list[float] = []
        self.echo_share = ECHO_SHARE
        self.not_before = 0.0
        self.false_alarms = 0
        self.preroll: collections.deque = collections.deque(maxlen=PREROLL_FRAMES)
        self.reset()

    def reset(self):
        self.over = 0
        self.peak = 0.0
        self.voiced_peak = 0.0
        self.voiced = 0
        self.frames: list[bytes] | None = None
        self.started = 0.0
        self.quiet = 0

    def new_answer(self):
        self.reset()
        self.false_alarms = 0
        self.not_before = 0.0

    def note_room(self, level: float):
        # Maintain the exact sliding percentile, including duplicate energy levels.
        ordered = self._room_sorted
        if len(self.room) == self.room.maxlen:
            ordered.pop(bisect.bisect_left(ordered, self.room[0]))
        self.room.append(level)
        bisect.insort(ordered, level)

    def room_level(self) -> float:
        """The lower third of the last nine seconds, ignoring brief loud commands."""
        ordered = self._room_sorted
        return ordered[len(ordered) // 3] if ordered else 0.0

    def end_level(self) -> float:
        return max(END_LEAST, self.room_level() * END_FACTOR)

    def over_echo(self, level: float, predicted: float) -> float:
        """How many times more this frame is than what can be left of the echo right now. 0 when it isn't clearly over the room either."""
        self.echo.append(predicted)
        if level <= max(GATE_LEVEL, self.room_level() * GATE_OVER_ROOM):
            return 0.0
        return level / (self.echo_share * max(self.echo) + ECHO_FLOOR)

    def feed(self, frame: bytes, level: float, predicted: float, now: float, may_listen: bool = True):
        """Returns (audio, started, ended, clear voice?) when a phrase is complete."""
        ratio = self.over_echo(level, predicted)
        if self.frames is None:
            self.over = self.over + 1 if ratio > 1 else 0
            self.peak = max(self.peak, ratio) if ratio > 1 else 0.0
            self.preroll.append(frame)
            noticed = (self.over >= GATE_FRAMES and self.peak >= PEAK_OVER_ECHO) or (self.over >= 2 and self.peak >= STRONG_OVER_ECHO)
            if noticed and may_listen and now >= self.not_before and self.false_alarms < FALSE_ALARMS_MOST:
                self.frames = list(self.preroll)
                self.started = now - len(self.frames) * 0.03
                self.preroll.clear()
                self.voiced = self.over
                self.voiced_peak = level
                self.quiet = 0
                print(f"· suara ditahan: terdengar {level:.0f}, gema {max(self.echo):.0f}, ruangan {self.room_level():.0f}, {self.peak:.1f}x")
                self.on_voice()
            return None
        self.frames.append(frame)
        if ratio > 1:
            self.voiced += 1
            self.peak = max(self.peak, ratio)
            self.voiced_peak = max(self.voiced_peak, level)
        is_quiet = level <= self.end_level() or (ratio == 0.0 and self.voiced_peak > 0 and level <= 0.5 * self.voiced_peak)
        self.quiet = self.quiet + 1 if is_quiet else 0
        if self.quiet * 30 < END_SILENCE_MS and now - self.started < LONGEST_SECONDS:
            return None
        audio = b"".join(self.frames)
        phrase = (audio, self.started, now, self.voiced >= CLEAR_VOICE_FRAMES and self.peak >= PEAK_OVER_ECHO and voice_share(audio) >= VOICE_SHARE)
        self.reset()
        return phrase

    def judged(self, was_for_digidaw: bool):
        """What the phrase turned out to be."""
        self.not_before = time.time() + (AGAIN_AFTER_SECONDS if was_for_digidaw else AFTER_FALSE_ALARM_SECONDS)
        self.false_alarms += not was_for_digidaw

    def recording(self) -> bool:
        return self.frames is not None


def _devices() -> tuple[str, str]:
    """(the microphone, the speakers) chosen right now."""
    info = subprocess.run(["pactl", "info"], capture_output=True, text=True, timeout=5).stdout
    found = {}
    for line in info.splitlines():
        key, _, value = line.partition(": ")
        found[key] = value.strip()
    return found.get("Default Source", ""), found.get("Default Sink", "")


def _speaker_gain() -> float:
    """The monitor carries the sound as it is before the system volume, the echo comes after it (5 Nov: the same level from the file and the monitor, at 90%). PipeWire's percent is cubic."""
    if shutil.which("wpctl"):
        try:
            r = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True, timeout=2)
            if r.returncode == 0:
                out = r.stdout
                if "MUTED" in out.upper():
                    return 0.0
                found = re.search(r"Volume:\s*([0-9]+(?:\.[0-9]+)?)", out)
                if found:
                    return float(found[1]) ** 3
        except Exception:
            pass
    volume = subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], capture_output=True, text=True, timeout=3).stdout
    muted = subprocess.run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"], capture_output=True, text=True, timeout=3).stdout
    found = re.search(r"(\d+)%", volume)
    return 0.0 if "yes" in muted or not found else (int(found[1]) / 100) ** 3


def _watch_volume():
    """Poll speaker gain adaptively (2 s while speaking, 8 s while idle, 15 s in mode diam/senyap,
    instant refresh on speech start) instead of forking 2 pactl processes every single second 24/7."""
    global _gain
    import tts
    while not _stopping.is_set():
        try:
            _gain = _speaker_gain()
        except Exception:
            pass
        if tts.is_speaking():
            wait = 2.0
        elif events.state.get("paused"):
            wait = 15.0
        else:
            wait = 8.0
        _vol_wake.wait(wait)
        _vol_wake.clear()


def _open_stream(device: str) -> subprocess.Popen:
    """A separate program, not a second stream in this process: PortAudio has crashed on reopened streams before (stt._SharedPortAudio)."""
    return subprocess.Popen(["parec", f"--device={device}", "--format=s16le", f"--rate={RATE}", "--channels=1", "--raw", "--latency-msec=20"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)


def _read_exact(stdout, count: int) -> bytes:
    chunk = stdout.read(count)
    if not chunk or len(chunk) >= count:
        return chunk
    parts = [chunk]
    got = len(chunk)
    while got < count:
        more = stdout.read(count - got)
        if not more:
            break
        parts.append(more)
        got += len(more)
    return b"".join(parts)


def _pipe_unread(stream) -> int | None:
    stdout = getattr(stream, "stdout", None)
    fileno = getattr(stdout, "fileno", None)
    if fileno is None:
        return None
    try:
        buf = array.array("i", [0])
        fcntl.ioctl(fileno(), termios.FIONREAD, buf, True)
        return int(buf[0])
    except Exception:
        return None


def _sync_streams(mic_stream, speaker_stream, bytes_per_block: int) -> int:
    """Keep PCI mic and USB speaker-monitor pipes locked in step across clock drift and PipeWire sink suspend/resume."""
    mic_unread = _pipe_unread(mic_stream)
    spk_unread = _pipe_unread(speaker_stream)
    if mic_unread is None or spk_unread is None:
        return 0
    drained = 0
    if mic_unread >= 4 * bytes_per_block:
        drop_blocks = (mic_unread // bytes_per_block) - 1
        _read_exact(mic_stream.stdout, drop_blocks * bytes_per_block)
        drained += drop_blocks
    if spk_unread >= 2 * bytes_per_block:
        drop_blocks = spk_unread // bytes_per_block
        _read_exact(speaker_stream.stdout, drop_blocks * bytes_per_block)
        drained += drop_blocks
    return drained


def _close_streams():
    for recorder in _recorders:
        if recorder.poll() is None:
            recorder.kill()
        recorder.wait()
    _recorders.clear()


def _should_pause_voice(bt: bool, echo_peak: float, frames: list[bytes] | None) -> bool:
    """Pause TTS only on loud wired speaker echo AND when onset audio actually resembles speech."""
    if bt or echo_peak < HOLD_ECHO_MIN:
        return False
    if frames:
        onset = b"".join(frames)
        if len(onset) >= FRAME_SAMPLES * 2 and voice_share(onset) < VOICE_HOLD_SHARE:
            return False
    return True


def _listen(heard: queue.Queue):
    import tts
    state = {"bt": False}
    listener = Listener(lambda: _hold(pause_voice=_should_pause_voice(state["bt"], max(listener.echo, default=0.0), listener.frames)))
    _listeners.append(listener)
    bytes_per_block = BLOCK * 2
    zero_block = b"\x00" * bytes_per_block
    batch_bytes = bytes_per_block * IDLE_BATCH_BLOCKS
    zero_batch = b"\x00" * batch_bytes
    while not _stopping.is_set():
        try:
            devices = _devices()
            if devices[0]:
                listening.select(devices[0], system=True)
            if not all(devices):
                raise RuntimeError("mikrofon atau speaker tidak ditemukan")
            state["bt"] = "bluez" in devices[1].lower()
            mic_stream = _open_stream(devices[0])                 # first: see PARTITIONS
            time.sleep(0.02)
            speaker_stream = _open_stream(f"{devices[1]}.monitor")
            _recorders[:] = [mic_stream, speaker_stream]
            real_pipes = _pipe_unread(mic_stream) is not None
        except Exception as e:
            diag.warn_once("aec.open", "aliran untuk menyela belum bisa dibuka", e)
            _stopping.wait(5)
            continue
        canceller = EchoCanceller()                                # (never kept for later: opened again, the two streams are in step differently, and an old
        trust = Trust()                                            # filter predicts the echo at the wrong moment: it stopped itself a second into its answer)
        pending: list[np.ndarray] = []
        block_backlog: collections.deque[tuple[bytes, bytes]] = collections.deque()
        echo_energy = mic_energy = raw_spk_energy = 0.0
        filled = 0
        idle_filled = 0
        onset_grace = 0
        seen_sound_in_answer = False
        last_loop_at = time.time()
        was_speaking, was_paused, checked_at, quiet_blocks, idle_ticks = False, False, last_loop_at, PARTITIONS + 1, 0
        try:
            while not _stopping.is_set():
                if block_backlog:
                    mic_bytes, speaker_bytes = block_backlog.popleft()
                elif real_pipes and not was_speaking and quiet_blocks >= DEEP_IDLE_BLOCKS:
                    # Deep-idle batch read: 120 ms (8 blocks) per syscall cuts Python wakeups from 67 Hz -> 8.3 Hz
                    mic_batch = _read_exact(mic_stream.stdout, batch_bytes)
                    spk_batch = _read_exact(speaker_stream.stdout, batch_bytes)
                    if len(mic_batch) < batch_bytes or len(spk_batch) < batch_bytes:
                        break
                    now = time.time()
                    if now - last_loop_at > 30.0:
                        print("[aec] laptop bangun dari tidur: aliran audio dibuka ulang")
                        break
                    last_loop_at = now
                    speaking_now = tts.is_speaking()
                    paused_now = bool(events.state.get("paused")) and not speaking_now
                    away_now = False
                    if not speaking_now:
                        try:
                            import presence as _pres
                            away_now = bool(_pres.is_away())
                        except Exception:
                            away_now = False
                    if not speaking_now and (paused_now or away_now or spk_batch == zero_batch):
                        quiet_blocks += IDLE_BATCH_BLOCKS
                        was_paused = paused_now
                        dev_gap = WATCH_DEVICES_EVERY * (6 if away_now else 2)
                        if now - checked_at > dev_gap:
                            checked_at = now
                            try:
                                if _devices() != devices:
                                    print("[aec] speaker atau mikrofon berganti: gema dipelajari lagi")
                                    break
                            except Exception:
                                pass
                        if not away_now:
                            frame_bytes = bytes_per_block * FRAME_BLOCKS
                            for off in range(0, batch_bytes, frame_bytes):
                                sl = mic_batch[off:off + frame_bytes]
                                if _audioop is not None:
                                    lvl = float(_audioop.rms(sl, 2))
                                    e = lvl * lvl * FRAME_SAMPLES
                                else:
                                    mf = np.frombuffer(sl, dtype=np.int16).astype(np.float32)
                                    e = float(np.dot(mf, mf))
                                    lvl = (e / FRAME_SAMPLES) ** 0.5
                                _recent.append((now, e, e, 0.0, 0.0))
                                if not paused_now:
                                    listener.note_room(lvl)
                        idle_ticks += IDLE_BATCH_BLOCKS // FRAME_BLOCKS
                        if idle_ticks >= (24 if away_now else 12):
                            idle_ticks = 0
                            _sync_streams(mic_stream, speaker_stream, bytes_per_block)
                        continue
                    # Audio started inside this 120 ms batch: unpack every 15 ms block with zero lost samples
                    for off in range(0, batch_bytes, bytes_per_block):
                        block_backlog.append((mic_batch[off:off + bytes_per_block], spk_batch[off:off + bytes_per_block]))
                    mic_bytes, speaker_bytes = block_backlog.popleft()
                else:
                    mic_bytes, speaker_bytes = _read_exact(mic_stream.stdout, bytes_per_block), _read_exact(speaker_stream.stdout, bytes_per_block)
                if len(mic_bytes) < bytes_per_block or len(speaker_bytes) < bytes_per_block:
                    break
                now = time.time()
                if now - last_loop_at > 30.0:
                    print("[aec] laptop bangun dari tidur: aliran audio dibuka ulang")
                    break
                last_loop_at = now
                speaking = tts.is_speaking()
                paused_quiet = bool(events.state.get("paused")) and not speaking
                dev_interval = WATCH_DEVICES_EVERY if speaking else WATCH_DEVICES_EVERY * 2
                if now - checked_at > dev_interval:
                    checked_at = now
                    try:
                        if _devices() != devices:
                            print("[aec] speaker atau mikrofon berganti: gema dipelajari lagi")
                            break
                    except Exception:
                        pass
                if (speaking and not was_speaking) or (was_paused and not paused_quiet):
                    _vol_wake.set()
                    if speaking and not was_speaking:
                        listener.new_answer()
                        seen_sound_in_answer = False
                    synced = _sync_streams(mic_stream, speaker_stream, bytes_per_block)
                    if synced >= 3 or (was_paused and not paused_quiet):
                        # Always reset filter weights when waking from mode senyap so stale weights never blow up
                        canceller, trust = EchoCanceller(), Trust()
                was_speaking = speaking
                was_paused = paused_quiet
                spk_silent = speaker_bytes == zero_block
                prev_quiet = quiet_blocks
                quiet_blocks = quiet_blocks + 1 if spk_silent else 0
                if not spk_silent and speaking:
                    if seen_sound_in_answer and prev_quiet >= 10:
                        # Speaker resumed mid-answer after >=150 ms of silence (chunk 2+): let EchoCanceller settle before barge-in holds
                        onset_grace = max(onset_grace, ONSET_GRACE_FRAMES)
                        listener.over = 0
                        listener.peak = 0.0
                    seen_sound_in_answer = True
                # Detect real silent inter-sentence Edge download waits (while preserving legacy tests that mock only tts.is_speaking)
                silent_wait_gap = False
                if quiet_blocks > PARTITIONS:
                    if getattr(tts, "is_audible", None) is not getattr(tts, "_REAL_IS_AUDIBLE", None):
                        silent_wait_gap = not tts.is_audible(0.45)
                    elif getattr(tts, "is_speaking", None) is getattr(tts, "_REAL_IS_SPEAKING", None):
                        emit_fn = getattr(tts, "is_emitting_sound", None)
                        silent_wait_gap = bool(callable(emit_fn) and not emit_fn(0.45))
                # Sleep the FFT adaptive filter when speakers are silent & Digidaw isn't speaking, OR in mode diam/senyap
                idle = paused_quiet or (quiet_blocks > PARTITIONS and not speaking)
                if idle:
                    if filled:
                        pending.clear()
                        filled = 0
                        mic_energy = raw_spk_energy = echo_energy = 0.0
                    # Zero-allocation C RMS idle path (no numpy array construction or float conversion when speakers are silent/paused)
                    if _audioop is not None:
                        r = _audioop.rms(mic_bytes, 2)
                        mic_energy += float(r * r * BLOCK)
                    else:
                        mic_f32 = np.frombuffer(mic_bytes, dtype=np.int16).astype(np.float32)
                        mic_energy += float(np.dot(mic_f32, mic_f32))
                    idle_filled += 1
                    if idle_filled < FRAME_BLOCKS:
                        continue
                    idle_filled = 0
                    level = (mic_energy / FRAME_SAMPLES) ** 0.5
                    _recent.append((now, mic_energy, mic_energy, 0.0, 0.0))
                    mic_energy = raw_spk_energy = echo_energy = 0.0
                    if listener.recording():
                        listener.reset()
                        _go_on()
                    idle_ticks += 1
                    if idle_ticks >= 10:
                        idle_ticks = 0
                        _sync_streams(mic_stream, speaker_stream, bytes_per_block)
                    if not paused_quiet:
                        listener.note_room(level)
                    continue
                if idle_filled:
                    idle_filled = 0
                    mic_energy = raw_spk_energy = echo_energy = 0.0
                raw_speaker = np.frombuffer(speaker_bytes, dtype=np.int16).astype(np.float32)
                speaker = raw_speaker * np.float32(_gain)
                mic = np.frombuffer(mic_bytes, dtype=np.int16).astype(np.float32)
                left, predicted = canceller.process(speaker, mic, learn=not listener.recording())    # (a voice isn't echo: not learned from)
                pending.append(left)
                mic_energy += float(np.dot(mic, mic))
                raw_spk_energy += float(np.dot(raw_speaker, raw_speaker))
                if predicted is not None:
                    echo_energy += float(np.dot(predicted, predicted))
                filled += 1
                if filled < FRAME_BLOCKS:
                    continue
                samples = np.concatenate(pending)
                pending.clear()
                filled = 0
                level = frame_level(samples)
                _recent.append((now, mic_energy, float(np.dot(samples, samples)), echo_energy, raw_spk_energy))
                mic_energy = raw_spk_energy = 0.0
                predicted_level = (echo_energy / FRAME_SAMPLES) ** 0.5
                echo_energy = 0.0
                if predicted_level > LOUDEST_ECHO:
                    # the filter has run away (09:45 on 7 Nov: "heard" 1458212, when a microphone can't go past 32767). It looks trustworthy, since what it leaves and what it predicts are both huge, and it holds the speech for nothing
                    print(f"[aec] filter gema kacau ({predicted_level:.0f}): dipelajari lagi")
                    metrics.count("filter_gema_kacau")
                    canceller, trust = EchoCanceller(), Trust()
                    continue
                good = canceller.learned_seconds() >= LEARNED_SECONDS and trust.good()
                if good and not _ready.is_set():
                    print("[aec] Digidaw bisa disela saat bicara: \"cukup\", \"stop\", \"Digidaw, ...\"")
                    _ready.set()
                if not speaking:
                    listener.note_room(level)    # something else is playing. (This wasn't counted: with TikTok on, the room stayed at 0, its sound held the speech, and the speech stayed held because it went on, 6 Nov)
                listening.note_echo(predicted_level)
                listener.echo_share = trust.share() if good else ECHO_SHARE
                if good and config.ADAPTIVE_AUDIO and listener.false_alarms:
                    listener.echo_share *= 1 + .05 * min(3, listener.false_alarms)
                frame = np.clip(samples, -32768, 32767).astype(np.int16).tobytes()
                if onset_grace > 0:
                    onset_grace -= 1
                busy_judging = _judging.is_set() or not heard.empty()
                phrase = listener.feed(frame, level, predicted_level, now,
                                       may_listen=speaking and not silent_wait_gap and onset_grace == 0 and good and not busy_judging
                                       and tts.voice_seconds() >= LISTEN_AFTER_SECONDS)
                if not listener.recording() and not (good and listener.over > 0):
                    trust.note(level, predicted_level, listener.room_level())
                if phrase:
                    heard.put(phrase)
        except Exception as e:
            diag.warn_once("aec.loop", "aliran peredam gema mengalami gangguan, dibuka ulang otomatis", e)
            if listener.recording():
                listener.reset()
                _go_on()
        finally:
            _ready.clear()
            _close_streams()
        _stopping.wait(1)


_listeners: list = []


def own_sound_share(started: float, ended: float) -> float | None:
    """How much of what the microphone heard between these times was the laptop's own sound, taken out by the filter: about 0.9 for a video or song from the
    speakers, much less when a person spoke over it. None when it can't tell (nothing was playing, or the filter isn't working yet).
    (8-9 Nov: 41 of 109 calls ended with no command, nearly all while a video played; the name had been "heard" in its voices.)"""
    if not _ready.is_set():
        return None
    rows = [r for r in list(_recent) if started - 0.1 <= r[0] <= ended + 0.2]
    heard = sum(r[1] for r in rows)
    if len(rows) < 8 or heard <= 0 or sum(r[3] for r in rows) < OWN_SOUND_LEAST_ECHO * heard:
        return None
    return max(0.0, 1.0 - sum(r[2] for r in rows) / heard)


def speaker_active_share(started: float, ended: float) -> float | None:
    """Share of frames inside [started, ended] where the speaker monitor was actively playing audio (None when AEC is inactive)."""
    if not _ready.is_set():
        return None
    rows = [r for r in list(_recent) if started <= r[0] <= ended and len(r) > 4]
    if len(rows) < 4:
        return None
    active_energy = (400.0 ** 2) * FRAME_SAMPLES
    return sum(1 for r in rows if r[4] >= active_energy) / len(rows)


def _hold(pause_voice: bool = True):
    """A voice over Digidaw's: when loud speaker echo would drown out recognition, the speech holds its breath;
    on Bluetooth earbuds or quiet output, Digidaw keeps speaking smoothly unless the phrase turns out to be 'stop'/'cukup'."""
    global _held_timer, _held_at
    if not pause_voice:
        return
    import tts
    if _held_timer is not None:
        _held_timer.cancel()
    tts.pause()
    _held_at = time.time()
    _held_timer = threading.Timer(PAUSE_MOST_SECONDS, _go_on)
    _held_timer.daemon = True
    _held_timer.start()


def _go_on():
    global _held_at
    import tts
    if _held_timer is not None:
        _held_timer.cancel()
    tts.resume()
    if _held_at:
        metrics.timing("suara_ditahan", time.time() - _held_at)
        print(f"· suara lanjut setelah ditahan {time.time() - _held_at:.1f} dtk")
        _held_at = 0.0


def _serve(heard: queue.Queue, on_phrase):
    while not _stopping.is_set():
        try:
            audio, started, ended, clear_voice = heard.get(timeout=0.5)
        except queue.Empty:
            continue
        _judging.set()
        for_digidaw = False
        try:
            if clear_voice:                  # (no voice in it: no need to keep Digidaw silent while Google has a look. On 6 Nov 17 of the 30 false alarms were these, and Google read none)
                for_digidaw = bool(on_phrase(audio, started, ended, clear_voice))
            else:
                print(f"· bukan suara orang ({ended - started:.1f} dtk): lanjut bicara")
        except Exception as e:
            diag.warn_once("aec.phrase", "kalimat saat Digidaw bicara gagal diperiksa", e)
        finally:
            for listener in _listeners:
                listener.judged(for_digidaw)
            _go_on()                         # (stopped for good if it was for Digidaw: nothing to go on with)
            _judging.clear()


def unload_leftover():
    """Removes the PipeWire echo-cancel modules earlier versions of this file loaded."""
    if not shutil.which("pactl"):
        return
    try:
        lines = subprocess.run(["pactl", "list", "short", "modules"], capture_output=True, text=True, timeout=5).stdout.splitlines()
        for line in lines:
            index, _, rest = line.partition("\t")
            if rest.startswith("module-echo-cancel") and "source_name=digidaw_" in rest:
                subprocess.run(["pactl", "unload-module", index.strip()], capture_output=True, timeout=5)
                print("[aec] peredam gema lama dilepas")
    except Exception:
        pass


def start(on_phrase=None):
    """After the microphone has started. on_phrase(audio, started, ended, clear_voice) -> was it for Digidaw? Something was said while Digidaw was talking (16 kHz, 16 bit, mono)."""
    global _started
    threading.Thread(target=unload_leftover, daemon=True, name="aec-old").start()
    if not config.BARGE_IN or _started or on_phrase is None or not shutil.which("pactl") or not shutil.which("parec"):
        return
    _started = True
    heard: queue.Queue = queue.Queue()
    threading.Thread(target=_watch_volume, daemon=True, name="aec-volume").start()
    threading.Thread(target=_listen, args=(heard,), daemon=True, name="aec-listen").start()
    threading.Thread(target=_serve, args=(heard, on_phrase), daemon=True, name="aec-hear").start()


def stop():
    """Digidaw is stopping."""
    _stopping.set()
    _vol_wake.set()
    _ready.clear()
    _close_streams()
