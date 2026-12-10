"""Tests for export CLI command handler."""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from telegram_user_mcp.export.commands import register, run_export
from telegram_user_mcp.infrastructure.config import ClientPaths
from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import configure_logging
from telegram_user_mcp.infrastructure.webhooks import verify_signature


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

    async def test_run_export_delivers_webhook_on_completion_and_records_metadata(self) -> None:
        for public_files_url in ("http://server:12020/files", None):
            with self.subTest(public_files_url=public_files_url):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    private_dir = root / "accounts" / "main" / "private"
                    private_dir.mkdir(parents=True)
                    outbox_dir = root / "outbox"
                    job_dir = outbox_dir / "exports" / "20261210-000000-abcdef"
                    job_dir.mkdir(parents=True)
                    history_file = private_dir / "webhook-deliveries.jsonl"

                    paths = ClientPaths(
                        root=root,
                        private_dir=private_dir,
                        outbox_dir=outbox_dir,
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
                        archive=True,
                        keep_files=False,
                        transcribe=False,
                        webhook_url="https://hooks.example.com/export?token=QUERY_SECRET",
                        public_files_url=public_files_url,
                    )

                    fake_client = AsyncMock()
                    fake_client.connect = AsyncMock()
                    fake_client.is_user_authorized = AsyncMock(return_value=True)
                    fake_client.disconnect = AsyncMock()

                    async def fake_service_run(self_service, _args):
                        (self_service.job.dir / "result.json").write_text("{}", encoding="utf-8")
                        (self_service.job.dir / "export.zip").write_bytes(b"zip")
                        self_service.job.save(
                            force=True,
                            status="done",
                            chat={"id": 42, "title": "Chat"},
                            messages=5,
                            files=2,
                            bytes=1024,
                            finished_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
                            result="result.json",
                            archive="export.zip",
                        )
                        return self_service.job.state

                    captured: dict[str, object] = {}

                    def fake_transport(url, body, headers, timeout):
                        captured["url"] = url
                        captured["body"] = body
                        captured["headers"] = dict(headers)
                        return 200, b"ok"

                    log_buf = io.StringIO()
                    configure_logging(
                        default_level="DEBUG",
                        stream=log_buf,
                        environ={"TG_LOG_LEVEL": "DEBUG"},
                    )
                    stdout = io.StringIO()
                    env_patch = {
                        "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com",
                        "TG_WEBHOOK_SECRET": "HMAC_SECRET_KEY",
                        "TG_WEBHOOK_HISTORY_FILE": str(history_file),
                        "TG_WEBHOOK_RETRIES": "1",
                    }
                    with (
                        patch.dict(os.environ, env_patch, clear=False),
                        patch("telegram_user_mcp.export.commands.account.api_credentials", return_value=(1, "hash")),
                        patch("telegram_user_mcp.export.commands.memory_session", return_value=object()),
                        patch("telegram_user_mcp.export.commands.create_client", return_value=fake_client),
                        patch("telegram_user_mcp.export.services.ExportService.run", new=fake_service_run),
                        patch("telegram_user_mcp.infrastructure.webhooks._default_transport", side_effect=fake_transport),
                        redirect_stdout(stdout),
                    ):
                        await run_export(args, paths)

                    headers = captured["headers"]
                    assert isinstance(headers, dict)
                    self.assertEqual(headers["X-Telegram-MCP-Event"], "export.done")
                    body = captured["body"]
                    assert isinstance(body, bytes)
                    self.assertTrue(verify_signature(body, "HMAC_SECRET_KEY", headers["X-Telegram-MCP-Signature-256"]))
                    payload = json.loads(body.decode("utf-8"))
                    self.assertEqual(payload["status"], "done")
                    self.assertEqual(payload["messages"], 5)
                    self.assertEqual(payload["files"], 2)
                    self.assertEqual(payload["bytes"], 1024)
                    if public_files_url:
                        self.assertEqual(
                            payload["archive_url"],
                            "http://server:12020/files/exports/20261210-000000-abcdef/export.zip",
                        )
                        self.assertEqual(
                            payload["result_url"],
                            "http://server:12020/files/exports/20261210-000000-abcdef/result.json",
                        )
                        self.assertNotIn("archive_path", payload)
                    else:
                        self.assertEqual(payload["archive_path"], str(job_dir / "export.zip"))
                        self.assertEqual(payload["result_path"], str(job_dir / "result.json"))
                        self.assertNotIn("archive_url", payload)

                    progress = json.loads((job_dir / "progress.json").read_text(encoding="utf-8"))
                    self.assertTrue(progress["webhook_delivery"]["ok"])
                    self.assertEqual(progress["webhook_delivery"]["event"], "export.done")
                    self.assertEqual(progress["webhook_delivery"]["target_path"], "/export")
                    self.assertNotIn("QUERY_SECRET", (job_dir / "progress.json").read_text(encoding="utf-8"))
                    self.assertNotIn("HMAC_SECRET_KEY", (job_dir / "progress.json").read_text(encoding="utf-8"))
                    self.assertTrue(history_file.exists())
                    logs = log_buf.getvalue()
                    self.assertIn("INFO telegram_user_mcp.export.services:", logs)
                    self.assertNotIn("QUERY_SECRET", logs)
                    self.assertNotIn("HMAC_SECRET_KEY", logs)

    async def test_run_export_delivers_webhook_on_failure_and_cancellation(self) -> None:
        for mode in ("failed", "cancelled"):
            with self.subTest(mode=mode):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    private_dir = root / "private"
                    private_dir.mkdir()
                    job_dir = root / "outbox" / "exports" / "20261210-000000-112233"
                    job_dir.mkdir(parents=True)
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
                        webhook_url="https://hooks.example.com/export",
                        public_files_url=None,
                    )

                    fake_client = AsyncMock()
                    fake_client.connect = AsyncMock()
                    fake_client.is_user_authorized = AsyncMock(return_value=(mode == "cancelled"))
                    fake_client.disconnect = AsyncMock()

                    async def fake_cancelled_run(self_service, _args):
                        self_service.job.save(
                            force=True,
                            status="cancelled",
                            messages=2,
                            finished_at=datetime.now(timezone.utc),
                        )
                        return self_service.job.state

                    events: list[str] = []

                    def fake_transport(url, body, headers, timeout):
                        events.append(headers["X-Telegram-MCP-Event"])
                        return 202, b""

                    stdout = io.StringIO()
                    env_patch = {"TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com", "TG_WEBHOOK_RETRIES": "1"}
                    with (
                        patch.dict(os.environ, env_patch, clear=False),
                        patch("telegram_user_mcp.export.commands.account.api_credentials", return_value=(1, "hash")),
                        patch("telegram_user_mcp.export.commands.memory_session", return_value=object()),
                        patch("telegram_user_mcp.export.commands.create_client", return_value=fake_client),
                        patch("telegram_user_mcp.export.services.ExportService.run", new=fake_cancelled_run),
                        patch("telegram_user_mcp.infrastructure.webhooks._default_transport", side_effect=fake_transport),
                        redirect_stdout(stdout),
                    ):
                        if mode == "failed":
                            with self.assertRaises(UserError):
                                await run_export(args, paths)
                        else:
                            await run_export(args, paths)

                    self.assertEqual(events, [f"export.{mode}"])
                    progress = json.loads((job_dir / "progress.json").read_text(encoding="utf-8"))
                    self.assertEqual(progress["webhook_delivery"]["event"], f"export.{mode}")
                    self.assertTrue(progress["webhook_delivery"]["ok"])

    async def test_run_export_does_not_fail_when_webhook_delivery_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            private_dir = root / "private"
            private_dir.mkdir()
            job_dir = root / "outbox" / "exports" / "20261210-000000-445566"
            job_dir.mkdir(parents=True)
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
                webhook_url="https://hooks.example.com/export",
                public_files_url=None,
            )

            fake_client = AsyncMock()
            fake_client.connect = AsyncMock()
            fake_client.is_user_authorized = AsyncMock(return_value=True)
            fake_client.disconnect = AsyncMock()

            async def fake_done_run(self_service, _args):
                self_service.job.save(force=True, status="done", finished_at=datetime.now(timezone.utc))
                return self_service.job.state

            log_buf = io.StringIO()
            configure_logging(default_level="WARNING", stream=log_buf, environ={"TG_LOG_LEVEL": "WARNING"})
            stdout = io.StringIO()
            with (
                patch.dict(os.environ, {"TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com", "TG_WEBHOOK_RETRIES": "1"}, clear=False),
                patch("telegram_user_mcp.export.commands.account.api_credentials", return_value=(1, "hash")),
                patch("telegram_user_mcp.export.commands.memory_session", return_value=object()),
                patch("telegram_user_mcp.export.commands.create_client", return_value=fake_client),
                patch("telegram_user_mcp.export.services.ExportService.run", new=fake_done_run),
                patch("telegram_user_mcp.infrastructure.webhooks._default_transport", side_effect=OSError("down")),
                redirect_stdout(stdout),
            ):
                await run_export(args, paths)

            emitted = json.loads(stdout.getvalue().strip())
            self.assertEqual(emitted["status"], "done")
            self.assertFalse(emitted["webhook_delivery"]["ok"])
            progress = json.loads((job_dir / "progress.json").read_text(encoding="utf-8"))
            self.assertEqual(progress["status"], "done")
            self.assertFalse(progress["webhook_delivery"]["ok"])
            self.assertIn("WARNING telegram_user_mcp.export.services:", log_buf.getvalue())

    def test_register_parses_webhook_and_public_files_url_flags(self) -> None:
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="command")
        register(sub)
        ns = parser.parse_args(
            [
                "export",
                "@chat",
                "--job-dir",
                "/tmp/job",
                "--webhook-url",
                "https://hooks.example.com/cb",
                "--public-files-url",
                "https://files.example.com/files",
            ]
        )
        self.assertEqual(ns.webhook_url, "https://hooks.example.com/cb")
        self.assertEqual(ns.public_files_url, "https://files.example.com/files")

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

    async def test_run_export_delivers_webhook_on_completion_and_records_metadata(self) -> None:
        for public_files_url in ("http://server:12020/files", None):
            with self.subTest(public_files_url=public_files_url):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    private_dir = root / "accounts" / "main" / "private"
                    private_dir.mkdir(parents=True)
                    outbox_dir = root / "outbox"
                    job_dir = outbox_dir / "exports" / "20261210-000000-abcdef"
                    job_dir.mkdir(parents=True)
                    history_file = private_dir / "webhook-deliveries.jsonl"

                    paths = ClientPaths(
                        root=root,
                        private_dir=private_dir,
                        outbox_dir=outbox_dir,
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
                        archive=True,
                        keep_files=False,
                        transcribe=False,
                        webhook_url="https://hooks.example.com/export?token=QUERY_SECRET",
                        public_files_url=public_files_url,
                    )

                    fake_client = AsyncMock()
                    fake_client.connect = AsyncMock()
                    fake_client.is_user_authorized = AsyncMock(return_value=True)
                    fake_client.disconnect = AsyncMock()

                    async def fake_service_run(self_service, _args):
                        (self_service.job.dir / "result.json").write_text("{}", encoding="utf-8")
                        (self_service.job.dir / "export.zip").write_bytes(b"zip")
                        self_service.job.save(
                            force=True,
                            status="done",
                            chat={"id": 42, "title": "Chat"},
                            messages=5,
                            files=2,
                            bytes=1024,
                            finished_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
                            result="result.json",
                            archive="export.zip",
                        )
                        return self_service.job.state

                    captured: dict[str, object] = {}

                    def fake_transport(url, body, headers, timeout):
                        captured["url"] = url
                        captured["body"] = body
                        captured["headers"] = dict(headers)
                        return 200, b"ok"

                    log_buf = io.StringIO()
                    configure_logging(
                        default_level="DEBUG",
                        stream=log_buf,
                        environ={"TG_LOG_LEVEL": "DEBUG"},
                    )
                    stdout = io.StringIO()
                    env_patch = {
                        "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com",
                        "TG_WEBHOOK_SECRET": "HMAC_SECRET_KEY",
                        "TG_WEBHOOK_HISTORY_FILE": str(history_file),
                        "TG_WEBHOOK_RETRIES": "1",
                    }
                    with (
                        patch.dict(os.environ, env_patch, clear=False),
                        patch("telegram_user_mcp.export.commands.account.api_credentials", return_value=(1, "hash")),
                        patch("telegram_user_mcp.export.commands.memory_session", return_value=object()),
                        patch("telegram_user_mcp.export.commands.create_client", return_value=fake_client),
                        patch("telegram_user_mcp.export.services.ExportService.run", new=fake_service_run),
                        patch("telegram_user_mcp.infrastructure.webhooks._default_transport", side_effect=fake_transport),
                        redirect_stdout(stdout),
                    ):
                        await run_export(args, paths)

                    headers = captured["headers"]
                    assert isinstance(headers, dict)
                    self.assertEqual(headers["X-Telegram-MCP-Event"], "export.done")
                    body = captured["body"]
                    assert isinstance(body, bytes)
                    self.assertTrue(verify_signature(body, "HMAC_SECRET_KEY", headers["X-Telegram-MCP-Signature-256"]))
                    payload = json.loads(body.decode("utf-8"))
                    self.assertEqual(payload["status"], "done")
                    self.assertEqual(payload["messages"], 5)
                    self.assertEqual(payload["files"], 2)
                    self.assertEqual(payload["bytes"], 1024)
                    if public_files_url:
                        self.assertEqual(
                            payload["archive_url"],
                            "http://server:12020/files/exports/20261210-000000-abcdef/export.zip",
                        )
                        self.assertEqual(
                            payload["result_url"],
                            "http://server:12020/files/exports/20261210-000000-abcdef/result.json",
                        )
                        self.assertNotIn("archive_path", payload)
                    else:
                        self.assertEqual(payload["archive_path"], str(job_dir / "export.zip"))
                        self.assertEqual(payload["result_path"], str(job_dir / "result.json"))
                        self.assertNotIn("archive_url", payload)

                    progress = json.loads((job_dir / "progress.json").read_text(encoding="utf-8"))
                    self.assertTrue(progress["webhook_delivery"]["ok"])
                    self.assertEqual(progress["webhook_delivery"]["event"], "export.done")
                    self.assertEqual(progress["webhook_delivery"]["target_path"], "/export")
                    self.assertNotIn("QUERY_SECRET", (job_dir / "progress.json").read_text(encoding="utf-8"))
                    self.assertNotIn("HMAC_SECRET_KEY", (job_dir / "progress.json").read_text(encoding="utf-8"))
                    self.assertTrue(history_file.exists())
                    logs = log_buf.getvalue()
                    self.assertIn("INFO telegram_user_mcp.export.services:", logs)
                    self.assertNotIn("QUERY_SECRET", logs)
                    self.assertNotIn("HMAC_SECRET_KEY", logs)

    async def test_run_export_delivers_webhook_on_failure_and_cancellation(self) -> None:
        for mode in ("failed", "cancelled"):
            with self.subTest(mode=mode):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    private_dir = root / "private"
                    private_dir.mkdir()
                    job_dir = root / "outbox" / "exports" / "20261210-000000-112233"
                    job_dir.mkdir(parents=True)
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
                        webhook_url="https://hooks.example.com/export",
                        public_files_url=None,
                    )

                    fake_client = AsyncMock()
                    fake_client.connect = AsyncMock()
                    fake_client.is_user_authorized = AsyncMock(return_value=(mode == "cancelled"))
                    fake_client.disconnect = AsyncMock()

                    async def fake_cancelled_run(self_service, _args):
                        self_service.job.save(
                            force=True,
                            status="cancelled",
                            messages=2,
                            finished_at=datetime.now(timezone.utc),
                        )
                        return self_service.job.state

                    events: list[str] = []

                    def fake_transport(url, body, headers, timeout):
                        events.append(headers["X-Telegram-MCP-Event"])
                        return 202, b""

                    stdout = io.StringIO()
                    env_patch = {"TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com", "TG_WEBHOOK_RETRIES": "1"}
                    with (
                        patch.dict(os.environ, env_patch, clear=False),
                        patch("telegram_user_mcp.export.commands.account.api_credentials", return_value=(1, "hash")),
                        patch("telegram_user_mcp.export.commands.memory_session", return_value=object()),
                        patch("telegram_user_mcp.export.commands.create_client", return_value=fake_client),
                        patch("telegram_user_mcp.export.services.ExportService.run", new=fake_cancelled_run),
                        patch("telegram_user_mcp.infrastructure.webhooks._default_transport", side_effect=fake_transport),
                        redirect_stdout(stdout),
                    ):
                        if mode == "failed":
                            with self.assertRaises(UserError):
                                await run_export(args, paths)
                        else:
                            await run_export(args, paths)

                    self.assertEqual(events, [f"export.{mode}"])
                    progress = json.loads((job_dir / "progress.json").read_text(encoding="utf-8"))
                    self.assertEqual(progress["webhook_delivery"]["event"], f"export.{mode}")
                    self.assertTrue(progress["webhook_delivery"]["ok"])

    async def test_run_export_does_not_fail_when_webhook_delivery_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            private_dir = root / "private"
            private_dir.mkdir()
            job_dir = root / "outbox" / "exports" / "20261210-000000-445566"
            job_dir.mkdir(parents=True)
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
                webhook_url="https://hooks.example.com/export",
                public_files_url=None,
            )

            fake_client = AsyncMock()
            fake_client.connect = AsyncMock()
            fake_client.is_user_authorized = AsyncMock(return_value=True)
            fake_client.disconnect = AsyncMock()

            async def fake_done_run(self_service, _args):
                self_service.job.save(force=True, status="done", finished_at=datetime.now(timezone.utc))
                return self_service.job.state

            log_buf = io.StringIO()
            configure_logging(default_level="WARNING", stream=log_buf, environ={"TG_LOG_LEVEL": "WARNING"})
            stdout = io.StringIO()
            with (
                patch.dict(os.environ, {"TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com", "TG_WEBHOOK_RETRIES": "1"}, clear=False),
                patch("telegram_user_mcp.export.commands.account.api_credentials", return_value=(1, "hash")),
                patch("telegram_user_mcp.export.commands.memory_session", return_value=object()),
                patch("telegram_user_mcp.export.commands.create_client", return_value=fake_client),
                patch("telegram_user_mcp.export.services.ExportService.run", new=fake_done_run),
                patch("telegram_user_mcp.infrastructure.webhooks._default_transport", side_effect=OSError("down")),
                redirect_stdout(stdout),
            ):
                await run_export(args, paths)

            emitted = json.loads(stdout.getvalue().strip())
            self.assertEqual(emitted["status"], "done")
            self.assertFalse(emitted["webhook_delivery"]["ok"])
            progress = json.loads((job_dir / "progress.json").read_text(encoding="utf-8"))
            self.assertEqual(progress["status"], "done")
            self.assertFalse(progress["webhook_delivery"]["ok"])
            self.assertIn("WARNING telegram_user_mcp.export.services:", log_buf.getvalue())

    def test_register_parses_webhook_and_public_files_url_flags(self) -> None:
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="command")
        register(sub)
        ns = parser.parse_args(
            [
                "export",
                "@chat",
                "--job-dir",
                "/tmp/job",
                "--webhook-url",
                "https://hooks.example.com/cb",
                "--public-files-url",
                "https://files.example.com/files",
            ]
        )
        self.assertEqual(ns.webhook_url, "https://hooks.example.com/cb")
        self.assertEqual(ns.public_files_url, "https://files.example.com/files")
