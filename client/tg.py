#!/usr/bin/env python3
"""Local Telegram user client. Credentials and session stay in private/."""
import argparse
import asyncio
import fcntl
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from dotenv import dotenv_values
from telethon import TelegramClient, errors, events, utils
from telethon.tl import functions, types

ROOT = Path(__file__).resolve().parent
# Session and API credentials. TG_PRIVATE_DIR lets one copy of this file serve several accounts.
# From a fresh clone (client/tg.py) the default is the same folder the MCP server and the
# trigger listener use: <repo>/accounts/<TG_ACCOUNT_DIR or main>/private.
_DEFAULT_PRIVATE = (ROOT.parent / 'accounts' / os.environ.get('TG_ACCOUNT_DIR', 'main') / 'private'
                    if ROOT.name == 'client' else ROOT / 'private')
PRIVATE = Path(os.environ.get('TG_PRIVATE_DIR') or _DEFAULT_PRIVATE)
DEVICE_MODEL = os.environ.get('TG_DEVICE_MODEL', 'telegram-user-mcp')

# Files for sending live only in the outbox; anything else on the host (sessions,
# credentials) can never be attached. Agents copy files here or pass a URL.
STACK = (ROOT.parent.parent if ROOT.parent.name == 'accounts' else
         ROOT.parent if ROOT.name == 'client' else PRIVATE.parent)
OUTBOX = Path(os.environ.get('TG_OUTBOX') or (STACK / 'outbox'))
MAX_FILE_BYTES = 2000 * 1024 * 1024  # Telegram limit for non-Premium accounts
MAX_ALBUM = 10
# Repeat periods Telegram accepts for scheduled messages (Premium only; one message, not an album).
REPEAT_PERIODS = {'daily': 86400, 'weekly': 7 * 86400, 'biweekly': 14 * 86400, 'monthly': 30 * 86400,
                  'quarterly': 91 * 86400, 'semiannual': 182 * 86400, 'yearly': 365 * 86400}
WHEN_ONLINE = 0x7FFFFFFE  # special schedule date: deliver when the recipient comes online
RICH_TEXT_LIMIT = 8192  # characters Telegram apps show before "Show more" (measured)
LOCK_WAIT = int(os.environ.get('TG_LOCK_WAIT', '60'))  # seconds a command queues for the account
SEND_REQUESTS = ('SendMessageRequest', 'SendMediaRequest', 'SendMultiMediaRequest')


class Client(TelegramClient):
    """TelegramClient that can add fields to outgoing send requests.

    Telethon 1.46 send_file() drops noforwards and schedule_repeat_period, so they are
    set on the raw request right before it is serialized.
    """
    send_overrides = None

    async def __call__(self, request, ordered=False, flood_sleep_threshold=None):
        if self.send_overrides and type(request).__name__ in SEND_REQUESTS:
            for key, value in self.send_overrides.items():
                if hasattr(request, key):
                    setattr(request, key, value)
        return await super().__call__(request, ordered, flood_sleep_threshold)


def ogg_opus_duration(path):
    """Exact length of an Ogg Opus file from its last granule position; None if not Ogg Opus."""
    with open(path, 'rb') as f:
        head = f.read(4096)
        i = head.find(b'OpusHead')
        if i < 0 or len(head) < i + 12:
            return None
        pre_skip = int.from_bytes(head[i + 10:i + 12], 'little')
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 65536))
        tail = f.read()
    j = tail.rfind(b'OggS')
    if j < 0 or len(tail) < j + 14:
        return None
    granule = int.from_bytes(tail[j + 6:j + 14], 'little', signed=True)
    return max(0.0, (granule - pre_skip) / 48000)


def voice_attributes(path):
    """Telethon reads a wrong voice length from some Ogg files; set the exact one."""
    seconds = ogg_opus_duration(path)
    if seconds is None:
        return None
    return [types.DocumentAttributeAudio(duration=max(1, round(seconds)), voice=True)]


def schedule_arg(value):
    """'online', '+30m' / '+2h' / '+3d', or an ISO date/time (no offset = UTC)."""
    from datetime import timedelta
    value = value.strip()
    if value.lower() == 'online':
        return WHEN_ONLINE
    m = re.fullmatch(r'\+(\d+)\s*([mhd])', value.lower())
    if m:
        amount, unit = int(m.group(1)), m.group(2)
        at = datetime.now(timezone.utc) + timedelta(**{dict(m='minutes', h='hours', d='days')[unit]: amount})
    else:
        try:
            at = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            raise argparse.ArgumentTypeError('Use online, +30m, +2h, +3d, or an ISO time like 2026-12-24T09:00:00+03:00')
        at = at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)
    if at <= datetime.now(timezone.utc) + timedelta(seconds=30):
        raise argparse.ArgumentTypeError('The send time must be at least 30 seconds in the future')
    if at > datetime.now(timezone.utc) + timedelta(days=365):
        raise argparse.ArgumentTypeError('Telegram schedules at most about a year ahead')
    return at


def schedule_label(at):
    return None if at is None else 'when the recipient is online' if at == WHEN_ONLINE else at.isoformat()


class UserError(Exception):
    pass


def emit(value):
    print(json.dumps(value, ensure_ascii=False, default=str), flush=True)


def parse_target(value):
    """Return (entity, message_id, topic_id); never auto-join invite links."""
    value = value.strip()
    if value == 'me':
        return 'me', None, None
    if re.fullmatch(r'-?\d+', value):
        return int(value), None, None
    if value.startswith('@') and re.fullmatch(r'@[A-Za-z0-9_]+', value):
        return value, None, None
    if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]+', value):
        return value, None, None
    if value.startswith(('t.me/', 'telegram.me/')):
        value = 'https://' + value
    u = urlparse(value)
    if u.scheme not in ('http', 'https') or u.hostname not in ('t.me', 'telegram.me', 'www.t.me'):
        raise UserError('Expected a Telegram link, @username, numeric chat ID, or me')
    parts = [p for p in u.path.split('/') if p]
    if not parts or parts[0] in ('joinchat', 'addlist', 'share', 'proxy', 'socks') or parts[0].startswith('+'):
        raise UserError('Invite/service links are not chat targets; no automatic joining')
    if parts[0] == 's':
        parts = parts[1:]
    if not parts:
        raise UserError('Missing Telegram username')
    if parts[0] == 'c':
        if len(parts) < 2 or not parts[1].isdigit():
            raise UserError('Invalid private chat link')
        entity, tail = int('-100' + parts[1]), parts[2:]
    else:
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]+', parts[0]):
            raise UserError('Invalid Telegram username')
        entity, tail = parts[0], parts[1:]
    if len(tail) > 2 or any(not t.isdigit() or int(t) < 1 for t in tail):
        raise UserError('Invalid post/topic link')
    query = parse_qs(u.query)
    if 'comment' in query:
        raise UserError('Comment links require resolving the linked discussion; use the channel post link first')
    message = int(tail[-1]) if tail else None
    topic = int(tail[0]) if len(tail) == 2 else None
    if query.get('thread'):
        topic = int(query['thread'][0])
    return entity, message, topic


def username_of(entity):
    """Main @username, or the first active one for accounts with several (collectible) names."""
    name = getattr(entity, 'username', None)
    if name:
        return name
    for u in getattr(entity, 'usernames', None) or []:
        if getattr(u, 'active', False):
            return u.username
    return None


def rich_plain(node):
    """Readable plain text of a rich block tree (to_dict form), for search, history and export."""
    if isinstance(node, list):
        return '\n'.join(t for t in (rich_plain(x) for x in node) if t)
    if not isinstance(node, dict):
        return ''
    kind = node.get('_', '')
    if kind == 'TextPlain':
        return node.get('text') or ''
    if kind == 'TextConcat':
        return ''.join(rich_plain(t) for t in node.get('texts') or [])
    if 'source' in node:  # TextMath, PageBlockMath
        return node.get('source') or ''
    if kind.startswith('Text'):
        return rich_plain(node.get('text')) if isinstance(node.get('text'), dict) else ''
    if kind == 'PageTableRow':
        return ' | '.join(rich_plain(c) for c in node.get('cells') or [])
    if kind.startswith('PageListItem'):
        mark = ('[x] ' if node.get('checked') else '[ ] ') if node.get('checkbox') else '- '
        body = rich_plain(node.get('text') if 'text' in node else node.get('blocks'))
        return mark + body
    parts = [rich_plain(node.get(k)) for k in ('title', 'text', 'blocks', 'items', 'rows', 'caption')]
    return '\n'.join(t for t in parts if t)


async def complete_rich(client, m, peer=None):
    """A long rich message arrives cut (part=True; apps show "Show more"). Fetch the whole one."""
    rich = getattr(m, 'rich_message', None)
    if rich is None or not getattr(rich, 'part', False):
        return m
    try:
        peer = peer or await m.get_input_chat()
        result = await client(functions.messages.GetRichMessageRequest(peer=peer, id=m.id))
    except errors.FloodWaitError:
        raise
    except Exception:
        return m  # keep the cut version; part stays True in the record
    for full in getattr(result, 'messages', []):
        if full.id == m.id and getattr(full, 'rich_message', None) is not None:
            m.rich_message = full.rich_message
    return m


def rich_text(rich):
    return rich_plain([b.to_dict() for b in rich.blocks]) if rich is not None else ''


def message_text(m):
    """Message text; for a rich message (empty raw text) the plain text of its blocks."""
    return m.raw_text or rich_text(getattr(m, 'rich_message', None))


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
    return dict(type='inline' if isinstance(markup, types.ReplyInlineMarkup) else 'keyboard',
                rows=[[button_record(b) for b in row.buttons] for row in rows])


def message_record(m):
    f = m.file
    rich = getattr(m, 'rich_message', None)
    return dict(id=m.id, chat_id=m.chat_id, date=m.date, sender_id=m.sender_id,
                text=message_text(m), grouped_id=m.grouped_id,
                reply_to_msg_id=m.reply_to_msg_id,
                edit_date=getattr(m, 'edit_date', None), buttons=buttons_of(m),
                file=None if not f else dict(name=f.name, ext=f.ext, size=f.size,
                                             mime_type=f.mime_type),
                views=m.views, forwards=m.forwards,
                rich_message=None if rich is None else dict(
                    blocks=[b.to_dict() for b in rich.blocks],
                    partial=bool(rich.part), rtl=bool(rich.rtl),
                    photo_count=len(rich.photos), document_count=len(rich.documents)))


def rich_content(args):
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


def validate_rich_target(args):
    entity, message_id, topic = parse_target(args.target)
    if message_id or topic:
        raise UserError('Use a chat target; pass the message ID explicitly for rich-edit or --reply-to')
    return entity


def has_attachment(m):
    """A photo, video or file (not a link preview): its text is a caption."""
    media = getattr(m, "media", None)
    return media is not None and not isinstance(media, types.MessageMediaWebPage)


async def edit_text(client, args):
    """Edit the text, or the caption of a photo/file, of one of the account's own messages."""
    peer, _, _ = await resolve(client, args.target)
    m = await client.get_messages(peer, ids=args.message_id)
    if not m:
        raise UserError('Message unavailable or deleted')
    if not m.out:
        raise UserError('Only messages sent by this account can be edited')
    if getattr(m, 'rich_message', None) is not None:
        raise UserError('This is a rich message: edit it with rich-edit')
    kind = 'caption' if has_attachment(m) else 'text'
    record = dict(operation='edit', message_id=m.id, chat_id=m.chat_id, edits=kind,
                  attachment=media_kind(m) if kind == 'caption' else None,
                  old_text=m.raw_text, new_chars=len(args.text))
    if not args.execute:
        emit(dict(record, dry_run=True,
                  note='Nothing changed. Check the message, then repeat with execute: true (--execute on the command line).'))
        return
    result = await client.edit_message(peer, m.id, args.text, link_preview=False)
    after = await client.get_messages(peer, ids=m.id)
    record.update(status='verified' if after and after.raw_text.strip() else 'accepted_unverified',
                  text=after.raw_text if after else None, attachment_kept=has_attachment(after) if kind == 'caption' else None)
    emit(record)


def pick_button(m, text=None, position=None):
    """(row, column, button) chosen by position, exact text, or a unique part of the text."""
    rows = getattr(getattr(m, 'reply_markup', None), 'rows', None) or []
    flat = [(i, j, b) for i, row in enumerate(rows) for j, b in enumerate(row.buttons)]
    if not flat:
        raise UserError('This message has no buttons')
    if position is not None:
        found = [x for x in flat if (x[0], x[1]) == tuple(position)]
    else:
        found = ([x for x in flat if x[2].text == text]
                 or [x for x in flat if text.casefold() in x[2].text.casefold()])
    if len(found) != 1:
        names = ', '.join(f'[{i},{j}] {b.text}' for i, j, b in flat)
        raise UserError(f'{len(found)} buttons match; pass the exact text or position. Buttons: {names}')
    return found[0]


async def click_button(client, args):
    """Press a button under a message, then read back what the bot did."""
    peer, _, _ = await resolve(client, args.target)
    m = await client.get_messages(peer, ids=args.message_id)
    if not m:
        raise UserError('Message unavailable or deleted')
    row, column, button = pick_button(m, args.text, args.position)
    record = dict(operation='click', chat_id=m.chat_id, message_id=m.id, row=row, column=column,
                  button=button_record(button))
    if not args.execute:
        emit(dict(record, dry_run=True, buttons=buttons_of(m),
                  note='Nothing pressed. Repeat with execute: true (--execute on the command line).'))
        return
    kind = record['button']['kind']
    if kind == 'callback':
        request = functions.messages.GetBotCallbackAnswerRequest(
            peer=await client.get_input_entity(peer), msg_id=m.id, data=button.type.data)
        try:
            answer = await client(request)
            record['answer'] = dict(text=answer.message, alert=bool(answer.alert), url=answer.url)
        except errors.BotResponseTimeoutError:
            record['answer'] = None
            record['note'] = 'The bot did not answer the press in time; its reply may still come'
    elif kind == 'text':
        sent = await client.send_message(peer, button.text, parse_mode=None)
        record['sent_message_id'] = sent.id
    elif kind == 'request_peer':
        if not args.share:
            raise UserError('This button asks to pick a chat: pass share (the chat @username, link or id)')
        shared, _, _ = await resolve(client, args.share)
        await client(functions.messages.SendBotRequestedPeerRequest(
            peer=await client.get_input_entity(peer), msg_id=m.id, button_id=button.type.button_id,
            requested_peers=[await client.get_input_entity(shared)]))
        record['shared'] = args.share
    elif kind == 'url':
        record['note'] = 'A link button only opens its url; nothing was sent'
    else:
        raise UserError(f'Buttons of kind {kind} are not supported')
    await asyncio.sleep(args.wait)
    after = await client.get_messages(peer, ids=m.id)
    record['message_after'] = message_record(after) if after else None
    newer = [x async for x in client.iter_messages(peer, min_id=m.id, limit=args.limit)]
    for x in newer:
        await complete_rich(client, x)
    record['new_messages'] = [message_record(x) for x in reversed(newer)]
    record['status'] = 'pressed'
    emit(record)


async def write_rich(client, args, content):
    peer, _, _ = await resolve(client, args.target)
    if args.command == 'rich-edit':
        old = await client.get_messages(peer, ids=args.message_id)
        if has_attachment(old):
            # Telegram accepts this edit but drops the caption and keeps only the picture.
            raise UserError('This message has a photo or file. A rich message cannot replace its caption '
                            '(Telegram would erase the caption): edit the caption with edit instead')
    if args.command == 'rich-send':
        request = functions.messages.SendMessageRequest(
            peer=peer, message='', rich_message=content,
            silent=args.silent or None, random_id=args.random_id,
            reply_to=types.InputReplyToMessage(args.reply_to) if args.reply_to else None)
    else:
        request = functions.messages.EditMessageRequest(
            peer=peer, id=args.message_id, rich_message=content)
    # Persist the target and random_id before sending. Never store the body or secrets.
    import tempfile
    receipts = PRIVATE / 'rich-receipts'
    receipts.mkdir(mode=0o700, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='operation-', suffix='.json', dir=receipts)
    os.close(fd)
    receipt = Path(name)
    record = dict(operation=args.command, target=args.target, status='pending',
                  random_id=getattr(request, 'random_id', None),
                  message_id=getattr(args, 'message_id', None))
    receipt.write_text(json.dumps(record))
    try:
        result = await client(request)
    except errors.RPCError as exc:
        # Telegram answered with an error: nothing was sent or changed.
        record.update(status='rejected', error=rpc_code(exc))
        receipt.write_text(json.dumps(record))
        emit(dict(operation=args.command, status='rejected', note='Telegram refused it; nothing was sent or changed'))
        raise
    except Exception as exc:
        record.update(status='failed_or_unknown', error=type(exc).__name__)
        receipt.write_text(json.dumps(record))
        emit(dict(operation=args.command, status='failed_or_unknown', receipt=str(receipt),
                  random_id=record['random_id'], retry_note='Check the target before retrying; reuse random_id for sends'))
        raise
    # Mark server acceptance before readback, so a verification error cannot trigger a resend.
    ids = [u.id for u in getattr(result, 'updates', []) if isinstance(u, types.UpdateMessageID)]
    if isinstance(result, types.UpdateShortSentMessage):
        ids = [result.id]
    if args.command == 'rich-edit':
        ids = [args.message_id]
    if not ids:
        ids = [u.message.id for u in getattr(result, 'updates', [])
               if isinstance(u, (types.UpdateNewMessage, types.UpdateNewChannelMessage))]
    ids = list(dict.fromkeys(ids))
    record.update(status='accepted', message_ids=ids)
    receipt.write_text(json.dumps(record))
    try:
        checks = []
        for message_id in ids:
            m = await client.get_messages(peer, ids=message_id)
            collapsed = bool(getattr(getattr(m, 'rich_message', None), 'part', False))
            await complete_rich(client, m, peer)
            rich = getattr(m, 'rich_message', None)
            checks.append(dict(message_id=message_id, chat_id=m.chat_id, sender_id=m.sender_id,
                               via_bot_id=m.via_bot_id, rich_message=rich is not None,
                               collapsed=collapsed or None, text_chars=len(rich_text(rich)) if rich else 0,
                               block_types=[type(b).__name__ for b in rich.blocks] if rich else []))
        verified = checks and all(c['rich_message'] for c in checks)
        if any(c['collapsed'] for c in checks):
            record['note'] = (f'Long message: Telegram apps show about the first {RICH_TEXT_LIMIT} characters '
                              'and the rest behind "Show more"')
        record.update(status='verified' if verified else 'accepted_unverified', messages=checks)
    except Exception as exc:
        record.update(status='accepted_unverified', verification_error=type(exc).__name__)
    receipt.write_text(json.dumps(record, ensure_ascii=False, indent=2))
    emit(dict(record, receipt=str(receipt)))


def outbox_file(value):
    OUTBOX.mkdir(mode=0o700, parents=True, exist_ok=True)
    base = OUTBOX.resolve()
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    path = path.resolve()  # follows symlinks: a link to a private file is rejected
    if path == base or base not in path.parents:
        raise UserError(f'Files must be inside the outbox {base}')
    if not path.is_file():
        raise UserError(f'File not found in the outbox: {value}')
    size = path.stat().st_size
    if size == 0:
        raise UserError(f'File is empty: {path.name}')
    if size > MAX_FILE_BYTES:
        raise UserError(f'File exceeds the 2000 MiB Telegram limit: {path.name}')
    return path


def check_url(value):
    u = urlparse(value)
    if u.scheme not in ('http', 'https') or not u.hostname:
        raise UserError('Only http(s) URLs can be fetched')
    return value


def fetch_url(url):
    import shutil
    import tempfile
    import urllib.request
    OUTBOX.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = re.sub(r'[^A-Za-z0-9._-]+', '_', Path(urlparse(url).path).name)[-120:].strip('._') or 'file'
    folder = Path(tempfile.mkdtemp(prefix='url-', dir=OUTBOX))
    dest = folder / name
    total = 0
    try:
        request = urllib.request.Request(url, headers={'User-Agent': 'tg-outbox/1.0'})
        with urllib.request.urlopen(request, timeout=60) as response, dest.open('wb') as out:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_FILE_BYTES:
                    raise UserError('URL content exceeds the 2000 MiB Telegram limit')
                out.write(chunk)
    except UserError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise UserError(f'Could not download the URL ({type(exc).__name__})')
    if total == 0:
        shutil.rmtree(folder, ignore_errors=True)
        raise UserError('URL returned an empty file')
    return dest


def validate_send(args):
    entity, message_id, topic = parse_target(args.target)
    if message_id or topic:
        raise UserError('Use a chat target (@username, ID or me), not a message link')
    files = [outbox_file(f) for f in args.file]
    if args.url:
        check_url(args.url)
    count = len(files) + (1 if args.url else 0)
    if count > MAX_ALBUM:
        raise UserError(f'At most {MAX_ALBUM} files per send (one album)')
    if args.thumb and count != 1:
        raise UserError('--thumb works only with exactly one file')
    if getattr(args, 'voice', False) and count != 1:
        raise UserError('--voice works only with exactly one audio file')
    thumb = outbox_file(args.thumb) if args.thumb else None
    if not count and not (args.text or '').strip():
        raise UserError('Nothing to send: pass --text and/or files')
    if getattr(args, 'repeat', None):
        if getattr(args, 'at', None) in (None, WHEN_ONLINE):
            raise UserError('--repeat needs --at with the first send time')
        if count > 1:
            raise UserError('Telegram repeats only a single message, not an album')
    return files, thumb


async def send_messages(client, args, files, thumb):
    peer, _, _ = await resolve(client, args.target)
    recipient = await client.get_entity(peer)
    if not isinstance(recipient, types.User):
        raise UserError('Sending is limited to private chats (a user or me)')
    who = dict(id=recipient.id, username=recipient.username, bot=bool(recipient.bot),
               name=' '.join(filter(None, (recipient.first_name, recipient.last_name))) or None)
    text = args.text or ''
    planned = [dict(name=f.name, size=f.stat().st_size) for f in files]
    if args.url:
        planned.append(dict(url=args.url))
    if not args.execute:
        emit(dict(operation='send', dry_run=True, recipient=who, files=planned,
                  text_chars=len(text), thumb=thumb.name if thumb else None,
                  scheduled_for=schedule_label(args.at), repeat=args.repeat, protect=args.protect,
                  note='Nothing was sent. Check the recipient, then repeat with execute: true (--execute on the command line).'))
        return
    import shutil
    import tempfile
    fetched = fetch_url(args.url) if args.url else None
    if fetched:
        files = files + [fetched]
    receipts = PRIVATE / 'send-receipts'
    receipts.mkdir(mode=0o700, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='send-', suffix='.json', dir=receipts)
    os.close(fd)
    receipt = Path(name)
    record = dict(operation='send', recipient=who, status='pending',
                  files=[dict(name=f.name, size=f.stat().st_size) for f in files], text_chars=len(text))
    receipt.write_text(json.dumps(record, ensure_ascii=False))
    overrides = {}
    if args.protect:
        overrides['noforwards'] = True
    if args.repeat:
        overrides['schedule_repeat_period'] = REPEAT_PERIODS[args.repeat]
    client.send_overrides = overrides
    schedule = args.at
    record.update(scheduled_for=schedule_label(schedule), repeat=args.repeat, protect=args.protect)
    try:
        if not files:
            result = await client.send_message(peer, text, silent=args.silent or None, schedule=schedule)
        elif len(files) == 1:
            result = await client.send_file(
                peer, str(files[0]), caption=text or None, force_document=args.as_document,
                supports_streaming=not args.as_document, thumb=str(thumb) if thumb else None,
                voice_note=bool(getattr(args, 'voice', False)), silent=args.silent or None, schedule=schedule,
                attributes=voice_attributes(files[0]) if getattr(args, 'voice', False) else None)
        else:
            result = await client.send_file(
                peer, [str(f) for f in files], caption=[text] + [''] * (len(files) - 1),
                force_document=args.as_document, supports_streaming=not args.as_document,
                silent=args.silent or None, schedule=schedule)
    except Exception as exc:
        record.update(status='failed_or_unknown', error=type(exc).__name__)
        receipt.write_text(json.dumps(record, ensure_ascii=False))
        emit(dict(operation='send', status='failed_or_unknown', receipt=str(receipt),
                  retry_note='Check the chat before retrying: the message may have been delivered'))
        raise
    finally:
        client.send_overrides = None
    sent = result if isinstance(result, list) else [result]
    record.update(status='accepted', message_ids=[m.id for m in sent])
    receipt.write_text(json.dumps(record, ensure_ascii=False))
    checks = []
    for m in sent:
        f = m.file
        checks.append(dict(message_id=m.id, chat_id=m.chat_id, date=m.date,
                           kind='voice' if m.voice else 'video' if m.video else 'gif' if m.gif else 'photo' if m.photo
                           else 'document' if m.document else 'text',
                           file=None if not f else dict(name=f.name, size=f.size, mime_type=f.mime_type,
                                                        duration=getattr(f, 'duration', None)),
                           protected=bool(getattr(m, 'noforwards', False)) or None,
                           repeat_seconds=getattr(m, 'schedule_repeat_period', None)))
    status = 'verified'
    if schedule:
        # "When online" to a recipient who is online (always so in Saved Messages) is delivered at once.
        pending = {x.id for x in await client.get_messages(peer, scheduled=True)}
        status = 'scheduled' if any(m.id in pending for m in sent) else 'sent_now'
    record.update(status=status, messages=checks)
    if args.protect and not all(c['protected'] for c in checks):
        record['warning'] = ('Telegram did not keep forwarding protection on this message '
                             '(it never does in Saved Messages)')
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
    record['removed_from_outbox'] = removed
    receipt.write_text(json.dumps(record, ensure_ascii=False, default=str, indent=2))
    emit(dict(record, receipt=str(receipt)))



# ---------------------------------------------------------------------------
# Scheduled messages and voice transcription.

def scheduled_record(m):
    r = message_record(m)
    r['scheduled_for'] = schedule_label(WHEN_ONLINE if m.date and m.date.timestamp() >= WHEN_ONLINE else m.date)
    r['repeat_seconds'] = getattr(m, 'schedule_repeat_period', None)
    r['protected'] = bool(getattr(m, 'noforwards', False))
    return r


async def private_peer(client, target):
    peer, message_id, topic = await resolve(client, target)
    if message_id or topic:
        raise UserError('Use a chat target (@username, ID or me), not a message link')
    entity = await client.get_entity(peer)
    if not isinstance(entity, types.User):
        raise UserError('Scheduled-message changes are limited to private chats (a user or me)')
    return peer


async def list_scheduled(client, args):
    peer, _, _ = await resolve(client, args.target)
    result = await client(functions.messages.GetScheduledHistoryRequest(peer=peer, hash=0))
    messages = sorted(getattr(result, 'messages', []), key=lambda m: m.date)
    for raw in messages:
        emit(scheduled_record(_wrap(client, raw, result)))
    emit(dict(scheduled=len(messages)))


def _wrap(client, raw, result):
    """Give a raw TL message the Telethon helpers (file, chat_id) used by message_record."""
    entities = {utils.get_peer_id(x): x for x in list(getattr(result, 'users', [])) + list(getattr(result, 'chats', []))}
    raw._finish_init(client, entities, None)
    return raw


async def change_scheduled(client, args):
    peer = await private_peer(client, args.target)
    result = await client(functions.messages.GetScheduledHistoryRequest(peer=peer, hash=0))
    found = {m.id: m for m in getattr(result, 'messages', [])}
    missing = [i for i in args.id if i not in found]
    if missing:
        raise UserError(f'No scheduled messages with ids {missing} in this chat')
    action = 'send_now' if args.send_now else 'cancel'
    targets = [scheduled_record(_wrap(client, found[i], result)) for i in args.id]
    if not args.execute:
        emit(dict(operation=action, dry_run=True, messages=targets,
                  note='Nothing changed. Check the messages, then repeat with execute: true (--execute on the command line).'))
        return
    request = (functions.messages.SendScheduledMessagesRequest if args.send_now
               else functions.messages.DeleteScheduledMessagesRequest)(peer=peer, id=list(args.id))
    await client(request)
    left = await client(functions.messages.GetScheduledHistoryRequest(peer=peer, hash=0))
    still = sorted(set(args.id) & {m.id for m in getattr(left, 'messages', [])})
    emit(dict(operation=action, status='done' if not still else 'partial', messages=targets,
              still_scheduled=still))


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


async def transcribe_message(client, peer, msg_id, wait=90):
    """Telegram's own speech-to-text for a voice or video message.

    Without Premium Telegram allows a few short transcriptions per week; the result shows
    how many remain. A pending transcription is finished through an update, so the client
    must receive updates while waiting.
    """
    loop = asyncio.get_running_loop()
    done = loop.create_future()
    state = {}

    async def on_update(update):
        if (isinstance(update, types.UpdateTranscribedAudio) and update.msg_id == msg_id
                and update.transcription_id == state.get('id', update.transcription_id)
                and not update.pending and not done.done()):
            done.set_result(update.text)

    client.add_event_handler(on_update, events.Raw)
    try:
        try:
            r = await client(functions.messages.TranscribeAudioRequest(peer=peer, msg_id=msg_id))
        except errors.RPCError as exc:
            hints = {'PREMIUM_ACCOUNT_REQUIRED': 'needs Telegram Premium or the weekly free quota is used up',
                     'MSG_VOICE_MISSING': 'the message is not a voice or video message',
                     'MSG_VOICE_TOO_LONG': 'the recording is too long to transcribe',
                     'TRANSCRIPTION_FAILED': 'Telegram could not transcribe this recording'}
            code = rpc_code(exc)
            raise UserError(f'{code}: {hints.get(code, "Telegram refused the transcription")}')
        state['id'] = r.transcription_id
        text, pending = r.text, bool(r.pending)
        if pending:
            try:
                text, pending = await asyncio.wait_for(done, wait), False
            except asyncio.TimeoutError:
                pass
        return dict(message_id=msg_id, text=text, pending=pending,
                    trial_remains=r.trial_remains_num,
                    trial_resets_at=datetime.fromtimestamp(r.trial_remains_until_date, timezone.utc)
                    if r.trial_remains_until_date else None)
    finally:
        client.remove_event_handler(on_update)


def load_credentials(keys=('TG_API_ID', 'TG_API_HASH', 'TG_PHONE')):
    """credentials.env first; environment variables only fill what the file lacks.

    So a TG_* variable left in the shell by another tool cannot silently replace the account
    this install logged in with."""
    saved = read_secret_file(PRIVATE / 'credentials.env')
    values, sources = {}, {}
    for key in keys:
        if saved.get(key):
            values[key], sources[key] = saved[key], 'file'
        elif os.environ.get(key):
            values[key], sources[key] = os.environ[key], 'environment'
    return values, sources


def read_secret_file(path):
    if path.exists():
        path.chmod(0o600)
        return dotenv_values(path, interpolate=False)
    return {}


def mask_phone(phone):
    digits = re.sub(r'\D', '', phone or '')
    return '+' + digits[:1] + '*' * max(0, len(digits) - 3) + digits[-2:] if digits else '?'


def ask_credentials():
    """Interactive login: ask for whatever credentials are missing and save them (mode 600).

    Runs only in the owner's own terminal, so secrets never pass through an agent."""
    import getpass
    path = PRIVATE / 'credentials.env'
    saved = read_secret_file(path)
    # Only this install's own file counts here: TG_* variables in the environment are ignored,
    # so login always saves what the owner typed.
    values = {k: saved.get(k) for k in ('TG_API_ID', 'TG_API_HASH', 'TG_PHONE')}
    if all(values.values()):
        return
    print('Telegram API credentials: create an app at https://my.telegram.org/apps', file=sys.stderr)
    while not (values['TG_API_ID'] or '').isdigit():
        values['TG_API_ID'] = input('api_id (digits): ').strip()
    while not re.fullmatch(r'[0-9a-fA-F]{32}', values['TG_API_HASH'] or ''):
        values['TG_API_HASH'] = getpass.getpass('api_hash (32 characters, hidden): ').strip()
    while not re.fullmatch(r'\+\d{7,15}', values['TG_PHONE'] or ''):
        values['TG_PHONE'] = input('Phone number in international format, e.g. +79991234567: ').strip().replace(' ', '')
    saved.update(values)
    path.write_text(''.join(f'{k}={v}\n' for k, v in saved.items() if v))
    path.chmod(0o600)


async def interactive_login(client, phone):
    import getpass
    if await client.is_user_authorized():
        me = await client.get_me()
        emit(dict(authorized=True, user_id=me.id, username=me.username))
        return
    answer = input(f'Send a login code to {mask_phone(phone)}? [y/N] ').strip().lower()
    if answer not in ('y', 'yes', 'д', 'да'):
        raise UserError('Cancelled: no code was requested')
    sent = await client.send_code_request(phone)
    where = 'in the Telegram app' if isinstance(sent.type, types.auth.SentCodeTypeApp) else 'by SMS or call'
    print(f'Telegram sent the code {where}.', file=sys.stderr)
    for _ in range(3):
        code = getpass.getpass('Login code (hidden): ').strip().replace(' ', '').replace('-', '')
        try:
            await client.sign_in(phone, code=code, phone_code_hash=sent.phone_code_hash)
            break
        except errors.PhoneCodeInvalidError:
            print('Wrong code, try again.', file=sys.stderr)
        except errors.PhoneCodeExpiredError:
            raise UserError('The code expired; run login again')
        except errors.SessionPasswordNeededError:
            for _ in range(3):
                try:
                    await client.sign_in(password=getpass.getpass('Two-step verification password (hidden): '))
                    break
                except errors.PasswordHashInvalidError:
                    print('Wrong password, try again.', file=sys.stderr)
            else:
                raise UserError('Wrong password three times; run login again')
            break
    else:
        raise UserError('Wrong code three times; run login again')
    me = await client.get_me()
    emit(dict(authorized=True, user_id=me.id, username=me.username,
              note='Logged in. The session is saved in ' + str(PRIVATE)))


def consume_login_secret(key):
    path = PRIVATE / 'login.env'
    values = read_secret_file(path)
    value = values.get(key)
    if not value:
        raise UserError('Missing ' + key + ' in private/login.env (see README: Login)')
    path.unlink()
    return value


async def resolve(client, target):
    entity, message, topic = parse_target(target)
    try:
        peer = await client.get_input_entity(entity)
    except ValueError:
        if not isinstance(entity, int):
            raise
        # Populate the access-hash cache for private dialogs after first login.
        async for dialog in client.iter_dialogs():
            if dialog.id == entity:
                peer = dialog.input_entity
                break
        else:
            raise UserError('Chat is not accessible to this account')
    return peer, message, topic


async def selected_messages(client, args):
    peer, message_id, topic = await resolve(client, args.target)
    if args.command == 'post' or (args.command == 'download' and message_id):
        if not message_id:
            raise UserError('A link to a specific message is required')
        m = await client.get_messages(peer, ids=message_id)
        if not m:
            raise UserError('Message unavailable or deleted')
        if getattr(args, 'album', False) and m.grouped_id:
            neighbors = await client.get_messages(peer, ids=list(range(max(1, m.id - 20), m.id + 21)))
            for item in sorted((x for x in neighbors if x and x.grouped_id == m.grouped_id), key=lambda x: x.id):
                yield item
        else:
            yield m
        return
    if message_id and not topic:
        raise UserError('For history use a chat link; for one message use post/download')
    kwargs = dict(limit=args.limit, search=getattr(args, 'search', None) or None)
    if topic:
        kwargs['reply_to'] = topic
    if getattr(args, 'before', None):
        kwargs['offset_date'] = args.before
    async for m in client.iter_messages(peer, **kwargs):
        if getattr(args, 'after', None) and m.date < args.after:
            break
        yield m


async def download_record(client, m, out):
    record = message_record(m)
    # Unique directory prevents overwriting originals on reruns.
    import tempfile
    folder = Path(tempfile.mkdtemp(prefix=f'{m.chat_id}_{m.id}_', dir=out))
    ext = m.file.ext or ''
    if not re.fullmatch(r'\.[a-zA-Z0-9]{1,12}', ext):
        ext = '.bin'
    partial = folder / ('media' + ext + '.partial')
    result = await client.download_media(m, file=str(partial))
    if not result:
        raise UserError('Telegram did not return a downloadable file')
    actual = Path(result)
    if m.file.size is not None and actual.stat().st_size != m.file.size:
        raise UserError('Downloaded size differs from Telegram metadata; partial file retained')
    final = folder / ('media' + ext)
    actual.rename(final)
    record['downloaded_to'] = str(final)
    record['downloaded_bytes'] = final.stat().st_size
    (folder / 'message.json').write_text(json.dumps(record, ensure_ascii=False, default=str, indent=2))
    return record


async def download_rich_record(client, m, index, kind, media, out):
    import tempfile
    folder = Path(tempfile.mkdtemp(prefix=f'{m.chat_id}_{m.id}_rich{index}_', dir=out))
    final = folder / ('media' + media_ext(kind, media))
    partial = final.with_name(final.name + '.partial')
    result = await client.download_media(media, file=str(partial))
    if not result:
        raise UserError('Telegram did not return a downloadable file')
    Path(result).rename(final)
    record = dict(id=m.id, chat_id=m.chat_id, date=m.date, text=message_text(m)[:300],
                  rich_file=index, kind=kind, downloaded_to=str(final),
                  downloaded_bytes=final.stat().st_size)
    (folder / 'message.json').write_text(json.dumps(record, ensure_ascii=False, default=str, indent=2))
    return record


async def run(args):
    content = None
    if args.command in ('rich-send', 'rich-edit'):
        validate_rich_target(args)
        content = rich_content(args)
        if not args.execute:
            emit(dict(operation=args.command, target=args.target, dry_run=True,
                      input_type=type(content).__name__,
                      message_id=getattr(args, 'message_id', None),
                      note='Local input check only; no network or send. Repeat with execute: true (--execute on the command line) to send.'))
            return
    send_plan = validate_send(args) if args.command == 'send' else None
    if args.command == 'login':
        if not sys.stdin.isatty():
            raise UserError('login asks for codes and passwords: run it yourself in a terminal, not through an agent')
        ask_credentials()
    credentials, sources = load_credentials()
    if not credentials.get('TG_API_ID') or not credentials.get('TG_API_HASH'):
        if args.command == 'status':
            emit(dict(authorized=False, credentials_configured=False))
            return
        raise UserError('Configure TG_API_ID and TG_API_HASH in private/credentials.env (see README: Login)')
    api_id = credentials['TG_API_ID']
    api_hash = credentials['TG_API_HASH']
    if not api_id.isdigit() or not re.fullmatch(r'[0-9a-fA-F]{32}', api_hash):
        raise UserError('API ID must be numeric; API hash must contain exactly 32 hexadecimal characters')
    if args.command == 'status' and not (PRIVATE / 'account.session').exists():
        # Not logged in yet: answer without connecting, so no empty session is created.
        emit(dict(authorized=False, credentials_configured=True,
                  credentials_source=sorted(set(sources.values()))))
        return
    client = Client(str(PRIVATE / 'account'), int(api_id), api_hash,
                            device_model=DEVICE_MODEL, app_version='1.0',
                            receive_updates=args.command == 'transcribe', flood_sleep_threshold=0,
                            request_retries=2, connection_retries=2)
    await client.connect()
    try:
        authorized = await client.is_user_authorized()
        if args.command == 'status':
            me = await client.get_me() if authorized else None
            emit(dict(authorized=authorized, credentials_configured=True,
                      credentials_source=sorted(set(sources.values())),
                      user_id=me.id if me else None, username=me.username if me else None,
                      premium=bool(me.premium) if me else None))
            return
        if args.command == 'login':
            await interactive_login(client, credentials.get('TG_PHONE'))
            return
        if args.command in ('login-start', 'login-code', 'login-password'):
            pending = PRIVATE / 'pending.json'
            if authorized:
                pending.unlink(missing_ok=True)
                (PRIVATE / 'login.env').unlink(missing_ok=True)
                emit(dict(authorized=True))
                return
            phone = credentials.get('TG_PHONE')
            if args.command == 'login-start':
                if not phone:
                    raise UserError('Missing TG_PHONE in credentials.env')
                result = await client.send_code_request(phone)
                pending.write_text(json.dumps(dict(phone_code_hash=result.phone_code_hash)))
                emit(dict(status='code_sent', delivery=type(result.type).__name__))
                return
            try:
                if args.command == 'login-code':
                    if not pending.exists():
                        raise UserError('Run login-start first')
                    code = consume_login_secret('TG_LOGIN_CODE')
                    await client.sign_in(phone, code=code,
                                         phone_code_hash=json.loads(pending.read_text())['phone_code_hash'])
                else:
                    await client.sign_in(password=consume_login_secret('TG_2FA_PASSWORD'))
            except errors.SessionPasswordNeededError:
                emit(dict(status='password_required'))
                return
            pending.unlink(missing_ok=True)
            me = await client.get_me()
            emit(dict(authorized=True, user_id=me.id, username=me.username))
            return
        if not authorized:
            raise UserError('Account is not authorized; complete login first')
        if content is not None:
            await write_rich(client, args, content)
        elif args.command == 'edit':
            await edit_text(client, args)
        elif args.command == 'click':
            await click_button(client, args)
        elif send_plan is not None:
            await send_messages(client, args, *send_plan)
        elif args.command == 'scheduled':
            await list_scheduled(client, args)
        elif args.command == 'unschedule':
            await change_scheduled(client, args)
        elif args.command == 'transcribe':
            peer, _, _ = await resolve(client, args.target)
            emit(await transcribe_message(client, peer, args.message_id, args.wait))
        elif args.command == 'dialogs':
            async for d in client.iter_dialogs(limit=args.limit):
                emit(dict(id=d.id, title=d.name, username=username_of(d.entity),
                          is_user=d.is_user, is_group=d.is_group, is_channel=d.is_channel))
        elif args.command == 'search':
            # Without an entity Telethon searches every dialog at once. The private-chat
            # filter applies after the results arrive, so scan extra: otherwise groups
            # and channels would eat the limit.
            scan = args.limit * 8 if args.only_private else args.limit
            found = 0
            async for msg in client.iter_messages(None, search=args.query, limit=scan):
                if args.only_private and not msg.is_private:
                    continue
                await complete_rich(client, msg)  # a long rich message arrives cut to its first blocks
                chat = msg.chat
                name = (getattr(chat, 'title', None) or getattr(chat, 'username', None)
                        or ' '.join(filter(None, (getattr(chat, 'first_name', None),
                                                  getattr(chat, 'last_name', None)))) or None)
                emit(dict(chat_id=msg.chat_id, chat=name, is_private=bool(msg.is_private),
                          message_id=msg.id, date=msg.date.isoformat(),
                          text=(msg.text or rich_text(getattr(msg, 'rich_message', None)))[:args.snippet]))
                found += 1
                if found >= args.limit:
                    break
            emit(dict(query=args.query, found=found))
        elif args.command == 'info':
            peer, message, topic = await resolve(client, args.target)
            e = await client.get_entity(peer)
            emit(dict(id=utils.get_peer_id(e), title=getattr(e, 'title', None),
                      username=username_of(e), type=type(e).__name__,
                      message_id=message, topic_id=topic))
        else:
            out = None
            if args.command == 'download':
                out = Path(args.output).expanduser().resolve()
                out.mkdir(parents=True, exist_ok=True)
            inspected = downloaded = 0
            async for m in selected_messages(client, args):
                inspected += 1
                await complete_rich(client, m)
                record = message_record(m)
                if out:
                    if m.file:
                        emit(await download_record(client, m, out))
                        downloaded += 1
                    for i, (kind, media) in enumerate(rich_media(m), 1):
                        emit(await download_rich_record(client, m, i, kind, media, out))
                        downloaded += 1
                    continue
                emit(record)
            if out:
                emit(dict(inspected=inspected, downloaded=downloaded,
                          note=None if downloaded else 'No attachments in the inspected messages'))
    finally:
        await client.disconnect()


# ---------------------------------------------------------------------------
# Full chat export (like Telegram Desktop "Export chat history"): every message
# into one streaming result.json, attachments into files/, optional zip.
# Runs on an in-memory copy of the session (same auth key, same host), so it does
# not hold client.lock for hours and other commands keep working meanwhile.

EXPORT_FORMAT = 'telegram-user-mcp/export-1'
MEDIA_KINDS = ('photo', 'video', 'gif', 'video_note', 'voice', 'audio', 'sticker', 'document')
_cancelled = False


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


def media_filter(value):
    value = (value or 'all').strip().lower()
    if value == 'all':
        return set(MEDIA_KINDS)
    if value == 'none':
        return set()
    kinds = {k.strip() for k in value.split(',') if k.strip()}
    unknown = kinds - set(MEDIA_KINDS)
    if unknown:
        raise argparse.ArgumentTypeError(f'Unknown media kinds: {", ".join(sorted(unknown))}; use all, none or {", ".join(MEDIA_KINDS)}')
    return kinds


def safe_name(name, fallback):
    name = re.sub(r'[^\w.\-]+', '_', name or '', flags=re.UNICODE).strip('._')[-120:]
    return name or fallback


def export_record(m, kind):
    f = m.file
    fwd = m.fwd_from
    record = dict(
        id=m.id, date=m.date, edit_date=m.edit_date, sender_id=m.sender_id,
        sender=utils.get_display_name(m.sender) or None if m.sender else None,
        text=message_text(m), rich=True if getattr(m, 'rich_message', None) is not None else None,
        reply_to_msg_id=m.reply_to_msg_id, grouped_id=m.grouped_id,
        views=m.views, forwards=m.forwards, media_type=kind,
        action=type(m.action).__name__.replace('MessageAction', '') if m.action else None,
        entities=[dict(type=type(e).__name__.replace('MessageEntity', ''), offset=e.offset,
                       length=e.length, url=getattr(e, 'url', None)) for e in (m.entities or [])] or None,
        fwd_from=None if not fwd else dict(
            date=fwd.date, from_id=utils.get_peer_id(fwd.from_id) if fwd.from_id else None,
            from_name=fwd.from_name),
        file=None if not f or kind == 'webpage' else dict(
            name=f.name, size=f.size, mime_type=f.mime_type,
            duration=getattr(f, 'duration', None), path=None))
    return {k: v for k, v in record.items() if v not in (None, [], '') or k in ('id', 'date', 'text')}


class ExportJob:
    """result.json is written as a stream: a crash or cancel still leaves valid JSON."""

    def __init__(self, job_dir):
        self.dir = Path(job_dir)
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.files = self.dir / 'files'
        self.progress_path = self.dir / 'progress.json'
        self.state = dict(job=self.dir.name, status='starting', pid=os.getpid(),
                          started_at=datetime.now(timezone.utc), messages=0, files=0, bytes=0,
                          files_skipped=0, file_errors=0, last_message_date=None)
        self._out = None
        self._count = 0
        self._last_save = 0.0

    def save(self, force=False, **changes):
        import time
        self.state.update(changes)
        now = time.monotonic()
        if not force and now - self._last_save < 2:
            return
        self._last_save = now
        self.state['updated_at'] = datetime.now(timezone.utc)
        tmp = self.progress_path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, default=str, indent=2))
        os.replace(tmp, self.progress_path)

    def open(self, header):
        self._out = (self.dir / 'result.json').open('w', encoding='utf-8')
        self._out.write('{\n')
        for key, value in header.items():
            self._out.write(f'"{key}": {json.dumps(value, ensure_ascii=False, default=str)},\n')
        self._out.write('"messages": [\n')

    def add(self, record):
        self._out.write((',\n' if self._count else '') + json.dumps(record, ensure_ascii=False, default=str))
        self._count += 1

    def close(self, summary):
        if self._out:
            self._out.write('\n],\n"summary": ' + json.dumps(summary, ensure_ascii=False, default=str) + '\n}\n')
            self._out.close()
            self._out = None


async def export_file(client, m, kind, job, args):
    """Download one attachment into files/<kind>/; errors are recorded, not fatal."""
    f = m.file
    if args.max_file_mb and f.size and f.size > args.max_file_mb * 1024 * 1024:
        job.state['files_skipped'] += 1
        return dict(skipped='too_large')
    folder = job.files / kind
    folder.mkdir(parents=True, exist_ok=True)
    ext = f.ext if f.ext and re.fullmatch(r'\.[a-zA-Z0-9]{1,12}', f.ext) else ''
    name = f'{m.id}_' + safe_name(f.name, f'{kind}{ext}')
    if ext and not Path(name).suffix:  # keep the sender's own extension when there is one
        name += ext
    target = folder / name
    partial = target.with_name(target.name + '.partial')
    try:
        result = await client.download_media(m, file=str(partial))
    except errors.FloodWaitError:
        raise
    except Exception as exc:
        partial.unlink(missing_ok=True)
        job.state['file_errors'] += 1
        return dict(error=type(exc).__name__)
    if not result:
        job.state['file_errors'] += 1
        return dict(error='no_file')
    os.replace(result, target)
    size = target.stat().st_size
    job.state['files'] += 1
    job.state['bytes'] += size
    return dict(path=str(target.relative_to(job.dir)), size=size)


def rich_media(m):
    """(kind, Photo/Document) pairs embedded in a rich message: photos, videos, audio, files."""
    rich = getattr(m, 'rich_message', None)
    if rich is None:
        return []
    out = [('photo', p) for p in rich.photos if isinstance(p, types.Photo)]
    for d in rich.documents:
        if not isinstance(d, types.Document):
            continue
        attrs = {type(a).__name__: a for a in d.attributes}
        kind = ('video' if 'DocumentAttributeVideo' in attrs else
                'voice' if getattr(attrs.get('DocumentAttributeAudio'), 'voice', False) else
                'audio' if 'DocumentAttributeAudio' in attrs else 'document')
        out.append((kind, d))
    return out


def media_ext(kind, media):
    if isinstance(media, types.Photo):
        return '.jpg'
    ext = utils.get_extension(media) or ''
    return ext if re.fullmatch(r'\.[a-zA-Z0-9]{1,12}', ext) else '.bin'


async def export_rich_file(client, m, index, kind, media, job, args):
    size = getattr(media, 'size', None)
    if args.max_file_mb and size and size > args.max_file_mb * 1024 * 1024:
        job.state['files_skipped'] += 1
        return dict(kind=kind, skipped='too_large')
    folder = job.files / kind
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f'{m.id}_rich{index}{media_ext(kind, media)}'
    partial = target.with_name(target.name + '.partial')
    try:
        result = await client.download_media(media, file=str(partial))
    except errors.FloodWaitError:
        raise
    except Exception as exc:
        partial.unlink(missing_ok=True)
        job.state['file_errors'] += 1
        return dict(kind=kind, error=type(exc).__name__)
    if not result:
        job.state['file_errors'] += 1
        return dict(kind=kind, error='no_file')
    os.replace(result, target)
    job.state['files'] += 1
    job.state['bytes'] += target.stat().st_size
    return dict(kind=kind, path=str(target.relative_to(job.dir)), size=target.stat().st_size)


def archive_export(job, keep_files):
    import shutil
    import zipfile
    archive = job.dir / 'export.zip'
    partial = job.dir / 'export.zip.partial'
    with zipfile.ZipFile(partial, 'w', allowZip64=True) as z:
        z.write(job.dir / 'result.json', 'result.json', compress_type=zipfile.ZIP_DEFLATED)
        if job.files.exists():
            for path in sorted(job.files.rglob('*')):
                if path.is_file():
                    z.write(path, str(path.relative_to(job.dir)), compress_type=zipfile.ZIP_STORED)
    os.replace(partial, archive)
    if not keep_files and job.files.exists():
        shutil.rmtree(job.files)
    return archive


def memory_session():
    """Copy the auth key into memory, waiting for a running command to finish writing it."""
    import sqlite3
    from telethon.crypto import AuthKey
    from telethon.sessions import MemorySession
    session_file = PRIVATE / 'account.session'
    if not session_file.exists():
        raise UserError('Account is not authorized; complete login first')
    with (PRIVATE / 'client.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        db = sqlite3.connect(f'file:{session_file}?mode=ro', uri=True)
        try:
            dc, addr, port, key = db.execute('select dc_id, server_address, port, auth_key from sessions').fetchone()
        finally:
            db.close()
    s = MemorySession()
    s.set_dc(dc, addr, port)
    s.auth_key = AuthKey(key)
    return s


def api_credentials():
    credentials, _ = load_credentials(('TG_API_ID', 'TG_API_HASH'))
    api_id, api_hash = credentials.get('TG_API_ID') or '', credentials.get('TG_API_HASH') or ''
    if not api_id.isdigit() or not re.fullmatch(r'[0-9a-fA-F]{32}', api_hash):
        raise UserError('Configure TG_API_ID and TG_API_HASH in private/credentials.env (see README: Login)')
    return int(api_id), api_hash


async def run_export(args):
    import signal

    def cancel(*_):
        global _cancelled
        _cancelled = True

    signal.signal(signal.SIGTERM, cancel)
    job = ExportJob(args.job_dir)
    job.save(force=True)
    kinds = args.media
    try:
        api_id, api_hash = api_credentials()
        client = Client(memory_session(), api_id, api_hash,
                                device_model=DEVICE_MODEL, app_version='1.0',
                                receive_updates=bool(args.transcribe), flood_sleep_threshold=900,
                                request_retries=5, connection_retries=10, auto_reconnect=True)
        await client.connect()
    except Exception as exc:
        job.save(force=True, status='failed', error=str(exc) if isinstance(exc, UserError) else type(exc).__name__,
                 finished_at=datetime.now(timezone.utc))
        raise
    status, error = 'running', None
    try:
        if not await client.is_user_authorized():
            raise UserError('Account is not authorized; complete login first')
        peer, message_id, topic = await resolve(client, args.target)
        if message_id and not topic:
            raise UserError('Export takes a chat, not a message link')
        entity = await client.get_entity(peer)
        chat = dict(id=utils.get_peer_id(entity), title=utils.get_display_name(entity) or None,
                    username=username_of(entity), type=type(entity).__name__)
        filters = dict(after=args.after, before=args.before, media=sorted(kinds),
                       max_file_mb=args.max_file_mb, topic_id=topic)
        job.open(dict(format=EXPORT_FORMAT, chat=chat, exported_at=datetime.now(timezone.utc), filters=filters))
        job.save(force=True, status='running', chat=chat, filters=filters)
        kwargs = dict(reverse=True)
        if args.after:
            kwargs['offset_date'] = args.after
        if topic:
            kwargs['reply_to'] = topic
        async for m in client.iter_messages(peer, **kwargs):
            if _cancelled:
                status = 'cancelled'
                break
            if args.before and m.date >= args.before:
                break
            await complete_rich(client, m, peer)
            kind = media_kind(m)
            record = export_record(m, kind)
            if kind in kinds and m.file:
                record['file'].update(await export_file(client, m, kind, job, args))
            rich_files = [(k, x) for k, x in rich_media(m) if k in kinds]
            if rich_files:
                record['rich_files'] = [await export_rich_file(client, m, i, k, x, job, args)
                                        for i, (k, x) in enumerate(rich_files, 1)]
            if args.transcribe and kind in ('voice', 'video_note') and not job.state.get('transcription_stopped'):
                try:
                    t = await transcribe_message(client, peer, m.id, wait=60)
                    record['transcription'] = t['text'] if not t['pending'] else None
                    job.state['transcribed'] = job.state.get('transcribed', 0) + (0 if t['pending'] else 1)
                    if t['trial_remains'] == 0:
                        job.state['transcription_stopped'] = 'free weekly quota used up'
                except UserError as exc:
                    record['transcription_error'] = str(exc)
                    if str(exc).startswith('PREMIUM_ACCOUNT_REQUIRED'):
                        job.state['transcription_stopped'] = str(exc)
            job.add(record)
            job.state['messages'] += 1
            job.state['last_message_date'] = m.date
            job.save()
        else:
            status = 'done'
        if status == 'running':  # stopped by --before
            status = 'done'
    except errors.FloodWaitError as exc:
        status, error = 'failed', f'FloodWaitError: retry after {exc.seconds} s'
    except UserError as exc:
        status, error = 'failed', str(exc)
    except Exception as exc:
        status, error = 'failed', type(exc).__name__
    finally:
        await client.disconnect()
    summary = {k: job.state[k] for k in ('messages', 'files', 'bytes', 'files_skipped', 'file_errors')}
    if args.transcribe:
        summary.update(transcribed=job.state.get('transcribed', 0),
                       transcription_stopped=job.state.get('transcription_stopped'))
    summary.update(status=status, error=error, complete=status == 'done')
    job.close(summary)
    archive = None
    if status == 'done' and args.archive:
        job.save(force=True, status='archiving')
        try:
            archive = archive_export(job, args.keep_files)
        except OSError as exc:
            status, error = 'failed', f'archive: {type(exc).__name__}'
    result = job.dir / 'result.json'
    job.save(force=True, status=status, error=error, finished_at=datetime.now(timezone.utc),
             result=str(result.relative_to(job.dir)) if result.exists() else None,
             archive=str(archive.relative_to(job.dir)) if archive else None,
             files_dir='files' if job.files.exists() else None)
    emit(job.state)
    if status == 'failed':
        raise UserError(error or 'Export failed')


def date_arg(value):
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)
    except ValueError:
        raise argparse.ArgumentTypeError('Use ISO date or timestamp, e.g. 2026-09-01T00:00:00+02:00')


def positive(value):
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError('Limit must be positive')
    return n


def position_arg(value):
    parts = value.split(',')
    if len(parts) != 2 or not all(p.strip().isdigit() for p in parts):
        raise argparse.ArgumentTypeError('expected row,column, for example 0,1')
    return int(parts[0]), int(parts[1])


def wait_arg(value):
    seconds = float(value)
    if not 0 <= seconds <= 30:
        raise argparse.ArgumentTypeError('wait must be between 0 and 30 seconds')
    return seconds


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('status', 'login-start', 'login-code', 'login-password'):
        sub.add_parser(command)
    sub.add_parser('login', help='Interactive login in your own terminal: asks for API credentials, code and password')
    sub.add_parser('dialogs').add_argument('--limit', type=positive, default=30)
    for command in ('rich-send', 'rich-edit'):
        p = sub.add_parser(command, help='Native MTProto rich message; dry-run unless --execute')
        p.add_argument('target', help='Chat @username, ID, link, or me; not a post link')
        group = p.add_mutually_exclusive_group(required=True)
        group.add_argument('--markdown-file')
        group.add_argument('--html-file')
        group.add_argument('--markdown-stdin', action='store_true', help='Read rich Markdown from stdin')
        group.add_argument('--html-stdin', action='store_true', help='Read rich HTML from stdin')
        p.add_argument('--rtl', action='store_true')
        p.add_argument('--execute', action='store_true', help='Perform the authorized send/edit')
        if command == 'rich-send':
            p.add_argument('--silent', action='store_true')
            p.add_argument('--reply-to', type=positive)
            p.add_argument('--random-id', type=int, help='Reuse the receipt random_id only when retrying the same send')
        else:
            p.add_argument('--message-id', type=positive, required=True)
    p = sub.add_parser('edit', help='Edit the text or caption of your own message; dry-run unless --execute')
    p.add_argument('target', help='Chat: @username, ID or me')
    p.add_argument('--message-id', type=positive, required=True)
    p.add_argument('--text', required=True, help='New text; **bold**, __italic__, ~~strike~~, `code`, [text](url)')
    p.add_argument('--execute', action='store_true')
    p = sub.add_parser('click', help='Press a button under a message and read back the result; dry-run unless --execute')
    p.add_argument('target', help='Chat: @username, chat ID, link, or me')
    p.add_argument('--message-id', type=positive, required=True)
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument('--text', help='Button text: exact, or a unique part of it')
    which.add_argument('--position', type=position_arg, help='row,column from the buttons field (0-based)')
    p.add_argument('--share', help='Chat to share for a chat-picker (request_peer) button')
    p.add_argument('--wait', type=wait_arg, default=2.0, help='Seconds to wait for the bot before reading back')
    p.add_argument('--limit', type=positive, default=10, help='Newer messages read back after the press')
    p.add_argument('--execute', action='store_true', help='Really press the button')
    p = sub.add_parser('send', help='Send text and/or files to a private chat; dry-run unless --execute')
    p.add_argument('target', help='@username, user ID, or me (private chats only)')
    p.add_argument('--text', help='Message text, or caption of the first file')
    p.add_argument('--file', action='append', default=[], help=f'File inside the outbox; repeat for an album (max {MAX_ALBUM})')
    p.add_argument('--url', help='http(s) URL to fetch into the outbox and send')
    p.add_argument('--thumb', help='Preview image inside the outbox (single file only)')
    p.add_argument('--as-document', action='store_true', help='Send as a file instead of media')
    p.add_argument('--voice', action='store_true', help='Send one audio file as a voice message (OGG/Opus works best)')
    p.add_argument('--silent', action='store_true')
    p.add_argument('--delete-after', action='store_true', help='Remove sent outbox files after success')
    p.add_argument('--at', type=schedule_arg, help='Schedule: online, +30m, +2h, +3d, or ISO time')
    p.add_argument('--repeat', choices=sorted(REPEAT_PERIODS), help='Re-send on this period (Premium; needs --at)')
    p.add_argument('--protect', action='store_true', help='Forbid forwarding and saving')
    p.add_argument('--execute', action='store_true', help='Perform the authorized send')
    p = sub.add_parser('scheduled', help='List scheduled messages of a chat')
    p.add_argument('target', help='@username, chat ID, or me')
    p = sub.add_parser('unschedule', help='Cancel (or send now) scheduled messages; dry-run unless --execute')
    p.add_argument('target', help='@username, user ID, or me (private chats only)')
    p.add_argument('--id', type=positive, action='append', required=True, help='Scheduled message id; repeatable')
    p.add_argument('--send-now', action='store_true', help='Send them now instead of cancelling')
    p.add_argument('--execute', action='store_true')
    p = sub.add_parser('transcribe', help="Telegram's speech-to-text for a voice or video message")
    p.add_argument('target', help='Chat: @username, chat ID, link, or me')
    p.add_argument('--message-id', type=positive, required=True)
    p.add_argument('--wait', type=positive, default=90, help='Seconds to wait for a pending transcription')
    p = sub.add_parser('export', help='Export a whole chat: result.json + attachments (+ zip)')
    p.add_argument('target', help='@username, t.me chat link, chat ID, or me')
    p.add_argument('--job-dir', required=True, help='Folder for result.json, files/, progress.json, export.zip')
    p.add_argument('--media', type=media_filter, default=media_filter('all'),
                   help='all (default), none, or a comma list: ' + ','.join(MEDIA_KINDS))
    p.add_argument('--max-file-mb', type=positive, help='Skip attachments larger than this')
    p.add_argument('--after', type=date_arg, help='Inclusive; bare dates use UTC')
    p.add_argument('--before', type=date_arg, help='Exclusive; bare dates use UTC')
    p.add_argument('--no-archive', dest='archive', action='store_false', help='Do not build export.zip')
    p.add_argument('--keep-files', action='store_true', help='Keep files/ next to export.zip')
    p.add_argument('--transcribe', action='store_true', help="Add Telegram's transcription of voice and video messages")
    p = sub.add_parser('search', help='Search messages across every chat at once')
    p.add_argument('query')
    p.add_argument('--limit', type=positive, default=50, help='Maximum matches returned')
    p.add_argument('--only-private', action='store_true', help='One-to-one chats only')
    p.add_argument('--snippet', type=positive, default=400, help='Characters of text per match')
    for command in ('info', 'post', 'history', 'download'):
        p = sub.add_parser(command)
        p.add_argument('target', help='t.me link, @username, chat ID, or me')
        if command in ('post', 'download'):
            p.add_argument('--album', action='store_true', help='Include neighboring messages of the same album')
        if command in ('history', 'download'):
            p.add_argument('--limit', type=positive, default=100, help='Maximum messages inspected (not files)')
            p.add_argument('--search')
            p.add_argument('--after', type=date_arg, help='Inclusive; bare dates use UTC')
            p.add_argument('--before', type=date_arg, help='Exclusive; bare dates use UTC')
        if command == 'download':
            p.add_argument('--output', required=True)
    args = parser.parse_args()
    if getattr(args, 'after', None) and getattr(args, 'before', None) and args.after >= args.before:
        parser.error('--after must precede --before')
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    PRIVATE.chmod(0o700)
    try:
        if args.command == 'export':
            asyncio.run(run_export(args))
            return 0
        with (PRIVATE / 'client.lock').open('a') as lock:
            import time
            deadline = time.monotonic() + LOCK_WAIT
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise UserError(f'Another Telegram command is still running after {LOCK_WAIT} s; try again later')
                    time.sleep(0.3)
            asyncio.run(run(args))
    except errors.FloodWaitError as e:
        emit(dict(error='FloodWaitError', retry_after_seconds=e.seconds))
        return 2
    except errors.RPCError as e:
        # Telegram error codes (e.g. PREMIUM_ACCOUNT_REQUIRED) carry no request data.
        emit(dict(error=rpc_code(e), detail='Telegram refused the request'))
        return 1
    except (UserError, ValueError, OSError) as e:
        # Only our explicitly authored validation messages are safe to display.
        emit(dict(error=type(e).__name__, detail=str(e) if isinstance(e, UserError) else 'Invalid input, local file or network operation failed'))
        return 1
    except Exception as e:
        emit(dict(error=type(e).__name__, detail='Operation failed; credentials and request details omitted'))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
