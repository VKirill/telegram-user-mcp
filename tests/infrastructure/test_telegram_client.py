"""Unit tests for infrastructure.telegram.client and rpc_errors."""
from __future__ import annotations

import asyncio
import fcntl
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telethon.errors import FloodWaitError, rpcbaseerrors
from telethon.sessions import MemorySession

from telegram_user_mcp.infrastructure.config import ClientPaths
from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.telegram.client import (
    Client,
    ensure_private_dir,
    memory_session,
    session_lock,
)
from telegram_user_mcp.infrastructure.telegram.rpc_errors import rpc_code


class SendMessageRequest:
    def __init__(self) -> None:
        self.noforwards = False


class GetHistoryRequest:
    def __init__(self) -> None:
        self.noforwards = False


class TestTelegramClient(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.paths = ClientPaths(
            root=self.root,
            private_dir=self.root / "private",
            outbox_dir=self.root / "outbox",
            stack_dir=self.root,
            device_model="telegram-user-mcp",
            lock_wait=0,
        )

    def test_ensure_private_dir_sets_0700(self) -> None:
        private = ensure_private_dir(self.paths)
        self.assertTrue(private.is_dir())
        self.assertEqual(private.stat().st_mode & 0o777, 0o700)

    def test_session_lock_timeout_when_held(self) -> None:
        ensure_private_dir(self.paths)
        lock_file = self.paths.private_dir / "client.lock"
        with lock_file.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with self.assertRaises(UserError) as ctx:
                    with session_lock(self.paths):
                        pass
                self.assertIn("Another Telegram command is still running", str(ctx.exception))
            finally:
                fcntl.flock(held, fcntl.LOCK_UN)

    def test_memory_session_missing_file_raises_user_error(self) -> None:
        ensure_private_dir(self.paths)
        with self.assertRaises(UserError) as ctx:
            memory_session(self.paths.private_dir)
        self.assertIn("Account is not authorized", str(ctx.exception))

    def test_client_send_overrides_applies_only_to_send_requests(self) -> None:
        client = Client(MemorySession(), 12345, "hash")
        client.send_overrides = {"noforwards": True}

        send_req = SendMessageRequest()
        other_req = GetHistoryRequest()

        with mock.patch("telethon.TelegramClient.__call__", new=mock.AsyncMock(return_value="ok")):
            asyncio.run(client(send_req))
            asyncio.run(client(other_req))

        self.assertTrue(send_req.noforwards)
        self.assertFalse(other_req.noforwards)

    def test_rpc_code_extracts_named_and_base_errors(self) -> None:
        flood = FloodWaitError(request=None, capture=30)
        self.assertEqual(rpc_code(flood), "FLOOD_WAIT")

        class CustomBaseError(rpcbaseerrors.RPCError):
            pass

        CustomBaseError.__module__ = rpcbaseerrors.__name__
        err = CustomBaseError(request=None, message="PREMIUM_ACCOUNT_REQUIRED")
        self.assertEqual(rpc_code(err), "PREMIUM_ACCOUNT_REQUIRED")


if __name__ == "__main__":
    unittest.main()
