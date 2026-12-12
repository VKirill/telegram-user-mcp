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
    extract_text,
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

    async def assign_peer_to_folder(
        self,
        input_peer: Any,
        peer_id: int,
        folder_query: str,
        *,
        remove_from_others: bool = True,
        execute: bool = False,
    ) -> dict[str, Any]:
        """Add input_peer into a matching DialogFilter (and optionally remove from other non-matching filters)."""
        needle = str(folder_query).strip()
        needle_low = needle.lower()
        res = await self._client(functions.messages.GetDialogFiltersRequest())
        raw_filters = list(getattr(res, "filters", res) or ())
        target_filter = None
        for item in raw_filters:
            if isinstance(item, types.DialogFilterDefault):
                continue
            ttl = extract_text(getattr(item, "title", "")).strip()
            fid = getattr(item, "id", None)
            if (ttl and ttl.lower() == needle_low) or (fid is not None and str(fid) == needle):
                target_filter = item
                break
        if target_filter is None:
            for item in raw_filters:
                if isinstance(item, types.DialogFilterDefault):
                    continue
                ttl = extract_text(getattr(item, "title", "")).strip()
                if ttl and needle_low in ttl.lower():
                    target_filter = item
                    break
        if target_filter is None:
            from telegram_user_mcp.infrastructure.errors import UserError
            raise UserError(f"Chat folder not found: {folder_query}")

        target_id = int(getattr(target_filter, "id"))
        target_title = extract_text(getattr(target_filter, "title", "")).strip()
        inc_list = list(getattr(target_filter, "include_peers", None) or ())
        inc_ids = await self._resolve_peer_ids(inc_list)
        already_in = peer_id in inc_ids

        removed_from: list[str] = []
        filters_to_remove_from: list[tuple[Any, list[Any]]] = []
        if remove_from_others:
            for item in raw_filters:
                if isinstance(item, types.DialogFilterDefault) or getattr(item, "id", None) == target_id:
                    continue
                other_inc = list(getattr(item, "include_peers", None) or ())
                other_ids = await self._resolve_peer_ids(other_inc)
                if peer_id in other_ids:
                    kept_peers = [p for p, pid in zip(other_inc, other_ids) if pid != peer_id]
                    other_pins = list(getattr(item, "pinned_peers", None) or ())
                    pin_ids = await self._resolve_peer_ids(other_pins)
                    kept_pins = [p for p, pid in zip(other_pins, pin_ids) if pid != peer_id]
                    item.include_peers = kept_peers
                    item.pinned_peers = kept_pins
                    filters_to_remove_from.append((item, kept_peers))
                    removed_from.append(extract_text(getattr(item, "title", "")).strip())

        if not execute:
            return {
                "operation": "folder_assign",
                "dry_run": True,
                "peer_id": peer_id,
                "folder_id": target_id,
                "folder_title": target_title,
                "already_included": already_in,
                "will_remove_from": removed_from,
            }

        if not already_in:
            pin_ids = set(await self._resolve_peer_ids(getattr(target_filter, "pinned_peers", None)))
            if len(inc_list) >= 198:
                trimmed = []
                dropped = False
                for p, pid in zip(inc_list, inc_ids):
                    if not dropped and pid not in pin_ids:
                        dropped = True
                        continue
                    trimmed.append(p)
                inc_list = trimmed
            inc_list.append(input_peer)
            target_filter.include_peers = inc_list
            await self._client(functions.messages.UpdateDialogFilterRequest(id=target_id, filter=target_filter))

        for other_item, _ in filters_to_remove_from:
            if other_item.include_peers or getattr(other_item, "broadcasts", False) or getattr(other_item, "bots", False) or getattr(other_item, "groups", False) or getattr(other_item, "contacts", False):
                await self._client(functions.messages.UpdateDialogFilterRequest(id=int(other_item.id), filter=other_item))

        return {
            "operation": "folder_assign",
            "status": "updated" if (not already_in or removed_from) else "unchanged",
            "peer_id": peer_id,
            "folder_id": target_id,
            "folder_title": target_title,
            "removed_from": removed_from,
        }

    async def archive_peers(
        self,
        peers_with_ids: list[tuple[Any, int]],
        *,
        unarchive: bool = False,
        execute: bool = False,
    ) -> dict[str, Any]:
        """Archive (folder_id=1) or unarchive (folder_id=0) a list of (InputPeer, peer_id) tuples."""
        folder_id = 0 if unarchive else 1
        peer_ids = [pid for _, pid in peers_with_ids]
        if not execute:
            return {
                "operation": "unarchive" if unarchive else "archive",
                "dry_run": True,
                "count": len(peer_ids),
                "peer_ids": peer_ids[:50],
            }
        for offset in range(0, len(peers_with_ids), 100):
            batch = peers_with_ids[offset : offset + 100]
            folder_peers = [types.InputFolderPeer(peer=ip, folder_id=folder_id) for ip, _ in batch]
            await self._client(functions.folders.EditPeerFoldersRequest(folder_peers=folder_peers))
        return {
            "operation": "unarchive" if unarchive else "archive",
            "status": "done",
            "count": len(peer_ids),
            "folder_id": folder_id,
        }
