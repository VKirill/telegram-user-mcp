"""Client CLI composition root."""
from __future__ import annotations

import argparse
import asyncio
import os
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from telegram_user_mcp import account
from telegram_user_mcp.account import commands as account_commands
from telegram_user_mcp.infrastructure.cli import DONE, CommandSpec
from telegram_user_mcp.infrastructure.config import ClientPaths, client_paths
from telegram_user_mcp.infrastructure.errors import UserError, error_payload
from telegram_user_mcp.infrastructure.logging import configure_logging, get_logger
from telegram_user_mcp.infrastructure.output import emit
from telegram_user_mcp.infrastructure.telegram.client import (
    create_client,
    ensure_private_dir,
    session_lock,
)
from telethon import errors

from telegram_user_mcp.export import commands as export_commands
from telegram_user_mcp.files import commands as files_commands
from telegram_user_mcp.infrastructure.telegram.rpc_errors import rpc_code
from telegram_user_mcp.messaging import commands as messaging_commands


def build_parser() -> argparse.ArgumentParser:
    """Build the client CLI argument parser."""
    parser = argparse.ArgumentParser(prog="tg.py")
    sub = parser.add_subparsers(dest="command", required=True)
    account_commands.register(sub)
    messaging_commands.register(sub)
    files_commands.register(sub)
    export_commands.register(sub)
    return parser


async def _execute(
    spec: CommandSpec,
    args: argparse.Namespace,
    paths: ClientPaths,
    prepared: Any,
) -> None:
    if spec.flow == "custom":
        if spec.prepare is not None:
            await spec.run(args, paths, prepared)
        else:
            await spec.run(args, paths)
        return
    api_id, api_hash = account.require_api_credentials(paths)
    client = create_client(
        paths,
        api_id,
        api_hash,
        receive_updates=spec.receive_updates,
    )
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise UserError("Account is not authorized; complete login first")
        if spec.prepare is not None:
            await spec.run(client, args, paths, prepared)
        else:
            await spec.run(client, args, paths)
    finally:
        await client.disconnect()


def main(
    argv: list[str] | None = None,
    launcher_dir: str | Path | None = None,
) -> int:
    """Run the client CLI and return a process exit code."""
    os.umask(0o077)
    configure_logging()
    log = get_logger(__name__)
    parser = build_parser()
    args = parser.parse_args(argv)
    if (
        getattr(args, "after", None)
        and getattr(args, "before", None)
        and args.after >= args.before
    ):
        parser.error("--after must precede --before")

    paths = client_paths(launcher_dir=launcher_dir)
    ensure_private_dir(paths)
    spec: CommandSpec = args.command_spec
    start = time.monotonic()
    log.debug("command %s start", args.command)
    code = 0
    try:
        prepared = spec.prepare(args, paths) if spec.prepare is not None else None
        if prepared is DONE:
            return 0
        if (
            isinstance(prepared, dict)
            and prepared.get("dry_run")
            and not getattr(args, "execute", False)
        ):
            emit(prepared)
            return 0

        lock_ctx = session_lock(paths) if spec.lock else nullcontext()
        with lock_ctx:
            asyncio.run(_execute(spec, args, paths, prepared))
    except errors.FloodWaitError as exc:
        log.warning("flood wait %ds", exc.seconds)
        emit({"error": "FloodWaitError", "retry_after_seconds": exc.seconds})
        code = 2
    except errors.RPCError as exc:
        emit({"error": rpc_code(exc), "detail": "Telegram refused the request"})
        code = 1
    except (UserError, ValueError, OSError) as exc:
        emit(error_payload(exc))
        code = 1
    except Exception as exc:
        log.debug("command %s failed error=%s", args.command, type(exc).__name__)
        emit(error_payload(exc))
        code = 1
    finally:
        log.debug("command %s exit=%d in %.2fs", args.command, code, time.monotonic() - start)
    return code
