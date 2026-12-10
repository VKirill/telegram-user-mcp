"""MCP tool declarations for Telegram account inspection and chat reading."""
from __future__ import annotations

from telegram_user_mcp.infrastructure.client_process import ToolContext, ToolSpec


def tools(ctx: ToolContext) -> list[ToolSpec]:
    """Return MCP tool specifications for account and chat reading commands."""
    del ctx
    return [
        ToolSpec(
            name="telegram_status",
            description="Check that the account is logged in. Returns user_id and username.",
            input_schema={"type": "object", "properties": {}},
            argv=lambda a: ["status"],
        ),
        ToolSpec(
            name="telegram_dialogs",
            description="List the account's chats, groups and channels.",
            input_schema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "How many to return (default 50)"},
                },
            },
            argv=lambda a: ["dialogs", "--limit", str(a.get("limit", 50))],
        ),
        ToolSpec(
            name="telegram_search",
            description=(
                "Search messages across all chats at once. To search inside one chat use telegram_history with search."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Word, phrase or address to find"},
                    "only_private": {"type": "boolean", "description": "true: private one-to-one chats only"},
                    "limit": {"type": "integer", "description": "Maximum matches (default 50)"},
                },
                "required": ["query"],
            },
            argv=lambda a: ["search", a["query"], "--limit", str(a.get("limit", 50))]
            + (["--only-private"] if a.get("only_private") else []),
        ),
        ToolSpec(
            name="telegram_history",
            description=(
                "Export one chat's history, newest first (JSONL). limit caps the messages inspected: "
                "for a period, check that the oldest message returned is already before after, "
                "otherwise raise limit."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "@username, t.me chat link or numeric id"},
                    "limit": {"type": "integer", "description": "Messages to inspect (default 100)"},
                    "search": {"type": "string", "description": "Only messages containing this text"},
                    "after": {
                        "type": "string",
                        "description": "Inclusive start, ISO: 2026-08-01T00:00:00+03:00 (no offset = UTC)",
                    },
                    "before": {"type": "string", "description": "Exclusive end, ISO"},
                },
                "required": ["target"],
            },
            argv=lambda a: ["history", a["target"], "--limit", str(a.get("limit", 100))]
            + (["--search", a["search"]] if a.get("search") else [])
            + (["--after", a["after"]] if a.get("after") else [])
            + (["--before", a["before"]] if a.get("before") else []),
            timeout=600,
        ),
        ToolSpec(
            name="telegram_info",
            description="Details of a chat, channel or user.",
            input_schema={
                "type": "object",
                "properties": {"target": {"type": "string"}},
                "required": ["target"],
            },
            argv=lambda a: ["info", a["target"]],
        ),
        ToolSpec(
            name="telegram_folders",
            description="List Telegram chat folders (dialog filters) and the chat IDs they include or exclude.",
            input_schema={"type": "object", "properties": {}},
            argv=lambda a: ["folders"],
        ),
        ToolSpec(
            name="telegram_topics",
            description="List forum topics in a supergroup/forum chat, optionally filtered by query.",
            input_schema={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "@username, t.me chat link or numeric id of the forum",
                    },
                    "query": {
                        "type": "string",
                        "description": "Filter topics by title substring",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum topics to return (1-100, default 50)",
                    },
                },
                "required": ["target"],
            },
            argv=lambda a: [
                "topics",
                a["target"],
                "--limit",
                str(a["limit"] if a.get("limit") is not None else 50),
            ]
            + (["--query", a["query"]] if a.get("query") else []),
        ),
    ]
