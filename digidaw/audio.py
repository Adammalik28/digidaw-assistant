"""Audio & speech I/O domain facade (STT, Whisper, Edge/Piper TTS, PBFDAF AEC, voiceprint)."""

import importlib
from typing import Any

MODULES = ("stt", "local_stt", "tts", "aec", "voiceprint", "name_spotter")


def __getattr__(name: str) -> Any:
    if name in MODULES:
        return importlib.import_module(name)
    raise AttributeError(name)
