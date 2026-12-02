"""Integrations, smart home, agenda, alarms, watchers & coding-agent domain facade."""

import importlib
from typing import Any

MODULES = (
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
)


def __getattr__(name: str) -> Any:
    if name in MODULES:
        return importlib.import_module(name)
    raise AttributeError(name)
