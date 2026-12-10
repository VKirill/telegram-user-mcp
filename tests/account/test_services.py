"""Unit tests for account services (login, credentials, status)."""
from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from telethon import errors, types

from telegram_user_mcp.account.gateway import AccountGateway
from telegram_user_mcp.account.models import mask_phone
from telegram_user_mcp.account.services import (
    StatusService,
    ask_credentials,
    consume_login_secret,
    interactive_login,
    load_credentials,
)
from telegram_user_mcp.infrastructure.config import ClientPaths
from telegram_user_mcp.infrastructure.errors import UserError


def _fake_client(sign_in_effects: list[object]) -> AsyncMock:
    c = AsyncMock()
    c.is_user_authorized.return_value = False
    c.send_code_request.return_value = SimpleNamespace(
        type=types.auth.SentCodeTypeApp(length=5),
        phone_code_hash="h",
    )
    c.sign_in.side_effect = sign_in_effects
    c.get_me.return_value = SimpleNamespace(id=1, username="me")
    return c


class LoginTests(unittest.IsolatedAsyncioTestCase):
    async def run_login(
        self,
        c: AsyncMock,
        private: Path,
        answer: str = "y",
        secrets: tuple[str, ...] | list[str] = (),
    ) -> str:
        gw = AccountGateway(c)
        with (
            patch("builtins.input", return_value=answer),
            patch("getpass.getpass", side_effect=list(secrets)),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            await interactive_login(gw, "+79991234567", private)
        return out.getvalue()

    # ported from client/tests/test_login.py::Login.test_refusal_sends_nothing
    async def test_refusal_sends_nothing(self) -> None:
        c = _fake_client([])
        with tempfile.TemporaryDirectory() as d, self.assertRaises(UserError):
            await self.run_login(c, Path(d), answer="n")
        c.send_code_request.assert_not_called()

    # ported from client/tests/test_login.py::Login.test_wrong_code_then_right
    async def test_wrong_code_then_right(self) -> None:
        c = _fake_client([errors.PhoneCodeInvalidError(None), None])
        with tempfile.TemporaryDirectory() as d:
            out = await self.run_login(c, Path(d), secrets=["111", "12-345"])
        self.assertIn('"authorized": true', out)
        self.assertEqual(c.sign_in.call_args.kwargs["code"], "12345")

    # ported from client/tests/test_login.py::Login.test_two_step_password_with_one_mistake
    async def test_two_step_password_with_one_mistake(self) -> None:
        c = _fake_client(
            [
                errors.SessionPasswordNeededError(None),
                errors.PasswordHashInvalidError(None),
                None,
            ]
        )
        with tempfile.TemporaryDirectory() as d:
            await self.run_login(c, Path(d), secrets=["12345", "wrong", "right"])
        self.assertEqual(c.sign_in.call_args.kwargs, {"password": "right"})

    # ported from client/tests/test_login.py::Login.test_three_wrong_codes_stop
    async def test_three_wrong_codes_stop(self) -> None:
        c = _fake_client([errors.PhoneCodeInvalidError(None)] * 3)
        with tempfile.TemporaryDirectory() as d, self.assertRaises(UserError):
            await self.run_login(c, Path(d), secrets=["1", "2", "3"])

    # ported from client/tests/test_login.py::Login.test_mask_and_credentials_file
    def test_mask_and_credentials_file(self) -> None:
        self.assertEqual(mask_phone("+7 999 123-45-67"), "+7********67")
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict("os.environ", {}, clear=True),
            patch("builtins.input", side_effect=["x", "123", "+7 999 1234567"]),
            patch("getpass.getpass", side_effect=["short", "a" * 32]),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            ask_credentials(Path(d))
            path = Path(d) / "credentials.env"
            self.assertEqual(
                path.read_text(),
                f'TG_API_ID=123\nTG_API_HASH={"a" * 32}\nTG_PHONE=+79991234567\n',
            )
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class CredentialsTests(unittest.IsolatedAsyncioTestCase):
    # ported from client/tests/test_login.py::Credentials.test_file_wins_over_environment
    def test_file_wins_over_environment(self) -> None:
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(
                "os.environ",
                {"TG_API_ID": "999", "TG_API_HASH": "e" * 32, "TG_PHONE": "+111"},
                clear=True,
            ),
        ):
            (Path(d) / "credentials.env").write_text(
                "TG_API_ID=123\nTG_PHONE=+79990000000\n"
            )
            values, sources = load_credentials(Path(d))
            self.assertEqual(
                values,
                {
                    "TG_API_ID": "123",
                    "TG_API_HASH": "e" * 32,
                    "TG_PHONE": "+79990000000",
                },
            )
            self.assertEqual(
                sources,
                {
                    "TG_API_ID": "file",
                    "TG_API_HASH": "environment",
                    "TG_PHONE": "file",
                },
            )

    # ported from client/tests/test_login.py::Credentials.test_login_ignores_environment
    def test_login_ignores_environment(self) -> None:
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(
                "os.environ",
                {"TG_API_ID": "999", "TG_API_HASH": "e" * 32, "TG_PHONE": "+111"},
                clear=True,
            ),
            patch("builtins.input", side_effect=["123", "+79991234567"]),
            patch("getpass.getpass", side_effect=["a" * 32]),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            ask_credentials(Path(d))
            self.assertIn("TG_API_ID=123", (Path(d) / "credentials.env").read_text())

    # ported from client/tests/test_login.py::Credentials.test_status_before_login_stays_offline
    async def test_status_before_login_stays_offline(self) -> None:
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict("os.environ", {}, clear=True),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            private = Path(d)
            (private / "credentials.env").write_text(
                f'TG_API_ID=123\nTG_API_HASH={"a" * 32}\n'
            )
            paths = SimpleNamespace(private_dir=private)
            client_factory = MagicMock()
            await StatusService().status(paths, client_factory)
        client_factory.assert_not_called()
        self.assertIn('"authorized": false', out.getvalue())
        self.assertIn('"credentials_source": ["file"]', out.getvalue())

    def test_consume_login_secret(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            private = Path(d)
            login_env = private / "login.env"
            login_env.write_text("TG_LOGIN_CODE=synthetic-test-code\n")
            self.assertEqual(
                consume_login_secret(private, "TG_LOGIN_CODE"),
                "synthetic-test-code",
            )
            self.assertFalse(login_env.exists())
