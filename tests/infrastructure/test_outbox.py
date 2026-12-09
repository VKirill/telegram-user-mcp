"""Unit tests for infrastructure.outbox."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.outbox import (
    MAX_FILE_BYTES,
    download_dir,
    outbox_base,
    outbox_file,
    outbox_path,
    purge_outbox,
    ttl_seconds,
)


class TestOutbox(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.outbox = self.root / "outbox"

    def test_ttl_seconds_default_and_override(self) -> None:
        self.assertEqual(ttl_seconds({}), 72 * 3600)
        self.assertEqual(ttl_seconds({"TG_OUTBOX_TTL_HOURS": "1.5"}), 1.5 * 3600)

    def test_outbox_path_rejects_traversal_and_symlink_escape(self) -> None:
        base = outbox_base(self.outbox)
        (base / "ok.txt").write_text("hi", encoding="utf-8")
        outside = self.root / "secret.txt"
        outside.write_text("secret", encoding="utf-8")
        (base / "link.txt").symlink_to(outside)

        self.assertEqual(outbox_path(self.outbox, "ok.txt"), base / "ok.txt")
        self.assertIsNone(outbox_path(self.outbox, ""))
        self.assertIsNone(outbox_path(self.outbox, "/"))
        self.assertIsNone(outbox_path(self.outbox, "../secret.txt"))
        self.assertIsNone(outbox_path(self.outbox, "%2e%2e/secret.txt"))
        self.assertIsNone(outbox_path(self.outbox, "a\x00b"))
        self.assertIsNone(outbox_path(self.outbox, "link.txt"))

    def test_purge_outbox_respects_keep_predicate_and_ttl(self) -> None:
        base = outbox_base(self.outbox)
        old_file = base / "old.txt"
        old_file.write_text("old", encoding="utf-8")
        kept_dir = base / "exports" / "job1"
        kept_dir.mkdir(parents=True)
        kept_file = kept_dir / "progress.json"
        kept_file.write_text("{}", encoding="utf-8")

        now = time.time()
        old_mtime = now - 1000
        os.utime(old_file, (old_mtime, old_mtime))
        os.utime(kept_file, (old_mtime, old_mtime))
        os.utime(kept_dir, (old_mtime, old_mtime))

        self.assertEqual(purge_outbox(self.outbox, 0, now=now), 0)
        self.assertTrue(old_file.exists())

        removed = purge_outbox(
            self.outbox,
            60,
            keep=lambda p: p == kept_dir or kept_dir in p.parents,
            now=now,
        )
        self.assertEqual(removed, 1)
        self.assertFalse(old_file.exists())
        self.assertTrue(kept_file.exists())

    def test_download_dir_creates_unique_dirs_inside_outbox(self) -> None:
        base = outbox_base(self.outbox)
        d1 = download_dir(self.outbox)
        d2 = download_dir(self.outbox)
        self.assertNotEqual(d1, d2)
        self.assertTrue(d1.is_dir())
        self.assertEqual(d1.parent, base / "downloads")

    def test_outbox_file_validation(self) -> None:
        base = outbox_base(self.outbox)
        valid = base / "doc.txt"
        valid.write_text("hello", encoding="utf-8")
        self.assertEqual(outbox_file(self.outbox, "doc.txt"), valid)

        empty = base / "empty.txt"
        empty.write_text("", encoding="utf-8")
        with self.assertRaises(UserError) as ctx_empty:
            outbox_file(self.outbox, "empty.txt")
        self.assertIn("File is empty: empty.txt", str(ctx_empty.exception))

        with self.assertRaises(UserError) as ctx_missing:
            outbox_file(self.outbox, "missing.txt")
        self.assertIn("File not found in the outbox: missing.txt", str(ctx_missing.exception))

        with self.assertRaises(UserError) as ctx_escape:
            outbox_file(self.outbox, "../outside.txt")
        self.assertIn("Files must be inside the outbox", str(ctx_escape.exception))

        with mock.patch("telegram_user_mcp.infrastructure.outbox.MAX_FILE_BYTES", 2):
            with self.assertRaises(UserError) as ctx_big:
                outbox_file(self.outbox, "doc.txt")
        self.assertIn("exceeds the 2000 MiB Telegram limit", str(ctx_big.exception))


if __name__ == "__main__":
    unittest.main()
