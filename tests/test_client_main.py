"""Tests for client_main composition root."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from telethon import errors

from telegram_user_mcp.client_main import build_parser, main
from telegram_user_mcp.infrastructure.errors import UserError


class ClientMainTests(unittest.TestCase):
    def test_rich_dry_run_skips_create_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stdout = io.StringIO()
            with (
                patch("sys.stdin", io.StringIO("# Hello")),
                patch("telegram_user_mcp.client_main.create_client") as mock_create,
                redirect_stdout(stdout),
            ):
                code = main(
                    ["rich-send", "@alice", "--markdown-stdin"],
                    launcher_dir=Path(tmp),
                )
            self.assertEqual(code, 0)
            mock_create.assert_not_called()
            payload = json.loads(stdout.getvalue())
            self.assertTrue(payload["dry_run"])
            self.assertEqual(payload["operation"], "rich-send")

    def test_after_not_before_before_exits_with_parser_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as ctx:
                main(
                    ["history", "@chan", "--after", "2026-02-01", "--before", "2026-02-01"],
                    launcher_dir=Path(tmp),
                )
            self.assertEqual(ctx.exception.code, 2)

    def test_flood_wait_returns_exit_code_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stdout = io.StringIO()
            exc = errors.FloodWaitError(request=None, capture=42)
            with (
                patch("telegram_user_mcp.client_main._execute", side_effect=exc),
                redirect_stdout(stdout),
            ):
                code = main(["scheduled", "@alice"], launcher_dir=Path(tmp))
            self.assertEqual(code, 2)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["error"], "FloodWaitError")
            self.assertEqual(payload["retry_after_seconds"], 42)

    def test_user_error_and_value_error_return_exit_code_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for exc, expected_detail in [
                (UserError("safe message"), "safe message"),
                (ValueError("secret_token"), "Invalid input, local file or network operation failed"),
            ]:
                stdout = io.StringIO()
                with (
                    patch("telegram_user_mcp.client_main._execute", side_effect=exc),
                    redirect_stdout(stdout),
                ):
                    code = main(["scheduled", "@alice"], launcher_dir=Path(tmp))
                self.assertEqual(code, 1)
                payload = json.loads(stdout.getvalue())
                self.assertEqual(payload["error"], type(exc).__name__)
                self.assertEqual(payload["detail"], expected_detail)

    def test_session_lock_timeout_returns_exit_code_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stdout = io.StringIO()
            with (
                patch(
                    "telegram_user_mcp.client_main.session_lock",
                    side_effect=UserError("Another Telegram command is still running"),
                ),
                redirect_stdout(stdout),
            ):
                code = main(["scheduled", "@alice"], launcher_dir=Path(tmp))
            self.assertEqual(code, 1)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["error"], "UserError")
            self.assertIn("still running", payload["detail"])

    def test_authorized_command_with_real_paths_under_session_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            private = root / "private"
            private.mkdir(parents=True)
            (private / "credentials.env").write_text(
                f'TG_API_ID=123\nTG_API_HASH={"a" * 32}\n'
            )
            stdout = io.StringIO()
            fake_client = MagicMock()
            fake_client.connect = AsyncMock()
            fake_client.is_user_authorized = AsyncMock(return_value=True)
            fake_client.disconnect = AsyncMock()

            async def _empty_dialogs(*_a, **_kw):
                if False:
                    yield None

            fake_client.iter_dialogs = _empty_dialogs
            with (
                patch(
                    "telegram_user_mcp.infrastructure.telegram.client.Client",
                    return_value=fake_client,
                ) as client_cls,
                redirect_stdout(stdout),
            ):
                code = main(["dialogs"], launcher_dir=root)
            self.assertEqual(code, 0)
            client_cls.assert_called_once()
            self.assertEqual(client_cls.call_args.args[0], str(private / "account"))
            fake_client.connect.assert_awaited_once()
            fake_client.disconnect.assert_awaited_once()

    def test_main_sets_private_umask_for_created_files(self) -> None:
        import os
        import stat

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prev_umask = os.umask(0o022)
            try:
                with redirect_stdout(io.StringIO()):
                    code = main(["status"], launcher_dir=root)
                self.assertEqual(code, 0)
                probe = root / "created.json"
                probe.write_text("{}", encoding="utf-8")
                self.assertEqual(stat.S_IMODE(probe.stat().st_mode), 0o600)
            finally:
                os.umask(prev_umask)

    def test_build_parser_registers_all_new_subcommands_and_flags(self) -> None:
        parser = build_parser()
        cases = [
            (["folders"], "folders"),
            (["topics", "@forum", "--query", "news", "--limit", "10"], "topics"),
            (["forward", "@src", "@dst", "--message-ids", "1,2", "--drop-author"], "forward"),
            (["delete", "@chat", "--message-ids", "3", "--no-revoke"], "delete"),
            (["pin", "@chat", "--message-id", "4", "--unpin"], "pin"),
            (["mark-read", "@chat", "--max-id", "5", "--clear-mentions"], "mark-read"),
            (["drafts"], "drafts"),
            (["draft-save", "@chat", "--text", "hi", "--reply-to", "6", "--no-webpage"], "draft-save"),
            (["react", "@chat", "--message-id", "7", "--emoji", "👍", "--big"], "react"),
            (["reactions", "@chat", "--message-id", "7", "--limit", "20"], "reactions"),
            (["poll-create", "@chat", "--question", "Q?", "--option", "A", "--option", "B"], "poll-create"),
            (["poll-vote", "@chat", "--message-id", "8", "--option-index", "0"], "poll-vote"),
            (["poll-results", "@chat", "--message-id", "8"], "poll-results"),
            (["open-webapp", "--mode", "simple", "--bot", "@bot", "--url", "https://example.com"], "open-webapp"),
            (["send", "me", "--file", "round.mp4", "--video-note", "--reply-to", "9"], "send"),
            (["export", "@chat", "--job-dir", "/tmp/job", "--webhook-url", "https://example.com/hook"], "export"),
        ]
        for argv, expected_cmd in cases:
            with self.subTest(cmd=expected_cmd):
                ns = parser.parse_args(argv)
                self.assertEqual(ns.command, expected_cmd)
                self.assertTrue(hasattr(ns, "command_spec"))

        send_ns = parser.parse_args(["send", "me", "--file", "round.mp4", "--video-note", "--reply-to", "9"])
        self.assertTrue(send_ns.video_note)
        self.assertEqual(send_ns.reply_to, 9)

        export_ns = parser.parse_args(["export", "@chat", "--job-dir", "/tmp/job", "--webhook-url", "https://example.com/hook"])
        self.assertEqual(export_ns.webhook_url, "https://example.com/hook")


if __name__ == "__main__":
    unittest.main()
