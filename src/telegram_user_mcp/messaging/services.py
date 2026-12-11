"""Messaging domain services with dependency-injected gateway."""
from __future__ import annotations

import asyncio
import json
import os
import random
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..infrastructure.errors import UserError
from ..infrastructure.logging import get_logger
from ..infrastructure.output import emit
from ..infrastructure.telegram.rpc_errors import rpc_code
from .models import (
    RICH_TEXT_LIMIT,
    WHEN_ONLINE,
    button_kind,
    message_text,
    pick_button,
    resolve_poll_vote_options,
    rich_text,
    schedule_label,
    validate_draft,
    validate_message_ids,
    validate_poll,
    validate_reaction,
    validate_rich_target,
    validate_webapp_request,
)

log = get_logger(__name__)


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


class ChatActionsService:
    """Forward, delete, pin/unpin, and mark-read operations on chat messages."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    async def forward(self, args: Any) -> None:
        """Preview or execute forwarding messages between chats."""
        ids = validate_message_ids(args.message_ids)
        log.debug("forward entry count=%d", len(ids))
        from_peer, _, _ = await self._gateway.resolve(args.from_target)
        to_peer, _, _ = await self._gateway.resolve(args.to_target)
        silent = bool(getattr(args, "silent", False))
        drop_author = bool(getattr(args, "drop_author", False))
        drop_media_captions = bool(getattr(args, "drop_media_captions", False))
        noforwards = bool(getattr(args, "noforwards", False))
        record: dict[str, Any] = dict(
            operation="forward",
            from_target=args.from_target,
            to_target=args.to_target,
            message_ids=ids,
            count=len(ids),
            silent=silent,
            drop_author=drop_author,
            drop_media_captions=drop_media_captions,
            noforwards=noforwards,
        )
        if not getattr(args, "execute", False):
            log.debug("dry run forward count=%d", len(ids))
            emit(
                dict(
                    record,
                    dry_run=True,
                    note="Nothing forwarded. Check source, destination, and message_ids, then repeat with execute: true (--execute on the command line).",
                )
            )
            return
        result = await self._gateway.forward_messages(
            to_peer,
            from_peer,
            ids,
            silent=silent,
            drop_author=drop_author,
            drop_media_captions=drop_media_captions,
            noforwards=noforwards,
        )
        forwarded_ids = self._gateway.sent_ids(result)
        log.info("forward executed count=%d forwarded=%d", len(ids), len(forwarded_ids))
        emit(dict(record, status="forwarded", forwarded_message_ids=forwarded_ids))

    async def delete(self, args: Any) -> None:
        """Preview or execute deleting messages in a chat."""
        ids = validate_message_ids(args.message_ids)
        revoke = bool(getattr(args, "revoke", True))
        log.debug("delete entry count=%d revoke=%s", len(ids), revoke)
        peer, _, _ = await self._gateway.resolve(args.target)
        if not revoke and self._gateway.is_channel_peer(peer):
            raise UserError(
                "revoke=false (delete for self only) is not supported in channels or supergroups"
            )
        await self._gateway.verify_messages_in_peer(peer, ids)
        record: dict[str, Any] = dict(
            operation="delete",
            target=args.target,
            message_ids=ids,
            count=len(ids),
            revoke=revoke,
        )
        if not getattr(args, "execute", False):
            log.debug("dry run delete count=%d", len(ids))
            emit(
                dict(
                    record,
                    dry_run=True,
                    note="Nothing deleted. Repeat with execute: true (--execute on the command line).",
                )
            )
            return
        await self._gateway.delete_messages(peer, ids, revoke=revoke)
        log.info("delete executed count=%d revoke=%s", len(ids), revoke)
        emit(dict(record, status="deleted"))

    async def pin(self, args: Any) -> None:
        """Preview or execute pinning/unpinning a message in a chat."""
        unpin = bool(getattr(args, "unpin", False))
        op = "unpin" if unpin else "pin"
        notify = bool(getattr(args, "notify", False))
        pm_oneside = bool(getattr(args, "pm_oneside", False))
        log.debug("%s entry message_id=%d", op, args.message_id)
        peer, _, _ = await self._gateway.resolve(args.target)
        record: dict[str, Any] = dict(
            operation=op,
            target=args.target,
            message_id=args.message_id,
            notify=notify,
            pm_oneside=pm_oneside,
        )
        if not getattr(args, "execute", False):
            log.debug("dry run %s message_id=%d", op, args.message_id)
            emit(
                dict(
                    record,
                    dry_run=True,
                    note="Nothing changed. Repeat with execute: true (--execute on the command line).",
                )
            )
            return
        if unpin:
            await self._gateway.unpin_message(peer, args.message_id, notify=notify)
        else:
            await self._gateway.pin_message(
                peer, args.message_id, notify=notify, pm_oneside=pm_oneside
            )
        log.info("%s executed message_id=%d", op, args.message_id)
        emit(dict(record, status="unpinned" if unpin else "pinned"))

    async def mark_read(self, args: Any) -> None:
        """Preview or execute marking messages/mentions/reactions as read."""
        max_id = getattr(args, "max_id", None)
        clear_mentions = bool(getattr(args, "clear_mentions", False))
        clear_reactions = bool(getattr(args, "clear_reactions", False))
        log.debug("mark_read entry max_id=%s", max_id)
        peer, _, _ = await self._gateway.resolve(args.target)
        record: dict[str, Any] = dict(
            operation="mark_read",
            target=args.target,
            max_id=max_id,
            clear_mentions=clear_mentions,
            clear_reactions=clear_reactions,
        )
        if not getattr(args, "execute", False):
            log.debug("dry run mark_read max_id=%s", max_id)
            emit(
                dict(
                    record,
                    dry_run=True,
                    note="Nothing marked read. Repeat with execute: true (--execute on the command line).",
                )
            )
            return
        ok = await self._gateway.mark_read(
            peer,
            max_id=max_id,
            clear_mentions=clear_mentions,
            clear_reactions=clear_reactions,
        )
        log.info("mark_read executed max_id=%s ok=%s", max_id, bool(ok))
        emit(dict(record, status="marked_read" if ok else "unchanged"))


class DraftsService:
    """List and save/clear cloud message drafts."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    async def list(self, args: Any) -> None:
        """Emit all cloud drafts across chats."""
        del args
        log.debug("drafts entry")
        drafts = await self._gateway.get_all_drafts()
        for draft in drafts:
            emit(draft)
        emit(dict(drafts=len(drafts)))

    async def save(self, args: Any) -> None:
        """Preview or execute saving/clearing a chat draft without logging draft text."""
        clear = bool(getattr(args, "clear", False))
        text = validate_draft(getattr(args, "text", None), clear=clear)
        reply_to = getattr(args, "reply_to", None)
        no_webpage = bool(getattr(args, "no_webpage", False))
        log.debug("draft_save entry clear=%s chars=%d", clear, len(text))
        peer, _, _ = await self._gateway.resolve(args.target)
        record: dict[str, Any] = dict(
            operation="draft_save",
            target=args.target,
            clear=clear,
            text_chars=len(text),
            reply_to=reply_to,
            no_webpage=no_webpage,
        )
        if not getattr(args, "execute", False):
            log.debug("dry run draft_save clear=%s chars=%d", clear, len(text))
            emit(
                dict(
                    record,
                    dry_run=True,
                    note="Nothing saved. Repeat with execute: true (--execute on the command line).",
                )
            )
            return
        ok = await self._gateway.save_draft(
            peer, text, reply_to=reply_to, no_webpage=no_webpage
        )
        log.info("draft_save executed clear=%s chars=%d", clear, len(text))
        emit(dict(record, status="cleared" if clear else "saved", ok=bool(ok)))


class ReactionsService:
    """Send/remove emoji reactions and inspect message reaction lists."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    async def react(self, args: Any) -> None:
        """Preview or execute setting/removing a reaction on a message."""
        remove = bool(getattr(args, "remove", False))
        big = bool(getattr(args, "big", False))
        emoji = validate_reaction(getattr(args, "emoji", None), remove=remove)
        log.debug("react entry message_id=%d remove=%s", args.message_id, remove)
        peer, _, _ = await self._gateway.resolve(args.target)
        record: dict[str, Any] = dict(
            operation="react",
            target=args.target,
            message_id=args.message_id,
            emoji=emoji,
            remove=remove,
            big=big,
        )
        if not getattr(args, "execute", False):
            log.debug("dry run react message_id=%d remove=%s", args.message_id, remove)
            emit(
                dict(
                    record,
                    dry_run=True,
                    note="Nothing sent. Repeat with execute: true (--execute on the command line).",
                )
            )
            return
        await self._gateway.send_reaction(
            peer, args.message_id, emoji=emoji, remove=remove, big=big
        )
        log.info("react executed message_id=%d remove=%s", args.message_id, remove)
        emit(dict(record, status="removed" if remove else "reacted"))

    async def list(self, args: Any) -> None:
        """Emit who reacted to a message."""
        emoji = getattr(args, "emoji", None)
        limit = getattr(args, "limit", 50)
        log.debug("reactions entry message_id=%d limit=%d", args.message_id, limit)
        peer, _, _ = await self._gateway.resolve(args.target)
        data = await self._gateway.get_reactions_list(
            peer, args.message_id, emoji=emoji, limit=limit
        )
        emit(dict(target=args.target, message_id=args.message_id, **data))


def _enrich_poll_results(res: dict[str, Any], answers: list[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(res, dict):
        return res
    text_by_option = {
        a["option"].decode("utf-8", errors="replace"): a["text"]
        for a in answers
        if isinstance(a.get("option"), (bytes, bytearray))
    }
    rows = res.get("results")
    if isinstance(rows, list):
        enriched = []
        for row in rows:
            if isinstance(row, dict) and row.get("text") is None and row.get("option") in text_by_option:
                row = dict(row, text=text_by_option[row["option"]])
            enriched.append(row)
        return dict(res, results=enriched)
    return res


class PollsService:
    """Create polls/quizzes, vote on polls, and inspect poll results."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    async def create(self, args: Any) -> None:
        """Preview or execute creating a poll without logging the poll question."""
        multiple_choice = bool(getattr(args, "multiple_choice", False))
        quiz = bool(getattr(args, "quiz", False))
        correct_option = getattr(args, "correct_option", None)
        public_voters = bool(getattr(args, "public_voters", False))
        silent = bool(getattr(args, "silent", False))
        question, options = validate_poll(
            args.question,
            args.options,
            multiple_choice=multiple_choice,
            quiz=quiz,
            correct_option=correct_option,
        )
        log.debug("poll_create entry options=%d quiz=%s", len(options), quiz)
        peer, _, _ = await self._gateway.resolve(args.target)
        record: dict[str, Any] = dict(
            operation="poll_create",
            target=args.target,
            option_count=len(options),
            quiz=quiz,
            multiple_choice=multiple_choice,
            public_voters=public_voters,
            silent=silent,
        )
        if not getattr(args, "execute", False):
            log.debug("dry run poll_create options=%d quiz=%s", len(options), quiz)
            emit(
                dict(
                    record,
                    question=question,
                    options=options,
                    correct_option=correct_option,
                    dry_run=True,
                    note="Nothing created. Repeat with execute: true (--execute on the command line).",
                )
            )
            return
        sent = await self._gateway.create_poll(
            peer,
            question,
            options,
            multiple_choice=multiple_choice,
            quiz=quiz,
            correct_option=correct_option,
            public_voters=public_voters,
            silent=silent,
        )
        msg_id = getattr(sent, "id", None)
        if msg_id is None and hasattr(self._gateway, "sent_ids"):
            ids = self._gateway.sent_ids(sent)
            msg_id = ids[0] if ids else None
        log.info(
            "poll_create executed message_id=%s options=%d quiz=%s",
            msg_id,
            len(options),
            quiz,
        )
        emit(
            dict(
                record,
                status="created",
                message_id=msg_id,
                question=question,
                options=options,
            )
        )

    async def vote(self, args: Any) -> None:
        """Preview or execute voting in a poll."""
        option_indices = getattr(args, "option_indices", None)
        option_texts = getattr(args, "option_texts", None)
        log.debug("poll_vote entry message_id=%d", args.message_id)
        peer, _, _ = await self._gateway.resolve(args.target)
        m = await self._gateway.get_messages(peer, ids=args.message_id)
        if not m:
            raise UserError("Message unavailable or deleted")
        poll_data = self._gateway.poll_info(m)
        if not poll_data:
            raise UserError("Message does not contain a poll")
        if poll_data.get("closed"):
            raise UserError("This poll is closed")
        selected_bytes = resolve_poll_vote_options(
            poll_data["answers"],
            option_indices=option_indices,
            option_texts=option_texts,
            multiple_choice=bool(poll_data.get("multiple_choice")),
        )
        selected_labels = [
            a["text"] for a in poll_data["answers"] if a["option"] in selected_bytes
        ]
        record: dict[str, Any] = dict(
            operation="poll_vote",
            target=args.target,
            message_id=args.message_id,
            poll_id=poll_data.get("id"),
            selected_options=selected_labels,
        )
        if not getattr(args, "execute", False):
            log.debug("dry run poll_vote message_id=%d choices=%d", args.message_id, len(selected_bytes))
            emit(
                dict(
                    record,
                    available_options=[a["text"] for a in poll_data["answers"]],
                    dry_run=True,
                    note="Vote not cast. Repeat with execute: true (--execute on the command line).",
                )
            )
            return
        res = await self._gateway.vote_poll(peer, args.message_id, selected_bytes)
        res = _enrich_poll_results(res, poll_data["answers"])
        log.info("poll_vote executed message_id=%d choices=%d", args.message_id, len(selected_bytes))
        emit(dict(record, status="voted", results=res))

    async def results(self, args: Any) -> None:
        """Fetch and emit current results for a poll message."""
        log.debug("poll_results entry message_id=%d", args.message_id)
        peer, _, _ = await self._gateway.resolve(args.target)
        m = await self._gateway.get_messages(peer, ids=args.message_id)
        if not m:
            raise UserError("Message unavailable or deleted")
        poll_data = self._gateway.poll_info(m)
        if not poll_data:
            raise UserError("Message does not contain a poll")
        res = await self._gateway.get_poll_results(
            peer,
            args.message_id,
            poll_hash=poll_data.get("hash", 0),
        )
        res = _enrich_poll_results(res, poll_data["answers"])
        payload: dict[str, Any] = {
            "target": args.target,
            "message_id": args.message_id,
            "poll_id": poll_data.get("id"),
            "question": poll_data.get("question"),
            "closed": poll_data.get("closed"),
            "quiz": poll_data.get("quiz"),
            "multiple_choice": poll_data.get("multiple_choice"),
        }
        payload.update(res)
        if payload.get("poll_id") is None:
            payload["poll_id"] = poll_data.get("id")
        emit(payload)


class WebAppService:
    """Open Telegram Mini Apps (WebView) without logging or persisting signed URLs."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    async def open(self, args: Any) -> None:
        """Validate, dry-run, or request a signed Mini App launch URL."""
        start_param = getattr(args, "start_param", None)
        compact = bool(getattr(args, "compact", False))
        validated = validate_webapp_request(
            mode=args.mode,
            bot=args.bot,
            peer=getattr(args, "peer", None),
            url=getattr(args, "url", None),
            short_name=getattr(args, "short_name", None),
            platform=getattr(args, "platform", "web"),
        )
        log.debug(
            "open_webapp entry mode=%s bot=%s platform=%s",
            validated["mode"],
            validated["bot"],
            validated["platform"],
        )
        record: dict[str, Any] = dict(
            operation="open_webapp",
            mode=validated["mode"],
            bot=validated["bot"],
            peer=validated["peer"],
            short_name=validated["short_name"],
            platform=validated["platform"],
            compact=compact,
            has_start_param=bool(start_param),
        )
        if not getattr(args, "execute", False):
            log.debug("dry run open_webapp mode=%s bot=%s", validated["mode"], validated["bot"])
            emit(
                dict(
                    record,
                    url=validated["url"],
                    dry_run=True,
                    note="No Mini App session minted. Repeat with execute: true (--execute on the command line) to request a signed launch URL.",
                )
            )
            return

        peer_input = None
        if validated["peer"] is not None:
            peer_input, _, _ = await self._gateway.resolve(validated["peer"])

        res = await self._gateway.open_webapp(
            mode=validated["mode"],
            bot=validated["bot"],
            peer=peer_input,
            url=validated["url"],
            short_name=validated["short_name"],
            start_param=start_param,
            platform=validated["platform"],
            compact=compact,
        )
        log.info("open_webapp mode=%s bot=%s", validated["mode"], validated["bot"])
        emit(
            dict(
                record,
                status="opened",
                url=res["url"],
                query_id=res.get("query_id"),
                fullsize=res.get("fullsize"),
                security_warning=(
                    "Signed Mini App URL contains temporary user auth parameters; "
                    "do not log, persist to disk, or share it."
                ),
            )
        )
