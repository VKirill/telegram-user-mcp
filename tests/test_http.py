import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp()
os.environ.setdefault("TG_OUTBOX", os.path.join(TMP, "outbox"))

import tg_mcp_http as srv  # noqa: E402

TOKEN = "test-token-123"


class HTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        srv.Handler.token = TOKEN
        cls.server = srv.Server(("127.0.0.1", 0), srv.Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        (Path(TMP) / "secret.txt").write_text("private")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def req(self, method, path, body=None, auth=True, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if auth:
            h["Authorization"] = f"Bearer {TOKEN}"
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def test_health_is_open_and_empty(self):
        self.assertEqual(self.req("GET", "/health", auth=False), (200, b'{"ok": true}'))

    def test_everything_else_needs_token(self):
        rpc = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(self.req("POST", "/", rpc, auth=False)[0], 401)
        self.assertEqual(self.req("POST", "/", rpc, auth=False, headers={"Authorization": "Bearer wrong"})[0], 401)
        self.assertEqual(self.req("PUT", "/files/a.txt", b"x", auth=False)[0], 401)
        self.assertEqual(self.req("GET", "/files/a.txt", auth=False)[0], 401)
        self.assertEqual(self.req("DELETE", "/files/a.txt", auth=False)[0], 401)

    def test_mcp_tools_list(self):
        status, data = self.req("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/list"}))
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(data)["result"]["tools"]), 11)
        status, _ = self.req("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(status, 202)

    def test_upload_download_delete(self):
        status, data = self.req("PUT", "/files/clip.mp4", b"video-bytes")
        self.assertEqual(status, 201, data)
        self.assertEqual(json.loads(data)["size"], 11)
        self.assertEqual(self.req("PUT", "/files/clip.mp4", b"again")[0], 409)
        self.assertEqual(self.req("PUT", "/files/clip.mp4?overwrite=1", b"again")[0], 201)
        self.assertEqual(self.req("GET", "/files/clip.mp4"), (200, b"again"))
        self.assertEqual(self.req("DELETE", "/files/clip.mp4")[0], 200)
        self.assertEqual(self.req("GET", "/files/clip.mp4")[0], 404)

    def test_no_escape_from_outbox(self):
        for name in ("../secret.txt", "..%2Fsecret.txt", ".hidden", "a/b.txt", "%2e%2e/secret.txt", ""):
            with self.subTest(name=name):
                self.assertIn(self.req("PUT", "/files/" + name, b"x")[0], (400, 404))
        for path in ("/files/../secret.txt", "/files/..%2Fsecret.txt", "/files/%2e%2e/secret.txt"):
            with self.subTest(path=path):
                self.assertEqual(self.req("GET", path)[0], 404)
        link = srv.outbox_base() / "link.txt"
        link.symlink_to(Path(TMP) / "secret.txt")
        self.assertEqual(self.req("GET", "/files/link.txt")[0], 404)
        self.assertEqual(self.req("DELETE", "/files/../secret.txt")[0], 404)
        self.assertTrue((Path(TMP) / "secret.txt").exists())

    def test_empty_upload_rejected(self):
        self.assertEqual(self.req("PUT", "/files/empty.txt", b"")[0], 400)

    def test_purge_removes_old_files_only(self):
        base = srv.outbox_base()
        old = base / "downloads" / "job" / "old.bin"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"1")
        fresh = base / "fresh.bin"
        fresh.write_bytes(b"2")
        empty_old = base / "downloads" / "stale"
        empty_old.mkdir()
        empty_new = base / "downloads" / "just-created"
        empty_new.mkdir()
        past = time.time() - srv.TTL_SECONDS - 10
        os.utime(old, (past, past))
        os.utime(empty_old, (past, past))
        srv.purge_outbox()
        self.assertFalse(old.exists())
        self.assertFalse(empty_old.exists())
        self.assertTrue(empty_new.exists())  # a new job folder may still be filling up
        self.assertTrue(fresh.exists())

    def test_purge_keeps_running_export(self):
        base = srv.outbox_base()
        job = base / "exports" / "20260101-000000-abcdef"
        (job / "files" / "photo").mkdir(parents=True)
        early = job / "files" / "photo" / "1_a.jpg"
        early.write_bytes(b"x")
        (job / "progress.json").write_text("{}")
        past = time.time() - srv.TTL_SECONDS - 10
        os.utime(early, (past, past))
        srv.purge_outbox()
        self.assertTrue(early.exists())
        os.utime(job / "progress.json", (past, past))
        srv.purge_outbox()
        self.assertFalse(early.exists())


if __name__ == "__main__":
    unittest.main()
