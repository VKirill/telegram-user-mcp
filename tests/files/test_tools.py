"""Unit tests for files MCP tool declarations."""
# ported from tests/test_mcp.py
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from telegram_user_mcp.files.tools import _download_urls, tools
from telegram_user_mcp.infrastructure.client_process import ClientRunner, ToolContext
from telegram_user_mcp.infrastructure.config import ServerConfig


def _make_ctx(tmp: Path, local: bool = False) -> ToolContext:
    cfg = ServerConfig(
        root=tmp,
        account="main",
        script=tmp / "client" / "tg.py",
        python=Path("python3"),
        private_dir=tmp / "accounts" / "main" / "private",
        timeout=60,
        outbox_dir=tmp / "outbox",
        host="127.0.0.1",
        port="12020",
        public_url="http://server:12020",
        files_url="http://server:12020/files",
        token_hint="token in .env",
    )
    return ToolContext(config=cfg, runner=ClientRunner(cfg), local=local)


class FilesToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.ctx = _make_ctx(self.tmp, local=False)
        self.by_name = {spec.name: spec for spec in tools(self.ctx)}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ported from tests/test_mcp.py::Tools.test_tool_names
    def test_tool_names(self) -> None:
        self.assertEqual(set(self.by_name), {"telegram_download", "telegram_send_file"})

    # ported from tests/test_mcp.py::Tools.test_download_uses_output_inside_outbox
    def test_download_uses_output_inside_outbox(self) -> None:
        dl = self.by_name["telegram_download"]
        assert dl.argv is not None
        a = dl.argv({"target": "https://t.me/x/5", "album": True})
        self.assertEqual(a[:3], ["download", "https://t.me/x/5", "--output"])
        self.assertTrue(a[3].startswith(str(self.ctx.config.outbox_dir.resolve()) + os.sep))
        self.assertIn("--album", a)
        self.assertNotIn("--dest", a)
        self.assertNotEqual(a[3], dl.argv({"target": "@x"})[3])

    # ported from tests/test_mcp.py::Tools.test_send_file_argv
    def test_send_file_argv(self) -> None:
        sf = self.by_name["telegram_send_file"]
        assert sf.argv is not None
        self.assertEqual(
            sf.argv({"target": "@v", "files": ["a.mp4", "b.mp4"], "caption": "c", "delete_after": True, "execute": True}),
            ["send", "@v", "--file", "a.mp4", "--file", "b.mp4", "--text", "c", "--delete-after", "--execute"],
        )
        self.assertEqual(
            sf.argv({"target": "@v", "files": ["a.mp4"], "at": "online", "protect": True}),
            ["send", "@v", "--file", "a.mp4", "--at", "online", "--protect"],
        )

    # ported from tests/test_mcp.py::Tools.test_download_urls_only_inside_outbox
    def test_download_urls_only_inside_outbox(self) -> None:
        inside = self.ctx.config.outbox_dir / "downloads" / "j" / "d" / "media.mp4"
        inside.parent.mkdir(parents=True, exist_ok=True)
        text = "\n".join(
            [
                json.dumps({"id": 1, "downloaded_to": str(inside)}),
                json.dumps({"id": 2, "downloaded_to": "/etc/passwd"}),
                "not json",
            ]
        )
        out = _download_urls(text, self.ctx).splitlines()
        self.assertEqual(json.loads(out[0])["download_url"], "http://server:12020/files/downloads/j/d/media.mp4")
        self.assertNotIn("download_url", json.loads(out[1]))
        self.assertEqual(out[2], "not json")

    def test_local_descriptions_replace_http_text(self) -> None:
        for name in ("telegram_download", "telegram_send_file"):
            pub_http = self.by_name[name].public(local=False)["description"]
            pub_local = self.by_name[name].public(local=True)["description"]
            self.assertNotEqual(pub_http, pub_local)
            self.assertNotIn("download_url", pub_local)


if __name__ == "__main__":
    unittest.main()
