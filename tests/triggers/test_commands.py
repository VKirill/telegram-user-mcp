"""Unit tests for telegram_user_mcp.triggers.commands."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.triggers.commands import main


class TriggerCommandsTests(unittest.TestCase):
    def test_simulate_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = Path(tmp) / "rules.json"
            rules_path.write_text(
                json.dumps(
                    [
                        {
                            "name": "greet",
                            "from_ids": [7],
                            "private_only": True,
                            "pattern": "hello",
                            "argv": [sys.executable, "-c", "print('ran')"],
                        }
                    ]
                ),
                encoding="utf-8",
            )
            env = {
                "TG_ROOT": tmp,
                "TG_TRIGGERS_FILE": str(rules_path),
            }
            buf = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=False):
                with redirect_stdout(buf):
                    rc = main(["--simulate", "7", "Hello there"], launcher_dir=tmp)
            self.assertEqual(rc, 0)
            lines = [line for line in buf.getvalue().splitlines() if line.strip()]
            payload = json.loads(lines[-1])
            self.assertEqual(payload, {"matched": ["greet"]})

    def test_listener_returns_1_on_user_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = Path(tmp) / "rules.json"
            rules_path.write_text("[]", encoding="utf-8")
            env = {
                "TG_ROOT": tmp,
                "TG_TRIGGERS_FILE": str(rules_path),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                with mock.patch(
                    "telegram_user_mcp.triggers.commands.run_listener",
                    side_effect=UserError("Account is not authorized"),
                ):
                    rc = main([], launcher_dir=tmp)
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
