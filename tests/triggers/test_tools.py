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
