"""BB Inbox receiver contract with a private rules file and no network."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from telegram_user_mcp.infrastructure.config import trigger_paths
from telegram_user_mcp.infrastructure.webhooks import verify_signature
from telegram_user_mcp.triggers.models import BB_SIGNING_ENV, TriggerEvent
from telegram_user_mcp.triggers.services import RuleEngine, load_rules_document
from tests.triggers.test_tools import _make_ctx, _tool_map

URL = "https://hooks.example.com/api/v1/plugins/telegram-inbox/http/events"


def dispatch(root, args, settings):
    ctx = _make_ctx(root)
    tools = _tool_map(ctx)
    tools["telegram_webhook_create"].handler(dict(args, execute=True), ctx)
    paths = trigger_paths(str(root), environ={"TG_ROOT": str(root), "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"})
    doc = load_rules_document(ctx.config.rules_file)
    packets = []

    def transport(url, body, headers, timeout):
        packets.append({"url": url, "body": body.decode(), "headers": headers})
        return 200, b"sent"

    engine = RuleEngine(doc, paths, transport=transport)
    rule = doc.rules[0]
    event = TriggerEvent(event_type="message", chat_id=123, sender_id=123, message_id=57,
                         is_private=True, text="untrusted content", date=datetime.now(timezone.utc).isoformat())
    assert rule.matches_event(event)
    with patch.dict(os.environ, settings):
        asyncio.run(engine.dispatch_rule(rule, event))
    return packets


class InboxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.key = secrets.token_hex(32)
        env = patch.dict(os.environ, {BB_SIGNING_ENV: self.key, "TG_BB_WEBHOOK_URL": URL})
        env.start()
        self.addCleanup(env.stop)
        self.ctx = _make_ctx(self.root)
        self.tools = _tool_map(self.ctx)
        self.args = dict(name="bb-inbox-" + "a" * 24, chat_ids=[123], from_ids=[123],
                         private_only=True, bb_inbox=True, events=["message", "album"])

    def call(self, operation, **args):
        return json.loads(self.tools["telegram_webhook_" + operation].handler(args, self.ctx))

    def test_preview_and_lifecycle(self):
        self.assertIn("bb_inbox", self.tools["telegram_webhook_create"].input_schema["properties"])
        preview = self.call("create", **self.args)
        self.assertTrue(preview["dry_run"])
        self.assertTrue(preview["rule"]["webhook"]["bb_inbox"])
        self.assertNotIn(self.key, str(preview))
        self.assertFalse(self.ctx.config.rules_file.exists())
        self.call("create", **self.args, execute=True)
        name = self.args["name"]
        for updates in ({"webhook": {"url": URL}}, {"chat_ids": []}, {"name": "other"},
                        {"chat_ids": [456], "from_ids": [456]}):
            with self.assertRaises(ValueError):
                self.call("update", name=name, updates=updates, execute=True)
        self.call("update", name=name, enabled=False, execute=True)
        self.assertFalse(self.call("list")["rules"][0]["enabled"])
        self.call("delete", name=name, execute=True)
        self.assertEqual(self.call("list")["rules"], [])

    def test_reject_unsafe_configuration(self):
        for changes in (dict(from_ids=[]), dict(chat_ids=[]), dict(private_only=False),
                        dict(events=["edit"]), dict(webhook={"url": URL}), dict(kind="schedule"),
                        dict(bb_inbox=False, webhook={"url": URL, "secret_env": BB_SIGNING_ENV})):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.call("create", **(self.args | changes), execute=True)
        for settings in ({BB_SIGNING_ENV: ""}, {"TG_BB_WEBHOOK_URL": URL.replace("https:", "http:")},
                         {"TG_BB_WEBHOOK_URL": URL.replace("hooks.example.com", "blocked.invalid")}):
            with patch.dict(os.environ, settings), self.assertRaises(ValueError):
                self.call("create", **self.args, execute=True)
        self.assertFalse(self.ctx.config.rules_file.exists())

    def test_signed_metadata_only(self):
        packet, = dispatch(self.root, self.args, {})
        self.assertEqual(packet["url"], URL)
        self.assertNotIn("untrusted", packet["body"])
        self.assertTrue(verify_signature(packet["body"].encode(), self.key,
                                         packet["headers"]["X-Telegram-MCP-Signature-256"]))

    def test_delivery_preview_rechecks_signing_config(self):
        self.call("create", **self.args, execute=True)
        for settings in ({BB_SIGNING_ENV: ""}, {"TG_BB_WEBHOOK_URL": URL.replace("/api/", "/v2/api/")}):
            with patch.dict(os.environ, settings), self.assertRaises(ValueError):
                self.call("test", rule=self.args["name"], deliver=True, execute=False)

    def test_group_scope(self):
        args = self.args | dict(chat_ids=[-100123], private_only=False)
        for senders in ([], [123]):
            self.assertTrue(self.call("create", **(args | dict(from_ids=senders)))["dry_run"])
        for changes in (dict(from_ids=[123, 456]), dict(from_ids=[-1]), dict(private_only=True)):
            with self.assertRaises(ValueError):
                self.call("create", **(args | changes))

    def test_missing_listener_key_fails_closed(self):
        with self.assertLogs("tg-triggers", level="ERROR"):
            self.assertEqual(dispatch(self.root, self.args, {BB_SIGNING_ENV: ""}), [])
