"""Service layer for loading, matching, and firing trigger rules."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Iterable, Iterator, Sequence

from ..infrastructure.config import TriggerPaths
from .models import TriggerRule

log = logging.getLogger("tg-triggers")


def load_rules(path: str | Path) -> list[TriggerRule]:
    """Load and compile trigger rules from a JSON file."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return [TriggerRule.from_dict(item) for item in raw]


def matching(
    rules: Iterable[TriggerRule],
    sender_id: int | None,
    chat_id: int | None,
    is_private: bool,
    text: str | None,
) -> Iterator[TriggerRule]:
    """Yield rules matching the given incoming message attributes."""
    for rule in rules:
        if rule.matches(sender_id, chat_id, is_private, text):
            yield rule


async def fire(
    rule: TriggerRule,
    timeout: int | float,
    chat_id: int | None = None,
    sender_id: int | None = None,
    message_id: int | None = None,
) -> None:
    """Execute a matched trigger rule's command without exposing message text."""
    env = dict(
        os.environ,
        TG_TRIGGER_RULE=rule.name,
        TG_TRIGGER_CHAT_ID=str(chat_id or ""),
        TG_TRIGGER_SENDER_ID=str(sender_id or ""),
        TG_TRIGGER_MESSAGE_ID=str(message_id or ""),
    )
    log.info(
        "fire rule=%s chat=%s sender=%s msg=%s",
        rule.name,
        chat_id,
        sender_id,
        message_id,
    )
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *rule.argv,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
        # stderr only on failure: many CLIs print unrelated notices there.
        text = out if proc.returncode == 0 else out + err
        tail = " ".join(text.decode(errors="replace").split())[-300:]
        log.info("done rule=%s exit=%s out=%s", rule.name, proc.returncode, tail)
    except asyncio.TimeoutError:
        if proc is not None:
            proc.kill()
            await proc.wait()
        log.error("timeout rule=%s after %ss", rule.name, timeout)
    except OSError as exc:
        log.error("cannot start rule=%s: %s", rule.name, type(exc).__name__)


async def run_listener(paths: TriggerPaths, rules: Sequence[TriggerRule]) -> int:
    """Start the Telegram trigger listener using the trigger gateway."""
    from . import gateway

    def on_fire(
        rule: TriggerRule,
        chat_id: int | None = None,
        sender_id: int | None = None,
        message_id: int | None = None,
    ) -> asyncio.Task[None]:
        return asyncio.create_task(
            fire(
                rule,
                paths.action_timeout,
                chat_id=chat_id,
                sender_id=sender_id,
                message_id=message_id,
            )
        )

    return await gateway.listen(paths, rules, on_fire, match_fn=matching)
