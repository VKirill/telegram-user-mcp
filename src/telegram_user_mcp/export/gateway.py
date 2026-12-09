"""Telethon record adapters for chat export."""
from __future__ import annotations

from typing import Any

from telethon import types, utils

from telegram_user_mcp.messaging import message_text, username_of


def media_kind(m: Any) -> str | None:
    """Return the media kind string for a Telethon message, or None."""
    media = m.media
    if media is None:
        return None
    if isinstance(media, types.MessageMediaWebPage):
        return "webpage"
    for kind in ("gif", "video_note", "voice", "sticker", "video", "audio", "photo"):
        if getattr(m, kind, None):
            return kind
    if m.document:
        return "document"
    return type(media).__name__.replace("MessageMedia", "").lower() or "other"


def export_record(m: Any, kind: str | None) -> dict[str, Any]:
    """Serialize a Telethon message into an export result record."""
    f = m.file
    fwd = m.fwd_from
    record = {
        "id": m.id,
        "date": m.date,
        "edit_date": m.edit_date,
        "sender_id": m.sender_id,
        "sender": utils.get_display_name(m.sender) or None if m.sender else None,
        "text": message_text(m),
        "rich": True if getattr(m, "rich_message", None) is not None else None,
        "reply_to_msg_id": m.reply_to_msg_id,
        "grouped_id": m.grouped_id,
        "views": m.views,
        "forwards": m.forwards,
        "media_type": kind,
        "action": type(m.action).__name__.replace("MessageAction", "") if m.action else None,
        "entities": [
            {
                "type": type(e).__name__.replace("MessageEntity", ""),
                "offset": e.offset,
                "length": e.length,
                "url": getattr(e, "url", None),
            }
            for e in (m.entities or [])
        ]
        or None,
        "fwd_from": None
        if not fwd
        else {
            "date": fwd.date,
            "from_id": utils.get_peer_id(fwd.from_id) if fwd.from_id else None,
            "from_name": fwd.from_name,
        },
        "file": None
        if not f or kind == "webpage"
        else {
            "name": f.name,
            "size": f.size,
            "mime_type": f.mime_type,
            "duration": getattr(f, "duration", None),
            "path": None,
        },
    }
    return {k: v for k, v in record.items() if v not in (None, [], "") or k in ("id", "date", "text")}


def chat_record(entity: Any) -> dict[str, Any]:
    """Serialize a Telethon entity into an export chat metadata dict."""
    return {
        "id": utils.get_peer_id(entity),
        "title": utils.get_display_name(entity) or None,
        "username": username_of(entity),
        "type": type(entity).__name__,
    }
