"""Unit tests for telegram_user_mcp.triggers.commands."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.triggers.commands import main

REPO_ROOT = Path(__file__).resolve().parents[2]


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

    def test_simulate_with_event_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = Path(tmp) / "rules.json"
            rules_path.write_text(
                json.dumps(
                    {
                        "rules": [
                            {
                                "name": "msg-only",
                                "pattern": "hi",
                                "webhook": {"url": "https://hooks.example.com/m"},
                            },
                            {
                                "name": "rxn-only",
                                "events": ["reaction"],
                                "webhook": {"url": "https://hooks.example.com/r"},
                            },
                        ],
                        "schedules": [],
                    }
                ),
                encoding="utf-8",
            )
            env = {"TG_ROOT": tmp, "TG_TRIGGERS_FILE": str(rules_path)}
            buf = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=False):
                with redirect_stdout(buf):
                    rc = main(
                        ["--simulate", "7", "hi", "--event", "reaction"],
                        launcher_dir=tmp,
                    )
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue().strip().splitlines()[-1])
            self.assertEqual(payload, {"matched": ["rxn-only"]})

    def test_validate_valid_example_and_invalid_file(self) -> None:
        fixture_path = REPO_ROOT / "examples" / "triggers.example.json"
        with tempfile.TemporaryDirectory() as tmp:
            env = {"TG_ROOT": tmp, "TG_TRIGGERS_FILE": str(fixture_path)}
            out = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=False):
                with redirect_stdout(out):
                    rc = main(["--validate"], launcher_dir=tmp)
            self.assertEqual(rc, 0)
            summary = json.loads(out.getvalue().strip().splitlines()[-1])
            self.assertEqual(summary, {"valid": True, "rules": 1, "schedules": 0})

            bad_path = Path(tmp) / "bad.json"
            bad_path.write_text('{"rules": [{"name": "broken"}]}', encoding="utf-8")
            env["TG_TRIGGERS_FILE"] = str(bad_path)
            out_bad = io.StringIO()
            err_bad = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=False):
                with redirect_stdout(out_bad), redirect_stderr(err_bad):
                    rc_bad = main(["--validate"], launcher_dir=tmp)
            self.assertEqual(rc_bad, 1)
            err_payload = json.loads(err_bad.getvalue().strip().splitlines()[-1])
            self.assertFalse(err_payload["valid"])

    def test_run_schedule_cli_success_and_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = Path(tmp) / "rules.json"
            rules_path.write_text(
                json.dumps(
                    {
                        "rules": [],
                        "schedules": [
                            {
                                "name": "digest-1",
                                "kind": "daily_digest",
                                "chat_ids": [123],
                                "daily_at": "09:00",
                                "webhook": {"url": "https://hooks.example.com/digest"},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            env = {"TG_ROOT": tmp, "TG_TRIGGERS_FILE": str(rules_path)}
            out = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=False):
                with mock.patch(
                    "telegram_user_mcp.triggers.commands.run_schedule_command",
                    return_value={"schedule": "digest-1", "kind": "daily_digest", "dispatched": True},
                ):
                    with redirect_stdout(out):
                        rc = main(["--run-schedule", "digest-1"], launcher_dir=tmp)
            self.assertEqual(rc, 0)
            self.assertEqual(
                json.loads(out.getvalue().strip().splitlines()[-1]),
                {"schedule": "digest-1", "kind": "daily_digest", "dispatched": True},
            )

            err_buf = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=False):
                with mock.patch(
                    "telegram_user_mcp.triggers.commands.run_schedule_command",
                    side_effect=UserError("Schedule not found: missing"),
                ):
                    with redirect_stdout(io.StringIO()), redirect_stderr(err_buf):
                        rc_fail = main(["--run-schedule", "missing"], launcher_dir=tmp)
            self.assertEqual(rc_fail, 1)
            self.assertIn("Schedule not found", err_buf.getvalue())

    def test_listener_applies_edit_during_connection_before_start_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            rule = {"name": "boot", "pattern": "hi", "argv": ["unused"], "on_start": True}
            path.write_text(json.dumps([rule]))

            async def connect(_paths, *, on_start, get_rules, **_):
                path.write_text(json.dumps([dict(rule, enabled=False)]))
                await on_start(mock.Mock())
                self.assertFalse(get_rules()[0].enabled)
                return 0

            with (
                mock.patch.dict(os.environ, {"TG_ROOT": tmp, "TG_TRIGGERS_FILE": str(path)}),
                mock.patch("telegram_user_mcp.triggers.gateway.listen", new=connect),
                mock.patch("telegram_user_mcp.triggers.services.fire") as fire,
            ):
                self.assertEqual(main([], launcher_dir=tmp), 0)
                fire.assert_not_called()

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
