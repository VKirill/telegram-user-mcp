"""Unit tests for account domain models and validators."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from telegram_user_mcp.account.models import (
    CodeExpired,
    CodeInvalid,
    PasswordInvalid,
    PasswordNeeded,
    dialog_filter_record,
    extract_text,
    forum_topic_record,
    mask_phone,
    normalize_topic_query,
    validate_api_credentials,
    validate_topics_limit,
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

    def test_extract_text(self) -> None:
        self.assertEqual(extract_text(None), "")
        self.assertEqual(extract_text("Work"), "Work")
        self.assertEqual(extract_text(SimpleNamespace(text="Chats")), "Chats")
        self.assertEqual(extract_text(SimpleNamespace(text=None)), "")

    def test_validate_topics_limit_and_query(self) -> None:
        self.assertEqual(validate_topics_limit(1), 1)
        self.assertEqual(validate_topics_limit(50), 50)
        self.assertEqual(validate_topics_limit(100), 100)
        for bad in (0, -5, 101, True):
            with self.assertRaises(UserError):
                validate_topics_limit(bad)  # type: ignore[arg-type]

        self.assertIsNone(normalize_topic_query(None))
        self.assertIsNone(normalize_topic_query("   "))
        self.assertEqual(normalize_topic_query("  bugs  "), "bugs")

    def test_dialog_filter_record_variants(self) -> None:
        DialogFilter = type("DialogFilter", (), {})
        f = DialogFilter()
        f.id = 2
        f.title = SimpleNamespace(text="Work")
        f.contacts = True
        f.exclude_muted = True
        f.emoticon = "💼"
        f.color = 3

        rec = dialog_filter_record(
            f,
            include_peer_ids=[10, -1001],
            exclude_peer_ids=[-20],
            pinned_peer_ids=[10],
        )
        self.assertEqual(
            rec,
            {
                "id": 2,
                "title": "Work",
                "kind": "filter",
                "include_peer_ids": [10, -1001],
                "exclude_peer_ids": [-20],
                "pinned_peer_ids": [10],
                "flags": {
                    "contacts": True,
                    "non_contacts": False,
                    "groups": False,
                    "broadcasts": False,
                    "bots": False,
                    "exclude_muted": True,
                    "exclude_read": False,
                    "exclude_archived": False,
                    "emoticon": "💼",
                    "color": 3,
                },
            },
        )

        DialogFilterChatlist = type("DialogFilterChatlist", (), {})
        cl = DialogFilterChatlist()
        cl.id = 5
        cl.title = SimpleNamespace(text="Team")
        cl.has_my_invites = True
        cl.emoticon = "👥"
        cl.color = 1
        cl_rec = dialog_filter_record(cl, include_peer_ids=[111])
        self.assertEqual(cl_rec["kind"], "chatlist")
        self.assertEqual(cl_rec["exclude_peer_ids"], [])
        self.assertEqual(
            cl_rec["flags"],
            {"has_my_invites": True, "emoticon": "👥", "color": 1},
        )

        DialogFilterDefault = type("DialogFilterDefault", (), {})
        df = DialogFilterDefault()
        df_rec = dialog_filter_record(df)
        self.assertEqual(
            df_rec,
            {
                "id": None,
                "title": "",
                "kind": "default",
                "include_peer_ids": [],
                "exclude_peer_ids": [],
                "pinned_peer_ids": [],
                "flags": {},
            },
        )

    def test_forum_topic_record_and_deleted(self) -> None:
        ForumTopic = type("ForumTopic", (), {})
        dt = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        t = ForumTopic()
        t.id = 42
        t.title = "General"
        t.icon_emoji_id = 555
        t.closed = False
        t.pinned = True
        t.unread_count = 3
        t.top_message = 777
        t.date = dt
        self.assertEqual(
            forum_topic_record(t),
            {
                "id": 42,
                "title": "General",
                "icon_emoji_id": 555,
                "closed": False,
                "pinned": True,
                "unread_count": 3,
                "top_message": 777,
                "date": dt.isoformat(),
            },
        )

        ForumTopicDeleted = type("ForumTopicDeleted", (), {})
        deleted = ForumTopicDeleted()
        deleted.id = 99
        self.assertIsNone(forum_topic_record(deleted))
