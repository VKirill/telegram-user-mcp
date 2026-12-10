"""Pure data helpers and constants for chat export jobs."""
from __future__ import annotations

import argparse
import re
import secrets
import time
from typing import Any

EXPORT_FORMAT = "telegram-user-mcp/export-1"
MEDIA_KINDS = ("photo", "video", "gif", "video_note", "voice", "audio", "sticker", "document")
JOB_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")


def media_filter(value: str | None) -> set[str]:
    """Parse --media filter into a set of allowed media kinds."""
    normalized = (value or "all").strip().lower()
    if normalized == "all":
        return set(MEDIA_KINDS)
    if normalized == "none":
        return set()
    kinds = {k.strip() for k in normalized.split(",") if k.strip()}
    unknown = kinds - set(MEDIA_KINDS)
    if unknown:
        raise argparse.ArgumentTypeError(
            f"Unknown media kinds: {', '.join(sorted(unknown))}; use all, none or {', '.join(MEDIA_KINDS)}"
        )
    return kinds


def new_job_id(now: Any = None) -> str:
    """Generate a unique export job identifier."""
    if now is None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
    elif hasattr(now, "strftime"):
        stamp = now.strftime("%Y%m%d-%H%M%S")
    elif isinstance(now, (int, float)):
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    else:
        stamp = time.strftime("%Y%m%d-%H%M%S", now)
    return f"{stamp}-{secrets.token_hex(3)}"
