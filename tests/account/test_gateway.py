"""Unit tests for AccountGateway Telethon error translation."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telethon import errors, types

from telegram_user_mcp.account.gateway import AccountGateway
from telegram_user_mcp.account.models import (
    CodeExpired,
    CodeInvalid,
    PasswordInvalid,
    PasswordNeeded,
)


class AccountGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_code_returns_sent_code(self) -> None:
        client = AsyncMock()
        client.send_code_request.return_value = SimpleNamespace(
            phone_code_hash="hash-123",
            type=types.auth.SentCodeTypeApp(length=5),
        )
        gw = AccountGateway(client)
        sent = await gw.send_code("+79991234567")
        self.assertEqual(sent.phone_code_hash, "hash-123")
        self.assertEqual(sent.delivery, "SentCodeTypeApp")
        self.assertTrue(sent.is_app)

    async def test_sign_in_code_translates_errors(self) -> None:
        cases = [
            (errors.PhoneCodeInvalidError(None), CodeInvalid),
            (errors.PhoneCodeExpiredError(None), CodeExpired),
            (errors.SessionPasswordNeededError(None), PasswordNeeded),
        ]
        for telethon_exc, domain_exc in cases:
            client = AsyncMock()
            client.sign_in.side_effect = telethon_exc
            gw = AccountGateway(client)
            with self.assertRaises(domain_exc):
                await gw.sign_in_code("+79991234567", "12345", "hash")

    async def test_sign_in_password_translates_invalid(self) -> None:
        client = AsyncMock()
        client.sign_in.side_effect = errors.PasswordHashInvalidError(None)
        gw = AccountGateway(client)
        with self.assertRaises(PasswordInvalid):
            await gw.sign_in_password("wrong")
