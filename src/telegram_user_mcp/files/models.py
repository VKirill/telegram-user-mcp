"""Pure file domain models, constants, and validation helpers (no Telethon or I/O)."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from telegram_user_mcp.infrastructure.errors import UserError

MAX_FILE_BYTES = 2000 * 1024 * 1024  # Telegram limit for non-Premium accounts
MAX_ALBUM = 10


def check_url(value: str) -> str:
    """Validate that a URL uses http or https and has a hostname."""
    u = urlparse(value)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise UserError("Only http(s) URLs can be fetched")
    return value


def safe_name(name: str | None, fallback: str) -> str:
    """Sanitize a filename into a safe bounded string, returning fallback if empty."""
    cleaned = re.sub(r"[^\w.\-]+", "_", name or "", flags=re.UNICODE).strip("._")[-120:]
    return cleaned or fallback


def validate_reply_to(reply_to: Any) -> int | None:
    """Validate that an optional reply_to message ID is a positive integer."""
    if reply_to is None:
        return None
    if isinstance(reply_to, bool) or not isinstance(reply_to, int) or reply_to <= 0:
        raise UserError("reply_to must be a positive message ID")
    return reply_to


def validate_send_media_flags(
    *,
    count: int,
    thumb: bool = False,
    voice: bool = False,
    video_note: bool = False,
    as_document: bool = False,
) -> None:
    """Validate mutually exclusive media flags and file count requirements."""
    if thumb and count != 1:
        raise UserError("--thumb works only with exactly one file")
    if video_note and voice:
        raise UserError("--video-note cannot be combined with --voice")
    if video_note and as_document:
        raise UserError("--video-note cannot be combined with --as-document")
    if voice and count != 1:
        raise UserError("--voice works only with exactly one audio file")
    if video_note and count != 1:
        raise UserError("--video-note works only with exactly one video file")
