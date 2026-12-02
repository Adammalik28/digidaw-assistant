"""Structured domain architecture facade for Digidaw.

Organizes Digidaw's 70+ top-level modules into five cohesive bounded domains while keeping
100% compatibility with top-level imports (``import core``, ``import brain``, ``import tts``, etc.):

- ``digidaw.audio``        — STT, neural/local TTS, acoustic echo cancellation, wake-word & voiceprint
- ``digidaw.cognition``    — Intent router, hybrid local/cloud LLM orchestration, memory, persona
- ``digidaw.desktop``      — OS/Hyprland/Windows windowing, media, hardware & screen agents
- ``digidaw.integrations`` — Smart home, weather, agenda, alarms, watchers, coding agent monitor, health
- ``digidaw.platform``     — Config, transactional storage, central scheduler, HUD/mobile servers, security
"""

from __future__ import annotations

import importlib
from typing import Any

DOMAINS: dict[str, tuple[str, ...]] = {
    "audio": ("stt", "local_stt", "tts", "aec", "voiceprint", "name_spotter"),
    "cognition": (
        "brain",
        "intent_router",
        "routes",
        "local_llm",
        "local_router",
        "llm",
        "memory",
        "mind",
        "persona",
        "personal_rapport",
        "knowledge",
        "experience",
        "teaching",
    ),
    "desktop": (
        "system_control",
        "pc_control",
        "window_manager",
        "linux_desktop",
        "screen_context",
        "screen_agent",
        "media",
        "everyday",
    ),
    "integrations": (
        "smarthome",
        "home_auto",
        "weather",
        "morning_report",
        "agenda",
        "alarms",
        "watchers",
        "automations",
        "agent_monitor",
        "health_tracker",
        "sleep_assistant",
        "notifications",
    ),
    "platform": (
        "config",
        "storage",
        "scheduler",
        "events",
        "hud_server",
        "mobile_server",
        "security_scan",
        "monitor",
        "metrics",
        "safety",
    ),
}


def __getattr__(name: str) -> Any:
    if name in DOMAINS:
        return importlib.import_module(f"{__name__}.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
