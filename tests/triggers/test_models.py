"""Unit tests for telegram_user_mcp.triggers.models."""
from __future__ import annotations

import unittest

from telegram_user_mcp.triggers.models import TriggerRule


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


if __name__ == "__main__":
    unittest.main()
