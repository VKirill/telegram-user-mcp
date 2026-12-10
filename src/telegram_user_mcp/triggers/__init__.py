"""Triggers feature module public API."""
from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "RulesDocument": (".models", "RulesDocument"),
    "ScheduledRule": (".models", "ScheduledRule"),
    "TriggerEvent": (".models", "TriggerEvent"),
    "TriggerRule": (".models", "TriggerRule"),
    "WebhookTarget": (".models", "WebhookTarget"),
    "load_rules": (".services", "load_rules"),
    "load_rules_document": (".services", "load_rules_document"),
    "matching": (".services", "matching"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = _EXPORTS[name]
    module = importlib.import_module(module_name, __name__)
    return getattr(module, attr_name)
