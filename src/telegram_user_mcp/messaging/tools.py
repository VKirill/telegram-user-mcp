"""MCP tool declarations for Telegram messaging, scheduling, buttons, and rich messages."""
from __future__ import annotations

import json
from typing import Any, Callable

from telegram_user_mcp.infrastructure.client_process import (
    ToolContext,
    ToolSpec,
    opt_bool,
    opt_list,
)
from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import get_logger
from telegram_user_mcp.infrastructure.webhooks import deliver_webhook, validate_webhook_url

from .models import MAX_MESSAGE_IDS, WEBAPP_MODES, WEBAPP_PLATFORMS

_logger = get_logger(__name__)
_TRANSCRIBE_TIMEOUT = 150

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


def _message_ids_arg(a: dict[str, Any]) -> str:
    ids = opt_list(a, "message_ids", required=True)
    if not 1 <= len(ids) <= MAX_MESSAGE_IDS:
        raise ValueError(f"message_ids must contain between 1 and {MAX_MESSAGE_IDS} items")
    if any(type(mid) is not int or mid <= 0 for mid in ids):
        raise ValueError("message_ids must contain only positive integers")
    return ",".join(map(str, ids))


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
    return argv + (["--execute"] if opt_bool(a, "execute") else [])


def _poll_vote_argv(a: dict[str, Any]) -> list[str]:
    indices = opt_list(a, "option_indices")
    texts = opt_list(a, "option_texts")
    if not indices and not texts:
        raise ValueError("Pass option_indices or option_texts to vote")
    argv = ["poll-vote", a["target"], "--message-id", str(int(a["message_id"]))]
    for idx in indices:
        argv += ["--option-index", str(int(idx))]
    for txt in texts:
        argv += ["--option-text", txt]
    return argv + (["--execute"] if opt_bool(a, "execute") else [])


def _transcribe_argv(a: dict[str, Any]) -> list[str]:
    return ["transcribe", a["target"], "--message-id", str(int(a["message_id"]))]


def _transcribe_handler(
    a: dict[str, Any],
    ctx: ToolContext,
    *,
    deliver_fn: Callable[..., dict[str, Any]] | None = None,
) -> str:
    """Validate optional webhook_url, run transcribe, and deliver callback."""
    webhook_url = a.get("webhook_url")
    validated_url: str | None = None
    if webhook_url is not None:
        try:
            validated_url = validate_webhook_url(webhook_url, ctx.config.webhook.allow_hosts)
        except UserError as exc:
            _logger.warning("transcribe webhook rejected error=%s", exc.code or type(exc).__name__)
            raise ValueError(str(exc)) from exc

    argv = _transcribe_argv(a)
    if validated_url is not None:
        _logger.info("transcribe webhook scheduled event=transcribe.completed")
    text = ctx.runner.run(argv, _TRANSCRIBE_TIMEOUT)
    if validated_url is None or text.startswith(("Error", "Timeout")):
        return text

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = None

    if isinstance(parsed, dict):
        payload: dict[str, Any] = {
            "target": a["target"],
            "message_id": parsed.get("message_id", int(a["message_id"])),
            "pending": parsed.get("pending"),
            "trial_remains": parsed.get("trial_remains"),
            "trial_resets_at": parsed.get("trial_resets_at"),
            "text": parsed.get("text"),
        }
    else:
        payload = {
            "target": a["target"],
            "message_id": int(a["message_id"]),
            "text": text,
        }

    send = deliver_webhook if deliver_fn is None else deliver_fn
    wh = ctx.config.webhook
    try:
        delivery = send(
            validated_url,
            "transcribe.completed",
            payload,
            allow_hosts=wh.allow_hosts,
            secret=wh.secret or None,
            timeout=wh.timeout,
            retries=wh.retries,
            history_path=ctx.config.webhook_history_file,
            history_limit=wh.history_limit,
        )
        if delivery.get("ok"):
            _logger.info(
                "transcribe webhook delivered event=%s ok=%s status=%s",
                "transcribe.completed",
                True,
                delivery.get("status_code"),
            )
        else:
            _logger.warning(
                "transcribe webhook failed event=%s ok=%s status=%s error=%s",
                "transcribe.completed",
                False,
                delivery.get("status_code"),
                delivery.get("error"),
            )
    except Exception as exc:
        err_code = exc.code if isinstance(exc, UserError) and exc.code else type(exc).__name__
        _logger.warning("transcribe webhook failed event=%s error=%s", "transcribe.completed", err_code)
        delivery = {
            "event": "transcribe.completed",
            "ok": False,
            "status_code": None,
            "error": err_code,
        }

    if isinstance(parsed, dict):
        parsed["webhook_delivery"] = delivery
        return json.dumps(parsed, ensure_ascii=False)
    return f"{text}\n{json.dumps({'webhook_delivery': delivery}, ensure_ascii=False)}"


def tools(ctx: ToolContext) -> list[ToolSpec]:
    """Return MCP tool specifications for messaging, scheduling, and rich messages."""
    del ctx
    return [
        ToolSpec(
            name="telegram_post",
            description=(
                "Send a text message to any chat the account can write to (user, group, channel, or me). "
                "Formatting: **bold**, __italic__, ~~strike~~, `code`, [text](url); "
                "for headings, tables and lists use telegram_rich_send. Send it now or "
                "scheduled (at), optionally repeating (repeat) or protected from forwarding (protect). "
                "Without execute=true nothing is sent: it shows the recipient to check first."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "@username, chat id, or me"},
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
                    "reply_to": {"type": "integer", "description": "Message id to reply to"},
                    "execute": {"type": "boolean", "description": "true: really send"},
                },
                "required": ["target", "text"],
            },
            argv=lambda a: ["send", a["target"], "--text", a["text"]]
            + (["--silent"] if opt_bool(a, "silent") else [])
            + (["--at", a["at"]] if a.get("at") else [])
            + (["--repeat", a["repeat"]] if a.get("repeat") else [])
            + (["--protect"] if opt_bool(a, "protect") else [])
            + (["--reply-to", str(int(a["reply_to"]))] if a.get("reply_to") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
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
                "Cancel scheduled messages in a chat, or send them right now (send_now). "
                "Without execute=true nothing changes: it shows which messages would be affected."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "@username, chat id, or me"},
                    "ids": {"type": "array", "items": {"type": "integer"}, "description": "Ids from telegram_scheduled"},
                    "send_now": {"type": "boolean", "description": "true: send now instead of cancelling"},
                    "execute": {"type": "boolean", "description": "true: really do it"},
                },
                "required": ["target", "ids"],
            },
            argv=lambda a: ["unschedule", a["target"]]
            + [x for i in opt_list(a, "ids", required=True) for x in ("--id", str(int(i)))]
            + (["--send-now"] if opt_bool(a, "send_now") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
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
                    "webhook_url": {
                        "type": "string",
                        "description": "Optional allowlisted http(s) URL to receive a completion callback",
                    },
                },
                "required": ["target", "message_id"],
            },
            argv=_transcribe_argv,
            handler=_transcribe_handler,
            timeout=_TRANSCRIBE_TIMEOUT,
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
            + (["--execute"] if opt_bool(a, "execute") else []),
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
            + (["--rtl"] if opt_bool(a, "rtl") else [])
            + (["--reply-to", str(int(a["reply_to"]))] if a.get("reply_to") else [])
            + (["--silent"] if opt_bool(a, "silent") else [])
            + (["--random-id", str(int(a["random_id"]))] if a.get("random_id") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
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
            + (["--rtl"] if opt_bool(a, "rtl") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
            stdin=lambda a: _rich_source(a)[1],
            timeout=120,
        ),
        ToolSpec(
            name="telegram_forward",
            description=(
                "Forward messages between chats (including groups and channels). "
                "Without execute=true nothing is forwarded: it shows a dry-run preview."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "from_target": {"type": "string", "description": "Source chat: @username, chat id, or me"},
                    "to_target": {"type": "string", "description": "Destination chat: @username, chat id, or me"},
                    "message_ids": {
                        "type": "array",
                        "items": {"type": "integer", "minimum": 1},
                        "minItems": 1,
                        "maxItems": MAX_MESSAGE_IDS,
                        "description": "Positive message IDs to forward",
                    },
                    "silent": {"type": "boolean", "description": "true: no notification sound"},
                    "drop_author": {"type": "boolean", "description": "true: hide original sender"},
                    "drop_media_captions": {"type": "boolean", "description": "true: strip media captions"},
                    "noforwards": {"type": "boolean", "description": "true: protect forwarded copies"},
                    "execute": {"type": "boolean", "description": "true: really forward"},
                },
                "required": ["from_target", "to_target", "message_ids"],
            },
            argv=lambda a: [
                "forward",
                a["from_target"],
                a["to_target"],
                "--message-ids",
                _message_ids_arg(a),
            ]
            + (["--silent"] if opt_bool(a, "silent") else [])
            + (["--drop-author"] if opt_bool(a, "drop_author") else [])
            + (["--drop-media-captions"] if opt_bool(a, "drop_media_captions") else [])
            + (["--noforwards"] if opt_bool(a, "noforwards") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
            timeout=120,
        ),
        ToolSpec(
            name="telegram_delete",
            description=(
                "Delete messages in a chat (for everyone by default when supported, or revoke=false for self only). "
                "Without execute=true nothing is deleted."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat: @username, chat id, or me"},
                    "message_ids": {
                        "type": "array",
                        "items": {"type": "integer", "minimum": 1},
                        "minItems": 1,
                        "maxItems": MAX_MESSAGE_IDS,
                        "description": "Positive message IDs to delete",
                    },
                    "revoke": {"type": "boolean", "description": "true (default): delete for everyone when supported"},
                    "execute": {"type": "boolean", "description": "true: really delete"},
                },
                "required": ["target", "message_ids"],
            },
            argv=lambda a: [
                "delete",
                a["target"],
                "--message-ids",
                _message_ids_arg(a),
            ]
            + (["--no-revoke"] if not opt_bool(a, "revoke", default=True) else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
            timeout=120,
        ),
        ToolSpec(
            name="telegram_pin",
            description=(
                "Pin or unpin (unpin=true) a message in a chat. "
                "Without execute=true nothing changes."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat: @username, chat id, or me"},
                    "message_id": {"type": "integer"},
                    "unpin": {"type": "boolean", "description": "true: unpin instead of pinning"},
                    "notify": {"type": "boolean", "description": "true: notify chat members"},
                    "pm_oneside": {"type": "boolean", "description": "true: pin only on this side in private chats"},
                    "execute": {"type": "boolean", "description": "true: really pin/unpin"},
                },
                "required": ["target", "message_id"],
            },
            argv=lambda a: ["pin", a["target"], "--message-id", str(int(a["message_id"]))]
            + (["--unpin"] if opt_bool(a, "unpin") else [])
            + (["--notify"] if opt_bool(a, "notify") else [])
            + (["--pm-oneside"] if opt_bool(a, "pm_oneside") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
            timeout=120,
        ),
        ToolSpec(
            name="telegram_mark_read",
            description=(
                "Mark messages in a chat as read (optionally up to max_id, or clear mentions/reactions). "
                "Without execute=true nothing is marked read."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat: @username, chat id, or me"},
                    "max_id": {"type": "integer", "description": "Mark messages up to this ID as read"},
                    "clear_mentions": {"type": "boolean", "description": "true: clear unread mentions badge"},
                    "clear_reactions": {"type": "boolean", "description": "true: clear unread reactions badge"},
                    "execute": {"type": "boolean", "description": "true: really mark read"},
                },
                "required": ["target"],
            },
            argv=lambda a: ["mark-read", a["target"]]
            + (["--max-id", str(int(a["max_id"]))] if a.get("max_id") is not None else [])
            + (["--clear-mentions"] if opt_bool(a, "clear_mentions") else [])
            + (["--clear-reactions"] if opt_bool(a, "clear_reactions") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
            timeout=120,
        ),
        ToolSpec(
            name="telegram_drafts",
            description="List all cloud message drafts saved across the account's chats.",
            input_schema={"type": "object", "properties": {}},
            argv=lambda a: ["drafts"],
        ),
        ToolSpec(
            name="telegram_draft_save",
            description=(
                "Save or clear (clear=true) a cloud draft in a chat. "
                "Without execute=true nothing is saved."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat: @username, chat id, or me"},
                    "text": {"type": "string", "description": "Draft message text"},
                    "clear": {"type": "boolean", "description": "true: clear the existing draft"},
                    "reply_to": {"type": "integer", "description": "Message id the draft replies to"},
                    "no_webpage": {"type": "boolean", "description": "true: disable link preview"},
                    "execute": {"type": "boolean", "description": "true: really save/clear draft"},
                },
                "required": ["target"],
            },
            argv=lambda a: ["draft-save", a["target"]]
            + (["--text", a["text"]] if a.get("text") is not None else [])
            + (["--clear"] if opt_bool(a, "clear") else [])
            + (["--reply-to", str(int(a["reply_to"]))] if a.get("reply_to") else [])
            + (["--no-webpage"] if opt_bool(a, "no_webpage") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
            timeout=120,
        ),
        ToolSpec(
            name="telegram_react",
            description=(
                "Set or remove (remove=true) an emoji reaction on a message. "
                "Without execute=true nothing is sent."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat: @username, chat id, or me"},
                    "message_id": {"type": "integer"},
                    "emoji": {"type": "string", "description": "Reaction emoji, e.g. 👍"},
                    "remove": {"type": "boolean", "description": "true: remove your reaction"},
                    "big": {"type": "boolean", "description": "true: big reaction animation"},
                    "execute": {"type": "boolean", "description": "true: really react"},
                },
                "required": ["target", "message_id"],
            },
            argv=lambda a: ["react", a["target"], "--message-id", str(int(a["message_id"]))]
            + (["--emoji", a["emoji"]] if a.get("emoji") is not None else [])
            + (["--remove"] if opt_bool(a, "remove") else [])
            + (["--big"] if opt_bool(a, "big") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
            timeout=120,
        ),
        ToolSpec(
            name="telegram_reactions",
            description="List users/chats who reacted to a message, optionally filtered by emoji.",
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat: @username, chat id, or me"},
                    "message_id": {"type": "integer"},
                    "emoji": {"type": "string", "description": "Filter by reaction emoji"},
                    "limit": {"type": "integer", "description": "Maximum entries to return (default 50)"},
                },
                "required": ["target", "message_id"],
            },
            argv=lambda a: ["reactions", a["target"], "--message-id", str(int(a["message_id"]))]
            + (["--emoji", a["emoji"]] if a.get("emoji") else [])
            + (["--limit", str(int(a["limit"]))] if a.get("limit") is not None else []),
        ),
        ToolSpec(
            name="telegram_poll_create",
            description=(
                "Create a poll or quiz in a chat. Without execute=true nothing is created."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat: @username, chat id, or me"},
                    "question": {"type": "string"},
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 2,
                        "maxItems": 10,
                    },
                    "multiple_choice": {"type": "boolean"},
                    "quiz": {"type": "boolean"},
                    "correct_option": {"type": "integer", "description": "0-based correct option index (quiz only)"},
                    "public_voters": {"type": "boolean"},
                    "silent": {"type": "boolean"},
                    "execute": {"type": "boolean", "description": "true: really create poll"},
                },
                "required": ["target", "question", "options"],
            },
            argv=lambda a: ["poll-create", a["target"], "--question", a["question"]]
            + [x for opt in opt_list(a, "options", required=True) for x in ("--option", opt)]
            + (["--multiple-choice"] if opt_bool(a, "multiple_choice") else [])
            + (["--quiz"] if opt_bool(a, "quiz") else [])
            + (["--correct-option", str(int(a["correct_option"]))] if a.get("correct_option") is not None else [])
            + (["--public-voters"] if opt_bool(a, "public_voters") else [])
            + (["--silent"] if opt_bool(a, "silent") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
            timeout=120,
        ),
        ToolSpec(
            name="telegram_poll_vote",
            description=(
                "Vote in a poll by 0-based option_indices or exact option_texts. "
                "Without execute=true nothing is submitted."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat: @username, chat id, or me"},
                    "message_id": {"type": "integer"},
                    "option_indices": {"type": "array", "items": {"type": "integer"}},
                    "option_texts": {"type": "array", "items": {"type": "string"}},
                    "execute": {"type": "boolean", "description": "true: really vote"},
                },
                "required": ["target", "message_id"],
            },
            argv=_poll_vote_argv,
            timeout=120,
        ),
        ToolSpec(
            name="telegram_poll_results",
            description="Fetch current vote counts and options for a poll message.",
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat: @username, chat id, or me"},
                    "message_id": {"type": "integer"},
                },
                "required": ["target", "message_id"],
            },
            argv=lambda a: ["poll-results", a["target"], "--message-id", str(int(a["message_id"]))],
        ),
        ToolSpec(
            name="telegram_open_webapp",
            description=(
                "Request a Telegram Mini App launch URL (button, main, app, or simple mode). "
                "Without execute=true only validates parameters; with execute=true returns the signed URL "
                "directly in stdout without logging or saving it to disk."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": list(WEBAPP_MODES)},
                    "bot": {"type": "string", "description": "Bot @username or user id"},
                    "peer": {"type": "string", "description": "Chat context (@username, chat id, or me)"},
                    "url": {"type": "string", "description": "Mini App http(s) URL (button or simple mode)"},
                    "short_name": {"type": "string", "description": "Bot app short name (app mode)"},
                    "start_param": {"type": "string"},
                    "platform": {"type": "string", "enum": list(WEBAPP_PLATFORMS)},
                    "compact": {"type": "boolean"},
                    "execute": {"type": "boolean", "description": "true: mint signed Mini App URL"},
                },
                "required": ["mode", "bot"],
            },
            argv=lambda a: ["open-webapp", "--mode", a["mode"], "--bot", a["bot"]]
            + (["--peer", a["peer"]] if a.get("peer") else [])
            + (["--url", a["url"]] if a.get("url") else [])
            + (["--short-name", a["short_name"]] if a.get("short_name") else [])
            + (["--start-param", a["start_param"]] if a.get("start_param") else [])
            + (["--platform", a["platform"]] if a.get("platform") else [])
            + (["--compact"] if opt_bool(a, "compact") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
            timeout=120,
        ),
    ]
