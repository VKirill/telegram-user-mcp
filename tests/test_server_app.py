"""Tests for ServerApp composition root, tool ordering, and local vs HTTP modes."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telegram_user_mcp.infrastructure.config import server_config
from telegram_user_mcp.server_app import (
    FILES_HTTP,
    TOOL_ORDER,
    VERSION,
    ServerApp,
    build_app,
)


class ServerAppTests(unittest.TestCase):
    def test_tool_order_has_all_18_tools(self):
        app = build_app(local=False)
        names = [t["name"] for t in app.tool_list()]
        self.assertEqual(len(names), 18)
        self.assertEqual(tuple(names), TOOL_ORDER)

    def test_instructions_http_vs_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"TG_OUTBOX": tmp}):
                http_app = build_app(local=False)
                local_app = build_app(local=True)

        self.assertIn(FILES_HTTP, http_app.instructions())
        self.assertNotIn("Files (local install):", http_app.instructions())
        self.assertIn("Files (local install):", local_app.instructions())
        self.assertIn(tmp, local_app.instructions())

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


if __name__ == "__main__":
    unittest.main()
