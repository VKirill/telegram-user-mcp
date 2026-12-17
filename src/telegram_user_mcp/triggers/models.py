"""Domain models for incoming-message triggers, webhooks, and scheduled digests."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

VALID_EVENTS: frozenset[str] = frozenset(
    {
        "message",
        "album",
        "edit",
        "delete",
        "reaction",
        "chat_action",
        "user_online",
    }
)
VALID_PAYLOAD_MODES: frozenset[str] = frozenset({"metadata", "full"})
BB_SIGNING_ENV = "TG_WEBHOOK_SECRET_BB_INBOX"
VALID_SCHEDULE_KINDS: frozenset[str] = frozenset(
    {"daily_digest", "stale_chats", "incremental_export"}
)
VALID_EXPORT_MEDIA_KINDS: frozenset[str] = frozenset(
    {"photo", "video", "gif", "video_note", "voice", "audio", "sticker", "document"}
)
_DAILY_AT_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
RULE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,149}$")
MAX_PATTERN_LENGTH = 500
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_PROTECTED_WEBHOOK_HEADERS: frozenset[str] = frozenset(
    {
        "host",
        "content-type",
        "content-length",
        "transfer-encoding",
        "connection",
        "proxy-connection",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
        "x-telegram-mcp-event",
        "x-telegram-mcp-delivery",
        "x-telegram-mcp-signature-256",
    }
)


def _validate_rule_name(raw: Any, kind: str, *, path_component: bool = False) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{kind} name is required")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ValueError(f"{kind} name contains invalid control characters")
    name = raw.strip()
    if not name:
        raise ValueError(f"{kind} name is required")
    if path_component and (".." in name or not RULE_NAME_RE.fullmatch(name)):
        raise ValueError(
            f"{kind} name {name!r} must match [A-Za-z0-9][A-Za-z0-9._-]{{0,149}} without '..'"
        )
    return name


def _parse_bool(raw: Any, field_name: str, owner: str, *, default: bool = False) -> bool:
    if raw is None:
        return default
    if not isinstance(raw, bool):
        raise ValueError(f"{owner}: {field_name} must be a boolean")
    return raw


def _compile_pattern(raw: Any, owner: str) -> re.Pattern[str]:
    if not isinstance(raw, str):
        raise ValueError(f"{owner}: pattern must be a string")
    if len(raw) > MAX_PATTERN_LENGTH:
        raise ValueError(f"{owner}: pattern exceeds maximum length ({MAX_PATTERN_LENGTH})")
    try:
        return re.compile(raw, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"{owner}: invalid regex pattern: {exc}") from exc


def _parse_non_negative_float(raw: Any, field_name: str, owner: str) -> float:
    if isinstance(raw, bool):
        raise ValueError(f"{owner}: {field_name} must be a number")
    value = float(raw)
    if math.isnan(value) or math.isinf(value) or value < 0:
        raise ValueError(f"{owner}: {field_name} must be >= 0")
    return value


def _parse_positive_int(raw: Any, field_name: str, owner: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        if isinstance(raw, bool) or isinstance(raw, float):
            raise ValueError(f"{owner}: {field_name} must be an integer")
        raw = int(raw)
    if raw < 1:
        raise ValueError(f"{owner}: {field_name} must be >= 1")
    return raw


def _has_forbidden_header_chars(value: str) -> bool:
    return any(not ch.isprintable() or ord(ch) > 255 for ch in value)


def _validate_header_pairs(
    pairs: Sequence[tuple[str, str]],
    owner: str,
) -> tuple[tuple[str, str], ...]:
    validated: list[tuple[str, str]] = []
    for key, val in pairs:
        if not isinstance(key, str) or not _HEADER_NAME_RE.fullmatch(key):
            raise ValueError(f"{owner}: invalid header name {key!r}")
        if key.lower() in _PROTECTED_WEBHOOK_HEADERS:
            raise ValueError(f"{owner}: header {key!r} is reserved and cannot be overridden")
        if not isinstance(val, str) or _has_forbidden_header_chars(val):
            raise ValueError(f"{owner}: header {key!r} must contain printable Latin-1 characters")
        validated.append((key, val))
    return tuple(validated)


def _parse_headers(raw: Any, owner: str) -> tuple[tuple[str, str], ...]:
    if raw is None:
        return ()
    if isinstance(raw, Mapping):
        pairs = [(str(k), str(v)) for k, v in raw.items()]
        return _validate_header_pairs(pairs, owner)
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        pairs = []
        for item in raw:
            if not isinstance(item, Sequence) or isinstance(item, (str, bytes)) or len(item) != 2:
                raise ValueError(f"{owner}: headers entries must be [name, value] pairs")
            pairs.append((str(item[0]), str(item[1])))
        return _validate_header_pairs(pairs, owner)
    raise ValueError(f"{owner}: headers must be a mapping or list of pairs")


def redact_webhook_url(url: str) -> str:
    """Expose only the HTTP origin; even short path segments can be credentials."""
    try:
        parsed = urlparse(url)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return "[redacted]"
    if parsed.scheme not in ("http", "https") or not host:
        return "[redacted]"
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    return f"{parsed.scheme}://{authority}"


def _parse_media_filter(raw: Any, owner: str) -> str:
    value = ("none" if raw is None else str(raw)).strip().lower()
    if value in ("all", "none"):
        return value
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if not parts:
        raise ValueError(f"{owner}: media filter must not be empty")
    unknown = set(parts) - VALID_EXPORT_MEDIA_KINDS
    if unknown:
        raise ValueError(f"{owner}: unknown media kinds: {', '.join(sorted(unknown))}")
    return ",".join(parts)


@dataclass(frozen=True)
class WebhookTarget:
    """HTTP webhook target configuration for a trigger rule or schedule."""

    url: str
    secret_env: str | None = None
    payload_mode: str = "metadata"
    headers: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.url, str) or not self.url.strip():
            raise ValueError("webhook.url must be a non-empty string")
        if self.payload_mode not in VALID_PAYLOAD_MODES:
            raise ValueError(
                f"webhook.payload_mode must be one of {sorted(VALID_PAYLOAD_MODES)}"
            )
        _validate_header_pairs(self.headers, "webhook")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WebhookTarget:
        """Build a WebhookTarget from a parsed JSON mapping."""
        if not isinstance(data, Mapping):
            raise ValueError("webhook must be a JSON object")
        url_raw = data.get("url")
        if not isinstance(url_raw, str) or not url_raw.strip():
            raise ValueError("webhook.url must be a non-empty string")
        secret_raw = data.get("secret_env")
        secret_env = str(secret_raw).strip() if secret_raw is not None and str(secret_raw).strip() else None
        mode_raw = data.get("payload_mode", "metadata")
        payload_mode = str(mode_raw).strip().lower()
        if payload_mode not in VALID_PAYLOAD_MODES:
            raise ValueError(
                f"webhook.payload_mode must be one of {sorted(VALID_PAYLOAD_MODES)}"
            )
        headers = _parse_headers(data.get("headers"), "webhook")
        return cls(
            url=url_raw,
            secret_env=secret_env,
            payload_mode=payload_mode,
            headers=headers,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize this target to a lossless storage JSON dictionary."""
        out: dict[str, Any] = {
            "url": self.url,
            "payload_mode": self.payload_mode,
        }
        if self.secret_env is not None:
            out["secret_env"] = self.secret_env
        if self.headers:
            out["headers"] = {k: v for k, v in self.headers}
        return out

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize this target for MCP responses without leaking header values, secret_env names, or URL secrets."""
        out: dict[str, Any] = {
            "url": redact_webhook_url(self.url),
            "payload_mode": self.payload_mode,
        }
        if self.secret_env is not None:
            out["has_secret_env"] = True
            if self.secret_env == BB_SIGNING_ENV:
                out["bb_inbox"] = True
        if self.headers:
            out["headers"] = {k: "[redacted]" for k, _ in self.headers}
        return out


@dataclass(frozen=True)
class TriggerEvent:
    """Normalized incoming Telegram event passed through the trigger rule engine."""

    event_type: str
    chat_id: int | None = None
    sender_id: int | None = None
    message_id: int | None = None
    message_ids: tuple[int, ...] = ()
    is_private: bool = False
    text: str | None = None
    media_type: str | None = None
    is_mention: bool = False
    is_reply_to_me: bool = False
    reaction: str | None = None
    action: str | None = None
    online: bool | None = None
    chat_title: str | None = None
    sender_username: str | None = None
    date: str | None = None


@dataclass(frozen=True)
class TriggerRule:
    """Compiled incoming-event trigger rule."""

    name: str
    from_ids: frozenset[int] = frozenset()
    chat_ids: frozenset[int] = frozenset()
    private_only: bool = False
    pattern: re.Pattern[str] | None = None
    argv: tuple[str, ...] = ()
    on_start: bool = False
    enabled: bool = True
    events: tuple[str, ...] = ("message",)
    mentions_me: bool = False
    replies_to_me: bool = False
    media_types: frozenset[str] = frozenset()
    folder: str | None = None
    webhook: WebhookTarget | None = None
    cooldown_seconds: float = 0.0
    debounce_seconds: float = 0.0

    def __post_init__(self) -> None:
        _validate_rule_name(self.name, "trigger rule")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TriggerRule:
        """Build a TriggerRule from a parsed JSON rule dictionary."""
        if not isinstance(data, Mapping):
            raise ValueError("trigger rule must be a JSON object")
        name = _validate_rule_name(data.get("name"), "trigger rule")
        owner = f"rule {name}"

        argv_raw = data.get("argv")
        if argv_raw is None:
            argv: tuple[str, ...] = ()
        elif isinstance(argv_raw, Sequence) and not isinstance(argv_raw, (str, bytes)):
            argv = tuple(str(x) for x in argv_raw)
        else:
            raise ValueError(f"{owner}: argv must be a list of strings")

        webhook_raw = data.get("webhook")
        webhook = WebhookTarget.from_dict(webhook_raw) if webhook_raw is not None else None

        if not argv and webhook is None:
            raise ValueError(f"{owner}: argv or webhook must be configured")

        events_provided = "events" in data and data["events"] is not None
        if not events_provided:
            events: tuple[str, ...] = ("message",)
        else:
            raw_events = data["events"]
            if not isinstance(raw_events, Sequence) or isinstance(raw_events, (str, bytes)):
                raise ValueError(f"{owner}: events must be a list of event names")
            normalized: list[str] = []
            for item in raw_events:
                ev = str(item).strip().lower()
                if ev not in VALID_EVENTS:
                    raise ValueError(
                        f"{owner}: unknown event {ev!r}; valid events: {sorted(VALID_EVENTS)}"
                    )
                if ev not in normalized:
                    normalized.append(ev)
            if not normalized:
                raise ValueError(f"{owner}: events must not be empty")
            events = tuple(normalized)

        mentions_me = _parse_bool(data.get("mentions_me"), "mentions_me", owner, default=False)
        replies_to_me = _parse_bool(data.get("replies_to_me"), "replies_to_me", owner, default=False)
        media_raw = data.get("media_types") or ()
        if not isinstance(media_raw, Sequence) or isinstance(media_raw, (str, bytes)):
            raise ValueError(f"{owner}: media_types must be a list of strings")
        media_types = frozenset(str(x).strip().lower() for x in media_raw if str(x).strip())

        pattern_raw = data.get("pattern")
        if pattern_raw is not None:
            pattern: re.Pattern[str] | None = _compile_pattern(pattern_raw, owner)
        else:
            if not (events_provided or mentions_me or replies_to_me or media_types):
                raise ValueError(
                    f"{owner}: pattern is required unless events, mentions_me, replies_to_me, or media_types is set"
                )
            pattern = None

        folder_raw = data.get("folder")
        folder = str(folder_raw).strip() if folder_raw is not None and str(folder_raw).strip() else None

        cooldown = _parse_non_negative_float(data.get("cooldown_seconds", 0.0), "cooldown_seconds", owner)
        debounce = _parse_non_negative_float(data.get("debounce_seconds", 0.0), "debounce_seconds", owner)

        return cls(
            name=name,
            from_ids=frozenset(int(x) for x in (data.get("from_ids") or ())),
            chat_ids=frozenset(int(x) for x in (data.get("chat_ids") or ())),
            private_only=_parse_bool(data.get("private_only"), "private_only", owner, default=False),
            pattern=pattern,
            argv=argv,
            on_start=_parse_bool(data.get("on_start"), "on_start", owner, default=False),
            enabled=_parse_bool(data.get("enabled"), "enabled", owner, default=True),
            events=events,
            mentions_me=mentions_me,
            replies_to_me=replies_to_me,
            media_types=media_types,
            folder=folder,
            webhook=webhook,
            cooldown_seconds=cooldown,
            debounce_seconds=debounce,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize this rule back into a JSON-compatible dictionary."""
        out: dict[str, Any] = {
            "name": self.name,
            "enabled": self.enabled,
            "events": list(self.events),
            "from_ids": sorted(self.from_ids),
            "chat_ids": sorted(self.chat_ids),
            "private_only": self.private_only,
            "mentions_me": self.mentions_me,
            "replies_to_me": self.replies_to_me,
            "media_types": sorted(self.media_types),
            "on_start": self.on_start,
            "cooldown_seconds": self.cooldown_seconds,
            "debounce_seconds": self.debounce_seconds,
        }
        if self.folder is not None:
            out["folder"] = self.folder
        if self.pattern is not None:
            out["pattern"] = self.pattern.pattern
        if self.argv:
            out["argv"] = list(self.argv)
        if self.webhook is not None:
            out["webhook"] = self.webhook.to_dict()
        return out

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize this rule without exposing command arguments or webhook secrets."""
        out = self.to_dict()
        out["has_argv"] = bool(out.pop("argv", None))
        if self.webhook is not None:
            out["webhook"] = self.webhook.to_public_dict()
        return out

    def matches_event(
        self,
        event: TriggerEvent,
        *,
        folder_chat_ids: set[int] | frozenset[int] | None = None,
    ) -> bool:
        """Return True when a normalized TriggerEvent matches all filters on this rule."""
        if not self.enabled:
            return False
        if event.event_type not in self.events:
            return False
        if self.from_ids and event.sender_id not in self.from_ids:
            return False
        if self.chat_ids and event.chat_id not in self.chat_ids:
            return False
        if self.folder is not None:
            if not folder_chat_ids or event.chat_id is None or event.chat_id not in folder_chat_ids:
                return False
        if self.private_only and not event.is_private:
            return False
        if self.mentions_me and not event.is_mention:
            return False
        if self.replies_to_me and not event.is_reply_to_me:
            return False
        if self.media_types:
            media = (event.media_type or "").lower()
            if not media or media not in self.media_types:
                return False
        if self.pattern is not None:
            if not self.pattern.search(event.text or ""):
                return False
        return True

    def matches(
        self,
        sender_id: int | None,
        chat_id: int | None,
        is_private: bool,
        text: str | None,
    ) -> bool:
        """Return True when the incoming message attributes match this rule."""
        return self.matches_event(
            TriggerEvent(
                event_type="message",
                chat_id=chat_id,
                sender_id=sender_id,
                is_private=is_private,
                text=text,
            )
        )


@dataclass(frozen=True)
class ScheduledRule:
    """Configuration for a Level 2 scheduled digest, stale-chat alert, or export job."""

    name: str
    kind: str
    enabled: bool = True
    chat_ids: tuple[int, ...] = ()
    folder: str | None = None
    pattern: re.Pattern[str] | None = None
    interval_minutes: int | None = None
    daily_at: str | None = None
    timezone: str = "UTC"
    window_hours: int = 24
    stale_hours: int = 24
    media: str = "none"
    argv: tuple[str, ...] = ()
    webhook: WebhookTarget | None = None

    def __post_init__(self) -> None:
        _validate_rule_name(self.name, "schedule", path_component=self.kind == "incremental_export")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ScheduledRule:
        """Build a ScheduledRule from a parsed JSON schedule dictionary."""
        if not isinstance(data, Mapping):
            raise ValueError("schedule must be a JSON object")
        name = _validate_rule_name(data.get("name"), "schedule")
        owner = f"schedule {name}"

        kind = str(data.get("kind") or "").strip()
        if kind not in VALID_SCHEDULE_KINDS:
            raise ValueError(
                f"{owner}: invalid kind {kind!r}; expected one of {sorted(VALID_SCHEDULE_KINDS)}"
            )

        argv_raw = data.get("argv")
        if argv_raw is None:
            argv: tuple[str, ...] = ()
        elif isinstance(argv_raw, Sequence) and not isinstance(argv_raw, (str, bytes)):
            argv = tuple(str(x) for x in argv_raw)
        else:
            raise ValueError(f"{owner}: argv must be a list of strings")

        webhook_raw = data.get("webhook")
        webhook = WebhookTarget.from_dict(webhook_raw) if webhook_raw is not None else None
        if not argv and webhook is None:
            raise ValueError(f"{owner}: argv or webhook must be configured")

        chat_ids = tuple(int(x) for x in (data.get("chat_ids") or ()))
        folder_raw = data.get("folder")
        folder = str(folder_raw).strip() if folder_raw is not None and str(folder_raw).strip() else None

        pattern_raw = data.get("pattern")
        pattern = _compile_pattern(pattern_raw, owner) if pattern_raw is not None else None

        interval_raw = data.get("interval_minutes")
        interval_minutes = (
            _parse_positive_int(interval_raw, "interval_minutes", owner)
            if interval_raw is not None
            else None
        )

        daily_raw = data.get("daily_at")
        daily_at: str | None = None
        if daily_raw is not None:
            daily_at = str(daily_raw).strip()
            if not _DAILY_AT_RE.fullmatch(daily_at):
                raise ValueError(f"{owner}: daily_at must match HH:MM (24-hour)")

        tz_name = str(data.get("timezone") or "UTC").strip()
        try:
            ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"{owner}: unknown timezone {tz_name!r}") from exc

        window_hours = _parse_positive_int(data.get("window_hours", 24), "window_hours", owner)
        stale_hours = _parse_positive_int(data.get("stale_hours", 24), "stale_hours", owner)
        media = _parse_media_filter(data.get("media", "none"), owner)

        return cls(
            name=name,
            kind=kind,
            enabled=_parse_bool(data.get("enabled"), "enabled", owner, default=True),
            chat_ids=chat_ids,
            folder=folder,
            pattern=pattern,
            interval_minutes=interval_minutes,
            daily_at=daily_at,
            timezone=tz_name,
            window_hours=window_hours,
            stale_hours=stale_hours,
            media=media,
            argv=argv,
            webhook=webhook,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize this scheduled rule to a JSON-compatible dictionary."""
        out: dict[str, Any] = {
            "name": self.name,
            "enabled": self.enabled,
            "kind": self.kind,
            "chat_ids": list(self.chat_ids),
            "timezone": self.timezone,
            "window_hours": self.window_hours,
            "stale_hours": self.stale_hours,
            "media": self.media,
        }
        if self.folder is not None:
            out["folder"] = self.folder
        if self.pattern is not None:
            out["pattern"] = self.pattern.pattern
        if self.interval_minutes is not None:
            out["interval_minutes"] = self.interval_minutes
        if self.daily_at is not None:
            out["daily_at"] = self.daily_at
        if self.argv:
            out["argv"] = list(self.argv)
        if self.webhook is not None:
            out["webhook"] = self.webhook.to_dict()
        return out

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize this scheduled rule without exposing command arguments or webhook secrets."""
        out = self.to_dict()
        out["has_argv"] = bool(out.pop("argv", None))
        if self.webhook is not None:
            out["webhook"] = self.webhook.to_public_dict()
        return out


@dataclass(frozen=True)
class RulesDocument:
    """Top-level triggers configuration document holding realtime rules and scheduled jobs."""

    rules: tuple[TriggerRule, ...] = ()
    schedules: tuple[ScheduledRule, ...] = ()

    @classmethod
    def from_raw(cls, raw: Any) -> RulesDocument:
        """Build a RulesDocument from either a legacy JSON array or an object with rules/schedules."""
        if isinstance(raw, list):
            return cls(
                rules=tuple(TriggerRule.from_dict(item) for item in raw),
                schedules=(),
            )
        if isinstance(raw, Mapping):
            raw_rules = raw.get("rules", ())
            raw_schedules = raw.get("schedules", ())
            if not isinstance(raw_rules, Sequence) or isinstance(raw_rules, (str, bytes, Mapping)):
                raise ValueError("rules must be a JSON array")
            if not isinstance(raw_schedules, Sequence) or isinstance(
                raw_schedules, (str, bytes, Mapping)
            ):
                raise ValueError("schedules must be a JSON array")
            return cls(
                rules=tuple(TriggerRule.from_dict(item) for item in raw_rules),
                schedules=tuple(ScheduledRule.from_dict(item) for item in raw_schedules),
            )
        raise ValueError("triggers config must be a JSON array or an object with rules/schedules")

    def to_dict(self) -> dict[str, Any]:
        """Serialize this document to a structured JSON-compatible dictionary."""
        return {
            "rules": [rule.to_dict() for rule in self.rules],
            "schedules": [schedule.to_dict() for schedule in self.schedules],
        }


def parse_rules_document(raw_text: str) -> RulesDocument:
    """Parse and validate a JSON triggers document string."""
    return RulesDocument.from_raw(json.loads(raw_text))
