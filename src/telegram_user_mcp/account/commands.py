"""Account CLI subcommands and CommandSpec wiring."""
from __future__ import annotations

import argparse
from typing import Any

from telegram_user_mcp import messaging
from telegram_user_mcp.infrastructure.cli import CommandSpec, positive
from telegram_user_mcp.infrastructure.telegram.client import create_client

from .services import (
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


async def _run_topics(client: Any, args: Any, paths: Any) -> None:
    from .gateway import AccountGateway

    await TopicsService(
        AccountGateway(client),
        messaging.MessagesGateway(client),
    ).list(args.target, query=args.query, limit=args.limit)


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
    topics_parser = subparsers.add_parser("topics")
    topics_parser.add_argument("target", help="t.me link, @username, or chat ID of a forum")
    topics_parser.add_argument("--query", default=None, help="Filter topics by title substring")
    topics_parser.add_argument("--limit", type=positive, default=50)
    topics_parser.set_defaults(
        command_spec=CommandSpec(name="topics", flow="authorized", run=_run_topics)
    )
