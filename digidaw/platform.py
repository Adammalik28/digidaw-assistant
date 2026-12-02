"""Platform infrastructure, storage, scheduler, servers & security domain facade."""

import importlib
from typing import Any

MODULES = (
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
)


def __getattr__(name: str) -> Any:
    if name in MODULES:
        return importlib.import_module(name)
    raise AttributeError(name)
