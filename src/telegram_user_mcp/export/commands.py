"""Client CLI registration and handler for chat export."""
from __future__ import annotations

import argparse
import os
import signal
from datetime import datetime, timezone
from typing import Any

from telegram_user_mcp import account
from telegram_user_mcp.export.models import MEDIA_KINDS, media_filter
from telegram_user_mcp.export.services import ExportJob, ExportService, deliver_export_webhook
from telegram_user_mcp.files import FilesGateway
from telegram_user_mcp.infrastructure.cli import CommandSpec, date_arg, positive
from telegram_user_mcp.infrastructure.config import ClientPaths, webhook_config
from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.output import emit
from telegram_user_mcp.infrastructure.telegram.client import create_client, memory_session
from telegram_user_mcp.messaging import MessagesGateway


def _notify_export_webhook(job: ExportJob, args: argparse.Namespace, paths: ClientPaths) -> None:
    webhook_url = getattr(args, "webhook_url", None)
    if not webhook_url:
        return
    wh = webhook_config(root=paths.stack_dir)
    history_path = (
        wh.history_file
        if os.environ.get("TG_WEBHOOK_HISTORY_FILE") or os.environ.get("TG_PRIVATE_DIR")
        else (paths.private_dir / "webhook-deliveries.jsonl")
    )
    deliver_export_webhook(
        job,
        webhook_url,
        webhook_cfg=wh,
        outbox_dir=paths.outbox_dir,
        history_path=history_path,
        public_files_url=getattr(args, "public_files_url", None),
    )


async def run_export(args: argparse.Namespace, paths: ClientPaths) -> None:
    """Run a detached chat export job without holding the session lock."""
    holder: dict[str, Any] = {"cancelled": False, "service": None}

    def on_sigterm(*_: Any) -> None:
        holder["cancelled"] = True
        if holder["service"] is not None:
            holder["service"].cancel()

    signal.signal(signal.SIGTERM, on_sigterm)
    job = ExportJob(args.job_dir)
    job.save(force=True)
    try:
        api_id, api_hash = account.api_credentials(paths.private_dir)
        client = create_client(
            paths,
            api_id,
            api_hash,
            session=memory_session(paths.private_dir),
            receive_updates=bool(args.transcribe),
            flood_sleep_threshold=900,
            request_retries=5,
            connection_retries=10,
            auto_reconnect=True,
        )
        await client.connect()
    except Exception as exc:
        job.save(
            force=True,
            status="failed",
            error=str(exc) if isinstance(exc, UserError) else type(exc).__name__,
            finished_at=datetime.now(timezone.utc),
        )
        _notify_export_webhook(job, args, paths)
        raise

    service = ExportService(MessagesGateway(client), FilesGateway(client), job)
    try:
        if not await client.is_user_authorized():
            raise UserError("Account is not authorized; complete login first")
        holder["service"] = service
        if holder["cancelled"]:
            service.cancel()
        state = await service.run(args)
    except Exception as exc:
        state = service.fail(exc)
    finally:
        await client.disconnect()

    _notify_export_webhook(job, args, paths)
    emit(state)
    if state.get("status") == "failed":
        raise UserError(state.get("error") or "Export failed")


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the export CLI subcommand."""
    p = sub.add_parser("export", help="Export a whole chat: result.json + attachments (+ zip)")
    p.add_argument("target", help="@username, t.me chat link, chat ID, or me")
    p.add_argument("--job-dir", required=True, help="Folder for result.json, files/, progress.json, export.zip")
    p.add_argument(
        "--media",
        type=media_filter,
        default=media_filter("all"),
        help="all (default), none, or a comma list: " + ",".join(MEDIA_KINDS),
    )
    p.add_argument("--max-file-mb", type=positive, help="Skip attachments larger than this")
    p.add_argument("--after", type=date_arg, help="Inclusive; bare dates use UTC")
    p.add_argument("--before", type=date_arg, help="Exclusive; bare dates use UTC")
    p.add_argument("--no-archive", dest="archive", action="store_false", help="Do not build export.zip")
    p.add_argument("--keep-files", action="store_true", help="Keep files/ next to export.zip")
    p.add_argument(
        "--transcribe",
        action="store_true",
        help="Add Telegram's transcription of voice and video messages",
    )
    p.add_argument(
        "--webhook-url",
        help="Optional allowlisted http(s) URL for export completion callback",
    )
    p.add_argument(
        "--public-files-url",
        help="Base public /files URL for archive_url and result_url in webhook payloads",
    )
    p.set_defaults(command_spec=CommandSpec(name="export", flow="custom", lock=False, run=run_export))
