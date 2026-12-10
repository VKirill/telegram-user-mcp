"""Account domain models, validators, and exceptions."""
from __future__ import annotations

import re
from collections.abc import Mapping

from telegram_user_mcp.infrastructure.errors import UserError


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
