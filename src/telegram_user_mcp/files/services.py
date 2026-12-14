"""File transfer, send, and download services (no direct Telethon imports)."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from telegram_user_mcp import messaging
from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import get_logger
from telegram_user_mcp.infrastructure.outbox import outbox_file
from telegram_user_mcp.infrastructure.output import emit

from .gateway import media_ext, rich_media, voice_attributes
from .models import (
    MAX_ALBUM,
    MAX_FILE_BYTES,
    check_url,
    validate_reply_to,
    validate_send_media_flags,
)

log = get_logger(__name__)


def fetch_url(url: str, outbox: Path) -> Path:
    """Download an http(s) URL into a temporary directory inside outbox."""
    outbox.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = (
        re.sub(r"[^A-Za-z0-9._-]+", "_", Path(urlparse(url).path).name)[-120:].strip("._")
        or "file"
    )
    folder = Path(tempfile.mkdtemp(prefix="url-", dir=outbox))
    dest = folder / name
    total = 0
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "tg-outbox/1.0"})
        with urllib.request.urlopen(request, timeout=60) as response, dest.open("wb") as out:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_FILE_BYTES:
                    raise UserError("URL content exceeds the 2000 MiB Telegram limit")
                out.write(chunk)
    except UserError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise UserError(f"Could not download the URL ({type(exc).__name__})")
    if total == 0:
        shutil.rmtree(folder, ignore_errors=True)
        raise UserError("URL returned an empty file")
    return dest


def validate_send(args: Any, outbox: Path) -> tuple[list[Path], Path | None]:
    """Validate send arguments and resolve outbox file paths before connecting."""
    _entity, message_id, topic = messaging.parse_target(args.target)
    if message_id or topic:
        raise UserError("Use a chat target (@username, ID or me), not a message link")
    files = [outbox_file(outbox, f) for f in args.file]
    if args.url:
        check_url(args.url)
    count = len(files) + (1 if args.url else 0)
    if count > MAX_ALBUM:
        raise UserError(f"At most {MAX_ALBUM} files per send (one album)")
    is_voice = bool(getattr(args, "voice", False))
    is_video_note = bool(getattr(args, "video_note", False))
    as_document = bool(getattr(args, "as_document", False))
    validate_send_media_flags(
        count=count,
        thumb=bool(args.thumb),
        voice=is_voice,
        video_note=is_video_note,
        as_document=as_document,
    )
    reply_to = validate_reply_to(getattr(args, "reply_to", None))
    thumb = outbox_file(outbox, args.thumb) if args.thumb else None
    if not count and not (args.text or "").strip():
        raise UserError("Nothing to send: pass --text and/or files")
    if getattr(args, "repeat", None):
        if getattr(args, "at", None) in (None, messaging.WHEN_ONLINE):
            raise UserError("--repeat needs --at with the first send time")
        if count > 1:
            raise UserError("Telegram repeats only a single message, not an album")
    log.debug(
        "send validated files=%d video_note=%s reply_to=%s",
        count,
        is_video_note,
        reply_to,
    )
    return files, thumb


class SendService:
    """Send text and/or outbox files to any writable chat with dry-run and receipts."""

    def __init__(self, messages: Any, private: Path, outbox: Path) -> None:
        self._messages = messages
        self._private = private
        self._outbox = outbox

    async def send(self, args: Any, files: list[Path], thumb: Path | None) -> None:
        """Execute or dry-run a send to any writable chat."""
        peer, _, _ = await self._messages.resolve(args.target)
        recipient = await self._messages.get_entity(peer)
        title = getattr(recipient, "title", None)
        full_name = (
            " ".join(
                filter(
                    None,
                    (
                        getattr(recipient, "first_name", None),
                        getattr(recipient, "last_name", None),
                    ),
                )
            )
            or None
        )
        who = dict(
            id=recipient.id,
            type=type(recipient).__name__,
            username=getattr(recipient, "username", None),
            bot=bool(getattr(recipient, "bot", False)),
            name=title or full_name,
        )
        text = args.text or ""
        is_video_note = bool(getattr(args, "video_note", False))
        reply_to = getattr(args, "reply_to", None)
        planned = [dict(name=f.name, size=f.stat().st_size) for f in files]
        if args.url:
            planned.append(dict(url=args.url))
        if not args.execute:
            log.info("send dry run files=%d", len(planned))
            emit(
                dict(
                    operation="send",
                    dry_run=True,
                    recipient=who,
                    files=planned,
                    text_chars=len(text),
                    thumb=thumb.name if thumb else None,
                    video_note=is_video_note,
                    reply_to=reply_to,
                    scheduled_for=messaging.schedule_label(args.at),
                    repeat=args.repeat,
                    protect=args.protect,
                    note="Nothing was sent. Check the recipient, then repeat with execute: true (--execute on the command line).",
                )
            )
            return

        fetched = fetch_url(args.url, self._outbox) if args.url else None
        if fetched:
            files = files + [fetched]
        receipts = self._private / "send-receipts"
        receipts.mkdir(mode=0o700, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="send-", suffix=".json", dir=receipts)
        os.close(fd)
        receipt = Path(name)
        record: dict[str, Any] = dict(
            operation="send",
            recipient=who,
            status="pending",
            files=[dict(name=f.name, size=f.stat().st_size) for f in files],
            text_chars=len(text),
            video_note=is_video_note,
            reply_to=reply_to,
        )
        receipt.write_text(json.dumps(record, ensure_ascii=False))
        overrides: dict[str, Any] = {}
        if args.protect:
            overrides["noforwards"] = True
        if args.repeat:
            overrides["schedule_repeat_period"] = messaging.REPEAT_PERIODS[args.repeat]
        schedule = args.at
        record.update(
            scheduled_for=messaging.schedule_label(schedule),
            repeat=args.repeat,
            protect=args.protect,
        )
        try:
            with self._messages.send_overrides(overrides):
                if not files:
                    result = await self._messages.send_message(
                        peer,
                        text,
                        reply_to=reply_to,
                        silent=args.silent or None,
                        schedule=schedule,
                    )
                elif len(files) == 1:
                    is_voice = bool(getattr(args, "voice", False))
                    result = await self._messages.send_file(
                        peer,
                        str(files[0]),
                        caption=text or None,
                        force_document=args.as_document,
                        supports_streaming=not args.as_document,
                        thumb=str(thumb) if thumb else None,
                        voice_note=is_voice,
                        video_note=is_video_note,
                        reply_to=reply_to,
                        silent=args.silent or None,
                        schedule=schedule,
                        attributes=voice_attributes(files[0]) if is_voice else None,
                    )
                else:
                    result = await self._messages.send_file(
                        peer,
                        [str(f) for f in files],
                        caption=[text] + [""] * (len(files) - 1),
                        force_document=args.as_document,
                        supports_streaming=not args.as_document,
                        reply_to=reply_to,
                        silent=args.silent or None,
                        schedule=schedule,
                    )
        except Exception as exc:
            log.warning("send failed_or_unknown error=%s", type(exc).__name__)
            record.update(status="failed_or_unknown", error=type(exc).__name__)
            receipt.write_text(json.dumps(record, ensure_ascii=False))
            emit(
                dict(
                    operation="send",
                    status="failed_or_unknown",
                    receipt=str(receipt),
                    retry_note="Check the chat before retrying: the message may have been delivered",
                )
            )
            raise

        sent = result if isinstance(result, list) else [result]
        record.update(status="accepted", message_ids=[m.id for m in sent])
        receipt.write_text(json.dumps(record, ensure_ascii=False))
        checks = []
        for m in sent:
            f = getattr(m, "file", None)
            checks.append(
                dict(
                    message_id=m.id,
                    chat_id=getattr(m, "chat_id", None),
                    date=getattr(m, "date", None),
                    kind=(
                        "voice"
                        if getattr(m, "voice", None)
                        else "video_note"
                        if getattr(m, "video_note", None)
                        else "video"
                        if getattr(m, "video", None)
                        else "gif"
                        if getattr(m, "gif", None)
                        else "photo"
                        if getattr(m, "photo", None)
                        else "document"
                        if getattr(m, "document", None)
                        else "text"
                    ),
                    file=(
                        None
                        if not f
                        else dict(
                            name=f.name,
                            size=f.size,
                            mime_type=f.mime_type,
                            duration=getattr(f, "duration", None),
                        )
                    ),
                    protected=bool(getattr(m, "noforwards", False)) or None,
                    repeat_seconds=getattr(m, "schedule_repeat_period", None),
                )
            )
        status = "verified"
        if schedule:
            pending = {x.id for x in await self._messages.scheduled(peer)}
            status = "scheduled" if any(m.id in pending for m in sent) else "sent_now"
        record.update(status=status, messages=checks)
        if args.protect and not all(c["protected"] for c in checks):
            record["warning"] = (
                "Telegram did not keep forwarding protection on this message "
                "(it never does in Saved Messages)"
            )
        removed = []
        if fetched:
            shutil.rmtree(fetched.parent, ignore_errors=True)
            removed.append(fetched.name)
        if args.delete_after:
            for f in files:
                if f != fetched and f.exists():
                    f.unlink()
                    removed.append(f.name)
            if thumb and thumb.exists():
                thumb.unlink()
        record["removed_from_outbox"] = removed
        receipt.write_text(json.dumps(record, ensure_ascii=False, default=str, indent=2))
        log.info(
            "send executed status=%s messages=%d files=%d video_note=%s",
            status,
            len(sent),
            len(files),
            is_video_note,
        )
        emit(dict(record, receipt=str(receipt)))


class DownloadService:
    """Download regular and rich-media attachments into unique output directories."""

    def __init__(self, files: Any, messages: Any, reader: Any) -> None:
        self._files = files
        self._messages = messages
        self._reader = reader

    async def download_record(self, m: Any, out: Path) -> dict[str, Any]:
        """Download a message's primary attachment and write message.json."""
        record = messaging.message_record(m)
        folder = Path(tempfile.mkdtemp(prefix=f"{m.chat_id}_{m.id}_", dir=out))
        ext = m.file.ext or ""
        if not re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", ext):
            ext = ".bin"
        partial = folder / ("media" + ext + ".partial")
        result = await self._files.download_media(m, file=str(partial))
        if not result:
            raise UserError("Telegram did not return a downloadable file")
        actual = Path(result)
        if m.file.size is not None and actual.stat().st_size != m.file.size:
            raise UserError("Downloaded size differs from Telegram metadata; partial file retained")
        final = folder / ("media" + ext)
        actual.rename(final)
        record["downloaded_to"] = str(final)
        record["downloaded_bytes"] = final.stat().st_size
        (folder / "message.json").write_text(
            json.dumps(record, ensure_ascii=False, default=str, indent=2)
        )
        return record

    async def download_rich_record(
        self, m: Any, index: int, kind: str, media: Any, out: Path
    ) -> dict[str, Any]:
        """Download an embedded rich-media attachment and write message.json."""
        folder = Path(tempfile.mkdtemp(prefix=f"{m.chat_id}_{m.id}_rich{index}_", dir=out))
        final = folder / ("media" + media_ext(kind, media))
        partial = final.with_name(final.name + ".partial")
        result = await self._files.download_media(media, file=str(partial))
        if not result:
            raise UserError("Telegram did not return a downloadable file")
        Path(result).rename(final)
        record = dict(
            id=m.id,
            chat_id=m.chat_id,
            date=m.date,
            text=messaging.message_text(m)[:300],
            rich_file=index,
            kind=kind,
            downloaded_to=str(final),
            downloaded_bytes=final.stat().st_size,
        )
        (folder / "message.json").write_text(
            json.dumps(record, ensure_ascii=False, default=str, indent=2)
        )
        return record

    async def download(self, args: Any) -> None:
        """Download all attachments from selected messages into args.output."""
        out = Path(args.output).expanduser().resolve()
        out.mkdir(parents=True, exist_ok=True)
        inspected = downloaded = 0
        async for m in self._reader.select(args):
            inspected += 1
            peer = getattr(m, "peer_id", None) or getattr(m, "chat_id", None) or args.target
            await self._messages.complete_rich(peer, m)
            if m.file:
                emit(await self.download_record(m, out))
                downloaded += 1
            for i, (kind, media) in enumerate(rich_media(m), 1):
                emit(await self.download_rich_record(m, i, kind, media, out))
                downloaded += 1
        log.info("download saved=%d", downloaded)
        emit(
            dict(
                inspected=inspected,
                downloaded=downloaded,
                note=None if downloaded else "No attachments in the inspected messages",
            )
        )
