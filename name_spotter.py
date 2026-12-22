"""
Hears the name itself, in the sound: a small network (scripts/train_wake.py) on openWakeWord's speech features, a few milliseconds on the
CPU every 80 ms. The other recognizers read words and in a noisy room they read something else ("Dido", "gigi dong", or nothing at all).

It never acts alone: a phrase it hears the name in goes on to Google instead of being dropped by the laptop's recognizer, and Google's words still
decide what it was. Until the user's own voice is learned ("latih panggilan") it only watches and keeps score: on synthetic voices alone it missed a
real call at this microphone, where the voice is only twice as loud as the room.
"""
import collections
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

import config

MODEL_DIR = Path(config.BASE_DIR) / "models" / "wake"
GENERAL_MODEL = MODEL_DIR / "digidaw.npz"
PERSONAL_MODEL = MODEL_DIR / "digidaw_personal.npz"
TAKES_FILE = MODEL_DIR / "my_voice.npz"
ADAPT_FILE = MODEL_DIR / "live_adapt.npz"
_REAL_ADAPT_FILE = ADAPT_FILE
MAX_ADAPT_CLIPS = 32
MIN_ADAPT_RMS = 400.0             # skip faint low-mic-gain / silence clips so live_adapt.npz stays crisp
_adapt_lock = threading.Lock()
FRAMES = 16
FEATURE_BYTES = 1280 * 2          # minimum 80 ms at 16 kHz, mono int16
KEEP_SECONDS = 30
SPOT_COOLDOWN = 2.0
SILENCE_GATE_MIN = 220.0          # minimum RMS to wake ONNX inference (skips dead silence / muted mic)
SILENCE_GATE_FACTOR = 1.65        # wake when RMS > noise_floor * factor (sensitive to quiet calls)
SILENCE_HANGOVER = 2.0            # seconds to keep scoring after last active audio chunk
PREROLL_CHUNKS = 6                # 6 * 80 ms = 480 ms pre-roll fed before wake onset for clean Mel context
TRAIN_SECONDS = 900
CALL_TAKES = 12
CALL_SECONDS = 2.0
ROOM_SECONDS = 6.0
OTHER_SENTENCES = ["buka firefox", "putar musik", "pindah ke workspace dua", "selamat pagi semuanya"]
OTHER_SECONDS = 2.5


class _Network:
    def __init__(self, path: Path):
        data = np.load(path)
        count = sum(1 for k in data.files if k.startswith("w"))
        self.weights = [data[f"w{i}"].astype(np.float32) for i in range(count)]
        self.biases = [data[f"b{i}"].astype(np.float32) for i in range(count)]
        self.threshold = float(data["threshold"]) if "threshold" in data.files else 0.9

    def score(self, features: np.ndarray) -> float:
        x = features.reshape(-1)
        for i, (w, b) in enumerate(zip(self.weights, self.biases)):
            x = x @ w + b
            if i < len(self.weights) - 1:
                x = np.maximum(x, 0)
        return float(1 / (1 + np.exp(-np.clip(x[0], -30, 30))))


class Spotter:
    """Frames go in from the microphone's thread and never hold it up; the scoring runs on its own thread."""

    def __init__(self):
        self.features = None
        self.network = None
        self.personal = False
        self.scores: collections.deque = collections.deque(maxlen=int(KEEP_SECONDS / 0.08))
        self.frames: collections.deque = collections.deque(maxlen=67)  # ~6 s of 3 x 30 ms
        self._pending = bytearray()
        self.wake = threading.Event()
        self.started = False
        self.lock = threading.Lock()
        self.on_spot = None               # fn(score, at): fired immediately when 2 consecutive 80ms windows spot "Digidaw"
        self._last_spot_at = -SPOT_COOLDOWN

    def load(self) -> bool:
        """The learned model if there is one, otherwise the general one. False: not available, Digidaw works as before."""
        path = PERSONAL_MODEL if PERSONAL_MODEL.exists() else GENERAL_MODEL
        try:
            network = _Network(path)
            if self.features is None:
                from openwakeword.utils import AudioFeatures
                self.features = AudioFeatures(inference_framework="onnx", ncpu=1)
        except Exception as e:                    # no model, or the library isn't there: only this extra is missing
            print(f"[nama] pendeteksi nama tidak aktif: {type(e).__name__}: {str(e)[:100]}")
            return False
        with self.lock:
            self.network, self.personal = network, path == PERSONAL_MODEL
        return True

    def start(self) -> bool:
        if self.started:
            return True
        if not self.load():
            return False
        self.started = True
        threading.Thread(target=self._run, daemon=True, name="name-spotter").start()
        print(f"[nama] pendeteksi nama aktif ({'suara Anda sudah dipelajari' if self.personal else 'hanya mengamati; belum belajar suara Anda'})")
        return True

    def feed(self, frame: bytes, at: float):
        if not self.started:
            return
        # Wake the scoring thread at exactly the same feature boundaries as before.
        # Keep the last frame's timestamp and include the entire frame on overshoot.
        self._pending.extend(frame)
        if len(self._pending) >= FEATURE_BYTES:
            self.frames.append((self._pending, at))
            self._pending = bytearray()
            self.wake.set()

    def _push_score(self, at: float, score: float):
        prev = self.scores[-1][1] if self.scores else 0.0
        self.scores.append((at, score))
        paired = min(prev, score)
        if self.sure(paired) and at - self._last_spot_at >= SPOT_COOLDOWN:
            self._last_spot_at = at
            if self.on_spot:
                try:
                    self.on_spot(paired, at)
                except Exception:
                    pass

    def _run(self):
        preroll: collections.deque = collections.deque(maxlen=PREROLL_CHUNKS)
        noise_floor = 300.0
        active_until = 0.0
        sleeping = True
        while True:
            self.wake.wait()
            self.wake.clear()
            while self.frames:
                frame, at = self.frames.popleft()
                audio = np.frombuffer(frame, dtype=np.int16)
                # Cheap RMS energy pre-gate (~12 us): skip 12.5 Hz ONNX Mel+Embedding inference during quiet room/sleep
                f32 = audio.astype(np.float32)
                rms = float(np.sqrt(float(np.dot(f32, f32)) / max(1, len(f32))))
                gate = max(SILENCE_GATE_MIN, noise_floor * SILENCE_GATE_FACTOR)
                if rms < max(SILENCE_GATE_MIN, noise_floor * 2.5):
                    noise_floor = max(80.0, min(1200.0, 0.97 * noise_floor + 0.03 * rms))
                if rms >= gate:
                    active_until = at + SILENCE_HANGOVER
                if at > active_until:
                    preroll.append(audio)
                    sleeping = True
                    continue
                try:
                    if sleeping:
                        sleeping = False
                        for pre in preroll:
                            self.features(pre)
                        preroll.clear()
                    new = self.features(audio)
                    if new:
                        with self.lock:
                            network = self.network
                        self._push_score(at, network.score(self.features.get_features(FRAMES)))
                except Exception as e:
                    print(f"[nama] berhenti: {type(e).__name__}: {str(e)[:100]}")
                    self.started = False
                    return

    def score_during(self, started: float, ended: float) -> float:
        """The surest moment in this stretch: two scores in a row have to agree, one alone is often a click."""
        points = [s for at, s in list(self.scores) if started - 0.1 <= at <= ended + 0.3]
        return max((min(a, b) for a, b in zip(points, points[1:])), default=0.0)

    def sure(self, score: float) -> bool:
        return self.personal and self.network is not None and score >= self.network.threshold


spotter = Spotter()


# ───────────────────────────── learning the user's voice ─────────────────────────────

_training = {"busy": False}


def _record(seconds: float) -> np.ndarray:
    """What the microphone hears for this long (the filtered sound Digidaw itself listens to)."""
    import stt
    return np.frombuffer(stt.stt_engine.record_for(seconds), dtype=np.int16)


def _say_and_wait(text: str):
    import tts
    tts.speak(text)
    time.sleep(0.3)
    until = time.time() + 20
    while tts.is_speaking() and time.time() < until:
        time.sleep(0.1)
    time.sleep(0.2)


def _lesson():
    import alarms
    import core
    import stt
    t = config.USER_TITLE
    try:
        time.sleep(0.5)
        _say_and_wait(f"Baik, {t}. Mohon diam sebentar, saya dengarkan ruangannya.")
        takes = {"room": _record(ROOM_SECONDS)}
        if len(takes["room"]) < 16000:
            raise RuntimeError("mikrofon tidak memberi suara")
        _say_and_wait(f"Setelah bunyi ting, ucapkan Digidaw dengan suara seperti biasa memanggil saya. Ada {CALL_TAKES} kali.")
        for i in range(CALL_TAKES):
            core.chime()
            time.sleep(0.25)
            takes[f"call{i:02d}"] = _record(CALL_SECONDS)
            time.sleep(0.15)
        for i, sentence in enumerate(OTHER_SENTENCES):
            _say_and_wait(f"Sekarang ucapkan: {sentence}.")
            core.chime()
            time.sleep(0.25)
            takes[f"other{i}"] = _record(OTHER_SECONDS)
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        part = MODEL_DIR / "my_voice.part.npz"
        np.savez(part, **takes)
        os.chmod(part, 0o600)
        os.replace(part, TAKES_FILE)
        stt.stt_engine.stop_recording()
        _say_and_wait(f"Terima kasih, {t}. Saya pelajari dulu, sekitar satu menit. Sambil menunggu, Digidaw tetap bisa dipakai.")
        done = subprocess.run(["nice", "-n", "10", sys.executable, "scripts/train_wake.py", "--personal", str(TAKES_FILE)], cwd=config.BASE_DIR,
                              capture_output=True, text=True, timeout=TRAIN_SECONDS)
        last = (done.stdout.strip().splitlines() or ["{}"])[-1]
        result = json.loads(last) if last.startswith("{") else {}
        if not result or not spotter.load():
            print(f"[nama] pelatihan gagal: {done.stderr[-300:]}")
            alarms.ANNOUNCE and alarms.ANNOUNCE(f"Pelatihan panggilan gagal, {t}. Digidaw tetap seperti sebelumnya.", "warning")
            return
        print(f"[nama] hasil pelatihan: {result}")
        alarms.ANNOUNCE and alarms.ANNOUNCE(f"Suara panggilan Anda sudah saya pelajari, {t}. Dari {result['of']} rekaman yang tidak ikut dilatih, "
                                            f"{result['held']} saya kenali.", "reminder")
    except Exception as e:
        print(f"[nama] latihan terhenti: {type(e).__name__}: {str(e)[:150]}")
        alarms.ANNOUNCE and alarms.ANNOUNCE(f"Latihan panggilan terhenti, {t}. Digidaw tetap seperti sebelumnya.", "warning")
    finally:
        stt.stt_engine.stop_recording()
        _training["busy"] = False


def train_my_call() -> str:
    """Learn how the user sounds saying "Digidaw" ('latih panggilan'): about a minute of saying it after a chime, then Digidaw hears its name far better.
    The takes stay on this laptop."""
    t = config.USER_TITLE
    if _training["busy"]:
        return f"Latihannya sedang berjalan, {t}."
    if not GENERAL_MODEL.exists() or not (MODEL_DIR / "train_set.npz").exists():
        return f"Bahan latihannya belum ada di laptop ini, {t}."
    if not spotter.started:
        return f"Pendeteksi nama sedang tidak aktif, {t}."
    _training["busy"] = True
    threading.Thread(target=_lesson, daemon=True, name="call-lesson").start()
    return f"Baik, {t}, kita mulai."


def forget_my_call() -> str:
    """Delete the recorded calls and what was learned from them ('hapus latihan panggilan')."""
    removed = False
    for path in (TAKES_FILE, PERSONAL_MODEL, ADAPT_FILE):
        if path.exists():
            path.unlink()
            removed = True
    try:
        import voiceprint
        removed = voiceprint.forget() or removed       # what was learned of the user's voice goes with it
    except Exception:
        pass
    spotter.load()
    return f"Rekaman dan hasil latihan panggilan saya hapus, {config.USER_TITLE}." if removed else f"Belum ada latihan panggilan, {config.USER_TITLE}."


def record_live_sample(pcm16_bytes: bytes, positive: bool) -> bool:
    """Keep a small private rolling ring-buffer of verified real calls and false-chime hard negatives for passive adaptation."""
    if not pcm16_bytes or (ADAPT_FILE == _REAL_ADAPT_FILE and os.environ.get("SDL_AUDIODRIVER") == "dummy"):
        return False
    samples = np.frombuffer(pcm16_bytes, dtype=np.int16)
    if samples.size < 4800 or samples.size > 40000:
        return False
    if float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) < MIN_ADAPT_RMS:
        return False
    with _adapt_lock:
        pos_list, neg_list = [], []
        if ADAPT_FILE.exists():
            try:
                old = np.load(ADAPT_FILE)
                pos_list = [old[k] for k in sorted(k for k in old.files if k.startswith("pos_"))]
                neg_list = [old[k] for k in sorted(k for k in old.files if k.startswith("neg_"))]
            except Exception:
                pos_list, neg_list = [], []
        if positive:
            pos_list = (pos_list + [samples])[-MAX_ADAPT_CLIPS:]
        else:
            neg_list = (neg_list + [samples])[-MAX_ADAPT_CLIPS:]
        try:
            ADAPT_FILE.parent.mkdir(parents=True, exist_ok=True)
            part = ADAPT_FILE.with_suffix(".part.npz")
            payload = {**{f"pos_{i:02d}": c for i, c in enumerate(pos_list)},
                       **{f"neg_{i:02d}": c for i, c in enumerate(neg_list)}}
            np.savez_compressed(part, **payload)
            os.chmod(part, 0o600)
            os.replace(part, ADAPT_FILE)
            return True
        except OSError:
            return False


def refresh_wake_model() -> str:
    """Adapt the personal wake-word detector using verified live calls & hard-negative samples ('perbarui model panggilan')."""
    t = config.USER_TITLE
    if _training["busy"]:
        return f"Pelatihan panggilan sedang berjalan, {t}."
    if not TAKES_FILE.exists():
        return f"Rekaman dasar panggilan belum ada, {t}. Ucapkan 'latih panggilan' terlebih dahulu."
    if not ADAPT_FILE.exists():
        return f"Belum ada sampel adaptasi baru yang terkumpul dari pemakaian harian, {t}."
    _training["busy"] = True

    def _bg():
        import alarms
        import shutil
        backup = PERSONAL_MODEL.with_suffix(".bak.npz")
        try:
            if PERSONAL_MODEL.exists():
                shutil.copy2(PERSONAL_MODEL, backup)
            done = subprocess.run(
                ["nice", "-n", "10", sys.executable, "scripts/train_wake.py", "--personal", str(TAKES_FILE), str(ADAPT_FILE)],
                cwd=config.BASE_DIR, capture_output=True, text=True, timeout=TRAIN_SECONDS,
            )
            last = (done.stdout.strip().splitlines() or ["{}"])[-1]
            result = json.loads(last) if last.startswith("{") else {}
            if not result or not spotter.load():
                if backup.exists():
                    os.replace(backup, PERSONAL_MODEL)
                    spotter.load()
                alarms.ANNOUNCE and alarms.ANNOUNCE(f"Adaptasi model panggilan belum berhasil, {t}; model lama tetap dipakai.", "warning")
                return
            alarms.ANNOUNCE and alarms.ANNOUNCE(
                f"Model panggilan berhasil diperbarui dari pemakaian harian ({result.get('held', 0)}/{result.get('of', 0)} cocok), {t}.",
                "info",
            )
        except Exception:
            if backup.exists():
                try:
                    os.replace(backup, PERSONAL_MODEL)
                    spotter.load()
                except OSError:
                    pass
        finally:
            backup.unlink(missing_ok=True)
            _training["busy"] = False

    threading.Thread(target=_bg, daemon=True, name="wake-adapt").start()
    return f"Baik, {t}. Model panggilan sedang saya perbarui di latar belakang dari sampel pemakaian harian."


AI_TOOLS = [train_my_call, forget_my_call, refresh_wake_model]
