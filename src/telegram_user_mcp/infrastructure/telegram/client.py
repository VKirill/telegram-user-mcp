"""Telegram client factory, session locking, and in-memory session loading."""
from __future__ import annotations

import fcntl
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from telethon import TelegramClient
from telethon.crypto import AuthKey
from telethon.sessions import MemorySession

from telegram_user_mcp.infrastructure.config import ClientPaths
from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import get_logger

SEND_REQUESTS = ("SendMessageRequest", "SendMediaRequest", "SendMultiMediaRequest")
DEVICE_MODEL = os.environ.get("TG_DEVICE_MODEL", "telegram-user-mcp")

_logger = get_logger(__name__)


class Client(TelegramClient):
    """TelegramClient that can add fields to outgoing send requests.

    Telethon 1.46 send_file() drops noforwards and schedule_repeat_period, so they are
    set on the raw request right before it is serialized.
    """

    send_overrides: dict[str, Any] | None = None

    async def __call__(self, request, ordered=False, flood_sleep_threshold=None):
        if self.send_overrides and type(request).__name__ in SEND_REQUESTS:
            for key, value in self.send_overrides.items():
                if hasattr(request, key):
                    setattr(request, key, value)
        return await super().__call__(request, ordered, flood_sleep_threshold)


def ensure_private_dir(paths: ClientPaths) -> Path:
    """Create the private directory if needed and enforce 0o700 permissions."""
    paths.private_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    paths.private_dir.chmod(0o700)
    return paths.private_dir


@contextmanager
def session_lock(paths: ClientPaths) -> Iterator[None]:
    """Acquire an exclusive non-blocking lock on client.lock with retries up to lock_wait."""
    ensure_private_dir(paths)
    lock_path = paths.private_dir / "client.lock"
    start = time.monotonic()
    deadline = start + paths.lock_wait
    with lock_path.open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    _logger.warning("session lock timeout after %ss", paths.lock_wait)
                    raise UserError(
                        f"Another Telegram command is still running after {paths.lock_wait} s; try again later"
                    )
                time.sleep(0.3)
        _logger.debug("session lock acquired after %.1fs", time.monotonic() - start)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def memory_session(private: str | Path) -> MemorySession:
    """Copy the auth key into memory, waiting for a running command to finish writing it."""
    private_dir = Path(private)
    session_file = private_dir / "account.session"
    if not session_file.exists():
        raise UserError("Account is not authorized; complete login first")
    with (private_dir / "client.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            db = sqlite3.connect(f"file:{session_file}?mode=ro", uri=True)
            try:
                dc, addr, port, key = db.execute(
                    "select dc_id, server_address, port, auth_key from sessions"
                ).fetchone()
            finally:
                db.close()
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    session = MemorySession()
    session.set_dc(dc, addr, port)
    session.auth_key = AuthKey(key)
    _logger.debug("memory session created")
    return session


def create_client(
    paths: ClientPaths,
    api_id: int,
    api_hash: str,
    *,
    session: Any = None,
    receive_updates: bool = False,
    **overrides: Any,
) -> Client:
    """Create a configured Telegram Client instance."""
    resolved_session = str(paths.private_dir / "account") if session is None else session
    kwargs: dict[str, Any] = {
        "device_model": paths.device_model,
        "app_version": "1.0",
        "receive_updates": receive_updates,
        "flood_sleep_threshold": 0,
        "request_retries": 2,
        "connection_retries": 2,
    }
    kwargs.update(overrides)
    return Client(resolved_session, api_id, api_hash, **kwargs)
