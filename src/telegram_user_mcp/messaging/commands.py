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

from .services import (
    ButtonService,
    EditService,
    ReadService,
    RichService,
    ScheduleService,
    SearchService,
    TranscribeService,
)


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
