"""Unit tests for telegram_user_mcp.triggers.models."""
from __future__ import annotations

import unittest
from pathlib import Path

from telegram_user_mcp import triggers
from telegram_user_mcp.triggers.models import (
    RulesDocument,
    ScheduledRule,
    TriggerEvent,
    TriggerRule,
    WebhookTarget,
    parse_rules_document,
    redact_webhook_url,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


class TriggerRuleTests(unittest.TestCase):
    def test_from_dict_empty_argv_raises(self) -> None:
        with self.assertRaises(ValueError):
            TriggerRule.from_dict({"name": "bad", "pattern": "hi", "argv": []})

    def test_matches_all_filters(self) -> None:
        rule = TriggerRule.from_dict(
            {
                "name": "order",
                "from_ids": [10, "20"],
                "chat_ids": [100],
                "private_only": True,
                "pattern": r"hello\s+world",
                "argv": ["echo", "ok"],
                "on_start": True,
            }
        )
        self.assertTrue(rule.on_start)
        self.assertTrue(rule.matches(10, 100, True, "HELLO   World!"))
        self.assertFalse(rule.matches(99, 100, True, "hello world"))
        self.assertFalse(rule.matches(10, 200, True, "hello world"))
        self.assertFalse(rule.matches(10, 100, False, "hello world"))
        self.assertFalse(rule.matches(10, 100, True, "goodbye"))
        self.assertFalse(rule.matches(10, 100, True, None))

    def test_matches_wildcard_filters(self) -> None:
        rule = TriggerRule.from_dict(
            {
                "name": "any",
                "pattern": "ping",
                "argv": ["true"],
            }
        )
        self.assertTrue(rule.matches(123, 456, False, "PING"))

    def test_load_and_validate_real_example_fixture(self) -> None:
        fixture_path = REPO_ROOT / "examples" / "triggers.example.json"
        doc = parse_rules_document(fixture_path.read_text(encoding="utf-8"))
        self.assertEqual(len(doc.rules), 1)
        self.assertEqual(doc.schedules, ())
        rule = doc.rules[0]
        self.assertEqual(rule.name, "youtube-from-friend")
        self.assertEqual(rule.events, ("message",))
        self.assertTrue(rule.enabled)
        self.assertTrue(rule.matches(123456789, 123456789, True, "check https://youtu.be/dQw4w9WgXcQ"))
        self.assertFalse(rule.matches(999, 999, True, "check https://youtu.be/dQw4w9WgXcQ"))

    def test_webhook_target_validation_and_roundtrip(self) -> None:
        target = WebhookTarget.from_dict(
            {
                "url": "https://hooks.example.com/tg",
                "secret_env": "MY_SECRET",
                "payload_mode": "full",
                "headers": {"X-Source": "tg", "X-Num": 7},
            }
        )
        self.assertEqual(target.url, "https://hooks.example.com/tg")
        self.assertEqual(target.secret_env, "MY_SECRET")
        self.assertEqual(target.payload_mode, "full")
        self.assertEqual(target.headers, (("X-Source", "tg"), ("X-Num", "7")))
        self.assertEqual(WebhookTarget.from_dict(target.to_dict()), target)

        with self.assertRaises(ValueError):
            WebhookTarget.from_dict({"url": ""})
        with self.assertRaises(ValueError):
            WebhookTarget.from_dict({"url": "https://hooks.example.com/tg", "payload_mode": "raw"})

        # Reserved headers and invalid/CRLF headers rejected at validation time
        for bad_headers in (
            {"Host": "evil.internal"},
            {"host": "evil.internal"},
            {"Content-Length": "10"},
            {"Transfer-Encoding": "chunked"},
            {"Connection": "close"},
            {"Content-Type": "text/plain"},
            {"": "empty"},
            {"X-Test": "bad\r\nHeader: 1"},
            {"X-Test": "bad\x00val"},
            {"X-Test": "not latin-1: ☀"},
            {"X-Test": "tab\tvalue"},
        ):
            with self.subTest(bad_headers=bad_headers):
                with self.assertRaises(ValueError):
                    WebhookTarget.from_dict(
                        {"url": "https://hooks.example.com/tg", "headers": bad_headers}
                    )

        # Public serialization redacts headers, secret_env, query strings, fragments, and path tokens
        secret_target = WebhookTarget.from_dict(
            {
                "url": "https://hooks.example.com/webhooks/12345/super-secret-token?api_key=XYZ#frag",
                "secret_env": "OWNER_SECRET_ENV",
                "headers": {"Authorization": "Bearer TOP_SECRET"},
            }
        )
        pub = secret_target.to_public_dict()
        self.assertNotIn("TOP_SECRET", str(pub))
        self.assertNotIn("OWNER_SECRET_ENV", str(pub))
        self.assertNotIn("XYZ", str(pub))
        self.assertNotIn("super-secret-token", str(pub))
        self.assertNotIn("frag", str(pub))
        self.assertEqual(pub["headers"], {"Authorization": "[redacted]"})
        self.assertTrue(pub["has_secret_env"])
        self.assertEqual(
            redact_webhook_url("https://hooks.example.com/alerts?token=abc#h"),
            "https://hooks.example.com",
        )
        self.assertEqual(
            redact_webhook_url("https://[::1]:8080/x/ab"),
            "https://[::1]:8080",
        )

    def test_display_names_are_not_export_path_components(self) -> None:
        for bad in ("", "bad\nname", "tab\tname"):
            with self.assertRaises(ValueError):
                TriggerRule.from_dict({"name": bad, "pattern": ".", "argv": ["true"]})
        for name in ("Уведомления", "Мои уведомления"):
            doc = RulesDocument.from_raw([{"name": name, "pattern": ".", "argv": ["true"]}])
            self.assertEqual(doc.rules[0].name, name)
        for bad_name in ("../escape", "/tmp/abs", "a/b", "a..b", "bad\nname", "with space", ""):
            with self.subTest(bad_name=bad_name):
                with self.assertRaises(ValueError):
                    ScheduledRule.from_dict(
                        {
                            "name": bad_name,
                            "kind": "incremental_export",
                            "interval_minutes": 10,
                            "webhook": {"url": "https://hooks.example.com/a"},
                        }
                    )

    def test_webhook_only_rules_and_optional_pattern(self) -> None:
        edit_rule = TriggerRule.from_dict(
            {
                "name": "edits",
                "events": ["edit"],
                "webhook": {"url": "https://hooks.example.com/edit"},
            }
        )
        self.assertIsNone(edit_rule.pattern)
        self.assertEqual(edit_rule.argv, ())
        self.assertEqual(TriggerRule.from_dict(edit_rule.to_dict()), edit_rule)

        mention_rule = TriggerRule.from_dict(
            {
                "name": "mentions",
                "mentions_me": True,
                "webhook": {"url": "https://hooks.example.com/mention"},
            }
        )
        self.assertTrue(
            mention_rule.matches_event(
                TriggerEvent(event_type="message", chat_id=-1001, sender_id=5, is_mention=True)
            )
        )
        self.assertFalse(
            mention_rule.matches_event(
                TriggerEvent(event_type="message", chat_id=-1001, sender_id=5, is_mention=False)
            )
        )

        media_rule = TriggerRule.from_dict(
            {
                "name": "photos",
                "media_types": ["Photo", "Video"],
                "webhook": {"url": "https://hooks.example.com/media"},
            }
        )
        self.assertTrue(
            media_rule.matches_event(TriggerEvent(event_type="message", media_type="photo"))
        )
        self.assertFalse(
            media_rule.matches_event(TriggerEvent(event_type="message", media_type="voice"))
        )

        with self.assertRaises(ValueError):
            TriggerRule.from_dict({"name": "no-pattern", "argv": ["echo", "hi"]})
        with self.assertRaises(ValueError):
            TriggerRule.from_dict(
                {
                    "name": "bad-event",
                    "events": ["unknown_event"],
                    "webhook": {"url": "https://hooks.example.com/x"},
                }
            )
        with self.assertRaises(ValueError):
            TriggerRule.from_dict(
                {
                    "name": "neg-cooldown",
                    "pattern": "hi",
                    "cooldown_seconds": -1,
                    "argv": ["true"],
                }
            )

    def test_matches_event_folder_replies_disabled_and_delete(self) -> None:
        rule = TriggerRule.from_dict(
            {
                "name": "work-replies",
                "folder": "Work",
                "replies_to_me": True,
                "webhook": {"url": "https://hooks.example.com/work"},
            }
        )
        ev = TriggerEvent(event_type="message", chat_id=500, is_reply_to_me=True)
        self.assertTrue(rule.matches_event(ev, folder_chat_ids={500, 600}))
        self.assertFalse(rule.matches_event(ev, folder_chat_ids={600}))
        self.assertFalse(rule.matches_event(ev, folder_chat_ids=None))

        disabled = TriggerRule.from_dict(
            {
                "name": "off",
                "enabled": False,
                "events": ["delete"],
                "webhook": {"url": "https://hooks.example.com/del"},
            }
        )
        self.assertFalse(
            disabled.matches_event(TriggerEvent(event_type="delete", chat_id=None, message_ids=(1,)))
        )

    def test_scheduled_rule_validation_and_roundtrip(self) -> None:
        sched = ScheduledRule.from_dict(
            {
                "name": "morning-digest",
                "kind": "daily_digest",
                "chat_ids": [101, 202],
                "folder": "Clients",
                "pattern": "urgent",
                "daily_at": "09:30",
                "timezone": "Europe/Moscow",
                "window_hours": 12,
                "webhook": {"url": "https://hooks.example.com/digest", "payload_mode": "full"},
            }
        )
        self.assertEqual(ScheduledRule.from_dict(sched.to_dict()), sched)

        for bad in (
            {"name": "bad-kind", "kind": "unknown", "argv": ["true"]},
            {"name": "bad-action", "kind": "stale_chats"},
            {"name": "bad-tz", "kind": "stale_chats", "timezone": "Mars/Olympus", "argv": ["true"]},
            {"name": "bad-time", "kind": "daily_digest", "daily_at": "25:99", "argv": ["true"]},
            {"name": "bad-interval", "kind": "stale_chats", "interval_minutes": 0, "argv": ["true"]},
            {"name": "bad-media", "kind": "incremental_export", "media": "bogus", "argv": ["true"]},
        ):
            with self.subTest(bad=bad["name"]):
                with self.assertRaises(ValueError):
                    ScheduledRule.from_dict(bad)

    def test_rules_document_legacy_and_structured(self) -> None:
        doc = parse_rules_document(
            '{"rules":[{"name":"r1","events":["reaction"],"webhook":{"url":"https://hooks.example.com/r"}}],'
            '"schedules":[{"name":"s1","kind":"stale_chats","interval_minutes":60,"webhook":{"url":"https://hooks.example.com/s"}}]}'
        )
        self.assertEqual(len(doc.rules), 1)
        self.assertEqual(len(doc.schedules), 1)
        self.assertEqual(RulesDocument.from_raw(doc.to_dict()), doc)

        with self.assertRaises(ValueError):
            RulesDocument.from_raw("invalid")

    def test_triggers_package_lazy_exports(self) -> None:
        for attr in (
            "TriggerRule",
            "ScheduledRule",
            "WebhookTarget",
            "TriggerEvent",
            "RulesDocument",
            "load_rules",
            "load_rules_document",
            "matching",
        ):
            self.assertTrue(hasattr(triggers, attr), f"missing export {attr}")


if __name__ == "__main__":
    unittest.main()
