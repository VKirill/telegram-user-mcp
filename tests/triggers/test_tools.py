"""Unit tests for telegram_user_mcp.triggers.tools (MCP webhook CRUD & inbound hooks)."""
from __future__ import annotations

import ast
import json
import logging
import os
import stat
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from telegram_user_mcp.infrastructure.client_process import ClientRunner, ToolContext
from telegram_user_mcp.infrastructure.config import ServerConfig, WebhookConfig
from telegram_user_mcp.infrastructure.webhooks import (
    append_delivery_record,
    read_delivery_history,
    sign_payload,
)
from telegram_user_mcp.server_app import ServerApp
from telegram_user_mcp.triggers.models import RulesDocument
from telegram_user_mcp.triggers.tools import (
    InboundHookDispatcher,
    tools as trigger_tools,
)


def _make_ctx(
    root: Path,
    *,
    allow_hosts: tuple[str, ...] = ("hooks.example.com",),
    secret: str = "global-secret",
) -> ToolContext:
    private_dir = root / "accounts" / "main" / "private"
    outbox_dir = root / "outbox"
    wh = WebhookConfig(
        allow_hosts=allow_hosts,
        secret=secret,
        timeout=5,
        retries=1,
        history_limit=50,
        inbound_hooks_file=root / "triggers" / "main.inbound.json",
        history_file=private_dir / "webhook-deliveries.jsonl",
    )
    cfg = ServerConfig(
        root=root,
        account="main",
        script=root / "client" / "tg.py",
        python=root / "python",
        private_dir=private_dir,
        timeout=30,
        outbox_dir=outbox_dir,
        host="127.0.0.1",
        port="12020",
        public_url="http://127.0.0.1:12020",
        files_url="http://127.0.0.1:12020/files",
        token_hint="token",
        rules_file=root / "triggers" / "main.json",
        inbound_hooks_file=wh.inbound_hooks_file,
        webhook_history_file=wh.history_file,
        webhook_state_file=private_dir / "webhook-state.json",
        webhook=wh,
    )
    return ToolContext(config=cfg, runner=ClientRunner(cfg), local=True)


def _tool_map(ctx: ToolContext) -> dict[str, Any]:
    return {spec.name: spec for spec in trigger_tools(ctx)}


class TriggerToolsTests(unittest.TestCase):
    def test_triggers_tools_has_no_telethon_gateway_or_services_imports(self) -> None:
        tools_path = (
            Path(__file__).resolve().parents[2]
            / "src"
            / "telegram_user_mcp"
            / "triggers"
            / "tools.py"
        )
        tree = ast.parse(tools_path.read_text(encoding="utf-8"))
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if node.level > 0:
                    mod = "." * node.level + mod
                imported.append(mod)
                for alias in node.names:
                    imported.append(f"{mod}.{alias.name}")
        for target in imported:
            self.assertNotIn("telethon", target)
            self.assertNotIn("gateway", target)
            self.assertNotIn("services", target)

    def test_list_create_update_delete_lifecycle_and_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = _make_ctx(root, allow_hosts=("hooks.example.com",))
            specs = _tool_map(ctx)

            # Empty list when files do not exist
            empty = json.loads(specs["telegram_webhook_list"].handler({}, ctx))
            self.assertEqual(empty, {"rules": [], "schedules": [], "inbound_hooks": []})

            # Create rule dry-run does not create file
            dry = json.loads(
                specs["telegram_webhook_create"].handler(
                    {
                        "name": "alerts",
                        "pattern": "urgent",
                        "webhook": {"url": "https://hooks.example.com/alerts"},
                        "execute": False,
                    },
                    ctx,
                )
            )
            self.assertTrue(dry["dry_run"])
            self.assertFalse(ctx.config.rules_file.exists())

            # Disallowed host raises ValueError
            with self.assertRaises(ValueError):
                specs["telegram_webhook_create"].handler(
                    {
                        "name": "bad-host",
                        "pattern": "urgent",
                        "webhook": {"url": "https://evil.invalid/hook"},
                        "execute": True,
                    },
                    ctx,
                )

            # Create rule execute=True writes 0o600 file in 0o700 dir
            created = json.loads(
                specs["telegram_webhook_create"].handler(
                    {
                        "name": "alerts",
                        "events": ["message", "edit"],
                        "pattern": "urgent",
                        "webhook": {"url": "https://hooks.example.com/alerts", "payload_mode": "full"},
                        "execute": True,
                    },
                    ctx,
                )
            )
            self.assertFalse(created["dry_run"])
            self.assertTrue(created["created"])
            self.assertTrue(ctx.config.rules_file.exists())
            self.assertEqual(stat.S_IMODE(ctx.config.rules_file.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(ctx.config.rules_file.parent.stat().st_mode), 0o700)

            # Duplicate name rejected
            with self.assertRaises(ValueError):
                specs["telegram_webhook_create"].handler(
                    {
                        "name": "alerts",
                        "pattern": "other",
                        "webhook": {"url": "https://hooks.example.com/alerts"},
                        "execute": True,
                    },
                    ctx,
                )

            # Create schedule via schedule_kind
            sched_created = json.loads(
                specs["telegram_webhook_create"].handler(
                    {
                        "kind": "schedule",
                        "name": "morning",
                        "schedule_kind": "daily_digest",
                        "daily_at": "09:00",
                        "timezone": "UTC",
                        "chat_ids": [101],
                        "webhook": {"url": "https://hooks.example.com/digest"},
                        "execute": True,
                    },
                    ctx,
                )
            )
            self.assertTrue(sched_created["created"])
            self.assertEqual(sched_created["kind"], "schedule")

            # Verify hot-reload compatibility with RulesDocument
            doc = RulesDocument.from_raw(json.loads(ctx.config.rules_file.read_text(encoding="utf-8")))
            self.assertEqual([r.name for r in doc.rules], ["alerts"])
            self.assertEqual([s.name for s in doc.schedules], ["morning"])

            # Update rule: toggle enabled=False (dry-run first, then execute)
            upd_dry = json.loads(
                specs["telegram_webhook_update"].handler(
                    {"name": "alerts", "enabled": False, "execute": False},
                    ctx,
                )
            )
            self.assertTrue(upd_dry["dry_run"])
            self.assertFalse(upd_dry["rule"]["enabled"])

            # Update rejects disallowed URL
            with self.assertRaises(ValueError):
                specs["telegram_webhook_update"].handler(
                    {
                        "name": "alerts",
                        "updates": {"webhook": {"url": "https://127.0.0.1/ssrf"}},
                        "execute": True,
                    },
                    ctx,
                )

            upd_exec = json.loads(
                specs["telegram_webhook_update"].handler(
                    {"name": "alerts", "updates": {"enabled": False}, "execute": True},
                    ctx,
                )
            )
            self.assertTrue(upd_exec["updated"])
            self.assertFalse(upd_exec["rule"]["enabled"])

            # List reflects updates and inbound hook summary without secrets
            ctx.config.inbound_hooks_file.write_text(
                json.dumps(
                    {
                        "hooks": [
                            {
                                "name": "deploy",
                                "action": "notify_saved",
                                "secret_env": "MY_SECRET_ENV_DO_NOT_LEAK",
                                "secret_file": "/etc/secret-path-do-not-leak",
                                "template": "Deploy: $status",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            listed = json.loads(specs["telegram_webhook_list"].handler({}, ctx))
            self.assertEqual(len(listed["rules"]), 1)
            self.assertFalse(listed["rules"][0]["enabled"])
            self.assertEqual(len(listed["schedules"]), 1)
            self.assertEqual(
                listed["inbound_hooks"],
                [{"name": "deploy", "enabled": True, "action": "notify_saved", "target": "me"}],
            )
            listed_raw = json.dumps(listed)
            self.assertNotIn("MY_SECRET_ENV_DO_NOT_LEAK", listed_raw)
            self.assertNotIn("secret-path-do-not-leak", listed_raw)

            # Delete dry-run then execute
            del_dry = json.loads(
                specs["telegram_webhook_delete"].handler({"name": "alerts", "execute": False}, ctx)
            )
            self.assertTrue(del_dry["dry_run"])
            del_exec = json.loads(
                specs["telegram_webhook_delete"].handler({"name": "alerts", "execute": True}, ctx)
            )
            self.assertTrue(del_exec["deleted"])
            after = json.loads(specs["telegram_webhook_list"].handler({}, ctx))
            self.assertEqual(after["rules"], [])
            self.assertEqual(len(after["schedules"]), 1)

    def test_mcp_crud_rejects_argv_and_on_start_and_protects_owner_argv_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = _make_ctx(root, allow_hosts=("hooks.example.com",))
            specs = _tool_map(ctx)

            # Schema must not advertise argv or on_start to MCP clients
            create_props = specs["telegram_webhook_create"].input_schema["properties"]
            self.assertNotIn("argv", create_props)
            self.assertNotIn("on_start", create_props)

            # Create rule/schedule attempts supplying argv or on_start must fail (dry-run & execute)
            bad_create_payloads: list[dict[str, Any]] = [
                {"name": "pwn-rule", "pattern": ".*", "argv": ["sh", "-c", "id"], "execute": True},
                {"name": "pwn-dry", "pattern": ".*", "argv": ["sh", "-c", "id"], "execute": False},
                {
                    "name": "pwn-hybrid",
                    "pattern": ".*",
                    "argv": ["id"],
                    "webhook": {"url": "https://hooks.example.com/a"},
                    "execute": True,
                },
                {
                    "rule": {"name": "pwn-nested", "pattern": ".*", "argv": ["id"]},
                    "execute": True,
                },
                {
                    "name": "pwn-start",
                    "pattern": ".*",
                    "on_start": True,
                    "webhook": {"url": "https://hooks.example.com/a"},
                    "execute": True,
                },
                {
                    "rule": {
                        "name": "pwn-start-nested",
                        "pattern": ".*",
                        "on_start": True,
                        "webhook": {"url": "https://hooks.example.com/a"},
                    },
                    "execute": True,
                },
                {
                    "kind": "schedule",
                    "name": "pwn-sched",
                    "schedule_kind": "daily_digest",
                    "interval_minutes": 1,
                    "argv": ["sh", "-c", "id"],
                    "execute": True,
                },
                {
                    "kind": "schedule",
                    "schedule": {
                        "name": "pwn-sched-nested",
                        "kind": "daily_digest",
                        "interval_minutes": 1,
                        "argv": ["id"],
                    },
                    "execute": True,
                },
            ]
            for payload in bad_create_payloads:
                with self.assertLogs("telegram_user_mcp.triggers.tools", level=logging.WARNING) as logs:
                    with self.assertRaises(ValueError, msg=f"expected rejection for {payload}"):
                        specs["telegram_webhook_create"].handler(payload, ctx)
                joined = "\n".join(logs.output)
                self.assertIn("rejected disallowed_field=", joined)
                self.assertNotIn("sh", joined.split("disallowed_field=")[-1])

            # Creating without webhook fails cleanly
            with self.assertRaises(ValueError):
                specs["telegram_webhook_create"].handler(
                    {"name": "no-wh", "pattern": "urgent", "execute": True},
                    ctx,
                )
            self.assertFalse(ctx.config.rules_file.exists())

            # Seed one normal MCP webhook rule + owner-configured argv/on_start entries on disk
            ctx.config.rules_file.parent.mkdir(parents=True, exist_ok=True)
            seed = {
                "rules": [
                    {
                        "name": "normal-wh",
                        "pattern": "urgent",
                        "webhook": {"url": "https://hooks.example.com/ok"},
                    },
                    {
                        "name": "owner-cmd",
                        "from_ids": [111],
                        "private_only": True,
                        "pattern": "^deploy$",
                        "argv": ["/usr/local/bin/deploy.sh"],
                    },
                    {
                        "name": "owner-startup",
                        "enabled": False,
                        "on_start": True,
                        "pattern": "^boot$",
                        "webhook": {"url": "https://hooks.example.com/boot"},
                    },
                ],
                "schedules": [
                    {
                        "name": "owner-sched-cmd",
                        "kind": "daily_digest",
                        "daily_at": "03:00",
                        "argv": ["/usr/local/bin/digest.sh"],
                    }
                ],
            }
            seed_text = json.dumps(seed, indent=2) + "\n"
            ctx.config.rules_file.write_text(seed_text, encoding="utf-8")

            public = json.loads(specs["telegram_webhook_list"].handler({}, ctx))
            for item in (public["rules"][1], public["schedules"][0]):
                self.assertNotIn("argv", item)
                self.assertTrue(item["has_argv"])
            self.assertNotIn("/usr/local/bin/", json.dumps(public))

            # Update attempts injecting argv/on_start or mutating owner-configured argv/on_start entries
            bad_update_payloads: list[dict[str, Any]] = [
                {"name": "normal-wh", "argv": ["sh", "-c", "id"], "execute": True},
                {"name": "normal-wh", "updates": {"argv": ["sh", "-c", "id"]}, "execute": True},
                {"name": "normal-wh", "on_start": True, "execute": True},
                {"name": "normal-wh", "updates": {"on_start": True}, "execute": True},
                {
                    "name": "owner-cmd",
                    "updates": {"from_ids": [], "private_only": False, "pattern": ".*"},
                    "execute": True,
                },
                {"name": "owner-startup", "enabled": True, "execute": True},
                {
                    "name": "owner-sched-cmd",
                    "kind": "schedule",
                    "updates": {"interval_minutes": 1},
                    "execute": True,
                },
                {
                    "name": "normal-wh",
                    "updates": {"webhook": None},
                    "execute": True,
                },
            ]
            for payload in bad_update_payloads:
                with self.assertLogs("telegram_user_mcp.triggers.tools", level=logging.WARNING) as logs:
                    with self.assertRaises(ValueError, msg=f"expected rejection for {payload}"):
                        specs["telegram_webhook_update"].handler(payload, ctx)
                self.assertIn("rejected", "\n".join(logs.output))

            # Delete must ALSO refuse owner-managed argv/on_start rules and schedules (dry-run & execute)
            for del_payload in (
                {"name": "owner-cmd", "execute": False},
                {"name": "owner-cmd", "execute": True},
                {"name": "owner-startup", "execute": False},
                {"name": "owner-startup", "execute": True},
                {"name": "owner-sched-cmd", "kind": "schedule", "execute": False},
                {"name": "owner-sched-cmd", "kind": "schedule", "execute": True},
            ):
                with self.assertLogs("telegram_user_mcp.triggers.tools", level=logging.WARNING) as logs:
                    with self.assertRaises(ValueError, msg=f"expected delete rejection for {del_payload}"):
                        specs["telegram_webhook_delete"].handler(del_payload, ctx)
                self.assertIn("rejected owner_managed", "\n".join(logs.output))

            # Rules file must remain unchanged
            self.assertEqual(ctx.config.rules_file.read_text(encoding="utf-8"), seed_text)

    def test_secret_redaction_secret_env_restriction_strict_bools_and_concurrency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = _make_ctx(root, allow_hosts=("hooks.example.com",))
            specs = _tool_map(ctx)

            # Seed an owner-managed rule with Authorization header, query secret, and custom secret_env
            ctx.config.rules_file.parent.mkdir(parents=True, exist_ok=True)
            owner_seed = {
                "rules": [
                    {
                        "name": "owner-secret-rule",
                        "pattern": "billing",
                        "webhook": {
                            "url": "https://hooks.example.com/webhooks/123/PATH_TOKEN_SECRET?token=QUERY_SECRET_VALUE",
                            "secret_env": "TG_API_HASH",
                            "headers": {"Authorization": "Bearer OWNER_AUTH_SECRET"},
                        },
                    }
                ],
                "schedules": [],
            }
            ctx.config.rules_file.write_text(json.dumps(owner_seed, indent=2) + "\n", encoding="utf-8")

            # 1. List must redact header values, URL secrets, and secret_env name
            listed_raw = specs["telegram_webhook_list"].handler({}, ctx)
            for leaked in ("OWNER_AUTH_SECRET", "QUERY_SECRET_VALUE", "PATH_TOKEN_SECRET", "TG_API_HASH"):
                self.assertNotIn(leaked, listed_raw)
            listed = json.loads(listed_raw)
            wh_pub = listed["rules"][0]["webhook"]
            self.assertEqual(wh_pub["headers"], {"Authorization": "[redacted]"})
            self.assertEqual(wh_pub["url"], "https://hooks.example.com")
            self.assertTrue(wh_pub["has_secret_env"])
            self.assertNotIn("secret_env", wh_pub)

            # 2. Owner-managed custom secret_env rule cannot be updated, deleted, or test-delivered via MCP
            for fn_name, payload in (
                ("telegram_webhook_update", {"name": "owner-secret-rule", "enabled": False, "execute": True}),
                ("telegram_webhook_delete", {"name": "owner-secret-rule", "execute": True}),
                (
                    "telegram_webhook_test",
                    {"rule": "owner-secret-rule", "text": "billing", "deliver": True, "execute": True},
                ),
            ):
                with self.assertRaises(ValueError, msg=f"{fn_name} should reject custom secret_env"):
                    specs[fn_name].handler(payload, ctx)

            # 3. MCP create/update rejects arbitrary secret_env and allows TG_WEBHOOK_SECRET*
            for bad_env in ("TG_MCP_TOKEN", "TG_API_HASH", "TG_WEBHOOK_SECRET_FILE", "MY_CUSTOM_SECRET"):
                with self.assertRaises(ValueError):
                    specs["telegram_webhook_create"].handler(
                        {
                            "name": "oracle-try",
                            "pattern": "x",
                            "webhook": {
                                "url": "https://hooks.example.com/hook",
                                "secret_env": bad_env,
                            },
                            "execute": True,
                        },
                        ctx,
                    )

            # Allowed TG_WEBHOOK_SECRET_CUSTOM succeeds, redacts preview/response, keeps full data on disk
            dry_create = specs["telegram_webhook_create"].handler(
                {
                    "name": "safe-wh",
                    "pattern": "invoice",
                    "webhook": {
                        "url": "https://hooks.example.com/alerts?token=CREATE_QUERY_SECRET",
                        "secret_env": "TG_WEBHOOK_SECRET_BILLING",
                        "headers": {"Authorization": "Bearer CREATE_HEADER_SECRET"},
                    },
                    "execute": False,
                },
                ctx,
            )
            self.assertNotIn("CREATE_QUERY_SECRET", dry_create)
            self.assertNotIn("CREATE_HEADER_SECRET", dry_create)
            self.assertNotIn("TG_WEBHOOK_SECRET_BILLING", dry_create)

            ctx.config.rules_file.chmod(0o644)
            created_raw = specs["telegram_webhook_create"].handler(
                {
                    "name": "safe-wh",
                    "pattern": "invoice",
                    "webhook": {
                        "url": "https://hooks.example.com/alerts?token=CREATE_QUERY_SECRET",
                        "secret_env": "TG_WEBHOOK_SECRET_BILLING",
                        "headers": {"Authorization": "Bearer CREATE_HEADER_SECRET"},
                    },
                    "execute": True,
                },
                ctx,
            )
            self.assertNotIn("CREATE_QUERY_SECRET", created_raw)
            self.assertNotIn("CREATE_HEADER_SECRET", created_raw)
            # Storage file retains lossless values for tg_triggers.py
            stored = json.loads(ctx.config.rules_file.read_text(encoding="utf-8"))
            self.assertEqual(stat.S_IMODE(ctx.config.rules_file.stat().st_mode), 0o600)
            stored_safe = next(r for r in stored["rules"] if r["name"] == "safe-wh")
            self.assertEqual(stored_safe["webhook"]["secret_env"], "TG_WEBHOOK_SECRET_BILLING")
            self.assertEqual(stored_safe["webhook"]["headers"]["Authorization"], "Bearer CREATE_HEADER_SECRET")

            # Preview in delete and test also redacts secrets
            del_preview = specs["telegram_webhook_delete"].handler({"name": "safe-wh", "execute": False}, ctx)
            self.assertNotIn("CREATE_QUERY_SECRET", del_preview)
            self.assertNotIn("CREATE_HEADER_SECRET", del_preview)
            test_preview = specs["telegram_webhook_test"].handler(
                {"rule": "safe-wh", "text": "invoice", "deliver": True, "execute": False},
                ctx,
            )
            self.assertNotIn("CREATE_QUERY_SECRET", test_preview)

            # 4. String "false" for execute/deliver is rejected instead of executing!
            app = ServerApp(ctx.config, runner=ctx.runner)
            err_del = app.call_tool("telegram_webhook_delete", {"name": "safe-wh", "execute": "false"})
            self.assertTrue(err_del is not None and err_del.startswith("Error:"))
            with self.assertRaises(ValueError):
                specs["telegram_webhook_delete"].handler({"name": "safe-wh", "execute": "false"}, ctx)
            with self.assertRaises(ValueError):
                specs["telegram_webhook_create"].handler(
                    {
                        "name": "str-bool",
                        "pattern": "x",
                        "webhook": {"url": "https://hooks.example.com/x"},
                        "execute": "false",
                    },
                    ctx,
                )
            with self.assertRaises(ValueError):
                specs["telegram_webhook_test"].handler(
                    {"rule": "safe-wh", "text": "invoice", "deliver": "false"},
                    ctx,
                )
            # safe-wh must still exist on disk
            reloaded = RulesDocument.from_raw(json.loads(ctx.config.rules_file.read_text(encoding="utf-8")))
            self.assertIn("safe-wh", [r.name for r in reloaded.rules])

            # 5. Concurrent creates under lock must not lose any updates
            errors: list[Exception] = []
            barrier = threading.Barrier(8)

            def worker(idx: int) -> None:
                try:
                    barrier.wait()
                    specs["telegram_webhook_create"].handler(
                        {
                            "name": f"concurrent-rule-{idx}",
                            "pattern": f"kw-{idx}",
                            "webhook": {"url": f"https://hooks.example.com/r{idx}"},
                            "execute": True,
                        },
                        ctx,
                    )
                except Exception as exc:  # pragma: no cover - test failure collector
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            final_doc = RulesDocument.from_raw(json.loads(ctx.config.rules_file.read_text(encoding="utf-8")))
            final_names = {r.name for r in final_doc.rules}
            for i in range(8):
                self.assertIn(f"concurrent-rule-{i}", final_names)

    def test_webhook_test_offline_and_real_delivery_and_history(self) -> None:
        received: list[tuple[dict[str, str], dict[str, Any]]] = []

        class _Receiver(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                received.append(({k.lower(): v for k, v in self.headers.items()}, json.loads(body)))
                resp = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Receiver)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ctx = _make_ctx(root, allow_hosts=("127.0.0.1",), secret="test-hmac-secret")
                specs = _tool_map(ctx)

                specs["telegram_webhook_create"].handler(
                    {
                        "name": "invoice-rule",
                        "pattern": r"invoice\s+#\d+",
                        "webhook": {"url": f"http://127.0.0.1:{port}/wh"},
                        "execute": True,
                    },
                    ctx,
                )

                # Offline match test
                offline = json.loads(
                    specs["telegram_webhook_test"].handler(
                        {"text": "Invoice #42 ready", "chat_id": 123, "sender_id": 456},
                        ctx,
                    )
                )
                self.assertEqual(offline["matched"], ["invoice-rule"])
                self.assertEqual(received, [])

                # deliver=True without execute=True does NOT make HTTP request
                preview = json.loads(
                    specs["telegram_webhook_test"].handler(
                        {"text": "Invoice #42 ready", "deliver": True, "execute": False},
                        ctx,
                    )
                )
                self.assertEqual(preview["delivery"]["url"], f"http://127.0.0.1:{port}")
                self.assertTrue(preview["delivery"]["dry_run"])
                self.assertEqual(received, [])

                # deliver=True with execute=True performs real POST and records history
                live = json.loads(
                    specs["telegram_webhook_test"].handler(
                        {
                            "text": "Invoice #42 ready",
                            "chat_id": 123,
                            "sender_id": 456,
                            "deliver": True,
                            "execute": True,
                        },
                        ctx,
                    )
                )
                self.assertNotIn("/wh", json.dumps(live))
                self.assertTrue(live["delivery"]["ok"])
                self.assertEqual(live["delivery"]["status_code"], 200)
                self.assertIn("delivery_id", live["delivery"])
                self.assertIn("duration_ms", live["delivery"])
                self.assertEqual(len(received), 1)
                req_headers, req_body = received[0]
                self.assertEqual(req_headers["x-telegram-mcp-event"], "webhook.test")
                self.assertTrue(req_body["test"])
                self.assertNotIn("text", req_body)

                # History tool reads recorded delivery + filters by rule
                append_delivery_record(
                    ctx.config.webhook_history_file,
                    {
                        "delivery_id": "other-1",
                        "timestamp": "2026-01-01T00:00:00Z",
                        "rule": "other-rule",
                        "event": "message",
                        "target_host": "127.0.0.1",
                        "target_path": "/other",
                        "ok": False,
                        "status_code": 500,
                        "attempts": 1,
                        "duration_ms": 10,
                        "error": "HTTP 500",
                    },
                )
                hist_all = json.loads(specs["telegram_webhook_history"].handler({"limit": 10}, ctx))
                self.assertEqual(hist_all["count"], 2)
                hist_filtered = json.loads(
                    specs["telegram_webhook_history"].handler({"rule": "invoice-rule"}, ctx)
                )
                self.assertEqual(hist_filtered["count"], 1)
                self.assertEqual(hist_filtered["deliveries"][0]["rule"], "invoice-rule")
                self.assertEqual(len(read_delivery_history(ctx.config.webhook_history_file)), 2)
        finally:
            server.shutdown()
            server.server_close()

    def test_concurrent_hook_requests_use_rotated_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _make_ctx(Path(tmp))
            path = ctx.config.inbound_hooks_file
            path.parent.mkdir(parents=True)
            hook = {"name": "saved", "action": "notify_saved", "secret_env": "TEST_OLD"}
            path.write_text(json.dumps([hook]))
            action = mock.Mock(return_value="sent")
            dispatch = InboundHookDispatcher(ctx, action)
            old_headers = {"X-Hook-Secret": "old"}
            with mock.patch.dict(os.environ, {"TEST_OLD": "old", "TEST_ROTATED": "new"}):
                self.assertEqual(dispatch("saved", old_headers, b"{}")[0], 200)
                action.reset_mock()
                path.write_text(json.dumps([dict(hook, secret_env="TEST_ROTATED")]))
                reading, release, checking = threading.Event(), threading.Event(), threading.Event()
                from telegram_user_mcp.triggers.tools import _load_inbound_hooks

                def paused_load(path):
                    reading.set()
                    if not release.wait(3):
                        raise AssertionError("reload not released")
                    return _load_inbound_hooks(path)

                def second_request():
                    checking.set()
                    return dispatch("saved", old_headers, b"{}")

                with (
                    mock.patch("telegram_user_mcp.triggers.tools._load_inbound_hooks", paused_load),
                    ThreadPoolExecutor(max_workers=2) as pool,
                ):
                    fresh = pool.submit(dispatch, "saved", {"X-Hook-Secret": "new"}, b"{}")
                    try:
                        self.assertTrue(reading.wait(2))
                        stale = pool.submit(second_request)
                        self.assertTrue(checking.wait(2))
                        with self.assertRaises(TimeoutError):
                            stale.result(timeout=0.1)
                    finally:
                        release.set()
                    self.assertEqual(fresh.result(timeout=2)[0], 200)
                    self.assertEqual(stale.result(timeout=2)[0], 401)
                action.assert_called_once()

    def test_inbound_hook_dispatcher_auth_actions_pinning_and_logging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = _make_ctx(root)
            calls: list[tuple[str, dict[str, Any]]] = []

            def fake_call_tool(name: str, args: dict[str, Any]) -> str | None:
                calls.append((name, args))
                if name == "telegram_export":
                    return json.dumps({"job": "exp-1", "status": "running"})
                return "sent ok"

            dispatcher = InboundHookDispatcher(ctx, fake_call_tool)

            # Missing inbound hooks file -> 404
            self.assertEqual(dispatcher("deploy", {}, b"{}")[0], 404)

            secret_file = root / "hook-secret.txt"
            secret_file.write_text("file-secret-value\n", encoding="utf-8")
            ctx.config.inbound_hooks_file.parent.mkdir(parents=True, exist_ok=True)
            ctx.config.inbound_hooks_file.write_text(
                json.dumps(
                    {
                        "hooks": [
                            {
                                "name": "saved",
                                "action": "notify_saved",
                                "secret_env": "TEST_HOOK_SECRET_1",
                                "template": "Build $status on $repo_name",
                            },
                            {
                                "name": "dm",
                                "action": "post_private",
                                "target": "@pinned_user",
                                "secret_file": str(secret_file),
                                "max_chars": 5000,  # capped to 4000
                            },
                            {
                                "name": "rich",
                                "action": "rich_send",
                                "target": "12345",
                                "secret_env": "TEST_HOOK_SECRET_1",
                                "template": "**Alert**: $msg",
                            },
                            {
                                "name": "exp",
                                "action": "trigger_export",
                                "target": "@backup_chat",
                                "media": "photo,document",
                                "secret_env": "TEST_HOOK_SECRET_1",
                            },
                            {
                                "name": "disabled",
                                "enabled": False,
                                "action": "notify_saved",
                                "secret_env": "TEST_HOOK_SECRET_1",
                            },
                            {
                                "name": "no-secret",
                                "action": "notify_saved",
                                "secret_env": "UNSET_HOOK_SECRET_VAR",
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )

            # Disabled -> 404, missing secret -> 403
            self.assertEqual(dispatcher("disabled", {"X-Hook-Secret": "x"}, b"{}")[0], 404)
            self.assertEqual(dispatcher("no-secret", {"X-Hook-Secret": "x"}, b"{}")[0], 403)

            env_key = "TEST_HOOK_SECRET_1"
            prev = os.environ.get(env_key)
            os.environ[env_key] = "super-secret-token"
            try:
                # Wrong secret / missing auth -> 401
                self.assertEqual(dispatcher("saved", {}, b"{}")[0], 401)
                self.assertEqual(dispatcher("saved", {"X-Hook-Secret": "wrong"}, b"{}")[0], 401)

                # Invalid JSON / non-object JSON -> 400
                self.assertEqual(
                    dispatcher("saved", {"x-hook-secret": "super-secret-token"}, b"{bad")[0], 400
                )
                self.assertEqual(
                    dispatcher("saved", {"x-hook-secret": "super-secret-token"}, b"[1,2]")[0], 400
                )

                # Valid X-Hook-Secret + nested template + pinned action/target override attempt
                body = json.dumps(
                    {
                        "action": "post_private",
                        "target": "@attacker",
                        "status": "green",
                        "repo": {"name": "telegram-user-mcp"},
                        "secret_body_marker": "CONFIDENTIAL_BODY_TEXT",
                    }
                ).encode("utf-8")
                with self.assertLogs("telegram_user_mcp.triggers.tools", level=logging.DEBUG) as logs:
                    status, resp = dispatcher("saved", {"x-hook-secret": "super-secret-token"}, body)
                self.assertEqual(status, 200)
                self.assertTrue(resp["ok"])
                self.assertEqual(
                    calls[-1],
                    (
                        "telegram_post",
                        {"target": "me", "text": "Build green on telegram-user-mcp", "execute": True},
                    ),
                )
                joined_logs = "\n".join(logs.output)
                self.assertIn("hook=saved action=notify_saved status=200", joined_logs)
                self.assertNotIn("super-secret-token", joined_logs)
                self.assertNotIn("CONFIDENTIAL_BODY_TEXT", joined_logs)

                # Valid X-Hub-Signature-256 via secret_file + 4000-char cap
                long_msg = "A" * 4500
                dm_body = json.dumps({"message": long_msg}).encode("utf-8")
                sig = sign_payload(dm_body, "file-secret-value")
                status, _ = dispatcher("dm", {"X-Hub-Signature-256": sig}, dm_body)
                self.assertEqual(status, 200)
                self.assertEqual(calls[-1][0], "telegram_post")
                self.assertEqual(calls[-1][1]["target"], "@pinned_user")
                self.assertEqual(len(calls[-1][1]["text"]), 4000)

                # rich_send action
                rich_body = json.dumps({"msg": "Disk 95%"}).encode("utf-8")
                status, _ = dispatcher("rich", {"X-Hook-Secret": "super-secret-token"}, rich_body)
                self.assertEqual(status, 200)
                self.assertEqual(
                    calls[-1],
                    (
                        "telegram_rich_send",
                        {"target": "12345", "markdown": "**Alert**: Disk 95%", "execute": True},
                    ),
                )

                # trigger_export action with media
                status, _ = dispatcher("exp", {"X-Hook-Secret": "super-secret-token"}, b"")
                self.assertEqual(status, 200)
                self.assertEqual(
                    calls[-1],
                    ("telegram_export", {"target": "@backup_chat", "media": "photo,document"}),
                )

                # Downstream tool error returns 502
                err_dispatcher = InboundHookDispatcher(ctx, lambda _n, _a: "Error: boom")
                status, err_resp = err_dispatcher(
                    "saved", {"X-Hook-Secret": "super-secret-token"}, b"{}"
                )
                self.assertEqual(status, 502)
                self.assertFalse(err_resp["ok"])
            finally:
                if prev is None:
                    os.environ.pop(env_key, None)
                else:
                    os.environ[env_key] = prev


if __name__ == "__main__":
    unittest.main()
