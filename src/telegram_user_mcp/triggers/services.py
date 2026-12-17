"""Service layer for trigger matching, webhook dispatch, hot-reload, and scheduled digests."""
from __future__ import annotations

import asyncio
import fcntl
import hashlib
import inspect
import json
import logging
import os
import signal
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping
from zoneinfo import ZoneInfo

from ..export import new_job_id
from ..infrastructure.config import TriggerPaths
from ..infrastructure.errors import UserError
from ..infrastructure.file_version import FileVersion, file_version, read_versioned_text
from ..infrastructure.logging import get_logger
from ..infrastructure.webhooks import deliver_webhook
from .models import (
    BB_SIGNING_ENV,
    RulesDocument,
    ScheduledRule,
    TriggerEvent,
    TriggerRule,
    WebhookTarget,
    parse_rules_document,
)

log = logging.getLogger("tg-triggers")
_debug_log = get_logger(__name__)


def load_rules_snapshot(path: str | Path) -> tuple[RulesDocument, FileVersion]:
    raw_text, version = read_versioned_text(Path(path))
    return parse_rules_document(raw_text), version


def load_rules_document(path: str | Path) -> RulesDocument:
    """Load and validate a rules/schedules JSON document from disk."""
    return load_rules_snapshot(path)[0]


def load_rules(path: str | Path) -> list[TriggerRule]:
    """Load and compile trigger rules from a JSON file."""
    return list(load_rules_document(path).rules)


def matching(
    rules: Iterable[TriggerRule],
    sender_id: int | None,
    chat_id: int | None,
    is_private: bool,
    text: str | None,
) -> Iterator[TriggerRule]:
    """Yield rules matching the given incoming message attributes."""
    for rule in rules:
        if rule.matches(sender_id, chat_id, is_private, text):
            yield rule


async def fire(
    rule: TriggerRule,
    timeout: int | float,
    chat_id: int | None = None,
    sender_id: int | None = None,
    message_id: int | None = None,
    *,
    event: TriggerEvent | None = None,
) -> None:
    """Execute a matched trigger rule's command without exposing message text."""
    if not rule.argv:
        return
    env_vars: dict[str, str] = {
        "TG_TRIGGER_RULE": rule.name,
        "TG_TRIGGER_CHAT_ID": str(chat_id if chat_id is not None else ""),
        "TG_TRIGGER_SENDER_ID": str(sender_id if sender_id is not None else ""),
        "TG_TRIGGER_MESSAGE_ID": str(message_id if message_id is not None else ""),
    }
    if event is not None:
        env_vars["TG_TRIGGER_EVENT"] = event.event_type
    env = dict(os.environ, **env_vars)
    log.info(
        "fire rule=%s chat=%s sender=%s msg=%s",
        rule.name,
        chat_id,
        sender_id,
        message_id,
    )
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *rule.argv,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
        # stderr only on failure: many CLIs print unrelated notices there.
        text = out if proc.returncode == 0 else out + err
        tail = " ".join(text.decode(errors="replace").split())[-300:]
        log.info("done rule=%s exit=%s out=%s", rule.name, proc.returncode, tail)
    except asyncio.TimeoutError:
        if proc is not None:
            proc.kill()
            await proc.wait()
        log.error("timeout rule=%s after %ss", rule.name, timeout)
    except OSError as exc:
        log.error("cannot start rule=%s: %s", rule.name, type(exc).__name__)


def _resolve_webhook_secret(target: WebhookTarget, paths: TriggerPaths) -> str | None:
    if target.secret_env:
        env_secret = os.environ.get(target.secret_env)
        if env_secret:
            return env_secret
    return paths.webhook.secret or None


async def _run_argv(
    argv: tuple[str, ...],
    name: str,
    timeout: int | float,
    env_extra: Mapping[str, str],
) -> dict[str, Any]:
    env = dict(os.environ, **env_extra)
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.communicate(), timeout)
        _debug_log.debug("schedule argv name=%s exit=%s", name, proc.returncode)
        return {"ok": proc.returncode == 0, "exit_code": proc.returncode}
    except asyncio.TimeoutError:
        if proc is not None:
            proc.kill()
            await proc.wait()
        log.error("schedule timeout name=%s after %ss", name, timeout)
        return {"ok": False, "error": "timeout"}
    except OSError as exc:
        log.error("schedule cannot start name=%s: %s", name, type(exc).__name__)
        return {"ok": False, "error": type(exc).__name__}


class RuleEngine:
    """Evaluates realtime events against trigger rules with folder filtering, cooldown, debounce, and webhooks."""

    def __init__(
        self,
        document: RulesDocument,
        paths: TriggerPaths,
        *,
        resolve_folder_fn: Callable[[str], Any] | None = None,
        transport: Callable[..., Any] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._document = document
        self._paths = paths
        self._resolve_folder_fn = resolve_folder_fn
        self._transport = transport
        self._sleep_fn = sleep_fn
        self._now_fn = now_fn
        self._last_fired: dict[str, float] = {}
        self._revoked = {rule: threading.Event() for rule in document.rules if rule.enabled}
        self._debounce_seq: dict[str, int] = {}
        self._debounce_tasks: dict[str, asyncio.Task[Any]] = {}

    @property
    def document(self) -> RulesDocument:
        """Return the current validated rules document."""
        return self._document

    @property
    def rules(self) -> tuple[TriggerRule, ...]:
        """Return the active trigger rules."""
        return self._document.rules

    @property
    def schedules(self) -> tuple[ScheduledRule, ...]:
        """Return the active scheduled rules."""
        return self._document.schedules

    def update_document(self, document: RulesDocument) -> None:
        """Revoke outstanding work only for rules removed, disabled, or changed."""
        active = {rule for rule in document.rules if rule.enabled}
        for rule in self._revoked.keys() - active:
            self._revoked.pop(rule).set()
            task = self._debounce_tasks.pop(rule.name, None)
            if task is not None:
                task.cancel()
            _debug_log.debug("revoked pending deliveries rule=%s", rule.name)
        for rule in active - self._revoked.keys():
            self._revoked[rule] = threading.Event()
        self._document = document

    def _is_in_cooldown(self, rule: TriggerRule) -> bool:
        if rule.cooldown_seconds <= 0:
            return False
        last = self._last_fired.get(rule.name)
        if last is None:
            return False
        return (self._now_fn() - last) < rule.cooldown_seconds

    async def _resolve_folder_async(self, folder: str) -> set[int]:
        if self._resolve_folder_fn is None:
            return set()
        try:
            result = self._resolve_folder_fn(folder)
            if inspect.isawaitable(result):
                result = await result
            return {int(x) for x in result}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("folder resolve failed folder=%s error=%s", folder, type(exc).__name__)
            return set()

    def _event_folders(self, event: TriggerEvent) -> set[str]:
        return {r.folder for r in self.rules if r.folder is not None
                and r.enabled and event.event_type in r.events}

    def match_event(self, event: TriggerEvent) -> list[TriggerRule]:
        """Match synchronously for offline simulation, without reusing permissions."""
        folders = {}
        for folder in self._event_folders(event):
            if self._resolve_folder_fn is None:
                break
            try:
                result = self._resolve_folder_fn(folder)
                if inspect.isawaitable(result):
                    if inspect.iscoroutine(result):
                        result.close()
                    continue
                folders[folder] = {int(x) for x in result}
            except Exception as exc:
                log.warning("folder resolve failed folder=%s error=%s", folder, type(exc).__name__)
        return self._match_event(event, folders)

    def _match_event(self, event: TriggerEvent, folders: dict[str, set[int]]) -> list[TriggerRule]:
        hits: list[TriggerRule] = []
        for rule in self._document.rules:
            if not rule.enabled or event.event_type not in rule.events:
                continue
            folder_ids = folders.get(rule.folder) if rule.folder is not None else None
            if not rule.matches_event(event, folder_chat_ids=folder_ids):
                continue
            if self._is_in_cooldown(rule):
                _debug_log.debug("suppressed rule=%s reason=cooldown", rule.name)
                continue
            hits.append(rule)
        return hits

    async def match_event_async(self, event: TriggerEvent) -> list[TriggerRule]:
        """Share fresh membership only between rules matching this one event."""
        folders = {f: await self._resolve_folder_async(f) for f in self._event_folders(event)}
        return self._match_event(event, folders)

    def build_webhook_payload(self, rule: TriggerRule, event: TriggerEvent) -> dict[str, Any]:
        """Construct the webhook JSON payload respecting the rule's payload_mode."""
        mode = rule.webhook.payload_mode if rule.webhook is not None else "metadata"
        payload: dict[str, Any] = {
            "rule": rule.name,
            "event_type": event.event_type,
            "chat_id": event.chat_id,
            "sender_id": event.sender_id,
            "message_id": event.message_id,
            "message_ids": list(event.message_ids),
            "is_private": event.is_private,
            "media_type": event.media_type,
            "is_mention": event.is_mention,
            "is_reply_to_me": event.is_reply_to_me,
            "reaction": event.reaction,
            "action": event.action,
            "online": event.online,
            "date": event.date,
        }
        if mode == "full":
            payload["text"] = event.text
            payload["chat_title"] = event.chat_title
            payload["sender_username"] = event.sender_username
        return payload

    async def dispatch_rule(self, rule: TriggerRule, event: TriggerEvent) -> dict[str, Any]:
        """Apply debounce/cooldown and dispatch argv and/or webhook actions for a matched rule."""
        revoked = self._revoked.get(rule)
        stale = {"rule": rule.name, "event": event.event_type, "suppressed": "rule_changed"}
        if revoked is None:
            return stale

        if rule.debounce_seconds > 0:
            seq = self._debounce_seq.get(rule.name, 0) + 1
            self._debounce_seq[rule.name] = seq
            prev_task = self._debounce_tasks.get(rule.name)
            current_task = asyncio.current_task()
            if prev_task is not None and prev_task is not current_task and not prev_task.done():
                prev_task.cancel()
            if current_task is not None:
                self._debounce_tasks[rule.name] = current_task
            try:
                await asyncio.sleep(rule.debounce_seconds)
            except asyncio.CancelledError:
                if revoked.is_set():
                    return stale
                if self._debounce_seq.get(rule.name) != seq:
                    _debug_log.debug("suppressed rule=%s reason=debounce", rule.name)
                    return {"rule": rule.name, "event": event.event_type, "suppressed": "debounce"}
                raise
            finally:
                if current_task is not None and self._debounce_tasks.get(rule.name) is current_task:
                    self._debounce_tasks.pop(rule.name, None)
            if self._debounce_seq.get(rule.name) != seq:
                return {"rule": rule.name, "event": event.event_type, "suppressed": "debounce"}

        if self._is_in_cooldown(rule):
            _debug_log.debug("suppressed rule=%s reason=cooldown", rule.name)
            return {"rule": rule.name, "event": event.event_type, "suppressed": "cooldown"}

        if rule.folder is not None and rule.debounce_seconds > 0:
            if event.chat_id not in await self._resolve_folder_async(rule.folder):
                return {"rule": rule.name, "event": event.event_type, "suppressed": "folder"}

        if revoked.is_set():
            return stale
        self._last_fired[rule.name] = self._now_fn()

        argv_dispatched = False
        if rule.argv:
            argv_dispatched = True
            await fire(
                rule,
                self._paths.action_timeout,
                chat_id=event.chat_id,
                sender_id=event.sender_id,
                message_id=event.message_id,
                event=event,
            )

        webhook_result: dict[str, Any] | None = None
        if rule.webhook is not None:
            # An owner command may have run for minutes since the match.
            if argv_dispatched and rule.folder is not None and event.chat_id is not None:
                if event.chat_id not in await self._resolve_folder_async(rule.folder):
                    return {"rule": rule.name, "event": event.event_type, "argv": True, "suppressed": "folder"}
            if revoked.is_set():
                return {**stale, "argv": argv_dispatched}
            wh = rule.webhook
            if wh.secret_env == BB_SIGNING_ENV and (
                len(os.environ.get(BB_SIGNING_ENV, "").strip()) < 32
                or wh.url != os.environ.get("TG_BB_WEBHOOK_URL")
                or wh.payload_mode != "metadata"
            ):
                log.error("BB Inbox destination or signing key unavailable for rule=%s", rule.name)
                return {"rule": rule.name, "event": event.event_type, "suppressed": "bb_configuration"}
            secret = _resolve_webhook_secret(wh, self._paths)
            payload = self.build_webhook_payload(rule, event)
            kwargs: dict[str, Any] = {
                "allow_hosts": self._paths.webhook.allow_hosts,
                "secret": secret,
                "headers": dict(wh.headers) if wh.headers else None,
                "timeout": self._paths.webhook.timeout,
                "retries": self._paths.webhook.retries,
                "history_path": self._paths.webhook_history_file,
                "history_limit": self._paths.webhook.history_limit,
                "rule_name": rule.name,
                "transport": self._transport,
                "cancelled": revoked.is_set,
            }
            if self._sleep_fn is not None:
                kwargs["sleep_fn"] = self._sleep_fn
            try:
                webhook_result = await asyncio.to_thread(
                    deliver_webhook,
                    wh.url,
                    event.event_type,
                    payload,
                    **kwargs,
                )
                log.info(
                    "webhook rule=%s event=%s chat=%s sender=%s msg=%s ok=%s status=%s attempts=%s",
                    rule.name,
                    event.event_type,
                    event.chat_id,
                    event.sender_id,
                    event.message_id,
                    webhook_result.get("ok"),
                    webhook_result.get("status_code"),
                    webhook_result.get("attempts"),
                )
            except (UserError, OSError, ValueError) as exc:
                err_name = getattr(exc, "code", None) or type(exc).__name__
                log.error(
                    "webhook error rule=%s event=%s chat=%s error=%s",
                    rule.name,
                    event.event_type,
                    event.chat_id,
                    err_name,
                )
                webhook_result = {"ok": False, "error": err_name}

        return {
            "rule": rule.name,
            "event": event.event_type,
            "argv": argv_dispatched,
            "webhook": webhook_result,
        }

    def cancel_pending(self) -> None:
        """Cancel any pending debounced dispatch tasks."""
        for task in list(self._debounce_tasks.values()):
            if not task.done():
                task.cancel()
        self._debounce_tasks.clear()


def _parse_iso_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
    return None


@contextmanager
def _schedule_lock(path: Path, *, wait: bool = True) -> Iterator[bool]:
    """Lock a stable sidecar inode; closing its descriptor releases the lock."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


class ScheduleRunner:
    """Executes Level 2 scheduled digests, stale-chat alerts, and incremental exports."""

    def __init__(
        self,
        document: RulesDocument,
        paths: TriggerPaths,
        gateway: Any,
        *,
        transport: Callable[..., Any] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self._document = document
        self._paths = paths
        self._gateway = gateway
        self._transport = transport
        self._sleep_fn = sleep_fn
        self._running: dict[ScheduledRule, threading.Event] = {}

    def update_document(self, document: RulesDocument) -> None:
        """Revoke runs whose schedule is no longer active, even if later restored."""
        active = {schedule for schedule in document.schedules if schedule.enabled}
        for schedule in self._running.keys() - active:
            self._running[schedule].set()
            _debug_log.debug("revoked pending delivery schedule=%s", schedule.name)
        self._document = document

    def _state_path(self) -> Path:
        return self._paths.webhook_state_file or (self._paths.private_dir / "webhook-state.json")

    def _load_state(self) -> dict[str, Any]:
        path = self._state_path()
        if not path.exists():
            return {"schedules": {}}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            log.warning("corrupt webhook state file path=%s; starting fresh", path)
            return {"schedules": {}}
        if not isinstance(data, dict):
            return {"schedules": {}}
        schedules = data.get("schedules")
        if not isinstance(schedules, dict):
            data["schedules"] = {}
        return data

    def _save_state(self, state: Mapping[str, Any]) -> None:
        path = self._state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".wh-state-", suffix=".tmp", dir=str(path.parent))
        try:
            os.chmod(tmp_name, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
            os.replace(tmp_name, path)
            os.chmod(path, 0o600)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def get_schedule_state(self, name: str) -> dict[str, Any]:
        """Return persisted state (last_run, last_message_ids) for one schedule."""
        state = self._load_state()
        entry = state.get("schedules", {}).get(name, {})
        return dict(entry) if isinstance(entry, dict) else {}

    def is_due(self, schedule: ScheduledRule, now: datetime | None = None) -> bool:
        """Return True when an enabled schedule is due to run at ``now``."""
        if not schedule.enabled:
            return False
        now_utc = _parse_iso_datetime(now) or datetime.now(timezone.utc)
        entry = self.get_schedule_state(schedule.name)
        last_run = _parse_iso_datetime(entry.get("last_run"))

        if schedule.interval_minutes is not None:
            if last_run is None:
                return True
            return (now_utc - last_run) >= timedelta(minutes=schedule.interval_minutes)

        if schedule.daily_at is not None:
            hour_str, minute_str = schedule.daily_at.split(":", 1)
            tz = ZoneInfo(schedule.timezone)
            local_now = now_utc.astimezone(tz)
            slot_today = local_now.replace(
                hour=int(hour_str),
                minute=int(minute_str),
                second=0,
                microsecond=0,
            )
            if local_now < slot_today:
                return False
            if last_run is None:
                return True
            return last_run.astimezone(tz) < slot_today

        return False

    async def _resolve_target_chat_ids(self, schedule: ScheduledRule) -> list[int]:
        seen: dict[int, None] = {}
        for cid in schedule.chat_ids:
            seen.setdefault(int(cid), None)
        if schedule.folder:
            folder_ids = await self._gateway.resolve_folder_chat_ids(schedule.folder)
            for cid in sorted(folder_ids):
                seen.setdefault(int(cid), None)
        return list(seen.keys())

    async def _deliver_schedule(
        self,
        schedule: ScheduledRule,
        payload: Mapping[str, Any],
        revoked: threading.Event,
    ) -> dict[str, Any]:
        argv_res: dict[str, Any] | None = None
        if schedule.argv:
            argv_res = await _run_argv(
                schedule.argv,
                schedule.name,
                self._paths.action_timeout,
                {
                    "TG_TRIGGER_RULE": schedule.name,
                    "TG_TRIGGER_EVENT": f"schedule.{schedule.kind}",
                },
            )

        webhook_res: dict[str, Any] | None = None
        if schedule.webhook is not None:
            wh = schedule.webhook
            secret = _resolve_webhook_secret(wh, self._paths)
            kwargs: dict[str, Any] = {
                "allow_hosts": self._paths.webhook.allow_hosts,
                "secret": secret,
                "headers": dict(wh.headers) if wh.headers else None,
                "timeout": self._paths.webhook.timeout,
                "retries": self._paths.webhook.retries,
                "history_path": self._paths.webhook_history_file,
                "history_limit": self._paths.webhook.history_limit,
                "rule_name": schedule.name,
                "transport": self._transport,
                "cancelled": revoked.is_set,
            }
            if self._sleep_fn is not None:
                kwargs["sleep_fn"] = self._sleep_fn
            try:
                webhook_res = await asyncio.to_thread(
                    deliver_webhook,
                    wh.url,
                    f"schedule.{schedule.kind}",
                    payload,
                    **kwargs,
                )
            except (UserError, OSError, ValueError) as exc:
                err_name = getattr(exc, "code", None) or type(exc).__name__
                log.error("schedule webhook error name=%s error=%s", schedule.name, err_name)
                webhook_res = {"ok": False, "error": err_name}

        return {"argv": argv_res, "webhook": webhook_res}

    async def _run_daily_digest(
        self,
        schedule: ScheduledRule,
        now_utc: datetime,
        entry: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        chat_ids = await self._resolve_target_chat_ids(schedule)
        cutoff = now_utc - timedelta(hours=schedule.window_hours)
        last_ids = dict(entry.get("last_message_ids") or {})
        mode = schedule.webhook.payload_mode if schedule.webhook is not None else "metadata"

        chats_summary: list[dict[str, Any]] = []
        total_messages = 0

        for cid in chat_ids:
            messages = await self._gateway.fetch_chat_messages(cid, cutoff=cutoff)
            matched_msgs: list[dict[str, Any]] = []
            max_id = int(last_ids.get(str(cid), 0))
            for msg in messages:
                msg_date = _parse_iso_datetime(msg.get("date"))
                if msg_date is not None and msg_date < cutoff:
                    continue
                msg_id = msg.get("id")
                if isinstance(msg_id, int) and msg_id > max_id:
                    max_id = msg_id
                text = msg.get("text") or ""
                if schedule.pattern is not None and not schedule.pattern.search(text):
                    continue
                matched_msgs.append(msg)

            if max_id > int(last_ids.get(str(cid), 0)):
                last_ids[str(cid)] = max_id

            total_messages += len(matched_msgs)
            chat_entry: dict[str, Any] = {
                "chat_id": cid,
                "message_count": len(matched_msgs),
                "max_message_id": max_id or None,
            }
            if mode == "full":
                chat_entry["messages"] = [
                    {
                        "id": m.get("id"),
                        "sender_id": m.get("sender_id"),
                        "date": m.get("date").isoformat()
                        if isinstance(m.get("date"), datetime)
                        else m.get("date"),
                        "text": m.get("text"),
                    }
                    for m in matched_msgs
                ]
            chats_summary.append(chat_entry)

        entry["last_message_ids"] = last_ids
        payload: dict[str, Any] = {
            "schedule": schedule.name,
            "kind": schedule.kind,
            "generated_at": now_utc.isoformat(),
            "window_hours": schedule.window_hours,
            "total_messages": total_messages,
            "chats": chats_summary,
        }
        return payload, True

    async def _run_stale_chats(
        self,
        schedule: ScheduledRule,
        now_utc: datetime,
        _entry: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        dialogs = await self._gateway.list_unread_private_dialogs()
        allowed_ids: set[int] | None = None
        if schedule.chat_ids or schedule.folder:
            allowed_ids = set(await self._resolve_target_chat_ids(schedule))

        cutoff = now_utc - timedelta(hours=schedule.stale_hours)
        mode = schedule.webhook.payload_mode if schedule.webhook is not None else "metadata"

        stale_list: list[dict[str, Any]] = []
        for dlg in dialogs:
            cid = dlg.get("chat_id")
            unread = int(dlg.get("unread_count") or 0)
            if unread <= 0:
                continue
            if allowed_ids is not None and cid not in allowed_ids:
                continue
            last_dt = _parse_iso_datetime(dlg.get("last_message_date"))
            if last_dt is None or last_dt > cutoff:
                continue
            item: dict[str, Any] = {
                "chat_id": cid,
                "unread_count": unread,
                "last_message_date": last_dt.isoformat(),
            }
            if mode == "full":
                item["title"] = dlg.get("title")
                item["username"] = dlg.get("username")
            stale_list.append(item)

        payload: dict[str, Any] = {
            "schedule": schedule.name,
            "kind": schedule.kind,
            "generated_at": now_utc.isoformat(),
            "stale_hours": schedule.stale_hours,
            "count": len(stale_list),
            "chats": stale_list,
        }
        return payload, len(stale_list) > 0

    async def _run_incremental_export(
        self,
        schedule: ScheduledRule,
        now_utc: datetime,
        entry: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        chat_ids = await self._resolve_target_chat_ids(schedule)
        last_ids = dict(entry.get("last_message_ids") or {})
        assert self._paths.outbox_dir is not None
        outbox = self._paths.outbox_dir.resolve()
        base_dir = (outbox / "exports").resolve()
        if outbox not in base_dir.parents:
            raise UserError("Exports directory escapes configured outbox", code="EXPORT_PATH_ESCAPE")
        stamp = new_job_id(now_utc)

        exports: list[dict[str, Any]] = []
        total_exported = 0
        total_files = 0
        for cid in chat_ids:
            min_id = int(last_ids.get(str(cid), 0))
            job_dir = (base_dir / f"{schedule.name}-{cid}-{stamp}").resolve()
            if job_dir == base_dir or not job_dir.is_relative_to(base_dir):
                raise UserError(
                    f"Incremental export path escapes exports directory for schedule {schedule.name!r}",
                    code="EXPORT_PATH_ESCAPE",
                )
            res = await self._gateway.export_chat_incremental(
                cid,
                min_id=min_id,
                job_dir=job_dir,
                media=schedule.media,
            )
            count = int(res.get("count") or 0)
            files_count = int(res.get("files") or 0)
            max_id = int(res.get("max_id") or min_id)
            file_errors = int(res.get("file_errors") or 0)
            checkpoint = int(res.get("checkpoint_id", min_id if file_errors else max_id))
            if count > 0 and min_id < checkpoint <= max_id:
                last_ids[str(cid)] = checkpoint
            total_exported += count
            total_files += files_count
            exports.append(
                {
                    "chat_id": cid,
                    "min_id": min_id,
                    "max_id": max_id,
                    "checkpoint_id": checkpoint,
                    "file_errors": file_errors,
                    "count": count,
                    "files": files_count,
                    "result_path": res.get("result_path"),
                }
            )

        entry["last_message_ids"] = last_ids
        payload: dict[str, Any] = {
            "schedule": schedule.name,
            "kind": schedule.kind,
            "generated_at": now_utc.isoformat(),
            "total_messages": total_exported,
            "total_files": total_files,
            "exports": exports,
        }
        return payload, total_exported > 0

    async def run_schedule_once(
        self,
        name: str,
        *,
        now: datetime | None = None,
        only_if_due: bool = False,
    ) -> dict[str, Any]:
        """Run one named schedule immediately, update persisted watermarks, and deliver actions."""
        schedule = next((s for s in self._document.schedules if s.name == name), None)
        if schedule is None:
            raise UserError(f"Schedule not found: {name}")

        now_utc = _parse_iso_datetime(now) or datetime.now(timezone.utc)
        state_path = self._state_path()
        key = hashlib.sha256(name.encode()).hexdigest()
        with _schedule_lock(state_path.with_suffix(f".{key}.lock"), wait=False) as acquired:
            if not acquired:
                return {"schedule": name, "dispatched": False, "skipped": "already_running"}
            if only_if_due and not self.is_due(schedule, now=now_utc):
                return {"schedule": name, "dispatched": False, "skipped": "not_due"}
            if not schedule.enabled:
                return {"schedule": name, "dispatched": False, "skipped": "disabled"}
            revoked = self._running[schedule] = threading.Event()
            try:
                return await self._run_locked(schedule, now_utc, revoked)
            finally:
                # Cancelling the coroutine doesn't stop a delivery thread in backoff.
                self._running.pop(schedule).set()

    async def _run_locked(
        self, schedule: ScheduledRule, now_utc: datetime, revoked: threading.Event,
    ) -> dict[str, Any]:
        entry = self.get_schedule_state(schedule.name)

        if schedule.kind == "daily_digest":
            payload, should_dispatch = await self._run_daily_digest(schedule, now_utc, entry)
        elif schedule.kind == "stale_chats":
            payload, should_dispatch = await self._run_stale_chats(schedule, now_utc, entry)
        elif schedule.kind == "incremental_export":
            payload, should_dispatch = await self._run_incremental_export(schedule, now_utc, entry)
        else:
            raise UserError(f"Unsupported schedule kind: {schedule.kind}")

        if revoked.is_set():
            return {"schedule": schedule.name, "dispatched": False, "skipped": "schedule_changed"}

        entry["last_run"] = now_utc.isoformat()
        with _schedule_lock(self._state_path().with_suffix(".lock")):
            state = self._load_state()
            state["schedules"][schedule.name] = entry
            self._save_state(state)

        delivery: dict[str, Any] = {"argv": None, "webhook": None}
        if should_dispatch:
            delivery = await self._deliver_schedule(schedule, payload, revoked)

        log.info(
            "schedule name=%s kind=%s dispatched=%s",
            schedule.name,
            schedule.kind,
            should_dispatch,
        )
        return {
            "schedule": schedule.name,
            "kind": schedule.kind,
            "dispatched": should_dispatch,
            "payload": payload,
            "delivery": delivery,
        }

    async def run_due(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        """Run all enabled schedules that are currently due."""
        now_utc = _parse_iso_datetime(now) or datetime.now(timezone.utc)
        results: list[dict[str, Any]] = []
        for schedule in self._document.schedules:
            if self.is_due(schedule, now=now_utc):
                try:
                    result = await self.run_schedule_once(schedule.name, now=now_utc, only_if_due=True)
                    if "skipped" not in result:
                        results.append(result)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.error(
                        "schedule failed name=%s error=%s",
                        schedule.name,
                        getattr(exc, "code", None) or type(exc).__name__,
                    )
        return results


def _reload_rules_snapshot(path: Path) -> tuple[RulesDocument, FileVersion] | None:
    try:
        return load_rules_snapshot(path)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        log.warning("reload failed path=%s error=%s; keeping previous rules", path, type(exc).__name__)
        return None


async def watch_rules_file(
    path: str | Path,
    on_reload: Callable[[RulesDocument], Any],
    *,
    initial_version: FileVersion,
    interval: float = 2.0,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Poll ``path`` for mtime/size changes (and SIGHUP) and reload validated RulesDocument."""
    target = Path(path)
    last_sig = initial_version
    reload_now = asyncio.Event()
    local_stop = stop_event or asyncio.Event()
    loop = asyncio.get_running_loop()
    sighup_installed = False

    if hasattr(signal, "SIGHUP"):
        try:
            loop.add_signal_handler(signal.SIGHUP, reload_now.set)
            sighup_installed = True
        except (NotImplementedError, RuntimeError, ValueError):
            sighup_installed = False

    try:
        while not local_stop.is_set():
            wait_tasks = [
                asyncio.create_task(local_stop.wait()),
                asyncio.create_task(reload_now.wait()),
            ]
            done, pending = await asyncio.wait(
                wait_tasks,
                timeout=interval,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

            if local_stop.is_set():
                break

            forced = reload_now.is_set()
            if forced:
                reload_now.clear()

            sig = file_version(target)
            if not forced and sig == last_sig:
                continue

            snapshot = _reload_rules_snapshot(target)
            if snapshot is None:
                last_sig = sig
                continue
            doc, last_sig = snapshot

            callback_res = on_reload(doc)
            if inspect.isawaitable(callback_res):
                await callback_res
            log.info(
                "reloaded rules=%d schedules=%d",
                len(doc.rules),
                len(doc.schedules),
            )
    finally:
        if sighup_installed and hasattr(signal, "SIGHUP"):
            try:
                loop.remove_signal_handler(signal.SIGHUP)
            except (NotImplementedError, RuntimeError, ValueError):
                pass


async def run_listener(
    paths: TriggerPaths,
    doc: RulesDocument,
    version: FileVersion,
) -> int:
    """Start the Telegram trigger listener using the trigger gateway."""
    from . import gateway

    engine = RuleEngine(doc, paths)

    async def _on_event(gw: gateway.TriggerGateway, event: TriggerEvent) -> None:
        if engine._resolve_folder_fn is None:
            engine._resolve_folder_fn = gw.resolve_folder_chat_ids
        hits = await engine.match_event_async(event)
        for rule in hits:
            asyncio.create_task(engine.dispatch_rule(rule, event))

    async def _on_start(gw: gateway.TriggerGateway) -> None:
        nonlocal version
        if file_version(paths.rules_file) != version:
            snapshot = _reload_rules_snapshot(paths.rules_file)
            if snapshot is not None:
                current_doc, version = snapshot
                engine.update_document(current_doc)
                _debug_log.debug("reloaded rules changed during listener startup")
        if engine._resolve_folder_fn is None:
            engine._resolve_folder_fn = gw.resolve_folder_chat_ids
        for rule in engine.rules:
            if rule.enabled and rule.on_start:
                asyncio.create_task(
                    engine.dispatch_rule(rule, TriggerEvent(event_type=rule.events[0]))
                )

    async def _run_background(gw: gateway.TriggerGateway, stop_event: asyncio.Event) -> None:
        runner = ScheduleRunner(engine.document, paths, gw)

        def _handle_reload(new_doc: RulesDocument) -> None:
            engine.update_document(new_doc)
            runner.update_document(new_doc)

        async def _scheduler_loop() -> None:
            while not stop_event.is_set():
                try:
                    await runner.run_due()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.error("scheduler tick failed error=%s", type(exc).__name__)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=30.0)
                except asyncio.TimeoutError:
                    continue

        await asyncio.gather(
            watch_rules_file(paths.rules_file, _handle_reload, initial_version=version, stop_event=stop_event),
            _scheduler_loop(),
        )

    try:
        return await gateway.listen(
            paths,
            get_rules=lambda: engine.rules,
            on_event=_on_event,
            on_start=_on_start,
            background_fn=_run_background,
        )
    finally:
        engine.cancel_pending()


async def run_schedule_command(
    paths: TriggerPaths,
    doc: RulesDocument,
    schedule_name: str,
) -> dict[str, Any]:
    """Connect the trigger gateway, run one named schedule once, and disconnect."""
    from . import gateway

    async def _run(gw: gateway.TriggerGateway) -> dict[str, Any]:
        runner = ScheduleRunner(doc, paths, gw)
        return await runner.run_schedule_once(schedule_name)

    return await gateway.run_with_gateway(paths, _run)
