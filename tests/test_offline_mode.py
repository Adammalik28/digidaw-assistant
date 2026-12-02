"""Offline mode reliability, sensitivity, speed, and zero-network regression tests."""
from contextlib import contextmanager
import collections
from types import SimpleNamespace
import numpy as np

import brain
import local_stt
import name_spotter
import routes
import stt


@contextmanager
def replaced(owner, **values):
    missing = object()
    old = {k: getattr(owner, k, missing) for k in values}
    for k, v in values.items():
        setattr(owner, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is missing:
                delattr(owner, k)
            else:
                setattr(owner, k, v)


def test_offline_audio_normalization_and_typo_cleanup():
    # 1. Pure silence is NOT amplified (prevents Whisper hallucinations in quiet rooms)
    silence = np.full(16000, 0.0005, dtype=np.float32)
    out_sil = local_stt._normalize_audio(silence)
    assert float(np.max(np.abs(out_sil))) == float(np.max(np.abs(silence)))

    # 2. Quiet far-field speech IS boosted safely toward target RMS without clipping
    t = np.linspace(0, 1.0, 16000, dtype=np.float32)
    quiet_voice = (0.015 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    boosted = local_stt._normalize_audio(quiet_voice)
    assert float(np.sqrt(np.mean(boosted * boosted))) > 0.08
    assert float(np.max(np.abs(boosted))) <= 0.95

    # 3. Loud speech stays unchanged
    loud = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    out_loud = local_stt._normalize_audio(loud)
    assert np.allclose(out_loud, loud)

    # 4. Recurring offline Whisper-Indonesian typos from real logs are fixed cleanly
    cases = [
        ("Bukka terminal.", "buka terminal."),
        ("Tutu terminal.", "tutup terminal."),
        ("hidupkan nui fi", "hidupkan wifi"),
        ("Hitup kan wifi.", "hidupkan wifi."),
        ("Semukan wifi", "hidupkan wifi"),
        ("Kedukkan wifi", "hidupkan wifi"),
        ("nyala kan lampu", "nyalakan lampu"),
        ("mati kan kipaz", "matikan kipas"),
        ("cek batre", "cek baterai"),
        # Clean Indonesian must NOT be altered
        ("buka file manager", "buka file manager"),
        ("simpan ruang kerja ini sebagai skripsi", "simpan ruang kerja ini sebagai skripsi"),
    ]
    for raw, expected in cases:
        got = local_stt.clean_offline_text(raw)
        assert got.lower() == expected.lower(), f"{raw!r} -> {got!r} (expected {expected!r})"
    # Fixed texts route straight to Tier-1 fast routes in 0.0s!
    assert routes.match_route(local_stt.clean_offline_text("Bukka terminal").rstrip(".")) == ("open_application", {"name": "terminal"})
    assert routes.match_route(local_stt.clean_offline_text("Tutu terminal").rstrip(".")) == ("close_application", {"name": "terminal"})
    assert routes.match_route(local_stt.clean_offline_text("hidupkan nui fi")) == ("wifi_power", {"on": True})
    assert routes.match_route(local_stt.clean_offline_text("Hitup kan wifi").rstrip(".")) == ("wifi_power", {"on": True})
    assert routes.match_route(local_stt.clean_offline_text("Semukan wifi")) == ("wifi_power", {"on": True})


def test_offline_stt_gates_noise_and_fast_wakes():
    eng = object.__new__(stt.SpeechToText)
    eng.online = False
    eng.gated = 0
    eng.max_phrase_seconds = 0.0
    eng.hint_by_sound = False
    eng.offline_heard = collections.deque(maxlen=8)
    eng.needs_full_text = staticmethod(lambda: False)
    eng.media_playing = staticmethod(lambda: False)
    chimes = []
    eng.on_wake_hint = lambda w: chimes.append(w) or True
    eng._tail = lambda audio, dur: audio
    eng._speakers_loud = lambda own: False
    eng._not_the_users_voice = lambda s, e: False
    eng._confirmed_users_voice = lambda s, e: True

    transcribed = []

    def fake_transcribe(audio, size="tiny"):
        transcribed.append(size)
        return "halo semuanya lagi ngobrol" if size == "tiny" else "Bukka terminal"

    with replaced(local_stt, available=lambda sz="tiny": True, transcribe=fake_transcribe), \
         replaced(name_spotter.spotter, sure=lambda score: score >= 0.85):
        # 1. Random room chatter while offline: GPU tiny gate drops it -> CPU 'base' NEVER runs!
        res_noise = eng._recognize_smart(object(), duration=2.0, spot=0.1, own=0.0, started=1.0, ended=3.0)
        assert res_noise == "" and transcribed == ["tiny"] and eng.gated == 1, (res_noise, transcribed)

        # 2. Personal wake spotter confirms bare "Digidaw": instant chime & return WITHOUT running CPU 'base',
        #    and NOT placed in offline_heard (so it's a sure call, not dubious!)
        transcribed.clear()
        res_wake = eng._recognize_smart(object(), duration=0.9, spot=0.96, own=0.0, started=4.0, ended=4.9)
        assert res_wake.lower() == "digidaw", res_wake
        assert transcribed == [], f"Should not touch CPU Whisper for bare confirmed wake: {transcribed}"
        assert len(chimes) == 1
        assert res_wake not in eng.offline_heard, "Confirmed owner wake must not be downgraded to dubious"

        # 3. While actively listening (after chime), runs accurate OFFLINE_MODEL ('base') and fixes Whisper typos!
        eng.needs_full_text = staticmethod(lambda: True)
        res_cmd = eng._recognize_smart(object(), duration=1.5, spot=0.0, own=0.0, started=5.0, ended=6.5)
        assert res_cmd.lower() == "buka terminal" and transcribed == ["base"], (res_cmd, transcribed)


def test_offline_brain_skips_gemini_and_answers_locally():
    gemini_called = []
    local_called = []

    with replaced(stt.stt_engine, online=False), \
         replaced(brain,
                  ask_agent=lambda *a, **kw: gemini_called.append(a) or "should not happen",
                  ask_local=lambda text, offline=False, tools_only=False: local_called.append((text, offline)) or "Jawaban lokal Ollama."):
        # 1. Internet-only query gets instant crisp offline reply with zero Gemini call
        r_web = brain._think("harga saham BCA hari ini")
        assert r_web and "tidak ada koneksi internet" in r_web.lower(), r_web
        assert gemini_called == [], gemini_called

        # 2. General / local request goes straight to Ollama offline=True with zero Gemini call
        r_loc = brain._think("jelaskan secara singkat apa itu kernel linux")
        assert r_loc == "Jawaban lokal Ollama.", r_loc
        assert gemini_called == [], gemini_called
        assert local_called == [("jelaskan secara singkat apa itu kernel linux", True)], local_called


if __name__ == "__main__":
    for fn in (
        test_offline_audio_normalization_and_typo_cleanup,
        test_offline_stt_gates_noise_and_fast_wakes,
        test_offline_brain_skips_gemini_and_answers_locally,
    ):
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
