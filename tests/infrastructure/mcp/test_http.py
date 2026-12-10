"""Tests for the MCP HTTP transport and outbox file exchange."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from telegram_user_mcp.export.tools import is_active_job
from telegram_user_mcp.infrastructure.mcp.http import Server, make_handler
from telegram_user_mcp.infrastructure.outbox import purge_outbox
from telegram_user_mcp.server_app import build_app


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.outbox = Path(self.tmp.name)
        self.ttl_seconds = 3600.0
        self.app = build_app(local=False)
        handler = make_handler(
            app=self.app,
            outbox=self.outbox,
            token="secret-token",
            ttl_seconds=self.ttl_seconds,
            keep=is_active_job,
        )
        self.server = Server(("127.0.0.1", 0), handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def req(self, method, path, data=None, token="secret-token"):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if isinstance(data, dict):
            data = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    # ported from tests/test_http.py::HTTP.test_health_is_open_and_empty
    def test_health_is_open_and_empty(self):
        self.assertEqual(self.req("GET", "/health", token=None), (200, b'{"ok": true}'))

    # ported from tests/test_http.py::HTTP.test_everything_else_needs_token
    def test_everything_else_needs_token(self):
        for method, path, data in (
            ("POST", "/", {"jsonrpc": "2.0", "id": 1, "method": "ping"}),
            ("PUT", "/files/a.txt", b"hi"),
            ("GET", "/files/a.txt", None),
        ):
            status, _ = self.req(method, path, data, token=None)
            self.assertEqual(status, 401)
            status, _ = self.req(method, path, data, token="wrong")
            self.assertEqual(status, 401)

    # ported from tests/test_http.py::HTTP.test_mcp_tools_list
    def test_mcp_tools_list(self):
        status, body = self.req("POST", "/", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(status, 200)
        names = {t["name"] for t in json.loads(body)["result"]["tools"]}
        self.assertIn("telegram_send_file", names)
        self.assertIn("telegram_rich_send", names)

    # ported from tests/test_http.py::HTTP.test_upload_download_delete
    def test_upload_download_delete(self):
        status, body = self.req("PUT", "/files/note.txt", b"hello")
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["send_with"], {"tool": "telegram_send_file", "files": ["note.txt"]})
        self.assertEqual(self.req("PUT", "/files/note.txt", b"again")[0], 409)
        self.assertEqual(self.req("PUT", "/files/note.txt?overwrite=1", b"again")[0], 201)
        self.assertEqual(self.req("GET", "/files/note.txt"), (200, b"again"))
        self.assertEqual(self.req("DELETE", "/files/note.txt")[0], 200)
        self.assertEqual(self.req("GET", "/files/note.txt")[0], 404)

    # ported from tests/test_http.py::HTTP.test_no_escape_from_outbox
    def test_no_escape_from_outbox(self):
        for bad in ("/files/../tg_mcp.py", "/files/%2e%2e/tg_mcp.py", "/files/sub/dir.txt"):
            self.assertEqual(self.req("PUT", bad, b"x")[0], 400)
            self.assertEqual(self.req("GET", bad)[0], 404)
        outside = Path(self.tmp.name).parent / "outside.txt"
        outside.write_text("secret")
        try:
            (self.outbox / "link.txt").symlink_to(outside)
            self.assertEqual(self.req("GET", "/files/link.txt")[0], 404)
        finally:
            outside.unlink(missing_ok=True)

    # ported from tests/test_http.py::HTTP.test_empty_upload_rejected
    def test_empty_upload_rejected(self):
        self.assertEqual(self.req("PUT", "/files/empty.txt", b"")[0], 400)

    # ported from tests/test_http.py::HTTP.test_purge_removes_old_files_only
    def test_purge_removes_old_files_only(self):
        old_dir = self.outbox / "downloads" / "old-run"
        old_dir.mkdir(parents=True)
        old = old_dir / "old.txt"
        old.write_bytes(b"1")
        fresh = self.outbox / "fresh.txt"
        fresh.write_bytes(b"2")
        stale = time.time() - 7200
        os.utime(old, (stale, stale))
        os.utime(old_dir, (stale, stale))
        empty_fresh = self.outbox / "downloads" / "starting-now"
        empty_fresh.mkdir()

        purge_outbox(self.outbox, self.ttl_seconds, keep=is_active_job)

        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertTrue(empty_fresh.exists())

    # ported from tests/test_http.py::HTTP.test_purge_keeps_running_export
    def test_purge_keeps_running_export(self):
        job = self.outbox / "exports" / "running"
        media = job / "media"
        media.mkdir(parents=True)
        old_attachment = media / "1.jpg"
        old_attachment.write_bytes(b"jpg")
        stale = time.time() - 7200
        os.utime(old_attachment, (stale, stale))
        (job / "progress.json").write_text("{}")

        purge_outbox(self.outbox, self.ttl_seconds, keep=is_active_job)
        self.assertTrue(old_attachment.exists())


if __name__ == "__main__":
    unittest.main()
