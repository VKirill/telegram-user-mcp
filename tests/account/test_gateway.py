"""Unit tests for AccountGateway Telethon error translation."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telethon import errors, functions, types

from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.account.gateway import AccountGateway
from telegram_user_mcp.account.models import (
    CodeExpired,
    CodeInvalid,
    PasswordInvalid,
    PasswordNeeded,
)


class FolderAssignmentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.peer = types.InputPeerUser(55, 0)
        self.filters = []
        self.updates = []

        async def rpc(req):
            if isinstance(req, functions.messages.GetDialogFiltersRequest):
                return types.messages.DialogFilters(filters=self.filters)
            self.assertIsInstance(req, functions.messages.UpdateDialogFilterRequest)
            self.updates.append(req)
            return True

        self.client = AsyncMock(side_effect=rpc)
        self.gateway = AccountGateway(self.client)

    def folder(self, title, included=(), pinned=(), **flags):
        folder = types.DialogFilter(
            id=len(self.filters) + 2, title=types.TextWithEntities(title, []),
            include_peers=list(included), pinned_peers=list(pinned), exclude_peers=[], **flags,
        )
        self.filters.append(folder)
        return folder

    async def assign(self, title, execute=False):
        return await self.gateway.assign_peer_to_folder(self.peer, 55, title, execute=execute)

    async def test_empty_and_ambiguous_names_do_not_write(self):
        self.folder("Work")
        self.folder("Work group")
        self.folder("Work group")
        for query in ("  ", "wor", "work group"):
            for execute in (False, True):
                with self.subTest(query=query, execute=execute), self.assertRaises(UserError):
                    await self.assign(query, execute)
        self.assertEqual(self.updates, [])
        for query, folder in ((" WORK ", self.filters[0]), ("3", self.filters[1])):
            self.assertEqual((await self.assign(query))["folder_id"], folder.id)

    async def test_missing_folder_id_never_matches_a_title(self):
        self.folder("Projects 2026")
        self.folder("27")
        self.folder("Source", [self.peer], groups=True)
        for query in ("26", "27"):
            for execute in (False, True):
                with self.subTest(query=query, execute=execute), self.assertRaisesRegex(UserError, "not found"):
                    await self.assign(query, execute)
        self.assertEqual(self.updates, [])

    async def test_full_folder_never_evicts_or_removes_from_source(self):
        peers = [types.InputPeerChat(i + 1) for i in range(198)]
        dest = self.folder("Full", peers)
        self.folder("Source", [self.peer], groups=True)
        for execute in (False, True):
            with self.subTest(execute=execute), self.assertRaisesRegex(UserError, "full"):
                await self.assign("Full", execute)
        self.assertEqual(self.updates, [])
        self.assertEqual(dest.include_peers, peers)

    async def test_removal_preserves_unmatched_entries_in_both_lists(self):
        self.folder("Work")
        empty, other = types.InputPeerEmpty(), types.InputPeerChat(123)
        entries = [empty, self.peer, other]
        source = self.folder("Old", entries, entries)
        preview = await self.assign("Work")
        self.assertEqual(preview["will_remove_from"], ["Old"])
        self.assertEqual(self.updates, [])
        self.assertEqual(source.include_peers, entries)
        result = await self.assign("Work", True)
        self.assertEqual(result["removed_from"], ["Old"])
        dest, updated = (req.filter for req in self.updates)
        self.assertEqual(dest.include_peers, [self.peer])
        self.assertEqual(updated.id, source.id)
        self.assertEqual(updated.include_peers, [empty, other])
        self.assertEqual(updated.pinned_peers, [empty, other])

    async def test_last_chat_in_manual_folder_is_not_reported_removed(self):
        self.folder("Work", [self.peer])
        source = self.folder("Manual", [self.peer])
        self.assertEqual((await self.assign("Work"))["will_remove_from"], [])
        result = await self.assign("Work", True)
        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(result["removed_from"], [])
        self.assertEqual(source.include_peers, [self.peer])
        self.assertEqual(self.updates, [])

    async def test_unconfirmed_removal_is_not_success(self):
        self.folder("Work", [self.peer])
        self.folder("Source", [self.peer], non_contacts=True)
        self.assertEqual((await self.assign("Work"))["will_remove_from"], ["Source"])
        self.client.side_effect = [types.messages.DialogFilters(filters=self.filters), False]
        with self.assertRaisesRegex(UserError, "did not confirm"):
            await self.assign("Work", True)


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

    async def test_get_dialog_filters_unwraps_and_resolves_peers(self) -> None:
        client = AsyncMock()
        client.get_me.return_value = SimpleNamespace(id=999)
        client.return_value = types.messages.DialogFilters(
            filters=[
                types.DialogFilter(
                    id=2,
                    title=types.TextWithEntities(text="Work", entities=[]),
                    pinned_peers=[types.InputPeerUser(10, 0)],
                    include_peers=[
                        types.InputPeerUser(10, 0),
                        types.InputPeerChannel(20, 0),
                        types.InputPeerSelf(),
                        types.InputPeerEmpty(),
                    ],
                    exclude_peers=[types.InputPeerChat(30)],
                    contacts=True,
                    exclude_muted=True,
                    emoticon="💼",
                    color=3,
                ),
                types.DialogFilterChatlist(
                    id=5,
                    title=types.TextWithEntities(text="Shared", entities=[]),
                    pinned_peers=[],
                    include_peers=[types.InputPeerChannel(40, 0)],
                    has_my_invites=True,
                ),
                types.DialogFilterDefault(),
            ]
        )
        gw = AccountGateway(client)
        with self.assertLogs("telegram_user_mcp.account.gateway", level="DEBUG") as logs:
            records = await gw.get_dialog_filters()

        req = client.call_args.args[0]
        self.assertIsInstance(req, functions.messages.GetDialogFiltersRequest)
        self.assertEqual(len(records), 3)
        self.assertEqual(records[0]["id"], 2)
        self.assertEqual(records[0]["title"], "Work")
        self.assertEqual(records[0]["kind"], "filter")
        self.assertEqual(records[0]["include_peer_ids"], [10, -1000000000020, 999])
        self.assertEqual(records[0]["exclude_peer_ids"], [-30])
        self.assertEqual(records[0]["pinned_peer_ids"], [10])
        self.assertTrue(records[0]["flags"]["contacts"])
        self.assertTrue(records[0]["flags"]["exclude_muted"])
        self.assertEqual(records[1]["kind"], "chatlist")
        self.assertEqual(records[1]["include_peer_ids"], [-1000000000040])
        self.assertTrue(records[1]["flags"]["has_my_invites"])
        self.assertEqual(records[2]["kind"], "default")
        self.assertIsNone(records[2]["id"])
        self.assertTrue(any("get_dialog_filters count=3" in msg for msg in logs.output))

    async def test_get_forum_topics_calls_messages_request_and_skips_deleted(self) -> None:
        client = AsyncMock()
        dt = datetime(2026, 12, 10, 12, 30, tzinfo=timezone.utc)
        peer = types.InputPeerChannel(channel_id=12345, access_hash=0)
        topic = types.ForumTopic(
            id=7,
            date=dt,
            peer=types.PeerChannel(12345),
            title="Bug Reports",
            icon_color=0,
            top_message=501,
            read_inbox_max_id=500,
            read_outbox_max_id=500,
            unread_count=2,
            unread_mentions_count=0,
            unread_reactions_count=0,
            unread_poll_votes_count=0,
            from_id=types.PeerUser(1),
            notify_settings=types.PeerNotifySettings(),
            closed=False,
            pinned=True,
            icon_emoji_id=888,
        )
        client.return_value = types.messages.ForumTopics(
            count=3,
            topics=[topic, types.ForumTopicDeleted(id=99)],
            messages=[],
            chats=[],
            users=[],
            pts=1,
        )
        gw = AccountGateway(client)
        with self.assertLogs("telegram_user_mcp.account.gateway", level="DEBUG") as logs:
            result = await gw.get_forum_topics(peer, query="bug", limit=25)

        req = client.call_args.args[0]
        self.assertIsInstance(req, functions.messages.GetForumTopicsRequest)
        self.assertEqual(req.peer, peer)
        self.assertIsNone(req.offset_date)
        self.assertEqual(req.offset_id, 0)
        self.assertEqual(req.offset_topic, 0)
        self.assertEqual(req.limit, 25)
        self.assertEqual(req.q, "bug")
        self.assertEqual(result["count"], 3)
        self.assertEqual(
            result["topics"],
            [
                {
                    "id": 7,
                    "title": "Bug Reports",
                    "icon_emoji_id": 888,
                    "closed": False,
                    "pinned": True,
                    "unread_count": 2,
                    "top_message": 501,
                    "date": dt.isoformat(),
                }
            ],
        )
        self.assertTrue(any("get_forum_topics limit=25 count=1" in msg for msg in logs.output))
