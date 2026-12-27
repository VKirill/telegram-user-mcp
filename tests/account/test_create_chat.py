"""Unit tests for telegram_create_chat (channel and supergroup creation)."""
from __future__ import annotations

import asyncio
import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

from telethon import errors, functions

from telegram_user_mcp.account.gateway import AccountGateway
from telegram_user_mcp.account.models import (
    normalize_chat_about,
    normalize_chat_username,
    validate_chat_kind,
    validate_chat_title,
)
from telegram_user_mcp.account.services import ChatManagementService
from telegram_user_mcp.account.tools import tools
from telegram_user_mcp.client_main import build_parser
from telegram_user_mcp.infrastructure.errors import UserError


class CreateChatModelsTests(unittest.TestCase):
    def test_validators_accept_valid_inputs(self) -> None:
        self.assertEqual(validate_chat_title("  DUBBVOICE  "), "DUBBVOICE")
        self.assertEqual(validate_chat_kind("CHANNEL"), "channel")
        self.assertEqual(validate_chat_kind("group"), "group")
        self.assertEqual(normalize_chat_about("  Озвучка игр  "), "Озвучка игр")
        self.assertEqual(normalize_chat_username("@dubbvoice_ru"), "dubbvoice_ru")
        self.assertIsNone(normalize_chat_username("   "))

    def test_validators_reject_invalid_inputs(self) -> None:
        with self.assertRaises(UserError):
            validate_chat_title("   ")
        with self.assertRaises(UserError):
            validate_chat_kind("secret")
        with self.assertRaises(UserError):
            normalize_chat_username("bad")
        with self.assertRaises(UserError):
            normalize_chat_username("1starts_with_digit")


class CreateChatGatewayAndServiceTests(unittest.TestCase):
    def test_dry_run_does_not_call_telegram(self) -> None:
        client = mock.AsyncMock()
        service = ChatManagementService(AccountGateway(client))
        buf = io.StringIO()
        with redirect_stdout(buf):
            result = asyncio.run(
                service.create(
                    "DUBBVOICE",
                    "channel",
                    about="Студия озвучки игр",
                    username="@dubbvoice_ru",
                    execute=False,
                )
            )
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["kind"], "channel")
        self.assertEqual(result["username"], "dubbvoice_ru")
        client.assert_not_called()
        emitted = json.loads(buf.getvalue().strip())
        self.assertEqual(emitted["operation"], "create_chat")

    def test_forum_rejected_for_channel(self) -> None:
        service = ChatManagementService(AccountGateway(mock.AsyncMock()))
        with self.assertRaises(UserError):
            asyncio.run(service.create("DUBBVOICE", "channel", forum=True, execute=False))

    def test_execute_creates_channel_and_sets_username(self) -> None:
        created_chat = SimpleNamespace(id=123456, title="DUBBVOICE")
        calls: list[object] = []

        async def fake_call(req: object) -> object:
            calls.append(req)
            if isinstance(req, functions.channels.CreateChannelRequest):
                return SimpleNamespace(chats=[created_chat])
            return True

        client = mock.AsyncMock(side_effect=fake_call)
        client.get_input_entity = mock.AsyncMock(return_value="INPUT_CHANNEL")
        gw = AccountGateway(client)
        with mock.patch.object(gw, "peer_id", return_value=-100123456):
            result = asyncio.run(
                gw.create_chat(
                    "DUBBVOICE",
                    "channel",
                    about="Озвучка игр",
                    username="dubbvoice_ru",
                    execute=True,
                )
            )

        self.assertEqual(result["status"], "created")
        self.assertEqual(result["id"], -100123456)
        self.assertEqual(result["username"], "dubbvoice_ru")
        self.assertEqual(result["link"], "https://t.me/dubbvoice_ru")
        self.assertIsInstance(calls[0], functions.channels.CreateChannelRequest)
        self.assertTrue(calls[0].broadcast)
        self.assertFalse(calls[0].megagroup)
        self.assertIsInstance(calls[1], functions.channels.UpdateUsernameRequest)

    def test_execute_group_with_forum_and_occupied_username(self) -> None:
        created_chat = SimpleNamespace(id=654321, title="DUBBVOICE Chat")

        async def fake_call(req: object) -> object:
            if isinstance(req, functions.channels.CreateChannelRequest):
                return SimpleNamespace(chats=[created_chat])
            raise errors.UsernameOccupiedError(request=None)

        client = mock.AsyncMock(side_effect=fake_call)
        client.get_input_entity = mock.AsyncMock(return_value="INPUT_GROUP")
        gw = AccountGateway(client)
        with mock.patch.object(gw, "peer_id", return_value=-100654321):
            result = asyncio.run(
                gw.create_chat(
                    "DUBBVOICE Chat",
                    "group",
                    username="taken_name",
                    forum=True,
                    execute=True,
                )
            )

        self.assertEqual(result["status"], "created")
        self.assertEqual(result["kind"], "group")
        self.assertTrue(result["forum"])
        self.assertIsNone(result["username"])
        self.assertEqual(result["username_error"], "UsernameOccupiedError")

    def test_cli_parser_handles_leading_dash_title(self) -> None:
        spec = {s.name: s for s in tools(None)}["telegram_create_chat"]
        assert spec.argv is not None
        argv = spec.argv(
            {
                "title": "--weird title",
                "kind": "group",
                "about": "desc",
                "username": "@dubbvoice_chat",
                "forum": True,
                "execute": True,
            }
        )
        args = build_parser().parse_args(argv)
        self.assertEqual(args.title, "--weird title")
        self.assertEqual(args.kind, "group")
        self.assertEqual(args.about, "desc")
        self.assertEqual(args.username, "@dubbvoice_chat")
        self.assertTrue(args.forum)
        self.assertTrue(args.execute)


if __name__ == "__main__":
    unittest.main()
