"""Tests for export CLI command handler."""
from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from telegram_user_mcp.export.commands import run_export
from telegram_user_mcp.infrastructure.config import ClientPaths
from telegram_user_mcp.infrastructure.errors import UserError


class ExportCommandsTest(unittest.IsolatedAsyncioTestCase):
    async def test_run_export_unauthorized_emits_job_state_and_raises_user_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            private_dir = root / "private"
            private_dir.mkdir()
            job_dir = root / "job"
            paths = ClientPaths(
                root=root,
                private_dir=private_dir,
                outbox_dir=root / "outbox",
                stack_dir=root,
                device_model="Test",
                lock_wait=5,
            )
            args = argparse.Namespace(
                target="@chat",
                job_dir=str(job_dir),
                media=set(),
                max_file_mb=None,
                after=None,
                before=None,
                archive=False,
                keep_files=False,
                transcribe=False,
            )

            fake_client = AsyncMock()
            fake_client.connect = AsyncMock()
            fake_client.is_user_authorized = AsyncMock(return_value=False)
            fake_client.disconnect = AsyncMock()

            stdout = io.StringIO()
            with (
                patch("telegram_user_mcp.export.commands.account.api_credentials", return_value=(1, "hash")),
                patch("telegram_user_mcp.export.commands.memory_session", return_value=object()),
                patch("telegram_user_mcp.export.commands.create_client", return_value=fake_client),
                redirect_stdout(stdout),
            ):
                with self.assertRaises(UserError) as ctx:
                    await run_export(args, paths)

            self.assertEqual(str(ctx.exception), "Account is not authorized; complete login first")
            emitted = json.loads(stdout.getvalue().strip())
            self.assertEqual(emitted["status"], "failed")
            self.assertEqual(emitted["error"], "Account is not authorized; complete login first")
            self.assertIsNone(emitted["result"])
            self.assertIsNone(emitted["archive"])
            self.assertIsNone(emitted["files_dir"])
            fake_client.disconnect.assert_awaited_once()

    async def test_run_export_flood_wait_emits_full_job_state_and_raises_user_error(self) -> None:
        from telethon.errors import FloodWaitError

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            private_dir = root / "private"
            private_dir.mkdir()
            job_dir = root / "job"
            paths = ClientPaths(
                root=root,
                private_dir=private_dir,
                outbox_dir=root / "outbox",
                stack_dir=root,
                device_model="Test",
                lock_wait=5,
            )
            args = argparse.Namespace(
                target="@chat",
                job_dir=str(job_dir),
                media=set(),
                max_file_mb=None,
                after=None,
                before=None,
                archive=False,
                keep_files=False,
                transcribe=False,
            )

            fake_client = AsyncMock()
            fake_client.connect = AsyncMock()
            fake_client.is_user_authorized = AsyncMock(
                side_effect=FloodWaitError(request=None, capture=17)
            )
            fake_client.disconnect = AsyncMock()

            stdout = io.StringIO()
            with (
                patch("telegram_user_mcp.export.commands.account.api_credentials", return_value=(1, "hash")),
                patch("telegram_user_mcp.export.commands.memory_session", return_value=object()),
                patch("telegram_user_mcp.export.commands.create_client", return_value=fake_client),
                redirect_stdout(stdout),
            ):
                with self.assertRaises(UserError) as ctx:
                    await run_export(args, paths)

            self.assertEqual(str(ctx.exception), "FloodWaitError: retry after 17 s")
            emitted = json.loads(stdout.getvalue().strip())
            self.assertEqual(emitted["status"], "failed")
            self.assertEqual(emitted["error"], "FloodWaitError: retry after 17 s")
            self.assertIsNone(emitted["result"])
            self.assertIsNone(emitted["archive"])
            self.assertIsNone(emitted["files_dir"])
            fake_client.disconnect.assert_awaited_once()
