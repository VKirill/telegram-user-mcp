"""Telethon gateway for account lifecycle, login, and dialog queries."""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from telethon import errors, types, utils

from .models import CodeExpired, CodeInvalid, PasswordInvalid, PasswordNeeded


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
