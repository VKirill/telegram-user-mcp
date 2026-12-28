"""Account CLI subcommands and CommandSpec wiring."""
from __future__ import annotations

import argparse
from typing import Any

from telegram_user_mcp import messaging
from telegram_user_mcp.infrastructure.cli import CommandSpec, positive
from telegram_user_mcp.infrastructure.telegram.client import create_client

from .services import (
    ChatManagementService,
    DialogsService,
    FoldersService,
    InfoService,
    LoginService,
    StatusService,
    TopicsService,
)


async def _run_status(args: Any, paths: Any) -> None:
    await StatusService().status(paths, create_client)


async def _run_login(args: Any, paths: Any) -> None:
    await LoginService().run_interactive(paths, create_client)


async def _run_login_step(args: Any, paths: Any) -> None:
    await LoginService().run_step(args.command, paths, create_client)


async def _run_dialogs(client: Any, args: Any, paths: Any) -> None:
    from .gateway import AccountGateway

    await DialogsService(AccountGateway(client)).list(args.limit)


async def _run_info(client: Any, args: Any, paths: Any) -> None:
    from .gateway import AccountGateway

    await InfoService(AccountGateway(client)).info(args.target)


async def _run_folders(client: Any, args: Any, paths: Any) -> None:
    from .gateway import AccountGateway

    await FoldersService(AccountGateway(client)).list()


async def _run_folder_assign(client: Any, args: Any, paths: Any) -> None:
    from .gateway import AccountGateway

    await FoldersService(AccountGateway(client)).assign(
        args.target,
        args.folder,
        remove_from_others=not args.keep_others,
        execute=bool(args.execute),
        messages_gw=messaging.MessagesGateway(client),
    )


async def _run_archive(client: Any, args: Any, paths: Any) -> None:
    from .gateway import AccountGateway

    await FoldersService(AccountGateway(client)).archive(
        list(args.targets),
        unarchive=bool(args.unarchive),
        execute=bool(args.execute),
        messages_gw=messaging.MessagesGateway(client),
    )


async def _run_topics(client: Any, args: Any, paths: Any) -> None:
    from .gateway import AccountGateway

    await TopicsService(
        AccountGateway(client),
        messaging.MessagesGateway(client),
    ).list(args.target, query=args.query, limit=args.limit)


async def _run_create_chat(client: Any, args: Any, paths: Any) -> None:
    from .gateway import AccountGateway

    await ChatManagementService(AccountGateway(client)).create(
        args.title,
        args.kind,
        about=args.about,
        username=args.username,
        forum=bool(args.forum),
        execute=bool(args.execute),
    )


async def _run_edit_chat(client: Any, args: Any, paths: Any) -> None:
    from .gateway import AccountGateway

    await ChatManagementService(AccountGateway(client)).edit(
        args.target,
        title=args.title,
        about=args.about,
        photo=args.photo,
        export_invite=bool(args.export_invite),
        outbox_dir=paths.outbox_dir,
        execute=bool(args.execute),
        messages_gw=messaging.MessagesGateway(client),
    )


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register account subcommands on the root CLI parser."""
    subparsers.add_parser("status").set_defaults(
        command_spec=CommandSpec(name="status", flow="custom", run=_run_status)
    )
    for command in ("login-start", "login-code", "login-password"):
        subparsers.add_parser(command).set_defaults(
            command_spec=CommandSpec(name=command, flow="custom", run=_run_login_step)
        )
    subparsers.add_parser(
        "login",
        help="Interactive login in your own terminal: asks for API credentials, code and password",
    ).set_defaults(
        command_spec=CommandSpec(name="login", flow="custom", run=_run_login)
    )
    dialogs_parser = subparsers.add_parser("dialogs")
    dialogs_parser.add_argument("--limit", type=positive, default=30)
    dialogs_parser.set_defaults(
        command_spec=CommandSpec(name="dialogs", flow="authorized", run=_run_dialogs)
    )
    info_parser = subparsers.add_parser("info")
    info_parser.add_argument("target", help="t.me link, @username, chat ID, or me")
    info_parser.set_defaults(
        command_spec=CommandSpec(name="info", flow="authorized", run=_run_info)
    )
    subparsers.add_parser("folders").set_defaults(
        command_spec=CommandSpec(name="folders", flow="authorized", run=_run_folders)
    )
    fassign_parser = subparsers.add_parser("folder-assign")
    fassign_parser.add_argument("target", help="t.me link, @username, or chat ID")
    fassign_parser.add_argument("--folder", required=True, help="Target folder title or numeric ID")
    fassign_parser.add_argument("--keep-others", action="store_true", help="Keep chat in other folders too")
    fassign_parser.add_argument("--execute", action="store_true", help="Apply change (dry-run by default)")
    fassign_parser.set_defaults(
        command_spec=CommandSpec(name="folder-assign", flow="authorized", run=_run_folder_assign)
    )
    arch_parser = subparsers.add_parser("archive")
    arch_parser.add_argument("targets", nargs="+", help="One or more @username, link, or chat IDs")
    arch_parser.add_argument("--unarchive", action="store_true", help="Move back from Archive to All Chats")
    arch_parser.add_argument("--execute", action="store_true", help="Apply change (dry-run by default)")
    arch_parser.set_defaults(
        command_spec=CommandSpec(name="archive", flow="authorized", run=_run_archive)
    )
    topics_parser = subparsers.add_parser("topics")
    topics_parser.add_argument("target", help="t.me link, @username, or chat ID of a forum")
    topics_parser.add_argument("--query", default=None, help="Filter topics by title substring")
    topics_parser.add_argument("--limit", type=positive, default=50)
    topics_parser.set_defaults(
        command_spec=CommandSpec(name="topics", flow="authorized", run=_run_topics)
    )
    create_parser = subparsers.add_parser("create-chat")
    create_parser.add_argument("title", help="Channel or group title")
    create_parser.add_argument("--kind", choices=("channel", "group"), default="channel")
    create_parser.add_argument("--about", default="", help="Optional description (up to 255 chars)")
    create_parser.add_argument("--username", default=None, help="Optional public @username")
    create_parser.add_argument("--forum", action="store_true", help="Enable forum topics (groups only)")
    create_parser.add_argument("--execute", action="store_true", help="Actually create (dry-run by default)")
    create_parser.set_defaults(
        command_spec=CommandSpec(name="create-chat", flow="authorized", run=_run_create_chat)
    )
    edit_parser = subparsers.add_parser("edit-chat")
    edit_parser.add_argument("target", help="t.me link, @username, or chat ID")
    edit_parser.add_argument("--title", default=None, help="New channel or group title")
    edit_parser.add_argument("--about", default=None, help="New description (up to 255 chars)")
    edit_parser.add_argument("--photo", default=None, help="Profile photo file name in the outbox")
    edit_parser.add_argument("--export-invite", action="store_true", help="Return or create primary invite link")
    edit_parser.add_argument("--execute", action="store_true", help="Actually update (dry-run by default)")
    edit_parser.set_defaults(
        command_spec=CommandSpec(name="edit-chat", flow="authorized", run=_run_edit_chat)
    )
