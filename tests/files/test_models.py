"""Tests for files.models."""
from __future__ import annotations

import unittest

from telegram_user_mcp.files.models import MAX_ALBUM, MAX_FILE_BYTES, check_url, safe_name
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


if __name__ == "__main__":
    unittest.main()
