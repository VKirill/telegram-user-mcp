"""Unit tests for account domain models and validators."""
from __future__ import annotations

import unittest

from telegram_user_mcp.account.models import (
    CodeExpired,
    CodeInvalid,
    PasswordInvalid,
    PasswordNeeded,
    mask_phone,
    validate_api_credentials,
)
from telegram_user_mcp.infrastructure.errors import UserError


class AccountModelsTests(unittest.TestCase):
    def test_mask_phone(self) -> None:
        self.assertEqual(mask_phone("+7 999 123-45-67"), "+7********67")
        self.assertEqual(mask_phone(""), "?")
        self.assertEqual(mask_phone(None), "?")

    def test_validate_api_credentials_valid(self) -> None:
        api_id, api_hash = validate_api_credentials(
            {"TG_API_ID": "12345", "TG_API_HASH": "a" * 32}
        )
        self.assertEqual(api_id, 12345)
        self.assertEqual(api_hash, "a" * 32)

    def test_validate_api_credentials_missing(self) -> None:
        with self.assertRaises(UserError) as ctx:
            validate_api_credentials({"TG_API_ID": "12345"})
        self.assertIn("Configure TG_API_ID and TG_API_HASH", str(ctx.exception))

    def test_validate_api_credentials_invalid_format(self) -> None:
        with self.assertRaises(UserError) as ctx:
            validate_api_credentials({"TG_API_ID": "abc", "TG_API_HASH": "a" * 32})
        self.assertIn("API ID must be numeric", str(ctx.exception))

        with self.assertRaises(UserError):
            validate_api_credentials({"TG_API_ID": "123", "TG_API_HASH": "short"})

    def test_domain_exceptions_are_exceptions(self) -> None:
        for exc_cls in (CodeInvalid, CodeExpired, PasswordNeeded, PasswordInvalid):
            self.assertTrue(issubclass(exc_cls, Exception))
