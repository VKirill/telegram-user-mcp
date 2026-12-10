"""Unit tests for export models."""
from __future__ import annotations

import argparse
import unittest

from telegram_user_mcp.export.models import EXPORT_FORMAT, MEDIA_KINDS, media_filter


class ExportModelsTest(unittest.TestCase):
    def test_export_format_constant(self) -> None:
        self.assertEqual(EXPORT_FORMAT, "telegram-user-mcp/export-1")

    def test_media_filter_all_and_none(self) -> None:
        self.assertEqual(media_filter("all"), set(MEDIA_KINDS))
        self.assertEqual(media_filter(None), set(MEDIA_KINDS))
        self.assertEqual(media_filter("none"), set())

    def test_media_filter_subset_and_invalid(self) -> None:
        self.assertEqual(media_filter("photo, video"), {"photo", "video"})
        with self.assertRaises(argparse.ArgumentTypeError):
            media_filter("photo,exe")
