"""
Speech recognition on this laptop (faster-whisper), used two ways:

1. Privacy gate (STT_PRIVACY_MODE): when idle, check for the wake word on this device. A call
   detected by Whisper or the personal name spotter can go to Google. A listening window
   (e.g. push to talk or a follow-up) can also use Google without another wake word.
2. Offline fallback: when Google can't be reached, commands are transcribed locally with the more
   accurate "base" model, so basic commands keep working without internet.

Models live in <digidaw>/models/whisper-<size> (downloaded once; see ensure_models()).
"""
import gc
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

import config

MODELS_DIR = Path(config.BASE_DIR) / "models"
GATE_MODEL, OFFLINE_MODEL = "tiny", "base"
# on the GPU the gate uses the bigger "base" model: ~90 ms instead of ~60 ms per phrase, and it misses the name less
# often (the gate decides alone whether a phrase is a call: a miss = the user is simply not heard)
GATE_GPU_MODEL = "base"
PROMPT = (
    "Digidaw. Digidaw, buka terminal. Digidaw, tutup terminal. Digidaw, hidupkan Wi-Fi. "
    "Digidaw, matikan Wi-Fi. Digidaw, nyalakan lampu. Digidaw, buka file manager. "
    "Digidaw, kipas 50 persen. Digidaw, simpan ruang kerja. Digidaw, daftar perintah. "
    "Digidaw, cek baterai. Digidaw, jam berapa sekarang? Terima kasih."
)
# what Whisper writes for "Digidaw" (plus the configured aliases, checked separately)
FUZZY_WAKE = re.compile(r"\b(?:d[iey]g[iey]|did[iy]|dik[iy]|dig)[\s-]?(?:daw|dau|dao|dow|do|da|dawn)\b", re.IGNORECASE)

# Conservative phonetic typo normalizer for local offline Whisper Indonesian transcriptions
_OFFLINE_FIXES = [
    (re.compile(r"\b(?:nui|nuy|wai|way|wy|wi)\s*-?\s*(?:fi|fai|fay|pi|pai|vi)\b", re.IGNORECASE), "wifi"),
    (re.compile(r"\bbuk{2,}a+\b|\bbukaa+\b", re.IGNORECASE), "buka"),
    (re.compile(r"\btut+u\b(?=\s+\w)", re.IGNORECASE), "tutup"),
    (re.compile(r"\bh[ie]t+up\s*kan\b|\bhidup\s+kan\b|\bidup\s*kan\b", re.IGNORECASE), "hidupkan"),
    (re.compile(r"\b(?:semuk+an|keduk+an|hidukkan|hitukan)\b(?=\s+wifi\b)", re.IGNORECASE), "hidupkan"),
    (re.compile(r"\bnyala\s+kan\b", re.IGNORECASE), "nyalakan"),
    (re.compile(r"\bmati\s+kan\b", re.IGNORECASE), "matikan"),
    (re.compile(r"\bkipa[sz]\b", re.IGNORECASE), "kipas"),
    (re.compile(r"\bvolum\b", re.IGNORECASE), "volume"),
    (re.compile(r"\bbatre\b|\bbateray\b", re.IGNORECASE), "baterai"),
    (re.compile(r"\bter\s+minal\b", re.IGNORECASE), "terminal"),
    (re.compile(r"\b(?:word|work|wor|war)\s*(?:ps|pes|space|spes|press|pres)\s*(\d{1,2})\b", re.IGNORECASE), r"workspace \1"),
    (re.compile(r"\btindakan\s+(.{1,40}?)\s+ke\s+workspace\b", re.IGNORECASE), r"pindahkan \1 ke workspace"),
    (re.compile(r"\bperingkat(?=\s+(?:kecerahan|volume|suara|layar|kipas)\b)", re.IGNORECASE), "tingkatkan"),
]


def clean_offline_text(text: str) -> str:
    """Fix recurring offline Whisper-Indonesian phonetic misspellings without changing normal speech."""
    if not text:
        return ""
    out = text
    for pattern, repl in _OFFLINE_FIXES:
        out = pattern.sub(repl, out)
    return re.sub(r"\s{2,}", " ", out).strip()


def _normalize_audio(samples: np.ndarray) -> np.ndarray:
    """Gently boost quiet/far-field speech for local Whisper (replaces Google server AGC while offline).
    Pure silence (rms < 0.002) is left untouched so background hiss is never amplified into hallucinations."""
    if samples.size == 0:
        return samples
    rms = float(np.sqrt(np.mean(samples * samples)))
    if rms < 0.002 or rms >= 0.09:
        return samples
    peak = float(np.max(np.abs(samples))) or 1.0
    gain = min(0.10 / rms, 0.92 / peak, 8.0)
    return (samples * gain).astype(np.float32) if gain > 1.15 else samples

_models: dict = {}
_gate_on_gpu: dict = {}          # {"size": "base"} when the gate model runs on the GPU
_load_lock = threading.Lock()
_run_lock = threading.Lock()
GPU_RETRY_AFTER = 30 * 60        # the GPU full (Qwen holds ~3.4 of its 4 GB; Discord, Firefox and the rest take the remainder): Whisper on the
GPU_RETRY_MAX = 4 * 3600         # cap exponential backoff when CUDA stays full
GPU_MIN_FREE_MB_BASE = 750       # whisper-base int8_float16 + real-speech CUDA workspace
GPU_MIN_FREE_MB_TINY = 300       # whisper-tiny int8_float16 + workspace (fits beside Ollama when headroom is ~350-700 MiB)
SECONDARY_IDLE_SECONDS = 90.0    # auto-evict non-gate CPU models (e.g. ~670 MB whisper-base fallback) after 90 s idle while online
OFFLINE_KEEP_WARM_SECONDS = 300.0  # keep whisper-base warm longer while offline / Google STT is cooling to avoid reload churn
_gpu: dict = {"down_until": 0.0, "fails": 0, "base_oom": 0, "gpu_since": 0.0}  # CPU meanwhile, GPU tried again with backoff
_last_used: dict[str, float] = {}
_evict_timer: dict = {"timer": None}


def _trim_heap():
    """Return freed CTranslate2 CPU pages to the OS instead of leaving +670 MB pinned in glibc RSS."""
    gc.collect()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def _secondary_idle_limit() -> float:
    try:
        import events
        from digidaw import performance
        if events.state.get("online") is False or performance.cooling("Google STT"):
            return max(SECONDARY_IDLE_SECONDS, OFFLINE_KEEP_WARM_SECONDS)
    except Exception:
        pass
    return SECONDARY_IDLE_SECONDS


def _schedule_secondary_evict(size: str):
    if size == GATE_MODEL:
        return
    _last_used[size] = time.time()
    prev = _evict_timer.get("timer")
    if prev is not None:
        prev.cancel()

    def _check():
        limit = _secondary_idle_limit()
        idle = time.time() - _last_used.get(size, 0.0)
        if idle >= limit - 1.0:
            if size in _models and _models.get(size) is not _models.get(GATE_MODEL):
                unload(size)
                print(f"[STT lokal] model cadangan whisper-{size} dilepas dari RAM setelah menganggur")
        elif size in _models:
            t = threading.Timer(max(5.0, limit - idle), _check)
            t.daemon = True
            _evict_timer["timer"] = t
            t.start()

    timer = threading.Timer(SECONDARY_IDLE_SECONDS, _check)
    timer.daemon = True
    _evict_timer["timer"] = timer
    timer.start()


def _free_gpu_mb() -> int | None:
    """Free GPU memory in MiB, or None when nvidia-smi isn't available."""
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2,
        )
        if out.returncode != 0:
            return None
        vals = [int(line.strip()) for line in out.stdout.splitlines() if line.strip().isdigit()]
        return max(vals) if vals else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _total_gpu_mb() -> int | None:
    """Total GPU memory in MiB, or None when nvidia-smi isn't available."""
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2,
        )
        if out.returncode != 0:
            return None
        vals = [int(line.strip()) for line in out.stdout.splitlines() if line.strip().isdigit()]
        return max(vals) if vals else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def model_path(size: str) -> Path:
    return MODELS_DIR / f"whisper-{size}"


def available(size: str = GATE_MODEL) -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return (model_path(size) / "model.bin").exists()


def _model(size: str):
    """The gate model runs on the GPU when CUDA works and enough VRAM is free (almost no CPU: every phrase heard,
    music lyrics included, goes through it); otherwise on the CPU without triggering repeated OOM crashes."""
    with _load_lock:
        if _gpu.get("on_cpu") and time.time() >= _gpu["down_until"] and size in _models:
            free_mb = _free_gpu_mb() if _cuda_ok() else None
            if free_mb is not None and free_mb < GPU_MIN_FREE_MB_TINY:
                _gpu["down_until"] = time.time() + GPU_RETRY_AFTER
            else:
                _models.clear()                          # time to try the GPU again
                _gate_on_gpu.clear()
                _trim_heap()
                _gpu["on_cpu"] = False
        if size not in _models:
            from faster_whisper import WhisperModel
            model = None
            if size == OFFLINE_MODEL and _models.get(GATE_MODEL) is not None and _gate_on_gpu.get("size") == size:
                _models[size] = _models[GATE_MODEL]          # the gate already runs this model on the GPU: share it
                return _models[size]
            if size == GATE_MODEL and time.time() >= _gpu["down_until"] and _cuda_ok():
                free_mb = _free_gpu_mb()
                if free_mb is not None and free_mb < GPU_MIN_FREE_MB_TINY:
                    _gpu.update(down_until=time.time() + GPU_RETRY_AFTER, on_cpu=True)
                    print(f"[STT lokal] VRAM bebas hanya {free_mb} MiB (<{GPU_MIN_FREE_MB_TINY} MiB); Whisper tetap di CPU")
                else:
                    total_mb = _total_gpu_mb()
                    shares_small_vram = (total_mb is not None and total_mb <= 4500
                                         and config.BRAIN_MODE in ("hybrid", "local"))
                    want_base = (available(GATE_GPU_MODEL) and _gpu.get("base_oom", 0) < 2
                                 and not shares_small_vram
                                 and (free_mb is None or free_mb >= GPU_MIN_FREE_MB_BASE))
                    gpu_size = GATE_GPU_MODEL if want_base else size
                    try:
                        model = WhisperModel(str(model_path(gpu_size)), device="cuda", compute_type="int8_float16")
                        # faster-whisper defers decoding until the result iterator is consumed.
                        segments, _ = model.transcribe(np.zeros(16000, np.float32), language="id", beam_size=1)
                        next(iter(segments), None)
                        _gate_on_gpu["size"] = gpu_size
                        _gpu["gpu_since"] = time.time()
                        _gpu["on_cpu"] = False
                        print(f"[STT lokal] Whisper {gpu_size} berjalan di GPU")
                    except Exception as e:
                        print(f"[STT lokal] GPU tidak bisa dipakai ({str(e)[:80]}); Whisper di CPU")
                        _gate_on_gpu.clear()
                        model = None
                        if _is_gpu_error(e):
                            if gpu_size == GATE_GPU_MODEL:
                                _gpu["base_oom"] = _gpu.get("base_oom", 0) + 1
                            _gpu["fails"] = _gpu.get("fails", 0) + 1
                            wait = min(GPU_RETRY_MAX, GPU_RETRY_AFTER * (2 ** min(_gpu["fails"] - 1, 3)))
                            _gpu.update(down_until=time.time() + wait, on_cpu=True)
                            gc.collect()
            _models[size] = model or WhisperModel(str(model_path(size)), device="cpu", compute_type="int8",
                                                  cpu_threads=config.LOCAL_STT_THREADS)
        return _models[size]


def _is_gpu_error(e: Exception) -> bool:
    return bool(re.search(r"cuda|cudnn|cublas|out of memory|device ordinal", str(e), re.IGNORECASE))


def _to_cpu(e: Exception):
    """The GPU model failed for want of memory: every model goes to the CPU with backoff and GC (said once)."""
    with _load_lock:
        if not _gate_on_gpu.get("size") and _gpu.get("on_cpu"):
            return
        failed_size = _gate_on_gpu.get("size", "")
        _models.clear()
        _gate_on_gpu.clear()
        if failed_size == GATE_GPU_MODEL:
            _gpu["base_oom"] = _gpu.get("base_oom", 0) + 1
        _gpu["fails"] = _gpu.get("fails", 0) + 1
        wait = min(GPU_RETRY_MAX, GPU_RETRY_AFTER * (2 ** min(_gpu["fails"] - 1, 3)))
        _gpu.update(down_until=time.time() + wait, on_cpu=True, gpu_since=0.0)
    _trim_heap()
    print(f"[STT lokal] GPU penuh ({str(e)[:60]}); Whisper pindah ke CPU, GPU dicoba lagi {wait // 60} menit lagi")


def _with_model(size: str, work):
    """work(model) on the model of this size; when it fails on the GPU, once more on the CPU."""
    try:
        model = _model(size)
        if size != GATE_MODEL and model is not _models.get(GATE_MODEL):
            _schedule_secondary_evict(size)
        res = work(model)
        if _gate_on_gpu.get("size") and _gpu.get("fails") and time.time() - _gpu.get("gpu_since", 0.0) >= 300:
            _gpu["fails"] = 0
        return res
    except RuntimeError as e:
        if not _is_gpu_error(e):
            raise
        _to_cpu(e)
        return work(_model(size))


def _cuda_ok() -> bool:
    """CUDA usable by CTranslate2 (it needs the CUDA 12 cuBLAS/cuDNN libraries)."""
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() < 1:
            return False
        import ctypes
        _load_pip_cuda_libs()
        ctypes.CDLL("libcublas.so.12")
        return True
    except Exception:
        return False


def _load_pip_cuda_libs():
    """CUDA 12 libraries installed as pip packages (nvidia-cublas-cu12, nvidia-cudnn-cu12) live inside the venv, not
    on the system library path: load them by full path so CTranslate2 finds them."""
    import ctypes
    import glob
    import site
    for base in site.getsitepackages():
        for lib in sorted(glob.glob(f"{base}/nvidia/*/lib/lib*.so*")):
            try:
                ctypes.CDLL(lib, mode=ctypes.RTLD_GLOBAL)
            except OSError:
                pass


def unload(size: str):
    """Free a model's memory (the offline one, once the internet is back; loaded again if needed)."""
    with _load_lock:
        if size != GATE_MODEL and _models.get(size) is not None and _models.get(size) is _models.get(GATE_MODEL):
            _models.pop(size, None)          # shared with the gate (GPU): the gate keeps it
            return
        model = _models.pop(size, None)
        if size == GATE_MODEL:
            _gate_on_gpu.clear()
    if model is not None:
        with _run_lock:                  # not while it is still transcribing a phrase
            del model
        _trim_heap()


def loaded_devices() -> list[tuple[str, str]]:
    """Physical models in memory. Reading these hints must not start CUDA or wait for a load."""
    models = _models.copy()
    gate = models.get(GATE_MODEL)
    gpu_size = _gate_on_gpu.get("size")
    loaded = []
    for size, model in models.items():
        if model is gate and gpu_size:
            if size == GATE_MODEL:
                loaded.append((gpu_size, "GPU"))  # the offline model may share this instance
        else:
            loaded.append((size, "CPU"))
    return loaded


def preload():
    """Load the gate model in the background so the first phrase isn't slower."""
    if config.STT_PRIVACY_MODE and available(GATE_MODEL):
        threading.Thread(target=_model, args=(GATE_MODEL,), daemon=True, name="whisper-load").start()


_PROMPT_SENTENCES = (
    {re.sub(r"[^\w\s]", "", part).strip().lower() for part in re.split(r"(?<=[.?!])\s+", PROMPT)}
    | {"digidaw buka", "digidaw putar"}
) - {""}

_REPEATED_THANKS = re.compile(r"(?:digidaw )?terima ?kasih(?: terima ?kasih)+")


def repeated_prompt(text: str) -> bool:
    """Whisper repeats the prompt's closing words on music. Keep single thanks and dictated text."""
    plain = re.sub(r"[^\w]+", " ", text.lower()).strip()
    return bool(_REPEATED_THANKS.fullmatch(plain))


def prompt_echo(text: str) -> bool:
    """What Whisper wrote is a sentence of its own prompt ("Digidaw, jam berapa sekarang?" out of a noise, 18 Nov while offline). It may still have
    been said ("Digidaw, buka Firefox" is one too): stt asks again without the prompt."""
    plain = re.sub(r"[^\w\s]", "", text or "").strip().lower()
    return plain in _PROMPT_SENTENCES


_hotwords_cache: dict = {"at": 0.0, "value": ""}


def _dynamic_hotwords() -> str:
    """Build a concise 60s-cached vocabulary hint from active apps, workspace sessions, and agenda items for offline Whisper."""
    now = time.time()
    if now - _hotwords_cache["at"] < 60.0:
        return _hotwords_cache["value"]
    terms: list[str] = ["Digidaw", "workspace", "agenda", "catatan", "ruang kerja"]
    try:
        import sys as _sys
        hb = _sys.modules.get("habits")
        if hb is not None:
            for app in hb.favourites("app", 5):
                if app and app not in terms:
                    terms.append(app)
        ws = _sys.modules.get("workspace_sessions")
        if ws is not None and hasattr(ws, "snapshot"):
            for item in ws.snapshot()[:5]:
                name = str(item.get("name") or "").strip()
                if name and not item.get("auto") and name not in terms:
                    terms.append(name)
        ag = _sys.modules.get("agenda")
        if ag is not None:
            for ev in list(getattr(ag, "_events", ()) or ())[:6]:
                title = str(ev.get("title") or "").strip()
                if title and len(title) <= 32 and title not in terms:
                    terms.append(title)
    except Exception:
        pass
    val = ", ".join(terms[:18])
    _hotwords_cache.update(at=now, value=val)
    return val


def transcribe(audio, size: str = GATE_MODEL) -> str:
    """audio: speech_recognition.AudioData (any rate) -> text."""
    raw = audio.get_raw_data(convert_rate=16000, convert_width=2)
    samples = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    if samples.size < 1600:
        return ""
    from digidaw import performance
    performance.used("Whisper")
    samples = _normalize_audio(samples)
    beam = 2 if size == OFFLINE_MODEL else 1
    hotwords = _dynamic_hotwords() if size == OFFLINE_MODEL else None
    def work(model):
        with _run_lock:     # one at a time: keeps CPU use modest and predictable
            kw = {"hotwords": hotwords} if hotwords else {}
            try:
                segments, _ = model.transcribe(samples, language="id", beam_size=beam, initial_prompt=PROMPT,
                                               vad_filter=False, condition_on_previous_text=False, without_timestamps=True, **kw)
            except TypeError:
                segments, _ = model.transcribe(samples, language="id", beam_size=beam, initial_prompt=PROMPT,
                                               vad_filter=False, condition_on_previous_text=False, without_timestamps=True)
            return " ".join(s.text for s in segments).strip()
    text = _with_model(size, work)
    # Whisper sometimes "hears" the prompt itself in near-silence
    return "" if text.lower().strip(" .") in ("digidaw", "") and samples.size < 8000 else text


NO_SPEECH_MOST = 0.6
_STOP_WORDS_LOCAL = {"stop", "setop", "cukup", "berhenti", "diam", "sudah", "udah", "hentikan", "digidaw",
                     "sudah cukup", "udah cukup", "oke cukup", "oke stop"}


def _transcribe_short(model, samples: np.ndarray) -> str:
    if samples.size < 1600:
        return ""
    with _run_lock:
        segments, _ = model.transcribe(samples, language="id", beam_size=1, vad_filter=False,
                                       condition_on_previous_text=False, without_timestamps=True)
        kept = []
        for s in segments:
            plain = re.sub(r"[^\w\s]", " ", s.text.lower()).strip()
            # 29.5 s zero-padding on a 0.4 s lone "stop"/"cukup" raises no_speech_prob into 0.6-0.82
            limit = 0.85 if plain in _STOP_WORDS_LOCAL else NO_SPEECH_MOST
            if s.no_speech_prob < limit:
                kept.append(s.text)
        return " ".join(kept).strip()


def speech_in(audio) -> str | None:
    """The words Whisper finds in a short sound, "" when nobody is speaking in it, None when it can't tell (no model). Without the prompt: with it, it
    "hears" the prompt in a cough or an echo ("Digidaw, Digidaw, Jujur, Digidaw…", 5 Nov). On made-up sounds 19 of 20 noises came back empty and 21 of 24
    words came back as something; which words is not to be trusted ("cukup" comes back as "terima kasih")."""
    if not available(GATE_MODEL):
        return None
    samples = np.frombuffer(audio.get_raw_data(convert_rate=16000, convert_width=2), np.int16).astype(np.float32) / 32768.0
    if samples.size < 1600:
        return ""
    text = _with_model(GATE_MODEL, lambda model: _transcribe_short(model, samples))
    if not text and samples.size >= 10400:
        # the first ~240 ms (3840 samples) preroll in barge-in clips was recorded before tts.pause() silenced the speaker
        text = _with_model(GATE_MODEL, lambda model: _transcribe_short(model, samples[3840:]))
    return text


def mentions_wake(text: str) -> bool:
    """Does the (locally transcribed) phrase look like it calls Digidaw? Deliberately lenient:
    a false yes only means this one phrase goes to Google."""
    if not text:
        return False
    import core
    if core.WAKE_RE.search(text) or FUZZY_WAKE.search(text):
        return True
    addressed, _, _ = core.detect_wake(text)
    return addressed or _name_like(text)


def _name_like(text: str) -> bool:
    """The first or last word or two sound like "Digidaw" ("gigi dau" 0.71, "tiki dao" 0.57 is not enough): a miss
    here means the user is simply not heard, so such a phrase goes to Google, which decides."""
    import difflib
    words = re.findall(r"[a-z]+", text.lower())
    keys = {"".join(words[:1]), "".join(words[:2]), "".join(words[-1:]), "".join(words[-2:])} if words else set()
    return any(len(k) >= 5 and difflib.SequenceMatcher(None, k, "digidaw").ratio() >= 0.62 for k in keys)


def internet_ok(timeout: float = 2.0) -> bool:
    for host in ("www.google.com", "1.1.1.1"):
        try:
            socket.create_connection((host, 443), timeout=timeout).close()
            return True
        except OSError:
            continue
    return False


def ensure_models(sizes=(GATE_MODEL, OFFLINE_MODEL), log=print) -> bool:
    """Download missing models (IPv4, one file at a time: this network resets parallel/IPv6 downloads)."""
    missing = [s for s in sizes if not (model_path(s) / "model.bin").exists()]
    if not missing:
        return True
    original = socket.getaddrinfo
    socket.getaddrinfo = lambda host, *a, **k: [r for r in original(host, *a, **k) if r[0] == socket.AF_INET] \
        or original(host, *a, **k)
    try:
        from huggingface_hub import snapshot_download
        for size in missing:
            for attempt in range(4):
                try:
                    log(f"[STT lokal] mengunduh model whisper-{size}…")
                    snapshot_download(f"Systran/faster-whisper-{size}", local_dir=str(model_path(size)), max_workers=1)
                    break
                except Exception as e:
                    log(f"[STT lokal] unduhan gagal ({type(e).__name__}), coba lagi…")
                    time.sleep(3)
    finally:
        socket.getaddrinfo = original
    return all((model_path(s) / "model.bin").exists() for s in sizes)
