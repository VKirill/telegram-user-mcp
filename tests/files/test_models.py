"""Tests for files.models."""
from __future__ import annotations

import unittest

from telegram_user_mcp.files.models import (
    MAX_ALBUM,
    MAX_FILE_BYTES,
    check_url,
    safe_name,
    validate_reply_to,
    validate_send_media_flags,
)
from telegram_user_mcp.infrastructure.errors import UserError


class FilesModelsTests(unittest.TestCase):
    def test_constants(self) -> None:
        self.assertEqual(MAX_FILE_BYTES, 2000 * 1024 * 1024)
        self.assertEqual(MAX_ALBUM, 10)

    def test_check_url_accepts_http_and_https(self) -> None:
        self.assertEqual(check_url("https://example.com/a.mp4"), "https://example.com/a.mp4")
        self.assertEqual(check_url("http://example.com/file"), "http://example.com/file")

    def test_check_url_rejects_other_schemes_or_missing_host(self) -> None:
        for bad in ("file:///etc/passwd", "ftp://example.com/a", "https:///nohost", "not-a-url"):
            with self.subTest(bad=bad):
                with self.assertRaises(UserError):
                    check_url(bad)

    def test_safe_name_sanitizes_and_falls_back(self) -> None:
        self.assertEqual(safe_name("hello world!.txt", "fallback"), "hello_world_.txt")
        self.assertEqual(safe_name("...___...", "fallback"), "fallback")
        self.assertEqual(safe_name(None, "fallback"), "fallback")
        long_name = "a" * 200 + ".txt"
        self.assertLessEqual(len(safe_name(long_name, "fallback")), 120)

    def test_validate_reply_to(self) -> None:
        self.assertIsNone(validate_reply_to(None))
        self.assertEqual(validate_reply_to(1), 1)
        self.assertEqual(validate_reply_to(999), 999)
        for bad in (0, -1, True, False, "42", 1.5):
            with self.subTest(bad=bad):
                with self.assertRaises(UserError):
                    validate_reply_to(bad)

    def test_validate_send_media_flags(self) -> None:
        validate_send_media_flags(count=1, video_note=True)
        cases = [
            dict(count=1, video_note=True, voice=True),
            dict(count=1, video_note=True, as_document=True),
            dict(count=0, video_note=True),
            dict(count=2, video_note=True),
        ]
        for kw in cases:
            with self.subTest(kw=kw):
                with self.assertRaises(UserError):
                    validate_send_media_flags(**kw)


if __name__ == "__main__":
    unittest.main()
