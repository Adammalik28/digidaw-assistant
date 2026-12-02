"""Cognition, routing, memory & persona domain facade."""

import importlib
from typing import Any

MODULES = (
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
)


def __getattr__(name: str) -> Any:
    if name in MODULES:
        return importlib.import_module(name)
    raise AttributeError(name)
