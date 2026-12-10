"""MCP webhook CRUD/test tools and inbound HTTP hook dispatcher."""
from __future__ import annotations

import hmac
import json
import os
import stat
import string
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from telegram_user_mcp.infrastructure.client_process import ToolContext, ToolSpec
from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import get_logger
from telegram_user_mcp.infrastructure.outbox import NAME_RE
from telegram_user_mcp.infrastructure.webhooks import (
    deliver_webhook,
    read_delivery_history,
    validate_webhook_url,
    verify_signature,
)

from .models import (
    VALID_EVENTS,
    VALID_EXPORT_MEDIA_KINDS,
    VALID_SCHEDULE_KINDS,
    RulesDocument,
    ScheduledRule,
    TriggerEvent,
    TriggerRule,
    parse_rules_document,
)

_logger = get_logger(__name__)

VALID_INBOUND_ACTIONS: frozenset[str] = frozenset(
    {"notify_saved", "post_private", "rich_send", "trigger_export"}
)
MAX_INBOUND_MESSAGE_CHARS = 4000

_CREATE_WRAPPER_KEYS = frozenset({"kind", "execute", "rule", "schedule"})
_UPDATE_WRAPPER_KEYS = frozenset({"name", "kind", "execute", "updates"})


@dataclass(frozen=True)
class InboundHook:
    """Owner-configured inbound HTTP webhook rule with pinned action and target."""

    name: str
    action: str
    target: str
    enabled: bool = True
    secret_env: str | None = None
    secret_file: str | None = None
    template: str | None = None
    max_chars: int = MAX_INBOUND_MESSAGE_CHARS
    media: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, fallback_name: str | None = None) -> InboundHook:
        """Validate and construct an InboundHook from a parsed JSON mapping."""
        if not isinstance(data, Mapping):
            raise ValueError("inbound hook must be a JSON object")
        raw_name = data.get("name") if data.get("name") is not None else fallback_name
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError("inbound hook name is required")
        name = raw_name.strip()
        if not NAME_RE.fullmatch(name):
            raise ValueError(f"inbound hook {name!r}: invalid hook name")

        action = str(data.get("action") or "").strip()
        if action not in VALID_INBOUND_ACTIONS:
            raise ValueError(
                f"inbound hook {name!r}: action must be one of {sorted(VALID_INBOUND_ACTIONS)}"
            )

        raw_target = data.get("target")
        if action == "notify_saved":
            target = "me"
        else:
            if not isinstance(raw_target, str) or not raw_target.strip():
                raise ValueError(f"inbound hook {name!r}: target is required for {action}")
            target = raw_target.strip()

        secret_env_raw = data.get("secret_env")
        secret_env = (
            str(secret_env_raw).strip()
            if secret_env_raw is not None and str(secret_env_raw).strip()
            else None
        )
        secret_file_raw = data.get("secret_file")
        secret_file = (
            str(secret_file_raw).strip()
            if secret_file_raw is not None and str(secret_file_raw).strip()
            else None
        )

        template_raw = data.get("template")
        template = str(template_raw) if template_raw is not None else None

        max_chars_raw = data.get("max_chars", MAX_INBOUND_MESSAGE_CHARS)
        if isinstance(max_chars_raw, bool):
            raise ValueError(f"inbound hook {name!r}: max_chars must be an integer")
        max_chars = int(max_chars_raw)
        if max_chars < 1:
            raise ValueError(f"inbound hook {name!r}: max_chars must be >= 1")
        max_chars = min(MAX_INBOUND_MESSAGE_CHARS, max_chars)

        media_raw = data.get("media")
        media: str | None = None
        if media_raw is not None:
            media_str = str(media_raw).strip().lower()
            if media_str in ("all", "none"):
                media = media_str
            else:
                parts = [p.strip() for p in media_str.split(",") if p.strip()]
                if not parts or (set(parts) - VALID_EXPORT_MEDIA_KINDS):
                    raise ValueError(f"inbound hook {name!r}: invalid media filter")
                media = ",".join(parts)

        return cls(
            name=name,
            action=action,
            target=target,
            enabled=bool(data.get("enabled", True)),
            secret_env=secret_env,
            secret_file=secret_file,
            template=template,
            max_chars=max_chars,
            media=media,
        )

    def summary(self) -> dict[str, Any]:
        """Return a read-only metadata summary without secret identifiers or file paths."""
        return {
            "name": self.name,
            "enabled": self.enabled,
            "action": self.action,
            "target": self.target,
        }


def _parse_inbound_hooks(raw: Any) -> dict[str, InboundHook]:
    hooks: dict[str, InboundHook] = {}
    if isinstance(raw, list):
        for item in raw:
            hook = InboundHook.from_dict(item)
            hooks[hook.name] = hook
        return hooks
    if isinstance(raw, Mapping):
        if "hooks" in raw:
            inner = raw["hooks"]
            if isinstance(inner, list):
                for item in inner:
                    hook = InboundHook.from_dict(item)
                    hooks[hook.name] = hook
                return hooks
            if isinstance(inner, Mapping):
                for key, val in inner.items():
                    hook = InboundHook.from_dict(val, fallback_name=str(key))
                    hooks[hook.name] = hook
                return hooks
            raise ValueError("inbound hooks 'hooks' field must be an array or object")
        for key, val in raw.items():
            hook = InboundHook.from_dict(val, fallback_name=str(key))
            hooks[hook.name] = hook
        return hooks
    raise ValueError("inbound hooks config must be a JSON object or array")


def _load_inbound_hooks(path: Path | None) -> dict[str, InboundHook]:
    if path is None or not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return _parse_inbound_hooks(raw)


def summarize_hooks(path: str | Path | None) -> list[dict[str, Any]]:
    """Return read-only inbound hook summaries (never exposing secrets)."""
    target = Path(path) if path is not None else None
    if target is None or not target.exists():
        return []
    try:
        hooks = _load_inbound_hooks(target)
    except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
        _logger.warning("inbound hooks read failed error=%s", type(exc).__name__)
        return []
    return [hook.summary() for hook in hooks.values()]


def _file_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _header_ci(headers: Mapping[str, str], target: str) -> str:
    wanted = target.lower()
    for key, val in headers.items():
        if str(key).lower() == wanted:
            return str(val)
    return ""


def _flatten_template_vars(payload: Mapping[str, Any], prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_key, val in payload.items():
        safe_key = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in str(raw_key))
        full_key = f"{prefix}_{safe_key}" if prefix else safe_key
        if isinstance(val, Mapping):
            out[full_key] = json.dumps(val, ensure_ascii=False)
            out.update(_flatten_template_vars(val, full_key))
        elif isinstance(val, (list, tuple)):
            if all(isinstance(item, (str, int, float, bool)) for item in val):
                out[full_key] = ", ".join(str(item) for item in val)
            else:
                out[full_key] = json.dumps(val, ensure_ascii=False)
        elif val is None:
            out[full_key] = ""
        else:
            out[full_key] = str(val)
    return out


class InboundHookDispatcher:
    """Authenticates and dispatches pinned inbound HTTP hooks (`POST /hooks/<name>`)."""

    def __init__(
        self,
        ctx: ToolContext,
        call_tool: Callable[[str, dict[str, Any]], str | None],
    ) -> None:
        self._ctx = ctx
        self._call_tool = call_tool
        self._cached_sig: tuple[int, int] | None = None
        self._hooks: dict[str, InboundHook] = {}

    def _reload_if_changed(self) -> dict[str, InboundHook]:
        path = self._ctx.config.inbound_hooks_file
        if path is None:
            self._hooks = {}
            self._cached_sig = None
            return self._hooks
        sig = _file_sig(path)
        if sig is None:
            self._hooks = {}
            self._cached_sig = None
            return self._hooks
        if sig != self._cached_sig:
            self._cached_sig = sig
            try:
                self._hooks = _load_inbound_hooks(path)
            except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
                _logger.warning("inbound hooks load failed error=%s", type(exc).__name__)
                self._hooks = {}
        return self._hooks

    @staticmethod
    def _resolve_hook_secret(hook: InboundHook) -> str:
        if hook.secret_env:
            env_val = os.environ.get(hook.secret_env, "")
            if env_val:
                return env_val.rstrip("\r\n")
        if hook.secret_file:
            secret_path = Path(hook.secret_file)
            if secret_path.is_file():
                return secret_path.read_text(encoding="utf-8").rstrip("\r\n")
        return ""

    @staticmethod
    def _render_message(hook: InboundHook, payload: Mapping[str, Any]) -> str:
        if hook.template is not None:
            rendered = string.Template(hook.template).safe_substitute(
                _flatten_template_vars(payload)
            )
        elif isinstance(payload.get("message"), (str, int, float, bool)) and str(payload["message"]):
            rendered = str(payload["message"])
        else:
            rendered = json.dumps(payload, ensure_ascii=False)
        limit = min(MAX_INBOUND_MESSAGE_CHARS, max(1, hook.max_chars))
        if len(rendered) > limit:
            rendered = rendered[:limit]
        return rendered

    def __call__(
        self,
        name: str,
        headers: Mapping[str, str],
        raw_body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        """Authenticate and dispatch one inbound hook call."""
        _logger.debug("inbound hook lookup hook=%s", name)
        hooks = self._reload_if_changed()
        hook = hooks.get(name)
        if hook is None or not hook.enabled:
            return 404, {"error": "unknown hook"}

        secret = self._resolve_hook_secret(hook)
        if not secret:
            _logger.warning("inbound hook missing secret hook=%s", name)
            return 403, {"error": "hook secret not configured"}

        provided_secret = _header_ci(headers, "X-Hook-Secret")
        provided_sig = _header_ci(headers, "X-Hub-Signature-256")
        auth_ok = False
        if provided_secret:
            auth_ok = hmac.compare_digest(
                provided_secret.encode("utf-8"),
                secret.encode("utf-8"),
            )
        if not auth_ok and provided_sig:
            auth_ok = verify_signature(raw_body, secret, provided_sig)

        if not auth_ok:
            _logger.warning("inbound hook unauthorized hook=%s", name)
            return 401, {"error": "unauthorized"}

        if not raw_body or not raw_body.strip():
            payload: Any = {}
        else:
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return 400, {"error": "bad json"}
        if not isinstance(payload, dict):
            return 400, {"error": "expected json object"}

        rendered = self._render_message(hook, payload)
        if hook.action == "notify_saved":
            tool_name = "telegram_post"
            tool_args: dict[str, Any] = {"target": "me", "text": rendered, "execute": True}
        elif hook.action == "post_private":
            tool_name = "telegram_post"
            tool_args = {"target": hook.target, "text": rendered, "execute": True}
        elif hook.action == "rich_send":
            tool_name = "telegram_rich_send"
            tool_args = {"target": hook.target, "markdown": rendered, "execute": True}
        elif hook.action == "trigger_export":
            tool_name = "telegram_export"
            tool_args = {"target": hook.target}
            if hook.media is not None:
                tool_args["media"] = hook.media
        else:  # pragma: no cover - validated at parse time
            return 400, {"error": "unsupported hook action"}

        result = self._call_tool(tool_name, tool_args)
        if result is None or result.startswith(("Error", "Timeout", "Missing required parameter:")):
            _logger.info("inbound hook executed hook=%s action=%s status=%d", name, hook.action, 502)
            return 502, {
                "ok": False,
                "hook": name,
                "action": hook.action,
                "target": hook.target,
                "error": result or "downstream tool failed",
            }

        _logger.info("inbound hook executed hook=%s action=%s status=%d", name, hook.action, 200)
        return 200, {
            "ok": True,
            "hook": name,
            "action": hook.action,
            "target": hook.target,
            "result": result,
        }


def _rules_path(ctx: ToolContext) -> Path:
    if ctx.config.rules_file is None:
        raise ValueError("rules_file is not configured")
    return Path(ctx.config.rules_file)


def _load_rules_doc(path: Path | None) -> RulesDocument:
    if path is None or not path.exists():
        return RulesDocument()
    return parse_rules_document(path.read_text(encoding="utf-8"))


def _write_rules_doc_atomic(path: Path, doc: RulesDocument) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    content = json.dumps(doc.to_dict(), ensure_ascii=False, indent=2) + "\n"
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=".rules-",
            suffix=".tmp",
            dir=str(path.parent),
            delete=False,
        ) as handle:
            tmp_name = handle.name
            handle.write(content)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _validate_target_url(url: str, ctx: ToolContext, *, owner: str) -> str:
    try:
        return validate_webhook_url(url, ctx.config.webhook.allow_hosts)
    except UserError as exc:
        _logger.warning(
            "webhook url rejected owner=%s error=%s",
            owner,
            exc.code or type(exc).__name__,
        )
        raise ValueError(str(exc)) from exc


def _resolve_webhook_secret(secret_env: str | None, ctx: ToolContext) -> str | None:
    if secret_env:
        env_secret = os.environ.get(secret_env)
        if env_secret:
            return env_secret
    return ctx.config.webhook.secret or None


def _normalize_create_kind(raw_kind: Any) -> str:
    kind = str(raw_kind or "rule").strip().lower()
    if kind not in ("rule", "schedule"):
        raise ValueError("kind must be 'rule' or 'schedule'")
    return kind


def _extract_create_dict(args: Mapping[str, Any], kind: str) -> dict[str, Any]:
    nested = args.get("rule") if args.get("rule") is not None else args.get("schedule")
    if nested is not None:
        if not isinstance(nested, Mapping):
            raise ValueError(f"{kind} must be a JSON object")
        data = dict(nested)
    else:
        data = {k: v for k, v in args.items() if k not in _CREATE_WRAPPER_KEYS}

    if kind == "schedule":
        sched_kind = data.pop("schedule_kind", None) or data.pop("kind_type", None)
        if not data.get("kind"):
            sched_kind = sched_kind or args.get("schedule_kind") or args.get("kind_type")
            if sched_kind is not None:
                data["kind"] = sched_kind
    return data


def _find_entry(
    doc: RulesDocument,
    name: str,
    raw_kind: Any = None,
) -> tuple[str, int, TriggerRule | ScheduledRule]:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name is required")
    target_name = name.strip()

    if raw_kind is not None:
        kind = _normalize_create_kind(raw_kind)
        if kind == "rule":
            for idx, rule in enumerate(doc.rules):
                if rule.name == target_name:
                    return "rule", idx, rule
            raise ValueError(f"Rule not found: {target_name}")
        for idx, sched in enumerate(doc.schedules):
            if sched.name == target_name:
                return "schedule", idx, sched
        raise ValueError(f"Schedule not found: {target_name}")

    rule_match = next(((idx, r) for idx, r in enumerate(doc.rules) if r.name == target_name), None)
    sched_match = next(
        ((idx, s) for idx, s in enumerate(doc.schedules) if s.name == target_name),
        None,
    )
    if rule_match is not None and sched_match is not None:
        raise ValueError(
            f"Ambiguous name {target_name!r} exists in both rules and schedules; specify kind"
        )
    if rule_match is not None:
        return "rule", rule_match[0], rule_match[1]
    if sched_match is not None:
        return "schedule", sched_match[0], sched_match[1]
    raise ValueError(f"Rule or schedule not found: {target_name}")


def _webhook_list_handler(_args: dict[str, Any], ctx: ToolContext) -> str:
    doc = _load_rules_doc(ctx.config.rules_file)
    inbound = summarize_hooks(ctx.config.inbound_hooks_file)
    _logger.debug(
        "telegram_webhook_list rules=%d schedules=%d inbound=%d",
        len(doc.rules),
        len(doc.schedules),
        len(inbound),
    )
    return json.dumps(
        {
            "rules": [rule.to_dict() for rule in doc.rules],
            "schedules": [sched.to_dict() for sched in doc.schedules],
            "inbound_hooks": inbound,
        },
        ensure_ascii=False,
    )


def _webhook_create_handler(args: dict[str, Any], ctx: ToolContext) -> str:
    kind = _normalize_create_kind(args.get("kind", "rule"))
    _logger.debug("telegram_webhook_create kind=%s", kind)
    data = _extract_create_dict(args, kind)
    rules_path = _rules_path(ctx)
    doc = _load_rules_doc(rules_path)

    if kind == "rule":
        item: TriggerRule | ScheduledRule = TriggerRule.from_dict(data)
        if any(existing.name == item.name for existing in doc.rules):
            raise ValueError(f"Rule already exists: {item.name}")
    else:
        item = ScheduledRule.from_dict(data)
        if any(existing.name == item.name for existing in doc.schedules):
            raise ValueError(f"Schedule already exists: {item.name}")

    if item.webhook is not None:
        _validate_target_url(item.webhook.url, ctx, owner=item.name)

    if not args.get("execute"):
        return json.dumps(
            {
                "dry_run": True,
                "action": "create",
                "kind": kind,
                kind: item.to_dict(),
            },
            ensure_ascii=False,
        )

    if kind == "rule":
        assert isinstance(item, TriggerRule)
        updated_doc = RulesDocument(rules=(*doc.rules, item), schedules=doc.schedules)
    else:
        assert isinstance(item, ScheduledRule)
        updated_doc = RulesDocument(rules=doc.rules, schedules=(*doc.schedules, item))

    _write_rules_doc_atomic(rules_path, updated_doc)
    _logger.info("webhook rule=%s op=create kind=%s", item.name, kind)
    return json.dumps(
        {
            "dry_run": False,
            "created": True,
            "kind": kind,
            kind: item.to_dict(),
            "rules_file": str(rules_path),
        },
        ensure_ascii=False,
    )


def _webhook_update_handler(args: dict[str, Any], ctx: ToolContext) -> str:
    name = args["name"]
    _logger.debug("telegram_webhook_update name=%s", name)
    rules_path = _rules_path(ctx)
    doc = _load_rules_doc(rules_path)
    kind, idx, current = _find_entry(doc, name, args.get("kind"))

    patch: dict[str, Any] = {}
    raw_updates = args.get("updates")
    if raw_updates is not None:
        if not isinstance(raw_updates, Mapping):
            raise ValueError("updates must be a JSON object")
        patch.update(raw_updates)
    for key, val in args.items():
        if key not in _UPDATE_WRAPPER_KEYS and key not in patch:
            patch[key] = val

    if kind == "schedule":
        sched_kind = patch.pop("schedule_kind", None) or patch.pop("kind_type", None)
        if sched_kind is not None and "kind" not in patch:
            patch["kind"] = sched_kind

    merged = current.to_dict()
    merged.update(patch)

    if kind == "rule":
        updated: TriggerRule | ScheduledRule = TriggerRule.from_dict(merged)
        if updated.name != current.name and any(
            i != idx and r.name == updated.name for i, r in enumerate(doc.rules)
        ):
            raise ValueError(f"Rule already exists: {updated.name}")
    else:
        updated = ScheduledRule.from_dict(merged)
        if updated.name != current.name and any(
            i != idx and s.name == updated.name for i, s in enumerate(doc.schedules)
        ):
            raise ValueError(f"Schedule already exists: {updated.name}")

    if updated.webhook is not None:
        _validate_target_url(updated.webhook.url, ctx, owner=updated.name)

    if not args.get("execute"):
        return json.dumps(
            {
                "dry_run": True,
                "action": "update",
                "kind": kind,
                kind: updated.to_dict(),
            },
            ensure_ascii=False,
        )

    if kind == "rule":
        assert isinstance(updated, TriggerRule)
        new_rules = list(doc.rules)
        new_rules[idx] = updated
        updated_doc = RulesDocument(rules=tuple(new_rules), schedules=doc.schedules)
    else:
        assert isinstance(updated, ScheduledRule)
        new_scheds = list(doc.schedules)
        new_scheds[idx] = updated
        updated_doc = RulesDocument(rules=doc.rules, schedules=tuple(new_scheds))

    _write_rules_doc_atomic(rules_path, updated_doc)
    _logger.info("webhook rule=%s op=update kind=%s", updated.name, kind)
    return json.dumps(
        {
            "dry_run": False,
            "updated": True,
            "kind": kind,
            kind: updated.to_dict(),
            "rules_file": str(rules_path),
        },
        ensure_ascii=False,
    )


def _webhook_delete_handler(args: dict[str, Any], ctx: ToolContext) -> str:
    name = args["name"]
    _logger.debug("telegram_webhook_delete name=%s", name)
    rules_path = _rules_path(ctx)
    doc = _load_rules_doc(rules_path)
    kind, idx, current = _find_entry(doc, name, args.get("kind"))

    if not args.get("execute"):
        return json.dumps(
            {
                "dry_run": True,
                "action": "delete",
                "kind": kind,
                "name": current.name,
                kind: current.to_dict(),
            },
            ensure_ascii=False,
        )

    if kind == "rule":
        new_rules = [r for i, r in enumerate(doc.rules) if i != idx]
        updated_doc = RulesDocument(rules=tuple(new_rules), schedules=doc.schedules)
    else:
        new_scheds = [s for i, s in enumerate(doc.schedules) if i != idx]
        updated_doc = RulesDocument(rules=doc.rules, schedules=tuple(new_scheds))

    _write_rules_doc_atomic(rules_path, updated_doc)
    _logger.info("webhook rule=%s op=delete kind=%s", current.name, kind)
    return json.dumps(
        {
            "dry_run": False,
            "deleted": True,
            "kind": kind,
            "name": current.name,
            "rules_file": str(rules_path),
        },
        ensure_ascii=False,
    )


def _webhook_test_handler(
    args: dict[str, Any],
    ctx: ToolContext,
    *,
    deliver_fn: Callable[..., dict[str, Any]] | None = None,
) -> str:
    _logger.debug("telegram_webhook_test")
    event_type = str(args.get("event_type") or "message").strip().lower()
    if event_type not in VALID_EVENTS:
        raise ValueError(f"Unknown event_type {event_type!r}; valid: {sorted(VALID_EVENTS)}")

    chat_id = int(args["chat_id"]) if args.get("chat_id") is not None else None
    sender_id = int(args["sender_id"]) if args.get("sender_id") is not None else None
    event = TriggerEvent(
        event_type=event_type,
        chat_id=chat_id,
        sender_id=sender_id,
        is_private=bool(args.get("is_private", True)),
        text=args.get("text"),
        media_type=args.get("media_type"),
        is_mention=bool(args.get("is_mention", False)),
        is_reply_to_me=bool(args.get("is_reply_to_me", False)),
    )

    folder_raw = args.get("folder_chat_ids")
    folder_ids: frozenset[int] | None = (
        frozenset(int(x) for x in folder_raw) if folder_raw is not None else None
    )

    doc = _load_rules_doc(ctx.config.rules_file)
    rule_filter = args.get("rule")
    selected_rule: TriggerRule | None = None
    if rule_filter is not None:
        rule_name = str(rule_filter).strip()
        selected_rule = next((r for r in doc.rules if r.name == rule_name), None)
        if selected_rule is None:
            raise ValueError(f"Rule not found: {rule_name}")
        candidates = (selected_rule,)
    else:
        candidates = doc.rules

    matched = [
        rule for rule in candidates if rule.matches_event(event, folder_chat_ids=folder_ids)
    ]
    matched_names = [rule.name for rule in matched]

    result: dict[str, Any] = {
        "event_type": event_type,
        "matched": matched_names,
        "count": len(matched_names),
    }

    if not args.get("deliver"):
        return json.dumps(result, ensure_ascii=False)

    explicit_url = args.get("url")
    target_rule: TriggerRule | None = None
    if explicit_url is not None:
        target_url = str(explicit_url)
        secret_env: str | None = None
        custom_headers: dict[str, str] | None = None
        target_rule_name = selected_rule.name if selected_rule is not None else (
            matched_names[0] if matched_names else None
        )
    else:
        if selected_rule is not None and selected_rule.webhook is not None:
            target_rule = selected_rule
        else:
            target_rule = next((r for r in matched if r.webhook is not None), None)
        if target_rule is None or target_rule.webhook is None:
            raise ValueError(
                "No matched rule with webhook target; pass rule or explicit url"
            )
        target_url = target_rule.webhook.url
        secret_env = target_rule.webhook.secret_env
        custom_headers = dict(target_rule.webhook.headers) if target_rule.webhook.headers else None
        target_rule_name = target_rule.name

    validated_url = _validate_target_url(
        target_url,
        ctx,
        owner=target_rule_name or "webhook.test",
    )

    if not args.get("execute"):
        result["delivery"] = {
            "dry_run": True,
            "event": "webhook.test",
            "url": validated_url,
            "rule": target_rule_name,
        }
        return json.dumps(result, ensure_ascii=False)

    wh = ctx.config.webhook
    secret = _resolve_webhook_secret(secret_env, ctx)
    payload = {
        "test": True,
        "event_type": event.event_type,
        "rule": target_rule_name,
        "matched_rules": matched_names,
        "chat_id": event.chat_id,
        "sender_id": event.sender_id,
        "is_private": event.is_private,
    }
    send = deliver_webhook if deliver_fn is None else deliver_fn
    delivery = send(
        validated_url,
        "webhook.test",
        payload,
        allow_hosts=wh.allow_hosts,
        secret=secret,
        headers=custom_headers,
        timeout=wh.timeout,
        retries=wh.retries,
        history_path=ctx.config.webhook_history_file,
        history_limit=wh.history_limit,
        rule_name=target_rule_name,
    )
    _logger.info(
        "webhook test rule=%s ok=%s status=%s",
        target_rule_name,
        delivery.get("ok"),
        delivery.get("status_code"),
    )
    result["delivery"] = delivery
    return json.dumps(result, ensure_ascii=False)


def _webhook_history_handler(args: dict[str, Any], ctx: ToolContext) -> str:
    limit_raw = args.get("limit", 50)
    if isinstance(limit_raw, bool):
        raise ValueError("limit must be an integer")
    limit = int(limit_raw)
    if limit < 1:
        raise ValueError("limit must be >= 1")
    rule = str(args["rule"]).strip() if args.get("rule") is not None else None
    _logger.debug("telegram_webhook_history limit=%d rule=%s", limit, rule)
    if ctx.config.webhook_history_file is None:
        entries: list[dict[str, Any]] = []
    else:
        entries = read_delivery_history(
            ctx.config.webhook_history_file,
            limit=limit,
            rule=rule or None,
        )
    return json.dumps(
        {"deliveries": entries, "count": len(entries)},
        ensure_ascii=False,
    )


def tools(ctx: ToolContext) -> list[ToolSpec]:
    """Return MCP tool specifications for managing webhooks, rules, schedules, and history."""
    del ctx
    return [
        ToolSpec(
            name="telegram_webhook_list",
            description=(
                "List configured realtime trigger rules, scheduled digest/export jobs, and read-only "
                "summaries of inbound HTTP hooks (never exposing secrets)."
            ),
            input_schema={"type": "object", "properties": {}},
            handler=_webhook_list_handler,
        ),
        ToolSpec(
            name="telegram_webhook_create",
            description=(
                "Create a realtime trigger rule or scheduled job in the triggers config (hot-reloaded by "
                "tg_triggers). Validates regex syntax, schedule bounds, and webhook URL against "
                "TG_WEBHOOK_ALLOW_HOSTS. Without execute=true nothing is written: returns a dry-run preview."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["rule", "schedule"],
                        "description": "Entry type to create (default: rule)",
                    },
                    "rule": {
                        "type": "object",
                        "description": "Optional nested rule/schedule object instead of top-level fields",
                    },
                    "name": {"type": "string", "description": "Unique rule or schedule name"},
                    "enabled": {"type": "boolean"},
                    "events": {
                        "type": "array",
                        "items": {"type": "string", "enum": sorted(VALID_EVENTS)},
                    },
                    "pattern": {"type": "string", "description": "Case-insensitive regex pattern"},
                    "from_ids": {"type": "array", "items": {"type": "integer"}},
                    "chat_ids": {"type": "array", "items": {"type": "integer"}},
                    "private_only": {"type": "boolean"},
                    "mentions_me": {"type": "boolean"},
                    "replies_to_me": {"type": "boolean"},
                    "media_types": {"type": "array", "items": {"type": "string"}},
                    "folder": {"type": "string"},
                    "cooldown_seconds": {"type": "number"},
                    "debounce_seconds": {"type": "number"},
                    "on_start": {"type": "boolean"},
                    "argv": {"type": "array", "items": {"type": "string"}},
                    "webhook": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "secret_env": {"type": "string"},
                            "payload_mode": {"type": "string", "enum": ["metadata", "full"]},
                            "headers": {"type": "object"},
                        },
                        "required": ["url"],
                    },
                    "schedule_kind": {
                        "type": "string",
                        "enum": sorted(VALID_SCHEDULE_KINDS),
                        "description": "For kind=schedule: daily_digest, stale_chats, or incremental_export",
                    },
                    "interval_minutes": {"type": "integer"},
                    "daily_at": {"type": "string", "description": "HH:MM (24-hour)"},
                    "timezone": {"type": "string", "description": "IANA timezone name (default UTC)"},
                    "window_hours": {"type": "integer"},
                    "stale_hours": {"type": "integer"},
                    "media": {"type": "string"},
                    "execute": {"type": "boolean", "description": "true: atomically write rules file"},
                },
            },
            handler=_webhook_create_handler,
        ),
        ToolSpec(
            name="telegram_webhook_update",
            description=(
                "Update fields or toggle enabled on a named trigger rule or scheduled job. "
                "Re-validates rule syntax and webhook URL allowlist. Without execute=true nothing is written."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Existing rule or schedule name"},
                    "kind": {"type": "string", "enum": ["rule", "schedule"]},
                    "updates": {"type": "object", "description": "Fields to update"},
                    "enabled": {"type": "boolean"},
                    "pattern": {"type": "string"},
                    "webhook": {"type": "object"},
                    "execute": {"type": "boolean", "description": "true: atomically write rules file"},
                },
                "required": ["name"],
            },
            handler=_webhook_update_handler,
        ),
        ToolSpec(
            name="telegram_webhook_delete",
            description=(
                "Delete a named trigger rule or scheduled job from the triggers config. "
                "Without execute=true nothing is written."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Rule or schedule name to delete"},
                    "kind": {"type": "string", "enum": ["rule", "schedule"]},
                    "execute": {"type": "boolean", "description": "true: atomically write rules file"},
                },
                "required": ["name"],
            },
            handler=_webhook_delete_handler,
        ),
        ToolSpec(
            name="telegram_webhook_test",
            description=(
                "Test trigger rules offline against a sample event without connecting to Telegram. "
                "With deliver=true and execute=true, sends a real webhook.test HTTP POST and logs delivery."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "event_type": {
                        "type": "string",
                        "enum": sorted(VALID_EVENTS),
                        "description": "Event type to simulate (default: message)",
                    },
                    "text": {"type": "string"},
                    "chat_id": {"type": "integer"},
                    "sender_id": {"type": "integer"},
                    "is_private": {"type": "boolean"},
                    "media_type": {"type": "string"},
                    "is_mention": {"type": "boolean"},
                    "is_reply_to_me": {"type": "boolean"},
                    "folder_chat_ids": {"type": "array", "items": {"type": "integer"}},
                    "rule": {"type": "string", "description": "Optional specific rule name to test"},
                    "deliver": {"type": "boolean", "description": "true: also test HTTP webhook delivery"},
                    "url": {"type": "string", "description": "Optional explicit allowlisted URL for test delivery"},
                    "execute": {"type": "boolean", "description": "true: perform real HTTP delivery when deliver=true"},
                },
            },
            handler=_webhook_test_handler,
        ),
        ToolSpec(
            name="telegram_webhook_history",
            description=(
                "Read recent metadata-only webhook delivery records from webhook-deliveries.jsonl, "
                "optionally filtered by rule name."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Maximum records to return (default 50)"},
                    "rule": {"type": "string", "description": "Optional rule/schedule name filter"},
                },
            },
            handler=_webhook_history_handler,
        ),
    ]
