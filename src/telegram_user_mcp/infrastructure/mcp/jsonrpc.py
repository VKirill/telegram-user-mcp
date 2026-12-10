"""MCP JSON-RPC 2.0 request dispatcher."""
from __future__ import annotations

from typing import Any, Protocol


class McpApp(Protocol):
    """Protocol implemented by the MCP server application."""

    account: str
    version: str

    def instructions(self) -> str:
        """Return server instructions for the initialize response."""
        ...

    def tool_list(self) -> list[dict[str, Any]]:
        """Return public tool definitions for tools/list."""
        ...

    def call_tool(self, name: str | None, args: dict[str, Any] | None) -> str | None:
        """Execute a tool by name and return text, or None if unknown."""
        ...


def handle(app: McpApp, req: dict[str, Any]) -> dict[str, Any] | None:
    """One MCP JSON-RPC request -> response (None for notifications)."""
    method, mid = req.get("method"), req.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": f"telegram-{app.account}", "version": app.version},
                "instructions": app.instructions(),
            },
        }
    if method == "notifications/initialized" or (mid is None and str(method).startswith("notifications/")):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": app.tool_list()}}
    if method == "tools/call":
        params = req.get("params") or {}
        text = app.call_tool(params.get("name"), params.get("arguments"))
        if text is None:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32601, "message": f"No tool {params.get('name')}"},
            }
        return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}]}}
    if mid is not None:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}}
    return None
