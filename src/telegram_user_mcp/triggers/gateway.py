"""Telethon gateway for listening to incoming Telegram messages."""
from __future__ import annotations

import logging
from typing import Any, Callable, Sequence

from telethon import events

from ..account import credentials_from_file
from ..infrastructure.config import TriggerPaths
from ..infrastructure.telegram.client import create_client, memory_session
from .models import TriggerRule

log = logging.getLogger("tg-triggers")


async def listen(
    paths: TriggerPaths,
    rules: Sequence[TriggerRule],
    on_fire: Callable[..., Any],
    match_fn: Callable[..., Sequence[TriggerRule]] | None = None,
) -> int:
    """Connect an in-memory Telethon client and dispatch matching incoming messages."""
    creds = credentials_from_file(paths.private_dir)
    session = memory_session(paths.private_dir)
    # Same client identity as tg.py, so the authorization record does not flip.
    client = create_client(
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
    await client.connect()
    if not await client.is_user_authorized():
        log.error(
            "account %s is not authorized; complete login with tg.py first",
            paths.account,
        )
        return 1

    @client.on(events.NewMessage(incoming=True))
    async def on_message(ev: Any) -> None:
        matched = (
            match_fn(rules, ev.sender_id, ev.chat_id, ev.is_private, ev.raw_text)
            if match_fn is not None
            else [r for r in rules if r.matches(ev.sender_id, ev.chat_id, ev.is_private, ev.raw_text)]
        )
        for rule in matched:
            on_fire(rule, ev.chat_id, ev.sender_id, ev.id)

    await client.get_me()  # first request opens the update stream
    log.info(
        "listening account=%s rules=%s",
        paths.account,
        ",".join(r.name for r in rules),
    )
    for rule in rules:
        if rule.on_start:
            on_fire(rule)  # catch up on what arrived while we were down
    await client.run_until_disconnected()
    return 1
