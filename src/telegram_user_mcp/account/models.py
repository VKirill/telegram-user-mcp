"""Account domain models, validators, and exceptions."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from telegram_user_mcp.infrastructure.errors import UserError

TOPICS_MAX_LIMIT = 100

_DIALOG_FILTER_KINDS: dict[str, str] = {
    "DialogFilter": "filter",
    "DialogFilterChatlist": "chatlist",
    "DialogFilterDefault": "default",
}


class CodeInvalid(Exception):
    """Raised when the login verification code is invalid."""


class CodeExpired(Exception):
    """Raised when the login verification code has expired."""


class PasswordNeeded(Exception):
    """Raised when two-step verification password is required."""


class PasswordInvalid(Exception):
    """Raised when the two-step verification password is invalid."""


def mask_phone(phone: str | None) -> str:
    """Mask a phone number for terminal display, keeping country digit and last two digits."""
    digits = re.sub(r"\D", "", phone or "")
    return "+" + digits[:1] + "*" * max(0, len(digits) - 3) + digits[-2:] if digits else "?"


def validate_api_credentials(credentials: Mapping[str, str | None]) -> tuple[int, str]:
    """Validate TG_API_ID and TG_API_HASH and return (int(api_id), api_hash)."""
    raw_id = credentials.get("TG_API_ID") or ""
    raw_hash = credentials.get("TG_API_HASH") or ""
    if not raw_id or not raw_hash:
        raise UserError(
            "Configure TG_API_ID and TG_API_HASH in private/credentials.env (see README: Login)"
        )
    if not str(raw_id).isdigit() or not re.fullmatch(r"[0-9a-fA-F]{32}", str(raw_hash)):
        raise UserError(
            "API ID must be numeric; API hash must contain exactly 32 hexadecimal characters"
        )
    return int(raw_id), str(raw_hash)


def extract_text(value: Any) -> str:
    """Extract plain text from a string or TextWithEntities-like object."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if hasattr(value, "text"):
        text = value.text
        return "" if text is None else str(text)
    return str(value)


def validate_topics_limit(limit: int) -> int:
    """Validate that a forum topics limit is an integer between 1 and TOPICS_MAX_LIMIT."""
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or limit < 1
        or limit > TOPICS_MAX_LIMIT
    ):
        raise UserError(f"Limit must be between 1 and {TOPICS_MAX_LIMIT}")
    return limit


def normalize_topic_query(query: str | None) -> str | None:
    """Normalize a forum topic search query, converting blank strings to None."""
    if query is None:
        return None
    stripped = str(query).strip()
    return stripped or None


def _peer_id_list(explicit: Sequence[int] | None, fallback: Any) -> list[int]:
    source = fallback if explicit is None else explicit
    if not source:
        return []
    return [int(x) for x in source]


def dialog_filter_record(
    dialog_filter: Any,
    *,
    include_peer_ids: Sequence[int] | None = None,
    exclude_peer_ids: Sequence[int] | None = None,
    pinned_peer_ids: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Normalize a DialogFilter, DialogFilterChatlist, or DialogFilterDefault into a plain dict."""
    type_name = type(dialog_filter).__name__
    kind = _DIALOG_FILTER_KINDS.get(type_name)
    if kind is None:
        kind = str(getattr(dialog_filter, "kind", None) or "filter")

    if kind == "default":
        flags: dict[str, Any] = {}
    elif kind == "chatlist":
        flags = {
            "has_my_invites": bool(getattr(dialog_filter, "has_my_invites", False)),
            "emoticon": getattr(dialog_filter, "emoticon", None),
            "color": getattr(dialog_filter, "color", None),
        }
    else:
        flags = {
            "contacts": bool(getattr(dialog_filter, "contacts", False)),
            "non_contacts": bool(getattr(dialog_filter, "non_contacts", False)),
            "groups": bool(getattr(dialog_filter, "groups", False)),
            "broadcasts": bool(getattr(dialog_filter, "broadcasts", False)),
            "bots": bool(getattr(dialog_filter, "bots", False)),
            "exclude_muted": bool(getattr(dialog_filter, "exclude_muted", False)),
            "exclude_read": bool(getattr(dialog_filter, "exclude_read", False)),
            "exclude_archived": bool(getattr(dialog_filter, "exclude_archived", False)),
            "emoticon": getattr(dialog_filter, "emoticon", None),
            "color": getattr(dialog_filter, "color", None),
        }

    raw_id = getattr(dialog_filter, "id", None)
    return {
        "id": int(raw_id) if raw_id is not None else None,
        "title": extract_text(getattr(dialog_filter, "title", "")),
        "kind": kind,
        "include_peer_ids": _peer_id_list(
            include_peer_ids, getattr(dialog_filter, "include_peer_ids", None)
        ),
        "exclude_peer_ids": _peer_id_list(
            exclude_peer_ids, getattr(dialog_filter, "exclude_peer_ids", None)
        ),
        "pinned_peer_ids": _peer_id_list(
            pinned_peer_ids, getattr(dialog_filter, "pinned_peer_ids", None)
        ),
        "flags": flags,
    }


def _format_iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return str(value)


def forum_topic_record(topic: Any) -> dict[str, Any] | None:
    """Serialize a forum topic object to a plain dict, skipping ForumTopicDeleted."""
    if type(topic).__name__ == "ForumTopicDeleted":
        return None
    raw_top = getattr(topic, "top_message", None)
    raw_unread = getattr(topic, "unread_count", 0)
    return {
        "id": int(getattr(topic, "id")),
        "title": extract_text(getattr(topic, "title", "")),
        "icon_emoji_id": getattr(topic, "icon_emoji_id", None),
        "closed": bool(getattr(topic, "closed", False)),
        "pinned": bool(getattr(topic, "pinned", False)),
        "unread_count": int(raw_unread) if raw_unread is not None else 0,
        "top_message": int(raw_top) if raw_top is not None else None,
        "date": _format_iso_date(getattr(topic, "date", None)),
    }


CHAT_TITLE_MAX_LEN = 128
CHAT_ABOUT_MAX_LEN = 255
_CHAT_KINDS = ("channel", "group")
_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")


def validate_chat_title(title: str) -> str:
    """Validate and strip a Telegram channel/group title."""
    cleaned = str(title or "").strip()
    if not cleaned:
        raise UserError("Chat title must not be empty")
    if len(cleaned) > CHAT_TITLE_MAX_LEN:
        raise UserError(f"Chat title must be at most {CHAT_TITLE_MAX_LEN} characters")
    return cleaned


def validate_chat_kind(kind: str) -> str:
    """Validate chat creation kind: 'channel' or 'group'."""
    cleaned = str(kind or "").strip().lower()
    if cleaned not in _CHAT_KINDS:
        raise UserError("Chat kind must be 'channel' or 'group'")
    return cleaned


def normalize_chat_about(about: str | None) -> str:
    """Validate and normalize an optional channel/group description."""
    cleaned = str(about or "").strip()
    if len(cleaned) > CHAT_ABOUT_MAX_LEN:
        raise UserError(f"Chat description must be at most {CHAT_ABOUT_MAX_LEN} characters")
    return cleaned


def normalize_chat_username(username: str | None) -> str | None:
    """Normalize an optional public @username (5-32 alphanumeric/underscore chars starting with a letter)."""
    if username is None:
        return None
    cleaned = str(username).strip().lstrip("@")
    if not cleaned:
        return None
    if not _USERNAME_RE.fullmatch(cleaned):
        raise UserError(
            "Public username must be 5-32 characters (letters, digits, underscores) starting with a letter"
        )
    return cleaned
