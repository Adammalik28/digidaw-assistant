"""Is the last word of a command lost? Sentences in the local fallback voice (no recording of anyone), a quiet ending, room noise, then the
real segmenter and Google, with and without the silence stt.with_quiet_end adds. Not part of run_all: it needs the internet and sends about
40 short requests to Google.

    env -u DIGIDAW_NO_CONSOLE SDL_AUDIODRIVER=dummy PYTHONPATH=. ~/.local/share/digidaw/venv/bin/python tests/exp_last_word.py
"""
import sys, wave, audioop, random, array, math, time
from pathlib import Path
import speech_recognition as sr
import config, stt, tts
from speech_recognition.recognizers import google

import tempfile
out = Path(tempfile.mkdtemp(prefix="digidaw-exp-"))
def piper16k(text):
    p = out / "p.wav"
    tts.tts_engine._synth_piper(text, p)
    with wave.open(str(p)) as w:
        pcm, rate, ch = w.readframes(w.getnframes()), w.getframerate(), w.getnchannels()
    if ch == 2: pcm = audioop.tomono(pcm, 2, .5, .5)
    pcm, _ = audioop.ratecv(pcm, 2, 1, rate, 16000, None)
    return pcm

def shaped(pcm, level, tail_gain, tail_ms):
    """Voice at `level` rms; the last tail_ms fade to tail_gain (a sentence's last syllables are quieter)."""
    s = array.array("h", pcm)
    # trim piper's own silence
    thr = max(abs(x) for x in s) * 0.03
    a = next(i for i, x in enumerate(s) if abs(x) > thr); b = len(s) - next(i for i, x in enumerate(reversed(s)) if abs(x) > thr)
    s = s[a:b]
    g = level / max(1, audioop.rms(s.tobytes(), 2))
    n = len(s); tail = int(16 * tail_ms)
    o = array.array("h", [0]) * n
    for i, x in enumerate(s):
        k = 1.0 if i < n - tail else 1.0 - (1 - tail_gain) * (i - (n - tail)) / tail
        o[i] = max(-32768, min(32767, int(x * g * k)))
    return o.tobytes()

def with_room(voice, noise_rms, lead=3.0, trail=1.5):
    random.seed(1)
    n = int(16000 * lead) + len(voice) // 2 + int(16000 * trail)
    noise = array.array("h", (int(random.gauss(0, noise_rms)) for _ in range(n)))
    v = array.array("h", voice); off = int(16000 * lead)
    for i, x in enumerate(v):
        noise[off + i] = max(-32768, min(32767, noise[off + i] + x))
    return noise.tobytes(), off, off + len(v)

def segment(pcm, fast):
    seg = stt._VadSegmenter(16000, fast_end=lambda: fast)
    hp = stt._HighPass(config.STT_HIGHPASS_HZ, 16000) if config.STT_HIGHPASS_HZ else (lambda f: f)
    step = seg.frame_samples * 2; phrases = []
    for i in range(0, len(pcm) - step, step):
        a = seg.feed(hp(pcm[i:i + step]), i / 32000)
        if a: phrases.append((a, i // 2 + seg.frame_samples))      # sample index where it ended
    return phrases

def google_text(pcm):
    b = google.create_request_builder(endpoint=stt.GOOGLE_STT_URL, language="id-ID")
    a = sr.AudioData(pcm, 16000, 2)
    r = stt._post_to_google(b.build_url(), b.build_data(a), b.build_headers(a), 7)
    try:
        res = google.OutputParser(show_all=True, with_confidence=False).parse(r.text)
        return res["alternative"][0]["transcript"] if isinstance(res, dict) and res.get("alternative") else ""
    except Exception as e:
        return f"({type(e).__name__})"


if __name__ == "__main__":
    engine = stt.stt_engine
    engine.choose_guess = None
    better = same = other = 0
    for text in ["buka firefox", "naikkan volume ke delapan puluh", "ganti musik", "matikan lampu", "lampu mode santai", "kipas lima puluh",
                 "setel pengingat jam tujuh", "mode senyap", "jam berapa sekarang", "terima kasih"]:
        raw = piper16k(text)
        for label, tail, noise in (("jelas", 1.0, 550), ("ekor pelan, ramai", 0.12, 1200)):
            pcm, a, b = with_room(shaped(raw, 5000, tail, 450 if tail < 1 else 1), noise)
            phrases = segment(pcm, True)
            if not phrases:
                print(f"{text!r:36} {label:18} tidak ada frasa")
                continue
            audio = sr.AudioData(phrases[0][0], 16000, 2)
            kept = stt.GOOGLE_QUIET_END_MS
            stt.GOOGLE_QUIET_END_MS = 0
            before = engine._recognize(audio)
            stt.GOOGLE_QUIET_END_MS = kept
            after = engine._recognize(audio)
            better += len(after.split()) > len(before.split())
            same += before == after
            other += before != after and len(after.split()) <= len(before.split())
            print(f"{text!r:36} {label:18} tanpa hening={before!r:30} dengan hening={after!r}")
    print(f"lebih lengkap {better}, sama {same}, lain {other}")
