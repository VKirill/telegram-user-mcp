"""Tests for ServerApp composition root, tool ordering, and local vs HTTP modes."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telegram_user_mcp.infrastructure.config import server_config
from telegram_user_mcp.infrastructure.logging import configure_logging
from telegram_user_mcp.server_app import (
    FILES_HTTP,
    TOOL_ORDER,
    VERSION,
    ServerApp,
    build_app,
    main_http,
)
from telegram_user_mcp.triggers.tools import InboundHookDispatcher


class ServerAppTests(unittest.TestCase):
    def test_tool_order_has_all_42_tools(self):
        app = build_app(local=False)
        names = [t["name"] for t in app.tool_list()]
        self.assertEqual(len(names), 42)
        self.assertEqual(len(set(names)), 42)
        self.assertEqual(names.count("telegram_folder_assign"), 1)
        self.assertEqual(names.count("telegram_archive_peers"), 1)
        self.assertEqual(names.count("telegram_create_chat"), 1)
        self.assertEqual(names.count("telegram_edit_chat"), 1)
        self.assertEqual(tuple(names), TOOL_ORDER)
        self.assertEqual(
            names[:18],
            [
                "telegram_status",
                "telegram_dialogs",
                "telegram_search",
                "telegram_history",
                "telegram_info",
                "telegram_download",
                "telegram_post",
                "telegram_send_file",
                "telegram_scheduled",
                "telegram_unschedule",
                "telegram_transcribe",
                "telegram_edit",
                "telegram_click",
                "telegram_rich_send",
                "telegram_rich_edit",
                "telegram_export",
                "telegram_export_status",
                "telegram_export_cancel",
            ],
        )

    def test_instructions_http_vs_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"TG_OUTBOX": tmp}):
                http_app = build_app(local=False)
                local_app = build_app(local=True)

        http_instr = http_app.instructions()
        local_instr = local_app.instructions()
        self.assertIn(FILES_HTTP, http_instr)
        self.assertNotIn("Files (local install):", http_instr)
        self.assertIn("Files (local install):", local_instr)
        self.assertIn(tmp, local_instr)
        # Non-files guidance stays identical between HTTP and local modes.
        local_files_line = next(
            line for line in local_instr.splitlines() if "Files (local install):" in line
        )
        self.assertEqual(
            http_instr.replace(FILES_HTTP, "FILES_RULE"),
            local_instr.replace(local_files_line, "- FILES_RULE").replace("- - ", "- "),
        )
        for token in (
            "telegram_forward",
            "telegram_draft_save",
            "telegram_open_webapp",
            "telegram_folders",
            "telegram_folder_assign",
            "telegram_archive_peers",
            "telegram_topics",
            "telegram_create_chat",
            "telegram_edit_chat",
            "video_note",
            "reply_to",
            "TG_WEBHOOK_ALLOW_HOSTS",
            "webhook_url",
            "execute=true",
        ):
            self.assertIn(token, http_instr)
            self.assertIn(token, local_instr)

    # ported from tests/test_mcp.py::LocalMode.test_stdio_switches_files_to_local_paths
    def test_stdio_switches_files_to_local_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"TG_OUTBOX": tmp}):
                app = build_app(local=True)
        tools = {t["name"]: t["description"] for t in app.tool_list()}
        self.assertNotIn("curl ", tools["telegram_send_file"])
        self.assertIn(tmp, tools["telegram_send_file"])
        self.assertNotIn("download_url", tools["telegram_download"])
        self.assertIn("downloaded_to", tools["telegram_download"])
        self.assertNotIn("archive_url", tools["telegram_export"])
        self.assertIn("archive_path", tools["telegram_export"])
        self.assertIn("archive_path", tools["telegram_export_status"])

    def test_call_tool_errors_and_fixture_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_client.py"
            script.write_text(
                "import json, sys\n"
                "print(json.dumps({'argv': sys.argv[1:]}))\n"
            )
            cfg = server_config(
                root=tmp,
                environ={
                    "TG_ROOT": tmp,
                    "TG_SCRIPT": str(script),
                    "TG_PYTHON": sys.executable,
                    "TG_OUTBOX": str(Path(tmp) / "outbox"),
                },
            )
            app = ServerApp(cfg, local=False)
            self.assertEqual(app.version, VERSION)
            self.assertIsNone(app.call_tool("telegram_nonexistent", {}))
            self.assertIsNone(app.call_tool(None, {}))
            self.assertIn("Missing required parameter", app.call_tool("telegram_history", {}) or "")
            self.assertIn("Error:", app.call_tool("telegram_rich_send", {"target": "me"}) or "")
            out = app.call_tool("telegram_status", {})
            self.assertEqual(out, '{"argv": ["status"]}')
            folders_out = app.call_tool("telegram_folders", {})
            self.assertEqual(folders_out, '{"argv": ["folders"]}')
            webhooks_out = json.loads(app.call_tool("telegram_webhook_list", {}) or "{}")
            self.assertEqual(webhooks_out, {"rules": [], "schedules": [], "inbound_hooks": []})

    def test_call_tool_debug_logging_omits_args_and_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_client.py"
            script.write_text(
                "import json, sys\n"
                "print(json.dumps({'ok': True}))\n"
            )
            cfg = server_config(
                root=tmp,
                environ={
                    "TG_ROOT": tmp,
                    "TG_SCRIPT": str(script),
                    "TG_PYTHON": sys.executable,
                    "TG_OUTBOX": str(Path(tmp) / "outbox"),
                },
            )
            app = ServerApp(cfg, local=False)
            stderr_buf = io.StringIO()
            configure_logging(
                default_level="DEBUG",
                stream=stderr_buf,
                environ={"TG_LOG_LEVEL": "DEBUG"},
            )
            try:
                app.call_tool(
                    "telegram_post",
                    {"target": "@secret_recipient", "text": "TOP_SECRET_MESSAGE_BODY"},
                )
            finally:
                configure_logging()

            logs = stderr_buf.getvalue()
            self.assertIn("tool telegram_post called", logs)
            self.assertIn("tool telegram_post done in ", logs)
            self.assertNotIn("@secret_recipient", logs)
            self.assertNotIn("TOP_SECRET_MESSAGE_BODY", logs)

    def test_main_http_wires_inbound_hook_dispatcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, {"TG_MCP_TOKEN": "test-token", "TG_OUTBOX": tmp}),
                mock.patch("telegram_user_mcp.server_app.serve_http") as mock_serve,
            ):
                main_http(launcher_dir=tmp)
        mock_serve.assert_called_once()
        hook_handler = mock_serve.call_args.kwargs.get("hook_handler")
        self.assertIsInstance(hook_handler, InboundHookDispatcher)


if __name__ == "__main__":
    unittest.main()
