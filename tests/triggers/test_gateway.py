"""Unit tests for telegram_user_mcp.triggers.gateway."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from telethon import events, types

from telegram_user_mcp.export import EXPORT_FORMAT
from telegram_user_mcp.triggers.gateway import TriggerGateway, register_handlers
from telegram_user_mcp.triggers.models import TriggerEvent, TriggerRule


class _FakeEventClient:
    def __init__(self) -> None:
        self.handlers: list[tuple[Any, Any]] = []

    def on(self, event_builder: Any) -> Any:
        def decorator(fn: Any) -> Any:
            self.handlers.append((event_builder, fn))
            return fn

        return decorator

    def handler_for(self, event_cls: Any) -> Any:
        for builder, fn in self.handlers:
            if isinstance(builder, event_cls) or builder is event_cls:
                return fn
        raise AssertionError(f"Handler not registered for {event_cls}")

    def raw_handler(self) -> Any:
        for builder, fn in self.handlers:
            if isinstance(builder, events.Raw):
                return fn
        raise AssertionError("Raw handler not registered")


class _FakeReplyMsg(SimpleNamespace):
    pass


class _FakeIncomingMsg(SimpleNamespace):
    async def get_reply_message(self) -> Any:
        return getattr(self, "_reply_target", None)


class _FakeGatewayClient:
    def __init__(self) -> None:
        self.dialogs: list[Any] = []
        self.messages: dict[int, list[Any]] = {}
        self.filters: list[Any] = []
        self.entities: dict[int, Any] = {}

    async def get_input_entity(self, entity: Any) -> Any:
        if isinstance(entity, int) and entity in self.entities:
            return self.entities[entity]
        return entity

    async def get_entity(self, peer: Any) -> Any:
        if isinstance(peer, int) and peer in self.entities:
            return self.entities[peer]
        return peer

    async def iter_dialogs(self, limit: int | None = None) -> Any:
        for idx, dlg in enumerate(self.dialogs):
            if limit is not None and idx >= limit:
                break
            yield dlg

    async def iter_messages(self, peer: Any, **kwargs: Any) -> Any:
        cid = getattr(peer, "id", peer)
        min_id = int(kwargs.get("min_id") or 0)
        limit = kwargs.get("limit")
        count = 0
        for msg in self.messages.get(int(cid), []):
            if msg.id <= min_id:
                continue
            yield msg
            count += 1
            if limit is not None and count >= limit:
                break

    async def __call__(self, request: Any) -> Any:
        return SimpleNamespace(filters=self.filters)


class TriggerGatewayTests(unittest.TestCase):
    def test_realtime_handlers_emit_all_seven_event_types_and_album_dedup(self) -> None:
        client = _FakeEventClient()
        emitted: list[TriggerEvent] = []
        active_rules: list[TriggerRule] = [
            TriggerRule.from_dict(
                {
                    "name": "album-rule",
                    "events": ["album"],
                    "webhook": {"url": "https://hooks.example.com/album"},
                }
            )
        ]

        async def on_event(ev: TriggerEvent) -> None:
            emitted.append(ev)

        register_handlers(
            client,
            on_event=on_event,
            get_rules=lambda: active_rules,
            me_id=999,
            me_username="KirillBot",
        )

        async def exercise() -> None:
            on_msg = client.handler_for(events.NewMessage)
            on_album = client.handler_for(events.Album)
            on_edit = client.handler_for(events.MessageEdited)
            on_del = client.handler_for(events.MessageDeleted)
            on_action = client.handler_for(events.ChatAction)
            on_user = client.handler_for(events.UserUpdate)
            on_raw = client.raw_handler()

            # 1a. Grouped message skipped while album rule is active (dedup).
            grouped_msg = _FakeIncomingMsg(
                id=10,
                chat_id=-1001,
                sender_id=42,
                grouped_id=555,
                is_private=False,
                raw_text="album caption",
                media=object(),
                photo=object(),
                mentioned=False,
                is_reply=False,
            )
            await on_msg(grouped_msg)
            self.assertEqual(len(emitted), 0)

            # 1b. Regular message with mention + reply-to-me + photo media.
            reply_msg = _FakeIncomingMsg(
                id=11,
                chat_id=-1001,
                sender_id=42,
                grouped_id=None,
                is_private=False,
                raw_text="hey @kirillbot check this",
                media=object(),
                photo=object(),
                gif=None,
                video_note=None,
                voice=None,
                sticker=None,
                video=None,
                audio=None,
                document=None,
                mentioned=False,
                is_reply=True,
                _reply_target=_FakeReplyMsg(out=False, sender_id=999),
                chat=SimpleNamespace(title="Dev Group"),
                sender=SimpleNamespace(username="alice"),
                date=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            )
            await on_msg(reply_msg)
            self.assertEqual(emitted[-1].event_type, "message")
            self.assertTrue(emitted[-1].is_mention)
            self.assertTrue(emitted[-1].is_reply_to_me)
            self.assertEqual(emitted[-1].media_type, "photo")
            self.assertEqual(emitted[-1].chat_title, "Dev Group")
            self.assertEqual(emitted[-1].sender_username, "alice")

            # 2. Album event with multiple message IDs; outgoing album ignored.
            await on_album(
                SimpleNamespace(
                    chat_id=-1001,
                    is_private=False,
                    text=None,
                    messages=[
                        _FakeIncomingMsg(
                            id=20,
                            sender_id=42,
                            out=False,
                            raw_text="photos!",
                            media=object(),
                            photo=object(),
                            gif=None,
                            video_note=None,
                            voice=None,
                            sticker=None,
                            video=None,
                            audio=None,
                            document=None,
                            is_reply=False,
                        ),
                        _FakeIncomingMsg(
                            id=21,
                            sender_id=42,
                            out=False,
                            raw_text=None,
                            media=object(),
                            photo=object(),
                            gif=None,
                            video_note=None,
                            voice=None,
                            sticker=None,
                            video=None,
                            audio=None,
                            document=None,
                            is_reply=False,
                        ),
                    ],
                )
            )
            self.assertEqual(emitted[-1].event_type, "album")
            self.assertEqual(emitted[-1].message_ids, (20, 21))
            self.assertEqual(emitted[-1].text, "photos!")

            await on_album(
                SimpleNamespace(
                    chat_id=-1001,
                    is_private=False,
                    messages=[_FakeIncomingMsg(id=22, out=True)],
                )
            )
            self.assertEqual(len(emitted), 2)

            # 3. Edit event.
            await on_edit(
                _FakeIncomingMsg(
                    id=30,
                    chat_id=77,
                    sender_id=77,
                    is_private=True,
                    raw_text="edited text",
                    media=None,
                    mentioned=False,
                    is_reply=False,
                )
            )
            self.assertEqual(emitted[-1].event_type, "edit")
            self.assertEqual(emitted[-1].message_id, 30)

            # 4. Delete event with chat_id=None (private deletion).
            await on_del(SimpleNamespace(chat_id=None, deleted_ids=[40, 41], is_private=False))
            self.assertEqual(emitted[-1].event_type, "delete")
            self.assertIsNone(emitted[-1].chat_id)
            self.assertEqual(emitted[-1].message_ids, (40, 41))

            # 5. ChatAction event.
            await on_action(
                SimpleNamespace(
                    chat_id=-1002,
                    user_id=88,
                    is_private=False,
                    user_joined=True,
                    action_message=SimpleNamespace(id=50, sender_id=88),
                    chat=SimpleNamespace(title="Lobby"),
                )
            )
            self.assertEqual(emitted[-1].event_type, "chat_action")
            self.assertEqual(emitted[-1].action, "user_joined")
            self.assertEqual(emitted[-1].sender_id, 88)

            # 6. UserUpdate event (online=True, typing ignored).
            await on_user(SimpleNamespace(user_id=55, online=None))
            self.assertEqual(len(emitted), 5)
            await on_user(SimpleNamespace(user_id=55, online=True))
            self.assertEqual(emitted[-1].event_type, "user_online")
            self.assertTrue(emitted[-1].online)
            self.assertEqual(emitted[-1].sender_id, 55)

            # 7. Reaction Raw UpdateMessageReactions.
            update_rxn = types.UpdateMessageReactions(
                peer=types.PeerUser(user_id=77),
                msg_id=60,
                reactions=types.MessageReactions(
                    results=[
                        types.ReactionCount(
                            reaction=types.ReactionEmoji(emoticon="🔥"),
                            count=1,
                        )
                    ],
                    recent_reactions=[
                        types.MessagePeerReaction(
                            peer_id=types.PeerUser(user_id=77),
                            date=datetime(2026, 12, 10, 12, 5, tzinfo=timezone.utc),
                            reaction=types.ReactionEmoji(emoticon="🔥"),
                        )
                    ],
                ),
            )
            await on_raw(update_rxn)
            self.assertEqual(emitted[-1].event_type, "reaction")
            self.assertEqual(emitted[-1].chat_id, 77)
            self.assertEqual(emitted[-1].sender_id, 77)
            self.assertEqual(emitted[-1].message_id, 60)
            self.assertEqual(emitted[-1].reaction, "🔥")

            # Verify grouped_id message is NOT skipped when no album rule is active.
            active_rules.clear()
            await on_msg(grouped_msg)
            self.assertEqual(emitted[-1].event_type, "message")
            self.assertEqual(emitted[-1].message_id, 10)

        asyncio.run(exercise())

    def test_trigger_gateway_schedule_queries_and_incremental_export(self) -> None:
        fake = _FakeGatewayClient()
        now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        fake.filters = [
            types.DialogFilter(
                id=2,
                title="VIP",
                pinned_peers=[],
                include_peers=[types.InputPeerUser(user_id=10, access_hash=1)],
                exclude_peers=[],
            )
        ]
        fake.entities[10] = SimpleNamespace(id=10, title="VIP Chat", first_name="VIP")
        fake.dialogs = [
            SimpleNamespace(
                id=10,
                name="Alice",
                is_user=True,
                unread_count=2,
                entity=SimpleNamespace(username="alice"),
                date=now - timedelta(hours=30),
            ),
            SimpleNamespace(
                id=-1009,
                name="Group",
                is_user=False,
                unread_count=5,
                entity=SimpleNamespace(username=None),
                date=now - timedelta(hours=40),
            ),
        ]
        fake.messages[10] = [
            SimpleNamespace(
                id=105,
                chat_id=10,
                date=now - timedelta(minutes=10),
                sender_id=10,
                raw_text="latest",
                text="latest",
                media=None,
                file=None,
                grouped_id=None,
                reply_to_msg_id=None,
                edit_date=None,
                reply_markup=None,
                views=None,
                forwards=None,
                rich_message=None,
            ),
            SimpleNamespace(
                id=104,
                chat_id=10,
                date=now - timedelta(hours=2),
                sender_id=10,
                raw_text="older",
                text="older",
                media=None,
                file=None,
                grouped_id=None,
                reply_to_msg_id=None,
                edit_date=None,
                reply_markup=None,
                views=None,
                forwards=None,
                rich_message=None,
            ),
        ]

        gw = TriggerGateway(fake)
        folder_ids = asyncio.run(gw.resolve_folder_chat_ids("vip"))
        self.assertEqual(folder_ids, {10})

        fetched = asyncio.run(
            gw.fetch_chat_messages(10, cutoff=now - timedelta(hours=1))
        )
        self.assertEqual([m["id"] for m in fetched], [105])

        unread = asyncio.run(gw.list_unread_private_dialogs())
        self.assertEqual(len(unread), 1)
        self.assertEqual(unread[0]["chat_id"], 10)
        self.assertEqual(unread[0]["username"], "alice")

        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / "export-job"
            res = asyncio.run(gw.export_chat_incremental(10, min_id=100, job_dir=job_dir))
            self.assertEqual(res["count"], 2)
            self.assertEqual(res["max_id"], 105)
            exported = json.loads((job_dir / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(exported["format"], EXPORT_FORMAT)
            self.assertEqual([m["id"] for m in exported["messages"]], [104, 105])


if __name__ == "__main__":
    unittest.main()
