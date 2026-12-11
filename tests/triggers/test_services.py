"""Unit tests for telegram_user_mcp.triggers.services."""
from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import signal
import stat
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from telegram_user_mcp.infrastructure.config import trigger_paths
from telegram_user_mcp.infrastructure.webhooks import read_delivery_history, verify_signature
from telegram_user_mcp.triggers.models import (
    RulesDocument,
    ScheduledRule,
    TriggerEvent,
    TriggerRule,
    parse_rules_document,
)
from telegram_user_mcp.triggers.services import (
    RuleEngine,
    ScheduleRunner,
    fire,
    load_rules,
    load_rules_snapshot,
    matching,
    watch_rules_file,
)


class _FakeScheduleGateway:
    def __init__(self) -> None:
        self.folder_map: dict[str, set[int]] = {"Work": {101, 102}}
        self.messages_by_chat: dict[int, list[dict[str, Any]]] = {}
        self.unread_dialogs: list[dict[str, Any]] = []
        self.export_calls: list[tuple[int, int, str]] = []

    async def resolve_folder_chat_ids(self, folder: str) -> set[int]:
        return set(self.folder_map.get(folder, set()))

    async def fetch_chat_messages(
        self,
        chat_id: int,
        *,
        min_id: int = 0,
        limit: int | None = None,
        cutoff: datetime | None = None,
    ) -> list[dict[str, Any]]:
        rows = [
            m
            for m in self.messages_by_chat.get(chat_id, [])
            if m["id"] > min_id and (cutoff is None or m["date"] >= cutoff)
        ]
        return rows[:limit] if limit is not None else rows

    async def list_unread_private_dialogs(self) -> list[dict[str, Any]]:
        return list(self.unread_dialogs)

    async def export_chat_incremental(
        self,
        chat_id: int,
        *,
        min_id: int = 0,
        job_dir: Path,
        media: str = "none",
    ) -> dict[str, Any]:
        self.export_calls.append((chat_id, min_id, media))
        rows = [m for m in self.messages_by_chat.get(chat_id, []) if m["id"] > min_id]
        if not rows:
            return {
                "chat_id": chat_id,
                "min_id": min_id,
                "max_id": min_id,
                "count": 0,
                "result_path": None,
            }
        job_dir.mkdir(parents=True, exist_ok=True)
        result_path = job_dir / "result.json"
        result_path.write_text(json.dumps({"messages": rows}, default=str), encoding="utf-8")
        max_id = max(int(m["id"]) for m in rows)
        return {
            "chat_id": chat_id,
            "min_id": min_id,
            "max_id": max_id,
            "count": len(rows),
            "result_path": str(result_path),
        }


def _parallel_runner(root: str, gw: _FakeScheduleGateway) -> ScheduleRunner:
    paths = trigger_paths(root, environ={"TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"})
    doc = RulesDocument.from_raw({"schedules": [
        {"name": name, "kind": "daily_digest", "interval_minutes": 5, "chat_ids": [cid],
         "webhook": {"url": "https://hooks.example.com"}}
        for name, cid in (("slow", 1), ("other", 2))
    ]})
    return ScheduleRunner(doc, paths, gw, transport=lambda *_: 200)


def _run_slow_schedule(root: str, entered: Any, release: Any) -> None:
    class PausedGateway(_FakeScheduleGateway):
        async def fetch_chat_messages(self, chat_id: int, **kwargs: Any) -> list:
            entered.set()
            if not release.wait(10):
                raise TimeoutError("test did not release schedule")
            return [{"id": 8, "text": "first"}]

    asyncio.run(_parallel_runner(root, PausedGateway()).run_schedule_once("slow"))


class TriggerServicesTests(unittest.TestCase):
    def test_parallel_processes_skip_busy_job_and_merge_distinct_checkpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = multiprocessing.get_context("spawn")
            entered, release = ctx.Event(), ctx.Event()
            child = ctx.Process(target=_run_slow_schedule, args=(tmp, entered, release))
            child.start()
            try:
                self.assertTrue(entered.wait(10))
                gw = _FakeScheduleGateway()
                gw.messages_by_chat[2] = [{"id": 12, "date": datetime.now(timezone.utc)}]
                runner = _parallel_runner(tmp, gw)
                busy = asyncio.run(runner.run_schedule_once("slow"))
                self.assertEqual(busy["skipped"], "already_running")
                due = asyncio.run(runner.run_due())
                self.assertEqual([r["schedule"] for r in due], ["other"])
            finally:
                release.set()
                child.join(10)
            self.assertEqual(child.exitcode, 0)
            for name, expected in (("slow", {"1": 8}), ("other", {"2": 12})):
                self.assertEqual(runner.get_schedule_state(name)["last_message_ids"], expected)
            self.assertEqual(asyncio.run(runner.run_due()), [])


    def test_load_rules_and_matching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = Path(tmp) / "rules.json"
            rules_path.write_text(
                json.dumps(
                    [
                        {
                            "name": "alpha",
                            "from_ids": [42],
                            "pattern": "deploy",
                            "argv": ["echo", "go"],
                        },
                        {
                            "name": "beta",
                            "pattern": "other",
                            "argv": ["echo", "no"],
                        },
                    ]
                ),
                encoding="utf-8",
            )
            rules = load_rules(rules_path)
            self.assertEqual(len(rules), 2)
            hits = list(matching(rules, 42, 42, True, "Please DEPLOY now"))
            self.assertEqual([r.name for r in hits], ["alpha"])

    def test_fire_success_logs_and_sets_env(self) -> None:
        rule = TriggerRule.from_dict(
            {
                "name": "env-check",
                "pattern": ".*",
                "argv": [
                    sys.executable,
                    "-c",
                    (
                        "import os; "
                        "print(os.environ['TG_TRIGGER_RULE'], "
                        "os.environ['TG_TRIGGER_CHAT_ID'], "
                        "os.environ['TG_TRIGGER_SENDER_ID'], "
                        "os.environ['TG_TRIGGER_MESSAGE_ID'])"
                    ),
                ],
            }
        )
        with self.assertLogs("tg-triggers", level="INFO") as cm:
            asyncio.run(fire(rule, timeout=5, chat_id=11, sender_id=22, message_id=33))

        joined = "\n".join(cm.output)
        self.assertIn("fire rule=env-check chat=11 sender=22 msg=33", joined)
        self.assertIn("done rule=env-check exit=0 out=env-check 11 22 33", joined)

    def test_fire_timeout_logs_error(self) -> None:
        rule = TriggerRule.from_dict(
            {
                "name": "slow",
                "pattern": ".*",
                "argv": [sys.executable, "-c", "import time; time.sleep(5)"],
            }
        )
        with self.assertLogs("tg-triggers", level="INFO") as cm:
            asyncio.run(fire(rule, timeout=0.05, chat_id=1, sender_id=2, message_id=3))

        joined = "\n".join(cm.output)
        self.assertIn("timeout rule=slow after 0.05s", joined)

    def test_folder_authorization_is_fresh_and_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = trigger_paths(
                tmp,
                environ={"TG_ROOT": tmp, "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"},
            )
            doc = RulesDocument(
                rules=(
                    TriggerRule.from_dict(
                        {
                            "name": "folder-watch",
                            "folder": "Work",
                            "events": ["message"],
                            "webhook": {"url": "https://hooks.example.com/work"},
                        }
                    ),
                )
            )
            ev = TriggerEvent(event_type="message", chat_id=100, sender_id=5)
            lookup = mock.AsyncMock(side_effect=[{100}, set(), {100}, OSError(), {100}])
            engine = RuleEngine(doc, paths, resolve_folder_fn=lookup)
            for authorized in (True, False, True, False, True):
                hits = asyncio.run(engine.match_event_async(ev))
                self.assertEqual(bool(hits), authorized)

    def test_rule_engine_payload_modes_hmac_and_log_safety(self) -> None:
        captured: list[tuple[str, bytes, dict[str, str]]] = []

        def fake_transport(
            url: str, body: bytes, headers: dict[str, str], timeout: int
        ) -> tuple[int, bytes]:
            captured.append((url, body, dict(headers)))
            return 202, b'{"accepted":true}'

        with tempfile.TemporaryDirectory() as tmp:
            paths = trigger_paths(
                tmp,
                environ={
                    "TG_ROOT": tmp,
                    "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com",
                    "TG_WEBHOOK_SECRET": "top-secret-hmac",
                },
            )
            meta_rule = TriggerRule.from_dict(
                {
                    "name": "meta-hook",
                    "events": ["message"],
                    "webhook": {
                        "url": "https://hooks.example.com/meta",
                        "payload_mode": "metadata",
                        "headers": {"X-Custom": "yes"},
                    },
                }
            )
            full_rule = TriggerRule.from_dict(
                {
                    "name": "full-hook",
                    "events": ["message"],
                    "webhook": {
                        "url": "https://hooks.example.com/full",
                        "payload_mode": "full",
                        "secret_env": "CUSTOM_HOOK_SECRET",
                    },
                }
            )
            engine = RuleEngine(
                RulesDocument(rules=(meta_rule, full_rule)),
                paths,
                transport=fake_transport,
                sleep_fn=lambda _s: None,
            )
            event = TriggerEvent(
                event_type="message",
                chat_id=-10042,
                sender_id=77,
                message_id=501,
                message_ids=(),
                is_private=False,
                text="PRIVATE_TEXT_BODY",
                media_type="photo",
                is_mention=True,
                is_reply_to_me=True,
                chat_title="Secret Group",
                sender_username="alice",
                date="2026-12-10T20:00:00+00:00",
            )
            with mock.patch.dict(os.environ, {"CUSTOM_HOOK_SECRET": "custom-secret"}, clear=False):
                with self.assertLogs("tg-triggers", level="INFO") as cm:
                    asyncio.run(engine.dispatch_rule(meta_rule, event))
                    asyncio.run(engine.dispatch_rule(full_rule, event))

            self.assertEqual(len(captured), 2)
            meta_body = json.loads(captured[0][1].decode("utf-8"))
            self.assertNotIn("text", meta_body)
            self.assertNotIn("chat_title", meta_body)
            self.assertNotIn("sender_username", meta_body)
            self.assertEqual(meta_body["rule"], "meta-hook")
            self.assertEqual(meta_body["media_type"], "photo")
            self.assertTrue(
                verify_signature(
                    captured[0][1],
                    "top-secret-hmac",
                    captured[0][2]["X-Telegram-MCP-Signature-256"],
                )
            )
            self.assertEqual(captured[0][2]["X-Custom"], "yes")

            full_body = json.loads(captured[1][1].decode("utf-8"))
            self.assertEqual(full_body["text"], "PRIVATE_TEXT_BODY")
            self.assertEqual(full_body["chat_title"], "Secret Group")
            self.assertEqual(full_body["sender_username"], "alice")
            self.assertTrue(
                verify_signature(
                    captured[1][1],
                    "custom-secret",
                    captured[1][2]["X-Telegram-MCP-Signature-256"],
                )
            )

            log_output = "\n".join(cm.output)
            self.assertNotIn("PRIVATE_TEXT_BODY", log_output)
            self.assertNotIn("top-secret-hmac", log_output)
            self.assertNotIn("custom-secret", log_output)

            assert paths.webhook_history_file is not None
            history = read_delivery_history(paths.webhook_history_file, limit=10)
            self.assertEqual(len(history), 2)

    def test_reload_cancels_only_stale_debounced_actions(self) -> None:
        async def exercise(paths, replacement):
            def rule(name, delay):
                return {"name": name, "events": ["message"], "debounce_seconds": delay,
                        "webhook": {"url": "https://hooks.example.com/" + name}}
            changing, stable = rule("changing", 60), rule("stable", 0.02)
            doc = RulesDocument.from_raw([changing, stable])
            transport = mock.Mock(return_value=200)
            engine = RuleEngine(doc, paths, transport=transport)
            event = TriggerEvent(event_type="message")
            pending = [asyncio.create_task(engine.dispatch_rule(r, event)) for r in doc.rules]
            await asyncio.sleep(0)
            rules = [stable] if replacement is None else [dict(changing, **replacement), stable]
            engine.update_document(RulesDocument.from_raw(rules))
            await asyncio.wait_for(asyncio.gather(*pending), timeout=1)
            transport.assert_called_once()
            self.assertEqual(transport.call_args.args[0], stable["webhook"]["url"])

        with tempfile.TemporaryDirectory() as tmp:
            paths = trigger_paths(tmp, environ={"TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"})
            for replacement in (None, {"enabled": False}, {"webhook": {"url": "https://hooks.example.com/new"}}):
                with self.subTest(replacement=replacement):
                    asyncio.run(exercise(paths, replacement))

    def test_reload_during_delivery_blocks_retry_to_old_target(self) -> None:
        async def exercise(paths):
            started, release = asyncio.Event(), threading.Event()
            loop = asyncio.get_running_loop()

            def backoff(_delay):
                loop.call_soon_threadsafe(started.set)
                if not release.wait(2):
                    raise AssertionError("reload did not release backoff")

            doc = RulesDocument.from_raw([{"name": "retry", "events": ["message"],
                                           "webhook": {"url": "https://hooks.example.com/"}}])
            transport = mock.Mock(return_value=503)
            engine = RuleEngine(doc, paths, transport=transport, sleep_fn=backoff)
            task = asyncio.create_task(engine.dispatch_rule(doc.rules[0], TriggerEvent(event_type="message")))
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                engine.update_document(RulesDocument())
            finally:
                release.set()
            result = await task
            self.assertEqual(result["webhook"]["error"], "rule_changed")
            transport.assert_called_once()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(exercise(trigger_paths(tmp, environ={"TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"})))

    def test_digest_checks_schedule_after_fetch_and_before_each_retry(self) -> None:
        rule = {"name": "digest", "kind": "daily_digest", "interval_minutes": 5, "chat_ids": [1],
                "webhook": {"url": "https://hooks.example.com", "payload_mode": "full"}}
        doc = RulesDocument.from_raw({"schedules": [rule]})
        disabled = RulesDocument.from_raw({"schedules": [dict(rule, enabled=False)]})

        async def exercise(paths, when):
            loop = asyncio.get_running_loop()
            waiting, release = asyncio.Event(), threading.Event()

            def backoff(_delay):
                loop.call_soon_threadsafe(waiting.set)
                if not release.wait(2):
                    raise AssertionError("retry not released")

            async def fetch(*args, **kwargs):
                if when == "fetch":
                    runner.update_document(disabled)
                    runner.update_document(doc)  # must not revive the old run
                else:
                    runner.update_document(RulesDocument.from_raw({"schedules": [rule]}))
                return [{"id": 7, "text": "test message"}]

            gw = _FakeScheduleGateway()
            gw.fetch_chat_messages = mock.AsyncMock(side_effect=fetch)
            transport = mock.Mock(return_value=503)
            runner = ScheduleRunner(doc, paths, gw, transport=transport, sleep_fn=backoff)
            task = asyncio.create_task(runner.run_schedule_once("digest"))
            if when == "retry":
                try:
                    await asyncio.wait_for(waiting.wait(), timeout=2)
                    runner.update_document(disabled)
                finally:
                    release.set()
            result = await task
            if when == "fetch":
                transport.assert_not_called()
                self.assertFalse(result["dispatched"])
                self.assertEqual(runner.get_schedule_state("digest"), {})
            else:
                transport.assert_called_once()
                self.assertEqual(result["delivery"]["webhook"]["error"], "rule_changed")

        for when in ("fetch", "retry"):
            with self.subTest(when=when), tempfile.TemporaryDirectory() as tmp:
                paths = trigger_paths(tmp, environ={"TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"})
                asyncio.run(exercise(paths, when))

    def test_reload_during_owner_action_suppresses_following_webhook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = trigger_paths(tmp, environ={"TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"})
            doc = RulesDocument.from_raw([{"name": "both", "events": ["message"], "argv": ["example"],
                                           "webhook": {"url": "https://hooks.example.com/"}}])
            transport = mock.Mock(return_value=200)
            engine = RuleEngine(doc, paths, transport=transport)
            with mock.patch("telegram_user_mcp.triggers.services.fire",
                            side_effect=lambda *a, **kw: engine.update_document(RulesDocument())):
                asyncio.run(engine.dispatch_rule(doc.rules[0], TriggerEvent(event_type="message")))
            transport.assert_not_called()

    def test_rule_engine_cooldown_and_debounce(self) -> None:
        sent: list[dict[str, Any]] = []

        def fake_transport(
            _url: str, body: bytes, _headers: dict[str, str], _timeout: int
        ) -> tuple[int, bytes]:
            sent.append(json.loads(body.decode("utf-8")))
            return 200, b""

        with tempfile.TemporaryDirectory() as tmp:
            paths = trigger_paths(
                tmp,
                environ={"TG_ROOT": tmp, "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"},
            )
            now_val = [100.0]
            cool_rule = TriggerRule.from_dict(
                {
                    "name": "cool",
                    "events": ["message"],
                    "cooldown_seconds": 30.0,
                    "webhook": {"url": "https://hooks.example.com/cool"},
                }
            )
            engine = RuleEngine(
                RulesDocument(rules=(cool_rule,)),
                paths,
                transport=fake_transport,
                sleep_fn=lambda _s: None,
                now_fn=lambda: now_val[0],
            )
            ev = TriggerEvent(event_type="message", chat_id=1, sender_id=2, message_id=1)
            self.assertEqual(len(engine.match_event(ev)), 1)
            asyncio.run(engine.dispatch_rule(cool_rule, ev))
            now_val[0] = 110.0
            self.assertEqual(engine.match_event(ev), [])
            now_val[0] = 135.0
            self.assertEqual(len(engine.match_event(ev)), 1)

            deb_rule = TriggerRule.from_dict(
                {
                    "name": "deb",
                    "events": ["message"],
                    "debounce_seconds": 0.04,
                    "webhook": {"url": "https://hooks.example.com/deb", "payload_mode": "full"},
                }
            )
            deb_engine = RuleEngine(
                RulesDocument(rules=(deb_rule,)),
                paths,
                transport=fake_transport,
                sleep_fn=lambda _s: None,
            )

            async def burst() -> None:
                t1 = asyncio.create_task(
                    deb_engine.dispatch_rule(
                        deb_rule,
                        TriggerEvent(event_type="message", message_id=1, text="first"),
                    )
                )
                await asyncio.sleep(0.01)
                t2 = asyncio.create_task(
                    deb_engine.dispatch_rule(
                        deb_rule,
                        TriggerEvent(event_type="message", message_id=2, text="second"),
                    )
                )
                await asyncio.gather(t1, t2)

            sent.clear()
            asyncio.run(burst())
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["message_id"], 2)
            self.assertEqual(sent[0]["text"], "second")

    def test_watch_rules_file_hot_reload_and_invalid_json_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = Path(tmp) / "rules.json"
            rules_path.write_text(
                json.dumps(
                    [
                        {
                            "name": "initial",
                            "pattern": "a",
                            "argv": ["true"],
                        }
                    ]
                ),
                encoding="utf-8",
            )
            reloaded: list[RulesDocument] = []

            async def run_watch() -> None:
                stop_event = asyncio.Event()
                watcher = asyncio.create_task(
                    watch_rules_file(
                        rules_path,
                        reloaded.append,
                        initial_version=load_rules_snapshot(rules_path)[1],
                        interval=0.05,
                        stop_event=stop_event,
                    )
                )
                await asyncio.sleep(0.08)
                rules_path.write_text("{not valid json", encoding="utf-8")
                await asyncio.sleep(0.12)
                self.assertEqual(reloaded, [])

                rules_path.write_text(
                    json.dumps(
                        {
                            "rules": [
                                {
                                    "name": "updated",
                                    "events": ["edit"],
                                    "webhook": {"url": "https://hooks.example.com/u"},
                                }
                            ],
                            "schedules": [],
                        }
                    ),
                    encoding="utf-8",
                )
                await asyncio.sleep(0.12)
                if hasattr(signal, "SIGHUP"):
                    os.kill(os.getpid(), signal.SIGHUP)
                    await asyncio.sleep(0.05)
                stop_event.set()
                await watcher

            with self.assertLogs("tg-triggers", level="WARNING") as cm:
                asyncio.run(run_watch())

            self.assertGreaterEqual(len(reloaded), 1)
            self.assertEqual(reloaded[-1].rules[0].name, "updated")
            self.assertTrue(any("reload failed" in line for line in cm.output))

    def test_watcher_catches_replacement_before_first_poll(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            path.write_text('[]')
            _, version = load_rules_snapshot(path)
            replacement = path.with_suffix(".new")
            replacement.write_text('[{"name":"new","pattern":"hi","argv":["unused"]}]')
            replacement.replace(path)
            observed = []

            async def watch():
                stop = asyncio.Event()

                def on_reload(doc):
                    observed.extend(rule.name for rule in doc.rules)
                    stop.set()

                await asyncio.wait_for(watch_rules_file(
                    path, on_reload, initial_version=version, interval=0.01, stop_event=stop,
                ), timeout=2)

            asyncio.run(watch())
            self.assertEqual(observed, ["new"])

    def test_schedule_runner_is_due_interval_and_daily_at_timezone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = trigger_paths(
                tmp,
                environ={"TG_ROOT": tmp, "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"},
            )
            sched_interval = ScheduledRule.from_dict(
                {
                    "name": "every-30m",
                    "kind": "stale_chats",
                    "interval_minutes": 30,
                    "webhook": {"url": "https://hooks.example.com/stale"},
                }
            )
            sched_daily = ScheduledRule.from_dict(
                {
                    "name": "moscow-morning",
                    "kind": "daily_digest",
                    "chat_ids": [1],
                    "daily_at": "09:00",
                    "timezone": "Europe/Moscow",
                    "webhook": {"url": "https://hooks.example.com/digest"},
                }
            )
            doc = RulesDocument(schedules=(sched_interval, sched_daily))
            runner = ScheduleRunner(doc, paths, _FakeScheduleGateway())

            # Never run: interval is immediately due; daily_at 09:00 MSK (06:00 UTC) waits until 06:00 UTC.
            t_0559 = datetime(2026, 12, 10, 5, 59, tzinfo=timezone.utc)
            t_0601 = datetime(2026, 12, 10, 6, 1, tzinfo=timezone.utc)
            self.assertTrue(runner.is_due(sched_interval, now=t_0559))
            self.assertFalse(runner.is_due(sched_daily, now=t_0559))
            self.assertTrue(runner.is_due(sched_daily, now=t_0601))

            runner._save_state(
                {
                    "schedules": {
                        "every-30m": {"last_run": t_0601.isoformat()},
                        "moscow-morning": {"last_run": t_0601.isoformat()},
                    }
                }
            )
            self.assertFalse(runner.is_due(sched_interval, now=t_0601 + timedelta(minutes=20)))
            self.assertTrue(runner.is_due(sched_interval, now=t_0601 + timedelta(minutes=30)))
            self.assertFalse(runner.is_due(sched_daily, now=t_0601 + timedelta(hours=2)))
            self.assertTrue(runner.is_due(sched_daily, now=t_0601 + timedelta(days=1)))

    def test_schedule_runner_all_three_kinds_and_state_permissions(self) -> None:
        delivered: list[tuple[str, dict[str, Any]]] = []

        def fake_transport(
            url: str, body: bytes, _headers: dict[str, str], _timeout: int
        ) -> tuple[int, bytes]:
            delivered.append((url, json.loads(body.decode("utf-8"))))
            return 200, b""

        with tempfile.TemporaryDirectory() as tmp:
            paths = trigger_paths(
                tmp,
                environ={"TG_ROOT": tmp, "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"},
            )
            gw = _FakeScheduleGateway()
            now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
            gw.messages_by_chat[101] = [
                {"id": 10, "sender_id": 1, "date": now - timedelta(hours=2), "text": "URGENT bug"},
                {"id": 11, "sender_id": 1, "date": now - timedelta(hours=1), "text": "lunch"},
                {"id": 5, "sender_id": 1, "date": now - timedelta(hours=48), "text": "URGENT old"},
            ]
            gw.messages_by_chat[102] = [
                {"id": 20, "sender_id": 2, "date": now - timedelta(hours=3), "text": "URGENT fix"},
            ]
            gw.unread_dialogs = [
                {
                    "chat_id": 501,
                    "title": "Alice",
                    "username": "alice",
                    "unread_count": 3,
                    "last_message_date": now - timedelta(hours=30),
                },
                {
                    "chat_id": 502,
                    "title": "Bob",
                    "username": "bob",
                    "unread_count": 1,
                    "last_message_date": now - timedelta(hours=2),
                },
            ]

            doc = parse_rules_document(
                json.dumps(
                    {
                        "rules": [],
                        "schedules": [
                            {
                                "name": "digest",
                                "kind": "daily_digest",
                                "folder": "Work",
                                "pattern": "urgent",
                                "window_hours": 24,
                                "daily_at": "12:00",
                                "webhook": {
                                    "url": "https://hooks.example.com/digest",
                                    "payload_mode": "metadata",
                                },
                            },
                            {
                                "name": "stale",
                                "kind": "stale_chats",
                                "stale_hours": 24,
                                "interval_minutes": 60,
                                "webhook": {
                                    "url": "https://hooks.example.com/stale",
                                    "payload_mode": "full",
                                },
                            },
                            {
                                "name": "exp",
                                "kind": "incremental_export",
                                "chat_ids": [101],
                                "interval_minutes": 15,
                                "media": "none",
                                "webhook": {
                                    "url": "https://hooks.example.com/export",
                                    "payload_mode": "metadata",
                                },
                            },
                        ],
                    }
                )
            )
            runner = ScheduleRunner(
                doc,
                paths,
                gw,
                transport=fake_transport,
                sleep_fn=lambda _s: None,
            )

            res_digest = asyncio.run(runner.run_schedule_once("digest", now=now))
            self.assertTrue(res_digest["dispatched"])
            self.assertEqual(res_digest["payload"]["total_messages"], 2)
            for chat_entry in res_digest["payload"]["chats"]:
                self.assertNotIn("messages", chat_entry)

            res_stale = asyncio.run(runner.run_schedule_once("stale", now=now))
            self.assertTrue(res_stale["dispatched"])
            self.assertEqual(res_stale["payload"]["count"], 1)
            self.assertEqual(res_stale["payload"]["chats"][0]["chat_id"], 501)
            self.assertEqual(res_stale["payload"]["chats"][0]["username"], "alice")

            res_exp_1 = asyncio.run(runner.run_schedule_once("exp", now=now))
            self.assertTrue(res_exp_1["dispatched"])
            self.assertEqual(res_exp_1["payload"]["total_messages"], 3)
            self.assertEqual(runner.get_schedule_state("exp")["last_message_ids"]["101"], 11)

            res_exp_2 = asyncio.run(runner.run_schedule_once("exp", now=now + timedelta(minutes=15)))
            self.assertFalse(res_exp_2["dispatched"])
            self.assertEqual(gw.export_calls[-1], (101, 11, "none"))

            gw.messages_by_chat[101].append(
                {"id": 12, "sender_id": 1, "date": now + timedelta(minutes=20), "text": "new"}
            )
            res_exp_3 = asyncio.run(runner.run_schedule_once("exp", now=now + timedelta(minutes=30)))
            self.assertTrue(res_exp_3["dispatched"])
            self.assertEqual(res_exp_3["payload"]["total_messages"], 1)
            self.assertEqual(runner.get_schedule_state("exp")["last_message_ids"]["101"], 12)

            assert paths.webhook_state_file is not None
            mode = stat.S_IMODE(paths.webhook_state_file.stat().st_mode)
            self.assertEqual(mode, 0o600)

    def test_schedule_runner_isolates_telethon_rpc_error_and_runs_next_schedule(self) -> None:
        from telethon.errors import ChannelPrivateError

        delivered: list[str] = []

        def fake_transport(
            url: str, _body: bytes, _headers: dict[str, str], _timeout: int
        ) -> tuple[int, bytes]:
            delivered.append(url)
            return 200, b""

        class _FlakyGateway(_FakeScheduleGateway):
            async def fetch_chat_messages(self, chat_id: int, **kwargs: Any) -> list[dict[str, Any]]:
                if chat_id == 999:
                    raise ChannelPrivateError(request=None)
                return await super().fetch_chat_messages(chat_id, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            paths = trigger_paths(
                tmp,
                environ={"TG_ROOT": tmp, "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"},
            )
            now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
            gw = _FlakyGateway()
            gw.messages_by_chat[101] = [
                {"id": 1, "sender_id": 1, "date": now - timedelta(hours=1), "text": "hello"}
            ]
            doc = parse_rules_document(
                json.dumps(
                    {
                        "rules": [],
                        "schedules": [
                            {
                                "name": "broken-chat",
                                "kind": "daily_digest",
                                "chat_ids": [999],
                                "interval_minutes": 15,
                                "webhook": {"url": "https://hooks.example.com/broken"},
                            },
                            {
                                "name": "healthy-chat",
                                "kind": "daily_digest",
                                "chat_ids": [101],
                                "interval_minutes": 15,
                                "webhook": {"url": "https://hooks.example.com/healthy"},
                            },
                        ],
                    }
                )
            )
            runner = ScheduleRunner(
                doc, paths, gw, transport=fake_transport, sleep_fn=lambda _s: None
            )
            with self.assertLogs("tg-triggers", level="ERROR") as cm:
                results = asyncio.run(runner.run_due(now=now))
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["schedule"], "healthy-chat")
            self.assertEqual(delivered, ["https://hooks.example.com/healthy"])
            self.assertEqual(runner.get_schedule_state("broken-chat"), {})
            self.assertIn("schedule failed name=broken-chat", "\n".join(cm.output))

    def test_symlinked_exports_cannot_leave_configured_outbox(self) -> None:
        from telegram_user_mcp.infrastructure.errors import UserError

        with tempfile.TemporaryDirectory() as tmp:
            outbox = Path(tmp) / "custom"
            outbox.mkdir()
            (outbox / "exports").symlink_to(tmp, target_is_directory=True)
            paths = trigger_paths(tmp, environ={"TG_OUTBOX": str(outbox)})
            schedule = ScheduledRule.from_dict({
                "name": "safe", "kind": "incremental_export", "chat_ids": [1],
                "interval_minutes": 5, "webhook": {"url": "https://hooks.example.com"},
            })
            gw = _FakeScheduleGateway()
            runner = ScheduleRunner(RulesDocument(schedules=(schedule,)), paths, gw)
            with self.assertRaises(UserError) as error:
                asyncio.run(runner.run_schedule_once("safe"))
            self.assertEqual(error.exception.code, "EXPORT_PATH_ESCAPE")
            self.assertEqual(gw.export_calls, [])

    def test_incremental_export_rejects_escaped_job_dir_before_creating_directory(self) -> None:
        from telegram_user_mcp.infrastructure.errors import UserError

        with tempfile.TemporaryDirectory() as tmp:
            paths = trigger_paths(
                tmp,
                environ={"TG_ROOT": tmp, "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"},
            )
            gw = _FakeScheduleGateway()
            sched = ScheduledRule.from_dict(
                {
                    "name": "safe-name",
                    "kind": "incremental_export",
                    "chat_ids": [101],
                    "interval_minutes": 15,
                    "webhook": {"url": "https://hooks.example.com/exp"},
                }
            )
            # Simulate bypassing constructor validation
            object.__setattr__(sched, "name", "../../escape")
            runner = ScheduleRunner(RulesDocument(schedules=(sched,)), paths, gw)
            with self.assertRaises(UserError) as ctx:
                asyncio.run(runner.run_schedule_once("../../escape"))
            self.assertEqual(ctx.exception.code, "EXPORT_PATH_ESCAPE")
            self.assertEqual(gw.export_calls, [])

    def test_incremental_export_does_not_advance_watermark_when_media_export_fails(self) -> None:
        from telethon.errors import FloodWaitError

        class _FailingExportGateway(_FakeScheduleGateway):
            async def export_chat_incremental(self, chat_id: int, **kwargs: Any) -> dict[str, Any]:
                raise FloodWaitError(request=None, capture=10)

        with tempfile.TemporaryDirectory() as tmp:
            paths = trigger_paths(
                tmp,
                environ={"TG_ROOT": tmp, "TG_WEBHOOK_ALLOW_HOSTS": "hooks.example.com"},
            )
            gw = _FailingExportGateway()
            sched = ScheduledRule.from_dict(
                {
                    "name": "media-exp",
                    "kind": "incremental_export",
                    "chat_ids": [101],
                    "interval_minutes": 15,
                    "media": "all",
                    "webhook": {"url": "https://hooks.example.com/exp"},
                }
            )
            runner = ScheduleRunner(RulesDocument(schedules=(sched,)), paths, gw)
            with self.assertLogs("tg-triggers", level="ERROR"):
                results = asyncio.run(runner.run_due())
            self.assertEqual(results, [])
            self.assertEqual(runner.get_schedule_state("media-exp"), {})


if __name__ == "__main__":
    unittest.main()
