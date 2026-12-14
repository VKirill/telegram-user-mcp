"""MCP tool declarations for Telegram file downloads and uploads."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

from telegram_user_mcp.infrastructure.client_process import (
    ToolContext,
    ToolSpec,
    opt_bool,
    opt_list,
)
from telegram_user_mcp.infrastructure.config import ServerConfig
from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import get_logger
from telegram_user_mcp.infrastructure.outbox import download_dir
from telegram_user_mcp.infrastructure.webhooks import deliver_webhook, validate_webhook_url

_logger = get_logger(__name__)
_DOWNLOAD_TIMEOUT = 1500


def upload_howto(config: ServerConfig) -> str:
    """Return HTTP upload instructions for telegram_send_file."""
    return (
        "First upload the file to the server outbox over HTTP: "
        'curl -fsS -H "Authorization: Bearer $TOKEN" -T ./video.mp4 '
        f"{config.files_url}/video.mp4 ({config.token_hint}), then pass video.mp4 in files. "
        "Or pass a direct http(s) link in url and the server downloads it itself."
    )


def _download_urls(text: str, ctx: ToolContext) -> str:
    """Add a download_url to every JSONL record whose file landed inside the outbox."""
    if ctx.local:
        return text  # records already carry downloaded_to, a local path
    base = os.path.realpath(ctx.config.outbox_dir)
    lines = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            lines.append(line)
            continue
        path = record.get("downloaded_to") if isinstance(record, dict) else None
        if path:
            real = os.path.realpath(path)
            if real.startswith(base + os.sep):
                record["download_url"] = f"{ctx.config.files_url}/{os.path.relpath(real, base)}"
        lines.append(json.dumps(record, ensure_ascii=False))
    return "\n".join(lines)


def _download_argv(a: dict[str, Any], outbox_dir: Path) -> list[str]:
    return (
        ["download", a["target"], "--output", str(download_dir(outbox_dir))]
        + (["--album"] if opt_bool(a, "album") else [])
        + (["--limit", str(a.get("limit", 20))])
        + (["--search", a["search"]] if a.get("search") else [])
    )


def _download_webhook_payload(target: str, text: str, *, local: bool) -> dict[str, Any]:
    """Build a metadata-only download summary payload from JSONL tool output."""
    files_meta: list[dict[str, Any]] = []
    inspected: int | None = None
    downloaded: int | None = None

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        if "downloaded_to" in record:
            raw_path = str(record["downloaded_to"])
            file_info = record.get("file") if isinstance(record.get("file"), dict) else {}
            entry: dict[str, Any] = {
                "name": file_info.get("name") or Path(raw_path).name,
                "size": (
                    record.get("downloaded_bytes")
                    if record.get("downloaded_bytes") is not None
                    else file_info.get("size")
                ),
                "message_id": record.get("id"),
                "chat_id": record.get("chat_id"),
            }
            if record.get("kind") is not None:
                entry["kind"] = record["kind"]
            if "download_url" in record:
                entry["download_url"] = record["download_url"]
            if local:
                entry["downloaded_to"] = raw_path
            files_meta.append(entry)
        elif "downloaded" in record and "inspected" in record:
            inspected = record.get("inspected")
            downloaded = record.get("downloaded")

    return {
        "target": target,
        "inspected": inspected,
        "count": downloaded if downloaded is not None else len(files_meta),
        "files": files_meta,
    }


def _download_handler(
    a: dict[str, Any],
    ctx: ToolContext,
    *,
    deliver_fn: Callable[..., dict[str, Any]] | None = None,
) -> str:
    """Validate optional webhook_url, run download, rewrite URLs, and deliver callback."""
    webhook_url = a.get("webhook_url")
    validated_url: str | None = None
    if webhook_url is not None:
        try:
            validated_url = validate_webhook_url(webhook_url, ctx.config.webhook.allow_hosts)
        except UserError as exc:
            _logger.warning("download webhook rejected error=%s", exc.code or type(exc).__name__)
            raise ValueError(str(exc)) from exc

    argv = _download_argv(a, ctx.config.outbox_dir)
    if validated_url is not None:
        _logger.info("download webhook scheduled event=download.completed")
    text = ctx.runner.run(argv, _DOWNLOAD_TIMEOUT)
    if text.startswith(("Error", "Timeout")):
        return text

    result = _download_urls(text, ctx)
    if validated_url is None:
        return result

    payload = _download_webhook_payload(a["target"], result, local=ctx.local)
    send = deliver_webhook if deliver_fn is None else deliver_fn
    wh = ctx.config.webhook
    try:
        delivery = send(
            validated_url,
            "download.completed",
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
                "download webhook delivered event=%s ok=%s status=%s",
                "download.completed",
                True,
                delivery.get("status_code"),
            )
        else:
            _logger.warning(
                "download webhook failed event=%s ok=%s status=%s error=%s",
                "download.completed",
                False,
                delivery.get("status_code"),
                delivery.get("error"),
            )
    except Exception as exc:
        err_code = exc.code if isinstance(exc, UserError) and exc.code else type(exc).__name__
        _logger.warning("download webhook failed event=%s error=%s", "download.completed", err_code)
        delivery = {
            "event": "download.completed",
            "ok": False,
            "status_code": None,
            "error": err_code,
        }

    return f"{result}\n{json.dumps({'webhook_delivery': delivery}, ensure_ascii=False)}"


def tools(ctx: ToolContext) -> list[ToolSpec]:
    """Return MCP tool specifications for file download and upload."""
    cfg = ctx.config
    howto = upload_howto(cfg)

    dl_http = (
        "Files stay on the server; each record has a download_url: "
        f'curl -fsS -H "Authorization: Bearer $TOKEN" -o file <download_url> ({cfg.token_hint}). '
        "The server deletes old files automatically after a few days."
    )
    dl_local = "Files are saved on this computer: each record has downloaded_to, a local path."
    dl_desc = (
        "Download attachments from one message (post link) or from a chat's latest messages, "
        "including photos, videos and audio inside rich messages. The last line counts what was downloaded. "
        + dl_http
    )
    assert dl_http in dl_desc, "telegram_download"
    dl_local_desc = dl_desc.replace(dl_http, dl_local)

    sf_local = (
        f"First copy the file into the outbox folder {cfg.outbox_dir} on this computer, then pass "
        "its name in files. Or pass a direct http(s) link in url and the server downloads it itself."
    )
    sf_desc = (
        "Send files (video, photo, documents) to any chat the account can write to as the account owner. "
        + howto
        + " Up to 10 files per call (one album), up to 2000 MB each. Can be scheduled (at) and "
        "protected from forwarding (protect). "
        "Without execute=true nothing is sent: it shows the recipient and files to check first."
    )
    assert howto in sf_desc, "telegram_send_file"
    sf_local_desc = sf_desc.replace(howto, sf_local)

    return [
        ToolSpec(
            name="telegram_download",
            description=dl_desc,
            local_description=dl_local_desc,
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Message link, or a chat (@username, id, me)"},
                    "album": {"type": "boolean", "description": "true: take the whole album of that message"},
                    "limit": {"type": "integer", "description": "For a chat: latest messages to inspect (default 20)"},
                    "search": {"type": "string", "description": "For a chat: only messages containing this text"},
                    "webhook_url": {
                        "type": "string",
                        "description": "Optional allowlisted http(s) URL to receive a completion callback",
                    },
                },
                "required": ["target"],
            },
            argv=lambda a: _download_argv(a, cfg.outbox_dir),
            post=_download_urls,
            handler=_download_handler,
            timeout=_DOWNLOAD_TIMEOUT,
        ),
        ToolSpec(
            name="telegram_send_file",
            description=sf_desc,
            local_description=sf_local_desc,
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "@username, chat id, or me"},
                    "files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "File names in the outbox (or paths inside it)",
                    },
                    "url": {"type": "string", "description": "Direct http(s) link to a file, instead of files"},
                    "caption": {"type": "string", "description": "Caption of the first file"},
                    "thumb": {"type": "string", "description": "Preview image from the outbox (single file only)"},
                    "as_document": {"type": "boolean", "description": "true: send as a plain file, no player or preview"},
                    "voice": {
                        "type": "boolean",
                        "description": "true: send one audio file as a voice message (OGG/Opus works best)",
                    },
                    "video_note": {
                        "type": "boolean",
                        "description": "true: send one video file as a round video note",
                    },
                    "reply_to": {"type": "integer", "description": "Message id to reply to"},
                    "silent": {"type": "boolean", "description": "true: no notification sound"},
                    "delete_after": {
                        "type": "boolean",
                        "description": "true: delete the files from the outbox after sending",
                    },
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
                "required": ["target"],
            },
            argv=lambda a: ["send", a["target"]]
            + [x for f in opt_list(a, "files") for x in ("--file", f)]
            + (["--url", a["url"]] if a.get("url") else [])
            + (["--text", a["caption"]] if a.get("caption") else [])
            + (["--thumb", a["thumb"]] if a.get("thumb") else [])
            + (["--as-document"] if opt_bool(a, "as_document") else [])
            + (["--voice"] if opt_bool(a, "voice") else [])
            + (["--video-note"] if opt_bool(a, "video_note") else [])
            + (["--reply-to", str(a["reply_to"])] if a.get("reply_to") is not None else [])
            + (["--silent"] if opt_bool(a, "silent") else [])
            + (["--delete-after"] if opt_bool(a, "delete_after") else [])
            + (["--at", a["at"]] if a.get("at") else [])
            + (["--repeat", a["repeat"]] if a.get("repeat") else [])
            + (["--protect"] if opt_bool(a, "protect") else [])
            + (["--execute"] if opt_bool(a, "execute") else []),
            timeout=1500,
        ),
    ]
