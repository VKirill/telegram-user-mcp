"""Telethon gateway for account lifecycle, login, and dialog queries."""
from __future__ import annotations

from collections.abc import AsyncIterator
from copy import copy
from dataclasses import dataclass
from typing import Any

from telethon import errors, functions, types, utils

from telegram_user_mcp.infrastructure.errors import UserError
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

_FOLDER_INCLUDE_LIMIT = 198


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

    async def _peer_entries(self, peers: Any) -> list[tuple[Any, int | None]]:
        resolved: list[tuple[Any, int | None]] = []
        me_id: int | None = None
        me_fetched = False
        for peer in peers or ():
            if isinstance(peer, types.InputPeerEmpty):
                resolved.append((peer, None))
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
                resolved.append((peer, me_id))
                continue
            resolved.append((peer, self.peer_id(peer)))
        return resolved

    async def _resolve_peer_ids(self, peers: Any) -> list[int]:
        return [pid for _, pid in await self._peer_entries(peers) if pid is not None]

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
        needle = folder_query.strip().casefold()
        if not needle:
            raise UserError("Chat folder title or ID is required")
        res = await self._client(functions.messages.GetDialogFiltersRequest())
        folders = [item for item in (getattr(res, "filters", res) or ())
                   if not isinstance(item, types.DialogFilterDefault)]
        if needle.isdigit():
            matches = [item for item in folders if str(item.id) == needle]
        else:
            named = [(item, extract_text(item.title).strip().casefold()) for item in folders]
            matches = (
                [item for item, name in named if name == needle]
                or [item for item, name in named if needle in name]
            )
        if not matches:
            raise UserError(f"Chat folder not found: {folder_query}")
        if len(matches) != 1:
            raise UserError("Ambiguous chat folder title; use the folder ID")
        target_filter = matches[0]

        target_id = int(getattr(target_filter, "id"))
        target_title = extract_text(getattr(target_filter, "title", "")).strip()
        inc_list = list(getattr(target_filter, "include_peers", None) or ())
        inc_ids = await self._resolve_peer_ids(inc_list)
        already_in = peer_id in inc_ids

        if not already_in and len(inc_list) >= _FOLDER_INCLUDE_LIMIT:
            raise UserError(f"Chat folder is full (limit {_FOLDER_INCLUDE_LIMIT}); no folders changed")

        removals = []
        if remove_from_others:
            for item in folders:
                if item.id == target_id:
                    continue
                entries = await self._peer_entries(item.include_peers)
                kept = [p for p, pid in entries if pid != peer_id]
                if len(kept) == len(entries):
                    continue
                # Telegram does not accept an empty manual folder.
                if not kept and not any(getattr(item, flag, False) for flag in (
                    "broadcasts", "bots", "groups", "contacts", "non_contacts",
                )):
                    continue
                updated = copy(item)
                updated.include_peers = kept
                updated.pinned_peers = [
                    p for p, pid in await self._peer_entries(item.pinned_peers) if pid != peer_id
                ]
                removals.append(updated)

        log.debug("folder assignment execute=%s add=%s removals=%d", execute, not already_in, len(removals))
        if not execute:
            return {
                "operation": "folder_assign",
                "dry_run": True,
                "peer_id": peer_id,
                "folder_id": target_id,
                "folder_title": target_title,
                "already_included": already_in,
                "will_remove_from": [extract_text(item.title).strip() for item in removals],
            }

        if not already_in:
            updated = copy(target_filter)
            updated.include_peers = [*inc_list, input_peer]
            await self._update_folder(updated)

        removed_from = []
        for item in removals:
            await self._update_folder(item)
            removed_from.append(extract_text(item.title).strip())

        return {
            "operation": "folder_assign",
            "status": "updated" if (not already_in or removed_from) else "unchanged",
            "peer_id": peer_id,
            "folder_id": target_id,
            "folder_title": target_title,
            "removed_from": removed_from,
        }

    async def _update_folder(self, folder: Any) -> None:
        if not await self._client(functions.messages.UpdateDialogFilterRequest(id=folder.id, filter=folder)):
            raise UserError(f"Telegram did not confirm the update to folder {folder.id}")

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

    async def create_chat(
        self,
        title: str,
        kind: str,
        *,
        about: str = "",
        username: str | None = None,
        forum: bool = False,
        execute: bool = False,
    ) -> dict[str, Any]:
        """Create a broadcast channel or supergroup, optionally setting a public @username."""
        is_channel = kind == "channel"
        use_forum = bool(forum and not is_channel)
        if not execute:
            return {
                "operation": "create_chat",
                "dry_run": True,
                "kind": kind,
                "title": title,
                "about": about,
                "username": username,
                "forum": use_forum,
            }

        res = await self._client(
            functions.channels.CreateChannelRequest(
                title=title,
                about=about,
                broadcast=is_channel,
                megagroup=not is_channel,
                forum=use_forum,
            )
        )
        chats = list(getattr(res, "chats", ()) or ())
        if not chats:
            raise UserError("Telegram did not return the created chat")
        created = chats[0]
        peer_id = self.peer_id(created)
        actual_username: str | None = None
        username_error: str | None = None

        if username:
            try:
                input_channel = await self._client.get_input_entity(created)
                await self._client(
                    functions.channels.UpdateUsernameRequest(
                        channel=input_channel,
                        username=username,
                    )
                )
                actual_username = username
            except (
                errors.UsernameOccupiedError,
                errors.UsernameInvalidError,
                errors.ChannelsAdminPublicTooMuchError,
            ) as exc:
                username_error = type(exc).__name__

        result: dict[str, Any] = {
            "operation": "create_chat",
            "status": "created",
            "kind": kind,
            "id": peer_id,
            "title": getattr(created, "title", title),
            "about": about,
            "username": actual_username,
            "link": f"https://t.me/{actual_username}" if actual_username else None,
            "forum": use_forum,
        }
        if username_error:
            result["username_error"] = username_error
        log.info("create_chat kind=%s id=%s username=%s", kind, peer_id, actual_username)
        return result

    async def edit_chat(
        self,
        peer: Any,
        *,
        title: str | None = None,
        about: str | None = None,
        photo_path: str | None = None,
        export_invite: bool = False,
        execute: bool = False,
    ) -> dict[str, Any]:
        """Update title, description (about), profile photo, and/or export invite link of a channel/supergroup."""
        entity = await self.get_entity(peer)
        peer_id = self.peer_id(entity)
        current_title = getattr(entity, "title", None)
        if not execute:
            return {
                "operation": "edit_chat",
                "dry_run": True,
                "id": peer_id,
                "current_title": current_title,
                "title": title,
                "about": about,
                "photo": photo_path,
                "export_invite": export_invite,
            }

        input_peer = await self._client.get_input_entity(entity)
        updated_fields: list[str] = []
        invite_link: str | None = None

        if title is not None:
            await self._client(
                functions.channels.EditTitleRequest(
                    channel=input_peer,
                    title=title,
                )
            )
            updated_fields.append("title")

        if about is not None:
            await self._client(
                functions.messages.EditChatAboutRequest(
                    peer=input_peer,
                    about=about,
                )
            )
            updated_fields.append("about")

        if photo_path is not None:
            uploaded = await self._client.upload_file(photo_path)
            await self._client(
                functions.channels.EditPhotoRequest(
                    channel=input_peer,
                    photo=types.InputChatUploadedPhoto(file=uploaded),
                )
            )
            updated_fields.append("photo")

        if export_invite:
            full = await self._client(functions.channels.GetFullChannelRequest(channel=input_peer))
            existing = getattr(getattr(full, "full_chat", None), "exported_invite", None)
            existing_link = getattr(existing, "link", None)
            if existing_link:
                invite_link = str(existing_link)
            else:
                inv = await self._client(functions.messages.ExportChatInviteRequest(peer=input_peer))
                invite_link = str(getattr(inv, "link", "") or "") or None
            updated_fields.append("invite_link")

        result: dict[str, Any] = {
            "operation": "edit_chat",
            "status": "updated",
            "id": peer_id,
            "title": title if title is not None else current_title,
            "about": about,
            "photo_updated": photo_path is not None,
            "invite_link": invite_link,
            "updated_fields": updated_fields,
        }
        log.info("edit_chat id=%s fields=%s", peer_id, updated_fields)
        return result
