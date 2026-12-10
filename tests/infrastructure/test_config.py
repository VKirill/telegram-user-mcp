import sys
import tempfile
import unittest
from pathlib import Path

from telegram_user_mcp.infrastructure.config import (
    REPO_ROOT,
    client_paths,
    server_config,
    trigger_paths,
)


class TestClientPaths(unittest.TestCase):
    def test_repo_client_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "client"
            root.mkdir()
            paths = client_paths(launcher_dir=root, environ={})
            self.assertEqual(paths.root, root.resolve())
            self.assertEqual(paths.private_dir, root.resolve().parent / "accounts" / "main" / "private")
            self.assertEqual(paths.stack_dir, root.resolve().parent)
            self.assertEqual(paths.outbox_dir, root.resolve().parent / "outbox")
            self.assertEqual(paths.device_model, "telegram-user-mcp")
            self.assertEqual(paths.lock_wait, 60)

    def test_tg_account_dir_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "client"
            root.mkdir()
            paths = client_paths(launcher_dir=root, environ={"TG_ACCOUNT_DIR": "alt"})
            self.assertEqual(paths.private_dir, root.resolve().parent / "accounts" / "alt" / "private")
            self.assertEqual(paths.outbox_dir, root.resolve().parent / "outbox")

    def test_accounts_work_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "accounts" / "work"
            root.mkdir(parents=True)
            paths = client_paths(launcher_dir=root, environ={})
            self.assertEqual(paths.private_dir, root.resolve() / "private")
            self.assertEqual(paths.stack_dir, Path(tmp).resolve())
            self.assertEqual(paths.outbox_dir, Path(tmp).resolve() / "outbox")

    def test_standalone_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "standalone"
            root.mkdir()
            paths = client_paths(launcher_dir=root, environ={})
            self.assertEqual(paths.private_dir, root.resolve() / "private")
            self.assertEqual(paths.stack_dir, root.resolve())
            self.assertEqual(paths.outbox_dir, root.resolve() / "outbox")

    def test_explicit_private_and_outbox_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "standalone"
            root.mkdir()
            custom_private = Path(tmp) / "custom" / "priv"
            custom_outbox = Path(tmp) / "custom_outbox"
            paths = client_paths(
                launcher_dir=root,
                environ={
                    "TG_PRIVATE_DIR": str(custom_private),
                    "TG_OUTBOX": str(custom_outbox),
                    "TG_DEVICE_MODEL": "custom-model",
                    "TG_LOCK_WAIT": "15",
                },
            )
            self.assertEqual(paths.private_dir, custom_private)
            self.assertEqual(paths.outbox_dir, custom_outbox)
            self.assertEqual(paths.device_model, "custom-model")
            self.assertEqual(paths.lock_wait, 15)


class TestServerConfig(unittest.TestCase):
    def test_defaults_and_fallback_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = server_config(root=tmp, environ={})
            resolved = Path(tmp).resolve()
            self.assertEqual(cfg.root, resolved)
            self.assertEqual(cfg.account, "main")
            self.assertEqual(cfg.script, resolved / "client" / "tg.py")
            self.assertEqual(cfg.python, Path(sys.executable))
            self.assertEqual(cfg.private_dir, resolved / "accounts" / "main" / "private")
            self.assertEqual(cfg.timeout, 180)
            self.assertEqual(cfg.outbox_dir, resolved / "outbox")
            self.assertEqual(cfg.host, "127.0.0.1")
            self.assertEqual(cfg.port, "12020")
            self.assertEqual(cfg.public_url, "http://127.0.0.1:12020")
            self.assertEqual(cfg.files_url, "http://127.0.0.1:12020/files")
            self.assertEqual(cfg.token_hint, "TOKEN is the bearer token configured on the server")

    def test_account_script_and_venv_detection_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            acct_script = root / "accounts" / "work" / "tg.py"
            acct_script.parent.mkdir(parents=True)
            acct_script.write_text("# stub\n")
            venv_py = root / "venv" / "bin" / "python"
            venv_py.parent.mkdir(parents=True)
            venv_py.write_text("#!/bin/sh\n")

            cfg = server_config(
                environ={
                    "TG_ROOT": str(root),
                    "TG_ACCOUNT_DIR": "work",
                    "TG_TIMEOUT": "90",
                    "TG_MCP_HOST": "0.0.0.0",
                    "TG_MCP_PORT": "9999",
                    "TG_MCP_PUBLIC_URL": "https://tg.example.com/",
                    "TG_MCP_TOKEN_HINT": "use secret",
                }
            )
            self.assertEqual(cfg.script, acct_script)
            self.assertEqual(cfg.python, venv_py)
            self.assertEqual(cfg.public_url, "https://tg.example.com")
            self.assertEqual(cfg.files_url, "https://tg.example.com/files")
            self.assertEqual(cfg.timeout, 90)
            self.assertEqual(cfg.token_hint, "use secret")

    def test_explicit_script_python_private_outbox(self):
        cfg = server_config(
            environ={
                "TG_SCRIPT": "/opt/tg.py",
                "TG_PYTHON": "/opt/python",
                "TG_PRIVATE_DIR": "/opt/priv",
                "TG_OUTBOX": "/opt/outbox",
            }
        )
        self.assertEqual(cfg.root, REPO_ROOT)
        self.assertEqual(cfg.script, Path("/opt/tg.py"))
        self.assertEqual(cfg.python, Path("/opt/python"))
        self.assertEqual(cfg.private_dir, Path("/opt/priv"))
        self.assertEqual(cfg.outbox_dir, Path("/opt/outbox"))


class TestTriggerPaths(unittest.TestCase):
    def test_defaults_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            paths = trigger_paths(launcher_dir=root, environ={})
            self.assertEqual(paths.root, root)
            self.assertEqual(paths.account, "main")
            self.assertEqual(paths.private_dir, root / "accounts" / "main" / "private")
            self.assertEqual(paths.rules_file, root / "triggers" / "main.json")
            self.assertEqual(paths.action_timeout, 60)

            overridden = trigger_paths(
                launcher_dir=root,
                environ={
                    "TG_ROOT": "/custom/root",
                    "TG_ACCOUNT_DIR": "sales",
                    "TG_PRIVATE_DIR": "/custom/priv",
                    "TG_DEVICE_MODEL": "trig-dev",
                    "TG_TRIGGERS_FILE": "/custom/rules.json",
                    "TG_TRIGGER_TIMEOUT": "12",
                },
            )
            self.assertEqual(overridden.root, Path("/custom/root"))
            self.assertEqual(overridden.account, "sales")
            self.assertEqual(overridden.private_dir, Path("/custom/priv"))
            self.assertEqual(overridden.device_model, "trig-dev")
            self.assertEqual(overridden.rules_file, Path("/custom/rules.json"))
            self.assertEqual(overridden.action_timeout, 12)


if __name__ == "__main__":
    unittest.main()
