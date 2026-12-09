"""Subprocess smoke tests for the 4 thin root/client launchers."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHERS = [
    ROOT / "tg_mcp.py",
    ROOT / "tg_mcp_http.py",
    ROOT / "tg_triggers.py",
    ROOT / "client" / "tg.py",
]


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("TG_")
    }
    if extra:
        env.update(extra)
    return env


class TestLaunchers(unittest.TestCase):
    def test_launchers_are_thin(self) -> None:
        for path in LAUNCHERS:
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(
                len(lines),
                35,
                f"{path.relative_to(ROOT)} has {len(lines)} lines (> 35)",
            )

    def test_client_help(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "client" / "tg.py"), "--help"],
            cwd=ROOT,
            env=_clean_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("rich-send", proc.stdout)

    def test_client_rich_send_dry_run_without_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "client" / "tg.py"),
                    "rich-send",
                    "me",
                    "--markdown-stdin",
                ],
                input="# Hello\n\nWorld\n",
                cwd=ROOT,
                env=_clean_env({"TG_PRIVATE_DIR": tmp}),
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["dry_run"])

    def test_client_edit_empty_private_dir_user_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "client" / "tg.py"),
                    "edit",
                    "me",
                    "--message-id",
                    "1",
                    "--text",
                    "hi",
                    "--execute",
                ],
                cwd=ROOT,
                env=_clean_env({"TG_PRIVATE_DIR": tmp}),
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertNotEqual(proc.returncode, 0)
        payload = json.loads(proc.stdout or proc.stderr)
        self.assertEqual(payload["error"], "UserError")

    def test_client_per_account_copy_finds_src(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            (tmp_root / "src").symlink_to(ROOT / "src")
            account_dir = tmp_root / "accounts" / "work"
            account_dir.mkdir(parents=True)
            launcher = account_dir / "tg.py"
            shutil.copy2(ROOT / "client" / "tg.py", launcher)

            proc = subprocess.run(
                [sys.executable, str(launcher), "--help"],
                cwd=tmp_root,
                env=_clean_env(),
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("rich-send", proc.stdout)

    def test_client_standalone_without_src_install_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            launcher = Path(tmp) / "tg.py"
            shutil.copy2(ROOT / "client" / "tg.py", launcher)

            proc = subprocess.run(
                [sys.executable, str(launcher), "--help"],
                cwd=tmp,
                env=_clean_env(),
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["error"], "InstallError")

    def test_stdio_mcp_initialize_and_tools_list(self) -> None:
        requests = (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "test", "version": "1.0"},
                    },
                }
            )
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            + "\n"
        )
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tg_mcp.py")],
            input=requests,
            cwd=ROOT,
            env=_clean_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(responses), 2)
        self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "telegram-main")
        tools = responses[1]["result"]["tools"]
        self.assertEqual(len(tools), 18)

    def test_http_mcp_without_token_refuses_start(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tg_mcp_http.py")],
            cwd=ROOT,
            env=_clean_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)

    def test_triggers_simulate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules_file = Path(tmp) / "rules.json"
            rules_file.write_text(
                json.dumps(
                    [
                        {
                            "name": "r1",
                            "from_ids": [5],
                            "pattern": "hello",
                            "argv": ["true"],
                        }
                    ]
                ),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, str(ROOT / "tg_triggers.py"), "--simulate", "5", "hello"],
                cwd=ROOT,
                env=_clean_env({"TG_TRIGGERS_FILE": str(rules_file)}),
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload, {"matched": ["r1"]})


if __name__ == "__main__":
    unittest.main()
