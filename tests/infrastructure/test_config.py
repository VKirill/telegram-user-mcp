import sys
import tempfile
import unittest
from pathlib import Path

from telegram_user_mcp.infrastructure.config import (
    REPO_ROOT,
    ServerConfig,
    TriggerPaths,
    WebhookConfig,
    client_paths,
    server_config,
    trigger_paths,
    webhook_config,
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
            self.assertEqual(
                overridden.inbound_hooks_file,
                Path("/custom/root") / "triggers" / "sales.inbound.json",
            )
            self.assertEqual(
                overridden.webhook_history_file,
                Path("/custom/priv") / "webhook-deliveries.jsonl",
            )
            self.assertEqual(
                overridden.webhook_state_file,
                Path("/custom/priv") / "webhook-state.json",
            )

    def test_trigger_paths_direct_constructor_backcompat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            priv = root / "accounts" / "main" / "private"
            paths = TriggerPaths(
                root=root,
                account="main",
                private_dir=priv,
                device_model="dev",
                rules_file=root / "triggers" / "main.json",
                action_timeout=60,
            )
            self.assertEqual(paths.inbound_hooks_file, root / "triggers" / "main.inbound.json")
            self.assertEqual(paths.webhook_history_file, priv / "webhook-deliveries.jsonl")
            self.assertEqual(paths.webhook_state_file, priv / "webhook-state.json")
            self.assertEqual(paths.webhook, WebhookConfig())


class TestWebhookConfig(unittest.TestCase):
    def test_defaults_and_repr_hides_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            wh = webhook_config(root=root, environ={})
            self.assertEqual(wh.allow_hosts, ())
            self.assertEqual(wh.secret, "")
            self.assertEqual(wh.timeout, 15)
            self.assertEqual(wh.retries, 3)
            self.assertEqual(wh.history_limit, 200)
            self.assertEqual(wh.inbound_hooks_file, root / "triggers" / "main.inbound.json")
            self.assertEqual(
                wh.history_file,
                root / "accounts" / "main" / "private" / "webhook-deliveries.jsonl",
            )

            with_secret = webhook_config(
                root=root,
                environ={"TG_WEBHOOK_SECRET": "do-not-print-in-repr"},
            )
            self.assertEqual(with_secret.secret, "do-not-print-in-repr")
            self.assertNotIn("do-not-print-in-repr", repr(with_secret))

    def test_secret_precedence_file_stripping_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            secret_file = root / "wh-secret"
            secret_file.write_text("file-secret-value\r\n", encoding="utf-8")

            from_file = webhook_config(
                root=root,
                environ={
                    "TG_ACCOUNT_DIR": "work",
                    "TG_WEBHOOK_ALLOW_HOSTS": "Hooks.Example.com, *.internal.net",
                    "TG_WEBHOOK_SECRET_FILE": str(secret_file),
                    "TG_WEBHOOK_TIMEOUT": "25",
                    "TG_WEBHOOK_RETRIES": "5",
                    "TG_WEBHOOK_HISTORY_LIMIT": "500",
                    "TG_INBOUND_HOOKS_FILE": str(root / "custom.inbound.json"),
                    "TG_WEBHOOK_HISTORY_FILE": str(root / "custom-history.jsonl"),
                },
            )
            self.assertEqual(from_file.allow_hosts, ("hooks.example.com", "*.internal.net"))
            self.assertEqual(from_file.secret, "file-secret-value")
            self.assertEqual(from_file.timeout, 25)
            self.assertEqual(from_file.retries, 5)
            self.assertEqual(from_file.history_limit, 500)
            self.assertEqual(from_file.inbound_hooks_file, root / "custom.inbound.json")
            self.assertEqual(from_file.history_file, root / "custom-history.jsonl")

            env_wins = webhook_config(
                root=root,
                environ={
                    "TG_WEBHOOK_SECRET": "env-secret-value",
                    "TG_WEBHOOK_SECRET_FILE": str(secret_file),
                },
            )
            self.assertEqual(env_wins.secret, "env-secret-value")

    def test_invalid_numeric_values_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            for key, bad_val in (
                ("TG_WEBHOOK_TIMEOUT", "0"),
                ("TG_WEBHOOK_TIMEOUT", "-2"),
                ("TG_WEBHOOK_RETRIES", "-1"),
                ("TG_WEBHOOK_HISTORY_LIMIT", "0"),
            ):
                with self.subTest(key=key, bad_val=bad_val):
                    with self.assertRaises(ValueError):
                        webhook_config(root=tmp, environ={key: bad_val})

    def test_server_config_populates_webhook_and_preserves_backcompat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            cfg = server_config(
                root=root,
                environ={
                    "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com",
                    "TG_WEBHOOK_SECRET": "srv-secret",
                },
            )
            self.assertEqual(cfg.rules_file, root / "triggers" / "main.json")
            self.assertEqual(cfg.inbound_hooks_file, root / "triggers" / "main.inbound.json")
            self.assertEqual(
                cfg.webhook_history_file,
                root / "accounts" / "main" / "private" / "webhook-deliveries.jsonl",
            )
            self.assertEqual(
                cfg.webhook_state_file,
                root / "accounts" / "main" / "private" / "webhook-state.json",
            )
            self.assertEqual(cfg.webhook.allow_hosts, ("hooks.example.com",))
            self.assertEqual(cfg.webhook.secret, "srv-secret")

            direct = ServerConfig(
                root=root,
                account="main",
                script=root / "client" / "tg.py",
                python=Path(sys.executable),
                private_dir=root / "accounts" / "main" / "private",
                timeout=60,
                outbox_dir=root / "outbox",
                host="127.0.0.1",
                port="12020",
                public_url="http://127.0.0.1:12020",
                files_url="http://127.0.0.1:12020/files",
                token_hint="hint",
            )
            self.assertEqual(direct.rules_file, root / "triggers" / "main.json")
            self.assertEqual(direct.inbound_hooks_file, root / "triggers" / "main.inbound.json")
            self.assertEqual(
                direct.webhook_history_file,
                root / "accounts" / "main" / "private" / "webhook-deliveries.jsonl",
            )
            self.assertEqual(
                direct.webhook_state_file,
                root / "accounts" / "main" / "private" / "webhook-state.json",
            )
            self.assertEqual(direct.webhook, WebhookConfig())


if __name__ == "__main__":
    unittest.main()
