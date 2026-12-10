"""Telegram RPC error code extraction."""
from __future__ import annotations

import re


def rpc_code(exc: Exception) -> str:
    """Return Telegram's error code, e.g. PREMIUM_ACCOUNT_REQUIRED.

    Telethon keeps the real code in .message only for errors it has no class for;
    known errors get a class named after the code and a generic .message.
    """
    from telethon.errors import rpcbaseerrors

    if type(exc).__module__ == rpcbaseerrors.__name__:
        return str(getattr(exc, "message", "") or type(exc).__name__)
    name = type(exc).__name__
    name = name[:-5] if name.endswith("Error") else name
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).upper()


def flood_wait_seconds(exc: Exception) -> int | None:
    """Return FloodWaitError retry delay in seconds, or None for other errors."""
    from telethon import errors

    if isinstance(exc, errors.FloodWaitError):
        return int(exc.seconds)
    return None
