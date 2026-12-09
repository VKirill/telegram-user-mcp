"""Unit tests for telegram_user_mcp.triggers.services."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

from telegram_user_mcp.triggers.models import TriggerRule
from telegram_user_mcp.triggers.services import fire, load_rules, matching


class TriggerServicesTests(unittest.TestCase):
    def test_load_rules_and_matching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = Path(tmp) / "rules.json"
            rules_path.write_text(
                json.dumps(
                    [
                        {
                            "name": "alpha",
                            "from_ids": [42],
                            "pattern": "deploy",
                            "argv": ["echo", "go"],
                        },
                        {
                            "name": "beta",
                            "pattern": "other",
                            "argv": ["echo", "no"],
                        },
                    ]
                ),
                encoding="utf-8",
            )
            rules = load_rules(rules_path)
            self.assertEqual(len(rules), 2)
            hits = list(matching(rules, 42, 42, True, "Please DEPLOY now"))
            self.assertEqual([r.name for r in hits], ["alpha"])

    def test_fire_success_logs_and_sets_env(self) -> None:
        rule = TriggerRule.from_dict(
            {
                "name": "env-check",
                "pattern": ".*",
                "argv": [
                    sys.executable,
                    "-c",
                    (
                        "import os; "
                        "print(os.environ['TG_TRIGGER_RULE'], "
                        "os.environ['TG_TRIGGER_CHAT_ID'], "
                        "os.environ['TG_TRIGGER_SENDER_ID'], "
                        "os.environ['TG_TRIGGER_MESSAGE_ID'])"
                    ),
                ],
            }
        )
        with self.assertLogs("tg-triggers", level="INFO") as cm:
            asyncio.run(fire(rule, timeout=5, chat_id=11, sender_id=22, message_id=33))

        joined = "\n".join(cm.output)
        self.assertIn("fire rule=env-check chat=11 sender=22 msg=33", joined)
        self.assertIn("done rule=env-check exit=0 out=env-check 11 22 33", joined)

    def test_fire_timeout_logs_error(self) -> None:
        rule = TriggerRule.from_dict(
            {
                "name": "slow",
                "pattern": ".*",
                "argv": [sys.executable, "-c", "import time; time.sleep(5)"],
            }
        )
        with self.assertLogs("tg-triggers", level="INFO") as cm:
            asyncio.run(fire(rule, timeout=0.05, chat_id=1, sender_id=2, message_id=3))

        joined = "\n".join(cm.output)
        self.assertIn("timeout rule=slow after 0.05s", joined)


if __name__ == "__main__":
    unittest.main()
