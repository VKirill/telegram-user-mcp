"""Unit tests for account MCP tool declarations."""
# ported from tests/test_mcp.py
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from telegram_user_mcp.account.tools import tools
from telegram_user_mcp.client_main import build_parser
from telegram_user_mcp.infrastructure.client_process import ClientRunner, ToolContext
from telegram_user_mcp.infrastructure.config import ServerConfig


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


class AccountToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ctx = _make_ctx(Path(self._tmp.name))
        self.by_name = {spec.name: spec for spec in tools(self.ctx)}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ported from tests/test_mcp.py::Tools.test_tool_names
    def test_tool_names(self) -> None:
        names = [spec.name for spec in tools(self.ctx)]
        self.assertEqual(
            names[:5],
            [
                "telegram_status",
                "telegram_dialogs",
                "telegram_search",
                "telegram_history",
                "telegram_info",
            ],
        )
        self.assertEqual(
            set(self.by_name),
            {
                "telegram_status",
                "telegram_dialogs",
                "telegram_search",
                "telegram_history",
                "telegram_info",
                "telegram_folders",
                "telegram_folder_assign",
                "telegram_archive_peers",
                "telegram_topics",
                "telegram_create_chat",
                "telegram_edit_chat",
            },
        )

    # ported from tests/test_mcp.py::Tools.test_history_passes_period_and_search
    def test_history_passes_period_and_search(self) -> None:
        history = self.by_name["telegram_history"]
        assert history.argv is not None
        self.assertEqual(
            history.argv(
                {
                    "target": "@x",
                    "limit": 5,
                    "search": "договор",
                    "after": "2026-08-01T00:00:00+03:00",
                    "before": "2026-09-01",
                }
            ),
            [
                "history",
                "@x",
                "--limit",
                "5",
                "--search",
                "договор",
                "--after",
                "2026-08-01T00:00:00+03:00",
                "--before",
                "2026-09-01",
            ],
        )
        self.assertEqual(history.argv({"target": "@x"}), ["history", "@x", "--limit", "100"])

    def test_account_writes_parse_operands_as_data(self) -> None:
        parser = build_parser()
        targets = ["-100123", "--execute", "--unarchive"]
        for execute in (False, True):
            with self.subTest(execute=execute):
                archive = self.by_name["telegram_archive_peers"].argv({
                    "targets": targets, "execute": execute, "unarchive": execute,
                })
                args = parser.parse_args(archive)
                self.assertEqual(args.targets, targets)
                self.assertIs(args.execute, execute)
                self.assertIs(args.unarchive, execute)

                assign = self.by_name["telegram_folder_assign"].argv({
                    "target": "--execute", "folder": "--keep-others", "execute": execute,
                })
                args = parser.parse_args(assign)
                self.assertEqual(args.target, "--execute")
                self.assertEqual(args.folder, "--keep-others")
                self.assertIs(args.execute, execute)
                self.assertFalse(args.keep_others)

    def test_status_dialogs_search_info_argv(self) -> None:
        self.assertEqual(self.by_name["telegram_status"].argv({}), ["status"])
        self.assertEqual(self.by_name["telegram_dialogs"].argv({"limit": 10}), ["dialogs", "--limit", "10"])
        self.assertEqual(
            self.by_name["telegram_search"].argv({"query": "hello", "only_private": True}),
            ["search", "hello", "--limit", "50", "--only-private"],
        )
        self.assertEqual(self.by_name["telegram_info"].argv({"target": "@x"}), ["info", "@x"])
        self.assertEqual(self.by_name["telegram_folders"].argv({}), ["folders"])
        self.assertEqual(
            self.by_name["telegram_topics"].argv({"target": "@forum"}),
            ["topics", "@forum", "--limit", "50"],
        )
        self.assertEqual(
            self.by_name["telegram_topics"].argv({"target": "@forum", "query": "bugs", "limit": 20}),
            ["topics", "@forum", "--limit", "20", "--query", "bugs"],
        )


if __name__ == "__main__":
    unittest.main()
