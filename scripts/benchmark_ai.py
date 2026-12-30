"""Compare complete short answers using fixed synthetic inputs only. No desktop or microphone access."""
import argparse
from contextlib import chdir
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CASES = [("Good morning", "selamat pagi"), ("Thank you", "terima kasih"), ("Good evening", "selamat malam")]
PHRASES = [
    "Di layar ada tombol untuk membuka pengaturan.",
    "Artinya, jalankan perintah status untuk melihat rinciannya.",
    "Jendela Firefox sudah dipindahkan ke ruang kerja kedua.",
]


def agent(name, prompt, folder):
    import oscompat
    import config
    agy = ["agy", "--disable-slash-commands", "--mode", "plan", "--print-timeout", "55s"]
    commands = {
        "hermes": ["hermes", "chat", "--oneshot", "-Q", "--ignore-rules", "--toolsets", "clarify",
                   "--max-turns", "1", "--run-budget", "25", "-q", prompt],
        "agy": [*agy, "-p", prompt],
        "agy-low": [*agy, "--effort", "low", "-p", prompt],
    }
    env = oscompat.user_env()
    for key in (*config.ENV_FILE_KEYS, "GOOGLE_API_KEY", "GEMINI_API_KEY", "DIGIDAW_RUNTIME_DIR", "PYTHONPATH"):
        env.pop(key, None)
    env["PWD"] = folder
    result = subprocess.run(commands[name], cwd=folder, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=32 if name == "hermes" else 65, check=True)
    return result.stdout


def query(name, prompt, folder):
    if name == "qwen":
        import local_llm
        return local_llm.generate("Jawab singkat.", prompt, max_tokens=64, temperature=0)
    if name == "gemini":
        import llm
        return llm.generate(prompt, system_instruction="Jawab singkat.", max_tokens=64, temperature=0, hedge_after=0)
    return agent(name, prompt, folder)


def synthesize(phrase, folder):
    import tts
    path = Path(folder) / "voice.wav"
    tts.tts_engine._synth_piper(phrase, path)
    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() > 0 and audio.getframerate() > 0


def measure(name, index, folder):
    source, expected = CASES[index]
    prompt = (f'Terjemahkan "{source}" ke bahasa Indonesia. Jawab hanya dengan terjemahannya '
              "tanpa penjelasan atau tanda kutip. Jangan gunakan alat apa pun.")
    start = time.perf_counter()
    try:
        if name == "piper":
            ok = synthesize(PHRASES[index], folder)
        else:
            if name == "qwen-ui":
                import local_llm
                answer = local_llm.translate_ui(source, timeout=5)
            else:
                answer = query(name, prompt, folder)
            ok = re.sub(r"[^a-z ]", "", answer.lower()).strip() == expected
        elapsed = time.perf_counter() - start
        print(f"{name:<8} {index+1}  {elapsed:.3f} s  {'OK' if ok else 'jawaban berbeda'}", flush=True)
        return elapsed, ok
    except Exception as exc:
        # The CLI or SDK may include credentials or private config in error messages.
        print(f"{name:<8} {index+1}  {time.perf_counter()-start:.3f} s  gagal ({type(exc).__name__})", flush=True)
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("providers", nargs="+", choices=["piper", "qwen", "qwen-ui", "gemini", "hermes", "agy", "agy-low"])
    args = parser.parse_args()
    os.environ["SDL_AUDIODRIVER"] = "dummy"
    import config
    import llm
    import local_llm
    with tempfile.TemporaryDirectory(prefix="digidaw-bench-") as folder, chdir(folder):
        if "piper" in args.providers:
            import tts
            config.TTS_ENGINE = "piper"
        scores = {key: [] for key in args.providers}
        for index in range(len(CASES)):
            for name, times in scores.items():
                if index and not times:
                    continue
                elapsed = measure(name, index, folder)
                if elapsed is not None:
                    times.append(elapsed)
        for name, times in scores.items():
            if not times:
                print(f"{name:<8} tidak ada respons, pengukuran dihentikan")
                continue
            median = f"{statistics.median(t for t, _ in times):.3f} s"
            print(f"{name:<8} {sum(ok for _, ok in times)}/{len(times)} cocok, {len(times)} respons, median {median}")
        if "gemini" in scores:
            print("Model Gemini", llm.health().get("model", ""))
        if "qwen" in scores or "qwen-ui" in scores:
            print("Model Ollama", config.LOCAL_MODEL)


if __name__ == "__main__":
    main()
