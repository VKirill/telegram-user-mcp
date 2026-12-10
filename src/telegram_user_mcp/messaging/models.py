"""Pure messaging models, target parsing, scheduling, and rich-text helpers."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from telegram_user_mcp.infrastructure.errors import UserError

# Repeat periods Telegram accepts for scheduled messages (Premium only; one message, not an album).
REPEAT_PERIODS: dict[str, int] = {
    "daily": 86400,
    "weekly": 7 * 86400,
    "biweekly": 14 * 86400,
    "monthly": 30 * 86400,
    "quarterly": 91 * 86400,
    "semiannual": 182 * 86400,
    "yearly": 365 * 86400,
}
WHEN_ONLINE = 0x7FFFFFFE  # special schedule date: deliver when the recipient comes online
RICH_TEXT_LIMIT = 8192  # characters Telegram apps show before "Show more" (measured)


def schedule_arg(value: str) -> int | datetime:
    """'online', '+30m' / '+2h' / '+3d', or an ISO date/time (no offset = UTC)."""
    value = value.strip()
    if value.lower() == "online":
        return WHEN_ONLINE
    m = re.fullmatch(r"\+(\d+)\s*([mhd])", value.lower())
    if m:
        amount, unit = int(m.group(1)), m.group(2)
        at = datetime.now(timezone.utc) + timedelta(
            **{dict(m="minutes", h="hours", d="days")[unit]: amount}
        )
    else:
        try:
            at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise argparse.ArgumentTypeError(
                "Use online, +30m, +2h, +3d, or an ISO time like 2026-12-24T09:00:00+03:00"
            ) from exc
        at = at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)
    if at <= datetime.now(timezone.utc) + timedelta(seconds=30):
        raise argparse.ArgumentTypeError("The send time must be at least 30 seconds in the future")
    if at > datetime.now(timezone.utc) + timedelta(days=365):
        raise argparse.ArgumentTypeError("Telegram schedules at most about a year ahead")
    return at


def schedule_label(at: int | datetime | str | None) -> str | None:
    """Format a schedule timestamp or WHEN_ONLINE sentinel for output."""
    if at is None:
        return None
    if at == WHEN_ONLINE:
        return "when the recipient is online"
    if isinstance(at, str):
        return at
    return at.isoformat()


def parse_target(value: str) -> tuple[str | int, int | None, int | None]:
    """Return (entity, message_id, topic_id); never auto-join invite links."""
    value = value.strip()
    if value == "me":
        return "me", None, None
    if re.fullmatch(r"-?\d+", value):
        return int(value), None, None
    if value.startswith("@") and re.fullmatch(r"@[A-Za-z0-9_]+", value):
        return value, None, None
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]+", value):
        return value, None, None
    if value.startswith(("t.me/", "telegram.me/")):
        value = "https://" + value
    u = urlparse(value)
    if u.scheme not in ("http", "https") or u.hostname not in ("t.me", "telegram.me", "www.t.me"):
        raise UserError("Expected a Telegram link, @username, numeric chat ID, or me")
    parts = [p for p in u.path.split("/") if p]
    if (
        not parts
        or parts[0] in ("joinchat", "addlist", "share", "proxy", "socks")
        or parts[0].startswith("+")
    ):
        raise UserError("Invite/service links are not chat targets; no automatic joining")
    if parts[0] == "s":
        parts = parts[1:]
    if not parts:
        raise UserError("Missing Telegram username")
    if parts[0] == "c":
        if len(parts) < 2 or not parts[1].isdigit():
            raise UserError("Invalid private chat link")
        entity: str | int = int("-100" + parts[1])
        tail = parts[2:]
    else:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]+", parts[0]):
            raise UserError("Invalid Telegram username")
        entity, tail = parts[0], parts[1:]
    if len(tail) > 2 or any(not t.isdigit() or int(t) < 1 for t in tail):
        raise UserError("Invalid post/topic link")
    query = parse_qs(u.query)
    if "comment" in query:
        raise UserError(
            "Comment links require resolving the linked discussion; use the channel post link first"
        )
    message = int(tail[-1]) if tail else None
    topic = int(tail[0]) if len(tail) == 2 else None
    if query.get("thread"):
        topic = int(query["thread"][0])
    return entity, message, topic


def username_of(entity: Any) -> str | None:
    """Main @username, or the first active one for accounts with several (collectible) names."""
    name = getattr(entity, "username", None)
    if name:
        return name
    for u in getattr(entity, "usernames", None) or []:
        if getattr(u, "active", False):
            return u.username
    return None


def rich_plain(node: Any) -> str:
    """Readable plain text of a rich block tree (to_dict form), for search, history and export."""
    if isinstance(node, list):
        return "\n".join(t for t in (rich_plain(x) for x in node) if t)
    if not isinstance(node, dict):
        return ""
    kind = node.get("_", "")
    if kind == "TextPlain":
        return node.get("text") or ""
    if kind == "TextConcat":
        return "".join(rich_plain(t) for t in node.get("texts") or [])
    if "source" in node:  # TextMath, PageBlockMath
        return node.get("source") or ""
    if kind.startswith("Text"):
        return rich_plain(node.get("text")) if isinstance(node.get("text"), dict) else ""
    if kind == "PageTableRow":
        return " | ".join(rich_plain(c) for c in node.get("cells") or [])
    if kind.startswith("PageListItem"):
        mark = ("[x] " if node.get("checked") else "[ ] ") if node.get("checkbox") else "- "
        body = rich_plain(node.get("text") if "text" in node else node.get("blocks"))
        return mark + body
    parts = [rich_plain(node.get(k)) for k in ("title", "text", "blocks", "items", "rows", "caption")]
    return "\n".join(t for t in parts if t)


def rich_text(rich: Any) -> str:
    """Extract plain text from a rich_message object."""
    return rich_plain([b.to_dict() for b in rich.blocks]) if rich is not None else ""


def message_text(m: Any) -> str:
    """Message text; for a rich message (empty raw text) the plain text of its blocks."""
    return m.raw_text or rich_text(getattr(m, "rich_message", None))


def button_kind(button: Any) -> str:
    """callback, url, text (reply keyboard), request_peer, ... from the button's type class."""
    name = type(getattr(button, "type", None)).__name__
    name = re.sub(r"^(InputInlineButtonType|InlineButtonType|InputButtonType|ButtonType)", "", name)
    if name in ("Default", "NoneType", ""):
        return "text"
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def validate_rich_target(args: Any) -> str | int:
    """Validate that a rich-message target refers to a chat rather than a specific post/topic."""
    entity, message_id, topic = parse_target(args.target)
    if message_id or topic:
        raise UserError(
            "Use a chat target; pass the message ID explicitly for rich-edit or --reply-to"
        )
    return entity


def pick_button(m: Any, text: str | None = None, position: tuple[int, int] | list[int] | None = None) -> tuple[int, int, Any]:
    """(row, column, button) chosen by position, exact text, or a unique part of the text."""
    rows = getattr(getattr(m, "reply_markup", None), "rows", None) or []
    flat = [(i, j, b) for i, row in enumerate(rows) for j, b in enumerate(row.buttons)]
    if not flat:
        raise UserError("This message has no buttons")
    if position is not None:
        found = [x for x in flat if (x[0], x[1]) == tuple(position)]
    else:
        found = (
            [x for x in flat if x[2].text == text]
            or [x for x in flat if text is not None and text.casefold() in x[2].text.casefold()]
        )
    if len(found) != 1:
        names = ", ".join(f"[{i},{j}] {b.text}" for i, j, b in flat)
        raise UserError(f"{len(found)} buttons match; pass the exact text or position. Buttons: {names}")
    return found[0]
