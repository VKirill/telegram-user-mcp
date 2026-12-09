"""Pure file domain models, constants, and validation helpers (no Telethon or I/O)."""
from __future__ import annotations

import re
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
