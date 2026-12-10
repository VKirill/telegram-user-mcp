"""Files CLI subcommands and CommandSpec wiring."""
from __future__ import annotations

import argparse
from typing import Any

from telegram_user_mcp import messaging
from telegram_user_mcp.infrastructure.cli import CommandSpec, date_arg, positive

from .models import MAX_ALBUM
from .services import DownloadService, SendService, validate_send


async def _run_send(client: Any, args: Any, paths: Any, prepared: Any) -> None:
    files, thumb = prepared
    await SendService(
        messaging.MessagesGateway(client),
        private=paths.private_dir,
        outbox=paths.outbox_dir,
    ).send(args, files, thumb)


async def _run_download(client: Any, args: Any, paths: Any) -> None:
    from .gateway import FilesGateway

    gw = messaging.MessagesGateway(client)
    await DownloadService(
        FilesGateway(client),
        gw,
        messaging.ReadService(gw),
    ).download(args)


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register send and download subcommands on the root CLI parser."""
    p = subparsers.add_parser(
        "send",
        help="Send text and/or files to a private chat; dry-run unless --execute",
    )
    p.add_argument("target", help="@username, user ID, or me (private chats only)")
    p.add_argument("--text", help="Message text, or caption of the first file")
    p.add_argument(
        "--file",
        action="append",
        default=[],
        help=f"File inside the outbox; repeat for an album (max {MAX_ALBUM})",
    )
    p.add_argument("--url", help="http(s) URL to fetch into the outbox and send")
    p.add_argument("--thumb", help="Preview image inside the outbox (single file only)")
    p.add_argument("--as-document", action="store_true", help="Send as a file instead of media")
    p.add_argument(
        "--voice",
        action="store_true",
        help="Send one audio file as a voice message (OGG/Opus works best)",
    )
    p.add_argument(
        "--video-note",
        action="store_true",
        help="Send one video file as a round video note (square MP4 works best)",
    )
    p.add_argument(
        "--reply-to",
        type=positive,
        help="Message ID to reply to",
    )
    p.add_argument("--silent", action="store_true")
    p.add_argument(
        "--delete-after",
        action="store_true",
        help="Remove sent outbox files after success",
    )
    p.add_argument(
        "--at",
        type=messaging.schedule_arg,
        help="Schedule: online, +30m, +2h, +3d, or ISO time",
    )
    p.add_argument(
        "--repeat",
        choices=sorted(messaging.REPEAT_PERIODS),
        help="Re-send on this period (Premium; needs --at)",
    )
    p.add_argument("--protect", action="store_true", help="Forbid forwarding and saving")
    p.add_argument("--execute", action="store_true", help="Perform the authorized send")
    p.set_defaults(
        command_spec=CommandSpec(
            name="send-file",
            flow="authorized",
            run=_run_send,
            prepare=lambda args, paths: validate_send(args, paths.outbox_dir),
        )
    )

    dp = subparsers.add_parser("download")
    dp.add_argument("target", help="t.me link, @username, chat ID, or me")
    dp.add_argument(
        "--album",
        action="store_true",
        help="Include neighboring messages of the same album",
    )
    dp.add_argument(
        "--limit",
        type=positive,
        default=100,
        help="Maximum messages inspected (not files)",
    )
    dp.add_argument("--search")
    dp.add_argument("--after", type=date_arg, help="Inclusive; bare dates use UTC")
    dp.add_argument("--before", type=date_arg, help="Exclusive; bare dates use UTC")
    dp.add_argument("--output", required=True)
    dp.set_defaults(
        command_spec=CommandSpec(
            name="download",
            flow="authorized",
            run=_run_download,
        )
    )
