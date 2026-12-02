"""
Whose voice a phrase is: the user's, or someone else's (people in the room, a video, a phone on speaker).

A small speaker network (3D-Speaker CAM++, 28 MB, about 50 ms for a phrase on two of the laptop's slow cores) turns a phrase into 192
numbers that say who spoke, not what. The user's voice is the average of phrases known to be theirs: the takes of "latih panggilan"
to begin with, and from then on every command that came with the name clearly said. How alike a new phrase is to that average is its score.

It decides nothing about a call that was sure (Google wrote the name): anyone who calls Digidaw by name is obeyed. It is asked where
Digidaw already doubts: a phrase after a call that wasn't sure, a phrase without the name while the conversation is open. There a voice
that clearly isn't the user's is not for Digidaw.

Until it has seen enough of the user's own commands it only watches and keeps score. The line it then draws lies under almost all of
the user's own scores (never above what would turn away more than a few in a hundred of them); what other voices score is counted
only to say how much it helps. Only numbers are kept (models/speaker/voice.npz), no sound.

Measured 15 Nov on the takes at this microphone: the user 0.47-0.71, five other voices (the fallback voice, four Edge voices) with the
room's noise under them at most 0.30. Two other networks tried the same way could not tell them apart (0.9 for everyone).
"""
import threading
import time
from pathlib import Path

import numpy as np

import config
import diag

MODEL = Path(config.BASE_DIR) / "models" / "speaker" / "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
STATE = Path(config.BASE_DIR) / "models" / "speaker" / "voice.npz"
TAKES = Path(config.BASE_DIR) / "models" / "wake" / "my_voice.npz"
RATE = 16000
MIN_SECONDS = 0.7            # shorter than this says too little about who spoke: no score
MAX_SECONDS = 8.0            # the beginning of a long phrase is enough
KEEP_MINE = 300              # the user's latest phrases make the voice (it follows a cold, another microphone)
KEEP_OTHERS = 300
MIN_MINE_SEEN = 40           # commands of the user's it must have scored before it draws the line...
MIN_OTHERS_SEEN = 40         # ...and other voices, to know that the line does anything
TURNED_AWAY = 0.03           # the line lies where this share of the user's own commands would have been turned away
MARGIN = 0.03                # ...and a little under that
LOWEST_LINE = 0.20           # under this a score says nothing: no line is drawn
MUST_HELP = 0.5              # at least this share of the other voices must fall under the line, or it stays off
SAVE_EVERY = 10

_lock = threading.Lock()
_session = None
_failed = False
_state = {"mine": np.zeros((0, 192), np.float32), "others": np.zeros((0, 192), np.float32),
          "mine_scores": [], "other_scores": [], "line": 0.0, "loaded": False, "unsaved": 0}


def available() -> bool:
    return config.VOICEPRINT and MODEL.exists() and not _failed


def _network():
    global _session, _failed
    if _session is None and not _failed:
        with _lock:
            if _session is None and not _failed:
                try:
                    import onnxruntime as ort
                    options = ort.SessionOptions()
                    options.intra_op_num_threads = 2          # (a phrase every few seconds: no need for all the cores, and their heat)
                    options.inter_op_num_threads = 1
                    _session = ort.InferenceSession(str(MODEL), options, providers=["CPUExecutionProvider"])
                except Exception as e:
                    _failed = True
                    diag.warn_once("voiceprint.load", "pengenal suara tidak bisa dimuat", e)
    return _session


def embed(pcm: bytes) -> np.ndarray | None:
    """The voice of 16 kHz, 16-bit mono sound as a vector of length one; None when it is too short or the network is away."""
    if not available() or len(pcm) < int(MIN_SECONDS * RATE) * 2:
        return None
    network = _network()
    if network is None:
        return None
    try:
        import kaldi_native_fbank as knf
        samples = np.frombuffer(pcm[:int(MAX_SECONDS * RATE) * 2], dtype=np.int16).astype(np.float32) / 32768
        options = knf.FbankOptions()
        options.frame_opts.dither = 0
        options.frame_opts.samp_freq = RATE
        options.frame_opts.snip_edges = False
        options.mel_opts.num_bins = 80
        options.mel_opts.low_freq = 20
        options.mel_opts.high_freq = -400
        fbank = knf.OnlineFbank(options)
        fbank.accept_waveform(RATE, samples.tolist())
        fbank.input_finished()
        features = np.stack([fbank.get_frame(i) for i in range(fbank.num_frames_ready)]).astype(np.float32)
        features -= features.mean(axis=0, keepdims=True)
        vector = network.run(None, {"x": features[None]})[0][0].astype(np.float32)
        length = float(np.linalg.norm(vector))
        return vector / length if length > 0 else None
    except Exception as e:
        diag.warn_once("voiceprint.embed", "suara satu frasa tidak bisa dikenali", e)
        return None


def _load():
    """The saved voice; on the first run the takes of "latih panggilan" (the user saying the name and four sentences)."""
    if _state["loaded"]:
        return
    with _lock:
        if _state["loaded"]:
            return
        _state["loaded"] = True
        try:
            if STATE.exists():
                saved = np.load(STATE)
                _state.update(mine=saved["mine"].astype(np.float32), others=saved["others"].astype(np.float32),
                              mine_scores=[float(s) for s in saved["mine_scores"]], other_scores=[float(s) for s in saved["other_scores"]],
                              line=float(saved["line"]))
                loaded_existing = True
            else:
                loaded_existing = False
        except Exception as e:
            loaded_existing = False
            diag.warn_once("voiceprint.state", "sidik suara tersimpan tidak terbaca, dibuat ulang dari latihan panggilan", e)
    if loaded_existing:
        _draw_line()
        return
    if TAKES.exists():
        try:
            takes = np.load(TAKES)
            vectors = [v for v in (embed(takes[name].tobytes()) for name in takes.files if name != "room") if v is not None]
            if vectors:
                with _lock:
                    _state["mine"] = np.stack(vectors)
                _save()
                print(f"[suara] sidik suara dibuat dari {len(vectors)} rekaman latihan panggilan")
        except Exception as e:
            diag.warn_once("voiceprint.takes", "rekaman latihan panggilan tidak bisa dipakai untuk sidik suara", e)


def _save():
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        temporary = STATE.with_name(STATE.name + ".tmp.npz")
        with _lock:
            np.savez(temporary, mine=_state["mine"], others=_state["others"], mine_scores=np.array(_state["mine_scores"], np.float32),
                     other_scores=np.array(_state["other_scores"], np.float32), line=np.float32(_state["line"]))
            _state["unsaved"] = 0
        temporary.chmod(0o600)
        temporary.replace(STATE)
    except Exception as e:
        diag.warn_once("voiceprint.save", "sidik suara tidak bisa disimpan", e)


def score(vector: np.ndarray | None) -> float | None:
    """How much this voice is like the user's (about 0.5-0.7 for the user here, 0.3 and less for others); None = unknown."""
    if vector is None:
        return None
    _load()
    with _lock:
        mine = _state["mine"]
        if not len(mine):
            return None
        centre = mine.mean(axis=0)
    length = float(np.linalg.norm(centre))
    return float(vector @ centre / length) if length > 0 else None


def score_sound(pcm: bytes) -> tuple[float | None, np.ndarray | None]:
    vector = embed(pcm)
    return score(vector), vector


def learn(vector: np.ndarray | None, mine: bool, scored: float | None = None):
    """A phrase known to be the user's (a command that came with the name clearly said), or known not to be (what the laptop's own
    speakers played). `scored`: what it scored before it was known, which is what the line is drawn from."""
    if vector is None or not available():
        return
    _load()
    with _lock:
        key, scores, keep = ("mine", "mine_scores", KEEP_MINE) if mine else ("others", "other_scores", KEEP_OTHERS)
        # Never pull the user's voice centroid toward a grossly alien / clipped sample (< LOWEST_LINE) once established.
        poison = mine and len(_state["mine"]) >= 5 and scored is not None and float(scored) < LOWEST_LINE
        if not poison:
            _state[key] = np.vstack([_state[key], vector[None]])[-keep:]
        if scored is not None:
            _state[scores] = (_state[scores] + [float(scored)])[-keep:]
        _state["unsaved"] += 1
        due = _state["unsaved"] >= SAVE_EVERY
    if due:
        _draw_line()
        _save()


def _draw_line():
    """Where the user's voice ends, from what was scored so far; 0 = not known yet, nothing is turned away."""
    with _lock:
        mine, others, before = sorted(_state["mine_scores"]), sorted(_state["other_scores"]), _state["line"]
        line = 0.0
        helped = 0.0
        if len(mine) >= MIN_MINE_SEEN and len(others) >= MIN_OTHERS_SEEN:
            # A handful of distant/noisy/other-speaker phrases on sure calls (<= 15% of mine_scores) can sit far below
            # the user's real voice and collapse the 3rd percentile to < LOWEST_LINE, switching voiceprint off completely.
            # Trim only isolated low outliers (below Q1 - 1.5 * IQR); if > 15% fell there, the voice/mic genuinely shifted.
            q1, q3 = mine[len(mine) // 4], mine[(3 * len(mine)) // 4]
            fence = max(LOWEST_LINE, q1 - 1.5 * (q3 - q1))
            clean = [s for s in mine if s >= fence]
            if len(clean) < len(mine) and len(clean) >= max(MIN_MINE_SEEN, int(len(mine) * 0.85)):
                candidate = min(clean[0], clean[int(len(clean) * TURNED_AWAY)]) - MARGIN
            else:
                candidate = mine[int(len(mine) * TURNED_AWAY)] - MARGIN
            helped = sum(s < candidate for s in others) / len(others)
            if candidate >= LOWEST_LINE and helped >= MUST_HELP:
                line = round(candidate, 3)
        _state["line"] = line
    if bool(line) != bool(before) or abs(line - before) >= 0.03:
        if line:
            print(f"[suara] sidik suara aktif: batas {line:.2f} (dari {len(mine)} perintah Tuan; {helped:.0%} dari {len(others)} suara lain di bawahnya)")
        else:
            print("[suara] sidik suara kembali hanya mengamati: suara Tuan dan suara lain belum cukup terpisah")


def line() -> float:
    """The score under which a voice isn't the user's; 0 while that isn't known."""
    _load()
    return _state["line"] if available() else 0.0


def not_mine(scored: float | None) -> bool:
    """Clearly someone else's voice. False while unknown: a missing answer turns nobody away."""
    if scored is None:
        return False
    limit = line()
    return bool(limit) and scored < limit


def status() -> dict:
    """For the quality report: how far along it is and what it would do."""
    _load()
    with _lock:
        mine, others, limit = list(_state["mine_scores"]), list(_state["other_scores"]), _state["line"]
    if not available():
        return {"state": "mati"}
    told = {"state": "aktif" if limit else "mengamati", "line": limit, "mine_seen": len(mine), "others_seen": len(others),
            "mine_needed": MIN_MINE_SEEN, "others_needed": MIN_OTHERS_SEEN}
    if mine:
        ordered = sorted(mine)
        told.update(mine_median=round(ordered[len(ordered) // 2], 2), mine_low=round(ordered[int(len(ordered) * TURNED_AWAY)], 2))
    if others:
        ordered = sorted(others)
        told.update(others_median=round(ordered[len(ordered) // 2], 2), others_high=round(ordered[int(len(ordered) * 0.9)], 2))
        if limit:
            told["others_turned_away"] = round(sum(s < limit for s in others) / len(others), 2)
    return told


def forget() -> bool:
    """Throw away everything learned about voices ('hapus latihan panggilan'); True when there was something."""
    with _lock:
        had = STATE.exists() or bool(len(_state["mine"]))
        _state.update(mine=np.zeros((0, 192), np.float32), others=np.zeros((0, 192), np.float32), mine_scores=[], other_scores=[],
                      line=0.0, loaded=True, unsaved=0)
        STATE.unlink(missing_ok=True)
    return had


def flush():
    """Write what was learned (at shutdown)."""
    if _state["loaded"] and _state["unsaved"]:
        _draw_line()
        _save()


def start():
    """Load the network and the voice in the background, so that the first phrase doesn't wait for them."""
    if available():
        threading.Thread(target=lambda: (_network(), _load()), daemon=True, name="voiceprint-load").start()
