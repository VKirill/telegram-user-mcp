"""MCP tool declarations for Telegram file downloads and uploads."""
from __future__ import annotations

import json
import os

from telegram_user_mcp.infrastructure.client_process import ToolContext, ToolSpec
from telegram_user_mcp.infrastructure.config import ServerConfig
from telegram_user_mcp.infrastructure.outbox import download_dir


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
        "Send files (video, photo, documents) to a private chat as the account owner. "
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
                },
                "required": ["target"],
            },
            argv=lambda a: ["download", a["target"], "--output", str(download_dir(cfg.outbox_dir))]
            + (["--album"] if a.get("album") else [])
            + (["--limit", str(a.get("limit", 20))])
            + (["--search", a["search"]] if a.get("search") else []),
            post=_download_urls,
            timeout=1500,
        ),
        ToolSpec(
            name="telegram_send_file",
            description=sf_desc,
            local_description=sf_local_desc,
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "@username, user id, or me"},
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
            + [x for f in (a.get("files") or []) for x in ("--file", f)]
            + (["--url", a["url"]] if a.get("url") else [])
            + (["--text", a["caption"]] if a.get("caption") else [])
            + (["--thumb", a["thumb"]] if a.get("thumb") else [])
            + (["--as-document"] if a.get("as_document") else [])
            + (["--voice"] if a.get("voice") else [])
            + (["--silent"] if a.get("silent") else [])
            + (["--delete-after"] if a.get("delete_after") else [])
            + (["--at", a["at"]] if a.get("at") else [])
            + (["--repeat", a["repeat"]] if a.get("repeat") else [])
            + (["--protect"] if a.get("protect") else [])
            + (["--execute"] if a.get("execute") else []),
            timeout=1500,
        ),
    ]
