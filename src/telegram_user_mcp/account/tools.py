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
            name="telegram_folder_assign",
            description="Place a chat into a Telegram folder by folder title or ID (optionally removing it from other folders). Dry-run unless execute: true.",
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "@username, t.me chat link or numeric id"},
                    "folder": {"type": "string", "description": "Folder title (e.g. 'Клиенты', 'Лиды и Ads', 'Команда', 'Личное', 'Сообщества', 'Моё') or numeric ID"},
                    "keep_others": {"type": "boolean", "description": "If true, do not remove this chat from other custom folders"},
                    "execute": {"type": "boolean", "description": "Must be true to apply; otherwise dry-run"},
                },
                "required": ["target", "folder"],
            },
            argv=lambda a: ["folder-assign", f"--folder={a['folder']}"]
            + (["--keep-others"] if a.get("keep_others") is True else [])
            + (["--execute"] if a.get("execute") is True else [])
            + ["--", str(a["target"])],
        ),
        ToolSpec(
            name="telegram_archive_peers",
            description="Archive (or unarchive with unarchive: true) one or more chats out of the global All Chats list while keeping them inside custom folders. Dry-run unless execute: true.",
            input_schema={
                "type": "object",
                "properties": {
                    "targets": {"type": "array", "items": {"type": "string"}, "description": "List of @username, t.me links or numeric chat IDs"},
                    "unarchive": {"type": "boolean", "description": "If true, move chats back from Archive into All Chats"},
                    "execute": {"type": "boolean", "description": "Must be true to apply; otherwise dry-run"},
                },
                "required": ["targets"],
            },
            argv=lambda a: ["archive"]
            + (["--unarchive"] if a.get("unarchive") is True else [])
            + (["--execute"] if a.get("execute") is True else [])
            + ["--", *map(str, a["targets"])],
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
        ToolSpec(
            name="telegram_create_chat",
            description=(
                "Create a new Telegram broadcast channel (kind='channel') or supergroup (kind='group'), "
                "optionally setting a description, forum topics (groups only), and public @username. "
                "Dry-run unless execute: true."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Title of the channel or group (1-128 chars)"},
                    "kind": {
                        "type": "string",
                        "enum": ["channel", "group"],
                        "description": "'channel' for a broadcast channel (default), 'group' for a supergroup",
                    },
                    "about": {"type": "string", "description": "Optional description (up to 255 chars)"},
                    "username": {
                        "type": "string",
                        "description": "Optional public @username (5-32 chars, letters/digits/underscores)",
                    },
                    "forum": {"type": "boolean", "description": "Enable forum topics (valid for kind='group' only)"},
                    "execute": {"type": "boolean", "description": "Must be true to create; otherwise dry-run"},
                },
                "required": ["title"],
            },
            argv=lambda a: [
                "create-chat",
                f"--kind={a.get('kind') or 'channel'}",
            ]
            + ([f"--about={a['about']}"] if a.get("about") else [])
            + ([f"--username={a['username']}"] if a.get("username") else [])
            + (["--forum"] if a.get("forum") is True else [])
            + (["--execute"] if a.get("execute") is True else [])
            + ["--", str(a["title"])],
        ),
        ToolSpec(
            name="telegram_edit_chat",
            description=(
                "Edit an existing Telegram channel or supergroup: update its title, description (about, up to 255 chars), "
                "and/or profile photo (upload the image to the server outbox first, then pass its file name in photo). "
                "Dry-run unless execute: true."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Channel or group: @username, t.me link, or chat id"},
                    "title": {"type": "string", "description": "Optional new title (1-128 chars)"},
                    "about": {"type": "string", "description": "Optional new description (up to 255 chars)"},
                    "photo": {"type": "string", "description": "Optional photo file name in the server outbox"},
                    "export_invite": {"type": "boolean", "description": "Return or export the primary invite link"},
                    "execute": {"type": "boolean", "description": "Must be true to apply changes; otherwise dry-run"},
                },
                "required": ["target"],
            },
            argv=lambda a: ["edit-chat"]
            + ([f"--title={a['title']}"] if a.get("title") is not None else [])
            + ([f"--about={a['about']}"] if a.get("about") is not None else [])
            + ([f"--photo={a['photo']}"] if a.get("photo") is not None else [])
            + (["--export-invite"] if a.get("export_invite") is True else [])
            + (["--execute"] if a.get("execute") is True else [])
            + ["--", str(a["target"])],
        ),
    ]
