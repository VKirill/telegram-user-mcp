"""Unit tests for messaging MCP tool declarations."""
# ported from tests/test_mcp.py
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from telegram_user_mcp.infrastructure.client_process import ClientRunner, ToolContext
from telegram_user_mcp.infrastructure.config import ServerConfig
from telegram_user_mcp.messaging.tools import tools


def _make_ctx(tmp: Path) -> ToolContext:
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
        self.assertEqual(
            set(self.by_name),
            {
                "telegram_post",
                "telegram_scheduled",
                "telegram_unschedule",
                "telegram_transcribe",
                "telegram_edit",
                "telegram_click",
                "telegram_rich_send",
                "telegram_rich_edit",
            },
        )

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
        self.assertEqual(post.argv({"target": "me", "text": "hi", "execute": True})[-1], "--execute")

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


if __name__ == "__main__":
    unittest.main()
