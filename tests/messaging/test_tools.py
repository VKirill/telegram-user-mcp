"""Unit tests for messaging MCP tool declarations."""
# ported from tests/test_mcp.py
from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from telegram_user_mcp.infrastructure.client_process import ClientRunner, ToolContext
from telegram_user_mcp.infrastructure.config import ServerConfig, WebhookConfig
from telegram_user_mcp.infrastructure.logging import configure_logging
from telegram_user_mcp.infrastructure.webhooks import verify_signature
from telegram_user_mcp.messaging.tools import tools
from telegram_user_mcp.server_app import ServerApp


def _make_ctx(tmp: Path, webhook: WebhookConfig | None = None) -> ToolContext:
    cfg = ServerConfig(
        root=tmp,
        account="main",
        script=tmp / "client" / "tg.py",
        python=Path("python3"),
        private_dir=tmp / "accounts" / "main" / "private",
        timeout=60,
        outbox_dir=tmp / "outbox",
        host="127.0.0.1",
        port="12020",
        public_url="http://server:12020",
        files_url="http://server:12020/files",
        token_hint="token in .env",
        webhook=webhook or WebhookConfig(),
    )
    return ToolContext(config=cfg, runner=ClientRunner(cfg), local=False)


class MessagingToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ctx = _make_ctx(Path(self._tmp.name))
        self.by_name = {spec.name: spec for spec in tools(self.ctx)}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ported from tests/test_mcp.py::Tools.test_tool_names
    def test_tool_names(self) -> None:
        expected_order = [
            "telegram_post",
            "telegram_scheduled",
            "telegram_unschedule",
            "telegram_transcribe",
            "telegram_edit",
            "telegram_click",
            "telegram_rich_send",
            "telegram_rich_edit",
            "telegram_forward",
            "telegram_delete",
            "telegram_pin",
            "telegram_mark_read",
            "telegram_drafts",
            "telegram_draft_save",
            "telegram_react",
            "telegram_reactions",
            "telegram_poll_create",
            "telegram_poll_vote",
            "telegram_poll_results",
            "telegram_open_webapp",
        ]
        self.assertEqual([spec.name for spec in tools(self.ctx)], expected_order)

    # ported from tests/test_mcp.py::Tools.test_click_argv
    def test_click_argv(self) -> None:
        click = self.by_name["telegram_click"]
        assert click.argv is not None
        self.assertEqual(
            click.argv({"target": "@bot", "message_id": 9, "text": "➕ Канал"}),
            ["click", "@bot", "--message-id", "9", "--text", "➕ Канал"],
        )
        self.assertEqual(
            click.argv(
                {
                    "target": "@bot",
                    "message_id": 9,
                    "position": [1, 0],
                    "share": "@ch",
                    "wait": 3,
                    "execute": True,
                }
            ),
            ["click", "@bot", "--message-id", "9", "--position", "1,0", "--share", "@ch", "--wait", "3.0", "--execute"],
        )
        for bad in (
            {"target": "@bot", "message_id": 9},
            {"target": "@bot", "message_id": 9, "text": "a", "position": [0, 0]},
        ):
            with self.assertRaises(ValueError):
                click.argv(bad)

    # ported from tests/test_mcp.py::Tools.test_rich_tools_pass_body_on_stdin
    def test_rich_tools_pass_body_on_stdin(self) -> None:
        send = self.by_name["telegram_rich_send"]
        assert send.argv is not None and send.stdin is not None
        a = {"target": "me", "markdown": "# Hi\n\n| a | b |", "reply_to": 7, "silent": True, "execute": True}
        self.assertEqual(
            send.argv(a),
            ["rich-send", "me", "--markdown-stdin", "--reply-to", "7", "--silent", "--execute"],
        )
        self.assertEqual(send.stdin(a), "# Hi\n\n| a | b |")

        edit = self.by_name["telegram_rich_edit"]
        assert edit.argv is not None and edit.stdin is not None
        b = {"target": "@x", "html": "<h1>Hi</h1>", "message_id": 5}
        self.assertEqual(edit.argv(b), ["rich-edit", "@x", "--html-stdin", "--message-id", "5"])
        self.assertEqual(edit.stdin(b), "<h1>Hi</h1>")

        for bad in ({"target": "me"}, {"target": "me", "markdown": "a", "html": "b"}):
            with self.assertRaises(ValueError):
                send.argv(bad)

    # ported from tests/test_mcp.py::Tools.test_post_maps_to_send
    def test_post_maps_to_send(self) -> None:
        post = self.by_name["telegram_post"]
        assert post.argv is not None
        self.assertEqual(post.argv({"target": "me", "text": "hi"}), ["send", "me", "--text", "hi"])
        self.assertEqual(
            post.argv({"target": "me", "text": "hi", "reply_to": 42, "execute": True}),
            ["send", "me", "--text", "hi", "--reply-to", "42", "--execute"],
        )
        self.assertIn("reply_to", post.input_schema["properties"])

    # ported from tests/test_mcp.py::Tools.test_schedule_protect_options
    def test_schedule_protect_options(self) -> None:
        post = self.by_name["telegram_post"]
        assert post.argv is not None
        self.assertEqual(
            post.argv({"target": "me", "text": "t", "at": "+1d", "repeat": "weekly", "execute": True}),
            ["send", "me", "--text", "t", "--at", "+1d", "--repeat", "weekly", "--execute"],
        )

    # ported from tests/test_mcp.py::Tools.test_scheduled_tools
    def test_scheduled_tools(self) -> None:
        self.assertEqual(self.by_name["telegram_scheduled"].argv({"target": "me"}), ["scheduled", "me"])
        self.assertEqual(
            self.by_name["telegram_unschedule"].argv({"target": "me", "ids": [5, "6"], "send_now": True}),
            ["unschedule", "me", "--id", "5", "--id", "6", "--send-now"],
        )
        self.assertEqual(
            self.by_name["telegram_transcribe"].argv({"target": "@v", "message_id": 12}),
            ["transcribe", "@v", "--message-id", "12"],
        )

    def test_new_messaging_tools_argv(self) -> None:
        self.assertEqual(
            self.by_name["telegram_forward"].argv(
                {
                    "from_target": "@a",
                    "to_target": "@b",
                    "message_ids": [1, 2],
                    "silent": True,
                    "drop_author": True,
                    "drop_media_captions": True,
                    "noforwards": True,
                    "execute": True,
                }
            ),
            [
                "forward",
                "@a",
                "@b",
                "--message-ids",
                "1,2",
                "--silent",
                "--drop-author",
                "--drop-media-captions",
                "--noforwards",
                "--execute",
            ],
        )
        self.assertEqual(
            self.by_name["telegram_delete"].argv(
                {"target": "@a", "message_ids": [3, 4], "revoke": False}
            ),
            ["delete", "@a", "--message-ids", "3,4", "--no-revoke"],
        )
        self.assertEqual(
            self.by_name["telegram_pin"].argv(
                {"target": "@a", "message_id": 9, "unpin": True, "notify": True, "pm_oneside": True}
            ),
            ["pin", "@a", "--message-id", "9", "--unpin", "--notify", "--pm-oneside"],
        )
        self.assertEqual(
            self.by_name["telegram_mark_read"].argv(
                {"target": "@a", "max_id": 50, "clear_mentions": True, "clear_reactions": True}
            ),
            ["mark-read", "@a", "--max-id", "50", "--clear-mentions", "--clear-reactions"],
        )
        self.assertEqual(self.by_name["telegram_drafts"].argv({}), ["drafts"])
        self.assertEqual(
            self.by_name["telegram_draft_save"].argv(
                {"target": "@a", "text": "draft", "reply_to": 5, "no_webpage": True}
            ),
            ["draft-save", "@a", "--text", "draft", "--reply-to", "5", "--no-webpage"],
        )
        self.assertEqual(
            self.by_name["telegram_react"].argv(
                {"target": "@a", "message_id": 8, "emoji": "👍", "big": True}
            ),
            ["react", "@a", "--message-id", "8", "--emoji", "👍", "--big"],
        )
        self.assertEqual(
            self.by_name["telegram_reactions"].argv(
                {"target": "@a", "message_id": 8, "emoji": "👍", "limit": 10}
            ),
            ["reactions", "@a", "--message-id", "8", "--emoji", "👍", "--limit", "10"],
        )
        self.assertEqual(
            self.by_name["telegram_poll_create"].argv(
                {
                    "target": "@a",
                    "question": "Q?",
                    "options": ["A", "B"],
                    "quiz": True,
                    "correct_option": 0,
                    "public_voters": True,
                    "silent": True,
                }
            ),
            [
                "poll-create",
                "@a",
                "--question",
                "Q?",
                "--option",
                "A",
                "--option",
                "B",
                "--quiz",
                "--correct-option",
                "0",
                "--public-voters",
                "--silent",
            ],
        )
        self.assertEqual(
            self.by_name["telegram_poll_vote"].argv(
                {"target": "@a", "message_id": 8, "option_indices": [1]}
            ),
            ["poll-vote", "@a", "--message-id", "8", "--option-index", "1"],
        )
        with self.assertRaises(ValueError):
            self.by_name["telegram_poll_vote"].argv({"target": "@a", "message_id": 8})
        self.assertEqual(
            self.by_name["telegram_poll_results"].argv({"target": "@a", "message_id": 8}),
            ["poll-results", "@a", "--message-id", "8"],
        )
        self.assertEqual(
            self.by_name["telegram_open_webapp"].argv(
                {
                    "mode": "app",
                    "bot": "@bot",
                    "peer": "@chat",
                    "short_name": "mini",
                    "start_param": "p",
                    "platform": "macos",
                    "compact": True,
                    "execute": True,
                }
            ),
            [
                "open-webapp",
                "--mode",
                "app",
                "--bot",
                "@bot",
                "--peer",
                "@chat",
                "--short-name",
                "mini",
                "--start-param",
                "p",
                "--platform",
                "macos",
                "--compact",
                "--execute",
            ],
        )

    def test_transcribe_webhook_url_rejected_before_running_client(self) -> None:
        ctx = _make_ctx(Path(self._tmp.name), webhook=WebhookConfig(allow_hosts=("hooks.example.com",)))
        tx = {spec.name: spec for spec in tools(ctx)}["telegram_transcribe"]
        self.assertEqual(tx.input_schema["properties"]["webhook_url"]["type"], "string")

        log_buf = io.StringIO()
        configure_logging(default_level="INFO", stream=log_buf, environ={"TG_LOG_LEVEL": "INFO"})
        with patch.object(ctx.runner, "run") as run_mock:
            with self.assertRaises(ValueError):
                tx.handler(
                    {
                        "target": "@v",
                        "message_id": 12,
                        "webhook_url": "https://evil.example.com/tx?token=QUERY_SECRET_TX",
                    },
                    ctx,
                )
            run_mock.assert_not_called()

        app = ServerApp(ctx.config, runner=ctx.runner)
        with patch.object(ctx.runner, "run") as run_mock:
            res = app.call_tool(
                "telegram_transcribe",
                {
                    "target": "@v",
                    "message_id": 12,
                    "webhook_url": "https://evil.example.com/tx?token=QUERY_SECRET_TX",
                },
            )
            run_mock.assert_not_called()
        self.assertTrue(res is not None and res.startswith("Error:"))
        self.assertIn("WARNING telegram_user_mcp.messaging.tools:", log_buf.getvalue())
        self.assertNotIn("QUERY_SECRET_TX", log_buf.getvalue())

    def test_transcribe_webhook_delivers_without_leaking_body_or_secrets_in_logs(self) -> None:
        tmp = Path(self._tmp.name)
        history_file = tmp / "accounts" / "main" / "private" / "webhook-deliveries.jsonl"
        ctx = _make_ctx(
            tmp,
            webhook=WebhookConfig(
                allow_hosts=("hooks.example.com",),
                secret="HMAC_SECRET_TX",
                retries=1,
                history_file=history_file,
            ),
        )
        runner_stdout = json.dumps(
            {
                "message_id": 12,
                "text": "SECRET_TRANSCRIBED_VOICE_TEXT",
                "pending": False,
                "trial_remains": 2,
                "trial_resets_at": None,
            }
        )
        captured: dict[str, object] = {}

        def fake_transport(url, body, headers, timeout):
            captured["url"] = url
            captured["body"] = body
            captured["headers"] = dict(headers)
            return 200, b"ok"

        log_buf = io.StringIO()
        configure_logging(default_level="DEBUG", stream=log_buf, environ={"TG_LOG_LEVEL": "DEBUG"})
        app = ServerApp(ctx.config, runner=ctx.runner)
        with (
            patch.object(ctx.runner, "run", return_value=runner_stdout) as run_mock,
            patch("telegram_user_mcp.infrastructure.webhooks._default_transport", side_effect=fake_transport),
        ):
            out = app.call_tool(
                "telegram_transcribe",
                {
                    "target": "@v",
                    "message_id": 12,
                    "webhook_url": "https://hooks.example.com/tx?token=QUERY_SECRET_TX",
                },
            )
            run_mock.assert_called_once()

        assert out is not None
        parsed = json.loads(out)
        self.assertEqual(parsed["text"], "SECRET_TRANSCRIBED_VOICE_TEXT")
        self.assertTrue(parsed["webhook_delivery"]["ok"])
        self.assertEqual(parsed["webhook_delivery"]["event"], "transcribe.completed")
        self.assertNotIn("target_path", parsed["webhook_delivery"])

        headers = captured["headers"]
        assert isinstance(headers, dict)
        self.assertEqual(headers["X-Telegram-MCP-Event"], "transcribe.completed")
        body = captured["body"]
        assert isinstance(body, bytes)
        self.assertTrue(verify_signature(body, "HMAC_SECRET_TX", headers["X-Telegram-MCP-Signature-256"]))
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload["message_id"], 12)
        self.assertEqual(payload["text"], "SECRET_TRANSCRIBED_VOICE_TEXT")

        history_text = history_file.read_text(encoding="utf-8")
        logs = log_buf.getvalue()
        self.assertIn("INFO telegram_user_mcp.messaging.tools:", logs)
        for sensitive in ("QUERY_SECRET_TX", "HMAC_SECRET_TX", "SECRET_TRANSCRIBED_VOICE_TEXT"):
            self.assertNotIn(sensitive, logs)
            self.assertNotIn(sensitive, history_text)

    def test_transcribe_webhook_failure_still_returns_result(self) -> None:
        tmp = Path(self._tmp.name)
        ctx = _make_ctx(
            tmp,
            webhook=WebhookConfig(allow_hosts=("hooks.example.com",), retries=1),
        )
        runner_stdout = json.dumps({"message_id": 12, "text": "hello", "pending": False})
        log_buf = io.StringIO()
        configure_logging(default_level="WARNING", stream=log_buf, environ={"TG_LOG_LEVEL": "WARNING"})
        app = ServerApp(ctx.config, runner=ctx.runner)
        with (
            patch.object(ctx.runner, "run", return_value=runner_stdout),
            patch("telegram_user_mcp.infrastructure.webhooks._default_transport", return_value=(500, b"err")),
        ):
            out = app.call_tool(
                "telegram_transcribe",
                {"target": "@v", "message_id": 12, "webhook_url": "https://hooks.example.com/tx"},
            )
        assert out is not None
        parsed = json.loads(out)
        self.assertEqual(parsed["text"], "hello")
        self.assertFalse(parsed["webhook_delivery"]["ok"])
        self.assertEqual(parsed["webhook_delivery"]["status_code"], 500)
        self.assertIn("WARNING telegram_user_mcp.messaging.tools:", log_buf.getvalue())

    def test_invalid_message_id_rejects_entire_delete_or_forward(self) -> None:
        app = ServerApp(self.ctx.config, runner=self.ctx.runner)
        with patch.object(self.ctx.runner, "run") as runner:
            for value in (True, 42.9, "42", 0, -1, None):
                for execute in (False, True):
                    for tool, targets in (
                        ("telegram_delete", {"target": "me"}),
                        ("telegram_forward", {"from_target": "@a", "to_target": "me"}),
                    ):
                        with self.subTest(tool=tool, value=value, execute=execute):
                            result = app.call_tool(tool, {
                                **targets, "message_ids": [7, value], "execute": execute,
                            })
                            runner.assert_not_called()
                            self.assertTrue(result.startswith("Error:"))

    def test_string_false_and_malformed_types_rejected_before_execution(self) -> None:
        delete_spec = self.by_name["telegram_delete"]
        assert delete_spec.argv is not None
        for bad in (
            {"target": "@a", "message_ids": [1], "execute": "false"},
            {"target": "@a", "message_ids": [1], "execute": "true"},
            {"target": "@a", "message_ids": [1], "execute": 1},
            {"target": "@a", "message_ids": [1], "revoke": "false"},
            {"target": "@a", "message_ids": "123", "execute": False},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    delete_spec.argv(bad)

        app = ServerApp(self.ctx.config, runner=self.ctx.runner)
        with patch.object(self.ctx.runner, "run") as run_mock:
            res = app.call_tool(
                "telegram_delete",
                {"target": "@a", "message_ids": [1], "execute": "false"},
            )
            run_mock.assert_not_called()
        self.assertTrue(res is not None and res.startswith("Error:"))

        with patch.object(self.ctx.runner, "run") as run_mock:
            res_arr = app.call_tool(
                "telegram_delete",
                {"target": "@a", "message_ids": "123"},
            )
            run_mock.assert_not_called()
        self.assertTrue(res_arr is not None and res_arr.startswith("Error:"))


if __name__ == "__main__":
    unittest.main()
