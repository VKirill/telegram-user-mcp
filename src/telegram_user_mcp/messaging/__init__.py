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
    "parse_message_ids": (".models", "parse_message_ids"),
    "validate_message_ids": (".models", "validate_message_ids"),
    "validate_reaction": (".models", "validate_reaction"),
    "validate_poll": (".models", "validate_poll"),
    "resolve_poll_vote_options": (".models", "resolve_poll_vote_options"),
    "validate_draft": (".models", "validate_draft"),
    "validate_webapp_request": (".models", "validate_webapp_request"),
    "MessagesGateway": (".gateway", "MessagesGateway"),
    "message_record": (".gateway", "message_record"),
    "media_kind": (".gateway", "media_kind"),
    "has_attachment": (".gateway", "has_attachment"),
    "ReadService": (".services", "ReadService"),
    "ChatActionsService": (".services", "ChatActionsService"),
    "DraftsService": (".services", "DraftsService"),
    "ReactionsService": (".services", "ReactionsService"),
    "PollsService": (".services", "PollsService"),
    "WebAppService": (".services", "WebAppService"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = _EXPORTS[name]
    module = importlib.import_module(module_name, __name__)
    return getattr(module, attr_name)
