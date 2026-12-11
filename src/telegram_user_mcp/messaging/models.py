"""Pure messaging models, target parsing, scheduling, and rich-text helpers."""
from __future__ import annotations

import argparse
from collections.abc import Sequence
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
MAX_MESSAGE_IDS = 100
MIN_POLL_OPTIONS = 2
MAX_POLL_OPTIONS = 10
WEBAPP_MODES: tuple[str, ...] = ("button", "main", "app", "simple")
WEBAPP_PLATFORMS: tuple[str, ...] = (
    "web",
    "weba",
    "webk",
    "android",
    "ios",
    "tdesktop",
    "macos",
    "unigram",
)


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


def validate_message_ids(raw: str | Sequence[int | str]) -> list[int]:
    """Validate and deduplicate 1..MAX_MESSAGE_IDS positive integer message IDs."""
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",")]
        if not raw.strip() or any(not p for p in parts):
            raise UserError("Expected one or more comma-separated positive message IDs")
        items: Sequence[int | str] = parts
    elif isinstance(raw, Sequence) and not isinstance(raw, (bytes, bytearray)):
        items = raw
    else:
        raise UserError("Expected a non-empty list of positive message IDs")

    ids: list[int] = []
    for item in items:
        if isinstance(item, bool):
            raise UserError("Message IDs must be positive integers")
        if isinstance(item, int):
            val = item
        elif isinstance(item, str) and item.strip().isdigit():
            val = int(item.strip())
        else:
            raise UserError(f"Invalid message ID: {item!r}")
        if val < 1:
            raise UserError("Message IDs must be positive integers")
        if val not in ids:
            ids.append(val)

    if not ids:
        raise UserError("At least one message ID is required")
    if len(ids) > MAX_MESSAGE_IDS:
        raise UserError(f"At most {MAX_MESSAGE_IDS} message IDs may be processed at once")
    return ids


def parse_message_ids(raw: str | Sequence[int | str]) -> list[int]:
    """Parse and validate a comma-separated string or sequence of positive message IDs."""
    return validate_message_ids(raw)


def validate_reaction(emoji: str | None = None, *, remove: bool = False) -> str | None:
    """Validate reaction emoji vs removal mode."""
    clean = emoji.strip() if isinstance(emoji, str) else ""
    if remove:
        if clean:
            raise UserError("Pass either emoji or remove=True, not both")
        return None
    if not clean:
        raise UserError("Reaction emoji is required unless remove=True")
    return clean


def validate_poll(
    question: str,
    options: Sequence[str],
    *,
    multiple_choice: bool = False,
    quiz: bool = False,
    correct_option: int | None = None,
) -> tuple[str, list[str]]:
    """Validate poll creation parameters and return (clean_question, clean_options)."""
    if not isinstance(question, str) or not question.strip():
        raise UserError("Poll question must be non-empty")
    if not isinstance(options, Sequence) or isinstance(options, (str, bytes, bytearray)):
        raise UserError("Poll options must be a list of strings")
    if not (MIN_POLL_OPTIONS <= len(options) <= MAX_POLL_OPTIONS):
        raise UserError(
            f"Polls require between {MIN_POLL_OPTIONS} and {MAX_POLL_OPTIONS} options"
        )
    clean_options: list[str] = []
    for opt in options:
        if not isinstance(opt, str) or not opt.strip():
            raise UserError("Each poll option must be a non-empty string")
        clean_options.append(opt.strip())

    if correct_option is not None:
        if isinstance(correct_option, bool) or not isinstance(correct_option, int):
            raise UserError("correct_option must be a 0-based integer option index")
        if not quiz:
            raise UserError("correct_option requires quiz=True")
        if not (0 <= correct_option < len(clean_options)):
            raise UserError(
                f"correct_option {correct_option} out of range (0..{len(clean_options) - 1})"
            )
    if quiz:
        if correct_option is None:
            raise UserError("Quiz polls require correct_option")
        if multiple_choice:
            raise UserError("Quiz polls cannot enable multiple_choice")

    return question.strip(), clean_options


def _poll_answer_text(answer: Any) -> str:
    raw = answer.get("text") if isinstance(answer, dict) else getattr(answer, "text", None)
    if isinstance(raw, str):
        return raw
    inner = getattr(raw, "text", None)
    return str(inner) if inner is not None else ""


def _poll_answer_option(answer: Any) -> bytes:
    opt = answer.get("option") if isinstance(answer, dict) else getattr(answer, "option", None)
    if isinstance(opt, (bytes, bytearray)):
        return bytes(opt)
    raise UserError("Poll answer is missing option bytes")


def resolve_poll_vote_options(
    answers: Sequence[Any],
    option_indices: Sequence[int] | None = None,
    option_texts: Sequence[str] | None = None,
    *,
    multiple_choice: bool = False,
) -> list[bytes]:
    """Resolve 0-based indices or exact option texts into deduplicated poll option bytes."""
    if not answers:
        raise UserError("Poll has no answer options")
    indices = list(option_indices or [])
    texts = list(option_texts or [])
    if not indices and not texts:
        raise UserError("Specify option_indices or option_texts to vote")

    selected: list[bytes] = []
    for idx in indices:
        if isinstance(idx, bool) or not isinstance(idx, int):
            raise UserError(f"Poll option index must be an integer: {idx!r}")
        if not (0 <= idx < len(answers)):
            raise UserError(
                f"Poll option index {idx} out of range (0..{len(answers) - 1})"
            )
        opt = _poll_answer_option(answers[idx])
        if opt not in selected:
            selected.append(opt)

    by_text = [(_poll_answer_text(a), _poll_answer_option(a)) for a in answers]
    for target in texts:
        if not isinstance(target, str):
            raise UserError(f"Poll option text must be a string: {target!r}")
        matches = [opt for label, opt in by_text if label == target]
        if not matches:
            available = ", ".join(repr(label) for label, _ in by_text)
            raise UserError(f"Unknown poll option text {target!r}; available: {available}")
        for opt in matches:
            if opt not in selected:
                selected.append(opt)

    if len(selected) > 1 and not multiple_choice:
        raise UserError("This poll allows only a single choice")
    return selected


def validate_draft(text: str | None = None, *, clear: bool = False) -> str:
    """Validate draft text for saving or clearing a cloud draft."""
    if clear:
        if isinstance(text, str) and text.strip():
            raise UserError("Do not pass draft text when clear=True")
        if text is not None and not isinstance(text, str):
            raise UserError("Invalid draft text")
        return ""
    if not isinstance(text, str) or not text.strip():
        raise UserError("Draft text must be non-empty (or pass clear=True to clear)")
    return text


def _optional_clean_str(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise UserError("Expected a string value")
    stripped = value.strip()
    return stripped or None


def validate_webapp_request(
    mode: str,
    bot: str | None,
    peer: str | None = None,
    url: str | None = None,
    short_name: str | None = None,
    platform: str = "web",
) -> dict[str, Any]:
    """Validate Mini App launch parameters across button, main, app, and simple modes."""
    if mode not in WEBAPP_MODES:
        raise UserError(f"Unsupported Mini App mode {mode!r}; expected one of {WEBAPP_MODES}")
    if platform not in WEBAPP_PLATFORMS:
        raise UserError(
            f"Unsupported Mini App platform {platform!r}; expected one of {WEBAPP_PLATFORMS}"
        )
    clean_bot = _optional_clean_str(bot)
    if not clean_bot:
        raise UserError("Bot target is required to open a Mini App")

    clean_peer = _optional_clean_str(peer)
    clean_url = _optional_clean_str(url)
    clean_short = _optional_clean_str(short_name)

    if clean_url is not None:
        parsed = urlparse(clean_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise UserError("Mini App url must be an http(s) URL")

    if mode == "app":
        if not clean_short or not clean_peer:
            raise UserError("Mini App mode 'app' requires both peer and short_name")
        if clean_url is not None:
            raise UserError("Mini App mode 'app' does not accept url")
    elif mode == "button":
        if not clean_peer or not clean_url:
            raise UserError("Mini App mode 'button' requires both peer and url")
        if clean_short is not None:
            raise UserError("Mini App mode 'button' does not accept short_name")
    elif mode == "simple":
        if clean_peer is not None or clean_short is not None:
            raise UserError("Mini App mode 'simple' does not accept peer or short_name")
    elif mode == "main":
        if clean_url is not None or clean_short is not None:
            raise UserError("Mini App mode 'main' does not accept url or short_name")
        if clean_peer is None:
            clean_peer = clean_bot

    return {
        "mode": mode,
        "bot": clean_bot,
        "peer": clean_peer,
        "url": clean_url,
        "short_name": clean_short,
        "platform": platform,
    }
