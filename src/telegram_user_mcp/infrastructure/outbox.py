"""Outbox directory management, path confinement, and TTL purging."""
from __future__ import annotations

import os
import re
import tempfile
import time
from pathlib import Path
from typing import Callable, Mapping
from urllib.parse import unquote

from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import get_logger

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,149}")
CHUNK = 1 << 20
MAX_FILE_BYTES = 2000 * 1024 * 1024  # Telegram limit without Premium

_logger = get_logger(__name__)


def ttl_seconds(environ: Mapping[str, str] | None = None) -> float:
    """Return the outbox TTL in seconds from TG_OUTBOX_TTL_HOURS (default 72h)."""
    env = os.environ if environ is None else environ
    return float(env.get("TG_OUTBOX_TTL_HOURS", "72")) * 3600


def outbox_base(outbox: str | Path) -> Path:
    """Ensure the outbox directory exists with 0o700 permissions and return its resolved path."""
    path = Path(outbox)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path.resolve()


def outbox_path(outbox: str | Path, relative: str | None) -> Path | None:
    """Resolve a relative path inside the outbox, or return None on traversal/escape."""
    base = outbox_base(outbox)
    rel = unquote(relative or "").strip("/")
    if not rel or "\x00" in rel:
        return None
    path = (base / rel).resolve()
    if path == base or base not in path.parents:
        return None
    return path


def purge_outbox(
    outbox: str | Path,
    ttl_seconds_val: float,
    keep: Callable[[Path], bool] | None = None,
    now: float | None = None,
) -> int:
    """Delete expired files and emptied folders in the outbox; return removed count."""
    if ttl_seconds_val <= 0:
        return 0
    current = time.time() if now is None else now
    base = outbox_base(outbox)
    removed = 0
    for root, _dirs, files in os.walk(base, topdown=False):
        here = Path(root)
        if keep is not None and keep(here):
            continue
        for name in files:
            p = here / name
            if keep is not None and keep(p):
                continue
            try:
                if current - p.lstat().st_mtime > ttl_seconds_val:
                    p.unlink()
                    removed += 1
            except OSError:
                pass
        if here != base:
            try:
                if current - here.stat().st_mtime > ttl_seconds_val:
                    os.rmdir(here)
                    removed += 1
            except OSError:
                pass
    _logger.debug("outbox purge removed %d entries", removed)
    return removed


def download_dir(outbox: str | Path) -> Path:
    """Create and return a unique temporary directory inside outbox/downloads/."""
    downloads = outbox_base(outbox) / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="dl-", dir=downloads))


def outbox_file(outbox: str | Path, name: str) -> Path:
    """Validate and resolve a readable, non-empty file inside the outbox."""
    base = outbox_base(outbox)
    path = Path(name).expanduser()
    if not path.is_absolute():
        path = base / path
    path = path.resolve()
    if path == base or base not in path.parents:
        raise UserError(f"Files must be inside the outbox {base}")
    if not path.is_file():
        raise UserError(f"File not found in the outbox: {name}")
    size = path.stat().st_size
    if size == 0:
        raise UserError(f"File is empty: {path.name}")
    if size > MAX_FILE_BYTES:
        raise UserError(f"File exceeds the 2000 MiB Telegram limit: {path.name}")
    return path
