"""Unit tests for telegram_user_mcp.messaging.models."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.messaging import models


def _p(text: str) -> dict[str, str]:
    return {"_": "TextPlain", "text": text}


BLOCKS = [
    {"_": "PageBlockHeading1", "text": _p("Report")},
    {
        "_": "PageBlockParagraph",
        "text": {
            "_": "TextConcat",
            "texts": [
                _p("Total "),
                {"_": "TextBold", "text": _p("42")},
                _p(", "),
                {"_": "TextMath", "source": "a^2"},
            ],
        },
    },
    {
        "_": "PageBlockList",
        "items": [
            {"_": "PageListItemText", "text": _p("Done"), "checkbox": True, "checked": True},
            {"_": "PageListItemText", "text": _p("Plain"), "checkbox": False, "checked": False},
        ],
    },
    {
        "_": "PageBlockTable",
        "rows": [
            {
                "_": "PageTableRow",
                "cells": [
                    {"_": "PageTableCell", "text": _p("A")},
                    {"_": "PageTableCell", "text": _p("B")},
                ],
            }
        ],
    },
    {"_": "PageBlockMath", "source": "E = mc^2"},
    {
        "_": "PageBlockDetails",
        "title": _p("More"),
        "blocks": [{"_": "PageBlockParagraph", "text": _p("Hidden")}],
    },
    {
        "_": "PageBlockVideo",
        "video_id": 1,
        "caption": {"_": "PageCaption", "text": _p("Clip"), "credit": {"_": "TextEmpty"}},
    },
    {"_": "PageBlockDivider"},
]


class NoTelethonImportTest(unittest.TestCase):
    def test_models_does_not_import_telethon(self):
        import subprocess
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; sys.path.insert(0, 'src'); import telegram_user_mcp.messaging.models; assert 'telethon' not in sys.modules",
            ],
            cwd=root,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


class ParseTargetTest(unittest.TestCase):
    def test_parse_target(self):
        cases = {
            "https://t.me/example/42": ("example", 42, None),
            "t.me/s/example/42?single": ("example", 42, None),
            "https://t.me/c/123456/42": (-100123456, 42, None),
            "https://t.me/c/123456/9/42": (-100123456, 42, 9),
            "https://t.me/example/42?thread=9": ("example", 42, 9),
            "@example": ("@example", None, None),
            "-100123456": (-100123456, None, None),
            "me": ("me", None, None),
        }
        for raw, result in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(models.parse_target(raw), result)

    # ported from client/tests/test_tg.py::Links.test_no_wrong_target_or_join
    def test_no_wrong_target_or_join(self):
        for raw in (
            "https://evil.test/example/42",
            "https://t.me/+invite",
            "https://t.me/joinchat/hash",
            "https://t.me/example/42?comment=5",
            "https://t.me/c/no/42",
            "https://t.me/example/0",
            "https://t.me/example/1/2/3",
            "https://t.me/s",
        ):
            with self.subTest(raw=raw), self.assertRaises(UserError):
                models.parse_target(raw)

    def test_validate_rich_target(self):
        self.assertEqual(models.validate_rich_target(SimpleNamespace(target="@example")), "@example")
        with self.assertRaises(UserError):
            models.validate_rich_target(SimpleNamespace(target="https://t.me/example/42"))


class ScheduleTest(unittest.TestCase):
    # ported from client/tests/test_schedule.py::ScheduleArg.test_forms
    def test_forms(self):
        self.assertEqual(models.schedule_arg("online"), models.WHEN_ONLINE)
        at = models.schedule_arg("+2h")
        self.assertAlmostEqual((at - datetime.now(timezone.utc)).total_seconds(), 7200, delta=5)
        future = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0)
        self.assertEqual(models.schedule_arg(future.isoformat()), future)
        naive = (datetime.now(timezone.utc) + timedelta(days=1)).replace(tzinfo=None, microsecond=0)
        self.assertEqual(models.schedule_arg(naive.isoformat()), naive.replace(tzinfo=timezone.utc))

    # ported from client/tests/test_schedule.py::ScheduleArg.test_rejects
    def test_rejects(self):
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        for bad in (past, "+10s", "tomorrow", "+400d"):
            with self.subTest(bad=bad):
                with self.assertRaises(Exception):
                    models.schedule_arg(bad)

    # ported from client/tests/test_schedule.py::RepeatRules.test_periods_match_telegram
    def test_periods_match_telegram(self):
        self.assertEqual(
            sorted(models.REPEAT_PERIODS.values()),
            [86400, 604800, 1209600, 2592000, 7862400, 15724800, 31536000],
        )

    def test_schedule_label(self):
        self.assertIsNone(models.schedule_label(None))
        self.assertEqual(models.schedule_label(models.WHEN_ONLINE), "when the recipient is online")
        dt = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
        self.assertEqual(models.schedule_label(dt), dt.isoformat())


class RichTextAndUsernameTest(unittest.TestCase):
    # ported from client/tests/test_qa_fixes.py::RichText.test_plain_text_of_blocks
    def test_plain_text_of_blocks(self):
        self.assertEqual(
            models.rich_plain(BLOCKS),
            "Report\nTotal 42, a^2\n[x] Done\n- Plain\nA | B\nE = mc^2\nMore\nHidden\nClip",
        )

    # ported from client/tests/test_qa_fixes.py::RichText.test_message_text_prefers_raw_text
    def test_message_text_prefers_raw_text(self):
        rich = SimpleNamespace(blocks=[SimpleNamespace(to_dict=lambda: BLOCKS[0])])
        self.assertEqual(
            models.message_text(SimpleNamespace(raw_text="", rich_message=rich)),
            "Report",
        )
        self.assertEqual(
            models.message_text(SimpleNamespace(raw_text="hi", rich_message=rich)),
            "hi",
        )
        self.assertEqual(
            models.message_text(SimpleNamespace(raw_text="", rich_message=None)),
            "",
        )

    # ported from client/tests/test_qa_fixes.py::RichText.test_username_of_collectible_names
    def test_username_of_collectible_names(self):
        u = SimpleNamespace(
            username=None,
            usernames=[
                SimpleNamespace(username="old", active=False),
                SimpleNamespace(username="durov", active=True),
            ],
        )
        self.assertEqual(models.username_of(u), "durov")
        self.assertEqual(models.username_of(SimpleNamespace(username="x")), "x")
        self.assertIsNone(models.username_of(SimpleNamespace()))


class PickButtonTest(unittest.TestCase):
    def _msg(self):
        b00 = SimpleNamespace(text="Confirm")
        b01 = SimpleNamespace(text="Confirm Order")
        b10 = SimpleNamespace(text="Cancel")
        return SimpleNamespace(
            reply_markup=SimpleNamespace(
                rows=[
                    SimpleNamespace(buttons=[b00, b01]),
                    SimpleNamespace(buttons=[b10]),
                ]
            )
        )

    def test_pick_by_position(self):
        row, col, btn = models.pick_button(self._msg(), position=(1, 0))
        self.assertEqual((row, col, btn.text), (1, 0, "Cancel"))

    def test_pick_by_exact_text(self):
        row, col, btn = models.pick_button(self._msg(), text="Confirm")
        self.assertEqual((row, col, btn.text), (0, 0, "Confirm"))

    def test_pick_by_partial_match(self):
        row, col, btn = models.pick_button(self._msg(), text="order")
        self.assertEqual((row, col, btn.text), (0, 1, "Confirm Order"))

    def test_pick_ambiguous_raises_user_error(self):
        with self.assertRaises(UserError):
            models.pick_button(self._msg(), text="conf")

    def test_pick_no_buttons_raises_user_error(self):
        with self.assertRaises(UserError):
            models.pick_button(SimpleNamespace(reply_markup=None), text="Confirm")


if __name__ == "__main__":
    unittest.main()
