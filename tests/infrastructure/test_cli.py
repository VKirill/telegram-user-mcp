import argparse
import unittest
from datetime import datetime, timezone

from telegram_user_mcp.infrastructure.cli import (
    DONE,
    CommandSpec,
    date_arg,
    position_arg,
    positive,
    wait_arg,
)


class TestCliValidators(unittest.TestCase):
    def test_date_arg_iso_and_z_and_invalid(self):
        # ported from client/tests/test_tg.py::test_read_and_export_date_args
        self.assertEqual(date_arg("2026-09-01"), datetime(2026, 9, 1, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(
            date_arg("2026-09-01T12:00:00Z"),
            datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            date_arg("2026-09-01T02:00:00+02:00"),
            datetime(2026, 9, 1, 0, 0, tzinfo=timezone.utc),
        )
        with self.assertRaises(argparse.ArgumentTypeError):
            date_arg("not-a-date")

    def test_positive(self):
        self.assertEqual(positive("1"), 1)
        self.assertEqual(positive("42"), 42)
        with self.assertRaises(argparse.ArgumentTypeError):
            positive("0")

    def test_position_arg(self):
        self.assertEqual(position_arg("0,1"), (0, 1))
        self.assertEqual(position_arg(" 2 , 3 "), (2, 3))
        with self.assertRaises(argparse.ArgumentTypeError):
            position_arg("0")
        with self.assertRaises(argparse.ArgumentTypeError):
            position_arg("a,1")

    def test_wait_arg(self):
        self.assertEqual(wait_arg("0"), 0.0)
        self.assertEqual(wait_arg("30"), 30.0)
        with self.assertRaises(argparse.ArgumentTypeError):
            wait_arg("30.1")
        with self.assertRaises(argparse.ArgumentTypeError):
            wait_arg("-1")

    def test_command_spec_and_done_sentinel(self):
        spec = CommandSpec(name="me", flow="account", run=lambda *_: DONE)
        self.assertEqual(spec.name, "me")
        self.assertTrue(spec.lock)
        self.assertFalse(spec.receive_updates)
        self.assertIsNotNone(DONE)


if __name__ == "__main__":
    unittest.main()
