"""Desktop, windowing, media & screen automation domain facade."""

import importlib
from typing import Any

MODULES = (
    "system_control",
    "pc_control",
    "window_manager",
    "linux_desktop",
    "screen_context",
    "screen_agent",
    "media",
    "everyday",
)


def __getattr__(name: str) -> Any:
    if name in MODULES:
        return importlib.import_module(name)
    raise AttributeError(name)
