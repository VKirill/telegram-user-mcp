"""Messaging feature package with lazy public API."""
from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "parse_target": (".models", "parse_target"),
    "schedule_arg": (".models", "schedule_arg"),
    "schedule_label": (".models", "schedule_label"),
    "username_of": (".models", "username_of"),
    "message_text": (".models", "message_text"),
    "rich_text": (".models", "rich_text"),
    "REPEAT_PERIODS": (".models", "REPEAT_PERIODS"),
    "WHEN_ONLINE": (".models", "WHEN_ONLINE"),
    "MessagesGateway": (".gateway", "MessagesGateway"),
    "message_record": (".gateway", "message_record"),
    "media_kind": (".gateway", "media_kind"),
    "has_attachment": (".gateway", "has_attachment"),
    "ReadService": (".services", "ReadService"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = _EXPORTS[name]
    module = importlib.import_module(module_name, __name__)
    return getattr(module, attr_name)
