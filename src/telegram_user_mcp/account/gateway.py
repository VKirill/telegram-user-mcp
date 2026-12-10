"""Telethon gateway for account lifecycle, login, and dialog queries."""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from telethon import errors, functions, types, utils

from telegram_user_mcp.infrastructure.logging import get_logger

from .models import (
    CodeExpired,
    CodeInvalid,
    PasswordInvalid,
    PasswordNeeded,
    dialog_filter_record,
    forum_topic_record,
)

log = get_logger(__name__)


@dataclass(frozen=True)
class SentCode:
    """Result of requesting a Telegram login code."""

    phone_code_hash: str
    delivery: str
    is_app: bool


class AccountGateway:
    """Thin Telethon wrapper for account operations."""

    def __init__(self, client: Any) -> None:
        self._client = client

    @property
    def client(self) -> Any:
        """Return the underlying Telethon client."""
        return self._client

    async def connect(self) -> None:
        """Connect to Telegram."""
        await self._client.connect()

    async def disconnect(self) -> None:
        """Disconnect from Telegram."""
        await self._client.disconnect()

    async def is_authorized(self) -> bool:
        """Return True if the session is authorized."""
        return bool(await self._client.is_user_authorized())

    async def get_me(self) -> Any:
        """Return the current authorized user."""
        return await self._client.get_me()

    async def iter_dialogs(self, limit: int | None = None) -> AsyncIterator[Any]:
        """Iterate over account dialogs."""
        async for dialog in self._client.iter_dialogs(limit=limit):
            yield dialog

    async def get_entity(self, peer: Any) -> Any:
        """Resolve a Telethon entity from a peer."""
        return await self._client.get_entity(peer)

    def peer_id(self, entity: Any) -> int:
        """Return the canonical peer ID for an entity."""
        return int(utils.get_peer_id(entity))

    async def send_code(self, phone: str) -> SentCode:
        """Request a login verification code for a phone number."""
        sent = await self._client.send_code_request(phone)
        return SentCode(
            phone_code_hash=sent.phone_code_hash,
            delivery=type(sent.type).__name__,
            is_app=isinstance(sent.type, types.auth.SentCodeTypeApp),
        )

    async def sign_in_code(self, phone: str, code: str, phone_code_hash: str) -> None:
        """Sign in with a verification code, translating Telethon errors."""
        try:
            await self._client.sign_in(phone, code=code, phone_code_hash=phone_code_hash)
        except errors.PhoneCodeInvalidError as exc:
            raise CodeInvalid("Wrong code") from exc
        except errors.PhoneCodeExpiredError as exc:
            raise CodeExpired("The code expired; run login again") from exc
        except errors.SessionPasswordNeededError as exc:
            raise PasswordNeeded("Two-step verification password required") from exc

    async def sign_in_password(self, password: str) -> None:
        """Sign in with a two-step verification password, translating Telethon errors."""
        try:
            await self._client.sign_in(password=password)
        except errors.PasswordHashInvalidError as exc:
            raise PasswordInvalid("Wrong password") from exc

    async def _resolve_peer_ids(self, peers: Any) -> list[int]:
        if not peers:
            return []
        resolved: list[int] = []
        me_id: int | None = None
        me_fetched = False
        for peer in peers:
            if isinstance(peer, types.InputPeerEmpty):
                continue
            if isinstance(peer, types.InputPeerSelf):
                if not me_fetched:
                    me = await self.get_me()
                    me_fetched = True
                    if me is not None:
                        try:
                            me_id = int(utils.get_peer_id(me))
                        except TypeError:
                            raw_me_id = getattr(me, "id", None)
                            me_id = int(raw_me_id) if raw_me_id is not None else None
                if me_id is not None:
                    resolved.append(me_id)
                continue
            resolved.append(int(utils.get_peer_id(peer)))
        return resolved

    async def get_dialog_filters(self) -> list[dict[str, Any]]:
        """Fetch and normalize the account's chat folders (dialog filters)."""
        res = await self._client(functions.messages.GetDialogFiltersRequest())
        raw_filters = getattr(res, "filters", res) or ()
        records: list[dict[str, Any]] = []
        for item in raw_filters:
            include_ids = await self._resolve_peer_ids(getattr(item, "include_peers", None))
            exclude_ids = await self._resolve_peer_ids(getattr(item, "exclude_peers", None))
            pinned_ids = await self._resolve_peer_ids(getattr(item, "pinned_peers", None))
            records.append(
                dialog_filter_record(
                    item,
                    include_peer_ids=include_ids,
                    exclude_peer_ids=exclude_ids,
                    pinned_peer_ids=pinned_ids,
                )
            )
        log.debug("get_dialog_filters count=%d", len(records))
        return records

    async def get_forum_topics(
        self,
        peer: Any,
        *,
        query: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Fetch and normalize forum topics for a peer."""
        res = await self._client(
            functions.messages.GetForumTopicsRequest(
                peer=peer,
                offset_date=None,
                offset_id=0,
                offset_topic=0,
                limit=limit,
                q=query,
            )
        )
        raw_topics = getattr(res, "topics", ()) or ()
        topics = [
            record
            for topic in raw_topics
            if (record := forum_topic_record(topic)) is not None
        ]
        raw_count = getattr(res, "count", len(topics))
        count = len(topics) if raw_count is None else int(raw_count)
        log.debug("get_forum_topics limit=%d count=%d", limit, len(topics))
        return {"count": count, "topics": topics}
