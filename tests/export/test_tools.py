"""Unit tests for export MCP tool declarations and ExportJobs."""
# ported from tests/test_export_jobs.py and tg_mcp_http.py
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from telegram_user_mcp.export.models import JOB_RE
from telegram_user_mcp.export.tools import is_active_job, tools
from telegram_user_mcp.infrastructure.client_process import ClientRunner, ToolContext
from telegram_user_mcp.infrastructure.config import ServerConfig, WebhookConfig
from telegram_user_mcp.infrastructure.logging import configure_logging
from telegram_user_mcp.server_app import ServerApp

FAKE_OK = textwrap.dedent("""
    import json, os, sys
    job = sys.argv[sys.argv.index("--job-dir") + 1]
    open(os.path.join(job, "result.json"), "w").write('{"messages": []}')
    json.dump({"job": os.path.basename(job), "status": "done", "pid": os.getpid(), "messages": 3,
               "result": "result.json", "archive": "export.zip", "argv": sys.argv[1:]},
              open(os.path.join(job, "progress.json"), "w"))
""")
FAKE_FAIL = 'import sys; print("{\\"error\\": \\"UserError\\", \\"detail\\": \\"No such chat\\"}"); sys.exit(1)'


class ExportToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.script = self.tmp / "fake.py"
        self.ctx = self._make_ctx(self.script)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_ctx(
        self,
        script: Path,
        local: bool = False,
        webhook: WebhookConfig | None = None,
    ) -> ToolContext:
        cfg = ServerConfig(
            root=self.tmp,
            account="main",
            script=script,
            python=Path(sys.executable),
            private_dir=self.tmp / "accounts" / "main" / "private",
            timeout=60,
            outbox_dir=self.tmp / "outbox",
            host="127.0.0.1",
            port="12020",
            public_url="http://server:12020",
            files_url="http://server:12020/files",
            token_hint="token in .env",
            webhook=webhook or WebhookConfig(),
        )
        return ToolContext(config=cfg, runner=ClientRunner(cfg), local=local)

    def _fake(self, code: str) -> dict[str, object]:
        self.script.write_text(code, encoding="utf-8")
        return {spec.name: spec for spec in tools(self.ctx)}

    # ported from tests/test_export_jobs.py::ExportJobs.test_start_then_status_gives_urls
    def test_start_then_status_gives_urls(self) -> None:
        by_name = self._fake(FAKE_OK)
        started = json.loads(
            by_name["telegram_export"].handler(
                {"target": "@chat", "media": "photo,video", "max_file_mb": 50, "after": "2026-01-01"},
                self.ctx,
            )
        )
        job = started["job"]
        self.assertRegex(job, JOB_RE.pattern)
        state = {}
        for _ in range(20):
            state = json.loads(by_name["telegram_export_status"].handler({"job": job}, self.ctx))
            if state["status"] == "done":
                break
            time.sleep(0.1)
        self.assertEqual(state["status"], "done")
        self.assertNotIn("pid", state)
        self.assertTrue(state["archive_url"].endswith(f"/files/exports/{job}/export.zip"))
        self.assertTrue(state["result_url"].endswith(f"/files/exports/{job}/result.json"))
        self.assertEqual(state["argv"][:2], ["export", "@chat"])
        self.assertIn("--max-file-mb", state["argv"])
        listing = json.loads(by_name["telegram_export_status"].handler({}, self.ctx))
        self.assertIn(job, [j["job"] for j in listing["jobs"]])

    # ported from tests/test_export_jobs.py::ExportJobs.test_quick_failure_is_reported
    def test_quick_failure_is_reported(self) -> None:
        by_name = self._fake(FAKE_FAIL)
        res = json.loads(by_name["telegram_export"].handler({"target": "@nope"}, self.ctx))
        self.assertEqual(res["status"], "failed")
        self.assertIn("No such chat", res["error"])

    # ported from tests/test_export_jobs.py::ExportJobs.test_dead_running_job_is_interrupted
    def test_dead_running_job_is_interrupted(self) -> None:
        by_name = self._fake(FAKE_OK)
        job = "20260101-000000-abcdef"
        d = self.ctx.config.outbox_dir / "exports" / job
        d.mkdir(parents=True, exist_ok=True)
        (d / "progress.json").write_text(
            json.dumps({"job": job, "status": "running", "pid": 2**22 + 12345}),
            encoding="utf-8",
        )
        state = json.loads(by_name["telegram_export_status"].handler({"job": job}, self.ctx))
        self.assertEqual(state["status"], "interrupted")

    def test_old_job_status_omits_private_delivery_path(self) -> None:
        by_name = self._fake(FAKE_OK)
        job = "20260101-000000-abcdef"
        directory = self.ctx.config.outbox_dir / "exports" / job
        directory.mkdir(parents=True)
        (directory / "progress.json").write_text(json.dumps({
            "status": "done", "webhook_delivery": {"ok": True, "target_path": "/x/key"},
        }))
        status = json.loads(by_name["telegram_export_status"].handler({"job": job}, self.ctx))
        self.assertTrue(status["webhook_delivery"]["ok"])
        self.assertNotIn("/x/key", json.dumps(status))

    # ported from tests/test_export_jobs.py::ExportJobs.test_bad_job_ids
    def test_bad_job_ids(self) -> None:
        by_name = self._fake(FAKE_OK)
        for job in ("../../etc", "x", "", None):
            with self.subTest(job=job):
                self.assertIn("error", json.loads(by_name["telegram_export_cancel"].handler({"job": job}, self.ctx)))
                if job:
                    self.assertIn(
                        "error", json.loads(by_name["telegram_export_status"].handler({"job": job}, self.ctx))
                    )

    def test_missing_target_schema(self) -> None:
        by_name = self._fake(FAKE_OK)
        self.assertEqual(by_name["telegram_export"].input_schema["required"], ["target"])

    def test_is_active_job(self) -> None:
        exports = self.tmp / "outbox" / "exports"
        active_job = exports / "20260101-000000-abcdef"
        stale_job = exports / "20260101-000000-123456"
        (active_job / "files").mkdir(parents=True, exist_ok=True)
        stale_job.mkdir(parents=True, exist_ok=True)
        (active_job / "progress.json").write_text("{}", encoding="utf-8")
        (stale_job / "progress.json").write_text("{}", encoding="utf-8")
        now = time.time()
        os.utime(active_job / "progress.json", (now - 10, now - 10))
        os.utime(stale_job / "progress.json", (now - 1000, now - 1000))

        self.assertTrue(is_active_job(active_job, ttl=60, now=now))
        self.assertTrue(is_active_job(active_job / "files", ttl=60, now=now))
        self.assertFalse(is_active_job(stale_job, ttl=60, now=now))
        self.assertFalse(is_active_job(exports, ttl=60, now=now))

    def test_webhook_url_rejected_before_spawning_worker(self) -> None:
        self.script.write_text(FAKE_OK, encoding="utf-8")
        ctx = self._make_ctx(self.script, webhook=WebhookConfig(allow_hosts=("hooks.example.com",)))
        by_name = {spec.name: spec for spec in tools(ctx)}
        self.assertEqual(by_name["telegram_export"].input_schema["properties"]["webhook_url"]["type"], "string")

        log_buf = io.StringIO()
        configure_logging(default_level="INFO", stream=log_buf, environ={"TG_LOG_LEVEL": "INFO"})
        with patch.object(ctx.runner, "spawn_detached") as spawn_mock:
            with self.assertRaises(ValueError):
                by_name["telegram_export"].handler(
                    {"target": "@chat", "webhook_url": "https://evil.example.com/hook?token=TOP_SECRET_Q"},
                    ctx,
                )
            spawn_mock.assert_not_called()

        app = ServerApp(ctx.config, runner=ctx.runner)
        with patch.object(ctx.runner, "spawn_detached") as spawn_mock:
            err_result = app.call_tool(
                "telegram_export",
                {"target": "@chat", "webhook_url": "https://evil.example.com/hook?token=TOP_SECRET_Q"},
            )
            spawn_mock.assert_not_called()
        self.assertTrue(err_result is not None and err_result.startswith("Error:"))
        self.assertFalse((ctx.config.outbox_dir / "exports").exists())
        logs = log_buf.getvalue()
        self.assertIn("WARNING telegram_user_mcp.export.tools:", logs)
        self.assertNotIn("TOP_SECRET_Q", logs)

    def test_webhook_url_allowed_passes_cli_flags_and_public_files_url(self) -> None:
        self.script.write_text(FAKE_OK, encoding="utf-8")
        wh = WebhookConfig(allow_hosts=("hooks.example.com",))
        for local, expect_public in ((False, True), (True, False)):
            with self.subTest(local=local):
                ctx = self._make_ctx(self.script, local=local, webhook=wh)
                by_name = {spec.name: spec for spec in tools(ctx)}
                started = json.loads(
                    by_name["telegram_export"].handler(
                        {"target": "@chat", "webhook_url": "https://hooks.example.com/cb"},
                        ctx,
                    )
                )
                job = started["job"]
                state = {}
                for _ in range(20):
                    state = json.loads(by_name["telegram_export_status"].handler({"job": job}, ctx))
                    if state["status"] == "done":
                        break
                    time.sleep(0.1)
                self.assertEqual(state["status"], "done")
                self.assertIn("--webhook-url", state["argv"])
                self.assertIn("https://hooks.example.com/cb", state["argv"])
                if expect_public:
                    self.assertIn("--public-files-url", state["argv"])
                    self.assertIn("http://server:12020/files", state["argv"])
                else:
                    self.assertNotIn("--public-files-url", state["argv"])


if __name__ == "__main__":
    unittest.main()
