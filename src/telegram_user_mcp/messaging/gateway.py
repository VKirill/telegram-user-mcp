"""Telethon gateway and mappers for the messaging module."""

from __future__ import annotations

import contextlib
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
import asyncio

from telethon import errors, events, functions, types, utils

from ..infrastructure.errors import UserError
from ..infrastructure.logging import get_logger
from .models import (
    WHEN_ONLINE,
    message_text,
    parse_target,
    schedule_label,
)

log = get_logger(__name__)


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


def _entity_summary(entity) -> dict:
    name = (
        getattr(entity, 'title', None)
        or ' '.join(
            filter(None, (getattr(entity, 'first_name', None), getattr(entity, 'last_name', None)))
        )
        or None
    )
    return {
        'id': getattr(entity, 'id', None),
        'name': name,
        'username': getattr(entity, 'username', None),
    }


def _as_input_user(entity):
    if hasattr(entity, 'SUBCLASS_OF_ID') or isinstance(
        entity, (types.User, types.InputPeerUser, types.InputPeerSelf, types.UserFull)
    ):
        try:
            return utils.get_input_user(entity)
        except TypeError as exc:
            raise UserError('Bot target must be a bot or user account') from exc
    return entity


def _text_with_entities_str(value) -> str:
    if isinstance(value, str):
        return value
    return getattr(value, 'text', None) or ''


def _extract_poll_results(result, poll_answers=None) -> dict:
    updates = getattr(result, 'updates', None)
    if updates is None:
        updates = [result] if isinstance(result, types.UpdateMessagePoll) else []
    poll_update = next((u for u in updates if isinstance(u, types.UpdateMessagePoll)), None)
    if poll_update is None:
        return {'results': [], 'total_voters': 0}

    poll_obj = getattr(poll_update, 'poll', None)
    option_text_map: dict[bytes, str] = {}
    if poll_obj is not None and getattr(poll_obj, 'answers', None):
        option_text_map = {
            bytes(a.option): _text_with_entities_str(a.text) for a in poll_obj.answers
        }
    elif poll_answers:
        for a in poll_answers:
            opt = a['option'] if isinstance(a, dict) else a.option
            txt = a['text'] if isinstance(a, dict) else _text_with_entities_str(a.text)
            option_text_map[bytes(opt)] = txt

    res = poll_update.results
    rows = []
    for item in getattr(res, 'results', None) or []:
        opt_bytes = bytes(item.option)
        rows.append(
            {
                'option': opt_bytes.decode('utf-8', errors='replace'),
                'text': option_text_map.get(opt_bytes),
                'voters': item.voters,
                'chosen': bool(item.chosen),
                'correct': item.correct,
            }
        )
    return {
        'poll_id': poll_update.poll_id,
        'total_voters': getattr(res, 'total_voters', None),
        'can_view_stats': getattr(res, 'can_view_stats', None),
        'solution': getattr(res, 'solution', None),
        'results': rows,
    }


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

    async def send_message(self, peer, text, *, reply_to=None, **kwargs):
        if reply_to is not None:
            kwargs['reply_to'] = reply_to
        return await self._client.send_message(peer, text, **kwargs)

    async def send_file(self, peer, file, *, reply_to=None, **kwargs):
        if reply_to is not None:
            kwargs['reply_to'] = reply_to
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

    async def forward_messages(
        self,
        to_peer,
        from_peer,
        message_ids,
        *,
        silent=False,
        drop_author=False,
        drop_media_captions=False,
        noforwards=False,
    ):
        log.debug('forward_messages count=%d', len(message_ids))
        return await self._client(
            functions.messages.ForwardMessagesRequest(
                from_peer=from_peer,
                id=list(message_ids),
                to_peer=to_peer,
                silent=silent or None,
                drop_author=drop_author or None,
                drop_media_captions=drop_media_captions or None,
                noforwards=noforwards or None,
            )
        )

    def is_channel_peer(self, peer) -> bool:
        return isinstance(
            peer,
            (
                types.InputPeerChannel,
                types.InputPeerChannelFromMessage,
                types.InputChannel,
                types.Channel,
                types.PeerChannel,
            ),
        )

    async def verify_messages_in_peer(self, peer, message_ids) -> None:
        """Verify that every message ID exists in ``peer`` before deleting anything."""
        ids = [int(mid) for mid in message_ids]
        fetched = await self._client.get_messages(peer, ids=ids)
        if fetched is None:
            items = []
        elif isinstance(fetched, (list, tuple)):
            items = list(fetched)
        else:
            items = [fetched]

        expected_peer_id: int | None = None
        if not isinstance(peer, types.InputPeerSelf):
            try:
                expected_peer_id = utils.get_peer_id(peer)
            except (TypeError, ValueError):
                expected_peer_id = None

        found_ids: set[int] = set()
        for msg in items:
            if msg is None or isinstance(msg, types.MessageEmpty):
                continue
            msg_id = getattr(msg, 'id', None)
            if not isinstance(msg_id, int):
                continue
            if expected_peer_id is not None:
                msg_chat_id = getattr(msg, 'chat_id', None)
                if msg_chat_id is None and getattr(msg, 'peer_id', None) is not None:
                    try:
                        msg_chat_id = utils.get_peer_id(msg.peer_id)
                    except (TypeError, ValueError):
                        msg_chat_id = None
                if msg_chat_id is not None and int(msg_chat_id) != int(expected_peer_id):
                    continue
            found_ids.add(msg_id)

        missing = [mid for mid in ids if mid not in found_ids]
        if missing:
            missing_str = ', '.join(str(m) for m in missing)
            raise UserError(
                f'Message IDs do not belong to the target chat or were not found: {missing_str}'
            )

    async def delete_messages(self, peer, message_ids, *, revoke=True):
        ids = [int(mid) for mid in message_ids]
        if not revoke and self.is_channel_peer(peer):
            raise UserError(
                'revoke=false (delete for self only) is not supported in channels or supergroups'
            )
        await self.verify_messages_in_peer(peer, ids)
        log.debug('delete_messages count=%d revoke=%s', len(ids), revoke)
        return await self._client.delete_messages(peer, ids, revoke=revoke)

    async def pin_message(self, peer, message_id, *, notify=False, pm_oneside=False):
        log.debug('pin_message id=%d', message_id)
        return await self._client(
            functions.messages.UpdatePinnedMessageRequest(
                peer=peer,
                id=message_id,
                silent=(not notify) or None,
                pm_oneside=pm_oneside or None,
            )
        )

    async def unpin_message(self, peer, message_id, *, notify=False):
        log.debug('unpin_message id=%d', message_id)
        return await self._client(
            functions.messages.UpdatePinnedMessageRequest(
                peer=peer,
                id=message_id,
                silent=(not notify) or None,
                unpin=True,
            )
        )

    async def mark_read(
        self,
        peer,
        *,
        max_id=None,
        clear_mentions=False,
        clear_reactions=False,
    ):
        log.debug('mark_read max_id=%s', max_id)
        return await self._client.send_read_acknowledge(
            peer,
            max_id=max_id,
            clear_mentions=clear_mentions,
            clear_reactions=clear_reactions,
        )

    async def get_all_drafts(self) -> list[dict]:
        result = await self._client(functions.messages.GetAllDraftsRequest())
        updates = getattr(result, 'updates', None)
        if updates is None:
            updates = [result] if isinstance(result, types.UpdateDraftMessage) else []
        drafts: list[dict] = []
        for u in updates:
            if not isinstance(u, types.UpdateDraftMessage):
                continue
            if not isinstance(u.draft, types.DraftMessage):
                continue
            reply_to_obj = getattr(u.draft, 'reply_to', None)
            drafts.append(
                {
                    'chat_id': utils.get_peer_id(u.peer),
                    'text': u.draft.message,
                    'date': u.draft.date,
                    'reply_to_msg_id': getattr(reply_to_obj, 'reply_to_msg_id', None),
                    'no_webpage': bool(getattr(u.draft, 'no_webpage', False)),
                }
            )
        log.debug('get_all_drafts count=%d', len(drafts))
        return drafts

    async def save_draft(self, peer, message, *, reply_to=None, no_webpage=False):
        log.debug('save_draft chars=%d', len(message))
        return await self._client(
            functions.messages.SaveDraftRequest(
                peer=peer,
                message=message,
                no_webpage=no_webpage or None,
                reply_to=types.InputReplyToMessage(reply_to) if reply_to else None,
            )
        )

    async def send_reaction(self, peer, message_id, *, emoji=None, remove=False, big=False):
        log.debug('send_reaction id=%d remove=%s', message_id, remove)
        return await self._client(
            functions.messages.SendReactionRequest(
                peer=peer,
                msg_id=message_id,
                big=big or None,
                reaction=[] if remove else [types.ReactionEmoji(emoticon=emoji)],
            )
        )

    async def get_reactions_list(self, peer, message_id, *, emoji=None, limit=50) -> dict:
        result = await self._client(
            functions.messages.GetMessageReactionsListRequest(
                peer=peer,
                id=message_id,
                limit=limit,
                reaction=types.ReactionEmoji(emoticon=emoji) if emoji else None,
            )
        )
        entities = {
            utils.get_peer_id(e): _entity_summary(e)
            for e in list(getattr(result, 'users', [])) + list(getattr(result, 'chats', []))
        }
        items: list[dict] = []
        for item in getattr(result, 'reactions', []):
            pid = utils.get_peer_id(item.peer_id)
            if isinstance(item.reaction, types.ReactionEmoji):
                reaction_str = item.reaction.emoticon
            elif isinstance(item.reaction, types.ReactionCustomEmoji):
                reaction_str = f'custom:{item.reaction.document_id}'
            elif isinstance(item.reaction, types.ReactionPaid):
                reaction_str = 'paid'
            else:
                reaction_str = type(item.reaction).__name__
            entry = {
                'peer_id': pid,
                'reaction': reaction_str,
                'date': item.date,
                'big': bool(item.big),
                'unread': bool(item.unread),
                'my': bool(item.my),
            }
            if pid in entities:
                entry['sender'] = entities[pid]
            items.append(entry)
        log.debug('get_reactions_list id=%d count=%d', message_id, len(items))
        return {
            'count': getattr(result, 'count', len(items)),
            'reactions': items,
            'next_offset': getattr(result, 'next_offset', None),
        }

    def poll_info(self, m) -> dict | None:
        media = getattr(m, 'media', None)
        if not isinstance(media, types.MessageMediaPoll):
            return None
        poll = media.poll
        return {
            'id': poll.id,
            'hash': getattr(poll, 'hash', 0),
            'question': _text_with_entities_str(poll.question),
            'closed': bool(getattr(poll, 'closed', False)),
            'public_voters': bool(getattr(poll, 'public_voters', False)),
            'multiple_choice': bool(getattr(poll, 'multiple_choice', False)),
            'quiz': bool(getattr(poll, 'quiz', False)),
            'answers': [
                {
                    'text': _text_with_entities_str(a.text),
                    'option': bytes(a.option),
                }
                for a in (poll.answers or [])
            ],
        }

    async def create_poll(
        self,
        peer,
        question,
        options,
        *,
        multiple_choice=False,
        quiz=False,
        correct_option=None,
        public_voters=False,
        silent=False,
    ):
        poll = types.Poll(
            id=0,
            question=types.TextWithEntities(text=question, entities=[]),
            answers=[
                types.PollAnswer(
                    text=types.TextWithEntities(text=opt, entities=[]),
                    option=str(i).encode('utf-8'),
                )
                for i, opt in enumerate(options)
            ],
            hash=0,
            public_voters=public_voters or None,
            multiple_choice=multiple_choice or None,
            quiz=quiz or None,
        )
        media = types.InputMediaPoll(
            poll=poll,
            correct_answers=[correct_option] if (quiz and correct_option is not None) else None,
        )
        log.debug('create_poll options=%d quiz=%s', len(options), quiz)
        return await self._client.send_file(peer, media, silent=silent or None)

    async def vote_poll(self, peer, message_id, options_bytes) -> dict:
        log.debug('vote_poll id=%d choices=%d', message_id, len(options_bytes))
        result = await self._client(
            functions.messages.SendVoteRequest(
                peer=peer,
                msg_id=message_id,
                options=list(options_bytes),
            )
        )
        return _extract_poll_results(result)

    async def get_poll_results(self, peer, message_id, poll_hash=0) -> dict:
        log.debug('get_poll_results id=%d', message_id)
        result = await self._client(
            functions.messages.GetPollResultsRequest(
                peer=peer,
                msg_id=message_id,
                poll_hash=poll_hash,
            )
        )
        return _extract_poll_results(result)

    async def open_webapp(
        self,
        *,
        mode,
        bot,
        peer=None,
        url=None,
        short_name=None,
        start_param=None,
        platform='web',
        compact=False,
    ) -> dict:
        bot_input = await self._client.get_input_entity(bot)
        if mode == 'button':
            request = functions.messages.RequestWebViewRequest(
                peer=peer,
                bot=bot_input,
                platform=platform,
                url=url,
                start_param=start_param,
                compact=compact or None,
            )
        elif mode == 'main':
            request = functions.messages.RequestMainWebViewRequest(
                peer=peer,
                bot=bot_input,
                platform=platform,
                start_param=start_param,
                compact=compact or None,
            )
        elif mode == 'app':
            request = functions.messages.RequestAppWebViewRequest(
                peer=peer,
                app=types.InputBotAppShortName(
                    bot_id=_as_input_user(bot_input),
                    short_name=short_name,
                ),
                platform=platform,
                start_param=start_param,
                compact=compact or None,
            )
        elif mode == 'simple':
            request = functions.messages.RequestSimpleWebViewRequest(
                bot=bot_input,
                platform=platform,
                url=url,
                start_param=start_param,
                compact=compact or None,
            )
        else:
            raise UserError(f'Unsupported Mini App mode: {mode}')

        log.debug('open_webapp mode=%s platform=%s', mode, platform)
        res = await self._client(request)
        return {
            'url': res.url,
            'query_id': getattr(res, 'query_id', None),
            'fullsize': getattr(res, 'fullsize', None),
        }
