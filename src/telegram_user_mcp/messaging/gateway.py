"""Telethon gateway and mappers for the messaging module."""

from __future__ import annotations

import contextlib
import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
import asyncio

from telethon import errors, events, functions, types, utils

from ..infrastructure.errors import UserError
from .models import (
    WHEN_ONLINE,
    message_text,
    parse_target,
    schedule_label,
)

log = logging.getLogger(__name__)


def _target_kind(target, entity) -> str:
    if entity == 'me':
        return 'me'
    if isinstance(entity, int):
        return 'id'
    if isinstance(target, str) and (
        't.me/' in target or 'telegram.me/' in target or target.startswith('http')
    ):
        return 'link'
    return 'username'


def button_kind(button):
    """callback, url, text (reply keyboard), request_peer, ... from the button's type class."""
    name = type(getattr(button, 'type', None)).__name__
    name = re.sub(r'^(InputInlineButtonType|InlineButtonType|InputButtonType|ButtonType)', '', name)
    if name in ('Default', 'NoneType', ''):
        return 'text'
    return re.sub(r'(?<!^)(?=[A-Z])', '_', name).lower()


def button_record(button):
    record = dict(text=button.text, kind=button_kind(button))
    url = getattr(getattr(button, 'type', None), 'url', None)
    if url:
        record['url'] = url
    return record


def buttons_of(m):
    """Buttons under a message as rows, or None: inline buttons or a reply keyboard."""
    markup = getattr(m, 'reply_markup', None)
    rows = getattr(markup, 'rows', None)
    if not rows:
        return None
    return dict(
        type='inline' if isinstance(markup, types.ReplyInlineMarkup) else 'keyboard',
        rows=[[button_record(b) for b in row.buttons] for row in rows],
    )


def message_record(m):
    f = m.file
    rich = getattr(m, 'rich_message', None)
    return dict(
        id=m.id,
        chat_id=m.chat_id,
        date=m.date,
        sender_id=m.sender_id,
        text=message_text(m),
        grouped_id=m.grouped_id,
        reply_to_msg_id=m.reply_to_msg_id,
        edit_date=getattr(m, 'edit_date', None),
        buttons=buttons_of(m),
        file=None if not f else dict(name=f.name, ext=f.ext, size=f.size, mime_type=f.mime_type),
        views=m.views,
        forwards=m.forwards,
        rich_message=None
        if rich is None
        else dict(
            blocks=[b.to_dict() for b in rich.blocks],
            partial=bool(rich.part),
            rtl=bool(rich.rtl),
            photo_count=len(rich.photos),
            document_count=len(rich.documents),
        ),
    )


def scheduled_record(m):
    r = message_record(m)
    r['scheduled_for'] = schedule_label(
        WHEN_ONLINE if m.date and m.date.timestamp() >= WHEN_ONLINE else m.date
    )
    r['repeat_seconds'] = getattr(m, 'schedule_repeat_period', None)
    r['protected'] = bool(getattr(m, 'noforwards', False))
    return r


def has_attachment(m):
    """A photo, video or file (not a link preview): its text is a caption."""
    media = getattr(m, 'media', None)
    return media is not None and not isinstance(media, types.MessageMediaWebPage)


def media_kind(m):
    media = m.media
    if media is None:
        return None
    if isinstance(media, types.MessageMediaWebPage):
        return 'webpage'
    for kind in ('gif', 'video_note', 'voice', 'sticker', 'video', 'audio', 'photo'):
        if getattr(m, kind, None):
            return kind
    if m.document:
        return 'document'
    return type(media).__name__.replace('MessageMedia', '').lower() or 'other'


def rich_input(args):
    markdown = bool(args.markdown_file or getattr(args, 'markdown_stdin', False))
    if getattr(args, 'markdown_stdin', False) or getattr(args, 'html_stdin', False):
        content = getattr(args, 'stdin_text', None)
        if content is None:
            content = args.stdin_text = sys.stdin.read()
    else:
        content = Path(args.markdown_file or args.html_file).expanduser().read_text(encoding='utf-8')
    if not content.strip():
        raise UserError('Rich message content is empty')
    # Limit applies to rendered text, not markup; Telegram validates final limits.
    if len(content.encode('utf-8')) > 1024 * 1024:
        raise UserError('Rich source exceeds the local 1 MiB input limit')
    if markdown:
        return types.InputRichMessageMarkdown(content, rtl=args.rtl or None)
    return types.InputRichMessageHTML(content, rtl=args.rtl or None)


def rpc_code(exc):
    """Telegram's error code, e.g. PREMIUM_ACCOUNT_REQUIRED.

    Telethon keeps the real code in .message only for errors it has no class for;
    known errors get a class named after the code and a generic .message.
    """
    from telethon.errors import rpcbaseerrors

    if type(exc).__module__ == rpcbaseerrors.__name__:
        return exc.message
    name = type(exc).__name__
    name = name[:-5] if name.endswith('Error') else name
    return re.sub(r'(?<!^)(?=[A-Z])', '_', name).upper()


def _wrap(client, raw, result):
    """Give a raw TL message the Telethon helpers (file, chat_id) used by message_record."""
    entities = {
        utils.get_peer_id(x): x
        for x in list(getattr(result, 'users', [])) + list(getattr(result, 'chats', []))
    }
    raw._finish_init(client, entities, None)
    return raw


class MessagesGateway:
    """Telethon gateway for messaging operations."""

    def __init__(self, client):
        self._client = client

    async def resolve(self, target):
        entity, message, topic = parse_target(target)
        log.debug('resolve %s', _target_kind(target, entity))
        try:
            peer = await self._client.get_input_entity(entity)
        except ValueError:
            if not isinstance(entity, int):
                raise
            # Populate the access-hash cache for private dialogs after first login.
            async for dialog in self._client.iter_dialogs():
                if dialog.id == entity:
                    peer = dialog.input_entity
                    break
            else:
                raise UserError('Chat is not accessible to this account')
        return peer, message, topic

    async def complete_rich(self, peer, message):
        """A long rich message arrives cut (part=True; apps show "Show more"). Fetch the whole one."""
        rich = getattr(message, 'rich_message', None)
        if rich is None or not getattr(rich, 'part', False):
            return message
        try:
            peer = peer or await message.get_input_chat()
            result = await self._client(
                functions.messages.GetRichMessageRequest(peer=peer, id=message.id)
            )
        except errors.FloodWaitError:
            raise
        except Exception:
            return message  # keep the cut version; part stays True in the record
        for full in getattr(result, 'messages', []):
            if full.id == message.id and getattr(full, 'rich_message', None) is not None:
                message.rich_message = full.rich_message
        return message

    async def get_entity(self, peer):
        return await self._client.get_entity(peer)

    async def get_input_entity(self, peer):
        return await self._client.get_input_entity(peer)

    async def get_messages(self, peer, *args, **kwargs):
        return await self._client.get_messages(peer, *args, **kwargs)

    async def iter_messages(self, peer, **kwargs):
        async for message in self._client.iter_messages(peer, **kwargs):
            yield message

    async def edit_message(self, peer, message_id, text, **kwargs):
        return await self._client.edit_message(peer, message_id, text, **kwargs)

    async def send_message(self, peer, text, **kwargs):
        return await self._client.send_message(peer, text, **kwargs)

    async def send_file(self, peer, file, **kwargs):
        return await self._client.send_file(peer, file, **kwargs)

    def is_user(self, entity) -> bool:
        return isinstance(entity, types.User)

    def rich_input(self, markdown: bool, text: str, rtl: bool = False):
        if markdown:
            return types.InputRichMessageMarkdown(text, rtl=rtl or None)
        return types.InputRichMessageHTML(text, rtl=rtl or None)

    def has_attachment(self, m) -> bool:
        return has_attachment(m)

    def media_kind(self, m) -> str | None:
        return media_kind(m)

    def button_record(self, button) -> dict:
        return button_record(button)

    def buttons_of(self, m) -> dict | None:
        return buttons_of(m)

    def message_record(self, m) -> dict:
        return message_record(m)

    def scheduled_record(self, m) -> dict:
        return scheduled_record(m)

    async def send_rich(self, peer, content, *, silent=None, reply_to=None, random_id=None):
        request = functions.messages.SendMessageRequest(
            peer=peer,
            message='',
            rich_message=content,
            silent=silent or None,
            random_id=random_id,
            reply_to=types.InputReplyToMessage(reply_to) if reply_to else None,
        )
        return await self._client(request)

    async def edit_rich(self, peer, message_id, content):
        request = functions.messages.EditMessageRequest(
            peer=peer,
            id=message_id,
            rich_message=content,
        )
        return await self._client(request)

    def sent_ids(self, result) -> list[int]:
        ids = [u.id for u in getattr(result, 'updates', []) if isinstance(u, types.UpdateMessageID)]
        if isinstance(result, types.UpdateShortSentMessage):
            ids = [result.id]
        if not ids:
            ids = [
                u.message.id
                for u in getattr(result, 'updates', [])
                if isinstance(u, (types.UpdateNewMessage, types.UpdateNewChannelMessage))
            ]
        return list(dict.fromkeys(ids))

    async def bot_callback(self, peer, message_id, data):
        request = functions.messages.GetBotCallbackAnswerRequest(
            peer=await self._client.get_input_entity(peer),
            msg_id=message_id,
            data=data,
        )
        try:
            answer = await self._client(request)
            return dict(text=answer.message, alert=bool(answer.alert), url=answer.url)
        except errors.BotResponseTimeoutError:
            return None

    async def send_requested_peer(self, peer, message_id, button_id, requested):
        await self._client(
            functions.messages.SendBotRequestedPeerRequest(
                peer=await self._client.get_input_entity(peer),
                msg_id=message_id,
                button_id=button_id,
                requested_peers=[await self._client.get_input_entity(requested)],
            )
        )

    async def scheduled(self, peer) -> list:
        result = await self._client(
            functions.messages.GetScheduledHistoryRequest(peer=peer, hash=0)
        )
        return [_wrap(self._client, raw, result) for raw in getattr(result, 'messages', [])]

    async def send_scheduled_now(self, peer, ids):
        await self._client(
            functions.messages.SendScheduledMessagesRequest(peer=peer, id=list(ids))
        )

    async def delete_scheduled(self, peer, ids):
        await self._client(
            functions.messages.DeleteScheduledMessagesRequest(peer=peer, id=list(ids))
        )

    async def transcribe(self, peer, msg_id, wait=90) -> dict:
        """Telegram's own speech-to-text for a voice or video message."""
        loop = asyncio.get_running_loop()
        done = loop.create_future()
        state = {}

        async def on_update(update):
            if (
                isinstance(update, types.UpdateTranscribedAudio)
                and update.msg_id == msg_id
                and update.transcription_id == state.get('id', update.transcription_id)
                and not update.pending
                and not done.done()
            ):
                done.set_result(update.text)

        self._client.add_event_handler(on_update, events.Raw)
        try:
            try:
                r = await self._client(
                    functions.messages.TranscribeAudioRequest(peer=peer, msg_id=msg_id)
                )
            except errors.RPCError as exc:
                hints = {
                    'PREMIUM_ACCOUNT_REQUIRED': 'needs Telegram Premium or the weekly free quota is used up',
                    'MSG_VOICE_MISSING': 'the message is not a voice or video message',
                    'MSG_VOICE_TOO_LONG': 'the recording is too long to transcribe',
                    'TRANSCRIPTION_FAILED': 'Telegram could not transcribe this recording',
                }
                code = rpc_code(exc)
                raise UserError(f'{code}: {hints.get(code, "Telegram refused the transcription")}')
            state['id'] = r.transcription_id
            text, pending = r.text, bool(r.pending)
            if pending:
                try:
                    text, pending = await asyncio.wait_for(done, wait), False
                except asyncio.TimeoutError:
                    pass
            log.debug('transcribe msg_id=%d done=%s', msg_id, not pending)
            return dict(
                message_id=msg_id,
                text=text,
                pending=pending,
                trial_remains=r.trial_remains_num,
                trial_resets_at=datetime.fromtimestamp(r.trial_remains_until_date, timezone.utc)
                if r.trial_remains_until_date
                else None,
            )
        finally:
            self._client.remove_event_handler(on_update)

    @contextlib.contextmanager
    def send_overrides(self, overrides: dict):
        self._client.send_overrides = overrides
        try:
            yield
        finally:
            self._client.send_overrides = None

    async def iter_dialogs(self, **kwargs):
        async for dialog in self._client.iter_dialogs(**kwargs):
            yield dialog
