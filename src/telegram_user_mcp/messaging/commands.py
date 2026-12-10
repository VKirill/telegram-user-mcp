"""Messaging CLI subcommands and CommandSpec wiring."""
from __future__ import annotations

import argparse
from typing import Any

from telegram_user_mcp.infrastructure.cli import (
    CommandSpec,
    date_arg,
    position_arg,
    positive,
    wait_arg,
)
from telegram_user_mcp.infrastructure.errors import UserError

from .models import WEBAPP_MODES, WEBAPP_PLATFORMS, parse_message_ids
from .services import (
    ButtonService,
    ChatActionsService,
    DraftsService,
    EditService,
    PollsService,
    ReactionsService,
    ReadService,
    RichService,
    ScheduleService,
    SearchService,
    TranscribeService,
    WebAppService,
)


def _message_ids_arg(value: str) -> list[int]:
    try:
        return parse_message_ids(value)
    except UserError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


async def _run_rich(client: Any, args: Any, paths: Any, content: Any) -> None:
    from .gateway import MessagesGateway

    await RichService(MessagesGateway(client), private=paths.private_dir).write(args, content)


async def _run_edit(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await EditService(MessagesGateway(client)).edit(args)


async def _run_click(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await ButtonService(MessagesGateway(client)).click(args)


async def _run_scheduled(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await ScheduleService(MessagesGateway(client)).list(args)


async def _run_unschedule(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await ScheduleService(MessagesGateway(client)).change(args)


async def _run_transcribe(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await TranscribeService(MessagesGateway(client)).transcribe(args)


async def _run_search(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await SearchService(MessagesGateway(client)).search(args)


async def _run_read(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await ReadService(MessagesGateway(client)).read(args)


async def _run_forward(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await ChatActionsService(MessagesGateway(client)).forward(args)


async def _run_delete(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await ChatActionsService(MessagesGateway(client)).delete(args)


async def _run_pin(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await ChatActionsService(MessagesGateway(client)).pin(args)


async def _run_mark_read(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await ChatActionsService(MessagesGateway(client)).mark_read(args)


async def _run_drafts(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await DraftsService(MessagesGateway(client)).list(args)


async def _run_draft_save(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await DraftsService(MessagesGateway(client)).save(args)


async def _run_react(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await ReactionsService(MessagesGateway(client)).react(args)


async def _run_reactions(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await ReactionsService(MessagesGateway(client)).list(args)


async def _run_poll_create(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await PollsService(MessagesGateway(client)).create(args)


async def _run_poll_vote(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await PollsService(MessagesGateway(client)).vote(args)


async def _run_poll_results(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await PollsService(MessagesGateway(client)).results(args)


async def _run_open_webapp(client: Any, args: Any, paths: Any) -> None:
    from .gateway import MessagesGateway

    await WebAppService(MessagesGateway(client)).open(args)


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register messaging subcommands on the root CLI parser."""
    for command in ("rich-send", "rich-edit"):
        p = subparsers.add_parser(
            command,
            help="Native MTProto rich message; dry-run unless --execute",
        )
        p.add_argument("target", help="Chat @username, ID, link, or me; not a post link")
        group = p.add_mutually_exclusive_group(required=True)
        group.add_argument("--markdown-file")
        group.add_argument("--html-file")
        group.add_argument(
            "--markdown-stdin",
            action="store_true",
            help="Read rich Markdown from stdin",
        )
        group.add_argument(
            "--html-stdin",
            action="store_true",
            help="Read rich HTML from stdin",
        )
        p.add_argument("--rtl", action="store_true")
        p.add_argument("--execute", action="store_true", help="Perform the authorized send/edit")
        if command == "rich-send":
            p.add_argument("--silent", action="store_true")
            p.add_argument("--reply-to", type=positive)
            p.add_argument(
                "--random-id",
                type=int,
                help="Reuse the receipt random_id only when retrying the same send",
            )
        else:
            p.add_argument("--message-id", type=positive, required=True)
        p.set_defaults(
            command_spec=CommandSpec(
                name=command,
                flow="messaging",
                run=_run_rich,
                prepare=lambda args, paths: RichService.prepare(args),
            )
        )

    p = subparsers.add_parser(
        "edit",
        help="Edit the text or caption of your own message; dry-run unless --execute",
    )
    p.add_argument("target", help="Chat: @username, ID or me")
    p.add_argument("--message-id", type=positive, required=True)
    p.add_argument(
        "--text",
        required=True,
        help="New text; **bold**, __italic__, ~~strike~~, `code`, [text](url)",
    )
    p.add_argument("--execute", action="store_true")
    p.set_defaults(
        command_spec=CommandSpec(name="edit", flow="messaging", run=_run_edit)
    )

    p = subparsers.add_parser(
        "click",
        help="Press a button under a message and read back the result; dry-run unless --execute",
    )
    p.add_argument("target", help="Chat: @username, chat ID, link, or me")
    p.add_argument("--message-id", type=positive, required=True)
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--text", help="Button text: exact, or a unique part of it")
    which.add_argument(
        "--position",
        type=position_arg,
        help="row,column from the buttons field (0-based)",
    )
    p.add_argument("--share", help="Chat to share for a chat-picker (request_peer) button")
    p.add_argument(
        "--wait",
        type=wait_arg,
        default=2.0,
        help="Seconds to wait for the bot before reading back",
    )
    p.add_argument(
        "--limit",
        type=positive,
        default=10,
        help="Newer messages read back after the press",
    )
    p.add_argument("--execute", action="store_true", help="Really press the button")
    p.set_defaults(
        command_spec=CommandSpec(name="click", flow="messaging", run=_run_click)
    )

    p = subparsers.add_parser("scheduled", help="List scheduled messages of a chat")
    p.add_argument("target", help="@username, chat ID, or me")
    p.set_defaults(
        command_spec=CommandSpec(name="scheduled", flow="messaging", run=_run_scheduled)
    )

    p = subparsers.add_parser(
        "unschedule",
        help="Cancel (or send now) scheduled messages; dry-run unless --execute",
    )
    p.add_argument("target", help="@username, user ID, or me (private chats only)")
    p.add_argument(
        "--id",
        type=positive,
        action="append",
        required=True,
        help="Scheduled message id; repeatable",
    )
    p.add_argument("--send-now", action="store_true", help="Send them now instead of cancelling")
    p.add_argument("--execute", action="store_true")
    p.set_defaults(
        command_spec=CommandSpec(name="unschedule", flow="messaging", run=_run_unschedule)
    )

    p = subparsers.add_parser(
        "transcribe",
        help="Telegram's speech-to-text for a voice or video message",
    )
    p.add_argument("target", help="Chat: @username, chat ID, link, or me")
    p.add_argument("--message-id", type=positive, required=True)
    p.add_argument(
        "--wait",
        type=positive,
        default=90,
        help="Seconds to wait for a pending transcription",
    )
    p.set_defaults(
        command_spec=CommandSpec(
            name="transcribe",
            flow="messaging",
            run=_run_transcribe,
            receive_updates=True,
        )
    )

    p = subparsers.add_parser("search", help="Search messages across every chat at once")
    p.add_argument("query")
    p.add_argument("--limit", type=positive, default=50, help="Maximum matches returned")
    p.add_argument("--only-private", action="store_true", help="One-to-one chats only")
    p.add_argument("--snippet", type=positive, default=400, help="Characters of text per match")
    p.set_defaults(
        command_spec=CommandSpec(name="search", flow="messaging", run=_run_search)
    )

    for command in ("post", "history"):
        p = subparsers.add_parser(command)
        p.add_argument("target", help="t.me link, @username, chat ID, or me")
        if command == "post":
            p.add_argument(
                "--album",
                action="store_true",
                help="Include neighboring messages of the same album",
            )
        else:
            p.add_argument(
                "--limit",
                type=positive,
                default=100,
                help="Maximum messages inspected (not files)",
            )
            p.add_argument("--search")
            p.add_argument("--after", type=date_arg, help="Inclusive; bare dates use UTC")
            p.add_argument("--before", type=date_arg, help="Exclusive; bare dates use UTC")
        p.set_defaults(
            command_spec=CommandSpec(name=command, flow="messaging", run=_run_read)
        )

    p = subparsers.add_parser(
        "forward",
        help="Forward messages between chats; dry-run unless --execute",
    )
    p.add_argument("from_target", help="Source chat: @username, chat ID, link, or me")
    p.add_argument("to_target", help="Destination chat: @username, chat ID, link, or me")
    p.add_argument(
        "--message-ids",
        type=_message_ids_arg,
        required=True,
        help="Comma-separated positive message IDs (max 100)",
    )
    p.add_argument("--silent", action="store_true")
    p.add_argument("--drop-author", action="store_true")
    p.add_argument("--drop-media-captions", action="store_true")
    p.add_argument("--noforwards", action="store_true")
    p.add_argument("--execute", action="store_true")
    p.set_defaults(
        command_spec=CommandSpec(name="forward", flow="messaging", run=_run_forward)
    )

    p = subparsers.add_parser(
        "delete",
        help="Delete messages in a chat; dry-run unless --execute",
    )
    p.add_argument("target", help="Chat: @username, chat ID, link, or me")
    p.add_argument(
        "--message-ids",
        type=_message_ids_arg,
        required=True,
        help="Comma-separated positive message IDs (max 100)",
    )
    p.add_argument(
        "--no-revoke",
        action="store_false",
        dest="revoke",
        default=True,
        help="Delete only for this account when supported",
    )
    p.add_argument("--execute", action="store_true")
    p.set_defaults(
        command_spec=CommandSpec(name="delete", flow="messaging", run=_run_delete)
    )

    p = subparsers.add_parser(
        "pin",
        help="Pin or unpin a message in a chat; dry-run unless --execute",
    )
    p.add_argument("target", help="Chat: @username, chat ID, link, or me")
    p.add_argument("--message-id", type=positive, required=True)
    p.add_argument("--unpin", action="store_true", help="Unpin instead of pinning")
    p.add_argument("--notify", action="store_true", help="Notify chat members")
    p.add_argument("--pm-oneside", action="store_true", help="Pin only for this account in PM")
    p.add_argument("--execute", action="store_true")
    p.set_defaults(
        command_spec=CommandSpec(name="pin", flow="messaging", run=_run_pin)
    )

    p = subparsers.add_parser(
        "mark-read",
        help="Mark chat messages/mentions/reactions as read; dry-run unless --execute",
    )
    p.add_argument("target", help="Chat: @username, chat ID, link, or me")
    p.add_argument("--max-id", type=positive, default=None)
    p.add_argument("--clear-mentions", action="store_true")
    p.add_argument("--clear-reactions", action="store_true")
    p.add_argument("--execute", action="store_true")
    p.set_defaults(
        command_spec=CommandSpec(name="mark-read", flow="messaging", run=_run_mark_read)
    )

    p = subparsers.add_parser("drafts", help="List all cloud message drafts")
    p.set_defaults(
        command_spec=CommandSpec(name="drafts", flow="messaging", run=_run_drafts)
    )

    p = subparsers.add_parser(
        "draft-save",
        help="Save or clear a cloud draft in a chat; dry-run unless --execute",
    )
    p.add_argument("target", help="Chat: @username, chat ID, link, or me")
    p.add_argument("--text", default=None, help="Draft message text")
    p.add_argument("--clear", action="store_true", help="Clear the existing draft")
    p.add_argument("--reply-to", type=positive, default=None)
    p.add_argument("--no-webpage", action="store_true")
    p.add_argument("--execute", action="store_true")
    p.set_defaults(
        command_spec=CommandSpec(name="draft-save", flow="messaging", run=_run_draft_save)
    )

    p = subparsers.add_parser(
        "react",
        help="Set or remove a reaction on a message; dry-run unless --execute",
    )
    p.add_argument("target", help="Chat: @username, chat ID, link, or me")
    p.add_argument("--message-id", type=positive, required=True)
    p.add_argument("--emoji", default=None, help="Reaction emoji")
    p.add_argument("--remove", action="store_true", help="Remove your reaction")
    p.add_argument("--big", action="store_true", help="Send with big animation")
    p.add_argument("--execute", action="store_true")
    p.set_defaults(
        command_spec=CommandSpec(name="react", flow="messaging", run=_run_react)
    )

    p = subparsers.add_parser("reactions", help="List who reacted to a message")
    p.add_argument("target", help="Chat: @username, chat ID, link, or me")
    p.add_argument("--message-id", type=positive, required=True)
    p.add_argument("--emoji", default=None, help="Filter by reaction emoji")
    p.add_argument("--limit", type=positive, default=50)
    p.set_defaults(
        command_spec=CommandSpec(name="reactions", flow="messaging", run=_run_reactions)
    )

    p = subparsers.add_parser(
        "poll-create",
        help="Create a poll or quiz in a chat; dry-run unless --execute",
    )
    p.add_argument("target", help="Chat: @username, chat ID, link, or me")
    p.add_argument("--question", required=True)
    p.add_argument(
        "--option",
        action="append",
        dest="options",
        required=True,
        help="Poll option text; repeat 2-10 times",
    )
    p.add_argument("--multiple-choice", action="store_true")
    p.add_argument("--quiz", action="store_true")
    p.add_argument("--correct-option", type=int, default=None)
    p.add_argument("--public-voters", action="store_true")
    p.add_argument("--silent", action="store_true")
    p.add_argument("--execute", action="store_true")
    p.set_defaults(
        command_spec=CommandSpec(name="poll-create", flow="messaging", run=_run_poll_create)
    )

    p = subparsers.add_parser(
        "poll-vote",
        help="Vote in a poll; dry-run unless --execute",
    )
    p.add_argument("target", help="Chat: @username, chat ID, link, or me")
    p.add_argument("--message-id", type=positive, required=True)
    p.add_argument(
        "--option-index",
        type=int,
        action="append",
        dest="option_indices",
        default=None,
    )
    p.add_argument(
        "--option-text",
        action="append",
        dest="option_texts",
        default=None,
    )
    p.add_argument("--execute", action="store_true")
    p.set_defaults(
        command_spec=CommandSpec(name="poll-vote", flow="messaging", run=_run_poll_vote)
    )

    p = subparsers.add_parser("poll-results", help="Fetch current results for a poll")
    p.add_argument("target", help="Chat: @username, chat ID, link, or me")
    p.add_argument("--message-id", type=positive, required=True)
    p.set_defaults(
        command_spec=CommandSpec(name="poll-results", flow="messaging", run=_run_poll_results)
    )

    p = subparsers.add_parser(
        "open-webapp",
        help="Open a Telegram Mini App (WebView); dry-run unless --execute",
    )
    p.add_argument("--mode", required=True, choices=list(WEBAPP_MODES))
    p.add_argument("--bot", required=True, help="Bot @username or user ID")
    p.add_argument("--peer", default=None, help="Chat context (@username, chat ID, or me)")
    p.add_argument("--url", default=None, help="Mini App URL (button or simple mode)")
    p.add_argument("--short-name", default=None, help="Bot app short name (app mode)")
    p.add_argument("--start-param", default=None)
    p.add_argument("--platform", default="web", choices=list(WEBAPP_PLATFORMS))
    p.add_argument("--compact", action="store_true")
    p.add_argument("--execute", action="store_true")
    p.set_defaults(
        command_spec=CommandSpec(name="open-webapp", flow="messaging", run=_run_open_webapp)
    )
