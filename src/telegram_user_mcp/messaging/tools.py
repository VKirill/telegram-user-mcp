"""MCP tool declarations for Telegram messaging, scheduling, buttons, and rich messages."""
from __future__ import annotations

from typing import Any

from telegram_user_mcp.infrastructure.client_process import ToolContext, ToolSpec

RICH_HOWTO = (
    "Rich Markdown (not MarkdownV2, no escaping): # headings, **bold**, *italic*, ~~strike~~, "
    "==marked==, `code`, ||spoiler||, [links](https://...), lists, - [x] tasks, > quotes, tables, "
    "fenced code, $$formulas$$, ---, <details><summary>Title</summary> ... </details>, <footer>...</footer>, "
    "![](https://...jpg \"caption\") media and <tg-collage>/<tg-slideshow> galleries."
)


def _rich_source(a: dict[str, Any]) -> tuple[str, str]:
    has_md, has_html = bool(a.get("markdown")), bool(a.get("html"))
    if has_md == has_html:
        raise ValueError("Pass exactly one of markdown or html")
    return ("--markdown-stdin", a["markdown"]) if has_md else ("--html-stdin", a["html"])


def _rich_props(extra: dict[str, Any]) -> dict[str, Any]:
    props: dict[str, Any] = {
        "target": {
            "type": "string",
            "description": "Chat: @username, chat id, or me (Saved Messages); not a post link",
        },
        "markdown": {"type": "string", "description": "Message body in rich Markdown"},
        "html": {"type": "string", "description": "Message body in rich HTML, instead of markdown"},
        "rtl": {"type": "boolean", "description": "true: right-to-left layout"},
    }
    props.update(extra)
    props["execute"] = {
        "type": "boolean",
        "description": "true: really send; without it only the input is checked",
    }
    return props


def _click_argv(a: dict[str, Any]) -> list[str]:
    has_text, has_pos = a.get("text") is not None, a.get("position") is not None
    if has_text == has_pos:
        raise ValueError("Pass exactly one of text or position")
    argv = ["click", a["target"], "--message-id", str(int(a["message_id"]))]
    if has_text:
        argv += ["--text", a["text"]]
    else:
        row, column = a["position"]
        argv += ["--position", f"{int(row)},{int(column)}"]
    if a.get("share"):
        argv += ["--share", a["share"]]
    if a.get("wait") is not None:
        argv += ["--wait", str(float(a["wait"]))]
    return argv + (["--execute"] if a.get("execute") else [])


def tools(ctx: ToolContext) -> list[ToolSpec]:
    """Return MCP tool specifications for messaging, scheduling, and rich messages."""
    del ctx
    return [
        ToolSpec(
            name="telegram_post",
            description=(
                "Send a text message to a private chat (a user, or me for Saved Messages). "
                "Formatting: **bold**, __italic__, ~~strike~~, `code`, [text](url); "
                "for headings, tables and lists use telegram_rich_send. Send it now or "
                "scheduled (at), optionally repeating (repeat) or protected from forwarding (protect). "
                "Without execute=true nothing is sent: it shows the recipient to check first."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "@username, user id, or me"},
                    "text": {"type": "string"},
                    "silent": {"type": "boolean", "description": "true: no notification sound"},
                    "at": {
                        "type": "string",
                        "description": (
                            "Schedule instead of sending now: online (when the recipient "
                            "comes online), +30m, +2h, +3d, or ISO time like 2026-12-24T09:00:00+03:00"
                        ),
                    },
                    "repeat": {
                        "type": "string",
                        "enum": ["daily", "weekly", "biweekly", "monthly", "quarterly", "semiannual", "yearly"],
                        "description": (
                            "Re-send on this period after the first time (needs at; Telegram Premium; not for albums)"
                        ),
                    },
                    "protect": {"type": "boolean", "description": "true: the recipient cannot forward or save it"},
                    "execute": {"type": "boolean", "description": "true: really send"},
                },
                "required": ["target", "text"],
            },
            argv=lambda a: ["send", a["target"], "--text", a["text"]]
            + (["--silent"] if a.get("silent") else [])
            + (["--at", a["at"]] if a.get("at") else [])
            + (["--repeat", a["repeat"]] if a.get("repeat") else [])
            + (["--protect"] if a.get("protect") else [])
            + (["--execute"] if a.get("execute") else []),
            timeout=120,
        ),
        ToolSpec(
            name="telegram_scheduled",
            description="List the scheduled (not yet sent) messages in a chat, with send time, repeat period and ids.",
            input_schema={
                "type": "object",
                "properties": {"target": {"type": "string", "description": "@username, chat id, or me"}},
                "required": ["target"],
            },
            argv=lambda a: ["scheduled", a["target"]],
        ),
        ToolSpec(
            name="telegram_unschedule",
            description=(
                "Cancel scheduled messages in a private chat, or send them right now (send_now). "
                "Without execute=true nothing changes: it shows which messages would be affected."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "@username, user id, or me"},
                    "ids": {"type": "array", "items": {"type": "integer"}, "description": "Ids from telegram_scheduled"},
                    "send_now": {"type": "boolean", "description": "true: send now instead of cancelling"},
                    "execute": {"type": "boolean", "description": "true: really do it"},
                },
                "required": ["target", "ids"],
            },
            argv=lambda a: ["unschedule", a["target"]]
            + [x for i in a["ids"] for x in ("--id", str(int(i)))]
            + (["--send-now"] if a.get("send_now") else [])
            + (["--execute"] if a.get("execute") else []),
        ),
        ToolSpec(
            name="telegram_transcribe",
            description=(
                "Turn a voice or video message into text with Telegram's own speech recognition. "
                "Without Telegram Premium only a few short recordings per week; the answer shows how many remain."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat with the message: @username, id, link, or me"},
                    "message_id": {"type": "integer"},
                },
                "required": ["target", "message_id"],
            },
            argv=lambda a: ["transcribe", a["target"], "--message-id", str(int(a["message_id"]))],
            timeout=150,
        ),
        ToolSpec(
            name="telegram_edit",
            description=(
                "Edit the text of a message the account sent, or the caption of its photo, video or file "
                "(the attachment stays). Formatting: **bold**, __italic__, ~~strike~~, `code`, [text](url). "
                "For rich messages use telegram_rich_edit. Without execute=true nothing changes: it shows "
                "the current text first."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat: @username, chat id, or me"},
                    "message_id": {"type": "integer"},
                    "text": {"type": "string", "description": "New text or caption"},
                    "execute": {"type": "boolean", "description": "true: really edit"},
                },
                "required": ["target", "message_id", "text"],
            },
            argv=lambda a: ["edit", a["target"], "--message-id", str(int(a["message_id"])), "--text", a["text"]]
            + (["--execute"] if a.get("execute") else []),
            timeout=120,
        ),
        ToolSpec(
            name="telegram_click",
            description=(
                "Press a button under a message, as the account owner: inline callback buttons, reply-keyboard "
                "buttons (sends their text) and chat-picker buttons (share = the chat to pick). Messages from "
                "telegram_history carry a buttons field with rows; pick a button by its text (exact or a unique "
                "part) or by position [row, column]. Returns the bot's popup answer, the message after the press "
                "and newer messages. Without execute=true nothing is pressed: it lists the buttons."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat with the message: @username, chat id, or me"},
                    "message_id": {"type": "integer"},
                    "text": {"type": "string", "description": "Button text, exact or a unique part"},
                    "position": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 2,
                        "maxItems": 2,
                        "description": "[row, column], 0-based, instead of text",
                    },
                    "share": {
                        "type": "string",
                        "description": "For a chat-picker button: @username, link or id of the chat to pick",
                    },
                    "wait": {
                        "type": "number",
                        "description": "Seconds to wait for the bot before reading back, 0-30 (default 2)",
                    },
                    "execute": {"type": "boolean", "description": "true: really press"},
                },
                "required": ["target", "message_id"],
            },
            argv=_click_argv,
            timeout=120,
        ),
        ToolSpec(
            name="telegram_rich_send",
            description=(
                "Send a Telegram Rich Message (headings, tables, collapsible details, formulas, galleries) "
                "as the account owner to any chat the account can write to. " + RICH_HOWTO + " "
                "Up to 32 768 characters of text; apps show about the first 8 000 and the rest behind Show more. "
                "Without execute=true nothing is sent: it only checks the input. The answer has the message "
                "id and a readback check; if the send failed with an unknown result, retry only with the "
                "same random_id from the answer."
            ),
            input_schema={
                "type": "object",
                "properties": _rich_props(
                    {
                        "reply_to": {"type": "integer", "description": "Message id to reply to"},
                        "silent": {"type": "boolean", "description": "true: no notification sound"},
                        "random_id": {
                            "type": "integer",
                            "description": "Only to retry a failed send: the random_id it returned",
                        },
                    }
                ),
                "required": ["target"],
            },
            argv=lambda a: ["rich-send", a["target"], _rich_source(a)[0]]
            + (["--rtl"] if a.get("rtl") else [])
            + (["--reply-to", str(int(a["reply_to"]))] if a.get("reply_to") else [])
            + (["--silent"] if a.get("silent") else [])
            + (["--random-id", str(int(a["random_id"]))] if a.get("random_id") else [])
            + (["--execute"] if a.get("execute") else []),
            stdin=lambda a: _rich_source(a)[1],
            timeout=120,
        ),
        ToolSpec(
            name="telegram_rich_edit",
            description=(
                "Replace the body of a rich message the account sent earlier, or turn a plain text message "
                "into a rich one. Not for a message with a photo or file: use telegram_edit for its caption. "
                + RICH_HOWTO
                + " Without execute=true nothing changes: it only checks the input."
            ),
            input_schema={
                "type": "object",
                "properties": _rich_props({"message_id": {"type": "integer", "description": "Id of the message to edit"}}),
                "required": ["target", "message_id"],
            },
            argv=lambda a: ["rich-edit", a["target"], _rich_source(a)[0], "--message-id", str(int(a["message_id"]))]
            + (["--rtl"] if a.get("rtl") else [])
            + (["--execute"] if a.get("execute") else []),
            stdin=lambda a: _rich_source(a)[1],
            timeout=120,
        ),
    ]
