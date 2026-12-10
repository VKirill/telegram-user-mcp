"""Telethon gateway for realtime trigger events and scheduled digest/export queries."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Sequence

from telethon import events, types, utils

from ..infrastructure.config import TriggerPaths
from ..infrastructure.logging import get_logger
from ..infrastructure.telegram.client import create_client, memory_session
from .models import TriggerEvent, TriggerRule

log = logging.getLogger("tg-triggers")
_debug_log = get_logger(__name__)

_CHAT_ACTION_FLAGS: tuple[str, ...] = (
    "user_joined",
    "user_added",
    "user_left",
    "user_kicked",
    "new_title",
    "new_photo",
    "photo_deleted",
    "new_pin",
    "unpin",
    "created",
)


def _is_mention(ev: Any, text: str | None, me_username: str | None) -> bool:
    if getattr(ev, "mentioned", False):
        return True
    msg = getattr(ev, "message", None)
    if msg is not None and getattr(msg, "mentioned", False):
        return True
    if me_username and text:
        if re.search(rf"(?<!\w)@{re.escape(me_username)}\b", text, re.IGNORECASE):
            return True
    return False


async def _is_reply_to_me(ev: Any, me_id: int | None) -> bool:
    msg = getattr(ev, "message", None) or ev
    is_reply = bool(
        getattr(ev, "is_reply", False)
        or getattr(msg, "is_reply", False)
        or getattr(msg, "reply_to_msg_id", None) is not None
        or getattr(msg, "reply_to", None) is not None
    )
    if not is_reply:
        return False
    get_reply = getattr(ev, "get_reply_message", None) or getattr(msg, "get_reply_message", None)
    if not callable(get_reply):
        return False
    try:
        replied = await get_reply()
    except Exception:
        return False
    if replied is None:
        return False
    if getattr(replied, "out", False):
        return True
    return me_id is not None and getattr(replied, "sender_id", None) == me_id


def _extract_chat_title(ev: Any) -> str | None:
    chat = getattr(ev, "chat", None)
    if chat is None:
        return None
    title = getattr(chat, "title", None)
    if title:
        return str(title)
    name = " ".join(
        filter(None, (getattr(chat, "first_name", None), getattr(chat, "last_name", None)))
    )
    return name or None


def _extract_sender_username(ev: Any, messaging_mod: Any) -> str | None:
    sender = getattr(ev, "sender", None)
    if sender is None:
        return None
    return messaging_mod.username_of(sender)


def _event_date_iso(ev: Any) -> str | None:
    dt = getattr(ev, "date", None)
    if dt is None:
        return None
    return dt.isoformat() if hasattr(dt, "isoformat") else str(dt)


def _extract_media_type(ev: Any, messaging_mod: Any) -> str | None:
    msg = getattr(ev, "message", None) or ev
    if getattr(msg, "media", None) is None:
        return None
    return messaging_mod.media_kind(msg)


def _extract_chat_action_name(ev: Any) -> str:
    for flag in _CHAT_ACTION_FLAGS:
        if getattr(ev, flag, False):
            return flag
    action_msg = getattr(ev, "action_message", None)
    action_obj = getattr(action_msg, "action", None)
    if action_obj is not None:
        name = type(action_obj).__name__.replace("MessageAction", "").lower()
        return name or "chat_action"
    return "chat_action"


def _extract_reaction_str(rxn: Any) -> str | None:
    if rxn is None:
        return None
    emoticon = getattr(rxn, "emoticon", None)
    if emoticon:
        return str(emoticon)
    doc_id = getattr(rxn, "document_id", None)
    if doc_id is not None:
        return f"custom:{doc_id}"
    if type(rxn).__name__ == "ReactionPaid":
        return "paid"
    if isinstance(rxn, str):
        return rxn
    return type(rxn).__name__


class TriggerGateway:
    """Telethon adapter used by ScheduleRunner and RuleEngine for folder, dialog, and export queries."""

    def __init__(self, client: Any) -> None:
        self._client = client

    async def resolve_folder_chat_ids(self, folder: str) -> set[int]:
        """Resolve a Telegram folder name or ID into its included minus excluded peer IDs."""
        from .. import account

        acct_gw = account.AccountGateway(self._client)
        return await account.FoldersService(acct_gw).resolve_folder_chat_ids(folder)

    async def fetch_chat_messages(
        self,
        chat_id: int,
        *,
        min_id: int = 0,
        limit: int | None = None,
        cutoff: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch message records for ``chat_id`` newer than ``min_id`` and optional ``cutoff``."""
        from .. import messaging

        msg_gw = messaging.MessagesGateway(self._client)
        peer, _, _ = await msg_gw.resolve(str(chat_id))
        records: list[dict[str, Any]] = []
        async for msg in msg_gw.iter_messages(peer, min_id=min_id, limit=limit):
            msg_date = getattr(msg, "date", None)
            if cutoff is not None and isinstance(msg_date, datetime):
                if msg_date < cutoff:
                    break
            records.append(messaging.message_record(msg))
        return records

    async def list_unread_private_dialogs(self) -> list[dict[str, Any]]:
        """Return unread private user dialogs with unread count and last message timestamp."""
        from .. import account, messaging

        acct_gw = account.AccountGateway(self._client)
        dialogs: list[dict[str, Any]] = []
        async for dialog in acct_gw.iter_dialogs():
            if not getattr(dialog, "is_user", False):
                continue
            unread = int(getattr(dialog, "unread_count", 0) or 0)
            if unread <= 0:
                continue
            entity = getattr(dialog, "entity", None)
            msg = getattr(dialog, "message", None)
            last_date = getattr(dialog, "date", None) or (
                getattr(msg, "date", None) if msg is not None else None
            )
            dialogs.append(
                {
                    "chat_id": int(dialog.id),
                    "title": getattr(dialog, "name", None),
                    "username": messaging.username_of(entity) if entity is not None else None,
                    "unread_count": unread,
                    "last_message_date": last_date,
                }
            )
        return dialogs

    async def export_chat_incremental(
        self,
        chat_id: int,
        *,
        min_id: int = 0,
        job_dir: Path,
        media: str = "none",
    ) -> dict[str, Any]:
        """Export messages newer than ``min_id`` into ``job_dir/result.json`` using ExportJob."""
        from .. import account, export, messaging

        msg_gw = messaging.MessagesGateway(self._client)
        acct_gw = account.AccountGateway(self._client)
        peer, _, _ = await msg_gw.resolve(str(chat_id))
        entity = await acct_gw.get_entity(peer)

        messages: list[Any] = []
        async for msg in msg_gw.iter_messages(peer, min_id=min_id):
            messages.append(msg)

        if not messages:
            return {
                "chat_id": int(chat_id),
                "min_id": min_id,
                "max_id": min_id,
                "count": 0,
                "result_path": None,
            }

        job = export.ExportJob(job_dir)
        title = getattr(entity, "title", None) or getattr(entity, "first_name", None)
        header = {
            "format": export.EXPORT_FORMAT,
            "chat_id": int(chat_id),
            "title": title,
            "min_id": min_id,
            "media": media,
        }
        job.open(header)
        max_id = min_id
        for msg in reversed(messages):
            if isinstance(msg.id, int) and msg.id > max_id:
                max_id = msg.id
            job.add(messaging.message_record(msg))
        summary = {"messages": len(messages), "min_id": min_id, "max_id": max_id}
        job.close(summary)
        return {
            "chat_id": int(chat_id),
            "min_id": min_id,
            "max_id": max_id,
            "count": len(messages),
            "result_path": str(job.dir / "result.json"),
        }


def register_handlers(
    client: Any,
    *,
    on_event: Callable[[TriggerEvent], Awaitable[Any]],
    get_rules: Callable[[], Sequence[TriggerRule]],
    me_id: int | None = None,
    me_username: str | None = None,
) -> None:
    """Register all realtime Telethon update handlers on ``client``."""
    from .. import messaging

    @client.on(events.NewMessage(incoming=True))
    async def on_new_message(ev: Any) -> None:
        if getattr(ev, "grouped_id", None) is not None and any(
            r.enabled and "album" in r.events for r in get_rules()
        ):
            _debug_log.debug("skip new_message grouped_id=%s for album dedup", ev.grouped_id)
            return
        text = getattr(ev, "raw_text", None)
        event = TriggerEvent(
            event_type="message",
            chat_id=getattr(ev, "chat_id", None),
            sender_id=getattr(ev, "sender_id", None),
            message_id=getattr(ev, "id", None),
            is_private=bool(getattr(ev, "is_private", False)),
            text=text,
            media_type=_extract_media_type(ev, messaging),
            is_mention=_is_mention(ev, text, me_username),
            is_reply_to_me=await _is_reply_to_me(ev, me_id),
            chat_title=_extract_chat_title(ev),
            sender_username=_extract_sender_username(ev, messaging),
            date=_event_date_iso(ev),
        )
        await on_event(event)

    @client.on(events.Album)
    async def on_album(ev: Any) -> None:
        msgs = list(getattr(ev, "messages", None) or ())
        if msgs and all(getattr(m, "out", False) for m in msgs):
            return
        first = msgs[0] if msgs else None
        msg_ids = tuple(int(m.id) for m in msgs if getattr(m, "id", None) is not None)
        text = getattr(ev, "text", None) or next(
            (getattr(m, "raw_text", None) for m in msgs if getattr(m, "raw_text", None)),
            None,
        )
        is_mention = _is_mention(ev, text, me_username) or any(
            _is_mention(m, getattr(m, "raw_text", None), me_username) for m in msgs
        )
        is_reply = False
        for m in msgs:
            if await _is_reply_to_me(m, me_id):
                is_reply = True
                break
        source = first if first is not None else ev
        event = TriggerEvent(
            event_type="album",
            chat_id=getattr(ev, "chat_id", None),
            sender_id=getattr(source, "sender_id", None),
            message_id=msg_ids[0] if msg_ids else None,
            message_ids=msg_ids,
            is_private=bool(getattr(ev, "is_private", False)),
            text=text,
            media_type=_extract_media_type(first, messaging) if first is not None else None,
            is_mention=is_mention,
            is_reply_to_me=is_reply,
            chat_title=_extract_chat_title(source),
            sender_username=_extract_sender_username(source, messaging),
            date=_event_date_iso(source),
        )
        await on_event(event)

    @client.on(events.MessageEdited(incoming=True))
    async def on_message_edited(ev: Any) -> None:
        text = getattr(ev, "raw_text", None)
        event = TriggerEvent(
            event_type="edit",
            chat_id=getattr(ev, "chat_id", None),
            sender_id=getattr(ev, "sender_id", None),
            message_id=getattr(ev, "id", None),
            is_private=bool(getattr(ev, "is_private", False)),
            text=text,
            media_type=_extract_media_type(ev, messaging),
            is_mention=_is_mention(ev, text, me_username),
            is_reply_to_me=await _is_reply_to_me(ev, me_id),
            chat_title=_extract_chat_title(ev),
            sender_username=_extract_sender_username(ev, messaging),
            date=_event_date_iso(ev),
        )
        await on_event(event)

    @client.on(events.MessageDeleted)
    async def on_message_deleted(ev: Any) -> None:
        deleted_ids = tuple(int(mid) for mid in (getattr(ev, "deleted_ids", None) or ()))
        event = TriggerEvent(
            event_type="delete",
            chat_id=getattr(ev, "chat_id", None),
            message_id=deleted_ids[0] if deleted_ids else None,
            message_ids=deleted_ids,
            is_private=bool(getattr(ev, "is_private", False)),
        )
        await on_event(event)

    @client.on(events.ChatAction)
    async def on_chat_action(ev: Any) -> None:
        action_msg = getattr(ev, "action_message", None)
        sender_id = getattr(ev, "user_id", None)
        if sender_id is None and action_msg is not None:
            sender_id = getattr(action_msg, "sender_id", None)
        event = TriggerEvent(
            event_type="chat_action",
            chat_id=getattr(ev, "chat_id", None),
            sender_id=sender_id,
            message_id=getattr(action_msg, "id", None) if action_msg is not None else None,
            is_private=bool(getattr(ev, "is_private", False)),
            action=_extract_chat_action_name(ev),
            chat_title=_extract_chat_title(ev),
            date=_event_date_iso(action_msg or ev),
        )
        await on_event(event)

    @client.on(events.UserUpdate)
    async def on_user_update(ev: Any) -> None:
        online = getattr(ev, "online", None)
        if online is None:
            return
        user_id = getattr(ev, "user_id", None)
        chat_id = getattr(ev, "chat_id", None)
        if chat_id is None:
            chat_id = user_id
        event = TriggerEvent(
            event_type="user_online",
            chat_id=chat_id,
            sender_id=user_id,
            is_private=True,
            online=bool(online),
        )
        await on_event(event)

    @client.on(events.Raw(types.UpdateMessageReactions))
    async def on_reaction_update(ev: Any) -> None:
        peer = getattr(ev, "peer", None)
        chat_id = int(utils.get_peer_id(peer)) if peer is not None else None
        is_private = isinstance(peer, types.PeerUser)
        reactions_obj = getattr(ev, "reactions", None)
        recent = list(getattr(reactions_obj, "recent_reactions", None) or ())
        results = list(getattr(reactions_obj, "results", None) or ())

        sender_id: int | None = None
        reaction_str: str | None = None
        if recent:
            latest = recent[-1]
            r_peer = getattr(latest, "peer_id", None)
            if r_peer is not None:
                sender_id = int(utils.get_peer_id(r_peer))
            reaction_str = _extract_reaction_str(getattr(latest, "reaction", None))
        elif results:
            reaction_str = _extract_reaction_str(getattr(results[0], "reaction", None))

        event = TriggerEvent(
            event_type="reaction",
            chat_id=chat_id,
            sender_id=sender_id,
            message_id=getattr(ev, "msg_id", None),
            is_private=is_private,
            reaction=reaction_str,
        )
        await on_event(event)


def _create_trigger_client(paths: TriggerPaths) -> Any:
    from .. import account

    creds = account.credentials_from_file(paths.private_dir)
    session = memory_session(paths.private_dir)
    # Same client identity as tg.py, so the authorization record does not flip.
    return create_client(
        paths,
        int(creds["TG_API_ID"]),
        creds["TG_API_HASH"],
        session=session,
        receive_updates=True,
        auto_reconnect=True,
        connection_retries=None,
        request_retries=5,
        retry_delay=5,
        flood_sleep_threshold=60,
    )


async def run_with_gateway(
    paths: TriggerPaths,
    fn: Callable[[TriggerGateway], Awaitable[Any]],
) -> Any:
    """Connect an in-memory Telethon client, run ``fn(TriggerGateway(client))``, and disconnect."""
    client = _create_trigger_client(paths)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise RuntimeError(
                f"account {paths.account} is not authorized; complete login with tg.py first"
            )
        await client.get_me()
        return await fn(TriggerGateway(client))
    finally:
        await client.disconnect()


async def listen(
    paths: TriggerPaths,
    rules: Sequence[TriggerRule] = (),
    on_fire: Callable[..., Any] | None = None,
    match_fn: Callable[..., Sequence[TriggerRule]] | None = None,
    *,
    get_rules: Callable[[], Sequence[TriggerRule]] | None = None,
    on_event: Callable[[TriggerGateway, TriggerEvent], Awaitable[Any]] | None = None,
    on_start: Callable[[TriggerGateway], Awaitable[Any]] | None = None,
    background_fn: Callable[[TriggerGateway, asyncio.Event], Awaitable[Any]] | None = None,
) -> int:
    """Connect an in-memory Telethon client and dispatch realtime events and background jobs."""
    client = _create_trigger_client(paths)
    await client.connect()
    if not await client.is_user_authorized():
        log.error(
            "account %s is not authorized; complete login with tg.py first",
            paths.account,
        )
        await client.disconnect()
        return 1

    me = await client.get_me()  # first request opens the update stream
    me_id = getattr(me, "id", None)
    me_username = getattr(me, "username", None)
    gw = TriggerGateway(client)
    rules_getter = get_rules or (lambda: rules)

    if on_event is not None:

        async def _dispatch_event(event: TriggerEvent) -> None:
            await on_event(gw, event)

        register_handlers(
            client,
            on_event=_dispatch_event,
            get_rules=rules_getter,
            me_id=me_id,
            me_username=me_username,
        )
    else:

        async def _legacy_dispatch(event: TriggerEvent) -> None:
            if event.event_type != "message":
                return
            current_rules = rules_getter()
            matched = (
                match_fn(current_rules, event.sender_id, event.chat_id, event.is_private, event.text)
                if match_fn is not None
                else [
                    r
                    for r in current_rules
                    if r.matches(event.sender_id, event.chat_id, event.is_private, event.text)
                ]
            )
            if on_fire is not None:
                for rule in matched:
                    on_fire(rule, event.chat_id, event.sender_id, event.message_id)

        register_handlers(
            client,
            on_event=_legacy_dispatch,
            get_rules=rules_getter,
            me_id=me_id,
            me_username=me_username,
        )

    log.info(
        "listening account=%s rules=%s",
        paths.account,
        ",".join(r.name for r in rules_getter()),
    )

    if on_start is not None:
        await on_start(gw)
    elif on_fire is not None:
        for rule in rules_getter():
            if rule.on_start:
                on_fire(rule)  # catch up on what arrived while we were down

    stop_event = asyncio.Event()
    bg_task: asyncio.Task[Any] | None = None
    if background_fn is not None:
        bg_task = asyncio.create_task(background_fn(gw, stop_event))

    try:
        await client.run_until_disconnected()
    finally:
        stop_event.set()
        if bg_task is not None:
            try:
                await asyncio.wait_for(bg_task, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                bg_task.cancel()
        await client.disconnect()
    return 1
