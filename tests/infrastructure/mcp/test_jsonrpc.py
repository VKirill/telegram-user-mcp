"""Tests for MCP JSON-RPC dispatcher."""
from __future__ import annotations

import unittest
from typing import Any

from telegram_user_mcp.infrastructure.mcp.jsonrpc import handle


class _StubApp:
    account = "main"
    version = "1.5.0"

    def instructions(self) -> str:
        return "stub-instructions"

    def tool_list(self) -> list[dict[str, Any]]:
        return [{"name": "telegram_status", "description": "Check", "inputSchema": {"type": "object"}}]

    def call_tool(self, name: str | None, args: dict[str, Any] | None) -> str | None:
        if name == "telegram_status":
            return f"ok:{args}"
        return None


class JsonRpcTests(unittest.TestCase):
    def setUp(self):
        self.app = _StubApp()

    # ported from tests/test_mcp.py::Tools.test_initialize_has_instructions
    def test_initialize_has_instructions(self):
        resp = handle(self.app, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertIsNotNone(resp)
        assert resp is not None
        self.assertEqual(resp["result"]["serverInfo"], {"name": "telegram-main", "version": "1.5.0"})
        self.assertEqual(resp["result"]["instructions"], "stub-instructions")

    # ported from tests/test_mcp.py::Tools.test_notifications_get_no_reply
    def test_notifications_get_no_reply(self):
        self.assertIsNone(handle(self.app, {"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(handle(self.app, {"jsonrpc": "2.0", "method": "notifications/cancelled"}))

    def test_ping_and_tools_list(self):
        self.assertEqual(handle(self.app, {"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"], {})
        tools = handle(self.app, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]
        self.assertEqual(len(tools), 1)
        self.assertEqual(tools[0]["name"], "telegram_status")

    def test_tools_call_and_unknown_tool(self):
        ok = handle(
            self.app,
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "telegram_status", "arguments": {}}},
        )
        self.assertEqual(ok["result"]["content"][0]["text"], "ok:{}")

        err = handle(
            self.app,
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "telegram_nope", "arguments": {}}},
        )
        self.assertEqual(err["error"]["code"], -32601)

    def test_unknown_method(self):
        err = handle(self.app, {"jsonrpc": "2.0", "id": 6, "method": "bogus/method"})
        self.assertEqual(err["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
