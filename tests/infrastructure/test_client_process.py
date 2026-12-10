"""Tests for infrastructure.client_process."""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from telegram_user_mcp.infrastructure.client_process import (
    ClientRunner,
    ToolContext,
    ToolSpec,
)
from telegram_user_mcp.infrastructure.config import server_config


FIXTURE_SCRIPT = """import sys
mode = sys.argv[1] if len(sys.argv) > 1 else ""
if mode == "ok":
    print("hello from client")
elif mode == "empty":
    pass
elif mode == "stdin":
    data = sys.stdin.read()
    print(f"got:{data}")
elif mode == "fail":
    print("boom", file=sys.stderr)
    sys.exit(2)
elif mode == "sleep":
    import time
    time.sleep(5)
elif mode == "detached":
    print("detached-log-line")
"""


class ClientRunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.script = self.root / "fake_tg.py"
        self.script.write_text(FIXTURE_SCRIPT, encoding="utf-8")
        self.config = server_config(
            root=self.root,
            environ={
                "TG_ROOT": str(self.root),
                "TG_SCRIPT": str(self.script),
                "TG_PYTHON": sys.executable,
            },
        )
        self.runner = ClientRunner(self.config)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_run_success(self) -> None:
        self.assertEqual(self.runner.run(["ok"]), "hello from client")

    def test_run_empty_response(self) -> None:
        self.assertEqual(self.runner.run(["empty"]), "(empty response)")

    def test_run_stdin(self) -> None:
        self.assertEqual(self.runner.run(["stdin"], stdin="payload"), "got:payload")

    def test_run_nonzero_exit(self) -> None:
        self.assertEqual(self.runner.run(["fail"]), "Error (exit 2): boom")

    def test_run_timeout(self) -> None:
        result = self.runner.run(["sleep"], timeout=1)
        self.assertEqual(result, "Timeout 1 s: the command did not finish")

    def test_spawn_detached_writes_log(self) -> None:
        log_path = self.root / "detached.log"
        proc = self.runner.spawn_detached(["detached"], log_path)
        proc.wait(timeout=5)
        self.assertEqual(proc.returncode, 0)
        deadline = time.monotonic() + 2.0
        content = ""
        while time.monotonic() < deadline:
            content = log_path.read_text(encoding="utf-8")
            if "detached-log-line" in content:
                break
            time.sleep(0.05)
        self.assertIn("detached-log-line", content)


class ClientEnvTest(unittest.TestCase):
    # ported from tests/test_mcp.py::ClientEnv.test_shared_client_gets_account_private_dir_and_outbox
    def test_shared_client_gets_account_private_dir_and_outbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = server_config(root=root, environ={"TG_ROOT": str(root)})
            runner = ClientRunner(cfg)
            env = runner.env()
            self.assertEqual(env["TG_OUTBOX"], os.environ.get("TG_OUTBOX", str(cfg.outbox_dir)))
            if str(cfg.script).endswith(os.path.join("client", "tg.py")):
                self.assertTrue(
                    env["TG_PRIVATE_DIR"].endswith(os.path.join("accounts", cfg.account, "private"))
                )


class ToolSpecTest(unittest.TestCase):
    def test_public_uses_local_description_when_local(self) -> None:
        spec = ToolSpec(
            name="telegram_send_file",
            description="remote desc",
            local_description="local desc",
            input_schema={"type": "object", "properties": {}},
        )
        self.assertEqual(spec.public(False)["description"], "remote desc")
        self.assertEqual(spec.public(True)["description"], "local desc")
        self.assertEqual(spec.public(True)["name"], "telegram_send_file")
        self.assertEqual(spec.public(True)["inputSchema"], {"type": "object", "properties": {}})

    def test_tool_context_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = server_config(root=tmp, environ={"TG_ROOT": tmp})
            runner = ClientRunner(cfg)
            ctx = ToolContext(config=cfg, runner=runner, local=True)
            self.assertIs(ctx.config, cfg)
            self.assertIs(ctx.runner, runner)
            self.assertTrue(ctx.local)


if __name__ == "__main__":
    unittest.main()
