"""Unit tests for files MCP tool declarations."""
# ported from tests/test_mcp.py
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from telegram_user_mcp.files.commands import register
from telegram_user_mcp.files.tools import _download_urls, tools
from telegram_user_mcp.infrastructure.client_process import ClientRunner, ToolContext
from telegram_user_mcp.infrastructure.config import ServerConfig, WebhookConfig
from telegram_user_mcp.infrastructure.logging import configure_logging
from telegram_user_mcp.infrastructure.webhooks import verify_signature
from telegram_user_mcp.server_app import ServerApp


def _make_ctx(
    tmp: Path,
    local: bool = False,
    webhook: WebhookConfig | None = None,
) -> ToolContext:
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
        webhook=webhook or WebhookConfig(),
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
        self.assertEqual(
            sf.argv({"target": "@v", "files": ["circle.mp4"], "video_note": True, "reply_to": 42}),
            ["send", "@v", "--file", "circle.mp4", "--video-note", "--reply-to", "42"],
        )
        self.assertEqual(
            sf.argv({"target": "@v", "files": ["circle.mp4"], "reply_to": 0}),
            ["send", "@v", "--file", "circle.mp4", "--reply-to", "0"],
        )
        props = sf.input_schema["properties"]
        self.assertEqual(props["video_note"]["type"], "boolean")
        self.assertEqual(props["reply_to"]["type"], "integer")

    def test_send_cli_flags_video_note_and_reply_to(self) -> None:
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="command")
        register(sub)
        ns = parser.parse_args(["send", "@v", "--file", "circle.mp4", "--video-note", "--reply-to", "42"])
        self.assertTrue(ns.video_note)
        self.assertEqual(ns.reply_to, 42)
        for bad in ("0", "-1"):
            with self.subTest(bad=bad):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        parser.parse_args(["send", "@v", "--file", "circle.mp4", "--reply-to", bad])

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

    def test_download_webhook_url_rejected_before_running_client(self) -> None:
        ctx = _make_ctx(self.tmp, webhook=WebhookConfig(allow_hosts=("hooks.example.com",)))
        dl = {spec.name: spec for spec in tools(ctx)}["telegram_download"]
        self.assertEqual(dl.input_schema["properties"]["webhook_url"]["type"], "string")

        log_buf = io.StringIO()
        configure_logging(default_level="INFO", stream=log_buf, environ={"TG_LOG_LEVEL": "INFO"})
        with patch.object(ctx.runner, "run") as run_mock:
            with self.assertRaises(ValueError):
                dl.handler({"target": "@chat", "webhook_url": "https://evil.example.com/dl?token=QUERY_SECRET"}, ctx)
            run_mock.assert_not_called()

        app = ServerApp(ctx.config, runner=ctx.runner)
        with patch.object(ctx.runner, "run") as run_mock:
            res = app.call_tool(
                "telegram_download",
                {"target": "@chat", "webhook_url": "https://evil.example.com/dl?token=QUERY_SECRET"},
            )
            run_mock.assert_not_called()
        self.assertTrue(res is not None and res.startswith("Error:"))
        self.assertFalse((ctx.config.outbox_dir / "downloads").exists())
        self.assertIn("WARNING telegram_user_mcp.files.tools:", log_buf.getvalue())
        self.assertNotIn("QUERY_SECRET", log_buf.getvalue())

    def test_download_webhook_delivers_metadata_only_and_appends_summary_line(self) -> None:
        history_file = self.tmp / "accounts" / "main" / "private" / "webhook-deliveries.jsonl"
        ctx = _make_ctx(
            self.tmp,
            local=False,
            webhook=WebhookConfig(
                allow_hosts=("hooks.example.com",),
                secret="HMAC_SECRET_DL",
                retries=1,
                history_file=history_file,
            ),
        )
        inside = ctx.config.outbox_dir / "downloads" / "dl-1" / "report.pdf"
        inside.parent.mkdir(parents=True, exist_ok=True)
        runner_stdout = "\n".join(
            [
                json.dumps(
                    {
                        "id": 10,
                        "chat_id": 99,
                        "text": "PRIVATE_MESSAGE_BODY",
                        "file": {"name": "report.pdf", "size": 321},
                        "downloaded_to": str(inside),
                        "downloaded_bytes": 321,
                    }
                ),
                json.dumps({"inspected": 1, "downloaded": 1, "note": None}),
            ]
        )

        captured: dict[str, object] = {}

        def fake_transport(url, body, headers, timeout):
            captured["url"] = url
            captured["body"] = body
            captured["headers"] = dict(headers)
            return 200, b"ok"

        log_buf = io.StringIO()
        configure_logging(default_level="DEBUG", stream=log_buf, environ={"TG_LOG_LEVEL": "DEBUG"})
        app = ServerApp(ctx.config, local=False, runner=ctx.runner)
        with (
            patch.object(ctx.runner, "run", return_value=runner_stdout) as run_mock,
            patch("telegram_user_mcp.infrastructure.webhooks._default_transport", side_effect=fake_transport),
        ):
            out = app.call_tool(
                "telegram_download",
                {"target": "@chat", "webhook_url": "https://hooks.example.com/dl?token=QUERY_SECRET_DL"},
            )
            run_mock.assert_called_once()

        assert out is not None
        lines = out.splitlines()
        self.assertEqual(len(lines), 3)
        delivery_line = json.loads(lines[-1])
        self.assertTrue(delivery_line["webhook_delivery"]["ok"])
        self.assertEqual(delivery_line["webhook_delivery"]["event"], "download.completed")
        self.assertEqual(delivery_line["webhook_delivery"]["target_path"], "/dl")

        headers = captured["headers"]
        assert isinstance(headers, dict)
        self.assertEqual(headers["X-Telegram-MCP-Event"], "download.completed")
        body = captured["body"]
        assert isinstance(body, bytes)
        self.assertTrue(verify_signature(body, "HMAC_SECRET_DL", headers["X-Telegram-MCP-Signature-256"]))
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["files"][0]["name"], "report.pdf")
        self.assertEqual(payload["files"][0]["size"], 321)
        self.assertEqual(
            payload["files"][0]["download_url"],
            "http://server:12020/files/downloads/dl-1/report.pdf",
        )
        self.assertNotIn("PRIVATE_MESSAGE_BODY", body.decode("utf-8"))
        self.assertTrue(history_file.exists())
        history_text = history_file.read_text(encoding="utf-8")
        logs = log_buf.getvalue()
        self.assertIn("INFO telegram_user_mcp.files.tools:", logs)
        for sensitive in ("QUERY_SECRET_DL", "HMAC_SECRET_DL", "PRIVATE_MESSAGE_BODY"):
            self.assertNotIn(sensitive, logs)
            self.assertNotIn(sensitive, history_text)

    def test_download_webhook_skipped_on_runner_error(self) -> None:
        ctx = _make_ctx(self.tmp, webhook=WebhookConfig(allow_hosts=("hooks.example.com",)))
        app = ServerApp(ctx.config, runner=ctx.runner)
        with (
            patch.object(ctx.runner, "run", return_value="Error (exit 1): failed"),
            patch("telegram_user_mcp.files.tools.deliver_webhook") as deliver_mock,
        ):
            out = app.call_tool(
                "telegram_download",
                {"target": "@chat", "webhook_url": "https://hooks.example.com/dl"},
            )
            deliver_mock.assert_not_called()
        self.assertEqual(out, "Error (exit 1): failed")


if __name__ == "__main__":
    unittest.main()
