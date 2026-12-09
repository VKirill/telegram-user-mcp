"""Messaging domain services with dependency-injected gateway."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..infrastructure.errors import UserError
from ..infrastructure.output import emit
from ..infrastructure.telegram.rpc_errors import rpc_code
from .models import (
    RICH_TEXT_LIMIT,
    WHEN_ONLINE,
    button_kind,
    message_text,
    pick_button,
    rich_text,
    schedule_label,
    validate_rich_target,
)

log = logging.getLogger(__name__)


class ReadService:
    """Select and read messages from a chat or channel without downloading media."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    async def select(self, args: Any):
        """Yield messages matching the target, post/album, or history filter."""
        peer, message_id, topic = await self._gateway.resolve(args.target)
        if args.command == "post" or (args.command == "download" and message_id):
            if not message_id:
                raise UserError("A link to a specific message is required")
            m = await self._gateway.get_messages(peer, ids=message_id)
            if not m:
                raise UserError("Message unavailable or deleted")
            if getattr(args, "album", False) and m.grouped_id:
                neighbors = await self._gateway.get_messages(
                    peer, ids=list(range(max(1, m.id - 20), m.id + 21))
                )
                for item in sorted(
                    (x for x in neighbors if x and x.grouped_id == m.grouped_id),
                    key=lambda x: x.id,
                ):
                    yield item
            else:
                yield m
            return
        if message_id and not topic:
            raise UserError("For history use a chat link; for one message use post/download")
        kwargs: dict[str, Any] = dict(
            limit=args.limit,
            search=getattr(args, "search", None) or None,
        )
        if topic:
            kwargs["reply_to"] = topic
        if getattr(args, "before", None):
            kwargs["offset_date"] = args.before
        async for m in self._gateway.iter_messages(peer, **kwargs):
            if getattr(args, "after", None) and m.date < args.after:
                break
            yield m

    async def read(self, args: Any) -> None:
        """Emit message records."""
        async for m in self.select(args):
            await self._gateway.complete_rich(None, m)
            emit(self._gateway.message_record(m))


class SearchService:
    """Search messages across dialogs."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    async def search(self, args: Any) -> None:
        """Emit matching message snippets and a summary count."""
        scan = args.limit * 8 if args.only_private else args.limit
        found = 0
        async for msg in self._gateway.iter_messages(None, search=args.query, limit=scan):
            if args.only_private and not msg.is_private:
                continue
            await self._gateway.complete_rich(None, msg)
            chat = msg.chat
            name = (
                getattr(chat, "title", None)
                or getattr(chat, "username", None)
                or " ".join(
                    filter(
                        None,
                        (getattr(chat, "first_name", None), getattr(chat, "last_name", None)),
                    )
                )
                or None
            )
            emit(
                dict(
                    chat_id=msg.chat_id,
                    chat=name,
                    is_private=bool(msg.is_private),
                    message_id=msg.id,
                    date=msg.date.isoformat(),
                    text=(msg.text or rich_text(getattr(msg, "rich_message", None)))[: args.snippet],
                )
            )
            found += 1
            if found >= args.limit:
                break
        emit(dict(query=args.query, found=found))


class EditService:
    """Edit the text or caption of one of the account's own messages."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    async def edit(self, args: Any) -> None:
        """Preview or execute a message edit."""
        peer, _, _ = await self._gateway.resolve(args.target)
        m = await self._gateway.get_messages(peer, ids=args.message_id)
        if not m:
            raise UserError("Message unavailable or deleted")
        if not m.out:
            raise UserError("Only messages sent by this account can be edited")
        if getattr(m, "rich_message", None) is not None:
            raise UserError("This is a rich message: edit it with rich-edit")
        kind = "caption" if self._gateway.has_attachment(m) else "text"
        record = dict(
            operation="edit",
            message_id=m.id,
            chat_id=m.chat_id,
            edits=kind,
            attachment=self._gateway.media_kind(m) if kind == "caption" else None,
            old_text=m.raw_text,
            new_chars=len(args.text),
        )
        if not args.execute:
            log.debug("dry run %s", "edit")
            emit(
                dict(
                    record,
                    dry_run=True,
                    note="Nothing changed. Check the message, then repeat with execute: true (--execute on the command line).",
                )
            )
            return
        await self._gateway.edit_message(peer, m.id, args.text, link_preview=False)
        after = await self._gateway.get_messages(peer, ids=m.id)
        record.update(
            status="verified" if after and after.raw_text.strip() else "accepted_unverified",
            text=after.raw_text if after else None,
            attachment_kept=self._gateway.has_attachment(after) if kind == "caption" else None,
        )
        log.info("edit executed message_id=%d", m.id)
        emit(record)


class ButtonService:
    """Press an inline or reply-keyboard button under a message."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    async def click(self, args: Any) -> None:
        """Preview or execute a button press and read back any bot response."""
        peer, _, _ = await self._gateway.resolve(args.target)
        m = await self._gateway.get_messages(peer, ids=args.message_id)
        if not m:
            raise UserError("Message unavailable or deleted")
        row, column, button = pick_button(m, args.text, args.position)
        record: dict[str, Any] = dict(
            operation="click",
            chat_id=m.chat_id,
            message_id=m.id,
            row=row,
            column=column,
            button=self._gateway.button_record(button),
        )
        if not args.execute:
            log.debug("dry run %s", "click")
            emit(
                dict(
                    record,
                    dry_run=True,
                    buttons=self._gateway.buttons_of(m),
                    note="Nothing pressed. Repeat with execute: true (--execute on the command line).",
                )
            )
            return
        kind = record["button"]["kind"]
        if kind == "callback":
            answer = await self._gateway.bot_callback(peer, m.id, button.type.data)
            if answer is None:
                record["answer"] = None
                record["note"] = "The bot did not answer the press in time; its reply may still come"
            else:
                record["answer"] = answer
        elif kind == "text":
            sent = await self._gateway.send_message(peer, button.text, parse_mode=None)
            record["sent_message_id"] = sent.id
        elif kind == "request_peer":
            if not args.share:
                raise UserError(
                    "This button asks to pick a chat: pass share (the chat @username, link or id)"
                )
            shared, _, _ = await self._gateway.resolve(args.share)
            await self._gateway.send_requested_peer(
                peer, m.id, button.type.button_id, shared
            )
            record["shared"] = args.share
        elif kind == "url":
            record["note"] = "A link button only opens its url; nothing was sent"
        else:
            raise UserError(f"Buttons of kind {kind} are not supported")
        await asyncio.sleep(args.wait)
        after = await self._gateway.get_messages(peer, ids=m.id)
        record["message_after"] = self._gateway.message_record(after) if after else None
        newer = [
            x async for x in self._gateway.iter_messages(peer, min_id=m.id, limit=args.limit)
        ]
        for x in newer:
            await self._gateway.complete_rich(None, x)
        record["new_messages"] = [self._gateway.message_record(x) for x in reversed(newer)]
        record["status"] = "pressed"
        log.info("click executed kind=%s", kind)
        emit(record)


def read_rich_source(args: Any) -> tuple[bool, str]:
    """Read and validate rich-message source from stdin or file without Telethon."""
    markdown = bool(getattr(args, "markdown_file", None) or getattr(args, "markdown_stdin", False))
    if getattr(args, "markdown_stdin", False) or getattr(args, "html_stdin", False):
        content = getattr(args, "stdin_text", None)
        if content is None:
            content = args.stdin_text = sys.stdin.read()
    else:
        source = getattr(args, "markdown_file", None) or getattr(args, "html_file", None)
        if not source:
            raise UserError("Rich message source is missing")
        content = Path(source).expanduser().read_text(encoding="utf-8")
    if not content.strip():
        raise UserError("Rich message content is empty")
    if len(content.encode("utf-8")) > 1024 * 1024:
        raise UserError("Rich source exceeds the local 1 MiB input limit")
    return markdown, content


class RichService:
    """Send or edit native Telegram rich messages with local operation receipts."""

    def __init__(self, gateway: Any, private: Path) -> None:
        self._gateway = gateway
        self._private = Path(private)

    @staticmethod
    def prepare(args: Any) -> dict[str, Any] | tuple[bool, str, bool]:
        """Validate rich-message target and content offline and return dry-run metadata or prepared content."""
        validate_rich_target(args)
        markdown, text = read_rich_source(args)
        rtl = bool(getattr(args, "rtl", False))
        if getattr(args, "execute", False):
            return (markdown, text, rtl)
        input_type = "InputRichMessageMarkdown" if markdown else "InputRichMessageHTML"
        return dict(
            operation=args.command,
            target=args.target,
            dry_run=True,
            input_type=input_type,
            message_id=getattr(args, "message_id", None),
            note="Local input check only; no network or send. Repeat with execute: true (--execute on the command line) to send.",
        )

    async def write(self, args: Any, content: Any = None) -> None:
        """Send or edit a rich message, persisting a receipt before and after."""
        if content is None or isinstance(content, dict):
            markdown, text = read_rich_source(args)
            rtl = bool(getattr(args, "rtl", False))
            rich_msg = self._gateway.rich_input(markdown, text, rtl=rtl)
        elif isinstance(content, tuple) and len(content) == 3:
            markdown, text, rtl = content
            rich_msg = self._gateway.rich_input(markdown, text, rtl=rtl)
        else:
            rich_msg = content
        peer, _, _ = await self._gateway.resolve(args.target)
        if args.command == "rich-edit":
            old = await self._gateway.get_messages(peer, ids=args.message_id)
            if self._gateway.has_attachment(old):
                raise UserError(
                    "This message has a photo or file. A rich message cannot replace its caption "
                    "(Telegram would erase the caption): edit the caption with edit instead"
                )
        receipts = self._private / "rich-receipts"
        receipts.mkdir(mode=0o700, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="operation-", suffix=".json", dir=receipts)
        os.close(fd)
        receipt = Path(name)
        if args.command == "rich-send":
            arg_random_id = getattr(args, "random_id", None)
            random_id = arg_random_id if arg_random_id is not None else random.randint(-(2**63), 2**63 - 1)
        else:
            random_id = None
        record: dict[str, Any] = dict(
            operation=args.command,
            target=args.target,
            status="pending",
            random_id=random_id,
            message_id=getattr(args, "message_id", None),
        )
        receipt.write_text(json.dumps(record))
        try:
            if args.command == "rich-send":
                result = await self._gateway.send_rich(
                    peer,
                    rich_msg,
                    silent=getattr(args, "silent", False) or None,
                    reply_to=getattr(args, "reply_to", None),
                    random_id=random_id,
                )
            else:
                result = await self._gateway.edit_rich(peer, args.message_id, rich_msg)
        except Exception as exc:
            if any(c.__name__ == "RPCError" for c in type(exc).__mro__):
                record.update(status="rejected", error=rpc_code(exc))
                receipt.write_text(json.dumps(record))
                emit(
                    dict(
                        operation=args.command,
                        status="rejected",
                        note="Telegram refused it; nothing was sent or changed",
                    )
                )
                raise
            record.update(status="failed_or_unknown", error=type(exc).__name__)
            receipt.write_text(json.dumps(record))
            emit(
                dict(
                    operation=args.command,
                    status="failed_or_unknown",
                    receipt=str(receipt),
                    random_id=record["random_id"],
                    retry_note="Check the target before retrying; reuse random_id for sends",
                )
            )
            raise
        ids = (
            [args.message_id]
            if args.command == "rich-edit"
            else self._gateway.sent_ids(result)
        )
        record.update(status="accepted", message_ids=ids)
        receipt.write_text(json.dumps(record))
        try:
            checks = []
            for message_id in ids:
                m = await self._gateway.get_messages(peer, ids=message_id)
                collapsed = bool(getattr(getattr(m, "rich_message", None), "part", False))
                await self._gateway.complete_rich(peer, m)
                rich = getattr(m, "rich_message", None)
                checks.append(
                    dict(
                        message_id=message_id,
                        chat_id=m.chat_id,
                        sender_id=m.sender_id,
                        via_bot_id=m.via_bot_id,
                        rich_message=rich is not None,
                        collapsed=collapsed or None,
                        text_chars=len(rich_text(rich)) if rich else 0,
                        block_types=[type(b).__name__ for b in rich.blocks] if rich else [],
                    )
                )
            verified = checks and all(c["rich_message"] for c in checks)
            if any(c["collapsed"] for c in checks):
                record["note"] = (
                    f"Long message: Telegram apps show about the first {RICH_TEXT_LIMIT} characters "
                    'and the rest behind "Show more"'
                )
            record.update(
                status="verified" if verified else "accepted_unverified",
                messages=checks,
            )
        except Exception as exc:
            record.update(status="accepted_unverified", verification_error=type(exc).__name__)
        receipt.write_text(json.dumps(record, ensure_ascii=False, indent=2))
        log.info("rich %s executed message_id=%s", args.command, ids[0] if ids else None)
        emit(dict(record, receipt=str(receipt)))


class ScheduleService:
    """List, send now, or cancel scheduled messages."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    async def list(self, args: Any) -> None:
        """Emit all scheduled messages in a chat."""
        peer, _, _ = await self._gateway.resolve(args.target)
        messages = sorted(
            await self._gateway.scheduled(peer),
            key=lambda m: (m.date.timestamp() if getattr(m, "date", None) else 0, m.id),
        )
        for raw in messages:
            emit(self._gateway.scheduled_record(raw))
        emit(dict(scheduled=len(messages)))

    async def change(self, args: Any) -> None:
        """Send now or cancel scheduled messages in a private chat."""
        peer, message_id, topic = await self._gateway.resolve(args.target)
        if message_id or topic:
            raise UserError("Use a chat target (@username, ID or me), not a message link")
        entity = await self._gateway.get_entity(peer)
        if not self._gateway.is_user(entity):
            raise UserError(
                "Scheduled-message changes are limited to private chats (a user or me)"
            )
        messages = sorted(
            await self._gateway.scheduled(peer),
            key=lambda m: (m.date.timestamp() if getattr(m, "date", None) else 0, m.id),
        )
        found = {m.id: m for m in messages}
        missing = [i for i in args.id if i not in found]
        if missing:
            raise UserError(f"No scheduled messages with ids {missing} in this chat")
        action = "send_now" if args.send_now else "cancel"
        targets = [self._gateway.scheduled_record(found[i]) for i in args.id]
        if not args.execute:
            log.debug("dry run %s", action)
            emit(
                dict(
                    operation=action,
                    dry_run=True,
                    messages=targets,
                    note="Nothing changed. Check the messages, then repeat with execute: true (--execute on the command line).",
                )
            )
            return
        if args.send_now:
            await self._gateway.send_scheduled_now(peer, list(args.id))
        else:
            await self._gateway.delete_scheduled(peer, list(args.id))
        left = await self._gateway.scheduled(peer)
        still = sorted(set(args.id) & {m.id for m in left})
        log.info("unschedule %s ids=%d", action, len(args.id))
        emit(
            dict(
                operation=action,
                status="done" if not still else "partial",
                messages=targets,
                still_scheduled=still,
            )
        )


class TranscribeService:
    """Transcribe a voice or video message."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    async def transcribe(self, args: Any) -> None:
        """Request transcription and emit the result."""
        peer, _, _ = await self._gateway.resolve(args.target)
        emit(await self._gateway.transcribe(peer, args.message_id, args.wait))
